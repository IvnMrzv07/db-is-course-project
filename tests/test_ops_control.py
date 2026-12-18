"""Знімний модуль демонстрації відмов (backend/ops_control). Видаляється разом із модулем."""
import asyncio
import os
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from pymongo.errors import OperationFailure

from ops_control.app import COMPONENTS, Operations, build_app

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'x' * 32


class FakeDocker:
    project = 'cs-sharded-replicated'

    def __init__(self):
        services = [s for spec in COMPONENTS.values() for s in spec['services']] + ['content_api', 'mongos']
        self.state = {s: 'running' for s in services}
        self.calls = []

    async def containers(self):
        return {s: {'id': 'id-' + s, 'state': st, 'health': 'healthy', 'status': ''} for s, st in self.state.items()}

    async def stop(self, container_id, seconds):
        self.calls.append(('stop', container_id, seconds))
        self.state[container_id[3:]] = 'exited'

    async def start(self, container_id):
        self.calls.append(('start', container_id))
        self.state[container_id[3:]] = 'running'


class OpsControlTests(unittest.TestCase):
    def setUp(self):
        self.docker = FakeDocker()
        self.primary = 'shard2a'

        def hello(service, timeout_ms=1500):
            if self.docker.state.get(service) != 'running':
                raise ConnectionError(service)
            if self.docker.state.get(self.primary) != 'running':
                self.primary = 'shard2c'
            return {'role': 'PRIMARY' if service == self.primary else 'SECONDARY', 'primary': self.primary}

        self.validated = []
        self.ops = Operations(self.docker, hello=hello, validate=lambda s: self.validated.append(s) or True)
        env = mock.patch.dict(os.environ, {'OPERATOR_TOKEN': TOKEN, 'DEMO_OPS_ENABLED': '1'})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(build_app(self.docker, self.ops))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.auth = {'Authorization': 'Bearer ' + TOKEN}

    def wait(self, key):
        for _ in range(200):
            task = self.client.get('/api/v1/ops/status', headers=self.auth).json()
            item = next(c for c in task['components'] if c['key'] == key)
            if not item['busy']:
                return item
            asyncio.run(asyncio.sleep(0.02))
        self.fail('task did not finish')

    def test_requires_operator_token_and_can_be_switched_off(self):
        self.assertEqual(self.client.get('/api/v1/ops/status').status_code, 401)
        self.assertEqual(self.client.get('/api/v1/ops/status', headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        with mock.patch.dict(os.environ, {'DEMO_OPS_ENABLED': '0'}):
            self.assertEqual(self.client.get('/api/v1/ops/status', headers=self.auth).json(), {'enabled': False})
            self.assertEqual(self.client.post('/api/v1/ops/components/redis/stop', headers=self.auth).status_code, 404)

    def test_only_whitelisted_components_and_actions(self):
        for path in ('content_api/stop', 'mongos/stop', 'shard3-rs/restart', '..%2Fx/stop'):
            self.assertEqual(self.client.post('/api/v1/ops/components/' + path, headers=self.auth).status_code, 404, path)
        self.assertEqual(self.docker.calls, [])

    def test_shard_stop_and_start_validates_every_member(self):
        self.assertEqual(self.client.post('/api/v1/ops/components/shard3-rs/stop', headers=self.auth).status_code, 202)
        item = self.wait('shard3-rs')
        self.assertEqual(item['state'], 'stopped')
        self.assertEqual(sorted(c[1] for c in self.docker.calls), ['id-shard3a', 'id-shard3b', 'id-shard3c'])
        self.client.post('/api/v1/ops/components/shard3-rs/start', headers=self.auth)
        item = self.wait('shard3-rs')
        self.assertEqual(item['state'], 'running')
        self.assertEqual(self.validated, ['shard3a', 'shard3b', 'shard3c'])
        self.assertIn('validate: shard3a ok', item['task']['message'])

    def test_validate_interrupted_by_an_election_is_retried(self):
        failures = [OperationFailure('operation was interrupted', 11602, {'errmsg': 'operation was interrupted'})]

        def validate(service):
            if service == 'shard2a' and failures:
                raise failures.pop()
            self.validated.append(service)
            return True
        self.ops.validate = validate
        self.docker.state['shard2a'] = 'exited'
        with mock.patch('ops_control.app.asyncio.sleep', new=mock.AsyncMock()):
            self.client.post('/api/v1/ops/components/primary/start', headers=self.auth)
            item = self.wait('primary')
        self.assertEqual(item['task']['status'], 'ok', item['task'])
        self.assertEqual(self.validated, ['shard2a', 'shard2b', 'shard2c'])

    def test_primary_stop_measures_the_election(self):
        self.client.post('/api/v1/ops/components/primary/stop', headers=self.auth)
        item = self.wait('primary')
        self.assertEqual(item['task']['status'], 'ok', item['task'])
        self.assertEqual(item['election']['old'], 'shard2a')
        self.assertEqual(item['election']['new'], 'shard2c')
        self.assertEqual(self.docker.calls, [('stop', 'id-shard2a', 30)])

    def test_shard2_and_its_primary_share_one_lock(self):
        self.assertIs(self.ops.locks['shard2-rs'], self.ops.locks['primary'])
        self.assertIsNot(self.ops.locks['shard2-rs'], self.ops.locks['shard3-rs'])
        lock = self.ops.locks['primary']

        async def hold():
            await lock.acquire()
        self.client.portal.call(hold)
        try:
            response = self.client.post('/api/v1/ops/components/shard2-rs/stop', headers=self.auth)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.docker.calls, [])
        finally:
            self.client.portal.call(lock.release)

    def test_stopping_shard2_touches_only_its_members(self):
        self.client.post('/api/v1/ops/components/shard2-rs/stop', headers=self.auth)
        self.wait('shard2-rs')
        self.assertEqual(sorted(c[1] for c in self.docker.calls), ['id-shard2a', 'id-shard2b', 'id-shard2c'])
        status = self.client.get('/api/v1/ops/status', headers=self.auth).json()
        states = {c['key']: c['state'] for c in status['components']}
        self.assertEqual((states['shard2-rs'], states['shard3-rs'], states['shard1-rs']), ('stopped', 'running', 'running'))

    def test_worker_gets_its_grace_period(self):
        self.client.post('/api/v1/ops/components/content_worker/stop', headers=self.auth)
        self.wait('content_worker')
        self.assertEqual(self.docker.calls, [('stop', 'id-content_worker', 35)])


class RemovableWiringTests(unittest.TestCase):
    def test_wiring_survives_without_the_module(self):
        nginx = (ROOT / 'frontend/nginx.conf').read_text(encoding='utf-8')
        self.assertIn('set $ops_upstream http://ops_control:8000;', nginx)
        self.assertIn('error_page 502 503 504 = @ops_off;', nginx)
        main = (ROOT / 'frontend/src/main.tsx').read_text(encoding='utf-8')
        self.assertIn("import.meta.glob('./DemoOpsPanel.tsx')", main)
        self.assertNotIn("from './DemoOpsPanel'", main)
        overlay = (ROOT / 'deploy/docker-compose.demo-ops.yml').read_text(encoding='utf-8')
        self.assertIn('/var/run/docker.sock', overlay)
        for name in ('docker-compose.sharded-replicated.yml', 'docker-compose.sharded.yml'):
            self.assertNotIn('docker.sock', (ROOT / 'deploy' / name).read_text(encoding='utf-8'))
