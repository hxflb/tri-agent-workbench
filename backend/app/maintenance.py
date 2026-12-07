"""Workbench-owned pinned CLI installations; never remove an external installation."""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request as DownloadRequest, build_opener

from fastapi import Request
from fastapi.responses import JSONResponse


PACKAGES = {
    'codex_cli': ('@openai/codex','0.174.0','@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe'),
    'qoder': ('@qodercn-ai/qoderclicn','1.1.80','@qodercn-ai/qoderclicn/bundle/qoderclicn.js'),
    'dsh': ('@deepseek-ai/dsh','0.2.1-rc.2','@deepseek-ai/dsh/lib/bin.js'),
}
HARNESSES = (*PACKAGES, 'openai_compat')
LOCK = threading.Lock()
REGISTRY = 'https://registry.npmjs.org'


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, url):
        return None


def _registry_archive(url, method='GET', headers=None):
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.netloc != 'registry.npmjs.org' or not parts.path.endswith('.tgz'):
        raise ValueError('安装锁文件包含非 npm 官方仓库的下载地址。')
    return build_opener(_NoRedirect()).open(DownloadRequest(url, method=method, headers=headers or {}), timeout=30)


def _archive_length(url):
    try:
        with _registry_archive(url, 'HEAD') as response:
            size = int(response.headers.get('Content-Length', '0'))
            if size > 0:
                return size
    except (OSError, ValueError, HTTPException):
        pass
    try:
        with _registry_archive(url, headers={'Range': 'bytes=0-0'}) as response:
            prefix, _, size = response.headers.get('Content-Range', '').partition('/')
            if response.status == 206 and prefix == 'bytes 0-0' and size.isdecimal() and int(size) > 0:
                return int(size)
    except (OSError, ValueError, HTTPException):
        pass
    return None


def _platform_matches(values, target):
    return not values or ('!' + target not in values and (target in values or all(value.startswith('!') for value in values)))


def _download_archives(stage, report):
    lockfile = stage / 'package-lock.json'
    lock = json.loads(lockfile.read_text(encoding='utf-8'))
    archives = {}
    for package in lock['packages'].values():
        url = package.get('resolved')
        if not url or not _platform_matches(package.get('os'), 'win32') or not _platform_matches(package.get('cpu'), 'x64'):
            continue
        if not package.get('integrity'):
            raise ValueError('安装包缺少完整性校验信息。')
        archives.setdefault(url, []).append(package)
    if not archives:
        raise ValueError('未找到适用于 Windows x64 的安装包。')
    with ThreadPoolExecutor(max_workers=8) as pool:
        sizes = list(pool.map(_archive_length, archives))
    total = sum(sizes) if all(size is not None for size in sizes) else None
    downloaded = 0
    deadline = time.monotonic() + 600
    folder = stage / 'archives'
    folder.mkdir()
    report('downloading', downloaded, total)
    for index, (url, packages) in enumerate(archives.items()):
        filename = f'{index}.tgz'
        try:
            with _registry_archive(url) as source, (folder / filename).open('wb') as destination:
                length = source.headers.get('Content-Length', '')
                expected = int(length) if length.isdecimal() else sizes[index]
                if total is not None and expected != sizes[index]:
                    total = None
                received = 0
                while chunk := source.read(128 * 1024):
                    if time.monotonic() >= deadline:
                        raise TimeoutError('下载超时')
                    destination.write(chunk)
                    received += len(chunk)
                    downloaded += len(chunk)
                    report('downloading', downloaded, total)
                if expected is not None and received != expected:
                    raise OSError('下载未完成')
        except (OSError, HTTPException) as error:
            raise ValueError('npm 安装包下载失败，原安装未修改。请检查网络后重试。') from error
        for package in packages:
            package['resolved'] = f'file:archives/{filename}'
    lockfile.write_text(json.dumps(lock), encoding='utf-8')


def root():
    return Path(os.environ.get('LOCALAPPDATA',Path.home())) / 'TriAgentWorkbench' / 'managed-cli'


def entry(directory,harness):
    return directory / 'node_modules' / PACKAGES[harness][2]


def managed_binary(harness):
    directory=root()/harness
    path=entry(directory,harness)
    return str(path) if (directory/'.workbench-owned').is_file() and path.is_file() else None


def node_args(binary):
    return [shutil.which('node') or 'node',binary] if binary.lower().endswith('.js') else [binary]


def remove_owned(directory,base):
    if directory.resolve().parent != base.resolve() or directory.is_symlink() or not (directory/'.workbench-owned').is_file():
        raise ValueError('不是本项目管理的安装目录，拒绝删除。')
    shutil.rmtree(directory)


def manage_cli(harness, action, report=None):
    if harness not in PACKAGES or action not in ('install','uninstall'):
        raise ValueError('此 Harness 没有可管理的 CLI。')
    base=root();base.mkdir(parents=True,exist_ok=True);target=base/harness
    if target.exists() and (target.resolve().parent != base.resolve() or not (target/'.workbench-owned').is_file()):
        raise ValueError('目标位置已有非托管文件，未修改。')
    if action=='uninstall':
        if target.exists():remove_owned(target,base)
        return
    node=shutil.which('node');npm=shutil.which('npm.cmd') or shutil.which('npm')
    npm_js=(Path(npm).parent/'node_modules/npm/bin/npm-cli.js') if npm else None
    if not node or not npm_js or not npm_js.is_file():raise ValueError('需要安装带 npm 的 Windows x64 Node.js。')
    package,version,_=PACKAGES[harness]
    stage=Path(tempfile.mkdtemp(prefix='install-',dir=base));(stage/'.workbench-owned').touch()
    backup=base/(stage.name+'-previous')
    report = report or (lambda *args: None)
    try:
        (stage/'package.json').write_text(json.dumps({'private': True, 'dependencies': {package: version}}), encoding='utf-8')
        command = [node, str(npm_js)]
        flags = ['--prefix', str(stage), '--registry=' + REGISTRY, '--ignore-scripts', '--no-audit', '--no-fund']
        options={'cwd':stage,'capture_output':True,'creationflags':getattr(subprocess,'CREATE_NO_WINDOW',0)}
        report('preparing')
        lock = subprocess.run([*command, 'install', '--package-lock-only', *flags], timeout=120, **options)
        if lock.returncode:
            raise ValueError(f'npm 依赖解析失败（退出码 {lock.returncode}），原安装保留。')
        lockfile = stage / 'package-lock.json'
        original_lock = lockfile.read_bytes()
        _download_archives(stage, report)
        report('installing')
        install = subprocess.run([*command, 'ci', '--offline', *flags], timeout=600, **options)
        if install.returncode:raise ValueError(f'npm 安装失败（退出码 {install.returncode}），原安装保留。请检查网络、磁盘及 Node 版本。')
        for archive in (stage / 'archives').glob('*.tgz'):
            archive.unlink()
        (stage / 'archives').rmdir()
        lockfile.write_bytes(original_lock)
        binary=entry(stage,harness)
        if not binary.is_file():raise ValueError('安装包缺少预期 CLI，原安装保留。')
        report('verifying')
        probe=subprocess.run([*node_args(str(binary)),'--version'],timeout=35,**options)
        if probe.returncode or version.encode() not in probe.stdout+probe.stderr:raise ValueError('CLI 版本自检失败，原安装保留。')
        report('applying')
        if target.exists():target.rename(backup)
        try:stage.rename(target)
        except OSError:
            if backup.exists():backup.rename(target)
            raise
        if backup.exists():remove_owned(backup,base)
    finally:
        if stage.exists():remove_owned(stage,base)


def inventory(store):
    from .adapters import codex_cli, qoder, dsh_cli
    result=[]
    for harness,discover in [('codex_cli',codex_cli._discover),('qoder',qoder._discover),('dsh',dsh_cli._discover),('openai_compat',None)]:
        try:binary=discover() if discover else None
        except ValueError:binary=None
        result.append({'id':harness,'binary':binary,'managed':bool(discover and managed_binary(harness)),
                       'version':PACKAGES[harness][1] if discover else None,'registered':store.panel_registered(harness)})
    return result


def probe_mcp():
    from .panel import WORKBENCH_TOOLS
    from .panel_mcp import PanelLease, StdioPanelClient
    class Diagnostic:
        tools=WORKBENCH_TOOLS
        def call(self,name,args):raise ValueError('诊断不允许操作面板。')
    lease=PanelLease(Diagnostic());client=None
    try:
        client=StdioPanelClient(lease)
        if {tool['name'] for tool in client.tools}!={tool['name'] for tool in WORKBENCH_TOOLS}:raise ValueError('MCP 工具列表不匹配。')
    finally:
        if client:client.close()
        lease.close()


def reveal_cli(store, harness, panel=None):
    if os.name != 'nt':
        raise ValueError('仅支持在 Windows 文件资源管理器中定位 CLI。')
    binary = next((row['binary'] for row in inventory(store) if row['id'] == harness), None)
    if not binary:
        raise ValueError('未检测到 CLI，请刷新维护页面后重试。')
    path = Path(binary).absolute()
    if len(path.drive) != 2 or path.drive[1] != ':' or '"' in str(path) or not path.is_file():
        raise ValueError('CLI 文件已不存在，或不是可定位的本地文件。')
    if panel and panel.ready:
        panel.request('maintenance-reveal', '', path=str(path))
        return
    windows = os.environ.get('SystemRoot')
    if not windows:
        raise ValueError('未找到 Windows 文件资源管理器。')
    explorer = Path(windows) / 'explorer.exe'
    subprocess.Popen(f'"{explorer}" /select,"{path}"', executable=str(explorer))


def register_maintenance(app,service,bounded_json):
    progress = {}

    @app.get('/api/maintenance/progress/{operation_id}')
    def read_progress(operation_id: str):
        return {'progress': progress.get(operation_id)}

    @app.get('/api/maintenance')
    def status():return {'harnesses':inventory(service.store)}

    @app.post('/api/maintenance/{harness}/reveal-cli')
    def locate(harness: str):
        if harness not in PACKAGES:
            return JSONResponse({'detail': '此 Harness 不支持定位 CLI。'}, status_code=400)
        try:
            reveal_cli(service.store, harness, service.panel)
            return {'ok': True}
        except ValueError as error:
            return JSONResponse({'detail': str(error)}, status_code=400)
        except OSError:
            return JSONResponse({'detail': '无法打开文件资源管理器，请确认 CLI 仍然存在后重试。'}, status_code=400)

    @app.post('/api/maintenance/{harness}/{action}')
    async def change(harness:str,action:str,request:Request):
        body=await bounded_json(request)
        if harness not in HARNESSES or action not in ('install','uninstall','register','unregister','check') or not isinstance(body,dict) or body.get('confirm') is not True:
            return JSONResponse({'detail':'需要确认有效的维护操作。'},status_code=400)
        operation_id = body.get('operation_id')
        if operation_id is not None and (not isinstance(operation_id, str) or len(operation_id) != 32 or any(char not in '0123456789abcdef' for char in operation_id)):
            return JSONResponse({'detail':'维护操作 ID 无效。'}, status_code=400)

        def report(stage, downloaded=0, total=None):
            if operation_id is not None:
                progress[operation_id] = {'stage': stage, 'downloaded': downloaded, 'total': total}

        if not LOCK.acquire(blocking=False):return JSONResponse({'detail':'已有维护操作正在执行。'},status_code=409)
        try:
            if action in ('install','uninstall'):
                if any(controller.task and not controller.task.done() for controller in service.controllers.values()):
                    return JSONResponse({'detail':'请等当前任务结束后再维护 CLI。'},status_code=409)
                await asyncio.to_thread(manage_cli, harness, action, report)
            if action in ('register','check'):await asyncio.to_thread(probe_mcp)
            if action in ('register','unregister'):service.store.register_panel(harness,action=='register')
            return {'harnesses':inventory(service.store)}
        except (ValueError,OSError,subprocess.TimeoutExpired) as error:
            return JSONResponse({'detail':str(error)},status_code=400)
        finally:
            progress.pop(operation_id, None)
            LOCK.release()
