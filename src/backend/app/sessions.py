"""Active session controllers for the local FastAPI/WebSocket service."""
from __future__ import annotations

import asyncio
import os
import re
import uuid
from run_evidence import workspace_snapshot, file_changes
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .adapters.base import AuthMode, ModelConfig
from .attachments import resolve_attachments, validate_capabilities
from .orchestrator.dispatcher import Dispatcher
from .orchestrator.state_machine import HighOrderMode, InvalidTransition, State
from .orchestrator.topology import Topology, chain, task_level_for_topology
from .orchestrator.usage import UsageAccumulator
from .runtime import AuthScope, RuntimeManager, ServiceRoute, SlotRuntime
from .store import DEFAULT_ORCHESTRATION_LIMITS, WorkbenchStore
from .orchestrator.handoff_prompts import effective_handoff_prompts
from .browser_session import BrowserSession, origin
from .panel import PanelSession


SETTING_SLOTS = ('Top', 'Mid', 'Low')
ROLE_FIELDS = ('slot', 'model_config', 'persona', 'permission_preset')
ACCOUNT_FIELDS = ('harness_id', 'auth_scope', 'route_policy', 'route', 'enabled_models', 'models_disabled')


class SessionConflict(ValueError):
    pass


class SessionNotFound(ValueError):
    pass


ORCHESTRATION_LIMIT_BOUNDS = {
    'max_orchestration_rounds': (1, 64),
    'max_tasks_per_round': (1, 64),
    'max_parallel_tasks': (1, 32),
    'max_dispatches': (1, 512),
    'max_discussion_rounds': (1, 64),
}


def parse_orchestration_limits(data):
    if data is None:
        return dict(DEFAULT_ORCHESTRATION_LIMITS)
    if not isinstance(data, dict) or set(data) - set(DEFAULT_ORCHESTRATION_LIMITS):
        raise ValueError('未知编排上限参数。')
    parsed = {}
    for name, default in DEFAULT_ORCHESTRATION_LIMITS.items():
        value = data.get(name, default)
        minimum, maximum = ORCHESTRATION_LIMIT_BOUNDS[name]
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f'{name} 必须是 {minimum} 至 {maximum} 的整数。')
        parsed[name] = value
    return parsed


def default_runtime(slot):
    persona = {'Top': '架构规划与最终验收', 'Mid': '方案评审与任务拆解', 'Low': '任务执行与自测'}[slot]
    credential_ref = f'{slot.lower()}-key'
    if slot == 'Top':
        return SlotRuntime(slot, 'qoder', ServiceRoute('qoder-account', credential_ref=credential_ref), persona=persona)
    return SlotRuntime(slot, 'codex_cli',
                       ServiceRoute('ccswitch', kind='ccswitch', auth_mode=AuthMode.CCSWITCH,
                                    credential_ref=credential_ref), persona=persona)


def parse_enabled_models(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError('enabled_models 必须是模型名称数组。')
    models = []
    for model in value:
        if not isinstance(model, str) or not model.strip():
            raise ValueError('enabled_models 必须只包含非空模型名称。')
        if model.strip() not in models:
            models.append(model.strip())
    return models


def parse_runtime(data):
    route_data = data.get('route') or {}
    route = ServiceRoute(
        route_id=route_data.get('route_id') or 'custom',
        kind=route_data.get('kind', 'native'),
        provider_id=route_data.get('provider_id', ''),
        auth_mode=route_data.get('auth_mode', 'account'),
        credential_ref=route_data.get('credential_ref', 'openai'),
        base_url=route_data.get('base_url', ''),
        model=route_data.get('model', ''),
        wire=route_data.get('wire', 'responses'),
        secret=route_data.get('secret', ''))
    model_data = data.get('model_config') or {}
    return SlotRuntime(
        slot=data.get('slot', ''), harness_id=data.get('harness_id', ''), route=route,
        model_config=ModelConfig(model=model_data.get('model', 'auto'),
                                 reasoning_effort=model_data.get('reasoning_effort', ''),
                                 context_window=model_data.get('context_window')),
        persona=data.get('persona', ''),
        permission_preset=data.get('permission_preset', ''),
        auth_scope=data.get('auth_scope', 'shared'),
        route_policy=data.get('route_policy', 'session_pinned'),
        options={**(data.get('options') or {}), 'enabled_models': parse_enabled_models(data.get('enabled_models')),
                 'models_disabled': data.get('models_disabled') is True})


def runtime_data(runtime, *, credential_configured=False):
    route = runtime.route
    return {
        'slot': runtime.slot, 'harness_id': runtime.harness_id,
        'model_config': {'model': runtime.model_config.model,
                         'reasoning_effort': runtime.model_config.reasoning_effort,
                         'context_window': runtime.model_config.context_window},
        'persona': runtime.persona, 'permission_preset': runtime.permission_preset,
        'auth_scope': runtime.auth_scope, 'route_policy': runtime.route_policy, 'options': {},
        'enabled_models': list(runtime.options.get('enabled_models', [])),
        'models_disabled': runtime.options.get('models_disabled', False),
        'route': {'route_id': route.route_id, 'kind': route.kind, 'provider_id': route.provider_id,
                  'auth_mode': route.auth_mode, 'credential_ref': route.credential_ref,
                  'base_url': route.base_url, 'model': route.model, 'wire': route.wire,
                  'credential_configured': credential_configured},
    }


def session_runtime_data(runtime):
    data = runtime_data(runtime)
    data['options'] = {key: runtime.options[key] for key in ('home_name', 'codex_home', 'qoder_home')
                       if key in runtime.options}
    return data


class SessionController:
    def __init__(self, session_id, dispatcher, store, notify_completion=None):
        self.id = session_id
        self.dispatcher = dispatcher
        self.store = store
        self.notify_completion = notify_completion
        self.task = None
        self.orchestrating = False
        self.auto_approved_plans = []
        self.subscribers = set()
        self.pending = {}
        self.waiters = {}
        self.native_diffs = {}

    def publish(self, message):
        for queue in tuple(self.subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(message)

    def emit(self, slot, event):
        payload = dict(event.payload)
        if event.kind == 'native_diff':
            key = (slot, payload.get('worker_id', ''), payload.get('turn_id', ''))
            self.native_diffs[key] = {'slot':slot, 'worker':key[1], 'turn':payload.get('native_turn', ''),
                                      'diff':payload['diff'], 'truncated':payload.get('truncated', False)}
            return
        created_at = datetime.now(timezone.utc).isoformat()
        seq = self.store.append_event(self.id, slot, event.kind, payload, created_at=created_at)
        self.store.update_session(self.id, state=self.dispatcher.state)
        self.publish({'type': 'event', 'session_id': self.id, 'seq': seq,
                      'slot': slot, 'kind': event.kind, 'payload': payload, 'created_at': created_at})

    async def _decision(self, kind, name, payload, *, automatic=False):
        if automatic:
            decision_id = uuid.uuid4().hex
            self.auto_approved_plans.append({'id': decision_id, 'kind': kind, 'name': name, 'payload': payload})
            self.emit('System', _DecisionEvent('decision_result', {'id': decision_id,
                      'name': name, 'approved': True, 'automatic': True}))
            return True
        decision_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        self.waiters[decision_id] = waiter
        self.pending[decision_id] = {'id': decision_id, 'kind': kind, 'name': name, 'payload': payload}
        self.emit('User', _DecisionEvent(kind, {'id': decision_id, 'name': name}))
        self.publish({'type': 'decision', 'session_id': self.id, 'id': decision_id})
        try:
            return bool(await waiter)
        finally:
            self.waiters.pop(decision_id, None)
            self.pending.pop(decision_id, None)
            self.publish({'type': 'decision_closed', 'session_id': self.id, 'id': decision_id})

    async def gate(self, name, payload):
        config = self.store.runtime_snapshot(self.id) or {}
        return await self._decision('gate', name, payload, automatic=config.get('plan_approval_mode') == 'auto')

    async def permission(self, event):
        return await self._decision('permission', 'runtime_permission', dict(event.payload))

    def decide(self, decision_id, approved, feedback='', *, automatic=False):
        waiter = self.waiters.get(decision_id)
        if not waiter or waiter.done():
            return False
        decision = self.pending[decision_id]
        feedback = feedback.strip()
        if decision['kind'] == 'gate':
            if not approved and not feedback:
                raise ValueError('打回方案前，请填写重做意见。')
            self.dispatcher.gate_feedback = feedback if not approved else ''
            if automatic and approved:
                self.auto_approved_plans.append(decision.copy())
        self.emit('System' if automatic else 'User', _DecisionEvent('decision_result', {
            'id': decision_id, 'name': decision['name'], 'approved': approved, 'feedback': feedback,
            **({'automatic': True} if automatic else {}),
        }))
        waiter.set_result(bool(approved))
        return True

    async def _execute(self, operation, *, direct=False):
        self.native_diffs.clear()
        before = ({}, False)
        completed = False
        try:
            before = await asyncio.to_thread(workspace_snapshot, self.dispatcher.workspace)
            result = await operation()
            self.store.update_session(self.id, state=self.dispatcher.state, result=result, error='')
            completed = direct or self.dispatcher.state == State.DONE
        except asyncio.CancelledError:
            self.store.update_session(self.id, state=self.dispatcher.state, error='会话任务已取消。')
            raise
        except Exception as error:
            if self.dispatcher.state == State.ABORTED_PAUSED:
                self.store.update_session(self.id, state=self.dispatcher.state, error='')
            else:
                self.store.update_session(self.id, state=self.dispatcher.state, error=str(error))
                self.emit('System', _DecisionEvent('error', {'text': str(error)}))
        finally:
            self.auto_approved_plans.clear()
            after = await asyncio.to_thread(workspace_snapshot, self.dispatcher.workspace)
            report = await asyncio.to_thread(file_changes, before, after)
            if self.native_diffs:
                report['native_diffs'] = list(self.native_diffs.values())
            self.store.save_changes(self.id, report)
            self.store.save_usage(self.id, self.dispatcher.usage.records(self.id))
            self.store.update_session(self.id, state=self.dispatcher.state)
            if completed and self.notify_completion:
                await asyncio.to_thread(self.notify_completion)
            self.publish({'type': 'finished', 'session_id': self.id})

    async def run(self, task, level, attachments, retry_stopped, turn_options):
        await self._execute(lambda: self.dispatcher.run(task, level=level, attachments=attachments,
                                                       retry_stopped=retry_stopped, turn_options=turn_options))

    async def run_direct(self, slot, task, attachments, require_resume, turn_options, retry_stopped):
        await self._execute(lambda: self.dispatcher.intervene(
            slot, task, attachments=attachments, require_resume=require_resume, turn_options=turn_options,
            retry_stopped=retry_stopped), direct=True)

    def _ensure_inactive(self):
        if self.task and not self.task.done():
            raise SessionConflict('会话正在运行，请停止后再发送。')

    def _record_user_message(self, task, slot, attachments, client_message_id=None):
        self.store.add_attachments(self.id, [item.metadata() for item in attachments])
        self.emit('User', _DecisionEvent('user_message', {
            'text': task, 'target_slot': slot, 'intervention': slot is not None,
            'attachments': [item.public_metadata() for item in attachments],
            **({'client_message_id': client_message_id} if client_message_id else {}),
        }))

    def start(self, task, level, attachments=(), *, retry_stopped=False, append_user=False,
              turn_options=None, client_message_id=None):
        self._ensure_inactive()
        if retry_stopped or append_user:
            self._record_user_message(task, None, attachments, client_message_id)
        self.orchestrating = self.dispatcher.machine.topology != Topology.ONE
        self.task = asyncio.create_task(self.run(task, level, attachments, retry_stopped, turn_options))

    def start_direct(self, slot, task, attachments=(), *, require_resume=False, append_user=False,
                     turn_options=None, client_message_id=None, retry_stopped=False):
        self._ensure_inactive()
        if append_user:
            self._record_user_message(task, slot, attachments, client_message_id)
        self.orchestrating = False
        self.task = asyncio.create_task(self.run_direct(slot, task, attachments, require_resume, turn_options, retry_stopped))

    def abort(self):
        if not self.task or self.task.done():
            return False
        for waiter in self.waiters.values():
            if not waiter.done():
                waiter.set_result(False)
        try:
            report = self.dispatcher.abort()
        except InvalidTransition:
            return False
        self.store.update_session(self.id, state=self.dispatcher.state)
        self.emit('System', _DecisionEvent('abort', {'order': report.order, 'errors': report.errors}))
        return True

    def snapshot(self):
        session = self.store.get_session(self.id)
        active = bool(self.task and not self.task.done())
        return {**session, 'active': active, 'orchestrating': active and self.orchestrating,
                'auto_approved_plans': list(self.auto_approved_plans) if active and self.orchestrating else [],
                'pending': list(self.pending.values()),
                'paused_call': self.dispatcher.paused_call(),
                'attachments': self.store.attachments(self.id),
                'usage': self.dispatcher.usage.records(self.id)}


class _DecisionEvent:
    def __init__(self, kind, payload):
        self.kind = kind
        self.payload = payload


DEFAULT_WORKSPACE = Path(r'D:\AgentProjects\Temp')


class SessionService:
    def __init__(self, store, runtime_manager=None):
        self.store = store
        self.runtime_manager = runtime_manager or RuntimeManager()
        self.controllers = {}
        self.deleting_sessions = set()
        self.detached_subscribers = {}
        self.mcp_server = None
        self.a2a_low = None
        self.panel = None

    def _model_configuration(self):
        with self.store.lock:
            saved = self.store.slot_runtimes()
            accounts = self.store.model_accounts()
        if accounts is not None:
            return accounts, saved
        accounts, bindings = {}, {}
        for slot in SETTING_SLOTS:
            old = saved.get(slot) or runtime_data(default_runtime(slot))
            account_id = f'legacy-{slot.lower()}'
            accounts[account_id] = {key: old[key] for key in ACCOUNT_FIELDS if key in old}
            accounts[account_id].update(label=f"{old['harness_id']} 账户 {len(accounts) + 1}", home_name=slot)
            bindings[slot] = {key: old[key] for key in ROLE_FIELDS if key in old}
            bindings[slot]['account_id'] = None if slot == 'Mid' and slot not in saved else account_id
        return accounts, bindings

    @staticmethod
    def _account_runtime(account, binding):
        runtime = parse_runtime({**{key: account[key] for key in ACCOUNT_FIELDS if key in account},
                                 **{key: binding[key] for key in ROLE_FIELDS if key in binding},
                                 'options': {'home_name': account['home_name']}})
        if 'account_id' in binding and runtime.model_config.model in ('', 'auto') and runtime.options['enabled_models']:
            runtime = replace(runtime, model_config=replace(runtime.model_config, model=runtime.options['enabled_models'][0]))
        return runtime

    def account_runtime(self, account_id, binding=None):
        accounts, _ = self._model_configuration()
        if not isinstance(account_id, str) or account_id not in accounts:
            raise ValueError('所选模型账户不存在。')
        return self._account_runtime(accounts[account_id], binding if binding is not None else {'slot': 'Top'})

    def draft_account_runtime(self, draft):
        if not isinstance(draft, dict) or not isinstance(draft.get('route'), dict):
            raise ValueError('模型账户草稿无效。')
        accounts, _ = self._model_configuration()
        account_id = draft.get('id')
        if not isinstance(account_id, str) or (account_id not in accounts and not re.fullmatch(r'account-[0-9a-f]{32}', account_id)):
            raise ValueError('模型账户 ID 无效。')
        route = draft['route']
        if route.get('auth_mode') == 'api_key' and route.get('clear_secret'):
            raise ValueError('检测需要 API Key；请先取消清除密钥。')
        return self._account_runtime({**draft, 'home_name': accounts.get(account_id, {}).get('home_name', account_id)},
                                     {'slot': 'Top'})

    def configured_runtime(self, slot):
        accounts, bindings = self._model_configuration()
        binding = bindings[slot]
        return None if binding['account_id'] is None else self._account_runtime(accounts[binding['account_id']], binding)

    def settings(self):
        accounts, bindings = self._model_configuration()

        def public(runtime):
            configured = (runtime.route.auth_mode == AuthMode.API_KEY and
                          bool(self.runtime_manager.auth.stored_key(runtime.route.credential_ref)))
            return runtime_data(runtime, credential_configured=configured)

        runtimes = []
        for slot in SETTING_SLOTS:
            binding = bindings[slot]
            account_id = binding['account_id']
            if account_id is None:
                data = replace(default_runtime(slot), persona=binding.get('persona', ''))
            else:
                data = self._account_runtime(accounts[account_id], binding)
            runtimes.append(dict(public(data), account_id=account_id))
        return {'runtimes': runtimes,
                'accounts': [dict({key: value for key, value in public(self._account_runtime(account, {'slot': 'Top'})).items()
                                   if key in ACCOUNT_FIELDS}, id=account_id, label=account['label'])
                             for account_id, account in accounts.items()],
                'default_workspace': self.store.default_workspace() or str(DEFAULT_WORKSPACE)}

    def save_settings(self, request):
        if not isinstance(request, dict):
            raise ValueError('设置必须是对象。')
        default_workspace = None
        if 'default_workspace' in request:
            value = request['default_workspace']
            if not isinstance(value, str):
                raise ValueError('默认工作区必须是路径文本。')
            value = value.strip()
            if not value or value.casefold() == str(DEFAULT_WORKSPACE).casefold():
                default_workspace = ''
            else:
                directory = Path(value).expanduser()
                if not directory.is_absolute() or not directory.is_dir():
                    raise ValueError('默认工作区必须是已存在的绝对目录。')
                default_workspace = str(directory.resolve())
        with self.store.lock:
            if 'runtimes' not in request:
                return self._save_split_settings(request, default_workspace)
            if 'bindings' in request or 'personas' in request:
                raise ValueError('请分别保存模型账户与角色绑定。')
            if 'accounts' in request or self.store.model_accounts() is not None:
                current = self.settings()
                if (request['runtimes'] == current['runtimes'] and
                        request.get('accounts', current['accounts']) == current['accounts']):
                    self.store.save_slot_runtimes({}, default_workspace=default_workspace)
                    return self.settings()
                raise ValueError('请分别保存模型账户与角色绑定。')
            normalized = self._normalize_logins(self._settings_by_slot(request['runtimes']))
            self.store.save_slot_runtimes(normalized, default_workspace=default_workspace)
            return self.settings()

    @staticmethod
    def _settings_by_slot(items):
        if not isinstance(items, list) or len(items) != len(SETTING_SLOTS):
            raise ValueError('必须同时提交 Top、Mid、Low 配置。')
        by_slot = {}
        for item in items:
            if not isinstance(item, dict) or item.get('slot') not in SETTING_SLOTS or item['slot'] in by_slot:
                raise ValueError('设置必须各包含一个 Top、Mid、Low 槽位。')
            by_slot[item['slot']] = item
        return by_slot

    def _normalize_logins(self, items, *, accounts=False):
        normalized = {}
        secrets_to_save = {}
        refs_to_clear = set()
        for slot, item in items.items():
            route_data = item.get('route') or {}
            if not isinstance(route_data, dict):
                raise ValueError('route 必须是对象。')
            secret = route_data.get('secret', '')
            clear_secret = route_data.get('clear_secret', False)
            if not isinstance(secret, str) or not isinstance(clear_secret, bool):
                raise ValueError('密钥和清除标记格式无效。')
            clean_route = {key: value for key, value in route_data.items()
                           if key not in ('secret', 'clear_secret', 'credential_configured')}
            runtime = parse_runtime({**item, 'slot': 'Top' if accounts else slot, 'route': clean_route,
                                     'options': {'home_name': item['home_name']} if accounts else {}})
            resolved = self.runtime_manager.compose(runtime)
            runtime = replace(runtime, permission_preset=resolved.binding.permission_preset,
                              model_config=resolved.binding.model_config)
            enabled_models = runtime.options['enabled_models']
            if not accounts and enabled_models and runtime.model_config.model and runtime.model_config.model not in enabled_models:
                raise ValueError(f'{slot} 当前模型未在启用模型清单中。')
            normalized[slot] = runtime_data(runtime)
            if runtime.route.auth_mode != AuthMode.API_KEY:
                if secret or clear_secret:
                    raise ValueError(f'{slot} 当前认证模式不接收密钥操作。')
                continue
            ref = runtime.route.credential_ref
            stored = self.runtime_manager.auth.stored_key(ref)
            if clear_secret and secret:
                raise ValueError(f'{slot} 不能同时替换和清除密钥。')
            if not secret and not clear_secret and not stored and not (accounts and item['allow_missing_key']):
                raise ValueError(f'{slot} 尚未保存 API Key，请输入密钥。')
            if secret:
                previous = secrets_to_save.get(ref)
                if previous is not None and previous != secret:
                    raise ValueError('同一凭据名称不能在一次保存中写入不同密钥。')
                if ref in refs_to_clear:
                    raise ValueError('同一凭据名称不能在一次保存中同时替换和清除。')
                secrets_to_save[ref] = secret
            if clear_secret:
                if ref in secrets_to_save:
                    raise ValueError('同一凭据名称不能在一次保存中同时替换和清除。')
                refs_to_clear.add(ref)
        for ref, secret in secrets_to_save.items():
            self.runtime_manager.auth.save_key(secret, ref)
        for ref in refs_to_clear:
            self.runtime_manager.auth.clear_key(ref)
        return normalized

    def _save_split_settings(self, request, default_workspace):
        personas = request.get('personas', {})
        if not isinstance(personas, dict) or any(slot not in SETTING_SLOTS or not isinstance(value, str)
                                                for slot, value in personas.items()):
            raise ValueError('角色提示词必须按 Top、Mid、Low 槽位提交文本。')
        if 'accounts' not in request and 'bindings' not in request and not personas:
            if default_workspace is None:
                raise ValueError('未提交可保存的设置。')
            self.store.save_slot_runtimes({}, default_workspace=default_workspace)
            return self.settings()
        old_accounts, bindings = self._model_configuration()
        accounts = old_accounts
        if 'accounts' in request and 'bindings' in request:
            raise ValueError('请分别保存模型账户与角色绑定。')
        if 'accounts' in request:
            items = request['accounts']
            if not isinstance(items, list) or len(items) > 48:
                raise ValueError('模型账户数量不能超过 48。')
            drafts = {}
            for item in items:
                account_id = item.get('id') if isinstance(item, dict) else None
                if (not isinstance(account_id, str) or account_id in drafts or
                        (account_id not in old_accounts and not re.fullmatch(r'account-[0-9a-f]{32}', account_id))):
                    raise ValueError('模型账户 ID 无效或重复。')
                label = item.get('label')
                if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80:
                    raise ValueError('账户名称必须为 1 至 80 字。')
                old = old_accounts.get(account_id, {})
                route = item.get('route') or {}
                drafts[account_id] = {**{key: item[key] for key in ACCOUNT_FIELDS if key in item},
                                      'label': label.strip(), 'home_name': old.get('home_name', account_id),
                                      'allow_missing_key': bool(old and isinstance(route, dict) and all(
                                          old.get('route', {}).get(key) == route.get(key)
                                          for key in ('auth_mode', 'credential_ref')))}
            for slot, binding in bindings.items():
                if binding.get('account_id') is not None and binding['account_id'] not in drafts:
                    bindings[slot] = {'slot': slot, 'account_id': None,
                                      'persona': binding.get('persona', '')}
            normalized = self._normalize_logins(drafts, accounts=True)
            accounts = {account_id: {**{key: data[key] for key in ACCOUNT_FIELDS},
                                     'label': drafts[account_id]['label'], 'home_name': drafts[account_id]['home_name']}
                        for account_id, data in normalized.items()}
            for binding in bindings.values():
                account_id = binding['account_id']
                if account_id is None:
                    continue
                old, new = old_accounts[account_id], accounts[account_id]
                if (any(old.get(key) != new.get(key) for key in ('harness_id', 'auth_scope')) or any(
                        old['route'].get(key) != new['route'].get(key)
                        for key in ('kind', 'auth_mode', 'base_url', 'model', 'wire', 'credential_ref'))):
                    binding.update(model_config={'model': '', 'reasoning_effort': ''}, permission_preset='')
                allowed = new['enabled_models']
                if new['models_disabled']:
                    binding['model_config'] = {'model': '', 'reasoning_effort': ''}
                elif allowed and binding.get('model_config', {}).get('model') not in allowed:
                    binding['model_config'] = {'model': allowed[0], 'reasoning_effort': ''}
        elif 'bindings' in request:
            for slot, binding in self._settings_by_slot(request['bindings']).items():
                account_id = binding.get('account_id')
                if account_id is None:
                    bindings[slot] = {'slot': slot, 'account_id': None,
                                      'persona': binding.get('persona', bindings[slot].get('persona', ''))}
                    continue
                if not isinstance(account_id, str) or account_id not in accounts:
                    raise ValueError(f'{slot} 所选模型账户不存在。')
                runtime = self._account_runtime(accounts[account_id], binding)
                self._check_enabled_model(runtime, allow_disabled=True)
                self.runtime_manager.compose(runtime)
                data = runtime_data(runtime)
                bindings[slot] = {'account_id': account_id, **{key: data[key] for key in ROLE_FIELDS}}
        for slot, persona in personas.items():
            bindings[slot]['persona'] = persona
        self._persist_configuration(bindings, accounts, default_workspace)
        return self.settings()

    def _persist_configuration(self, bindings, accounts, default_workspace):
        self.store.save_slot_runtimes(bindings, default_workspace=default_workspace, accounts=accounts)

    @staticmethod
    def _check_enabled_model(runtime, *, allow_disabled=False):
        if runtime.options.get('models_disabled') and not allow_disabled:
            raise ValueError(f'{runtime.slot} 的账户未启用任何模型，请在设置中启用模型或切换账户。')
        enabled = runtime.options.get('enabled_models', [])
        if enabled and runtime.model_config.model and runtime.model_config.model not in enabled:
            raise ValueError(f'{runtime.slot} 当前模型未在启用模型清单中。')

    def _validated_runtimes(self, raw_runtimes, slots):
        if len(raw_runtimes) != len(slots):
            raise ValueError(f'必须依次配置：{"、".join(slots)}。')
        parsed = []
        for slot, item in zip(slots, raw_runtimes):
            runtime = (item if isinstance(item, SlotRuntime) else self.account_runtime(item['account_id'], item)
                       if isinstance(item, dict) and 'account_id' in item else parse_runtime(item))
            if runtime.slot != slot:
                raise ValueError(f'槽位顺序必须为：{"、".join(slots)}。')
            self._check_enabled_model(runtime)
            parsed.append(runtime)
        return parsed

    def _mcp_slots(self, enabled, resolved, slots):
        mcp_slots = []
        if enabled:
            if not self.mcp_server:
                raise ValueError('当前服务未配置 MCP 分派内部端点。')
            for item in resolved:
                slot = item.binding.slot
                if slot == slots[-1]:
                    continue
                if item.binding.harness_id != 'codex_cli':
                    raise ValueError(
                        f'MCP 分派当前仅支持 Codex CLI 上级 Harness（{slot} 为 {item.binding.harness_id}）。')
                mcp_slots.append(slot)
        return mcp_slots

    def _build_controller(self, session_id, workspace, topology, mode, resolved, parsed,
                          orchestration_limits, *, mcp_slots=(), state=None, system_prompt='', handoff_prompts=None,
                          native_sessions=None, usage=(), browser_site=None, browser_slot=None, shared_panel=False, panel_web_only=False, panel_on_demand=False):
        dispatcher = Dispatcher(
            {item.binding.slot: item.adapter for item in resolved},
            {item.binding.slot: item.binding for item in resolved},
            {item.binding.slot: item.profiles for item in resolved},
            worker_factories={
                runtime.slot: (lambda runtime=runtime: self.runtime_manager.compose(runtime))
                for runtime in parsed
            },
            topology=topology, high_order_mode=mode, session_id=session_id,
            workspace=workspace, mcp_slots=mcp_slots, system_prompt=system_prompt, handoff_prompts=handoff_prompts,
            mcp_server=self.mcp_server, a2a_low=self.a2a_low, **orchestration_limits)
        if self.panel and panel_on_demand:
            dispatcher.panel = PanelSession(self.panel, session_id, None, workspace, on_demand=True, unified=True)
            dispatcher.panel_registered = self.store.panel_registered
        elif shared_panel and self.panel:
            dispatcher.panel = PanelSession(self.panel, session_id, browser_site, workspace, web_only=panel_web_only, on_demand=panel_on_demand)
            dispatcher.panel_registered = self.store.panel_registered
        elif browser_site and not shared_panel:
            dispatcher.browser = BrowserSession(browser_site)
            dispatcher.browser_slot = browser_slot
        dispatcher.usage = UsageAccumulator(usage)
        dispatcher.native_sessions.update(native_sessions or {})
        if state is not None:
            dispatcher.machine.restore(state)
        controller = SessionController(session_id, dispatcher, self.store,
                                       notify_completion=self.panel.notify_task_completed if self.panel else None)
        dispatcher.on_event = controller.emit
        dispatcher.gate_handler = controller.gate
        dispatcher.permission_handler = controller.permission
        self.controllers[session_id] = controller
        controller.subscribers.update(self.detached_subscribers.pop(session_id, ()))
        return controller

    def resolve_workspace(self, value):
        if value is not None and not isinstance(value, str):
            raise ValueError('工作区必须是路径文本。')
        entered = (value or '').strip()
        configured = self.store.default_workspace() if not entered else ''
        workspace = Path(entered or configured or DEFAULT_WORKSPACE).expanduser()
        if not entered and not configured:
            if not workspace.is_absolute():
                raise ValueError('请在设置中选择本机默认工作区。')
            try:
                workspace.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise ValueError('无法创建默认工作区，请在设置中选择其他目录。') from error
        if not workspace.is_dir():
            raise ValueError('工作区必须是已存在的目录。')
        return workspace.resolve()

    def _web_grant(self, request, harness):
        if 'panel_grant' not in request:
            return None
        site = origin(request['panel_grant'])
        if not (self.panel and self.panel.ready):
            raise ValueError('桌面面板未就绪，请使用桌面启动器。未调用模型。')
        if not self.store.panel_registered(harness):
            raise ValueError('此 Harness 的项目 MCP 已注销，请在「修复与初始化」注册后再发送。')
        return site

    def create(self, request):
        task = str(request.get('task') or '').strip()
        raw_runtimes = request.get('runtimes')
        if raw_runtimes is None:
            accounts, bindings = self._model_configuration()
            configured_topology = Topology.THREE if bindings['Mid']['account_id'] is not None else Topology.TWO
        else:
            configured_topology = Topology.THREE if isinstance(raw_runtimes, list) and any(
                isinstance(binding, dict) and binding.get('slot') == 'Mid' and binding.get('account_id')
                for binding in raw_runtimes) else Topology.TWO
        topology = request.get('topology', configured_topology)
        mode = request.get('high_order_mode', HighOrderMode.HIERARCHICAL_GATE)
        plan_approval = self._plan_approval_mode(request.get('plan_approval_mode', 'manual'))
        level = task_level_for_topology(topology, request.get('level', 'L3'))
        orchestration_limits = parse_orchestration_limits(request.get('orchestration_limits'))
        if not task or len(task) > 8000:
            raise ValueError('任务长度必须为 1 至 8000 字。')
        if mode not in (HighOrderMode.HIERARCHICAL_GATE, HighOrderMode.ROUNDTABLE_CONSENSUS):
            raise ValueError('未知高阶模式。')
        slots = chain(topology)
        target_slot = request.get('target_slot')
        if target_slot is not None and target_slot not in slots:
            raise ValueError(f'当前拓扑未启用直连槽位：{target_slot}')
        if raw_runtimes is None:
            missing = [slot for slot in slots if bindings[slot]['account_id'] is None]
            if missing:
                raise ValueError(f'请先在槽位设置中为 {"、".join(missing)} 槽位选择账户。')
            raw_runtimes = [self._account_runtime(accounts[bindings[slot]['account_id']], bindings[slot]) for slot in slots]
        parsed = self._validated_runtimes(raw_runtimes, slots)
        attachments = resolve_attachments(request.get('attachments'))
        resolved = [self.runtime_manager.compose(runtime) for runtime in parsed]
        direct_adapters = [item.adapter for item in resolved if item.binding.slot == target_slot]
        validate_capabilities(attachments, direct_adapters if target_slot else [item.adapter for item in resolved])
        mcp_delegation = len(slots) > 1 and bool(request.get('mcp_delegation'))
        mcp_slots = self._mcp_slots(mcp_delegation, resolved, slots)
        browser_site = request.get('browser_site')
        browser_slot = request.get('browser_slot', 'Top')
        shared_panel = request.get('shared_panel') is True
        grant = self._web_grant(request, next(item.binding.harness_id for item in resolved if item.binding.slot == (target_slot or 'Top')))
        on_demand = bool(self.panel) and not grant
        web_only = bool((grant or on_demand) and not shared_panel)
        shared_panel = shared_panel or on_demand
        if on_demand:
            browser_site, web_only = None, False
        if grant:
            shared_panel, browser_site = True, grant
        if shared_panel and not on_demand and not (self.panel and self.panel.ready):
            raise ValueError('桌面面板未就绪，请使用桌面启动器。')
        if browser_site:
            browser_site = origin(browser_site)
            if not shared_panel and not any(item.binding.slot == browser_slot and item.binding.harness_id == 'codex_cli' for item in resolved):
                raise ValueError('请为隔离浏览器选择已配置的 Codex 槽位。')
        effective = [replace(runtime, permission_preset=item.binding.permission_preset,
                             model_config=item.binding.model_config)
                     for runtime, item in zip(parsed, resolved)]
        runtime_snapshot = {'runtimes': [
                                {**session_runtime_data(runtime), **({'bound_account_id': source['account_id']}
                                  if isinstance(source, dict) and source.get('account_id') else {})}
                                for runtime, source in zip(effective, raw_runtimes)],
                            'mcp_delegation': mcp_delegation, 'initial_target_slot': target_slot,
                            'plan_approval_mode': plan_approval,
                            'handoff_prompts': effective_handoff_prompts(self.store.handoff_prompts())}
        if browser_site:
            runtime_snapshot.update(browser_site=browser_site, browser_slot=browser_slot)
        if shared_panel:
            runtime_snapshot['shared_panel'] = True
            runtime_snapshot['panel_web_only'] = web_only
            runtime_snapshot['panel_on_demand'] = on_demand
        workspace = self.resolve_workspace(request.get('workspace'))
        session_id = uuid.uuid4().hex
        try:
            self.store.create_session(workspace=str(workspace.resolve()), task=task,
                                      topology=topology, high_order_mode=mode,
                                      level=level, state=State.DONE if target_slot else State.IDLE,
                                      session_id=session_id, orchestration_limits=orchestration_limits,
                                      runtime_snapshot=runtime_snapshot,
                                      attachments=[item.metadata() for item in attachments])
            controller = self._build_controller(
                session_id, str(workspace.resolve()), topology, mode, resolved, parsed,
                orchestration_limits, mcp_slots=mcp_slots, browser_site=browser_site, browser_slot=browser_slot,
                handoff_prompts=runtime_snapshot['handoff_prompts'],
                state=State.DONE if target_slot else None, shared_panel=shared_panel, panel_web_only=web_only, panel_on_demand=on_demand)
            if target_slot:
                controller.start_direct(target_slot, task, attachments)
            else:
                controller.start(task, level, attachments)
            return session_id
        except Exception:
            self.controllers.pop(session_id, None)
            raise

    @staticmethod
    def _plan_approval_mode(mode):
        if mode not in ('manual', 'auto'):
            raise ValueError('方案审批模式必须为手动审批或自动通过。')
        return mode

    def save_run_settings(self, session_id, patch):
        if isinstance(patch, dict) and set(patch) == {'plan_approval_mode'}:
            return self.save_plan_approval(session_id, patch['plan_approval_mode'])
        self._manage_idle_session(session_id)
        session = self.store.get_session(session_id)
        if session['archived_at'] or session['state'] not in (State.IDLE, State.DONE, State.ABORTED_PAUSED):
            raise SessionConflict('只有空闲且未归档的会话可以修改运行设置。')
        if not isinstance(patch, dict) or not patch or set(patch) - {'topology', 'high_order_mode', 'level', 'orchestration_limits', 'plan_approval_mode'}:
            raise ValueError('无效的运行设置。')
        topology = patch.get('topology', session['topology'])
        mode = patch.get('high_order_mode', session['high_order_mode'])
        level = task_level_for_topology(topology, patch.get('level', session['level']))
        if mode not in (HighOrderMode.HIERARCHICAL_GATE, HighOrderMode.ROUNDTABLE_CONSENSUS):
            raise ValueError('未知高阶模式。')
        slots = chain(topology)
        limits = parse_orchestration_limits(patch.get('orchestration_limits', session['orchestration_limits']))
        snapshot = self.store.runtime_snapshot(session_id)
        if not snapshot:
            raise ValueError('旧会话未保存运行时快照，请新建会话。')
        if 'plan_approval_mode' in patch:
            snapshot['plan_approval_mode'] = self._plan_approval_mode(patch['plan_approval_mode'])
        if topology != session['topology']:
            by_slot = {item['slot']: item for item in snapshot['runtimes']}
            for slot in slots:
                if slot in by_slot:
                    continue
                accounts, bindings = self._model_configuration()
                account_id = bindings[slot]['account_id']
                if account_id is None:
                    raise ValueError(f'请先在模型账户中为 {slot} 配置默认账户。')
                runtime = self._account_runtime(accounts[account_id], bindings[slot])
                self._check_enabled_model(runtime)
                by_slot[slot] = {**session_runtime_data(runtime), 'bound_account_id': account_id}
            if snapshot.get('mcp_delegation') and any(by_slot[slot]['harness_id'] != 'codex_cli' for slot in slots[:-1]):
                raise ValueError('MCP 分派当前仅支持 Codex CLI 上级 Harness。')
            snapshot['runtimes'] = list(by_slot.values())
        self.store.save_run_settings(session_id, topology, mode, level, limits, snapshot)
        controller = self.controllers.get(session_id)
        if controller and (topology, mode, limits) != (session['topology'], session['high_order_mode'], session['orchestration_limits']):
            controller.run_settings_changed = True

    def save_plan_approval(self, session_id, mode):
        mode = self._plan_approval_mode(mode)
        self._ensure_not_deleting(session_id)
        session = self.store.get_session(session_id)
        if not session:
            raise SessionNotFound('会话不存在。')
        if session['archived_at']:
            raise SessionConflict('归档会话不能修改方案审批。')
        self.store.save_plan_approval(session_id, mode)
        controller = self.controllers.get(session_id)
        if mode == 'auto' and controller:
            for decision in list(controller.pending.values()):
                if decision['kind'] == 'gate':
                    controller.decide(decision['id'], True, automatic=True)

    def append(self, session_id, request):
        self._ensure_not_deleting(session_id)
        session = self.store.get_session(session_id)
        if not session:
            raise SessionNotFound('会话不存在。')
        if session['archived_at']:
            raise SessionConflict('请先恢复已归档的会话。')
        task = str(request.get('task') or '').strip()
        target_slot = request.get('target_slot')
        slots = chain(session['topology'])
        retry_stopped = request.get('retry_stopped') is True
        main_flow = target_slot is None
        if not task or len(task) > 8000:
            raise ValueError('消息长度必须为 1 至 8000 字。')
        if not main_flow and target_slot not in slots:
            raise ValueError(f'当前拓扑未启用直连槽位：{target_slot}')
        client_message_id = request.get('client_message_id')
        if client_message_id is not None:
            if not isinstance(client_message_id, str) or not re.fullmatch(r'[0-9a-f-]{36}', client_message_id):
                raise ValueError('消息标识无效。')
            for event in self.store.events(session_id):
                if event['kind'] == 'user_message' and event['payload'].get('client_message_id') == client_message_id:
                    if (event['payload'].get('text'), event['payload'].get('target_slot')) != (task, target_slot):
                        raise SessionConflict('消息标识已用于其他内容。')
                    return session_id
        controller = self.controllers.get(session_id)
        if controller:
            controller._ensure_inactive()
        if retry_stopped and session['state'] != State.ABORTED_PAUSED:
            raise SessionConflict('只有已停止的请求可以重发。')
        if main_flow and not retry_stopped and session['state'] not in (State.IDLE, State.DONE, State.ABORTED_PAUSED):
            raise SessionConflict('当前轮次尚未结束，请等待停止完成后再发送。')
        attachments = resolve_attachments(request.get('attachments'))
        snapshot = self.store.runtime_snapshot(session_id) or {}
        by_slot = {item['slot']: item for item in snapshot.get('runtimes', [])}
        current_runtimes = [by_slot[slot] for slot in slots if slot in by_slot]
        mcp_slots = set(slots[:-1]) if snapshot.get('mcp_delegation') else set()
        settings_changed = bool(controller and getattr(controller, 'run_settings_changed', False))
        rebuild = controller is None or settings_changed or (main_flow and (
            not set(slots).issubset(controller.dispatcher.adapters) or not mcp_slots.issubset(controller.dispatcher._mcp_slots)))
        raw = next((item for item in snapshot.get('runtimes', [])
                    if isinstance(item, dict) and item.get('slot') == target_slot), None)
        if not rebuild:
            adapters = controller.dispatcher.adapters
        else:
            if not snapshot:
                raise ValueError('旧会话未保存运行时快照，只能查看历史，不能续问。')
            if not main_flow and raw is None:
                raise ValueError(f'会话缺少 {target_slot} 的运行时快照。')
            if main_flow or settings_changed or self.panel or snapshot.get('shared_panel') or 'panel_grant' in request:
                parsed = self._validated_runtimes(current_runtimes, slots)
            else:
                parsed = self._validated_runtimes([raw], (target_slot,))
            resolved = [self.runtime_manager.compose(runtime) for runtime in parsed]
            adapters = {item.binding.slot: item.adapter for item in resolved}
        saved_options = snapshot.get('slot_turn_options', {})
        if main_flow:
            turn_options = {item['slot']: self._resolve_turn_options(item, item['slot'], saved_options[item['slot']], adapters[item['slot']])
                            for item in current_runtimes if saved_options.get(item['slot'])}
        else:
            options = saved_options.get(target_slot, {})
            if 'turn_options' in request:
                options = {**options, **self._normalize_turn_options(request['turn_options'])}
            turn_options = self._resolve_turn_options(raw, target_slot, options, adapters[target_slot]) if options else None
        grant_slot = 'Top' if main_flow else target_slot
        grant = self._web_grant(request, next((item['harness_id'] for item in snapshot.get('runtimes', []) if item['slot']==grant_slot), ''))
        web_only = snapshot.get('panel_web_only', not snapshot.get('shared_panel'))
        on_demand = bool(self.panel) and not grant
        if on_demand:
            web_only = False
        panel_followup = bool(on_demand or grant or (controller.dispatcher.panel if controller else snapshot.get('shared_panel') and self.panel))
        replaced_slot = target_slot in snapshot.get('native_resume_after', {})
        require_resume = not (retry_stopped or panel_followup or replaced_slot)
        if not main_flow and require_resume and not getattr(adapters[target_slot].metadata, 'supports_resume', False):
            raise ValueError(f'{target_slot} 当前 Harness 不支持原生续接，请新建 @ 直连会话。')
        validate_capabilities(attachments, adapters.values() if main_flow else [adapters[target_slot]])
        if rebuild:
            previous = controller
            native_sessions = {}
            for event in self.store.events(session_id):
                payload = event['payload']
                if (event['kind'] == 'native_session_id' and event['slot'] in slots and
                        event['seq'] > snapshot.get('native_resume_after', {}).get(event['slot'], 0) and
                        not payload.get('worker_id') and isinstance(payload.get('session_id'), str)):
                    native_sessions[event['slot']] = payload['session_id']
            controller = self._build_controller(
                session_id, session['workspace'], session['topology'], session['high_order_mode'],
                resolved, parsed, session['orchestration_limits'], state=session['state'],
                mcp_slots=self._mcp_slots(bool(mcp_slots), resolved, slots) if main_flow else (),
                system_prompt=snapshot.get('system_prompt', ''),
                handoff_prompts=snapshot.get('handoff_prompts'),
                native_sessions=native_sessions, usage=self.store.usage(session_id),
                browser_site=None if on_demand else grant or snapshot.get('browser_site'), browser_slot=snapshot.get('browser_slot'), shared_panel=bool(on_demand or grant or snapshot.get('shared_panel')), panel_web_only=web_only, panel_on_demand=on_demand)
            if previous:
                controller.subscribers.update(previous.subscribers)
                if previous.dispatcher.browser and controller.dispatcher.browser:
                    controller.dispatcher.browser = previous.dispatcher.browser
        if grant or (on_demand and not getattr(controller.dispatcher.panel, 'unified', False)):
            controller.dispatcher.panel = PanelSession(self.panel, session_id, grant, session['workspace'], web_only=web_only, on_demand=on_demand, unified=on_demand)
            controller.dispatcher.panel_registered = self.store.panel_registered
        if grant or (on_demand and not snapshot.get('panel_on_demand')):
            self.store.save_panel_grant(session_id, grant, web_only, on_demand=on_demand)
        if main_flow:
            controller.start(task, task_level_for_topology(session['topology'], session['level']), attachments,
                             retry_stopped=retry_stopped, append_user=True,
                             turn_options=turn_options, client_message_id=client_message_id)
        else:
            controller.start_direct(target_slot, task, attachments, require_resume=require_resume, append_user=True,
                                    turn_options=turn_options, client_message_id=client_message_id, retry_stopped=retry_stopped)
        return session_id

    @staticmethod
    def _normalize_turn_options(options):
        if not isinstance(options, dict) or set(options) - {'model', 'reasoning_effort', 'permission_preset'} or any(
                not isinstance(value, str) or len(value) > 256 for value in options.values()):
            raise ValueError('续接请求的模型、推理强度或审批配置无效。')
        normalized = {key: value.strip() for key, value in options.items()}
        if normalized.get('model') == '':
            raise ValueError('续接请求的模型名称不能为空。')
        return normalized

    def _resolve_turn_options(self, raw, slot, options, adapter):
        if raw is None:
            raise ValueError(f'会话缺少 {slot} 的运行时快照。')
        runtime = parse_runtime(raw)
        model_config = replace(runtime.model_config, **{key: options[key] for key in ('model', 'reasoning_effort') if key in options})
        candidate = replace(runtime, model_config=model_config,
                            permission_preset=options.get('permission_preset', runtime.permission_preset))
        self._check_enabled_model(candidate)
        candidate = self.runtime_manager.validate_runtime(candidate, adapter)
        return candidate.model_config, candidate.permission_preset, options.get('model')

    def save_slot_turn_options(self, session_id, slot, patch):
        session = self.store.get_session(session_id)
        if not session:
            raise SessionNotFound('会话不存在。')
        if session['archived_at']:
            raise SessionConflict('请先恢复已归档的会话。')
        if slot not in chain(session['topology']):
            raise ValueError(f'当前拓扑未启用槽位：{slot}')
        snapshot = self.store.runtime_snapshot(session_id) or {}
        raw = next((item for item in snapshot.get('runtimes', []) if item['slot'] == slot), None)
        if raw is None:
            raise ValueError(f'会话缺少 {slot} 的运行时快照。')
        options = {**snapshot.get('slot_turn_options', {}).get(slot, {}), **self._normalize_turn_options(patch)}
        controller = self.controllers.get(session_id)
        adapter = controller.dispatcher.adapters.get(slot) if controller else None
        if adapter is None:
            adapter = self.runtime_manager.compose(parse_runtime(raw)).adapter
        self._resolve_turn_options(raw, slot, options, adapter)
        self.store.save_slot_turn_options(session_id, snapshot, slot, options)
        return options

    def replace_slot(self, session_id, slot, account_id, turn_options=None):
        self._ensure_not_deleting(session_id)
        session = self.store.get_session(session_id)
        if not session:
            raise SessionNotFound('会话不存在。')
        if session['archived_at']:
            raise SessionConflict('请先恢复已归档的会话。')
        controller = self.controllers.get(session_id)
        if controller:
            controller._ensure_inactive()
        slots = chain(session['topology'])
        if slot not in slots:
            raise ValueError(f'当前拓扑未启用槽位：{slot}')
        snapshot = self.store.runtime_snapshot(session_id) or {}
        previous = next((item for item in snapshot.get('runtimes', []) if item['slot'] == slot), None)
        if previous is None:
            raise ValueError('此会话没有槽位运行时快照，请新建会话。')
        options = self._normalize_turn_options(turn_options) if turn_options is not None else {}
        runtime = self.account_runtime(account_id, {'slot': slot, 'persona': previous.get('persona', ''), 'account_id': account_id,
            'model_config': {key: options[key] for key in ('model', 'reasoning_effort') if key in options},
            'permission_preset': options.get('permission_preset', '')})
        if previous.get('bound_account_id', (previous.get('route') or {}).get('route_id')) == account_id:
            return
        if snapshot.get('mcp_delegation') and slot != slots[-1] and runtime.harness_id != 'codex_cli':
            raise ValueError('启用 MCP 分派的上级槽位仅支持 Codex CLI。')
        if (snapshot.get('browser_site') and not snapshot.get('shared_panel') and
                snapshot.get('browser_slot') == slot and runtime.harness_id != 'codex_cli'):
            raise ValueError('使用隔离浏览器的槽位仅支持 Codex CLI。')
        self._check_enabled_model(runtime)
        resolved = self.runtime_manager.compose(runtime)
        effective = replace(runtime, permission_preset=resolved.binding.permission_preset,
                            model_config=resolved.binding.model_config)
        self.store.replace_slot_runtime(session_id, snapshot, slot,
                                        {**session_runtime_data(effective), 'bound_account_id': account_id})
        if controller:
            dispatcher = controller.dispatcher
            dispatcher.adapters[slot] = resolved.adapter
            dispatcher.bindings[slot] = resolved.binding
            dispatcher.profiles[slot] = resolved.profiles
            dispatcher.worker_factories[slot] = lambda: self.runtime_manager.compose(runtime)
            dispatcher.native_sessions.pop(slot, None)

    def _ensure_not_deleting(self, session_id):
        if session_id in self.deleting_sessions:
            raise SessionConflict('正在同步删除此会话。')

    def _manage_idle_session(self, session_id):
        self._ensure_not_deleting(session_id)
        if not self.store.get_session(session_id):
            raise SessionNotFound('会话不存在。')
        controller = self.controllers.get(session_id)
        if controller:
            controller._ensure_inactive()

    def set_archived(self, session_id, archived):
        self._manage_idle_session(session_id)
        self.store.set_session_archived(session_id, archived)
        if archived:
            self.close_browser(session_id)

    def close_browser(self, session_id, *, close_panel=True):
        controller = self.controllers.get(session_id)
        owned = getattr(getattr(controller.dispatcher,'panel',None),'preview_service',None) if controller else None
        if owned: owned.close()
        if close_panel and self.panel and self.panel.ready:
            self.panel.request('drop', session_id)
        if controller and controller.dispatcher.browser:
            controller.dispatcher.browser.close()

    def delete(self, session_id):
        self._manage_idle_session(session_id)
        self._delete_local(session_id)

    def _delete_local(self, session_id):
        self.store.delete_session(session_id)
        self.close_browser(session_id)
        self.controllers.pop(session_id, None)
        self.detached_subscribers.pop(session_id, None)

    async def delete_with_native(self, session_id):
        self._manage_idle_session(session_id)
        snapshot = self.store.runtime_snapshot(session_id) or {}
        current = {item['slot']: item for item in snapshot.get('runtimes', ())}
        previous = snapshot.get('previous_slots', {})
        batches = {}
        for event in self.store.events(session_id):
            if event['kind'] != 'native_session_id':
                continue
            native = event['payload'].get('session_id')
            if not native:
                continue
            slot = event['slot']
            runtime = next((item['runtime'] for item in previous.get(slot, ())
                            if event['seq'] <= item['through_seq']), current.get(slot))
            if not runtime or runtime.get('harness_id') != 'codex_cli':
                raise ValueError('存在无法按 ID 安全删除的 Harness 会话（如 Qoder 或 DeepSeek）；请在原生界面删除，或取消勾选后仅删除工作台记录。')
            if not isinstance(native, str) or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', native):
                raise ValueError('关联的原生会话 ID 无效，未执行删除。')
            options = runtime.get('options', {})
            key = (runtime.get('auth_scope'), options.get('codex_home'), options.get('home_name') or slot
                   if runtime.get('auth_scope') == AuthScope.ISOLATED else None)
            batches.setdefault(key, (runtime, {}))[1][native.lower()] = None
        targets = []
        for runtime, ids in batches.values():
            resolved = self.runtime_manager.compose(parse_runtime(runtime))
            delete = getattr(resolved.adapter, 'delete_native_sessions', None)
            if not callable(delete):
                raise ValueError('当前 Codex 运行时不支持原生会话删除。')
            targets.append((delete, tuple(ids), resolved.profiles.resolve()))
        self.deleting_sessions.add(session_id)
        try:
            for delete, ids, profile in targets:
                try:
                    await delete(ids, profile)
                except (OSError, ValueError, TimeoutError) as error:
                    raise ValueError('Harness 未确认全部原生会话已删除。工作台记录已保留；此前成功删除的原生会话无法撤回。') from error
            self._delete_local(session_id)
        finally:
            self.deleting_sessions.discard(session_id)

    def snapshot(self, session_id):
        controller = self.controllers.get(session_id)
        if controller:
            return controller.snapshot()
        session = self.store.get_session(session_id)
        if not session:
            return None
        return {**session, 'active': False, 'pending': [],
                'attachments': self.store.attachments(session_id),
                'usage': self.store.usage(session_id)}

    async def mcp_delegate(self, body):
        """Loopback MCP delegate_task entry (README §2.10)."""
        session_id = str(body.get('session_id') or '')
        task_id = str(body.get('task_id') or '').strip()
        controller = self.controllers.get(session_id)
        if not controller or not controller.task or controller.task.done():
            return {'id': task_id, 'status': 'error', 'error': '会话未在运行。'}
        scope = str(body.get('review_scope') or '')
        if not scope:
            return {'status': 'error', 'error': '缺少当前分派上下文。'}
        if body.get('operation') == 'review':
            return await controller.dispatcher.mcp_review(str(body.get('caller') or ''), body.get('review_id'),
                                                          body.get('verdict'), body.get('evaluation'), scope=scope)
        return await controller.dispatcher.mcp_delegate(
            str(body.get('caller') or ''), task_id, str(body.get('prompt') or ''), target_slot=body.get('target_slot'), scope=scope)

    def events(self, session_id):
        return self.store.events(session_id)

    def subscribe(self, session_id):
        queue = asyncio.Queue(maxsize=100)
        controller = self.controllers.get(session_id)
        if controller:
            controller.subscribers.add(queue)
        else:
            self.detached_subscribers.setdefault(session_id, set()).add(queue)
        return queue

    def unsubscribe(self, session_id, queue):
        controller = self.controllers.get(session_id)
        if controller:
            controller.subscribers.discard(queue)
        detached = self.detached_subscribers.get(session_id)
        if detached:
            detached.discard(queue)
            if not detached:
                self.detached_subscribers.pop(session_id, None)
