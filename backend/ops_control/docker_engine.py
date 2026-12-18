"""Мінімальний клієнт Docker Engine API через /var/run/docker.sock (лише list, stop, start)."""
import json

import httpx


class DockerEngine:
    def __init__(self, socket='/var/run/docker.sock', project='cs-sharded-replicated'):
        self.project = project
        self.client = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=socket), base_url='http://docker',
                                        timeout=httpx.Timeout(10.0))

    async def containers(self):
        """Контейнери цього Compose-проєкту: сервіс → id, стан, health."""
        filters = json.dumps({'label': [f'com.docker.compose.project={self.project}']})
        response = await self.client.get('/containers/json', params={'all': 'true', 'filters': filters})
        response.raise_for_status()
        result = {}
        for row in response.json():
            service = (row.get('Labels') or {}).get('com.docker.compose.service')
            if not service:
                continue
            status = row.get('Status', '')
            health = 'healthy' if '(healthy)' in status else 'unhealthy' if '(unhealthy)' in status else \
                'starting' if 'health: starting' in status else ''
            result[service] = {'id': row['Id'], 'state': row.get('State', ''), 'health': health, 'status': status}
        return result

    async def stop(self, container_id, seconds):
        response = await self.client.post(f'/containers/{container_id}/stop', params={'t': seconds},
                                          timeout=httpx.Timeout(seconds + 20.0))
        if response.status_code not in (204, 304):
            response.raise_for_status()

    async def start(self, container_id):
        response = await self.client.post(f'/containers/{container_id}/start', timeout=httpx.Timeout(30.0))
        if response.status_code not in (204, 304):
            response.raise_for_status()

    async def close(self):
        await self.client.aclose()
