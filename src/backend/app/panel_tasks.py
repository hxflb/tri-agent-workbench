"""Session-local task results; only the desktop user's external grant can supply argv."""
import json
import os
from pathlib import Path
import subprocess
import threading
import uuid
from .task_diagnostics import TaskDiagnostics


def approved_command(root, task):
    if task not in ('test', 'lint', 'build','dev') or not root:
        raise ValueError('不支持的项目任务。')
    workspace = Path(root).resolve(strict=True)
    grants = Path.home() / '.tri-agent-workbench' / 'panel-task-grants.json'
    try:
        if grants.resolve().is_relative_to(workspace) or grants.stat().st_size > 65536:
            raise ValueError('任务授权必须位于工作区之外。')
        records = json.loads(grants.read_text(encoding='utf-8-sig'))
        commands = next(value for path, value in records.items() if Path(path).is_absolute() and Path(path).resolve() == workspace)
        argv = commands[task]
        if (not isinstance(argv, list) or not argv or not all(isinstance(arg, str) and '\x00' not in arg for arg in argv)
                or not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file()
                or (os.name == 'nt' and Path(argv[0]).suffix.lower() != '.exe')):
            raise ValueError('授权必须包含绝对可执行文件路径和固定参数。')
        if task=='dev':
            return workspace, argv, commands['preview_url']
        return workspace, argv
    except (OSError, KeyError, StopIteration, AttributeError, TypeError, json.JSONDecodeError) as error:
        raise ValueError('当前项目未授权此任务，请检查用户目录的 panel-task-grants.json。') from error


class ProjectTasks:
    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()
        self.runs = {}
        self.active = None
        self.closed = False

    def start(self, task):
        workspace, argv = approved_command(self.root, task)
        with self.lock:
            if self.closed or self.active is not None:
                raise ValueError('任务会话已关闭或已有运行中的任务。')
            proc = subprocess.Popen(argv, cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            ident = uuid.uuid4().hex
            if len(self.runs) >= 24:
                self.runs.pop(next(iter(self.runs)))
            record = {'run_id':ident, 'task':task, 'status':'running', 'exit_code':None, 'tail':b'', 'parser':TaskDiagnostics(workspace)}
            self.runs[ident] = record
            self.active = proc
            threading.Thread(target=self._watch, args=(proc, record), daemon=True).start()
            return {'run_id':ident, 'status':'running'}

    @staticmethod
    def _stop(proc):
        if proc.poll() is None:
            if os.name == 'nt':
                subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/taskkill.exe'), '/T', '/F', '/PID', str(proc.pid)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=False)
            else:
                proc.kill()

    def _watch(self, proc, record):
        def drain():
            with proc.stdout:
                while chunk := proc.stdout.read1(4096):
                    with self.lock:
                        record['tail'] = (record['tail'] + chunk)[-16000:]
                        record['parser'].feed(chunk)
                with self.lock:
                    record['parser'].feed(b'\n')
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            code = proc.wait(timeout=300)
            status = 'passed' if code == 0 else 'failed'
        except subprocess.TimeoutExpired:
            self._stop(proc)
            code, status = proc.wait(), 'timeout'
        reader.join(1)
        with self.lock:
            record.update(exit_code=code, status=status)
            self.active = None

    def result(self, ident):
        with self.lock:
            if not isinstance(ident, str) or ident not in self.runs:
                raise ValueError('当前会话没有此 run_id。')
            record = self.runs[ident]
            return {**{key:value for key,value in record.items() if key not in ('parser','tail')},
                    'tail':record['tail'].decode('utf-8','replace'), 'diagnostics':list(record['parser'].entries),
                    'diagnostics_truncated':record['parser'].truncated}

    def close(self):
        with self.lock:
            self.closed = True
            proc = self.active
        if proc is not None:
            self._stop(proc)
