"""Real Mongo replay and outbox checks in uniquely named, disposable databases."""

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from bson import BSON
from pymongo import AsyncMongoClient

from ingestion_service.infrastructure.database.replay_store import Conflict, MongoReplayStore, ProductionLimits
from ingestion_service.infrastructure.datasets.load_generator import prepare_load_base

pytestmark = pytest.mark.skipif(not os.getenv('TEST_MONGO_URL'), reason='Requires isolated MongoDB replica set')
SNAPSHOT = Path(__file__).resolve().parents[1] / 'data' / 'synthetic' / 'synthetic-cs.csv.gz'


@asynccontextmanager
async def replay_database():
    async with AsyncMongoClient(os.environ['TEST_MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True) as client:
        database = client['test_replay_' + uuid4().hex]
        try:
            yield database
        finally:
            await client.drop_database(database.name)


def completion(job_id, batch_id, end, inserted):
    return {'job_id': job_id, 'batch_id': batch_id, 'checkpoint': end,
            'inserted': inserted, 'duplicates': 0, 'rejected': 0}


def test_replay_controls_out_of_order_completion_and_restart(tmp_path):
    prepare_load_base(SNAPSHOT, tmp_path, rows=100)

    async def scenario():
        async with replay_database() as database:
            store = MongoReplayStore(database, tmp_path)
            concurrent = MongoReplayStore(database, tmp_path)
            await asyncio.gather(store.initialize(), concurrent.initialize())
            key = uuid4().hex
            first, second = await asyncio.gather(
                store.create_job('load-cs', 10, key), concurrent.create_job('load-cs', 10, key),
            )
            job_id = first['id']
            assert job_id == second['id']
            with pytest.raises(Conflict):
                await store.create_job('load-cs', 100, key)
            with pytest.raises(ValueError):
                await store.create_job('../secret', 100, uuid4().hex)

            await store.change_job(job_id, 'pause')
            assert not await store.produce()
            with pytest.raises(Conflict):
                await store.change_job(job_id, 'pause')
            await store.change_job(job_id, 'rate', 500)
            await store.change_job(job_id, 'resume')
            assert await store.produce()
            await database.replay_jobs.update_one({'_id': job_id}, {'$set': {'next_at': datetime.now(timezone.utc)}})
            assert await store.produce()

            rows = await database.replay_batches.find({'job_id': job_id}).sort('start_offset').to_list()
            assert len(rows) == 2
            payload = rows[0]['payload']
            assert 'documents' not in payload and (payload['start'], payload['end']) == (0, 50)
            published = []

            async def publish(queue, message):
                assert queue == 'corpus.store'
                published.append(message)

            assert await store.dispatch(publish) == 2
            assert {message['checkpoint'] for message in published} == {50, 100}
            assert all(len(message['documents']) == 50 for message in published)

            async def complete(row):
                return await store.complete(completion(job_id, row['_id'], row['end_offset'], 50))

            await complete(rows[1])
            assert (await store.get_job(job_id))['checkpoint'] == 0
            await complete(rows[0])
            await complete(rows[0])
            restarted = MongoReplayStore(database, tmp_path)
            await restarted.initialize()
            state = await restarted.get_job(job_id)
            assert (state['checkpoint'], state['inserted']) == (100, 100)
            await database.replay_jobs.update_one({'_id': job_id}, {'$set': {'next_at': datetime.now(timezone.utc)}})
            assert await restarted.produce()
            assert await restarted.dispatch(publish) == 1
            pending = await database.replay_batches.find_one({'job_id': job_id, 'status': 'pending'})
            with pytest.raises(ValueError):
                await restarted.complete(completion(job_id, pending['_id'], 150, 999))
            assert (await restarted.get_job(job_id))['checkpoint'] == 100
            await restarted.complete({'job_id': job_id, 'batch_id': pending['_id'], 'error': 'test failure'})
            assert (await restarted.get_job(job_id))['status'] == 'failed'
            assert (await restarted.list_jobs(1, 20))['total'] == 1

    asyncio.run(scenario())


def test_max_backpressure_and_recovery_after_publish_failure(tmp_path):
    prepare_load_base(SNAPSHOT, tmp_path, rows=100)

    async def scenario():
        async with replay_database() as database:
            store = MongoReplayStore(database, tmp_path, limits=ProductionLimits(500, 1500, 4000))
            await store.initialize()
            job = await store.create_job('load-cs', 0, uuid4().hex)
            assert [await store.produce() for _ in range(4)] == [True, True, True, False]
            payloads = await database.replay_batches.find({}, {'payload': 1}).to_list()
            assert all(len(BSON.encode(row['payload'])) < 1000 and 'documents' not in row['payload'] for row in payloads)

            published = []

            async def publish(queue, message):
                assert queue == 'corpus.store'
                published.append(message)

            async def disconnect(queue, message):
                if published:
                    raise ConnectionError('broker unavailable after first confirmation')
                await publish(queue, message)

            with pytest.raises(ConnectionError):
                await store.dispatch(disconnect)
            assert len(published) == 1
            assert await store.dispatch(publish) == 2
            assert await store.dispatch(publish) == 0
            assert sorted(message['checkpoint'] for message in published) == [500, 1000, 1500]
            for message in published:
                await store.complete(completion(job['id'], message['batch_id'], message['checkpoint'], 500))
            assert (await store.get_job(job['id']))['checkpoint'] == 1500
            assert await store.produce()
            assert await database.replay_batches.count_documents({'job_id': job['id'], 'expires_at': {'$exists': True}}) == 3
            indexes = await database.replay_batches.index_information()
            assert indexes['completed_batch_retention']['expireAfterSeconds'] == 0
            incomplete = indexes['incomplete_checkpoint']['partialFilterExpression']['status']['$in']
            assert set(incomplete) == {'pending', 'failed', 'cancelled'}

            manifest, records = store.catalog['load-cs']
            store.catalog['load-cs'] = ({**manifest, 'jsonl_sha256': 'changed'}, records)
            await store.dispatch(publish)
            state = await store.get_job(job['id'])
            assert (state['status'], state['error']) == ('failed', 'Snapshot changed')
            assert len(published) == 3

            store.catalog['load-cs'] = (manifest, records)
            job = await store.create_job('load-cs', 0, uuid4().hex)
            assert await store.produce() and await store.produce()
            published.clear()
            assert await store.dispatch(publish, limit=1) == 1
            with pytest.raises(Conflict, match='active'):
                await store.purge_jobs()
            assert (await store.cancel_job(job['id']))['status'] == 'cancelled'
            assert await store.dispatch(publish) == 0
            message = published[0]
            await store.complete(completion(job['id'], message['batch_id'], message['checkpoint'], 500))
            state = await store.get_job(job['id'])
            assert (state['status'], state['inserted'], state['checkpoint']) == ('cancelled', 500, 500)
            with pytest.raises(Conflict):
                await store.cancel_job(job['id'])
            with pytest.raises(LookupError):
                await store.cancel_job(uuid4())
            assert await store.purge_jobs() == 2
            assert (await store.list_jobs(1, 20))['total'] == 0
            assert await database.replay_batches.count_documents({}) == 0

    asyncio.run(scenario())


def test_cancel_preserves_a_batch_that_may_already_have_reached_the_broker(tmp_path):
    prepare_load_base(SNAPSHOT, tmp_path, rows=100)

    async def scenario():
        async with replay_database() as database:
            store = MongoReplayStore(database, tmp_path)
            await store.initialize()
            job = await store.create_job('load-cs', 0, uuid4().hex)
            assert await store.produce() and await store.produce()
            delivered = []

            async def lose_confirmation(queue, message):
                delivered.append(message['batch_id'])
                raise ConnectionError('confirmation was lost after delivery')

            with pytest.raises(ConnectionError):
                await store.dispatch(lose_confirmation)
            await store.cancel_job(job['id'])

            async def retry(queue, message):
                assert queue == 'corpus.store'
                delivered.append(message['batch_id'])
                await store.complete(completion(job['id'], message['batch_id'], message['checkpoint'], 500))

            assert await store.dispatch(retry) == 1
            assert len(delivered) == 2 and delivered[0] == delivered[1]
            state = await store.get_job(job['id'])
            assert (state['status'], state['inserted'], state['checkpoint']) == ('cancelled', 500, 500)
            assert await store.dispatch(retry) == 0

    asyncio.run(scenario())
