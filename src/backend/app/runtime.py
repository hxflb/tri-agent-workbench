"""Composable slot runtimes: role × harness × service route × auth (README §3.8).

Simple presets reuse the CLI's existing login. Advanced runtimes independently
select a harness and route. Unsupported combinations fail at configuration time;
CC Switch can be followed live or pinned to one route for the whole session.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from .adapters.base import AuthMode, AuthProfile, ModelConfig, SlotBinding
from .adapters.codex_cli import CodexAdapter
from .adapters.dsh_cli import DshAdapter
from .adapters.openai_compat import OpenAICompatAdapter
from .adapters.qoder import QoderAdapter
from .auth import AuthManager


class RouteKind:
    NATIVE = 'native'
    OPENAI = 'openai_compatible'
    CCSWITCH = 'ccswitch'


class RoutePolicy:
    FOLLOW_LIVE = 'follow_live'
    SESSION_PINNED = 'session_pinned'


class AuthScope:
    SHARED = 'shared'
    ISOLATED = 'isolated'


@dataclass(frozen=True)
class ServiceRoute:
    route_id: str
    kind: str = RouteKind.NATIVE
    provider_id: str = ''
    auth_mode: str = AuthMode.ACCOUNT
    credential_ref: str = 'openai'
    base_url: str = ''
    model: str = ''
    wire: str = 'responses'
    secret: str = field(default='', repr=False)


@dataclass(frozen=True)
class SlotRuntime:
    slot: str
    harness_id: str
    route: ServiceRoute
    model_config: ModelConfig = field(default_factory=ModelConfig)
    persona: str = ''
    permission_preset: str = ''
    auth_scope: str = AuthScope.SHARED
    route_policy: str = RoutePolicy.SESSION_PINNED
    options: Mapping[str, Any] = field(default_factory=dict)


class ProfileResolver:
    def __init__(self, resolve, pinned):
        self._resolve = resolve
        self._pinned = pinned
        self._cached = None

    def resolve(self):
        if self._pinned and self._cached is not None:
            return self._cached
        profile = self._resolve()
        if self._pinned:
            self._cached = profile
        return profile


@dataclass
class ResolvedSlot:
    binding: SlotBinding
    adapter: Any
    profiles: ProfileResolver


def _validate_base(base):
    url = urlsplit(base)
    if not base or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError('服务商 base_url 无效。')
    if not (url.scheme == 'https' or url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('服务商仅允许 HTTPS，或本机 HTTP 端点。')


class RuntimeManager:
    def __init__(self, auth=None, *, harness_factories=None, home_root=None):
        self.auth = auth or AuthManager()
        self.factories = harness_factories or {
            'codex_cli': CodexAdapter, 'qoder': QoderAdapter,
            'dsh': DshAdapter, 'openai_compat': OpenAICompatAdapter,
        }
        self.home_root = Path(home_root or (Path(os.environ.get('LOCALAPPDATA', Path.home())) /
                                            'TriAgentWorkbench' / 'homes'))

    def _validate(self, runtime, adapter):
        harness, route = runtime.harness_id, runtime.route
        if harness not in self.factories:
            raise ValueError(f'未知 Harness：{harness}')
        if runtime.auth_scope not in (AuthScope.SHARED, AuthScope.ISOLATED):
            raise ValueError('认证作用域必须为 shared 或 isolated。')
        modes = tuple(getattr(adapter.metadata, 'permission_modes', ()))
        allowed_modes = {item[0] for item in modes}
        if runtime.permission_preset not in allowed_modes:
            if allowed_modes:
                raise ValueError(f'{harness} 不支持权限模式：{runtime.permission_preset}')
            if runtime.permission_preset:
                raise ValueError(f'{harness} 没有可覆盖的原生权限模式。')
        efforts = tuple(getattr(adapter.metadata, 'reasoning_efforts', ()))
        effort = runtime.model_config.reasoning_effort
        native_codex = harness == 'codex_cli' and runtime.route.kind == RouteKind.NATIVE
        if native_codex and effort and (effort == 'auto' or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', effort)):
            raise ValueError(f'{harness} 不支持推理强度：{effort}')
        if not native_codex and effort not in efforts:
            if efforts:
                raise ValueError(f'{harness} 不支持推理强度：{effort}')
            if effort:
                raise ValueError(f'{harness} 没有可覆盖的推理强度。')
        if runtime.route_policy not in (RoutePolicy.FOLLOW_LIVE, RoutePolicy.SESSION_PINNED):
            raise ValueError('路由策略必须为 follow_live 或 session_pinned。')
        if harness == 'codex_cli':
            if route.kind == RouteKind.NATIVE and route.auth_mode != AuthMode.ACCOUNT:
                raise ValueError('Codex 原生登录请使用 account；API Key 请配置 openai_compatible 路由。')
        elif harness == 'openai_compat':
            if route.kind not in (RouteKind.OPENAI, RouteKind.CCSWITCH):
                raise ValueError('OpenAI HTTP Harness 需要 openai_compatible 或 ccswitch 路由。')
            if runtime.auth_scope != AuthScope.SHARED:
                raise ValueError('OpenAI HTTP 无本机 CLI 登录目录，请使用命名 API Key 实现隔离。')
        elif harness == 'qoder':
            if route.kind != RouteKind.NATIVE:
                raise ValueError('Qoder 目前仅开放原生服务商；自定义第三方路由需先实测。')
        elif harness == 'dsh':
            if route.kind != RouteKind.NATIVE or runtime.auth_scope != AuthScope.SHARED:
                raise ValueError('DSH 目前仅开放已验证的原生服务商 + 共享 CLI 配置；自定义路由/隔离目录需先实测。')
        else:
            raise ValueError(f'Harness {harness} 尚未声明组合能力。')
        if route.kind == RouteKind.OPENAI:
            _validate_base(route.base_url)
            if route.wire not in ('chat', 'responses') or route.auth_mode != AuthMode.API_KEY:
                raise ValueError('OpenAI 兼容路由需要 api_key，以及 chat 或 responses 协议。')
        elif route.kind == RouteKind.CCSWITCH:
            if route.auth_mode != AuthMode.CCSWITCH:
                raise ValueError('ccswitch 路由必须使用 ccswitch 认证。')
        elif route.kind != RouteKind.NATIVE:
            raise ValueError(f'未知服务商路由：{route.kind}')

    def validate_runtime(self, runtime, adapter):
        modes = tuple(getattr(adapter.metadata, 'permission_modes', ()))
        if not runtime.permission_preset and modes:
            runtime = replace(runtime, permission_preset=modes[0][0])
        efforts = tuple(getattr(adapter.metadata, 'reasoning_efforts', ()))
        default_effort = (getattr(adapter.metadata, 'default_reasoning_effort', '') or
                          (efforts[0] if efforts else ''))
        if not runtime.model_config.reasoning_effort and default_effort and not (runtime.harness_id == 'codex_cli' and runtime.route.kind == RouteKind.NATIVE):
            runtime = replace(runtime, model_config=replace(
                runtime.model_config, reasoning_effort=default_effort))
        self._validate(runtime, adapter)
        return runtime

    def compose(self, runtime):
        if runtime.harness_id not in self.factories:
            raise ValueError(f'未知 Harness：{runtime.harness_id}')
        adapter = self.factories[runtime.harness_id]()
        runtime = self.validate_runtime(runtime, adapter)
        route = runtime.route
        options = dict(runtime.options)
        options['credential_ref'] = route.credential_ref
        if route.kind == RouteKind.OPENAI:
            options.update({'base_url': route.base_url, 'wire': route.wire, 'model': route.model})
        elif route.kind == RouteKind.NATIVE:
            options['model'] = route.model
        if runtime.auth_scope == AuthScope.ISOLATED:
            name = runtime.options.get('home_name') or re.sub(r'[^A-Za-z0-9_.-]', '_', runtime.slot)
            home = Path(options.get('codex_home') or options.get('qoder_home') or self.home_root / name)
            home.mkdir(parents=True, exist_ok=True)
            options['codex_home' if runtime.harness_id == 'codex_cli' else 'qoder_home'] = str(home)

        def resolve():
            if route.kind == RouteKind.CCSWITCH:
                return self.auth.resolve(runtime.harness_id, AuthMode.CCSWITCH, options=options)
            if route.auth_mode == AuthMode.API_KEY:
                return self.auth.resolve(runtime.harness_id, AuthMode.API_KEY,
                                         secret=route.secret or None, options=options)
            return self.auth.resolve(runtime.harness_id, AuthMode.ACCOUNT, options=options)

        pinned = route.kind != RouteKind.CCSWITCH
        binding = SlotBinding(runtime.slot, runtime.harness_id, runtime.model_config,
                              runtime.persona, runtime.permission_preset,
                              harness_id=runtime.harness_id,
                              route_id=route.provider_id or route.route_id)
        return ResolvedSlot(binding, adapter, ProfileResolver(resolve, pinned))
