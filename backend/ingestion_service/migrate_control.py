"""One-time copy of the previous ingestion database to replay-rs while old writers are stopped.

Never modify the source. A durable destination marker and insert-only upserts make restart safe.
"""
import asyncio
import os
from pymongo import AsyncMongoClient, UpdateOne
from pymongo.write_concern import WriteConcern


async def migrate(source, target):
    marker = {'_id': 'control-migration-v1'}
    if await target.replay_control.find_one({**marker, 'complete': True}):
        return
    if not await target.replay_control.find_one(marker):
        if await target.replay_jobs.find_one({}) or await target.replay_batches.find_one({}):
            # A new deployment or a restored backup already has an independent history.
            if await source.replay_jobs.find_one({}):
                raise RuntimeError('Both stores contain jobs. Reconcile history before starting import.')
        await target.replay_control.update_one(marker, {'$setOnInsert': {'complete': False}}, upsert=True)
    for name in ('replay_jobs', 'replay_batches'):
        pending = []
        async for row in source[name].find({}):
            key = row.pop('_id')
            pending.append(UpdateOne({'_id': key}, {'$setOnInsert': row}, upsert=True))
            if len(pending) == 500:
                await target[name].bulk_write(pending)
                pending.clear()
        if pending:
            await target[name].bulk_write(pending)
    await target.replay_control.update_one(marker, {'$set': {'complete': True}})


async def main():
    source = AsyncMongoClient(os.environ['MONGO_URL'])
    target = AsyncMongoClient(os.environ['REPLAY_MONGO_URL'])
    try:
        await migrate(source.ingestion, target.get_database('ingestion', write_concern=WriteConcern('majority')))
    finally:
        await source.close()
        await target.close()


if __name__ == '__main__':
    asyncio.run(main())
