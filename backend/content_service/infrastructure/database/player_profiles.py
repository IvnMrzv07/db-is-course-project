"""MongoDB queries restricted to published player observations in the factual corpus."""

import re

from content_service.application.services.queries.player_profile_query_service import COUNTRY_IN_SOURCE_NAME
from content_service.infrastructure.database.read_preference import WRITE_PATH


MATCH = {"corpus_scope": "kaggle-cs", "publication_status": "published", "metadata.template_version": "2",
         "metadata.document_type": {"$in": ["map", "series"]}}
PLAYER = "$metadata.players"
MAX_QUERY_MS = 8_000


def observations() -> list[dict]:
    return [{"$unwind": PLAYER}, {"$match": {
        "metadata.players.player_id": {"$type": "string", "$ne": ""},
        "metadata.players.name": {"$type": "string", "$ne": ""},
    }}]


class MongoPlayerProfiles:
    def __init__(self, database, read_preference=WRITE_PATH):
        # Read-only aggregations: routed by READ_PREFERENCE (a SECONDARY by default).
        self.documents = database.source_documents.with_options(read_preference=read_preference)

    async def list_players(self, name: str, country: str | None) -> dict:
        name_filter = {"$regex": re.escape(name), "$options": "i"}
        pipeline = [{"$match": MATCH}, *observations(), {"$group": {
            "_id": f"{PLAYER}.player_id", "name": {"$max": f"{PLAYER}.name"},
            "country_name": {"$max": {"$cond": [
                {"$regexMatch": {"input": f"{PLAYER}.name", "regex": COUNTRY_IN_SOURCE_NAME}}, f"{PLAYER}.name", None,
            ]}},
            "maps": {"$sum": {"$cond": [{"$eq": ["$metadata.document_type", "map"]}, 1, 0]}},
        }}, {"$set": {"annotation": {"$regexFind": {
            "input": {"$ifNull": ["$country_name", ""]}, "regex": COUNTRY_IN_SOURCE_NAME,
        }}}}, {"$project": {
            "_id": 0, "player_id": "$_id", "name": 1, "maps": 1,
            "country": {"$ifNull": [{"$arrayElemAt": ["$annotation.captures", 0]}, None]},
        }}]
        if name:
            pipeline.append({"$match": {"$or": [{"name": name_filter}, {"player_id": name}]}})
        if country:
            pipeline.append({"$match": {"country": country}})
        pipeline.append({"$facet": {
            "items": [{"$sort": {"maps": -1, "name": 1, "player_id": 1}}, {"$limit": 25}],
            "total": [{"$count": "count"}],
        }})
        cursor = await self.documents.aggregate(pipeline, maxTimeMS=MAX_QUERY_MS)
        result = await cursor.next()
        return {"items": result["items"], "total": result["total"][0]["count"] if result["total"] else 0}

    async def appearances(self, player_id: str) -> list[dict]:
        cursor = self.documents.find({**MATCH, "metadata.players.player_id": player_id}, {
            "metadata.players": 1, "metadata.team1": 1, "metadata.team2": 1, "metadata.played_at": 1,
            "metadata.document_type": 1, "metadata.match_id": 1,
        }).sort([("metadata.played_at", -1), ("_id", 1)]).max_time_ms(MAX_QUERY_MS)
        rows = []
        async for record in cursor:
            metadata = record["metadata"]
            players = [player for player in metadata["players"] if player.get("player_id") == player_id]
            teams = {player.get("team") for player in players}
            if len(teams) != 1 or not metadata.get("played_at"):
                continue
            side = next(iter(teams))
            team = (metadata.get(f"team{side}") or "").strip()
            name = next((player["name"] for player in players if player.get("name")), None)
            if team and name:
                rows.append({"team": team, "player_name": name, "played_at": metadata["played_at"],
                             "match_id": metadata.get("match_id"), "document_type": metadata["document_type"]})
        return rows

    async def map_totals(self) -> list[dict]:
        stats = ("kills", "deaths", "adr", "kast")
        pipeline = [{"$match": {**MATCH, "metadata.document_type": "map"}}, *observations(),
                    {"$match": {f"metadata.players.{key}": {"$type": "number"} for key in stats}},
                    {"$group": {"_id": {"player": f"{PLAYER}.player_id", "map": "$_id"},
                                "name": {"$first": f"{PLAYER}.name"},
                                **{key: {"$first": f"{PLAYER}.{key}"} for key in stats}}},
                    {"$group": {"_id": "$_id.player", "name": {"$max": "$name"}, "maps": {"$sum": 1},
                                **{key: {"$sum": f"${key}"} for key in stats}}},
                    {"$project": {"_id": 0, "player_id": "$_id", "name": 1, "maps": 1,
                                  **dict.fromkeys(stats, 1)}}]
        cursor = await self.documents.aggregate(pipeline, maxTimeMS=MAX_QUERY_MS)
        return await cursor.to_list()
