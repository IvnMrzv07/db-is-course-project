"""Park unsent batches. Keep ids and offsets in replay Mongo, validate the archive before releasing any space."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from uuid import uuid4

from pymongo.errors import PyMongoError
from pymongo.write_concern import WriteConcern

from contracts.shard_routes import destinations, ledger_name
from .replay_store import Conflict, active_levels, batch_size

log = logging.getLogger(__name__)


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


def discard_archive(store, entry):
    """Drop an archive copy once its documents are back in the outbox; a missing copy is already gone."""
    if entry['host'] == 'disk':
        archive_path(entry['key']).unlink(missing_ok=True)
        return None
    return shelf(store, entry['host']).delete_one({'_id': entry['key']})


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
    # Unsent parts are `ready` (inside the budgets) or `deferred` (waiting for room, already in `parked_docs`).
    states = ['parked'] if action == 'restore' else ['ready', 'deferred']
    selector = {'lane': lane, 'status': 'pending', 'outbox_state': {'$in': states}}
    candidates = await store.batches.find(selector).sort('created_at', 1).limit(100).to_list()
    moved = Counter()
    # Finish a page early on slow disks. Leave time for the last transaction
    # and remaining count before the endpoint's 12-second timeout.
    deadline = time.monotonic() + 6
    for i, row in enumerate(candidates):
        if i and time.monotonic() >= deadline:
            break
        n = batch_size(row)
        was_idle = row['outbox_state'] == 'deferred'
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
            current = dict(change)
            increment = {'parked_docs': n}
            if action == 'restore':
                await store.control.update_one({'_id': 'budget'}, {'$inc': {'revision': 1}}, upsert=True, session=session)
                active = active_levels(await store.pressure(session))
                job = await store.jobs.find_one({'_id': row['job_id']}, session=session)
                increment = {'parked_docs': -n}
                if (active[lane] + n > store.lane_limit or sum(active.values()) + n > store.global_limit or
                        store.view(job)['backlog'] - job.get('parked_docs', 0) + n > store.limits.max_outstanding):
                    # No room yet: keep the documents in the outbox as deferred; dispatch promotes them later.
                    current['outbox_state'] = 'deferred'
                    increment = {}
            elif was_idle:
                increment = {}  # a deferred part is already counted in parked_docs
            update_doc = {'$set': current}
            if action == 'restore':
                update_doc['$unset'] = {'archive': ''}
            result = await store.batches.update_one({'_id': row['_id'], 'status': 'pending', 'outbox_state': row['outbox_state']},
                                                    update_doc, session=session)
            if not result.modified_count:
                return False
            patch = {}
            if action == 'clear':
                increment = {'cancelled_docs': n, **({'parked_docs': -n} if was_idle else {})}
                patch = {'status': 'failed', 'error': 'Operator discarded unsubmitted batches'}
            await store.jobs.update_one({'_id': row['job_id']}, {'$inc': increment, '$set': patch}, session=session)
            return True

        applied = await store._transaction(update)
        if not applied and action in ('export', 'redistribute'):
            # The part changed meanwhile (dispatch claimed it): the copy just written is not referenced by anything.
            try:
                pending = discard_archive(store, entry)
                if pending is not None:
                    await pending
            except (OSError, PyMongoError):
                log.warning('Unreferenced archive copy %s on %s was not removed', entry['key'], entry['host'])
        if applied:
            moved[entry['host'] if action != 'clear' else 'discarded'] += n
            if action == 'restore':
                try:
                    pending = discard_archive(store, entry)
                    if pending is not None:
                        await pending
                except (OSError, PyMongoError):
                    log.warning('Archive copy %s on %s was not removed', entry['key'], entry['host'])
    return {'documents': sum(moved.values()), 'locations': dict(moved),
            'remaining_batches': await store.batches.count_documents(selector)}


async def sweep(store):
    """Remove archive copies (files in SPILL_DIR, overflow records) that no pending part references any more."""
    referenced = {row['archive']['key'] async for row in store.batches.find(
        {'status': 'pending', 'outbox_state': 'parked'}, projection={'archive.key': 1})}
    removed = Counter()
    directory = Path(os.getenv('SPILL_DIR', '/spill'))
    if directory.is_dir():
        for path in directory.glob('*.json'):
            if path.stem not in referenced:
                path.unlink(missing_ok=True)
                removed['disk'] += 1
    for lane in destinations():
        result = await shelf(store, lane).delete_many({'_id': {'$nin': list(referenced)}})
        removed[lane] += result.deleted_count
    return {'removed': dict(removed), 'kept': len(referenced)}
