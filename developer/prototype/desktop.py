import os
import queue
import subprocess
import threading
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from tkinter.scrolledtext import ScrolledText

from workbench import ACTIVE, Workbench
from adapters import check_key, model_name, qoder_status, qoder_binary
from cc_route import read_route
from codex_panel import CodexPanel, codex_binary, codex_environment


LABEL = dict(planning='Top 规划中', drafting='Low 撰稿中', revising='Low 修改中', review='等待审批', queued='已批准 · 等待写入', verifying='Top 验收中', done='已通过', failed='未通过', rejected='已拒绝', paused='已停止')


class Window:
    def __init__(self, root, engine):
        self.root, self.engine = root, engine
        self.job = self.live = self.revision = None
        root.title('Tri-Agent Workbench · 双槽位验证版')
        root.geometry('920x700')
        root.minsize(650, 540)
        main = ttk.Frame(root, padding=14)
        main.pack(fill='both', expand=True)
        ttk.Label(main, text='协同工作台   /   Top + Low', font=('Microsoft YaHei UI', 17)).pack(anchor='w')
        native = ttk.Frame(main); native.pack(fill='x', pady=(2,8))
        self.native_panel = None
        ttk.Button(native, text='本机 Codex 任务', command=self.show_native).pack(side='left')
        ttk.Button(native, text='打开原生终端', command=self.open_codex).pack(side='left')
        self.history = ttk.Combobox(main, state='readonly')
        self.history.pack(fill='x')
        self.history.bind('<<ComboboxSelected>>', self.select)
        self.status = ttk.Label(main)
        self.status.pack(anchor='w', pady=6)
        tabs = ttk.Notebook(main)
        tabs.pack(fill='both', expand=True)
        self.panes = []
        for title in ('交接记录','待写入正文','实际 Diff','Top 方案','两稿差异'):
            pane = ScrolledText(tabs, wrap='word', height=10, padx=10, pady=8, state='disabled')
            tabs.add(pane, text=title)
            self.panes.append(pane)
        self.tabs = tabs
        controls = ttk.Frame(main)
        controls.pack(fill='x', pady=8)
        self.buttons = []
        for title, action in [('批准并创建文档', self.approve), ('退回 Low 修改', self.revise), ('拒绝', self.reject), ('停止', self.stop)]:
            button = ttk.Button(controls, text=title, command=action)
            button.pack(side='left', padx=(0,6))
            self.buttons.append(button)
        ttk.Label(main, text='新任务 · 描述要生成的文档').pack(anchor='w')
        self.task = ScrolledText(main, height=3, wrap='word')
        self.task.pack(fill='x', pady=4)
        footer = ttk.Frame(main)
        footer.pack(fill='x')
        self.mode = ttk.Combobox(footer, state='readonly', values=('离线演示', 'OpenAI API · 真实 Top', '跟随 CC Switch（Codex）', 'Qoder CLI · 真实 Top'))
        self.mode.current(1 if engine.saved_login else 0)
        self.mode.bind('<<ComboboxSelected>>', self.show_route)
        self.mode.pack(side='left')
        self.auth_reply = queue.Queue()
        self.auth_busy = False
        self.connect = ttk.Button(footer, text='连接 OpenAI API', command=self.login)
        self.connect.pack(side='left', padx=6)
        self.disconnect = ttk.Button(footer, text='退出并忘记密钥', command=self.logout)
        self.disconnect.pack(side='left')
        self.auth_status = ttk.Label(main, text=engine.auth_notice)
        self.auth_status.pack(anchor='w', pady=(4,0))
        try:
            active_route = read_route()
        except ValueError:
            pass
        else:
            self.mode.current(2)
            self.auth_status['text'] = 'CC Switch 配置（尚未联网验证）：'+active_route.label
        ttk.Button(footer, text='发送新任务', command=self.create).pack(side='right')
        rows = engine.history()
        if rows:
            self.job = rows[0]['id']
        self.refresh()
        self.timer = root.after(250, self.poll)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def open_codex(self):
        binary = codex_binary()
        if not binary:
            messagebox.showinfo('找不到 Codex', '请先将已安装的 codex.exe 加入 PATH。')
            return
        workspace = filedialog.askdirectory(parent=self.root, mustexist=True, title='选择交给 Codex 的项目')
        if not workspace or not messagebox.askokcancel('打开原生会话', f'{workspace}\n将在独立终端打开 Codex。使用其现有配置，审批和停止均在该终端操作，不会发送工作台对话。', parent=self.root):
            return
        try:
            subprocess.Popen([binary,'-C',workspace,'-s','workspace-write','-a','on-request'],cwd=workspace,
                             creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True,env=codex_environment(binary))
        except OSError as error:
            messagebox.showerror('无法启动 Codex', str(error), parent=self.root)

    def show_native(self):
        if self.native_panel is None or not self.native_panel.winfo_exists():
            self.native_panel = CodexPanel(self.root)
        self.native_panel.lift()

    def open_qoder_login(self):
        try:
            binary = qoder_binary()
        except ValueError as error:
            messagebox.showerror('找不到 Qoder CLI', str(error), parent=self.root)
            return
        try:
            subprocess.Popen(['cmd.exe', '/c', 'start', 'Qoder Login', 'cmd.exe', '/k', binary, 'login'],
                             creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)
        except OSError as error:
            messagebox.showerror('无法启动登录终端', str(error), parent=self.root)

    def select(self, event):
        self.job = self.ids[self.history.current()]
        self.refresh()

    def refresh(self):
        rows = self.engine.history()
        self.ids = [row['id'] for row in rows]
        self.history['values'] = [f"{LABEL[row['state']]}  |  {row['task'].splitlines()[0][:44]}  ·  {row['id'][:6]}" for row in rows]
        row = self.engine.get(self.job) if self.job else None
        state = row['state'] if row else None
        self.revision = row['revision'] if row else None
        if row:
            self.history.current(self.ids.index(self.job))
        low = row['provider'] if row and (row['plan'] or state=='planning') else '本地执行'
        self.status['text'] = f"{LABEL[state]}  ·  Top: {row['provider']}  ·  Low: {low}  ·  版本 {self.revision[:12] or '—'}" if row else '等待首个任务'
        for button, enabled in zip(self.buttons, (state=='review', state=='review', state=='review', state in (*ACTIVE,'review'))):
            button['state'] = 'normal' if enabled else 'disabled'
        try:
            diff = self.engine.diff(self.job) if row else ''
        except (OSError, ValueError) as error:
            diff = f'无法显示差异：{error}'
        content = ('用户：'+row['task']+'\n\n'+'\n\n'.join(self.engine.log(self.job)),row['draft'],diff,row['plan'] or '',self.engine.draft_diff(row)) if row else ('在下方输入任务即可开始离线验证。','','','','')
        for pane, text in zip(self.panes, content):
            pane.configure(state='normal')
            pane.delete('1.0','end')
            pane.insert('end', text)
            pane.configure(state='disabled')

    def login(self):
        if self.auth_busy:
            return
        if self.engine.db.execute("SELECT 1 FROM jobs WHERE provider='openai' AND state IN ('planning','drafting','revising','review','queued','verifying')").fetchone() and self.engine.api_key:
            messagebox.showinfo('任务进行中', '请先完成或停止当前 API 任务，再更换密钥。')
            return
        key = simpledialog.askstring('连接并记住 OpenAI API', f'此入口只连接 api.openai.com。请仅输入 OpenAI 官方签发的 API Key，\n不要输入其他供应商或中转平台的密钥。\n仅验证模型 {model_name()}，不发送任务。验证成功后在本机加密保存。', show='*', parent=self.root)
        if key is None:
            return
        key = key.strip()
        self.auth_busy = True
        self.auth_status['text'] = '正在验证模型访问权限…'
        self.connect['state'] = self.disconnect['state'] = 'disabled'
        def verify():
            try:
                check_key(key)
            except ValueError as error:
                self.auth_reply.put((None, str(error)))
            except Exception:
                self.auth_reply.put((None, '不能验证连接，请重试。'))
            else:
                self.auth_reply.put((key, '已连接 OpenAI API · '+model_name()))
        threading.Thread(target=verify, daemon=True).start()

    def logout(self):
        if self.engine.db.execute("SELECT 1 FROM jobs WHERE provider='openai' AND state IN ('planning','drafting','revising','review','queued','verifying')").fetchone():
            messagebox.showinfo('任务进行中', '请先完成或停止当前 API 任务，再断开。')
            return
        try:
            self.engine.credentials.save('')
        except OSError:
            messagebox.showerror('未退出', '无法清除本机凭据，请检查应用数据目录的写入权限后重试。')
            return
        self.engine.api_key = ''
        self.engine.saved_login = False
        self.mode.current(0)
        self.auth_status['text'] = '已退出并忘记本机密钥 · 离线演示'

    def show_route(self, event=None):
        if self.mode.current() == 2:
            try:
                self.auth_status['text'] = 'CC Switch 配置（尚未联网验证）：'+read_route().label
            except ValueError as error:
                self.auth_status['text'] = str(error)
        elif self.mode.current() == 3:
            try:
                info = qoder_status()
            except ValueError as error:
                self.auth_status['text'] = str(error)
            else:
                state = '已登录' if info['logged_in'] else '未登录，请先运行 qodercn login 或配置 PAT'
                self.auth_status['text'] = f"Qoder CLI {info['version']} · {info['account']} · {state}"
        else:
            self.auth_status['text'] = '离线演示' if self.mode.current() == 0 else ('已载入官方密钥' if self.engine.api_key else 'OpenAI API 未连接')

    def create(self):
        provider = ('demo','openai','ccswitch','qoder')[self.mode.current()]
        route_stamp = None
        if provider == 'qoder':
            try:
                info = qoder_status()
            except ValueError as error:
                messagebox.showinfo('Qoder CLI 不可用', str(error), parent=self.root)
                return
            if not info['logged_in']:
                if messagebox.askyesno('Qoder CLI 未登录', 'Qoder CLI 尚未登录，桌面端登录态不与 CLI 共享。\n是否现在打开独立终端运行 qodercn login 完成浏览器登录？\n（也可改用环境变量 QODERCN_PERSONAL_ACCESS_TOKEN。）', parent=self.root):
                    self.open_qoder_login()
                return
            if not messagebox.askyesno('本次外发确认', f"当前：Qoder CLI {info['version']} · {info['account']}\nTop 与 Low 复用本机 qodercn：依次发送任务、任务及方案、任务及批准稿，共三次模型调用，可能计费。已禁用全部工具，模型只产出文本，不读写文件。继续？", parent=self.root):
                return
        if provider == 'ccswitch':
            try:
                route = read_route()
            except ValueError as error:
                messagebox.showinfo('CC Switch 配置不可用', str(error))
                return
            if not messagebox.askyesno('确认通过 CC Switch 外发', f'当前配置：{route.label}\nTop 与 Low 共用此路由：规划发送任务，撰稿发送任务和方案，验收发送任务和批准稿。完整流程三次模型调用，可能计费。若为本地代理，实际供应商由代理决定。继续？'):
                return
            route_stamp = route.stamp
        if provider == 'openai':
            if self.auth_busy:
                return
            if not self.engine.api_key:
                self.login()
                return
            if not messagebox.askyesno('本次外发确认', 'Top 和 Low 共用 OpenAI：依次发送任务、任务及方案、任务及批准稿。完整流程三次模型调用，可能计费。不发送工作区或附件。继续？'):
                return
        try:
            self.job = self.live = self.engine.create(self.task.get('1.0','end'),provider,route_stamp)
        except ValueError as error:
            messagebox.showinfo('无法新建', str(error))
            return
        self.task.delete('1.0','end')
        self.tabs.select(0)
        self.refresh()

    def approve(self):
        row = self.engine.get(self.job)
        if row['provider'] == 'openai' and (self.auth_busy or not self.engine.api_key):
            self.login()
            return
        if self.engine.approve(self.job,self.revision):
            self.live = self.job
        self.refresh()

    def reject(self):
        self.engine.reject(self.job)
        self.refresh()

    def revise(self):
        job, version = self.job, self.revision
        row = self.engine.get(job)
        if row['provider'] == 'openai' and (self.auth_busy or not self.engine.api_key):
            self.login()
            return
        notice = '本轮使用离线模板。'
        if row['provider'] != 'demo':
            notice = '确定后会向原路由发送任务、方案、上一稿及反馈，额外调用模型一次。'
        feedback = simpledialog.askstring('退回 Low 修改', notice+'\n请填写修改意见（取消不会发送）：', parent=self.root)
        if feedback is None:
            return
        try:
            if self.engine.request_revision(job,version,feedback):
                self.live = job
        except ValueError as error:
            messagebox.showinfo('未退回', str(error))
        self.refresh()

    def stop(self):
        self.engine.stop(self.job)
        self.refresh()

    def poll(self):
        try:
            key, status = self.auth_reply.get_nowait()
        except queue.Empty:
            pass
        else:
            self.auth_busy = False
            self.connect['state'] = self.disconnect['state'] = 'normal'
            if key is not None:
                try:
                    self.engine.credentials.save(key)
                except (OSError, ValueError):
                    status = '验证通过，但未能加密保存；原登录状态未更改。'
                else:
                    self.engine.api_key = key
                    self.engine.saved_login = True
                    self.mode.current(1)
                    status += ' · 已记住登录'
            elif self.engine.api_key:
                status += ' 原有密钥未更换。'
            self.auth_status['text'] = status
        if self.live:
            before = self.engine.get(self.live)['state']
            self.engine.tick(self.live)
            after = self.engine.get(self.live)['state']
            if before != after:
                self.refresh()
                if self.job == self.live and after == 'review':
                    self.tabs.select(4 if before=='revising' else 1)
            if after not in ACTIVE:
                self.live = None
        self.timer = self.root.after(250, self.poll)

    def close(self):
        if self.native_panel and self.native_panel.winfo_exists() and not self.native_panel.close():
            return
        self.root.after_cancel(self.timer)
        self.engine.close()
        self.root.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    try:
        engine = Workbench(Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'TriAgentWorkbench')
    except ValueError as error:
        root.withdraw()
        messagebox.showerror('无法启动', str(error))
        root.destroy()
    else:
        Window(root, engine)
        root.mainloop()
