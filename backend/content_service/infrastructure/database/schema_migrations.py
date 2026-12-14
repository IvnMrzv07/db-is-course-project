"""Versioned migrations of stored corpus documents when a prepared snapshot changes its `template_version`.

Content refuses a batch whose documents already exist with another `snapshot_sha256`/`template_version`
(`require_same_snapshot`). A migration rebases the stored documents of one snapshot onto its newly prepared
JSONL: metadata (and, unless an operator edited the document, title and text) are replaced and `version` is
incremented, so the edit form and the search index see a new revision. Every run is recorded in
`schema_migrations`; a finished migration is not repeated, an interrupted one is resumed.

Updates are idempotent: each one matches the old snapshot fields, so a document is migrated at most once and
a concurrent edit or replay can never be overwritten by a stale value.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from pymongo import UpdateOne

from content_service.infrastructure.database.corpus_repository import SNAPSHOT_FIELDS

MIGRATIONS = 'schema_migrations'
SNAPSHOTS = ('kaggle-cs', 'synthetic-cs')
CHUNK = 500


@dataclass(frozen=True)
class PreparedTarget:
    """A verified prepared snapshot: the state stored documents are migrated to."""

    snapshot_id: str
    template_version: str
    snapshot_sha256: str
    jsonl_sha256: str
    documents: int
    path: Path

    @property
    def migration_id(self) -> str:
        return f'template:{self.snapshot_id}:{self.template_version}:{self.snapshot_sha256[:12]}'

    def chunks(self, size: int = CHUNK) -> Iterator[list[dict]]:
        chunk: list[dict] = []
        with self.path.open('r', encoding='utf-8') as source:
            for line in source:
                chunk.append(json.loads(line))
                if len(chunk) == size:
                    yield chunk
                    chunk = []
        if chunk:
            yield chunk


def load_target(corpus_dir: Path, snapshot_id: str) -> PreparedTarget:
    if snapshot_id not in SNAPSHOTS:
        raise ValueError(f'Unknown snapshot {snapshot_id!r}; expected one of {", ".join(SNAPSHOTS)}')
    manifest = json.loads((corpus_dir / f'{snapshot_id}.manifest.json').read_text(encoding='utf-8'))
    path = corpus_dir / f'{snapshot_id}.jsonl'
    with path.open('rb') as source:
        if hashlib.file_digest(source, 'sha256').hexdigest() != manifest['jsonl_sha256']:
            raise ValueError('Prepared corpus checksum mismatch: run prepare_corpus again')
    return PreparedTarget(snapshot_id, str(manifest['template_version']), manifest['snapshot_sha256'],
                          manifest['jsonl_sha256'], int(manifest['accepted']), path)


def migrated_fields(stored: dict, prepared: dict, now: datetime) -> dict | None:
    """`$set` for one stored document, or None when it already matches the prepared snapshot."""
    known, target = stored.get('metadata') or {}, prepared['metadata']
    if all(known.get(field) == target.get(field) for field in SNAPSHOT_FIELDS):
        return None
    changes = {'metadata': target, 'migrated_at': now,
               'migrated_from': {field: known.get(field) for field in SNAPSHOT_FIELDS}}
    if not stored.get('edited_at'):  # an operator's edit is kept; only its metadata follows the template
        changes.update(title=prepared['title'], text=prepared['text'])
    return changes


def migration_update(stored: dict, prepared: dict, now: datetime) -> UpdateOne | None:
    changes = migrated_fields(stored, prepared, now)
    if changes is None:
        return None
    known = stored.get('metadata') or {}
    guard = {f'metadata.{field}': known.get(field) for field in SNAPSHOT_FIELDS}
    return UpdateOne({'_id': stored['_id'], **guard}, {'$set': changes, '$inc': {'version': 1}})


class SchemaMigrator:
    def __init__(self, database):
        self.db = database
        self.documents = database.source_documents
        self.migrations = database.get_collection(MIGRATIONS)

    async def status(self) -> dict:
        rows = await (await self.documents.aggregate([
            {'$match': {'corpus_scope': {'$in': list(SNAPSHOTS)}}},
            {'$group': {'_id': {'scope': '$corpus_scope', 'template_version': '$metadata.template_version'},
                        'documents': {'$sum': 1}}},
            {'$sort': {'_id.scope': 1, '_id.template_version': 1}}])).to_list()
        applied = await self.migrations.find({}, sort=[('started_at', 1)]).to_list()
        return {'templates': [{**row['_id'], 'documents': row['documents']} for row in rows],
                'migrations': [{**{k: v for k, v in row.items() if k != '_id'}, 'id': row['_id']} for row in applied]}

    async def apply(self, target: PreparedTarget, *, dry_run: bool = False) -> dict:
        record = await self.migrations.find_one({'_id': target.migration_id})
        if record and record.get('status') == 'applied':
            return {'id': target.migration_id, 'status': 'already-applied', 'modified': 0, 'pending': 0}
        now = datetime.now(timezone.utc)
        if not dry_run:
            await self.migrations.update_one({'_id': target.migration_id}, {
                '$set': {'status': 'running', 'snapshot_id': target.snapshot_id,
                         'template_version': target.template_version, 'snapshot_sha256': target.snapshot_sha256,
                         'jsonl_sha256': target.jsonl_sha256},
                '$setOnInsert': {'started_at': now}}, upsert=True)
        scanned = pending = modified = 0
        for chunk in target.chunks():
            prepared = {row['id']: row for row in chunk}
            projection = {**{f'metadata.{field}': 1 for field in SNAPSHOT_FIELDS}, 'edited_at': 1}
            updates = []
            async for stored in self.documents.find({'_id': {'$in': list(prepared)}}, projection):
                update = migration_update(stored, prepared[stored['_id']], now)
                if update is not None:
                    updates.append(update)
            scanned += len(chunk)
            pending += len(updates)
            if updates and not dry_run:
                modified += (await self.documents.bulk_write(updates, ordered=False)).modified_count
        if scanned != target.documents:
            raise ValueError('Prepared corpus count mismatch')
        result = {'id': target.migration_id, 'status': 'planned' if dry_run else 'applied',
                  'scanned': scanned, 'pending': pending, 'modified': modified}
        if not dry_run:
            await self.migrations.update_one({'_id': target.migration_id}, {'$set': {
                'status': 'applied', 'applied_at': datetime.now(timezone.utc),
                'scanned': scanned, 'modified': modified}})
        return result
