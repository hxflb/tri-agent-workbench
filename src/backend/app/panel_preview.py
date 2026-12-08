import atexit
from http.client import HTTPConnection
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit
import uuid

import psutil

from .panel_tasks import approved_command, ProjectTasks


class PreviewService:
    def __init__(self, root):
        self.root = root
        self.lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.proc = None
        self.ident = None

    def _ready(self):
        if self.proc.poll() is not None:
            return False
        try:
            parent = psutil.Process(self.proc.pid)
            owned = [parent, *parent.children(recursive=True)]
            if not any(conn.status == psutil.CONN_LISTEN and conn.laddr.ip == '127.0.0.1' and conn.laddr.port == self.port
                       for process in owned for conn in process.net_connections(kind='tcp4')):
                return False
            with_socket = HTTPConnection('127.0.0.1', self.port, timeout=.6)
            try:
                with_socket.request('GET', self.path)
                return 200 <= with_socket.getresponse().status < 300
            finally:
                with_socket.close()
        except (psutil.Error, OSError, EOFError):
            return False

    def _result(self):
        ready = self._ready()
        with self.log_lock:
            tail = self.tail.decode('utf-8','replace')
        return {'service_id':self.ident, 'url':self.url, 'ready':ready, 'status':'ready' if ready else
                'starting' if self.proc.poll() is None else 'exited', 'exit_code':self.proc.poll(), 'tail':tail}

    def call(self, action, ident=None):
        with self.lock:
            if action != 'start':
                if not self.proc or ident != self.ident:
                    raise ValueError('当前会话没有此预览服务。')
                if action == 'stop':
                    self.close()
                    return {'service_id':ident,'status':'stopped'}
                return self._result()
            workspace, argv, url = approved_command(self.root,'dev')
            parsed = urlsplit(url)
            if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.username is not None
                    or parsed.password is not None or parsed.fragment or parsed.query):
                raise ValueError('preview_url 需要固定的 http://127.0.0.1:端口/路径。')
            if self.proc and self.proc.poll() is None:
                return {**self._result(),'reused':True}
            with socket.socket() as check:
                try: check.bind(('127.0.0.1',parsed.port))
                except OSError as error: raise ValueError('预览端口已占用，未启动或接管服务。') from error
            self.url,self.port,self.path = url,parsed.port,parsed.path or '/'
            proc = subprocess.Popen(argv,cwd=workspace,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.proc,self.ident,self.tail = proc,uuid.uuid4().hex,b''
            atexit.unregister(self.close); atexit.register(self.close)
            def drain():
                with proc.stdout:
                    while chunk := proc.stdout.read1(4096):
                        with self.log_lock:
                            if proc is self.proc: self.tail=(self.tail+chunk)[-16000:]
            threading.Thread(target=drain,daemon=True).start()
            deadline=time.monotonic()+3
            while proc.poll() is None and time.monotonic()<deadline:
                result=self._result()
                if result['ready']: return result
                time.sleep(.12)
            return self._result()

    def close(self):
        with self.lock:
            if self.proc:
                ProjectTasks._stop(self.proc)
                self.proc.wait(timeout=10)
                self.proc = None
            atexit.unregister(self.close)
