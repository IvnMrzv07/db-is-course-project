"""Hierarchical live-log filtering, idle producer, worker logger and template migration planning (no DB needed)."""
import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone

import pytest

from content_service.infrastructure.database.corpus_repository import require_same_snapshot
from content_service.infrastructure.database.schema_migrations import (SchemaMigrator, load_target, migrated_fields,
                                                                       migration_update)
from contracts.live_logs import LiveLogFormatter, level_matches, read_logs
from ingestion_service import worker
from ingestion_service.infrastructure.database.replay_store import MongoReplayStore

NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def test_level_filter_selects_level_and_above(tmp_path):
    lines = []
    for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL):
        record = logging.LogRecord('content_service', level, __file__, 1, f'probe {level}', (), None)
        lines.append(LiveLogFormatter('content_api').format(record))
    (tmp_path / 'content_api.host.1.jsonl').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    assert {row['level'] for row in read_logs(tmp_path, None, 'WARNING', 'probe', 10)} == {'WARNING', 'ERROR', 'CRITICAL'}
    assert len(read_logs(tmp_path, None, 'DEBUG', 'probe', 10)) == 5
    assert len(read_logs(tmp_path, None, None, 'probe', 10)) == 5
    assert [row['level'] for row in read_logs(tmp_path, None, 'WARNING', 'probe', 10, exact=True)] == ['WARNING']
    assert not level_matches('unknown', 'INFO') and level_matches('INFO', '')


def test_idle_delay_backs_off_to_250_ms():
    delays, delay = [], 0.0
    for _ in range(7):
        delay = worker.next_idle_delay(delay)
        delays.append(delay)
    assert delays == [.01, .02, .04, .08, .16, .25, .25]


def test_worker_logs_through_named_service_logger():
    assert worker.log.name == 'ingestion_service.worker'
    source = open(worker.__file__, encoding='utf-8').read()
    assert 'logging.exception(' not in source and 'logging.error(' not in source


def test_idle_producer_opens_no_transaction():
    class Jobs:
        filters = []

        async def find_one(self, where, **options):
            self.filters.append((where, options))
            return None

    store = MongoReplayStore(None, '.')
    store.jobs = Jobs()

    async def no_transaction(operation):
        raise AssertionError('transaction opened without a due job')

    store._transaction = no_transaction
    assert asyncio.run(store.produce()) is False
    [(where, options)] = Jobs.filters
    assert where['status'] == 'running' and options['projection'] == {'_id': 1} and 'session' not in options


def test_migration_required_names_the_command():
    with pytest.raises(ValueError, match=r'migration required: python tools/ops/schema_migrate.py apply'):
        require_same_snapshot({'metadata': {'template_version': '1', 'snapshot_sha256': 'a'}},
                              {'metadata': {'template_version': '2', 'snapshot_sha256': 'a'}})


def prepared(template='3', text='new text'):
    return {'id': 'doc-1', 'title': 'new title', 'text': text,
            'metadata': {'template_version': template, 'snapshot_sha256': 'sha-new', 'team1': 'A'}}


def test_migration_rebases_unedited_and_keeps_operator_edits():
    stored = {'_id': 'doc-1', 'metadata': {'template_version': '2', 'snapshot_sha256': 'sha-old'}}
    changes = migrated_fields(stored, prepared(), NOW)
    assert changes['metadata']['template_version'] == '3' and changes['text'] == 'new text'
    assert changes['migrated_from'] == {'snapshot_sha256': 'sha-old', 'template_version': '2'}
    edited = migrated_fields({**stored, 'edited_at': NOW}, prepared(), NOW)
    assert 'text' not in edited and 'title' not in edited and edited['metadata']['team1'] == 'A'
    current = {'_id': 'doc-1', 'metadata': {'template_version': '3', 'snapshot_sha256': 'sha-new'}}
    assert migrated_fields(current, prepared(), NOW) is None and migration_update(current, prepared(), NOW) is None
    update = migration_update(stored, prepared(), NOW)
    assert update._filter == {'_id': 'doc-1', 'metadata.snapshot_sha256': 'sha-old', 'metadata.template_version': '2'}
    assert update._doc['$inc'] == {'version': 1}


class Cursor:
    def __init__(self, rows):
        self.rows = iter(rows)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.rows)
        except StopIteration:
            raise StopAsyncIteration


class Documents:
    def __init__(self, rows):
        self.rows = {row['_id']: row for row in rows}
        self.writes = []

    def find(self, where, projection):
        return Cursor([row for key, row in self.rows.items() if key in where['_id']['$in']])

    async def bulk_write(self, updates, ordered):
        self.writes.extend(updates)
        return type('Result', (), {'modified_count': len(updates)})()


class Migrations:
    def __init__(self):
        self.rows = {}

    async def find_one(self, where):
        return self.rows.get(where['_id'])

    async def update_one(self, where, change, upsert=False):
        row = self.rows.setdefault(where['_id'], dict(change.get('$setOnInsert', {})))
        row.update(change['$set'])


class Database:
    def __init__(self, rows):
        self.source_documents = Documents(rows)
        self.migrations = Migrations()

    def get_collection(self, name):
        assert name == 'schema_migrations'
        return self.migrations


def test_migration_is_recorded_and_not_repeated(tmp_path):
    jsonl = (json.dumps(prepared()) + '\n').encode()
    (tmp_path / 'kaggle-cs.jsonl').write_bytes(jsonl)
    (tmp_path / 'kaggle-cs.manifest.json').write_text(json.dumps({
        'snapshot_sha256': 'sha-new', 'template_version': '3', 'accepted': 1,
        'jsonl_sha256': hashlib.sha256(jsonl).hexdigest()}), encoding='utf-8')
    target = load_target(tmp_path, 'kaggle-cs')
    database = Database([{'_id': 'doc-1', 'metadata': {'template_version': '2', 'snapshot_sha256': 'sha-old'}}])
    migrator = SchemaMigrator(database)

    async def run():
        planned = await migrator.apply(target, dry_run=True)
        assert (planned['status'], planned['pending'], database.migrations.rows) == ('planned', 1, {})
        applied = await migrator.apply(target)
        assert (applied['status'], applied['modified']) == ('applied', 1)
        assert database.migrations.rows[target.migration_id]['template_version'] == '3'
        assert (await migrator.apply(target))['status'] == 'already-applied'
        assert len(database.source_documents.writes) == 1

    asyncio.run(run())
    with pytest.raises(ValueError, match='Unknown snapshot'):
        load_target(tmp_path, '../etc')
    (tmp_path / 'kaggle-cs.jsonl').write_bytes(jsonl + b'\n')
    with pytest.raises(ValueError, match='checksum mismatch'):
        load_target(tmp_path, 'kaggle-cs')
