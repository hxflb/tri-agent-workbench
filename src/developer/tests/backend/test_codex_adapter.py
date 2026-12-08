"""Codex app-server adapter contract tests with fake JSON-RPC processes."""
import asyncio
import base64
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters import AuthProfile, EventKind, ModelConfig
from backend.app.adapters.codex_cli import CodexAdapter, _RpcParser
from backend.app.adapters.openai_compat import OpenAICompatAdapter


def collect(agen):
    async def run():
        return [event async for event in agen]
    return asyncio.run(run())


def ndjson(obj):
    return (json.dumps(obj, ensure_ascii=False) + '\n').encode('utf-8')


def response(request_id, result):
    return {'id': request_id, 'result': result}


def item_message(method, item_id, text='', phase='final_answer'):
    return {'method': method, 'params': {'item': {
        'id': item_id, 'type': 'agentMessage', 'text': text, 'phase': phase}}}


class NonClosingBuffer(io.BytesIO):
    def close(self):
        pass


class FakeProc:
    def __init__(self, lines, code=0):
        self.stdin = NonClosingBuffer()
        self.stdout = io.BytesIO(b''.join(lines))
        self.stderr = io.BytesIO()
        self.pid = 4242
        self._code = code

    def wait(self):
        return self._code

    def poll(self):
        return self._code

    def requests(self):
        return [json.loads(line) for line in self.stdin.getvalue().decode('utf-8').splitlines()]


def rpc_lines(notifications=(), thread_id='thread-1'):
    return [
        ndjson(response(1, {})),
        ndjson(response(2, {'thread': {'id': thread_id}})),
        ndjson(response(3, {'turn': {'id': 'turn-1'}})),
        *(ndjson(message) for message in notifications),
    ]


class CodexCommandTest(unittest.TestCase):
    def setUp(self):
        self.adapter = CodexAdapter(cli_path='codex.exe')
        self.profile = AuthProfile('codex_cli', options={'cli_path': 'codex.exe'})

    def build(self, **kw):
        return self.adapter._build('task', kw.get('context'), kw.get('attachments', ()),
                                   kw.get('model_config'), kw.get('permission_mode', 'on-request'),
                                   kw.get('session_ref'), self.profile)

    def test_base_command(self):
        args, workspace = self.build(context={'workspace': 'D:/proj'})
        self.assertEqual(args, ['codex.exe', '-a', 'on-request', '-s', 'workspace-write', 'app-server'])
        self.assertEqual(workspace, 'D:/proj')

    def test_native_permission_modes(self):
        self.assertIn('--approve-for-me', self.build(permission_mode='approve-for-me')[0])
        self.assertIn('--dangerously-bypass-approvals-and-sandbox',
                      self.build(permission_mode='dangerously-bypass-approvals-and-sandbox')[0])

    def test_thread_model_resume_and_ephemeral(self):
        args, workspace = self.build(context={'workspace': 'D:/proj'},
                                    model_config=ModelConfig(model='gpt-5'))
        del args
        params = self.adapter._thread_params({}, ModelConfig(model='gpt-5'), 'on-request', None,
                                             self.profile, 'D:/proj')
        self.assertEqual(params['model'], 'gpt-5')
        self.assertEqual(params['cwd'], 'D:/proj')
        self.assertTrue(params['ephemeral'])
        params = self.adapter._thread_params({'persist_session': True}, ModelConfig(), 'on-request',
                                             'thread-9', self.profile, workspace)
        self.assertEqual(params['threadId'], 'thread-9')
        self.assertNotIn('ephemeral', params)

    def test_attachments_and_effort_use_turn_input(self):
        content = self.adapter._turn_input('task', ('a.png', 'b.png'))
        self.assertEqual(content[0], {'type': 'text', 'text': 'task', 'text_elements': []})
        self.assertEqual(content[1:], [
            {'type': 'localImage', 'path': 'a.png'},
            {'type': 'localImage', 'path': 'b.png'}])

    def test_custom_provider_and_mcp_are_preserved(self):
        profile = AuthProfile('codex_cli', auth_mode='ccswitch', secret='test-key', options={
            'cli_path': 'codex.exe', 'base_url': 'https://models.example/v1', 'wire': 'responses'})
        args, _ = self.adapter._build('task', {'mcp_delegation': {
            'url': 'http://127.0.0.1/internal', 'session_id': 's', 'slot': 'Top'}}, (), None,
            'on-request', None, profile)
        joined = ' '.join(args)
        self.assertIn('model_providers.workbench.base_url', joined)
        self.assertIn('mcp_servers.workbench.command', joined)
        self.assertNotIn('test-key', joined)
        self.assertEqual(args[-1], 'app-server')

    def test_ccswitch_models_come_from_live_route(self):
        profile = AuthProfile('codex_cli', auth_mode='ccswitch', secret='test-key', options={
            'base_url': 'https://models.example/v1', 'model': 'live-a', 'wire': 'responses'})
        with patch.object(OpenAICompatAdapter, 'list_models', return_value=('live-a', 'live-b')) as query:
            self.assertEqual(self.adapter.list_models(profile), ['live-a', 'live-b'])
        query.assert_called_once_with(profile)


class CodexParseTest(unittest.TestCase):
    def setUp(self):
        self.parser = _RpcParser()

    def handle(self, message):
        return self.parser.handle(message)

    def test_native_final_deltas_and_single_authoritative_message(self):
        events = self.handle(item_message('item/started', 'a1', phase='final_answer'))
        self.assertEqual(events, [])
        deltas = []
        for text in ('实时', '流式', '输出'):
            deltas.extend(self.handle({'method': 'item/agentMessage/delta',
                                       'params': {'itemId': 'a1', 'delta': text}}))
        self.assertTrue(all(event.payload['delta'] for event in deltas))
        completed = self.handle(item_message('item/completed', 'a1', '实时流式输出'))
        self.assertEqual(''.join(event.payload['text'] for event in deltas), '实时流式输出')
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].kind, EventKind.MESSAGE)
        self.assertEqual(completed[0].payload['text'], '实时流式输出')
        self.assertTrue(completed[0].payload['final'])

    def test_commentary_is_progress_not_message(self):
        self.handle(item_message('item/started', 'a1', phase='commentary'))
        self.assertEqual(self.handle({'method': 'item/agentMessage/delta',
                                      'params': {'itemId': 'a1', 'delta': '先分析'}}), [])
        events = self.handle(item_message('item/completed', 'a1', '先分析', 'commentary'))
        self.assertEqual(events[0].kind, EventKind.PROGRESS)
        self.assertEqual(events[0].payload['text'], '先分析')

    def test_phase_less_messages_keep_legacy_progress_semantics(self):
        self.assertEqual(self.handle(item_message('item/completed', 'a1', '先分析。', None)), [])
        events = self.handle(item_message('item/completed', 'a2', '再检查。', None))
        self.assertEqual(events[0].kind, EventKind.PROGRESS)
        self.assertEqual(events[0].payload['text'], '先分析。')
        events = self.handle(item_message('item/completed', 'tool', '最终结论', None))
        self.assertEqual(events[0].payload['text'], '再检查。')
        self.assertEqual(self.parser.finish()[0].payload['text'], '最终结论')

    def test_reasoning_deltas_are_not_duplicated_on_completion(self):
        events = self.handle({'method': 'item/reasoning/textDelta',
                              'params': {'itemId': 'r1', 'delta': '思考'}})
        self.assertEqual(events[0].kind, EventKind.THOUGHT)
        self.assertTrue(events[0].payload['delta'])
        self.assertEqual(self.handle({'method': 'item/completed', 'params': {'item': {
            'id': 'r1', 'type': 'reasoning', 'summary': ['思考'], 'content': []}}}), [])

    def test_command_image_file_and_usage_details(self):
        command = self.handle({'method': 'item/completed', 'params': {'item': {
            'id': 'c1', 'type': 'commandExecution', 'command': 'pytest',
            'exitCode': 1, 'aggregatedOutput': 'fail'}}})[0]
        self.assertEqual(command.kind, EventKind.TOOL_CALL)
        self.assertEqual(command.payload['exit_code'], 1)
        self.assertEqual(command.payload['output'], 'fail')
        image = self.handle({'method': 'item/completed', 'params': {'item': {
            'id': 'i1', 'type': 'imageView', 'path': 'D:/work/image.png'}}})[0]
        self.assertEqual(image.payload['subject'], 'D:/work/image.png')
        usage = self.handle({'method': 'thread/tokenUsage/updated', 'params': {'tokenUsage': {
            'last': {'inputTokens': 3, 'outputTokens': 2}, 'modelContextWindow': 1000}}})[0]
        self.assertEqual(usage.kind, EventKind.USAGE)
        self.assertEqual(usage.payload['usage']['inputTokens'], 3)
        self.assertEqual(usage.payload['model_context_window'], 1000)

    def test_completed_image_view_adds_local_preview(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'split.png'
            data = b'\x89PNG\r\n\x1a\npreview'
            path.write_bytes(data)
            item = {'id': 'i2', 'type': 'imageView', 'path': str(path)}
            started = self.handle({'method': 'item/started', 'params': {'item': item}})[0]
            self.assertNotIn('images', started.payload)
            completed = self.handle({'method': 'item/completed', 'params': {'item': item}})[0]
            encoded = base64.b64encode(data).decode('ascii')
            self.assertEqual(completed.payload['images'], [
                {'url': f'data:image/png;base64,{encoded}', 'alt': 'split.png'}])

    def test_mcp_tool_call_error_and_status_are_preserved(self):
        event = self.handle({'method': 'item/completed', 'params': {'item': {
            'id': 'm1', 'type': 'mcpToolCall', 'server': 'workbench', 'tool': 'delegate_task',
            'status': 'failed', 'error': {'message': 'rejected'}}}})[0]
        self.assertEqual(event.payload['status'], 'failed')
        self.assertEqual(event.payload['server'], 'workbench')
        self.assertEqual(event.payload['tool'], 'delegate_task')
        self.assertIn('rejected', event.payload['error'])

    def test_turn_failure_and_retryable_error(self):
        progress = self.handle({'method': 'error', 'params': {
            'error': {'message': 'retrying'}, 'willRetry': True}})[0]
        self.assertEqual(progress.kind, EventKind.PROGRESS)
        failed = self.handle({'method': 'turn/completed', 'params': {'turn': {
            'status': 'failed', 'error': {'message': 'bad'}}}})[0]
        self.assertEqual(failed.kind, EventKind.ERROR)
        self.assertEqual(failed.payload['text'], 'bad')


class CodexStreamTest(unittest.TestCase):
    def setUp(self):
        self.adapter = CodexAdapter(cli_path='codex.exe')
        self.profile = AuthProfile('codex_cli', options={'cli_path': 'codex.exe'})
        self.proc = None

    def run_with(self, notifications, code=0, **kwargs):
        self.proc = FakeProc(rpc_lines(notifications, kwargs.get('session_ref') or 'thread-1'), code)
        self.adapter._spawn = lambda *args, **spawn_kwargs: self.proc
        return collect(self.adapter.stream_turn('task', profile=self.profile, **kwargs))

    def test_success_stream_preserves_delta_order(self):
        events = self.run_with([
            item_message('item/started', 'a1', phase='final_answer'),
            {'method': 'item/agentMessage/delta', 'params': {'itemId': 'a1', 'delta': '你'}},
            {'method': 'item/agentMessage/delta', 'params': {'itemId': 'a1', 'delta': '好'}},
            item_message('item/completed', 'a1', '你好'),
            {'method': 'thread/tokenUsage/updated', 'params': {'tokenUsage': {'last': {'totalTokens': 2}}}},
            {'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}},
        ], model_config=ModelConfig(model='gpt-5', reasoning_effort='high'))
        self.assertEqual(events[0].kind, EventKind.NATIVE_SESSION_ID)
        messages = [event for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual([event.payload['text'] for event in messages], ['你', '好', '你好'])
        self.assertTrue(all(event.payload.get('delta') for event in messages[:-1]))
        self.assertTrue(messages[-1].payload['final'])
        requests = self.proc.requests()
        self.assertEqual([request.get('method') for request in requests], [
            'initialize', 'initialized', 'thread/start', 'turn/start'])
        self.assertEqual(requests[2]['params']['model'], 'gpt-5')
        self.assertEqual(requests[3]['params']['effort'], 'high')
        self.assertEqual(requests[3]['params']['input'][0]['text'], 'task')

    def test_resume_and_local_image(self):
        self.run_with([
            item_message('item/completed', 'a1', '完成'),
            {'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}},
        ], session_ref='thread-9', attachments=('a.png',))
        requests = self.proc.requests()
        self.assertEqual(requests[2]['method'], 'thread/resume')
        self.assertEqual(requests[2]['params']['threadId'], 'thread-9')
        self.assertEqual(requests[3]['params']['threadId'], 'thread-9')
        self.assertEqual(requests[3]['params']['input'][1], {'type': 'localImage', 'path': 'a.png'})

    def test_permission_request_is_forwarded_without_implicit_approval(self):
        events = self.run_with([
            {'id': 41, 'method': 'item/commandExecution/requestApproval', 'params': {'command': 'safe-check'}},
            item_message('item/completed', 'a1', '完成'),
            {'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}},
        ])
        permission = next(event for event in events if event.kind == EventKind.PERMISSION_REQUEST)
        self.assertEqual(permission.payload['request_id'], 41)
        self.assertEqual(permission.payload['text'], 'safe-check')
        self.assertFalse(any(request.get('id') == 41 for request in self.proc.requests()))

    def test_resolve_permission_writes_protocol_decision(self):
        self.proc = FakeProc([])
        self.proc._code = None
        self.adapter._proc = self.proc
        self.adapter._permission_requests[41] = {
            'id': 41, 'method': 'item/commandExecution/requestApproval', 'params': {}}
        self.assertTrue(self.adapter.resolve_permission(41, True))
        self.assertEqual(self.proc.requests()[-1], {'id': 41, 'result': {'decision': 'accept'}})
        self.assertFalse(self.adapter.resolve_permission(41, False))

    def test_nonzero_exit_reports_error(self):
        events = self.run_with([
            item_message('item/completed', 'a1', 'x'),
            {'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}},
        ], code=2)
        self.assertEqual(events[-1].kind, EventKind.ERROR)
        self.assertIn('退出码 2', events[-1].payload['text'])

    def test_rpc_error_is_reported(self):
        self.proc = FakeProc([ndjson({'id': 1, 'error': {'message': 'initialize failed'}})])
        self.adapter._spawn = lambda *args, **kwargs: self.proc
        events = collect(self.adapter.stream_turn('task', profile=self.profile))
        self.assertEqual(events[-1].kind, EventKind.ERROR)
        self.assertIn('initialize failed', events[-1].payload['text'])


if __name__ == '__main__':
    unittest.main()
