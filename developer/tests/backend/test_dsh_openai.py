"""DSH + OpenAI-compatible adapter contract tests (recorded NDJSON / SSE replay)."""
import asyncio
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters import AuthProfile, EventKind, ModelConfig, StreamEvent
from backend.app.adapters.dsh_cli import DshAdapter, _LIVE_PATCH, _parse, _wrap
from backend.app.adapters.openai_compat import OpenAICompatAdapter


def collect(agen):
    async def run():
        return [e async for e in agen]
    return asyncio.run(run())


def line(obj):
    return (json.dumps(obj) + '\n').encode()


class FakeProc:
    def __init__(self, lines, code=0):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(b''.join(lines))
        self.stderr = io.BytesIO()
        self.pid = 77
        self._code = code

    def wait(self):
        return self._code

    def poll(self):
        return self._code


class DshTest(unittest.TestCase):
    def setUp(self):
        self.adapter = DshAdapter(cli_path=r'D:\DeepSeek Harness\dsh.cmd')
        self.profile = AuthProfile('dsh', secret='sk-test',
                                   options={'cli_path': r'D:\DeepSeek Harness\dsh.cmd'})

    def test_wrap_cmd(self):
        self.assertEqual(_wrap('dsh.cmd')[:2], ['cmd.exe', '/c'])
        self.assertEqual(_wrap('dsh.exe'), ['dsh.exe'])

    def test_build_and_env(self):
        args, workspace = self.adapter._build({'workspace': 'D:/proj'}, (), None, 'session-1', self.profile)
        self.assertEqual(args[:2], ['cmd.exe', '/c'])
        self.assertEqual(args[:6], ['cmd.exe', '/c', r'D:\DeepSeek Harness\dsh.cmd',
                                    '--profile', 'headless', '--patch'])
        self.assertEqual(Path(args[6]), _LIVE_PATCH)
        self.assertIn('--json', args)
        self.assertLess(args.index('--json'), args.index('--session-id'))
        self.assertTrue(all(index < args.index('--json') for index, value in enumerate(args)
                            if value == '--patch'))
        self.assertEqual(args[-3:], ['--session-id', 'session-1', '-'])
        self.assertEqual(workspace, 'D:/proj')
        self.assertEqual(self.adapter._env(self.profile)['DEEPSEEK_API_KEY'], 'sk-test')
        self.assertEqual(self.adapter._env(self.profile)['DSH_PERMISSION_MODE'], 'workspace-write')

    def test_native_permission_modes(self):
        for mode in ('read-only', 'workspace-write', 'danger-full-access'):
            with self.subTest(mode=mode):
                self.assertEqual(self.adapter._env(self.profile, mode)['DSH_PERMISSION_MODE'], mode)

    def test_model_catalog(self):
        self.assertEqual(self.adapter.list_models(self.profile),
                         ['deepseek-flash', 'deepseek-v4-pro'])
        self.assertEqual(self.adapter.metadata.reasoning_efforts, ('off', 'low', 'high', 'max'))
        self.assertEqual(self.adapter.metadata.default_reasoning_effort, 'high')

    def test_model_and_reasoning_patch(self):
        with tempfile.TemporaryDirectory() as root:
            profile = AuthProfile('dsh', auth_mode='api_key', secret='sk-test', options={
                'cli_path': r'D:\DeepSeek Harness\dsh.cmd', 'temp_dir': root})
            args, _ = self.adapter._build({'workspace': 'D:/proj'}, (),
                                          ModelConfig(model='deepseek-v4-pro', reasoning_effort='max'),
                                          None, profile)
            patch_indexes = [index for index, value in enumerate(args) if value == '--patch']
            self.assertEqual(len(patch_indexes), 2)
            patch = Path(args[patch_indexes[-1] + 1])
            self.assertLess(patch_indexes[-1], args.index('--json'))
            self.assertEqual(patch.parent, Path(root))
            self.assertEqual(json.loads(patch.read_text('utf-8')), [{
                'id': 'agent-default-model', 'name': '@deepseek-ai/dsh-agent-default-model',
                'config': {'provider': 'deepseek-official', 'model': 'deepseek-v4-pro',
                           'reasoningEffort': 'max'},
            }])
            self.adapter._clear_model_patch()
            self.assertFalse(patch.exists())

    def test_user_patch_is_a_launcher_argument(self):
        profile = AuthProfile('dsh', secret='sk-test', options={
            'cli_path': r'D:\DeepSeek Harness\dsh.cmd', 'patches': ['D:/profiles/readonly.yml']})
        args, _ = self.adapter._build({}, (), None, None, profile)
        patch_indexes = [index for index, value in enumerate(args) if value == '--patch']
        self.assertEqual([Path(args[index + 1]) for index in patch_indexes],
                         [_LIVE_PATCH, Path('D:/profiles/readonly.yml')])
        self.assertLess(patch_indexes[-1], args.index('--json'))
        self.assertEqual(args[-1], '-')

    def test_parse_live_delta_and_progress(self):
        message = _parse(line({'type': 'workbench.live_delta', 'kind': 'message',
                               'text': '逐字', 'attemptId': 4, 'revision': 7}))
        thought = _parse(line({'type': 'workbench.live_delta', 'kind': 'thought',
                               'text': '推理', 'attemptId': 4, 'revision': 8}))
        preamble = _parse(line({'type': 'workbench.tool_preamble', 'text': '先读取。'}))
        legacy_preamble = _parse(line({'type': 'workbench.progress', 'text': '先读取。'}))
        self.assertIsNone(message)
        self.assertEqual(thought.kind, EventKind.THOUGHT)
        self.assertTrue(thought.payload['delta'])
        self.assertEqual(preamble.kind, EventKind.THOUGHT)
        self.assertEqual(preamble.payload['text'], '先读取。')
        self.assertEqual(preamble.payload['source'], 'dsh_text')
        self.assertEqual(legacy_preamble.payload, {'text': '先读取。'})
        self.assertIsNone(_parse(line({'type': 'workbench.live_delta', 'kind': 'other', 'text': 'x'})))

    def test_parse_events(self):
        session = _parse(line({'type': 'session', 'sessionId': 'session-9'}))
        self.assertEqual(session.kind, EventKind.NATIVE_SESSION_ID)
        self.assertEqual(session.payload['session_id'], 'session-9')
        self.assertIsNone(_parse(line({'type': 'status', 'phase': 'step_start'})))
        progress = _parse(line({'type': 'status', 'phase': 'step_start', 'message': '准备读取文件'}))
        self.assertEqual(progress.kind, EventKind.PROGRESS)
        self.assertEqual(progress.payload['text'], '准备读取文件')
        error = _parse(line({'type': 'status', 'phase': 'turn_end',
                             'reason': {'kind': 'error', 'error': {'message': 'missing', 'code': 'MISSING_CREDENTIAL'}}}))
        self.assertEqual(error.kind, EventKind.ERROR)
        self.assertEqual(error.payload['text'], 'missing')
        final = _parse(line({'type': 'final', 'text': '完成'}))
        self.assertEqual(final.kind, EventKind.MESSAGE)
        self.assertIsNone(_parse(b'garbage'))

    def test_parse_native_thought_and_tool_details(self):
        thought = _parse(line({'type': 'thinking', 'thinking': '先检查图片'}))
        self.assertEqual(thought.kind, EventKind.THOUGHT)
        self.assertEqual(thought.payload['text'], '先检查图片')
        started = _parse(line({'type': 'tool_call', 'id': 'call-1', 'name': 'Bash',
                               'input': {'command': 'python --version'}}))
        completed = _parse(line({'type': 'tool_result', 'toolCallId': 'call-1', 'name': 'Bash',
                                 'output': {'stdout': 'Python 3.13'}}))
        self.assertEqual(started.payload['command'], 'python --version')
        self.assertEqual(completed.payload['phase'], 'item.completed')
        self.assertEqual(completed.payload['tool_use_id'], 'call-1')
        self.assertEqual(completed.payload['output'], '{"stdout": "Python 3.13"}')

    def test_parse_headless_mcp_call_id_and_error_status(self):
        started = _parse(line({'type': 'tool_call', 'callId': 'mcp-1',
                               'tool': 'mcp__panel__workbench_browser_open', 'input': {}}))
        completed = _parse(line({'type': 'tool_result', 'callId': 'mcp-1',
                                 'status': 'completed', 'result': 'Opened'}))
        failed = _parse(line({'type': 'tool_result', 'callId': 'mcp-2',
                              'status': 'error', 'result': 'Not permitted'}))
        self.assertEqual(started.payload['tool_use_id'], 'mcp-1')
        self.assertEqual(completed.payload['tool_use_id'], 'mcp-1')
        self.assertEqual(completed.payload['status'], 'completed')
        self.assertEqual(completed.payload['output'], 'Opened')
        self.assertEqual(failed.payload['tool_use_id'], 'mcp-2')
        self.assertEqual(failed.payload['status'], 'failed')

    def test_stream_success(self):
        spawned = {}

        def spawn(command, workspace, env):
            spawned.update(env=env)
            return FakeProc([
                line({'type': 'session', 'sessionId': 's'}),
                line({'type': 'status', 'phase': 'turn_start'}),
                line({'type': 'workbench.live_delta', 'kind': 'thought', 'text': '先想', 'attemptId': 1}),
                line({'type': 'workbench.live_delta', 'kind': 'message', 'text': '先读取文件。', 'attemptId': 1}),
                line({'type': 'workbench.tool_preamble', 'text': '先读取文件。'}),
                line({'type': 'tool_call', 'callId': 'read-1', 'tool': 'Read'}),
                line({'type': 'tool_result', 'callId': 'read-1', 'status': 'completed', 'result': '文件内容'}),
                line({'type': 'workbench.live_delta', 'kind': 'message', 'text': '你好', 'attemptId': 2}),
                line({'type': 'final', 'text': '你好'}),
            ])

        self.adapter._spawn = spawn
        events = collect(self.adapter.stream_turn('task', permission_mode='read-only', profile=self.profile))
        self.assertEqual([e.kind for e in events], [
            EventKind.NATIVE_SESSION_ID, EventKind.THOUGHT, EventKind.THOUGHT,
            EventKind.TOOL_CALL, EventKind.TOOL_CALL, EventKind.MESSAGE])
        messages = [event for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual([event.payload for event in messages], [{'text': '你好', 'final': True}])
        self.assertEqual(spawned['env']['DSH_PERMISSION_MODE'], 'read-only')

    def test_stream_missing_credential(self):
        self.adapter._spawn = lambda command, workspace, env: FakeProc([
            line({'type': 'status', 'phase': 'turn_end',
                  'reason': {'kind': 'error', 'error': {'message': 'no key', 'code': 'MISSING_CREDENTIAL'}}}),
            line({'type': 'final', 'text': ''}),
        ], code=1)
        events = collect(self.adapter.stream_turn('task', profile=self.profile))
        self.assertEqual(events[0].kind, EventKind.ERROR)
        self.assertEqual(events[-1].kind, EventKind.ERROR)
        self.assertIn('退出码 1', events[-1].payload['text'])

    def test_text_preview_and_settlement_are_distinct_from_reasoning(self):
        self.adapter._spawn = lambda *args: FakeProc([line(frame) for frame in (
            {'type': 'workbench.text_delta', 'attemptId': 'first', 'text': '工作进度'},
            {'type': 'thinking', 'text': '工作进度'},
            {'type': 'workbench.text_settled', 'attemptId': 'first', 'text': '工作进度'},
            {'type': 'tool_call', 'callId': 'one', 'tool': 'Read'},
            {'type': 'workbench.text_delta', 'attemptId': 'last', 'text': '正式答复'},
            {'type': 'workbench.text_settled', 'attemptId': 'last'},
            {'type': 'final', 'text': '正式答复'},
        )])
        events = collect(self.adapter.stream_turn('task', profile=self.profile))
        self.assertTrue(events[0].payload['delta'])
        self.assertTrue(events[1].payload['committed'])
        self.assertEqual(events[2].payload['phase'], 'confirmed')
        self.assertEqual(events[-2].payload['phase'], 'discarded')
        self.assertEqual(events[-1], StreamEvent.message('正式答复'))

    def test_marked_final_keeps_preface_out_of_result(self):
        proc = FakeProc([line({'type': 'final', 'text': (
            "I've confirmed the Bilibili ranking.\n\n[[WORKBENCH_FINAL]]\r\n## 结果确认\n\n榜首如下。"
        )})])
        prompt = io.BytesIO()
        proc.stdin = prompt
        prompt.close = lambda: None
        self.adapter._spawn = lambda *args: proc
        events = collect(self.adapter.stream_turn('确认排名', profile=self.profile))
        self.assertIn(b'[[WORKBENCH_FINAL]]', prompt.getvalue())
        self.assertEqual(events[0], StreamEvent(EventKind.THOUGHT, {
            'source': 'dsh_text', 'text': "I've confirmed the Bilibili ranking.",
        }))
        self.assertEqual(events[1:], [StreamEvent.message('## 结果确认\n\n榜首如下。')])

    def test_marked_final_streams_answer_fragments_before_the_authoritative_message(self):
        self.adapter._spawn = lambda *args: FakeProc([line(frame) for frame in (
            {'type': 'workbench.answer_delta', 'attemptId': 'reply', 'text': '第一段'},
            {'type': 'workbench.answer_delta', 'attemptId': 'reply', 'text': '\n\n'},
            {'type': 'workbench.answer_delta', 'attemptId': 'reply', 'text': '第二段'},
            {'type': 'final', 'text': '[[WORKBENCH_FINAL]]\n第一段\n\n第二段'},
        )])
        events = collect(self.adapter.stream_turn('task', profile=self.profile))
        self.assertEqual(events, [*(StreamEvent(EventKind.MESSAGE, {'text': text, 'delta': True})
                                   for text in ('第一段', '\n\n', '第二段')),
                                  StreamEvent.message('第一段\n\n第二段')])

    def test_unmarked_and_quoted_finals_are_preserved(self):
        for text in ('{"action":"delegate","tasks":[]}', '前言\n\n## 结果确认\n正文',
                     '引用 `[[WORKBENCH_FINAL]]`\n下一行', '正文\n[[WORKBENCH_FINAL]]\n'):
            self.assertEqual(_parse(line({'type': 'final', 'text': text})), StreamEvent.message(text))

    def test_stream_keeps_reasoning_between_tools_and_updates_the_original_call(self):
        self.adapter._spawn = lambda command, workspace, env: FakeProc([line(frame) for frame in (
            {'type': 'workbench.live_delta', 'kind': 'thought', 'text': '先检查'},
            {'type': 'thinking', 'text': '先检查'},
            {'type': 'text', 'text': '这是工具前的文字，不是最终答复'},
            {'type': 'status', 'phase': 'step_end'},
            {'type': 'tool_call', 'callId': 'one', 'tool': 'bash', 'input': {'command': 'git status'}},
            {'type': 'tool_result', 'callId': 'one', 'status': 'completed', 'result': 'clean'},
            {'type': 'tool_call', 'callId': 'two', 'tool': 'bash', 'input': {'command': 'git diff'}},
            {'type': 'tool_result', 'callId': 'two', 'status': 'completed', 'exitCode': 0},
            {'type': 'workbench.thought_start', 'kind': 'thought'},
            {'type': 'workbench.live_delta', 'kind': 'thought', 'text': '再看'},
            {'type': 'thinking', 'text': '再看网页'},
            {'type': 'tool_call', 'callId': 'three', 'tool': 'mcp__panel__workbench_browser_open'},
            {'type': 'tool_result', 'callId': 'three', 'isError': True, 'result': '打开失败'},
            {'type': 'thinking', 'text': '无实时增量时也保留思考'},
            {'type': 'final', 'text': '结束'},
        )])
        events = collect(self.adapter.stream_turn('task', profile=self.profile))
        self.assertEqual([event.payload.get('text') for event in events if event.kind == EventKind.THOUGHT],
                         ['先检查', None, '再看', '网页', '无实时增量时也保留思考'])
        resume = next(index for index, event in enumerate(events) if event.payload.get('phase') == 'started')
        self.assertEqual(events[resume].kind, EventKind.THOUGHT)
        self.assertEqual(events[resume - 1].payload['phase'], 'item.completed')
        self.assertTrue(events[resume + 1].payload['delta'])
        self.assertEqual([event.payload['text'] for event in events if event.kind == EventKind.MESSAGE], ['结束'])
        calls = [event.payload for event in events if event.kind == EventKind.TOOL_CALL]
        self.assertEqual([call['tool_use_id'] for call in calls], ['one', 'one', 'two', 'two', 'three', 'three'])
        self.assertEqual(calls[0]['type'], 'command_execution')
        self.assertEqual(calls[3]['exit_code'], 0)
        self.assertEqual((calls[4]['server'], calls[4]['tool']), ('panel', 'workbench_browser_open'))
        self.assertEqual(calls[5]['status'], 'failed')


class FakeResponse:
    def __init__(self, lines, status=200):
        self._buffer = io.BytesIO(b''.join(lines))
        self.status = status
        self.closed = False

    def readline(self):
        return self._buffer.readline()

    def read(self):
        return self._buffer.read()

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def sse(obj):
    return b'data: ' + json.dumps(obj).encode() + b'\n\n'


class OpenAICompatTest(unittest.TestCase):
    def setUp(self):
        self.adapter = OpenAICompatAdapter()
        self.profile = AuthProfile('openai_compat', secret='sk-x',
                                   options={'base_url': 'https://relay.example/v1', 'model': 'm0', 'wire': 'chat'})

    def test_route_validation(self):
        with self.assertRaises(ValueError):
            self.adapter._route(AuthProfile('openai_compat'))
        with self.assertRaises(ValueError):
            self.adapter._route(AuthProfile('openai_compat', secret='k', options={'base_url': 'https://x'}))

    def test_default_effort_is_explicit(self):
        _, body = self.adapter._payload('chat', 'm1', 'ping', ModelConfig(model='m1'))
        self.assertEqual(body['reasoning_effort'], 'medium')
        _, body = self.adapter._payload('responses', 'm1', 'ping', None)
        self.assertEqual(body['reasoning'], {'effort': 'medium'})

    def test_chat_payload_and_effort(self):
        base, wire, model, key = self.adapter._route(self.profile, ModelConfig(model='m1', reasoning_effort='high'))
        path, body = self.adapter._payload(wire, model, 'ping', ModelConfig(model='m1', reasoning_effort='high'))
        self.assertEqual((model, path), ('m1', '/chat/completions'))
        self.assertTrue(body['stream'])
        self.assertEqual(body['reasoning_effort'], 'high')

    def test_chat_stream(self):
        response = FakeResponse([
            sse({'choices': [{'delta': {'content': '你'}}]}),
            sse({'choices': [{'delta': {'content': '好'}}]}),
            sse({'choices': [], 'usage': {'prompt_tokens': 3, 'completion_tokens': 2}}),
            b'data: [DONE]\n\n',
        ])
        self.adapter._request = lambda *a: response
        events = collect(self.adapter.stream_turn('ping', profile=self.profile))
        deltas = [event for event in events if event.kind == EventKind.MESSAGE and event.payload.get('delta')]
        self.assertEqual(''.join(event.payload['text'] for event in deltas), '你好')
        usage = next(event for event in events if event.kind == EventKind.USAGE)
        self.assertEqual(usage.payload['usage']['prompt_tokens'], 3)
        self.assertEqual(events[-1].kind, EventKind.MESSAGE)
        self.assertEqual(events[-1].payload['text'], '你好')
        self.assertTrue(events[-1].payload['final'])
        self.assertTrue(response.closed)

    def test_responses_stream(self):
        profile = AuthProfile('openai_compat', secret='sk-x',
                              options={'base_url': 'https://relay.example/v1', 'model': 'm0', 'wire': 'responses'})
        path, body = self.adapter._payload('responses', 'm0', 'ping', ModelConfig(reasoning_effort='low'))
        self.assertEqual(path, '/responses')
        self.assertEqual(body['reasoning'], {'effort': 'low'})
        self.adapter._request = lambda *a: FakeResponse([
            sse({'type': 'response.output_text.delta', 'delta': 'OK'}),
            sse({'type': 'response.completed', 'response': {'usage': {'input_tokens': 5, 'output_tokens': 1}}}),
        ])
        events = collect(self.adapter.stream_turn('ping', profile=profile))
        self.assertEqual(events[0].kind, EventKind.MESSAGE)
        self.assertTrue(events[0].payload['delta'])
        self.assertEqual(events[1].kind, EventKind.USAGE)
        self.assertEqual(events[-1].payload['text'], 'OK')

    def test_reasoning_deltas_are_native_thought_events(self):
        self.adapter._request = lambda *a: FakeResponse([
            sse({'choices': [{'delta': {'reasoning_content': '先分析'}}]}),
            sse({'choices': [{'delta': {'content': '答案'}}]}),
            b'data: [DONE]\n\n',
        ])
        events = collect(self.adapter.stream_turn('ping', profile=self.profile))
        self.assertEqual(events[0].kind, EventKind.THOUGHT)
        self.assertEqual(events[0].payload['text'], '先分析')
        self.assertTrue(events[0].payload['delta'])
        self.assertEqual(events[1].kind, EventKind.MESSAGE)
        self.assertTrue(events[1].payload['delta'])
        self.assertEqual(events[-1].payload['text'], '答案')

    def test_http_error_is_not_secret_leaking(self):
        import urllib.error
        error = urllib.error.HTTPError('https://relay.example/v1/chat/completions', 401, 'no', {},
                                       io.BytesIO(b'invalid key'))
        self.adapter._request = lambda *a: (_ for _ in ()).throw(error)
        events = collect(self.adapter.stream_turn('ping', profile=self.profile))
        self.assertEqual(events[0].kind, EventKind.ERROR)
        self.assertIn('401', events[0].payload['text'])
        self.assertNotIn('sk-x', events[0].payload['text'])

    def test_list_models(self):
        self.adapter._request = lambda *a: FakeResponse([json.dumps({'data': [{'id': 'a'}, {'id': 'b'}, {}]}).encode()])
        self.assertEqual(self.adapter.list_models(self.profile), ('a', 'b'))


if __name__ == '__main__':
    unittest.main()
