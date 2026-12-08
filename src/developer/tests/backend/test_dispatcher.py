"""Dynamic orchestration tests with scripted adapters (no real CLI/network)."""
import asyncio
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.app.adapters.base import AuthProfile, EventKind, ModelConfig, SlotBinding, StreamEvent
from backend.app.attachments import AttachmentRef
from backend.app.orchestrator.dispatcher import Dispatcher, TurnFailed
from backend.app.orchestrator.state_machine import HighOrderMode, State
from backend.app.orchestrator.topology import Topology


class ReviewsAll(str):
    pass


def respond(answer):
    return ReviewsAll(json.dumps({'action': 'respond', 'answer': answer}, ensure_ascii=False))


def delegate(*tasks):
    return ReviewsAll(json.dumps({'action': 'delegate', 'tasks': [
        {'id': task_id, 'prompt': prompt} for task_id, prompt in tasks
    ]}, ensure_ascii=False))


class ScriptedAdapter:
    metadata = SimpleNamespace(supports_file_references=True, supports_resume=True)

    def __init__(self, script, log, name):
        self.script = list(script)
        self.log = log
        self.name = name
        self.permission = False
        self.permission_resolutions = []
        self.contexts = []
        self.session_refs = []

    async def stream_turn(self, prompt, **kwargs):
        self.log.append((self.name, prompt))
        self.contexts.append(kwargs.get('context'))
        self.session_refs.append(kwargs.get('session_ref'))
        if self.permission:
            self.permission = False
            yield StreamEvent(EventKind.PERMISSION_REQUEST, {'request_id': 41, 'action': 'write'})
        if not self.script:
            yield StreamEvent.error(f'{self.name} 没有脚本输出')
            return
        item = self.script.pop(0)
        if isinstance(item, Exception):
            yield StreamEvent.error(str(item))
            return
        if isinstance(item, ReviewsAll):
            receipts = re.findall(r'"review_id": "([a-f0-9]{32})"', prompt)
            if receipts:
                decision = json.loads(item)
                decision['reviews'] = [{'review_id': receipt, 'verdict': 'approved', 'evaluation': '已核对'} for receipt in receipts]
                item = json.dumps(decision, ensure_ascii=False)
        yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': f'{self.name}-native'})
        yield StreamEvent.message(item)
        yield StreamEvent(EventKind.USAGE, {'usage': {'input_tokens': 2, 'output_tokens': 1}})

    def resolve_permission(self, request_id, granted):
        self.permission_resolutions.append((request_id, granted))
        return True

    def abort(self):
        self.log.append((self.name, 'ABORT'))


def resolved(slot, adapter):
    return SimpleNamespace(
        adapter=adapter,
        binding=SlotBinding(slot, f'p-{slot}', ModelConfig()),
        profiles=AuthProfile(f'p-{slot}'))


def build(topology, scripts, log, **kwargs):
    slots = ('Top', 'Mid', 'Low') if topology == Topology.THREE else ('Top', 'Low')
    adapters = {slot: ScriptedAdapter(scripts.get(slot, []), log, slot) for slot in slots}
    bindings = {slot: SlotBinding(slot, f'p-{slot}', ModelConfig()) for slot in slots}
    profiles = {slot: AuthProfile(f'p-{slot}') for slot in slots}
    return Dispatcher(adapters, bindings, profiles, topology=topology, session_id='s1', **kwargs)


class DeltaAdapter(ScriptedAdapter):
    async def stream_turn(self, prompt, **kwargs):
        answer = self.script.pop(0)
        yield StreamEvent(EventKind.THOUGHT, {'text': '思考', 'delta': True})
        for character in answer:
            yield StreamEvent(EventKind.MESSAGE, {'text': character, 'delta': True})
        yield StreamEvent.message(answer)


class ParallelAdapter(ScriptedAdapter):
    def __init__(self, script, log, name, tracker):
        super().__init__(script, log, name)
        self.tracker = tracker

    async def stream_turn(self, prompt, **kwargs):
        self.log.append((self.name, prompt))
        self.tracker['active'] += 1
        self.tracker['maximum'] = max(self.tracker['maximum'], self.tracker['active'])
        await asyncio.sleep(0.02)
        try:
            yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': f'{self.name}-native'})
            yield StreamEvent.message(self.script.pop(0))
            yield StreamEvent(EventKind.USAGE, {'usage': {'input_tokens': 2, 'output_tokens': 1}})
        finally:
            self.tracker['active'] -= 1


class DispatcherTest(unittest.TestCase):
    def test_stopping_current_worker_can_resume_without_repeating_the_parent(self):
        async def scenario(stop_workflow):
            log, events = [], []
            started, paused = asyncio.Event(), asyncio.Event()

            class InterruptibleWorker(ScriptedAdapter):
                async def stream_turn(self, prompt, **kwargs):
                    if not started.is_set():
                        log.append((self.name, prompt))
                        started.set()
                        await asyncio.Event().wait()
                    async for event in super().stream_turn(prompt, **kwargs):
                        yield event

            def on_event(slot, event):
                events.append((slot, event))
                if event.kind == 'call_paused':
                    paused.set()

            dispatcher = build(Topology.TWO, {'Top': [delegate(('T1', '执行原任务')), respond('验收通过')]},
                               log, on_event=on_event)
            dispatcher.adapters['Low'] = InterruptibleWorker(['子调用重发成功'], log, 'Low')
            run = asyncio.create_task(dispatcher.run('原编排'))
            try:
                await asyncio.wait_for(started.wait(), 2)
                dispatcher.stop_current_call()
                await asyncio.wait_for(paused.wait(), 2)
                call = dispatcher.paused_call()
                self.assertEqual((call['slot'], call['worker_id'], call['ready']), ('Low', 'Top-T1', True))
                self.assertEqual(dispatcher.state, State.ORCHESTRATE)
                self.assertFalse(run.done())
                with self.assertRaises(ValueError):
                    dispatcher.retry_current_call('stale-id')
                if stop_workflow:
                    dispatcher.abort()
                    with self.assertRaises(TurnFailed):
                        await asyncio.wait_for(run, 2)
                    self.assertEqual(dispatcher.state, State.ABORTED_PAUSED)
                    self.assertEqual(len([prompt for slot, prompt in log if slot == 'Top' and prompt != 'ABORT']), 1)
                    return
                dispatcher.retry_current_call(call['id'])
                with self.assertRaises(ValueError):
                    dispatcher.retry_current_call(call['id'])
                self.assertEqual(await asyncio.wait_for(run, 2), '验收通过')
                self.assertEqual(dispatcher.state, State.DONE)
                parent = [prompt for slot, prompt in log if slot == 'Top']
                worker = [prompt for slot, prompt in log if slot == 'Low' and prompt != 'ABORT']
                self.assertEqual(len(parent), 2)
                self.assertIn('子调用重发成功', parent[-1])
                self.assertEqual(len(worker), 2)
                self.assertEqual(worker[0], worker[1])
                turn_ids = [event.payload['turn_id'] for slot, event in events if slot == 'Low' and
                            event.kind == EventKind.TURN_LIFECYCLE and event.payload['phase'] == 'started']
                self.assertEqual(len(set(turn_ids)), 2)
            finally:
                if not run.done():
                    run.cancel()
                    await asyncio.gather(run, return_exceptions=True)

        for stop_workflow in (False, True):
            with self.subTest(stop_workflow=stop_workflow):
                asyncio.run(scenario(stop_workflow))

    def test_handoff_edit_replaces_only_active_call_and_preserves_parent_flow(self):
        async def scenario():
            log, events = [], []
            started = asyncio.Event()

            class WaitingWorker(ScriptedAdapter):
                async def stream_turn(self, prompt, **kwargs):
                    if prompt != '新版子任务':
                        log.append((self.name, prompt))
                        try:
                            yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': 'old-native'})
                            started.set()
                            await asyncio.Event().wait()
                        finally:
                            log.append((self.name, 'CLOSED'))
                        return
                    async for event in super().stream_turn(prompt, **kwargs):
                        yield event

            dispatcher = build(Topology.TWO, {'Top': [delegate(('T1', '旧版子任务')), respond('验收完成')]}, log,
                               on_event=lambda slot, event: events.append(event))
            worker = WaitingWorker(['子任务完成'], log, 'Low')
            dispatcher.adapters['Low'] = worker
            run = asyncio.create_task(dispatcher.run('原任务'))
            await asyncio.wait_for(started.wait(), 2)
            first = next(event.payload for event in events if event.kind == EventKind.HANDOFF_PROMPT)
            self.assertIn('旧版子任务', first['prompt'])
            dispatcher.replace_handoff_prompt(first['prompt_id'], '新版子任务')
            with self.assertRaises(ValueError):
                dispatcher.replace_handoff_prompt(first['prompt_id'], '重复提交')
            self.assertEqual(await asyncio.wait_for(run, 2), '验收完成')
            self.assertEqual([prompt for slot, prompt in log if slot == 'Low'][1:], ['ABORT', 'CLOSED', '新版子任务'])
            self.assertEqual(worker.session_refs, [None])
            self.assertEqual(sum(slot == 'Top' for slot, _ in log), 2)
            handoffs = [event.payload for event in events if event.kind == EventKind.HANDOFF_PROMPT]
            self.assertEqual(handoffs[1]['retry_of'], first['prompt_id'])
            self.assertEqual(handoffs[1]['prompt'], '新版子任务')
            ready = [event.payload['prompt_id'] for event in events if event.kind == 'handoff_review_ready']
            self.assertEqual(ready, [handoffs[1]['prompt_id']])
            with self.assertRaises(ValueError):
                dispatcher.replace_handoff_prompt(handoffs[1]['prompt_id'], '已结束')

        asyncio.run(scenario())

    def test_terminated_json_review_discards_followup_and_allows_new_task(self):
        events, log = [], []
        dispatcher = build(Topology.TWO, {'Low': ['matched']}, log,
                           on_event=lambda slot, event: events.append(event))

        class Reviewer(ScriptedAdapter):
            async def stream_turn(self, prompt, **kwargs):
                receipts = [event.payload['prompt_id'] for event in events if event.kind == 'handoff_review_ready']
                if not receipts:
                    yield StreamEvent.message(delegate(('field', 'verify')))
                else:
                    yield StreamEvent.message(json.dumps({'action': 'delegate', 'tasks': [{'id': 'bilibili', 'prompt': 'next'}],
                        'reviews': [{'review_id': receipts[0], 'verdict': 'terminated', 'evaluation': '审批前页面变化'}]}))

        dispatcher.adapters['Top'] = Reviewer([], log, 'Top')
        self.assertIn('审批前页面变化', asyncio.run(dispatcher.run('task')))
        self.assertEqual(dispatcher.state, State.ABORTED_PAUSED)
        self.assertEqual(dispatcher._dispatches, 1)
        dispatcher.adapters['Top'] = ScriptedAdapter(['new answer'], log, 'Top')
        self.assertEqual(asyncio.run(dispatcher.run('new task')), 'new answer')

    def test_json_parent_reviews_are_matched_to_parallel_result_receipts(self):
        log, events = [], []
        dispatcher = build(Topology.TWO, {}, log, on_event=lambda slot, event: events.append((slot, event)))
        dispatcher.worker_factories['Low'] = lambda: resolved('Low', ScriptedAdapter(['result'], log, 'Low'))

        class Reviewer(ScriptedAdapter):
            async def stream_turn(self, prompt, **kwargs):
                if not self.contexts:
                    self.contexts.append(prompt)
                    yield StreamEvent.message(delegate(('T1', 'first'), ('T2', 'second')))
                    return
                receipts = [event.payload['prompt_id'] for _, event in events if event.kind == 'handoff_review_ready']
                if len(receipts) == 3:
                    yield StreamEvent.message(json.dumps({'action': 'respond', 'answer': 'summary', 'reviews': [
                        {'review_id': receipts[-1], 'verdict': 'approved', 'evaluation': 'revised result passes'},
                    ]}))
                    return
                for receipt in receipts:
                    self_test.assertIn(receipt, prompt)
                yield StreamEvent.message(json.dumps({'action': 'respond', 'answer': 'summary', 'reviews': [
                    {'review_id': receipts[1], 'verdict': 'changes_requested', 'evaluation': 'needs evidence'},
                    {'review_id': 'not-a-receipt', 'verdict': 'approved', 'evaluation': 'ignored'},
                    {'review_id': receipts[0], 'verdict': 'approved', 'evaluation': 'checks pass'},
                    {'review_id': receipts[0], 'verdict': 'changes_requested', 'evaluation': 'duplicate'},
                ]}))

        self_test = self
        dispatcher.adapters['Top'] = Reviewer([], log, 'Top')
        self.assertEqual(asyncio.run(dispatcher.run('task')), 'summary')
        receipts = [event.payload['prompt_id'] for _, event in events if event.kind == 'handoff_review_ready']
        reviews = [(slot, event.payload['prompt_id'], event.payload['verdict'], event.payload['evaluation'])
                   for slot, event in events if event.kind == 'handoff_review']
        self.assertEqual(reviews, [('Top', receipts[1], 'changes_requested', 'needs evidence'),
                                   ('Top', receipts[0], 'approved', 'checks pass'),
                                   ('Top', receipts[2], 'approved', 'revised result passes')])
        child_prompts = [prompt for slot, prompt in log if slot == 'Low']
        self.assertEqual(len(child_prompts), 3)
        self.assertIn('second', child_prompts[-1])
        self.assertIn('needs evidence', child_prompts[-1])

    def test_retried_mid_stream_and_final_use_a_new_turn_id(self):
        async def scenario():
            started = asyncio.Event()
            events = []

            class MidAdapter(ScriptedAdapter):
                async def stream_turn(self, prompt, **kwargs):
                    if not started.is_set():
                        yield StreamEvent(EventKind.MESSAGE, {'text': 'old draft', 'delta': True})
                        started.set()
                        await asyncio.Future()
                    yield StreamEvent(EventKind.MESSAGE, {'text': 'new draft', 'delta': True})
                    yield StreamEvent.message(respond('new answer'))

            dispatcher = build(Topology.THREE, {}, [], on_event=lambda slot, event: events.append(event))
            dispatcher.adapters['Mid'] = MidAdapter([], [], 'Mid')
            run = asyncio.create_task(dispatcher._orchestrate('Mid', 'old prompt', caller='Top'))
            await asyncio.wait_for(started.wait(), 2)
            first = next(event.payload for event in events if event.kind == EventKind.HANDOFF_PROMPT)
            dispatcher.replace_handoff_prompt(first['prompt_id'], 'new prompt')
            self.assertEqual(await asyncio.wait_for(run, 2), 'new answer')
            messages = [event.payload for event in events if event.kind == EventKind.MESSAGE]
            self.assertEqual([message['text'] for message in messages], ['old draft', 'new draft', 'new answer'])
            self.assertNotEqual(messages[0]['turn_id'], messages[1]['turn_id'])
            self.assertEqual(messages[1]['turn_id'], messages[2]['turn_id'])

        asyncio.run(scenario())

    def test_native_message_deltas_are_exposed_without_duplicating_turn_result(self):
        events = []
        adapter = DeltaAdapter(['增量答案'], [], 'Low')
        dispatcher = Dispatcher(
            {'Low': adapter}, {'Low': SlotBinding('Low', 'p-low')},
            {'Low': AuthProfile('p-low')}, topology=Topology.TWO,
            on_event=lambda slot, event: events.append(event))
        result = asyncio.run(dispatcher._turn('Low', '任务'))
        self.assertEqual(result.text, '增量答案')
        messages = [event for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual(len(messages), 5)
        self.assertTrue(all(event.payload.get('delta') for event in messages[:-1]))
        self.assertEqual(messages[-1].payload['text'], '增量答案')
        self.assertEqual(len({event.payload['turn_id'] for event in events}), 1)
        self.assertEqual((events[0].kind, events[0].payload['phase']), (EventKind.TURN_LIFECYCLE, 'started'))
        self.assertEqual((events[-1].kind, events[-1].payload['phase']), (EventKind.TURN_LIFECYCLE, 'finished'))

    def test_hidden_orchestration_message_deltas_do_not_leak_control_json(self):
        events = []
        adapter = DeltaAdapter(['{"action":"respond","answer":"正文"}'], [], 'Top')
        dispatcher = Dispatcher(
            {'Top': adapter}, {'Top': SlotBinding('Top', 'p-top')},
            {'Top': AuthProfile('p-top')}, topology=Topology.TWO,
            on_event=lambda slot, event: events.append(event))
        result = asyncio.run(dispatcher._turn('Top', '任务', expose=False, stream_response=True))
        self.assertEqual(result.text, '{"action":"respond","answer":"正文"}')
        self.assertFalse(any(event.kind == EventKind.MESSAGE for event in events))
        self.assertTrue(any(event.kind == EventKind.THOUGHT for event in events))

    def test_plain_orchestration_response_deltas_stream_before_authoritative_final(self):
        events = []
        adapter = DeltaAdapter(['普通正文'], [], 'Top')
        dispatcher = Dispatcher(
            {'Top': adapter}, {'Top': SlotBinding('Top', 'p-top')},
            {'Top': AuthProfile('p-top')}, topology=Topology.TWO,
            on_event=lambda slot, event: events.append(event))
        result = asyncio.run(dispatcher._turn(
            'Top', '任务', expose=False, stream_response=True))
        self.assertEqual(result.text, '普通正文')
        messages = [event for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual(''.join(event.payload['text'] for event in messages), '普通正文')
        self.assertTrue(all(event.payload.get('delta') for event in messages))

    def test_intervention_targets_each_enabled_slot_without_orchestration(self):
        for slot, focus in {'Top': '整体目标、取舍和验收结果', 'Mid': '关键依赖、遗漏与可行取舍',
                            'Low': '可执行步骤、实际结果和验证证据'}.items():
            with self.subTest(slot=slot):
                log, events = [], []
                d = build(Topology.THREE, {slot: [respond('保持普通正文')]}, log,
                          on_event=lambda name, event: events.append((name, event)))
                d.machine.restore(State.DONE)
                answer = asyncio.run(d.intervene(slot, '只修正这一角色'))
                self.assertEqual(answer, respond('保持普通正文'))
                self.assertEqual([name for name, _ in log], [slot])
                self.assertTrue(log[0][1].endswith('\n\n只修正这一角色'))
                self.assertIn(focus, log[0][1])
                self.assertNotIn('原始任务与验收目标', log[0][1])
                self.assertEqual(d.state, State.DONE)
                messages = [event for name, event in events if event.kind == EventKind.MESSAGE]
                self.assertTrue(all(event.payload['intervention'] for event in messages))
                self.assertTrue(all(event.payload['target_slot'] == slot for event in messages))

    def test_intervention_reuses_main_native_session_and_rejects_disabled_mid(self):
        log = []
        d = build(Topology.TWO, {'Top': ['第一轮', '第二轮']}, log)
        d.machine.restore(State.DONE)
        asyncio.run(d.intervene('Top', '一'))
        asyncio.run(d.intervene('Top', '二'))
        self.assertEqual(d.adapters['Top'].session_refs, [None, 'Top-native'])
        with self.assertRaisesRegex(TurnFailed, '未启用槽位：Mid'):
            asyncio.run(d.intervene('Mid', '不应执行'))

    def test_intervention_permission_returns_to_intervention_then_original_state(self):
        states = []

        def approve(event):
            states.append(d.state)
            return True

        d = build(Topology.TWO, {'Top': ['已批准']}, [], permission_handler=approve)
        d.machine.restore(State.DONE)
        d.adapters['Top'].permission = True
        self.assertEqual(asyncio.run(d.intervene('Top', '任务')), '已批准')
        self.assertEqual(states, [State.WAIT_PERMISSION])
        self.assertEqual(d.state, State.DONE)

    def test_direct_response_never_calls_low_or_exposes_control_json(self):
        log, events = [], []
        d = build(Topology.TWO, {'Top': [respond('直接答案')], 'Low': ['不应执行']}, log,
                  on_event=lambda slot, event: events.append((slot, event)))
        self.assertEqual(asyncio.run(d.run('原始任务', level='L1')), '直接答案')
        self.assertEqual([name for name, _ in log], ['Top'])
        self.assertEqual(d.state, State.DONE)
        self.assertEqual(d.usage.totals('s1')['calls'], 1)
        messages = [event.payload['text'] for _, event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual(messages, ['直接答案'])
        self.assertNotIn('action', messages[0])

    def test_native_response_is_delivered_without_control_json(self):
        log, events = [], []
        answer = '## 完整分析\n\n先读取文件，再运行测试。\n\n- 保留实际命令输出\n- 给出完整结论'
        d = build(Topology.TWO, {'Top': [answer], 'Low': ['不应执行']}, log,
                  on_event=lambda slot, event: events.append((slot, event)))
        self.assertEqual(asyncio.run(d.run('原始任务', level='L1')), answer)
        self.assertEqual([name for name, _ in log], ['Top'])
        messages = [event.payload['text'] for _, event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual(messages, [answer])
        self.assertNotIn('只输出一个 JSON', log[0][1])
        self.assertIn('不要复述、引用或总结原始任务、验收目标和这些编排指令', log[0][1])
        self.assertIn('最终正文直接给出结论', log[0][1])
        self.assertIn('不得调用 Harness 自带的协作或子 Agent 工具', log[0][1])

    def test_read_only_orchestration_keeps_native_read_tools_enabled(self):
        log = []
        d = build(Topology.TWO, {'Top': [respond('读取结果')]}, log)
        self.assertEqual(asyncio.run(d.run('读取文件')), '读取结果')
        context = d.adapters['Top'].contexts[0]
        self.assertIs(context['text_only'], False)

    def test_multiple_delegation_rounds_preserve_original_task_and_results(self):
        log = []
        d = build(Topology.TWO, {
            'Top': [delegate(('T1', '第一步')), delegate(('T2', '依赖第一步的第二步')), respond('最终答案')],
            'Low': ['结果一', '结果二'],
        }, log)
        self.assertEqual(asyncio.run(d.run('原始任务与验收标准')), '最终答案')
        self.assertEqual([name for name, _ in log], ['Top', 'Low', 'Top', 'Low', 'Top'])
        self.assertIn('结果一', log[2][1])
        self.assertIn('结果二', log[4][1])
        self.assertTrue(all('原始任务与验收标准' in prompt for name, prompt in log if name == 'Top'))
        self.assertIn('直接回复可用普通正文', log[0][1])
        for index in (2, 4):
            self.assertIn('本轮只返回一个 JSON 对象', log[index][1])
            self.assertNotIn('直接回复可用普通正文', log[index][1])

    def test_three_agent_recursive_delegation(self):
        log = []
        d = build(Topology.THREE, {
            'Top': [delegate(('T1', '交给 Mid')), respond('Top 汇总')],
            'Mid': [delegate(('M1', '交给 Low')), respond('Mid 结果')],
            'Low': ['Low 结果'],
        }, log)
        self.assertEqual(asyncio.run(d.run('任务', level='L2')), 'Top 汇总')
        self.assertEqual([name for name, _ in log], ['Top', 'Mid', 'Low', 'Mid', 'Top'])

    def test_mixed_batch_reviews_follow_actual_caller(self):
        log, events = [], []
        tasks = [{'id': slot, 'prompt': slot, 'target_slot': slot} for slot in ('Mid', 'Low')]
        def worker(slot, script):
            return lambda: resolved(slot, ScriptedAdapter(script, log, slot))
        dispatcher = build(Topology.THREE, {'Top': [json.dumps({'action': 'delegate', 'tasks': tasks}), respond('完成')]}, log,
                           worker_factories={'Mid': worker('Mid', [delegate(('nested', '详细检查')), respond('汇总')]),
                                             'Low': worker('Low', ['结果'])}, on_event=lambda slot, event: events.append(event))
        self.assertEqual(asyncio.run(dispatcher.run('任务')), '完成')
        calls = {event.payload['prompt_id']: (event.payload['from_slot'], event.payload['to_slot'])
                 for event in events if event.kind == EventKind.HANDOFF_PROMPT}
        reviews = [(calls[event.payload['prompt_id']], event.payload['reviewer']) for event in events if event.kind == 'handoff_review']
        self.assertCountEqual(reviews, [(('Top', 'Mid'), 'Top'), (('Top', 'Low'), 'Top'), (('Mid', 'Low'), 'Mid')])

    def test_invalid_target_rejects_entire_batch_before_dispatch(self):
        log = []
        tasks = [{'id': slot, 'prompt': slot, 'target_slot': slot} for slot in ('Low', 'Mid')]
        dispatcher = build(Topology.TWO, {'Top': [json.dumps({'action': 'delegate', 'tasks': tasks})]}, log)
        with self.assertRaisesRegex(RuntimeError, '只能向已启用的下级分派'):
            asyncio.run(dispatcher.run('任务'))
        self.assertEqual(dispatcher._dispatches, 0)
        self.assertEqual([name for name, _ in log], ['Top'])

    def test_parallel_subtasks_use_isolated_adapters_sessions_and_usage(self):
        log, tracker = [], {'active': 0, 'maximum': 0}

        def factory():
            name = f'Low-worker-{len([name for name, _ in log if name.startswith("Low-worker")]) + 1}'
            return resolved('Low', ParallelAdapter(['并行结果'], log, name, tracker))

        d = build(Topology.TWO, {
            'Top': [delegate(('T1', '任务一'), ('T2', '任务二')), respond('并行汇总')],
        }, log, worker_factories={'Low': factory})
        self.assertEqual(asyncio.run(d.run('任务')), '并行汇总')
        self.assertEqual(tracker['maximum'], 2)
        self.assertNotIn('Low', d.native_sessions)
        records = d.usage.records('s1')
        worker_ids = {record['worker_id'] for record in records if record['slot'] == 'Low'}
        self.assertEqual(worker_ids, {'Top-T1', 'Top-T2'})

    def test_worker_failure_returns_to_parent_without_automatic_retry(self):
        log = []
        d = build(Topology.TWO, {
            'Top': [delegate(('T1', '会失败')), '未审批的最终答复'],
            'Low': [RuntimeError('boom')],
        }, log, max_orchestration_rounds=2)
        with self.assertRaisesRegex(TurnFailed, '未完成审批'):
            asyncio.run(d.run('任务'))
        self.assertNotEqual(d.state, State.DONE)
        self.assertEqual([name for name, _ in log], ['Top', 'Low', 'Top'])
        self.assertIn('"status": "error"', log[2][1])
        self.assertIn('boom', log[2][1])

    def test_orchestration_round_and_dispatch_limits(self):
        d = build(Topology.TWO, {
            'Top': [delegate(('T1', '一')), delegate(('T2', '二'))],
            'Low': ['结果'],
        }, [], max_orchestration_rounds=1)
        with self.assertRaisesRegex(TurnFailed, '编排轮次超过上限'):
            asyncio.run(d.run('任务'))
        d = build(Topology.TWO, {
            'Top': [delegate(('T1', '一'), ('T2', '二'))],
        }, [], max_tasks_per_round=1)
        with self.assertRaisesRegex(TurnFailed, '单轮子任务超过上限'):
            asyncio.run(d.run('任务'))

    def test_solo_and_routine_scenes_send_different_instructions(self):
        cases = ((Topology.ONE, 'L1', (), '本轮唯一的执行者'),
                 (Topology.TWO, 'L1', (), '优先由你直接解决请求'),
                 (Topology.THREE, 'L2', (), '先明确交付与验收要点'),
                 (Topology.THREE, 'L2', ('Top',), '先明确交付与验收要点'))
        for topology, level, mcp_slots, focus in cases:
            with self.subTest(topology=topology, level=level, mcp_slots=mcp_slots):
                log = []
                dispatcher = build(topology, {'Top': ['交付正文']}, log, mcp_slots=mcp_slots)
                self.assertEqual(asyncio.run(dispatcher.run('用户请求 {原文}', level=level)), '交付正文')
                self.assertEqual([name for name, _ in log], ['Top'])
                self.assertIn(focus, log[0][1])
                self.assertIn('用户请求 {原文}', log[0][1])
                self.assertNotIn('调用 MCP 工具 delegate_task', log[0][1])
                self.assertEqual('【系统输出契约' in log[0][1], topology != Topology.ONE and not mcp_slots)

    def test_l3_double_gate_then_dynamic_direct_response(self):
        log, gates = [], []
        d = build(Topology.THREE,
                  {'Top': ['方案', respond('批准后直接交付')], 'Mid': ['意见']}, log,
                  gate_handler=lambda name, payload: gates.append(name) or True)
        self.assertEqual(asyncio.run(d.run('任务', level='L3')), '批准后直接交付')
        self.assertEqual(gates, ['gate1', 'gate2'])
        self.assertEqual([name for name, _ in log], ['Top', 'Mid', 'Top'])
        self.assertIn('纯文本规划阶段', log[0][1])
        self.assertIn('只指出会影响结果的遗漏', log[1][1])
        self.assertIn('按门禁批准的方案和分工实施', log[2][1])
        self.assertEqual(d.state, State.DONE)

    def test_l3_attachment_reaches_plan_advice_and_execution(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'stored.txt'
            path.write_text('attachment-check-2026', encoding='utf-8')
            attachment = AttachmentRef('a', 'requirements.txt', 'text/plain', path.stat().st_size, path)
            log = []
            d = build(Topology.THREE,
                      {'Top': ['方案', delegate(('T1', '读取引用')), respond('交付')],
                       'Mid': ['意见', respond('读取结果')], 'Low': ['读取结果']}, log,
                      gate_handler=lambda name, payload: True)
            self.assertEqual(asyncio.run(d.run('任务', level='L3', attachments=(attachment,))), '交付')
            self.assertTrue(all(json.dumps(str(path), ensure_ascii=False) in prompt for _, prompt in log))
            self.assertTrue(all('attachment-check-2026' not in prompt for _, prompt in log))
            self.assertTrue(all('分块或限定范围读取' in prompt for _, prompt in log))

    def test_l3_two_agent_merged_gate(self):
        log, gates = [], []
        task = '高级模型打开 B 站，再由低级模型访问热搜第三的页面'
        plan = '高级模型先打开 B 站找到热搜第三项，低级模型再打开该页面，告诉你标题和链接。'
        d = build(Topology.TWO, {'Top': [plan, respond('交付')]}, log,
                  gate_handler=lambda name, payload: gates.append((name, payload['plan'])) or True)
        self.assertEqual(asyncio.run(d.run(task, level='L3')), '交付')
        self.assertIn(task, log[0][1])
        self.assertIn('简单任务用一两句话说清', log[0][1])
        self.assertEqual(gates, [('gate1', plan)])

    def test_l3_never_executes_without_gate(self):
        d = build(Topology.TWO, {'Top': ['方案']}, [])
        with self.assertRaises(TurnFailed):
            asyncio.run(d.run('任务', level='L3'))
        self.assertNotEqual(d.state, State.DONE)

    def test_roundtable_consensus_then_dynamic_execution(self):
        log = []
        gates = []
        events = []
        d = build(Topology.THREE,
                  {'Top': ['{"vote":"propose","discussion":"考虑兼容性","proposal":"方案 A"}', respond('圆桌后交付')],
                   'Mid': ['```json\n{"vote":"agree","discussion":"兼容性通过"}\n```'],
                   'Low': ['{"vote":"agree","discussion":"可以执行"}']}, log,
                  high_order_mode=HighOrderMode.ROUNDTABLE_CONSENSUS,
                  gate_handler=lambda name, payload: gates.append((name, payload)) or True,
                  on_event=lambda slot, event: events.append(event))
        self.assertEqual(asyncio.run(d.run('任务', level='L3')), '圆桌后交付')
        self.assertEqual(d.state, State.DONE)
        self.assertEqual([slot for slot, _ in log], ['Top', 'Mid', 'Low', 'Top'])
        self.assertIn('架构与验收视角', log[0][1])
        self.assertIn('评审与任务拆解视角', log[1][1])
        self.assertIn('执行与验证视角', log[2][1])
        self.assertIn('以用户批准的圆桌方案为执行范围', log[3][1])
        for _, prompt in log[:3]:
            task_text, contract = prompt.split('【系统输出契约', 1)
            self.assertNotIn('须且仅含 vote', task_text)
            self.assertIn('须且仅含 vote', contract)
        self.assertNotIn('须且仅含 vote', log[3][1])
        self.assertIn('方案 A', log[1][1])
        self.assertEqual(gates[0][1]['end_reason'], 'consensus')
        self.assertEqual(len(gates[0][1]['transcript']), 3)
        messages = [event.payload for event in events if event.kind == EventKind.MESSAGE]
        self.assertEqual([message.get('roundtable_vote') for message in messages], ['propose', 'agree', 'agree', None])
        self.assertEqual(messages[1]['text'], '兼容性通过')
        self.assertFalse(any('"vote"' in event.payload.get('text', '') for event in events if event.kind == EventKind.MESSAGE))

    def test_roundtable_superseded_votes_and_invalid_replies_do_not_count(self):
        log, gates = [], []
        dispatcher = build(Topology.TWO, {
            'Top': ['{"vote":"propose","discussion":"初稿","proposal":"方案 A"}',
                    '{"vote":"agree","discussion":"同意修订"}', respond('交付')],
            'Low': ['{"vote":"propose","discussion":"需要修改","proposal":"方案 B"}',
                    'NO CONSENSUS'],
        }, log, high_order_mode=HighOrderMode.ROUNDTABLE_CONSENSUS, max_discussion_rounds=2,
            gate_handler=lambda name, payload: gates.append(payload) or True)
        self.assertEqual(asyncio.run(dispatcher.run('任务', level='L3')), '交付')
        self.assertEqual([slot for slot, _ in log], ['Top', 'Low', 'Top', 'Low', 'Top'])
        self.assertEqual([gate['end_reason'] for gate in gates], ['round_limit'])
        self.assertIn('不计入共识', gates[0]['transcript'][-1])

    def test_roundtable_rejection_requires_another_full_round(self):
        log, gates = [], []
        dispatcher = build(Topology.TWO, {
            'Top': ['{"vote":"propose","discussion":"初稿","proposal":"方案 A"}',
                    '{"vote":"propose","discussion":"修改","proposal":"方案 B"}', respond('交付')],
            'Low': ['{"vote":"agree","discussion":"同意"}', '{"vote":"agree","discussion":"同意修改"}'],
        }, log, high_order_mode=HighOrderMode.ROUNDTABLE_CONSENSUS, max_discussion_rounds=1,
            gate_handler=lambda name, payload: gates.append(payload) or len(gates) == 2)
        self.assertEqual(asyncio.run(dispatcher.run('任务', level='L3')), '交付')
        self.assertEqual([len(gate['transcript']) for gate in gates], [2, 4])
        self.assertEqual([gate['end_reason'] for gate in gates], ['consensus', 'consensus'])
        self.assertIn('方案 B', log[-1][1])

    def test_permission_denied_restores_orchestration_state(self):
        log = []
        d = build(Topology.TWO, {'Top': [respond('不应返回')]}, log,
                  permission_handler=lambda event: False)
        d.adapters['Top'].permission = True
        with self.assertRaisesRegex(TurnFailed, '权限未获批准'):
            asyncio.run(d.run('任务'))
        self.assertEqual(d.state, State.ORCHESTRATE)
        self.assertEqual(d.adapters['Top'].permission_resolutions, [(41, False)])

    def test_permission_granted_is_returned_to_adapter(self):
        log = []
        d = build(Topology.TWO, {'Top': [respond('已批准')]}, log,
                  permission_handler=lambda event: True)
        d.adapters['Top'].permission = True
        self.assertEqual(asyncio.run(d.run('任务')), '已批准')
        self.assertEqual(d.adapters['Top'].permission_resolutions, [(41, True)])

    def test_abort_child_first_includes_every_parallel_adapter(self):
        log = []
        d = build(Topology.THREE, {}, log)
        workers = [ScriptedAdapter([], log, 'Low-1'), ScriptedAdapter([], log, 'Low-2')]
        d._active = {'Top', 'Mid', 'Low'}
        d._active_adapters['Low'].update(workers)
        d.machine.start()
        d.machine.triage('L1')
        report = d.abort()
        self.assertEqual(report.order, ('Low', 'Mid', 'Top'))
        abort_order = [name for name, action in log if action == 'ABORT']
        self.assertCountEqual(abort_order[:2], ['Low-1', 'Low-2'])
        self.assertEqual(abort_order[2:], ['Mid', 'Top'])
        self.assertEqual(d.state, State.ABORTED_PAUSED)


if __name__ == '__main__':
    unittest.main()
