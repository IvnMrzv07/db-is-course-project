"""Versioned template migrations of the Content document store (collection `schema_migrations`).

Run after `prepare_corpus` produced a snapshot with a new `template_version` (or new source checksum) and a
replay stops with "migration required":

    python tools/ops/schema_migrate.py status
    python tools/ops/schema_migrate.py plan  --snapshot kaggle-cs     # dry run: how many documents change
    python tools/ops/schema_migrate.py apply --snapshot kaggle-cs
    python -m content_service.reindex                                  # cs-sharded: refresh the search index

Environment: MONGO_URL (required), CORPUS_DIR (default data/prepared), CONTENT_MONGO_DATABASE (default content).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend'))

from pymongo import AsyncMongoClient  # noqa: E402

from content_service.infrastructure.database.schema_migrations import SNAPSHOTS, SchemaMigrator, load_target  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--mongo-url', default=os.environ.get('MONGO_URL'))
    parser.add_argument('--database', default=os.environ.get('CONTENT_MONGO_DATABASE', 'content'))
    parser.add_argument('--corpus-dir', type=Path, default=Path(os.environ.get('CORPUS_DIR', 'data/prepared')))
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status', help='documents per template_version and the migration log')
    for name, text in (('plan', 'count documents that would change'), ('apply', 'migrate stored documents')):
        commands.add_parser(name, help=text).add_argument('--snapshot', required=True, choices=SNAPSHOTS)
    return parser


async def run(args) -> dict:
    client = AsyncMongoClient(args.mongo_url, serverSelectionTimeoutMS=5000, tz_aware=True)
    try:
        migrator = SchemaMigrator(client.get_database(args.database))
        if args.command == 'status':
            return await migrator.status()
        return await migrator.apply(load_target(args.corpus_dir, args.snapshot), dry_run=args.command == 'plan')
    finally:
        await client.close()


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not args.mongo_url:
        print('MONGO_URL or --mongo-url is required', file=sys.stderr)
        return 2
    print(json.dumps(asyncio.run(run(args)), ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
