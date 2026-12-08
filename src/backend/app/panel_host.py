"""Build the small WinForms host against the pinned SDK shipped with pywebview."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys


def build():
    if getattr(sys, 'frozen', False):
        bundled = Path(__file__).with_name('native_panel')
        files = sorted(bundled.iterdir())
        stamp = hashlib.sha256(b''.join(path.read_bytes() for path in files)).hexdigest()[:16]
        directory = Path(os.environ['LOCALAPPDATA']) / 'TriAgentWorkbench/panel-host' / stamp
        directory.mkdir(parents=True, exist_ok=True)
        for source in files:
            target = directory / source.name
            if not target.exists():
                shutil.copyfile(source, target)
        return directory / 'PanelWindow.exe'

    sources = [Path(__file__).with_name(name) for name in ('PanelWindow.cs', 'BrowserDiagnostics.cs', 'BrowserReview.cs', 'WindowChrome.cs', 'CompletionNotification.cs', 'ExitWatchdog.cs')]
    manifest = Path(__file__).with_name('PanelWindow.manifest')
    elements = Path(__file__).with_name('panel_elements.js')
    config = Path(__file__).with_name('PanelWindow.exe.config')
    icon = Path(__file__).with_name('workbench.ico')
    lib = Path(importlib.util.find_spec('webview').origin).parent / 'lib'
    files = [lib / ('Microsoft.Web.WebView2.' + name + '.dll') for name in ('Core','WinForms')]
    loader = lib / 'runtimes/win-x64/native/WebView2Loader.dll'
    stamp = hashlib.sha256(b''.join(path.read_bytes() for path in [*sources, elements, manifest, config, icon, *files])).hexdigest()[:16]
    directory = Path(os.environ['LOCALAPPDATA']) / 'TriAgentWorkbench/panel-host' / stamp
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / 'PanelWindow.exe'
    if not (directory / config.name).is_file():
        shutil.copy2(config, directory / config.name)
    if not target.exists():
        for file in [*files, loader]:
            shutil.copy2(file, directory / file.name)
        compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
        metadata = Path(os.environ['WINDIR']) / 'System32/WinMetadata'
        subprocess.run([str(compiler), '/nologo','/target:exe','/platform:x64','/utf8output',
            '/win32manifest:' + str(manifest), '/resource:' + str(elements) + ',panel_elements.js',
            '/win32icon:' + str(icon), '/resource:' + str(icon) + ',workbench.ico',
            '/r:System.Windows.Forms.dll','/r:System.Drawing.dll','/r:System.Web.Extensions.dll',
            *['/r:' + str(compiler.with_name(name + '.dll')) for name in ('System.Runtime', 'System.Runtime.WindowsRuntime')],
            *['/r:' + str(metadata / ('Windows.' + name + '.winmd')) for name in ('UI', 'Data', 'Foundation')],
            *['/r:' + str(file) for file in files], '/out:' + str(target), *map(str, sources)], check=True, stdout=sys.stderr,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return target


if __name__ == '__main__':
    raise SystemExit(subprocess.call([str(build())]))
