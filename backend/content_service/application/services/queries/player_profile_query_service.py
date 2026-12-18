"""Real-corpus player profiles based on recorded appearances and map statistics."""

import re
import logging
import asyncio
from dataclasses import dataclass
from typing import Protocol


COUNTRY_IN_SOURCE_NAME = r"\([^()]+\)\s*,\s*([A-Z]{2})\s*$"
MIN_COMPARABLE_MAPS = 5
SIMILARITY_SCALES = {"kd": 0.25, "adr": 15, "kast": 10}


class PlayerProfileReader(Protocol):
    async def list_players(self, name: str, country: str | None) -> dict: ...
    async def appearances(self, player_id: str) -> list[dict]: ...
    async def map_totals(self) -> list[dict]: ...


def team_history(appearances: list[dict]) -> list[dict]:
    teams = {}
    for appearance in appearances:
        team, date = appearance["team"], appearance["played_at"]
        key = team.casefold()
        entry = teams.setdefault(key, {
            "name": team, "first_seen": date, "last_seen": date, "matches": set(), "maps": 0,
        })
        entry["first_seen"] = min(entry["first_seen"], date)
        if date >= entry["last_seen"]:
            entry["name"], entry["last_seen"] = team, date
        if appearance["match_id"]:
            entry["matches"].add(appearance["match_id"])
        entry["maps"] += appearance["document_type"] == "map"
    result = [{**entry, "matches": len(entry["matches"])} for entry in teams.values()]
    return sorted(result, key=lambda row: (row["last_seen"], row["name"]), reverse=True)


def profile_metrics(totals: dict) -> dict:
    maps = totals["maps"]
    return {"maps": maps,
            "kd": totals["kills"] / totals["deaths"] if totals["deaths"] else None,
            "adr": totals["adr"] / maps, "kast": totals["kast"] / maps}


def round_metrics(metrics: dict) -> dict:
    return {**metrics, **{key: round(metrics[key], 2) if metrics[key] is not None else None
                         for key in SIMILARITY_SCALES}}


def similar_players(player_id: str, totals: list[dict]) -> tuple[dict | None, list[dict]]:
    target = next((profile_metrics(row) for row in totals if row["player_id"] == player_id), None)
    if target is None or target["kd"] is None or target["maps"] < MIN_COMPARABLE_MAPS:
        return round_metrics(target) if target is not None else None, []
    rankings = []
    for row in totals:
        if row["player_id"] == player_id or row["maps"] < MIN_COMPARABLE_MAPS or not row["deaths"]:
            continue
        metrics = profile_metrics(row)
        differences = {key: metrics[key] - target[key] for key in SIMILARITY_SCALES}
        distance = sum(abs(differences[key]) / scale for key, scale in SIMILARITY_SCALES.items())
        rankings.append((distance, -metrics["maps"], row["player_id"], {
            "player_id": row["player_id"], "name": row["name"], **round_metrics(metrics),
            "differences": {key: round(value, 2) for key, value in differences.items()},
        }))
    rankings.sort(key=lambda entry: entry[:3])
    return round_metrics(target), [entry[3] for entry in rankings[:5]]


@dataclass
class PlayerProfileQueryService:
    reader: PlayerProfileReader
    recommendations_enabled: bool = True

    async def list_players(self, name: str, country: str | None) -> dict:
        return await self.reader.list_players(name.strip(), country)

    async def get(self, player_id: str) -> dict | None:
        appearances = await self.reader.appearances(player_id)
        if not appearances:
            return None
        name = appearances[0]["player_name"]
        country = next((match[1] for row in appearances
                        if (match := re.search(COUNTRY_IN_SOURCE_NAME, row["player_name"]))), None)
        metrics, recommendations, available = None, [], self.recommendations_enabled
        if available:
            try:
                async with asyncio.timeout(3):
                    metrics, recommendations = similar_players(player_id, await self.reader.map_totals())
            except Exception:
                logging.getLogger(__name__).warning('Player comparison unavailable', exc_info=True)
                available = False
        return {"player_id": player_id, "name": name, "country": country, "teams": team_history(appearances),
                "recommendations_available": available, "metrics": metrics, "recommendations": recommendations, "minimum_maps": MIN_COMPARABLE_MAPS}
