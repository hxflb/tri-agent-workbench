"""Loopback API auth, session orchestration and SQLite persistence tests."""
import asyncio
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app.adapters.base import EventKind, StreamEvent
from backend.app.attachments import AttachmentError, clipboard_attachment_paths, resolve_attachments
from backend.app.auth import AuthManager
from backend.app.main import _edge_workbench_profile, _open_app, _wait_for_window_close, _window_arguments, create_app
from backend.app.orchestrator.state_machine import State
from backend.app.runtime import RuntimeManager
from backend.app.sessions import (DEFAULT_ORCHESTRATION_LIMITS, ORCHESTRATION_LIMIT_BOUNDS,
                                  SessionConflict, SessionController, SessionService, parse_orchestration_limits)
from backend.app.store import WorkbenchStore


class ScriptedAdapter:
    metadata = SimpleNamespace(supports_file_references=True, supports_resume=True,
                               reasoning_efforts=('low', 'high'), default_reasoning_effort='low')

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.aborted = False
        self.calls = []
        self.profiles = []

    def list_models(self, profile):
        self.profiles.append(profile)
        return ['auto', 'Fast', 'codex-auto-review', 'Kimi-K2.8-Preview',
                'Qwen3.8-Max', 'Qwen4-Max', 'model-a', 'model-a', 'model-b',
                'gpt-6-luna', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-5.6-terra',
                'Step-5', 'GLM-5.4', 'GLM-5.3']

    async def stream_turn(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if not self.outputs:
            yield StreamEvent.error('missing scripted output')
            return
        yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': f'native-{id(self)}'})
        output = self.outputs.pop(0)
        yield StreamEvent.message(output(prompt) if callable(output) else output)
        yield StreamEvent(EventKind.USAGE, {'usage': {'input_tokens': 1, 'output_tokens': 1}})

    def abort(self):
        self.aborted = True


def approved_response(answer):
    def respond(prompt):
        receipts = re.findall(r'"review_id": "([a-f0-9]{32})"', prompt)
        return json.dumps({'action': 'respond', 'answer': answer, 'reviews': [
            {'review_id': receipt, 'verdict': 'approved', 'evaluation': '已核对'} for receipt in receipts
        ]}, ensure_ascii=False)
    return respond


def native_runtime(slot):
    return {'slot': slot, 'harness_id': 'codex_cli',
            'route': {'route_id': f'{slot}-route', 'kind': 'native', 'auth_mode': 'account'}}


class WorkbenchWindowTest(unittest.TestCase):
    def test_window_is_centered_and_scaled_to_fit_the_work_area(self):
        for area, expected in (
            ((0, 0, 2048, 1104), ['--window-size=1440,900', '--window-position=304,102']),
            ((0, 0, 1280, 760), ['--window-size=1119,699', '--window-position=80,30']),
            ((40, 20, 2088, 1124), ['--window-size=1440,900', '--window-position=344,122']),
            (None, ['--window-size=1440,900']),
        ):
            with self.subTest(area=area), mock.patch('backend.app.main._windows_work_area', return_value=area):
                self.assertEqual(_window_arguments(), expected)

    def test_edge_launch_uses_a_workbench_only_profile(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict('os.environ', {'LOCALAPPDATA': root}):
            profile = _edge_workbench_profile()
            preferences = profile / 'Default' / 'Preferences'
            configured = json.loads(preferences.read_text(encoding='utf-8'))
            self.assertFalse(configured['browser']['enable_text_prediction_v2'])
            self.assertFalse(configured['edge']['compose_inline_enabled'])
            self.assertFalse(configured['edge_quick_search']['show_mini_menu'])
            self.assertFalse(configured['edge_mouse_gesture']['enabled'])
            self.assertFalse(configured['edge_mouse_gesture']['circle_to_copilot_in_web_page_enabled'])
            configured['edge'].update(compose_inline_enabled=True, unrelated_value='keep')
            preferences.write_text(json.dumps(configured), encoding='utf-8')
            edge = Path(root) / 'msedge.exe'
            edge.touch()
            with (mock.patch('backend.app.main.shutil.which', side_effect=lambda name: str(edge) if name == 'msedge.exe' else None),
                  mock.patch('backend.app.main._windows_work_area', return_value=(0, 0, 2048, 1104)),
                  mock.patch('backend.app.main.subprocess.Popen') as launch):
                self.assertTrue(_open_app('http://127.0.0.1:8765/'))
                self.assertIn(f'--user-data-dir={profile}', launch.call_args.args[0])
                self.assertIn('--disable-extensions', launch.call_args.args[0])
                self.assertIn('--disable-component-extensions-with-background-pages', launch.call_args.args[0])
                self.assertIn('--window-size=1440,900', launch.call_args.args[0])
                self.assertIn('--window-position=304,102', launch.call_args.args[0])
            restored = json.loads(preferences.read_text(encoding='utf-8'))
            self.assertFalse(restored['edge']['compose_inline_enabled'])
            self.assertEqual(restored['edge']['unrelated_value'], 'keep')

    def test_chrome_fallback_also_uses_an_isolated_profile_without_extensions(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict('os.environ', {
                'LOCALAPPDATA': root, 'ProgramFiles': root, 'ProgramFiles(x86)': root}):
            chrome = Path(root) / 'chrome.exe'
            chrome.touch()
            with (mock.patch('backend.app.main.shutil.which', side_effect=lambda name: str(chrome) if name == 'chrome.exe' else None),
                  mock.patch('backend.app.main.subprocess.Popen') as launch):
                self.assertTrue(_open_app('http://127.0.0.1:8765/'))
            self.assertIn(f'--user-data-dir={Path(root) / "TriAgentWorkbench" / "chrome-profile"}', launch.call_args.args[0])
            self.assertIn('--disable-extensions', launch.call_args.args[0])


class WorkbenchWindowLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_waits_for_startup_then_closes_when_last_window_disappears(self):
        browser = mock.Mock(pid=42)
        browser.poll.return_value = None
        with mock.patch('backend.app.main._app_windows', side_effect=[set(), {1, 2}, {2}, set()]) as windows:
            self.assertTrue(await _wait_for_window_close(browser, interval=0))
        self.assertEqual(windows.call_args_list, [mock.call(42)] * 4)

    async def test_browser_exit_before_window_is_a_launch_failure(self):
        browser = mock.Mock()
        browser.poll.return_value = 0
        self.assertFalse(await _wait_for_window_close(browser))

    async def test_running_browser_without_window_times_out(self):
        browser = mock.Mock()
        browser.poll.return_value = None
        with mock.patch('backend.app.main._app_windows', return_value=set()):
            self.assertFalse(await _wait_for_window_close(browser, startup_timeout=0))


class StoreTest(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            limits = {'max_orchestration_rounds': 12, 'max_tasks_per_round': 6,
                      'max_parallel_tasks': 3, 'max_dispatches': 48, 'max_discussion_rounds': 5}
            sid = store.create_session(workspace=root, task='task', topology='2-agent',
                                       high_order_mode='hierarchical_gate', level='L1', state='IDLE',
                                       orchestration_limits=limits,
                                       runtime_snapshot={'runtimes': [{'slot': 'Top', 'persona': '原配置'}]})
            store.append_event(sid, 'Low', 'message', {'text': '你好'})
            store.update_session(sid, state='DONE', result='你好')
            store.save_usage(sid, [{'provider_id': 'p', 'harness_id': 'h', 'slot': 'Low',
                                    'worker_id': '', 'calls': 1, 'input_tokens': 2}])
            self.assertEqual(store.get_session(sid)['state'], 'DONE')
            self.assertEqual(store.get_session(sid)['orchestration_limits'], limits)
            self.assertEqual(store.list_sessions()[0]['orchestration_limits'], limits)
            self.assertEqual(store.runtime_snapshot(sid)['runtimes'][0]['persona'], '原配置')
            self.assertNotIn('runtime_snapshot_json', store.get_session(sid))
            self.assertNotIn('orchestration_limits_json', store.get_session(sid))
            self.assertEqual(store.events(sid)[0]['payload']['text'], '你好')
            self.assertEqual(store.usage(sid)[0]['input_tokens'], 2)
            self.assertEqual(len(store.list_sessions()), 1)
            store.close()

    def test_slot_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'db.sqlite'
            store = WorkbenchStore(path)
            runtimes = {slot: {'slot': slot, 'harness_id': 'codex_cli', 'persona': f'角色 {slot}'}
                        for slot in ('Top', 'Mid', 'Low')}
            store.save_slot_runtimes(runtimes)
            self.assertEqual(store.slot_runtimes(), runtimes)
            store.close()
            reopened = WorkbenchStore(path)
            self.assertEqual(reopened.slot_runtimes(), runtimes)
            reopened.close()

    def test_controller_websocket_event_contains_the_native_delta(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            sid = store.create_session(workspace=root, task='task', topology='2-agent',
                                       high_order_mode='hierarchical_gate', level='L1', state='IDLE')
            controller = SessionController(sid, SimpleNamespace(state='ORCHESTRATE'), store)
            queue = asyncio.Queue()
            controller.subscribers.add(queue)
            controller.emit('Top', StreamEvent(EventKind.THOUGHT, {'text': '增量', 'delta': True}))
            message = queue.get_nowait()
            self.assertEqual(message['type'], 'event')
            self.assertEqual(message['session_id'], sid)
            self.assertEqual(message['slot'], 'Top')
            self.assertEqual(message['kind'], EventKind.THOUGHT)
            self.assertEqual(message['payload'], {'text': '增量', 'delta': True})
            self.assertIsInstance(message['seq'], int)
            store.close()

    def test_legacy_schema_migrates_and_defaults_missing_limits(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'legacy.sqlite'
            db = sqlite3.connect(path)
            db.execute("""CREATE TABLE sessions (
                id TEXT PRIMARY KEY, workspace TEXT NOT NULL, task TEXT NOT NULL,
                topology TEXT NOT NULL, high_order_mode TEXT NOT NULL, level TEXT NOT NULL,
                state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("""INSERT INTO sessions
                (id, workspace, task, topology, high_order_mode, level, state, created_at, updated_at)
                VALUES ('legacy', ?, '旧任务', '2-agent', 'hierarchical_gate', 'L1', 'DONE', 'now', 'now')""",
                       (root,))
            db.commit()
            db.close()
            store = WorkbenchStore(path)
            columns = {row[1] for row in store.db.execute('PRAGMA table_info(sessions)')}
            self.assertIn('orchestration_limits_json', columns)
            self.assertIn('runtime_snapshot_json', columns)
            self.assertIsNone(store.get_session('legacy')['archived_at'])
            self.assertEqual(store.get_session('legacy')['orchestration_limits'], DEFAULT_ORCHESTRATION_LIMITS)
            self.assertEqual(store.list_sessions()[0]['orchestration_limits'], DEFAULT_ORCHESTRATION_LIMITS)
            sid = store.create_session(workspace=root, task='默认任务', topology='2-agent',
                                       high_order_mode='hierarchical_gate', level='L1', state='IDLE')
            self.assertEqual(store.get_session(sid)['orchestration_limits'], DEFAULT_ORCHESTRATION_LIMITS)
            store.close()


class OrchestrationLimitTest(unittest.TestCase):
    def test_defaults_and_bounds(self):
        self.assertEqual(parse_orchestration_limits(None), DEFAULT_ORCHESTRATION_LIMITS)
        self.assertEqual(DEFAULT_ORCHESTRATION_LIMITS, {
            'max_orchestration_rounds': 8, 'max_tasks_per_round': 8,
            'max_parallel_tasks': 4, 'max_dispatches': 32, 'max_discussion_rounds': 3,
        })
        for name, (minimum, maximum) in ORCHESTRATION_LIMIT_BOUNDS.items():
            with self.subTest(name=name, value=minimum):
                self.assertEqual(parse_orchestration_limits({name: minimum})[name], minimum)
            with self.subTest(name=name, value=maximum):
                self.assertEqual(parse_orchestration_limits({name: maximum})[name], maximum)
            for value in (minimum - 1, maximum + 1):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    parse_orchestration_limits({name: value})

    def test_invalid_values_fail_before_composition_or_session_creation(self):
        invalid = [0, True, 1.5, '4', 33]
        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            compositions = []
            manager = RuntimeManager(harness_factories={
                'codex_cli': lambda: compositions.append(1) or ScriptedAdapter(['不应执行'])},
                home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            request = {'workspace': root, 'task': '非法护栏', 'topology': '2-agent',
                       'level': 'L1', 'runtimes': [native_runtime('Top'), native_runtime('Low')]}
            for value in invalid:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    service.create({**request, 'orchestration_limits': {'max_parallel_tasks': value}})
            for value in ({'unknown': 1}, [], 'default'):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    service.create({**request, 'orchestration_limits': value})
            self.assertEqual(compositions, [])
            self.assertEqual(store.list_sessions(), [])
            store.close()


class AttachmentClipboardTest(unittest.TestCase):
    @mock.patch('backend.app.attachments.subprocess.run')
    def test_windows_file_drop_list_is_decoded_without_shell_or_content_reads(self, run):
        paths = ['D:\\references\\需求 说明.txt', 'D:\\references\\data.bin']
        run.return_value = SimpleNamespace(stdout=json.dumps(paths, ensure_ascii=False))
        self.assertEqual(clipboard_attachment_paths(), paths)
        command = run.call_args.args[0]
        self.assertEqual(command[:5], ['powershell.exe', '-NoProfile', '-NonInteractive', '-STA', '-Command'])
        self.assertIn('[System.Windows.Forms.Clipboard]::GetFileDropList()', command[-1])
        self.assertIn('[string[]]', command[-1])
        self.assertNotIn('shell', run.call_args.kwargs)
        run.return_value = SimpleNamespace(stdout='')
        self.assertEqual(clipboard_attachment_paths(), [])


class ApiTest(unittest.TestCase):
    def test_history_pages_keep_complete_rounds_and_match_full_snapshot(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            options = dict(workspace=root, task='test', topology='1-agent', high_order_mode='hierarchical_gate', level='L1', state='DONE')
            session_id = store.create_session(**options)
            other_id = store.create_session(**options)
            store.append_event(session_id, 'Top', 'message', {'text': 'initial reply'})
            boundaries = []
            for index in range(11):
                boundaries.append(store.append_event(session_id, 'User', 'user_message', {'text': str(index)}))
                store.append_event(other_id, 'User', 'user_message', {'text': 'not part of this session'})
                for _ in range(40):
                    store.append_event(session_id, 'Top', 'thought', {'text': 'thinking'})
                store.append_event(session_id, 'Top', 'message', {'text': 'reply'})
            route = f'/api/sessions/{session_id}'
            with TestClient(create_app(store=store, token='test'), headers={'Authorization': 'Bearer test'}) as client:
                full = client.get(route).json()
                self.assertNotIn('history_before', full)
                short_route = f'/api/sessions/{other_id}'
                short = client.get(short_route, params={'recent': True}).json()
                self.assertIsNone(short['history_before'])
                self.assertEqual(short['events'], client.get(short_route).json()['events'])
                recent = client.get(route, params={'recent': True}).json()
                self.assertEqual((recent['history_before'], len(recent['events'])), (boundaries[7], 168))
                middle = client.get(f'{route}/history', params={'before': recent['history_before']}).json()
                self.assertEqual((middle['history_before'], len(middle['events'])), (boundaries[3], 168))
                oldest = client.get(f'{route}/history', params={'before': middle['history_before']}).json()
                self.assertIsNone(oldest['history_before'])
                self.assertEqual(oldest['events'] + middle['events'] + recent['events'], full['events'])
                self.assertEqual(client.get(f'{route}/history', params={'before': 2**63}).status_code, 422)
                self.assertEqual(client.get(f'/api/sessions/missing/history', params={'before': 1}).status_code, 404)
                large_id = store.create_session(**options)
                store.append_event(large_id, 'Top', 'message', {'text': '甲' * 180000})
                last_boundary = store.append_event(large_id, 'User', 'user_message', {'text': 'follow-up'})
                store.append_event(large_id, 'Top', 'message', {'text': 'reply'})
                large = client.get(f'/api/sessions/{large_id}', params={'recent': True}).json()
                self.assertEqual((large['history_before'], len(large['events'])), (last_boundary, 2))

    def test_conversation_file_check_validates_without_opening_the_panel(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            workspace = Path(root) / 'workspace'
            workspace.mkdir()
            (workspace / '.runtime').mkdir()
            (workspace / 'developer' / 'artifacts').mkdir(parents=True)
            readme = workspace / 'README.md'
            readme.write_text('not returned', encoding='utf-8')
            (Path(root) / 'other.md').touch()
            session = store.create_session(workspace=str(workspace), task='test', topology='1-agent',
                high_order_mode='hierarchical_gate', level='L1', state='DONE')
            app = create_app(store=store, token='test')
            route = '/api/panel/conversation-file/check'
            headers = {'Authorization': 'Bearer test'}
            paths = ['.runtime', 'developer/artifacts', 'not-here.md', 'other.md', 'README.md', str(readme),
                     readme.as_uri(), 'README.md', r'\\invalid-host\share\fake.txt', 'file://invalid-host/share/fake.txt']
            with TestClient(app) as client:
                body = {'session_id': session, 'workspace': root, 'paths': paths}
                self.assertEqual(client.post(route, json=body).status_code, 401)
                response = client.post(route, headers=headers, json=body)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {'available': ['README.md', str(readme), readme.as_uri()]})
                draft = {'workspace': str(Path(root) / 'missing'), 'paths': ['README.md']}
                self.assertEqual(client.post(route, headers=headers, json=draft).json(), {'available': []})
                self.assertFalse(Path(draft['workspace']).exists())
                self.assertEqual(client.post(route, headers=headers, json={'paths': ['README.md'] * 65}).status_code, 400)

    def test_conversation_file_operations_use_draft_paths_or_session_attachment_ids(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            path = Path(root) / '待发送 附件.txt'
            path.write_text('example', encoding='utf-8')
            attachment = {'id': 'test-attachment', 'name': path.name, 'media_type': 'text/plain', 'size': 7, 'internal_path': str(path)}
            options = dict(workspace=root, task='test', topology='1-agent', high_order_mode='hierarchical_gate', level='L1', state='DONE')
            owner = store.create_session(**options, attachments=[attachment])
            other = store.create_session(**options)
            app = create_app(store=store, token='test')
            panel = app.state.service.panel = mock.Mock(ready=True)
            panel.request.return_value = True
            route = '/api/panel/conversation-file'
            headers = {'Authorization': 'Bearer test'}
            with TestClient(app) as client:
                response = client.post(route, headers=headers, json={'path': path.name, 'workspace': root, 'action': 'open'})
                self.assertEqual(response.status_code, 200, response.text)
                panel.request.assert_called_once_with('conversation-file', '', file={'name': str(path), 'kind': 'editor', 'path': str(path)})
                panel.request.reset_mock()
                response = client.post(route, headers=headers, json={'session_id': other, 'attachment_id': attachment['id'], 'action': 'open'})
                self.assertEqual(response.status_code, 400, response.text)
                panel.request.assert_not_called()
                response = client.post(route, headers=headers, json={'session_id': owner, 'attachment_id': attachment['id'], 'action': 'reveal'})
                self.assertEqual(response.status_code, 200, response.text)
                panel.request.assert_called_once_with('conversation-reveal', owner, path=str(path))
                self.assertNotIn('internal_path', store.attachments(owner)[0])
                binary = Path(root) / 'archive.zip'
                binary.write_bytes(b'\x00\x01')
                response = client.post(route, headers=headers, json={'path': str(binary), 'action': 'open'})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(panel.request.call_args.kwargs['file']['kind'], 'reference')

    def test_model_usage_groups_shared_route_and_reads_the_historical_model(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'test.db')) as store:
            snapshot = {'runtimes': [{'slot': 'Top', 'model_config': {'model': 'alpha'}}]}
            session = store.create_session(workspace=root, task='usage', topology='1-agent',
                high_order_mode='hierarchical_gate', level='L1', state='DONE', runtime_snapshot=snapshot)
            store.append_event(session, 'Top', 'usage', {'provider_id': 'relay.test', 'input_tokens': 2, 'output_tokens': 3})
            store.replace_slot_runtime(session, snapshot, 'Top', {'slot': 'Top', 'model_config': {'model': 'beta'}})
            store.append_event(session, 'Top', 'usage', {'provider_id': 'relay.test', 'model_id': 'beta', 'total_tokens': 8})
            store.append_event(session, 'Top', 'usage', {'model_override': 'alpha', 'total_tokens': 6})
            store.append_event(session, 'Top', 'usage', {'model_id': '', 'credits': 0.4})
            archived = store.create_session(workspace=root, task='archive', topology='1-agent',
                high_order_mode='hierarchical_gate', level='L1', state='DONE')
            store.append_event(archived, 'Top', 'usage', {'model_id': 'beta', 'total_tokens': 3})
            store.set_session_archived(archived, True)
            with TestClient(create_app(store=store, token='test')) as client:
                headers = {'Authorization': 'Bearer test'}
                response = client.get('/api/usage', params={'group_by': 'model'}, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                models = {record['model_id']: record for record in response.json()['models']}
                self.assertEqual(list(models), ['alpha', 'beta', ''])
                self.assertEqual(models['alpha']['total_tokens'], 11)
                self.assertEqual(models['beta']['total_tokens'], 11)
                self.assertIsNone(models['']['total_tokens'])
                self.assertEqual(models['']['credits'], 0.4)
                response = client.get('/api/usage', params={'group_by': 'model', 'session_id': session}, headers=headers)
                self.assertEqual(response.json()['models'][1]['total_tokens'], 8)

    def test_usage_drilldown_matches_provider_model_date_session_and_cursor(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'test.db')) as store:
            def new_session():
                return store.create_session(workspace=root, task='usage', topology='1-agent',
                    high_order_mode='hierarchical_gate', level='L1', state='DONE', runtime_snapshot={
                        'runtimes': [{'slot': 'Top', 'model_config': {'model': 'alpha'}, 'route': {'provider_id': 'relay'}}]})
            session, other = new_session(), new_session()
            def append(owner, timestamp, **payload):
                return store.append_event(owner, 'Top', 'usage', payload, created_at=timestamp)
            old = '2026-12-06T00:00:00+00:00'
            recent = '2026-12-07T00:00:00+00:00'
            append(session, old, total_tokens=100)
            first = append(session, recent, total_tokens=5)
            second = append(session, recent, provider_id='relay', model_id='alpha', total_tokens=6)
            append(session, recent, provider_id='other', model_id='alpha', total_tokens=100)
            append(session, recent, provider_id='relay', model_id='beta', total_tokens=8)
            append(other, recent, provider_id='relay', model_id='alpha', total_tokens=100)
            with TestClient(create_app(store=store, token='test')) as client:
                headers = {'Authorization': 'Bearer test'}
                scope = {'session_id': session, 'since': recent}
                providers = client.get('/api/usage', params=scope, headers=headers).json()['providers']
                self.assertEqual({record['provider_id']: record['total_tokens'] for record in providers}, {'other': 100, 'relay': 19})
                models = client.get('/api/usage', params={**scope, 'group_by': 'model', 'provider_id': 'relay'}, headers=headers).json()['models']
                self.assertEqual({record['model_id']: record['total_tokens'] for record in models}, {'alpha': 11, 'beta': 8})
                detail = {**scope, 'group_by': 'record', 'provider_id': 'relay', 'model_id': 'alpha', 'limit': 1}
                page = client.get('/api/usage', params=detail, headers=headers).json()
                self.assertEqual([(record['seq'], record['total_tokens']) for record in page['records']], [(second, 6)])
                self.assertEqual(page['next_before'], second)
                page = client.get('/api/usage', params={**detail, 'before': second}, headers=headers).json()
                self.assertEqual([(record['seq'], record['total_tokens']) for record in page['records']], [(first, 5)])
                self.assertIsNone(page['next_before'])
                self.assertEqual(client.get('/api/usage', params={'group_by': 'record'}, headers=headers).status_code, 400)

    def test_provider_usage_filters_events_inclusive_and_preserves_historical_routes(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'test.db')) as store:
            snapshot = {'runtimes': [{'slot': 'Top', 'route': {'provider_id': 'provider-a'}}]}
            session = store.create_session(workspace=root, task='usage', topology='1-agent',
                high_order_mode='hierarchical_gate', level='L1', state='DONE', runtime_snapshot=snapshot)
            store.append_event(session, 'Top', 'usage', {'total_tokens': 99}, created_at='2026-12-06T23:59:59.999999+00:00')
            store.append_event(session, 'Top', 'usage', {'usage': {'inputTokens': 5, 'outputTokens': 2,
                'cachedInputTokens': 3, 'totalTokens': 7}}, created_at='2026-12-07T00:00:00+00:00')
            store.replace_slot_runtime(session, snapshot, 'Top', {'slot': 'Top', 'route': {'provider_id': 'provider-b'}})
            store.append_event(session, 'Top', 'usage', {'input_tokens': 100, 'output_tokens': 8,
                'provider_id': 'provider-a'}, created_at='2026-12-07T00:03:00+00:00')
            store.append_event(session, 'Top', 'usage', {'credits': 0.4}, created_at='2026-12-07T00:04:00+00:00')
            archived = store.create_session(workspace=root, task='archive', topology='1-agent',
                high_order_mode='hierarchical_gate', level='L1', state='DONE')
            store.append_event(archived, 'Top', 'usage', {'provider_id': 'provider-a', 'total_tokens': 4},
                created_at='2026-12-07T00:00:00.500000+00:00')
            with store.db:
                store.db.execute('UPDATE sessions SET archived_at = ? WHERE id = ?', ('2026-12-07T01:00:00+00:00', archived))
            with TestClient(create_app(store=store, token='test')) as client:
                headers = {'Authorization': 'Bearer test'}
                self.assertEqual(client.get('/api/usage').status_code, 401)
                self.assertEqual(client.get('/api/usage', params={'since': '2026-12-07T00:00'}, headers=headers).status_code, 400)
                response = client.get('/api/usage', params={'since': '2026-12-07T08:00:00+08:00'}, headers=headers)
                self.assertEqual(response.status_code, 200)
                providers = {row['provider_id']: row for row in response.json()['providers']}
                self.assertEqual(providers['provider-a'], {'provider_id': 'provider-a', 'calls': 3,
                    'input_tokens': 105, 'output_tokens': 10, 'cached_tokens': 3, 'total_tokens': 119,
                    'credits': None, 'cost_usd': None})
                self.assertIsNone(providers['provider-b']['total_tokens'])
                self.assertEqual(providers['provider-b']['credits'], 0.4)
                self.assertEqual(client.get('/api/usage', headers=headers).json()['providers'][0]['total_tokens'], 218)
                fractional = client.get('/api/usage', params={'since': '2026-12-07T00:00:00.100Z'}, headers=headers)
                self.assertEqual(fractional.json()['providers'][0]['total_tokens'], 112)
                self.assertEqual(client.get('/api/usage', params={'since': '2026-12-08T00:00:00Z'}, headers=headers).json(), {'providers': []})

    def test_session_exposes_only_model_identity_from_its_runtime_snapshot(self):
        with tempfile.TemporaryDirectory() as root:
            with closing(WorkbenchStore(Path(root) / 'test.db')) as store:
                with TestClient(create_app(store=store, token='test')) as client:
                    session_id = store.create_session(workspace=root, task='历史模型', topology='2-agent',
                        high_order_mode='hierarchical_gate', level='L1', state='DONE',
                        runtime_snapshot={'initial_target_slot': 'Low', 'runtimes': [
                            {'slot': 'Top', 'harness_id': 'codex_cli', 'model_config': {'model': 'gpt-test'},
                             'route': {'kind': 'native', 'provider_id': 'codex_cli', 'credential_ref': 'hidden-ref'}},
                            {'slot': 'Low', 'harness_id': 'openai_compat', 'model_config': {'model': 'auto'},
                             'route': {'kind': 'openai_compatible', 'provider_id': 'custom', 'model': 'deepseek-test'}},
                        ]})
                    response = client.get(f'/api/sessions/{session_id}', headers={'Authorization': 'Bearer test'})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()['initial_target_slot'], 'Low')
                    self.assertEqual(response.json()['slot_models'], {
                        'Top': {'model': 'gpt-test', 'harness': 'codex_cli', 'provider': 'codex_cli', 'routeKind': 'native',
                                'accountId': '', 'homeName': '', 'effort': '', 'permission': ''},
                        'Low': {'model': 'deepseek-test', 'harness': 'openai_compat', 'provider': 'custom', 'routeKind': 'openai_compatible',
                                'accountId': '', 'homeName': '', 'effort': '', 'permission': ''},
                    })
                    self.assertNotIn('hidden-ref', response.text)

    def test_opt_in_native_delete_checks_all_associated_harnesses_before_deleting(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            app = create_app(store=store, token='test')
            adapter = mock.AsyncMock()
            profiles = mock.Mock()
            native = '01234567-89ab-4cde-8f01-23456789abcd'
            top = native_runtime('Top')

            def session(runtimes):
                return store.create_session(workspace=root, task='删除测试', topology='2-agent',
                    high_order_mode='hierarchical_gate', level='L1', state='DONE',
                    runtime_snapshot={'runtimes': runtimes})

            supported = session([top])
            mixed = session([top, {**native_runtime('Low'), 'harness_id': 'qoder'}])
            for session_id in (supported, mixed):
                store.append_event(session_id, 'Top', 'native_session_id', {'session_id': native})
                store.append_event(session_id, 'Top', 'native_session_id', {'session_id': native})
            store.append_event(mixed, 'Low', 'native_session_id', {'session_id': 'qoder-native'})
            with mock.patch.object(app.state.service.runtime_manager, 'compose',
                                   return_value=SimpleNamespace(adapter=adapter, profiles=profiles)), \
                 TestClient(app, headers={'Authorization': 'Bearer test'}) as client:
                response = client.delete(f'/api/sessions/{mixed}?delete_native=true')
                self.assertEqual(response.status_code, 400, response.text)
                adapter.delete_native_sessions.assert_not_awaited()
                self.assertIsNotNone(store.get_session(mixed))
                self.assertEqual(client.delete(f'/api/sessions/{mixed}').status_code, 200)
                adapter.delete_native_sessions.assert_not_awaited()

                adapter.delete_native_sessions.side_effect = ValueError('RPC failed')
                response = client.delete(f'/api/sessions/{supported}?delete_native=true')
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIsNotNone(store.get_session(supported))
                adapter.delete_native_sessions.side_effect = None
                adapter.delete_native_sessions.reset_mock()
                response = client.delete(f'/api/sessions/{supported}?delete_native=true')
                self.assertEqual(response.status_code, 200, response.text)
                adapter.delete_native_sessions.assert_awaited_once_with((native,), profiles.resolve.return_value)
                self.assertIsNone(store.get_session(supported))

    def test_session_archive_restore_and_delete(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            original = directory / 'attachment.txt'
            original.write_text('keep', encoding='utf-8')
            database = directory / 'db.sqlite'
            with closing(WorkbenchStore(database)) as store, TestClient(create_app(store=store, token='test')) as client:
                session_id = store.create_session(workspace=root, task='归档测试', topology='2-agent',
                    high_order_mode='hierarchical_gate', level='L1', state='DONE',
                    attachments=[item.metadata() for item in resolve_attachments([str(original)])])
                store.append_event(session_id, 'Top', 'message', {'text': '结果'})
                store.save_usage(session_id, [{'provider_id':'test', 'calls':1}])
                store.save_changes(session_id, {'files': []})
                base = f'/api/sessions/{session_id}'
                archive = base + '/archive'
                self.assertEqual(client.delete(base).status_code, 401)
                client.headers['Authorization'] = 'Bearer test'
                self.assertEqual(client.put(archive, json={'archived': 'true'}).status_code, 400)
                self.assertEqual(client.put(archive, json={'archived': True}).status_code, 200)
                self.assertEqual(client.get('/api/sessions').json(), [])
                self.assertEqual(client.get('/api/sessions/archived').json()[0]['id'], session_id)
                self.assertEqual(client.get(base).json()['events'][0]['payload']['text'], '结果')
                self.assertEqual(client.post(base+'/messages', json={'task':'继续','target_slot':'Top'}).status_code, 409)
            store = WorkbenchStore(database)
            try:
                app = create_app(store=store, token='test')
                self.assertEqual(store.archived_sessions()[0]['id'], session_id)
                with TestClient(app, headers={'Authorization':'Bearer test'}) as client:
                    self.assertEqual(client.put(archive, json={'archived':False}).status_code, 200)
                    self.assertEqual(client.get('/api/sessions').json()[0]['id'], session_id)
                    self.assertEqual(client.get('/api/sessions/archived').json(), [])
                    self.assertEqual(len(client.get(base).json()['attachments']), 1)
                    controller = mock.Mock()
                    controller._ensure_inactive.side_effect = SessionConflict('任务运行中')
                    app.state.service.controllers[session_id] = controller
                    self.assertEqual(client.put(archive, json={'archived':True}).status_code, 409)
                    self.assertEqual(client.delete(base).status_code, 409)
                    app.state.service.controllers.pop(session_id)
                    self.assertEqual(client.put(archive, json={'archived':True}).status_code, 200)
                    self.assertEqual(client.delete(base).status_code, 200)
                    self.assertEqual(client.get(base).status_code, 404)
                    self.assertEqual(client.get('/api/sessions/archived').json(), [])
                self.assertEqual(store.events(session_id), [])
                self.assertEqual(store.usage(session_id), [])
                self.assertEqual(store.attachments(session_id), [])
                self.assertEqual(store.changes(session_id)['total'], 0)
                self.assertEqual(original.read_text(encoding='utf-8'), 'keep')
            finally:
                store.close()

    def test_default_workspace_fallback_and_persisted_override(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            db = directory / 'workbench.sqlite'
            builtin = directory / 'AgentProjects' / 'Temp'
            custom = directory / 'Custom'
            custom.mkdir()
            headers = {'Authorization': 'Bearer test'}
            with mock.patch('backend.app.sessions.DEFAULT_WORKSPACE', builtin):
                store = WorkbenchStore(db)
                try:
                    app = create_app(store=store, token='test')
                    service = app.state.service
                    with TestClient(app) as client:
                        settings = client.get('/api/settings', headers=headers).json()
                        self.assertEqual(settings['default_workspace'], str(builtin))
                        self.assertFalse(builtin.exists())
                        self.assertEqual(service.resolve_workspace('   '), builtin.resolve())
                        self.assertTrue(builtin.is_dir())
                        invalid = client.put('/api/settings', headers=headers, json={'default_workspace': 'relative'})
                        self.assertEqual(invalid.status_code, 400)
                        saved = client.put('/api/settings', headers=headers, json={'default_workspace': str(custom)})
                        self.assertEqual(saved.status_code, 200, saved.text)
                        quick_save = client.put('/api/settings', headers=headers, json={'personas': {'Top': '保存'}})
                        self.assertEqual(quick_save.json()['default_workspace'], str(custom.resolve()))
                finally:
                    store.close()
                reopened = WorkbenchStore(db)
                try:
                    service = SessionService(reopened)
                    self.assertEqual(service.resolve_workspace(None), custom.resolve())
                    self.assertEqual(service.resolve_workspace(str(builtin)), builtin.resolve())
                    settings = service.settings()
                    self.assertEqual(service.save_settings({**settings, 'default_workspace': ' '})['default_workspace'], str(builtin))
                    self.assertEqual(service.resolve_workspace(None), builtin.resolve())
                finally:
                    reopened.close()

    def test_token_and_origin_guard(self):
        with tempfile.TemporaryDirectory() as root:
            app = create_app(store=WorkbenchStore(Path(root) / 'db.sqlite'), token='test-token')
            client = TestClient(app)
            self.assertEqual(client.get('/api/health').status_code, 401)
            headers = {'Authorization': 'Bearer test-token'}
            self.assertEqual(client.get('/api/health', headers=headers).status_code, 200)
            self.assertEqual(client.get('/api/health', headers={**headers, 'Origin': 'https://evil.example'}).status_code, 403)
            response = client.post('/api/sessions', headers=headers,
                                   json={'workspace': str(Path(root) / 'missing'), 'task': 'x'})
            self.assertEqual(response.status_code, 400)
            app.state.service.store.close()

    def test_handoff_prompt_requires_confirmation_and_saves_only_one_template(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            with TestClient(create_app(store=store, token='test')) as client:
                url = '/api/settings/handoff-prompts'
                headers = {'Authorization': 'Bearer test'}
                before = client.get(url, headers=headers).json()['roles']
                self.assertEqual(set(before), {'Top', 'Mid', 'Low'})
                for slot, templates in before.items():
                    categories = {template['id']: template['category'] for template in templates}
                    for stage in ('direct', 'roundtable', 'roundtable_vote_rules'):
                        self.assertEqual(categories[stage], 'user', (slot, stage))
                    for stage in ('roundtable_turn', 'roundtable_record', 'attachment_intro', 'attachment_item', 'codex_browser'):
                        self.assertEqual(categories[stage], 'system', (slot, stage))
                    expected = {'output:roundtable_vote_rules'}
                    if slot != 'Low':
                        expected.update(('output:json_dispatch', 'output:json_review'))
                    self.assertEqual({item['id'] for item in templates if item['read_only']}, expected)
                    for item in templates:
                        self.assertEqual(set(item['variables']), set(item['variable_descriptions']))
                        self.assertTrue(all(item['variable_descriptions'].values()))
                top_categories = {template['id']: template['category'] for template in before['Top']}
                for stage in ('solo', 'plan', 'plan_turn', 'plan_refine', 'routine_simple', 'routine_medium',
                              'hierarchical_execution', 'roundtable_execution'):
                    self.assertEqual(top_categories[stage], 'user')
                for stage in ('plan_rejected', 'plan_feedback',
                              'review_record', 'approved_execution', 'assigned_task', 'subtask_rework'):
                    self.assertEqual(top_categories[stage], 'user')
                for templates in before.values():
                    self.assertFalse(any(t['id'].startswith('mcp_') for t in templates))
                for stage in ('roundtable_execution_rules', 'plan_rules', 'json_dispatch', 'coordination_rules'):
                    self.assertEqual(top_categories[stage], 'system')
                for slot, entries in before.items():
                    self.assertTrue(all(len(entry['path']) == 2 and all(entry['path']) for entry in entries))
                    self.assertEqual(any(entry['id'] == 'roundtable_feedback' for entry in entries), slot == 'Low')
                mid_categories = {template['id']: template['category'] for template in before['Mid']}
                self.assertEqual(mid_categories['review'], 'user')
                self.assertEqual(mid_categories['review_turn'], 'system')
                self.assertIn('纯文本规划阶段', before['Top'][0]['text'])
                target = f'{url}/Top/plan'
                for body in ({'text': '未确认'}, {'text': '未确认', 'confirmed': False},
                             {'text': 'x' * 8001, 'confirmed': True}, {'text': ' ', 'confirmed': True}):
                    self.assertEqual(client.put(target, headers=headers, json=body).status_code, 400)
                self.assertEqual(store.handoff_prompts(), {})
                self.assertEqual(client.put(target, headers=headers, json={'text': ' 测试指令 ', 'confirmed': True}).status_code, 200)
                after = client.get(url, headers=headers).json()['roles']
                self.assertEqual(after['Top'][0]['text'], '测试指令')
                self.assertEqual(after['Mid'], before['Mid'])
                self.assertEqual(after['Low'], before['Low'])
                json_template = next(item for item in after['Top'] if item['id'] == 'json_dispatch')
                self.assertNotIn('{"action":"delegate"', json_template['text'])
                contract = next(item for item in after['Top'] if item['id'] == 'output:json_dispatch')
                self.assertIn('{"action":"delegate"', contract['text'])
                self.assertEqual(contract['variables'], [])
                self.assertEqual(client.put(f"{url}/Top/{contract['id']}", headers=headers,
                                            json={'text': '覆盖契约', 'confirmed': True}).status_code, 403)
                target = f'{url}/Top/json_dispatch'
                for text in (json_template['text'].replace('{task}', ''), json_template['text'] + '{unknown}'):
                    self.assertEqual(client.put(target, headers=headers, json={'text': text, 'confirmed': True}).status_code, 400)
                changed = json_template['text'] + '\n优先运行测试。'
                self.assertEqual(client.put(target, headers=headers, json={'text': changed, 'confirmed': True}).status_code, 200)
                self.assertEqual(store.handoff_prompts()['Top']['json_dispatch'], changed)
                legacy = changed + '\n分派只能通过上述控制 JSON；保留自定义提醒。'
                store.save_handoff_prompt('Top', 'json_dispatch', legacy)
                refreshed = client.get(url, headers=headers).json()['roles']['Top']
                migrated = next(item for item in refreshed if item['id'] == 'json_dispatch')
                self.assertNotIn('分派只能通过上述控制 JSON', migrated['text'])
                self.assertIn('保留自定义提醒。', migrated['text'])
                self.assertEqual(store.handoff_prompts()['Top']['json_dispatch'], legacy)
                attachment = next(item for item in refreshed if item['id'] == 'attachment_item')
                self.assertFalse(attachment['read_only'])
                self.assertEqual(attachment['variable_descriptions']['path'], '附件的本地文件路径。')
                self.assertEqual(client.put(f'{url}/Top/attachment_item', headers=headers,
                                            json={'text': attachment['text'] + '\n引用结束。', 'confirmed': True}).status_code, 200)

    def test_direct_message_api_rejects_unknown_session_and_disabled_slot(self):
        with tempfile.TemporaryDirectory() as root:
            app = create_app(store=WorkbenchStore(Path(root) / 'db.sqlite'), token='test-token')
            client = TestClient(app)
            headers = {'Authorization': 'Bearer test-token'}
            unknown = client.post('/api/sessions/missing/messages', headers=headers,
                                  json={'task': '续接', 'target_slot': 'Top'})
            self.assertEqual(unknown.status_code, 404)
            disabled = client.post('/api/sessions', headers=headers, json={
                'workspace': root, 'task': '不应执行', 'topology': '2-agent', 'target_slot': 'Mid'})
            self.assertEqual(disabled.status_code, 400)
            self.assertIn('未启用直连槽位', disabled.json()['detail'])
            sid = app.state.service.store.create_session(
                workspace=root, task='历史', topology='2-agent', high_order_mode='hierarchical_gate',
                level='L1', state='DONE')
            invalid = client.post(f'/api/sessions/{sid}/messages', headers=headers,
                                  json={'task': '不应执行', 'target_slot': 'Mid'})
            self.assertEqual(invalid.status_code, 400)
            settings_url = f'/api/sessions/{sid}/slots/Mid'
            self.assertEqual(client.put(settings_url, headers=headers, json={'account_id': 'x'}).status_code, 400)
            self.assertEqual(client.put('/api/sessions/missing/slots/Top', headers=headers,
                                        json={'account_id': 'x'}).status_code, 404)
            app.state.service.store.close()

    def test_clipboard_file_references_return_only_public_metadata(self):
        with tempfile.TemporaryDirectory() as root:
            attachment = Path(root) / '剪贴板 引用.txt'
            attachment.write_text('must-not-enter-api-response', encoding='utf-8')
            app = create_app(store=WorkbenchStore(Path(root) / 'db.sqlite'), token='test-token')
            client = TestClient(app)
            try:
                with mock.patch('backend.app.main.clipboard_attachment_paths', return_value=[str(attachment)]) as clipboard:
                    response = client.post('/api/attachments/clipboard', headers={'Authorization': 'Bearer test-token'})
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()['attachments'][0]
                self.assertEqual(result['name'], attachment.name)
                self.assertEqual(result['path'], str(attachment.resolve()))
                self.assertNotIn('internal_path', result)
                self.assertNotIn('must-not-enter-api-response', response.text)
                clipboard.assert_called_once_with()
            finally:
                app.state.service.store.close()

    def test_fixed_accounts_only_accept_preferences_after_local_login(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db')) as store:
            app = create_app(store=store, token='test-token')
            client = TestClient(app, headers={'Authorization': 'Bearer test-token'})
            accounts = client.get('/api/settings').json()['accounts']
            self.assertEqual({item['id'] for item in accounts}, {'local-codex_cli', 'local-qoder', 'local-dsh'})
            for body in ({'accounts': []}, {'accounts': accounts}, {'account_preferences': {'extra': {}}},
                         {'account_preferences': {'local-qoder': {'harness_id': 'dsh'}}}):
                self.assertEqual(client.put('/api/settings', json=body).status_code, 400)
            patch = {'account_preferences': {'local-qoder': {'label': 'Qoder 工作号', 'enabled_models': ['model-a']}}}
            with mock.patch.object(app.state.service, 'login_status', return_value={'logged_in': False}):
                self.assertEqual(client.put('/api/settings', json=patch).status_code, 400)
            self.assertIsNone(store.local_configuration())
            with mock.patch.object(app.state.service, 'login_status', return_value={'logged_in': True}):
                saved = client.put('/api/settings', json=patch)
                self.assertEqual(saved.status_code, 200, saved.text)
            with closing(WorkbenchStore(store.path)) as reopened:
                service = create_app(store=reopened).state.service
                account = next(item for item in service.settings()['accounts'] if item['id'] == 'local-qoder')
                self.assertEqual(account['label'], 'Qoder 工作号')
                self.assertEqual(account['enabled_models'], ['model-a'])
                self.assertEqual(service.configured_runtime('Top').model_config.model, 'model-a')
            self.assertIsNone(store.model_accounts())

    def test_raw_runtime_cannot_override_a_fixed_account_in_new_session(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db')) as store:
            app = create_app(store=store, token='t')
            client = TestClient(app, headers={'Authorization': 'Bearer t'})
            for runtime in [native_runtime('Top'), {'slot': 'Top', 'account_id': 'local-codex_cli',
                                                    'route': {'kind': 'openai_compatible'}}]:
                result = client.post('/api/sessions', json={'task': 'test', 'runtimes': [runtime]})
                self.assertEqual(result.status_code, 400)
            self.assertFalse(store.list_sessions())

    def test_model_accounts_migrate_independently_and_preserve_runtime_snapshots(self):
        async def scenario(root, store):
            homes = Path(root) / 'homes'
            auth = AuthManager(Path(root) / 'keys')
            manager = RuntimeManager(auth, harness_factories={'codex_cli': lambda: ScriptedAdapter(['完成'])}, home_root=homes)
            service = SessionService(store, manager)
            legacy = [{**native_runtime(slot), 'auth_scope': 'isolated', 'persona': f'提示词 {slot}',
                       'enabled_models': ['model-a', 'model-b'], 'model_config': {'model': 'model-b'}}
                      for slot in ('Top', 'Mid', 'Low')]
            service.save_settings({'runtimes': legacy})
            before = service.create({'workspace': root, 'task': '旧配置', 'target_slot': 'Low'})
            await service.controllers[before].task
            snapshot = store.runtime_snapshot(before)

            settings = service.settings()
            bindings = settings['runtimes']
            shared_id = bindings[0]['account_id']
            bindings[2]['account_id'] = shared_id
            bindings[2]['persona'] = '新执行提示词'
            updated = service.save_settings({'bindings': bindings})
            self.assertEqual(updated['accounts'], settings['accounts'])
            self.assertEqual(service.configured_runtime('Low').options['home_name'], 'Top')
            self.assertEqual(service.configured_runtime('Low').persona, '新执行提示词')
            self.assertEqual(service.account_runtime(shared_id).options['home_name'], 'Top')
            self.assertNotIn('route', store.slot_runtimes()['Low'])

            extra_id = 'account-' + 'a' * 32
            extra = dict(updated['accounts'][0], id=extra_id, label='独立账户',
                         route={**updated['accounts'][0]['route'], 'auth_mode': 'api_key',
                                'kind': 'openai_compatible', 'base_url': 'https://example.test/v1',
                                'credential_ref': 'test-account-key', 'secret': 'fake-secret-only-for-test'})
            updated['accounts'][0]['enabled_models'] = ['model-a']
            saved = service.save_settings({'accounts': [*updated['accounts'], extra]})
            self.assertEqual([item['account_id'] for item in saved['runtimes']], [shared_id, 'legacy-mid', shared_id])
            self.assertEqual(saved['runtimes'][2]['model_config']['model'], 'model-a')
            self.assertEqual(saved['runtimes'][2]['persona'], '新执行提示词')
            previous_bindings = store.slot_runtimes()
            previous_accounts = store.model_accounts()
            self.assertRaises(ValueError, service.save_settings, {'personas': {'Low': 123}})
            saved = service.save_settings({'personas': {'Mid': '', 'Low': '从设置编辑的提示词'}})
            self.assertEqual(store.model_accounts(), previous_accounts)
            self.assertEqual(store.slot_runtimes(), {
                **previous_bindings,
                'Mid': {**previous_bindings['Mid'], 'persona': ''},
                'Low': {**previous_bindings['Low'], 'persona': '从设置编辑的提示词'},
            })
            self.assertNotIn('fake-secret-only-for-test', json.dumps(store.model_accounts()))
            self.assertNotIn('fake-secret-only-for-test', json.dumps(saved))
            self.assertEqual(auth.stored_key('test-account-key'), 'fake-secret-only-for-test')
            self.assertEqual(service.account_runtime(extra_id).options['home_name'], extra_id)
            app = create_app(store=store, runtime_manager=manager, token='test-token')
            response = TestClient(app).post('/api/models', headers={'Authorization': 'Bearer test-token'},
                                            json={'account_id': extra_id})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIsNone(app.state.service.configured_runtime('Low'))
            self.assertEqual(store.runtime_snapshot(before), snapshot)
            self.assertEqual(snapshot['runtimes'][-1]['options']['home_name'], 'Low')
            self.assertEqual(snapshot['runtimes'][-1]['model_config']['model'], 'model-b')

            forbidden = {**saved['runtimes'][2], 'model_config': {'model': 'model-b'}}
            with self.assertRaisesRegex(ValueError, '当前模型未在启用模型清单中'):
                service.create({'workspace': root, 'task': '禁止使用旧模型', 'runtimes': [saved['runtimes'][0], forbidden]})
            saved['accounts'][0].update(enabled_models=[], models_disabled=True)
            service.save_settings({'accounts': saved['accounts']})
            with self.assertRaisesRegex(ValueError, '未启用任何模型'):
                service.create({'workspace': root, 'task': '没有可用模型'})

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'db.sqlite'
            with closing(WorkbenchStore(path)) as store:
                asyncio.run(scenario(root, store))
            with closing(WorkbenchStore(path)) as store:
                service = SessionService(store, RuntimeManager(AuthManager(Path(root) / 'keys')))
                self.assertEqual(service.configured_runtime('Low').options['home_name'], 'Top')
                self.assertTrue(service.configured_runtime('Low').options['models_disabled'])

    def test_optional_mid_binding_controls_new_session_topology(self):
        async def scenario(root, store):
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: ScriptedAdapter(['完成'])})
            service = SessionService(store, manager)
            settings = service.settings()
            top, mid, low = settings['runtimes']
            self.assertIsNone(mid['account_id'])
            top['account_id'] = low['account_id']
            request = {'workspace': root, 'task': '验证拓扑', 'target_slot': 'Top'}
            service.save_settings({'bindings': [top, mid, low]})
            two = service.create(request)
            await service.controllers[two].task
            self.assertEqual(store.get_session(two)['topology'], '2-agent')

            service.save_settings({'personas': {'Mid': '保留的提示词'}})
            bound_mid = {'slot': 'Mid', 'account_id': low['account_id'], 'persona': '保留的提示词'}
            settings = service.save_settings({'bindings': [top, bound_mid, low]})
            three = service.create({**request, 'runtimes': settings['runtimes']})
            await service.controllers[three].task
            self.assertEqual(store.get_session(three)['topology'], '3-agent')
            self.assertEqual([item['slot'] for item in store.runtime_snapshot(three)['runtimes']], ['Top', 'Mid', 'Low'])

            cleared = service.save_settings({'bindings': [top, {'slot': 'Mid', 'account_id': None}, low]})
            self.assertIsNone(cleared['runtimes'][1]['account_id'])
            self.assertEqual(cleared['runtimes'][1]['persona'], '保留的提示词')
            next_two = service.create(request)
            await service.controllers[next_two].task
            self.assertEqual(store.get_session(next_two)['topology'], '2-agent')
            self.assertEqual(store.get_session(three)['topology'], '3-agent')

        with tempfile.TemporaryDirectory() as root:
            with closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
                asyncio.run(scenario(root, store))

    def test_removing_bound_accounts_unassigns_slots_and_preserves_history(self):
        async def scenario(root, store):
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: ScriptedAdapter(['完成']),
                                                        'qoder': lambda: ScriptedAdapter([])})
            service = SessionService(store, manager)
            settings = service.settings()
            top, mid, low = settings['runtimes']
            shared = low['account_id']
            top['account_id'] = shared
            mid.update(account_id=shared, persona='保留 B 提示词')
            low['persona'] = '保留 C 提示词'
            service.save_settings({'bindings': [top, mid, low]})
            request = {'workspace': root, 'task': '保留历史账户快照', 'target_slot': 'Top'}
            session_id = service.create(request)
            await service.controllers[session_id].task
            snapshot = store.runtime_snapshot(session_id)

            remaining = [item for item in settings['accounts'] if item['id'] != shared]
            result = service.save_settings({'accounts': remaining})
            self.assertEqual([item['account_id'] for item in result['runtimes']], [None, None, None])
            self.assertEqual(result['runtimes'][1]['persona'], '保留 B 提示词')
            self.assertEqual(result['runtimes'][2]['persona'], '保留 C 提示词')
            self.assertIsNone(service.configured_runtime('Top'))
            self.assertEqual(store.runtime_snapshot(session_id), snapshot)
            self.assertEqual(store.get_session(session_id)['topology'], '3-agent')
            with self.assertRaisesRegex(ValueError, 'Top、Low'):
                service.create(request)

            result = service.save_settings({'accounts': []})
            self.assertEqual(result['accounts'], [])
            self.assertEqual(SessionService(store, manager).settings()['accounts'], [])

        with tempfile.TemporaryDirectory() as root:
            with closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
                asyncio.run(scenario(root, store))

    def test_settings_reject_missing_key_before_writing_configuration(self):
        with tempfile.TemporaryDirectory() as root:
            auth = AuthManager(Path(root) / 'keys')
            manager = RuntimeManager(auth, home_root=Path(root) / 'homes')
            app = create_app(store=WorkbenchStore(Path(root) / 'db.sqlite'),
                             runtime_manager=manager, token='test-token')
            client = TestClient(app)
            headers = {'Authorization': 'Bearer test-token'}
            runtimes = client.get('/api/settings', headers=headers).json()['runtimes']
            runtimes[0]['route'].update({'auth_mode': 'api_key', 'credential_ref': 'missing-test-key'})
            response = client.put('/api/settings', headers=headers, json={'runtimes': runtimes})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(app.state.service.store.slot_runtimes(), {})
            self.assertIsNone(auth.stored_key('missing-test-key'))
            app.state.service.store.close()

    def test_model_catalog_accepts_only_fixed_accounts(self):
        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db')) as store:
            adapter = ScriptedAdapter([])
            manager = RuntimeManager(harness_factories={'qoder': lambda: adapter})
            app = create_app(store=store, runtime_manager=manager, token='t')
            client = TestClient(app, headers={'Authorization': 'Bearer t'})
            for key in ('runtime', 'draft_account'):
                response = client.post('/api/models', json={key: {'route': {'secret': 'test-secret'}}})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn('test-secret', response.text)
            self.assertEqual(adapter.profiles, [])
            found = client.post('/api/models', json={'account_id': 'local-qoder'})
            self.assertEqual(found.status_code, 200, found.text)
            self.assertIn('model-a', found.json()['models'])
            self.assertEqual(adapter.profiles[0].auth_mode, 'account')
            self.assertIsNone(store.local_configuration())

    def test_session_request_size_is_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            app = create_app(store=WorkbenchStore(Path(root) / 'db.sqlite'), token='test-token')
            client = TestClient(app)
            response = client.post('/api/sessions', headers={
                'Authorization': 'Bearer test-token', 'Content-Type': 'application/json',
                'Content-Length': str(29 * 1024 * 1024)}, content='{}')
            self.assertEqual(response.status_code, 413)
            app.state.service.store.close()

    def test_websocket_token_guard(self):
        with tempfile.TemporaryDirectory() as root:
            app = create_app(store=WorkbenchStore(Path(root) / 'db.sqlite'), token='test-token')
            client = TestClient(app)
            with client.websocket_connect('/ws/history?token=test-token') as socket:
                self.assertEqual(socket.receive_json(), {'type': 'ready', 'session_id': 'history'})
            with self.assertRaises(WebSocketDisconnect) as denied:
                with client.websocket_connect('/ws/history?token=wrong'):
                    pass
            self.assertEqual(denied.exception.code, 1008)
            app.state.service.store.close()


class TaskCompletionNotificationTest(unittest.IsolatedAsyncioTestCase):
    async def test_notifies_once_per_successful_request(self):
        with tempfile.TemporaryDirectory() as root:
            dispatcher = SimpleNamespace(workspace=Path(root), usage=mock.Mock(), state=State.DONE,
                                         run=mock.AsyncMock(return_value='answer'),
                                         intervene=mock.AsyncMock(return_value='direct answer'))
            notify = mock.Mock()
            controller = SessionController('session', dispatcher, mock.Mock(), notify_completion=notify)
            await controller.run('task', 'L1', (), False, None)
            self.assertEqual(notify.call_count, 1)
            dispatcher.state = State.IDLE
            await controller.run_direct('Top', 'task', (), False, None, False)
            self.assertEqual(notify.call_count, 2)

    async def test_no_notification_on_failure_stop_or_cancellation(self):
        with tempfile.TemporaryDirectory() as root:
            dispatcher = SimpleNamespace(workspace=Path(root), usage=mock.Mock(), state=State.ABORTED_PAUSED,
                                         run=mock.AsyncMock(return_value='review rejected'))
            notify = mock.Mock()
            controller = SessionController('session', dispatcher, mock.Mock(), notify_completion=notify)
            await controller.run('task', 'L3', (), False, None)
            dispatcher.state = State.DONE
            dispatcher.run.side_effect = RuntimeError('request failed')
            await controller.run('task', 'L1', (), False, None)
            dispatcher.run.side_effect = asyncio.CancelledError
            with self.assertRaises(asyncio.CancelledError):
                await controller.run('task', 'L1', (), False, None)
            notify.assert_not_called()


class ServiceFlowTest(unittest.TestCase):
    def test_live_plan_approval_does_not_resolve_runtime_permissions(self):
        async def scenario(root, store):
            service = SessionService(store)
            sid = store.create_session(workspace=root, task='方案审批', topology='2-agent',
                                       high_order_mode='hierarchical_gate', level='L3',
                                       state='L3_WAIT_GATE_1', runtime_snapshot={'runtimes': []})
            dispatcher = SimpleNamespace(state='L3_WAIT_GATE_1')
            controller = service.controllers[sid] = SessionController(sid, dispatcher, store)
            gate = asyncio.create_task(controller.gate('gate1', {'plan': '方案'}))
            permission = asyncio.create_task(controller.permission(SimpleNamespace(payload={'command': 'test'})))
            controller.task = gate
            await asyncio.sleep(0)
            self.assertEqual({item['kind'] for item in controller.pending.values()}, {'gate', 'permission'})
            with self.assertRaises(SessionConflict):
                service.save_run_settings(sid, {'level': 'L1', 'plan_approval_mode': 'auto'})
            with self.assertRaises(ValueError):
                service.save_run_settings(sid, {'plan_approval_mode': 'invalid'})
            service.save_run_settings(sid, {'plan_approval_mode': 'auto'})
            self.assertTrue(await asyncio.wait_for(gate, 1))
            self.assertFalse(permission.done())
            discussion = {'transcript': ['圆桌方案'], 'end_reason': 'consensus'}
            self.assertTrue(await asyncio.wait_for(controller.gate('roundtable', discussion), 1))
            self.assertEqual([(plan['name'], plan['payload']) for plan in controller.auto_approved_plans],
                             [('gate1', {'plan': '方案'}), ('roundtable', discussion)])
            service.save_run_settings(sid, {'plan_approval_mode': 'manual'})
            later_gate = asyncio.create_task(controller.gate('gate2', {}))
            await asyncio.sleep(0)
            self.assertFalse(later_gate.done())
            for decision in list(controller.pending.values()):
                controller.decide(decision['id'], decision['kind'] == 'gate')
            self.assertTrue(await asyncio.wait_for(later_gate, 1))
            self.assertFalse(await asyncio.wait_for(permission, 1))
            self.assertEqual(store.runtime_snapshot(sid)['plan_approval_mode'], 'manual')
            automated = [event['payload']['name'] for event in store.events(sid)
                         if event['kind'] == 'decision_result' and event['payload'].get('automatic')]
            self.assertEqual(automated, ['gate1', 'roundtable'])

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_completed_session_changes_run_settings_without_losing_native_context(self):
        async def scenario(root, store):
            top = ScriptedAdapter(['第一轮', '下一轮'])
            low = ScriptedAdapter([])
            adapters = iter((top, low, top))
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)}, home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '开始', 'topology': '2-agent', 'level': 'L2',
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            self.assertEqual(store.get_session(sid)['level'], 'L1')
            first = service.controllers[sid]
            with self.assertRaises(SessionConflict):
                service.save_run_settings(sid, {'topology': '1-agent'})
            await asyncio.wait_for(first.task, timeout=3)
            subscription = service.subscribe(sid)
            service.save_run_settings(sid, {'topology': '1-agent', 'level': 'L2', 'orchestration_limits': {'max_dispatches': 5}})
            self.assertEqual(store.get_session(sid)['result'], '第一轮')
            self.assertEqual(store.get_session(sid)['level'], 'L2')
            service.append(sid, {'task': '继续'})
            next_turn = service.controllers[sid]
            self.assertIsNot(first, next_turn)
            self.assertIn(subscription, next_turn.subscribers)
            await asyncio.wait_for(next_turn.task, timeout=3)
            self.assertEqual(store.get_session(sid)['result'], '下一轮')
            self.assertEqual(next_turn.dispatcher.machine.topology, '1-agent')
            self.assertEqual(next_turn.dispatcher.max_dispatches, 5)
            self.assertEqual(top.calls[-1][1]['session_ref'], f'native-{id(top)}')
            self.assertFalse(low.calls)
            service.save_run_settings(sid, {'topology': '2-agent'})
            self.assertEqual(store.get_session(sid)['topology'], '2-agent')
            self.assertEqual(store.get_session(sid)['level'], 'L1')
            service.set_archived(sid, True)
            with self.assertRaises(SessionConflict):
                service.save_run_settings(sid, {'level': 'L1'})

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'test.db')) as store:
            asyncio.run(scenario(root, store))

    def test_completed_main_flow_accepts_followups_before_and_after_reopen(self):
        async def scenario(root, store):
            top = ScriptedAdapter([
                '第一轮方案', '直接答复', '第二轮方案',
                json.dumps({'action': 'delegate', 'tasks': [{'id': 'T1', 'prompt': '执行子任务', 'target_slot': 'Low'}]}),
                approved_response('验收通过'),
            ])
            low = ScriptedAdapter(['低级结果'])

            def manager(*adapters):
                remaining = iter(adapters)
                return RuntimeManager(harness_factories={'codex_cli': lambda: next(remaining)},
                                      home_root=Path(root) / 'homes')

            async def approve(controller):
                async def wait_for_gate():
                    while not controller.pending:
                        await asyncio.sleep(.01)
                await asyncio.wait_for(wait_for_gate(), timeout=3)
                self.assertTrue(controller.decide(next(iter(controller.pending)), True))
                await asyncio.wait_for(controller.task, timeout=3)

            service = SessionService(store, manager(top, low))
            sid = service.create({'workspace': root, 'task': '第一轮', 'topology': '2-agent', 'level': 'L3',
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            controller = service.controllers[sid]
            await approve(controller)
            self.assertEqual(service.snapshot(sid)['result'], '直接答复')
            self.assertFalse(low.calls)

            message = {'task': '第二轮需要分派', 'target_slot': None,
                       'client_message_id': '47a61629-d3bc-4838-9504-5af005040951'}
            self.assertEqual(service.append(sid, message), sid)
            self.assertEqual(service.append(sid, message), sid)
            await approve(controller)
            self.assertEqual(service.snapshot(sid)['result'], '验收通过')
            self.assertEqual(len(low.calls), 1)
            self.assertEqual(top.calls[2][1]['session_ref'], f'native-{id(top)}')

            resumed_top = ScriptedAdapter(['第三轮方案', '继续完成'])
            reopened = SessionService(store, manager(resumed_top, ScriptedAdapter([])))
            reopened.append(sid, {'task': '第三轮继续问'})
            await approve(reopened.controllers[sid])
            self.assertEqual(reopened.snapshot(sid)['result'], '继续完成')
            self.assertEqual(resumed_top.calls[0][1]['session_ref'], f'native-{id(top)}')

            events = store.events(sid)
            self.assertEqual([(event['payload']['text'], event['payload']['intervention']) for event in events
                              if event['kind'] == 'user_message'], [('第二轮需要分派', False), ('第三轮继续问', False)])
            self.assertEqual([event['payload']['reviewer'] for event in events if event['kind'] == 'handoff_review'], ['Top'])
            self.assertEqual([session['id'] for session in store.list_sessions()], [sid])

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_stopped_workflow_resends_in_same_session_after_reopening(self):
        async def scenario(root, store):
            top = ScriptedAdapter(['旧方案', '新方案', '独立任务方案'])
            low = ScriptedAdapter([])
            def manager():
                adapters = iter((top, low))
                return RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                      home_root=Path(root) / 'homes')

            async def stop_at_gate(controller):
                async def wait_gate():
                    while not controller.pending:
                        await asyncio.sleep(.01)
                await asyncio.wait_for(wait_gate(), timeout=3)
                self.assertTrue(controller.abort())
                await asyncio.wait_for(controller.task, timeout=3)

            service = SessionService(store, manager())
            sid = service.create({'workspace': root, 'task': '原始任务', 'topology': '2-agent', 'level': 'L3',
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            await stop_at_gate(service.controllers[sid])
            reopened = SessionService(store, manager())
            self.assertEqual(reopened.append(sid, {'task': '修改后的任务', 'target_slot': None, 'retry_stopped': True}), sid)
            await stop_at_gate(reopened.controllers[sid])
            self.assertEqual([session['id'] for session in store.list_sessions()], [sid])
            self.assertEqual(reopened.snapshot(sid)['state'], 'ABORTED_PAUSED')
            self.assertIn('修改后的任务', top.calls[-1][0])
            messages = [event['payload'] for event in store.events(sid) if event['kind'] == 'user_message']
            self.assertEqual([(message['text'], message['target_slot']) for message in messages], [('修改后的任务', None)])
            self.assertEqual(reopened.append(sid, {'task':'另一个独立任务', 'target_slot':None}), sid)
            await stop_at_gate(reopened.controllers[sid])
            self.assertIn('另一个独立任务', top.calls[-1][0])
            self.assertEqual([event['payload']['text'] for event in store.events(sid) if event['kind']=='user_message'],
                             ['修改后的任务', '另一个独立任务'])

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_stopped_direct_request_resends_in_same_session_and_completes(self):
        async def scenario(root, store):
            class Interruptible(ScriptedAdapter):
                def __init__(self):
                    super().__init__(['完成'])
                    self.started = asyncio.Event()
                    self.stopped = asyncio.Event()

                async def stream_turn(self, prompt, **kwargs):
                    if not self.started.is_set():
                        self.started.set()
                        await self.stopped.wait()
                        return
                    async for event in super().stream_turn(prompt, **kwargs):
                        yield event

                def abort(self):
                    self.stopped.set()

            adapter = Interruptible()
            service = SessionService(store, RuntimeManager(harness_factories={'codex_cli': lambda: adapter},
                                                            home_root=Path(root) / 'homes'))
            sid = service.create({'workspace': root, 'task': '原始直连', 'topology': '1-agent', 'target_slot': 'Top',
                                  'runtimes': [native_runtime('Top')]})
            controller = service.controllers[sid]
            await asyncio.wait_for(adapter.started.wait(), timeout=3)
            with self.assertRaises(SessionConflict):
                service.save_run_settings(sid, {'orchestration_limits': {'max_dispatches': 5}})
            self.assertTrue(controller.abort())
            await asyncio.wait_for(controller.task, timeout=3)
            service.save_run_settings(sid, {'orchestration_limits': {'max_dispatches': 5}})
            self.assertEqual(service.snapshot(sid)['orchestration_limits']['max_dispatches'], 5)
            self.assertEqual(service.snapshot(sid)['state'], 'ABORTED_PAUSED')
            request = {'task': '修改后的直连', 'target_slot': 'Top', 'retry_stopped': True}
            self.assertEqual(service.append(sid, request), sid)
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)
            self.assertEqual([session['id'] for session in store.list_sessions()], [sid])
            self.assertEqual(service.snapshot(sid)['state'], 'DONE')
            self.assertEqual(service.snapshot(sid)['result'], '完成')
            self.assertIn('修改后的直连', adapter.calls[-1][0])
            with self.assertRaises(SessionConflict):
                service.append(sid, request)

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_two_agent_gate_run_and_persist(self):
        async def scenario(root, store):
            adapters = [ScriptedAdapter([
                '方案', json.dumps({'action': 'respond', 'answer': '交付'}, ensure_ascii=False)
            ]), ScriptedAdapter(['不应执行'])]
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: adapters.pop(0)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '生成内容', 'topology': '2-agent',
                                  'level': 'L3', 'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            controller = service.controllers[sid]
            for _ in range(100):
                if controller.pending:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(controller.pending)
            decision_id = next(iter(controller.pending))
            with self.assertRaisesRegex(ValueError, '重做意见'):
                controller.decide(decision_id, False, ' \t\n ')
            self.assertIn(decision_id, controller.pending)
            self.assertTrue(controller.decide(decision_id, True))
            await asyncio.wait_for(controller.task, timeout=3)
            snapshot = service.snapshot(sid)
            self.assertEqual(snapshot['state'], 'DONE')
            self.assertEqual(snapshot['result'], '交付')
            self.assertEqual(sum(item['total_tokens'] for item in snapshot['usage']), 4)
            kinds = [event['kind'] for event in service.events(sid)]
            self.assertIn('gate', kinds)
            self.assertEqual(service.store.usage(sid)[0]['calls'], 2)
            historical = SessionService(store).snapshot(sid)
            self.assertEqual(historical['result'], '交付')
            self.assertFalse(historical['active'])

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_new_session_uses_saved_slot_settings_when_runtimes_are_omitted(self):
        async def scenario(root, store):
            top = ScriptedAdapter([json.dumps({'action': 'respond', 'answer': '已应用保存配置'})])
            low = ScriptedAdapter(['不应执行'])
            instances = iter([ScriptedAdapter([]) for _ in range(3)] + [top, low])
            auth = AuthManager(Path(root) / 'keys')
            manager = RuntimeManager(auth, harness_factories={'codex_cli': lambda: next(instances)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            runtimes = []
            for slot in ('Top', 'Mid', 'Low'):
                runtime = native_runtime(slot)
                runtime['persona'] = f'持久化 {slot}'
                runtimes.append(runtime)
            service.save_settings({'runtimes': runtimes})
            store.save_slot_runtimes({}, default_workspace=root)
            sid = service.create({'task': '应用设置', 'topology': '2-agent', 'level': 'L1'})
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)
            self.assertEqual(service.snapshot(sid)['result'], '已应用保存配置')
            self.assertEqual(service.snapshot(sid)['workspace'], str(Path(root).resolve()))
            self.assertIn('持久化 Top', top.calls[0][0])
            self.assertEqual(low.calls, [])
            self.assertEqual(service.controllers[sid].dispatcher.bindings['Low'].persona, '持久化 Low')

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_custom_orchestration_limits_reach_dispatcher_and_history(self):
        async def scenario(root, store):
            adapters = iter([ScriptedAdapter([json.dumps({'action': 'respond', 'answer': '完成'})]),
                             ScriptedAdapter(['不应执行'])])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            limits = {'max_orchestration_rounds': 11, 'max_tasks_per_round': 7,
                      'max_parallel_tasks': 5, 'max_dispatches': 45}
            sid = service.create({'workspace': root, 'task': '自定义护栏', 'topology': '2-agent',
                                  'level': 'L1', 'orchestration_limits': limits,
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            controller = service.controllers[sid]
            await asyncio.wait_for(controller.task, timeout=3)
            for name, value in limits.items():
                self.assertEqual(getattr(controller.dispatcher, name), value)
            expected = {**DEFAULT_ORCHESTRATION_LIMITS, **limits}
            self.assertEqual(service.snapshot(sid)['orchestration_limits'], expected)
            self.assertEqual(SessionService(store).snapshot(sid)['orchestration_limits'], expected)

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_role_handoff_prompts_are_used_and_frozen_for_each_session(self):
        async def scenario(root, store):
            def adapter():
                return ScriptedAdapter(['{"action":"delegate","tasks":[{"id":"T1","prompt":"子任务"}]}', approved_response('完成')])
            manager = RuntimeManager(harness_factories={'codex_cli': adapter},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            request = {'workspace': root, 'task': '执行任务', 'topology': '2-agent', 'level': 'L1',
                       'runtimes': [native_runtime('Top'), native_runtime('Low')]}
            store.save_handoff_prompt('Top', 'coordinate', '旧版分派指令')
            store.save_handoff_prompt('Low', 'worker', '低级回传规范')
            first = service.create(request)
            controller = service.controllers[first]
            await controller.task
            top_prompt = controller.dispatcher.adapters['Top'].calls[0][0]
            low_prompt = controller.dispatcher.adapters['Low'].calls[0][0]
            self.assertIn('旧版分派指令', top_prompt)
            self.assertIn('低级回传规范\n\n子任务', low_prompt)
            self.assertNotIn('旧版分派指令', low_prompt)

            store.save_handoff_prompt('Top', 'coordinate', '新版分派指令')
            template = store.runtime_snapshot(first)['handoff_prompts']['Top']['json_dispatch']
            store.save_handoff_prompt('Top', 'json_dispatch', template + '\n先核对输出。')
            store.save_handoff_prompt('Top', 'output:json_dispatch', '无效的历史契约覆盖')
            second = service.create(request)
            await service.controllers[second].task
            prompt = service.controllers[second].dispatcher.adapters['Top'].calls[0][0]
            self.assertIn('新版分派指令', prompt)
            task_text, contract = prompt.split('【系统输出契约：与任务文案冲突时，以下结构优先】', 1)
            self.assertIn('先核对输出。', task_text)
            self.assertNotIn('先核对输出。', contract)
            self.assertIn('{"action":"delegate","tasks":', contract)
            self.assertNotIn('无效的历史契约覆盖', prompt)
            self.assertIn('原始任务与验收目标：\n执行任务', prompt)
            self.assertEqual(service.snapshot(second)['result'], '完成')
            self.assertEqual(store.runtime_snapshot(first)['handoff_prompts']['Top']['coordinate'], '旧版分派指令')
            self.assertEqual(store.runtime_snapshot(first)['handoff_prompts']['Top']['json_dispatch'], template)

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_single_agent_runs_directly_and_continues_with_one_slot(self):
        async def scenario(root, store):
            answer = '{"action":"delegate","tasks":[]}'
            top = ScriptedAdapter([answer, '继续完成'])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: top}, home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '直接执行', 'topology': '1-agent',
                                  'level': 'L3', 'high_order_mode': 'roundtable_consensus',
                                  'mcp_delegation': True, 'runtimes': [native_runtime('Top')]})
            controller = service.controllers[sid]
            await asyncio.wait_for(controller.task, timeout=3)
            snapshot = service.snapshot(sid)
            self.assertEqual(snapshot['state'], 'DONE')
            self.assertEqual(snapshot['result'], answer)
            self.assertFalse(snapshot['pending'])
            self.assertEqual(len(top.calls), 1)
            self.assertNotIn('圆桌第', top.calls[0][0])
            self.assertFalse(store.runtime_snapshot(sid)['mcp_delegation'])
            with self.assertRaisesRegex(ValueError, '未启用'):
                service.append(sid, {'task': '继续', 'target_slot': 'Low'})
            service.append(sid, {'task': '继续', 'target_slot': 'Top'})
            await asyncio.wait_for(controller.task, timeout=3)
            self.assertEqual(top.calls[1][1]['session_ref'], f'native-{id(top)}')
            self.assertEqual(service.snapshot(sid)['result'], '继续完成')

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_configured_discussion_limit_reaches_roundtable_approval(self):
        async def scenario(root, store):
            top = ScriptedAdapter(['规划建议'])
            low = ScriptedAdapter(['执行建议'])
            adapters = iter([top, low])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '讨论后提交审批', 'topology': '2-agent',
                                  'level': 'L3', 'high_order_mode': 'roundtable_consensus',
                                  'orchestration_limits': {'max_discussion_rounds': 1},
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            controller = service.controllers[sid]
            try:
                for _ in range(100):
                    if controller.pending or controller.task.done():
                        break
                    await asyncio.sleep(0.01)
                snapshot = service.snapshot(sid)
                self.assertEqual(snapshot['state'], 'L3_WAIT_ROUNDTABLE_APPROVAL')
                self.assertEqual(len(top.calls), 1)
                self.assertEqual(len(low.calls), 1)
                self.assertEqual(SessionService(store).snapshot(sid)['orchestration_limits']['max_discussion_rounds'], 1)
            finally:
                if not controller.task.done():
                    controller.abort()
                await asyncio.wait_for(controller.task, timeout=3)

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_parallel_workers_are_composed_through_service(self):
        async def scenario(root, store):
            top = ScriptedAdapter([
                json.dumps({'action': 'delegate', 'tasks': [
                    {'id': 'T1', 'prompt': '任务一'}, {'id': 'T2', 'prompt': '任务二'}
                ]}),
                approved_response('并行完成'),
            ])
            main_low = ScriptedAdapter(['主 Low 不应执行'])
            workers = [ScriptedAdapter(['结果一']), ScriptedAdapter(['结果二'])]
            instances = iter([top, main_low, *workers])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(instances)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            service.panel = mock.Mock(ready=True)
            sid = service.create({'workspace': root, 'task': '并行任务', 'topology': '2-agent',
                                  'level': 'L1', 'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)
            snapshot = service.snapshot(sid)
            self.assertEqual(snapshot['state'], 'DONE')
            self.assertEqual(snapshot['result'], '并行完成')
            self.assertEqual(main_low.calls, [])
            self.assertEqual([len(worker.calls) for worker in workers], [1, 1])
            shared = top.calls[0][1]['context']['browser']
            self.assertTrue(shared.unified)
            self.assertEqual(shared.sid, sid)
            for worker in workers:
                view = worker.calls[0][1]['context']['browser']
                self.assertIs(view.bridge, shared.bridge)
                self.assertEqual(view.sid, shared.sid)
                self.assertEqual({tool['name'] for tool in view.tools},
                                 {tool['name'] for tool in shared.tools} - {'workbench_browser_approve_click'})
            service.panel.request.assert_not_called()
            worker_ids = {item['worker_id'] for item in snapshot['usage'] if item['slot'] == 'Low'}
            self.assertEqual(worker_ids, {'Top-T1', 'Top-T2'})

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_replacing_a_slot_is_session_scoped_and_resets_its_native_context(self):
        async def scenario(root, store):
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: ScriptedAdapter(['完成'] * 5)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            service.save_settings({'runtimes': [{**native_runtime(slot), 'persona': f'{slot} 提示词'}
                                               for slot in ('Top', 'Mid', 'Low')]})
            configured = service.settings()['runtimes']
            accounts = {binding['slot']: binding['account_id'] for binding in configured}
            request = {'workspace': root, 'task': '首轮', 'target_slot': 'Top', 'topology': '2-agent',
                       'runtimes': [configured[0], configured[2]], 'orchestration_limits': {'max_discussion_rounds': 5}}
            first = service.create(request)
            second = service.create({**request, 'orchestration_limits': {'max_discussion_rounds': 2}})
            first_controller = service.controllers[first]
            with self.assertRaises(SessionConflict):
                service.replace_slot(first, 'Top', accounts['Low'])
            await asyncio.gather(first_controller.task, service.controllers[second].task)
            first_native = first_controller.dispatcher.native_sessions['Top']
            first_adapter = first_controller.dispatcher.adapters['Top']
            unchanged = store.runtime_snapshot(second)
            with self.assertRaisesRegex(ValueError, '未启用槽位'):
                service.replace_slot(first, 'Mid', accounts['Mid'])
            service.replace_slot(first, 'Top', accounts['Low'])
            self.assertNotIn('Top', first_controller.dispatcher.native_sessions)
            self.assertEqual(store.runtime_snapshot(first)['runtimes'][0]['bound_account_id'], accounts['Low'])
            self.assertEqual(store.runtime_snapshot(second), unchanged)
            self.assertEqual(service.settings()['runtimes'], configured)
            self.assertEqual(service.snapshot(first)['orchestration_limits']['max_discussion_rounds'], 5)
            self.assertEqual(service.snapshot(second)['orchestration_limits']['max_discussion_rounds'], 2)

            restarted = SessionService(store, manager)
            restarted.append(first, {'task': '用新账户', 'target_slot': 'Top'})
            controller = restarted.controllers[first]
            await controller.task
            adapter = controller.dispatcher.adapters['Top']
            self.assertIsNot(adapter, first_adapter)
            self.assertIsNone(adapter.calls[0][1]['session_ref'])
            self.assertIn('Top 提示词', adapter.calls[0][0])
            self.assertNotEqual(controller.dispatcher.native_sessions['Top'], first_native)
            restarted.append(first, {'task': '继续新账户', 'target_slot': 'Top'})
            await controller.task
            self.assertEqual(adapter.calls[1][1]['session_ref'], f'native-{id(adapter)}')

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_slot_turn_options_persist_and_apply_only_to_followups_in_the_same_session(self):
        async def scenario(root, store):
            def make_adapter():
                adapter = ScriptedAdapter(['完成'] * 3)
                adapter.metadata = SimpleNamespace(**vars(adapter.metadata), permission_modes=(('on-request', '手动'), ('approve-for-me', '自动')))
                return adapter

            manager = RuntimeManager(harness_factories={'codex_cli': make_adapter}, home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            request = {'workspace': root, 'task': '首轮', 'topology': '1-agent', 'runtimes': [native_runtime('Top')]}
            first = service.create(request)
            second = service.create(request)
            options = {'model': 'next-model', 'reasoning_effort': 'high', 'permission_preset': 'approve-for-me'}
            service.save_slot_turn_options(first, 'Top', {'model': options['model']})
            saved = service.save_slot_turn_options(first, 'Top', {key: value for key, value in options.items() if key != 'model'})
            self.assertEqual(saved, options)
            with self.assertRaises(ValueError):
                service.save_slot_turn_options(first, 'Top', {'permission_preset': 'invalid'})
            await asyncio.gather(service.controllers[first].task, service.controllers[second].task)
            for session_id in (first, second):
                adapter = service.controllers[session_id].dispatcher.adapters['Top']
                self.assertEqual(adapter.calls[0][1]['model_config'].model, 'auto')
            self.assertEqual(store.runtime_snapshot(first)['slot_turn_options'], {'Top': options})
            self.assertNotIn('slot_turn_options', store.runtime_snapshot(second))

            restarted = SessionService(store, manager)
            restarted.append(first, {'task': '续接', 'target_slot': 'Top'})
            restarted.append(second, {'task': '续接', 'target_slot': 'Top'})
            await asyncio.gather(restarted.controllers[first].task, restarted.controllers[second].task)
            changed = restarted.controllers[first].dispatcher.adapters['Top'].calls[0][1]
            self.assertEqual(changed['model_config'].model, options['model'])
            self.assertEqual(changed['model_config'].reasoning_effort, options['reasoning_effort'])
            self.assertEqual(changed['permission_mode'], options['permission_preset'])
            self.assertEqual(restarted.controllers[second].dispatcher.adapters['Top'].calls[0][1]['model_config'].model, 'auto')

        with tempfile.TemporaryDirectory() as root, closing(WorkbenchStore(Path(root) / 'db.sqlite')) as store:
            asyncio.run(scenario(root, store))

    def test_direct_create_and_append_reuse_native_session_without_orchestration(self):
        async def scenario(root, store):
            top = ScriptedAdapter(['{"action":"delegate","tasks":[]}', '第二轮'])
            top.metadata = SimpleNamespace(**vars(top.metadata), permission_modes=(('on-request', '手动'), ('approve-for-me', '自动')))
            mid, low = ScriptedAdapter(['不应执行']), ScriptedAdapter(['不应执行'])
            adapters = iter([top, mid, low])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '直接问 Top', 'topology': '3-agent',
                                  'level': 'L3', 'target_slot': 'Top',
                                  'runtimes': [{**native_runtime('Top'),
                                                'route': {**native_runtime('Top')['route'],
                                                          'secret': 'direct-test-must-not-persist'}},
                                               native_runtime('Mid'), native_runtime('Low')]})
            controller = service.controllers[sid]
            await asyncio.wait_for(controller.task, timeout=3)
            self.assertEqual(store.runtime_snapshot(sid)['initial_target_slot'], 'Top')
            self.assertEqual(service.snapshot(sid)['result'], '{"action":"delegate","tasks":[]}')
            self.assertEqual((len(top.calls), mid.calls, low.calls), (1, [], []))
            self.assertNotIn('原始任务与验收目标', top.calls[0][0])
            self.assertIsNone(top.calls[0][1]['session_ref'])

            attachment = Path(root) / 'direct-reference.txt'
            attachment.write_text('direct-content-must-not-be-preread', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '不支持权限模式'):
                service.append(sid, {'task': '无效设置', 'target_slot': 'Top',
                                     'turn_options': {'permission_preset': 'invalid'}})
            message = {'task': '继续上一轮', 'target_slot': 'Top',
                       'client_message_id': '47a61629-d3bc-4838-9504-5af005040951',
                       'attachments': [{'path': str(attachment)}],
                       'turn_options': {'model': 'next-model', 'reasoning_effort': 'high',
                                        'permission_preset': 'approve-for-me'}}
            service.append(sid, message)
            self.assertEqual(service.append(sid, message), sid)
            await asyncio.wait_for(controller.task, timeout=3)
            self.assertEqual(service.append(sid, message), sid)
            self.assertEqual(len(top.calls), 2)
            self.assertEqual(top.calls[1][1]['session_ref'], f'native-{id(top)}')
            self.assertEqual(top.calls[0][1]['model_config'].model, 'auto')
            self.assertEqual(top.calls[0][1]['permission_mode'], 'on-request')
            self.assertEqual(top.calls[1][1]['model_config'].model, 'next-model')
            self.assertEqual(top.calls[1][1]['model_config'].reasoning_effort, 'high')
            self.assertEqual(top.calls[1][1]['permission_mode'], 'approve-for-me')
            self.assertEqual(controller.dispatcher.bindings['Top'].model_config.model, 'auto')
            self.assertIn(json.dumps(str(attachment.resolve()), ensure_ascii=False), top.calls[1][0])
            self.assertNotIn('direct-content-must-not-be-preread', top.calls[1][0])
            self.assertEqual(service.snapshot(sid)['result'], '第二轮')
            self.assertEqual(service.snapshot(sid)['attachments'][0]['name'], attachment.name)
            raw_runtime = store.db.execute('SELECT runtime_snapshot_json FROM sessions WHERE id = ?', (sid,)).fetchone()[0]
            self.assertNotIn('direct-test-must-not-persist', raw_runtime)
            self.assertNotIn('next-model', raw_runtime)
            user_events = [event for event in service.events(sid) if event['kind'] == 'user_message']
            self.assertEqual(len(user_events), 1)
            self.assertEqual(user_events[0]['payload']['text'], '继续上一轮')
            self.assertEqual(user_events[0]['payload']['target_slot'], 'Top')
            self.assertEqual(user_events[0]['payload']['client_message_id'], message['client_message_id'])
            self.assertEqual(set(user_events[0]['payload']['attachments'][0]), {'id', 'name', 'media_type', 'size'})
            self.assertEqual(user_events[0]['payload']['attachments'][0]['name'], attachment.name)
            self.assertNotIn('path', user_events[0]['payload']['attachments'][0])
            agent_messages = [event for event in service.events(sid) if event['kind'] == 'message']
            self.assertTrue(all(event['payload']['intervention'] for event in agent_messages))
            self.assertEqual(sum(item['calls'] for item in service.store.usage(sid)), 2)

            controller.task = asyncio.create_task(asyncio.sleep(10))
            with self.assertRaises(SessionConflict):
                service.append(sid, {'task': '并发消息', 'target_slot': 'Top', 'turn_options': {'model': 'blocked'}})
            controller.task.cancel()
            try:
                await controller.task
            except asyncio.CancelledError:
                pass

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_historical_direct_restores_original_runtime_native_session_and_usage(self):
        async def scenario(root, store):
            original = ScriptedAdapter(['第一轮'])
            unused = [ScriptedAdapter([]), ScriptedAdapter([])]
            adapters = iter([unused[0], original, unused[1]])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            original_runtime = {**native_runtime('Mid'), 'persona': '原始角色',
                                'model_config': {'model': 'original-model', 'reasoning_effort': 'high'}}
            sid = service.create({'workspace': root, 'task': '原始直连', 'topology': '3-agent',
                                  'level': 'L2', 'target_slot': 'Mid',
                                  'runtimes': [native_runtime('Top'), original_runtime, native_runtime('Low')]})
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)

            resumed = ScriptedAdapter(['重启后续接'])
            restarted_manager = RuntimeManager(
                harness_factories={'codex_cli': lambda: resumed}, home_root=Path(root) / 'new-homes')
            restarted = SessionService(store, restarted_manager)
            queue = restarted.subscribe(sid)
            store.append_event(sid, 'Mid', 'native_session_id', {
                'session_id': 'worker-must-not-win', 'worker_id': 'Top-T1'})
            restarted.append(sid, {'task': '恢复上下文', 'target_slot': 'Mid'})
            self.assertEqual(queue.get_nowait()['kind'], 'user_message')
            restarted.unsubscribe(sid, queue)
            controller = restarted.controllers[sid]
            await asyncio.wait_for(controller.task, timeout=3)
            self.assertEqual(resumed.calls[0][1]['session_ref'], f'native-{id(original)}')
            self.assertEqual(resumed.calls[0][1]['model_config'].model, 'original-model')
            self.assertIn('原始角色', resumed.calls[0][0])
            self.assertEqual(sum(item['calls'] for item in restarted.snapshot(sid)['usage']), 2)
            self.assertEqual(sum(item['calls'] for item in store.usage(sid)), 2)
            self.assertNotIn('runtime_snapshot_json', restarted.snapshot(sid))

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_append_rejects_harness_without_native_resume_before_user_event(self):
        async def scenario(root, store):
            top = ScriptedAdapter(['第一轮'])
            top.metadata = SimpleNamespace(supports_file_references=True, supports_resume=False,
                                           reasoning_efforts=(), default_reasoning_effort='')
            adapters = iter([top, ScriptedAdapter([])])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '首轮', 'topology': '2-agent',
                                  'level': 'L1', 'target_slot': 'Top',
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)
            with self.assertRaisesRegex(ValueError, '不支持原生续接'):
                service.append(sid, {'task': '不应执行', 'target_slot': 'Top'})
            self.assertEqual(len(top.calls), 1)
            self.assertFalse(any(event['kind'] == 'user_message' for event in service.events(sid)))

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_abort_while_gate_is_waiting(self):
        async def scenario(root, store):
            instances = [ScriptedAdapter(['方案']), ScriptedAdapter(['不应执行'])]
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: instances.pop(0)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': root, 'task': '等待审批', 'topology': '2-agent',
                                  'level': 'L3', 'runtimes': [native_runtime('Top'), native_runtime('Low')]})
            controller = service.controllers[sid]
            for _ in range(100):
                if controller.pending:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(controller.pending)
            self.assertTrue(controller.abort())
            await asyncio.wait_for(controller.task, timeout=3)
            snapshot = service.snapshot(sid)
            self.assertEqual(snapshot['state'], 'ABORTED_PAUSED')
            self.assertEqual(snapshot['error'], '')
            self.assertFalse(snapshot['pending'])
            self.assertEqual(snapshot['result'], '')

        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store))
            finally:
                store.close()

    def test_path_reference_reaches_every_turn_and_persists_safe_metadata(self):
        async def scenario(root, store, workspace, attachment, top, low):
            adapters = iter([top, low])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': str(workspace), 'task': '读取附件', 'topology': '2-agent',
                                  'level': 'L1', 'runtimes': [native_runtime('Top'), native_runtime('Low')],
                                  'attachments': [{'path': str(attachment)}]})
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)
            snapshot = service.snapshot(sid)
            self.assertEqual(snapshot['state'], 'DONE')
            self.assertEqual(snapshot['attachments'][0]['name'], attachment.name)
            self.assertNotIn('internal_path', str(snapshot))
            self.assertNotIn('path', snapshot['attachments'][0])
            self.assertEqual(len(top.calls), 2)
            self.assertEqual(len(low.calls), 1)
            for prompt, kwargs in top.calls + low.calls:
                self.assertIn(json.dumps(str(attachment.resolve()), ensure_ascii=False), prompt)
                self.assertNotIn('attachment-check-2026', prompt)
                self.assertEqual(kwargs['attachments'], ())
            self.assertEqual(list(workspace.iterdir()), [])
            historical = SessionService(store).snapshot(sid)
            self.assertEqual(historical['attachments'], snapshot['attachments'])
            self.assertNotIn(str(attachment), str(historical))

        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / 'workspace'
            workspace.mkdir()
            attachment = Path(root) / 'requirements.unknown'
            attachment.write_text('attachment-check-2026', encoding='utf-8')
            store = WorkbenchStore(Path(root) / 'appdata' / 'db.sqlite')
            try:
                asyncio.run(scenario(root, store, workspace, attachment, ScriptedAdapter([
                    json.dumps({'action': 'delegate', 'tasks': [{'id': 'T1', 'prompt': '读取附件'}]}, ensure_ascii=False),
                    approved_response('交付'),
                ]), ScriptedAdapter(['交付'])))
            finally:
                store.close()

    def test_direct_attachment_validates_only_the_target_adapter(self):
        async def scenario(root, store, workspace, attachment, top, low):
            adapters = iter([top, low])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            sid = service.create({'workspace': str(workspace), 'task': '只让 Top 读取', 'topology': '2-agent',
                                  'level': 'L1', 'target_slot': 'Top',
                                  'runtimes': [native_runtime('Top'), native_runtime('Low')],
                                  'attachments': [{'path': str(attachment)}]})
            await asyncio.wait_for(service.controllers[sid].task, timeout=3)
            self.assertEqual(service.snapshot(sid)['state'], 'DONE')
            self.assertEqual(len(top.calls), 1)
            self.assertEqual(low.calls, [])
            self.assertIn(json.dumps(str(attachment.resolve()), ensure_ascii=False), top.calls[0][0])

        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / 'workspace'
            workspace.mkdir()
            attachment = Path(root) / 'direct.txt'
            attachment.touch()
            store = WorkbenchStore(Path(root) / 'appdata' / 'db.sqlite')
            top, low = ScriptedAdapter(['PASS']), ScriptedAdapter(['不应执行'])
            low.metadata = SimpleNamespace(supports_file_references=False, supports_resume=True)
            try:
                asyncio.run(scenario(root, store, workspace, attachment, top, low))
            finally:
                store.close()

    def test_unsupported_reference_harness_fails_before_session_or_model_call(self):
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / 'workspace'
            workspace.mkdir()
            attachment = Path(root) / 'large.bin'
            attachment.touch()
            store = WorkbenchStore(Path(root) / 'appdata' / 'db.sqlite')
            top, low = ScriptedAdapter(['PASS']), ScriptedAdapter(['不应执行'])
            low.metadata = SimpleNamespace(supports_file_references=False)
            adapters = iter([top, low])
            manager = RuntimeManager(harness_factories={'codex_cli': lambda: next(adapters)},
                                     home_root=Path(root) / 'homes')
            service = SessionService(store, manager)
            with self.assertRaises(AttachmentError) as denied:
                service.create({'workspace': str(workspace), 'task': '读取文件', 'topology': '2-agent',
                                'level': 'L1', 'runtimes': [native_runtime('Top'), native_runtime('Low')],
                                'attachments': [{'path': str(attachment)}]})
            self.assertEqual(denied.exception.status_code, 415)
            self.assertEqual(store.list_sessions(), [])
            self.assertEqual((top.calls, low.calls), ([], []))
            store.close()

    def test_invalid_slot_order_does_not_create_session(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root) / 'db.sqlite')
            service = SessionService(store, RuntimeManager(home_root=Path(root) / 'homes'))
            with self.assertRaises(ValueError):
                service.create({'workspace': root, 'task': 'x', 'topology': '2-agent',
                                'runtimes': [native_runtime('Low'), native_runtime('Top')]})
            self.assertEqual(store.list_sessions(), [])
            store.close()


if __name__ == '__main__':
    unittest.main()
