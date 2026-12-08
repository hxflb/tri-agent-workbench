"""Qoder adapter (README §3.2 item 4): qodercn CLI headless, Agent SDK later.

Validated on CLI 1.1.80 (1.1.106 headless is disabled server-side). Emits the
unified stream events. The CLI runs with a sanitized environment because Qoder
Desktop injects QODER_* / QODERCN_* SDK-entrypoint variables that otherwise force
SDK-worker mode and demand a stale auth payload.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from ..maintenance import managed_binary, node_args

from .base import (AgentAdapter, AuthMode, AuthProfile, EventKind, ModelConfig,
                   ProviderMetadata, Status, StreamEvent)

_ANSI = re.compile(r'\x1b\[[0-9;]*m')


def _clean(text):
    return _ANSI.sub('', text or '').strip()[:300]


def _wrap(binary):
    return ['cmd.exe', '/c', binary] if binary.lower().endswith(('.cmd', '.bat')) else node_args(binary)


def _env(profile=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('QODER_', 'QODERCN_'))}
    token = (profile.secret if profile and profile.secret else
             os.environ.get('QODERCN_PERSONAL_ACCESS_TOKEN'))
    if token:
        env['QODERCN_PERSONAL_ACCESS_TOKEN'] = token
    if profile and profile.options.get('qoder_home'):
        env['QODERCN_CONFIG_DIR'] = str(profile.options['qoder_home'])
    return env


def _discover():
    if managed := managed_binary('qoder'):return managed
    override = os.getenv('WORKBENCH_QODER_CLI')
    candidates = [override] if override else []
    for name in ('qoderclicn', 'qodercn', 'qodercli'):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    candidates.append(str(Path.home() / '.qoder-cn' / 'bin' / 'qoderclicn' / 'qoderclicn.exe'))
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise ValueError('未找到 Qoder CLI；请安装 qodercn 或设置 WORKBENCH_QODER_CLI。')


def _image_url(block):
    if not isinstance(block, dict):
        return ''
    source = block.get('source') if isinstance(block.get('source'), dict) else {}
    media_type = source.get('media_type') or block.get('media_type') or ''
    data = source.get('data') or block.get('data')
    if data and media_type.lower() in ('image/png', 'image/jpeg', 'image/gif', 'image/webp'):
        return f'data:{media_type};base64,{data}'
    image_url = block.get('image_url')
    if isinstance(image_url, dict):
        image_url = image_url.get('url')
    url = image_url or block.get('url') or source.get('url') or ''
    if isinstance(url, str) and (url.startswith(('https://', 'http://')) or
                                 url.startswith(('data:image/png;base64,', 'data:image/jpeg;base64,',
                                                 'data:image/gif;base64,', 'data:image/webp;base64,'))):
        return url
    return ''


def _content_parts(content):
    if isinstance(content, str):
        return content, []
    if isinstance(content, list):
        parts, images = [], []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if not isinstance(item, dict):
                continue
            if isinstance(item.get('text'), str):
                parts.append(item['text'])
            url = _image_url(item)
            if url:
                images.append({'url': url, 'alt': item.get('alt') or '原生工具查看图片'})
        return '\n'.join(parts), images
    if content is None:
        return '', []
    return json.dumps(content, ensure_ascii=False), []


def _tool_subject(tool_input):
    for key in ('file_path', 'path', 'pattern', 'url', 'query', 'description'):
        value = tool_input.get(key)
        if isinstance(value, (str, int, float)) and str(value):
            return str(value)
    return ''


def _flush_pending_text(events, calls):
    pending = calls.pop('_pending_text', [])
    if pending:
        events.append(StreamEvent(EventKind.PROGRESS, {'text': '\n'.join(pending)}))


def _record_events(record, calls):
    if not isinstance(record, dict):
        return ()
    kind = record.get('type') or ('result' if 'result' in record else None)
    message = record.get('message') or {}
    content = message.get('content') if isinstance(message, dict) else None
    events = []
    if kind == 'assistant' and isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'text' and block.get('text'):
                calls.setdefault('_pending_text', []).append(block['text'])
                continue
            _flush_pending_text(events, calls)
            if block.get('type') == 'thinking' and block.get('thinking'):
                events.append(StreamEvent(EventKind.THOUGHT, {'text': block['thinking']}))
            elif block.get('type') == 'tool_use':
                tool_id = str(block.get('id') or '')
                name = str(block.get('name') or 'unknown')
                tool_input = block.get('input') if isinstance(block.get('input'), dict) else {}
                calls[tool_id] = (name, tool_input)
                payload = {'phase': 'item.started', 'type': name,
                           'tool_use_id': tool_id, 'input': tool_input}
                if isinstance(tool_input.get('command'), str):
                    payload['command'] = tool_input['command']
                subject = _tool_subject(tool_input)
                if subject:
                    payload['subject'] = subject
                events.append(StreamEvent(EventKind.TOOL_CALL, payload))
    elif kind == 'user' and isinstance(content, list):
        _flush_pending_text(events, calls)
        for block in content:
            if not isinstance(block, dict) or block.get('type') != 'tool_result':
                continue
            tool_id = str(block.get('tool_use_id') or '')
            name, tool_input = calls.get(tool_id, ('unknown', {}))
            output, images = _content_parts(block.get('content'))
            payload = {'phase': 'item.completed', 'type': name, 'tool_use_id': tool_id,
                       'output': output}
            if images:
                payload['images'] = images
            if isinstance(tool_input.get('command'), str):
                payload['command'] = tool_input['command']
            subject = _tool_subject(tool_input)
            if subject:
                payload['subject'] = subject
            if block.get('is_error'):
                payload['exit_code'] = 1
            events.append(StreamEvent(EventKind.TOOL_CALL, payload))
    elif kind == 'result':
        pending_parts = calls.pop('_pending_text', [])
        pending = '\n'.join(pending_parts)
        text = record.get('result')
        if isinstance(text, str) and pending.strip():
            final = text.strip()
            for index in range(len(pending_parts)):
                repeated = '\n'.join(pending_parts[index:]).strip()
                if not repeated or not final.startswith(repeated):
                    continue
                remainder = final[len(repeated):]
                if remainder and not remainder.startswith(('\r', '\n')):
                    continue
                if remainder:
                    events.append(StreamEvent(EventKind.PROGRESS, {'text': pending}))
                    text = remainder.lstrip('\r\n')
                elif index:
                    events.append(StreamEvent(EventKind.PROGRESS, {
                        'text': '\n'.join(pending_parts[:index])}))
                break
            else:
                events.append(StreamEvent(EventKind.PROGRESS, {'text': pending}))
        elif pending.strip() and pending.strip() != str(text or '').strip():
            events.append(StreamEvent(EventKind.PROGRESS, {'text': pending}))
        if record.get('is_error'):
            events.append(StreamEvent.error(_clean(str(record.get('result') or record.get('errors') or record))))
        else:
            if isinstance(text, str) and text.strip():
                events.append(StreamEvent.message(text))
            else:
                events.append(StreamEvent.error('Qoder 未返回有效正文。'))
            events.append(StreamEvent(EventKind.USAGE, {'credits': record.get('total_credits'),
                                                       'usage': record.get('usage', {})}))
    elif kind == 'error':
        _flush_pending_text(events, calls)
        events.append(StreamEvent.error(_clean(str(record.get('error') or record.get('message') or record))))
    return tuple(events)


class QoderAdapter(AgentAdapter):
    metadata = ProviderMetadata(
        provider_id='qoder', display_name='Qoder CLI',
        auth_modes=(AuthMode.ACCOUNT, AuthMode.API_KEY),
        models=('auto',), reasoning_efforts=('low', 'medium', 'high'),
        permission_modes=(('default', '手动'), ('auto', '自动'), ('bypass_permissions', '完全控制')),
        supports_images=True, supports_files=True, supports_file_references=True,
        supports_readonly_sandbox=True, supports_resume=True)

    def __init__(self, cli_path=None):
        self._cli_path = cli_path
        self._proc = None

    def _binary(self, profile):
        return (profile and profile.options.get('cli_path')) or self._cli_path or _discover()

    def _run(self, args, profile, *, input_bytes=None, timeout=30):
        return subprocess.run(_wrap(self._binary(profile)) + args, input=input_bytes,
                              stdin=subprocess.DEVNULL if input_bytes is None else None,
                              capture_output=True, timeout=timeout, env=_env(profile),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def check_health(self, profile):
        try:
            proc = self._run(['--version'], profile, timeout=20)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            return Status(False, f'Qoder CLI 不可用：{_clean(str(error))}')
        version = proc.stdout.decode('utf-8', 'replace').strip()
        return Status(proc.returncode == 0 and bool(version), 'Qoder CLI', version=version)

    def check_auth(self, profile):
        try:
            proc = self._run(['status'], profile, timeout=20)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            return Status(False, f'无法查询 Qoder 登录态：{_clean(str(error))}')
        text = (proc.stdout + proc.stderr).decode('utf-8', 'replace')
        if proc.returncode or 'not logged in' in text.lower():
            return Status(False, 'Qoder CLI 未登录；请 qodercn login 或配置 PAT。')
        account = ''
        for line in _ANSI.sub('', text).splitlines():
            line = line.strip()
            if line.lower().startswith(('username:', 'account:')):
                account = line.split(':', 1)[1].strip()
        return Status(bool(account), '本机账号已登录' if account else '未能确认本机账号登录。')

    def list_models(self, profile):
        try:
            proc = self._run(['--list-models'], profile, timeout=30)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return list(self.metadata.models)
        lines = [l.strip() for l in proc.stdout.decode('utf-8', 'replace').splitlines() if l.strip()]
        models = ['auto' if l.lower() == 'auto' else l for l in lines
                  if l.upper() not in ('MODEL', 'NAME', 'ID') and not set(l) <= set('-= ')]
        return list(dict.fromkeys(models)) or list(self.metadata.models)

    def _permission_args(self, permission_mode, text_only):
        if text_only:
            return ['--permission-mode', 'default', '--tools', '']
        return ['--permission-mode', permission_mode or 'default']

    def _build(self, prompt, context, attachments, model_config, permission_mode, session_ref, profile):
        context = context or {}
        model_config = model_config or ModelConfig()
        args = ['--print', '--output-format', 'stream-json']
        if not context.get('persist_session'):
            args += ['--no-session-persistence']
        if context.get('workspace'):
            args += ['--cwd', str(context['workspace'])]
        for directory in context.get('attachment_dirs', ()):
            args += ['--add-dir', str(directory)]
        args += self._permission_args(permission_mode, context.get('text_only', True))
        if context.get('system_prompt'):
            args += ['--system-prompt', context['system_prompt']]
        if model_config.model and model_config.model != 'auto':
            args += ['--model', model_config.model]
        if model_config.reasoning_effort:
            args += ['--reasoning-effort', model_config.reasoning_effort]
        if model_config.context_window:
            args += ['--context-window', str(model_config.context_window)]
        for path in attachments:
            args += ['--attachment', str(path)]
        if session_ref:
            args += ['--resume', str(session_ref)]
        return _wrap(self._binary(profile)) + args

    def _spawn(self, command, profile):
        return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=_env(profile),
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def _drain_stderr(self, proc):
        try:
            for line in proc.stderr:
                text = line.decode('utf-8', 'replace').strip()
                if text:
                    self.stderr_lines.append(text[:1500])
        except (OSError, ValueError):
            pass

    async def stream_turn(self, prompt, *, context=None, attachments=(), model_config=None,
                          permission_mode='default', session_ref=None, profile=None):
        profile = profile or AuthProfile('qoder')
        lease = None
        try:
            command = self._build(prompt, context, attachments, model_config, permission_mode, session_ref, profile)
            panel = (context or {}).get('browser')
            if panel:
                from ..panel_mcp import PanelLease
                lease = PanelLease(panel)
                command += ['--mcp-config', str(lease.path), '--allowed-tools', ','.join('mcp__panel__'+tool['name'] for tool in panel.tools)]
                names = '、'.join(tool['name'] for tool in panel.tools)
                from ..orchestrator.handoff_prompts import render_tool_prompt
                prompt += '\n' + render_tool_prompt(context, 'qoder_panel', names=names)
            proc = self._spawn(command, profile)
        except (OSError, ValueError) as error:
            if lease:lease.close()
            yield StreamEvent.error(f'无法启动 Qoder CLI：{_clean(str(error))}')
            return
        self._proc = proc
        self.stderr_lines = []
        threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
        calls = {}
        session_sent = False
        result_seen = False
        invalid_output = []
        try:
            proc.stdin.write(prompt.encode('utf-8'))
            proc.stdin.close()
            while True:
                line = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), timeout=280)
                if not line:
                    break
                try:
                    record = json.loads(line)
                except (UnicodeError, ValueError):
                    if line.strip():
                        invalid_output.append(line.decode('utf-8', 'replace').strip())
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get('session_id') and not session_sent:
                    session_sent = True
                    yield StreamEvent(EventKind.NATIVE_SESSION_ID, {'session_id': record['session_id']})
                if record.get('type') == 'result' or 'result' in record:
                    result_seen = True
                for event in _record_events(record, calls):
                    yield event
            code = await asyncio.to_thread(proc.wait)
            err = '\n'.join(self.stderr_lines)
            combined = ('\n'.join(invalid_output) + '\n' + err).lower()
            if 'not logged in' in combined or 'please run /login' in combined:
                yield StreamEvent.error('Qoder CLI 未登录；请先 qodercn login 或配置 PAT。')
                return
            if not result_seen:
                pending = calls.pop('_pending_text', [])
                if pending:
                    yield StreamEvent(EventKind.PROGRESS, {'text': '\n'.join(pending)})
                detail = _clean('\n'.join(invalid_output) or err)
                yield StreamEvent.error('Qoder 未返回 JSON 结果：' + detail)
            elif code != 0:
                yield StreamEvent.error(f'Qoder 退出码 {code}。{_clean(err)}')
        except asyncio.TimeoutError:
            self.abort()
            yield StreamEvent.error('Qoder CLI 请求超时。')
        except (OSError, ValueError) as error:
            yield StreamEvent.error(f'Qoder 执行中断：{_clean(str(error))}')
        finally:
            self._proc = None
            if lease:await asyncio.to_thread(lease.close)

    def abort(self):
        proc = self._proc
        if proc and proc.poll() is None:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                           capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
