import json
import os
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.maintenance import _download_archives, manage_cli
from backend.app.panel import WORKBENCH_TOOLS, READ, SCREENSHOT
from backend.app.panel_mcp import PanelLease, StdioPanelClient
from backend.app.store import WorkbenchStore


def test_stdio_client_and_cli_registrations():
    panel = Mock(tools=WORKBENCH_TOOLS)
    panel.call.return_value = {'title':'Known title'}
    lease = PanelLease(panel)
    try:
        spec = json.loads(lease.path.read_text())['mcpServers']['panel']
        plugin = json.loads(lease.dsh_patch.read_text())[0]['insert'][0]
        assert plugin['config']['command'] == spec['command']
        assert plugin['config']['args'] == spec['args']
        assert spec['env']['PANEL_CAPABILITY'] not in ' '.join(lease.codex_args())
        client = StdioPanelClient(lease)
        try:
            assert {tool['name'] for tool in client.tools} == {tool['name'] for tool in WORKBENCH_TOOLS}
            assert client.call(READ,{}) == {'title':'Known title'}
            panel.call.assert_called_once_with(READ,{})
            panel.call.return_value = {'tab_id':'a'*32, 'mime_type':'image/jpeg', 'data':'/9j/2Q=='}
            reply = client.request('tools/call', {'name':SCREENSHOT})
            assert json.loads(reply['content'][0]['text']) == {'tab_id':'a'*32, 'mime_type':'image/jpeg'}
            assert reply['content'][1] == {'type':'image', 'mimeType':'image/jpeg', 'data':'/9j/2Q=='}
        finally:client.close()
    finally:lease.close()
    assert not lease.path.exists()


def test_registration_persists_and_maintenance_needs_confirmation(tmp_path):
    store=WorkbenchStore(tmp_path/'sessions.db')
    try:
        with TestClient(create_app(store=store,token='local')) as client:
            url='/api/maintenance/dsh/unregister'
            assert client.post(url,json={'confirm':True}).status_code==401
            client.headers.update({'Authorization':'Bearer local'})
            assert client.post(url,json={}).status_code==400
            assert client.post(url,json={'confirm':True}).status_code==200
            assert not store.panel_registered('dsh') and store.panel_registered('qoder')
            assert client.post('/api/maintenance/openai_compat/install',json={'confirm':True}).status_code==400
        other=WorkbenchStore(tmp_path/'sessions.db')
        try:assert not other.panel_registered('dsh')
        finally:other.close()
    finally:store.close()


@pytest.mark.skipif(os.name != 'nt', reason='Windows Explorer command line')
def test_reveal_cli_uses_only_detected_local_binary(tmp_path, monkeypatch):
    binary = tmp_path / 'My CLI' / 'codex.exe'
    binary.parent.mkdir()
    binary.touch()
    monkeypatch.setenv('SystemRoot', str(tmp_path / 'Windows'))
    explorer = Path(os.environ['SystemRoot']) / 'explorer.exe'
    store = WorkbenchStore(tmp_path / 'sessions.db')
    try:
        app = create_app(store=store, token='local')
        with TestClient(app) as client, \
                patch('backend.app.maintenance.inventory', return_value=[{'id': 'codex_cli', 'binary': str(binary)}]), \
                patch('backend.app.maintenance.subprocess.Popen') as popen:
            route = '/api/maintenance/codex_cli/reveal-cli'
            assert client.post(route).status_code == 401
            client.headers.update({'Authorization': 'Bearer local'})
            assert client.post('/api/maintenance/openai_compat/reveal-cli').status_code == 400
            popen.assert_not_called()
            assert client.post(route, json={'path': 'C:/unrelated.exe'}).json() == {'ok': True}
            popen.assert_called_once_with(f'"{explorer}" /select,"{binary}"', executable=str(explorer))
            panel = Mock(ready=True)
            app.state.service.panel = panel
            assert client.post(route).json() == {'ok': True}
            panel.request.assert_called_once_with('maintenance-reveal', '', path=str(binary))
            binary.unlink()
            assert client.post(route).status_code == 400
            assert panel.request.call_count == 1
            assert popen.call_count == 1
    finally:
        store.close()


def test_uninstall_refuses_unowned_directory(tmp_path):
    external=tmp_path/'qoder';external.mkdir();marker=external/'keep';marker.touch()
    with patch('backend.app.maintenance.root',return_value=tmp_path), pytest.raises(ValueError):
        manage_cli('qoder','uninstall')
    assert marker.exists()


@pytest.mark.parametrize('size_source', ['head', 'range', 'unknown'])
def test_download_archives_counts_bytes_and_keeps_lock_integrity(tmp_path, size_source):
    archive = 'https://registry.npmjs.org/cli/-/cli-1.tgz'
    skipped = 'https://registry.npmjs.org/cli-linux/-/cli-linux-1.tgz'
    lockfile = tmp_path / 'package-lock.json'
    lockfile.write_text(json.dumps({'packages': {'': {},
        'node_modules/cli': {'resolved': archive, 'integrity': 'sha512-demo'},
        'node_modules/cli-linux': {'resolved': skipped, 'integrity': 'sha512-linux', 'os': ['linux']},
    }}), encoding='utf-8')
    payload = b'x' * (128 * 1024 + 11)

    def response(url, method='GET', headers=None):
        assert url == archive
        stream = BytesIO(payload if method == 'GET' else b'')
        stream.status = 206 if headers and size_source == 'range' else 200
        stream.headers = {'Content-Length': str(len(payload))} if size_source == 'head' else {}
        if stream.status == 206:
            assert headers == {'Range': 'bytes=0-0'}
            stream.headers['Content-Range'] = f'bytes 0-0/{len(payload)}'
        return stream

    progress = Mock()
    with patch('backend.app.maintenance._registry_archive', side_effect=response):
        _download_archives(tmp_path, progress)
    total = len(payload) if size_source != 'unknown' else None
    assert [call.args for call in progress.call_args_list] == [
        ('downloading', 0, total), ('downloading', 128 * 1024, total), ('downloading', len(payload), total)]
    assert (tmp_path / 'archives' / '0.tgz').read_bytes() == payload
    assert json.loads(lockfile.read_text(encoding='utf-8'))['packages']['node_modules/cli'] == {
        'resolved': 'file:archives/0.tgz', 'integrity': 'sha512-demo'}


def test_install_reports_progress_and_clears_after_completion(tmp_path):
    operation_id = 'a' * 32
    started, finish = Event(), Event()

    def simulate(harness, action, report):
        assert (harness, action) == ('dsh', 'install')
        report('downloading', 25, 100)
        started.set()
        assert finish.wait(5)

    store = WorkbenchStore(tmp_path / 'sessions.db')
    try:
        app = create_app(store=store, token='local')
        with TestClient(app, headers={'Authorization': 'Bearer local'}) as client, patch('backend.app.maintenance.manage_cli', side_effect=simulate):
            result = []
            worker = Thread(target=lambda: result.append(client.post('/api/maintenance/dsh/install', json={'confirm': True, 'operation_id': operation_id})))
            worker.start()
            try:
                assert started.wait(5)
                path = f'/api/maintenance/progress/{operation_id}'
                assert client.get(path).json() == {'progress': {'stage': 'downloading', 'downloaded': 25, 'total': 100}}
            finally:
                finish.set()
                worker.join(5)
            assert result[0].status_code == 200
            assert client.get(path).json() == {'progress': None}
    finally:
        store.close()
