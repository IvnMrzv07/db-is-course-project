"""Exercise all three write destinations on an isolated test project. Run from the repository root."""
import argparse
import json
import subprocess
import time
import sys
from pathlib import Path
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend'))
from contracts.shard_routes import hashed_id


def wait_for(check, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise TimeoutError(check)


VALIDATE = ("const c = db.getSiblingDB('content');"
            " if (!c.getCollectionNames().includes('source_documents')) { print(JSON.stringify({ok: true})); quit(0); }"
            " const r = c.runCommand({validate: 'source_documents'});"
            " print(JSON.stringify({ok: r.ok === 1 && r.valid === true, records: r.nrecords}));")


def exercise(args):
    base = ['docker', 'compose', '-p', args.project, '--env-file', args.env_file]
    for file in args.file:
        base += ['-f', file]
    env = dict(line.split('=', 1) for line in Path(args.env_file).read_text().splitlines()
               if '=' in line and not line.lstrip().startswith('#'))
    client = httpx.Client(base_url=args.url.rstrip('/') + '/api/v1/', timeout=18,
                          headers={'Authorization': 'Bearer ' + env['OPERATOR_TOKEN']})

    def compose(*cmd):
        return subprocess.check_output([*base, *cmd], text=True, timeout=100)

    def api(path, body=None, method=None):
        r = client.request(method or ('POST' if body is not None else 'GET'), path, json=body,
                           headers={'Idempotency-Key': uuid4().hex})
        r.raise_for_status()
        return r.json()

    def counts():
        return {k: v.get('stored_by_scope', {}).get('load-cs') for k, v in api('corpus/statistics')['ledgers'].items()
                if k and v['available']}

    output = {'started': time.time(), 'project': args.project, 'rate': args.rate, 'cases': []}

    def validate(hosts):
        """After a stop the WiredTiger fast count behind $collStats/count() can lag; `validate` rewrites it."""
        report = {}
        for address in hosts:
            service, port = address.split(':')
            for _ in range(60):  # a just-started mongod may refuse connections: mongosh then prints nothing
                result = subprocess.run([*base, 'exec', '-T', service, 'mongosh', '--quiet', '--port', port,
                                         '--eval', VALIDATE], capture_output=True, text=True, timeout=300)
                if result.stdout.strip():
                    break
                time.sleep(2)
            try:
                report[service] = json.loads(result.stdout.strip().splitlines()[-1])
            except (IndexError, ValueError):
                report[service] = {'ok': False, 'output': (result.stdout + result.stderr)[-300:]}
        if not all(r.get('ok') for r in report.values()):
            raise RuntimeError(f'validate failed: {report}')
        return report

    def save():
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding='utf-8')

    topology = api('cluster/status')['shards']
    if len(topology) != 3 or any(not s['available'] for s in topology):
        raise RuntimeError('Expected three healthy destinations')
    if not api('search?q=Vitality&cache=false')['total']:
        raise RuntimeError('Import kaggle-cs first')
    # Resolve candidate card IDs before the outage. The index can still serve a hit whose card is offline.
    script = """import json, os
from pymongo import MongoClient
with MongoClient(os.environ['MONGO_URL']) as client:
    cfg = client.config
    key = cfg.collections.find_one({'_id':'content.source_documents'})['uuid']
    rows = cfg.chunks.find({'uuid':key}).sort('min', 1)
    print(json.dumps([(str(c['min']['_id']), c['shard']) for c in rows]))"""
    chunks = json.loads(compose('exec', '-T', 'content_api', 'python', '-c', script).splitlines()[-1])
    def owner(identifier):
        value = hashed_id(identifier)
        return next((lane for lower, lane in reversed(chunks[1:]) if value >= int(lower)), chunks[0][1])
    cards = {owner(row['id']): row['id'] for row in api('documents?page_size=50')['items']}
    for shard in topology:
        lane = shard['id']
        if args.only and lane not in args.only:
            continue
        if lane not in cards:
            raise RuntimeError(f'No sample document for the offline card check on {lane}')
        services = [a.split(':')[0] for a in shard['hosts']]
        result = {'lane': lane, 'database_primary': shard['database_primary']}
        output['cases'].append(result)
        job = api('replays', {'snapshot_id': 'load-cs', 'target_rate': args.rate})
        path = 'replays/' + job['id']
        result['job'] = job['id']
        try:
            wait_for(lambda: api(path)['inserted'] >= args.rate * 3)
            first = counts()
            started = time.monotonic()
            time.sleep(args.baseline_seconds)
            result['baseline'] = counts()
            elapsed = time.monotonic() - started
            result['baseline_per_second'] = {k: round((val - first[k])/elapsed, 2)
                                             for k, val in result['baseline'].items() if k in first}
            if args.replicas:
                if len(services) != 3:
                    raise RuntimeError('--replicas needs three voting members per shard')
                def membership():
                    return next(s for s in api('cluster/status')['shards'] if s['id'] == lane)
                result['members'] = []
                for role in ('SECONDARY', 'PRIMARY'):
                    wait_for(lambda: membership()['status'] == 'ok')
                    node = next(m['address'] for m in membership()['members'] if m['role'] == role)
                    service = node.split(':')[0]
                    container = compose('ps', '-q', service).strip()
                    start = time.monotonic()
                    try:
                        compose('stop', '-t', '35', service)
                        def other_primary():
                            view = membership()
                            if any(m['address']==node and m['healthy'] for m in view['members']):
                                return None
                            return next((m['address'] for m in view['members'] if m['primary'] and m['address'] != node), None)
                        primary = wait_for(other_primary)
                        elapsed = round(time.monotonic()-start, 2)
                        # Exclude writes committed during stop or election.
                        baseline = wait_for(lambda: counts().get(lane))
                        wait_for(lambda: counts().get(lane, baseline) > baseline)
                        total = api('search?q=Vitality&cache=false')['total']
                        assert total > 0
                        result['members'].append({'role': role, 'stopped': node, 'primary': primary,
                                                  'primary_observed_s': elapsed,
                                                  'write_delta': counts()[lane] - baseline, 'search': total})
                        save()
                    finally:
                        subprocess.run(['docker','start',container], check=True, timeout=100)
                    wait_for(lambda: membership()['status'] == 'ok')
                    result['members'][-1]['rejoined'] = True
                    result['members'][-1]['validate'] = validate([node])
            try:
                compose('stop', '-t', '35', *services)
                wait_for(lambda: lane not in counts(), 45)
                before = counts()
                start = time.monotonic()
                time.sleep(args.seconds)
                after = counts()
                result['seconds'] = round(time.monotonic() - start, 2)
                result['healthy_delta'] = {k: after[k] - before[k] for k in before if k != lane and k in after}
                result['outage_per_second'] = {k: round(n/result['seconds'], 2) for k, n in result['healthy_delta'].items()}
                result['search'] = api('search?q=Vitality&cache=false')['total']
                result['partial'] = api('documents?page_size=5')['degraded']
                result['pressure'] = api('replays/pressure')['levels']
                api(path + '/pause', {})
                result['offline_card_status'] = client.get('documents/' + cards[lane]).status_code
                assert result['offline_card_status'] in (503, 504)
                if args.overflow:
                    for operation in ['export', 'redistribute']:
                        if operation == 'redistribute' and result['export']['remaining_batches'] == 0:
                            break
                        result[operation] = api('replays/pressure', {'lane': lane, 'action': operation})
            finally:
                ids = compose('ps', '-aq', *services).split()
                if len(ids) != len(services):
                    raise RuntimeError('Missing shard members during restart')
                subprocess.run(['docker', 'start', *ids], check=True, timeout=100)
            wait_for(lambda: api('cluster/status')['status'] == 'ok', timeout=180)
            result['validate'] = validate(shard['hosts'])
            if args.overflow:
                wait_for(lambda: lane in counts())
                wait_for(lambda: api('replays/pressure', {'lane': lane, 'action': 'restore'})['remaining_batches'] == 0)
            wait_for(lambda: api(path)['backlog'] == 0, timeout=240)
            assert api('documents/' + cards[lane])['id'] == cards[lane]
            result['card_recovered'] = True
            job = api(path)
            result['confirmed'] = job['checkpoint']
            assert job['checkpoint'] == job['produced'] == job['inserted'], job
            check = compose('exec', '-T', 'content_api', 'python', '-m', 'content_service.manage',
                            'verify', '--job', job['id'], '--created-at', job['created_at'],
                            '--confirmed', str(job['checkpoint']), '--produced', str(job['produced']))
            result['verification'] = json.loads(check)
            result['passed'] = (len(result['healthy_delta']) == 2 and min(result['healthy_delta'].values()) > 0
                                and result['search'] > 0 and result['partial'] and sum(result['pressure'][lane].values()) > 0
                                and result['verification']['ok'])
            print(json.dumps(result), flush=True)
        finally:
            save()
            if api(path)['status'] == 'running':
                api(path + '/pause', {})
            if api(path)['status'] == 'paused' and api(path)['backlog'] == 0:
                api(path + '/cancel', {})
    # The live map-reduce sums per-shard fast counts: with all shards validated both engines must agree.
    reduce = api('distributed/map-reduce?metric=document_types&engine=both')
    # Shard totals come from $collStats (the fast count validate repairs) and still include this run's load-cs
    # documents, which the per-shard ledgers count exactly.
    load = api('corpus/statistics')['stored_by_scope'].get('load-cs', 0)
    shards = sum(s['documents'] for s in reduce['topology']['shards'])
    output['document_types'] = {'equal': reduce['comparison']['equal'], 'documents': reduce['matched_documents'],
                                'shards': shards, 'load_cs': load, 'shards_without_load': shards - load}
    save()
    assert output['document_types']['equal'], output['document_types']
    assert output['document_types']['documents'] == shards - load, output['document_types']
    if args.expected_documents:
        assert output['document_types']['documents'] == args.expected_documents, output['document_types']
    assert output['cases'] and all(r['passed'] for r in output['cases']), output
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--file', action='append', required=True)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('--url', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--only', action='append')
    parser.add_argument('--rate', type=int, default=90)
    parser.add_argument('--baseline-seconds', type=int, default=8)
    parser.add_argument('--seconds', type=int, default=12)
    parser.add_argument('--overflow', action='store_true')
    parser.add_argument('--replicas', action='store_true', help='Stop a secondary and a primary before the entire shard')
    parser.add_argument('--expected-documents', type=int, default=0,
                        help='map-reduce document_types total after the run, e.g. 100000 (0 skips the check)')
    exercise(parser.parse_args())
