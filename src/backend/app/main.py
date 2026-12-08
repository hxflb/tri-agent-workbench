"""Loopback-only FastAPI host for the workbench and its WebSocket event stream."""
from __future__ import annotations

import argparse
import asyncio
import ctypes
from contextlib import nullcontext
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from ctypes import wintypes

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
import uvicorn

from .attachments import (AttachmentError, IMAGE_PREVIEW_TYPES, MAX_IMAGE_PREVIEW_SIZE, MAX_REQUEST_SIZE, clipboard_attachment_paths,
                          pick_attachment_paths, resolve_attachments)
from .local_accounts import LocalAccountService, NATIVE
from .sessions import SessionConflict, SessionNotFound
from .orchestrator.handoff_prompts import (
    HANDOFF_PROMPTS, OUTPUT_CONTRACTS, PROMPT_PATHS, SYSTEM_TEMPLATE_STAGES, effective_handoff_prompts,
    template_variable_descriptions, template_variables,
)
from .orchestrator.topology import Topology
from .store import WorkbenchStore
from .native_handoff import register_handoffs
from .panel import PanelBridge, preview, preview_local, resolve_local_file
from .native_tasks import register_native_tasks
from .maintenance import register_maintenance
from .single_instance import DESKTOP_ACTIVATION_EVENT, desktop_instance


def _authorized(request, token):
    header = request.headers.get('authorization', '')
    supplied = request.headers.get('x-workbench-token', '')
    if header.lower().startswith('bearer '):
        supplied = header[7:]
    return bool(supplied) and secrets.compare_digest(supplied, token)


def _same_origin(origin, host):
    if not origin:
        return True
    return origin in (f'http://{host}', f'https://{host}')


async def _bounded_json(request):
    length = request.headers.get('content-length')
    if length and int(length) > MAX_REQUEST_SIZE:
        raise AttachmentError('请求体不能超过 1 MB。', 413)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_REQUEST_SIZE:
            raise AttachmentError('请求体不能超过 1 MB。', 413)
    return json.loads(body)


def _model_choices(found):
    choices = dict.fromkeys(str(item).strip() for item in found if str(item).strip())
    selectable = [model for model in choices
                  if model.casefold() not in ('auto', 'fast')
                  and not re.search(r'(?<![a-z])review(?![a-z])', model, re.IGNORECASE)]
    versioned = [(model, tuple(int(part) for part in re.findall(r'\d+', model)))
                 for model in selectable]
    width = max((len(version) for _, version in versioned), default=0)
    versioned.sort(key=lambda item: (
        not item[1],
        tuple(-part for part in item[1]) + (0,) * (width - len(item[1])),
        item[0].casefold(),
    ))
    return [model for model, _ in versioned]


def create_app(*, store=None, runtime_manager=None, token=None, static_dir=None,
               mcp_base_url=None):
    token = token or os.environ.get('WORKBENCH_TOKEN') or secrets.token_urlsafe(32)
    root = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'TriAgentWorkbench'
    store = store or WorkbenchStore(root / 'workbench.db')
    service = LocalAccountService(store, runtime_manager)
    if mcp_base_url:
        service.mcp_server = {'url': f'{mcp_base_url}/internal/delegate', 'token': token}
    app = FastAPI(title='Tri-Agent Workbench', docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token
    app.state.service = service
    if os.environ.get('WORKBENCH_A2A_LOW') == '1' and mcp_base_url:
        from .a2a_low import LocalLowAgent
        service.a2a_low = LocalLowAgent(mcp_base_url, token)
        service.a2a_low.register(app, _bounded_json)
    register_handoffs(app, service, _bounded_json)
    register_native_tasks(app, service, _bounded_json)
    register_maintenance(app, service, _bounded_json)

    @app.middleware('http')
    async def protect(request, call_next):
        if request.url.path.startswith(('/api/', '/internal/')):
            origin = request.headers.get('origin')
            if not _same_origin(origin, request.headers.get('host', '')):
                return JSONResponse({'detail': 'Origin 不被允许'}, status_code=403)
            if not _authorized(request, token):
                return JSONResponse({'detail': '需要访问令牌'}, status_code=401)
        return await call_next(request)

    @app.get('/api/health')
    def health():
        return {'ok': True, 'harnesses': list(NATIVE),
                'topologies': ['1-agent', '2-agent', '3-agent']}

    @app.get('/api/usage')
    def provider_usage(since: str | None = None, group_by: Literal['provider', 'model', 'record'] = 'provider',
                       session_id: str | None = None, provider_id: str | None = None, model_id: str | None = None,
                       before: Annotated[int | None, Query(ge=1, le=9223372036854775807)] = None,
                       limit: Annotated[int, Query(ge=1, le=100)] = 25):
        if since is not None:
            try:
                start = datetime.fromisoformat(since)
                if start.utcoffset() is None:
                    raise ValueError('missing timezone')
                since = start.astimezone(timezone.utc)
            except (ValueError, OverflowError):
                return JSONResponse({'detail': '统计起始时间必须是带时区的日期和时间。'}, status_code=400)
        if group_by == 'model':
            return {'models': store.model_usage_since(since, session_id=session_id, provider_id=provider_id)}
        if group_by == 'record':
            if provider_id is None or model_id is None:
                return JSONResponse({'detail': '查询逐条用量需要指定服务商和模型。'}, status_code=400)
            return store.usage_records(since, provider_id=provider_id, model_id=model_id, session_id=session_id,
                                       before=before, limit=limit)
        return {'providers': store.provider_usage_since(since, session_id=session_id)}

    @app.post('/api/sessions/{session_id}/panel/file')
    async def preview_file(session_id: str, request: Request):
        try:
            session = service.store.get_session(session_id)
            if not session or session['archived_at'] or not service.panel or not service.panel.ready:
                raise ValueError('需要已启动的桌面窗口和未归档会话。')
            body = await _bounded_json(request)
            file = await asyncio.to_thread(preview, session['workspace'], body['path'])
            return await asyncio.to_thread(service.panel.request, 'file', session_id, file=file, reveal=True)
        except (KeyError, TypeError, ValueError, OSError) as error:
            return JSONResponse({'detail':str(error)}, status_code=400)

    @app.post('/api/panel/conversation-file/check')
    async def check_conversation_files(request: Request):
        try:
            body = await _bounded_json(request)
            if not isinstance(body, dict) or set(body) - {'session_id', 'workspace', 'paths'}:
                raise ValueError('无效的文件检查请求。')
            session_id, draft_workspace, paths = body.get('session_id', ''), body.get('workspace', ''), body.get('paths')
            if (not isinstance(session_id, str) or not isinstance(draft_workspace, str) or
                    not isinstance(paths, list) or len(paths) > 64 or not all(isinstance(path, str) for path in paths)):
                raise ValueError('无效的文件检查请求。')
            session = store.get_session(session_id) if session_id else None
            if session_id and not session:
                raise ValueError('会话已不存在。')

            def workspace():
                root = Path(session['workspace'] if session else draft_workspace).expanduser()
                if not root.is_absolute():
                    raise ValueError('需要绝对工作区路径。')
                return root

            def check():
                available = []
                for name in dict.fromkeys(paths):
                    try:
                        path = resolve_local_file(name, workspace, local_only=True)
                        if os.access(path, os.R_OK):
                            available.append(name)
                    except (OSError, ValueError, RuntimeError):
                        continue
                return {'available': available}

            return await asyncio.to_thread(check)
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)
        except (ValueError, OSError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)

    @app.post('/api/panel/conversation-file')
    async def conversation_file(request: Request):
        try:
            if not service.panel or not service.panel.ready:
                raise ValueError('请在桌面工作台中打开文件。')
            body = await _bounded_json(request)
            if not isinstance(body, dict) or set(body) - {'session_id', 'workspace', 'path', 'attachment_id', 'action', 'line', 'column'}:
                raise ValueError('无效的文件请求。')
            session_id = body.get('session_id', '')
            action = body.get('action')
            if not isinstance(session_id, str) or action not in ('open', 'reveal') or ('path' in body) == ('attachment_id' in body):
                raise ValueError('无效的文件操作。')
            location = {key: body[key] for key in ('line', 'column') if key in body}
            if ('column' in location and 'line' not in location or any(
                    type(value) is not int or not 1 <= value <= 2147483647 for value in location.values())):
                raise ValueError('行号和列号必须为有效的正整数。')
            session = store.get_session(session_id) if session_id else None
            if session_id and not session:
                raise ValueError('会话已不存在。')
            name = body.get('path')
            if 'attachment_id' in body:
                attachment_id = body['attachment_id']
                if not session or not isinstance(attachment_id, str):
                    raise ValueError('无效的会话附件。')
                name = store.attachment_path(session_id, attachment_id)
                if not name:
                    raise ValueError('附件不属于当前会话或已不存在。')

            def workspace():
                return Path(session['workspace']) if session else service.resolve_workspace(body.get('workspace'))

            if action == 'reveal':
                path = await asyncio.to_thread(resolve_local_file, name, workspace)
                return await asyncio.to_thread(service.panel.request, 'conversation-reveal', session_id, path=str(path))
            file = await asyncio.to_thread(preview_local, name, workspace, allow_reference=True)
            if file['kind'] == 'editor':
                file.update(location)
            return await asyncio.to_thread(service.panel.request, 'conversation-file', session_id, file=file)
        except (TypeError, ValueError, OSError, RuntimeError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)

    @app.get('/api/settings')
    def settings():
        try:
            return service.settings()
        except (OSError, ValueError, TypeError, AttributeError) as error:
            return JSONResponse({'detail': f'无法读取设置：{error}'}, status_code=400)

    @app.get('/api/local-logins/{harness}')
    def local_login(harness: str):
        if harness not in NATIVE:
            return JSONResponse({'detail': '未知原生 Harness'}, status_code=404)
        return service.login_status(harness)

    @app.get('/api/settings/handoff-prompts')
    def get_handoff_prompts():
        prompts = effective_handoff_prompts(service.store.handoff_prompts())
        return {'roles': {slot: [{'id': stage, 'label': label, 'default': default, 'text': prompts[slot][stage],
                                  'path': PROMPT_PATHS[stage], 'variables': template_variables(default),
                                  'variable_descriptions': template_variable_descriptions(default),
                                  'category': 'system' if stage in SYSTEM_TEMPLATE_STAGES else 'user', 'read_only': False}
                                  for stage, (label, default) in stages.items() if stage != 'roundtable_feedback' or slot == 'Low'] +
                                 [{'id': f'output:{stage}', 'label': label, 'default': text, 'text': text,
                                   'path': PROMPT_PATHS[stage], 'variables': [], 'variable_descriptions': {}, 'category': 'system', 'read_only': True}
                                  for stage, (label, text) in OUTPUT_CONTRACTS.items() if stage in stages]
                          for slot, stages in HANDOFF_PROMPTS.items()}}

    @app.put('/api/settings/handoff-prompts/{slot}/{stage}')
    async def save_handoff_prompt(slot: str, stage: str, request: Request):
        if stage.startswith('output:') and stage.removeprefix('output:') in OUTPUT_CONTRACTS:
            return JSONResponse({'detail': '系统输出契约由解析器决定，不能编辑。'}, status_code=403)
        if stage not in HANDOFF_PROMPTS.get(slot, {}):
            return JSONResponse({'detail': '该角色没有此交接提示词。'}, status_code=404)
        body = await _bounded_json(request)
        if not isinstance(body, dict) or set(body) != {'text', 'confirmed'} or body['confirmed'] is not True:
            return JSONResponse({'detail': '请先确认修改交接提示词。'}, status_code=400)
        prompt = body['text']
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8000:
            return JSONResponse({'detail': '交接提示词须为 1–8000 个字符。'}, status_code=400)
        prompt = prompt.strip()
        default = HANDOFF_PROMPTS[slot][stage][1]
        required = set(template_variables(default))
        supplied = set(template_variables(prompt))
        if required != supplied:
            details = []
            for label, names in (('缺少占位符', required - supplied), ('未知占位符', supplied - required)):
                if names:
                    details.append(label + '：' + '、'.join('{' + name + '}' for name in sorted(names)))
            return JSONResponse({'detail': '；'.join(details)}, status_code=400)
        service.store.save_handoff_prompt(slot, stage, prompt)
        return {'text': prompt}

    @app.put('/api/settings')
    async def save_settings(request: Request):
        try:
            return await asyncio.to_thread(service.save_settings, await _bounded_json(request))
        except (OSError, ValueError, TypeError, AttributeError) as error:
            return JSONResponse({'detail': f'无法保存设置：{error}'}, status_code=400)

    @app.post('/api/models')
    async def models(request: Request):
        secret = ''
        try:
            body = await _bounded_json(request)
            if set(body) != {'account_id'}:
                raise ValueError('请选择固定的本机账户。')
            parsed = service.account_runtime(body['account_id'])
            secret = parsed.route.secret
            resolved = service.runtime_manager.compose(parsed)
            profile = resolved.profiles.resolve()
            secret = profile.secret or secret
            found = await asyncio.to_thread(resolved.adapter.list_models, profile)
            choices = _model_choices(found)
            return {'models': choices,
                    **({'catalog_source': resolved.adapter.catalog_source, 'model_details': resolved.adapter.model_details}
                       if getattr(resolved.adapter, 'catalog_source', '') else {}),
                    'reasoning_efforts': list(resolved.adapter.metadata.reasoning_efforts),
                    'default_reasoning_effort': resolved.adapter.metadata.default_reasoning_effort,
                    'permission_modes': [{'value': value, 'label': label} for value, label in
                                         getattr(resolved.adapter.metadata, 'permission_modes', ())]}
        except Exception as error:
            detail = str(error)
            if isinstance(secret, str) and secret:
                detail = detail.replace(secret, '[已隐藏]')
            return JSONResponse({'detail': f'无法获取模型清单：{detail}'}, status_code=400)

    @app.get('/api/sessions')
    def sessions():
        return service.store.list_sessions()

    @app.get('/api/sessions/archived')
    def archived_sessions():
        return service.store.archived_sessions()

    @app.put('/api/sessions/{session_id}/archive')
    async def archive_session(session_id: str, request: Request):
        try:
            body = await _bounded_json(request)
            if not isinstance(body, dict) or type(body.get('archived')) is not bool:
                raise ValueError('请明确选择归档或恢复。')
            service.set_archived(session_id, body['archived'])
        except SessionNotFound as error:
            return JSONResponse({'detail': str(error)}, status_code=404)
        except SessionConflict as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)
        except ValueError as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'ok': True}

    @app.delete('/api/sessions/{session_id}')
    async def delete_session(session_id: str, delete_native: bool = False):
        try:
            if delete_native:
                await service.delete_with_native(session_id)
            else:
                service.delete(session_id)
        except SessionNotFound as error:
            return JSONResponse({'detail': str(error)}, status_code=404)
        except SessionConflict as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        except ValueError as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'ok': True}

    @app.post('/api/workspace/pick')
    async def pick_workspace():
        try:
            paths = await asyncio.to_thread(pick_attachment_paths, directory=True)
            return {'path': paths[0] if paths else None}
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)

    @app.get('/api/sessions/{session_id}/changes')
    def changes(session_id: str, number: int = 0):
        if not service.store.get_session(session_id):
            return JSONResponse({'detail': '会话不存在'}, status_code=404)
        result = service.store.changes(session_id, number)
        if number and not result['report']:
            return JSONResponse({'detail': '未找到该轮记录'}, status_code=404)
        return result

    @app.post('/api/attachments/pick')
    async def pick_attachments():
        try:
            paths = await asyncio.to_thread(pick_attachment_paths)
            refs = resolve_attachments(paths)
            return {'attachments': [item.public_metadata(include_path=True) for item in refs]}
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)

    @app.post('/api/attachments/clipboard')
    async def clipboard_attachments():
        try:
            paths = await asyncio.to_thread(clipboard_attachment_paths)
            refs = resolve_attachments(paths)
            return {'attachments': [item.public_metadata(include_path=True) for item in refs]}
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)

    @app.post('/api/attachments/resolve')
    async def resolve_attachment_paths(request: Request):
        try:
            body = await _bounded_json(request)
            paths = body.get('paths') if isinstance(body, dict) else body
            refs = resolve_attachments(paths)
            return {'attachments': [item.public_metadata(include_path=True) for item in refs]}
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)
        except (ValueError, TypeError, AttributeError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)

    @app.get('/api/sessions/{session_id}/attachments/{attachment_id}/image')
    def attachment_image(session_id, attachment_id):
        stored_path = store.attachment_path(session_id, attachment_id)
        if not stored_path:
            return Response(status_code=404)
        path = Path(stored_path)
        media_type = IMAGE_PREVIEW_TYPES.get(path.suffix.lower())
        if not media_type:
            return Response(status_code=415)
        try:
            if not path.is_file():
                return Response(status_code=404)
            with path.open('rb') as image:
                content = image.read(MAX_IMAGE_PREVIEW_SIZE + 1)
        except OSError:
            return Response(status_code=404)
        if len(content) > MAX_IMAGE_PREVIEW_SIZE:
            return Response(status_code=413)
        return Response(content, media_type=media_type, headers={
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        })

    @app.post('/api/sessions')
    async def create(request: Request):
        try:
            session_id = service.create(await _bounded_json(request))
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)
        except (ValueError, TypeError, AttributeError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'session_id': session_id}

    @app.post('/api/sessions/{session_id}/messages')
    async def append_message(session_id, request: Request):
        try:
            service.append(session_id, await _bounded_json(request))
        except SessionNotFound as error:
            return JSONResponse({'detail': str(error)}, status_code=404)
        except SessionConflict as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)
        except (ValueError, TypeError, AttributeError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'session_id': session_id}

    @app.patch('/api/sessions/{session_id}/run-settings')
    async def save_run_settings(session_id, request: Request):
        try:
            service.save_run_settings(session_id, await _bounded_json(request))
        except SessionNotFound as error:
            return JSONResponse({'detail': str(error)}, status_code=404)
        except SessionConflict as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        except (ValueError, TypeError, OSError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'ok': True}

    @app.put('/api/sessions/{session_id}/slots/{slot}')
    async def replace_slot(session_id, slot, request: Request):
        try:
            body = await _bounded_json(request)
            if not isinstance(body, dict) or 'account_id' not in body or set(body) - {'account_id', 'turn_options'}:
                raise ValueError('请选择要绑定的模型账户。')
            service.replace_slot(session_id, slot, body['account_id'], body.get('turn_options'))
        except SessionNotFound as error:
            return JSONResponse({'detail': str(error)}, status_code=404)
        except SessionConflict as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        except (ValueError, TypeError, OSError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'ok': True}

    def public_slot_model(item):
        route = item.get('route') or {}
        models = ((item.get('model_config') or {}).get('model'), route.get('model'))
        model = next((name.strip() for name in models if isinstance(name, str) and name.strip()
                      and name.strip().lower() != 'auto'), '')
        return {'model': model,
                'harness': item['harness_id'], 'provider': route.get('provider_id', ''), 'routeKind': route.get('kind', ''),
                'accountId': item.get('bound_account_id', route.get('route_id', '')), 'homeName': (item.get('options') or {}).get('home_name', ''),
                'effort': (item.get('model_config') or {}).get('reasoning_effort', ''),
                'permission': item.get('permission_preset', '')}

    @app.patch('/api/sessions/{session_id}/slots/{slot}')
    async def save_slot_turn_options(session_id, slot, request: Request):
        try:
            options = service.save_slot_turn_options(session_id, slot, await _bounded_json(request))
        except SessionNotFound as error:
            return JSONResponse({'detail': str(error)}, status_code=404)
        except SessionConflict as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        except (ValueError, TypeError, OSError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        return {'turn_options': options}

    @app.get('/api/sessions/{session_id}')
    def snapshot(session_id, recent: bool = False):
        result = service.snapshot(session_id)
        if not result:
            return JSONResponse({'detail': '会话不存在'}, status_code=404)
        if recent and not result['active']:
            result.update(service.store.history_page(session_id))
        else:
            result['events'] = service.events(session_id)
        config = service.store.runtime_snapshot(session_id) or {}
        result['plan_approval_mode'] = config.get('plan_approval_mode', 'manual')
        if 'initial_target_slot' in config:
            result['initial_target_slot'] = config['initial_target_slot']
        result['panel_site'] = config.get('browser_site') if config.get('shared_panel') else None
        runtimes = config.get('runtimes', [])
        result['slot_harnesses'] = {item['slot']: item['harness_id'] for item in runtimes}
        result['slot_models'] = {item['slot']: public_slot_model(item) for item in runtimes}
        result['slot_turn_options'] = config.get('slot_turn_options', {})
        result['previous_slot_models'] = {
            slot: [{'through_seq': item['through_seq'], 'model': public_slot_model(item['runtime'])} for item in history]
            for slot, history in config.get('previous_slots', {}).items()
        }
        return result

    @app.get('/api/sessions/{session_id}/history')
    def session_history(session_id: str, before: Annotated[int, Query(gt=0, le=2**63 - 1)]):
        if not service.store.get_session(session_id):
            return JSONResponse({'detail': '会话不存在'}, status_code=404)
        return service.store.history_page(session_id, before=before)

    @app.post('/api/sessions/{session_id}/decisions/{decision_id}')
    async def decide(session_id, decision_id, request: Request):
        controller = service.controllers.get(session_id)
        body = await _bounded_json(request)
        if not isinstance(body, dict) or type(body.get('approved')) is not bool or not isinstance(body.get('feedback', ''), str) or len(body.get('feedback', '')) > 2000:
            return JSONResponse({'detail': '审批必须明确允许或拒绝，意见限 2000 字。'}, status_code=400)
        try:
            decided = controller and controller.decide(decision_id, body['approved'], body.get('feedback', ''))
        except ValueError as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        if not decided:
            return JSONResponse({'detail': '审批不存在或已处理'}, status_code=409)
        return {'ok': True}

    @app.post('/api/sessions/{session_id}/abort')
    async def abort(session_id):
        controller = service.controllers.get(session_id)
        if not controller or not controller.abort():
            return JSONResponse({'detail': '会话未在运行'}, status_code=409)
        await asyncio.to_thread(service.close_browser, session_id)
        return {'ok': True}

    @app.post('/api/sessions/{session_id}/current-call/stop')
    async def stop_current_call(session_id):
        controller = service.controllers.get(session_id)
        if controller and controller.dispatcher.machine.topology == Topology.ONE:
            return await abort(session_id)
        if not controller or not controller.task or controller.task.done() or controller.pending:
            return JSONResponse({'detail': '当前没有可停止的调用，或会话正在等待审批。'}, status_code=409)
        try:
            controller.dispatcher.stop_current_call()
        except (ValueError, OSError) as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        return {'ok': True}

    @app.post('/api/sessions/{session_id}/current-call/{call_id}/retry')
    async def retry_current_call(session_id, call_id):
        controller = service.controllers.get(session_id)
        if not controller or not controller.task or controller.task.done():
            return JSONResponse({'detail': '暂停现场已不存在。'}, status_code=409)
        try:
            controller.dispatcher.retry_current_call(call_id)
        except ValueError as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        return {'ok': True}

    @app.patch('/api/sessions/{session_id}/handoff-prompts/{prompt_id}')
    async def edit_handoff_prompt(session_id, prompt_id, request: Request):
        session = store.get_session(session_id)
        controller = service.controllers.get(session_id)
        if not session:
            return JSONResponse({'detail': '会话不存在。'}, status_code=404)
        body = await _bounded_json(request)
        prompt = body.get('prompt') if isinstance(body, dict) else None
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100000:
            return JSONResponse({'detail': '请输入 1 至 100000 字的提示词。'}, status_code=400)
        if session['archived_at'] or not controller or not controller.task or controller.task.done() or controller.pending:
            return JSONResponse({'detail': '仅可修改正在运行且未等待审批的调用。'}, status_code=409)
        try:
            controller.dispatcher.replace_handoff_prompt(prompt_id, prompt)
        except (ValueError, OSError, RuntimeError) as error:
            return JSONResponse({'detail': str(error)}, status_code=409)
        return {'ok': True}

    @app.post('/internal/delegate')
    async def internal_delegate(request: Request):
        try:
            return await service.mcp_delegate(await _bounded_json(request))
        except (ValueError, TypeError, AttributeError) as error:
            return JSONResponse({'detail': str(error)}, status_code=400)

    @app.websocket('/ws/{session_id}')
    async def events(websocket: WebSocket, session_id):
        origin = websocket.headers.get('origin')
        host = websocket.headers.get('host', '')
        supplied = websocket.query_params.get('token', '')
        if not secrets.compare_digest(supplied, token) or not _same_origin(origin, host):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        queue = service.subscribe(session_id)
        try:
            await websocket.send_json({'type': 'ready', 'session_id': session_id})
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=30)
                except asyncio.TimeoutError:
                    message = {'type': 'ping'}
                await websocket.send_json(message)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            service.unsubscribe(session_id, queue)

    static_dir = Path(static_dir or Path(__file__).resolve().parents[2] / 'frontend' / 'dist')
    if static_dir.is_dir():
        app.mount('/', StaticFiles(directory=static_dir, html=True), name='ui')
    return app


def _edge_workbench_profile():
    profile = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'TriAgentWorkbench' / 'edge-profile'
    preferences = profile / 'Default' / 'Preferences'
    preferences.parent.mkdir(parents=True, exist_ok=True)
    try:
        original = json.loads(preferences.read_text(encoding='utf-8'))
    except FileNotFoundError:
        original = {}
    disabled = {
        'browser': {'enable_text_prediction_v2': False},
        'edge': {'compose_inline_enabled': False, 'compose_inline_show_writing_hints': False},
        'edge_mouse_gesture': {'enabled': False, 'circle_to_copilot_in_web_page_enabled': False},
        'edge_quick_search': {'show_mini_menu': False, 'show_smart_actions': False,
                              'show_smart_actions_in_full_menu': False, 'show_inlined_smart_card': False},
    }
    updated = {**original, **{key: {**original.get(key, {}), **values} for key, values in disabled.items()}}
    if updated != original:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=preferences.parent, delete=False) as stream:
            pending = Path(stream.name)
            try:
                json.dump(updated, stream, ensure_ascii=False)
                stream.close()
                pending.replace(preferences)
            finally:
                pending.unlink(missing_ok=True)
    return profile


def _windows_work_area():
    if os.name != 'nt':
        return None
    area = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):
        return area.left, area.top, area.right, area.bottom
    return None


def _window_arguments():
    width, height = 1440, 900
    area = _windows_work_area()
    if area is None:
        return [f'--window-size={width},{height}']
    left, top, right, bottom = area
    available_width, available_height = right - left, bottom - top
    if available_width <= 0 or available_height <= 0:
        return [f'--window-size={width},{height}']
    scale = min(1, available_width * 0.92 / width, available_height * 0.92 / height)
    width, height = max(1, round(width * scale)), max(1, round(height * scale))
    left += (available_width - width) // 2
    top += (available_height - height) // 2
    return [f'--window-size={width},{height}', f'--window-position={left},{top}']


def _open_app(url):
    candidates = []
    for name in ('msedge.exe', 'chrome.exe'):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for root in (os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles')):
        if root:
            candidates += [str(Path(root) / 'Microsoft/Edge/Application/msedge.exe'),
                           str(Path(root) / 'Google/Chrome/Application/chrome.exe')]
    for browser in candidates:
        if Path(browser).is_file():
            try:
                if Path(browser).name.lower() == 'msedge.exe':
                    profile = _edge_workbench_profile()
                else:
                    profile = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'TriAgentWorkbench' / 'chrome-profile'
                arguments = [browser, f'--app={url}', f'--user-data-dir={profile}',
                             '--disable-extensions', '--disable-component-extensions-with-background-pages',
                             '--no-first-run', '--no-default-browser-check', '--disable-background-mode',
                             *_window_arguments()]
                return subprocess.Popen(arguments)
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return None


def _app_windows(pid):
    user32 = ctypes.windll.user32
    style_index, caption_style = -16, 0x00C00000
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    windows = set()

    @callback
    def collect(hwnd, unused):
        owner_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if owner_pid.value == pid and user32.IsWindowVisible(hwnd):
            class_name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, class_name, len(class_name))
            style = user32.GetWindowLongW(hwnd, style_index)
            if class_name.value == 'Chrome_WidgetWin_1' and (style & caption_style) == caption_style:
                windows.add(hwnd)
        return True

    user32.EnumWindows(collect, 0)
    return windows


async def _wait_for_window_close(browser, startup_timeout=20, interval=0.25):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + startup_timeout
    seen_window = False
    while browser.poll() is None:
        if _app_windows(browser.pid):
            seen_window = True
        elif seen_window or loop.time() >= deadline:
            break
        await asyncio.sleep(interval)
    return seen_window


class WorkbenchServer(uvicorn.Server):
    def __init__(self, config, url, open_window):
        super().__init__(config)
        self.url = url
        self.open_window = open_window
        self.browser = None
        self.window_monitor = None
        self.window_launch_failed = False

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            print(f'Tri-Agent Workbench: {self.url}', flush=True)
            if self.open_window:
                if os.name == 'nt':
                    service = self.config.app.state.service

                    def workspace_for_file(session_id, draft):
                        if not session_id:
                            return service.resolve_workspace(draft)
                        session = service.store.get_session(session_id)
                        if session is None:
                            raise ValueError('会话已不存在。')
                        return Path(session['workspace'])

                    service.panel = PanelBridge(self.url, workspace_for_file, activation_event=DESKTOP_ACTIVATION_EVENT)
                self.window_monitor = asyncio.create_task(self._monitor_window())

    async def _monitor_window(self):
        panel = self.config.app.state.service.panel
        if panel:
            while not panel.exit_requested.is_set() and panel.proc.poll() is None:
                await asyncio.sleep(0.05)
            self.window_launch_failed = not panel.exit_requested.is_set() and panel.proc.returncode != 0
            self.should_exit = True
            return
        if self.browser is None or not await _wait_for_window_close(self.browser):
            self.window_launch_failed = True
            print('Could not start a dedicated Edge/Chrome window. Close other Workbench windows, '
                  'or run start-web.ps1 -NoOpen to start only the service.', flush=True)
        self.should_exit = True

    async def shutdown(self, sockets=None):
        if self.window_monitor is not None:
            self.window_monitor.cancel()
            await asyncio.gather(self.window_monitor, return_exceptions=True)
        if self.browser is not None and self.browser.poll() is None:
            user32 = ctypes.windll.user32
            user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            for hwnd in _app_windows(self.browser.pid):
                user32.PostMessageW(hwnd, 0x0010, 0, 0)
        service = self.config.app.state.service
        panel = service.panel
        if panel and panel.exit_requested.is_set():
            self.config.timeout_graceful_shutdown = 0.35
            await asyncio.gather(
                super().shutdown(sockets=sockets),
                asyncio.to_thread(panel.proc.wait),
                *(asyncio.to_thread(service.close_browser, session_id, close_panel=False)
                  for session_id in list(service.controllers)),
                self._abort_tasks(timeout=1),
                return_exceptions=True,
            )
            return
        await super().shutdown(sockets=sockets)
        if panel and panel.proc.poll() is None:
            await asyncio.to_thread(panel.stop)
        for session_id in list(service.controllers):
            await asyncio.to_thread(service.close_browser, session_id)
        await self._abort_tasks(timeout=5)

    async def _abort_tasks(self, timeout):
        if self.started:
            controllers = list(self.config.app.state.service.controllers.values())
            active = [controller for controller in controllers if controller.task and not controller.task.done()]
            for controller in active:
                controller.abort()
            if active:
                await asyncio.wait([controller.task for controller in active], timeout=timeout)


def _bind_workbench_socket(port=None):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == 'nt':
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(('127.0.0.1', 8765 if port is None else port))
        except OSError:
            if port is not None:
                raise
            listener.bind(('127.0.0.1', 0))
            print(f'Default port 8765 is unavailable; using port {listener.getsockname()[1]} instead.', flush=True)
        return listener
    except BaseException:
        listener.close()
        raise


def main(argv=None, *, desktop=False):
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, help='fixed port; otherwise try 8765 and fall back automatically')
    parser.add_argument('--open', action='store_true', default=desktop, help='run only while the dedicated app window is open')
    args = parser.parse_args(argv)
    instance = desktop_instance() if args.open and os.name == 'nt' else nullcontext(True)
    with instance as primary:
        if primary:
            _serve(args, parser)


def _serve(args, parser):
    try:
        listener = _bind_workbench_socket(args.port)
    except OSError as error:
        parser.exit(1, f'Could not bind port {args.port if args.port is not None else 8765}: {error}\n')
    with listener:
        port = listener.getsockname()[1]
        app = create_app(mcp_base_url=f'http://127.0.0.1:{port}')
        url = f'http://127.0.0.1:{port}/?token={app.state.token}'
        config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='info')
        server = WorkbenchServer(config, url, args.open)
        server.run(sockets=[listener])
    if not server.started or server.window_launch_failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
