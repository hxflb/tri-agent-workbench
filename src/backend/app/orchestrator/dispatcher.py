"""Session dispatcher: drives adapters through the SessionMachine (README §2).

One Dispatcher per session. Human gates and runtime permission requests are
explicit async callbacks -- nothing executes an L3 plan without an approving
gate. Top and Mid may respond directly or delegate independent subtasks over
multiple bounded rounds; worker errors return to their parent without silent
retries.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import uuid
from dataclasses import dataclass, field, replace

from ..adapters.base import EventKind, StreamEvent
from ..attachments import prepare_turn
from .abort_coordinator import AbortCoordinator
from .handoff_prompts import effective_handoff_prompts, render_prompt, with_output_contract
from .state_machine import HighOrderMode, SessionMachine, State
from .topology import CrossLevelCall, Topology, chain, delegation_targets, validate_invocation
from .usage import UsageAccumulator, usage_model_id, usage_provider_id


class TurnFailed(RuntimeError):
    pass


class ReviewTerminated(TurnFailed):
    pass


@dataclass
class TurnResult:
    text: str = ''
    error: str = ''
    usages: list = field(default_factory=list)
    turn_id: str = ''


@dataclass
class ActiveCall:
    slot: str
    worker_id: str
    adapter: object
    task: asyncio.Task
    scope: str
    retry: asyncio.Future | None = None
    waiting: bool = False


@dataclass
class HandoffAttempt:
    slot: str
    adapter: object
    task: asyncio.Task
    prompt: str
    mcp_parent: bool
    replacement: str | None = None


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


class Dispatcher:
    def __init__(self, adapters, bindings, profiles, *, topology=Topology.THREE,
                 high_order_mode=HighOrderMode.HIERARCHICAL_GATE, session_id='session',
                 on_event=None, gate_handler=None, permission_handler=None,
                 max_rework_rounds=2, max_discussion_rounds=3, workspace=None,
                 worker_factories=None, max_orchestration_rounds=8,
                 max_tasks_per_round=8, max_parallel_tasks=4, max_dispatches=32,
                 mcp_slots=(), mcp_server=None, system_prompt='', handoff_prompts=None, a2a_low=None):
        self.a2a_low = a2a_low
        self.adapters = dict(adapters)
        self.bindings = dict(bindings)
        self.profiles = dict(profiles)
        self.worker_factories = dict(worker_factories or {})
        self.machine = SessionMachine(topology, high_order_mode, max_discussion_rounds)
        self.session_id = session_id
        self.workspace = str(workspace or os.getcwd())
        self.system_prompt = system_prompt
        self.handoff_prompts = effective_handoff_prompts(handoff_prompts or {})
        self.on_event = on_event
        self.gate_handler = gate_handler
        self.permission_handler = permission_handler
        self.max_rework_rounds = max_rework_rounds
        self.max_orchestration_rounds = max(1, int(max_orchestration_rounds))
        self.max_tasks_per_round = max(1, int(max_tasks_per_round))
        self.max_parallel_tasks = max(1, int(max_parallel_tasks))
        self.max_dispatches = max(1, int(max_dispatches))
        self._dispatches = 0
        self._mcp_slots = set(mcp_slots)
        self.browser = self.browser_slot = None
        self.panel = None
        self.panel_registered = lambda harness: True
        self._mcp_server = dict(mcp_server) if mcp_server else {}
        self._mcp_semaphores = {slot: asyncio.Semaphore(self.max_parallel_tasks) for slot in self._mcp_slots}
        self._task = ''
        self._attachments = ()
        self._run_turn_options = {}
        self.usage = UsageAccumulator()
        self.native_sessions = {}
        self._active = set()
        self._active_adapters = {slot: set() for slot in chain(topology)}
        self._permission_lock = asyncio.Lock()
        self._handoff_attempts = {}
        self._calls = {}
        self._paused_call = None
        self._mcp_pending = {}
        self._mcp_reviews = {}
        self._review_stop = ''
        self._mcp_scope_usage = {}
        self._mcp_scope_pending = {}

    @property
    def state(self):
        return self.machine.state

    @classmethod
    def from_runtimes(cls, runtimes, manager, **kwargs):
        resolved = [manager.compose(runtime) for runtime in runtimes]
        factories = {runtime.slot: (lambda runtime=runtime: manager.compose(runtime)) for runtime in runtimes}
        return cls({item.binding.slot: item.adapter for item in resolved},
                   {item.binding.slot: item.binding for item in resolved},
                   {item.binding.slot: item.profiles for item in resolved},
                   worker_factories=factories, **kwargs)

    def _emit(self, slot, event):
        if self.on_event:
            self.on_event(slot, event)

    async def _turn(self, slot, prompt, *, caller=None, attachments=(), runtime=None,
                    sessions=None, worker_id='', expose=True, turn_id=None,
                    stream_response=False, mcp_delegation=None, intervention=False, turn_options=None,
                    handoff_from=None, handoff_ref=None):
        if caller:
            validate_invocation(self.machine.topology, caller, slot)
        source = caller or handoff_from
        options = dict(attachments=attachments, runtime=runtime, sessions=sessions, worker_id=worker_id,
                       expose=expose, turn_id=turn_id, stream_response=stream_response,
                       mcp_delegation=mcp_delegation, intervention=intervention, turn_options=turn_options)
        if not source:
            return await self._run_call(slot, prompt, **options)
        adapter = runtime.adapter if runtime else self.adapters[slot]
        retried_from = None
        while True:
            if self.state in (State.ABORTING, State.ABORTED_PAUSED):
                raise TurnFailed('会话已中止。')
            prompt_id = uuid.uuid4().hex
            task = asyncio.create_task(self._run_call(slot, prompt, **options))
            attempt = HandoffAttempt(slot, adapter, task, prompt, bool(mcp_delegation))
            self._handoff_attempts[prompt_id] = attempt
            outcome = 'finished'
            try:
                self._emit(slot, StreamEvent(EventKind.HANDOFF_PROMPT, {
                    'prompt_id': prompt_id, 'from_slot': source, 'to_slot': slot,
                    'prompt': prompt, 'retry_of': retried_from,
                }))
                result = await task
                if handoff_ref is not None:
                    handoff_ref[:] = [prompt_id]
                return result
            except asyncio.CancelledError:
                if attempt.replacement is None or asyncio.current_task().cancelling():
                    outcome = 'stopped'
                    raise
                outcome = 'replaced'
                prompt = attempt.replacement
                retried_from = prompt_id
                options['turn_id'] = None
                native = self.native_sessions if sessions is None else sessions
                native.pop(slot, None)
            finally:
                self._handoff_attempts.pop(prompt_id, None)
                self._emit(slot, StreamEvent('handoff_prompt_closed', {'prompt_id': prompt_id, 'status': outcome}))

    def replace_handoff_prompt(self, prompt_id, prompt):
        attempt = self._handoff_attempts.get(prompt_id)
        if (not attempt or attempt.task.done() or attempt.replacement is not None or self._paused_call or
                self.state in (State.ABORTING, State.ABORTED_PAUSED, State.WAIT_PERMISSION)):
            raise ValueError('这次调用已结束、正在重发或等待审批，不能修改。')
        if attempt.mcp_parent and self._mcp_pending.get(attempt.slot):
            raise ValueError('该 Agent 正在等待下级调用。请修改仍在运行的下级调用，或等待下级返回。')
        if prompt == attempt.prompt:
            raise ValueError('提示词没有变化。')
        attempt.adapter.abort()
        attempt.replacement = prompt
        attempt.task.cancel()

    async def _run_call(self, slot, prompt, **options):
        adapter = options['runtime'].adapter if options['runtime'] else self.adapters[slot]
        scope = (options['mcp_delegation'] or {}).get('review_scope', '')
        while True:
            if self.state in (State.ABORTING, State.ABORTED_PAUSED):
                raise TurnFailed('会话已中止。')
            call_id = uuid.uuid4().hex
            task = asyncio.create_task(self._stream_turn(slot, prompt, **options))
            call = self._calls[call_id] = ActiveCall(slot, options['worker_id'], adapter, task, scope)
            try:
                try:
                    result = await task
                except asyncio.CancelledError:
                    if call.retry is None or asyncio.current_task().cancelling():
                        raise
                else:
                    if call.retry is None:
                        return result
                if self.state in (State.ABORTING, State.ABORTED_PAUSED):
                    raise TurnFailed('会话已中止。')
                call.waiting = True
                self._emit(slot, StreamEvent('call_paused', {'call_id': call_id, 'worker_id': call.worker_id}))
                if not await call.retry:
                    raise TurnFailed('会话已中止。')
                options['turn_id'] = None
            finally:
                self._calls.pop(call_id, None)
                if self._paused_call == call_id:
                    self._paused_call = None
            self._emit(slot, StreamEvent('call_resumed', {'call_id': call_id, 'worker_id': call.worker_id}))

    def paused_call(self):
        call = self._calls.get(self._paused_call)
        return {'id': self._paused_call, 'slot': call.slot, 'worker_id': call.worker_id,
                'ready': call.waiting and not call.retry.done()} if call else None

    def stop_current_call(self):
        if self._paused_call or self.state in (State.WAIT_PERMISSION, State.ABORTING, State.ABORTED_PAUSED):
            raise ValueError('当前正在等待处理，不能停止单次调用。')
        for call_id, call in reversed(self._calls.items()):
            if (call.task.done() or call.adapter not in self._active_adapters[call.slot] or
                    self._mcp_pending.get(call.slot) or self._mcp_scope_usage.get((call.slot, call.scope), 0) or
                    any(other is not call and other.adapter is call.adapter and not other.task.done()
                        for other in self._calls.values())):
                continue
            call.adapter.abort()
            call.retry = asyncio.get_running_loop().create_future()
            self._paused_call = call_id
            call.task.cancel()
            return
        raise ValueError('没有可安全单独停止的调用；可等待调用返回或停止整个编排。')

    def retry_current_call(self, call_id):
        call = self._calls.get(call_id) if call_id == self._paused_call else None
        if not call or not call.waiting or call.retry.done() or self.state in (State.ABORTING, State.ABORTED_PAUSED):
            raise ValueError('这次调用尚未暂停完成或已无法重发。')
        call.retry.set_result(True)

    async def _stream_turn(self, slot, prompt, *, attachments=(), runtime=None,
                           sessions=None, worker_id='', expose=True, turn_id=None,
                           stream_response=False, mcp_delegation=None, intervention=False, turn_options=None):
        binding = runtime.binding if runtime else self.bindings[slot]
        if turn_options is None:
            turn_options = self._run_turn_options.get(slot)
        if turn_options is not None:
            model_config, permission_preset, model_override = turn_options
            binding = replace(binding, model_config=model_config, permission_preset=permission_preset)
        adapter = runtime.adapter if runtime else self.adapters[slot]
        profile = runtime.profiles if runtime else self.profiles.get(slot)
        sessions = self.native_sessions if sessions is None else sessions
        if hasattr(profile, 'resolve'):
            profile = profile.resolve()
        turn_id = turn_id or uuid.uuid4().hex
        result = TurnResult(turn_id=turn_id)
        turn_context = {'turn_id': turn_id}
        if turn_options is not None and model_override is not None:
            turn_context['model_override'] = model_override
        if intervention:
            turn_context.update(intervention=True, target_slot=slot)
        if worker_id:
            turn_context['worker_id'] = worker_id
        instructions = f'工作台系统提示词：\n{self.system_prompt}' if self.system_prompt else ''
        prompt_context = {'role_prompts': self.handoff_prompts[slot]}
        delivered_prompt, native_attachments = prepare_turn(
            '\n\n'.join(part for part in (instructions, binding.persona, prompt) if part), attachments, adapter,
            context=prompt_context)
        self._active.add(slot)
        self._active_adapters[slot].add(adapter)
        pending_message_deltas = []
        message_draft = ''
        plain_response = False
        stream = None
        try:
            self._emit(slot, StreamEvent(EventKind.TURN_LIFECYCLE, {**turn_context, 'phase': 'started'}))
            stream = adapter.stream_turn(
                delivered_prompt,
                context={**prompt_context, 'workspace': self.workspace, 'persist_session': True,
                         'attachment_dirs': tuple(dict.fromkeys(item.path.parent for item in attachments)),
                         'text_only': False,
                         **({'browser': self.panel.for_turn(not worker_id and slot==chain(self.machine.topology)[0]) if callable(getattr(type(self.panel),'for_turn',None)) else self.panel} if self.panel and (not worker_id or getattr(self.panel, 'unified', False)) and self.panel_registered(binding.harness_id) else {}),
                         **({'browser': self.browser} if self.browser and not self.panel and slot == self.browser_slot and not worker_id else {}),
                         **({'mcp_delegation': mcp_delegation} if mcp_delegation else {})},
                attachments=native_attachments,
                model_config=binding.model_config, permission_mode=binding.permission_preset,
                session_ref=sessions.get(slot), profile=profile)
            async for event in stream:
                event = StreamEvent(event.kind, {**event.payload, **turn_context})
                if event.kind == EventKind.USAGE:
                    provider_id = usage_provider_id(binding.route_id or binding.provider_id,
                                                    getattr(profile, 'options', {}) or {})
                    model_id = usage_model_id(event.payload.get('model_id'), binding.model_config.model,
                                              (getattr(profile, 'options', {}) or {}).get('model'))
                    event = StreamEvent(event.kind, {**event.payload, 'provider_id': provider_id, 'model_id': model_id})
                if (event.kind == EventKind.MESSAGE and not expose and stream_response
                        and event.payload.get('delta')):
                    if plain_response:
                        self._emit(slot, event)
                    else:
                        pending_message_deltas.append(event)
                        message_draft += event.payload.get('text', '')
                        stripped = message_draft.lstrip()
                        if stripped and not stripped.startswith(('{', '```')):
                            plain_response = True
                            for pending in pending_message_deltas:
                                self._emit(slot, pending)
                            pending_message_deltas.clear()
                elif event.kind != EventKind.MESSAGE or expose:
                    self._emit(slot, event)
                if event.kind == EventKind.MESSAGE:
                    if not event.payload.get('delta'):
                        result.text = event.payload.get('text', '')
                elif event.kind == EventKind.NATIVE_SESSION_ID:
                    sessions[slot] = event.payload.get('session_id')
                elif event.kind == EventKind.USAGE:
                    result.usages.append(event.payload)
                    self.usage.record(self.session_id, binding.route_id or binding.provider_id,
                                      event.payload, slot=slot, worker_id=worker_id,
                                      harness_id=binding.harness_id or binding.provider_id)
                elif event.kind == EventKind.PERMISSION_REQUEST:
                    async with self._permission_lock:
                        self.machine.request_permission()
                        granted = await _maybe_await(self.permission_handler(event)) if self.permission_handler else False
                        if self.machine.state == State.WAIT_PERMISSION:
                            self.machine.resolve_permission()
                        responder = getattr(adapter, 'resolve_permission', None)
                        if responder:
                            responder(event.payload.get('request_id'), granted)
                    if not granted:
                        result.error = '运行时权限未获批准。'
                        return result
                elif event.kind == EventKind.ERROR:
                    result.error = event.payload.get('text', 'error')
        finally:
            try:
                if stream is not None and hasattr(stream, 'aclose'):
                    await stream.aclose()
            finally:
                self._active_adapters[slot].discard(adapter)
                if not self._active_adapters[slot]:
                    self._active.discard(slot)
                self._emit(slot, StreamEvent(EventKind.TURN_LIFECYCLE, {**turn_context, 'phase': 'finished'}))
        return result

    async def _require_ok(self, turn):
        if turn.error:
            raise TurnFailed(turn.error)
        return turn.text

    async def _gate(self, name, payload):
        self.gate_feedback = ''
        if not self.gate_handler:
            raise TurnFailed(f'{name} 需要人工审批，但未配置 gate_handler；已停止在执行前。')
        return bool(await _maybe_await(self.gate_handler(name, payload)))

    @staticmethod
    def _parse_decision(text):
        if not text.strip():
            raise TurnFailed('模型未返回正文或编排决策。')
        stripped = text.strip()
        if stripped.startswith('```'):
            lines = stripped.splitlines()
            if len(lines) >= 3 and lines[-1].strip() == '```':
                stripped = '\n'.join(lines[1:-1]).strip()
        data = None
        try:
            candidate = json.loads(stripped)
            if isinstance(candidate, dict) and candidate.get('action') in ('respond', 'delegate'):
                data = candidate
        except json.JSONDecodeError:
            pass
        if data is None:
            if stripped.startswith(('{', '```')) and '"action"' in stripped and ('"delegate"' in stripped or '"respond"' in stripped):
                raise TurnFailed('编排控制 JSON 无效。')
            return {'action': 'respond', 'answer': text}
        action = data.get('action')
        reviews = data.get('reviews')
        reviews = reviews if isinstance(reviews, list) else []
        if action == 'respond':
            answer = data.get('answer')
            if not isinstance(answer, str) or not answer.strip():
                raise TurnFailed('respond 决策缺少字符串 answer。')
            return {'action': 'respond', 'answer': answer.strip(), 'reviews': reviews}
        if not isinstance(data.get('tasks'), list) or not data['tasks']:
            raise TurnFailed('delegate 决策必须包含非空 tasks。')
        tasks, ids = [], set()
        for item in data['tasks']:
            if not isinstance(item, dict):
                raise TurnFailed('子任务必须是 JSON 对象。')
            task_id = item.get('id')
            prompt = item.get('prompt')
            if not isinstance(task_id, str) or not isinstance(prompt, str):
                raise TurnFailed('子任务 id 和 prompt 必须是字符串。')
            task_id, prompt = task_id.strip(), prompt.strip()
            if not task_id or task_id in ids or not prompt:
                raise TurnFailed('子任务 id 必须唯一，prompt 不能为空。')
            ids.add(task_id)
            tasks.append({'id': task_id, 'prompt': prompt, 'target_slot': item.get('target_slot')})
        return {'action': 'delegate', 'tasks': tasks, 'reviews': reviews}

    def _render_handoff(self, role, stage, **values):
        return render_prompt(self.handoff_prompts[role][stage], **values)

    def _target_slot(self, caller, item):
        targets = delegation_targets(self.machine.topology, caller)
        target = item.get('target_slot')
        if target is None and targets:
            target = targets[0]
        validate_invocation(self.machine.topology, caller, target)
        return target

    def _orchestration_prompt(self, slot, task, results, round_number, review_ids=()):
        targets = delegation_targets(self.machine.topology, slot)
        prompt = self._render_handoff(slot, 'json_dispatch', slot=slot, child='、'.join(targets) or '无', round=round_number,
                                      task=task, results=json.dumps(results, ensure_ascii=False),
                                      instructions=self.handoff_prompts[slot]['coordinate'])
        if review_ids:
            prompt += '\n\n' + self._render_handoff(slot, 'json_review', review_ids=', '.join(review_ids))
        return prompt

    def _mcp_context(self, slot, scope):
        return {**self._mcp_server, 'slot': slot, 'session_id': self.session_id, 'review_scope': scope,
                'invoke': lambda task_id, prompt, target_slot=None: self.mcp_delegate(slot, task_id, prompt, target_slot=target_slot, scope=scope),
                'review': lambda review_id, verdict, evaluation: self.mcp_review(slot, review_id, verdict, evaluation, scope=scope)}

    def _publish_review(self, caller, pending, review_id, verdict, evaluation):
        if (not isinstance(review_id, str) or not review_id or review_id not in pending or
                self._review_stop or verdict not in ('approved', 'changes_requested', 'terminated') or not isinstance(evaluation, str) or
                not evaluation.strip() or len(evaluation) > 8000 or
                (pending[review_id]['status'] != 'done' and verdict == 'approved')):
            return False
        del pending[review_id]
        if verdict == 'terminated':
            self._review_stop = f'{caller} 已终止本轮，不再重试：{evaluation.strip()}'
        self._emit(caller, StreamEvent('handoff_review', {
            'prompt_id': review_id, 'reviewer': caller, 'verdict': verdict, 'evaluation': evaluation.strip(),
        }))
        return True

    def _rework_item(self, slot, item, verdict, result):
        return {**item, 'feedback': self._render_handoff(
            slot, 'subtask_rework', evaluation=verdict['evaluation'].strip(),
            result=result.get('result', result.get('error', '')))}

    async def mcp_review(self, caller, review_id, verdict, evaluation, *, scope=''):
        pending = self._mcp_reviews.get((caller, scope), {})
        entry = pending.get(review_id) if isinstance(review_id, str) else None
        if (caller not in self._mcp_slots or self.state in (State.ABORTING, State.ABORTED_PAUSED, State.DONE) or
                not self._publish_review(caller, pending, review_id, verdict, evaluation)):
            return {'status': 'error', 'error': '评价无效、已提交或不属于当前调用方。'}
        if verdict == 'terminated':
            return {'status': 'terminated', 'review_id': review_id, 'reason': self._review_stop}
        if verdict == 'changes_requested':
            item = self._rework_item(caller, entry['item'], {'evaluation': evaluation}, entry)
            result = await self._mcp_dispatch(caller, item, scope)
            if not result.get('review_id'):
                pending[''] = {'status': 'error', 'error': result.get('error', '重做未返回审批回执')}
                return result
            return {'status': 'done', 'review_id': review_id, 'rework': result}
        return {'status': 'done', 'review_id': review_id}

    async def mcp_delegate(self, caller, task_id, prompt, *, target_slot=None, scope=''):
        """MCP delegate_task entry, shared by in-process invoke and /internal/delegate.

        Returns the same structured subtask result as the JSON delegation path;
        guardrails, worker isolation, usage and abort handling are reused.
        """
        task_id, prompt = str(task_id or '').strip(), str(prompt or '').strip()
        if not task_id or not prompt or len(prompt) > 8000:
            return {'id': task_id, 'status': 'error', 'error': '子任务 id 不能为空，prompt 须为 1 至 8000 字。'}
        if caller not in self._mcp_slots:
            return {'id': task_id, 'status': 'error', 'error': f'{caller} 未启用 MCP 分派。'}
        return await self._mcp_dispatch(caller, {'id': task_id, 'prompt': prompt, 'target_slot': target_slot}, scope)

    async def _mcp_dispatch(self, caller, item, scope):
        task_id = item['id']
        if self._review_stop:
            return {'id': task_id, 'status': 'error', 'error': self._review_stop}
        paused = self._calls.get(self._paused_call)
        if paused and scope and (caller, scope) == (paused.slot, paused.scope):
            return {'id': task_id, 'status': 'error', 'error': '发起分派的调用已暂停。'}
        if scope and (caller, scope) not in self._mcp_reviews:
            return {'id': task_id, 'status': 'error', 'error': '当前分派上下文已结束。'}
        if self.state in (State.ABORTING, State.ABORTED_PAUSED):
            return {'id': task_id, 'status': 'error', 'error': '会话已中止。'}
        if any(attempt.slot == caller and attempt.replacement is not None for attempt in self._handoff_attempts.values()):
            return {'id': task_id, 'status': 'error', 'error': '调用正在重发。'}
        try:
            child = self._target_slot(caller, item)
        except CrossLevelCall as error:
            return {'id': task_id, 'status': 'error', 'error': str(error)}
        if self._dispatches + 1 > self.max_dispatches:
            return {'id': task_id, 'status': 'error',
                    'error': f'会话分派总数超过上限 {self.max_dispatches}。'}
        self._dispatches += 1
        if scope:
            self._mcp_scope_usage[(caller, scope)] += 1
            self._mcp_scope_pending[(caller, scope)] += 1
        self._emit(caller, StreamEvent(EventKind.THOUGHT, {
            'text': f'MCP 工具分派：向 {child} 下发子任务 {task_id}。',
            'mcp_delegation': True, 'tasks': [task_id]}))
        self._mcp_pending[caller] = self._mcp_pending.get(caller, 0) + 1
        try:
            async with self._mcp_semaphores[caller]:
                result = await self._run_subtask(
                    child, item, parent=caller,
                    task=self._task, attachments=self._attachments, isolated=True)
                active_reviews = self._mcp_reviews.get((caller, scope)) if scope else self._mcp_reviews.setdefault((caller, scope), {})
                if active_reviews is not None:
                    if result.get('review_id'):
                        active_reviews[result['review_id']] = {**result, 'item': item}
                    elif scope:
                        active_reviews.setdefault('', {'status': 'error', 'error': result.get('error', '无审批回执')})
                return result
        finally:
            self._mcp_pending[caller] -= 1
            if scope and (caller, scope) in self._mcp_scope_pending:
                self._mcp_scope_pending[(caller, scope)] -= 1

    async def _run_subtask(self, child, item, *, parent, task, attachments, isolated):
        if self._review_stop:
            return {'id': item['id'], 'status': 'error', 'error': self._review_stop}
        if self.a2a_low is not None and (parent, child) == ('Top', 'Low'):
            async def execute(prompt):
                return await self._execute_subtask(child, {**item, 'prompt': prompt}, parent=parent,
                                                   task=task, attachments=attachments, isolated=isolated)
            return await self.a2a_low.send(self.session_id, item['prompt'], execute)
        return await self._execute_subtask(child, item, parent=parent, task=task,
                                           attachments=attachments, isolated=isolated)

    async def _execute_subtask(self, child, item, *, parent, task, attachments, isolated):
        worker_id = f'{parent}-{item["id"]}'
        handoff_ref = []
        try:
            runtime = self.worker_factories.get(child, lambda: None)() if isolated else None
            if isolated and runtime is None:
                raise TurnFailed(f'{child} 缺少独立 Worker 运行时。')
            if child == 'Mid':
                output = await self._orchestrate(
                    'Mid', item['prompt'] + ('\n\n' + item['feedback'] if item.get('feedback') else ''), attachments=attachments, caller=parent,
                    original_task=task, runtime=runtime, worker_id=worker_id, handoff_ref=handoff_ref)
            else:
                sessions = {} if isolated else None
                result = await self._turn(
                    child, self._render_handoff(child, 'worker_turn', task=item['prompt'] + ('\n\n' + item['feedback'] if item.get('feedback') else ''),
                                                instructions=self.handoff_prompts[child]['worker']),
                    caller=parent, attachments=attachments,
                    runtime=runtime, sessions=sessions, worker_id=worker_id, handoff_ref=handoff_ref)
                output = await self._require_ok(result)
            result = {'id': item['id'], 'status': 'done', 'result': output}
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._emit(parent, StreamEvent(EventKind.ERROR, {
                'text': f'子任务 {item["id"]} 失败：{error}', 'worker_id': worker_id}))
            result = {'id': item['id'], 'status': 'error', 'error': str(error)}
        if handoff_ref and self.state not in (State.ABORTING, State.ABORTED_PAUSED):
            result['review_id'] = handoff_ref[0]
            self._emit(parent, StreamEvent('handoff_review_ready', {'prompt_id': handoff_ref[0]}))
        return result

    async def _dispatch_batch(self, tasks, *, parent, task, attachments, isolated):
        semaphore = asyncio.Semaphore(self.max_parallel_tasks)

        async def run_one(item):
            async with semaphore:
                return await self._run_subtask(
                    item['target_slot'], item, parent=parent, task=task, attachments=attachments,
                    isolated=isolated or len(tasks) > 1 or item.get('isolated', False))

        return list(await asyncio.gather(*(run_one(item) for item in tasks)))

    async def _orchestrate(self, slot, task, *, attachments=(), caller=None,
                           original_task=None, runtime=None, worker_id='', handoff_ref=None, scene=None):
        def ensure_active():
            if self._review_stop:
                raise ReviewTerminated(self._review_stop)
            if self.state in (State.ABORTING, State.ABORTED_PAUSED):
                raise TurnFailed('会话已中止。')

        slots = chain(self.machine.topology)
        if slots[-1] == slot:
            result = await self._turn(
                slot, task, caller=caller, attachments=attachments, runtime=runtime,
                sessions={} if runtime else None, worker_id=worker_id, handoff_ref=handoff_ref)
            ensure_active()
            return await self._require_ok(result)
        turn_rules = [self._render_handoff(slot, 'coordination_rules')]
        if scene == 'roundtable_execution':
            turn_rules.append(self._render_handoff(slot, 'roundtable_execution_rules'))
        if scene:
            turn_rules.append(self._render_handoff(slot, scene))
        scene_instructions = '\n\n'.join(turn_rules) + '\n\n'
        sessions = {} if runtime else None
        if slot in self._mcp_slots:
            prompt = scene_instructions + self.handoff_prompts[slot]['coordinate'] + '\n\n' + (original_task or task)
            if original_task and task != original_task:
                prompt += '\n' + self._render_handoff(slot, 'assigned_task', task=task)
            scope = uuid.uuid4().hex
            scoped_reviews = self._mcp_reviews[(slot, scope)] = {}
            self._mcp_scope_usage[(slot, scope)] = 0
            self._mcp_scope_pending[(slot, scope)] = 0
            try:
                for _ in range(self.max_orchestration_rounds):
                    ensure_active()
                    outstanding = [{key: value for key, value in entry.items() if key != 'item'} for entry in scoped_reviews.values()]
                    request = prompt if not outstanding else prompt + '\n\n' + json.dumps(outstanding, ensure_ascii=False)
                    result = await self._turn(
                        slot, request, caller=caller, attachments=attachments, runtime=runtime, expose=False,
                        sessions=sessions, worker_id=worker_id, mcp_delegation=self._mcp_context(slot, scope), handoff_ref=handoff_ref)
                    ensure_active()
                    if '' in scoped_reviews:
                        raise TurnFailed(f'子任务无法继续审批：{scoped_reviews[""]["error"]}。')
                    if self._mcp_scope_pending[(slot, scope)]:
                        raise TurnFailed('上级提前结束请求，仍有子任务未返回审批。')
                    if scoped_reviews:
                        continue
                    text = await self._require_ok(result)
                    if not text.strip():
                        raise TurnFailed('模型未返回正文。')
                    answer_turn = uuid.uuid4().hex if self._mcp_scope_usage[(slot, scope)] else result.turn_id
                    self._emit(slot, StreamEvent(EventKind.MESSAGE, {'text': text, 'final': True, 'turn_id': answer_turn,
                               **({'worker_id': worker_id} if worker_id else {})}))
                    return text
                raise TurnFailed(f'{slot} 编排达到轮次上限 {self.max_orchestration_rounds}，未完成审批或交付。')
            finally:
                self._mcp_reviews.pop((slot, scope), None)
                self._mcp_scope_usage.pop((slot, scope), None)
                self._mcp_scope_pending.pop((slot, scope), None)
        history = []
        pending_reviews = {}
        unapproved_items = {}
        turn_id = uuid.uuid4().hex
        for round_number in range(1, self.max_orchestration_rounds + 1):
            ensure_active()
            prompt = scene_instructions + self._orchestration_prompt(
                slot, original_task or task, history, round_number, pending_reviews)
            if original_task and task != original_task:
                prompt += '\n' + self._render_handoff(slot, 'assigned_task', task=task)
            prompt = with_output_contract(prompt, 'json_review' if pending_reviews else 'json_dispatch')
            result = await self._turn(
                slot, prompt, caller=caller, attachments=attachments, runtime=runtime,
                sessions=sessions, worker_id=worker_id, expose=False, turn_id=turn_id,
                stream_response=not pending_reviews, handoff_ref=handoff_ref)
            turn_id = result.turn_id
            text = await self._require_ok(result)
            try:
                decision = self._parse_decision(text)
            except TurnFailed:
                if pending_reviews:
                    continue
                raise
            ensure_active()
            rework = []
            for review in decision.get('reviews', []):
                if isinstance(review, dict):
                    review_id = review.get('review_id')
                    previous = pending_reviews.get(review_id) if isinstance(review_id, str) else None
                    if self._publish_review(slot, pending_reviews, review_id, review.get('verdict'), review.get('evaluation')):
                        item = unapproved_items.pop(review_id)
                        ensure_active()
                        if review['verdict'] == 'changes_requested':
                            rework.append(self._rework_item(slot, item, review, previous))
            if not rework and pending_reviews:
                continue
            if not rework and decision['action'] == 'respond':
                answer = decision['answer']
                self._emit(slot, StreamEvent(EventKind.MESSAGE, {
                    'text': answer, 'final': True, 'turn_id': turn_id,
                    **({'worker_id': worker_id} if worker_id else {})}))
                return answer
            tasks = rework or decision['tasks']
            if len(tasks) > self.max_tasks_per_round:
                raise TurnFailed(f'单轮子任务超过上限 {self.max_tasks_per_round}。')
            if self._dispatches + len(tasks) > self.max_dispatches:
                raise TurnFailed(f'会话分派总数超过上限 {self.max_dispatches}。')
            try:
                tasks = [{**item, 'target_slot': self._target_slot(slot, item)} for item in tasks]
            except CrossLevelCall as error:
                raise TurnFailed(str(error)) from error
            targets = '、'.join(dict.fromkeys(item['target_slot'] for item in tasks))
            self._dispatches += len(tasks)
            self._emit(slot, StreamEvent(EventKind.THOUGHT, {
                'text': f'第 {round_number} 轮编排：向 {targets} 分派 {len(tasks)} 个独立子任务。',
                'orchestration_round': round_number, 'tasks': [item['id'] for item in tasks]}))
            batch = await self._dispatch_batch(
                tasks, parent=slot, task=original_task or task,
                attachments=attachments, isolated=bool(runtime))
            ensure_active()
            history.extend(batch)
            for item, outcome in zip(tasks, batch):
                review_id = outcome.get('review_id')
                if not review_id:
                    raise TurnFailed(f'子任务 {item["id"]} 未返回可审批的结果：{outcome.get("error", "未知错误")}。')
                pending_reviews[review_id] = outcome
                unapproved_items[review_id] = {**item, 'isolated': bool(runtime) or len(tasks) > 1 or item.get('isolated', False)}
            turn_id = uuid.uuid4().hex
        raise TurnFailed(f'{slot} 编排轮次超过上限 {self.max_orchestration_rounds}，未完成审批或交付。')

    async def intervene(self, slot, prompt, *, attachments=(), require_resume=False, turn_options=None, retry_stopped=False):
        if slot not in chain(self.machine.topology) or slot not in self.adapters:
            raise TurnFailed(f'当前拓扑未启用槽位：{slot}')
        if require_resume and not getattr(self.adapters[slot].metadata, 'supports_resume', False):
            raise TurnFailed(f'{slot} 当前 Harness 不支持原生续接，请新建 @ 直连会话。')
        self.machine.intervene(retry_stopped=retry_stopped)
        try:
            request = self._render_handoff(slot, 'direct_rules') + '\n\n' + self._render_handoff(slot, 'direct', task=prompt)
            result = await self._turn(slot, request, attachments=attachments, intervention=True, turn_options=turn_options)
            return await self._require_ok(result)
        finally:
            if self.state == State.INTERVENTION:
                self.machine.end_intervention()

    async def run(self, task, *, level='L1', attachments=(), retry_stopped=False, turn_options=None):
        self.machine.start(retry_stopped=retry_stopped)
        self._review_stop = ''
        self._run_turn_options = turn_options or {}
        try:
            return await self._run(task, level, attachments)
        except ReviewTerminated as stop:
            if self.state not in (State.ABORTING, State.ABORTED_PAUSED):
                self.machine.abort()
                self.machine.abort_complete()
            self._emit('Top', StreamEvent(EventKind.MESSAGE, {'text': str(stop), 'final': True, 'turn_id': uuid.uuid4().hex}))
            return str(stop)
        finally:
            self._run_turn_options = {}

    async def _run(self, task, level, attachments):
        self._task = task
        self._attachments = tuple(attachments)
        self._dispatches = 0
        self.gate_feedback = ''
        self.machine.triage(level)
        if self.machine.topology == Topology.ONE:
            request = self._render_handoff('Top', 'direct_rules') + '\n\n' + self._render_handoff('Top', 'solo', task=task)
            output = await self._require_ok(await self._turn('Top', request, attachments=attachments))
            self.machine.orchestration_done()
        elif level == 'L3':
            output = await self._run_l3(task, attachments)
        else:
            scene = 'routine_medium' if level == 'L2' else 'routine_simple'
            output = await self._orchestrate('Top', task, attachments=attachments, scene=scene)
            self.machine.orchestration_done()
        return output

    async def _run_l3(self, task, attachments):
        if self.machine.high_order_mode == HighOrderMode.ROUNDTABLE_CONSENSUS:
            plan = await self._roundtable(task, attachments)
            scene = 'roundtable_execution'
        else:
            plan = await self._hierarchical_plan(task, attachments)
            scene = 'hierarchical_execution'
        prompt = self._render_handoff('Top', 'approved_execution', plan=plan)
        output = await self._orchestrate('Top', prompt, attachments=attachments, original_task=task, scene=scene)
        self.machine.orchestration_done()
        return output

    async def _hierarchical_plan(self, task, attachments):
        rework = 0
        while True:
            plan = await self._require_ok(await self._turn(
                'Top', self._render_handoff('Top', 'plan_rules') + '\n\n' + self._render_handoff(
                    'Top', 'plan_turn', task=task, instructions=self.handoff_prompts['Top']['plan']),
                attachments=attachments))
            self.machine.plan_done()
            if not await self._gate('gate1', {'plan': plan}):
                if self.gate_feedback:
                    task += '\n' + self._render_handoff('Top', 'plan_rejected', plan=plan, feedback=self.gate_feedback)
                self.machine.reject()
                rework += 1
                if rework > self.max_rework_rounds:
                    raise TurnFailed('门禁 1 多次未通过，需人工介入。')
                continue
            self.machine.approve()
            if self.machine.topology == Topology.TWO:
                return plan
            advice = await self._require_ok(await self._turn(
                'Mid', self._render_handoff('Mid', 'review_turn', plan=plan, instructions=self.handoff_prompts['Mid']['review']),
                caller='Top', attachments=attachments))
            self.machine.advice_done()
            refined = self._render_handoff('Top', 'review_record', plan=plan, advice=advice)
            if not await self._gate('gate2', {'plan': refined}):
                self.machine.return_to_top()
                rework += 1
                if rework > self.max_rework_rounds:
                    raise TurnFailed('门禁 2 多次未通过，需人工介入。')
                task = self._render_handoff('Top', 'plan_refine', task=task, plan=refined)
                if self.gate_feedback:
                    task += '\n' + self._render_handoff('Top', 'plan_feedback', feedback=self.gate_feedback)
                continue
            self.machine.approve()
            return refined

    @staticmethod
    def _parse_roundtable_vote(text):
        stripped = text.strip()
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[0].lower() in ('```', '```json') and lines[-1].strip() == '```':
            stripped = '\n'.join(lines[1:-1])
        try:
            data = json.loads(stripped)
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict) or data.get('vote') not in ('propose', 'agree', 'disagree'):
            return None
        vote = data['vote']
        fields = {'vote', 'discussion', 'proposal'} if vote == 'propose' else {'vote', 'discussion'}
        if set(data) != fields or any(not isinstance(value, str) or not value.strip() for value in data.values()):
            return None
        return vote, data['discussion'].strip(), data.get('proposal', '').strip()

    async def _roundtable(self, task, attachments):
        transcript = []
        previous_speaker = None
        slots = chain(self.machine.topology)
        supporters = set()
        proposal = ''
        while True:
            speaker = self.machine.speaker
            prompt = self._render_handoff(speaker, 'roundtable_turn', round=self.machine.round, slot=speaker,
                                          instructions=self.handoff_prompts[speaker]['roundtable'],
                                          task=task, transcript='\n'.join(transcript))
            rules = self._render_handoff(speaker, 'roundtable_vote_rules', proposal=proposal or '（尚无）')
            turn = await self._turn(speaker, with_output_contract(prompt + '\n\n' + rules, 'roundtable_vote_rules'),
                                    attachments=attachments, expose=False,
                                    handoff_from=previous_speaker if previous_speaker != speaker else None)
            decision = self._parse_roundtable_vote(await self._require_ok(turn))
            if decision is None or (decision[0] == 'agree' and not proposal):
                vote = 'invalid'
                body = record = '本次未返回有效的方案意见，不计入共识。'
            else:
                vote, discussion, replacement = decision
                if vote == 'propose':
                    if replacement != proposal:
                        supporters.clear()
                    proposal = replacement
                    supporters.add(speaker)
                    body = f'{discussion}\n\n{proposal}'
                    record = f'提出方案：{body}'
                elif vote == 'agree':
                    supporters.add(speaker)
                    body = discussion
                    record = f'同意当前方案：{body}'
                else:
                    body = discussion
                    record = f'暂不同意：{body}'
            self._emit(speaker, StreamEvent(EventKind.MESSAGE, {
                'text': body, 'turn_id': turn.turn_id, 'roundtable_vote': vote,
            }))
            previous_speaker = speaker
            transcript.append(self._render_handoff(speaker, 'roundtable_record', round=self.machine.round, slot=speaker, text=record))
            last = speaker == slots[-1]
            consensus = last and len(supporters) == len(slots)
            self.machine.advance_roundtable(consensus=consensus)
            if last:
                supporters.clear()
            if self.state == State.L3_WAIT_ROUNDTABLE_APPROVAL:
                if await self._gate('roundtable', {'transcript': list(transcript),
                                                  'end_reason': 'consensus' if consensus else 'round_limit'}):
                    self.machine.approve()
                    return proposal if consensus else '\n'.join(transcript)
                if self.gate_feedback:
                    transcript.append(self._render_handoff(speaker, 'roundtable_feedback', feedback=self.gate_feedback))
                proposal = ''
                self.machine.reject()

    def abort(self):
        active = self._active or set(self.bindings)
        adapters = {
            slot: self._active_adapters.get(slot) or {self.adapters[slot]}
            for slot in active
        }
        report = AbortCoordinator(adapters).abort(self.machine, active)
        paused = self._calls.get(self._paused_call)
        if paused and not paused.retry.done():
            paused.retry.set_result(False)
        return report
