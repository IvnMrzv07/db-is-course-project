"""Shadow read workload (step 3) and read/write routing on replicas (step 4); no database needed."""
import asyncio
import random
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient
from pymongo.read_preferences import Primary, SecondaryPreferred

from content_service import read_load
from content_service.application.services.commands.read_workload_command_service import ReadWorkloadCommandService
from content_service.application.services.queries.read_workload_query_service import ReadWorkloadQueryService
from content_service.domain.services.read_workload import (MAX_REPEAT_RATIO, ReadKeySpace, ReadMeter, ReadRequest,
                                                           ReadRequestGenerator, TokenBucket, percentile,
                                                           validate_read_rate)
from content_service.infrastructure.database.cluster_status import MemberCounters, MongoClusterStatus, opcounters
from content_service.infrastructure.database.corpus_repository import MongoCorpusRepository
from content_service.infrastructure.database.distributed_aggregation import MongoDistributedAggregation
from content_service.infrastructure.database.player_profiles import MongoPlayerProfiles
from content_service.infrastructure.database.read_preference import read_preference, read_preference_from_env
from content_service.infrastructure.database.read_workload import MongoShadowReader
from content_service.presentation.api.app import app as content_app

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'r' * 32


def key_space(documents=5000, teams=300, tournaments=120, players=900, pages=50):
    return ReadKeySpace(document_ids=tuple(f'doc-{n}' for n in range(documents)),
                        teams=tuple(f'team-{n}' for n in range(teams)),
                        tournaments=tuple(f'cup-{n}' for n in range(tournaments)),
                        players=tuple((f'team-{n % teams}', f'player-{n}') for n in range(players)), list_pages=pages)


def drive(generator, count):
    """Issues `count` requests and checks every one against an independent model of the definition."""
    window = deque()
    seen = Counter()
    outcomes = deque()
    requests = []
    for _ in range(count):
        request = generator.next()
        repeated_key = seen[request.identity] > 0
        # A request is a repeat exactly when its key is still in the key window.
        assert request.repeat == repeated_key, request
        outcomes.append(request.repeat)
        if len(outcomes) > generator.ratio_window:
            outcomes.popleft()
        # The guarantee holds at every step, not only on average.
        assert sum(outcomes) / len(outcomes) <= MAX_REPEAT_RATIO + 1e-12
        assert generator.repeat_ratio == pytest.approx(sum(outcomes) / len(outcomes))
        window.append(request.identity)
        seen[request.identity] += 1
        if len(window) > generator.key_window:
            seen[window.popleft()] -= 1
        requests.append(request)
    return requests


@pytest.mark.parametrize('target', [0.0, 0.15, 0.2])
def test_repeat_share_never_exceeds_20_percent_on_10000_requests(target):
    generator = ReadRequestGenerator(key_space(), target_repeat_ratio=target, rng=random.Random(7))
    requests = drive(generator, 10_000)
    repeats = sum(request.repeat for request in requests)
    assert repeats / len(requests) <= MAX_REPEAT_RATIO
    assert generator.total_repeat_ratio == repeats / 10_000
    if target:  # repeats really happen, close to the planned share
        assert target - .03 <= repeats / 10_000 <= min(target + .02, MAX_REPEAT_RATIO)
    else:
        assert repeats == 0
    assert set(Counter(request.kind for request in requests)) == {'document', 'list', 'player', 'team'}


def test_repeat_limit_holds_for_a_tiny_key_space_and_any_ratio_window():
    tiny = ReadKeySpace(document_ids=('a', 'b', 'c'), teams=('t',), list_pages=1)
    generator = ReadRequestGenerator(tiny, target_repeat_ratio=.2, ratio_window=50, rng=random.Random(1))
    assert generator.key_window < tiny.size  # always leaves a fresh key
    requests = drive(generator, 10_000)
    assert sum(request.repeat for request in requests) / len(requests) <= MAX_REPEAT_RATIO


def test_generator_validation_and_request_mix():
    with pytest.raises(ValueError):
        ReadRequestGenerator(ReadKeySpace())
    with pytest.raises(ValueError):
        ReadRequestGenerator(key_space(), target_repeat_ratio=.3)
    generator = ReadRequestGenerator(key_space(), rng=random.Random(3))
    kinds = Counter(generator.next().kind for _ in range(10_000))
    assert 4500 < kinds['document'] < 5500 and 2500 < kinds['list'] < 3500
    assert ReadRequest('list', ('type', None, 2)).identity == 'list:type||2'


def test_token_bucket_paces_to_the_target_rate():
    bucket, now, taken = TokenBucket(), 0.0, 0
    bucket.set_rate(500, now)
    while now < 10:
        wait = bucket.take(now)
        if wait == 0:
            taken += 1
        else:
            now += wait
    assert 4990 <= taken <= 5010
    bucket.set_rate(0, now)
    assert bucket.take(now + 5) == float('inf')


def test_meter_reports_rate_repeat_ratio_errors_and_percentiles():
    meter = ReadMeter()
    for value in range(1, 101):
        meter.record(ReadRequest('document', (str(value),)), float(value), ok=value != 100)
    sample = meter.flush(2.0, .125)
    assert sample['reads'] == 100 and sample['reads_per_sec'] == 50 and sample['errors'] == 1
    assert sample['repeat_ratio'] == .125 and sample['p50_ms'] == 50 and sample['p95_ms'] == 95
    assert meter.flush(1.0, 0)['p95_ms'] is None and percentile([], 50) is None


def test_rate_command_validates_before_any_io():
    control = SimpleNamespace(set_target_rate=AsyncMock(return_value={'target_rate': 2000}))
    commands = ReadWorkloadCommandService(control)
    for rate in (-1, 2001, 1.5, '100', True):
        with pytest.raises(ValueError):
            asyncio.run(commands.set_rate(rate))
    control.set_target_rate.assert_not_called()
    assert asyncio.run(commands.set_rate(2000)) == {'target_rate': 2000}
    assert validate_read_rate(0) == 0


def test_query_service_marks_a_silent_reader():
    now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
    samples = [{'at': now - timedelta(seconds=seconds), 'reads_per_sec': 10} for seconds in (1, 2)]
    control = SimpleNamespace(target_rate=AsyncMock(return_value={'target_rate': 300, 'updated_at': now}),
                              recent=AsyncMock(return_value=samples))
    status = asyncio.run(ReadWorkloadQueryService(control).status(now))
    assert status['reader_running'] and status['current'] is samples[0] and status['history'][-1] is samples[0]
    assert status['max_rate'] == 2000 and status['max_repeat_ratio'] == .2
    stale = asyncio.run(ReadWorkloadQueryService(control).status(now + timedelta(seconds=30)))
    assert not stale['reader_running'] and stale['current'] is None


def test_read_load_api_validation_and_operator_token(monkeypatch):
    monkeypatch.setenv('OPERATOR_TOKEN', TOKEN)
    control = SimpleNamespace(set_target_rate=AsyncMock(side_effect=lambda rate: {'target_rate': rate}),
                              target_rate=AsyncMock(return_value={'target_rate': 0, 'updated_at': None}),
                              recent=AsyncMock(return_value=[]))
    content_app.state.read_load_commands = ReadWorkloadCommandService(control)
    content_app.state.read_load = ReadWorkloadQueryService(control)
    client = TestClient(content_app)
    assert client.get('/api/v1/read-load').json()['target_rate'] == 0
    assert client.patch('/api/v1/read-load', json={'target_rate': 100}).status_code == 401
    headers = {'Authorization': 'Bearer ' + TOKEN}
    for body in ({'target_rate': -1}, {'target_rate': 2001}, {'target_rate': '100'}, {'target_rate': 1.5},
                 {}, {'target_rate': 10, 'extra': 1}):
        assert client.patch('/api/v1/read-load', headers=headers, json=body).status_code == 422, body
    control.set_target_rate.assert_not_called()
    for rate in (0, 1, 2000):
        response = client.patch('/api/v1/read-load', headers=headers, json={'target_rate': rate})
        assert response.status_code == 200 and response.json()['target_rate'] == rate


def test_read_preference_setting(monkeypatch):
    assert read_preference() == SecondaryPreferred(max_staleness=90)
    assert read_preference('primary') == Primary()
    assert read_preference('nearest', '-1').max_staleness == -1
    for mode, staleness in (('secondary_preferred', None), ('secondary', '30')):
        with pytest.raises(ValueError):
            read_preference(mode, staleness)
    monkeypatch.setenv('READ_PREFERENCE', 'secondary')
    monkeypatch.setenv('READ_MAX_STALENESS_SECONDS', '120')
    assert read_preference_from_env().mongos_mode == 'secondary' and read_preference_from_env().max_staleness == 120


def test_read_only_adapters_use_the_read_preference_and_writes_stay_on_primary():
    secondary = read_preference()
    client = AsyncMongoClient('mongodb://127.0.0.1:1/?replicaSet=rs0', connect=False)
    database = client.get_database('content')
    repository = MongoCorpusRepository(database, read_preference=secondary)
    # Transactions, outbox and the point read after an edit: PRIMARY.
    assert repository.documents.read_preference == Primary() and repository.db.outbox.read_preference == Primary()
    for collection in (repository.read_documents, repository.read_counters, repository.read_batches):
        assert collection.read_preference == secondary
    assert MongoPlayerProfiles(database, secondary).documents.read_preference == secondary
    aggregation = MongoDistributedAggregation(database, secondary)
    assert aggregation.documents.read_preference == secondary and aggregation.read_preference == secondary
    assert MongoShadowReader(database, secondary).documents.read_preference == secondary
    # Without a setting the adapters keep the driver default (PRIMARY).
    assert MongoPlayerProfiles(database).documents.read_preference == Primary()


def test_browse_and_map_reduce_commands_pass_the_read_preference():
    secondary = read_preference()

    class Database:
        def __init__(self):
            self.calls = []
            for name in ('source_documents', 'corpus_counters', 'committed_batches', 'outbox'):
                setattr(self, name, SimpleNamespace(with_options=lambda **options: SimpleNamespace(
                    count_documents=AsyncMock(return_value=0))))

        async def command(self, command, **options):
            self.calls.append(options)
            return {'cursor': {'firstBatch': []}, 'results': []}

    database = Database()
    repository = MongoCorpusRepository(database, read_preference=secondary)
    from content_service.application.dtos.document_query import DocumentQuery
    asyncio.run(repository.browse(DocumentQuery()))
    assert database.calls == [{'read_preference': secondary}]
    from content_service.application.dtos.distributed_query import DistributedAggregationQuery
    aggregation = MongoDistributedAggregation(database, secondary)
    asyncio.run(aggregation.execute(DistributedAggregationQuery(metric='map_pool', engine='mapreduce', explain=False),
                                    'mapreduce'))
    assert database.calls[-1] == {'read_preference': secondary}


def test_ingestion_service_never_reads_from_secondaries():
    sources = (ROOT / 'backend' / 'ingestion_service').rglob('*.py')
    assert not any('read_preference' in path.read_text(encoding='utf-8') for path in sources)


def test_cluster_status_reports_opcounters_per_replica_member():
    class Admin:
        async def command(self, name, **options):
            return {'hello': {'setName': 'rs0'}, 'replSetGetStatus': {'set': 'rs0', 'members': [
                {'_id': 0, 'name': 'mongo:27017', 'health': 1, 'stateStr': 'PRIMARY'},
                {'_id': 1, 'name': 'mongo2:27017', 'health': 1, 'stateStr': 'SECONDARY'},
                {'_id': 2, 'name': 'mongo3:27017', 'health': 0, 'stateStr': '(not reachable/healthy)'}]}}[name]

    class Counters:
        asked = []

        async def read(self, address):
            self.asked.append(address)
            return {'query': 5, 'insert': 900} if address == 'mongo:27017' else {'query': 7000, 'insert': 0}

    state = asyncio.run(MongoClusterStatus(SimpleNamespace(admin=Admin()), counters=Counters()).status())
    counters = {member['address']: member['opcounters'] for member in state['members']}
    assert counters == {'mongo:27017': {'query': 5, 'insert': 900}, 'mongo2:27017': {'query': 7000, 'insert': 0},
                        'mongo3:27017': None}
    assert Counters.asked == ['mongo:27017', 'mongo2:27017']  # the unreachable member is not contacted
    assert opcounters({'opcounters': {'query': 3, 'insert': 2}}) == {
        'query': 3, 'insert': 2, 'update': 0, 'delete': 0, 'getmore': 0, 'command': 0}


def test_member_counters_reuse_credentials_and_report_unreachable_members():
    counters = MemberCounters('mongodb://user:secret@mongos:27017/?authSource=admin', timeout=.2)
    assert counters.options == {'username': 'user', 'password': 'secret', 'authSource': 'admin'}
    assert MemberCounters('mongodb://mongos:27017/').options == {}
    assert asyncio.run(_read_and_close(counters, '127.0.0.1:1')) is None


async def _read_and_close(counters, address):
    try:
        return await counters.read(address)
    finally:
        await counters.close()


def test_shadow_loop_paces_reads_and_reports_metrics(monkeypatch):
    monkeypatch.setattr(read_load, 'REPORT_SECONDS', .05)

    class Control:
        samples = []

        async def target_rate(self): return {'target_rate': 400}

        async def record(self, sample): self.samples.append(sample)

    class Reader:
        reads = []

        async def key_space(self): return key_space(documents=200, teams=20, tournaments=5, players=40, pages=5)

        async def execute(self, request):
            if request.kind == 'team':
                raise RuntimeError('injected')
            self.reads.append(request)

    async def scenario():
        loop = read_load.ShadowReadLoop(Control(), Reader(), concurrency=8)
        tasks = [asyncio.create_task(loop.pace()), asyncio.create_task(loop.report({'mode': 'secondaryPreferred'}))]
        await asyncio.sleep(.6)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, *loop.pending, return_exceptions=True)
        return loop

    loop = asyncio.run(scenario())
    total = sum(sample['reads'] for sample in Control.samples)
    assert 100 <= total <= 260, total  # ~0.55 s of reading at 400 reads/s
    assert all(sample['repeat_ratio'] <= MAX_REPEAT_RATIO for sample in Control.samples)
    assert any(sample['errors'] for sample in Control.samples) and Control.samples[-1]['target_rate'] == 400
    assert loop.generator is not None and Control.samples[-1]['read_preference'] == {'mode': 'secondaryPreferred'}


@pytest.mark.parametrize('partial', [0, 1, None])
def test_deep_page_retains_filter_and_both_partial_flags(partial):
    from content_service.infrastructure.database.corpus_repository import read_page
    query = {'corpus_scope': 'kaggle-cs', 'metadata.document_type': 'map'}
    rows = [{'_id': 'one'}, {'_id': 'two'}]
    responses = [{'cursor': {'firstBatch': rows, 'partialResultsReturned': i == partial}} for i in range(2)]
    db = SimpleNamespace(command=AsyncMock(side_effect=responses))
    result = asyncio.run(read_page(db, SecondaryPreferred(), query, 960, 20, allow_partial=True))
    assert result == (rows, partial is not None)
    keys, docs = [call.args[0] for call in db.command.await_args_list]
    assert keys['projection'] == {'_id': 1} and keys['skip'] == 960
    assert docs['projection'] == {'text': 0} and docs['skip'] == 0
    assert docs['filter'] == {**query, '_id': {'$in': ['one', 'two']}}
    assert keys['allowPartialResults'] and docs['allowPartialResults']


def test_empty_deep_page_avoids_second_lookup():
    from content_service.infrastructure.database.corpus_repository import read_page
    db = SimpleNamespace(command=AsyncMock(return_value={'cursor': {'firstBatch': []}}))
    assert asyncio.run(read_page(db, SecondaryPreferred(), {}, 200, 20)) == ([], False)
    db.command.assert_awaited_once()


@pytest.mark.parametrize('failure,expected_calls,expected_errors', [
    ('timeout_then_ok', 2, 0), ('timeout_twice', 2, 1), ('invalid', 1, 1)
])
def test_shadow_reader_bounds_timeout_retries_and_counts_one_logical_read(failure, expected_calls, expected_errors):
    from pymongo.errors import ExecutionTimeout

    async def exercise():
        issue = ValueError() if failure == 'invalid' else ExecutionTimeout('slow read', 50)
        execute = AsyncMock(side_effect=[issue, None if failure == 'timeout_then_ok' else issue])
        loop = read_load.ShadowReadLoop(None, SimpleNamespace(execute=execute), concurrency=1)
        request = ReadRequest('list', ('type', 'map', 49))
        await loop.slots.acquire()
        await loop.read_once(request)
        assert not loop.slots.locked()
        assert execute.await_count == expected_calls
        assert all(call.args == (request,) for call in execute.await_args_list)
        sample = loop.meter.flush(1, 0)
        assert sample['reads'] == 1 and sample['errors'] == expected_errors
        assert sample['retries'] == expected_calls - 1
        assert loop.meter.flush(1, 0)['retries'] == 0
    asyncio.run(exercise())
