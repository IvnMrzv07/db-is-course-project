import asyncio
from contracts.resilience import supervise, jitter, Breaker
from ingestion_service.infrastructure.messaging.monitor import QueueMonitor
from contracts.shard_routes import destinations
import logging
from ingestion_service.runtime import build_runtime
from ingestion_service.infrastructure.messaging.runtime_broker import Broker
from contracts.live_logs import capture_live_logs

# Named service logger (not the root logger, and not `__main__` under `python -m`): the live log level
# configured for `ingestion_worker` applies to these records and they keep their `ingestion_service.*` origin.
log = logging.getLogger('ingestion_service.worker')
IDLE_FIRST_DELAY = .01
IDLE_MAX_DELAY = .25


def next_idle_delay(previous: float) -> float:
    """Back off while there is no work: 10 ms, 20 ms, ... up to 250 ms; work resets the delay to zero."""
    return IDLE_FIRST_DELAY if previous <= 0 else min(previous * 2, IDLE_MAX_DELAY)


async def run():
    client, store, _ = await build_runtime()
    try:
        broker = await Broker().connect()
    except BaseException:
        await client.close()
        raise
    stop = asyncio.Event()
    async def produce():
        delay = 0.0
        while not stop.is_set():
            produced = False
            try:
                produced = await store.produce()
            except Exception:
                log.exception('Producer failed; checkpoint retained')
            delay = 0.0 if produced else next_idle_delay(delay)
            await asyncio.sleep(delay)
    async def dispatch(lane):
        breaker = Breaker('publish-' + lane)
        while not stop.is_set():
            published = 0
            try:
                published = await breaker.call(lambda: store.dispatch(broker.publish, lane=lane), Exception)
            except Exception:
                log.exception('Ingestion outbox dispatch failed; retained for retry')
                await asyncio.sleep(jitter(1))
            await asyncio.sleep(0 if published else .1)
    try:
        guards = [QueueMonitor().guard(store, stop)] if destinations() else []
        await supervise(stop, produce(), *guards, *(dispatch(lane) for lane in ('', *destinations())),
                        broker.consume('corpus.completed', store.complete, stop=stop))
    finally:
        await store.close()
        try:
            await broker.close()
        finally:
            await client.close()

if __name__ == '__main__':
    import logging.config, yaml
    with open('deploy/config/runtime-logging.yaml') as source:
        logging.config.dictConfig(yaml.safe_load(source))
    with capture_live_logs():
        asyncio.run(run())
