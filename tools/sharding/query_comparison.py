"""Measure indexed reads routed to one shard or broadcast to all shards."""

import argparse
import json
import os
import random
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from tools.load.metrics import percentile

COLLECTION = 'source_documents'
QUERY_TYPES = ('targeted', 'scatter')


def find_command(document_id, query_type):
    # The exact ID wins the ascending range too. Both reads use the same index and return the same payload.
    condition = document_id if query_type == 'targeted' else {'$gte': document_id}
    return {
        'find': COLLECTION, 'filter': {'_id': condition}, 'hint': '_id_',
        'projection': {'_id': 1}, 'sort': {'_id': 1}, 'limit': 1,
        'singleBatch': True, 'maxTimeMS': 5000,
    }


def plan(database, document_id, query_type):
    explained = database.command({'explain': find_command(document_id, query_type), 'verbosity': 'executionStats'})
    winning = explained['queryPlanner']['winningPlan']
    stats = explained['executionStats']
    return {
        'stage': winning['stage'],
        'shards': sorted(shard['shardName'] for shard in winning.get('shards', [])),
        'returned': stats['nReturned'],
        'keys_examined': stats['totalKeysExamined'],
        'docs_examined': stats['totalDocsExamined'],
        'per_shard': {shard['shardName']: {
            'keys_examined': shard['totalKeysExamined'],
            'docs_examined': shard['totalDocsExamined'],
        } for shard in stats['executionStages'].get('shards', [])},
    }


def measure_pair(database, document_id, index, timings):
    # Alternate order so neither shape always benefits from running immediately after the other.
    order = QUERY_TYPES if index % 2 == 0 else reversed(QUERY_TYPES)
    for name in order:
        command = find_command(document_id, name)
        started = perf_counter_ns()
        cursor = database.command(command)['cursor']
        elapsed_ms = (perf_counter_ns() - started) / 1_000_000
        if cursor['firstBatch'] != [{'_id': document_id}] or cursor.get('partialResultsReturned'):
            raise ValueError(f'{name} query did not return exactly the requested document')
        timings[name].append(elapsed_ms)


def compare(client, args):
    if client.admin.command('hello').get('msg') != 'isdbgrid':
        raise ValueError('Connect to mongos to measure shard routing')
    shards = sorted(shard['_id'] for shard in client.admin.command('listShards')['shards'])
    if len(shards) != args.expected_shards:
        raise ValueError(f'Expected {args.expected_shards} shards, found {len(shards)}')

    database = client.content
    corpus_filter = {'corpus_scope': args.scope} if args.scope else {}
    cursor = database[COLLECTION].find(corpus_filter, {'_id': 1}, max_time_ms=5000)
    document_ids = [row['_id'] for row in cursor.sort('_id', 1).limit(args.ids)]
    if not document_ids:
        raise ValueError('The selected corpus is empty. Ingest documents before running the comparison')
    random.Random(42).shuffle(document_ids)

    plans = {name: [] for name in QUERY_TYPES}
    for document_id in document_ids[:12]:
        targeted = plan(database, document_id, 'targeted')
        scatter = plan(database, document_id, 'scatter')
        if targeted['returned'] != 1 or len(targeted['shards']) != 1 or targeted['shards'][0] not in shards:
            raise ValueError(f'The targeted query did not return one result from one known shard: {targeted}')
        # With a per-shard limit of one, mongos explain may count each candidate before the final merge.
        if not 1 <= scatter['returned'] <= len(shards) or scatter['shards'] != shards:
            raise ValueError(f'The scatter plan did not fan out as expected: {scatter}')
        plans['targeted'].append(targeted)
        plans['scatter'].append(scatter)

    timings = {name: [] for name in QUERY_TYPES}
    for index in range(args.warmup):
        measure_pair(database, document_ids[index % len(document_ids)], index, timings)
    timings = {name: [] for name in QUERY_TYPES}
    for index in range(args.samples):
        measure_pair(database, document_ids[index % len(document_ids)], index, timings)

    return {
        'collected_at': datetime.now(timezone.utc).isoformat(),
        'mongodb_version': client.server_info()['version'],
        'namespace': f'{database.name}.{COLLECTION}',
        'shards': shards,
        'sample_scope': args.scope,
        'condition': args.label,
        'ids_selected': len(document_ids),
        'ids_measured': min(args.samples, len(document_ids)),
        'sample_ids_sha256': sha256(json.dumps(document_ids, default=str).encode('utf-8')).hexdigest(),
        'warmup_pairs': args.warmup,
        'latency_ms': {name: {
            'samples': len(values), 'p50': round(median(values), 4),
            'p95': round(percentile(values, .95), 4), 'p99': round(percentile(values, .99), 4),
            'max': round(max(values), 4),
        } for name, values in timings.items()},
        'plans': plans,
        'samples_ms': {name: [round(value, 4) for value in values] for name, values in timings.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=150, help='timed query pairs')
    parser.add_argument('--warmup', type=int, default=20, help='untimed query pairs')
    parser.add_argument('--ids', type=int, default=64, help='maximum corpus IDs selected')
    parser.add_argument('--scope', help='select IDs from a specific corpus scope')
    parser.add_argument('--expected-shards', type=int, default=3)
    parser.add_argument('--label', help='workload context, such as idle or writing')
    parser.add_argument('--out', type=Path, help='write JSON here as well as to stdout')
    args = parser.parse_args()
    if args.samples < 1 or args.ids < 1 or args.warmup < 0 or args.expected_shards < 2:
        parser.error('samples and ids must be positive, warmup nonnegative and expected-shards at least 2')

    try:
        with MongoClient(os.environ.get('MONGO_URL', 'mongodb://mongos:27017/'), timeoutMS=8000) as client:
            result = compare(client, args)
    except (PyMongoError, ValueError) as error:
        parser.exit(1, f'Query comparison failed: {error}\n')
    output = json.dumps(result, indent=2) + '\n'
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(output, encoding='utf-8')
    print(output, end='')


if __name__ == '__main__':
    main()
