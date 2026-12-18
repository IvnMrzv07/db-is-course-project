"""Bounded structured logs shared by app containers, with per-service runtime levels."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Event, Thread


SERVICES = ('content_api', 'content_worker', 'content_dispatcher', 'content_reader', 'ingestion_api',
            'ingestion_worker', 'search_api', 'search_worker')
LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR')
URI_PASSWORD = re.compile(r'(://[^\s:/]+:)[^\s@]+(@)')
BEARER = re.compile(r'(?i)\bBearer\s+[\w./~+=-]+')
TAIL_BYTES = 48 * 1024


def log_directory() -> Path | None:
    value = os.getenv('RUNTIME_LOG_DIR')
    return Path(value) if value else None


def service_level(directory: Path, service: str) -> str:
    try:
        level = (directory / f'{service}.level').read_text(encoding='ascii').strip()
    except (OSError, UnicodeError):
        level = 'INFO'
    return level if level in LEVELS else 'INFO'


def set_service_level(directory: Path, service: str, level: str) -> None:
    if service not in SERVICES or level not in LEVELS:
        raise ValueError('Unknown log service or level')
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', encoding='ascii', dir=directory, delete=False) as pending:
        pending.write(level + '\n')
    try:
        os.replace(pending.name, directory / f'{service}.level')
    finally:
        Path(pending.name).unlink(missing_ok=True)


class LiveLogFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service
        self.token = os.getenv('OPERATOR_TOKEN', '')

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            message += '\n' + self.formatException(record.exc_info)
        if self.token:
            message = message.replace(self.token, '[redacted]')
        message = BEARER.sub('Bearer [redacted]', URI_PASSWORD.sub(r'\1[redacted]\2', message))
        return json.dumps({'at': datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                           'service': self.service, 'level': record.levelname, 'logger': record.name,
                           'message': message[:2200]}, ensure_ascii=False)


@contextmanager
def capture_live_logs():
    directory, service = log_directory(), os.getenv('LOG_SERVICE', '')
    if directory is None or service not in SERVICES:
        yield
        return

    hostname = re.sub(r'[^A-Za-z0-9-]', '_', os.getenv('HOSTNAME', 'local'))
    path = directory / f'{service}.{hostname}.{os.getpid()}.jsonl'
    handler = None
    attached = [logging.getLogger(), *(logger for logger in map(logging.getLogger, ('uvicorn', 'uvicorn.error', 'uvicorn.access'))
                                      if not logger.propagate)]
    failed = Event()

    class ResilientFileHandler(RotatingFileHandler):
        def handleError(self, record):
            failed.set()  # do not print the original, potentially sensitive log message to stderr

    def attach():
        nonlocal handler
        try:
            directory.mkdir(parents=True, exist_ok=True)
            candidate = ResilientFileHandler(path, maxBytes=1024 * 1024, backupCount=1, encoding='utf-8')
        except OSError:
            return
        candidate.setFormatter(LiveLogFormatter(service))
        for logger in attached:
            logger.addHandler(candidate)
        handler = candidate

    attach()
    if handler is None:
        logging.getLogger(__name__).warning('Cannot open live log for %s, continuing with console logging', service)
    service_logger = logging.getLogger(service.split('_', 1)[0] + '_service')
    previous = service_logger.level
    stop = Event()

    def configure():
        level = getattr(logging, service_level(directory, service))
        service_logger.setLevel(level)
        if handler:
            handler.setLevel(level)

    def attached_to_log(current):
        # A renamed file descriptor still accepts writes on Linux, even if its
        # original path has become a directory or has been replaced.
        current.acquire()
        try:
            return current.stream is not None and os.path.samestat(path.stat(), os.fstat(current.stream.fileno()))
        except (OSError, ValueError):
            return False
        finally:
            current.release()

    def watch():
        nonlocal handler
        while not stop.wait(1):
            if handler and (failed.is_set() or not attached_to_log(handler)):
                for logger in attached:
                    logger.removeHandler(handler)
                try:
                    handler.close()
                except OSError:
                    pass
                handler = None
                failed.clear()
                logging.getLogger(__name__).warning('Live log unavailable for %s, retrying', service)
            if handler is None:
                attach()
            configure()

    configure()
    from contracts.db_tracing import install_mongo_tracing
    install_mongo_tracing(service)
    thread = Thread(target=watch, name='runtime-log-level', daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        if handler:
            for logger in attached:
                logger.removeHandler(handler)
            try:
                handler.close()
            except OSError:
                pass
        service_logger.setLevel(previous)


def level_matches(record_level: str, level: str | None, exact: bool = False) -> bool:
    """By default a level selects itself and everything more severe (WARNING -> WARNING, ERROR, CRITICAL)."""
    if not level:
        return True
    if exact:
        return record_level == level
    severity = logging.getLevelName(record_level)
    return isinstance(severity, int) and severity >= logging.getLevelName(level)


def record_matches(record: dict, level: str | None, query: str, exact: bool = False) -> bool:
    return level_matches(record['level'], level, exact) and query.casefold() in record['message'].casefold()


def _log_files(directory: Path, service: str | None) -> list[tuple[int, Path]]:
    files = []
    for candidate in directory.glob('*.jsonl*'):
        prefix = candidate.name.split('.', 1)[0]
        if prefix in SERVICES and (not service or service == prefix):
            try:
                files.append((candidate.stat().st_mtime_ns, candidate))
            except OSError:
                continue
    return files


def read_logs(directory: Path, service: str | None, level: str | None, query: str, limit: int,
              exact: bool = False) -> list[dict]:
    rows = []
    for _, candidate in sorted(_log_files(directory, service), reverse=True)[:24]:
        try:
            with candidate.open('rb') as source:
                offset = max(0, os.fstat(source.fileno()).st_size - TAIL_BYTES)
                source.seek(offset)
                if offset:
                    source.readline()
                tail = source.read(TAIL_BYTES)
        except OSError:
            continue
        for line in tail.splitlines():
            try:
                record = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if record_matches(record, level, query, exact):
                rows.append(record)
    return sorted(rows, key=lambda record: record['at'], reverse=True)[:limit]


class LogFollower:
    """Tails the live-log files for the SSE stream: each `poll()` returns the records appended since the
    previous call (oldest first). Files present at start are followed from their current end; files created
    later (a new process, a rotation) are read from the beginning. A shrunken file was rotated: start over."""

    MAX_CHUNK = 256 * 1024

    def __init__(self, directory: Path, service: str | None, level: str | None, query: str, exact: bool = False):
        self.directory, self.service, self.level, self.query, self.exact = directory, service, level, query, exact
        self.offsets: dict[Path, int] = {}
        self.partial: dict[Path, bytes] = {}
        for _, candidate in _log_files(directory, service):
            try:
                self.offsets[candidate] = candidate.stat().st_size
            except OSError:
                continue

    def poll(self) -> list[dict]:
        rows = []
        seen = set()
        for _, candidate in _log_files(self.directory, self.service):
            seen.add(candidate)
            try:
                with candidate.open('rb') as source:
                    size = os.fstat(source.fileno()).st_size
                    offset = self.offsets.get(candidate)
                    if offset is None:  # a new process starts at 0; a fresh backup (.jsonl.1) was already streamed
                        offset = 0 if candidate.name.endswith('.jsonl') else size
                    if size < offset:  # rotated in place
                        offset, self.partial[candidate] = 0, b''
                    if size == offset:
                        continue
                    source.seek(offset)
                    chunk = source.read(min(size - offset, self.MAX_CHUNK))
            except OSError:
                continue
            self.offsets[candidate] = offset + len(chunk)
            data = self.partial.pop(candidate, b'') + chunk
            lines = data.split(b'\n')
            if lines and lines[-1]:
                self.partial[candidate] = lines[-1]
            for line in lines[:-1]:
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(record, dict) and 'level' in record and record_matches(record, self.level, self.query, self.exact):
                    rows.append(record)
        for gone in set(self.offsets) - seen:
            self.offsets.pop(gone, None)
            self.partial.pop(gone, None)
        return sorted(rows, key=lambda record: record['at'])


def sse_event(record: dict, event: str | None = None) -> str:
    """One Server-Sent Event; `data` is a single JSON line, so messages with newlines stay one event."""
    prefix = f'event: {event}\n' if event else ''
    return f'{prefix}data: {json.dumps(record, ensure_ascii=False)}\n\n'
