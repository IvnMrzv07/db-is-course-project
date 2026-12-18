"""Профіль вузьких місць живого стенда `cs-sharded-replicated` (Крок 10, Етап 14).

Кожен шар вимірюється окремо і всередині мережі Docker (`docker exec -i <контейнер> python -`), тому переадресація
портів Windows → WSL не потрапляє в результат. Підкоманди:

    python tools/load/bottlenecks.py redis      --out DIR   # redis-benchmark (loopback і мережа) + redis-py GET
    python tools/load/bottlenecks.py generator  --out DIR   # генератор load-cs і серіалізація батчів, 1 ядро
    python tools/load/bottlenecks.py rabbitmq   --out DIR   # persistent publish з confirms і consume з ack
    python tools/load/bottlenecks.py shard-write --shards 1 --cache-mb 768 --seconds 360 --out DIR
    python tools/load/bottlenecks.py shard-write --shards 3 --cache-mb 256 --seconds 360 --out DIR
    python tools/load/bottlenecks.py pipeline --idle-seconds 60 --seconds 240 --reader-rate 200 --out DIR

`shard-write` пише в окрему тимчасову базу `bench_write_<n>s` (видаляється наприкінці) тими самими транзакціями
по 500 документів із w:majority, що й Content. Для однакового сумарного кешу на шляху запису `--cache-mb` змінює
кеш WiredTiger на всіх членах задіяних шардів під час прогону (`wiredTigerEngineRuntimeConfig`) і повертає 256 МБ.
`pipeline` запускає `load-cs` у режимі MAX через звичайний імпорт, знімає темп генератора, RabbitMQ, коміти в MongoDB,
CPU контейнерів і затримки фонового читання, а потім скасовує задачу й повертає `content_reader` на 0.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'cs-sharded-replicated'
NETWORK = f'{PROJECT}_default'
DEFAULT_URL = 'http://127.0.0.1:8084'


def container(service: str) -> str:
    return f'{PROJECT}-{service}-1'


def run(*command: str, stdin: str | None = None, timeout: float = 1800) -> str:
    env = {**os.environ, 'MSYS_NO_PATHCONV': '1'}
    result = subprocess.run(command, input=stdin, text=True, encoding='utf-8', capture_output=True, timeout=timeout, env=env)
    if result.returncode:
        raise RuntimeError(f"{' '.join(command[:4])}…: {result.stderr.strip()[-3000:]}")
    return result.stdout


def in_container(service: str, code: str, args: dict, timeout: float = 1800) -> dict:
    """Run a Python snippet inside a stand container; the snippet prints one JSON line last."""
    output = run('docker', 'exec', '-i', '-e', 'BENCH_ARGS=' + json.dumps(args), container(service), 'python', '-',
                 stdin=code, timeout=timeout)
    return json.loads(output.strip().splitlines()[-1])


def percentile(values, share):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, int(round(share * len(ordered) + 0.5)) - 1))], 2)


# ---------------------------------------------------------------- Redis
REDIS_PY = r'''
import json, os, statistics, time, redis
args = json.loads(os.environ['BENCH_ARGS'])
client = redis.Redis.from_url(os.environ['SEARCH_REDIS_URL'])
keys = [k for k in client.scan_iter(match='cs:search:v2:*', count=1000) if not k.endswith(b'recent')][:200]
keys = [k for k in keys if client.type(k) == b'string'][:100]
sizes = [client.strlen(k) for k in keys]
if not keys:
    client.set('bench:layer:value', b'x' * 20000, ex=120); keys = [b'bench:layer:value']; sizes = [20000]
lat = []
start = time.perf_counter()
for i in range(args['gets']):
    t = time.perf_counter(); client.get(keys[i % len(keys)]); lat.append((time.perf_counter() - t) * 1000)
elapsed = time.perf_counter() - start
lat.sort()
print(json.dumps({'client': 'redis-py, one connection, sequential (as search_api)', 'gets': len(lat),
    'ops_per_sec': round(len(lat) / elapsed), 'p50_ms': round(lat[len(lat)//2], 3), 'p95_ms': round(lat[int(len(lat)*.95)], 3),
    'p99_ms': round(lat[int(len(lat)*.99)], 3), 'cached_keys_sampled': len(keys),
    'value_bytes_median': int(statistics.median(sizes)), 'value_bytes_max': max(sizes)}))
'''


def redis_benchmark(where: str, value_bytes: int, pipeline: int, requests: int = 200000) -> dict:
    arguments = ['redis-benchmark', '-t', 'set,get', '-n', str(requests), '-c', '50', '-d', str(value_bytes),
                 '-P', str(pipeline), '--dbnum', '15', '-q', '--csv']
    if where == 'loopback':
        output = run('docker', 'exec', container('redis'), *arguments)
    else:
        output = run('docker', 'run', '--rm', '--network', NETWORK, 'redis:7.4-alpine', *arguments, '-h', 'redis')
    rows = {}
    for line in output.splitlines():
        parts = [part.strip('"') for part in line.split(',')]
        if parts and parts[0] in ('SET', 'GET'):
            rows[parts[0]] = {'rps': float(parts[1]), 'avg_ms': float(parts[2]), 'p50_ms': float(parts[4]),
                              'p95_ms': float(parts[5]), 'p99_ms': float(parts[6])}
    return {'path': where, 'value_bytes': value_bytes, 'pipeline': pipeline, 'clients': 50, **rows}


def profile_redis(out: Path) -> dict:
    client = in_container('search_api', REDIS_PY, {'gets': 20000})
    size = max(1000, client['value_bytes_median'])
    runs = [redis_benchmark(where, value, pipeline) for where in ('loopback', 'network')
            for value, pipeline in ((100, 1), (size, 1), (100, 16))]
    run('docker', 'exec', container('redis'), 'redis-cli', '-n', '15', 'FLUSHDB')
    result = {'layer': 'redis', 'redis_py_get': client, 'redis_benchmark': runs}
    save(out / 'redis.json', result)
    return result


# ---------------------------------------------------------------- generator
GENERATOR = r'''
import json, os, time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from ingestion_service.infrastructure.datasets.load_generator import load_snapshots
args = json.loads(os.environ['BENCH_ARGS'])
snapshot = load_snapshots(Path(os.environ['CORPUS_DIR']), 10**8)['load-cs'][1]
job, created = uuid4(), datetime.now(timezone.utc)
snapshot.window(job, created, 0, 500)  # warm-up
t = time.perf_counter(); batches = [snapshot.window(job, created, s, s + 500) for s in range(0, args['documents'], 500)]
generate = time.perf_counter() - t
t = time.perf_counter(); payloads = [json.dumps({'documents': b}).encode() for b in batches]; serialize = time.perf_counter() - t
t = time.perf_counter(); [json.loads(p) for p in payloads]; parse = time.perf_counter() - t
size = sum(map(len, payloads))
docs = args['documents']
print(json.dumps({'documents': docs, 'generate_docs_per_sec': round(docs / generate), 'serialize_docs_per_sec': round(docs / serialize),
    'parse_docs_per_sec': round(docs / parse), 'generate_and_serialize_docs_per_sec': round(docs / (generate + serialize)),
    'batch_bytes_avg': size // len(payloads), 'doc_json_bytes_avg': size // docs, 'cores_used': 1}))
'''


def profile_generator(out: Path) -> dict:
    result = {'layer': 'generator', **in_container('ingestion_worker', GENERATOR, {'documents': 40000})}
    save(out / 'generator.json', result)
    return result


# ---------------------------------------------------------------- RabbitMQ
RABBIT = r'''
import asyncio, json, os, time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import aio_pika
from ingestion_service.infrastructure.datasets.load_generator import load_snapshots
args = json.loads(os.environ['BENCH_ARGS'])
snapshot = load_snapshots(Path(os.environ['CORPUS_DIR']), 10**8)['load-cs'][1]
body = json.dumps({'documents': snapshot.window(uuid4(), datetime.now(timezone.utc), 0, args['batch'])}).encode()
QUEUE = 'bench.layer-profile'

async def main():
    connection = await aio_pika.connect_robust(os.environ['BROKER_URL'])
    result = {'message_bytes': len(body), 'documents_per_message': args['batch'], 'messages': args['messages']}
    try:
        channel = await connection.channel(publisher_confirms=True)
        queue = await channel.declare_queue(QUEUE, durable=True)
        await queue.purge()
        # Same publish as the services: persistent, mandatory, wait for every confirm (one in flight per task).
        async def publisher(count):
            for _ in range(count):
                await channel.default_exchange.publish(aio_pika.Message(body, delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                                                       routing_key=QUEUE, mandatory=True, timeout=30)
        per = args['messages'] // args['publishers']
        t = time.perf_counter(); await asyncio.gather(*(publisher(per) for _ in range(args['publishers']))); publish = time.perf_counter() - t
        sent = per * args['publishers']
        consumer = await connection.channel(); await consumer.set_qos(prefetch_count=4)
        q = await consumer.get_queue(QUEUE)
        received = 0; done = asyncio.Event()
        async def on_message(message):
            nonlocal received
            json.loads(message.body)
            await message.ack(); received += 1
            if received >= sent: done.set()
        t = time.perf_counter(); tag = await q.consume(on_message); await asyncio.wait_for(done.wait(), 600); consume = time.perf_counter() - t
        await q.cancel(tag)
        mb = len(body) * sent / 1e6
        result.update({'publishers': args['publishers'], 'publish_msgs_per_sec': round(sent / publish, 1),
            'publish_mb_per_sec': round(mb / publish, 1), 'publish_docs_per_sec': round(sent * args['batch'] / publish),
            'consume_msgs_per_sec': round(sent / consume, 1), 'consume_mb_per_sec': round(mb / consume, 1),
            'consume_docs_per_sec': round(sent * args['batch'] / consume), 'prefetch': 4})
    finally:
        channel = await connection.channel(); await channel.queue_delete(QUEUE)
        await connection.close()
    print(json.dumps(result))
asyncio.run(main())
'''


def profile_rabbitmq(out: Path) -> dict:
    runs = [in_container('ingestion_worker', RABBIT, {'batch': 500, 'messages': 240, 'publishers': publishers})
            for publishers in (1, 4)]
    result = {'layer': 'rabbitmq', 'runs': runs}
    save(out / 'rabbitmq.json', result)
    return result


# ---------------------------------------------------------------- MongoDB: 1 shard vs 3 shards
SHARD_WRITE = r'''
import asyncio, json, os, time, uuid
from pymongo import AsyncMongoClient, WriteConcern, ReadPreference
from pymongo.read_concern import ReadConcern
args = json.loads(os.environ['BENCH_ARGS'])
SHARDS = ['shard1-rs', 'shard2-rs', 'shard3-rs'][:args['shards']]
MEMBERS = {f'shard{n}-rs': [f'shard{n}{m}:27018' for m in 'abc'] for n in (1, 2, 3)}
DB = f"bench_write_{args['shards']}s"

async def set_cache(megabytes, shards):
    for shard in shards:
        for host in MEMBERS[shard]:
            c = AsyncMongoClient(f'mongodb://{host}/', directConnection=True)
            await c.admin.command('setParameter', 1, wiredTigerEngineRuntimeConfig=f'cache_size={megabytes}M')
            await c.close()

async def wt(shards):
    rows = {}
    for shard in shards:
        for host in MEMBERS[shard]:
            c = AsyncMongoClient(f'mongodb://{host}/', directConnection=True)
            hello = await c.admin.command('hello'); s = await c.admin.command('serverStatus')
            cache = s['wiredTiger']['cache']
            rows[host] = {'role': 'PRIMARY' if hello.get('isWritablePrimary') else 'SECONDARY',
                'cache_max_mb': round(cache['maximum bytes configured'] / 2**20),
                'cache_used_mb': round(cache['bytes currently in the cache'] / 2**20),
                'dirty_mb': round(cache['tracked dirty bytes in the cache'] / 2**20),
                'app_thread_evictions': cache.get('pages evicted by application threads', 0),
                'bytes_written_mb': round(cache['bytes written from cache'] / 2**20),
                'bytes_read_mb': round(cache['bytes read into cache'] / 2**20)}
            await c.close()
    return rows

async def main():
    client = AsyncMongoClient('mongodb://mongos:27017/', tz_aware=True)
    templates = await (await client.content.source_documents.with_options(read_preference=ReadPreference.SECONDARY_PREFERRED)
        .aggregate([{'$match': {'corpus_scope': 'synthetic-cs'}}, {'$sample': {'size': 4000}}])).to_list(None)
    indexes = [i for i in await (await client.content.source_documents.list_indexes()).to_list(None) if i['name'] != '_id_']
    await client.drop_database(DB)
    await client.admin.command('enableSharding', DB, primaryShard='shard1-rs')
    db = client[DB]
    await db.create_collection('source_documents')
    for index in indexes:
        await db.source_documents.create_index(list(index['key'].items()), name=index['name'])
    if args['shards'] > 1:
        await client.admin.command('shardCollection', f'{DB}.source_documents', key={'_id': 'hashed'}, numInitialChunks=12)
    await set_cache(args['cache_mb'], SHARDS)
    before = await wt(SHARDS)
    coll = db.get_collection('source_documents', write_concern=WriteConcern('majority'))
    batches, windows, stalls, stopped = [], {}, [], asyncio.Event()
    stop = time.perf_counter() + args['seconds']; start = time.perf_counter()
    async def worker(n):
        i = n
        while time.perf_counter() < stop and not stopped.is_set():
            docs = []
            for k in range(500):
                d = dict(templates[(i * 500 + k) % len(templates)]); d['_id'] = str(uuid.uuid4()); docs.append(d)
            t = time.perf_counter()
            try:
                async with client.start_session() as s:
                    # Guard: a stuck cross-shard commit must not hang the stand; it is counted and the run stops.
                    await asyncio.wait_for(s.with_transaction(
                        lambda session: coll.insert_many(docs, ordered=False, session=session),
                        read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority')), 60)
            except Exception as exc:
                stalls.append({'at_s': round(time.perf_counter() - start, 1), 'error': type(exc).__name__})
                if len(stalls) >= 3:
                    stopped.set()
                continue
            done = time.perf_counter()
            batches.append(round((done - t) * 1000, 1))
            w = int((done - start) // args['window']); windows[w] = windows.get(w, 0) + 500
            i += args['concurrency']
    try:
        await asyncio.gather(*(worker(n) for n in range(args['concurrency'])))
        elapsed = time.perf_counter() - start
        after = await wt(SHARDS)
        per_shard = {}
        for shard in SHARDS:
            c = AsyncMongoClient(f'mongodb://{MEMBERS[shard][0]}/', directConnection=True, readPreference='secondaryPreferred')
            per_shard[shard] = await c[DB].source_documents.estimated_document_count(); await c.close()
        total = len(batches) * 500
        series = [round(windows.get(w, 0) / args['window']) for w in range(int(elapsed // args['window']))]
        minute = max(1, int(60 // args['window']))
        lat = sorted(batches) or [0]
        stats = (await db.command('collStats', 'source_documents'))
        print(json.dumps({'shards': args['shards'], 'cache_mb_per_member': args['cache_mb'],
            'write_path_cache_mb': args['cache_mb'] * 3 * args['shards'], 'concurrency': args['concurrency'],
            'batch': 500, 'seconds': round(elapsed, 1), 'documents': total, 'docs_per_sec': round(total / elapsed),
            'first_minute_docs_per_sec': round(sum(series[:minute]) / max(1, len(series[:minute]))),
            'last_minute_docs_per_sec': round(sum(series[-minute:]) / max(1, len(series[-minute:]))),
            'failed_transactions': stalls, 'stopped_early': stopped.is_set(),
            'batch_p50_ms': lat[len(lat)//2], 'batch_p95_ms': lat[int(len(lat)*.95)], 'batch_max_ms': lat[-1],
            'window_seconds': args['window'], 'docs_per_sec_series': series, 'per_shard_documents': per_shard,
            'data_mb': round(stats['size'] / 2**20), 'storage_mb': round(stats['storageSize'] / 2**20),
            'index_mb': round(stats['totalIndexSize'] / 2**20), 'wiredtiger_before': before, 'wiredtiger_after': after}))
    finally:
        await client.drop_database(DB)
        await set_cache(256, ['shard1-rs', 'shard2-rs', 'shard3-rs'])
        await client.close()
asyncio.run(main())
'''


def profile_shard_write(out: Path, shards: int, cache_mb: int, seconds: int, concurrency: int) -> dict:
    sampler = DockerStats(5).start()
    try:
        result = in_container('content_api', SHARD_WRITE, {'shards': shards, 'cache_mb': cache_mb, 'seconds': seconds,
                                                           'concurrency': concurrency, 'window': 10},
                              timeout=seconds + 900)
    finally:
        sampler.stop()
    result['containers_cpu'] = sampler.summary()
    save(out / f'shard-write-{shards}-c{concurrency}.json', {'layer': 'mongodb-write', **result})
    return result


# ---------------------------------------------------------------- pipeline under MAX
class DockerStats:
    """`docker stats --no-stream` every few seconds: CPU % (100 = one core) and memory per container."""

    def __init__(self, every: float):
        self.every, self.rows, self._stop = every, [], threading.Event()

    def start(self):
        self.thread = threading.Thread(target=self._loop, daemon=True); self.thread.start(); return self

    def _loop(self):
        while not self._stop.is_set():
            try:
                output = run('docker', 'stats', '--no-stream', '--format', '{{json .}}', timeout=60)
                at = time.time()
                for line in output.splitlines():
                    row = json.loads(line)
                    if row['Name'].startswith(PROJECT):
                        self.rows.append({'at': at, 'name': row['Name'][len(PROJECT) + 1:-2],
                                          'cpu': float(row['CPUPerc'].rstrip('%') or 0), 'block_io': row['BlockIO']})
            except Exception:
                pass
            self._stop.wait(self.every)

    def stop(self):
        self._stop.set(); self.thread.join(timeout=90)

    def summary(self, since: float = 0) -> dict:
        by_name = {}
        for row in self.rows:
            if row['at'] >= since:
                by_name.setdefault(row['name'], []).append(row['cpu'])
        return {name: {'cpu_avg_pct': round(statistics.mean(values), 1), 'cpu_p95_pct': percentile(values, .95)}
                for name, values in sorted(by_name.items(), key=lambda item: -statistics.mean(item[1]))}


RABBIT_STATS = r'''
import base64, json, os, urllib.request
user, password = 'coursework', os.environ['BROKER_URL'].split(':')[2].split('@')[0]
request = urllib.request.Request('http://rabbitmq:15672/api/queues', headers={'Authorization': 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()})
rows = {}
for q in json.load(urllib.request.urlopen(request, timeout=10)):
    if q['name'] in ('corpus.store', 'corpus.completed', 'search.index') or q['name'].startswith('corpus.store.shard') and not q['name'].endswith('.failed'):
        s = q.get('message_stats', {})
        rows[q['name']] = {'messages': q.get('messages', 0), 'publish': s.get('publish', 0), 'ack': s.get('ack', 0),
                           'publish_rate': s.get('publish_details', {}).get('rate', 0), 'ack_rate': s.get('ack_details', {}).get('rate', 0)}
if 'corpus.store' in rows:
    lanes = [r for name, r in rows.items() if name.startswith('corpus.store')]
    rows['corpus.store'] = {key: sum(r[key] for r in lanes) for key in rows['corpus.store']}
print(json.dumps(rows))
'''


class Api:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip('/') + '/api/v1', token

    def __call__(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        request = urllib.request.Request(self.url + path, method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={'Authorization': 'Bearer ' + self.token,
                                                  'Content-Type': 'application/json', **(headers or {})})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)


def read_sample(api: Api) -> dict:
    current = api('GET', '/read-load')['current']
    return {key: current.get(key) for key in ('reads_per_sec', 'repeat_ratio', 'errors', 'p50_ms', 'p95_ms', 'by_kind')}


def phase(api: Api, seconds: int, every: float, job: str | None) -> list[dict]:
    rows, end = [], time.time() + seconds
    while time.time() < end:
        row = {'at': time.time(), 'reader': read_sample(api)}
        if job:
            state = api('GET', f'/replays/{job}')
            row['job'] = {key: state.get(key) for key in ('produced', 'checkpoint', 'inserted', 'backlog', 'status')}
            row['rabbit'] = in_container('content_api', RABBIT_STATS, {}, timeout=60)
        rows.append(row)
        time.sleep(max(0.0, every - (time.time() - row['at'])))
    return rows


def reader_stats(rows: list[dict]) -> dict:
    def values(key):
        return [row['reader'][key] for row in rows if row['reader'].get(key) is not None]
    return {'samples': len(rows), 'reads_per_sec_avg': round(statistics.mean(values('reads_per_sec') or [0]), 1),
            'p50_ms_median': percentile(values('p50_ms'), .5), 'p95_ms_median': percentile(values('p95_ms'), .5),
            'p95_ms_max': max(values('p95_ms'), default=None), 'errors_max': max(values('errors'), default=0),
            'repeat_ratio_max': max(values('repeat_ratio'), default=None)}


def rate(rows: list[dict], key: str, skip: int = 0) -> float | None:
    rows = [row for row in rows if 'job' in row][skip:]
    if len(rows) < 2:
        return None
    return round((rows[-1]['job'][key] - rows[0]['job'][key]) / (rows[-1]['at'] - rows[0]['at']), 1)


def profile_pipeline(out: Path, url: str, token: str, idle_seconds: int, seconds: int, reader_rate: int) -> dict:
    api = Api(url, token)
    sampler = DockerStats(5).start()
    result = {'layer': 'pipeline', 'reader_target_rate': reader_rate}
    job = None
    try:
        api('PATCH', '/read-load', {'target_rate': reader_rate})
        time.sleep(10)
        idle_started = time.time()
        idle = phase(api, idle_seconds, 3, None)
        result['idle'] = {'reader': reader_stats(idle), 'containers_cpu': sampler.summary(idle_started)}
        job = api('POST', '/replays', {'snapshot_id': 'load-cs', 'target_rate': 0}, {'Idempotency-Key': str(uuid4())})['id']
        result['job_id'] = job
        time.sleep(20)  # the producer fills REPLAY_MAX_OUTSTANDING first; measure the steady state
        max_started = time.time()
        busy = phase(api, seconds, 5, job)
        rabbit = [row['rabbit'].get('corpus.store', {}) for row in busy]
        result['max'] = {
            'reader': reader_stats(busy), 'containers_cpu': sampler.summary(max_started),
            'generator_docs_per_sec': rate(busy, 'produced'), 'committed_docs_per_sec': rate(busy, 'checkpoint'),
            'committed_docs_per_sec_last_minute': rate(busy, 'checkpoint', skip=max(0, len(busy) - 13)),
            'backlog_avg': round(statistics.mean(row['job']['backlog'] for row in busy)),
            'rabbit_corpus_store_publish_msgs_per_sec_avg': round(statistics.mean(r.get('publish_rate', 0) for r in rabbit), 2),
            'rabbit_corpus_store_ack_msgs_per_sec_avg': round(statistics.mean(r.get('ack_rate', 0) for r in rabbit), 2),
            'rabbit_corpus_store_depth_avg': round(statistics.mean(r.get('messages', 0) for r in rabbit), 1),
            'search_index_depth_avg': round(statistics.mean(row['rabbit'].get('search.index', {}).get('messages', 0)
                                                            for row in busy), 1)}
        result['samples'] = {'idle': idle, 'max': busy}
    finally:
        if job:
            try:
                api('POST', f'/replays/{job}/cancel')
            except Exception as exc:  # noqa: BLE001
                result['cancel_error'] = str(exc)
        api('PATCH', '/read-load', {'target_rate': 0})
        sampler.stop()
        result['reader_rate_restored'] = api('GET', '/read-load')['target_rate']
        save(out / 'pipeline-max.json', result)
    return result


def save(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('redis', 'generator', 'rabbitmq', 'shard-write', 'pipeline'))
    parser.add_argument('--out', type=Path, default=ROOT / 'docs/coursework/stages/bottlenecks-summary')
    parser.add_argument('--url', default=DEFAULT_URL)
    parser.add_argument('--shards', type=int, choices=(1, 3), default=3)
    parser.add_argument('--cache-mb', type=int, default=256)
    parser.add_argument('--concurrency', type=int, default=8)
    parser.add_argument('--seconds', type=int, default=240)
    parser.add_argument('--idle-seconds', type=int, default=60)
    parser.add_argument('--reader-rate', type=int, default=200)
    options = parser.parse_args()
    if options.command == 'redis':
        result = profile_redis(options.out)
    elif options.command == 'generator':
        result = profile_generator(options.out)
    elif options.command == 'rabbitmq':
        result = profile_rabbitmq(options.out)
    elif options.command == 'shard-write':
        result = profile_shard_write(options.out, options.shards, options.cache_mb, options.seconds, options.concurrency)
    else:
        token = os.environ.get('OPERATOR_TOKEN') or next(
            (line.split('=', 1)[1].strip() for line in (ROOT / '.env').read_text(encoding='utf-8').splitlines()
             if line.startswith('OPERATOR_TOKEN=')), '')
        result = profile_pipeline(options.out, options.url, token, options.idle_seconds, options.seconds,
                                  options.reader_rate)
    summary = {key: value for key, value in result.items() if key not in ('samples', 'docs_per_sec_series')}
    print(json.dumps(summary, ensure_ascii=False, indent=1)[:6000])
    return 0


if __name__ == '__main__':
    sys.exit(main())
