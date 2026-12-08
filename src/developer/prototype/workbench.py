import difflib
import hashlib
import multiprocessing as mp
import os
import sqlite3
import time
import uuid
from pathlib import Path

from adapters import LocalLow, TOP, run_turn
from credentials import CredentialStore
from cc_route import read_route


ACTIVE = ('planning', 'drafting', 'revising', 'queued', 'verifying')


def fingerprint(content):
    return hashlib.sha256(content.encode()).hexdigest()


def draft_version(content, round_no):
    return fingerprint(f'{round_no}\0{content}') if round_no else fingerprint(content)


class Workbench:
    """All state transitions and local writes run serially on the UI thread."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = sqlite3.connect(self.root / 'instance.lock', timeout=0)
        try:
            self.lock.execute('BEGIN EXCLUSIVE')
        except sqlite3.OperationalError:
            self.lock.close()
            raise ValueError('此工作台已在另一窗口运行。') from None
        self.db = sqlite3.connect(self.root / 'sessions.sqlite')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, task TEXT, provider TEXT,
                state TEXT, draft TEXT DEFAULT '', revision TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS events(job TEXT, message TEXT);
        ''')
        self.low = LocalLow()
        if 'route_stamp' not in {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}:
            self.db.execute('ALTER TABLE jobs ADD COLUMN route_stamp TEXT')
        if 'plan' not in {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}:
            self.db.execute('ALTER TABLE jobs ADD COLUMN plan TEXT')
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}
        for name, definition in [('round_no','INTEGER NOT NULL DEFAULT 0'), ('previous','TEXT'), ('feedback','TEXT')]:
            if name not in columns:
                self.db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
        self.worker = None
        self.credentials = CredentialStore(self.root)
        try:
            saved = self.credentials.load()
            self.api_key = saved if saved is not None else os.getenv('OPENAI_API_KEY', '')
            self.saved_login = bool(saved)
            self.auth_notice = ('已恢复本机登录 · 未重新联网验证' if saved else
                                '已载入环境密钥（未验证）' if self.api_key else 'OpenAI API 未连接')
        except (OSError, ValueError):
            self.api_key = ''
            self.saved_login = False
            self.auth_notice = '无法读取已保存的凭据；请重新连接或退出登录。'
        for row in self.history():
            if row['state'] in ACTIVE:
                self.transition(row['id'], 'paused', '上次运行被中断；保留文件，不自动重跑。')

    def history(self):
        return self.db.execute('SELECT * FROM jobs ORDER BY rowid DESC').fetchall()

    def get(self, job):
        return self.db.execute('SELECT * FROM jobs WHERE id=?', (job,)).fetchone()

    def log(self, job):
        return [row[0] for row in self.db.execute('SELECT message FROM events WHERE job=? ORDER BY rowid', (job,))]

    def transition(self, job, state, message):
        with self.db:
            self.db.execute('UPDATE jobs SET state=? WHERE id=?', (state, job))
            self.db.execute('INSERT INTO events VALUES(?,?)', (job, message))

    def create(self, task, provider='demo', route_stamp=None):
        task = task.strip()
        if not task or len(task) > 8000 or provider not in TOP:
            raise ValueError('请选择有效模式，并输入 1 至 8000 字的任务。')
        if self.db.execute("SELECT 1 FROM jobs WHERE state IN ('planning','drafting','revising','review','queued','verifying')").fetchone():
            raise ValueError('请先结束当前任务。')
        job = uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO jobs(id,task,provider,state,route_stamp) VALUES(?,?,?,?,?)', (job,task,provider,'planning',route_stamp))
            self.db.execute('INSERT INTO events VALUES(?,?)', (job, self.low.triage(task)))
        return job

    def approve(self, job, revision):
        with self.db:
            count = self.db.execute("UPDATE jobs SET state='queued' WHERE id=? AND revision=? AND state='review'", (job,revision)).rowcount
            if count:
                self.db.execute('INSERT INTO events VALUES(?,?)', (job, '用户批准版本 '+revision[:12]))
            return bool(count)

    def reject(self, job):
        if self.get(job)['state'] == 'review':
            self.transition(job, 'rejected', '用户拒绝；未执行。')

    def request_revision(self, job, version, feedback):
        feedback = feedback.strip()
        if not 1 <= len(feedback) <= 4000:
            raise ValueError('修改意见须为 1 至 4000 字。')
        with self.db:
            changed = self.db.execute("""UPDATE jobs SET state='revising', previous=draft,
                round_no=round_no+1, revision='', feedback=? WHERE id=? AND state='review' AND revision=?""",
                (feedback,job,version)).rowcount
            if changed:
                self.db.execute('INSERT INTO events VALUES(?,?)', (job, '退回 Low 修改：'+feedback))
            return bool(changed)

    def draft_diff(self, row):
        if row['previous'] is None:
            return '尚无修改轮次。'
        if not row['revision']:
            return '本轮尚未生成新稿，未写文件。'
        before, after = row['previous'], row['draft']
        if before == after:
            return '两稿正文相同；本轮仍须重新批准。'
        return '\n'.join(difflib.unified_diff(before.split('\n'), after.split('\n'),
            f"第 {row['round_no']} 稿", f"第 {row['round_no']+1} 稿", lineterm=''))

    def target(self, job):
        target = self.root / 'outputs' / uuid.UUID(job).hex / 'deliverable.md'
        for entry in (target.parent.parent, target.parent, target):
            if entry.is_symlink() or entry.is_junction():
                raise ValueError('输出路径存在链接；拒绝操作。')
        return target

    def actual(self, job):
        path = self.target(job)
        with path.open('rb') as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError('文件超过演示上限。')
        return data.decode('utf-8')

    def diff(self, job):
        try:
            lines = self.actual(job).splitlines(keepends=True)
        except FileNotFoundError:
            return '尚无文件变更。'
        return ''.join(difflib.unified_diff([], lines, '/dev/null', 'deliverable.md'))

    def cancel_worker(self):
        if self.worker:
            _, proc, connection, _ = self.worker
            if proc.is_alive():
                proc.terminate()
            proc.join(2)
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()
            connection.close()
            self.worker = None

    def stop(self, job):
        if self.get(job)['state'] not in (*ACTIVE, 'review'):
            return
        self.cancel_worker()
        self.transition(job, 'paused', '已停止本地执行；现有差异保留，不自动重试。')

    def tick(self, job):
        row = self.get(job)
        state = row['state']
        if state not in ACTIVE:
            return
        try:
            route = None
            if row['provider'] == 'ccswitch' and self.worker is None:
                route = read_route()
                if route.stamp != row['route_stamp']:
                    raise ValueError('Codex 中转路由已变化，不再继续。请核对 CC Switch 配置后新建任务。')
            if state == 'queued':
                if draft_version(row['draft'],row['round_no']) != row['revision']:
                    raise ValueError('批准版本不匹配。')
                path = self.target(job)
                path.parent.mkdir(parents=True, exist_ok=False)
                with path.open('xb') as demo_output:
                    demo_output.write(row['draft'].encode('utf-8'))
                self.transition(job, 'verifying', 'Low 已创建 deliverable.md，移交 Top 验收。')
                return
            if self.worker is None:
                content = self.actual(job) if state == 'verifying' else row['plan'] if state == 'drafting' else ''
                if state == 'revising':
                    content = {'plan':row['plan'] or '', 'previous':row['previous'], 'feedback':row['feedback']}
                if state == 'verifying' and draft_version(content,row['round_no']) != row['revision']:
                    raise ValueError('文件与批准版本不一致。')
                ctx = mp.get_context('spawn')
                receiver, sender = ctx.Pipe(duplex=False)
                key = self.api_key if row['provider'] == 'openai' else route
                proc = ctx.Process(target=run_turn, args=(sender,row['provider'],state,row['task'],content,key), daemon=True)
                proc.start()
                sender.close()
                self.worker = job, proc, receiver, time.monotonic()
                return
            owner, proc, receiver, start = self.worker
            if owner != job:
                return
            if not receiver.poll():
                budget = 280 if row['provider'] == 'qoder' else 65
                if not proc.is_alive() or time.monotonic()-start > budget:
                    raise ValueError('当前模型请求已退出或超时。')
                return
            success, result = receiver.recv()
            self.cancel_worker()
            if not success:
                raise ValueError(result)
            if state == 'planning':
                self.db.execute('UPDATE jobs SET plan=? WHERE id=?', (result,job))
                self.transition(job, 'drafting', 'Top 已提交方案；交给 Low 撰写正文。')
            elif state in ('drafting', 'revising'):
                self.db.execute('UPDATE jobs SET draft=?,revision=? WHERE id=?', (result,draft_version(result,row['round_no']),job))
                self.transition(job, 'review', 'Low 已完成交付稿；等待批准，不写文件。')
            else:
                passed, message = result
                if draft_version(self.actual(job),row['round_no']) != row['revision']:
                    raise ValueError('验收期间文件发生变化。')
                self.transition(job, 'done' if passed else 'failed', 'Top 验收：'+message)
        except Exception as error:
            self.cancel_worker()
            self.transition(job, 'failed', '执行中断：'+str(error))

    def close(self):
        self.cancel_worker()
        for row in self.history():
            if row['state'] in ACTIVE:
                self.stop(row['id'])
        self.db.close()
        self.lock.close()
