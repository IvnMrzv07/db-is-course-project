"""Cluster topology as the application's own connection sees it. Read-only.

* `mongos` (sharded): shards from `listShards`, member states from the router's replica-set monitor (`connPoolStats`).
* replica set: members, health and replication lag from `replSetGetStatus`.
* standalone: only whether the node accepts writes.

Every node and shard gets a `status` of `ok` or `degraded`; `available` says whether writes can still be committed.

With `MemberCounters`, every reachable member also gets `opcounters` (`query`, `insert`, ... since its start) from its
own `serverStatus`. That needs one direct connection per member (`directConnection=true`, short timeouts); the UI turns
two samples into operations per second, which shows reads on SECONDARY members and writes on the PRIMARY.
"""
import asyncio
from datetime import datetime, timezone
from content_service.infrastructure.database.distributed_aggregation import owned_documents
from pymongo import AsyncMongoClient, ReadPreference
from pymongo.errors import PyMongoError
from pymongo.uri_parser import parse_uri

COUNT_TIMEOUT_MS = 1000
COUNTER_TIMEOUT_S = 1.5
OPCOUNTERS = ('query', 'insert', 'update', 'delete', 'getmore', 'command')
# serverStatus sections that are large and unused here.
SERVER_STATUS_EXCLUDE = {'metrics': 0, 'wiredTiger': 0, 'tcmalloc': 0, 'locks': 0, 'repl': 0, 'network': 0,
                         'storageEngine': 0, 'transactions': 0, 'logicalSessionRecordCache': 0}
# replSetGetStatus `stateStr` values that are reported as is; anything else on a healthy member is a transition.
ROLES = frozenset({'PRIMARY', 'SECONDARY', 'ARBITER'})


def _monitor_role(host: dict) -> str:
    if not host.get('ok'):
        return 'DOWN'
    if host.get('ismaster'):
        return 'PRIMARY'
    if host.get('secondary'):
        return 'SECONDARY'
    return 'UNKNOWN'  # reachable, but neither primary nor secondary (arbiter, startup, recovery)


def _seed_hosts(connection: str) -> list[str]:
    """`shard1-rs/a:27018,b:27018` -> ['a:27018', 'b:27018']."""
    return [host for host in connection.split('/', 1)[-1].split(',') if host]


def monitored_view(name: str, replica_sets: dict) -> dict:
    members = []
    for host in replica_sets.get(name, {}).get('hosts', []):
        role = _monitor_role(host)
        members.append({'address': host['addr'], 'role': role, 'healthy': role != 'DOWN',
                        'reachable': bool(host.get('ok')), 'primary': role == 'PRIMARY',
                        'ping_ms': host.get('pingTimeMillis'), 'lag_seconds': None})
    available = any(member['primary'] for member in members)
    healthy = available and all(member['healthy'] for member in members)
    return {'members': members, 'available': available, 'status': 'ok' if healthy else 'degraded'}


def shard_view(shard: dict, replica_sets: dict) -> dict:
    view = monitored_view(shard['_id'], replica_sets)
    hosts = _seed_hosts(shard.get('host', ''))
    return {'id': shard['_id'], 'hosts': hosts or [member['address'] for member in view['members']],
            'replica_set': len(hosts) > 1 or len(view['members']) > 1, **view}


def replica_set_view(status: dict) -> dict:
    members = status.get('members', [])
    primary = next((m for m in members if m.get('stateStr') == 'PRIMARY' and m.get('health', 1) == 1), None)
    reference = primary.get('optimeDate') if primary else None
    views = []
    for member in sorted(members, key=lambda m: m.get('_id', 0)):
        healthy = member.get('health', 1) == 1
        state = member.get('stateStr', 'UNKNOWN')
        role = 'DOWN' if not healthy or state in ('(not reachable/healthy)', 'DOWN') else state
        optime = member.get('optimeDate')
        lag = None
        if healthy and role == 'SECONDARY' and isinstance(reference, datetime) and isinstance(optime, datetime):
            lag = max(0.0, (reference - optime).total_seconds())
        elif role == 'PRIMARY':
            lag = 0.0
        views.append({'address': member.get('name'), 'role': role, 'state': state, 'healthy': role != 'DOWN',
                      'reachable': role != 'DOWN', 'primary': role == 'PRIMARY', 'lag_seconds': lag,
                      'ping_ms': member.get('pingMs'), 'self': bool(member.get('self'))})
    available = primary is not None
    healthy = available and all(view['healthy'] and view['role'] in ROLES for view in views)
    return {'replica_set': status.get('set'), 'members': views, 'available': available,
            'status': 'ok' if healthy else 'degraded'}


def opcounters(server_status: dict) -> dict:
    counters = server_status.get('opcounters') or {}
    return {name: int(counters.get(name, 0)) for name in OPCOUNTERS}


class MemberCounters:
    """`serverStatus.opcounters` of single members; one cached direct client per address."""

    def __init__(self, url: str | None = None, timeout: float = COUNTER_TIMEOUT_S):
        options = {}
        if url:
            parsed = parse_uri(url)
            if parsed.get('username'):
                options = {'username': parsed['username'], 'password': parsed.get('password'),
                           'authSource': parsed['options'].get('authSource', parsed.get('database') or 'admin')}
        self.options, self.timeout, self.clients = options, timeout, {}

    def _client(self, address: str):
        if address not in self.clients:
            milliseconds = int(self.timeout * 1000)
            self.clients[address] = AsyncMongoClient(address, directConnection=True, serverSelectionTimeoutMS=milliseconds,
                                                     connectTimeoutMS=milliseconds, socketTimeoutMS=milliseconds,
                                                     **self.options)
        return self.clients[address]

    async def documents(self, address, database):
        try:
            async with asyncio.timeout(self.timeout):
                result = await self._client(address)[database].command('collStats', 'source_documents')
                return result.get('count')
        except (PyMongoError, TimeoutError, OSError):
            return None

    async def read(self, address: str) -> dict | None:
        try:
            reply = await asyncio.wait_for(self._client(address).admin.command(
                {'serverStatus': 1, **SERVER_STATUS_EXCLUDE}), self.timeout)
        except (PyMongoError, TimeoutError, OSError):
            return None
        return opcounters(reply)

    async def close(self) -> None:
        clients, self.clients = list(self.clients.values()), {}
        await asyncio.gather(*(client.close() for client in clients), return_exceptions=True)


class MongoClusterStatus:
    def __init__(self, client, database='content', counters: MemberCounters | None = None):
        self.client, self.database, self.counters = client, database, counters

    async def close(self) -> None:
        if self.counters is not None:
            await self.counters.close()

    async def _with_counters(self, members: list[dict]) -> None:
        """Adds `opcounters` (None when unknown) to every member view in place."""
        targets = [member for member in members if member.get('reachable') and self.counters is not None]
        values = await asyncio.gather(*(self.counters.read(member['address']) for member in targets))
        found = {id(member): value for member, value in zip(targets, values)}
        for member in members:
            member['opcounters'] = found.get(id(member))

    async def _command(self, name: str) -> dict:
        # primaryPreferred: during an election there is no primary, but the remaining members still answer.
        return await self.client.admin.command(name, read_preference=ReadPreference.PRIMARY_PREFERRED)

    async def status(self) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        hello = await self._command('hello')
        if hello.get('msg') == 'isdbgrid':
            view = await self._sharded()
            await self._with_counters([member for group in (*view['shards'], *view['config_servers'])
                                       for member in group['members']])
            return {**view, 'sampled_at': now}
        if hello.get('setName'):
            view = replica_set_view(await self._command('replSetGetStatus'))
            await self._with_counters(view['members'])
            return {'topology': 'replica_set', 'shards': [], **view, 'sampled_at': now}
        available = bool(hello.get('isWritablePrimary'))
        return {'topology': 'single', 'shards': [], 'members': [], 'available': available,
                'status': 'ok' if available else 'degraded', 'sampled_at': now}

    async def _sharded(self) -> dict:
        shards = (await self._command('listShards'))['shards']
        pools = (await self._command('connPoolStats')).get('replicaSets', {})
        views = [shard_view(shard, pools) for shard in sorted(shards, key=lambda shard: shard['_id'])]
        primary = await self.client.config.databases.find_one({'_id': self.database}, {'primary': 1})
        available = all(view['available'] for view in views)
        counts = {}
        if available:  # $collStats needs every shard. Query individual primaries if it cannot run.
            try:
                cursor = await self.client[self.database].source_documents.aggregate(
                    [{'$collStats': {'storageStats': {}}}], maxTimeMS=COUNT_TIMEOUT_MS)
                # Owned documents only: orphans left by a chunk migration are not counted (see owned_documents).
                counts = {row['shard']: owned_documents(row) async for row in cursor}
            except PyMongoError:
                pass
        if not counts and self.counters and hasattr(self.counters, 'documents'):
            primaries = [(v['id'], m['address']) for v in views for m in v['members'] if m.get('primary')]
            amounts = await asyncio.gather(*(self.counters.documents(host, self.database) for _, host in primaries))
            counts = {name: n for (name, _), n in zip(primaries, amounts)}
        for view in views:
            # Collection metadata: after an unclean stop (SIGKILL) WiredTiger reports too few documents until
            # `validate` runs, although nothing is lost. Never use it as proof; `content_service.manage verify` is.
            view['documents_estimate'] = counts.get(view['id'])
            # The legacy ledger lives here. Routed batches have their own co-located ledgers.
            view['database_primary'] = bool(primary) and primary['primary'] == view['id']
        shard_ids = {view['id'] for view in views}
        # The router also monitors the config server replica set; it is the only other set in its pool.
        config = [{'id': name, 'hosts': [host['addr'] for host in pool.get('hosts', [])], **monitored_view(name, pools)}
                  for name, pool in sorted(pools.items()) if name not in shard_ids]
        healthy = all(view['status'] == 'ok' for view in (*views, *config))
        return {'topology': 'sharded', 'shards': views, 'config_servers': config, 'available': available,
                'status': 'ok' if healthy else 'degraded'}
