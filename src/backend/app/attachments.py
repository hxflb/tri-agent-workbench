"""Local file references with bounded, on-demand reads owned by each Harness."""
from __future__ import annotations

import json
import mimetypes
import subprocess
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

MAX_REQUEST_SIZE = 1024 * 1024
MAX_IMAGE_PREVIEW_SIZE = 16 * 1024 * 1024
IMAGE_PREVIEW_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                       '.gif': 'image/gif', '.webp': 'image/webp'}


class AttachmentError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class AttachmentRef:
    id: str
    name: str
    media_type: str
    size: int
    path: Path

    def metadata(self):
        return {'id': self.id, 'name': self.name, 'media_type': self.media_type,
                'size': self.size, 'internal_path': str(self.path)}

    def public_metadata(self, *, include_path=False):
        result = {'id': self.id, 'name': self.name, 'media_type': self.media_type, 'size': self.size}
        if include_path:
            result['path'] = str(self.path)
        return result


def resolve_attachments(raw):
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise AttachmentError('附件引用必须为路径列表。')
    refs = []
    seen = set()
    for item in raw:
        value = item.get('path') if isinstance(item, dict) else item
        if not isinstance(value, str) or not value.strip() or len(value) > 4096:
            raise AttachmentError('附件路径必须为 1 至 4096 个字符。')
        path = Path(value.strip()).expanduser()
        if not path.is_absolute():
            raise AttachmentError(f'附件必须使用本地绝对路径：{value}')
        try:
            path = path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise AttachmentError(f'附件路径不可访问：{value}（{error}）') from None
        if not path.is_file():
            raise AttachmentError(f'附件引用必须是普通文件：{path}')
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        stat = path.stat()
        media_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
        refs.append(AttachmentRef(uuid.uuid4().hex, path.name, media_type, stat.st_size, path))
    return tuple(refs)


def pick_attachment_paths(*, directory=False):
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes('-topmost', True)
            if directory:
                selected = filedialog.askdirectory(parent=root, title='选择项目工作区', mustexist=True)
                return [str(Path(selected).resolve(strict=True))] if selected else []
            return list(filedialog.askopenfilenames(parent=root, title='选择要引用的本地文件'))
        finally:
            root.destroy()
    except Exception as error:
        raise AttachmentError(f'无法打开本机文件选择器：{error}', 500) from None


def clipboard_attachment_paths():
    script = ("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); "
              "$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Windows.Forms; "
              "$paths = [string[]] @([System.Windows.Forms.Clipboard]::GetFileDropList()); "
              "ConvertTo-Json -Compress -InputObject $paths")
    try:
        result = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-STA', '-Command', script],
            capture_output=True, text=True, encoding='utf-8', timeout=10, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        paths = json.loads(result.stdout.strip() or '[]')
        if paths is None:
            return []
        if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
            raise ValueError('invalid clipboard response')
        return paths
    except Exception as error:
        raise AttachmentError(f'无法读取 Windows 剪贴板中的文件引用：{error}', 500) from None


def validate_capabilities(attachments, adapters):
    if attachments and any(not getattr(getattr(adapter, 'metadata', None), 'supports_file_references', False)
                           for adapter in adapters):
        raise AttachmentError('文件引用需要所有角色都使用具备本机读取工具的 Harness（Qoder、Codex 或 DSH）。', 415)


def prepare_turn(prompt, attachments, adapter, *, context=None):
    if not attachments:
        return prompt, ()
    if not getattr(getattr(adapter, 'metadata', None), 'supports_file_references', False):
        raise AttachmentError('当前 Harness 无法按需读取本机文件引用。', 415)
    from .orchestrator.handoff_prompts import render_tool_prompt

    notes = ['', '', render_tool_prompt(context, 'attachment_intro')]
    for item in attachments:
        if not item.path.is_file():
            raise AttachmentError(f'附件引用已失效：{item.name}')
        notes.append(render_tool_prompt(context, 'attachment_item', name=json.dumps(item.name, ensure_ascii=False),
                                        media_type=item.media_type, size=item.size,
                                        path=json.dumps(str(item.path), ensure_ascii=False)))
    return prompt + '\n'.join(notes), ()
