import asyncio
import logging
from unittest.mock import AsyncMock

from contracts.live_logs import LiveLogFormatter, read_logs, service_level, set_service_level
from search_service import manage
from search_service.application.dtos.full_text_query import FullTextQuery
from search_service.application.services.queries.full_text_search_service import FullTextSearchService


def test_cache_normalization_preserves_phrase_order_punctuation_and_scope():
    assert FullTextQuery(q='  MIRAGE  Vitality ').normalized() == FullTextQuery(q='mirage vitality').normalized()
    assert FullTextQuery(q='Mirage Vitality', mode='phrase').normalized() != FullTextQuery(q='Vitality Mirage', mode='phrase').normalized()
    assert FullTextQuery(q='m0NESY / Mirage').normalized().text == 'm0nesy mirage'
    assert FullTextQuery(q='m0NESY / Mirage', mode='phrase').normalized().text == 'm0nesy mirage'
    assert FullTextQuery(q='mirage', corpus_scope='synthetic-cs').normalized() != FullTextQuery(q='mirage').normalized()


def test_found_empty_cache_and_request_history_are_independent_of_transport():
    class Index:
        hits = 0

        async def search(self, query):
            self.hits += 1
            return {'hits': [], 'total': 0}

    class State:
        values = {}
        history = []

        async def key(self, query):
            return query.text

        async def read(self, key):
            return self.values.get(key)

        async def write(self, key, value):
            self.values[key] = value

        async def record(self, entry):
            self.history.append(entry)

    async def run():
        index, state = Index(), State()
        search = FullTextSearchService(index=index, state=state)
        initial = await search.search(FullTextQuery(q='Mirage Vitality'))
        cached = await search.search(FullTextQuery(q='VITALITY mirage'))
        bypassed = await search.search(FullTextQuery(q='VITALITY mirage'), cache=False)
        assert initial['status'] == 'empty' and not initial['cache_hit']
        assert cached['cache_hit'] and cached['query']['q'] == 'VITALITY mirage'
        assert not bypassed['cache_hit'] and index.hits == 2
        assert [row['status'] for row in state.history] == ['empty'] * 3

    asyncio.run(run())


def test_log_level_and_filtered_redacted_messages(tmp_path, monkeypatch):
    monkeypatch.setenv('OPERATOR_TOKEN', 'fixture-operator-token-exact')
    message = 'Probe amqp://coursework:password@rabbitmq Bearer fixture-operator-token-exact'
    record = logging.LogRecord('content_service', logging.WARNING, __file__, 1, message, (), None)
    (tmp_path / 'content_api.worker.1.jsonl').write_text(LiveLogFormatter('content_api').format(record) + '\n', encoding='utf-8')
    set_service_level(tmp_path, 'content_api', 'DEBUG')
    assert service_level(tmp_path, 'content_api') == 'DEBUG'
    assert service_level(tmp_path, 'content_worker') == 'INFO'
    assert not read_logs(tmp_path, 'content_worker', 'WARNING', 'probe', 10)
    [row] = read_logs(tmp_path, 'content_api', 'WARNING', 'probe', 10)
    assert row['message'] == 'Probe amqp://coursework:[redacted]@rabbitmq Bearer [redacted]'


def test_recreating_index_clears_cached_search_and_history(monkeypatch):
    index = AsyncMock()
    index.recreate_index.return_value = {'documents': 0}
    state = AsyncMock()
    monkeypatch.setattr(manage, 'build_index', lambda: index)
    monkeypatch.setattr(manage, 'build_state', lambda: state)

    assert asyncio.run(manage.main(['recreate'])) == {'documents': 0}
    state.clear.assert_awaited_once()
    state.close.assert_awaited_once()
