"""MCP delegation channel tests: stdio server, dispatcher path, Codex wiring."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters.base import AuthProfile, EventKind, ModelConfig, SlotBinding, StreamEvent
from backend.app.adapters.codex_cli import CodexAdapter, _env
from backend.app.mcp_server import DelegationServer, REVIEW_TOOL_NAME, TOOL_NAME
from backend.app.orchestrator.dispatcher import Dispatcher
from backend.app.orchestrator.state_machine import State
from backend.app.orchestrator.topology import Topology

from test_dispatcher import ScriptedAdapter, build, resolved


class McpTopAdapter:
    """Scripted parent that delegates through the MCP context, like a Harness would."""
    metadata = SimpleNamespace(supports_file_references=True)

    def __init__(self, tasks, log):
        self.tasks = tasks
        self.log = log
        self.contexts = []

    async def stream_turn(self, prompt, **kwargs):
        self.log.append(('Top', prompt))
        context = kwargs.get('context') or {}
        self.contexts.append(context)
        mcp = context['mcp_delegation']
        results = await asyncio.gather(
            *(mcp['invoke'](task_id, subtask) for task_id, subtask in self.tasks))
        for result in results:
            if result['status'] == 'done':
                await mcp['review'](result['review_id'], 'approved', '通过验收')
        yield StreamEvent.message('Top 汇总：' + json.dumps(list(results), ensure_ascii=False))
        yield StreamEvent(EventKind.USAGE, {'usage': {'input_tokens': 3, 'output_tokens': 2}})

    def abort(self):
        self.log.append(('Top', 'ABORT'))


def build_mcp(tasks, low_scripts, log, *, topology=Topology.TWO, **kwargs):
    top = McpTopAdapter(tasks, log)
    low = ScriptedAdapter([], log, 'Low')
    workers = {name: ScriptedAdapter([script], log, name)
               for name, script in low_scripts.items()}
    counter = iter(range(1, len(workers) + 1))

    def factory():
        return resolved('Low', workers[f'Low-worker-{next(counter)}'])

    d = Dispatcher(
        {'Top': top, 'Low': low},
        {slot: SlotBinding(slot, f'p-{slot}', ModelConfig()) for slot in ('Top', 'Low')},
        {slot: AuthProfile(f'p-{slot}') for slot in ('Top', 'Low')},
        topology=topology, session_id='s1',
        worker_factories={'Low': factory},
        mcp_slots={'Top'},
        mcp_server={'url': 'http://127.0.0.1:9/internal/delegate', 'token': 'secret'},
        **kwargs)
    return d


class McpServerTest(unittest.TestCase):
    def test_initialize_and_tools_list(self):
        server = DelegationServer(env={})
        initialized = server.response({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                                       'params': {'protocolVersion': '2025-03-26'}})
        self.assertEqual(initialized['result']['protocolVersion'], '2025-03-26')
        self.assertEqual(initialized['result']['serverInfo']['name'], 'tri-agent-workbench')
        tools = server.response({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        self.assertEqual(tools['result']['tools'][0]['name'], TOOL_NAME)
        self.assertEqual(set(tools['result']['tools'][0]['inputSchema']['required']), {'id', 'prompt'})
        self.assertEqual(tools['result']['tools'][1]['name'], REVIEW_TOOL_NAME)
        self.assertIsNone(server.response({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))

    def test_tools_call_forwards_to_core_and_wraps_result(self):
        calls = []

        def post(url, token, payload):
            calls.append((url, token, payload))
            return {'id': payload['task_id'], 'status': 'done', 'result': '子任务结果'}

        server = DelegationServer(env={
            'WORKBENCH_MCP_URL': 'http://127.0.0.1:8765/internal/delegate',
            'WORKBENCH_MCP_TOKEN': 'token', 'WORKBENCH_MCP_SESSION': 's1',
            'WORKBENCH_MCP_SLOT': 'Top'}, post=post)
        response = server.response({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                                    'params': {'name': TOOL_NAME,
                                               'arguments': {'id': 'T1', 'prompt': '计算 1+1', 'target_slot': 'Low'}}})
        self.assertFalse(response['result']['isError'])
        body = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(body['result'], '子任务结果')
        self.assertEqual(calls[0][0], 'http://127.0.0.1:8765/internal/delegate')
        self.assertEqual(calls[0][1], 'token')
        self.assertEqual(calls[0][2], {'session_id': 's1', 'caller': 'Top',
                                       'task_id': 'T1', 'prompt': '计算 1+1', 'target_slot': 'Low'})

    def test_tools_call_error_and_validation_paths(self):
        server = DelegationServer(env={}, post=lambda *args: {'id': 'T1', 'status': 'error',
                                                              'error': 'boom'})
        failed = server.response({'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
                                  'params': {'name': TOOL_NAME,
                                             'arguments': {'id': 'T1', 'prompt': 'x'}}})
        self.assertIn('缺少 WORKBENCH_MCP_URL', failed['result']['content'][0]['text'])
        self.assertTrue(failed['result']['isError'])
        configured = DelegationServer(env={'WORKBENCH_MCP_URL': 'http://127.0.0.1:1/internal'},
                                      post=lambda *args: {'id': 'T1', 'status': 'error', 'error': 'boom'})
        errored = configured.response({'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call',
                                       'params': {'name': TOOL_NAME,
                                                  'arguments': {'id': 'T1', 'prompt': 'x'}}})
        self.assertTrue(errored['result']['isError'])
        empty = configured.response({'jsonrpc': '2.0', 'id': 6, 'method': 'tools/call',
                                     'params': {'name': TOOL_NAME, 'arguments': {'id': '', 'prompt': ''}}})
        self.assertTrue(empty['result']['isError'])
        unknown = configured.response({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call',
                                       'params': {'name': 'other', 'arguments': {}}})
        self.assertIn('error', unknown)
        missing = configured.response({'jsonrpc': '2.0', 'id': 8, 'method': 'resources/list'})
        self.assertIn('error', missing)


class McpDispatcherTest(unittest.TestCase):
    def test_terminated_mcp_review_blocks_followup_and_overrides_parent_answer(self):
        log, replies = [], []
        dispatcher = build_mcp([], {'Low-worker-1': 'verified'}, log)

        class Reviewer(McpTopAdapter):
            async def stream_turn(self, prompt, **kwargs):
                mcp = kwargs['context']['mcp_delegation']
                result = await mcp['invoke']('field', 'verify')
                replies.append(await mcp['review'](result['review_id'], 'terminated', '审批条件失效'))
                replies.append(await mcp['invoke']('bilibili', 'next'))
                yield StreamEvent.message('incorrect success')

        dispatcher.adapters['Top'] = Reviewer([], log)
        self.assertIn('审批条件失效', asyncio.run(dispatcher.run('task')))
        self.assertEqual([reply['status'] for reply in replies], ['terminated', 'error'])
        self.assertEqual(dispatcher.state, State.ABORTED_PAUSED)
        self.assertEqual(len(log), 1)

    def test_rejection_reworks_only_the_same_task_and_requires_new_approval(self):
        log = []
        dispatcher = build_mcp([], {'Low-worker-1': 'first', 'Low-worker-2': 'fixed'}, log, topology=Topology.THREE)

        class Reviewer(McpTopAdapter):
            async def stream_turn(self, prompt, **kwargs):
                mcp = kwargs['context']['mcp_delegation']
                if not self.contexts:
                    first = await mcp['invoke']('T1', 'original assignment', target_slot='Low')
                    foreign = await dispatcher.mcp_review('Mid', first['review_id'], 'approved', 'wrong reviewer', scope=mcp['review_scope'])
                    self_test.assertEqual(foreign['status'], 'error')
                    rejection = await mcp['review'](first['review_id'], 'changes_requested', 'add evidence')
                    revised = rejection['rework']
                    self.contexts.append(revised['review_id'])
                    yield StreamEvent.message('premature answer')
                else:
                    receipt = self.contexts[0]
                    self_test.assertIn(receipt, prompt)
                    self_test.assertIn('fixed', prompt)
                    self_test.assertEqual((await mcp['review'](receipt, 'approved', 'verified'))['status'], 'done')
                    yield StreamEvent.message('approved answer')

        self_test = self
        dispatcher.adapters['Top'] = Reviewer([], log)
        self.assertEqual(asyncio.run(dispatcher.run('task')), 'approved answer')
        self.assertEqual(len(log), 2)
        self.assertIn('original assignment', log[-1][1])
        self.assertIn('add evidence', log[-1][1])

    def test_only_mcp_caller_can_review_its_returned_result_once(self):
        async def scenario():
            events = []
            dispatcher = build_mcp([], {'Low-worker-1': 'result'}, [],
                                   on_event=lambda slot, event: events.append((slot, event)))
            dispatcher.machine.start()
            dispatcher.machine.triage('L1')
            result = await dispatcher.mcp_delegate('Top', 'task', 'prompt')
            receipt = result['review_id']
            self.assertEqual((await dispatcher.mcp_review('Mid', receipt, 'approved', 'ok'))['status'], 'error')
            self.assertEqual((await dispatcher.mcp_review('Top', receipt, 'approved', '  '))['status'], 'error')
            self.assertEqual((await dispatcher.mcp_review('Top', receipt, 'approved', 'ok'))['status'], 'done')
            self.assertEqual((await dispatcher.mcp_review('Top', receipt, 'approved', 'again'))['status'], 'error')
            self.assertEqual([(slot, event.payload) for slot, event in events if event.kind == 'handoff_review'], [
                ('Top', {'prompt_id': receipt, 'reviewer': 'Top', 'verdict': 'approved', 'evaluation': 'ok'}),
            ])

        asyncio.run(scenario())

    def test_parallel_mcp_delegation_without_control_json(self):
        log, events = [], []
        d = build_mcp([('T1', '子任务一'), ('T2', '子任务二')],
                      {'Low-worker-1': '结果一', 'Low-worker-2': '结果二'}, log)
        d.on_event = lambda slot, event: events.append((slot, event))
        output = asyncio.run(d.run('原始任务', level='L1'))
        self.assertTrue(output.startswith('Top 汇总：'))
        self.assertIn('结果一', output)
        self.assertIn('结果二', output)
        self.assertEqual(d.state, State.DONE)
        self.assertEqual(d._dispatches, 2)
        context = d.adapters['Top'].contexts[0]
        self.assertEqual(context['mcp_delegation']['url'], 'http://127.0.0.1:9/internal/delegate')
        self.assertEqual(context['mcp_delegation']['slot'], 'Top')
        self.assertEqual(context['mcp_delegation']['session_id'], 's1')
        prompt = log[0][1]
        self.assertNotIn('delegate_task', prompt)
        self.assertNotIn('review_task', prompt)
        self.assertNotIn('【系统输出契约', prompt)
        self.assertTrue(any(payload.get('mcp_delegation') for _, event in events
                            for payload in [event.payload]))
        records = d.usage.records('s1')
        self.assertEqual({record['worker_id'] for record in records if record['slot'] == 'Low'},
                         {'Top-T1', 'Top-T2'})

    def test_mcp_subtask_failure_returns_error_to_parent(self):
        log = []
        d = build_mcp([('T1', '会失败')], {'Low-worker-1': RuntimeError('boom')}, log, max_orchestration_rounds=1)
        with self.assertRaisesRegex(RuntimeError, '未完成审批'):
            asyncio.run(d.run('任务', level='L1'))
        self.assertNotEqual(d.state, State.DONE)

    def test_mcp_delegate_rejects_unenabled_caller(self):
        d = build_mcp([], {}, [])
        result = asyncio.run(d.mcp_delegate('Mid', 'T1', '跨级任务'))
        self.assertEqual(result['status'], 'error')
        self.assertIn('未启用 MCP 分派', result['error'])
        result = asyncio.run(d.mcp_delegate('Low', 'T1', '向上任务'))
        self.assertEqual(result['status'], 'error')

    def test_mcp_delegate_enforces_dispatch_limit(self):
        d = build_mcp([], {'Low-worker-1': '结果'}, [], max_dispatches=1)
        d.machine.start()
        d.machine.triage('L1')
        first = asyncio.run(d.mcp_delegate('Top', 'T1', '子任务'))
        self.assertEqual(first['status'], 'done')
        second = asyncio.run(d.mcp_delegate('Top', 'T2', '超额子任务'))
        self.assertEqual(second['status'], 'error')
        self.assertIn('分派总数超过上限', second['error'])

    def test_mcp_delegate_rejects_after_abort(self):
        d = build_mcp([], {}, [])
        d.machine.start()
        d.machine.triage('L1')
        d.abort()
        result = asyncio.run(d.mcp_delegate('Top', 'T1', '子任务'))
        self.assertEqual(result['status'], 'error')
        self.assertIn('已中止', result['error'])

    def test_json_path_stays_default_when_mcp_not_enabled(self):
        log = []
        d = build(Topology.TWO, {'Top': ['直接回答']}, log)
        self.assertEqual(asyncio.run(d.run('任务', level='L1')), '直接回答')
        self.assertNotIn('mcp_delegation', d.adapters['Top'].contexts[0])


class CodexMcpWiringTest(unittest.TestCase):
    def test_mcp_server_args_and_token_isolation(self):
        adapter = CodexAdapter(cli_path='codex.exe')
        with tempfile.TemporaryDirectory() as root:
            args, _ = adapter._build(
                '任务', {'workspace': root, 'persist_session': True,
                         'mcp_delegation': {'url': 'http://127.0.0.1:8765/internal/delegate',
                                            'session_id': 's1', 'slot': 'Top',
                                            'token': 'top-secret'}},
                (), ModelConfig(model='gpt-x', reasoning_effort='medium'),
                'on-request', None, AuthProfile('codex_cli'))
        joined = '\n'.join(args)
        self.assertIn('mcp_servers.workbench.command=', joined)
        self.assertIn('mcp_servers.workbench.args=', joined)
        self.assertIn('mcp_server.py', joined)
        self.assertIn('WORKBENCH_MCP_URL = "http://127.0.0.1:8765/internal/delegate"', joined)
        self.assertIn('WORKBENCH_MCP_SESSION = "s1"', joined)
        self.assertIn('WORKBENCH_MCP_SLOT = "Top"', joined)
        self.assertIn('mcp_servers.workbench.tool_timeout_sec=3600', joined)
        self.assertIn('mcp_servers.workbench.env_vars=["WORKBENCH_MCP_TOKEN"]', joined)
        self.assertIn('mcp_servers.workbench.default_tools_approval_mode="approve"', joined)
        self.assertNotIn('top-secret', joined)
        env = _env('codex.exe', AuthProfile('codex_cli'), {'WORKBENCH_MCP_TOKEN': 'top-secret'})
        self.assertEqual(env['WORKBENCH_MCP_TOKEN'], 'top-secret')

    def test_no_mcp_args_without_delegation_context(self):
        adapter = CodexAdapter(cli_path='codex.exe')
        with tempfile.TemporaryDirectory() as root:
            args, _ = adapter._build('任务', {'workspace': root, 'persist_session': True},
                                     (), ModelConfig(model='gpt-x'), 'on-request', None,
                                     AuthProfile('codex_cli'))
        self.assertNotIn('mcp_servers', '\n'.join(args))


class McpEndpointTest(unittest.TestCase):
    def test_internal_delegate_auth_and_unknown_session(self):
        from fastapi.testclient import TestClient
        from backend.app.main import create_app
        from backend.app.store import WorkbenchStore

        with tempfile.TemporaryDirectory() as root:
            app = create_app(store=WorkbenchStore(Path(root) / 'test.db'), token='t',
                             mcp_base_url='http://127.0.0.1:8765', static_dir=Path(root))
            client = TestClient(app)
            payload = {'session_id': 'missing', 'caller': 'Top', 'task_id': 'T1', 'prompt': 'x'}
            self.assertEqual(client.post('/internal/delegate', json=payload).status_code, 401)
            response = client.post('/internal/delegate', json=payload,
                                   headers={'Authorization': 'Bearer t'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['status'], 'error')
            self.assertIn('未在运行', response.json()['error'])
            app.state.service.store.close()

    def test_mcp_session_requires_codex_parent_and_configured_endpoint(self):
        from backend.app.sessions import SessionService
        from backend.app.store import WorkbenchStore

        with tempfile.TemporaryDirectory() as root:
            service = SessionService(WorkbenchStore(Path(root) / 'test.db'))
            base = {'workspace': root, 'task': '任务', 'level': 'L1', 'topology': '2-agent',
                    'runtimes': [
                        {'slot': 'Top', 'harness_id': 'qoder',
                         'route': {'kind': 'native', 'auth_mode': 'account'}},
                        {'slot': 'Low', 'harness_id': 'codex_cli',
                         'route': {'kind': 'ccswitch', 'auth_mode': 'ccswitch'}},
                    ]}
            with self.assertRaisesRegex(ValueError, '未配置 MCP 分派内部端点'):
                service.create({**base, 'mcp_delegation': True})
            service.mcp_server = {'url': 'http://127.0.0.1:1/internal/delegate', 'token': 't'}
            with self.assertRaisesRegex(ValueError, '仅支持 Codex CLI 上级'):
                service.create({**base, 'mcp_delegation': True})
            service.store.close()


if __name__ == '__main__':
    unittest.main()
