from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from typing import Protocol
from analytics_service.application.dtos.relationship_dto import RelationshipDTO


@dataclass(kw_only=True)
class RelationshipReaderAdapter:
    """Concrete technology adapter stub; all I/O remains unimplemented.

    Relationships are derived from match lineups stored in MongoDB with a bounded
    traversal (`$graphLookup` with `maxDepth`, depth 2-3); no separate graph
    database and no relational store are used (decision D-mongo-only).
    """

    connection_url: str

    async def find_connections(self, player_id: UUID, max_depth: int) -> tuple[RelationshipDTO, ...]:
        """Traverse bounded player-team relationships with participation evidence"""
        raise NotImplementedError("Traverse bounded player-team relationships with participation evidence")
