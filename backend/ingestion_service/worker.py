import asyncio
import logging
from ingestion_service.runtime import build_runtime
from ingestion_service.infrastructure.messaging.runtime_broker import Broker
from contracts.live_logs import capture_live_logs

async def run():
    client, store, _ = await build_runtime()
    try:
        broker = await Broker().connect()
    except BaseException:
        await client.close()
        raise
    async def produce():
        while True:
            produced = False
            try:
                produced = await store.produce()
            except Exception:
                logging.exception('Producer failed; checkpoint retained')
            await asyncio.sleep(0 if produced else .01)
    async def dispatch():
        while True:
            published = 0
            try:
                published = await store.dispatch(broker.publish)
            except Exception:
                logging.exception('Ingestion outbox dispatch failed; retained for retry')
            await asyncio.sleep(0 if published else .05)
    tasks = [asyncio.create_task(produce()),asyncio.create_task(dispatch()),
             asyncio.create_task(broker.consume('corpus.completed',store.complete))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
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
