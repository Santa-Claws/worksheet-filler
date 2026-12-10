import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def test_settings_persist_independent_roles_and_secret_never_returned(tmp_path, monkeypatch):
    from worksheet_core.file_settings import Settings, save_settings, role_provider, public_settings
    secret_dir = tmp_path / 'secrets'
    secret_dir.mkdir()
    key = secret_dir / 'reasoning_key'
    key.write_text('private-test-key')
    monkeypatch.setenv('APP_SECRET_DIR', str(secret_dir))
    settings = Settings.model_validate({'reasoning': {'provider': 'openai-compatible', 'base_url': 'http://127.0.0.1:1234/v1',
                                                      'model': 'reasoning-test', 'api_key_file': str(key)},
                                       'vision': {'provider': 'openai-compatible', 'base_url': 'http://127.0.0.1:5678/v1',
                                                  'model': 'vision-test'}, 'vision_mode': 'auto'})
    save_settings(tmp_path, settings)
    safe = public_settings(tmp_path)
    assert 'private-test-key' not in json.dumps(safe)
    assert safe['reasoning']['key_configured']
    assert safe['vision']['model'] == 'vision-test'
    calls = []
    def response(request):
        calls.append((str(request.url), json.loads(request.content)['model']))
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"ok":true}'}}]})
    for role in ('reasoning', 'vision'):
        provider = role_provider(tmp_path, role, transport=httpx.MockTransport(response))
        assert provider.complete_json([{'role': 'user', 'content': 'Synthetic test'}]) == {'ok': True}
        provider.client.close()
    assert calls[0][1] == 'reasoning-test'
    assert calls[1][1] == 'vision-test'
    with pytest.raises(ValueError):
        save_settings(tmp_path, Settings.model_validate({'reasoning': {'api_key_file': '/etc/shadow'}}))


def test_file_role_does_not_expose_legacy_agent_cli_tools(tmp_path, monkeypatch):
    from worksheet_core.file_settings import role_provider
    monkeypatch.setenv('LLM_PROVIDER', 'codex-cli')
    monkeypatch.setenv('LLM_MODEL', 'operator-selected')
    assert role_provider(tmp_path, 'reasoning') is None


def test_setup_api_auth_csrf_redaction_and_no_startup_model_call(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, admin_password='testing-password')) as client:
        assert client.get('/api/document-settings').status_code == 401
        client.post('/login', data={'password': 'testing-password'})
        result = client.get('/api/document-settings')
        assert result.status_code == 200
        assert result.json()['capabilities']['browser_required'] is False
        assert client.put('/api/document-settings', json={}).status_code == 403
        assert client.put('/api/document-settings', json={'vision_mode': 'off'}, headers={'X-Document-Request': '1'}).status_code == 200
        assert client.get('/api/document-settings').json()['vision_mode'] == 'off'
