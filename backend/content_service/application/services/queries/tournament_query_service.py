"""Tournament and team statistics of the factual corpus (topic No. 28: esports tournaments and players).

Everything is derived from the published `kaggle-cs` series and map documents: a series row holds the series
score (maps won) and both line-ups, a map row the round score of one map. The champion of a tournament is the
winner of its last played series (the final in a bracket; for a league stage it is only the last series, and
the response says which series it was).
"""
import asyncio
import logging
from dataclasses import dataclass

from content_service.application.ports.tournament_statistics import TournamentTeamReader

RECENT_SERIES = 10
MIN_TEAM_MAPS = 20          # similar teams: only teams with enough maps to compare
MIN_MAP_SAMPLE = 3          # a map enters the comparison after 3 maps played by both teams
SIMILAR_TEAMS = 5


def _key(name: str | None) -> str:
    return (name or '').strip().casefold()


def _share(part: int, whole: int, digits: int = 3):
    return round(part / whole, digits) if whole else None


def _side(row: dict, team: str) -> int | None:
    key = _key(team)
    if _key(row.get('team1')) == key:
        return 1
    if _key(row.get('team2')) == key:
        return 2
    return None


def _result(row: dict, side: int) -> str:
    winner = row.get('winner')
    if winner == f'team{side}':
        return 'win'
    if winner == f'team{3 - side}':
        return 'loss'
    return 'draw' if winner == 'draw' else 'unknown'


def _latest_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: (row.get('played_at') or '', row.get('match_id') or '', row['id']), reverse=True)


def _series_view(row: dict) -> dict:
    return {key: row.get(key) for key in ('id', 'played_at', 'team1', 'team2', 'score1', 'score2', 'winner_team',
                                           'best_of', 'match_id')}


def tournament_summary(name: str, documents: list[dict]) -> dict | None:
    if not documents:
        return None
    series = _latest_first([row for row in documents if row.get('document_type') == 'series'])
    maps = [row for row in documents if row.get('document_type') == 'map']
    teams: dict[str, dict] = {}
    for row in series:
        for side in (1, 2):
            team = (row.get(f'team{side}') or '').strip()
            if not team:
                continue
            entry = teams.setdefault(_key(team), {'name': team, 'series': 0, 'wins': 0, 'losses': 0,
                                                  'maps_won': 0, 'maps_lost': 0})
            entry['series'] += 1
            result = _result(row, side)
            entry['wins'] += result == 'win'
            entry['losses'] += result == 'loss'
            own, other = row.get(f'score{side}'), row.get(f'score{3 - side}')
            if isinstance(own, (int, float)) and isinstance(other, (int, float)):
                entry['maps_won'] += int(own)
                entry['maps_lost'] += int(other)
    participants = sorted(({**entry, 'win_share': _share(entry['wins'], entry['wins'] + entry['losses'])}
                           for entry in teams.values()),
                          key=lambda entry: (-entry['wins'], entry['losses'], _key(entry['name'])))
    pool: dict[str, dict] = {}
    for row in maps:
        map_name = row.get('map_name')
        if not map_name:
            continue
        entry = pool.setdefault(map_name, {'map_name': map_name, 'maps': 0, 'rounds': 0, 'scored': 0})
        entry['maps'] += 1
        if isinstance(row.get('score1'), (int, float)) and isinstance(row.get('score2'), (int, float)):
            entry['scored'] += 1
            entry['rounds'] += row['score1'] + row['score2']
    map_pool = sorted(({'map_name': entry['map_name'], 'maps': entry['maps'], 'share': _share(entry['maps'], len(maps)),
                        'avg_rounds': _share(entry['rounds'], entry['scored'], 1)} for entry in pool.values()),
                      key=lambda entry: (-entry['maps'], entry['map_name']))
    final = series[0] if series else None
    champion = final.get('winner_team') if final and final.get('winner') in ('team1', 'team2') else None
    dates = [row['played_at'] for row in documents if row.get('played_at')]
    return {'name': name, 'first_played': min(dates, default=None), 'last_played': max(dates, default=None),
            'series': len(series), 'maps': len(maps), 'teams': len(participants),
            'champion': champion, 'final': _series_view(final) if final else None,
            'winners': [entry['name'] for entry in participants[:3] if entry['wins']],
            'participants': participants, 'map_pool': map_pool,
            'recent_series': [_series_view(row) for row in series[:RECENT_SERIES * 2]]}


def _team_maps(rows: list[dict]) -> dict[str, dict]:
    """{team key: {'name', 'maps': {map: [played, wins]}}} from the per-(team, map) totals."""
    teams: dict[str, dict] = {}
    for row in rows:
        team, map_name = (row.get('team') or '').strip(), row.get('map_name')
        if not team or not map_name:
            continue
        entry = teams.setdefault(_key(team), {'name': team, 'maps': {}})
        played, wins = entry['maps'].get(map_name, (0, 0))
        entry['maps'][map_name] = (played + row['played'], wins + row['wins'])
    return teams


def _vector(maps: dict[str, tuple]) -> tuple[int, int]:
    return sum(played for played, _ in maps.values()), sum(wins for _, wins in maps.values())


def similar_teams(name: str, rows: list[dict]) -> list[dict]:
    """Nearest teams by how they play the map pool: the mean gap of per-map win shares on the maps both played
    at least MIN_MAP_SAMPLE times, plus half the gap of map-pool shares (how often each map is played)."""
    teams = _team_maps(rows)
    target = teams.get(_key(name))
    if target is None or _vector(target['maps'])[0] < MIN_TEAM_MAPS:
        return []
    target_total, target_wins = _vector(target['maps'])
    ranking = []
    for key, other in teams.items():
        total, wins = _vector(other['maps'])
        if key == _key(name) or total < MIN_TEAM_MAPS:
            continue
        common = [map_name for map_name, (played, _) in other['maps'].items()
                  if played >= MIN_MAP_SAMPLE and target['maps'].get(map_name, (0, 0))[0] >= MIN_MAP_SAMPLE]
        if len(common) < 3:
            continue
        win_gap = sum(abs(other['maps'][m][1] / other['maps'][m][0] - target['maps'][m][1] / target['maps'][m][0])
                      for m in common) / len(common)
        names = set(other['maps']) | set(target['maps'])
        pool_gap = sum(abs(other['maps'].get(m, (0, 0))[0] / total - target['maps'].get(m, (0, 0))[0] / target_total)
                       for m in names) / 2
        distance = win_gap + pool_gap / 2
        ranking.append((distance, -total, key, {
            'name': other['name'], 'maps': total, 'win_share': _share(wins, total),
            'common_maps': sorted(common), 'distance': round(distance, 3),
            'win_share_gap': round(wins / total - target_wins / target_total, 3)}))
    ranking.sort(key=lambda entry: entry[:3])
    return [entry[3] for entry in ranking[:SIMILAR_TEAMS]]


def team_profile(name: str, documents: list[dict], map_results: list[dict]) -> dict | None:
    rows = [(row, side) for row in documents if (side := _side(row, name))]
    if not rows:
        return None
    series = [(row, side) for row, side in rows if row.get('document_type') == 'series']
    maps = [(row, side) for row, side in rows if row.get('document_type') == 'map']
    series.sort(key=lambda item: (item[0].get('played_at') or '', item[0].get('match_id') or '', item[0]['id']), reverse=True)
    display = next((row[f'team{side}'] for row, side in series or rows), name).strip()
    results = [_result(row, side) for row, side in series]
    map_results_own = [_result(row, side) for row, side in maps]
    per_map: dict[str, dict] = {}
    for (row, side), result in zip(maps, map_results_own):
        if not row.get('map_name'):
            continue
        entry = per_map.setdefault(row['map_name'], {'map_name': row['map_name'], 'played': 0, 'wins': 0, 'losses': 0})
        entry['played'] += 1
        entry['wins'] += result == 'win'
        entry['losses'] += result == 'loss'
    map_stats = sorted(({**entry, 'win_share': _share(entry['wins'], entry['wins'] + entry['losses'])}
                        for entry in per_map.values()), key=lambda entry: (-entry['played'], entry['map_name']))
    roster, appearances = [], {}
    for row, side in series:
        players = [player for player in row.get('players') or [] if player.get('team') == side and player.get('player_id')]
        if players and not roster:
            roster = [{'player_id': str(player['player_id']), 'name': player.get('name')} for player in players]
        for player in players:
            entry = appearances.setdefault(str(player['player_id']), {'player_id': str(player['player_id']),
                                                                       'name': player.get('name'), 'series': 0})
            entry['series'] += 1
    recent = []
    for (row, side), result in list(zip(series, results))[:RECENT_SERIES]:
        own, other = row.get(f'score{side}'), row.get(f'score{3 - side}')
        recent.append({'id': row['id'], 'played_at': row.get('played_at'), 'tournament': row.get('tournament'),
                       'opponent': row.get(f'team{3 - side}'), 'result': result,
                       'score': f'{own}:{other}' if own is not None and other is not None else None})
    tournaments = {}
    for row, _ in series:
        if row.get('tournament'):
            tournaments.setdefault(row['tournament'], row.get('played_at'))
    dates = [row['played_at'] for row, _ in rows if row.get('played_at')]
    return {'name': display, 'first_played': min(dates, default=None), 'last_played': max(dates, default=None),
            'series': {'played': len(series), 'wins': results.count('win'), 'losses': results.count('loss'),
                       'win_share': _share(results.count('win'), results.count('win') + results.count('loss'))},
            'maps': {'played': len(maps), 'wins': map_results_own.count('win'), 'losses': map_results_own.count('loss'),
                     'win_share': _share(map_results_own.count('win'),
                                         map_results_own.count('win') + map_results_own.count('loss'))},
            'roster': roster,
            'core_players': sorted(appearances.values(), key=lambda entry: (-entry['series'], entry['name'] or ''))[:8],
            'map_stats': map_stats, 'recent_series': recent,
            'tournaments': [{'name': key, 'last_played': value} for key, value in list(tournaments.items())[:10]],
            'similar_teams': similar_teams(display, map_results),
            'minimum_maps': MIN_TEAM_MAPS}


@dataclass
class TournamentQueryService:
    reader: TournamentTeamReader
    recommendations_enabled: bool = True

    async def list_tournaments(self, name: str) -> dict:
        return await self.reader.list_tournaments(name.strip())

    async def tournament(self, name: str) -> dict | None:
        return tournament_summary(name, await self.reader.tournament_documents(name))

    async def list_teams(self, name: str) -> dict:
        return await self.reader.list_teams(name.strip())

    async def team(self, name: str) -> dict | None:
        documents = await self.reader.team_documents(name.strip())
        if not documents:
            return None
        if self.recommendations_enabled:
            try:
                async with asyncio.timeout(3):
                    totals = await self.reader.team_map_results()
                    return team_profile(name.strip(), documents, totals)
            except Exception:
                logging.getLogger(__name__).warning('Team comparison unavailable', exc_info=True)
        result = team_profile(name.strip(), documents, [])
        if result is not None:
            result['recommendations_available'] = False
        return result
