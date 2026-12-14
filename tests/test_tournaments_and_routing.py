"""Step 9: tournament and team statistics (topic No. 28) and the live "1 shard vs N shards" comparison.

Unit tests need no database. The stand test runs with SHARDED_BASE_URL (e.g. http://127.0.0.1:8084).
"""
import asyncio
import json
import os
import urllib.parse
import urllib.request
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient
from pymongo.read_preferences import Primary

from content_service.application.services.queries.routing_comparison_query_service import (
    RoutingComparisonQueryService, percentile, validate_samples)
from content_service.application.services.queries.tournament_query_service import (
    MIN_TEAM_MAPS, TournamentQueryService, similar_teams, team_profile, tournament_summary)
from content_service.infrastructure.database.read_preference import read_preference
from content_service.infrastructure.database.routing_comparison import (MongoRoutingComparison, scatter_filter,
                                                                         summarize_find_explain)
from content_service.infrastructure.database.tournament_statistics import MongoTournamentStatistics, flatten
from content_service.presentation.api.app import app as content_app


def series(match, team1, team2, score1, score2, played_at, tournament='Major', players=()):
    winner = 'team1' if score1 > score2 else 'team2' if score2 > score1 else 'draw'
    return {'id': f's{match}', 'document_type': 'series', 'team1': team1, 'team2': team2, 'score1': score1,
            'score2': score2, 'winner': winner, 'winner_team': team1 if winner == 'team1' else team2,
            'played_at': played_at, 'match_id': str(match), 'tournament': tournament, 'best_of': 3,
            'map_name': None, 'players': list(players)}


def map_row(match, game, team1, team2, score1, score2, map_name, played_at, tournament='Major'):
    return {'id': f'm{match}-{game}', 'document_type': 'map', 'team1': team1, 'team2': team2, 'score1': score1,
            'score2': score2, 'winner': 'team1' if score1 > score2 else 'team2', 'map_name': map_name,
            'played_at': played_at, 'match_id': str(match), 'tournament': tournament, 'best_of': 3}


ROWS = [
    series(1, 'Vitality', 'NAVI', 2, 0, '2024-02-01T10:00:00'),
    map_row(1, 1, 'Vitality', 'NAVI', 13, 7, 'Mirage', '2024-02-01T10:00:00'),
    map_row(1, 2, 'Vitality', 'NAVI', 13, 11, 'Nuke', '2024-02-01T10:00:00'),
    series(2, 'FaZe', 'Vitality', 1, 2, '2024-02-03T18:00:00',
           players=[{'team': 1, 'player_id': '1', 'name': 'karrigan'}, {'team': 2, 'player_id': '7', 'name': 'ZywOo'},
                    {'team': 2, 'player_id': '8', 'name': 'apEX'}]),
    map_row(2, 1, 'FaZe', 'Vitality', 13, 5, 'Mirage', '2024-02-03T18:00:00'),
    map_row(2, 2, 'FaZe', 'Vitality', 9, 13, 'Inferno', '2024-02-03T18:00:00'),
    map_row(2, 3, 'FaZe', 'Vitality', 10, 13, 'Nuke', '2024-02-03T18:00:00'),
    series(3, 'NAVI', 'FaZe', 2, 1, '2024-02-02T12:00:00'),
]


def test_tournament_summary_names_the_champion_participants_and_map_pool():
    summary = tournament_summary('Major', ROWS)
    assert summary['series'] == 3 and summary['maps'] == 5 and summary['teams'] == 3
    assert summary['first_played'] == '2024-02-01T10:00:00' and summary['last_played'] == '2024-02-03T18:00:00'
    assert summary['champion'] == 'Vitality' and summary['final']['id'] == 's2'  # winner of the last series
    vitality = summary['participants'][0]
    assert vitality == {'name': 'Vitality', 'series': 2, 'wins': 2, 'losses': 0, 'maps_won': 4, 'maps_lost': 1,
                        'win_share': 1.0}
    assert summary['winners'][0] == 'Vitality'
    assert [row['map_name'] for row in summary['map_pool']] == ['Mirage', 'Nuke', 'Inferno']
    assert summary['map_pool'][0] == {'map_name': 'Mirage', 'maps': 2, 'share': 0.4, 'avg_rounds': 19.0}
    assert [row['id'] for row in summary['recent_series']] == ['s2', 's3', 's1']
    assert tournament_summary('Nothing', []) is None


def team_maps(team, wins_by_map):
    return [{'team': team, 'map_name': name, 'played': played, 'wins': wins} for name, (played, wins) in wins_by_map.items()]


def test_team_profile_reports_roster_map_win_share_recent_series_and_is_case_insensitive():
    profile = team_profile('vitality', ROWS, [])
    assert profile['name'] == 'Vitality'
    assert profile['series'] == {'played': 2, 'wins': 2, 'losses': 0, 'win_share': 1.0}
    assert profile['maps'] == {'played': 5, 'wins': 4, 'losses': 1, 'win_share': 0.8}
    assert profile['roster'] == [{'player_id': '7', 'name': 'ZywOo'}, {'player_id': '8', 'name': 'apEX'}]
    mirage = next(row for row in profile['map_stats'] if row['map_name'] == 'Mirage')
    assert mirage == {'map_name': 'Mirage', 'played': 2, 'wins': 1, 'losses': 1, 'win_share': 0.5}
    assert profile['recent_series'][0] == {'id': 's2', 'played_at': '2024-02-03T18:00:00', 'tournament': 'Major',
                                           'opponent': 'FaZe', 'result': 'win', 'score': '2:1'}
    assert team_profile('Astralis', ROWS, []) is None


def test_similar_teams_rank_by_map_win_shares_and_pool_and_skip_small_samples():
    pool = {'Mirage': (10, 7), 'Nuke': (10, 5), 'Inferno': (10, 3)}
    rows = (team_maps('Vitality', pool) + team_maps('Twin', pool)
            + team_maps('Close', {'Mirage': (10, 6), 'Nuke': (10, 5), 'Inferno': (10, 3)})
            + team_maps('Far', {'Mirage': (10, 1), 'Nuke': (10, 9), 'Inferno': (10, 9)})
            + team_maps('Tiny', {'Mirage': (3, 3), 'Nuke': (3, 3), 'Inferno': (3, 3)}))
    ranked = similar_teams('vitality', rows)
    assert [row['name'] for row in ranked] == ['Twin', 'Close', 'Far']  # Tiny has fewer than MIN_TEAM_MAPS maps
    assert ranked[0]['distance'] == 0 and ranked[0]['common_maps'] == ['Inferno', 'Mirage', 'Nuke']
    assert ranked[1]['win_share_gap'] == pytest.approx(-1 / 30, abs=1e-3)
    assert similar_teams('Tiny', rows) == [] and 9 < MIN_TEAM_MAPS


def test_query_service_returns_none_for_unknown_names_without_the_expensive_ranking():
    reader = SimpleNamespace(team_documents=AsyncMock(return_value=[]), team_map_results=AsyncMock(),
                             tournament_documents=AsyncMock(return_value=[]))
    service = TournamentQueryService(reader)
    assert asyncio.run(service.team('  Nobody ')) is None and asyncio.run(service.tournament('X')) is None
    reader.team_documents.assert_awaited_once_with('Nobody')
    reader.team_map_results.assert_not_called()


def test_flatten_keeps_line_ups_only_on_series_rows():
    record = {'_id': 'a', 'metadata': {'document_type': 'series', 'team1': 'A', 'players': [{'player_id': '1', 'team': 1}]}}
    assert flatten(record)['players'] == [{'player_id': '1', 'team': 1}] and flatten(record)['id'] == 'a'
    assert 'players' not in flatten({'_id': 'b', 'metadata': {'document_type': 'map'}})


class FakeRouting:
    def __init__(self, keys):
        self.keys, self.calls = keys, []

    async def sample_keys(self, samples):
        return self.keys[:samples]

    async def shard_count(self):
        return 3

    async def point_read(self, key):
        self.calls.append('point')
        return {'id': key['id'], 'ms': 1.0 + len(self.calls) % 3 * 0.1}

    async def scatter_read(self, key):
        self.calls.append('scatter')
        return {'id': key['id'], 'ms': 3.0}

    async def explain(self, key):
        return {'point': {'stage': 'SINGLE_SHARD', 'shards': 1}, 'scatter': {'stage': 'SHARD_MERGE', 'shards': 3}}


def test_routing_comparison_alternates_order_and_reports_percentiles():
    keys = [{'id': str(i), 'played_at': '2024-01-01', 'source_id': f'{i}:series'} for i in range(10)]
    reader = FakeRouting(keys)
    result = asyncio.run(RoutingComparisonQueryService(reader).compare(10))
    assert reader.calls[:4] == ['point', 'scatter', 'scatter', 'point']
    assert result['samples'] == 10 and result['shards'] == 3 and result['consistent']
    assert result['scatter']['p50_ms'] == 3.0 and result['point']['p95_ms'] <= 1.2
    assert result['ratio_p50'] > 2 and result['point']['plan']['stage'] == 'SINGLE_SHARD'
    assert asyncio.run(RoutingComparisonQueryService(FakeRouting([])).compare(5))['status'] == 'empty'
    assert percentile([5, 1, 3, 2, 4], .5) == 3 and percentile([1] * 19 + [100], .95) == 1
    for bad in (4, 201, True, 1.5):
        with pytest.raises(ValueError):
            validate_samples(bad)


def test_explain_summary_for_targeted_broadcast_and_unsharded_reads():
    def shard(name, keys, docs, returned):
        return {'shardName': name, 'nReturned': returned, 'totalKeysExamined': keys, 'totalDocsExamined': docs}
    targeted = {'queryPlanner': {'winningPlan': {'stage': 'SINGLE_SHARD', 'shards': [
                    {'shardName': 'shard2-rs', 'winningPlan': {'stage': 'EXPRESS_IXSCAN'}}]}},
                'executionStats': {'nReturned': 1, 'totalKeysExamined': 1, 'totalDocsExamined': 1, 'executionTimeMillis': 0,
                                   'executionStages': {'shards': [shard('shard2-rs', 1, 1, 1)]}}}
    summary = summarize_find_explain(targeted)
    assert summary['stage'] == 'SINGLE_SHARD' and summary['shards'] == 1 and summary['shard_names'] == ['shard2-rs']
    assert summary['per_shard'][0]['stage'] == 'EXPRESS_IXSCAN'
    names = ['shard1-rs', 'shard2-rs', 'shard3-rs']
    broadcast = {'queryPlanner': {'winningPlan': {'stage': 'SHARD_MERGE', 'shards': [
                     {'shardName': n, 'winningPlan': {'queryPlan': {'stage': 'LIMIT'}}} for n in names]}},
                 'executionStats': {'nReturned': 1, 'totalKeysExamined': 6, 'totalDocsExamined': 6,
                                    'executionStages': {'shards': [shard(n, 2, 2, int(n == 'shard3-rs')) for n in names]}}}
    summary = summarize_find_explain(broadcast)
    assert summary['stage'] == 'SHARD_MERGE' and summary['shards'] == 3 and summary['keys_examined'] == 6
    assert [row['returned'] for row in summary['per_shard']] == [0, 0, 1] and summary['per_shard'][0]['stage'] == 'LIMIT'
    local = summarize_find_explain({'queryPlanner': {'winningPlan': {'stage': 'IDHACK'}}, 'executionStats': {}})
    assert local['stage'] == 'IDHACK' and local['shards'] == 1


def test_scatter_filter_has_no_shard_key_and_adapters_use_the_read_preference():
    assert '_id' not in scatter_filter({'id': 'x', 'played_at': 'd', 'source_id': 's'})
    secondary = read_preference()
    database = AsyncMongoClient('mongodb://127.0.0.1:1/?replicaSet=rs0', connect=False).get_database('content')
    assert MongoRoutingComparison(database, secondary).documents.read_preference == secondary
    assert MongoTournamentStatistics(database, secondary).documents.read_preference == secondary
    assert MongoTournamentStatistics(database).documents.read_preference == Primary()


def test_api_routes_names_with_special_characters_and_validates_samples():
    reader = SimpleNamespace(
        list_tournaments=AsyncMock(return_value={'items': [], 'total': 0}),
        tournament_documents=AsyncMock(side_effect=lambda name: ROWS if name == 'Cup #1 / Europe' else []),
        list_teams=AsyncMock(return_value={'items': [{'name': 'Vitality', 'series': 2}], 'total': 1}),
        team_documents=AsyncMock(side_effect=lambda name: ROWS if name == 'Vitality' else []),
        team_map_results=AsyncMock(return_value=[]))
    content_app.state.tournaments = TournamentQueryService(reader)
    content_app.state.routing = RoutingComparisonQueryService(FakeRouting(
        [{'id': str(i), 'played_at': 'd', 'source_id': 's'} for i in range(50)]))
    client = TestClient(content_app)
    assert client.get('/api/v1/corpus/tournaments', params={'q': 'Major'}).json() == {'items': [], 'total': 0}
    name = urllib.parse.quote('Cup #1 / Europe', safe='')
    assert client.get(f'/api/v1/corpus/tournaments/{name}').json()['champion'] == 'Vitality'
    assert client.get('/api/v1/corpus/tournaments/Unknown').status_code == 404
    assert client.get('/api/v1/corpus/teams').json()['total'] == 1
    assert client.get('/api/v1/corpus/teams/Vitality').json()['series']['wins'] == 2
    assert client.get('/api/v1/corpus/teams/Nobody').status_code == 404
    assert client.get('/api/v1/distributed/routing-comparison').json()['samples'] == 50
    for samples in ('4', '201', 'x'):
        assert client.get('/api/v1/distributed/routing-comparison', params={'samples': samples}).status_code == 422


STAND = os.getenv('SHARDED_BASE_URL')


def get(path):
    with urllib.request.urlopen(STAND.rstrip('/') + path, timeout=60) as response:
        return json.loads(response.read())


@pytest.mark.skipif(not STAND, reason='set SHARDED_BASE_URL to compare routing on a live sharded stand')
def test_stand_point_read_targets_one_shard_and_the_scatter_read_every_shard():
    expected = int(os.getenv('SHARDED_EXPECTED_SHARDS', '3'))
    result = get('/api/v1/distributed/routing-comparison?samples=30')
    assert result['status'] == 'ok' and result['samples'] == 30 and result['consistent']
    assert result['shards'] == expected
    assert result['point']['plan']['stage'] == 'SINGLE_SHARD' and result['point']['plan']['shards'] == 1
    assert result['scatter']['plan']['stage'] == 'SHARD_MERGE' and result['scatter']['plan']['shards'] == expected
    assert result['point']['plan']['returned'] == result['scatter']['plan']['returned'] == 1
    assert result['point']['p50_ms'] > 0 and result['scatter']['p50_ms'] > 0


@pytest.mark.skipif(not STAND, reason='set SHARDED_BASE_URL to read tournament and team statistics from a live stand')
def test_stand_tournament_and_team_statistics_agree():
    tournaments = get('/api/v1/corpus/tournaments')
    assert tournaments['total'] > 10 and tournaments['items']
    name = next(item['name'] for item in tournaments['items'] if item['series'] >= 5)
    summary = get('/api/v1/corpus/tournaments/' + urllib.parse.quote(name, safe=''))
    assert summary['series'] >= 5 and summary['participants'] and summary['map_pool']
    team = summary['participants'][0]['name']
    profile = get('/api/v1/corpus/teams/' + urllib.parse.quote(team, safe=''))
    assert profile['series']['played'] >= summary['participants'][0]['series']
    assert profile['roster'] and profile['map_stats'] and profile['recent_series']
    assert any(row['name'] == name for row in profile['tournaments']) or len(profile['tournaments']) == 10


def test_owned_documents_exclude_orphans_left_by_a_migration():
    from content_service.infrastructure.database.distributed_aggregation import owned_documents
    assert owned_documents({'shard': 's1', 'storageStats': {'count': 49807, 'numOrphanDocs': 16684}}) == 33123
    assert owned_documents({'shard': 's3', 'storageStats': {'count': 33457, 'numOrphanDocs': 0}}) == 33457
    assert owned_documents({'shard': 's2', 'storageStats': {'count': 10}}) == 10
    assert owned_documents({'count': 7}) == 7  # plain `count` rows (older callers, mocks)
