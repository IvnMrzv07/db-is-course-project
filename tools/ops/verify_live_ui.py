"""Real Edge checks on an isolated 3x3 stack. Requires playwright, psutil, httpx and Edge."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright
import psutil


def until(check, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            value = check()
            if value:
                return value
        except httpx.HTTPError:
            pass
        time.sleep(2)
    raise TimeoutError(f'Condition not met after {seconds}s: {check}')


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class Stand:
    def __init__(self, args, page):
        url = urlsplit(args.url)
        if url.hostname not in ('localhost', '127.0.0.1') or not args.project.startswith('cs-'):
            raise ValueError('Use a dedicated, local cs- project')
        self.args = args
        self.page = page
        self.out = Path(args.out)
        self.out.mkdir(exist_ok=True, parents=True)
        self.errors = []
        self.responses = []
        self.data = {'started': utc(), 'project': args.project, 'page_errors': self.errors, 'http_errors': self.responses}
        env = dict(line.split('=', 1) for line in Path(args.env_file).read_text().splitlines()
                   if '=' in line and not line.startswith('#'))
        self.token = env['OPERATOR_TOKEN']
        self.client = httpx.Client(base_url=args.url.rstrip('/')+'/api/v1/', timeout=18, trust_env=False,
                                   headers={'Authorization': 'Bearer '+self.token})
        self.page.on('pageerror', lambda exc: self.errors.append(str(exc)[:240]))
        self.page.on('response', lambda r: self.responses.append([r.status, urlsplit(r.url).path]) if r.status >= 400 else None)
        self.page.set_default_timeout(25000)
        expect.set_options(timeout=22000)

    def save(self):
        path = self.out / 'results.tmp'
        path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding='utf-8')
        path.replace(self.out / 'results.json')

    def api(self, path, method='GET', **body):
        response = self.client.request(method, path, json=body or None)
        response.raise_for_status()
        return response.json()

    def docker(self, *args):
        return subprocess.check_output(['docker', *args], text=True, timeout=120).strip()

    def container(self, service):
        name = f'{self.args.project}-{service}-1'
        labels = self.docker('inspect', '-f', '{{index .Config.Labels "com.docker.compose.project"}}', name)
        assert labels == self.args.project
        return name

    def preflight(self):
        if not __debug__:
            raise RuntimeError('This verification script requires Python assertions')
        port = urlsplit(self.args.url).port or 80
        bindings = self.docker('port', self.container('web'), '80/tcp').splitlines()
        if f'127.0.0.1:{port}' not in bindings:
            raise ValueError('The URL must match this project’s loopback web port')
        config = self.api('cluster/status')
        shards = config['shards']
        assert config['status'] == 'ok' and len(shards) == 3
        assert all(len(s['members']) == 3 and sum(m['primary'] for m in s['members']) == 1 for s in shards)
        assert self.api('search/status')['documents'] == 100000
        assert self.api('search?q=Vitality&cache=false')['total'] == 636
        assert not any(self.api('replays/pressure')['levels'].values())
        assert not self.api('read-load')['target_rate']
        assert not any(x['status'] == 'running' for x in self.api('replays')['items'])
        self.data['members'] = {s['id']: s['hosts'] for s in shards}
        self.data['initial'] = self.api('corpus/statistics')['stored_by_scope']
        self.page.goto(self.args.url, wait_until='domcontentloaded')
        self.page.locator('button.document').first.wait_for()

    def shot(self, name, locator=None):
        target = locator if locator is not None else self.page
        target.screenshot(path=str(self.out / (name+'.png')), animations='disabled', caret='hide')

    def tab(self, name):
        self.page.locator('nav[aria-label="Основна навігація"] button').filter(has_text=name).click()

    def login(self):
        self.tab('Імпорт')
        self.page.locator('.access-card input[minlength]').fill(self.token)
        self.page.get_by_role('button', name='Підключитися').click()
        expect(self.page.locator('.pressure > .table-wrap tbody tr')).to_have_count(3)
        self.page.locator('.import-form select option[value="load-cs"]').wait_for(state='attached')

    def action(self, button, url, method='POST'):
        with self.page.expect_response(lambda r: urlsplit(r.url).path == '/api/v1/'+url and r.request.method == method) as event:
            button.click()
        assert event.value.ok, (url, event.value.status)
        return event.value.json()

    def start(self, source, rate):
        form = self.page.locator('.import-form')
        form.locator('select').select_option(source)
        form.locator('input[type=checkbox]').set_checked(rate == 0)
        if rate:
            form.locator('input[type=number]').fill(str(rate))
        job = self.action(form.locator('button.primary'), 'replays')
        self.data['job'] = job['id']
        self.save()
        return job

    def verify(self, job):
        path = 'replays/'+job['id']
        def drained():
            state = self.api(path)
            return state if state['backlog'] == 0 else None
        final = until(drained, 300)
        assert final['produced'] == final['inserted'] == final['checkpoint'] > 0, final['status']
        result = json.loads(self.docker('exec', self.container('content_api'), 'python', '-m',
                                        'content_service.manage', 'verify', '--job', job['id'],
                                        '--created-at', job['created_at'], '--confirmed', str(final['checkpoint']),
                                        '--produced', str(final['produced'])))
        assert result['ok']
        self.data['verified'] = result
        if final['status'] == 'paused':
            self.api(path+'/cancel', 'POST')
        self.data['final'] = self.api('corpus/statistics')['stored_by_scope']
        assert self.data['final']['load-cs'] - self.data['initial'].get('load-cs', 0) == final['produced']
        assert not any(self.api('replays/pressure')['levels'].values())
        self.save()


def load(s):
    p, a = s.page, s.args
    s.login()
    read = p.locator('.read-load-controls')
    read.locator('input[type=number]').fill(str(a.read_rate))
    job = None
    samples, timeline = {}, []
    s.data.update(target=a.read_rate, write_target=a.write_rate, timeline=timeline, samples=samples)
    psutil.cpu_percent()
    try:
        s.action(read.locator('button.primary'), 'read-load', 'PATCH')
        until(lambda: (s.api('read-load')['current'] or {}).get('reads_per_sec', 0))
        # Record a warmup independently from the timed import.
        p.wait_for_timeout(12000)
        s.data['warmup'] = [[x['at'], x['reads'], x['errors']] for x in s.api('read-load')['history']
                            if x['target_rate'] == a.read_rate]
        job = s.start('load-cs', a.write_rate)
        path = 'replays/'+job['id']
        panel = p.locator('article.job').filter(has_text=job['id'][:8])
        panel.wait_for()
        assert job['target_rate'] == a.write_rate
        start = time.monotonic()
        first = s.api(path)
        after = s.api('read-load')['current']['at']
        s.data.update(initial_inserted=first['inserted'], measurement_start=utc())
        zoom = set()
        next_search = start
        while time.monotonic() - start < a.seconds:
            t = time.monotonic()
            point = dict(at=utc(), sec=round(t-start, 1), free_mib=psutil.virtual_memory().available >> 20,
                         cpu=psutil.cpu_percent())
            timeline.append(point)
            try:
                state = s.api(path)
                point.update({k: state[k] for k in ('produced', 'inserted', 'backlog', 'checkpoint')})
                assert state['status'] == 'running', state['status']
                status = s.api('read-load')
                for row in status['history']:
                    if row['at'] > after and row['target_rate'] == a.read_rate:
                        samples[row['at']] = [row[k] for k in ['reads', 'reads_per_sec', 'p95_ms', 'errors', 'retries']]
                if t >= next_search:
                    info = s.api('corpus/statistics')
                    point['lanes'] = {k: v['stored_documents'] for k,v in info['ledgers'].items() if k}
                    point['search'] = s.api('search?q=Vitality&cache=false')['total']
                    point['zoom'] = any((pr.info['name'] or '').lower() == 'zoom.exe'
                                        for pr in psutil.process_iter(['name']))
                    zoom.add(point['zoom'])
                    print(point, flush=True)
                    next_search = t+29
            except httpx.HTTPError as exc:
                point['error'] = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    point.update(status=exc.response.status_code, url=exc.request.url.path)
            if len(timeline) == 3 or (t-start >= a.seconds/2 and 'ui' not in s.data):
                pressure = p.locator('section.pressure')
                rows = pressure.locator(':scope > .table-wrap tbody tr').all_inner_texts()
                if len(timeline) == 3:
                    s.shot('loading', pressure)
                else:
                    s.data['ui'] = {'shards': rows, 'reader': p.locator('.read-load-stats').inner_text()}
                    s.shot('during', pressure)
                    s.shot('reader', p.locator('section[aria-label="Фонове читання"]'))
                    s.shot('job', panel)
            s.save()
            p.wait_for_timeout(int(max(0, min(6-(time.monotonic()-t), start+a.seconds-time.monotonic()))*1000))
        end = s.api(path)
        duration = time.monotonic()-start
        for row in s.api('read-load')['history']:
            if row['at'] > after and row['target_rate'] == a.read_rate:
                samples[row['at']] = [row[k] for k in ['reads', 'reads_per_sec', 'p95_ms', 'errors', 'retries']]
        s.data.update(duration_s=round(duration,2), writes=end['inserted']-first['inserted'],
                      write_rate=round((end['inserted']-first['inserted'])/duration,2),
                      reads=sum(v[0] for v in samples.values()), errors=sum(v[3] for v in samples.values()),
                      retries=sum(v[4] for v in samples.values()), end_backlog=end['backlog'],
                      zoom_open=zoom=={True}, samples_schema=['reads','reads_per_sec','p95_ms','errors','retries'])
        s.save()
        s.action(panel.get_by_role('button', name=re.compile('Призупинити')), path+'/pause')
        s.action(read.locator('button[type=button]'), 'read-load', 'PATCH')
    finally:
        try:
            if job and s.api(path)['status'] == 'running':
                s.api(path+'/pause', 'POST')
        finally:
            s.api('read-load', 'PATCH', target_rate=0)
    s.verify(job)
    assert s.data['reads'] > 0 and s.data['writes'] > 0 and s.data['errors'] == 0
    assert any('search' in x for x in timeline)
    assert all(x.get('search',636) == 636 and 'error' not in x for x in timeline)
    assert not s.responses, s.responses
    assert max(t['backlog'] for t in timeline) <= s.api('replays/pressure')['job_limit']


def filters(s):
    p = s.page
    dates = p.locator('.filters input[type=date]')
    cards = p.locator('.documents button.document')
    heading = p.locator('.results-heading > span').first
    paging = p.locator('.pagination > span').first
    submit = p.locator('.search-row button.primary')
    checks = s.data['filters'] = {}

    def result(name, count=None, page=1):
        p.locator('.documents[aria-busy=false]').wait_for(state='attached')
        expect(heading).to_contain_text('документів')
        total = int(''.join(re.findall(r'\d', heading.inner_text())))
        if count is not None:
            assert total == count, (name, total, count)
        pages = max(1, (total+19)//20)
        expect(paging).to_have_text(f'Сторінка {page} із {pages}')
        expect(cards).to_have_count(min(20, max(0, total-20*(page-1))))
        checks[name] = {'total': total, 'page': page, 'pages': pages}
        s.save()
        print(name, checks[name], flush=True)

    def browse(button=submit):
        with p.expect_response(lambda r: urlsplit(r.url).path == '/api/v1/documents') as event:
            button.click()
        assert event.value.ok
        p.locator('.documents[aria-busy=false]').wait_for(state='attached')

    result('initial', 20675)
    dates.nth(0).fill('2024-01-01')
    dates.nth(1).fill('2024-01-31')
    browse()
    result('january', 666)
    assert all('2024-01-' in x for x in p.locator('.doc-meta').all_inner_texts())
    p.locator('section.panel').first.scroll_into_view_if_needed()
    p.locator('.search-row').evaluate('el => el.scrollIntoView({block:"start"})')
    s.shot('january')
    first = cards.first.inner_text()
    browse(p.get_by_role('button', name=re.compile('Далі')))
    result('next', 666, 2)
    assert cards.first.inner_text() != first
    browse(p.get_by_role('button', name=re.compile('Назад')))
    result('previous', 666)
    assert cards.first.inner_text() == first
    cards.first.click()
    expect(p.locator('dialog[open]')).to_be_visible()
    p.keyboard.press('Escape')
    expect(p.locator('dialog')).not_to_be_visible()
    dates.nth(1).fill('2024-12-31')
    browse()
    result('year', 8547)
    p.locator('.search-row').evaluate('el => el.scrollIntoView({block:"start"})')
    s.shot('year')
    dates.nth(0).fill('2025-01-01')
    submit.click()
    assert not dates.nth(1).evaluate('e => e.validity.valid')
    checks['invalid_range_blocked'] = True
    browse(p.get_by_role('button', name='Скинути фільтри'))
    result('reset', 20675)
    p.get_by_label('Команда', exact=True).fill('Team Vitality')
    browse()
    result('team')
    assert all('Team Vitality' in txt for txt in cards.all_inner_texts())
    p.locator('.filters select').select_option('series')
    browse()
    result('series', 196)
    assert all('ПІДСУМОК МАТЧУ' in txt for txt in cards.all_inner_texts())
    p.locator('.filters select').select_option('map')
    browse()
    result('maps')
    assert checks['maps']['total'] + 196 == checks['team']['total']
    assert all('РЕЗУЛЬТАТ КАРТИ' in txt for txt in cards.all_inner_texts())
    # Page 6 crosses the threshold for the two-step query. Check for an ordered,
    # non-overlapping continuation of the initial 100 items.
    first_100 = s.api('documents?team=Team%20Vitality&document_type=map&page_size=100')['items']
    for n in range(2, 7):
        browse(p.get_by_role('button', name=re.compile('Далі')))
        result('map_page_'+str(n), checks['maps']['total'], n)
    deep = s.api('documents?team=Team%20Vitality&document_type=map&page=6')['items']
    assert len(first_100) == 100 and len(deep) == 20
    ids = [x['id'] for x in first_100 + deep]
    assert ids == sorted(set(ids))
    assert cards.locator('h3').all_text_contents() == [x['title'] for x in deep]
    p.get_by_label('Турнір', exact=True).fill('nonexistent-event-00000000')
    browse()
    result('empty', 0)
    expect(p.locator('.empty')).to_be_visible()
    s.tab('Повнотекстовий')
    expect(p.locator('.index-pill')).to_contain_text('GREEN')
    p.get_by_label('Пошуковий запит').fill('Vitality')
    fields = p.locator('.search-filters select')
    fields.nth(1).select_option('kaggle-cs')

    def search(name):
        with p.expect_response(lambda r: urlsplit(r.url).path == '/api/v1/search' and 'q=Vitality' in r.url) as event:
            submit.click()
        assert event.value.ok
        data = event.value.json()
        expect(heading).to_have_text(re.compile(str(data['total'])+' документів'))
        expect(p.locator('button.search-hit').first).to_be_visible()
        checks[name] = data['total']
        s.save()
        return data
    all_hits = search('fulltext')
    assert all_hits['total'] == 636
    expect(p.locator('button.search-hit mark').first).to_be_visible()
    fields.nth(2).select_option('map')
    fields.nth(3).select_option('Mirage')
    subset = search('mirage')
    assert 0 < subset['total'] < all_hits['total']
    assert all('mirage' in txt.lower() for txt in p.locator('button.search-hit').all_inner_texts())
    p.locator('.search-row').evaluate('el => el.scrollIntoView({block:"start"})')
    s.shot('mirage')
    p.get_by_label('Пошуковий запит').fill('zzznomatch00000000000')
    submit.click()
    expect(p.locator('.empty')).to_be_visible()
    s.login()
    pressure = p.locator('section.pressure')
    rows = pressure.locator(':scope > .table-wrap tbody tr')
    expected = s.api('corpus/statistics')['ledgers']
    s.data['rows'] = rows.all_inner_texts()
    for r in rows.all():
        lane = r.locator('th').inner_text().split()[0].lower()
        number = r.locator('td').first.inner_text().splitlines()[0]
        assert int(re.sub(r'\D','', number)) == expected[lane]['stored_documents'], (lane,number)
    pressure.locator('summary').filter(has_text='RabbitMQ').click()
    queues = pressure.locator('details table').first.locator('tbody tr')
    expect(queues).to_have_count(len(s.api('replays/pressure')['queues']))
    s.data['queues'] = queues.all_inner_texts()
    assert len(s.data['queues']) >= 12
    s.shot('queues', pressure)
    s.tab('Журнал')
    nodes = p.locator('.cluster-node')
    expect(nodes).to_have_count(12)
    expect(p.locator('.cluster-node.role-primary')).to_have_count(4)
    expect(p.locator('.cluster-node.role-secondary')).to_have_count(8)
    expect(p.locator('.log-table tbody tr').first).to_be_visible()
    s.data['members_visible'] = nodes.count()
    s.data['roles'] = p.locator('.cluster-card h3').all_inner_texts()
    s.shot('cluster', p.locator('section.cluster'))
    assert not s.responses, s.responses


def files(s):
    """Only modifies the isolated fixture volume and process-specific log paths. Restore in finally."""
    p = s.page
    api = s.container('content_api')
    worker = s.container('ingestion_worker')
    volume = s.args.project + '_ui3_fixture'
    for name in [worker, s.container('ingestion_api')]:
        mounts = json.loads(s.docker('inspect', '-f', '{{json .Mounts}}', name))
        assert any(m['Destination']=='/data' and m.get('Name') == volume and not m['RW'] for m in mounts)
    image = s.docker('inspect', '-f', '{{.Config.Image}}', worker)
    s.login()
    search = 'search?q=Vitality&cache=false'

    def fixture(code):
        return s.docker('run', '--rm', '-v', volume+':/test', '--entrypoint', 'python', image,
                        '-c', """from pathlib import Path
src=Path('/test/kaggle-cs.jsonl')
hold=Path('/test/kaggle-cs.original')
""" + code)

    def logcmd(code):
        return s.docker('exec', api, 'python', '-c', """from pathlib import Path
import os
folder=Path('/runtime-logs')
log=folder/('content_api.'+os.environ['HOSTNAME']+'.1.jsonl')
hold=folder/'ui-test-original-log'
level=folder/'content_api.level'
""" + code)

    def service_ok():
        total = s.api(search)['total']
        assert total == 636 and len(s.api('documents?page_size=5')['items']) == 5
        return total

    # Interrupt an active duplicate import. A valid source must resume without creating new documents.
    job = s.start('kaggle-cs', 30)
    path = 'replays/'+job['id']
    missing = s.data['input'] = {}
    try:
        until(lambda: s.api(path)['duplicates'] > 0)
        fixture('assert src.is_file() and not hold.exists();src.rename(hold)')
        try:
            warning = p.locator('.pressure [role=alert]').filter(has_text='kaggle-cs')
            expect(warning).to_be_visible(timeout=45000)
            expect(p.locator('.import-form button.primary')).to_be_disabled()
            missing['ui'] = warning.inner_text()
            missing['search'] = service_ok()
            assert any(x['id']=='synthetic-cs' for x in s.api('snapshots'))
            assert not any(x['id']=='kaggle-cs' for x in s.api('snapshots'))
            s.shot('missing', p.locator('section.pressure'))
            missing['held'] = s.api(path)['produced']
            fixture("assert not src.exists() and hold.is_file();src.open('xb').write(b'invalid-test-input')")
            p.wait_for_timeout(8500)
            missing['corrupt'] = s.api(path)['produced']
            assert missing['corrupt'] == missing['held']
            assert not any(x['id']=='kaggle-cs' for x in s.api('snapshots'))
            s.save()
        finally:
            fixture("""assert hold.is_file()
if src.exists(): assert src.read_bytes()==b'invalid-test-input'
hold.replace(src)""")
        expect(p.locator('.import-form button.primary')).to_be_enabled(timeout=45000)
        expect(warning).not_to_be_visible(timeout=45000)
        until(lambda: s.api(path)['duplicates'] > missing['held'])
        s.action(p.locator('article.job').filter(has_text=job['id'][:8]).get_by_role(
            'button', name=re.compile('Призупинити')), path+'/pause')
        until(lambda: not s.api(path)['backlog'])
        resumed = s.api(path)
        assert resumed['produced'] == resumed['checkpoint'] == resumed['duplicates'] and not resumed['inserted']
        missing['recovered_duplicates'] = resumed['duplicates']
        s.save()
        print('input',missing,flush=True)
    finally:
        if s.api(path)['status']=='running':
            s.api(path+'/pause','POST')
        if s.api(path)['status']=='paused' and not s.api(path)['backlog']:
            s.api(path+'/cancel','POST')

    s.tab('Журнал')
    settings = p.locator('.log-settings')
    settings.locator('select').first.select_option('content_api')
    level = s.api('logs?limit=1')['levels']['content_api']
    settings.locator('select').last.select_option('WARNING' if level=='INFO' else 'INFO')
    check = s.data['logs'] = {}
    # Put directories in place of the two files, even root cannot write to them as regular files.
    logcmd("""assert log.is_file() and not hold.exists() and not level.is_dir()
prior=folder/'ui-test-old-level'
assert not prior.exists()
log.rename(hold)
try:
    if level.exists(): level.rename(prior)
    log.mkdir()
    level.mkdir()
except BaseException:
    if log.is_dir(): log.rmdir()
    hold.rename(log)
    if prior.exists(): prior.rename(level)
    raise""")
    try:
        p.wait_for_timeout(2600)
        before = logcmd('print(hold.stat().st_size)')
        check['search'] = service_ok()
        with p.expect_response(lambda r: r.url.endswith('/logs/content_api/level')) as event:
            settings.locator('button').click()
        check['config_http'] = event.value.status
        assert event.value.status == 503
        expect(p.get_by_text(re.compile('Не вдалося записати налаштування журналу'))).to_be_visible()
        p.wait_for_timeout(1800)
        check['old_file_stopped'] = before == logcmd('print(hold.stat().st_size)')
        assert check['old_file_stopped']
        s.shot('blocked-log', p.locator('section[aria-label="Живі логи"] .log-settings').locator('..').locator('.hint[role=status]'))
        check['console_warning'] = 'Live log unavailable' in subprocess.run(
            ['docker','logs','--since','2m',api], stderr=subprocess.STDOUT, stdout=subprocess.PIPE, encoding='utf-8', errors='replace', timeout=25
        ).stdout
    finally:
        logcmd("""level.rmdir()
log.rmdir()
hold.rename(log)
prior=folder/'ui-test-old-level'
if prior.exists(): prior.rename(level)""")
    p.wait_for_timeout(2200)
    settings.locator('select').last.select_option(level)
    result = s.action(settings.locator('button'), 'logs/content_api/level','PATCH')
    assert result['level'] == level
    check['restored_level'] = level
    service_ok()
    until(lambda: int(logcmd('print(log.stat().st_size)')) > int(before))
    check['logging_resumed'] = True
    print('logs',check,flush=True)
    assert s.api('corpus/statistics')['stored_by_scope']==s.data['initial']
    assert s.responses and all(x == [503,'/api/v1/logs/content_api/level'] for x in s.responses)


def outage(s):
    p = s.page
    lane = 'shard3-rs'
    servers = [s.container('shard3'+x) for x in 'abc']
    ingestion = s.container('ingestion_api')
    def spill(code):
        s.docker('exec', ingestion, 'python', '-c', """from pathlib import Path
import os
p = Path(os.environ['SPILL_DIR'])
assert str(p)=='/spill/ui3'
old = p.with_name('ui3-prev')
""" + code)

    s.login()
    spill("assert not old.exists() and (not p.exists() or p.is_dir())")
    job = s.start('load-cs', 0)
    path = 'replays/'+job['id']
    pressure = p.locator('section.pressure')
    controls = pressure.locator('.job-controls').filter(has_text=lane)
    def expand():
        if not controls.is_visible():
            pressure.locator('summary').filter(has_text='Керування').click()
        expect(controls).to_be_visible()
    def counts():
        return s.api('replays/pressure')['levels'][lane]
    info = s.data['outage'] = {}
    try:
        until(lambda: s.api(path)['inserted'] >= 500)
        s.docker('stop','-t','35',*servers)
        expect(pressure.get_by_text(re.compile('shard3-rs.*80'))).to_be_visible(timeout=90000)
        expect(pressure.get_by_text('Немає зв’язку')).to_be_visible(timeout=40000)
        info['rows'] = pressure.locator(':scope > .table-wrap tbody tr').all_inner_texts()
        info['alerts'] = pressure.locator('[role=alert]').all_inner_texts()
        s.shot('warning', pressure)
        s.save()
        panel = p.locator('article.job').filter(has_text=job['id'][:8])
        s.action(panel.get_by_role('button', name=re.compile('Призупинити')),path+'/pause')
        s.tab('Корпус')
        warning = p.locator('section.panel [role=status].warn')
        expect(warning).to_be_visible(timeout=40000)
        assert p.locator('button.document').count()
        info['partial'] = warning.inner_text()
        warning.scroll_into_view_if_needed()
        s.shot('partial')
        s.tab('Повнотекстовий')
        p.get_by_label('Пошуковий запит').fill('Vitality')
        p.locator('.search-row button.primary').click()
        expect(p.locator('.results-heading').first).to_contain_text('636')
        info['uncached'] = s.api('search?q=Vitality&cache=false')['total']
        assert info['uncached'] == 636
        s.tab('Журнал')
        expect(p.locator('.cluster .notice.warn')).to_be_visible(timeout=40000)
        s.shot('degraded', p.locator('section.cluster'))
        s.tab('Імпорт')
        expect(pressure.get_by_text(re.compile('shard3-rs.*80'))).to_be_visible()
        expand()
        export = controls.get_by_role('button',name='На диск')
        expect(export).to_be_enabled()
        info['before'] = counts()
        spill("""if p.exists(): p.rename(old)
try: p.touch(exist_ok=False)
except BaseException:
    if old.exists(): old.rename(p)
    raise""")
        try:
            with p.expect_response(lambda r: r.url.endswith('replays/pressure') and r.request.method=='POST') as response:
                export.click()
            info['export_http'] = response.value.status
            assert response.value.status == 503
            expect(pressure.locator('[role=status]')).to_contain_text('Не вдалося')
            info['after'] = counts()
            assert info['before'] == info['after']
            s.shot('blocked-spill',pressure)
            s.save()
        finally:
            spill("""assert p.is_file() and p.stat().st_size==0
p.unlink()
if old.exists(): old.rename(p)""")
        moved = s.action(export,'replays/pressure')
        info['exported'] = moved['documents']
        assert moved['documents'] > 0 and counts()['parked'] == moved['documents']
        s.save()
    finally:
        s.docker('start',*servers)
        if s.api(path)['status']=='running':
            s.api(path+'/pause','POST')
        until(lambda: s.api('cluster/status')['status']=='ok',180)
    expect(controls.locator('strong')).to_be_attached()
    info['restored'] = 0
    while counts().get('parked',0):
        expand()
        restore = controls.get_by_role('button',name='Повернути в чергу')
        expect(restore).to_be_enabled()
        restored = s.action(restore,'replays/pressure')
        assert restored['documents']
        info['restored'] += restored['documents']
    assert info['exported'] == info['restored']
    s.verify(job)
    expect(pressure.get_by_text('Доступний',exact=True)).to_have_count(3,timeout=45000)
    s.shot('recovered',pressure)
    assert s.responses == [[503,'/api/v1/replays/pressure']], s.responses


def aggregate(s):
    """Wait through the default distributed query, including JavaScript mapReduce."""
    p = s.page
    with p.expect_response(lambda r: urlsplit(r.url).path == '/api/v1/distributed/map-reduce',
                           timeout=95000) as event:
        s.tab('Розподілені запити')
    result = event.value
    assert result.ok, result.status
    body = result.json()
    visible = p.locator('.dist-result[aria-busy=false]')
    expect(visible.locator('.shard-card')).to_have_count(3)
    expect(visible.locator('.check-card.ok')).to_have_count(2)
    expect(visible.locator(':scope > .table-wrap > table > tbody > tr')).to_have_count(len(body['rows']))
    assert body['comparison']['equal'] and body['coverage']['consistent'] and body['matched_documents'] > 0
    assert body['rows'] and len(body['executions']) == 2 and not s.responses
    s.data['aggregation'] = {
        'matched_documents': body['matched_documents'], 'groups': len(body['rows']),
        'shards': visible.locator('.shard-card strong').all_inner_texts(),
        'checks': visible.locator('.check-card').all_inner_texts(),
        'times_ms': {e['engine']: e['elapsed_ms'] for e in body['executions']},
    }
    visible.evaluate('el => el.scrollIntoView({block:"start"})')
    s.shot('aggregation')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--seconds', type=int, default=600)
    parser.add_argument('--read-rate', type=int, default=50)
    parser.add_argument('--write-rate', type=int, default=0, help='documents per second, 0 for MAX')
    parser.add_argument('case', choices=['load','filters','files','outage','aggregate'])
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='msedge', headless=True, args=['--lang=uk-UA'])
        s = Stand(args, browser.new_page(viewport={'width': 1440, 'height': 960}, locale='uk-UA'))
        try:
            s.preflight()
            {'load':load,'filters':filters,'files':files,'outage':outage,'aggregate':aggregate}[args.case](s)
            assert not s.errors
            s.data['passed'] = True
        except Exception:
            if not s.page.locator('.access-card input[minlength]').count():
                try:
                    s.shot('failure')
                except Exception:
                    pass
            raise
        finally:
            s.data['finished'] = utc()
            s.save()
            s.client.close()
            browser.close()


if __name__ == '__main__':
    main()
