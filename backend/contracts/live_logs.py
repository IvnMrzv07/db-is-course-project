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


SERVICES = ('content_api', 'content_worker', 'content_dispatcher', 'ingestion_api', 'ingestion_worker',
            'search_api', 'search_worker')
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

    directory.mkdir(parents=True, exist_ok=True)
    hostname = re.sub(r'[^A-Za-z0-9-]', '_', os.getenv('HOSTNAME', 'local'))
    handler = RotatingFileHandler(directory / f'{service}.{hostname}.{os.getpid()}.jsonl',
                                  maxBytes=1024 * 1024, backupCount=1, encoding='utf-8')
    handler.setFormatter(LiveLogFormatter(service))
    service_logger = logging.getLogger(service.split('_', 1)[0] + '_service')
    previous = service_logger.level
    attached = [logging.getLogger(), *(logger for logger in map(logging.getLogger, ('uvicorn', 'uvicorn.error', 'uvicorn.access'))
                                      if not logger.propagate)]
    for logger in attached:
        logger.addHandler(handler)

    stop = Event()

    def configure():
        level = getattr(logging, service_level(directory, service))
        service_logger.setLevel(level)
        handler.setLevel(level)

    def watch():
        while not stop.wait(1):
            configure()

    configure()
    thread = Thread(target=watch, name='runtime-log-level', daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        for logger in attached:
            logger.removeHandler(handler)
        service_logger.setLevel(previous)
        handler.close()


def read_logs(directory: Path, service: str | None, level: str | None, query: str, limit: int) -> list[dict]:
    files = []
    for candidate in directory.glob('*.jsonl*'):
        prefix = candidate.name.split('.', 1)[0]
        if prefix in SERVICES and (not service or service == prefix):
            try:
                files.append((candidate.stat().st_mtime_ns, candidate))
            except FileNotFoundError:
                continue
    rows = []
    for _, candidate in sorted(files, reverse=True)[:24]:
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
            if (not level or record['level'] == level) and query.casefold() in record['message'].casefold():
                rows.append(record)
    return sorted(rows, key=lambda record: record['at'], reverse=True)[:limit]
