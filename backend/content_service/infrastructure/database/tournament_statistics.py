"""MongoDB reads for tournament and team statistics (published factual `kaggle-cs`, template_version 2).

Exact names use the `{metadata.tournament: 1, _id: 1}`, `{metadata.team1: 1, _id: 1}` and `{metadata.team2: 1, _id: 1}`
indexes; the list endpoints aggregate the factual corpus. Read-only: routed by READ_PREFERENCE.
"""
import re

from content_service.infrastructure.database.player_profiles import MATCH, MAX_QUERY_MS
from content_service.infrastructure.database.read_preference import WRITE_PATH

LIST_LIMIT = 50
ROW_LIMIT = 20_000
FIELDS = ('document_type', 'team1', 'team2', 'winner', 'winner_team', 'score1', 'score2', 'map_name', 'played_at',
          'best_of', 'match_id', 'tournament')
PROJECTION = {**{f'metadata.{name}': 1 for name in FIELDS}, 'metadata.players.player_id': 1,
              'metadata.players.name': 1, 'metadata.players.team': 1}


def flatten(record: dict) -> dict:
    metadata = record.get('metadata') or {}
    row = {'id': str(record['_id']), **{name: metadata.get(name) for name in FIELDS}}
    if metadata.get('document_type') == 'series':
        row['players'] = [player for player in metadata.get('players') or [] if isinstance(player, dict)]
    return row


def _contains(name: str) -> dict:
    return {'$regex': re.escape(name), '$options': 'i'}


def _page(items_stage: list[dict]) -> dict:
    return {'$facet': {'items': [*items_stage, {'$limit': LIST_LIMIT}], 'total': [{'$count': 'count'}]}}


def _unpage(result: dict) -> dict:
    return {'items': result['items'], 'total': result['total'][0]['count'] if result['total'] else 0}


class MongoTournamentStatistics:
    def __init__(self, database, read_preference=WRITE_PATH):
        self.documents = database.source_documents.with_options(read_preference=read_preference)

    async def _aggregate(self, pipeline: list[dict]) -> list[dict]:
        cursor = await self.documents.aggregate(pipeline, maxTimeMS=MAX_QUERY_MS)
        return await cursor.to_list()

    async def _rows(self, query: dict) -> list[dict]:
        cursor = self.documents.find({**MATCH, **query}, PROJECTION).limit(ROW_LIMIT).max_time_ms(MAX_QUERY_MS)
        return [flatten(record) async for record in cursor]

    async def list_tournaments(self, name: str) -> dict:
        match = {**MATCH, 'metadata.tournament': _contains(name) if name else {'$type': 'string', '$ne': ''}}
        series = {'$eq': ['$metadata.document_type', 'series']}
        result = await self._aggregate([
            {'$match': match},
            {'$group': {'_id': '$metadata.tournament',
                        'series': {'$sum': {'$cond': [series, 1, 0]}},
                        'maps': {'$sum': {'$cond': [series, 0, 1]}},
                        'first_played': {'$min': '$metadata.played_at'}, 'last_played': {'$max': '$metadata.played_at'},
                        'team1': {'$addToSet': '$metadata.team1'}, 'team2': {'$addToSet': '$metadata.team2'}}},
            {'$project': {'_id': 0, 'name': '$_id', 'series': 1, 'maps': 1, 'first_played': 1, 'last_played': 1,
                          'teams': {'$size': {'$setUnion': ['$team1', '$team2']}}}},
            _page([{'$sort': {'last_played': -1, 'name': 1}}])])
        return _unpage(result[0])

    async def tournament_documents(self, name: str) -> list[dict]:
        return await self._rows({'metadata.tournament': name})

    async def list_teams(self, name: str) -> dict:
        side = lambda field: {'$cond': [{'$eq': [{'$type': field}, 'string']}, {'$trim': {'input': field}}, '']}
        pipeline = [{'$match': {**MATCH, 'metadata.document_type': 'series'}},
                    {'$project': {'played_at': '$metadata.played_at',
                                  'team': [side('$metadata.team1'), side('$metadata.team2')]}},
                    {'$unwind': '$team'}, {'$match': {'team': _contains(name) if name else {'$ne': ''}}},
                    {'$group': {'_id': '$team', 'series': {'$sum': 1}, 'last_played': {'$max': '$played_at'}}},
                    {'$project': {'_id': 0, 'name': '$_id', 'series': 1, 'last_played': 1}},
                    _page([{'$sort': {'series': -1, 'name': 1}}])]
        return _unpage((await self._aggregate(pipeline))[0])

    async def team_documents(self, name: str) -> list[dict]:
        rows = await self._rows({'$or': [{'metadata.team1': name}, {'metadata.team2': name}]})
        if rows:
            return rows
        # Case-insensitive fallback for typed names ("natus vincere"): anchored, so still one team.
        exact = {'$regex': f'^\\s*{re.escape(name)}\\s*$', '$options': 'i'}
        return await self._rows({'$or': [{'metadata.team1': exact}, {'metadata.team2': exact}]})

    async def team_map_results(self) -> list[dict]:
        def side(own: str, team: str) -> dict:
            return {'team': {'$trim': {'input': {'$ifNull': [f'$metadata.{team}', '']}}},
                    'win': {'$cond': [{'$eq': ['$metadata.winner', own]}, 1, 0]}}
        return await self._aggregate([
            {'$match': {**MATCH, 'metadata.document_type': 'map', 'metadata.map_name': {'$type': 'string'}}},
            {'$project': {'map_name': '$metadata.map_name', 'side': [side('team1', 'team1'), side('team2', 'team2')]}},
            {'$unwind': '$side'}, {'$match': {'side.team': {'$ne': ''}}},
            {'$group': {'_id': {'team': '$side.team', 'map_name': '$map_name'}, 'played': {'$sum': 1},
                        'wins': {'$sum': '$side.win'}}},
            {'$project': {'_id': 0, 'team': '$_id.team', 'map_name': '$_id.map_name', 'played': 1, 'wins': 1}}])
