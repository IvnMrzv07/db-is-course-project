"""Run inside ingestion_api after imports finish; redeliver an existing batch/event."""
import asyncio
import json
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from ingestion_service.infrastructure.messaging.runtime_broker import Broker
from ingestion_service.runtime import build_store


async def main():
    mongo, store = await build_store()
    try:
        ingestion = mongo.get_database(os.environ.get('INGESTION_MONGO_DATABASE', 'ingestion'))
        assert await ingestion.replay_jobs.count_documents({'status': {'$in': ['running', 'paused']}}) == 0
        batch = await ingestion.replay_batches.find_one({'status': 'completed'}, sort=[('created_at', 1)])
        assert batch is not None, 'Complete an import while completed replay batches are still retained'
        payload = store.materialize(batch['payload'])
        receipt = await mongo.content.committed_batches.find_one({'_id': payload['batch_id']})
        assert receipt is not None, 'The selected completed batch has no corpus receipt'
        projection = {field: 1 for field in ('inserted', 'duplicates', 'rejected', 'checkpoint', 'status')}

        async def jobs():
            return await ingestion.replay_jobs.find({}, projection).sort('_id').to_list()

        before_jobs = await jobs()
        before_count = await mongo.content.source_documents.count_documents({})
        before_receipts = await mongo.content.committed_batches.count_documents({})
        broker = await Broker().connect()
        try:
            for _ in range(2):
                await broker.publish('corpus.store', payload)
                await broker.publish('corpus.completed', receipt['result'])
            url = urlsplit(os.environ['BROKER_URL'])
            async with httpx.AsyncClient(base_url=f'http://{url.hostname}:15672', auth=(url.username, url.password)) as client:
                for second in range(30):
                    await asyncio.sleep(1)
                    response = await client.get('/api/queues/%2F')
                    response.raise_for_status()
                    queues = response.json()
                    if second >= 6 and all(queue.get('messages', 1) == 0 for queue in queues):
                        break
                else:
                    raise AssertionError('RabbitMQ queues did not drain')
        finally:
            await broker.close()
        assert await mongo.content.source_documents.count_documents({}) == before_count
        assert await mongo.content.committed_batches.count_documents({}) == before_receipts
        assert await jobs() == before_jobs
        print(json.dumps({'verified_at': datetime.now(timezone.utc).isoformat(),
                          'stored_documents': before_count, 'redelivered_batch_id': payload['batch_id'],
                          'store_redeliveries': 2, 'completion_redeliveries': 2,
                          'document_receipt_and_job_counts_unchanged': True,
                          'queues': {q['name']: q['messages'] for q in queues}}, indent=2))
    finally:
        await mongo.close()


asyncio.run(main())
