"""Filters, ordering, cached fallback and shutdown details added for the defense review (stand 8084)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from content_service.application.dtos.distributed_query import DistributedAggregationQuery
from content_service.application.dtos.document_query import DocumentQuery
from content_service.infrastructure.database.corpus_repository import SORT_ORDERS, mongo_filter
from content_service.infrastructure.database.distributed_aggregation import build_pipeline, keep_row, sort_rows, sort_spec
from contracts.resilience import close_broker
from search_service.application.dtos.full_text_query import FullTextQuery
from search_service.application.ports.document_index import SearchBackendUnavailable
from search_service.application.services.queries.full_text_search_service import FullTextSearchService
from search_service.infrastructure.search.elasticsearch_documents import build_search_body


def test_team_filter_is_a_case_insensitive_part_of_the_name():
    where = mongo_filter(DocumentQuery(team='vitality'))
    team = where['$and'][0]['$or'][0]['metadata.team1']
    import re
    assert team['$options'] == 'i' and re.search(team['$regex'], 'Team Vitality', re.I)
    assert not re.search(mongo_filter(DocumentQuery(team='a.b'))['$and'][0]['$or'][0]['metadata.team1']['$regex'], 'axb')


def test_document_sort_orders():
    assert DocumentQuery(sort='newest').sort == 'newest'
    assert SORT_ORDERS['newest'] == {'metadata.played_at': -1, '_id': -1}
    with pytest.raises(ValueError):
        DocumentQuery(sort='random')


def test_search_date_range_and_exact_totals():
    body = build_search_body(FullTextQuery(q='vitality', date_from='2024-01-01', date_to='2024-01-31'))
    assert body['track_total_hits'] is True
    assert {'range': {'played_at': {'gte': '2024-01-01||/d', 'lte': '2024-01-31||/d'}}} in body['query']['bool']['filter']
    with pytest.raises(ValueError):
        FullTextQuery(q='x', date_from='2024-02-01', date_to='2024-01-01')
    with pytest.raises(ValueError):
        FullTextQuery(q='x', date_from='01.02.2024')


def test_top_list_minimum_and_order_are_the_same_in_both_engines():
    query = DistributedAggregationQuery(metric='top_players', document_type='map', sort_by='deaths', order='asc', min_maps=50)
    pipeline = build_pipeline(query)
    assert {'$match': {'documents': {'$gte': 50}}} in pipeline
    assert pipeline[-2] == {'$sort': {'deaths': 1, '_id': 1}} and pipeline[-1] == {'$limit': 20}
    rows = [{'player_id': 'b', 'deaths': 5, 'documents': 60}, {'player_id': 'a', 'deaths': 5, 'documents': 70},
            {'player_id': 'c', 'deaths': 1, 'documents': 10}]
    kept = sort_rows('top_players', [r for r in rows if keep_row(query, r)], sort_spec(query))
    assert [r['player_id'] for r in kept] == ['a', 'b']
    with pytest.raises(ValueError):
        DistributedAggregationQuery(metric='map_pool', min_maps=5)
    with pytest.raises(ValueError):
        DistributedAggregationQuery(metric='top_players', document_type='map', sort_by='adr')


def test_engine_outage_serves_the_last_known_result_marked_stale():
    class State:
        async def key(self, query): return 'cs:search:v2:7:abc'
        async def read(self, key): return None
        async def write(self, key, value): pass
        async def record(self, entry): pass
        async def last_known(self, query): return {'total': 3, 'hits': [{'id': 'x'}], 'took_ms': 4}

    index = SimpleNamespace(search=AsyncMock(side_effect=SearchBackendUnavailable('elasticsearch circuit open')))
    result = asyncio.run(FullTextSearchService(index=index, state=State()).search(FullTextQuery(q='vitality')))
    assert result['stale'] and result['degraded'] and result['cache_hit'] and result['total'] == 3

    class Empty(State):
        async def last_known(self, query): return None
    with pytest.raises(SearchBackendUnavailable):
        asyncio.run(FullTextSearchService(index=index, state=Empty()).search(FullTextQuery(q='vitality')))


def test_close_broker_closes_channels_before_the_connection():
    calls = []
    channel = SimpleNamespace(is_closed=False, close=AsyncMock(side_effect=lambda: calls.append('channel')))
    broken = SimpleNamespace(is_closed=False, close=AsyncMock(side_effect=RuntimeError('No active transport')))
    connection = SimpleNamespace(is_closed=False, close=AsyncMock(side_effect=lambda: calls.append('connection')))
    asyncio.run(close_broker(connection, channel, broken, None))
    assert calls == ['channel', 'connection']


def test_purge_charges_each_deletion_to_the_owner_shard_ledger(monkeypatch):
    from content_service.infrastructure.database.corpus_maintenance import CorpusMaintenance
    from contracts.shard_routes import Routes, hashed_id
    monkeypatch.setenv('WRITE_SHARDS', 'shard1-rs shard2-rs')
    databases = {}

    class Client(dict):
        def get_database(self, name):
            return self[name]

        def __getitem__(self, name):
            return databases.setdefault(name, SimpleNamespace(name=name, source_documents=None))

    maintenance = CorpusMaintenance(Client())
    ids = ['a', 'b', 'c', 'd']
    boundary = sorted(hashed_id(i) for i in ids)[2]
    maintenance.chunks = SimpleNamespace(current=AsyncMock(return_value=Routes((boundary,), ('shard1-rs', 'shard2-rs'))))
    groups = asyncio.run(maintenance._owners(ids))
    assert set(groups) == {'content_shard1_rs', 'content_shard2_rs'} and sum(map(len, groups.values())) == 4
    assert all(hashed_id(i) >= boundary for i in groups['content_shard2_rs'])



def test_es_connect_timeout_covers_a_slow_dns_of_a_stopped_container():
    import httpx
    from search_service.infrastructure.search.elasticsearch_documents import CONNECT_SECONDS, ElasticsearchDocumentIndex, _timeout
    index = ElasticsearchDocumentIndex(url='http://elasticsearch:9200')
    assert index.client.timeout.connect == CONNECT_SECONDS
    assert index.client.timeout.read == 5.0
    assert _timeout(2.5) == httpx.Timeout(2.5, connect=1.0)
    assert _timeout(0.5).connect == 0.5
