import difflib
import os
import re
import time
from itertools import islice
from pathlib import Path


SOURCE = set('.py .pyi .js .jsx .ts .tsx .rs .go .java .cs .c .cpp .h .hpp .ps1 .sh .css .html .vue'.split())
SKIP = {'node_modules','vendor','target','build','dist','venv','__pycache__'}
TEST_COMMAND = re.compile(r'\b(unittest|pytest|jest|vitest)\b|\b(npm|pnpm|yarn|cargo|go|dotnet)\s+(run\s+)?test\b', re.I)


def snapshot(folder, extensions=SOURCE):
    root = Path(folder).resolve()
    files = {}
    remaining = 4*1024*1024
    complete = True
    deadline = time.monotonic()+2

    def missed(error):
        nonlocal complete
        complete = False

    for dirname, dirs, names in os.walk(root,onerror=missed):
        if time.monotonic() > deadline:
            return files,False
        base = Path(dirname)
        dirs[:] = sorted(name for name in dirs if not name.startswith('.') and name.lower() not in SKIP
                         and not (base/name).is_symlink() and not (base/name).is_junction())
        for name in sorted(names):
            if time.monotonic()>deadline or len(files)>=1000 or remaining<=0:
                return files,False
            path = base/name
            if name.startswith('.') or path.suffix.lower() not in extensions or path.is_symlink():
                continue
            try:
                if not path.is_file() or not path.resolve().is_relative_to(root):
                    continue
                with path.open('rb') as stream:
                    data = stream.read(min(65536,remaining)+1)
                if len(data)>min(65536,remaining) or b'\0' in data:
                    complete = False
                    continue
                files[path.relative_to(root).as_posix()] = data.decode('utf-8')
                remaining -= len(data)
            except (OSError,UnicodeError):
                complete = False
    return files,complete


def source_diff(before, after):
    old, old_complete = before
    new, new_complete = after
    lines = []
    for name in sorted(old.keys() | new.keys()):
        if old.get(name)==new.get(name):
            continue
        if (name not in old and not old_complete) or (name not in new and not new_complete):
            lines.append(f'{name}：一侧快照缺失，无法比较。'); continue
        if old.get(name,'') == new.get(name,''):
            lines.append(('新增空文件：' if name in new else '删除空文件：')+name)
            if len(lines)>=300:
                lines.append('… 差异已截断'); break
            continue
        diff = difflib.unified_diff(old.get(name,'').splitlines(True),new.get(name,'').splitlines(True),
                                    'a/'+name if name in old else '/dev/null', 'b/'+name if name in new else '/dev/null',lineterm='')
        lines.extend(line.rstrip('\n') for line in islice(diff,301-len(lines)))
        if len(lines)>300:
            lines[-1]='… 差异已截断'; break
    note = '' if old_complete and new_complete else '快照不完整；超限、不可读或非 UTF-8 的内容未核实。\n'
    text = '\n'.join(lines) or '在已比较的源码中未发现差异。'
    return note+(text[:48000]+'\n… 差异已截断' if len(text)>48000 else text)


def workspace_snapshot(folder):
    try:
        return snapshot(folder, SOURCE | {'.md', '.txt', '.json', '.yaml', '.yml', '.toml', '.sql'})
    except (OSError, RuntimeError):
        return {}, False


def file_changes(before, after):
    old, old_complete = before
    new, new_complete = after
    files = []
    budget = 96000
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) == new.get(path):
            continue
        status = 'modified'
        if path not in old:
            status = 'added' if old_complete else 'unknown'
        elif path not in new:
            status = 'deleted' if new_complete else 'unknown'
        preview = ''
        truncated = False
        if status != 'unknown' and budget:
            left = {path: old[path]} if path in old else {}
            right = {path: new[path]} if path in new else {}
            text = source_diff((left, True), (right, True))
            preview = text[:min(16000, budget)]
            truncated = len(text) > len(preview) or text.endswith('… 差异已截断')
            budget -= len(preview)
        elif status != 'unknown':
            truncated = True
        files.append(dict(path=path, status=status, diff=preview, truncated=truncated))
    return {'files': files, 'complete': old_complete and new_complete}


def command_record(item):
    command = str(item.get('command',''))
    output = str(item.get('aggregated_output') or '').strip().replace('\r','')
    code = item.get('exit_code')
    test = bool(TEST_COMMAND.search(command))
    label = '测试相关命令' if test else '命令'
    return test, f'{label} · 退出码 {code if code is not None else "未知"}\n{command[:2000]}\n{output[-1600:] or "（无输出）"}\n'
