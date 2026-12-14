"""DEBUG tracing of database calls for the live logs.

`MongoCommandTracer` is a `pymongo.monitoring.CommandListener`: at DEBUG it writes one line per MongoDB
command (name, database, collection, duration in ms and the address of the node that answered: `mongos`
for routed calls, the shard member itself for direct connections such as the cluster status counters).
It is registered globally by `install_mongo_tracing()` before the first client is created, so every
client of the process (mongos, replica set members, direct shard connections) is traced. At INFO and
above `started()` returns after a single `isEnabledFor` check, so the listener costs almost nothing.

`elasticsearch_trace()` formats the same kind of line for an Elasticsearch response (`took`, shards
queried / successful / failed, client-side response time).
"""
from __future__ import annotations

import logging
from threading import Lock

try:  # contracts are shared by services that do not talk to MongoDB (search); pymongo is optional there
    from pymongo import monitoring
except ImportError:  # pragma: no cover - every service image ships pymongo
    monitoring = None

# Driver handshakes and server monitoring would drown the useful lines; auth payloads are never logged.
SKIPPED = frozenset({'hello', 'ismaster', 'isMaster', 'saslStart', 'saslContinue', 'authenticate',
                     'getnonce', 'endSessions', 'killCursors'})
_installed: set[str] = set()
_install_lock = Lock()


def command_target(command_name: str, command: dict) -> str | None:
    """The collection named by the command (`find: "source_documents"` -> source_documents)."""
    value = command.get(command_name)
    if command_name == 'getMore':  # `getMore: <cursor id>, collection: <name>`
        value = command.get('collection')
    if isinstance(value, str) and value:
        return value
    return None


def node_address(connection_id) -> str:
    if isinstance(connection_id, tuple) and len(connection_id) == 2:
        return f'{connection_id[0]}:{connection_id[1]}'
    return str(connection_id)


class MongoCommandTracer(monitoring.CommandListener if monitoring else object):
    """Logs `Mongo <command> db=<db> collection=<c> duration_ms=<ms> node=<host:port> status=ok|failed`."""

    def __init__(self, logger: logging.Logger):
        self.log = logger
        self.pending: dict[tuple, tuple[str | None, str | None]] = {}

    @staticmethod
    def _key(event) -> tuple:
        return event.request_id, event.connection_id, getattr(event, 'operation_id', None)

    def started(self, event) -> None:
        if event.command_name in SKIPPED or not self.log.isEnabledFor(logging.DEBUG):
            return
        self.pending[self._key(event)] = (event.database_name, command_target(event.command_name, event.command))

    def _finish(self, event, outcome: str) -> None:
        context = self.pending.pop(self._key(event), None)
        if context is None:
            return
        database, collection = context
        self.log.debug('Mongo %s db=%s collection=%s duration_ms=%.2f node=%s status=%s',
                       event.command_name, database, collection or '-', event.duration_micros / 1000,
                       node_address(event.connection_id), outcome)

    def succeeded(self, event) -> None:
        self._finish(event, 'ok')

    def failed(self, event) -> None:
        failure = event.failure if isinstance(event.failure, dict) else {}
        self._finish(event, f"failed code={failure.get('code', '?')}")


def install_mongo_tracing(service: str) -> MongoCommandTracer | None:
    """Registers the tracer once per process; the logger is `<service>_service.mongo` (inherits the runtime level)."""
    if monitoring is None:
        return None
    name = (service.split('_', 1)[0] + '_service.mongo') if service else 'contracts.mongo'
    with _install_lock:
        if name in _installed:
            return None
        tracer = MongoCommandTracer(logging.getLogger(name))
        monitoring.register(tracer)
        _installed.add(name)
        return tracer


def elasticsearch_trace(method: str, path: str, status: int, body: dict | None, elapsed_ms: float) -> str:
    """`ES POST /cs-documents/_search status=200 took_ms=4 shards=1/1 failed=0 response_ms=7.3`."""
    body = body if isinstance(body, dict) else {}
    shards = body.get('_shards') if isinstance(body.get('_shards'), dict) else {}
    parts = [f'ES {method} {path} status={status}', f"took_ms={body.get('took', '-')}"]
    if shards:
        parts.append(f"shards={shards.get('successful', 0)}/{shards.get('total', 0)} failed={shards.get('failed', 0)}")
    elif 'items' in body:
        parts.append(f"items={len(body.get('items') or [])} errors={bool(body.get('errors'))}")
    parts.append(f'response_ms={elapsed_ms:.1f}')
    return ' '.join(parts)
