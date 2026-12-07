import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.app.adapters.base import AuthProfile
from backend.app.adapters.codex_cli import CodexAdapter, _RpcParser
from backend.app.sessions import SessionController


class NativeCapabilitiesTest(unittest.TestCase):
    def test_account_failure_does_not_trust_config_file(self):
        adapter = CodexAdapter()
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'config.toml').touch()
            profile = AuthProfile('codex_cli', options={'codex_home':folder})
            with patch.object(adapter, '_native_query', side_effect=TimeoutError):
                status = adapter.check_auth(profile)
                self.assertFalse(status.ok)
                self.assertIn('未知', status.detail)
            with patch.object(adapter, '_native_query', return_value=[{'account':None}]):
                self.assertIn('未登录', adapter.check_auth(profile).detail)

    def test_native_model_efforts_and_cache_fallback(self):
        adapter = CodexAdapter()
        pages = [{'data':[{'model':'model-a','supportedReasoningEfforts':[{'reasoningEffort':'minimal'}],
                           'defaultReasoningEffort':'minimal'}]}, {'data':[{'model':'model-b'}]}]
        with patch.object(adapter, '_native_query', return_value=pages):
            self.assertEqual(adapter.list_models(None), ['model-a','model-b'])
            self.assertEqual(adapter.model_details['model-a']['efforts'], ['minimal'])
            self.assertEqual(adapter.model_details['model-b']['efforts'], [])
        with tempfile.TemporaryDirectory() as folder, patch.object(adapter, '_native_query', side_effect=OSError):
            (Path(folder)/'models_cache.json').write_text(json.dumps({'models':[{'slug':'old'}]}))
            self.assertEqual(adapter.list_models(AuthProfile('codex_cli', options={'codex_home':folder})), ['old'])
            self.assertFalse(adapter.model_details)
            self.assertEqual(adapter.catalog_source, 'offline_cache')

    def test_interrupt_waits_for_completion_and_falls_back_on_timeout(self):
        adapter = CodexAdapter()
        adapter._proc = Mock(); adapter._proc.poll.return_value = None
        adapter._turn_ids = ('thread','turn')
        with patch.object(adapter, '_kill') as kill, patch.object(threading.Event, 'wait',return_value=True):
            adapter.abort()
            sent = json.loads(adapter._proc.stdin.write.call_args.args[0])
            self.assertEqual(sent['method'],'turn/interrupt')
            self.assertEqual(sent['params'],{'threadId':'thread','turnId':'turn'})
            kill.assert_not_called()
        with patch.object(adapter, '_kill') as kill, patch.object(threading.Event, 'wait',return_value=False):
            adapter.abort(); kill.assert_called_once_with(adapter._proc)

    def test_diff_is_latest_per_native_turn_not_concatenated(self):
        parser = _RpcParser()
        controller = SessionController('session',Mock(),Mock())
        for diff in ('initial','corrected',''):
            event, = parser.handle({'method':'turn/diff/updated','params':{'turnId':'native','diff':diff}})
            controller.emit('Top',event)
        self.assertEqual(len(controller.native_diffs),1)
        self.assertEqual(next(iter(controller.native_diffs.values()))['diff'],'')
        controller.store.append_event.assert_not_called()
