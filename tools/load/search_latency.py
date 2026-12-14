"""Measure the browser-facing Elasticsearch route (`/api/v1/search`) at a fixed rate or as a ramp.

Queries come from a realistic phrase set (teams, players, tournaments and maps of the corpus, alone and in
pairs: >100 base phrases, ~2 000 distinct combinations). The stream keeps repeats (a phrase already sent in
this run) at or below 20 %, so the Redis cache cannot answer most requests.

Fixed rate:  python tools/load/search_latency.py --rps 12 --seconds 45 --out artifacts/load/search.json
Ramp:        python tools/load/search_latency.py --ramp --rps 10 --step 10 --step-seconds 20 --max-rps 300 \
                 --threshold-ms 100 --out artifacts/load/search-ramp.json
The ramp raises the rate step by step and stops at the first step whose p95 exceeds the threshold; the result
names the last rate that stayed under it.
"""
import argparse
import asyncio
import itertools
import json
from pathlib import Path
import random
import sys
import time
from collections import Counter

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.load.metrics import percentile


TEAMS = ('BetBoom Team', 'B8 Esports', 'Monte', 'Aurora Gaming', 'Team 3DMAX', 'Fnatic', 'PARIVISION',
         'FURIA Esports', 'FaZe Clan', 'Heroic', 'GamerLegion', 'The Mongolz', 'BIG', 'G2 Esports', 'MOUZ',
         'Team Spirit', 'Astralis', 'ENCE', 'paiN Gaming', 'Team Falcons', 'Team Liquid', 'Team Vitality',
         'Natus Vincere', 'Virtus.pro', 'Ninjas in Pyjamas', 'Eternal Fire', 'MIBR', 'Passion UA', 'SAW', 'OG')
PLAYERS = ('karrigan', 'yuurih', 'KSCERATO', 'FalleN', 'ropz', 'frozen', 'NiKo', 'broky', 'Jame', 'huNter-',
           'm0NESY', 'XANTARES', 'torzsi', 'xertioN', 'bLitz', 'mzinho', 'Techno', 'SunPayus', 'Staehr', 'ZywOo',
           'flameZ', 'apEX', 'w0nderful', 'Aleksib', 'iM', 'B1T', 'electronic', 'Magisk', 'dupreeh', 'jL')
TOURNAMENTS = ('PGL Major Copenhagen 2024', 'BLAST.tv Austin Major 2025', 'IEM Cologne Major 2026',
               'StarLadder Budapest Major 2025', 'ESL Pro League Season 20', 'ESL Pro League Season 21',
               'Perfect World Shanghai Major 2024', 'IEM Rio 2024', 'ESL Challenger League Season 47',
               'YaLLa Compass Spring 2024', 'Elisa Invitational Spring 2024', 'IESF World Esports Championship 2024')
MAPS = ('Ancient', 'Anubis', 'Dust2', 'Inferno', 'Mirage', 'Nuke', 'Overpass', 'Train', 'Vertigo')
# >= 100 base phrases: every single entity, plus a few typical two-word questions.
PHRASES = (*TEAMS, *PLAYERS, *TOURNAMENTS, *MAPS,
           *(f'{team} {map_name}' for team, map_name in zip(TEAMS, itertools.cycle(MAPS))),
           'Vitality Mirage', 'NAVI Inferno', 'FaZe Nuke', 'Spirit Ancient', 'G2 Dust2', 'major final',
           'grand final', 'overtime', 'nonexistentxj93')
REPEAT_LIMIT = 0.20


def combinations() -> list[str]:
    """Distinct realistic phrases: base phrases, team pairs, team/player/tournament + map, tournament + team."""
    pairs = (*(f'{a} {b}' for a, b in itertools.combinations(TEAMS, 2)),
             *(f'{entity} {map_name}' for entity in (*TEAMS, *PLAYERS) for map_name in MAPS),
             *(f'{tournament} {map_name}' for tournament in TOURNAMENTS for map_name in MAPS),
             *(f'{team} {tournament}' for team in TEAMS[:15] for tournament in TOURNAMENTS[:6]))
    return list(dict.fromkeys((*PHRASES, *pairs)))


class QueryStream:
    """Fresh phrases first; a repeat (any phrase sent earlier) only while the repeat share stays <= limit."""

    def __init__(self, seed: int = 28, repeat_limit: float = REPEAT_LIMIT, repeat_probability: float = 0.15):
        self.seed = seed
        self.random = random.Random(seed)
        self.fresh = combinations()
        self.random.shuffle(self.fresh)
        self.sent: list[str] = []
        self.repeats = 0
        self.limit, self.probability = repeat_limit, repeat_probability

    def __next__(self) -> str:
        can_repeat = self.sent and (self.repeats + 1) / (len(self.sent) + 1) <= self.limit
        if can_repeat and (not self.fresh or self.random.random() < self.probability):
            self.repeats += 1
            phrase = self.random.choice(self.sent)
        elif self.fresh:
            phrase = self.fresh.pop()
        else:  # pool exhausted: the run is longer than the phrase set allows without breaking the limit
            self.repeats += 1
            phrase = self.random.choice(self.sent)
        self.sent.append(phrase)
        return phrase

    def __iter__(self):
        return self

    @property
    def repeat_share(self) -> float:
        return round(self.repeats / len(self.sent), 4) if self.sent else 0.0


async def run_rate(client: httpx.AsyncClient, stream: QueryStream, rate: int, seconds: float, cache: bool,
                   concurrency: int = 64) -> list[dict]:
    """Open-loop: latency is counted from the scheduled send time, so queueing in the client is not hidden."""
    semaphore = asyncio.Semaphore(concurrency)
    samples: list[dict] = []

    async def request(query: str, scheduled: float):
        async with semaphore:
            response_data, status = {}, 0
            try:
                response = await client.get('/api/v1/search', params={'q': query, 'cache': str(cache).lower()})
                status = response.status_code
                response_data = response.json()
            except (httpx.HTTPError, ValueError):
                pass
        samples.append({'q': query, 'status': status, 'ms': round((time.perf_counter() - scheduled) * 1000, 2),
                        'cache_hit': response_data.get('cache_hit', False),
                        'degraded': response_data.get('degraded', False),
                        'engine_ms': response_data.get('took_ms')})

    start = time.perf_counter()
    tasks = []
    for index in range(int(rate * seconds)):
        scheduled = start + index / rate
        await asyncio.sleep(max(0, scheduled - time.perf_counter()))
        tasks.append(asyncio.create_task(request(next(stream), scheduled)))
    await asyncio.gather(*tasks)
    return samples


def summarize(samples: list[dict], rate: int, elapsed: float) -> dict:
    valid = [row['ms'] for row in samples if row['status'] == 200 and not row['degraded']]
    return {'requested_rps': rate, 'seconds': round(elapsed, 2), 'requests': len(samples),
            'actual_rps': round(len(samples) / elapsed, 2) if elapsed else 0, 'errors': len(samples) - len(valid),
            'statuses': dict(Counter(row['status'] for row in samples)),
            'cache_hits': sum(bool(row['cache_hit']) for row in samples),
            'p50_ms': percentile(valid, .50), 'p95_ms': percentile(valid, .95), 'p99_ms': percentile(valid, .99),
            'max_ms': max(valid, default=None)}


async def measure(url: str, rate: int, seconds: int, cache: bool, seed: int = 28) -> dict:
    stream = QueryStream(seed)
    async with httpx.AsyncClient(timeout=8, base_url=url.rstrip('/')) as client:
        started = time.perf_counter()
        samples = await run_rate(client, stream, rate, seconds, cache)
        elapsed = time.perf_counter() - started
    return {'mode': 'fixed', 'cache_enabled': cache, 'seed': seed, **summarize(samples, rate, elapsed),
            'distinct_queries': len(set(row['q'] for row in samples)), 'repeat_share': stream.repeat_share,
            'samples': samples}


async def ramp(url: str, start_rps: int, step: int, step_seconds: int, max_rps: int, threshold_ms: float,
               cache: bool, seed: int = 28) -> dict:
    stream = QueryStream(seed)
    steps = []
    async with httpx.AsyncClient(timeout=8, base_url=url.rstrip('/'),
                                 limits=httpx.Limits(max_connections=128, max_keepalive_connections=64)) as client:
        rate = start_rps
        while rate <= max_rps:
            started = time.perf_counter()
            samples = await run_rate(client, stream, rate, step_seconds, cache, concurrency=128)
            row = summarize(samples, rate, time.perf_counter() - started)
            row['exceeded'] = row['p95_ms'] is None or row['p95_ms'] > threshold_ms or row['errors'] > 0
            steps.append(row)
            print(json.dumps(row, ensure_ascii=False), file=sys.stderr)
            if row['exceeded']:
                break
            rate += step
    passed = [row['requested_rps'] for row in steps if not row['exceeded']]
    return {'mode': 'ramp', 'cache_enabled': cache, 'seed': stream.seed, 'threshold_p95_ms': threshold_ms, 'step_rps': step,
            'step_seconds': step_seconds, 'max_rps_under_threshold': max(passed, default=None),
            'first_exceeding_rps': next((row['requested_rps'] for row in steps if row['exceeded']), None),
            'repeat_share': stream.repeat_share, 'requests': len(stream.sent),
            'distinct_queries': len(set(stream.sent)), 'steps': steps}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--url', default='http://127.0.0.1:8082')
    parser.add_argument('--rps', type=int, default=12, choices=range(1, 1001), metavar='1–1000',
                        help='fixed rate, or the first step of --ramp')
    parser.add_argument('--seconds', type=int, default=45, choices=range(1, 601), metavar='1–600')
    parser.add_argument('--engine-only', action='store_true', help='cache=false: every request reaches Elasticsearch')
    parser.add_argument('--ramp', action='store_true', help='raise the rate until p95 exceeds --threshold-ms')
    parser.add_argument('--step', type=int, default=10, choices=range(1, 501), metavar='1–500')
    parser.add_argument('--step-seconds', type=int, default=20, choices=range(5, 301), metavar='5–300')
    parser.add_argument('--max-rps', type=int, default=400, choices=range(1, 2001), metavar='1–2000')
    parser.add_argument('--threshold-ms', type=float, default=100.0)
    parser.add_argument('--seed', type=int, default=28,
                        help='phrase order; use a new seed so a warm Redis cache from an earlier run does not answer')
    parser.add_argument('--out', required=True, type=Path)
    options = parser.parse_args()
    cache = not options.engine_only
    if options.ramp:
        result = asyncio.run(ramp(options.url, options.rps, options.step, options.step_seconds, options.max_rps,
                                  options.threshold_ms, cache, options.seed))
        summary = {key: value for key, value in result.items() if key != 'steps'}
    else:
        result = asyncio.run(measure(options.url, options.rps, options.seconds, cache, options.seed))
        summary = {key: value for key, value in result.items() if key != 'samples'}
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
