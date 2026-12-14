"""DEBUG database tracing, live-log tail for SSE and the stream endpoint (no DB needed)."""
import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts.db_tracing import MongoCommandTracer, elasticsearch_trace, install_mongo_tracing
from contracts.live_logs import LiveLogFormatter, LogFollower, sse_event

ROOT = Path(__file__).resolve().parents[1]


def command_event(name='find', collection='source_documents', request_id=7, **extra):
    return SimpleNamespace(command_name=name, command={name: collection, 'filter': {}}, database_name='content',
                           request_id=request_id, connection_id=('shard1a', 27018), operation_id=request_id, **extra)


def test_mongo_tracer_logs_command_collection_duration_and_node_at_debug(caplog):
    logger = logging.getLogger('content_service.mongo.test')
    tracer = MongoCommandTracer(logger)
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        tracer.started(command_event())
        tracer.succeeded(command_event(duration_micros=1534, reply={'ok': 1}))
        tracer.started(command_event('insert', 'outbox', request_id=8))
        tracer.failed(command_event('insert', 'outbox', request_id=8, duration_micros=200,
                                    failure={'code': 112, 'errmsg': 'WriteConflict'}))
    first, second = [record.getMessage() for record in caplog.records]
    assert first == 'Mongo find db=content collection=source_documents duration_ms=1.53 node=shard1a:27018 status=ok'
    assert second.startswith('Mongo insert db=content collection=outbox') and second.endswith('status=failed code=112')
    assert not tracer.pending


def test_get_more_names_its_collection():
    from contracts.db_tracing import command_target
    assert command_target('getMore', {'getMore': 123, 'collection': 'outbox'}) == 'outbox'
    assert command_target('aggregate', {'aggregate': 1}) is None


def test_mongo_tracer_is_silent_and_keeps_no_state_above_debug(caplog):
    logger = logging.getLogger('content_service.mongo.quiet')
    logger.setLevel(logging.INFO)
    tracer = MongoCommandTracer(logger)
    tracer.started(command_event())
    tracer.succeeded(command_event(duration_micros=10, reply={}))
    tracer.started(command_event('hello', request_id=9))
    assert not tracer.pending and not caplog.records


def test_tracer_installs_once_under_the_service_logger(monkeypatch):
    registered = []
    monkeypatch.setattr('contracts.db_tracing.monitoring.register', registered.append)
    monkeypatch.setattr('contracts.db_tracing._installed', set())
    tracer = install_mongo_tracing('content_reader')
    assert tracer.log.name == 'content_service.mongo' and registered == [tracer]
    assert install_mongo_tracing('content_api') is None and len(registered) == 1


def test_elasticsearch_trace_reports_took_shards_and_response_time():
    line = elasticsearch_trace('POST', '/cs-documents/_search', 200,
                               {'took': 4, '_shards': {'total': 1, 'successful': 1, 'failed': 0}}, 7.25)
    assert line == 'ES POST /cs-documents/_search status=200 took_ms=4 shards=1/1 failed=0 response_ms=7.2'
    bulk = elasticsearch_trace('POST', '/_bulk', 200, {'took': 12, 'errors': False, 'items': [{}, {}]}, 30)
    assert 'items=2 errors=False' in bulk and elasticsearch_trace('HEAD', '/_alias/x', 200, None, 1).endswith('took_ms=- response_ms=1.0')


def log_line(level, message, service='content_api'):
    record = logging.LogRecord('content_service', getattr(logging, level), __file__, 1, message, (), None)
    return LiveLogFormatter(service).format(record) + '\n'


def test_follower_returns_only_new_matching_records_and_survives_partial_lines_and_rotation(tmp_path):
    current = tmp_path / 'content_api.host.1.jsonl'
    current.write_text(log_line('INFO', 'old probe'), encoding='utf-8')
    follower = LogFollower(tmp_path, 'content_api', 'INFO', 'probe')
    assert follower.poll() == []

    line = log_line('WARNING', 'new probe')
    with current.open('a', encoding='utf-8') as target:
        target.write(log_line('DEBUG', 'debug probe') + line[:20])
    assert follower.poll() == []
    with current.open('a', encoding='utf-8') as target:
        target.write(line[20:] + log_line('INFO', 'unrelated'))
    assert [row['message'] for row in follower.poll()] == ['new probe']

    current.rename(tmp_path / 'content_api.host.1.jsonl.1')  # RotatingFileHandler: backup already streamed
    current.write_text(log_line('ERROR', 'after rotation probe'), encoding='utf-8')
    (tmp_path / 'content_worker.host.2.jsonl').write_text(log_line('ERROR', 'other service probe'), encoding='utf-8')
    assert [row['message'] for row in follower.poll()] == ['after rotation probe']


def test_sse_event_is_one_json_data_line():
    event = sse_event({'message': 'line 1\nline 2'}, 'levels')
    assert event.startswith('event: levels\ndata: {') and event.endswith('}\n\n') and event.count('\n') == 3
    assert json.loads(event.split('data: ', 1)[1])['message'] == 'line 1\nline 2'


def test_stream_endpoint_sends_backlog_then_new_records(tmp_path, monkeypatch):
    app_module = pytest.importorskip('content_service.presentation.api.app')
    from contracts.operator_access import operator
    monkeypatch.setenv('RUNTIME_LOG_DIR', str(tmp_path))
    monkeypatch.setattr(app_module, 'STREAM_POLL_SECONDS', 0)
    log_file = tmp_path / 'content_api.host.1.jsonl'
    log_file.write_text(log_line('INFO', 'backlog probe'), encoding='utf-8')

    route = next(route for route in app_module.app.routes if getattr(route, 'path', '') == '/api/v1/logs/stream')
    assert route.methods == {'GET'} and any(dependency.call is operator for dependency in route.dependant.dependencies)

    class Request:
        checks = 0

        async def is_disconnected(self):
            self.checks += 1
            if self.checks == 1:
                with log_file.open('a', encoding='utf-8') as target:
                    target.write(log_line('ERROR', 'live probe'))
            return self.checks > 2

    async def collect():
        response = await app_module.stream_logs(Request(), service='content_api', level='INFO', q='probe', exact=False,
                                                backlog=10)
        assert response.media_type == 'text/event-stream' and response.headers['x-accel-buffering'] == 'no'
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(collect())
    assert chunks[0] == 'retry: 2000\n\n' and chunks[1].startswith('event: levels\n')
    messages = [json.loads(chunk[len('data: '):])['message'] for chunk in chunks[2:]]
    assert messages == ['backlog probe', 'live probe']


def test_nginx_does_not_buffer_the_log_stream():
    config = (ROOT / 'frontend' / 'nginx.conf').read_text(encoding='utf-8')
    block = config.split('location = /api/v1/logs/stream {', 1)[1].split('}', 1)[0]
    assert 'proxy_buffering off;' in block and 'set $content_upstream http://content_api:8000;' in block
    assert 'proxy_pass $content_upstream;' in block
    assert config.index('location = /api/v1/logs/stream') < config.index('location /api/v1/ {')


def test_nginx_resolves_every_api_upstream_per_request():
    """No upstream address is cached for the life of nginx: a rebuilt API container must not cause 502."""
    import re
    config = (ROOT / 'frontend' / 'nginx.conf').read_text(encoding='utf-8')
    assert 'resolver 127.0.0.11 valid=10s' in config
    targets = re.findall(r'^\s*proxy_pass\s+([^;]+);', config, re.MULTILINE)
    assert targets and all(target.startswith('$') for target in targets), targets
    for name in ('content_api', 'ingestion_api', 'search_api'):
        assert f'http://{name}:8000;' in config


def test_operations_ui_streams_logs_with_authorization_and_falls_back_to_polling():
    source = (ROOT / 'frontend' / 'src' / 'Operations.tsx').read_text(encoding='utf-8')
    assert '/api/v1/logs/stream?' in source and "Authorization: 'Bearer ' + token" in source
    assert 'getReader()' in source and 'setTimeout(poll, 2000)' in source and "'polling'" in source
