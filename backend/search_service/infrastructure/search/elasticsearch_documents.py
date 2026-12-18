"""Elasticsearch adapter for the document index (REST over httpx; no security on the local stand).

Index `cs-documents-v2` behind alias `cs-documents`. v2 adds the `light_english` stemmer to `cs_text`
(title, text) and keeps team, player, tournament and map names in the unstemmed `cs_name` analyzer.
`manage recreate` drops every index behind the alias (v1 included) and `content_service.reindex` refills it.
Hits are returned in relevance order (`_score desc`); the raw score is not part of the API.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

import httpx
from contracts.resilience import Breaker

from search_service.application.dtos.full_text_query import FullTextQuery
from search_service.application.ports.document_index import SearchBackendUnavailable
from contracts.db_tracing import elasticsearch_trace

log = logging.getLogger('search_service.elasticsearch')

ALIAS = 'cs-documents'
INDEX = 'cs-documents-v2'
# Private Use Area markers: the UI splits on them, no HTML is trusted. Not control chars: Lucene trims
# fragments with String.trim(), which strips every char <= U+0020 (a leading match lost its marker).
HIGHLIGHT_PRE, HIGHLIGHT_POST = '\ue000', '\ue001'
SEARCH_FIELDS = ('title^3', 'team1^4', 'team2^4', 'tournament^2', 'map_name.text^3', 'player_names^2', 'text')
# Typo tolerance only on short name fields, max 1 edit below 9 characters: with AUTO (2 edits from 6 chars)
# highlighting the expanded terms took ~1 s on 100k docs, AUTO:5,9 keeps the same hits at ~0.2 s.
FUZZY_FIELDS = tuple(f for f in SEARCH_FIELDS if not f.startswith('text'))
SNIPPET_CHARACTERS = 240

_KEYWORD = {'keyword': {'type': 'keyword', 'ignore_above': 256}}
_TEXT_WITH_KEYWORD = {'type': 'text', 'analyzer': 'cs_text', 'fields': _KEYWORD}
# Names (teams, players, tournaments, maps) are matched as written: no stemming of `Apeks`, `Astralis`.
_NAME_WITH_KEYWORD = {'type': 'text', 'analyzer': 'cs_name', 'fields': _KEYWORD}
INDEX_DEFINITION = {
    'settings': {
        'number_of_shards': 1, 'number_of_replicas': 0, 'refresh_interval': '1s',
        'analysis': {
            'filter': {'cs_light_english': {'type': 'stemmer', 'language': 'light_english'}},
            'analyzer': {
                'cs_text': {'type': 'custom', 'tokenizer': 'standard',
                            'filter': ['lowercase', 'asciifolding', 'cs_light_english']},
                'cs_name': {'type': 'custom', 'tokenizer': 'standard', 'filter': ['lowercase', 'asciifolding']},
            },
        },
    },
    'mappings': {
        'dynamic': 'strict',
        'properties': {
            'id': {'type': 'keyword'}, 'version': {'type': 'long'},
            'title': _TEXT_WITH_KEYWORD, 'text': {'type': 'text', 'analyzer': 'cs_text'},
            'language': {'type': 'keyword'}, 'corpus_scope': {'type': 'keyword'},
            'is_synthetic': {'type': 'boolean'}, 'source_id': {'type': 'keyword'},
            'document_type': {'type': 'keyword'},
            'map_name': {'type': 'keyword', 'fields': {'text': {'type': 'text', 'analyzer': 'cs_name'}}},
            'team1': _NAME_WITH_KEYWORD, 'team2': _NAME_WITH_KEYWORD, 'tournament': _NAME_WITH_KEYWORD,
            'winner_team': _NAME_WITH_KEYWORD, 'player_names': {'type': 'text', 'analyzer': 'cs_name'},
            'played_at': {'type': 'date', 'ignore_malformed': True}, 'best_of': {'type': 'integer'},
            'template_version': {'type': 'keyword'},
            # Kept verbatim in _source for display (players list included); not indexed -> no mapping explosion.
            'metadata': {'type': 'object', 'enabled': False},
        },
    },
}


def text_query(query: FullTextQuery) -> dict:
    text = query.text
    if not text:
        return {'match_all': {}}
    if query.mode == 'phrase':
        return {'multi_match': {'query': text, 'type': 'phrase', 'fields': list(SEARCH_FIELDS)}}
    if query.mode == 'any':
        return {'multi_match': {'query': text, 'type': 'best_fields', 'operator': 'or', 'fields': list(SEARCH_FIELDS)}}
    if query.mode == 'fuzzy':
        return {'multi_match': {'query': text, 'type': 'best_fields', 'operator': 'and', 'fuzziness': 'AUTO:5,9',
                                'prefix_length': 1, 'max_expansions': 20, 'fields': list(FUZZY_FIELDS)}}
    # all: every word must match, but words may come from different fields (team + map + player).
    return {'multi_match': {'query': text, 'type': 'cross_fields', 'operator': 'and', 'fields': list(SEARCH_FIELDS)}}


def scope_filters(query: FullTextQuery) -> list[dict]:
    filters = []
    if query.corpus_scope != 'all':
        filters.append({'term': {'corpus_scope': query.corpus_scope}})
    if not query.include_synthetic:
        filters.append({'term': {'is_synthetic': False}})
    if query.document_type:
        filters.append({'term': {'document_type': query.document_type}})
    if query.date_from or query.date_to:
        # `||/d` rounds to the whole day: gte from 00:00 of date_from, lte up to the end of date_to.
        bounds = {**({'gte': query.date_from + '||/d'} if query.date_from else {}),
                  **({'lte': query.date_to + '||/d'} if query.date_to else {})}
        filters.append({'range': {'played_at': bounds}})
    return filters


# Totals are exact (`track_total_hits: true`): a filter change must show its real effect on the count and the
# page number (636 → 196 documents), not «more than 1 000». Counting every hit costs a few ms on 100 000 documents.
# Highlights are one 160-character fragment of the fields the UI shows, and the facets are computed for the first
# page only (later pages keep the facet lists the browser already has).
TRACK_TOTAL_HITS = True
HIGHLIGHT_FIELDS = ('title', 'tournament', 'player_names', 'text')
FRAGMENT_SIZE = 160
# metadata.players stays in _source only as (player_id, name, team): links from a hit to the player profile.
# The long `text` and the duplicated `player_names` are not transferred: the snippet comes from the highlighter
# (`no_match_size` returns the opening characters of `text` when nothing in it matched).
SOURCE_EXCLUDES = ['text', 'player_names',
                   *(f'metadata.players.{name}' for name in ('kills', 'deaths', 'assists', 'adr', 'kast', 'kddiff', 'slot'))]


def facet_aggregations(map_filter: dict | None) -> dict:
    within_map = {'filter': map_filter or {'match_all': {}}}
    return {
        'map_name': {'terms': {'field': 'map_name', 'size': 30}},
        'corpus_scope': {**within_map, 'aggs': {'values': {'terms': {'field': 'corpus_scope'}}}},
        'document_type': {**within_map, 'aggs': {'values': {'terms': {'field': 'document_type'}}}},
        'is_synthetic': {**within_map, 'aggs': {'values': {'terms': {'field': 'is_synthetic'}}}},
    }


def build_search_body(query: FullTextQuery) -> dict:
    """Query DSL: scoring query + non-scoring filters; the map filter is a post_filter so the map facet
    still lists every map for the current text query (other facets apply it explicitly)."""
    map_filter = {'term': {'map_name': query.map_name}} if query.map_name else None
    body = {
        'query': {'bool': {'must': [text_query(query)], 'filter': scope_filters(query)}},
        'from': query.offset, 'size': query.page_size, 'track_total_hits': TRACK_TOTAL_HITS, 'timeout': '3s',
        'sort': [{'_score': 'desc'}, {'played_at': {'order': 'desc', 'missing': '_last'}}, {'id': 'asc'}],
        '_source': {'excludes': SOURCE_EXCLUDES},
        'highlight': {
            'pre_tags': [HIGHLIGHT_PRE], 'post_tags': [HIGHLIGHT_POST], 'encoder': 'default',
            'number_of_fragments': 1, 'fragment_size': FRAGMENT_SIZE,
            'fields': {name: ({'no_match_size': SNIPPET_CHARACTERS} if name == 'text' else {}) for name in HIGHLIGHT_FIELDS},
        },
    }
    if query.page == 1:
        body['aggs'] = facet_aggregations(map_filter)
    if map_filter:
        body['post_filter'] = map_filter
    return body


def uses_request_cache(query: FullTextQuery) -> bool:
    """Shard request cache for filtered queries: the filter bitsets and the page are reused until the next
    refresh (1 s), which is when indexed edits become visible anyway."""
    return bool(scope_filters(query) or query.map_name)


def _buckets(aggregation: dict | None) -> list[dict]:
    if not aggregation:
        return []
    buckets = aggregation.get('values', aggregation).get('buckets', [])
    return [{'value': b.get('key_as_string', b['key']), 'count': b['doc_count']} for b in buckets]


def parse_search_response(response: dict) -> dict:
    hits = []
    for hit in response.get('hits', {}).get('hits', []):
        source = hit.get('_source', {})
        highlights = {name.removesuffix('.text'): fragments for name, fragments in (hit.get('highlight') or {}).items()}
        text = source.get('text')
        opening = highlights.get('text') or []
        if opening and HIGHLIGHT_PRE not in opening[0]:  # `no_match_size` fragment: the start of the text, no match
            del highlights['text']
            text = text or opening[0] + ('…' if len(opening[0]) >= SNIPPET_CHARACTERS - 20 else '')
        text = text or ''
        metadata = dict(source.get('metadata') or {})
        players = metadata.pop('players', None) or []
        hits.append({
            'id': hit['_id'], 'title': source.get('title'),
            'snippet': text[:SNIPPET_CHARACTERS] + ('…' if len(text) > SNIPPET_CHARACTERS and not text.endswith('…') else ''),
            'highlights': highlights, 'corpus_scope': source.get('corpus_scope'),
            'is_synthetic': source.get('is_synthetic'), 'document_type': source.get('document_type'),
            'map_name': source.get('map_name'), 'team1': source.get('team1'), 'team2': source.get('team2'),
            'tournament': source.get('tournament'), 'played_at': source.get('played_at'),
            'source_id': source.get('source_id'), 'version': source.get('version'),
            'metadata': metadata,
            'players': [{'player_id': str(p['player_id']), 'name': p.get('name'), 'team': p.get('team')}
                        for p in players if isinstance(p, dict) and p.get('player_id')],
        })
    total = response.get('hits', {}).get('total', {'value': 0, 'relation': 'eq'})
    aggregations = response.get('aggregations', {})
    return {
        'total': total.get('value', 0), 'total_relation': total.get('relation', 'eq'),
        'hits': hits,
        'took_ms': response.get('took'), 'timed_out': bool(response.get('timed_out')),
        'failed_shards': response.get('_shards', {}).get('failed', 0),
        'facets': {name: _buckets(aggregations.get(name)) for name in ('map_name', 'corpus_scope', 'document_type', 'is_synthetic')},
    }


def bulk_payload(documents: list[dict], index: str = ALIAS) -> str:
    lines = []
    for document in documents:
        lines.append(json.dumps({'index': {'_index': index, '_id': document['id'], 'version': document['version'],
                                           'version_type': 'external_gte'}}))
        lines.append(json.dumps(document, ensure_ascii=False))
    return '\n'.join(lines) + '\n'


def summarize_bulk(response: dict) -> dict:
    """409 version conflicts are stale events (a newer version is indexed): skipped, not failures."""
    indexed = stale = 0
    failures = []
    for item in response.get('items', []):
        result = item.get('index', {})
        status = result.get('status', 500)
        if status < 300:
            indexed += 1
        elif status == 409:
            stale += 1
        else:
            failures.append({'id': result.get('_id'), 'status': status, 'error': (result.get('error') or {}).get('type')})
    if failures:
        transient = any(f['status'] in (429, 503) or f['status'] >= 500 for f in failures)
        message = f'Bulk indexing failed for {len(failures)} documents: {failures[:3]}'
        raise SearchBackendUnavailable(message) if transient else ValueError(message)
    return {'indexed': indexed, 'stale': stale}


def _json_or_none(response: httpx.Response) -> dict | None:
    """The body for the DEBUG trace (`took`, `_shards`); HEAD and non-JSON answers have none."""
    if response.request.method == 'HEAD' or 'json' not in response.headers.get('content-type', ''):
        return None
    try:
        return response.json()
    except ValueError:
        return None


# Ім'я зупиненого контейнера Docker DNS резолвить до відмови кілька секунд; таймаут з'єднання в httpx
# охоплює і резолвінг, тож без нього кожен запит до відкриття запобіжника чекав ~4 с.
CONNECT_SECONDS = 1.0


def _timeout(seconds: float) -> httpx.Timeout:
    return httpx.Timeout(seconds, connect=min(seconds, CONNECT_SECONDS))


@dataclass(kw_only=True)
class ElasticsearchDocumentIndex:
    url: str
    timeout_seconds: float = 5.0
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    def __post_init__(self):
        self.breaker = Breaker('elasticsearch')
        if self.client is None:
            self.client = httpx.AsyncClient(base_url=self.url.rstrip('/'), timeout=_timeout(self.timeout_seconds))

    async def close(self) -> None:
        await self.client.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        return await self.breaker.call(lambda: self._send(method, path, **kwargs), SearchBackendUnavailable)

    async def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        started = time.perf_counter()
        if isinstance(kwargs.get('timeout'), (int, float)):
            kwargs['timeout'] = _timeout(kwargs['timeout'])
        try:
            response = await self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:  # connect/read timeouts, refused connections, protocol errors
            raise SearchBackendUnavailable(f'Elasticsearch unreachable: {type(exc).__name__}') from exc
        if log.isEnabledFor(logging.DEBUG):
            log.debug(elasticsearch_trace(method, path, response.status_code, _json_or_none(response),
                                          (time.perf_counter() - started) * 1000))
        if response.status_code in (429, 502, 503, 504) or response.status_code >= 500:
            raise SearchBackendUnavailable(f'Elasticsearch returned HTTP {response.status_code}')
        if response.status_code == 404 and 'index_not_found' in response.text:
            raise SearchBackendUnavailable('Search index does not exist yet; run the backfill')
        return response

    async def ensure_index(self) -> dict:
        exists = await self._request('HEAD', f'/_alias/{ALIAS}')
        if exists.status_code == 200:
            return {'created': False, 'alias': ALIAS}
        created = await self._request('PUT', f'/{INDEX}', json={**INDEX_DEFINITION, 'aliases': {ALIAS: {}}})
        if created.status_code >= 300 and 'resource_already_exists' not in created.text:
            raise RuntimeError(f'Cannot create index: {created.status_code} {created.text[:300]}')
        return {'created': created.status_code < 300, 'alias': ALIAS, 'index': INDEX}

    async def recreate_index(self) -> dict:
        # Drop the current index and any older version still holding the alias (v1 -> v2 mapping change).
        aliased = await self._request('GET', f'/_alias/{ALIAS}')
        names = set(aliased.json()) if aliased.status_code == 200 else set()
        for name in sorted(names | {INDEX}):
            await self._request('DELETE', f'/{name}', params={'ignore_unavailable': 'true'})
        return await self.ensure_index()

    async def upsert(self, documents: list[dict], *, visible: bool = False) -> dict:
        if not documents:
            return {'indexed': 0, 'stale': 0}
        response = await self._request('POST', '/_bulk', params={'refresh': 'true'} if visible else None,
                                       content=bulk_payload(documents).encode('utf-8'),
                                       headers={'Content-Type': 'application/x-ndjson'})
        if response.status_code >= 300:
            raise ValueError(f'Bulk request rejected: {response.status_code} {response.text[:300]}')
        return summarize_bulk(response.json())

    async def search(self, query: FullTextQuery) -> dict:
        params = {'request_cache': 'true'} if uses_request_cache(query) else None
        body = build_search_body(query)
        reduced = False
        try:
            response = await self._request('POST', f'/{ALIAS}/_search', params=params, json=body)
        except SearchBackendUnavailable as exc:
            if 'HTTP 500' not in str(exc) and not isinstance(exc.__cause__, httpx.ReadTimeout):
                raise
            # Retain scoring, pagination and all predicates. Expensive fetch-phase work is optional.
            reduced = True
            body.pop('highlight', None)
            body.pop('aggs', None)
            body['timeout'] = '2s'
            response = await self._request('POST', f'/{ALIAS}/_search', params=params, json=body, timeout=2.5)
        if response.status_code >= 300:
            raise ValueError(f'Search request rejected: {response.status_code} {response.text[:300]}')
        return {**parse_search_response(response.json()), 'index': ALIAS, 'reduced': reduced}

    async def status(self) -> dict:
        health = (await self._request('GET', '/_cluster/health')).json()
        count = (await self._request('GET', f'/{ALIAS}/_count')).json()
        scopes = (await self._request('POST', f'/{ALIAS}/_search', json={
            'size': 0, 'track_total_hits': True,
            'aggs': {'corpus_scope': {'terms': {'field': 'corpus_scope'}},
                     'document_type': {'terms': {'field': 'document_type'}},
                     'is_synthetic': {'terms': {'field': 'is_synthetic'}}}})).json()
        aliases = (await self._request('GET', f'/_alias/{ALIAS}')).json()
        aggregations = scopes.get('aggregations', {})
        return {'status': 'ok' if health.get('status') in ('green', 'yellow') else 'degraded',
                'cluster': {'name': health.get('cluster_name'), 'health': health.get('status'),
                            'nodes': health.get('number_of_nodes')},
                'alias': ALIAS, 'indices': sorted(aliases), 'documents': count.get('count', 0),
                'by_corpus_scope': {b['value']: b['count'] for b in _buckets(aggregations.get('corpus_scope'))},
                'by_document_type': {b['value']: b['count'] for b in _buckets(aggregations.get('document_type'))},
                'by_is_synthetic': {str(b['value']): b['count'] for b in _buckets(aggregations.get('is_synthetic'))}}
