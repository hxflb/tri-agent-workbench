"""Tri-Agent Workbench desktop entry point for launchers and app packaging."""

import os
import sys
from pathlib import Path


def _stdio():
    import ctypes
    import msvcrt
    from ctypes import wintypes

    get_handle = ctypes.windll.kernel32.GetStdHandle
    get_handle.argtypes = (wintypes.DWORD,)
    get_handle.restype = wintypes.HANDLE
    for name, number, mode, flags in (
        ('stdin', -10, 'r', os.O_RDONLY), ('stdout', -11, 'w', os.O_WRONLY),
        ('stderr', -12, 'w', os.O_WRONLY),
    ):
        if getattr(sys, name) is not None:
            continue
        handle = get_handle(number)
        stream = (os.fdopen(msvcrt.open_osfhandle(handle, flags | os.O_BINARY), mode, encoding='utf-8')
                  if handle not in (None, ctypes.c_void_p(-1).value)
                  else open(os.devnull, mode, encoding='utf-8'))
        setattr(sys, name, stream)


def launch():
    if sys.argv[1:] == ['--panel-mcp']:
        _stdio()
        from backend.app.panel_mcp import main
        return main()
    if sys.argv[1:] == ['--delegation-mcp']:
        _stdio()
        from backend.app.mcp_server import main
        return main()
    if sys.stderr is None:
        log = Path(os.environ['LOCALAPPDATA']) / 'TriAgentWorkbench' / 'desktop.log'
        log.parent.mkdir(parents=True, exist_ok=True)
        sys.stderr = sys.stdout = log.open('a', encoding='utf-8', buffering=1)
    from backend.app.main import main
    return main(desktop=True)


if __name__ == '__main__':
    launch()
