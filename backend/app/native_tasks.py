"""Open editable native drafts without exporting session history or credentials."""
import os
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import Request
from fastapi.responses import JSONResponse

from .attachments import AttachmentError


SCHEMES = {'codex_cli': 'codex', 'qoder': 'qoder-cn'}
INSTRUCTIONS = {
    'browser': '请使用内置浏览器访问任务指定的网页或预览项目页面，并用浏览器验证任务结果。',
    'computer': '请使用原生 Computer Use 操作任务指定的本机应用。目标或权限范围不明确时先询问我。',
}


def registered(scheme):
    if os.name != 'nt':
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme) as key:
            winreg.QueryValueEx(key, 'URL Protocol')
        return True
    except OSError:
        return False


def prepare_draft(body, resolve_workspace):
    if not isinstance(body, dict) or body.get('confirm') is not True:
        raise ValueError('请确认要将任务交给原生应用。')
    harness, mode = body.get('harness'), body.get('mode')
    if not isinstance(harness, str) or harness not in SCHEMES or not registered(SCHEMES[harness]):
        raise ValueError('此 Harness 没有可用的原生桌面入口。')
    if not isinstance(mode, str) or mode not in INSTRUCTIONS:
        raise ValueError('未知原生任务类型。')
    text, workspace = body.get('task'), body.get('workspace')
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 8000 or '\0' in text:
        raise ValueError('任务不能为空或超过 8000 字，也不能包含空字符。')
    if workspace is not None and (not isinstance(workspace, str) or (workspace.strip() and not Path(workspace.strip()).is_absolute())):
        raise ValueError('请选择已存在的工作区绝对路径。')
    root = resolve_workspace(workspace)
    prompt = f'{INSTRUCTIONS[mode]} 若原生工具不可用，请说明而非模拟操作。\n\n{text.strip()}'
    if harness == 'codex_cli':
        base, params = 'codex://threads/new', {'path': str(root), 'prompt': prompt}
    else:
        base = 'qoder-cn://chat/insert'
        params = {'text': f'仅在此工作区执行，若当前项目不匹配请先停止：{root}\n{prompt}'}
    url = base + '?' + urlencode(params, quote_via=quote)
    if len(url) > 30000:
        raise ValueError('任务编码后太长，无法通过原生入口发送，请缩短描述。')
    return root, url


def register_native_tasks(app, service, bounded_json):
    @app.get('/api/native-tasks')
    def available():
        return {'harnesses': [name for name, scheme in SCHEMES.items() if registered(scheme)]}

    @app.post('/api/native-tasks')
    async def open_draft(request: Request):
        try:
            root, url = prepare_draft(await bounded_json(request), service.resolve_workspace)
            for controller in service.controllers.values():
                if controller.task and not controller.task.done():
                    other = Path(controller.dispatcher.workspace).resolve()
                    if root.is_relative_to(other) or other.is_relative_to(root):
                        raise ValueError('此工作区有运行中的任务，请等待结束后再交接。')
            os.startfile(url)
            return {'status': 'draft_requested'}
        except AttachmentError as error:
            return JSONResponse({'detail': str(error)}, status_code=error.status_code)
        except OSError:
            return JSONResponse({'detail': '无法打开原生界面，请检查工作区和桌面应用的安装。'}, status_code=400)
        except ValueError as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
