from datetime import datetime, timezone
from uuid import uuid4

import pytest

from tools.ops.import_replay_history import parse_job


def exported_job(**overrides):
    timestamp = '2026-12-12T15:20:13.123456+02:00'
    return {
        'id': str(uuid4()), 'idempotency_key': 'history', 'request_hash': 'hash',
        'snapshot_id': 'load-cs', 'snapshot_hash': 'snapshot', 'total': 100,
        'status': 'paused', 'target_rate': 0, 'validation_rejected': 0,
        'produced': 20, 'inserted': 16, 'duplicates': 4, 'rejected': 0,
        'checkpoint': 20, 'created_at': timestamp, 'updated_at': timestamp,
        'next_at': timestamp, 'error': None, **overrides,
    }


def test_history_import_preserves_id_checkpoint_and_bson_timestamp():
    source = exported_job()
    job = parse_job(source)
    assert job['_id'] == source['id'] and job['checkpoint'] == 20
    assert job['created_at'] == datetime(2026, 12, 12, 13, 20, 13, 123000, tzinfo=timezone.utc)


@pytest.mark.parametrize('changes', [{'status': 'running'}, {'checkpoint': 15}, {'inserted': 15}])
def test_history_import_rejects_jobs_with_unfinished_work(changes):
    with pytest.raises(ValueError):
        parse_job(exported_job(**changes))
