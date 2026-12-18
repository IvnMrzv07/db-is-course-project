"""FastAPI-сервіс демонстрації відмов (знімний модуль, лише для стенда cs-sharded-replicated).

Працює тільки з білим списком COMPONENTS; будь-який інший контейнер недоступний.
Усі маршрути під /api/v1/ops потребують Bearer OPERATOR_TOKEN. DEMO_OPS_ENABLED=0 вимикає модуль:
статус відповідає {"enabled": false}, дії — 404.
"""
import asyncio
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from pymongo import MongoClient
from pymongo.errors import AutoReconnect, OperationFailure

from ops_control.docker_engine import DockerEngine

log = logging.getLogger('ops_control')
SHARD_PORT = 27018


def shard(name, members):
    # 30 с: під записом mongod не встигає штатно завершитися за 10 с і отримує SIGKILL (код 137).
    return {'kind': 'shard', 'label': name, 'services': members, 'stop_seconds': 30}


def single(label, service, seconds=10):
    return {'kind': 'service', 'label': label, 'services': [service], 'stop_seconds': seconds}


COMPONENTS = {
    'shard1-rs': shard('shard1-rs', ['shard1a', 'shard1b', 'shard1c']),
    'shard2-rs': shard('shard2-rs', ['shard2a', 'shard2b', 'shard2c']),
    'shard3-rs': shard('shard3-rs', ['shard3a', 'shard3b', 'shard3c']),
    'primary': {'kind': 'primary', 'label': 'PRIMARY shard2-rs', 'services': ['shard2a', 'shard2b', 'shard2c'],
                'stop_seconds': 30},
    'redis': single('redis', 'redis'),
    'elasticsearch': single('elasticsearch', 'elasticsearch'),
    'rabbitmq': single('rabbitmq', 'rabbitmq'),
    'content_worker': single('content_worker', 'content_worker', 35),  # stop_grace_period 35 s у compose
}
ACTIONS = ('stop', 'start')


def enabled():
    return os.getenv('DEMO_OPS_ENABLED', '1') not in ('0', 'false', 'no', '')


def member_hello(service, timeout_ms=1500):
    """Стан члена набору реплік через пряме з'єднання: PRIMARY / SECONDARY / OTHER і поточний primary."""
    client = MongoClient(f'mongodb://{service}:{SHARD_PORT}/?directConnection=true',
                         serverSelectionTimeoutMS=timeout_ms, connectTimeoutMS=timeout_ms, socketTimeoutMS=timeout_ms * 2)
    try:
        hello = client.admin.command('hello')
        role = 'PRIMARY' if hello.get('isWritablePrimary') else 'SECONDARY' if hello.get('secondary') else 'OTHER'
        return {'role': role, 'primary': (hello.get('primary') or '').split(':')[0] or None}
    finally:
        client.close()


def member_validate(service):
    client = MongoClient(f'mongodb://{service}:{SHARD_PORT}/?directConnection=true', serverSelectionTimeoutMS=5000,
                         socketTimeoutMS=300000)
    try:
        return bool(client.content.command('validate', 'source_documents').get('valid'))
    finally:
        client.close()


# Перевибори PRIMARY (повернений член з вищим пріоритетом) переривають validate: код 11602 тощо.
INTERRUPTED = {189, 10107, 11600, 11601, 11602, 13435, 13436}


def retryable(exc):
    return isinstance(exc, AutoReconnect) or (isinstance(exc, OperationFailure) and exc.code in INTERRUPTED)


def short_error(exc):
    if isinstance(exc, OperationFailure):
        return f'{(exc.details or {}).get("errmsg") or exc} (код {exc.code})'
    return str(exc)


def shared_locks():
    """Одне блокування на компоненти зі спільними контейнерами (shard2-rs і PRIMARY shard2-rs).

    Інакше паралельні «Вимкнути» shard2-rs і «Повернути» PRIMARY зупиняли б і запускали ті самі члени одночасно.
    """
    locks = {}
    for key, spec in COMPONENTS.items():
        shared = next((locks[other] for other in locks if set(COMPONENTS[other]['services']) & set(spec['services'])), None)
        locks[key] = shared or asyncio.Lock()
    return locks


class Operations:
    """Фонові дії над компонентами: одна дія на компонент одночасно, результат видно в /status."""

    def __init__(self, docker, hello=member_hello, validate=member_validate, clock=time.monotonic):
        self.docker, self.hello, self.validate, self.clock = docker, hello, validate, clock
        self.tasks, self.locks, self.election = {}, shared_locks(), None
        self.running = set()

    def _task(self, key, action, status, message):
        previous = self.tasks.get(key, {})
        self.tasks[key] = {'action': action, 'status': status, 'message': message,
                           'started': previous.get('started') if status != 'running' else time.time(),
                           'finished': time.time() if status != 'running' else None}

    async def submit(self, key, action):
        lock = self.locks[key]
        if lock.locked():
            raise HTTPException(409, 'Попередня дія з цим компонентом (або з тими самими контейнерами) ще виконується')
        await lock.acquire()
        self._task(key, action, 'running', 'Виконується…')

        async def run():
            try:
                message = await getattr(self, f'_{COMPONENTS[key]["kind"]}_{action}')(key)
                self._task(key, action, 'ok', message)
            except Exception as exc:  # показуємо оператору, а не валимо сервіс
                log.exception('ops %s %s failed', key, action)
                self._task(key, action, 'error', f'Помилка: {short_error(exc)}'[:300])
            finally:
                lock.release()
        job = asyncio.create_task(run())
        self.running.add(job)
        job.add_done_callback(self.running.discard)

    async def _containers(self, key):
        found = await self.docker.containers()
        missing = [s for s in COMPONENTS[key]['services'] if s not in found]
        if missing:
            raise RuntimeError('немає контейнерів ' + ', '.join(missing))
        return {s: found[s] for s in COMPONENTS[key]['services']}

    async def _stop_all(self, key, services=None):
        containers = await self._containers(key)
        seconds = COMPONENTS[key]['stop_seconds']
        targets = [c for s, c in containers.items() if (services is None or s in services) and c['state'] == 'running']
        await asyncio.gather(*(self.docker.stop(c['id'], seconds) for c in targets))
        return len(targets)

    async def _start_all(self, key):
        containers = await self._containers(key)
        targets = [c for c in containers.values() if c['state'] != 'running']
        await asyncio.gather(*(self.docker.start(c['id']) for c in targets))
        return len(targets)

    async def _service_stop(self, key):
        stopped = await self._stop_all(key)
        return 'Зупинено' if stopped else 'Вже зупинено'

    async def _service_start(self, key):
        started = await self._start_all(key)
        return 'Запущено' if started else 'Вже працює'

    async def _shard_stop(self, key):
        stopped = await self._stop_all(key)
        return f'Зупинено членів: {stopped} з 3'

    async def _validate_members(self, key, deadline=180):
        results = []
        for service in COMPONENTS[key]['services']:
            for attempt in range(1, 6):
                await self._wait_member(service, deadline)
                try:
                    valid = await asyncio.to_thread(self.validate, service)
                    break
                except Exception as exc:
                    if not retryable(exc) or attempt == 5:
                        raise
                    log.warning('validate %s interrupted (%s), retry %s', service, short_error(exc), attempt)
                    await asyncio.sleep(2)
            results.append(f'{service} {"ok" if valid else "НЕ valid"}')
        return 'validate: ' + ', '.join(results)

    async def _wait_member(self, service, deadline):
        limit = self.clock() + deadline
        while True:
            try:
                if (await asyncio.to_thread(self.hello, service))['role'] in ('PRIMARY', 'SECONDARY'):
                    return
            except Exception:
                pass
            if self.clock() > limit:
                raise RuntimeError(f'{service} не повернувся в набір реплік за {deadline} с')
            await asyncio.sleep(1)

    async def _shard_start(self, key):
        started = await self._start_all(key)
        self._task(key, 'start', 'running', f'Запущено членів: {started}. Чекаємо на набір реплік і validate…')
        return f'Запущено членів: {started}. ' + await self._validate_members(key)

    def current_primary(self, key='primary', running=None):
        for service in COMPONENTS[key]['services']:
            if running is not None and service not in running:
                continue
            try:
                primary = self.hello(service, 1000)['primary']
                if primary:
                    return primary
            except Exception:
                continue
        return None

    async def _primary_stop(self, key):
        containers = await self._containers(key)
        running = {s for s, c in containers.items() if c['state'] == 'running'}
        old = await asyncio.to_thread(self.current_primary, key, running)
        if not old:
            raise RuntimeError('у shard2-rs зараз немає PRIMARY')
        others = running - {old}
        started = self.clock()
        stopping = asyncio.create_task(self._stop_all(key, {old}))
        new = None
        while self.clock() - started < 120:
            await asyncio.sleep(0.5)
            candidate = await asyncio.to_thread(self.current_primary, key, others)
            if candidate and candidate != old:
                new = candidate
                break
        await stopping
        seconds = round(self.clock() - started, 1)
        if not new:
            raise RuntimeError(f'{old} зупинено, але новий PRIMARY не з’явився за {seconds} с')
        self.election = {'old': old, 'new': new, 'seconds': seconds, 'at': time.time()}
        return f'{old} зупинено. Новий PRIMARY {new} за {str(seconds).replace(".", ",")} с'

    async def _primary_start(self, key):
        started = await self._start_all(key)
        self._task(key, 'start', 'running', f'Запущено членів: {started}. Чекаємо на набір реплік і validate…')
        return f'Повернуто членів: {started}. ' + await self._validate_members(key)

    async def status(self):
        found = await self.docker.containers()
        components = []
        for key, spec in COMPONENTS.items():
            members = [{'service': s, 'state': found.get(s, {}).get('state', 'missing'),
                        'health': found.get(s, {}).get('health', '')} for s in spec['services']]
            states = {m['state'] for m in members}
            state = 'running' if states == {'running'} else 'stopped' if 'running' not in states else 'partial'
            item = {'key': key, 'kind': spec['kind'], 'label': spec['label'], 'state': state, 'members': members,
                    'busy': self.locks[key].locked(), 'task': self.tasks.get(key)}
            if spec['kind'] == 'primary':
                running = {m['service'] for m in members if m['state'] == 'running'}
                item['primary'] = await asyncio.to_thread(self.current_primary, key, running) if running else None
                item['election'] = self.election
            components.append(item)
        return {'enabled': True, 'project': self.docker.project, 'components': components}


def build_app(docker=None, operations=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.docker = docker or DockerEngine(os.getenv('DOCKER_SOCKET', '/var/run/docker.sock'),
                                                  os.getenv('OPS_PROJECT', 'cs-sharded-replicated'))
        app.state.ops = operations or Operations(app.state.docker)
        yield
        if hasattr(app.state.docker, 'close'):
            await app.state.docker.close()

    app = FastAPI(title='Демонстрація відмов', lifespan=lifespan)

    def operator(authorization: str = Header('')):
        if not enabled():
            raise HTTPException(404, 'Модуль демонстрації вимкнено')
        token = os.getenv('OPERATOR_TOKEN', '')
        if not token or not hmac.compare_digest(authorization.encode(), f'Bearer {token}'.encode()):
            raise HTTPException(401, 'Потрібен токен оператора')

    @app.get('/health')
    async def health():
        return {'status': 'ok'}

    @app.get('/api/v1/ops/status')
    async def status(authorization: str = Header('')):
        if not enabled():
            return {'enabled': False}  # 200 без помилки в консолі браузера; панель ховається
        operator(authorization)
        return await app.state.ops.status()

    @app.post('/api/v1/ops/components/{key}/{action}', status_code=202, dependencies=[Depends(operator)])
    async def act(key: str, action: str):
        if key not in COMPONENTS or action not in ACTIONS:
            raise HTTPException(404, 'Компонента або дії немає в білому списку')
        await app.state.ops.submit(key, action)
        return {'accepted': True, 'component': key, 'action': action}

    return app


app = build_app()
