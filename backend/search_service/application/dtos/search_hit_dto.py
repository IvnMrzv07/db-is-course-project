from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, kw_only=True)
class SearchHitDTO:
    """Typed application boundary data. Hits are ordered by relevance; the raw engine score is not
    part of the contract (it is not comparable across queries, shards or index versions)."""

    entity_id: UUID
    entity_type: str
    title: str
    snippet: str
    highlights: tuple[str, ...]
    source_version: int
