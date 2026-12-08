import asyncio
import base64
import io
import json
from contextlib import closing
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.adapters.base import StreamEvent
from backend.app.attachments import resolve_attachments
from backend.app.main import create_app
from backend.app.panel import (CONSOLE, DIAGNOSTIC_TOOLS, FETCH, INSPECT, LIST, NAVIGATE, NETWORK, PREVIEW,
                               READ, RELOAD, SCREENSHOT, FILL, CLICK, TERMINAL, PanelBridge, PanelSession, preview, preview_local,
                               validate_web_url)
from backend.app.panel_tools import http_panel_stream, panel_stream
from backend.app.store import WorkbenchStore


def test_attachment_image_requires_token_and_matching_session(tmp_path):
    image = tmp_path / 'image.png'
    image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2sAAAAASUVORK5CYII='))
    text = tmp_path / 'notes.txt'
    text.write_text('note', encoding='utf-8')
    refs = resolve_attachments([str(image), str(text)])
    with closing(WorkbenchStore(tmp_path / 'test.db')) as store:
        session = store.create_session(workspace=str(tmp_path), task='test', topology='1-agent',
                                       high_order_mode='hierarchical_gate', level='L1', state='DONE',
                                       attachments=[ref.metadata() for ref in refs])
        client = TestClient(create_app(store=store, token='test-token'))
        prefix = f'/api/sessions/{session}/attachments'
        endpoint = f'{prefix}/{refs[0].id}/image'
        auth = {'Authorization': 'Bearer test-token'}
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint.replace(session, 'other-session'), headers=auth).status_code == 404
        assert client.get(f'{prefix}/{refs[1].id}/image', headers=auth).status_code == 415
        result = client.get(endpoint, headers=auth)
        assert result.status_code == 200 and result.headers['content-type'] == 'image/png'
        assert result.content == image.read_bytes()


def test_file_preview_is_passive_and_scoped(tmp_path):
    (tmp_path/'page.html').write_text('<script>unsafe()</script>')
    assert preview(tmp_path, 'page.html') == {'name':'page.html', 'kind':'editor', 'path':str(tmp_path/'page.html')}
    (tmp_path/'README.md').write_text('# Help\n\n<script>unsafe()</script>\n\n![image](https://example.com/img)')
    document = preview(tmp_path, 'README.md')
    rendered = base64.b64decode(document['data']).decode()
    assert document['kind'] == 'markdown' and '<h1>Help</h1>' in rendered
    assert '<script>' not in rendered and '&lt;script&gt;' in rendered and '<img' not in rendered
    for name in ('../page.html','x.exe','C:\\outside.md','file.txt:stream'):
        with pytest.raises((ValueError,OSError)):preview(tmp_path,name)


def test_pdf_uses_native_browser_content_type(tmp_path):
    path = tmp_path/'document.PDF'
    path.write_bytes(b'%PDF-1.7\n')
    document = preview(tmp_path, path.name)
    assert (document['kind'], document['mime'], document['suffix']) == ('pdf', 'application/pdf', '.pdf')
    assert base64.b64decode(document['data']) == path.read_bytes()
    path.write_bytes(b'<html>not a PDF</html>')
    with pytest.raises(ValueError):
        preview(tmp_path, path.name)


def test_manual_file_accepts_paths_outside_workspace_without_changing_mcp_scope(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    path = tmp_path / '远程说明 1.md'
    path.write_text('# Preview', encoding='utf-8')
    get_workspace = Mock(return_value=workspace)
    for reference in (str(path), f'"{path}"', path.as_uri()):
        file = preview_local(reference, get_workspace)
        assert file['name'] == str(path) and file['kind'] == 'markdown'
    get_workspace.assert_not_called()
    assert preview_local(f'../{path.name}', get_workspace)['name'] == str(path)
    get_workspace.assert_called_once_with()
    for reference in (str(path), f'../{path.name}', path.as_uri()):
        with pytest.raises(ValueError):
            preview(workspace, reference)


def test_missing_conversation_file_has_readable_error(tmp_path):
    with pytest.raises(ValueError, match='找不到文件'):
        preview_local('missing/nested/example.py', lambda: tmp_path)


def test_manual_file_bridge_replaces_only_requested_tab(tmp_path):
    path = tmp_path / 'sample.py'
    path.write_text('pass', encoding='utf-8')
    bridge = object.__new__(PanelBridge)
    bridge.workspace_for_file = Mock(return_value=tmp_path)
    bridge.request = Mock()
    tab = 'a' * 32
    bridge._open_user_file({'sid': '', 'tab_id': tab, 'path': 'sample.py', 'workspace': str(tmp_path)})
    bridge.workspace_for_file.assert_called_once_with('', str(tmp_path))
    bridge.request.assert_called_once_with('user-file', '', tab_id=tab, file={
        'kind': 'editor', 'name': str(path), 'path': str(path)})


def test_manual_address_falls_back_to_https_only_when_local_file_is_missing(tmp_path):
    bridge = object.__new__(PanelBridge)
    bridge.workspace_for_file = Mock(return_value=tmp_path)
    bridge.request = Mock()
    tab = 'a' * 32
    bridge._open_user_file({'sid': '', 'tab_id': tab, 'path': 'example.com/docs',
                            'fallback_url': 'https://example.com/docs'})
    bridge.request.assert_called_once_with('user-file-web', '', tab_id=tab, url='https://example.com/docs')

    path = tmp_path / 'README.md'
    path.write_text('# Local preview', encoding='utf-8')
    bridge.request.reset_mock()
    bridge._open_user_file({'sid': '', 'tab_id': tab, 'path': path.name, 'fallback_url': 'https://README.md'})
    operation, _ = bridge.request.call_args.args
    assert operation == 'user-file'
    assert bridge.request.call_args.kwargs['file']['name'] == str(path)


def test_manual_terminal_uses_requested_working_directory_and_tab(tmp_path):
    bridge = object.__new__(PanelBridge)
    bridge.workspace_for_file = Mock(return_value=tmp_path)
    bridge.request = Mock()
    tab = 'b' * 32
    bridge._open_user_terminal({'sid': '', 'tab_id': tab, 'workspace': str(tmp_path)})
    bridge.workspace_for_file.assert_called_once_with('', str(tmp_path))
    bridge.request.assert_called_once_with('user-terminal', '', tab_id=tab, workspace=str(tmp_path.resolve()))


def test_terminal_mcp_is_workspace_scoped_and_rejects_arbitrary_commands(tmp_path):
    bridge = Mock()
    panel = PanelSession(bridge, 'session', None, tmp_path, unified=True)
    web_only = PanelSession(bridge, 'session', None, tmp_path, unified=True, web_only=True)
    assert TERMINAL not in {tool['name'] for tool in web_only.tools}
    with patch('backend.app.panel.subprocess.run') as run, patch('backend.app.panel.shutil.which', return_value='/bin/git'):
        run.return_value = Mock(stdout=b'a' * 17000, stderr=b'', returncode=0)
        result = panel.call(TERMINAL, {'command': 'git_tracked_files'})
        assert result['exit_code'] == 0 and result['truncated'] and len(result['stdout']) == 16000
        assert run.call_args.args[0][-2:] == ['ls-files', '--cached']
        assert run.call_args.kwargs['cwd'] == tmp_path.resolve()
        for target, args in ((panel, {'command': 'git log; exit'}), (panel, {'command': 'git_log', 'cwd': '..'}),
                             (web_only, {'command': 'git_log'})):
            with pytest.raises(ValueError):
                target.call(TERMINAL, args)
        run.assert_called_once()
    bridge.request.assert_not_called()


def test_unified_agents_share_web_tabs(tmp_path):
    bridge = Mock()
    left = PanelSession(bridge, 'session', None, tmp_path, unified=True)
    right = PanelSession(bridge, 'session', None, tmp_path, unified=True)
    from backend.app.panel import ELEMENT_ACTIONS, EXTRA_TOOLS, TASK_RUN, TASK_RESULT
    assert {tool['name'] for tool in left.tools} == {NAVIGATE, FETCH, READ, LIST, PREVIEW, TERMINAL, TASK_RUN, TASK_RESULT,'workbench_preview_service', *ELEMENT_ACTIONS, *DIAGNOSTIC_TOOLS, *EXTRA_TOOLS}
    left.call(NAVIGATE, {'url':'http://127.0.0.1:3000/'})
    bridge.request.assert_called_once_with('open', 'session', url='http://127.0.0.1:3000/')
    right.call(LIST, {})
    bridge.request.assert_called_with('tabs', 'session')
    right.call(READ, {'tab_id':'a'*32})
    bridge.request.assert_called_with('read', 'session', tab_id='a'*32)
    right.call(READ, {})
    bridge.request.assert_called_with('read', 'session')
    with pytest.raises(ValueError):
        right.call(READ, {'tab_id':'../other-session'})


@pytest.mark.parametrize('name, op, args', [
    (INSPECT, 'inspect', {'selector':'#heading', 'limit':1}),
    (CONSOLE, 'console', {'level':'warn'}),
    (NETWORK, 'network', {'errors_only':True}),
    (SCREENSHOT, 'screenshot', {}),
    (RELOAD, 'reload', {}),
])
def test_diagnostics_route_only_to_the_explicit_session_and_tab(name, op, args, tmp_path):
    bridge = Mock()
    session = PanelSession(bridge, 'session', None, tmp_path, unified=True)
    assert session.call(name, {'tab_id':'f'*32, **args}) == bridge.request.return_value
    bridge.request.assert_called_once_with(op, 'session', tab_id='f'*32, **args)


def test_shared_panel_routes_fill_and_click_independently_to_the_specified_tab(tmp_path):
    bridge = Mock()
    panel = PanelSession(bridge, 'session', None, tmp_path, unified=True, web_only=True)
    tab = 'f' * 32
    url = 'https://example.com/'
    panel.call(NAVIGATE, {'url': url, 'tab_id': tab})
    bridge.request.assert_called_once_with('open', 'session', tab_id=tab, url=url)
    bridge.request.reset_mock()
    args = {'tab_id': tab, 'selector': '#kw', 'value': '北京时间'}
    click = {'tab_id': tab, 'selector': '#submit'}
    for name, op, valid in ((FILL, 'fill', args), (FILL, 'fill', {**args, 'value': ''}), (CLICK, 'click', click)):
        assert panel.call(name, valid) == bridge.request.return_value
        bridge.request.assert_called_once_with(op, 'session', **valid)
        bridge.request.reset_mock()
    schemas = {tool['name']: tool['inputSchema'] for tool in panel.tools}
    assert set(schemas[FILL]['required']) == {'tab_id','value'}
    assert set(schemas[CLICK]['required']) == {'tab_id'}
    for name, invalid in ((NAVIGATE, {'url': url, 'tab_id': '../other'}),
                          (FILL, {'selector': '#kw', 'value': '北京时间'}),
                          (FILL, {'tab_id': tab, 'selector': '#kw'}),
                          (FILL, {**args, 'value': 1}), (FILL, {**args, 'value': 'x'*4097}),
                          (FILL, {**args, 'selector': ''}), (FILL, {**args, 'script': 'unexpected'}),
                          (CLICK, {'selector': '#submit'}), (CLICK, {**click, 'tab_id': '../other'}),
                          (CLICK, {**click, 'selector': ' '}), (CLICK, {**click, 'value': 'unexpected'})):
        with pytest.raises(ValueError):
            panel.call(name, invalid)
    bridge.request.assert_not_called()


@pytest.mark.parametrize('name, args', [
    (INSPECT, {'limit':True}), (INSPECT, {'limit':51}), (INSPECT, {'selector':' '}),
    (INSPECT, {'selector':'a'*257}), (INSPECT, {'script':'x'}),
    (CONSOLE, {'level':'verbose'}), (NETWORK, {'errors_only':1}),
    (SCREENSHOT, {'path':'outside.jpg'}), (RELOAD, {'tab_id':'../session'}),
])
def test_diagnostics_reject_invalid_arguments_without_touching_the_host(name, args, tmp_path):
    bridge = Mock()
    with pytest.raises(ValueError):
        PanelSession(bridge, 'session', None, tmp_path, unified=True).call(name, args)
    bridge.request.assert_not_called()


def test_background_fetch_never_calls_the_desktop_bridge(tmp_path):
    bridge = Mock()
    session = PanelSession(bridge, 'session', None, tmp_path, unified=True, web_only=True)
    url = 'https://s.search.bilibili.com/main/hotword'
    with patch('backend.app.panel.fetch_public', return_value={'text': '{}'}) as fetch:
        assert session.call(FETCH, {'url': url}) == {'text': '{}'}
        for args in ({'url': url, 'headers': {}}, {'url': 'file:///C:/secret'}, {'url': 'https://user:pass@example.com'}):
            with pytest.raises(ValueError):
                session.call(FETCH, args)
        fetch.assert_called_once_with(url, validate_web_url)
    bridge.request.assert_not_called()


def test_legacy_panels_do_not_gain_diagnostics(tmp_path):
    bridge = Mock()
    with pytest.raises(ValueError):
        PanelSession(bridge, 'session', 'https://example.com', tmp_path).call(NETWORK, {})
    bridge.request.assert_not_called()


@pytest.mark.parametrize('url', ['file:///C:/x', 'data:text/html,x', 'javascript:1', 'https://a:b@example.com',
                                 'http://example.com:70000', 'https://example.com\\bad', 'http://example.com:0'])
def test_unified_browser_blocks_non_web_targets(url):
    with pytest.raises(ValueError):
        validate_web_url(url)


def test_shared_site_and_preview_receipt(tmp_path):
    bridge = Mock();session = PanelSession(bridge,'id','https://example.com',tmp_path)
    with pytest.raises(ValueError):session.call(NAVIGATE,{'url':'https://other.example'})
    bridge.request.assert_not_called()
    session.call(READ,{});bridge.request.assert_called_once_with('read','id',site='https://example.com')
    (tmp_path/'README.md').write_text('hello');bridge.request.return_value={'displayed':True,'path':'README.md'}
    assert session.call(PREVIEW,{'path':'README.md'}) == bridge.request.return_value


def test_chat_browser_grant_does_not_allow_files_or_other_sites(tmp_path):
    bridge = Mock()
    session = PanelSession(bridge, 'chat', 'https://www.bilibili.com', tmp_path, web_only=True)
    assert {tool['name'] for tool in session.tools} == {NAVIGATE, READ}
    for name, args in [(PREVIEW, {'path':'README.md'}), (NAVIGATE, {'url':'https://example.org'})]:
        with pytest.raises(ValueError):session.call(name, args)
    bridge.request.assert_not_called()
    session.call(NAVIGATE, {'url':'https://www.bilibili.com/'})
    bridge.request.assert_called_once_with('open','chat',url='https://www.bilibili.com/',site='https://www.bilibili.com')


def test_on_demand_lists_tools_without_opening_page(tmp_path):
    bridge = Mock()
    session = PanelSession(bridge, 'chat', None, tmp_path, web_only=True, on_demand=True)
    assert {tool['name'] for tool in session.tools} == {NAVIGATE, READ}
    for name, args in [(NAVIGATE, {'url':'file:///c:/secret'}), (PREVIEW, {'path':'README.md'})]:
        with pytest.raises(ValueError):session.call(name, args)
    bridge.request.assert_not_called()
    session.call(NAVIGATE, {'url':'https://www.bilibili.com/'})
    bridge.request.assert_called_once_with('open','chat',url='https://www.bilibili.com/',site='https://www.bilibili.com')


def test_cli_panel_uses_complete_action_and_returns_evidence():
    class Adapter:
        async def stream_turn(self, question, **options):
            if '实际工具结果（数据' in question:
                assert 'Observed title' in question
                yield StreamEvent.message('Observed title')
            else:
                yield StreamEvent.message(json.dumps({'panel_tool':READ,'arguments':{}}))
    panel = Mock(site='https://example.com');panel.call.return_value={'title':'Observed title'}
    async def run():
        stream = panel_stream(Adapter(), panel, 'read')
        started = await anext(stream)
        panel.call.assert_not_called()
        return [started, *[event async for event in stream]]
    events = asyncio.run(run())
    assert [event.kind for event in events] == ['tool_call', 'tool_call', 'message']
    assert [event.payload['phase'] for event in events[:2]] == ['item.started', 'item.completed']
    assert events[0].payload['tool_use_id'] == events[1].payload['tool_use_id']
    panel.call.assert_called_once_with(READ,{})


@pytest.mark.parametrize('wire',['chat','responses'])
def test_http_functions_round_trip(wire):
    panel=Mock(tools=[*PanelSession.tools, {'name':SCREENSHOT}]);panel.call.return_value={'title':'Observed title'}
    adapter=Mock(_aborted=False)
    if wire=='chat':
        replies=[{'choices':[{'message':{'role':'assistant','tool_calls':[{'id':'test','type':'function','function':{'name':READ,'arguments':'{}'}}]}}]}, {'choices':[{'message':{'content':'Observed title'}}]}]; body={'messages':[]}
    else:
        replies=[{'output':[{'type':'function_call','call_id':'test','name':READ,'arguments':'{}'}]}, {'output':[{'type':'message','content':[{'type':'output_text','text':'Observed title'}]}]}]; body={'input':[]}
    adapter._request.side_effect=[io.BytesIO(json.dumps(reply).encode()) for reply in replies]
    async def run():return [event async for event in http_panel_stream(adapter,panel,wire,'base','key','/',body)]
    events=asyncio.run(run());panel.call.assert_called_once_with(READ,{})
    assert [event.payload['status'] for event in events[:2]] == ['inProgress', 'completed']
    assert events[0].payload['tool_use_id'] == events[1].payload['tool_use_id']
    assert events[-1].payload['text']=='Observed title'
    assert 'Observed title' in json.dumps(adapter._request.call_args.args[-1])
    assert SCREENSHOT not in json.dumps(adapter._request.call_args.args[-1]['tools'])
