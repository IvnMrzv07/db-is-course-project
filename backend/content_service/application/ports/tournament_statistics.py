"""Read-only access to tournaments and teams of the factual corpus (topic No. 28)."""
from typing import Protocol


class TournamentTeamReader(Protocol):
    async def list_tournaments(self, name: str) -> dict:
        """{'items': [{'name', 'series', 'maps', 'teams', 'first_played', 'last_played'}], 'total'}."""
        ...

    async def tournament_documents(self, name: str) -> list[dict]:
        """Series and map rows of one tournament: flat dicts with `id`, `document_type`, `team1`, `team2`,
        `winner`, `winner_team`, `score1`, `score2`, `map_name`, `played_at`, `best_of`, `match_id`, `tournament`."""
        ...

    async def list_teams(self, name: str) -> dict:
        """{'items': [{'name', 'series', 'last_played'}], 'total'}."""
        ...

    async def team_documents(self, name: str) -> list[dict]:
        """The same rows for every series and map of one team (exact name), with `players` on series rows."""
        ...

    async def team_map_results(self) -> list[dict]:
        """[{'team', 'map_name', 'played', 'wins'}] over every map document: input of the similar-teams ranking."""
        ...
