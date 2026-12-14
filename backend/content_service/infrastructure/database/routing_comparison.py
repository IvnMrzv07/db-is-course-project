"""Point read by the hashed shard key versus a scatter-gather read of the same document (through mongos).

* point:   `{_id: <id>}` - mongos hashes the key and sends the query to the one shard owning that chunk
           (`explain`: SINGLE_SHARD).
* scatter: `{metadata.played_at: <date>, source_id: <id>}` - no shard key, so mongos sends it to every shard
           and merges the answers (`explain`: SHARD_MERGE); each shard uses its `metadata.played_at` index.
Both reads use the same READ_PREFERENCE, so only the routing differs.
"""
import time

from content_service.infrastructure.database.player_profiles import MATCH
from content_service.infrastructure.database.read_preference import WRITE_PATH

MAX_TIME_MS = 5_000


def point_filter(key: dict) -> dict:
    return {'_id': key['id']}


def scatter_filter(key: dict) -> dict:
    return {'metadata.played_at': key['played_at'], 'source_id': key['source_id']}


def _number(value):
    return None if value is None else int(value)


def summarize_find_explain(explain: dict) -> dict:
    """Stage, targeted shards and work done, for a sharded (mongos) or a plain replica-set explain."""
    planner = explain.get('queryPlanner') or {}
    winning = planner.get('winningPlan') or {}
    stats = explain.get('executionStats') or {}
    stages = stats.get('executionStages') or {}
    shards = winning.get('shards')
    if isinstance(shards, list):
        names = [shard.get('shardName') for shard in shards]
        per_shard = {shard.get('shardName'): shard for shard in stages.get('shards') or []}
        shard_rows = [{'shard': name, 'stage': (shard.get('winningPlan') or {}).get('stage')
                       or ((shard.get('winningPlan') or {}).get('queryPlan') or {}).get('stage'),
                       'returned': _number(per_shard.get(name, {}).get('nReturned')),
                       'keys_examined': _number(per_shard.get(name, {}).get('totalKeysExamined')),
                       'docs_examined': _number(per_shard.get(name, {}).get('totalDocsExamined'))}
                      for name, shard in zip(names, shards)]
        stage = winning.get('stage')
    else:
        names, shard_rows = ['local'], []
        stage = (winning.get('queryPlan') or winning).get('stage')
    return {'stage': stage, 'shards': len(names), 'shard_names': names, 'per_shard': shard_rows,
            'returned': _number(stats.get('nReturned')), 'keys_examined': _number(stats.get('totalKeysExamined')),
            'docs_examined': _number(stats.get('totalDocsExamined')), 'time_ms': _number(stats.get('executionTimeMillis'))}


class MongoRoutingComparison:
    def __init__(self, database, read_preference=WRITE_PATH):
        self.db = database
        self.read_preference = read_preference
        self.documents = database.source_documents.with_options(read_preference=read_preference)

    async def sample_keys(self, samples: int) -> list[dict]:
        cursor = await self.documents.aggregate([
            {'$match': {**MATCH, 'metadata.played_at': {'$type': 'string'}, 'source_id': {'$type': 'string'}}},
            {'$sample': {'size': samples}},
            {'$project': {'_id': 1, 'played_at': '$metadata.played_at', 'source_id': 1}}], maxTimeMS=MAX_TIME_MS)
        return [{'id': row['_id'], 'played_at': row['played_at'], 'source_id': row['source_id']}
                async for row in cursor]

    async def _timed(self, query: dict) -> dict:
        started = time.perf_counter()
        record = await self.documents.find_one(query, {'_id': 1}, max_time_ms=MAX_TIME_MS)
        return {'id': record['_id'] if record else None, 'ms': (time.perf_counter() - started) * 1000}

    async def point_read(self, key: dict) -> dict:
        return await self._timed(point_filter(key))

    async def scatter_read(self, key: dict) -> dict:
        return await self._timed(scatter_filter(key))

    async def _explain(self, query: dict) -> dict:
        command = {'find': 'source_documents', 'filter': query, 'projection': {'_id': 1}, 'limit': 1}
        explain = await self.db.command({'explain': command, 'verbosity': 'executionStats', 'maxTimeMS': MAX_TIME_MS},
                                        read_preference=self.read_preference)
        return summarize_find_explain(explain)

    async def explain(self, key: dict) -> dict:
        return {'point': await self._explain(point_filter(key)), 'scatter': await self._explain(scatter_filter(key))}

    async def shard_count(self) -> int:
        cursor = await self.documents.aggregate([{'$collStats': {'count': {}}}], maxTimeMS=MAX_TIME_MS)
        return max(1, len(await cursor.to_list()))
