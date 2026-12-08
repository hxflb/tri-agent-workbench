"""Codex app-server adapter with native JSON-RPC streaming notifications."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from ..maintenance import managed_binary

from .base import (AgentAdapter, AuthMode, AuthProfile, EventKind, ModelConfig,
                   ProviderMetadata, Status, StreamEvent)
from .openai_compat import OpenAICompatAdapter
from ..browser_session import TOOLS as BROWSER_TOOLS, READ, NAVIGATE

_PRIVATE = ('cli-0.174.0', 'bin', 'codex.exe')
_RUNTIME_VARS = ('CODEX_WINDOWS_REGISTERED_CORE', 'CODEX_APP_RUNTIME_CLI_PATH',
                 'CODEX_APP_TOOLS_PIPE_PATH', 'CODEX_INTERNAL_ORIGINATOR_OVERRIDE',
                 'CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY')
_APPROVAL_METHODS = {
    'item/commandExecution/requestApproval',
    'item/fileChange/requestApproval',
    'item/permissions/requestApproval',
    'applyPatchApproval',
    'execCommandApproval',
}


def _discover():
    if managed := managed_binary('codex_cli'):return managed
    local = os.environ.get('LOCALAPPDATA')
    if local:
        path = Path(local) / 'TriAgentWorkbench' / Path(*_PRIVATE)
        if path.is_file():
            return str(path)
    return shutil.which('codex.exe') or shutil.which('codex')


def _private_install(binary):
    if binary == managed_binary('codex_cli'):return True
    local = os.environ.get('LOCALAPPDATA')
    return bool(local) and Path(binary) == Path(local) / 'TriAgentWorkbench' / Path(*_PRIVATE)


def _env(binary, profile=None, extra=None):
    env = os.environ.copy()
    if extra:
        env.update(extra)
    if profile:
        home = profile.options.get('codex_home')
        if home:
            env['CODEX_HOME'] = str(home)
        if profile.secret and profile.options.get('base_url'):
            env['WORKBENCH_CODEX_API_KEY'] = profile.secret
    if _private_install(binary):
        for name in _RUNTIME_VARS:
            env.pop(name, None)
        entries = env.get('PATH', '').split(os.pathsep)
        env['PATH'] = os.pathsep.join(e for e in entries if not (
            Path(e.strip('"')).parent.name.lower() == 'arg0-windows'
            and Path(e.strip('"')).name.lower().startswith('codex-arg0')))
    return env


def _permission_args(permission_mode):
    if permission_mode == 'on-request':
        return ['-a', 'on-request', '-s', 'workspace-write']
    if permission_mode == 'approve-for-me':
        return ['--approve-for-me']
    if permission_mode == 'dangerously-bypass-approvals-and-sandbox':
        return ['--dangerously-bypass-approvals-and-sandbox']
    raise ValueError(f'未知 Codex 原生权限模式：{permission_mode}')


def _toml(value):
    return json.dumps(str(value), ensure_ascii=False)


def _mcp_server_args(mcp):
    script = Path(__file__).resolve().parents[1] / 'mcp_server.py'
    args = ['--delegation-mcp'] if getattr(sys, 'frozen', False) else [str(script)]
    entries = [
        f'WORKBENCH_MCP_URL = {_toml(mcp["url"])}',
        f'WORKBENCH_MCP_SESSION = {_toml(mcp.get("session_id", ""))}',
        f'WORKBENCH_MCP_SLOT = {_toml(mcp.get("slot", ""))}',
    ]
    if mcp.get('review_scope'):
        entries.append(f'WORKBENCH_MCP_SCOPE = {_toml(mcp["review_scope"])}')
    if os.environ.get('WORKBENCH_MCP_DEBUG_LOG'):
        entries.append(f'WORKBENCH_MCP_DEBUG_LOG = {_toml(os.environ["WORKBENCH_MCP_DEBUG_LOG"])}')
    env = ', '.join(entries)
    # Codex does not inherit the parent environment into MCP servers; env_vars
    # forwards only the named variables, so the token never reaches the command
    # line. Auto approval keeps delegate_task usable without an interactive
    # approval channel; workbench permissions still gate the subtask itself.
    return ['-c', f'mcp_servers.workbench.command={_toml(sys.executable)}',
            '-c', f'mcp_servers.workbench.args={json.dumps(args, ensure_ascii=False)}',
            '-c', f'mcp_servers.workbench.env={{ {env} }}',
            '-c', 'mcp_servers.workbench.env_vars=["WORKBENCH_MCP_TOKEN"]',
            '-c', 'mcp_servers.workbench.default_tools_approval_mode="approve"',
            '-c', 'mcp_servers.workbench.tool_timeout_sec=3600']


def _home(profile):
    return Path((profile and profile.options.get('codex_home')) or
                os.getenv('CODEX_HOME') or Path.home() / '.codex')


def _text(value):
    if value is None or isinstance(value, str):
        return value or ''
    return json.dumps(value, ensure_ascii=False)


def _local_image_preview(item, phase):
    if phase != 'item.completed' or item.get('type') != 'imageView':
        return []
    path = item.get('path') or item.get('filePath')
    media_types = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                   '.gif': 'image/gif', '.webp': 'image/webp'}
    media_type = media_types.get(Path(str(path or '')).suffix.lower())
    if not path or not media_type:
        return []
    try:
        data = Path(str(path)).read_bytes()
    except OSError:
        return []
    url = f'data:{media_type};base64,{base64.b64encode(data).decode("ascii")}'
    return [{'url': url, 'alt': Path(str(path)).name or 'Codex 查看图片'}]


def _tool_event(item, phase):
    payload = {'phase': phase, 'type': item.get('type')}
    for key in ('command', 'exitCode', 'changes', 'status', 'server', 'tool'):
        if item.get(key) is not None:
            payload['exit_code' if key == 'exitCode' else key] = item[key]
    if item.get('error') is not None:
        payload['error'] = _text(item['error'])
    output = item.get('aggregatedOutput')
    if item.get('type') == 'dynamicToolCall' and item.get('tool') in (NAVIGATE, READ, 'workbench_file_preview'):
        output = '\n'.join(part.get('text', '') for part in item.get('contentItems') or [] if part.get('type') == 'inputText')
        if item.get('success') is False:
            payload['status'] = 'failed'
    if output is None:
        output = item.get('output') if item.get('output') is not None else item.get('result')
    if output is not None:
        payload['output'] = _text(output)
    for key in ('path', 'filePath', 'url', 'query'):
        if item.get(key):
            payload['subject'] = str(item[key])
            break
    if item.get('id'):
        payload['tool_use_id'] = str(item['id'])
    images = _local_image_preview(item, phase)
    if images:
        payload['images'] = images
    return StreamEvent(EventKind.TOOL_CALL, payload)


class _RpcParser:
    def __init__(self):
        self.phases = {}
        self.reasoning_deltas = set()
        self.pending_message = None

    def _flush(self, event=None, final=False):
        events = []
        if self.pending_message is not None:
            kind = EventKind.MESSAGE if final else EventKind.PROGRESS
            payload = {'text': self.pending_message}
            if final:
                payload['final'] = True
            events.append(StreamEvent(kind, payload))
            self.pending_message = None
        if event is not None:
            events.append(event)
        return events

    def handle(self, message):
        method = message.get('method')
        params = message.get('params') or {}
        if method == 'turn/diff/updated' and isinstance(params.get('diff'), str):
            return [StreamEvent('native_diff', {'diff': params['diff'][:96000],
                'truncated': len(params['diff']) > 96000, 'native_turn': params.get('turnId', '')})]
        if method in ('item/started', 'item/completed'):
            item = params.get('item') or {}
            item_type = item.get('type')
            item_id = str(item.get('id') or '')
            if item_type == 'agentMessage':
                phase = item.get('phase')
                self.phases[item_id] = phase
                if method == 'item/started':
                    return self._flush()
                text = item.get('text') or ''
                if phase == 'final_answer':
                    return self._flush(StreamEvent.message(text))
                if phase in ('commentary', 'partial_answer'):
                    return self._flush(StreamEvent(EventKind.PROGRESS, {'text': text}) if text else None)
                events = self._flush()
                self.pending_message = text
                return events
            if item_type == 'reasoning':
                if method == 'item/started':
                    return self._flush()
                if item_id in self.reasoning_deltas:
                    return self._flush()
                blocks = item.get('summary') or item.get('content') or []
                if isinstance(blocks, str):
                    blocks = [blocks]
                text = '\n'.join(str(block) for block in blocks if block)
                return self._flush(StreamEvent(EventKind.THOUGHT, {'text': text}) if text else None)
            if item_type == 'userMessage':
                return []
            return self._flush(_tool_event(item, 'item.started' if method == 'item/started' else 'item.completed'))
        if method == 'item/agentMessage/delta':
            item_id = str(params.get('itemId') or '')
            if self.phases.get(item_id) == 'commentary':
                return []
            delta = params.get('delta') or ''
            if not delta:
                return []
            return self._flush(StreamEvent(EventKind.MESSAGE, {
                'text': delta, 'delta': True, 'item_id': item_id}))
        if method in ('item/reasoning/textDelta', 'item/reasoning/summaryTextDelta'):
            item_id = str(params.get('itemId') or '')
            delta = params.get('delta') or ''
            if not delta:
                return []
            self.reasoning_deltas.add(item_id)
            return self._flush(StreamEvent(EventKind.THOUGHT, {
                'text': delta, 'delta': True, 'item_id': item_id}))
        if method == 'thread/tokenUsage/updated':
            token_usage = params.get('tokenUsage') or {}
            usage = token_usage.get('last') or token_usage.get('total') or {}
            return self._flush(StreamEvent(EventKind.USAGE, {
                'usage': usage,
                'model_context_window': token_usage.get('modelContextWindow')}), final=True)
        if method == 'error':
            error = params.get('error') or {}
            text = str(error.get('message') or error or 'Codex 错误')
            if params.get('willRetry'):
                return self._flush(StreamEvent(EventKind.PROGRESS, {'text': text}))
            return self._flush(StreamEvent.error(text))
        if method == 'turn/completed':
            turn = params.get('turn') or {}
            status = turn.get('status')
            error = turn.get('error') or {}
            if status in ('failed', 'interrupted'):
                return self._flush(StreamEvent.error(str(error.get('message') or f'Codex turn {status}')))
            return self._flush(final=True)
        return []

    def finish(self):
        return self._flush(final=True)


def _approval_result(method, params, granted):
    if method == 'item/permissions/requestApproval':
        requested = params.get('permissions') or {}
        permissions = {key: value for key, value in requested.items() if value is not None} if granted else {}
        return {'permissions': permissions, 'scope': 'turn'}
    if method in ('applyPatchApproval', 'execCommandApproval'):
        return {'decision': 'approved' if granted else {'denied': {'rejection': '用户未批准'}}}
    return {'decision': 'accept' if granted else 'decline'}


def _write(proc, message):
    proc.stdin.write((json.dumps(message, ensure_ascii=False) + '\n').encode('utf-8'))
    proc.stdin.flush()


def _reject_server_request(proc, message):
    method = message.get('method')
    params = message.get('params') or {}
    if method in _APPROVAL_METHODS:
        result = _approval_result(method, params, False)
    elif method == 'item/tool/requestUserInput':
        result = {'answers': {}}
    else:
        _write(proc, {'id': message.get('id'), 'error': {
            'code': -32601, 'message': f'Workbench 不支持 {method}'}})
        return
    _write(proc, {'id': message.get('id'), 'result': result})


class CodexAdapter(AgentAdapter):
    metadata = ProviderMetadata(
        provider_id='codex_cli', display_name='Codex CLI',
        auth_modes=(AuthMode.ACCOUNT, AuthMode.API_KEY, AuthMode.CCSWITCH),
        models=(), reasoning_efforts=('low', 'medium', 'high', 'xhigh'),
        permission_modes=(('on-request', '手动'), ('approve-for-me', '自动'),
                          ('dangerously-bypass-approvals-and-sandbox', '完全控制')),
        supports_images=True, supports_files=False, supports_file_references=True,
        supports_readonly_sandbox=True, supports_resume=True)

    def __init__(self, cli_path=None):
        self._cli_path = cli_path
        self._proc = None
        self._turn_ids = None
        self._turn_done = threading.Event()
        self.catalog_source = ''
        self.model_details = {}
        self._permission_requests = {}
        self.stderr_lines = []

    def _binary(self, profile):
        path = (profile and profile.options.get('cli_path')) or self._cli_path or _discover()
        if not path:
            raise ValueError('未找到本机 codex.exe；请安装或设置 cli_path。')
        return path

    def check_health(self, profile):
        try:
            binary = self._binary(profile)
            proc = subprocess.run([binary, '--version'], capture_output=True, timeout=20,
                                  env=_env(binary), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            return Status(False, f'Codex CLI 不可用：{error}')
        version = proc.stdout.decode('utf-8', 'replace').strip()
        return Status(proc.returncode == 0 and bool(version), 'Codex CLI', version=version)

    def check_auth(self, profile):
        profile = profile or AuthProfile('codex_cli')
        if profile.auth_mode == AuthMode.API_KEY or profile.auth_mode == AuthMode.CCSWITCH:
            return Status(bool(profile.secret), 'API Key / 中转路由' if profile.secret else '缺少 API Key')
        try:
            result = self._native_query(profile, 'account/read')[0]
            if 'account' not in result:
                raise ValueError('缺少 account')
            return Status(bool(result['account']), 'Codex 原生账号已登录（未验证额度）' if result['account'] else 'Codex 原生账号未登录。')
        except (OSError, ValueError, TimeoutError):
            return Status(False, 'Codex 原生账号状态未知，未验证登录。')

    def _native_query(self, profile, method):
        binary = self._binary(profile)
        proc = self._spawn([binary, 'app-server'], os.getcwd(), binary, profile)
        inbox = queue.Queue()
        deadline = time.monotonic() + 12
        def read():
            try:
                for line in proc.stdout:
                    inbox.put(line)
            finally:
                inbox.put(None)
        threading.Thread(target=read, daemon=True).start()
        def drain_errors():
            for _line in proc.stderr:
                pass
        threading.Thread(target=drain_errors, daemon=True).start()
        def request(number, name, params):
            _write(proc, {'id': number, 'method': name, 'params': params})
            while time.monotonic() < deadline:
                try:
                    line = inbox.get(timeout=max(0.001, deadline-time.monotonic()))
                except queue.Empty:
                    break
                if not line:
                    raise ValueError('原生查询连接已关闭')
                reply = json.loads(line)
                if 'method' in reply and 'id' in reply:
                    _reject_server_request(proc, reply)
                elif reply.get('id') == number:
                    if not isinstance(reply.get('result'), dict):
                        raise ValueError('原生查询失败')
                    return reply['result']
            raise TimeoutError('原生查询超时')
        try:
            request(1, 'initialize', {'clientInfo':{'name':'tri-agent-workbench','version':'1.0'}, 'capabilities':None})
            _write(proc, {'method':'initialized'})
            params = {'refreshToken':False} if method=='account/read' else {'limit':100}
            pages, seen = [], set()
            while True:
                page = request(2+len(pages), method, params)
                pages.append(page)
                cursor = page.get('nextCursor')
                if method != 'model/list' or not cursor:
                    return pages
                if cursor in seen or len(pages)>=100:
                    raise ValueError('模型目录分页异常')
                seen.add(cursor)
                params['cursor'] = cursor
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
            proc.stdout.close(); proc.stderr.close()

    def list_models(self, profile):
        self.model_details = {}
        if profile and profile.options.get('base_url'):
            self.catalog_source = 'provider'
            return list(OpenAICompatAdapter().list_models(profile))
        try:
            for page in self._native_query(profile, 'model/list'):
                if not isinstance(page.get('data'), list):
                    raise ValueError('无效目录')
                for item in page['data']:
                    model = item.get('model') or item.get('id')
                    if model and not item.get('hidden'):
                        self.model_details[model] = {'efforts':[option['reasoningEffort'] for option in item.get('supportedReasoningEfforts', []) if option.get('reasoningEffort')], 'default':item.get('defaultReasoningEffort') or ''}
            self.catalog_source = 'native'
            return list(self.model_details)
        except (OSError, ValueError, TimeoutError):
            self.catalog_source = 'offline_cache'
            self.model_details = {}
        home = _home(profile)
        cache = home / 'models_cache.json'
        try:
            data = json.loads(cache.read_text('utf-8-sig'))
        except (OSError, ValueError):
            return list(self.metadata.models)
        if isinstance(data, dict):
            models = data.get('models') or data
            if isinstance(models, dict):
                return sorted(models.keys())
            if isinstance(models, list):
                result = []
                for m in models:
                    if isinstance(m, dict):
                        result.append(str(m.get('slug') or m.get('id') or m.get('display_name') or ''))
                    else:
                        result.append(str(m))
                return [m for m in result if m]
        return list(self.metadata.models)

    def _build(self, prompt, context, attachments, model_config, permission_mode, session_ref, profile):
        context = context or {}
        binary = self._binary(profile)
        workspace = str(context.get('workspace') or os.getcwd())
        args = [binary, *_permission_args(permission_mode or 'on-request')]
        if profile and profile.options.get('base_url'):
            if not profile.secret:
                raise ValueError('Codex 自定义服务商缺少 API Key。')
            base = profile.options['base_url']
            wire = profile.options.get('wire', 'responses')
            if wire not in ('responses', 'chat'):
                raise ValueError('Codex 服务商协议必须为 responses 或 chat。')
            args += ['-c', 'model_provider="workbench"',
                     '-c', 'model_providers.workbench.name="Workbench"',
                     '-c', f'model_providers.workbench.base_url={_toml(base)}',
                     '-c', f'model_providers.workbench.wire_api={_toml(wire)}',
                     '-c', 'model_providers.workbench.env_key="WORKBENCH_CODEX_API_KEY"']
        mcp = context.get('mcp_delegation')
        if mcp and mcp.get('url'):
            args += _mcp_server_args(mcp)
        args += ['app-server']
        return args, workspace

    def _thread_params(self, context, model_config, permission_mode, session_ref, profile, workspace):
        model_config = model_config or ModelConfig()
        model = model_config.model if model_config.model and model_config.model != 'auto' else (
            profile.options.get('model') if profile else '')
        params = {
            'cwd': workspace,
            'approvalPolicy': 'never' if permission_mode == 'dangerously-bypass-approvals-and-sandbox' else 'on-request',
            'sandbox': 'danger-full-access' if permission_mode == 'dangerously-bypass-approvals-and-sandbox' else 'workspace-write',
        }
        if model:
            params['model'] = model
        if profile and profile.options.get('base_url'):
            params['modelProvider'] = 'workbench'
        if session_ref:
            params['threadId'] = str(session_ref)
        else:
            params['ephemeral'] = not (context or {}).get('persist_session')
            if (context or {}).get('browser') and not (context or {}).get('panel_lease'):
                params['dynamicTools'] = getattr(context['browser'], 'tools', BROWSER_TOOLS)
        return params

    def _turn_input(self, prompt, attachments):
        content = [{'type': 'text', 'text': prompt, 'text_elements': []}]
        content += [{'type': 'localImage', 'path': str(path)} for path in attachments]
        return content

    def _spawn(self, command, workspace, binary, profile, extra_env=None):
        return subprocess.Popen(command, cwd=workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=_env(binary, profile, extra_env),
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    async def _request(self, proc, request_id, method, params, parser):
        _write(proc, {'id': request_id, 'method': method, 'params': params})
        events = []
        while True:
            line = await asyncio.to_thread(proc.stdout.readline)
            if not line:
                raise ValueError('Codex app-server 在请求完成前关闭')
            try:
                message = json.loads(line)
            except (UnicodeError, ValueError):
                continue
            if message.get('id') == request_id and ('result' in message or 'error' in message):
                if 'error' in message:
                    error = message['error']
                    raise ValueError(str(error.get('message') or error))
                return message.get('result') or {}, events
            if 'id' in message and 'method' in message:
                _reject_server_request(proc, message)
                continue
            events.extend(parser.handle(message))

    async def delete_native_sessions(self, session_ids, profile):
        binary = self._binary(profile)
        with subprocess.Popen([binary, 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=_env(binary, profile),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as proc:
            async def request(request_id, method, params):
                return await asyncio.wait_for(self._request(proc, request_id, method, params, _RpcParser()), 10)

            try:
                await request(1, 'initialize', {'clientInfo': {'name': 'tri-agent-workbench', 'version': '1.0.0'},
                                                'capabilities': {'experimentalApi': True}})
                _write(proc, {'method': 'initialized'})
                for request_id, session_id in enumerate(session_ids, 2):
                    await request(request_id, 'thread/delete', {'threadId': session_id})
            finally:
                if proc.poll() is None:
                    self._kill(proc)

    async def stream_turn(self, prompt, *, context=None, attachments=(), model_config=None,
                          permission_mode='on-request', session_ref=None, profile=None):
        profile = profile or AuthProfile('codex_cli')
        proc = None
        parser = _RpcParser()
        lease = None
        try:
            if getattr((context or {}).get('browser'), 'tools', None):
                from ..panel_mcp import PanelLease
                lease = PanelLease(context['browser'])
                context = {**context,'panel_lease':lease}
            command, workspace = self._build(prompt, context, attachments, model_config,
                                             permission_mode, session_ref, profile)
            mcp = (context or {}).get('mcp_delegation') or {}
            browser = (context or {}).get('browser')
            if browser:
                from ..orchestrator.handoff_prompts import render_tool_prompt
                if any(tool['name']=='workbench_file_preview' for tool in getattr(browser,'tools',())):
                    prompt += '\n' + render_tool_prompt(context, 'codex_file_preview')
                page_scope = 'HTTP(S) 网页' if getattr(browser, 'unified', False) else browser.site or '标准 HTTPS 网站'
                tabs = ''
                if getattr(browser, 'unified', False):
                    tabs = render_tool_prompt(context, 'codex_browser_tabs')
                    prompt += '\n' + render_tool_prompt(context, 'codex_browser_debug')
                prompt += '\n\n' + render_tool_prompt(context, 'codex_browser', page_scope=page_scope,
                                                        navigate=NAVIGATE, read=READ, tabs=tabs)
            extra_env = {'WORKBENCH_MCP_TOKEN': mcp['token']} if mcp.get('token') else None
            if lease:
                from ..orchestrator.handoff_prompts import render_tool_prompt
                command[-1:-1] = lease.codex_args()
                extra_env = {**(extra_env or {}),**lease.spec['env']}
                prompt += '\n' + render_tool_prompt(context, 'codex_panel')
            proc = self._spawn(command, workspace, command[0], profile, extra_env=extra_env)
            self._proc = proc
            self._turn_ids = None
            self._turn_done.clear()
            self.stderr_lines = []
            threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
            _, events = await self._request(proc, 1, 'initialize', {
                'clientInfo': {'name': 'tri-agent-workbench', 'title': 'Tri-Agent Workbench', 'version': '1.0.0'},
                'capabilities': {'experimentalApi': True} if browser else None}, parser)
            for event in events:
                yield event
            _write(proc, {'method': 'initialized'})
            params = self._thread_params(context, model_config, permission_mode,
                                         session_ref, profile, workspace)
            method = 'thread/resume' if session_ref else 'thread/start'
            started, events = await self._request(proc, 2, method, params, parser)
            for event in events:
                yield event
            thread_id = (started.get('thread') or {}).get('id') or str(session_ref or '')
            if not thread_id:
                raise ValueError('Codex 未返回 thread id')
            yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': thread_id})
            turn_params = {
                'threadId': thread_id,
                'cwd': workspace,
                'input': self._turn_input(prompt, attachments),
            }
            model_config = model_config or ModelConfig()
            if model_config.reasoning_effort:
                turn_params['effort'] = model_config.reasoning_effort
            started_turn, events = await self._request(proc, 3, 'turn/start', turn_params, parser)
            native_turn = (started_turn.get('turn') or {}).get('id')
            if native_turn:
                self._turn_ids = (thread_id, native_turn)
            for event in events:
                yield event
            while True:
                line = await asyncio.to_thread(proc.stdout.readline)
                if not line:
                    break
                try:
                    message = json.loads(line)
                except (UnicodeError, ValueError):
                    continue
                if 'id' in message and 'method' in message:
                    request_method = message.get('method')
                    if browser and not lease and request_method == 'item/tool/call':
                        call = message.get('params') or {}
                        try:
                            if call.get('threadId') != thread_id or (native_turn and call.get('turnId') != native_turn):
                                raise ValueError('工具调用不属于当前回合。')
                            evidence = await asyncio.to_thread(browser.call, call.get('tool'), call.get('arguments'))
                            text, success = json.dumps(evidence, ensure_ascii=False), True
                        except (OSError, ValueError, KeyError, TypeError) as error:
                            text, success = str(error), False
                        _write(proc, {'id': message['id'], 'result': {'success': success,
                               'contentItems': [{'type':'inputText', 'text':text}]}})
                        continue
                    if request_method not in _APPROVAL_METHODS:
                        _reject_server_request(proc, message)
                        continue
                    request_id = message.get('id')
                    self._permission_requests[request_id] = message
                    params = message.get('params') or {}
                    yield StreamEvent(EventKind.PERMISSION_REQUEST, {
                        'request_id': request_id,
                        'method': request_method,
                        'text': str(params.get('command') or params.get('reason') or request_method),
                        'params': params,
                    })
                    continue
                if message.get('method') == 'turn/completed' and (not native_turn or
                    (message.get('params', {}).get('turn') or {}).get('id', native_turn) == native_turn):
                    self._turn_done.set()
                for event in parser.handle(message):
                    yield event
                if message.get('method') == 'turn/completed':
                    break
            for event in parser.finish():
                yield event
            proc.stdin.close()
            code = await asyncio.to_thread(proc.wait)
            if code != 0:
                detail = '\n'.join(self.stderr_lines)[-400:]
                yield StreamEvent.error(f'Codex 退出码 {code}。{detail}')
        except (OSError, ValueError) as error:
            for event in parser.finish():
                yield event
            yield StreamEvent.error(f'Codex 执行中断：{error}')
        finally:
            if proc and proc.poll() is None:
                self._kill(proc)
            self._proc = None
            self._turn_ids = None
            self._permission_requests.clear()
            if lease:await asyncio.to_thread(lease.close)

    def resolve_permission(self, request_id, granted):
        message = self._permission_requests.pop(request_id, None)
        proc = self._proc
        if not message or not proc or proc.poll() is not None:
            return False
        method = message.get('method')
        _write(proc, {'id': request_id, 'result': _approval_result(
            method, message.get('params') or {}, bool(granted))})
        return True

    def _drain_stderr(self, proc):
        try:
            for line in proc.stderr:
                text = line.decode('utf-8', 'replace').strip()
                if text:
                    self.stderr_lines.append(text[:1500])
        except (OSError, ValueError):
            pass

    def abort(self):
        proc = self._proc
        if not proc or proc.poll() is not None:
            return
        ids = self._turn_ids
        if ids:
            try:
                _write(proc, {'id':4, 'method':'turn/interrupt', 'params':{'threadId':ids[0], 'turnId':ids[1]}})
                if self._turn_done.wait(2):
                    return
            except (OSError, ValueError):
                pass
        if proc.poll() is None:
            self._kill(proc)

    @staticmethod
    def _kill(proc):
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True, timeout=5,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
