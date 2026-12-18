"""Shadow read workload: request mix, repeat budget, pacing and per-second metrics. Pure stdlib, no I/O.

A request is a *repeat* when its key (kind + parameters) is still in the sliding window of the last
`key_window` keys issued. `ReadRequestGenerator` plans repeats with probability `target_repeat_ratio`, but issues
one only if the repeat share of the last `ratio_window` requests (including the new one) stays within
`max_repeat_ratio`. Every other request takes the next key of a per-kind round robin that is not in the key window,
so the measured repeat share can never exceed the limit.
"""
from __future__ import annotations

import math
import random
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Iterable

MAX_READ_RATE = 2000
MAX_REPEAT_RATIO = 0.2
KINDS = ('document', 'list', 'player', 'team')
DEFAULT_WEIGHTS = {'document': 0.5, 'list': 0.3, 'player': 0.1, 'team': 0.1}
LIST_PAGE_SIZE = 20


def validate_read_rate(rate: object) -> int:
    if isinstance(rate, bool) or not isinstance(rate, int) or not 0 <= rate <= MAX_READ_RATE:
        raise ValueError(f'Read rate must be an integer from 0 to {MAX_READ_RATE} reads/s')
    return rate


@dataclass(frozen=True)
class ReadRequest:
    """`key` holds the parameters of one read; `kind` selects the query shape."""

    kind: str
    key: tuple
    repeat: bool = False

    @property
    def identity(self) -> str:
        return self.kind + ':' + '|'.join('' if part is None else str(part) for part in self.key)


@dataclass(frozen=True, kw_only=True)
class ReadKeySpace:
    """Keys sampled from the corpus. List keys are derived: (filter, value, page)."""

    document_ids: tuple[str, ...] = ()
    teams: tuple[str, ...] = ()
    tournaments: tuple[str, ...] = ()
    players: tuple[tuple[str, str], ...] = ()  # (team, player_id): player statistics are read through a team index
    list_pages: int = 50

    def pools(self) -> dict[str, tuple[tuple, ...]]:
        if not self.document_ids:  # an empty corpus: list pages would only read nothing
            return {kind: () for kind in KINDS}
        lists =[('type', kind, page) for kind in (None, 'series', 'map') for page in range(1, self.list_pages + 1)]
        lists += [('team', team, page) for team in self.teams for page in (1, 2)]
        lists += [('tournament', name, 1) for name in self.tournaments]
        return {'document': tuple((value,) for value in self.document_ids), 'list': tuple(lists),
                'player': tuple(self.players), 'team': tuple((team,) for team in self.teams)}

    @property
    def size(self) -> int:
        return sum(len(pool) for pool in self.pools().values())


class ReadRequestGenerator:
    def __init__(self, keys: ReadKeySpace, *, weights: dict[str, float] | None = None,
                 max_repeat_ratio: float = MAX_REPEAT_RATIO, target_repeat_ratio: float = 0.15,
                 key_window: int = 1000, ratio_window: int = 1000, rng: random.Random | None = None):
        if not 0 <= target_repeat_ratio <= max_repeat_ratio < 1:
            raise ValueError('Need 0 <= target_repeat_ratio <= max_repeat_ratio < 1')
        pools = {kind: list(pool) for kind, pool in keys.pools().items() if pool}
        total = sum(len(pool) for pool in pools.values())
        if not total:
            raise ValueError('The key space is empty: the corpus has no documents to read')
        self.rng = rng or random.Random()
        for pool in pools.values():
            self.rng.shuffle(pool)
        self.pools = pools
        self.cursors = dict.fromkeys(pools, 0)
        weights = weights or DEFAULT_WEIGHTS
        self.kinds = [kind for kind in KINDS if kind in pools and weights.get(kind, 0) > 0]
        self.weights = [weights[kind] for kind in self.kinds]
        if not self.kinds:
            raise ValueError('No request kind has both keys and a positive weight')
        self.max_repeat_ratio, self.target_repeat_ratio = max_repeat_ratio, target_repeat_ratio
        # A key window smaller than the key space leaves at least one fresh key for every request.
        self.key_window = max(1, min(key_window, total - 1))
        self.ratio_window = ratio_window
        self.recent: deque[ReadRequest] = deque()
        self.in_window: Counter[str] = Counter()
        self.outcomes: deque[bool] = deque()
        self.window_repeats = 0
        self.issued = 0
        self.repeats = 0

    @property
    def repeat_ratio(self) -> float:
        """Repeat share of the last `ratio_window` requests: always within `max_repeat_ratio`."""
        return self.window_repeats / len(self.outcomes) if self.outcomes else 0.0

    @property
    def total_repeat_ratio(self) -> float:
        return self.repeats / self.issued if self.issued else 0.0

    def _repeat_allowed(self) -> bool:
        if not self.recent:
            return False
        size = min(len(self.outcomes) + 1, self.ratio_window)
        dropped = 1 if len(self.outcomes) == self.ratio_window and self.outcomes[0] else 0
        return self.window_repeats - dropped + 1 <= math.floor(self.max_repeat_ratio * size + 1e-9)

    def _fresh(self, preferred: str) -> ReadRequest:
        for kind in [preferred, *(other for other in self.kinds if other != preferred)]:
            pool = self.pools[kind]
            for _ in range(len(pool)):
                key = pool[self.cursors[kind]]
                self.cursors[kind] = (self.cursors[kind] + 1) % len(pool)
                request = ReadRequest(kind, key)
                if not self.in_window[request.identity]:
                    return request
        # Unreachable while key_window < key space size; kept as a hard guard.
        raise RuntimeError('No fresh read key available')

    def next(self) -> ReadRequest:
        kind = self.rng.choices(self.kinds, self.weights)[0]
        if self.rng.random() < self.target_repeat_ratio and self._repeat_allowed():
            previous = self.recent[self.rng.randrange(len(self.recent))]
            request = ReadRequest(previous.kind, previous.key, repeat=True)
        else:
            request = self._fresh(kind)
        self._remember(request)
        return request

    def _remember(self, request: ReadRequest) -> None:
        self.issued += 1
        self.repeats += request.repeat
        self.outcomes.append(request.repeat)
        self.window_repeats += request.repeat
        if len(self.outcomes) > self.ratio_window:
            self.window_repeats -= self.outcomes.popleft()
        self.recent.append(request)
        self.in_window[request.identity] += 1
        if len(self.recent) > self.key_window:
            old = self.recent.popleft()
            self.in_window[old.identity] -= 1
            if not self.in_window[old.identity]:
                del self.in_window[old.identity]


@dataclass
class TokenBucket:
    """Pacing with a burst of at most one second of tokens. Time is passed in (monotonic seconds)."""

    rate: float = 0.0
    tokens: float = 0.0
    updated: float | None = None

    def set_rate(self, rate: float, now: float) -> None:
        self._refill(now)
        self.rate = rate
        self.tokens = min(self.tokens, self.capacity)

    @property
    def capacity(self) -> float:
        return max(1.0, self.rate)

    def _refill(self, now: float) -> None:
        if self.updated is not None and self.rate > 0:
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def take(self, now: float) -> float:
        """Take one token; returns 0 on success, otherwise the seconds to wait (inf when paused)."""
        self._refill(now)
        if self.rate <= 0:
            return math.inf
        if self.tokens >= 1 - 1e-9:  # tolerance: refilling by exactly the computed wait may land a hair below 1
            self.tokens = max(0.0, self.tokens - 1)
            return 0.0
        return (1 - self.tokens) / self.rate


def percentile(values: Iterable[float], q: float) -> float | None:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


@dataclass
class ReadMeter:
    """Accumulates one reporting interval; `flush` returns its metrics and starts the next one."""

    reads: int = 0
    errors: int = 0
    retries: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    by_kind: Counter = field(default_factory=Counter)

    def record(self, request: ReadRequest, elapsed_ms: float, ok: bool, *, retried: bool = False) -> None:
        self.reads += 1
        self.retries += int(retried)
        self.by_kind[request.kind] += 1
        if ok:
            self.latencies_ms.append(elapsed_ms)
        else:
            self.errors += 1

    def flush(self, seconds: float, repeat_ratio: float) -> dict:
        seconds = max(seconds, 1e-6)
        p50, p95 = percentile(self.latencies_ms, 50), percentile(self.latencies_ms, 95)
        sample = {'reads': self.reads, 'reads_per_sec': round(self.reads / seconds, 1),
                  'repeat_ratio': round(repeat_ratio, 4), 'errors': self.errors, 'retries': self.retries,
                  'p50_ms': None if p50 is None else round(p50, 2), 'p95_ms': None if p95 is None else round(p95, 2),
                  'by_kind': dict(self.by_kind)}
        self.reads, self.errors, self.retries = 0, 0, 0
        self.latencies_ms, self.by_kind = [], Counter()
        return sample
