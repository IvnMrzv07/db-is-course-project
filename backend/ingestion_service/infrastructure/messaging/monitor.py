"""Rabbit management is an optional source of metrics. Confirms and durable outbox remain authoritative."""
import asyncio
import json
import logging
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

from contracts.resilience import Breaker
from contracts.shard_routes import destinations
from ingestion_service.infrastructure.database.replay_store import active_levels

log = logging.getLogger(__name__)


class QueueMonitor:
    def __init__(self):
        url = urlsplit(os.environ.get('BROKER_URL', 'amqp://localhost'))
        self.base = os.getenv('BROKER_MANAGEMENT_URL', f'http://{url.hostname}:15672/api')
        self.auth = (unquote(url.username or 'guest'), unquote(url.password or 'guest'))
        self.limit = max(1, int(os.getenv('QUEUE_LIMIT', '256')))
        self.breaker = Breaker('rabbit-management')
        self.alerts = set()

    async def request(self, method, path, **kwargs):
        async def send():
            async with httpx.AsyncClient(auth=self.auth, timeout=2, trust_env=False) as client:
                result = await client.request(method, self.base + path, **kwargs)
                result.raise_for_status()
                return result
        return await self.breaker.call(send, httpx.HTTPError)

    async def queues(self):
        response = await self.request('GET', '/queues/%2F')
        return {q['name']: {k: q.get(k, 0) for k in ('messages_ready', 'messages_unacknowledged', 'consumers')}
                for q in response.json() if q['name'].startswith(('corpus.', 'search.index'))}

    def index_saturated(self, depth, previous):
        if depth >= .8 * self.limit:
            return True
        if depth <= .5 * self.limit:
            return False
        return previous

    async def guard(self, store, stop):
        configured = False
        while not stop.is_set():
            try:
                if not configured:
                    # Apply via policy so upgrades work with existing durable queues. Reject, never evict.
                    await self.request('PUT', '/policies/%2F/coursework-bounded', json={
                        'pattern': r'^(corpus\.store(\.[\w-]+)?|corpus\.completed|search\.index)$',
                        'definition': {'max-length': self.limit, 'overflow': 'reject-publish'},
                        'priority': 30, 'apply-to': 'queues'})
                    configured = True
                queues = await self.queues()
                depth = queues.get('search.index', {}).get('messages_ready', 0)
                store.index_full = self.index_saturated(depth, store.index_full)
            except (httpx.HTTPError, ValueError):
                configured = False
            try:
                levels = await store.pressure()
                alerts = set(warnings(store, levels))
                if alerts - self.alerts:
                    log.warning('Backpressure: %s', ', '.join(sorted(alerts)))
                self.alerts = alerts
                await store.control.update_one({'_id': 'worker'}, {'$set': {
                    'index_full': store.index_full, 'sources': store.source_errors,
                    'policy': configured, 'alerts': sorted(alerts)}}, upsert=True)
            except Exception:
                log.exception('Cannot sample the replay store')
            await asyncio.sleep(2)


def warnings(store, levels):
    active = active_levels(levels)
    if sum(active.values()) >= .8 * store.global_limit:
        yield 'Загальний ліміт незавершених документів майже вичерпано'
    for lane, count in active.items():
        if count >= .8 * store.lane_limit:
            yield f'{lane} · заповнення понад 80 %'
    for lane, states in levels.items():
        if states.get('deferred'):
            # No count in the text: a stable message is logged once, the number is in the «Відкладено» column.
            yield f'{lane} · частину документів відкладено до звільнення місця'
    if store.index_full:
        yield 'Індексацію перевантажено. Подачу індексованих даних призупинено'


async def status(store, monitor):
    await store.refresh_sources()
    levels = await store.pressure()
    worker = await store.control.find_one({'_id': 'worker'}) or {}
    alerts = list(worker.get('alerts', []))
    try:
        queues = await monitor.queues()
    except (httpx.HTTPError, ValueError):
        queues = {}
        alerts.append('Статистика RabbitMQ недоступна')
    for name, values in queues.items():
        depth = values['messages_ready']
        if name.endswith('.failed') and depth:
            alerts.append(f'черга помилок {name} · {depth} повідомлень')
        elif depth >= monitor.limit * .8:
            alerts.append(f'черга {name} майже заповнена · {depth} із {monitor.limit} повідомлень')
    for key in {**worker.get('sources', {}), **store.source_errors}:
        alerts.append(f'{key} · джерело імпорту недоступне')
    directory = Path(os.getenv('RUNTIME_LOG_DIR', '/runtime-logs'))
    breakers = []
    for path in directory.glob('*.breaker'):
        try:
            breakers.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    jobs = store.jobs.find({'status': 'running'})
    async for job in jobs:
        backlog = store.view(job)['backlog'] - job.get('parked_docs', 0)
        if backlog >= .8 * store.limits.max_outstanding:
            alerts.append(f"{job['_id'][:8]} · {backlog} із {store.limits.max_outstanding} документів очікують підтвердження")
    return {'levels': levels, 'queues': queues, 'alerts': sorted(set(alerts)), 'breakers': breakers,
            'global_limit': store.global_limit, 'lane_limit': store.lane_limit, 'window': store.window,
            'job_limit': store.limits.max_outstanding, 'queue_limit': monitor.limit,
            'policy': worker.get('policy', False), 'lanes': destinations()}
