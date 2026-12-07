"""Role × harness × service route × auth composition tests."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters.base import AuthMode, AuthProfile, ModelConfig
from backend.app.adapters.codex_cli import CodexAdapter, _env as codex_env
from backend.app.adapters.qoder import _env as qoder_env
from backend.app.auth import AuthManager
from backend.app.runtime import (AuthScope, RouteKind, RoutePolicy, RuntimeManager,
                                 ServiceRoute, SlotRuntime)
from backend.app.security import Route


def direct(route_id, base, model, key, provider=''):
    return ServiceRoute(route_id, RouteKind.OPENAI, provider_id=provider,
                        auth_mode=AuthMode.API_KEY, base_url=base, model=model,
                        wire='responses', secret=key)


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.auth = AuthManager(Path(self.temp.name) / 'keys')

    def tearDown(self):
        self.temp.cleanup()

    def manager(self):
        return RuntimeManager(self.auth, home_root=Path(self.temp.name) / 'homes')

    def test_same_codex_harness_different_services(self):
        mid = SlotRuntime('Mid', 'codex_cli', direct('relay-a', 'https://a.example/v1', 'm-a', 'key-a'),
                          persona='评审', auth_scope=AuthScope.ISOLATED,
                          options={'cli_path': 'codex.exe'})
        low = SlotRuntime('Low', 'codex_cli', direct('relay-b', 'https://b.example/v1', 'm-b', 'key-b'),
                          persona='执行', auth_scope=AuthScope.ISOLATED,
                          options={'cli_path': 'codex.exe'})
        a, b = self.manager().compose(mid), self.manager().compose(low)
        self.assertIsNot(a.adapter, b.adapter)
        self.assertNotEqual(a.binding.persona, b.binding.persona)
        pa, pb = a.profiles.resolve(), b.profiles.resolve()
        self.assertEqual(pa.options['base_url'], 'https://a.example/v1')
        self.assertEqual(pb.options['base_url'], 'https://b.example/v1')
        self.assertNotEqual(pa.options['codex_home'], pb.options['codex_home'])
        args_a, _ = a.adapter._build('x', None, (), ModelConfig(), 'on-request', None, pa)
        args_b, _ = b.adapter._build('x', None, (), ModelConfig(), 'on-request', None, pb)
        joined_a, joined_b = ' '.join(args_a), ' '.join(args_b)
        self.assertIn('https://a.example/v1', joined_a)
        self.assertIn('https://b.example/v1', joined_b)
        params_a = a.adapter._thread_params({}, ModelConfig(), 'on-request', None, pa, 'D:/proj')
        params_b = b.adapter._thread_params({}, ModelConfig(), 'on-request', None, pb, 'D:/proj')
        self.assertEqual(params_a['model'], 'm-a')
        self.assertEqual(params_b['model'], 'm-b')
        self.assertNotIn('key-a', joined_a)
        self.assertNotIn('key-b', joined_b)
        self.assertEqual(codex_env('codex.exe', pa)['WORKBENCH_CODEX_API_KEY'], 'key-a')
        self.assertEqual(codex_env('codex.exe', pb)['WORKBENCH_CODEX_API_KEY'], 'key-b')
        self.assertEqual(codex_env('codex.exe', pa)['CODEX_HOME'], pa.options['codex_home'])

    def test_same_service_different_roles(self):
        route = direct('shared-relay', 'https://same.example/v1', 'same-model', 'same-key', 'vendor-x')
        mid = self.manager().compose(SlotRuntime('Mid', 'codex_cli', route, persona='架构'))
        low = self.manager().compose(SlotRuntime('Low', 'codex_cli', route, persona='执行'))
        self.assertIsNot(mid.adapter, low.adapter)
        self.assertEqual(mid.profiles.resolve().secret, 'same-key')
        self.assertEqual(low.profiles.resolve().secret, 'same-key')
        self.assertNotIn('codex_home', mid.profiles.resolve().options)
        self.assertEqual(mid.binding.route_id, 'vendor-x')
        self.assertEqual(mid.binding.harness_id, 'codex_cli')

    def test_named_qoder_pat_per_role(self):
        self.auth.save_key('mid-pat', 'mid-qoder')
        self.auth.save_key('low-pat', 'low-qoder')
        mid_route = ServiceRoute('qoder-mid', auth_mode=AuthMode.API_KEY, credential_ref='mid-qoder')
        low_route = ServiceRoute('qoder-low', auth_mode=AuthMode.API_KEY, credential_ref='low-qoder')
        mid = self.manager().compose(SlotRuntime('Mid', 'qoder', mid_route))
        low = self.manager().compose(SlotRuntime('Low', 'qoder', low_route))
        self.assertEqual(mid.profiles.resolve().secret, 'mid-pat')
        self.assertEqual(low.profiles.resolve().secret, 'low-pat')
        self.assertEqual(qoder_env(mid.profiles.resolve())['QODERCN_PERSONAL_ACCESS_TOKEN'], 'mid-pat')
        self.assertEqual(qoder_env(low.profiles.resolve())['QODERCN_PERSONAL_ACCESS_TOKEN'], 'low-pat')

    def test_ccswitch_always_follows_live(self):
        routes = [Route('p1', 'https://one.example/v1', 'm1', 'responses', 'k1')]
        auth = AuthManager(Path(self.temp.name) / 'cc-keys', route_reader=lambda: routes[0])
        manager = RuntimeManager(auth, home_root=Path(self.temp.name) / 'homes')
        route = ServiceRoute('cc', RouteKind.CCSWITCH, auth_mode=AuthMode.CCSWITCH)
        pinned = manager.compose(SlotRuntime('Mid', 'codex_cli', route,
                                             route_policy=RoutePolicy.SESSION_PINNED,
                                             options={'cli_path': 'codex.exe'}))
        live = manager.compose(SlotRuntime('Low', 'codex_cli', route,
                                           route_policy=RoutePolicy.FOLLOW_LIVE,
                                           options={'cli_path': 'codex.exe'}))
        self.assertEqual(pinned.profiles.resolve().secret, 'k1')
        self.assertEqual(live.profiles.resolve().secret, 'k1')
        routes[0] = Route('p2', 'https://two.example/v1', 'm2', 'chat', 'k2')
        self.assertEqual(pinned.profiles.resolve().secret, 'k2')
        self.assertEqual(pinned.profiles.resolve().options['model'], 'm2')
        self.assertEqual(live.profiles.resolve().secret, 'k2')
        self.assertEqual(live.profiles.resolve().options['base_url'], 'https://two.example/v1')
        args, _ = live.adapter._build('x', None, (), ModelConfig(), 'on-request', None,
                                      live.profiles.resolve())
        params = live.adapter._thread_params({}, ModelConfig(), 'on-request', None,
                                             live.profiles.resolve(), 'D:/proj')
        self.assertEqual(params['model'], 'm2')
        self.assertIn('wire_api="chat"', ' '.join(args))

    def test_unverified_or_insecure_combinations_fail_early(self):
        custom = direct('x', 'https://x.example/v1', 'm', 'k')
        with self.assertRaises(ValueError):
            self.manager().compose(SlotRuntime('Low', 'qoder', custom))
        with self.assertRaises(ValueError):
            self.manager().compose(SlotRuntime('Low', 'dsh', custom))
        isolated_qoder = self.manager().compose(SlotRuntime('Low', 'qoder', ServiceRoute('native'),
                                                            auth_scope=AuthScope.ISOLATED))
        qoder_profile = isolated_qoder.profiles.resolve()
        self.assertEqual(qoder_env(qoder_profile)['QODERCN_CONFIG_DIR'], qoder_profile.options['qoder_home'])
        with self.assertRaises(ValueError):
            self.manager().compose(SlotRuntime('Low', 'dsh', ServiceRoute('native'),
                                               auth_scope=AuthScope.ISOLATED))
        with self.assertRaises(ValueError):
            self.manager().compose(SlotRuntime('Low', 'codex_cli',
                                               ServiceRoute('bad', auth_mode=AuthMode.API_KEY)))
        with self.assertRaises(ValueError):
            self.manager().compose(SlotRuntime('Low', 'openai_compat',
                                               direct('bad', 'http://remote.example/v1', 'm', 'k')))
        with self.assertRaises(ValueError):
            self.manager().compose(SlotRuntime('Low', 'codex_cli', custom,
                                               route_policy='sometimes'))

    def test_native_permission_defaults_and_validation(self):
        qoder = self.manager().compose(SlotRuntime('Top', 'qoder', ServiceRoute('qoder')))
        codex = self.manager().compose(SlotRuntime('Low', 'codex_cli', ServiceRoute('codex')))
        dsh = self.manager().compose(SlotRuntime('Low', 'dsh', ServiceRoute('dsh')))
        self.assertEqual(qoder.binding.permission_preset, 'default')
        self.assertEqual(codex.binding.permission_preset, 'on-request')
        self.assertEqual(dsh.binding.permission_preset, 'workspace-write')
        self.assertEqual(qoder.binding.model_config.reasoning_effort, 'medium')
        self.assertEqual(codex.binding.model_config.reasoning_effort, '')
        self.assertEqual(dsh.binding.model_config.reasoning_effort, 'high')
        self.assertEqual(qoder.adapter.metadata.reasoning_efforts, ('low', 'medium', 'high'))
        self.assertEqual(codex.adapter.metadata.reasoning_efforts, ('low', 'medium', 'high', 'xhigh'))
        with self.assertRaisesRegex(ValueError, '不支持推理强度'):
            self.manager().compose(SlotRuntime(
                'Top', 'qoder', ServiceRoute('qoder'),
                model_config=ModelConfig(reasoning_effort='auto')))
        with self.assertRaisesRegex(ValueError, '不支持推理强度'):
            self.manager().compose(SlotRuntime(
                'Low', 'dsh', ServiceRoute('dsh'),
                model_config=ModelConfig(reasoning_effort='medium')))
        with self.assertRaisesRegex(ValueError, '不支持权限模式'):
            self.manager().compose(SlotRuntime('Top', 'qoder', ServiceRoute('qoder'),
                                               permission_preset='read-only'))
        with self.assertRaisesRegex(ValueError, '不支持权限模式'):
            self.manager().compose(SlotRuntime('Low', 'dsh', ServiceRoute('dsh'),
                                               permission_preset='full-auto'))

    def test_credential_name_cannot_escape_store(self):
        with self.assertRaises(ValueError):
            self.auth.save_key('x', '../outside')


if __name__ == '__main__':
    unittest.main()
