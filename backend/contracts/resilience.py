"""Per-process dependency protection and bounded, signal-driven worker shutdown."""
import asyncio
import json
import logging
import os
from pathlib import Path
import random
import signal
import time

log = logging.getLogger(__name__)


def jitter(seconds):
    return seconds * random.uniform(.75, 1.0)


class Breaker:
    def __init__(self, name, threshold=3, cooldown=5., clock=time.monotonic):
        self.name, self.threshold, self.cooldown, self.clock = name, threshold, cooldown, clock
        self.failures = self.trips = self.total_failures = 0
        self.until = 0.
        self.state = 'closed'
        self._report()

    def _report(self):
        directory = os.getenv('RUNTIME_LOG_DIR')
        if not directory:
            return
        path = Path(directory) / f"{os.getenv('LOG_SERVICE', 'worker')}.{self.name}.breaker"
        tmp = path.with_suffix(f'.{os.getpid()}.tmp')
        try:
            tmp.write_text(json.dumps(dict(name=path.stem, state=self.state, failures=self.failures,
                                           trips=self.trips, total_failures=self.total_failures, updated=time.time(),
                                           retry_at=time.time()+max(0., self.until-self.clock()))))
            tmp.replace(path)
        except OSError:
            pass  # telemetry must never take down a service

    def allow(self):
        if self.state == 'closed':
            return True
        if self.state == 'open' and self.clock() >= self.until:
            self.state = 'half-open'
            self._report()
            return True
        return False

    def failure(self):
        self.failures += 1
        self.total_failures += 1
        if self.failures >= self.threshold and self.state != 'open':
            self.trips += 1
            self.state = 'open'
            self.until = self.clock() + jitter(self.cooldown)
        self._report()

    def success(self):
        if self.failures:
            self.failures = self.until = 0
            self.state = 'closed'
            self._report()

    async def call(self, operation, unavailable):
        if not self.allow():
            raise unavailable(f'{self.name} circuit {self.state}')
        try:
            result = await operation()
        except (unavailable, asyncio.CancelledError):
            self.failure()
            raise
        except Exception:
            self.success()  # the dependency answered but the payload was invalid
            raise
        self.success()
        return result


async def deliveries(queue, stop=None):
    async with queue.iterator() as messages:
        if stop is None:
            async for item in messages:
                yield item
            return
        stopped = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                pending = asyncio.create_task(anext(messages))
                try:
                    await asyncio.wait((pending, stopped), return_when=asyncio.FIRST_COMPLETED)
                    if stopped.done():
                        return  # connection close releases any concurrent unacknowledged delivery
                    yield pending.result()
                except StopAsyncIteration:
                    return
                finally:
                    if not pending.done():
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
        finally:
            stopped.cancel()


async def close_broker(connection, *channels):
    """Close channels before the robust connection.

    Closing only the connection lets each robust channel's close callback try to reopen on a transport that is
    already gone, which ends in an unretrieved ChannelInvalidStateError ("No active transport in channel") during
    a graceful shutdown. An explicitly closed channel is not reopened.
    """
    for channel in channels:
        if channel is None or getattr(channel, 'is_closed', False) is True:
            continue
        try:
            await channel.close()
        except Exception:  # an already broken channel only needs the connection close below
            log.debug('Channel close during shutdown failed', exc_info=True)
    if connection is not None and getattr(connection, 'is_closed', False) is not True:
        await connection.close()


async def supervise(stop, *jobs, grace=25.):
    """Stop accepting work on SIGTERM. Await current handlers, then release leases via connection close."""
    loop = asyncio.get_running_loop()
    signals = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
            signals.append(sig)
        except (NotImplementedError, RuntimeError):
            pass
    tasks = [asyncio.create_task(job) for job in jobs]
    requested = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait([*tasks, requested], return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        stop.set()
        _, busy = await asyncio.wait(tasks, timeout=grace)
        if busy:
            log.warning('Drain deadline reached with %s outstanding tasks', len(busy))
    finally:
        stop.set()
        for task in (*tasks, requested):
            task.cancel()
        await asyncio.gather(*tasks, requested, return_exceptions=True)
        for sig in signals:
            loop.remove_signal_handler(sig)
