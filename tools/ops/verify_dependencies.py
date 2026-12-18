"""Mixed load and dependency outages on a disposable Compose stack. Run after importing kaggle-cs."""
import argparse
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx


def run(args):
    base = ['docker', 'compose', '-p', args.project, '--env-file', args.env_file]
    for file in args.file:
        base.extend(['-f', file])
    env = dict(line.split('=', 1) for line in Path(args.env_file).read_text().splitlines()
               if '=' in line and not line.lstrip().startswith('#'))
    client = httpx.Client(base_url=args.url.rstrip('/') + '/api/v1/', timeout=18,
                          headers={'Authorization': 'Bearer ' + env['OPERATOR_TOKEN']})
    report = {}
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)

    def save():
        target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')

    def call(path, body=None, method=None):
        r = client.request(method or ('POST' if body is not None else 'GET'), path, json=body,
                           headers={'Idempotency-Key': uuid4().hex})
        r.raise_for_status()
        return r.json()

    def compose(*cmd):
        return subprocess.check_output([*base, *cmd], text=True, timeout=110)

    def wait(condition, seconds=120):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                if condition():
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)
        raise TimeoutError(str(condition))

    search = 'search?q=Vitality&cache=false'
    original = None
    if args.edit:
        listing = call('documents?corpus_scope=synthetic-cs&page_size=1')
        if not listing['items']:
            raise RuntimeError('Import synthetic-cs on this isolated project before --edit')
        original = call('documents/' + listing['items'][0]['id'])
        marker = 'marker-' + uuid4().hex
        lookup = 'search?cache=false&corpus_scope=synthetic-cs&mode=all&q=' + marker
        doc = 'documents/' + original['id']
        def change(version, text):
            return call(doc, {'version': version, 'title': original['title'], 'text': text}, 'PATCH')

    wait(lambda: call(search)['total'])
    job = call('replays', {'snapshot_id': 'load-cs', 'target_rate': 10 if args.skip_mixed else 0})
    path = 'replays/' + job['id']
    report['job'] = job['id']
    try:
        if args.skip_mixed:
            wait(lambda: call(path)['inserted'] > 0)
            call(path + '/pause', {})
        else:
            call('read-load', {'target_rate': args.read_rate}, 'PATCH')
            wait(lambda: (call('read-load')['current'] or {}).get('reads_per_sec', 0) > 0)
            initial = call(path)['inserted']
            started = time.monotonic()
            samples = {}
            while time.monotonic() - started < 18:
                time.sleep(1)
                sample = call('read-load')['current']
                if sample and sample['target_rate'] == args.read_rate and sample['reads_per_sec'] > 0:
                    samples[sample['at']] = sample
            end = call(path)
            duration = time.monotonic() - started
            assert samples, 'No nonzero reading during the measured interval'
            last = list(samples.values())[-1]
            report['mixed'] = {'write_per_sec': round((end['inserted'] - initial) / duration, 1),
                               'duration': round(duration, 2), 'backlog': end['backlog'],
                               'read': last, 'samples': list(samples.values()), 'search': call(search)['total']}
            assert end['inserted'] > initial and last['reads_per_sec'] > 0
            call('read-load', {'target_rate': 0}, 'PATCH')
            call(path + '/pause', {})
        wait(lambda: call(path)['backlog'] == 0, 240)
        save()
        for name in ('redis', 'rabbitmq', 'content_worker', 'content_dispatcher', 'ingestion_worker',
                     'search_worker', 'elasticsearch', 'search_api', 'ingestion_api', 'content_api', 'mongos', 'replay',
                     'content_reader', 'cfg1', 'content_worker_kill'):
            if args.only and name not in args.only:
                continue
            service = 'content_worker' if name == 'content_worker_kill' else name
            edited = None
            ids = compose('ps', '-q', service).split()
            if not ids:
                raise RuntimeError(f'Expected running test container for {service}')
            try:
                if service in ('rabbitmq', 'content_worker', 'content_dispatcher', 'ingestion_worker'):
                    call(path + '/rate', {'target_rate': 150}, 'PATCH')
                    call(path + '/resume', {})
                    time.sleep(3)
                if name == 'content_worker_kill':
                    compose('kill', '-s', 'SIGKILL', service)
                else:
                    compose('stop', '-t', '38', service)
                time.sleep(7 if name == 'content_reader' else 4)
                details = {}
                report[name] = details
                if name in ('search_api', 'elasticsearch'):
                    if name == 'elasticsearch' and original is not None:
                        edited = change(original['version'], original['text'][:15000] + ' ' + marker)
                        assert edited['index_queued']
                        details['edit_queued'] = True
                    response = client.get(search)
                    details['index_status'] = response.status_code
                    details['literal_total'] = call('documents?q=Vitality')['total']
                    assert response.status_code in (502, 503, 504) and details['literal_total'] > 0
                else:
                    match = call('search?q=Vitality' if name == 'redis' else search)
                    details.update(total=match['total'], cache_hit=match['cache_hit'])
                    assert match['total'] > 0 and not match['cache_hit']
                if name == 'content_reader':
                    wait(lambda: not call('read-load')['reader_running'], 30)
                    details['reader_stopped'] = True
                if name == 'cfg1':
                    wait(lambda: call('cluster/status')['status'] == 'degraded', 60)
                    details['configuration_degraded'] = True
                if service not in ('mongos', 'content_api', 'cfg1'):
                    details['list'] = len(call('documents?page_size=5')['items'])
                    assert details['list'] == 5
                if service in ('rabbitmq', 'content_worker', 'content_dispatcher', 'ingestion_worker'):
                    call(path + '/pause', {})
                    details['backlog'] = call(path)['backlog']
                    if name != 'ingestion_worker':
                        assert details['backlog'] > 0
                print(name, details, flush=True)
            finally:
                try:
                    subprocess.run(['docker', 'start', *ids], check=True, timeout=90)
                    if edited:
                        wait(lambda: call(lookup)['total'] == 1, args.recovery_timeout)
                        assert call(lookup)['hits'][0]['id'] == original['id']
                        details['edit_indexed'] = True
                finally:
                    if edited:
                        change(edited['document']['version'], original['text'])
                        wait(lambda: call(lookup)['total'] == 0, args.recovery_timeout)
                        details['edit_restored'] = True
                    save()
            wait(lambda: call(search)['total'] and call('documents?page_size=1')['items'] and call(path)['backlog'] == 0, args.recovery_timeout)
            if name == 'content_reader':
                wait(lambda: call('read-load')['reader_running'])
            if name == 'cfg1':
                wait(lambda: call('cluster/status')['status'] == 'ok')
            report[name]['recovered'] = True
            save()
        initial_recommendations = call('corpus/recommendations')['enabled']
        try:
            call('corpus/recommendations?enabled=false', method='PATCH')
            team = call('corpus/teams/Team%20Vitality')
            assert team['recommendations_available'] is False and team['series']['played'] > 0
            report['recommendations_off'] = team['series']
        finally:
            call('corpus/recommendations?enabled=' + str(initial_recommendations).lower(), method='PATCH')
        final = call(path)
        assert final['checkpoint'] == final['produced'] == final['inserted']
        report['verify'] = json.loads(compose('exec', '-T', 'content_api', 'python', '-m', 'content_service.manage',
                                               'verify', '--job', job['id'], '--created-at', job['created_at'],
                                               '--confirmed', str(final['checkpoint']), '--produced', str(final['produced'])))
        assert report['verify']['ok']
    finally:
        save()
        if not args.skip_mixed:
            call('read-load', {'target_rate': 0}, 'PATCH')
        current = call(path)
        if current['status'] == 'running':
            call(path + '/pause', {})
        if current['status'] in ('running', 'paused') and current['backlog'] == 0:
            call(path + '/cancel', {})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--file', action='append', required=True)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('--url', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--edit', action='store_true', help='Exercise and undo a synthetic document edit while the index is offline')
    parser.add_argument('--only', action='append')
    parser.add_argument('--skip-mixed', action='store_true', help='Repeat outage cases without the initial MAX ramp')
    parser.add_argument('--recovery-timeout', type=int, default=360)
    parser.add_argument('--read-rate', type=int, default=50)
    run(parser.parse_args())
