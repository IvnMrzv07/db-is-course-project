"""POST /api/v1/operator/token: the demo password (OPERATOR_PASSWORD, default 12345) yields the operator token."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from contracts import operator_access
from contracts.operator_access import DEFAULT_OPERATOR_PASSWORD, token_router

TOKEN = 'test-operator-token-0123456789abcdef'


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('OPERATOR_TOKEN', TOKEN)
    monkeypatch.delenv('OPERATOR_PASSWORD', raising=False)
    monkeypatch.setattr(operator_access, 'FAILED_PASSWORD_DELAY_SECONDS', 0)
    app = FastAPI()
    app.include_router(token_router)
    return TestClient(app)


def test_default_password_returns_the_token(client):
    assert DEFAULT_OPERATOR_PASSWORD == '12345'
    response = client.post('/api/v1/operator/token', json={'password': '12345'})
    assert response.status_code == 200 and response.json() == {'token': TOKEN}


def test_wrong_password_is_401(client):
    response = client.post('/api/v1/operator/token', json={'password': '54321'})
    assert response.status_code == 401 and 'token' not in response.json()


def test_configured_password_replaces_the_default(client, monkeypatch):
    monkeypatch.setenv('OPERATOR_PASSWORD', 'demo-pass')
    assert client.post('/api/v1/operator/token', json={'password': '12345'}).status_code == 401
    assert client.post('/api/v1/operator/token', json={'password': 'demo-pass'}).json() == {'token': TOKEN}


def test_empty_password_setting_disables_the_exchange(client, monkeypatch):
    monkeypatch.setenv('OPERATOR_PASSWORD', '')
    assert client.post('/api/v1/operator/token', json={'password': '12345'}).status_code == 503


def test_missing_or_empty_password_is_422(client):
    assert client.post('/api/v1/operator/token', json={}).status_code == 422
    assert client.post('/api/v1/operator/token', json={'password': ''}).status_code == 422


@pytest.mark.parametrize('module', ['content_service.presentation.api.app', 'ingestion_service.presentation.api.app'])
def test_both_apis_expose_the_token_route(module):
    app_module = pytest.importorskip(module)
    routes = {(getattr(route, 'path', ''), method) for route in app_module.app.routes for method in getattr(route, 'methods', ())}
    assert ('/api/v1/operator/token', 'POST') in routes
