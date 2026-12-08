"""DeepSeek Harness adapter (README §3.2 item 3): dsh headless --json.

Validated invocation: `dsh headless --json -` with the task on stdin, emitting
NDJSON run events (session / status / final). Credentials come from
DEEPSEEK_API_KEY (or the DSH credentials service). Read/write sandboxing is owned
by the DSH profile/patch layers, so permission presets map to a patch overlay;
model overrides likewise go through --patch (agent-default-model).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import yaml
from ..maintenance import managed_binary, node_args

from .base import (AgentAdapter, AuthMode, AuthProfile, EventKind, ModelConfig,
                   ProviderMetadata, Status, StreamEvent)

_DEFAULT = r'D:\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd'
_LIVE_PATCH = Path(__file__).with_name('dsh_live_stream.patch.yml')
_FINAL_MARKER = '[[WORKBENCH_FINAL]]'
_FINAL_BOUNDARY = re.compile(rf'^[ \t]*{re.escape(_FINAL_MARKER)}[ \t]*\r?\n', re.MULTILINE)
_FINAL_FORMAT = (
    '工作台输出格式：最终回答若为普通文本，请在正文之前单独一行写 '
    f'{_FINAL_MARKER}，然后直接给出用户需要的结果。不要把分析、行动计划、'
    '工具前说明或自述放在标记后的正文里。工具调用前不要写此标记。'
    '如果当前交接要求只输出 JSON，则按原规范只输出 JSON，不添加标记。'
)


def _dsh_home():
    return Path(os.environ.get('DSH_HOME', '').strip() or Path.home() / '.dsh').expanduser()


def _local_yaml(path):
    with path.open('rb') as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError('配置文件过大。')
    return yaml.safe_load(data)


def _switch_route():
    home = _dsh_home()
    try:
        patch = _local_yaml(home / 'profiles' / 'headless' / 'cordis.patch.yml')
        candidates = [(name, spec) for entry in patch if isinstance(entry, dict) and entry.get('id') == 'llm-pi-ai'
                      and not entry.get('disabled') for name, spec in entry['config']['providers'].items()
                      if isinstance(name, str) and name.startswith('cc-switch-') and isinstance(spec, dict)]
        if len(candidates) != 1:
            return None
        name, spec = candidates[0]
        ref = spec['apiKeyEnv']
        if not isinstance(ref, str) or not re.fullmatch(r'CC_SWITCH_DSH_[A-Z0-9_]+', ref):
            return None
        key = os.environ.get(ref) or _local_yaml(home / '.credentials.yaml')['refs'][ref]
        models = tuple(item['id'] for item in spec['models'] if isinstance(item, dict) and isinstance(item.get('id'), str) and item['id'])
        if models and isinstance(key, str) and key.strip() and spec.get('baseURL'):
            return name, models, ref, key
    except (OSError, KeyError, AttributeError, TypeError, ValueError, yaml.YAMLError):
        pass
    return None


def _local_grant():
    try:
        document = _local_yaml(_dsh_home() / '.credentials.yaml')
        record = document['records']['deepseek-account-platform/default']
        grant = record['payload']
        return (document['version'] == 1 and record['kind'] == 'grant' and grant['version'] == 1
                and isinstance(grant['token'], str) and bool(grant['token']) and bool(grant['issuer']))
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        return False


def _discover():
    if managed := managed_binary('dsh'):return managed
    override = os.getenv('WORKBENCH_DSH_CLI')
    if override and os.path.isfile(override):
        return override
    found = shutil.which('dsh') or shutil.which('dsh.cmd')
    if found:
        return found
    return _DEFAULT if os.path.isfile(_DEFAULT) else None


def _wrap(binary):
    return ['cmd.exe', '/c', binary] if binary.lower().endswith(('.cmd', '.bat')) else node_args(binary)


def _text(value):
    if value is None or isinstance(value, str):
        return value or ''
    return json.dumps(value, ensure_ascii=False)


def _frame(line):
    try:
        event = json.loads(line)
    except (UnicodeError, ValueError):
        return None
    return event if isinstance(event, dict) else None


def _parse(line):
    return _project(frame) if (frame := _frame(line)) is not None else None


def _project(event):
    kind = event.get('type')
    if kind == 'session':
        return StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': event.get('sessionId')})
    if kind == 'workbench.thought_start':
        return StreamEvent(EventKind.THOUGHT, {'phase': 'started'})
    if kind == 'workbench.answer_delta':
        text = event.get('text')
        if isinstance(text, str) and text:
            return StreamEvent(EventKind.MESSAGE, {'text': text, 'delta': True})
        return None
    if kind in ('workbench.text_delta', 'workbench.text_settled'):
        item_id, text = event.get('attemptId'), _text(event.get('text'))
        if not isinstance(item_id, str) or not item_id:
            return None
        payload = {'source': 'dsh_text', 'item_id': item_id, 'text': text}
        if kind == 'workbench.text_delta':
            return StreamEvent(EventKind.THOUGHT, {**payload, 'delta': True}) if text else None
        return StreamEvent(EventKind.THOUGHT, {**payload, 'phase': 'confirmed' if text else 'discarded'})
    if kind == 'workbench.live_delta':
        if event.get('kind') != 'thought' or not event.get('text'):
            return None
        return StreamEvent(EventKind.THOUGHT, {
            'text': event['text'], 'delta': True,
            'item_id': str(event.get('attemptId') or ''),
            'revision': event.get('revision')})
    if kind == 'workbench.tool_preamble':
        return StreamEvent(EventKind.THOUGHT, {'text': _text(event.get('text')), 'source': 'dsh_text'})
    if kind == 'workbench.progress':
        return StreamEvent(EventKind.THOUGHT, {'text': _text(event.get('text'))})
    if kind == 'final':
        text = _text(event.get('text'))
        boundary = _FINAL_BOUNDARY.search(text)
        if boundary and (answer := text[boundary.end():].strip()):
            message = StreamEvent.message(answer)
            if preamble := text[:boundary.start()].strip():
                return StreamEvent(message.kind, {**message.payload, 'preamble': preamble})
            return message
        return StreamEvent.message(text)
    if kind == 'status':
        reason = event.get('reason') or {}
        if isinstance(reason, dict) and reason.get('kind') == 'error':
            error = reason.get('error') or {}
            return StreamEvent.error(str(error.get('message') or error))
        text = _text(event.get('text') or event.get('message'))
        if not text.strip() or text.strip() == event.get('phase'):
            return None
        return StreamEvent(EventKind.PROGRESS, {'text': text, 'phase': event.get('phase')})
    if kind in ('thought', 'thinking', 'reasoning'):
        return StreamEvent(EventKind.THOUGHT, {
            'text': _text(event.get('text') or event.get('thinking') or event.get('reasoning') or event.get('content')),
            'committed': True})
    if kind in ('tool', 'tool_call', 'tool_result', 'tool_start', 'tool_end'):
        payload = dict(event)
        payload['phase'] = 'item.completed' if kind in ('tool_result', 'tool_end') else 'item.started'
        tool_input = event.get('input') if isinstance(event.get('input'), dict) else {}
        tool_name = event.get('name') or event.get('toolName') or event.get('tool')
        payload['type'] = tool_name or kind
        if isinstance(tool_name, str) and tool_name:
            server, separator, name = tool_name.removeprefix('mcp__').partition('__')
            if tool_name.startswith('mcp__') and separator and name:
                payload.update(server=server, tool=name, type='mcpToolCall')
            else:
                payload['tool'] = tool_name
        payload['tool_use_id'] = str(event.get('tool_use_id') or event.get('callId') or event.get('toolCallId') or event.get('id') or '')
        if payload['phase'] == 'item.completed' and (event.get('status') == 'error' or event.get('isError') is True):
            payload['status'] = 'failed'
        if tool_input.get('command') is not None:
            payload['command'] = tool_input['command']
        if isinstance(tool_name, str) and tool_name.lower() in ('bash', 'shell', 'powershell', 'exec_command'):
            payload['type'] = 'command_execution'
        code = event.get('exit_code', event.get('exitCode'))
        if type(code) is int:
            payload['exit_code'] = code
        for key in ('file_path', 'path', 'pattern', 'url', 'query'):
            if event.get(key) or tool_input.get(key):
                payload['subject'] = str(event.get(key) or tool_input[key])
                break
        output = event.get('output') if event.get('output') is not None else event.get('result')
        if output is not None:
            payload['output'] = _text(output)
        return StreamEvent(EventKind.TOOL_CALL, payload)
    return None


class _DshEventStream:
    def __init__(self):
        self.reasoning = ''
        self.pending_chunks = []

    def feed(self, line):
        frame = _frame(line)
        if frame is None:
            return None
        if frame.get('type') == 'status' and frame.get('phase') in ('step_start', 'step_end', 'turn_end'):
            self._clear_reasoning()
        event = _project(frame)
        if event is None:
            return None
        if event.kind == EventKind.THOUGHT and event.payload.get('delta') and event.payload.get('source') != 'dsh_text':
            self.pending_chunks.append(event.payload['text'])
        elif event.kind == EventKind.THOUGHT and event.payload.get('committed'):
            committed = event.payload['text']
            if not committed:
                return None
            streamed = self.reasoning + ''.join(self.pending_chunks)
            self.pending_chunks.clear()
            if streamed.startswith(committed):
                self.reasoning = streamed[len(committed):]
                return None
            self.reasoning = ''
            if streamed and committed.startswith(streamed):
                return StreamEvent(EventKind.THOUGHT, {'text': committed[len(streamed):], 'delta': True})
        elif event.kind in (EventKind.TOOL_CALL, EventKind.MESSAGE):
            self._clear_reasoning()
        return event

    def _clear_reasoning(self):
        self.reasoning = ''
        self.pending_chunks.clear()


class DshAdapter(AgentAdapter):
    metadata = ProviderMetadata(
        provider_id='dsh', display_name='DeepSeek Harness',
        auth_modes=(AuthMode.ACCOUNT, AuthMode.API_KEY),
        models=('deepseek-flash', 'deepseek-v4-pro'),
        reasoning_efforts=('off', 'low', 'high', 'max'), default_reasoning_effort='high',
        permission_modes=(('workspace-write', '工作区内修改'), ('read-only', '仅可查看'),
                          ('danger-full-access', '完全权限')),
        supports_images=False, supports_files=False,
        supports_file_references=True, supports_readonly_sandbox=True, supports_resume=True)

    def __init__(self, cli_path=None):
        self._cli_path = cli_path
        self._proc = None
        self._model_patch = None
        self.stderr_lines = []

    def _binary(self, profile):
        path = (profile and profile.options.get('cli_path')) or self._cli_path or _discover()
        if not path:
            raise ValueError('未找到 DeepSeek Harness；请安装或设置 WORKBENCH_DSH_CLI。')
        return path

    def login_source(self, profile):
        return 'ccswitch' if not profile.secret and _switch_route() else 'native'

    def list_models(self, profile):
        route = _switch_route() if not (profile and profile.secret) else None
        return list(route[1]) if route else super().list_models(profile)

    def _env(self, profile, permission_mode='workspace-write'):
        env = os.environ.copy()
        secret = profile.secret if profile else ''
        if secret:
            env['DEEPSEEK_API_KEY'] = secret
        elif route := _switch_route():
            env[route[2]] = route[3]
        env['DSH_PERMISSION_MODE'] = permission_mode
        return env

    def check_health(self, profile):
        try:
            binary = self._binary(profile)
            proc = subprocess.run(_wrap(binary) + ['--version'], capture_output=True, timeout=30,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            return Status(False, f'DSH 不可用：{error}')
        version = proc.stdout.decode('utf-8', 'replace').strip()
        return Status(proc.returncode == 0 and bool(version), 'DeepSeek Harness', version=version)

    def check_auth(self, profile):
        if profile and profile.secret:
            return Status(True, '已提供 DEEPSEEK_API_KEY（未联网验证）')
        if _switch_route():
            return Status(True, '检测到 DSH 的 CC Switch 本机配置（未联网验证）')
        if os.environ.get('DEEPSEEK_API_KEY'):
            return Status(True, '检测到环境 DEEPSEEK_API_KEY（未联网验证）')
        if _local_grant():
            return Status(True, '检测到 DSH 本机账号（未联网验证）')
        return Status(False, '未检测到 DeepSeek 凭据；请设置 DEEPSEEK_API_KEY 或在 DSH 凭据服务配置。')

    def _build(self, context, attachments, model_config, session_ref, profile):
        args = _wrap(self._binary(profile)) + [
            '--profile', 'headless', '--patch', str(_LIVE_PATCH)]
        for patch in (profile.options.get('patches') if profile else None) or ():
            args += ['--patch', str(patch)]
        model_config = model_config or ModelConfig()
        route = _switch_route() if not (profile and profile.secret) else None
        account = (not route and profile and profile.auth_mode == AuthMode.ACCOUNT and not profile.secret
                   and not os.environ.get('DEEPSEEK_API_KEY') and _local_grant())
        if route or account or (model_config.model and model_config.model != 'auto'):
            provider = (profile.options.get('provider') if profile else '') or (
                route[0] if route else 'deepseek-account' if account else 'deepseek-official')
            config = {'provider': provider, 'model': model_config.model if model_config.model not in ('', 'auto') else (route[1][0] if route else 'deepseek-flash')}
            if model_config.reasoning_effort:
                config['reasoningEffort'] = model_config.reasoning_effort
            with tempfile.NamedTemporaryFile(
                    mode='w', encoding='utf-8', suffix='.yml', prefix='workbench-dsh-',
                    dir=(profile.options.get('temp_dir') if profile else None), delete=False) as patch:
                plugins = ([{'id': plugin, 'disabled': False} for plugin in ('credentials', 'authorization', 'deepseek-account')]
                           if account else [])
                json.dump([*plugins, {'id': 'agent-default-model',
                            'name': '@deepseek-ai/dsh-agent-default-model',
                            'config': config}], patch, ensure_ascii=False)
                self._model_patch = patch.name
            args += ['--patch', self._model_patch]
        args += ['--json']
        if session_ref:
            args += ['--session-id', str(session_ref)]
        args += ['-']
        workspace = str((context or {}).get('workspace') or os.getcwd())
        return args, workspace

    def _clear_model_patch(self):
        path, self._model_patch = self._model_patch, None
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _spawn(self, command, workspace, env):
        return subprocess.Popen(command, cwd=workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    async def stream_turn(self, prompt, *, context=None, attachments=(), model_config=None,
                          permission_mode='workspace-write', session_ref=None, profile=None):
        profile = profile or AuthProfile('dsh')
        lease = None
        try:
            command, workspace = self._build(context, attachments, model_config, session_ref, profile)
            if (context or {}).get('browser'):
                from ..panel_mcp import PanelLease
                lease = PanelLease(context['browser'])
                index = command.index('--json');command[index:index] = ['--patch',str(lease.dsh_patch)]
                from ..orchestrator.handoff_prompts import render_tool_prompt
                prompt += '\n' + render_tool_prompt(context, 'dsh_panel')
            proc = self._spawn(command, workspace, self._env(profile, permission_mode))
        except (OSError, ValueError) as error:
            if lease:lease.close()
            self._clear_model_patch()
            yield StreamEvent.error(f'无法启动 DSH：{error}')
            return
        self._proc = proc
        self.stderr_lines = []
        threading.Thread(target=self._drain, args=(proc,), daemon=True).start()
        try:
            proc.stdin.write(f'{prompt}\n\n{_FINAL_FORMAT}'.encode('utf-8'))
            proc.stdin.close()
            stream = _DshEventStream()
            while True:
                line = await asyncio.to_thread(proc.stdout.readline)
                if not line:
                    break
                event = stream.feed(line)
                if event:
                    if event.kind == EventKind.MESSAGE and (preamble := event.payload.get('preamble')):
                        yield StreamEvent(EventKind.THOUGHT, {'source': 'dsh_text', 'text': preamble})
                        event = StreamEvent.message(event.payload['text'])
                    yield event
            code = await asyncio.to_thread(proc.wait)
            if code != 0:
                yield StreamEvent.error(f'DSH 退出码 {code}。' + '\n'.join(self.stderr_lines)[-400:])
        except (OSError, ValueError) as error:
            yield StreamEvent.error(f'DSH 执行中断：{error}')
        finally:
            self._proc = None
            if lease:await asyncio.to_thread(lease.close)
            self._clear_model_patch()

    def _drain(self, proc):
        try:
            for line in proc.stderr:
                text = line.decode('utf-8', 'replace').strip()
                if text:
                    self.stderr_lines.append(text[:1500])
        except (OSError, ValueError):
            pass

    def abort(self):
        proc = self._proc
        if proc and proc.poll() is None:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
