"""Генеральна репетиція демонстрації захисту на живому стенді (лише стандартна бібліотека).

    python -X utf8 tools/ops/defense_rehearsal.py --file deploy/docker-compose.sharded-replicated.yml \
        --url http://127.0.0.1:8084 --env-file .env [--out docs/coursework/stages/final-defense/rehearsal.json]

Кроки: темп запису 20 → 50 → MAX, фонове читання 50 → 200 під MAX з дельтами opcounters PRIMARY/SECONDARY,
SSE-потік журналу, вбивство PRIMARY шарда 2 під записом, зупинка всього шарда 3, звірка `verify`,
пошук (кирилиця, кеш, підсвічування, відсутність score), картки турніру/команди/гравця, «1 шард проти N»,
часткове і повне видалення `load-cs`. Наприкінці стенд повертається до 100 000 документів і цілі читання 0.
`reset` (повне очищення всіх сховищ) сценарій не запускає.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.ops import cs_ops  # noqa: E402

LOG: list[str] = []


def say(text: str) -> None:
    line = f'{time.strftime("%H:%M:%S")} {text}'
    LOG.append(line)
    print(line, flush=True)


class Rehearsal:
    def __init__(self, stand: cs_ops.Stand):
        self.stand = stand
        self.result: dict = {'started_at': datetime.now(timezone.utc).isoformat()}

    # ------------------------------------------------------------------ helpers
    def api(self, method, path, body=None, headers=None, tolerate=False):
        try:
            return self.stand.api(method, path, body, headers)
        except cs_ops.OpsError as exc:
            if tolerate:
                return {'error': str(exc)}
            raise

    def stats(self):
        return self.api('GET', '/corpus/statistics', tolerate=True)

    def load_count(self, stats=None):
        stats = stats or self.stats()
        return (stats.get('stored_by_scope') or {}).get('load-cs')

    def cluster(self):
        return self.api('GET', '/cluster/status', tolerate=True)

    @staticmethod
    def members(cluster):
        out = {}
        for group in (cluster.get('shards') or []) + (cluster.get('config_servers') or []):
            for m in group.get('members') or []:
                out[m['address'].split(':')[0]] = {'set': group['id'], 'role': m.get('role'),
                                                    'ops': m.get('opcounters') or {}}
        return out

    def sample(self, seconds: float, job_id: str | None = None):
        """Щосекундні зразки: приріст load-cs, durable-темп, фонові читання."""
        rows, last_count, last_t = [], self.load_count(), time.monotonic()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(1.0)
            s = self.stats()
            now = time.monotonic()
            count = self.load_count(s)
            rl = self.api('GET', '/read-load', tolerate=True).get('current') or {}
            row = {'t': round(now, 2), 'durable_per_sec': s.get('durable_documents_per_second'),
                   'load_cs': count, 'reads_per_sec': rl.get('reads_per_sec'),
                   'repeat_ratio': rl.get('repeat_ratio'), 'read_p95_ms': rl.get('p95_ms'),
                   'read_errors': rl.get('errors')}
            if count is not None and last_count is not None:
                row['written_per_sec'] = round((count - last_count) / (now - last_t), 1)
            if job_id:
                job = self.api('GET', f'/replays/{job_id}', tolerate=True)
                row['backlog'] = job.get('backlog')
            rows.append(row)
            last_count, last_t = count, now
        return rows

    @staticmethod
    def summary(rows, key):
        values = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
        if not values:
            return None
        return {'median': round(statistics.median(values), 1), 'max': round(max(values), 1), 'min': round(min(values), 1)}

    def set_rate(self, job_id, rate):
        self.api('PATCH', f'/replays/{job_id}/rate', {'target_rate': rate})

    def set_read(self, rate):
        self.api('PATCH', '/read-load', {'target_rate': rate})

    def wait_reaction(self, key, predicate, timeout=30.0, path='/read-load'):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            value = self.api('GET', path, tolerate=True)
            current = (value.get('current') or {}) if path == '/read-load' else value
            if predicate(current.get(key)):
                return round(time.monotonic() - t0, 1)
            time.sleep(0.5)
        return None

    # ------------------------------------------------------------------ SSE
    def sse(self, seconds: float, out: dict):
        url = self.stand.url + '/logs/stream?' + urllib.parse.urlencode({'level': 'INFO', 'backlog': 0})
        request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + self.stand.env.get('OPERATOR_TOKEN', ''),
                                                       'Accept': 'text/event-stream'})
        records, lags, services, pings, t0 = 0, [], {}, 0, time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                out['content_type'] = response.headers.get('Content-Type')
                while time.monotonic() - t0 < seconds:
                    line = response.readline()
                    if not line:
                        break
                    line = line.decode('utf-8', 'replace').strip()
                    if line.startswith(':'):
                        pings += 1
                    if not line.startswith('data:'):
                        continue
                    record = json.loads(line[5:])
                    records += 1
                    services[record.get('service', '?')] = services.get(record.get('service', '?'), 0) + 1
                    stamp = record.get('at') or record.get('time')
                    if stamp:
                        try:
                            at = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
                            lags.append((datetime.now(timezone.utc) - at).total_seconds() * 1000)
                        except ValueError:
                            pass
                    if records == 1:
                        out['first_record_after_s'] = round(time.monotonic() - t0, 2)
                        out['example'] = {k: record.get(k) for k in ('at', 'service', 'level', 'message')}
        except Exception as exc:  # noqa: BLE001 — фіксуємо в результаті
            out['error'] = repr(exc)
        out.update(records=records, services=services, pings=pings, seconds=round(time.monotonic() - t0, 1))
        if lags:
            out['delivery_lag_ms'] = {'p50': round(statistics.median(lags)), 'max': round(max(lags))}

    # ------------------------------------------------------------------ steps
    def write_and_read(self):
        say('Старт load-cs з темпом 20 док/с')
        job = self.api('POST', '/replays', {'snapshot_id': 'load-cs', 'target_rate': 20}, {'Idempotency-Key': str(uuid4())})
        job_id = job['id']
        self.result['job_id'] = job_id
        sse_out: dict = {}
        sse = threading.Thread(target=self.sse, args=(150, sse_out), daemon=True)
        sse.start()
        phases = {}
        for rate, seconds in ((20, 25), (50, 25), (0, 30)):
            if rate != 20:
                self.set_rate(job_id, rate)
            say(f'Темп запису {rate or "MAX"}')
            rows = self.sample(seconds, job_id)
            phases[str(rate or 'MAX')] = {'target': rate or 'MAX', 'written_per_sec': self.summary(rows[5:], 'written_per_sec'),
                                          'durable_per_sec': self.summary(rows[5:], 'durable_per_sec'),
                                          'backlog_last': rows[-1].get('backlog'), 'samples': rows}
        self.result['write_rates'] = phases

        before = self.members(self.cluster())
        t_before = time.monotonic()
        reads = {}
        for rate in (50, 200):
            self.set_read(rate)
            react = self.wait_reaction('reads_per_sec', lambda v, r=rate: isinstance(v, (int, float)) and v >= 0.9 * r)
            say(f'Фонове читання {rate} чит/с під MAX: реакція {react} с')
            rows = self.sample(20, job_id)
            reads[str(rate)] = {'reaction_s': react, 'reads_per_sec': self.summary(rows[3:], 'reads_per_sec'),
                                'repeat_ratio_max': max((r['repeat_ratio'] or 0) for r in rows),
                                'read_p95_ms': self.summary(rows[3:], 'read_p95_ms'),
                                'errors': sum((r.get('read_errors') or 0) for r in rows),
                                'written_per_sec_under_reads': self.summary(rows, 'written_per_sec')}
        after = self.members(self.cluster())
        dt = time.monotonic() - t_before
        ops = {}
        for name, m in after.items():
            if name in before and m['set'].startswith('shard'):
                ops[name] = {'role': m['role'], **{k: round((m['ops'].get(k, 0) - before[name]['ops'].get(k, 0)) / dt, 1)
                                                    for k in ('insert', 'query', 'getmore')}}
        self.result['shadow_read'] = reads
        self.result['opcounters_per_sec'] = ops
        sse.join(timeout=200)
        self.result['sse'] = sse_out
        say(f'SSE: {sse_out.get("records")} записів, затримка {sse_out.get("delivery_lag_ms")}')
        return job_id

    def primary_failover(self, job_id):
        self.set_rate(job_id, 200)
        self.set_read(100)
        time.sleep(5)
        old = next(m['address'] for s in self.cluster()['shards'] if s['id'] == 'shard2-rs' for m in s['members'] if m['primary'])
        count0 = self.load_count()
        say(f'kill PRIMARY shard2-rs ({old}) під записом 200 док/с')
        t0 = time.monotonic()
        try:
            killed = cs_ops.execute(self.stand, cs_ops.build_parser().parse_args(['shard', 'kill', '2']))
            new_primary, election_s, rows = None, None, []
            while time.monotonic() - t0 < 90:
                time.sleep(1)
                shard = next((s for s in self.cluster().get('shards') or [] if s['id'] == 'shard2-rs'), {})
                p = next((m['address'] for m in shard.get('members') or [] if m.get('primary')), None)
                if p and p != old:
                    new_primary, election_s = p, round(time.monotonic() - t0, 1)
                    break
            rows = self.sample(20, job_id)
            say(f'Новий PRIMARY {new_primary} через {election_s} с; запис після виборів {self.summary(rows, "written_per_sec")}')
            # validate (лічильники колекції після SIGKILL) — після заміру повернення, щоб не входив у час
        finally:
            started = cs_ops.execute(self.stand, cs_ops.build_parser().parse_args(['shard', 'start', '2', '--no-validate']))
        rejoin = None
        t1 = time.monotonic()
        while time.monotonic() - t1 < 120:
            time.sleep(2)
            shard = next((s for s in self.cluster().get('shards') or [] if s['id'] == 'shard2-rs'), {})
            m = next((m for m in shard.get('members') or [] if m['address'] == old), {})
            if m.get('role') == 'SECONDARY' and m.get('healthy'):
                rejoin = round(time.monotonic() - t1, 1)
                break
        say(f'{old} повернувся SECONDARY через {rejoin} с')
        validated = cs_ops.validate_members(self.stand, started['services'])
        say(f'validate після SIGKILL: {validated}')
        self.result['primary_failover'] = {'killed': killed['services'], 'old_primary': old, 'new_primary': new_primary,
                                           'election_s': election_s, 'rejoined_as_secondary_s': rejoin,
                                           'written_during': self.load_count() - count0,
                                           'written_per_sec_after': self.summary(rows, 'written_per_sec'),
                                           'read_errors_after': sum((r.get('read_errors') or 0) for r in rows),
                                           'validate': validated}

    def whole_shard_outage(self, job_id):
        self.set_rate(job_id, 100)
        time.sleep(5)
        say('stop усього shard3-rs (3 члени) під записом 100 док/с')
        t0 = time.monotonic()
        def commits():
            return {k: v['stored_by_scope']['load-cs'] for k, v in self.stats().get('ledgers', {}).items()
                    if k and v.get('available')}
        try:
            cs_ops.execute(self.stand, cs_ops.build_parser().parse_args(['shard', 'stop', '3', '--member', 'all']))
            before = commits()
            down = self.sample(20, job_id)
            after = commits()
            cluster = self.cluster()
            listing = self.api('GET', '/documents?page_size=5', tolerate=True)
            search = self.api('GET', '/search?q=Vitality&cache=false', tolerate=True)
            pressure = self.api('GET', '/replays/pressure')
            delta = {k: after[k] - before[k] for k in before.keys() & after.keys() if k != 'shard3-rs'}
            say(f'Запис справних шардів під час відмови {delta}')
        finally:
            started = cs_ops.execute(self.stand, cs_ops.build_parser().parse_args(['shard', 'start', '3', '--no-validate']))
        resumed = None
        t1 = time.monotonic()
        base = None
        while time.monotonic() - t1 < 180:
            time.sleep(2)
            c = commits().get('shard3-rs')
            if base is None:
                base = c
            if c is not None and base is not None and c > base + 50:
                resumed = round(time.monotonic() - t1, 1)
                break
        say(f'Запис відновився через {resumed} с після start')
        say(f'validate шарда 3: {cs_ops.validate_members(self.stand, started["services"])}')
        up = self.sample(15, job_id)
        self.result['shard_outage'] = {
            'healthy_committed_delta': delta, 'pressure': pressure,
            'stopped_seconds': round(t1 - t0, 1), 'written_per_sec_while_down': self.summary(down, 'written_per_sec'),
            'backlog_while_down': down[-1].get('backlog'), 'cluster_status_while_down': cluster.get('status'),
            'shard3_status_while_down': next((s.get('status') for s in cluster.get('shards') or [] if s['id'] == 'shard3-rs'), None),
            'document_list_while_down': {k: listing.get(k) for k in ('degraded', 'error') if k in listing} or 'ok',
            'search_while_down': {k: search.get(k) for k in ('status', 'total', 'error') if k in search},
            'reads_while_down': self.summary(down, 'reads_per_sec'),
            'write_resumed_after_start_s': resumed, 'written_per_sec_after': self.summary(up, 'written_per_sec')}

        if (len(delta) != 2 or min(delta.values()) <= 0 or resumed is None or not search.get('total')
                or not listing.get('degraded') or not sum(pressure['levels']['shard3-rs'].values())):
            raise RuntimeError('Shard isolation or recovery check failed')

    def finish_job(self, job_id):
        self.set_read(0)
        self.api('POST', f'/replays/{job_id}/pause')
        t0 = time.monotonic()
        while time.monotonic() - t0 < 180:
            job = self.api('GET', f'/replays/{job_id}', tolerate=True)
            if job.get('backlog') == 0:
                break
            time.sleep(2)
        if job.get('backlog') != 0 or job['checkpoint'] != job['produced']:
            raise RuntimeError('Pending batches remain')
        self.api('POST', f'/replays/{job_id}/cancel')
        report = cs_ops.verify(self.stand, job_id)
        if not report['ok']:
            raise RuntimeError('Missing or unexpected document IDs')
        say(f'verify: {report}')
        self.result['verify'] = report

    def search_and_cards(self):
        out = {}
        q = lambda text, **kw: self.api('GET', '/search?' + urllib.parse.urlencode({'q': text, **kw}), tolerate=True)
        first, second = q('Vitality Inferno'), q('inferno   VITALITY')
        hit = (first.get('hits') or [{}])[0]
        out['english'] = {'total': first.get('total'), 'took_ms': first.get('took_ms'), 'cache_hit_first': first.get('cache_hit'),
                          'cache_hit_reordered': second.get('cache_hit'),
                          # маркери підсвічування — символи Private Use Area (U+E000…U+F8FF), не HTML
                          'highlighted_fields': sorted(f for f, parts in (hit.get('highlights') or {}).items()
                                                       if any(re.search('[-]', p) for p in parts)),
                          'score_keys_in_response': sorted(set(re.findall(r'"(_score|score|max_score)"\s*:', json.dumps(first))))}
        c1, c2 = q('МАТЧ Віталіті!'), q('віталіті матч')
        out['cyrillic'] = {'status': c1.get('status'), 'cache_hit_first': c1.get('cache_hit'), 'cache_hit_casefold': c2.get('cache_hit')}
        out['missing_marker'] = {k: q(f'marker-{uuid4().hex}').get(k) for k in ('status', 'total')}
        tournaments = self.api('GET', '/corpus/tournaments?q=IEM', tolerate=True)
        items = tournaments.get('items') or tournaments.get('tournaments') or []
        name = items[0].get('name') if items else None
        if name:
            t = self.api('GET', '/corpus/tournaments/' + urllib.parse.quote(name, safe=''), tolerate=True)
            out['tournament'] = {'name': name, 'keys': sorted(t)[:12], 'champion': t.get('champion')}
        found = (self.api('GET', '/corpus/teams?q=Vitality', tolerate=True).get('items') or [{}])[0].get('name', 'Team Vitality')
        team = self.api('GET', '/corpus/teams/' + urllib.parse.quote(found, safe=''), tolerate=True)
        out['team'] = {'name': found, 'series': team.get('series'), 'roster': len(team.get('roster') or []),
                       'recent_series': len(team.get('recent_series') or []), 'similar': len(team.get('similar_teams') or [])}
        players = self.api('GET', '/corpus/players?q=ropz', tolerate=True).get('items') or []
        if players:
            player = self.api('GET', f'/corpus/players/{players[0]["player_id"]}', tolerate=True)
            out['player'] = {'name': players[0]['name'], 'maps': players[0].get('maps'), 'keys': sorted(player)[:12]}
        rc = self.api('GET', '/distributed/routing-comparison?samples=20', tolerate=True)
        out['routing_comparison'] = {k: rc.get(k) for k in rc if k != 'samples'}
        self.result['search_and_cards'] = out
        say(f'Пошук: {out["english"]}; кирилиця: {out["cyrillic"]}')

    def purge(self):
        partial = self.stand.manage('content_api', 'content_service.manage', 'purge', '--percent', '50', '--yes')
        say(f'purge --percent 50: {partial}')
        full = self.stand.manage('content_api', 'content_service.manage', 'purge', '--yes')
        say(f'purge (усе load-cs): {full}')
        stats = self.stats()
        self.result['cleanup'] = {'purge_50_percent': partial, 'purge_all_load_cs': full,
                                  'stored_by_scope': stats.get('stored_by_scope'), 'stored_documents': stats.get('stored_documents'),
                                  'read_target': self.api('GET', '/read-load').get('target_rate')}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--file', default='deploy/docker-compose.sharded-replicated.yml')
    parser.add_argument('--env-file', default='.env')
    parser.add_argument('--url', default='http://127.0.0.1:8084')
    parser.add_argument('--out', default='artifacts/defense/rehearsal.json')
    parser.add_argument('--search-only', action='store_true', help='лише пошук і картки; оновлює цей блок у наявному JSON')
    options = parser.parse_args()
    r = Rehearsal(cs_ops.Stand(options.file, options.env_file, options.url))
    if options.search_only:
        path = cs_ops.ROOT / options.out
        path.parent.mkdir(parents=True, exist_ok=True)
        saved = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        r.search_and_cards()
        saved['search_and_cards'] = r.result['search_and_cards']
        path.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding='utf-8')
        return 0
    job_id = None
    try:
        job_id = r.write_and_read()
        r.primary_failover(job_id)
        r.whole_shard_outage(job_id)
        r.finish_job(job_id)
        r.search_and_cards()
        r.purge()
    finally:
        r.api('PATCH', '/read-load', {'target_rate': 0}, tolerate=True)
        if job_id:
            r.api('POST', f'/replays/{job_id}/cancel', tolerate=True)
        r.result['finished_at'] = datetime.now(timezone.utc).isoformat()
        r.result['log'] = LOG
        path = cs_ops.ROOT / options.out
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(r.result, ensure_ascii=False, indent=2), encoding='utf-8')
        print('saved', path)
    return 0


if __name__ == '__main__':
    sys.exit(main())
