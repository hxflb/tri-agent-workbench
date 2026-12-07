"""OpenAI-compatible HTTP adapter (README §3.6): Chat Completions + Responses.

Uses only the standard library so the backend has no hard dependency on the
OpenAI SDK. A Route/profile supplies base_url, wire protocol, model and key; the
same code path serves direct API-Key logins and CC Switch relays. Streaming is
SSE; token usage is normalized through orchestrator.usage.normalize_usage.
"""
from __future__ import annotations

import asyncio
import json
import ssl
import urllib.error
import urllib.request

from .base import (AgentAdapter, AuthMode, AuthProfile, EventKind, ModelConfig,
                   ProviderMetadata, Status, StreamEvent)

_TIMEOUT = 300


def _endpoint(base, path):
    return base.rstrip('/') + path


def _headers(key):
    return {'Content-Type': 'application/json', 'Authorization': f'Bearer {key}',
            'Accept': 'text/event-stream'}


class OpenAICompatAdapter(AgentAdapter):
    metadata = ProviderMetadata(
        provider_id='openai_compat', display_name='OpenAI 兼容 API',
        auth_modes=(AuthMode.API_KEY, AuthMode.CCSWITCH),
        models=(), reasoning_efforts=('low', 'medium', 'high'),
        supports_images=False, supports_files=False,
        supports_readonly_sandbox=False, supports_resume=False)

    def __init__(self):
        self._response = None
        self._aborted = False

    def _route(self, profile, model_config=None):
        if not profile or not profile.secret:
            raise ValueError('缺少 API Key。')
        base = profile.options.get('base_url')
        wire = profile.options.get('wire', 'chat')
        if not base or wire not in ('chat', 'responses'):
            raise ValueError('请提供 base_url，且 wire 必须为 chat 或 responses。')
        model = (model_config.model if model_config and model_config.model
                 else profile.options.get('model'))
        if not model:
            raise ValueError('请提供模型名。')
        return base, wire, model, profile.secret

    def _request(self, base, path, key, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(_endpoint(base, path), data=data, headers=_headers(key),
                                     method='POST' if data else 'GET')
        return urllib.request.urlopen(req, timeout=_TIMEOUT, context=ssl.create_default_context())

    def check_health(self, profile):
        try:
            base, _, _, key = self._route(profile)
        except ValueError as error:
            return Status(False, str(error))
        try:
            with self._request(base, '/models', key) as response:
                return Status(response.status == 200, f'HTTP {response.status}')
        except (urllib.error.URLError, OSError, ValueError) as error:
            return Status(False, f'端点不可达：{error}')

    def check_auth(self, profile):
        try:
            base, _, _, key = self._route(profile)
        except ValueError as error:
            return Status(False, str(error))
        try:
            with self._request(base, '/models', key):
                return Status(True, 'API Key 可用（/models 校验通过）')
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                return Status(False, f'API Key 被拒绝（HTTP {error.code}）')
            return Status(True, f'端点响应 HTTP {error.code}；未判定为鉴权失败')
        except (urllib.error.URLError, OSError, ValueError) as error:
            return Status(False, f'校验失败：{error}')

    def list_models(self, profile):
        base, _, _, key = self._route(profile)
        with self._request(base, '/models', key) as response:
            payload = json.loads(response.read().decode('utf-8', 'replace'))
        return tuple(item['id'] for item in payload.get('data', []) if isinstance(item, dict) and item.get('id'))

    def _payload(self, wire, model, prompt, model_config):
        effort = ((model_config.reasoning_effort if model_config else '') or
                  self.metadata.default_reasoning_effort)
        if wire == 'responses':
            body = {'model': model, 'stream': True,
                    'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': prompt}]}]}
            if effort:
                body['reasoning'] = {'effort': effort}
            return '/responses', body
        body = {'model': model, 'messages': [{'role': 'user', 'content': prompt}],
                'stream': True, 'stream_options': {'include_usage': True}}
        if effort:
            body['reasoning_effort'] = effort
        return '/chat/completions', body

    def _feed(self, obj, wire, state, request_model=None):
        events = []
        if wire == 'responses':
            kind = obj.get('type')
            if kind == 'response.output_text.delta':
                delta = obj.get('delta')
                if delta:
                    state.append(delta)
                    events.append(StreamEvent(EventKind.MESSAGE, {'text': delta, 'delta': True}))
            elif kind in ('response.reasoning_text.delta', 'response.reasoning_summary_text.delta'):
                delta = obj.get('delta')
                if delta:
                    events.append(StreamEvent(EventKind.THOUGHT, {'text': delta, 'delta': True}))
            elif kind == 'response.completed':
                response = obj.get('response') or {}
                usage = response.get('usage')
                if usage:
                    events.append(StreamEvent(EventKind.USAGE, {'usage': usage, 'model_id': response.get('model') or request_model}))
            elif kind == 'response.failed':
                events.append(StreamEvent.error(str((obj.get('response') or {}).get('error') or 'Responses 失败')))
            return events
        for choice in obj.get('choices') or []:
            delta = choice.get('delta') or {}
            content = delta.get('content')
            if content:
                state.append(content)
                events.append(StreamEvent(EventKind.MESSAGE, {'text': content, 'delta': True}))
            reasoning = delta.get('reasoning_content') or delta.get('reasoning') or delta.get('thinking')
            if isinstance(reasoning, str) and reasoning:
                events.append(StreamEvent(EventKind.THOUGHT, {'text': reasoning, 'delta': True}))
        if obj.get('usage'):
            events.append(StreamEvent(EventKind.USAGE, {'usage': obj['usage'], 'model_id': obj.get('model') or request_model}))
        return events

    async def stream_turn(self, prompt, *, context=None, attachments=(), model_config=None,
                          permission_mode='', session_ref=None, profile=None):
        self._aborted = False
        try:
            base, wire, model, key = self._route(profile, model_config)
            path, body = self._payload(wire, model, prompt, model_config)
            if (context or {}).get('browser'):
                from ..panel_tools import http_panel_stream
                from ..panel_mcp import PanelLease, StdioPanelClient
                lease = PanelLease(context['browser'])
                client = None
                try:
                    client = await asyncio.to_thread(StdioPanelClient,lease)
                    async for event in http_panel_stream(self,client,wire,base,key,path,body):
                        yield event
                except (IndexError, KeyError, TypeError) as exc:
                    yield StreamEvent.error(f'模型不支持所需的工具响应格式：{exc}')
                finally:
                    if client:await asyncio.to_thread(client.close)
                    await asyncio.to_thread(lease.close)
                    self._response = None
                return
            response = await asyncio.to_thread(self._request, base, path, key, body)
        except urllib.error.HTTPError as error:
            detail = error.read().decode('utf-8', 'replace')[:500]
            yield StreamEvent.error(f'HTTP {error.code}：{detail}')
            return
        except (urllib.error.URLError, OSError, ValueError) as error:
            yield StreamEvent.error(f'请求失败：{error}')
            return
        self._response = response
        text = []
        try:
            while not self._aborted:
                line = await asyncio.to_thread(response.readline)
                if not line:
                    break
                decoded = line.decode('utf-8', 'replace').strip()
                if not decoded.startswith('data:'):
                    continue
                data = decoded[5:].strip()
                if data == '[DONE]':
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                for event in self._feed(obj, wire, text, model):
                    yield event
            if text:
                yield StreamEvent.message(''.join(text))
        except (OSError, ValueError) as error:
            if not self._aborted:
                yield StreamEvent.error(f'流读取中断：{error}')
        finally:
            try:
                response.close()
            except OSError:
                pass
            self._response = None

    def abort(self):
        self._aborted = True
        response = self._response
        if response:
            try:
                response.close()
            except OSError:
                pass
