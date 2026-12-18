"""Park unsent batches. Keep ids and offsets in replay Mongo, validate the archive before releasing any space."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
import time
from pathlib import Path
from uuid import uuid4

from pymongo.write_concern import WriteConcern

from contracts.shard_routes import destinations, ledger_name
from .replay_store import Conflict, batch_size


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(message):
    return json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode()


def archive_path(key):
    return Path(os.getenv('SPILL_DIR', '/spill')) / (key + '.json')


def write_file(key, raw):
    target = archive_path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb') as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    if digest(target.read_bytes()) != digest(raw):
        raise OSError('Archive verification failed')


def shelf(store, lane):
    return store.routing.router[ledger_name(lane)].get_collection(
        'overflow', write_concern=WriteConcern('majority', wtimeout=4000))


async def read_back(store, entry):
    if entry['host'] == 'disk':
        raw = await asyncio.to_thread(archive_path(entry['key']).read_bytes)
    else:
        record = await shelf(store, entry['host']).find_one({'_id': entry['key']})
        if not record:
            raise Conflict('Missing overflow record')
        raw = record['data']
    if digest(raw) != entry['sha256']:
        raise Conflict('Invalid overflow checksum')
    return json.loads(raw)


async def transfer(store, lane, action, confirmation=''):
    if lane not in destinations() or action not in ('export', 'redistribute', 'restore', 'clear'):
        raise ValueError('Invalid destination or action')
    if action == 'clear' and confirmation != 'CLEAR ' + lane:
        raise Conflict('Type CLEAR followed by the exact shard name')
    targets = [s for s in destinations() if s != lane]
    if action == 'redistribute' and not targets:
        raise Conflict('No alternative shard')
    # Never clear a claimed or published delivery. A lost confirm could still mean a committed write.
    state = 'parked' if action == 'restore' else 'ready'
    selector = {'lane': lane, 'status': 'pending', 'outbox_state': state}
    candidates = await store.batches.find(selector).sort('created_at', 1).limit(100).to_list()
    moved = Counter()
    # Finish a page early on slow disks. Leave time for the last transaction
    # and remaining count before the endpoint's 12-second timeout.
    deadline = time.monotonic() + 6
    for i, row in enumerate(candidates):
        if i and time.monotonic() >= deadline:
            break
        n = batch_size(row)
        change = {}
        if action in ('export', 'redistribute'):
            raw = encode(store.materialize(row['payload']))
            key = uuid4().hex
            host = 'disk' if action == 'export' else targets[i % len(targets)]
            entry = {'host': host, 'key': key, 'sha256': digest(raw)}
            if host == 'disk':
                await asyncio.to_thread(write_file, key, raw)
            else:
                await shelf(store, host).insert_one({'_id': key, 'data': raw})
                await read_back(store, entry)
            change = {'outbox_state': 'parked', 'archive': entry}
        elif action == 'restore':
            entry = row['archive']
            message = await read_back(store, entry)
            if message['batch_id'] != row['_id'] or message['lane'] != lane or len(message['documents']) != n:
                raise Conflict('Archive identity mismatch')
            change = {'outbox_state': 'ready', 'lease_until': datetime.now(timezone.utc), 'payload': message}
        else:
            change = {'outbox_state': 'cancelled', 'status': 'cancelled'}

        async def update(session):
            if action == 'restore':
                await store.control.update_one({'_id': 'budget'}, {'$inc': {'revision': 1}}, upsert=True, session=session)
                levels = await store.pressure(session)
                active = {k: sum(v for s, v in counts.items() if s != 'parked') for k, counts in levels.items()}
                job = await store.jobs.find_one({'_id': row['job_id']}, session=session)
                if (active[lane] + n > store.lane_limit or sum(active.values()) + n > store.global_limit or
                        store.view(job)['backlog'] - job.get('parked_docs', 0) + n > store.limits.max_outstanding):
                    return False
            result = await store.batches.update_one({**selector, '_id': row['_id']}, {'$set': change}, session=session)
            if not result.modified_count:
                return False
            increment = {'parked_docs': -n if action == 'restore' else n}
            patch = {}
            if action == 'clear':
                increment = {'cancelled_docs': n}
                patch = {'status': 'failed', 'error': 'Operator discarded unsubmitted batches'}
            await store.jobs.update_one({'_id': row['job_id']}, {'$inc': increment, '$set': patch}, session=session)
            return True

        if await store._transaction(update):
            moved[entry['host'] if action != 'clear' else 'discarded'] += n
    return {'documents': sum(moved.values()), 'locations': dict(moved),
            'remaining_batches': await store.batches.count_documents(selector)}
