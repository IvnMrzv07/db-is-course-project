"""Measure the browser-facing Elasticsearch route at a fixed request rate."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time
from collections import Counter

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.load.metrics import percentile


QUERIES = ('Fnatic', 'Vitality Mirage', 'FaZe Clan', 'ropz', 'Nuke', 'IEM Katowice', 'nonexistentxj93')


async def measure(url: str, rate: int, seconds: int, cache: bool) -> dict:
    semaphore = asyncio.Semaphore(30)
    samples = []
    async with httpx.AsyncClient(timeout=8, base_url=url.rstrip('/')) as client:
        async def request(query):
            async with semaphore:
                started = time.perf_counter()
                response_data, status = {}, 0
                try:
                    response = await client.get('/api/v1/search', params={'q': query, 'cache': str(cache).lower()})
                    status = response.status_code
                    response_data = response.json()
                except (httpx.HTTPError, ValueError):
                    pass
                samples.append({'q': query, 'status': status, 'ms': round((time.perf_counter() - started) * 1000, 2),
                                'cache_hit': response_data.get('cache_hit', False), 'degraded': response_data.get('degraded', False)})

        if cache:
            await asyncio.gather(*(request(query) for query in QUERIES))
            samples.clear()
        start = time.perf_counter()
        tasks = []
        for index in range(rate * seconds):
            await asyncio.sleep(max(0, start + index / rate - time.perf_counter()))
            tasks.append(asyncio.create_task(request(QUERIES[index % len(QUERIES)])))
        await asyncio.gather(*tasks)
        elapsed = time.perf_counter() - start

    valid = [row['ms'] for row in samples if row['status'] == 200 and not row['degraded']]
    return {'cache_enabled': cache, 'requested_rps': rate, 'seconds': round(elapsed, 2), 'requests': len(samples),
            'actual_rps': round(len(samples) / elapsed, 2), 'errors': len(samples) - len(valid),
            'statuses': dict(Counter(row['status'] for row in samples)), 'cache_hits': sum(row['cache_hit'] for row in samples),
            'p50_ms': percentile(valid, .50), 'p95_ms': percentile(valid, .95), 'p99_ms': percentile(valid, .99),
            'max_ms': max(valid, default=None), 'samples': samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8082')
    parser.add_argument('--rps', type=int, default=12, choices=range(1, 41), metavar='1–40')
    parser.add_argument('--seconds', type=int, default=45, choices=range(1, 601), metavar='1–600')
    parser.add_argument('--engine-only', action='store_true')
    parser.add_argument('--out', required=True, type=Path)
    options = parser.parse_args()
    result = asyncio.run(measure(options.url, options.rps, options.seconds, not options.engine_only))
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key != 'samples'}, ensure_ascii=False))
    return result['errors'] == result['requests']


if __name__ == '__main__':
    sys.exit(main())
