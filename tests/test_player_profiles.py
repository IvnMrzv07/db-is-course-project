import asyncio

from content_service.application.services.queries.player_profile_query_service import PlayerProfileQueryService


def appearance(team, date, match, kind):
    return {"team": team, "player_name": "player (Name), UA", "played_at": date,
            "match_id": match, "document_type": kind}


class PlayerReader:
    async def appearances(self, player_id):
        if player_id != "target":
            return []
        return [appearance("Current", "2025-07-03", "m2", "map"),
                appearance("current", "2025-07-02", "m2", "series"),
                appearance("Former", "2024-06-01", "m1", "map")]

    async def map_totals(self):
        return [{"player_id": player_id, "name": player_id, "maps": maps, "kills": kills, "deaths": deaths,
                 "adr": adr * maps, "kast": kast * maps}
                for player_id, maps, kills, deaths, adr, kast in (
                    ("target", 10, 100, 80, 80, 75), ("close", 8, 80, 64, 81, 74),
                    ("far", 12, 60, 100, 40, 50), ("too-few", 4, 40, 32, 80, 75),
                    ("no-deaths", 10, 100, 0, 80, 75),
                )]


def test_profile_counts_one_match_across_map_and_series_and_ranks_comparable_players():
    profile = asyncio.run(PlayerProfileQueryService(PlayerReader()).get("target"))
    assert profile["country"] == "UA"
    assert profile["teams"] == [
        {"name": "Current", "first_seen": "2025-07-02", "last_seen": "2025-07-03", "matches": 1, "maps": 1},
        {"name": "Former", "first_seen": "2024-06-01", "last_seen": "2024-06-01", "matches": 1, "maps": 1},
    ]
    assert [row["player_id"] for row in profile["recommendations"]] == ["close", "far"]
    assert profile["recommendations"][0]["differences"] == {"kd": 0, "adr": 1, "kast": -1}


def test_profile_returns_missing_for_unknown_player():
    assert asyncio.run(PlayerProfileQueryService(PlayerReader()).get("unknown")) is None
