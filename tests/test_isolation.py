"""Invariants specific to the independently acknowledged sharded pipeline."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from contracts.live_logs import capture_live_logs
from contracts.resilience import Breaker, supervise
from contracts.shard_routes import Routes, hashed_id
from content_service.application.services.queries.player_profile_query_service import PlayerProfileQueryService
from content_service.application.services.queries.tournament_query_service import TournamentQueryService
from ingestion_service.infrastructure.database.overflow import transfer
from ingestion_service.infrastructure.database.replay_store import Conflict, MongoReplayStore, ProductionLimits
from ingestion_service.infrastructure.datasets.load_generator import prepare_load_base
from search_service.application.dtos.full_text_query import FullTextQuery
from search_service.infrastructure.search.elasticsearch_documents import ElasticsearchDocumentIndex


def test_direct_writes_queue_only_behind_their_own_destination(monkeypatch):
    from pymongo import AsyncMongoClient
    from content_service.infrastructure.database.corpus_repository import MongoCorpusRepository
    monkeypatch.setenv('CONTENT_CONCURRENCY', '1')
    monkeypatch.setenv('WRITE_SHARDS', 'one two three')

    async def scenario():
        client = AsyncMongoClient(connect=False)
        try:
            repo = MongoCorpusRepository(client.content)
            repo.bind_ledgers()
            started, resume = asyncio.Event(), asyncio.Event()

            async def hold(batch):
                started.set()
                await resume.wait()
                return batch['id']

            repo.ledgers['one']._persist = AsyncMock(side_effect=hold)
            repo.ledgers['two']._persist = AsyncMock(return_value=3)
            first = asyncio.create_task(repo.persist_batch({'lane': 'one', 'id': 1}))
            await asyncio.wait_for(started.wait(), 1)
            waiting = asyncio.create_task(repo.persist_batch({'lane': 'one', 'id': 2}))
            assert await asyncio.wait_for(repo.persist_batch({'lane': 'two'}), 1) == 3
            assert repo.ledgers['one']._persist.await_count == 1
            resume.set()
            assert await asyncio.gather(first, waiting) == [1, 2]
        finally:
            await client.close()
    asyncio.run(scenario())


def test_hash_string_and_chunk_boundary():
    # Compared with $toHashedIndexKey on Mongo 7.
    boundary = -3120687751959783844
    assert hashed_id('test') == boundary
    assert Routes((boundary,), ('a', 'b')).owner('test') == 'b'


def test_breaker_permits_one_probe_and_closes():
    clock = [0.]
    gate = Breaker('fake', 2, clock=lambda: clock[0])
    gate.failure()
    assert gate.allow()
    gate.failure()
    assert not gate.allow() and gate.state == 'open'
    clock[0] += 6
    assert gate.allow() and gate.state == 'half-open' and not gate.allow()
    gate.failure()
    assert not gate.allow()
    clock[0] += 6
    assert gate.allow()
    gate.success()
    assert gate.allow() and gate.state == 'closed' and gate.failures == 0


def test_shutdown_allows_current_work_but_has_a_deadline():
    async def scenario():
        stop, finished = asyncio.Event(), []

        async def pending(delay):
            stop.set()
            await asyncio.sleep(delay)
            finished.append(delay)
        await supervise(stop, pending(.01), pending(60), grace=.08)
        assert finished == [.01]
    asyncio.run(scenario())


def test_log_file_unavailable_at_startup(tmp_path, monkeypatch):
    blocked = tmp_path / 'not-a-directory'
    blocked.write_text('x')
    monkeypatch.setenv('RUNTIME_LOG_DIR', str(blocked))
    monkeypatch.setenv('LOG_SERVICE', 'search_api')
    with capture_live_logs():
        assert blocked.read_text() == 'x'


def test_search_fetch_timeout_retries_without_changing_filters():
    calls = []
    async def send(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(500, json={'error': 'fetch phase timed out'})
        return httpx.Response(200, json={'hits': {'total': {'value': 1}, 'hits': [{'_id': 'x'}]}})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(send), base_url='http://test') as client:
            index = ElasticsearchDocumentIndex(url='http://test', client=client)
            result = await index.search(FullTextQuery(q='Vitality', map_name='Mirage'))
            assert result['reduced'] and result['hits'][0]['id'] == 'x'
        assert len(calls) == 2 and 'highlight' not in calls[1] and 'aggs' not in calls[1]
        for key in ('query', 'post_filter', 'sort', 'size', 'from'):
            assert calls[0][key] == calls[1][key]
    asyncio.run(scenario())


def test_profile_remains_available_when_recommender_fails():
    from tests.test_player_profiles import PlayerReader
    reader = PlayerReader()
    reader.map_totals = AsyncMock(side_effect=TimeoutError)
    player = 'target'
    profile = asyncio.run(PlayerProfileQueryService(reader).get(player))
    assert profile['teams'] and not profile['recommendations_available']
    team_reader = SimpleNamespace(team_documents=AsyncMock(return_value=[
        {'id': 'x', 'team1': 'A', 'team2': 'B', 'document_type': 'series', 'played_at': '2024-01-01'}]),
        team_map_results=AsyncMock(side_effect=TimeoutError))
    team = asyncio.run(TournamentQueryService(team_reader).team('A'))
    assert team['name'] == 'A' and not team['recommendations_available']


@pytest.mark.skipif(not os.getenv('TEST_MONGO_URL'), reason='Requires an isolated MongoDB replica set')
def test_independent_completions_capacity_archive_restore_and_clear(tmp_path, monkeypatch):
    from pymongo import AsyncMongoClient
    monkeypatch.setenv('WRITE_SHARDS', 'a b c')
    monkeypatch.setenv('SPILL_DIR', str(tmp_path))
    monkeypatch.setenv('REPLAY_GLOBAL_LIMIT', '97')
    monkeypatch.setenv('REPLAY_LANE_LIMIT', '60')
    monkeypatch.setenv('REPLAY_WINDOW', '97')
    prepare_load_base(Path('data/synthetic/synthetic-cs.csv.gz'), tmp_path, rows=50)

    async def scenario():
        client = AsyncMongoClient(os.environ['TEST_MONGO_URL'], tz_aware=True)
        db = client['test_' + uuid4().hex]
        try:
            store = MongoReplayStore(db, tmp_path, ProductionLimits(97, 100, 1024))
            await store.initialize()
            store.routing = SimpleNamespace(current=AsyncMock(return_value=Routes((-2**62, 2**62), ('a','b','c'))))
            job = await store.create_job('load-cs', 0, 'one')
            await store.create_job('load-cs', 0, 'two')
            assert await store.produce()
            levels = await store.pressure()
            assert sum(v['ready'] for v in levels.values()) <= 97
            assert all(v['ready'] <= 60 for v in levels.values())
            paused = await store.change_job(job['id'], 'pause')
            assert paused['produced'] == sum(v['ready'] for v in levels.values())
            if paused['produced'] == 97:
                assert not await store.produce()
            saved = await transfer(store, 'b', 'export')
            assert saved['documents'] == levels['b']['ready']
            with pytest.raises(Conflict):
                await transfer(store, 'c', 'clear')
            archive = next(p for p in tmp_path.glob('*.json') if not p.name.endswith('manifest.json'))
            raw = archive.read_bytes()
            archive.write_bytes(b'broken')
            with pytest.raises(Conflict):
                await transfer(store, 'b', 'restore')
            archive.write_bytes(raw)
            assert (await transfer(store, 'b', 'restore'))['documents'] == saved['documents']
            published = []
            async def send(queue, msg):
                assert queue == 'corpus.store.' + msg['lane']
                published.append(msg)
            for lane in ['c', 'a', 'b']:
                assert await store.dispatch(send, lane=lane) == 1
                msg = published[-1]
                result = {**msg, 'inserted': len(msg['documents']), 'duplicates': 0, 'rejected': 0}
                await store.complete(result)
                await store.complete(result)
                state = await store.get_job(job['id'])
                assert state['checkpoint'] == (paused['produced'] if lane == 'b' else 0)
            assert state['backlog'] == 0 and state['inserted'] == paused['produced']
            assert len({d['id'] for m in published for d in m['documents']}) == state['inserted']
            assert await store.produce()
            assert (await transfer(store, 'a', 'clear', 'CLEAR a'))['documents'] > 0
            assert (await store.pressure())['a'] == {}
        finally:
            await client.drop_database(db.name)
            await client.close()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('TEST_MONGO_URL'), reason='Requires an isolated MongoDB replica set')
def test_migration_copies_pending_batches_once_and_preserves_progress():
    from pymongo import AsyncMongoClient
    from ingestion_service.migrate_control import migrate

    async def scenario():
        client = AsyncMongoClient(os.environ['TEST_MONGO_URL'])
        old, new = (client['test_' + uuid4().hex] for _ in range(2))
        try:
            await old.replay_jobs.insert_one({'_id': 'j', 'checkpoint': 2})
            await old.replay_batches.insert_one({'_id': 'b', 'state': 'ready'})
            await migrate(old, new)
            assert (await new.replay_batches.find_one({}))['state'] == 'ready'
            await new.replay_jobs.update_one({}, {'$set': {'checkpoint': 3}})
            await new.replay_batches.delete_many({})
            await migrate(old, new)
            assert (await new.replay_jobs.find_one({}))['checkpoint'] == 3
            assert await new.replay_batches.count_documents({}) == 0
            assert await old.replay_batches.count_documents({}) == 1
        finally:
            for db in (old, new):
                await client.drop_database(db.name)
            await client.close()
    asyncio.run(scenario())


def test_index_feedback_has_hysteresis_and_does_not_block_load(monkeypatch):
    from ingestion_service.infrastructure.messaging.monitor import QueueMonitor
    monkeypatch.setenv('QUEUE_LIMIT', '100')
    monitor = QueueMonitor()
    assert not monitor.index_saturated(79, False)
    assert monitor.index_saturated(80, False)
    assert monitor.index_saturated(51, True)
    assert not monitor.index_saturated(50, True)
    store = MongoReplayStore(None, '.')
    store.index_full = True
    allowed = store._due_job_filter(None)['snapshot_id']['$in']
    assert 'load-cs' in allowed and 'synthetic-cs' not in allowed


def test_missing_input_recovers_after_matching_checksum(tmp_path):
    import hashlib
    path = tmp_path / 'synthetic-cs.jsonl'
    raw = b'{"id":"one"}\n'
    manifest = {'accepted': 1, 'rejected': 0, 'jsonl_sha256': hashlib.sha256(raw).hexdigest()}
    (tmp_path / 'synthetic-cs.manifest.json').write_text(json.dumps(manifest))
    store = MongoReplayStore(None, tmp_path)
    store.load_sources()
    assert 'synthetic-cs' in store.source_errors
    path.write_bytes(raw)
    store.load_sources()
    source = store.catalog['synthetic-cs'][1]
    assert source[:][0]['id'] == 'one'
    path.unlink()
    with pytest.raises(OSError):
        source[:]
    def visible():
        store._refresh_after = 0
        return {row['id'] for row in asyncio.run(store.snapshots())}
    assert 'synthetic-cs' not in visible()
    path.write_bytes(b'{"id":"other"}\n')
    assert 'synthetic-cs' not in visible()
    path.write_bytes(raw)
    assert 'synthetic-cs' in visible()
    assert 'synthetic-cs' not in store.source_errors
    assert store.catalog['synthetic-cs'][1][:][0]['id'] == 'one'


def test_log_file_can_recover_after_startup_and_during_runtime(tmp_path, monkeypatch):
    import logging
    import time
    directory = tmp_path / 'runtime'
    directory.write_text('blocked')
    monkeypatch.setenv('RUNTIME_LOG_DIR', str(directory))
    monkeypatch.setenv('LOG_SERVICE', 'content_api')
    with capture_live_logs():
        directory.unlink()
        for _ in range(40):
            if list(directory.glob('*.jsonl')):
                break
            time.sleep(.1)
        log = next(directory.glob('*.jsonl'))
        # Force emission failure without relying on platform-specific open file deletion.
        handler = next(h for h in logging.getLogger().handlers if getattr(h, 'baseFilename','') == str(log))
        handler.handleError(None)
        for _ in range(40):
            if handler not in logging.getLogger().handlers:
                break
            time.sleep(.1)
        assert handler not in logging.getLogger().handlers
        logging.getLogger('content_service').warning('log restored')
    assert 'log restored' in log.read_text(encoding='utf-8')


def test_offline_index_requeues_edit_then_acknowledges_and_restores(monkeypatch):
    from test_search_service import MemoryIndex, source_document
    from content_service.application.services.commands.search_index_events import index_event
    from search_service.application.ports.document_index import SearchBackendUnavailable
    from search_service.infrastructure.messaging import index_broker
    from search_service.runtime import build_consumer

    async def scenario():
        original = source_document(corpus_scope='synthetic-cs', is_synthetic=True)
        key = original.pop('document_id')
        original['id'] = key
        marker = 'marker-' + uuid4().hex
        edit = index_event('v2', [{**original, 'text': marker, 'version': 2}], origin='edit')
        restore = index_event('v3', [{**original, 'version': 3}], origin='edit')
        index = MemoryIndex()
        calls = []
        async def upsert(rows, *, visible):
            assert visible
            calls.append(rows[0]['version'])
            if len(calls) == 1:
                raise SearchBackendUnavailable('offline')
            return await index.upsert(rows)

        broker = index_broker.IndexBroker(url='amqp://localhost')
        broker.queue = object()
        state = SimpleNamespace(invalidate=AsyncMock())
        consumer = build_consumer(SimpleNamespace(upsert=upsert), state)

        async def deliver(queue, stop):
            for i, event in enumerate((edit, edit, restore, edit)):
                msg = SimpleNamespace(body=json.dumps(event).encode(), message_id=event['event_id'],
                                      processed=False, headers={}, ack=AsyncMock(), nack=AsyncMock())
                yield msg
                if i == 0:
                    msg.ack.assert_not_awaited()
                    msg.nack.assert_awaited_once_with(requeue=True)
                    state.invalidate.assert_not_awaited()
                else:
                    msg.ack.assert_awaited_once()
                    msg.nack.assert_not_awaited()
                    assert index.documents[key]['text'] == (marker if i == 1 else original['text'])

        monkeypatch.setattr(index_broker, 'deliveries', deliver)
        monkeypatch.setattr(index_broker, 'jitter', lambda _: 0)
        await broker.consume(consumer.handle)
        assert calls == [2, 2, 3, 2]
        assert state.invalidate.await_count == 2
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('TEST_MONGO_URL'), reason='Requires an isolated MongoDB replica set')
def test_partial_receipts_coalesce_without_fragmenting_the_next_batch(tmp_path, monkeypatch):
    from pymongo import AsyncMongoClient
    monkeypatch.setenv('WRITE_SHARDS', 'a b c')
    monkeypatch.setenv('REPLAY_GLOBAL_LIMIT', '90')
    monkeypatch.setenv('REPLAY_LANE_LIMIT', '90')
    monkeypatch.setenv('REPLAY_WINDOW', '90')
    prepare_load_base(Path('data/synthetic/synthetic-cs.csv.gz'), tmp_path, rows=10)

    async def scenario():
        client = AsyncMongoClient(os.environ['TEST_MONGO_URL'], tz_aware=True)
        db = client['test_' + uuid4().hex]
        try:
            store = MongoReplayStore(db, tmp_path, ProductionLimits(90, 90, 120))
            await store.initialize()
            store.routing = SimpleNamespace(current=AsyncMock(return_value=Routes((-2**62, 2**62), ('a', 'b', 'c'))))
            job = await store.create_job('load-cs', 0, 'window')
            assert await store.produce()
            batches = await db.replay_batches.find({}).sort('size', 1).to_list()
            assert len(batches) == 3
            for batch in batches:
                message = store.materialize(batch['payload'])
                result = {**message, 'inserted': batch['size'], 'duplicates': 0, 'rejected': 0}
                await store.complete(result)
                if batch == batches[0]:
                    # The next interval is the final 30 records. Do not split it into smaller and smaller parts.
                    if batch['size'] < 30:
                        assert not await store.produce()
            assert await store.produce()
            state = await store.get_job(job['id'])
            assert state['produced'] == 120 and state['backlog'] == 30
        finally:
            await client.drop_database(db.name)
            await client.close()
    asyncio.run(scenario())


def test_prepared_rows_are_read_by_absolute_index(tmp_path):
    import hashlib
    from ingestion_service.infrastructure.database.replay_store import PreparedSnapshot
    path = tmp_path / 'sample.jsonl'
    raw = b''.join(json.dumps({'id': i}).encode() + b'\n' for i in range(8))
    path.write_bytes(raw)
    snapshot = PreparedSnapshot.load(path, {'accepted': 8, 'jsonl_sha256': hashlib.sha256(raw).hexdigest()})
    assert snapshot.read_rows(slice(3, 8), [4, 7]) == [{'id': 4}, {'id': 7}]


@pytest.mark.skipif(not os.getenv('TEST_MONGO_URL'), reason='Requires an isolated MongoDB replica set')
def test_full_destination_defers_its_parts_and_the_others_keep_writing(tmp_path, monkeypatch):
    """A destination at REPLAY_LANE_LIMIT no longer stalls the job: its parts wait as `deferred`, the other two
    destinations take every batch, and once the lane drains dispatch promotes the deferred parts in order."""
    from pymongo import AsyncMongoClient
    from ingestion_service.infrastructure.messaging.monitor import warnings
    monkeypatch.setenv('WRITE_SHARDS', 'a b c')
    monkeypatch.setenv('SPILL_DIR', str(tmp_path / 'spill'))
    monkeypatch.setenv('REPLAY_GLOBAL_LIMIT', '1000')
    monkeypatch.setenv('REPLAY_LANE_LIMIT', '25')
    monkeypatch.setenv('REPLAY_WINDOW', '1000')
    prepare_load_base(Path('data/synthetic/synthetic-cs.csv.gz'), tmp_path, rows=50)

    async def scenario():
        client = AsyncMongoClient(os.environ['TEST_MONGO_URL'], tz_aware=True)
        db = client['test_' + uuid4().hex]
        published = []

        async def send(queue, message):
            assert queue == 'corpus.store.' + message['lane']
            published.append(message)

        async def deliver(lane):
            while await store.dispatch(send, lane=lane):
                pass
            for message in [m for m in published if m['lane'] == lane]:
                published.remove(message)
                await store.complete({**message, 'inserted': len(message['documents']), 'duplicates': 0, 'rejected': 0})

        try:
            store = MongoReplayStore(db, tmp_path, ProductionLimits(30, 1000, 600))
            await store.initialize()
            store.routing = SimpleNamespace(current=AsyncMock(return_value=Routes((-2**62, 2**62), ('a', 'b', 'c'))))
            job = await store.create_job('load-cs', 0, 'defer')
            # Shard c is "down": nothing is dispatched or completed for it while a and b keep writing.
            for _ in range(200):
                if not await store.produce():
                    break
                await deliver('a')
                await deliver('b')
            state = await store.get_job(job['id'])
            levels = await store.pressure()
            assert state['produced'] == 600, state
            assert levels['c'].get('ready', 0) <= 25 and levels['c'].get('deferred', 0) > 0
            assert state['parked_docs'] == levels['c']['deferred']
            assert state['inserted'] == 600 - levels['c'].get('ready', 0) - levels['c']['deferred']
            assert any('відкладено' in alert for alert in warnings(store, levels))
            # Archive the waiting parts, then restore: what does not fit returns as deferred, not as an error.
            exported = await transfer(store, 'c', 'export')
            assert exported['documents'] > 0
            while (await transfer(store, 'c', 'export'))['documents']:
                pass
            while (await transfer(store, 'c', 'restore'))['documents']:
                pass
            assert not list((tmp_path / 'spill').glob('*.json'))  # restored copies are removed
            # Shard c returns: promotion keeps the lane within its limit until everything is delivered.
            for _ in range(100):
                await deliver('c')
                assert sum(v for k, v in (await store.pressure())['c'].items() if k not in ('deferred', 'parked')) <= 25
                if (await store.get_job(job['id']))['backlog'] == 0:
                    break
            state = await store.get_job(job['id'])
            assert state['checkpoint'] == state['produced'] == state['inserted'] == 600
            assert state['parked_docs'] == 0 and await store.pressure() == {'a': {}, 'b': {}, 'c': {}}
        finally:
            await client.drop_database(db.name)
            await client.close()
    asyncio.run(scenario())
