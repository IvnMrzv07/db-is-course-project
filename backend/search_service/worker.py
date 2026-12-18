"""Search indexer: consumes `search.index` events from RabbitMQ and upserts them into Elasticsearch."""
import asyncio
from contracts.resilience import supervise
import logging
from contracts.live_logs import capture_live_logs

from search_service.application.ports.document_index import SearchBackendUnavailable
from search_service.infrastructure.messaging.index_broker import IndexBroker
from search_service.runtime import build_consumer, build_index, build_state

log = logging.getLogger('search_service.worker')


async def wait_for_index(index, delay=2.0):
    """The index (alias + mapping) must exist before the first bulk; ES may still be starting."""
    while True:
        try:
            return await index.ensure_index()
        except SearchBackendUnavailable as exc:
            log.warning('Waiting for Elasticsearch: %s', exc)
            await asyncio.sleep(delay)


async def run():
    index = build_index()
    log.info('Search index ready: %s', await wait_for_index(index))
    state = build_state()
    consumer = build_consumer(index, state)
    broker = await IndexBroker().connect()
    try:
        stop = asyncio.Event()
        await supervise(stop, broker.consume(consumer.handle, stop))
    finally:
        await broker.close()
        if state:
            await state.close()
        await index.close()


if __name__ == '__main__':
    import logging.config
    import yaml
    with open('deploy/config/runtime-logging.yaml') as source:
        logging.config.dictConfig(yaml.safe_load(source))
    with capture_live_logs():
        asyncio.run(run())
