"""Live comparison: a read routed by the shard key (one shard) against the same read without it (every shard).

Each sample document is read twice: by `_id` (hashed shard key, mongos targets the owning shard) and by an
indexed non-key filter (mongos broadcasts to every shard and merges). The two reads alternate their order
from sample to sample, so neither side always profits from the other's warm cache.
"""
import math
from dataclasses import dataclass

from content_service.application.ports.routing_comparison import RoutingComparisonReader

MIN_SAMPLES, MAX_SAMPLES = 5, 200


def validate_samples(samples: int) -> int:
    if not isinstance(samples, int) or isinstance(samples, bool) or not MIN_SAMPLES <= samples <= MAX_SAMPLES:
        raise ValueError(f'samples must be an integer from {MIN_SAMPLES} to {MAX_SAMPLES}')
    return samples


def percentile(values: list[float], share: float):
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(share * len(ordered)) - 1)], 2)


def latency(values: list[float]) -> dict:
    return {'p50_ms': percentile(values, .50), 'p95_ms': percentile(values, .95),
            'min_ms': round(min(values), 2) if values else None, 'max_ms': round(max(values), 2) if values else None,
            'mean_ms': round(sum(values) / len(values), 2) if values else None}


@dataclass
class RoutingComparisonQueryService:
    reader: RoutingComparisonReader

    async def compare(self, samples: int) -> dict:
        keys = await self.reader.sample_keys(validate_samples(samples))
        shards = await self.reader.shard_count()
        if not keys:
            return {'status': 'empty', 'samples': 0, 'shards': shards, 'point': None, 'scatter': None}
        point, scatter, mismatches = [], [], 0
        for index, key in enumerate(keys):
            if index % 2:
                broadcast = await self.reader.scatter_read(key)
                targeted = await self.reader.point_read(key)
            else:
                targeted = await self.reader.point_read(key)
                broadcast = await self.reader.scatter_read(key)
            point.append(targeted['ms'])
            scatter.append(broadcast['ms'])
            mismatches += targeted['id'] != key['id'] or broadcast['id'] != key['id']
        plans = await self.reader.explain(keys[0])
        point_stats, scatter_stats = latency(point), latency(scatter)
        return {'status': 'ok', 'samples': len(keys), 'shards': shards, 'consistent': mismatches == 0,
                'mismatches': mismatches,
                'point': {'filter': '{_id: <id>}', **point_stats, 'plan': plans['point']},
                'scatter': {'filter': '{metadata.played_at: <date>, source_id: <id>}', **scatter_stats,
                            'plan': plans['scatter']},
                'ratio_p50': round(scatter_stats['p50_ms'] / point_stats['p50_ms'], 2) if point_stats['p50_ms'] else None,
                'ratio_p95': round(scatter_stats['p95_ms'] / point_stats['p95_ms'], 2) if point_stats['p95_ms'] else None}
