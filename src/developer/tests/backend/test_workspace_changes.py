import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.store import WorkbenchStore
from run_evidence import workspace_snapshot, file_changes


class WorkspaceChangesTests(unittest.TestCase):
    def test_diff_and_incomplete_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path/'remove.txt').touch()
            (path/'change.py').write_text('before\n')
            before = workspace_snapshot(root)
            (path/'remove.txt').unlink()
            (path/'add.md').write_text('new')
            (path/'change.py').write_text('after\n')
            after = workspace_snapshot(root)
            report = file_changes(before, after)
            self.assertTrue(report['complete'])
            self.assertEqual([item['status'] for item in report['files']], ['added', 'modified', 'deleted'])
            self.assertIn('+after', report['files'][1]['diff'])
            partial = file_changes((before[0], False), after)
            self.assertFalse(partial['complete'])
            self.assertEqual(partial['files'][0]['status'], 'unknown')

    def test_authenticated_picker_and_round_history(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkbenchStore(Path(root)/'db.sqlite')
            try:
                session = store.create_session(workspace=root, task='example', topology='2-agent',
                                               high_order_mode='dual_gate', level='L1', state='DONE')
                report = {'complete': True, 'files': []}
                store.save_changes(session, report)
                store.save_changes(session, dict(report, complete=False))
                with TestClient(create_app(store=store, token='test-token')) as client:
                    self.assertEqual(client.post('/api/workspace/pick').status_code, 401)
                    client.headers['Authorization'] = 'Bearer test-token'
                    with patch('backend.app.main.pick_attachment_paths', side_effect=[[root], []]) as pick:
                        self.assertEqual(client.post('/api/workspace/pick').json()['path'], root)
                        self.assertIsNone(client.post('/api/workspace/pick').json()['path'])
                        pick.assert_called_with(directory=True)
                    route = f'/api/sessions/{session}/changes'
                    self.assertEqual(client.get(route).json()['round'], 2)
                    self.assertEqual(client.get(route+'?number=1').json()['report'], report)
                    self.assertEqual(client.get(route+'?number=3').status_code, 404)
            finally:
                store.close()
