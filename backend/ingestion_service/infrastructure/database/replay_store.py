"""Durable MongoDB replay and transactional outbox for the ingestion service."""
import asyncio
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4, uuid5, UUID
from datetime import datetime, timezone, timedelta

from beanie import init_beanie
from pymongo import ASCENDING, DESCENDING, IndexModel, ReturnDocument
from pymongo.errors import ConnectionFailure, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from ingestion_service.application.ports.replay_store import ReplayStoreUnavailable
from ingestion_service.infrastructure.database.models.replay_job_document import ReplayJobDocument
from ingestion_service.infrastructure.datasets.load_generator import load_snapshots

class Conflict(Exception):
    pass


class SnapshotChanged(Exception):
    """A staged reference points at input that is no longer available unchanged."""


@dataclass(frozen=True)
class ProductionLimits:
    """Batch size and how many documents of one job may be in flight (backpressure for slow or absent shards)."""

    batch_size: int = 500
    max_outstanding: int = 20_000
    load_documents: int = 20_000_000  # size of one `load-cs` job
    retention_days: int = 7

    def __post_init__(self):
        # Content rejects batches above 1,000 documents; job counters are 32-bit integers.
        if not 1 <= self.batch_size <= 1000 or self.max_outstanding < self.batch_size \
                or not 1 <= self.load_documents < 2**31 or self.retention_days < 1:
            raise ValueError('Invalid replay production limits')

    @classmethod
    def from_env(cls, env=os.environ):
        return cls(batch_size=int(env.get('REPLAY_BATCH_SIZE', cls.batch_size)),
                   max_outstanding=int(env.get('REPLAY_MAX_OUTSTANDING', cls.max_outstanding)),
                   load_documents=int(env.get('LOAD_DOCUMENTS', cls.load_documents)),
                   retention_days=int(env.get('REPLAY_RETENTION_DAYS', cls.retention_days)))

    def size_for(self, target_rate: int) -> int:
        """About ten batches per second for paced jobs; the full batch size at MAX (rate 0)."""
        return self.batch_size if target_rate == 0 else min(self.batch_size, max(1, target_rate // 10))

# Explicit allowlist of prepared snapshots; clients only choose among these IDs, never paths.
SNAPSHOTS = ('kaggle-cs', 'synthetic-cs')


def next_production(scheduled, now, documents, target_rate):
    """Schedule from the previous slot, not from now: otherwise the time spent staging each batch lowers the rate.
    A producer that fell behind catches up by at most one second."""
    if not target_rate:
        return now
    return max(scheduled, now - timedelta(seconds=1)) + timedelta(seconds=documents / target_rate)


class PreparedSnapshot:
    """Verified JSONL kept on disk; only line offsets stay in memory (~100k documents in total)."""

    def __init__(self, path, offsets):
        self.path, self.offsets = path, offsets

    def __len__(self):
        return len(self.offsets) - 1

    def __getitem__(self, window):
        start, stop, _ = window.indices(len(self))
        if start >= stop:
            return []
        with self.path.open('rb') as source:
            source.seek(self.offsets[start])
            return [json.loads(line) for line in source.read(self.offsets[stop] - self.offsets[start]).splitlines()]

    def window(self, job_id, job_created_at, start, end):
        return self[start:end]

    @classmethod
    def load(cls, path, manifest):
        digest, offsets = hashlib.sha256(), [0]
        with path.open('rb') as source:
            for line in source:
                digest.update(line)
                offsets.append(offsets[-1] + len(line))
        if digest.hexdigest() != manifest['jsonl_sha256']:
            raise ValueError('Prepared corpus checksum mismatch')
        snapshot = cls(path, offsets)
        if len(snapshot) != manifest['accepted']:
            raise ValueError('Prepared corpus count mismatch')
        return snapshot

ACTIVE_JOBS = ('running', 'paused')
INCOMPLETE_BATCHES = {'status': {'$in': ['pending', 'failed', 'cancelled']}}
CLAIMABLE_OUTBOX = {'outbox_state': {'$in': ['ready', 'claimed']}}
OUTBOX_ORDER = [('lease_until', ASCENDING), ('created_at', ASCENDING), ('_id', ASCENDING)]
CLAIM_DURATION = timedelta(seconds=30)
COMMIT_TIMEOUT_SECONDS = 20
TRANSIENT_MONGO_CODES = {
    6, 7, 89, 9001,            # Network or host unavailable.
    91, 11600, 11602,          # Shutdown or interruption during reconfiguration.
    133, 189, 10107, 13435, 13436,  # Read preference could not select a server or primary changed.
    50, 64, 202, 262,          # Read, write concern or network deadline expired.
    112, 246, 251, 290,        # Contention, unavailable snapshot or interrupted transaction.
    63, 150, 13388,            # Routing needs a refresh.
}
TRANSIENT_MONGO_LABELS = ('TransientTransactionError', 'UnknownTransactionCommitResult', 'RetryableWriteError')
log = logging.getLogger(__name__)


def mongo_temporarily_unavailable(error: PyMongoError) -> bool:
    return (isinstance(error, ConnectionFailure) or error.timeout
            or any(error.has_error_label(label) for label in TRANSIENT_MONGO_LABELS)
            or isinstance(error, OperationFailure) and error.code in TRANSIENT_MONGO_CODES)


class MongoReplayStore:
    def __init__(self, database, data_dir, limits=None):
        self.database = database
        self.data_dir = Path(data_dir)
        self.catalog = {}
        self.limits = limits or ProductionLimits()
        if database is not None:
            options = {'read_concern': ReadConcern('majority'), 'write_concern': WriteConcern('majority')}
            self.jobs = database.get_collection('replay_jobs', **options)
            self.batches = database.get_collection('replay_batches', **options)
            self.control = database.get_collection('replay_control', **options)

        # Beanie binds database settings to the class; each store gets its own binding.
        class BoundReplayJob(ReplayJobDocument):
            pass

        self.job_model = BoundReplayJob

    async def initialize(self, *, load_catalog=True):
        await self.jobs.create_indexes([
            IndexModel('idempotency_key', unique=True),
            IndexModel([('created_at', DESCENDING), ('_id', ASCENDING)], name='job_history'),
            IndexModel([('next_at', ASCENDING), ('_id', ASCENDING)], name='due_jobs',
                       partialFilterExpression={'status': 'running'}),
        ])
        await self.batches.create_indexes([
            IndexModel([('job_id', ASCENDING), ('start_offset', ASCENDING)], name='incomplete_checkpoint',
                       partialFilterExpression=INCOMPLETE_BATCHES),
            IndexModel(OUTBOX_ORDER, name='dispatch_due', partialFilterExpression=CLAIMABLE_OUTBOX),
            IndexModel('job_id', name='cancel_ready', partialFilterExpression={'outbox_state': 'ready'}),
            IndexModel('expires_at', expireAfterSeconds=0, name='completed_batch_retention',
                       partialFilterExpression={'status': 'completed', 'outbox_state': 'published'}),
        ])
        await self.control.update_one({'_id': 'jobs'}, {'$setOnInsert': {'revision': 0}}, upsert=True)
        await init_beanie(database=self.database, document_models=[self.job_model], skip_indexes=True)
        if not load_catalog:
            return
        for name in SNAPSHOTS:
            manifest_path = self.data_dir / f'{name}.manifest.json'
            if manifest_path.exists():
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                if manifest.get('snapshot_id', name) != name:
                    raise ValueError('Prepared manifest does not match its snapshot')
                self.catalog[name] = (manifest, PreparedSnapshot.load(self.data_dir / f'{name}.jsonl', manifest))
        self.catalog.update(load_snapshots(self.data_dir, self.limits.load_documents))

    async def _transaction(self, operation):
        async with asyncio.timeout(COMMIT_TIMEOUT_SECONDS):
            async with self.database.client.start_session() as session:
                return await session.with_transaction(operation, read_concern=ReadConcern('snapshot'),
                                                      write_concern=WriteConcern('majority'))

    async def _lock_job_creation(self, session):
        # Updating the same singleton fences history deletion against new jobs, including concurrent starts.
        await self.control.update_one({'_id': 'jobs'}, {'$inc': {'revision': 1}}, session=session)

    async def snapshots(self):
        return [{'id': name, 'documents': manifest['accepted'], 'validation_rejected': manifest['rejected'],
                 'is_synthetic': bool(manifest.get('is_synthetic', False))}
                for name, (manifest, _) in self.catalog.items()]

    @staticmethod
    def view(row):
        if row is None:
            return None
        result = dict(row)
        result['id'] = result.pop('_id')
        result['attempted'] = result['produced']
        result['backlog'] = result['produced'] - result['inserted'] - result['duplicates'] - result['rejected']
        for name in ('created_at', 'updated_at', 'next_at'):
            result[name] = result[name].isoformat()
        return result

    async def create_job(self, snapshot_id, rate, key):
        if snapshot_id not in self.catalog:
            raise ValueError('Unknown prepared snapshot')
        manifest, records = self.catalog[snapshot_id]
        snapshot_hash = manifest['jsonl_sha256']
        request_hash = hashlib.sha256(f'{snapshot_id}:{snapshot_hash}:{rate}'.encode()).hexdigest()
        job_id = str(uuid4())

        async def create(session):
            await self._lock_job_creation(session)
            existing = await self.jobs.find_one({'idempotency_key': key}, session=session)
            if existing:
                if existing['request_hash'] != request_hash:
                    raise Conflict('Idempotency key already used with different parameters')
                return existing
            now = datetime.now(timezone.utc)
            job = {
                '_id': job_id, 'idempotency_key': key, 'request_hash': request_hash, 'snapshot_id': snapshot_id,
                'snapshot_hash': snapshot_hash, 'total': len(records), 'status': 'running' if records else 'completed',
                'target_rate': rate, 'validation_rejected': manifest['rejected'], 'produced': 0, 'inserted': 0,
                'duplicates': 0, 'rejected': 0, 'checkpoint': 0, 'next_at': now, 'created_at': now,
                'updated_at': now, 'error': None,
            }
            await self.jobs.insert_one(job, session=session)
            return await self.jobs.find_one({'_id': job_id}, session=session)

        return self.view(await self._transaction(create))

    async def get_job(self, job_id):
        job = await self.job_model.find_one({'_id': str(UUID(str(job_id)))})
        return self.view(job.as_row() if job is not None else None)

    async def list_jobs(self, page, page_size):
        # Served by the `job_history` index (created_at desc, _id asc).
        rows = await self.job_model.find_all(sort=[('created_at', DESCENDING), ('_id', ASCENDING)],
                                             skip=(page - 1) * page_size, limit=page_size).to_list()
        return {'items': [self.view(row.as_row()) for row in rows], 'total': await self.job_model.count()}

    async def change_job(self, job_id, action, rate=None):
        job_id = str(UUID(str(job_id)))

        async def change(session):
            row = await self.jobs.find_one({'_id': job_id}, session=session)
            if not row:
                raise LookupError('Job not found')
            if row['status'] not in ACTIVE_JOBS:
                raise Conflict('Completed or failed job cannot be changed; start a new replay to retry')
            if (action == 'pause' and row['status'] != 'running') or (action == 'resume' and row['status'] != 'paused'):
                raise Conflict('Invalid state transition')
            state = row['status'] if action == 'rate' else {'pause': 'paused', 'resume': 'running'}[action]
            now = datetime.now(timezone.utc)
            return await self.jobs.find_one_and_update(
                {'_id': job_id},
                {'$set': {'status': state, 'target_rate': rate if action == 'rate' else row['target_rate'],
                          'next_at': now, 'updated_at': now}},
                return_document=ReturnDocument.AFTER, session=session)

        return self.view(await self._transaction(change))

    async def cancel_job(self, job_id):
        """Cancel items still ready to send while already claimed batches may finish."""
        job_id = str(UUID(str(job_id)))

        async def cancel(session):
            row = await self.jobs.find_one({'_id': job_id}, session=session)
            if not row:
                raise LookupError('Job not found')
            if row['status'] not in ACTIVE_JOBS:
                raise Conflict('Only a running or paused job can be cancelled')
            updated = await self.jobs.find_one_and_update(
                {'_id': job_id}, {'$set': {'status': 'cancelled', 'updated_at': datetime.now(timezone.utc)}},
                return_document=ReturnDocument.AFTER, session=session)
            await self.batches.update_many(
                {'job_id': job_id, 'outbox_state': 'ready', 'status': 'pending'},
                {'$set': {'outbox_state': 'cancelled', 'status': 'cancelled'}, '$unset': {'lease_until': ''}},
                session=session)
            return updated

        return self.view(await self._transaction(cancel))

    async def purge_jobs(self):
        """Delete replay history when no active job can stage a batch."""
        async def purge(session):
            await self._lock_job_creation(session)
            active = await self.job_model.find({'status': {'$in': list(ACTIVE_JOBS)}}, session=session).count()
            if active:
                raise Conflict(f'{active} active job(s): cancel them first')
            await self.batches.delete_many({}, session=session)
            return (await self.job_model.find_all(session=session).delete(session=session)).deleted_count

        return await self._transaction(purge)

    def _due_job_filter(self, now):
        return {'status': 'running', 'next_at': {'$lte': now},
                '$expr': {'$and': [{'$lt': ['$produced', '$total']},
                                   {'$lt': [{'$subtract': ['$produced', {'$add': ['$inserted', '$duplicates', '$rejected']}]},
                                            self.limits.max_outstanding]}]}}

    async def has_due_job(self):
        """Light read outside a transaction (served by the partial `due_jobs` index)."""
        return await self.jobs.find_one(self._due_job_filter(datetime.now(timezone.utc)), projection={'_id': 1},
                                        sort=[('next_at', ASCENDING), ('_id', ASCENDING)]) is not None

    async def produce(self):
        # An idle worker used to open a majority transaction every 10 ms only to find no job. The
        # transaction (and its snapshot read) now starts only when a due job is visible; it re-checks inside.
        if not await self.has_due_job():
            return False

        async def stage(session):
            now = datetime.now(timezone.utc)
            job = await self.jobs.find_one(self._due_job_filter(now),
                                           sort=[('next_at', ASCENDING), ('_id', ASCENDING)], session=session)
            if job is None:
                return None
            job_id = job['_id']
            if self._records(job['snapshot_id'], job['snapshot_hash']) is None:
                await self.jobs.update_one({'_id': job_id},
                                           {'$set': {'status': 'failed', 'error': 'Snapshot changed', 'updated_at': now}},
                                           session=session)
                return None
            start = job['produced']
            end = min(job['total'], start + self.limits.size_for(job['target_rate']))
            batch_id = str(uuid5(UUID(job_id), str(start)))
            # Immutable snapshot references keep the outbox small even when the volume reaches many GB.
            reference = {
                'schema_version': 2, 'batch_id': batch_id, 'job_id': job_id, 'prepared_at': job['created_at'].isoformat(),
                'snapshot_id': job['snapshot_id'], 'snapshot_hash': job['snapshot_hash'], 'start': start, 'end': end,
            }
            await self.jobs.update_one(
                {'_id': job_id}, {'$set': {'produced': end, 'updated_at': now,
                                          'next_at': next_production(job['next_at'], now, end - start, job['target_rate'])}},
                session=session)
            await self.batches.insert_one(
                {'_id': batch_id, 'job_id': job_id, 'start_offset': start, 'end_offset': end, 'created_at': now,
                 'status': 'pending', 'outbox_state': 'ready', 'lease_until': now, 'payload': reference},
                session=session)
            return job_id, batch_id, end

        staged = await self._transaction(stage)
        if staged is None:
            return False
        log.debug('Staged job=%s batch=%s end=%s', *staged)
        return True

    def _records(self, snapshot_id, snapshot_hash):
        manifest, records = self.catalog.get(snapshot_id, (None, None))
        return records if manifest and manifest['jsonl_sha256'] == snapshot_hash else None

    def materialize(self, payload):
        """Build the Content message from a staged reference or accept a legacy full payload."""
        if 'documents' in payload:
            return payload
        records = self._records(payload['snapshot_id'], payload['snapshot_hash'])
        if records is None:
            raise SnapshotChanged(payload['snapshot_id'])
        documents = records.window(UUID(payload['job_id']), datetime.fromisoformat(payload['prepared_at']),
                                   payload['start'], payload['end'])
        if len(documents) != payload['end'] - payload['start']:
            raise SnapshotChanged(payload['snapshot_id'])
        return {'schema_version': 1, 'batch_id': payload['batch_id'], 'job_id': payload['job_id'],
                'checkpoint': payload['end'], 'prepared_at': payload['prepared_at'], 'documents': documents}

    async def _fail_dispatch(self, row, own_claim):
        async def fail(session):
            changed = await self.batches.update_one(
                {**own_claim, 'status': 'pending'},
                {'$set': {'outbox_state': 'cancelled', 'status': 'failed'}, '$unset': {'lease_token': '', 'lease_until': ''}},
                session=session)
            if changed.modified_count:
                await self.jobs.update_one(
                    {'_id': row['job_id'], 'status': {'$in': list(ACTIVE_JOBS)}},
                    {'$set': {'status': 'failed', 'error': 'Snapshot changed', 'updated_at': datetime.now(timezone.utc)}},
                    session=session)

        await self._transaction(fail)

    async def dispatch(self, publish, limit=20):
        """Claim durably before publishing, then mark confirmed delivery; crash recovery may redeliver."""
        processed = 0
        for _ in range(limit):
            now = datetime.now(timezone.utc)
            token = uuid4().hex
            row = await self.batches.find_one_and_update(
                {**CLAIMABLE_OUTBOX, 'lease_until': {'$lte': now}},
                {'$set': {'outbox_state': 'claimed', 'lease_token': token, 'lease_until': now + CLAIM_DURATION}},
                sort=OUTBOX_ORDER, return_document=ReturnDocument.AFTER)
            if row is None:
                break
            own_claim = {'_id': row['_id'], 'outbox_state': 'claimed', 'lease_token': token}
            try:
                message = self.materialize(row['payload'])
            except SnapshotChanged:
                await self._fail_dispatch(row, own_claim)
            else:
                try:
                    await publish('corpus.store', message)
                except Exception:
                    # It is unknown whether the broker accepted the message, so cancellation still cannot drop it.
                    await self.batches.update_one(own_claim, {'$set': {'lease_until': datetime.now(timezone.utc)}})
                    raise
                await self.batches.update_one(
                    own_claim, {'$set': {'outbox_state': 'published'}, '$unset': {'lease_token': '', 'lease_until': ''}})
            processed += 1
        return processed

    async def complete(self, result):
        job_id, batch_id = str(UUID(result['job_id'])), str(UUID(result['batch_id']))

        async def complete_batch(session):
            job = await self.jobs.find_one({'_id': job_id}, session=session)
            batch = await self.batches.find_one({'_id': batch_id, 'job_id': job_id}, session=session)
            if job is None or batch is None:
                raise ValueError('Unknown completion batch')
            if batch['status'] != 'pending':
                return None

            now = datetime.now(timezone.utc)
            # Completion itself proves broker delivery, even if the dispatcher crashed before recording its confirm.
            sent_update = {'outbox_state': 'published'}
            clear_lease = {'$unset': {'lease_token': '', 'lease_until': ''}}
            if result.get('error'):
                await self.batches.update_one({'_id': batch_id},
                                              {'$set': {**sent_update, 'status': 'failed'}, **clear_lease}, session=session)
                if job['status'] in ACTIVE_JOBS:
                    await self.jobs.update_one(
                        {'_id': job_id}, {'$set': {'status': 'failed', 'error': result['error'][:1000], 'updated_at': now}},
                        session=session)
                return None

            counts = {key: result[key] for key in ('inserted', 'duplicates', 'rejected')}
            if (any(type(value) is not int or value < 0 for value in counts.values())
                    or sum(counts.values()) != batch['end_offset'] - batch['start_offset']
                    or result['checkpoint'] != batch['end_offset']):
                raise ValueError('Invalid completion counts')
            await self.batches.update_one(
                {'_id': batch_id}, {'$set': {**sent_update, 'status': 'completed',
                                            'expires_at': now + timedelta(days=self.limits.retention_days)}, **clear_lease},
                session=session)
            outstanding = await self.batches.find_one(
                {'job_id': job_id, **INCOMPLETE_BATCHES}, projection={'start_offset': 1},
                sort=[('start_offset', ASCENDING)], session=session)
            checkpoint = job['produced'] if outstanding is None else outstanding['start_offset']
            status = 'completed' if checkpoint == job['total'] and job['status'] in ACTIVE_JOBS else job['status']
            await self.jobs.update_one(
                {'_id': job_id}, {'$inc': counts, '$set': {'checkpoint': checkpoint, 'status': status, 'updated_at': now}},
                session=session)
            return checkpoint, status

        try:
            state = await self._transaction(complete_batch)
        except TimeoutError as exc:
            raise ReplayStoreUnavailable(f'No replay commit within {COMMIT_TIMEOUT_SECONDS} s') from exc
        except PyMongoError as exc:
            if mongo_temporarily_unavailable(exc):
                raise ReplayStoreUnavailable(f'{type(exc).__name__}: {str(exc)[:200]}') from exc
            raise
        if state is not None:
            log.info('Completed batch=%s job=%s checkpoint=%s status=%s', batch_id, job_id, *state)
