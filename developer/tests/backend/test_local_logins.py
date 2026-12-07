import json
from types import SimpleNamespace
from unittest.mock import Mock

from backend.app.adapters.base import AuthProfile, ModelConfig, Status
from backend.app.adapters.dsh_cli import DshAdapter
from backend.app.adapters.qoder import QoderAdapter
from backend.app.auth import AuthManager
from backend.app.local_accounts import LocalAccountService
from backend.app.runtime import RuntimeManager
from backend.app.security import Route
from backend.app.store import WorkbenchStore


def test_live_codex_login_sources_without_leaking_credentials(tmp_path):
    route = Route('relay', 'https://example.invalid', 'example', 'responses', 'test-only-secret')
    reader = Mock(return_value=route)
    auth = AuthManager(tmp_path, route_reader=reader)
    adapter = Mock()
    adapter.check_health.return_value = adapter.check_auth.return_value = Status(True)
    manager = RuntimeManager(auth, harness_factories={'codex_cli': lambda: adapter})
    store = WorkbenchStore(tmp_path / 'db')
    try:
        service = LocalAccountService(store, manager)
        assert service.login_status('codex_cli') == {'logged_in': True, 'installed': True, 'source': 'ccswitch'}
        assert 'test-only-secret' not in json.dumps(service.settings())
        assert service.account_runtime('local-codex_cli').route.auth_mode == 'ccswitch'
        reader.side_effect = ValueError('not configured')
        assert service.login_status('codex_cli')['source'] == 'native'
        assert service.account_runtime('local-codex_cli').route.auth_mode == 'account'
        adapter.check_health.return_value = Status(False)
        assert not service.login_status('codex_cli')['logged_in']
    finally:
        store.close()


def test_qoder_requires_positive_login_evidence(monkeypatch):
    adapter = QoderAdapter()
    for code, text, expected in [(0, 'Version: 1', False), (1, 'Account: example', False),
                                 (0, 'Account: Not logged in', False), (0, 'Account: example', True)]:
        monkeypatch.setattr(adapter, '_run', Mock(return_value=SimpleNamespace(returncode=code, stdout=text.encode(), stderr=b'')))
        assert adapter.check_auth(AuthProfile('qoder')).ok is expected


def test_dsh_uses_matching_local_credentials_for_execution(tmp_path, monkeypatch):
    monkeypatch.setenv('DSH_HOME', str(tmp_path))
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    adapter = DshAdapter(cli_path='dsh.exe')
    profile = AuthProfile('dsh', options={'temp_dir': str(tmp_path)})
    assert not adapter.check_auth(profile).ok
    record = {'kind': 'grant', 'payload': {'version': 1, 'issuer': 'https://example.invalid', 'token': 'test-only'}}
    (tmp_path / '.credentials.yaml').write_text(json.dumps({'version': 1, 'records': {'deepseek-account-platform/default': record}}))
    for provider in ['deepseek-account', 'deepseek-official']:
        if provider == 'deepseek-official':
            monkeypatch.setenv('DEEPSEEK_API_KEY', 'example')
        assert adapter.check_auth(profile).ok
        adapter._build({}, [], ModelConfig('deepseek-flash'), None, profile)
        try:
            with open(adapter._model_patch, encoding='utf-8') as stream:
                patch = json.load(stream)
            assert patch[-1]['config']['provider'] == provider
            assert 'test-only' not in json.dumps(patch)
        finally:
            adapter._clear_model_patch()


def test_dsh_switch_uses_headless_provider_models_and_matching_ref(tmp_path, monkeypatch):
    monkeypatch.setenv('DSH_HOME', str(tmp_path))
    folder = tmp_path / 'profiles/headless'
    folder.mkdir(parents=True)
    ref = 'CC_SWITCH_DSH_TEST'
    monkeypatch.delenv(ref, raising=False)
    spec = {'baseURL': 'https://example.invalid', 'apiKeyEnv': ref, 'models': [{'id': 'relay-model'}]}
    (folder / 'cordis.patch.yml').write_text(json.dumps([{'id': 'llm-pi-ai', 'config': {'providers': {'cc-switch-test': spec}}}]))
    profile = AuthProfile('dsh', options={'temp_dir': str(tmp_path)})
    adapter = DshAdapter(cli_path='dsh.exe')
    assert adapter.login_source(profile) == 'native'
    (tmp_path / '.credentials.yaml').write_text(json.dumps({'version': 1, 'refs': {ref: 'example-secret'}}))
    assert adapter.check_auth(profile).ok and adapter.login_source(profile) == 'ccswitch'
    assert adapter.list_models(profile) == ['relay-model']
    assert adapter._env(profile)[ref] == 'example-secret'
    adapter._build({}, [], None, None, profile)
    try:
        with open(adapter._model_patch, encoding='utf-8') as stream:
            patch = json.load(stream)
        assert patch[-1]['config'] == {'provider': 'cc-switch-test', 'model': 'relay-model'}
        assert 'example-secret' not in json.dumps(patch)
    finally:
        adapter._clear_model_patch()
