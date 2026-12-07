import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.store import WorkbenchStore


class NativeHandoffTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = WorkbenchStore(self.root / 'db.sqlite')
        self.addCleanup(self.store.close)
        manager = Mock()
        manager.compose.return_value.profiles.resolve.return_value = SimpleNamespace(secret='', options={})
        self.session = self.store.create_session(workspace=str(self.root), task='task', topology='2-agent',
            high_order_mode='dual_gate', level='L1', state='ABORTED_PAUSED', runtime_snapshot={'runtimes':[
                {'slot':'Top','harness_id':'codex_cli'}, {'slot':'Low','harness_id':'qoder'}]})
        self.path = f'/api/sessions/{self.session}'
        self.client = TestClient(create_app(store=self.store, runtime_manager=manager, token='check'))
        self.addCleanup(self.client.close)
        self.client.headers['Authorization'] = 'Bearer check'

    @patch('backend.app.native_handoff.subprocess.Popen')
    @patch('backend.app.native_handoff.qoder_cli', return_value='qoder.exe')
    @patch('backend.app.native_handoff.desktop_cli', return_value='codex.exe')
    def test_native_launches_are_confirmed_scoped_and_not_results(self, desktop, qoder, spawn):
        self.store.append_event(self.session,'Low','native_session_id',{'session_id':'previous'})
        self.store.append_event(self.session,'User','user_message',{'text':'new turn'})
        self.store.append_event(self.session,'Low','native_session_id',{'session_id':'current','worker_id':'worker'})
        endpoint = self.path+'/native-actions'
        actions = self.client.get(endpoint).json()['actions']
        self.assertEqual([item['kind'] for item in actions], ['desktop','rewind'])
        self.assertEqual(actions[1]['native'], 'current')
        for body in ({'action':actions[0]}, {'confirm':True,'action':dict(actions[1],native='previous')}):
            self.assertEqual(self.client.post(endpoint,json=body).status_code,400)
        spawn.assert_not_called()
        for action in actions:
            self.assertEqual(self.client.post(endpoint,json={'confirm':True,'action':action}).json(),{'status':'launched'})
        self.assertEqual(spawn.call_args_list[0].args[0], ['codex.exe','app',str(self.root)])
        self.assertEqual(spawn.call_args_list[1].args[0], ['qoder.exe','--cwd',str(self.root),'--resume','current','--permission-mode','default'])
        self.assertNotIn('WORKBENCH_TOKEN', spawn.call_args_list[1].kwargs['env'])
        self.assertEqual(self.store.get_session(self.session)['state'], 'ABORTED_PAUSED')

    @patch('backend.app.native_handoff.desktop_cli', return_value=None)
    @patch('backend.app.native_handoff.qoder_cli', return_value=None)
    def test_missing_native_capability_has_no_local_fallback(self, qoder, desktop):
        self.assertEqual(self.client.get(self.path+'/native-actions').json(), {'actions':[]})
        for endpoint in ('restore','window'):
            self.assertIn(self.client.post(self.path+'/'+endpoint,json={'confirm':True}).status_code,(404,405))

    @patch('backend.app.native_tasks.os.startfile', create=True)
    @patch('backend.app.native_tasks.registered', return_value=True)
    def test_native_drafts_only_transfer_workspace_and_task(self, registered, launch):
        endpoint = '/api/native-tasks'
        self.assertEqual(self.client.get(endpoint).json()['harnesses'], ['codex_cli', 'qoder'])
        self.assertEqual(self.client.get(self.path).json()['slot_harnesses'], {'Top':'codex_cli','Low':'qoder'})
        task = '验证 A&B + 中文 #1\n?path=C:%20'
        for harness, scheme, route in [('codex_cli','codex','threads/new'), ('qoder','qoder-cn','chat/insert')]:
            for mode, hint in [('browser','内置浏览器'), ('computer','Computer Use')]:
                body = dict(confirm=True, harness=harness, task=task, workspace=str(self.root), mode=mode)
                self.assertEqual(self.client.post(endpoint,json=body).json(), {'status':'draft_requested'})
                url = urlsplit(launch.call_args.args[0])
                self.assertEqual((url.scheme, url.netloc+url.path), (scheme, route))
                params = parse_qs(url.query)
                self.assertEqual(set(params), {'prompt','path'} if harness=='codex_cli' else {'text'})
                prompt = params.get('prompt', params.get('text'))[0]
                self.assertTrue(prompt.endswith(task))
                self.assertIn(hint, prompt)
                if harness=='codex_cli':
                    self.assertEqual(params['path'], [str(self.root.resolve())])
                else:
                    self.assertIn(str(self.root.resolve()), prompt)
        self.assertEqual(len(self.store.list_sessions()), 1)
        self.assertEqual(self.store.events(self.session), [])
        self.store.save_slot_runtimes({}, default_workspace=str(self.root))
        self.assertEqual(self.client.post(endpoint, json={**body, 'workspace': '', 'harness': 'codex_cli'}).json(),
                         {'status':'draft_requested'})
        self.assertEqual(parse_qs(urlsplit(launch.call_args.args[0]).query)['path'], [str(self.root.resolve())])

    @patch('backend.app.native_tasks.os.startfile', create=True)
    @patch('backend.app.native_tasks.registered', return_value=True)
    def test_native_draft_rejections_never_launch(self, registered, launch):
        endpoint = '/api/native-tasks'
        body = dict(confirm=True, harness='codex_cli', mode='browser', task='task', workspace=str(self.root))
        for change in [dict(confirm=False), dict(harness='openai_compat'), dict(harness='dsh'), dict(mode='shell'),
                       dict(workspace='.'), dict(workspace=str(self.root/'missing')), dict(task=' '), dict(task='界'*8000)]:
            self.assertEqual(self.client.post(endpoint,json={**body,**change}).status_code,400)
        self.assertEqual(self.client.post(endpoint,json=body,headers={'Authorization':''}).status_code,401)
        registered.return_value = False
        self.assertEqual(self.client.get(endpoint).json()['harnesses'], [])
        self.assertEqual(self.client.post(endpoint,json=body).status_code,400)
        registered.return_value = True
        controller = Mock()
        controller.task.done.return_value = False
        controller.dispatcher.workspace = str(self.root/'subproject')
        self.client.app.state.service.controllers['running'] = controller
        self.assertEqual(self.client.post(endpoint,json=body).status_code,400)
        launch.assert_not_called()
