"""Adapter contract tests (README §5.4): no real network, subprocess is stubbed."""
import asyncio
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters import (AgentAdapter, AuthProfile, EventKind, ModelConfig,
                                  ProviderMetadata, ProviderRegistry,
                                  QoderAdapter, Status, StreamEvent)


class FakeAdapter(AgentAdapter):
    metadata = ProviderMetadata(provider_id='fake', display_name='Fake')

    def __init__(self, health=Status(True, version='1.0'), auth=Status(True, 'ok')):
        self._health, self._auth = health, auth

    def check_health(self, profile):
        return self._health

    def check_auth(self, profile):
        return self._auth

    async def stream_turn(self, prompt, **kwargs):
        yield StreamEvent.message('echo:' + prompt)

    def abort(self):
        pass


def collect(agen):
    async def run():
        return [event async for event in agen]
    return asyncio.run(run())


class RegistryTest(unittest.TestCase):
    def test_register_get_list(self):
        reg = ProviderRegistry()
        adapter = FakeAdapter()
        reg.register(adapter)
        self.assertTrue(reg.has('fake'))
        self.assertIs(reg.get('fake'), adapter)
        self.assertEqual([m.provider_id for m in reg.metadata()], ['fake'])

    def test_duplicate_and_unknown(self):
        reg = ProviderRegistry()
        reg.register(FakeAdapter())
        with self.assertRaises(ValueError):
            reg.register(FakeAdapter())
        with self.assertRaises(KeyError):
            reg.get('missing')

    def test_probe_isolates_failures(self):
        reg = ProviderRegistry()
        reg.register(FakeAdapter(health=Status(False, 'no cli')))
        result = reg.probe(AuthProfile('fake'))
        self.assertFalse(result.ok)
        self.assertEqual(result.detail, 'no cli')

        class Boom(FakeAdapter):
            def check_health(self, profile):
                raise RuntimeError('crash')
        reg2 = ProviderRegistry()
        reg2.register(Boom())
        self.assertFalse(reg2.probe(AuthProfile('fake')).ok)

    def test_stream_contract(self):
        adapter = FakeAdapter()
        events = collect(adapter.stream_turn('hi'))
        self.assertEqual(events[0].kind, EventKind.MESSAGE)
        self.assertEqual(events[0].payload['text'], 'echo:hi')


class QoderCommandTest(unittest.TestCase):
    def setUp(self):
        self.adapter = QoderAdapter(cli_path='qoderclicn')
        self.profile = AuthProfile('qoder', options={'cli_path': 'qoderclicn'})

    def test_list_models_parses_cli_output_and_normalizes_auto(self):
        self.adapter._run = lambda *args, **kwargs: SimpleNamespace(
            stdout='MODEL\nAuto\nFast\nQwen4-Max\nFast\n'.encode())
        self.assertEqual(self.adapter.list_models(self.profile), ['auto', 'Fast', 'Qwen4-Max'])

    def test_list_models_falls_back_to_auto_for_empty_output(self):
        self.adapter._run = lambda *args, **kwargs: SimpleNamespace(stdout=b'MODEL\n---\n')
        self.assertEqual(self.adapter.list_models(self.profile), ['auto'])

    def build(self, **kwargs):
        return self.adapter._build('prompt', kwargs.get('context'), kwargs.get('attachments', ()),
                                   kwargs.get('model_config'), kwargs.get('permission_mode', 'default'),
                                   kwargs.get('session_ref'), self.profile)

    def test_text_only_disables_tools(self):
        args = self.build()
        self.assertIn('--tools', args)
        self.assertEqual(args[args.index('--tools') + 1], '')
        self.assertIn('--no-session-persistence', args)
        self.assertEqual(args[args.index('--output-format') + 1], 'stream-json')

    def test_persistent_workflow_has_workspace_and_no_ephemeral_flag(self):
        args = self.build(context={'workspace': 'D:/work', 'persist_session': True})
        self.assertNotIn('--no-session-persistence', args)
        self.assertEqual(args[args.index('--cwd') + 1], 'D:/work')

    def test_permission_modes_are_native_qoder_values(self):
        for mode in ('default', 'auto', 'bypass_permissions'):
            with self.subTest(mode=mode):
                args = self.build(permission_mode=mode, context={'text_only': False})
                self.assertEqual(args[args.index('--permission-mode') + 1], mode)
                self.assertNotIn('--tools', args)
                self.assertNotIn('--allowed-tools', args)

    def test_attachment_directories_extend_readonly_workspace(self):
        args = self.build(context={'workspace': 'D:/work', 'text_only': False,
                                   'attachment_dirs': ('D:/references',)})
        self.assertEqual(args[args.index('--add-dir') + 1], 'D:/references')

    def test_model_attach_resume_system(self):
        args = self.build(model_config=ModelConfig(model='qwen', reasoning_effort='high', context_window=1000),
                          attachments=('a.png',), session_ref='abc',
                          context={'system_prompt': '你是 Low'})
        for flag, value in [('--model', 'qwen'), ('--reasoning-effort', 'high'),
                            ('--context-window', '1000'), ('--attachment', 'a.png'),
                            ('--resume', 'abc'), ('--system-prompt', '你是 Low')]:
            self.assertEqual(args[args.index(flag) + 1], value)


class QoderStreamTest(unittest.TestCase):
    def setUp(self):
        self.adapter = QoderAdapter(cli_path='qoderclicn')

    def stub(self, raw, err='', code=0):
        class Proc:
            def __init__(self):
                self.stdin = io.BytesIO()
                self.stdout = io.BytesIO(raw.encode())
                self.stderr = io.BytesIO(err.encode())
                self.pid = 123

            def wait(self):
                return code

            def poll(self):
                return code

        self.adapter._spawn = lambda command, profile: Proc()

    def test_success_events(self):
        self.stub(json.dumps({'type': 'result', 'is_error': False, 'result': '正文',
                              'session_id': 'sid', 'total_credits': 0.01, 'usage': {}}))
        events = collect(self.adapter.stream_turn('prompt'))
        kinds = [e.kind for e in events]
        self.assertEqual(kinds, [EventKind.NATIVE_SESSION_ID, EventKind.MESSAGE, EventKind.USAGE])
        self.assertEqual(events[1].payload['text'], '正文')
        self.assertEqual(events[0].payload['session_id'], 'sid')

    def test_stream_json_exposes_native_tool_activity_once(self):
        records = [
            {'type': 'system', 'subtype': 'init', 'session_id': 'sid'},
            {'type': 'assistant', 'message': {'content': [
                {'type': 'thinking', 'thinking': '需要读取文件'}]}},
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'call-1', 'name': 'Read',
                 'input': {'file_path': 'D:/work/a.txt'}}]}},
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'call-1', 'content': '文件内容'}]}},
            {'type': 'assistant', 'message': {'content': [
                {'type': 'text', 'text': '中间正文不应重复交付'}]}},
            {'type': 'result', 'is_error': False, 'result': '最终正文', 'session_id': 'sid',
             'total_credits': 0.02, 'usage': {'output_tokens': 3}},
        ]
        self.stub('\n'.join(json.dumps(record, ensure_ascii=False) for record in records))
        events = collect(self.adapter.stream_turn('prompt'))
        self.assertEqual([event.kind for event in events], [
            EventKind.NATIVE_SESSION_ID, EventKind.THOUGHT, EventKind.TOOL_CALL,
            EventKind.TOOL_CALL, EventKind.PROGRESS, EventKind.MESSAGE, EventKind.USAGE])
        self.assertEqual(events[2].payload['phase'], 'item.started')
        self.assertEqual(events[2].payload['input']['file_path'], 'D:/work/a.txt')
        self.assertEqual(events[3].payload['phase'], 'item.completed')
        self.assertEqual(events[3].payload['output'], '文件内容')
        self.assertEqual([event.payload['text'] for event in events if event.kind == EventKind.MESSAGE],
                         ['最终正文'])

    def test_native_commentary_and_image_results_are_preserved_without_duplicate_final(self):
        records = [
            {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '我先查看图片。'}]}},
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'image-1', 'name': 'Read',
                 'input': {'file_path': 'D:/work/a.png'}}]}},
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'image-1', 'content': [
                    {'type': 'image', 'source': {'media_type': 'image/png', 'data': 'aW1hZ2U='}}]}]}},
            {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '图片中是验收编号 731。'}]}},
            {'type': 'result', 'is_error': False, 'result': '图片中是验收编号 731。', 'usage': {}},
        ]
        self.stub('\n'.join(json.dumps(record, ensure_ascii=False) for record in records))
        events = collect(self.adapter.stream_turn('prompt'))
        progress = [event.payload['text'] for event in events if event.kind == EventKind.PROGRESS]
        self.assertEqual(progress, ['我先查看图片。'])
        completed = [event for event in events if event.kind == EventKind.TOOL_CALL][-1]
        self.assertEqual(completed.payload['images'][0]['url'], 'data:image/png;base64,aW1hZ2U=')
        messages = [event.payload['text'] for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual(messages, ['图片中是验收编号 731。'])

    def test_repeated_commentary_prefix_moves_into_collapsible_process(self):
        records = [
            {'type': 'assistant', 'message': {'content': [
                {'type': 'text', 'text': '先整理过程。'}]}},
            {'type': 'assistant', 'message': {'content': [
                {'type': 'text', 'text': '本任务无需分派，直接给出最终答复。'}]}},
            {'type': 'result', 'is_error': False,
             'result': '本任务无需分派，直接给出最终答复。\n\n最终正文', 'usage': {}},
        ]
        self.stub('\n'.join(json.dumps(record, ensure_ascii=False) for record in records))
        events = collect(self.adapter.stream_turn('prompt'))
        progress = [event.payload['text'] for event in events if event.kind == EventKind.PROGRESS]
        self.assertEqual(progress, ['先整理过程。\n本任务无需分派，直接给出最终答复。'])
        messages = [event.payload['text'] for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual(messages, ['最终正文'])

    def test_image_source_url_is_preserved(self):
        records = [
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'image-url', 'name': 'Read',
                 'input': {'file_path': 'D:/work/red.png'}}]}},
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'image-url', 'content': [
                    {'type': 'image', 'source': {'type': 'url',
                     'url': 'https://example.invalid/red.png'}}]}]}},
            {'type': 'result', 'is_error': False, 'result': '红色图片', 'usage': {}},
        ]
        self.stub('\n'.join(json.dumps(record, ensure_ascii=False) for record in records))
        events = collect(self.adapter.stream_turn('prompt'))
        completed = [event for event in events if event.kind == EventKind.TOOL_CALL][-1]
        self.assertEqual(completed.payload['images'][0]['url'], 'https://example.invalid/red.png')

    def test_error_result(self):
        self.stub(json.dumps({'is_error': True, 'result': 'boom'}))
        events = collect(self.adapter.stream_turn('prompt'))
        self.assertEqual(events[-1].kind, EventKind.ERROR)
        self.assertIn('boom', events[-1].payload['text'])

    def test_not_logged_in(self):
        self.stub('', 'Not logged in · Please run /login')
        events = collect(self.adapter.stream_turn('prompt'))
        self.assertEqual(events[0].kind, EventKind.ERROR)
        self.assertIn('未登录', events[0].payload['text'])

    def test_invalid_json(self):
        self.stub('not json')
        events = collect(self.adapter.stream_turn('prompt'))
        self.assertEqual(events[0].kind, EventKind.ERROR)


if __name__ == '__main__':
    unittest.main()
