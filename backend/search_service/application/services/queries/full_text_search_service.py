from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
import logging

from search_service.application.dtos.full_text_query import FullTextQuery
from search_service.application.ports.document_index import DocumentIndex, SearchBackendUnavailable
from search_service.application.ports.search_state import SearchState

log = logging.getLogger(__name__)


@dataclass(kw_only=True)
class FullTextSearchService:
    """Full-text query use case: Found / Empty states, timings; backend failures propagate as
    SearchBackendUnavailable for the degraded state."""

    index: DocumentIndex
    state: SearchState | None = None

    async def search(self, query: FullTextQuery, *, cache: bool = True) -> dict:
        started = time.perf_counter()
        canonical = query.normalized()
        key = await self.state.key(canonical) if cache and self.state else None
        result = await self.state.read(key) if key and self.state else None
        hit = result is not None
        if result is None:
            try:
                result = await self.index.search(canonical)
            except SearchBackendUnavailable:
                # Elasticsearch is down: answer with the last stored result of this query (older index generation)
                # marked stale and degraded, instead of an error. Without one the outage still surfaces as 503.
                stale = await self.state.last_known(canonical) if hasattr(self.state, 'last_known') else None
                if stale is None:
                    await self._record(query, started, 'degraded', None, False)
                    raise
                elapsed = await self._record(query, started, 'degraded', stale.get('total'), True)
                return {**stale, 'status': 'found' if stale.get('hits') else 'empty', 'degraded': True, 'stale': True,
                        'cache_hit': True, 'query': self._echo(query), 'page': query.page,
                        'page_size': query.page_size, 'elapsed_ms': elapsed}
            except Exception:
                await self._record(query, started, 'error', None, False)
                raise
            if key and self.state and not (result.get('reduced') or result.get('timed_out') or result.get('failed_shards')):
                await self.state.write(key, result)
        hits = result.get('hits', [])
        status = 'found' if hits else 'empty'
        degraded = bool(result.get('timed_out') or result.get('failed_shards'))
        elapsed = await self._record(query, started, 'degraded' if degraded else status, result.get('total'), hit)
        return {
            **result,
            'status': status, 'degraded': degraded, 'cache_hit': hit,
            'stale': False, 'query': self._echo(query),
            'page': query.page, 'page_size': query.page_size,
            'elapsed_ms': elapsed,
        }

    @staticmethod
    def _echo(query: FullTextQuery) -> dict:
        return {'q': query.text, 'mode': query.mode, 'corpus_scope': query.corpus_scope,
                'document_type': query.document_type, 'map_name': query.map_name,
                'include_synthetic': query.include_synthetic, 'date_from': query.date_from, 'date_to': query.date_to}

    async def _record(self, query, started, status, total, hit) -> float:
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        log.info('Search q=%r mode=%s status=%s results=%s cache_hit=%s elapsed_ms=%s',
                 query.text[:80], query.mode, status, total, hit, elapsed)
        if self.state:
            await self.state.record({'q': query.text, 'mode': query.mode, 'status': status, 'total': total,
                                     'cache_hit': hit, 'elapsed_ms': elapsed,
                                     'at': datetime.now(timezone.utc).isoformat()})
        return elapsed

    async def status(self) -> dict:
        return await self.index.status()
