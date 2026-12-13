"""Import drained replay history from newline-delimited JSON into the Ingestion namespace."""

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError
from pymongo.write_concern import WriteConcern


FIELDS = frozenset({
    'id', 'idempotency_key', 'request_hash', 'snapshot_id', 'snapshot_hash', 'total',
    'status', 'target_rate', 'validation_rejected', 'produced', 'inserted', 'duplicates',
    'rejected', 'checkpoint', 'next_at', 'created_at', 'updated_at', 'error',
})
STATUSES = frozenset({'paused', 'cancelled', 'failed', 'completed'})


def parse_job(row: dict) -> dict:
    missing = FIELDS.difference(row)
    if missing:
        raise ValueError(f'Missing job fields: {", ".join(sorted(missing))}')
    if row['status'] not in STATUSES:
        raise ValueError(f"Pause and drain job {row['id']} before exporting")
    if row['status'] == 'paused' and (
        row['produced'] != row['checkpoint'] or
        row['produced'] != row['inserted'] + row['duplicates'] + row['rejected']
    ):
        raise ValueError(f"Job {row['id']} still has unfinished batches")

    identifier = str(UUID(row['id']))
    job = {key: row[key] for key in FIELDS if key != 'id'}
    for key in ('next_at', 'created_at', 'updated_at'):
        value = datetime.fromisoformat(job[key])
        if value.tzinfo is None:
            raise ValueError(f'Missing time zone in {key} for {identifier}')
        value = value.astimezone(timezone.utc)
        job[key] = value.replace(microsecond=(value.microsecond // 1000) * 1000)
    return {'_id': identifier, **job}


def read_jobs(source: Path) -> list[dict]:
    with source.open(encoding='utf-8-sig') as rows:
        return [parse_job(json.loads(line)) for line in rows if line.strip()]


async def import_jobs(collection, jobs: list[dict]) -> dict:
    inserted = existing = 0
    for job in jobs:
        try:
            await collection.insert_one(job)
        except DuplicateKeyError:
            stored = await collection.find_one({'_id': job['_id']})
            if stored != job:
                raise ValueError(f"Different history already exists for {job['_id']}") from None
            existing += 1
        else:
            inserted += 1
    return {'imported': inserted, 'already_present': existing}


async def run(options) -> dict:
    jobs = read_jobs(options.source)
    if not options.apply:
        return {'valid': len(jobs), 'source': str(options.source)}
    async with AsyncMongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True) as client:
        database = client[os.environ.get('INGESTION_MONGO_DATABASE', 'ingestion')]
        collection = database.get_collection('replay_jobs', write_concern=WriteConcern('majority'))
        return await import_jobs(collection, jobs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--apply', action='store_true', help='insert into the initialized target database')
    options = parser.parse_args()
    try:
        result = asyncio.run(run(options))
    except (KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
