import json
import os
import queue
import shutil
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from run_evidence import snapshot, source_diff, command_record


def codex_binary():
    local = os.environ.get('LOCALAPPDATA')
    if local:
        path = Path(local)/'TriAgentWorkbench/cli-0.174.0/bin/codex.exe'
        if path.is_file():
            return str(path)
    return shutil.which('codex.exe')


def codex_environment(binary):
    env = os.environ.copy()
    local = env.get('LOCALAPPDATA')
    if local and Path(binary) == Path(local)/'TriAgentWorkbench/cli-0.174.0/bin/codex.exe':
        for name in ('CODEX_WINDOWS_REGISTERED_CORE','CODEX_APP_RUNTIME_CLI_PATH','CODEX_APP_TOOLS_PIPE_PATH',
                     'CODEX_INTERNAL_ORIGINATOR_OVERRIDE','CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY'):
            env.pop(name,None)
        entries = env.get('PATH','').split(os.pathsep)
        env['PATH'] = os.pathsep.join(entry for entry in entries if not (
            Path(entry.strip('"')).parent.name.lower() == 'arg0-windows'
            and Path(entry.strip('"')).name.lower().startswith('codex-arg0')))
    return env


def describe(event):
    kind = event.get('type')
    item = event.get('item') or {}
    if kind in ('item.started', 'item.completed'):
        if item.get('type') == 'command_execution':
            text = '$ '+str(item.get('command', ''))
            if kind == 'item.completed':
                text += f"\n{item.get('aggregated_output','')}\n命令退出码：{item.get('exit_code')}"
            return text
        if item.get('type') == 'agent_message':
            return item.get('text')
        if item.get('type') == 'file_change':
            return '文件变更：'+json.dumps(item.get('changes',[]), ensure_ascii=False)
        return f"{kind} · {item.get('type','')}"
    if kind == 'error' or kind == 'turn.failed':
        return str(event.get('message') or event.get('error') or kind)
    return kind


class NativeRun:
    def __init__(self, folder, task, policy):
        if policy not in ('read-only','workspace-write') or not task.strip() or len(task)>8000:
            raise ValueError('请填写 1 至 8000 字的任务，并选择有效权限。')
        binary = codex_binary()
        if not binary:
            raise ValueError('未找到本机 codex.exe。')
        self.events = queue.Queue()
        self.events.put(('log','CLI：'+binary))
        self.stopped = False
        before = snapshot(folder)
        self.proc = subprocess.Popen([binary,'-a','never','exec','-s',policy,'-C',str(folder),
            '--json','--ephemeral','--skip-git-repo-check','-'],cwd=folder,stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW,env=codex_environment(binary))
        def diagnostic():
            with self.proc.stderr as stream:
                for line in stream:
                    text = line.decode('utf-8','replace').strip()
                    if text:
                        self.events.put(('log','CLI: '+text[:1500]))
        def listen():
            complete = failed = False
            command_failures = 0
            errors = threading.Thread(target=diagnostic,daemon=True)
            errors.start()
            try:
                with self.proc.stdin as stream:
                    stream.write(task.encode('utf-8'))
                with self.proc.stdout as stream:
                    for line in stream:
                        try:
                            event = json.loads(line)
                        except (UnicodeError, ValueError):
                            continue
                        if not isinstance(event,dict):
                            continue
                        complete |= event.get('type')=='turn.completed'
                        failed |= event.get('type')=='turn.failed'
                        item = event.get('item') or {}
                        if event.get('type')=='item.completed' and item.get('type')=='command_execution':
                            self.events.put(('command',command_record(item)))
                        if event.get('type')=='item.completed' and item.get('type')=='command_execution' and item.get('exit_code') not in (0,None):
                            command_failures += 1
                        text = describe(event)
                        if text:
                            self.events.put(('log',str(text)[:32768]))
            except (OSError,ValueError) as error:
                failed = True
                self.events.put(('log',str(error)))
            finally:
                code = self.proc.wait()
                errors.join()
                status = '已停止' if self.stopped else '回合完成' if code==0 and complete and not failed else '未完成'
                if command_failures:
                    status += f'（{command_failures} 次命令执行失败）'
                try:
                    self.events.put(('diff',source_diff(before,snapshot(folder))))
                except (OSError,ValueError) as error:
                    self.events.put(('diff','无法核实源码差异：'+str(error)))
                self.events.put(('end',f'{status} · Codex 退出码 {code}'))
        threading.Thread(target=listen,daemon=True).start()

    def stop(self):
        if self.proc.poll() is not None:
            return
        killer = Path(os.environ['SystemRoot'])/'System32'/'taskkill.exe'
        result = subprocess.run([str(killer),'/PID',str(self.proc.pid),'/T','/F'],capture_output=True,
                                timeout=8,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode and self.proc.poll() is None:
            raise OSError('无法确认 Codex 进程树已停止。')
        self.stopped = True


class CodexPanel(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title('本机 Codex · 项目任务')
        self.geometry('780x580')
        self.run = None
        self.folder = tk.StringVar(self, '')
        self.policy = tk.StringVar(self, 'read-only')
        ttk.Button(self,text='选择项目目录',command=self.choose).pack(anchor='w')
        ttk.Label(self,textvariable=self.folder).pack(anchor='w')
        ttk.Combobox(self,textvariable=self.policy,values=('read-only','workspace-write'),state='readonly').pack(anchor='w')
        self.task = ScrolledText(self,height=4,wrap='word'); self.task.pack(fill='x')
        bar = ttk.Frame(self); bar.pack(fill='x')
        self.send = ttk.Button(bar,text='发送给本机 Codex',command=self.start); self.send.pack(side='left')
        ttk.Button(bar,text='停止本次运行',command=self.stop).pack(side='left')
        self.tabs = ttk.Notebook(self); self.tabs.pack(fill='both',expand=True)
        self.log = ScrolledText(self.tabs,wrap='word',state='disabled'); self.tabs.add(self.log,text='运行日志')
        self.evidence = ScrolledText(self.tabs,wrap='word',state='disabled'); self.tabs.add(self.evidence,text='验收证据')
        self.reset_evidence('等待运行。')
        self.protocol('WM_DELETE_WINDOW',self.close)
        self.timer = self.after(100,self.poll)

    def choose(self):
        if not self.run:
            selected = filedialog.askdirectory(parent=self,mustexist=True)
            if selected:
                self.folder.set(selected)

    def append(self,text):
        self.log.configure(state='normal'); self.log.insert('end',text+'\n'); self.log.see('end'); self.log.configure(state='disabled')

    def reset_evidence(self, status):
        self.test_records = []
        self.command_records = []
        self.diff_text = '运行结束后比较。'
        self.render_evidence(status)

    def render_evidence(self, status):
        sections = [status, '测试记录（按时间顺序）', '\n'.join(self.test_records) or '未识别到已完成的测试命令；不能判定测试通过。',
                    '源码差异（本轮开始 → 结束）', self.diff_text, '其他已完成命令', '\n'.join(self.command_records) or '无。']
        self.evidence.configure(state='normal'); self.evidence.delete('1.0','end'); self.evidence.insert('end','\n\n'.join(sections)); self.evidence.configure(state='disabled')

    def start(self):
        folder, policy, task = self.folder.get(),self.policy.get(),self.task.get('1.0','end').strip()
        if self.run or not folder or not task:
            self.append('请先选择项目并填写任务。'); return
        if not messagebox.askokcancel('确认本次任务', f'{folder}\n沙箱：{policy}\n任务和必要的项目内容可能发送至当前 Codex 供应商并计费。workspace-write 允许直接改文件，不逐项弹窗；需要人工审批时请改用原生终端。',parent=self):
            return
        try:
            self.run = NativeRun(folder,task,policy)
        except (OSError,ValueError) as error:
            self.append(str(error)); return
        self.reset_evidence('运行中：'+folder); self.tabs.select(self.log)
        self.send['state']='disabled'; self.append(f'\n项目：{folder} · {policy}\n任务：{task}')

    def poll(self):
        for _ in range(100):
            if not self.run:
                break
            try:
                kind,text = self.run.events.get_nowait()
            except queue.Empty:
                break
            if kind=='command':
                test, record = text
                (self.test_records if test else self.command_records).append(record)
                self.render_evidence('运行中'); continue
            if kind=='diff':
                self.diff_text = text; continue
            self.append(text)
            if kind=='end':
                self.render_evidence(text); self.tabs.select(self.evidence)
                self.run=None; self.send['state']='normal'
        self.timer = self.after(100,self.poll)

    def stop(self):
        try:
            if self.run:
                self.run.stop()
            return True
        except (OSError,subprocess.TimeoutExpired) as error:
            self.append(str(error)); return False

    def close(self):
        if not self.stop():
            return False
        self.after_cancel(self.timer); self.destroy(); return True
