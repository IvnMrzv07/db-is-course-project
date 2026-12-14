"""MongoDB adapters of the shadow read workload.

* `MongoReadWorkloadControl`: target rate in `content.read_workload_control` (always PRIMARY, so a new rate is seen
  at once) and per-second samples in `content.read_workload_stats` (TTL index on `at`).
* `MongoShadowReader`: the reads themselves, routed by the configured read preference (`secondaryPreferred`).
"""
from datetime import datetime, timezone

from content_service.application.dtos.document_query import DocumentQuery
from content_service.domain.services.read_workload import LIST_PAGE_SIZE, ReadKeySpace, ReadRequest
from content_service.infrastructure.database.corpus_repository import mongo_filter

CONTROL_ID = 'shadow-read'
STATS_TTL_SECONDS = 3600
QUERY_MS = 2000
FACTUAL = {'corpus_scope': 'kaggle-cs', 'publication_status': 'published'}
DOCUMENT_SAMPLE = 5000
TEAM_LIMIT = 400
PLAYER_SAMPLE = 400


class MongoReadWorkloadControl:
    def __init__(self, database):
        self.control = database.read_workload_control
        self.stats = database.read_workload_stats

    async def initialize(self) -> None:
        await self.stats.create_index([('at', 1)], expireAfterSeconds=STATS_TTL_SECONDS)

    async def target_rate(self) -> dict:
        row = await self.control.find_one({'_id': CONTROL_ID})
        return {'target_rate': int(row['target_rate']), 'updated_at': row.get('updated_at')} if row else \
            {'target_rate': 0, 'updated_at': None}

    async def set_target_rate(self, rate: int) -> dict:
        now = datetime.now(timezone.utc)
        await self.control.update_one({'_id': CONTROL_ID}, {'$set': {'target_rate': rate, 'updated_at': now}},
                                      upsert=True)
        return {'target_rate': rate, 'updated_at': now}

    async def record(self, sample: dict) -> None:
        await self.stats.insert_one(dict(sample))

    async def recent(self, limit: int) -> list[dict]:
        cursor = self.stats.find({}, {'_id': 0}).sort('at', -1).limit(limit)
        return [row async for row in cursor]


class MongoShadowReader:
    def __init__(self, database, read_preference):
        self.read_preference = read_preference
        self.documents = database.source_documents.with_options(read_preference=read_preference)

    async def key_space(self) -> ReadKeySpace:
        sample = await self.documents.aggregate([
            {'$match': {'corpus_scope': {'$in': ['kaggle-cs', 'synthetic-cs']}, 'publication_status': 'published'}},
            {'$sample': {'size': DOCUMENT_SAMPLE}}, {'$project': {'_id': 1}}], maxTimeMS=10_000)
        ids = tuple(sorted({row['_id'] async for row in sample}))
        teams = await self.documents.distinct('metadata.team1', FACTUAL, maxTimeMS=10_000)
        teams = tuple(sorted(team for team in teams if isinstance(team, str) and team.strip()))[:TEAM_LIMIT]
        tournaments = await self.documents.distinct('metadata.tournament', FACTUAL, maxTimeMS=10_000)
        tournaments = tuple(sorted(name for name in tournaments if isinstance(name, str) and name.strip()))
        players = await self.documents.aggregate([
            {'$match': {**FACTUAL, 'metadata.document_type': 'map'}}, {'$sample': {'size': PLAYER_SAMPLE}},
            {'$unwind': '$metadata.players'},
            {'$project': {'_id': 0, 'player': '$metadata.players.player_id', 'side': '$metadata.players.team',
                          'team1': '$metadata.team1', 'team2': '$metadata.team2'}}], maxTimeMS=10_000)
        pairs = set()
        async for row in players:
            team = row.get('team1') if str(row.get('side')) == '1' else row.get('team2')
            if isinstance(row.get('player'), str) and row['player'] and isinstance(team, str) and team:
                pairs.add((team, row['player']))
        return ReadKeySpace(document_ids=ids, teams=teams, tournaments=tournaments, players=tuple(sorted(pairs)))

    async def execute(self, request: ReadRequest) -> None:
        if request.kind == 'document':
            await self.documents.find_one({'_id': request.key[0], 'publication_status': 'published'},
                                          {'text': 0}, max_time_ms=QUERY_MS)
        elif request.kind == 'list':
            await self._list(*request.key)
        elif request.kind == 'player':
            await self._player(*request.key)
        elif request.kind == 'team':
            await self._team(request.key[0])
        else:
            raise ValueError(f'Unknown read kind {request.kind}')

    async def _list(self, field: str, value, page: int) -> None:
        query = DocumentQuery(page=page, page_size=LIST_PAGE_SIZE,
                              document_type=value if field == 'type' else None,
                              team=value if field == 'team' else None,
                              tournament=value if field == 'tournament' else None)
        cursor = self.documents.find(mongo_filter(query), {'text': 0}).sort('_id', 1) \
            .skip((page - 1) * LIST_PAGE_SIZE).limit(LIST_PAGE_SIZE).max_time_ms(QUERY_MS)
        await cursor.to_list()

    @staticmethod
    def _team_match(team: str) -> dict:
        # metadata.team1 / metadata.team2 are indexed: both statistics reads stay index scans.
        return {**FACTUAL, '$or': [{'metadata.team1': team}, {'metadata.team2': team}]}

    async def _player(self, team: str, player_id: str) -> None:
        cursor = await self.documents.aggregate([
            {'$match': {**self._team_match(team), 'metadata.document_type': 'map'}},
            {'$unwind': '$metadata.players'}, {'$match': {'metadata.players.player_id': player_id}},
            {'$group': {'_id': '$metadata.players.player_id', 'maps': {'$sum': 1},
                        'kills': {'$sum': '$metadata.players.kills'}, 'deaths': {'$sum': '$metadata.players.deaths'},
                        'adr': {'$avg': '$metadata.players.adr'}}}], maxTimeMS=QUERY_MS)
        await cursor.to_list()

    async def _team(self, team: str) -> None:
        cursor = await self.documents.aggregate([
            {'$match': {**self._team_match(team), 'metadata.document_type': 'series'}},
            {'$group': {'_id': None, 'series': {'$sum': 1}, 'first': {'$min': '$metadata.played_at'},
                        'last': {'$max': '$metadata.played_at'}}}], maxTimeMS=QUERY_MS)
        await cursor.to_list()
