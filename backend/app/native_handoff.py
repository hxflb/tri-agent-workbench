"""Open native interactive surfaces; never emulate checkpoint restore or desktop input."""
import os
from pathlib import Path
import re
import shutil
import subprocess

from fastapi import Request
from fastapi.responses import JSONResponse

from .adapters import qoder
from .sessions import parse_runtime


def desktop_cli():
    cli = shutil.which('codex.exe')
    if cli and (Path(cli).parent.parent / 'Codex.exe').is_file():
        return cli


def qoder_cli():
    pinned = Path.home() / '.qoder-cn/bin/qoderclicn/qoderclicn-1.1.80.exe'
    binary = Path(os.environ.get('WORKBENCH_QODER_CLI') or pinned)
    if binary.is_absolute() and binary.name.lower() == pinned.name.lower() and binary.is_file():
        return str(binary)


def options(store, session):
    if session['archived_at']:
        return []
    runtimes = {item['slot']: item for item in (store.runtime_snapshot(session['id']) or {}).get('runtimes', [])}
    actions = []
    if any(item.get('harness_id') == 'codex_cli' for item in runtimes.values()) and desktop_cli():
        actions.append({'kind':'desktop', 'label':'打开 Codex 桌面，在原生界面选择窗口'})
    if session['state'] == 'ABORTED_PAUSED' and qoder_cli():
        events = store.events(session['id'])
        last_prompt = max((event['seq'] for event in events if event['kind']=='user_message'), default=0)
        seen = set()
        for event in reversed(events):
            slot = event['slot']
            payload = event['payload']
            native = payload.get('session_id')
            if event['seq'] < last_prompt or event['kind'] != 'native_session_id' or runtimes.get(slot, {}).get('harness_id') != 'qoder':
                continue
            if not isinstance(native,str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}', native) or (slot,native) in seen:
                continue
            seen.add((slot,native))
            worker = payload.get('worker_id') or '主分支'
            actions.append({'kind':'rewind','slot':slot,'native':native,'label':f'打开 Qoder 检查点 · {slot} / {worker} · {native[:8]}'})
    return actions


def register_handoffs(app, service, bounded_json):
    @app.get('/api/sessions/{session_id}/native-actions')
    def native_actions(session_id: str):
        session = service.store.get_session(session_id)
        if not session:
            return JSONResponse({'detail':'会话不存在'}, status_code=404)
        return {'actions':options(service.store, session)}

    @app.post('/api/sessions/{session_id}/native-actions')
    async def launch(session_id: str, request: Request):
        session = service.store.get_session(session_id)
        if not session:
            return JSONResponse({'detail':'会话不存在'}, status_code=404)
        try:
            body = await bounded_json(request)
            if not isinstance(body,dict) or body.get('confirm') is not True:
                raise ValueError('需要显式确认打开原生界面。')
            action = next((item for item in options(service.store, session) if item == body.get('action')), None)
            if not action:
                raise ValueError('此会话不支持所选原生操作。')
            root = Path(session['workspace']).resolve(strict=True)
            if not root.is_dir():
                raise ValueError('工作区已不可用。')
            env = os.environ.copy()
            if action['kind'] == 'rewind':
                for controller in service.controllers.values():
                    other = Path(controller.dispatcher.workspace).resolve()
                    if (root.is_relative_to(other) or other.is_relative_to(root)) and controller.task and not controller.task.done():
                        raise ValueError('工作区有运行中的任务。')
                binding = next(item for item in service.store.runtime_snapshot(session_id)['runtimes'] if item['slot'] == action['slot'])
                profile = service.runtime_manager.compose(parse_runtime(binding)).profiles.resolve()
                env = qoder._env(profile)
                args = [qoder_cli(), '--cwd', str(root), '--resume', action['native'], '--permission-mode', 'default']
                flags = subprocess.CREATE_NEW_CONSOLE
            else:
                args = [desktop_cli(), 'app', str(root)]
                flags = subprocess.CREATE_NO_WINDOW
            env.pop('WORKBENCH_TOKEN', None)
            subprocess.Popen(args, cwd=root, env=env, creationflags=flags, close_fds=True)
            return {'status':'launched'}
        except (OSError, ValueError) as error:
            return JSONResponse({'detail':str(error)}, status_code=400)
