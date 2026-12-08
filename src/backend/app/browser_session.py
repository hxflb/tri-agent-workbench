"""One opt-in, headed Playwright MCP process per Workbench conversation."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit


CLI = Path(__file__).resolve().parents[2] / 'browser-runtime/node_modules/@playwright/mcp/cli.js'
NAVIGATE = 'workbench_browser_open'
READ = 'workbench_browser_read'
TOOLS = [{'type': 'function', 'name': name, 'description': description,
          'inputSchema': {'type': 'object', 'properties': properties, 'required': list(properties),
                          'additionalProperties': False}} for name, description, properties in (
    (NAVIGATE, '在工作台本会话的可见隔离 Edge 中打开已授权网址，返回实际页面。', {'url': {'type': 'string'}}),
    (READ, '读取同会话 Edge 当前网页的实际网址、标题和可见文字摘要。', {}))]


def origin(url):
    if not isinstance(url, str) or len(url) > 4096 or re.search(r'[\s\\\x00-\x1f\x7f]', url):
        raise ValueError('请输入完整 HTTPS 网址。')
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or not re.fullmatch(r'[a-zA-Z0-9.-]+', parsed.hostname) or parsed.port not in (443, None)):
        raise ValueError('只允许不含账户信息的标准 HTTPS 网站。')
    return 'https://' + parsed.hostname.lower()


class BrowserSession:
    def __init__(self, site):
        self.site = origin(site)
        self.proc = self.directory = None
        self.lock = threading.Lock()
        self.sequence = 0

    def _request(self, method, params):
        self.sequence += 1
        proc = self.proc
        message = {'jsonrpc': '2.0', 'id': self.sequence, 'method': method, 'params': params}
        proc.stdin.write(json.dumps(message).encode() + b'\n'); proc.stdin.flush()
        while line := proc.stdout.readline():
            response = json.loads(line)
            if response.get('id') == self.sequence:
                if 'error' in response:
                    raise ValueError('Playwright MCP 请求失败：' + str(response['error'].get('message', ''))[:250])
                return response['result']
        raise ValueError('隔离浏览器连接已关闭或超时。请再试一次。')

    def _start(self):
        node = shutil.which('node')
        if not node and CLI.is_file():
            raise ValueError('隔离浏览器工具需要 Node.js 20+。')
        if not CLI.is_file():
            raise ValueError('浏览器工具未安装：需要 Node.js 20+，并在项目执行 npm ci --prefix browser-runtime。')
        self.directory = tempfile.TemporaryDirectory(prefix='workbench-edge-', ignore_cleanup_errors=True)
        env = {key: value for key, value in os.environ.items() if key.upper() in {
            'PATH', 'SYSTEMROOT', 'COMSPEC', 'TEMP', 'TMP', 'USERPROFILE', 'LOCALAPPDATA',
            'APPDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432', 'WINDIR'}}
        self.proc = subprocess.Popen([node, str(CLI), '--browser', 'msedge', '--isolated', '--sandbox',
            '--snapshot-mode', 'none', '--no-webmcp', '--block-service-workers', '--timeout-navigation', '18000'],
            cwd=self.directory.name, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    def close(self):
        with self.lock:
            self._close()

    def _close(self):
        proc, self.proc = self.proc, None
        if proc:
            try:
                proc.stdin.close()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill(); proc.wait()
            finally:
                proc.stdout.close()
        if self.directory:
            self.directory.cleanup(); self.directory = None

    def _tool(self, name, arguments):
        result = self._request('tools/call', {'name': name, 'arguments': arguments})
        text = '\n'.join(item['text'] for item in result.get('content', []) if item.get('type') == 'text')
        if result.get('isError') or text.startswith('### Error'):
            raise ValueError('Playwright 未完成导航或读取；请检查 Edge 是否已安装、窗口是否关闭以及目标网站是否可达。')
        return text

    def call(self, name, arguments):
        if name not in (NAVIGATE, READ) or not isinstance(arguments, dict):
            raise ValueError('未知浏览器操作。')
        if name == NAVIGATE and (set(arguments) != {'url'} or origin(arguments['url']) != self.site):
            raise ValueError('网址与本会话授权的网站不一致。')
        if name == READ and arguments:
            raise ValueError('读取页面不接受参数。')
        with self.lock:
            fresh = self.proc is None
            if fresh and name == READ:
                raise ValueError('本会话还没有打开的网页，请先打开网址。')
            try:
                if fresh:
                    self._start()
                timer = threading.Timer(35, self.proc.kill)
                timer.daemon = True
                timer.start()
                try:
                    if fresh:
                        self._request('initialize', {'protocolVersion':'2025-03-26', 'capabilities':{},
                                      'clientInfo':{'name':'workbench', 'version':'1'}})
                        self.proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'); self.proc.stdin.flush()
                    if name == NAVIGATE:
                        self._tool('browser_navigate', arguments)
                    function = ('() => location.origin === ' + json.dumps(self.site) +
                                ' ? JSON.stringify({url:location.href,title:document.title.slice(0,500),'
                                'text:(document.body?.innerText || "").slice(0,1500)}) : null')
                    reply = self._tool('browser_evaluate', {'function': function})
                    match = re.search(r'^### Result\r?\n([^\n]+)', reply, re.M)
                    value = json.loads(match[1]) if match else None
                    if not isinstance(value, str):
                        raise ValueError('没有读到授权网站的页面；可能已重定向、窗口已关闭或页面尚未加载。')
                    evidence = json.loads(value)
                    if origin(evidence['url']) != self.site:
                        raise ValueError('页面已离开授权网站。')
                    return evidence
                finally:
                    timer.cancel(); timer.join()
            except (OSError, ValueError, KeyError, TypeError):
                self._close()
                raise
