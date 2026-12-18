"""Content background worker: batch consumer and/or outbox dispatcher.

`CONTENT_ROLES` (default `consume,dispatch`) selects the parts to run. Scale `consume` freely; keep a single
`dispatch` process, because every dispatcher publishes all unsent rows (repeats are harmless, but wasteful).
`CONTENT_CONCURRENCY` (default 4) is the number of batch transactions one consumer process runs at once.
"""
import asyncio
from contracts.resilience import Breaker, supervise, jitter
from contracts.shard_routes import destinations, queue_for
from content_service.application.ports.corpus_store import StoreUnavailable
import logging
import os
from content_service.runtime import build_runtime, search_index_events_enabled
from content_service.infrastructure.messaging.runtime_broker import Broker
from contracts.messages import SEARCH_INDEX_QUEUE
from contracts.live_logs import capture_live_logs

ROLES = ('consume', 'dispatch')
DISPATCH_BATCH = 50  # index events carry ~1.5 MB each at 500 documents
log = logging.getLogger(__name__)


def worker_roles(value: str | None) -> tuple[str, ...]:
    roles = tuple(part.strip() for part in (value or ','.join(ROLES)).split(',') if part.strip())
    if not roles or any(role not in ROLES for role in roles):
        raise ValueError(f'CONTENT_ROLES must contain only {ROLES}')
    return roles


async def dispatch_once(repository, publish, limit=DISPATCH_BATCH) -> int:
    """Publish unsent rows concurrently; rows without a broker confirm stay unsent for the next cycle."""
    rows = await repository.unsent(limit)
    outcomes = await asyncio.gather(*(publish(row.get('queue', 'corpus.completed'), row['payload']) for row in rows),
                                    return_exceptions=True)
    confirmed = [row for row, outcome in zip(rows, outcomes) if not isinstance(outcome, BaseException)]
    if confirmed:
        await repository.mark_sent(confirmed)
    failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    if failures:
        raise failures[0]
    return len(confirmed)


async def run():
    roles = worker_roles(os.getenv('CONTENT_ROLES'))
    client, repository, controller, commands = await build_runtime()
    queues = Broker.QUEUES + ((SEARCH_INDEX_QUEUE,) if search_index_events_enabled() else ())
    stop = asyncio.Event()
    broker = await Broker(queues + tuple(map(queue_for, destinations())), concurrency=int(os.getenv('CONTENT_CONCURRENCY', '4'))).connect()

    async def dispatch(lane, ledger):
        breaker = Breaker('outbox-' + lane)
        while not stop.is_set():
            sent = 0
            try:
                async with asyncio.timeout(12):
                    sent = await breaker.call(lambda: dispatch_once(ledger, broker.publish), Exception)
            except Exception:
                log.exception('Content outbox dispatch failed; retained for retry')
                await asyncio.sleep(jitter(1))
            if sent < DISPATCH_BATCH:
                await asyncio.sleep(.1)

    async def failed(batch, error):
        await broker.publish('corpus.completed', {'job_id': batch['job_id'], 'batch_id': batch['batch_id'], 'error': error})

    async def consume(lane):
        breaker = Breaker(queue_for(lane), threshold=2)

        async def store(payload):
            if payload.get('lane', '') != lane:
                raise ValueError('Batch arrived on the wrong queue')
            await breaker.call(lambda: commands.store(payload), StoreUnavailable)

        await broker.consume(queue_for(lane), store, failed, stop)

    jobs = []
    if 'dispatch' in roles:
        jobs.extend(dispatch(lane, ledger) for lane, ledger in repository.ledgers.items())
    if 'consume' in roles:
        jobs.extend(consume(lane) for lane in repository.ledgers)
    try:
        await supervise(stop, *jobs)
    finally:
        await broker.close()
        await client.close()

if __name__ == '__main__':
    import logging.config, yaml
    with open('deploy/config/runtime-logging.yaml') as source:
        logging.config.dictConfig(yaml.safe_load(source))
    with capture_live_logs():
        asyncio.run(run())
