"""Measured comparison of a shard-key point read with a scatter-gather read of the same document."""
from typing import Protocol


class RoutingComparisonReader(Protocol):
    async def sample_keys(self, samples: int) -> list[dict]:
        """Random factual documents: [{'id', 'played_at', 'source_id'}]."""
        ...

    async def point_read(self, key: dict) -> dict:
        """Read by the shard key (`_id`, hashed): mongos targets one shard. Returns {'id', 'ms'}."""
        ...

    async def scatter_read(self, key: dict) -> dict:
        """Read the same document without the shard key (indexed `metadata.played_at` + `source_id`):
        mongos sends it to every shard and merges. Returns {'id', 'ms'}."""
        ...

    async def explain(self, key: dict) -> dict:
        """{'point': plan, 'scatter': plan}; a plan has 'stage', 'shards', 'shard_names', 'keys_examined',
        'docs_examined', 'returned', 'time_ms'."""
        ...

    async def shard_count(self) -> int:
        ...
