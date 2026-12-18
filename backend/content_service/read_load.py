"""Shadow read workload: `python -m content_service.read_load`.

Reads the target rate from `content.read_workload_control` (set by `PATCH /api/v1/read-load`, 0–2000 reads/s),
paces reads with a token bucket and runs at most `READ_LOAD_CONCURRENCY` (64) of them at once. Requests come from
`ReadRequestGenerator`: point reads by `_id`, filtered lists and player/team statistics with at most 20 % repeats.
Once a second it writes `reads_per_sec`, `repeat_ratio`, `errors`, `p50_ms` and `p95_ms` to
`content.read_workload_stats` (TTL 1 h). Reads follow `READ_PREFERENCE` (`secondaryPreferred` by default).
"""
import asyncio
from contracts.resilience import supervise
import logging
import os
import time
import random
from datetime import datetime, timezone

from pymongo import AsyncMongoClient
from pymongo.errors import ExecutionTimeout
from content_service.domain.services.read_workload import ReadMeter, ReadRequestGenerator, TokenBucket
from content_service.infrastructure.database.read_preference import describe
from content_service.infrastructure.database.read_workload import MongoReadWorkloadControl
from content_service.runtime import build_shadow_reader
from contracts.live_logs import capture_live_logs

REPORT_SECONDS = 1.0
KEY_REFRESH_SECONDS = 300
log = logging.getLogger(__name__)


class ShadowReadLoop:
    """Keeps the pacing, the generator and the metrics of one reader process."""

    def __init__(self, control, reader, *, concurrency: int = 64, clock=time.monotonic):
        self.control, self.reader, self.clock = control, reader, clock
        self.bucket, self.meter = TokenBucket(), ReadMeter()
        self.slots = asyncio.Semaphore(concurrency)
        self.generator: ReadRequestGenerator | None = None
        self.keys_loaded_at = -float('inf')
        self.target = 0
        self.pending: set[asyncio.Task] = set()

    async def refresh_keys(self) -> None:
        try:
            self.generator = ReadRequestGenerator(await self.reader.key_space())
            log.info('Shadow read key space loaded')
        except ValueError:
            log.warning('Shadow read paused: the corpus has no documents to read yet')
        self.keys_loaded_at = self.clock()

    async def read_once(self, request) -> None:
        started = time.perf_counter()
        ok = False
        retried = False
        try:
            try:
                await self.reader.execute(request)
            except ExecutionTimeout:
                # One retry for an idempotent read. Hold the same slot, include both
                # attempts in latency, and keep the generator's repetition ratio intact.
                await asyncio.sleep(random.uniform(.05, .15))
                retried = True
                await self.reader.execute(request)
            ok = True
        except Exception:
            log.debug('Shadow read failed kind=%s', request.kind, exc_info=True)
        finally:
            self.meter.record(request, (time.perf_counter() - started) * 1000, ok, retried=retried)
            self.slots.release()

    async def pace(self) -> None:
        while True:
            if self.target <= 0 or self.generator is None:
                await asyncio.sleep(.1)
                continue
            wait = self.bucket.take(self.clock())
            if wait:
                await asyncio.sleep(min(wait, .1))
                continue
            await self.slots.acquire()
            task = asyncio.create_task(self.read_once(self.generator.next()))
            self.pending.add(task)
            task.add_done_callback(self.pending.discard)

    async def report(self, read_preference: dict) -> None:
        last = self.clock()
        while True:
            await asyncio.sleep(REPORT_SECONDS)
            try:
                rate = (await self.control.target_rate())['target_rate']
                if rate != self.target:
                    log.info('Shadow read target rate %s -> %s reads/s', self.target, rate)
                    self.target = rate
                    self.bucket.set_rate(rate, self.clock())
                if rate and (self.generator is None or self.clock() - self.keys_loaded_at > KEY_REFRESH_SECONDS):
                    await self.refresh_keys()
                now = self.clock()
                ratio = self.generator.repeat_ratio if self.generator else 0.0
                sample = self.meter.flush(now - last, ratio)
                last = now
                await self.control.record({**sample, 'at': datetime.now(timezone.utc), 'target_rate': self.target,
                                           'read_preference': read_preference})
            except Exception:
                log.exception('Shadow read control/metrics round failed; retrying')


async def run():
    client = AsyncMongoClient(os.environ['MONGO_URL'], serverSelectionTimeoutMS=5000, tz_aware=True)
    control = MongoReadWorkloadControl(client.get_database('content'))
    reader = build_shadow_reader(client)
    loop = ShadowReadLoop(control, reader, concurrency=int(os.getenv('READ_LOAD_CONCURRENCY', '64')))
    try:
        await control.initialize()
        stop = asyncio.Event()
        async def run_until_stop(job):
            task = asyncio.create_task(job)
            try:
                while not task.done() and not stop.is_set():
                    await asyncio.sleep(.1)
                if task.done():
                    task.result()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await supervise(stop, run_until_stop(loop.pace()), run_until_stop(loop.report(describe(reader.read_preference))))
        if loop.pending:
            await asyncio.wait(loop.pending, timeout=3)
    finally:
        await client.close()


if __name__ == '__main__':
    import logging.config, yaml
    with open('deploy/config/runtime-logging.yaml') as source:
        logging.config.dictConfig(yaml.safe_load(source))
    with capture_live_logs():
        asyncio.run(run())
