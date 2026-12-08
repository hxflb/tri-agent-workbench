import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import runpy
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app import main as app_main
from backend.app.single_instance import desktop_instance


SOURCE = Path(__file__).resolve().parents[3]


@pytest.mark.skipif(os.name != 'nt', reason='requires Windows named kernel objects')
def test_repeat_process_signals_primary_and_lock_can_be_reacquired():
    name = rf'Local\TriAgentWorkbench.Test.{uuid4().hex}'
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL

    def launch(expected):
        return subprocess.run([
            sys.executable, '-c',
            'import sys\nfrom backend.app.single_instance import desktop_instance\n'
            'with desktop_instance(sys.argv[1]) as primary: print(primary)', name,
        ], cwd=SOURCE, check=True, capture_output=True, text=True, timeout=15).stdout.strip() == str(expected)

    with desktop_instance(name) as primary:
        assert primary
        assert launch(False)
        event = kernel.OpenEventW(0x00100000, False, name + '.Activate')
        assert event
        try:
            assert kernel.WaitForSingleObject(event, 0) == 0
            assert kernel.WaitForSingleObject(event, 0) == 0x102
        finally:
            kernel.CloseHandle(event)
    assert launch(True)


@pytest.mark.parametrize('entry', ['desktop', 'module', 'service'])
@pytest.mark.parametrize('primary', [True, False])
def test_desktop_entries_check_instance_before_starting_service(monkeypatch, entry, primary):
    calls = []

    @contextmanager
    def guard():
        calls.append('acquire')
        try:
            yield primary
        finally:
            calls.append('release')

    monkeypatch.setattr(app_main, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(app_main, 'desktop_instance', guard)
    monkeypatch.setattr(app_main, '_serve', lambda args, parser: calls.append((args.open, args.port)))
    arguments = ['--port', '9001']
    if entry == 'desktop':
        monkeypatch.setattr(sys, 'argv', ['desktop.py', *arguments])
        runpy.run_path(str(SOURCE / 'desktop.py'), run_name='__main__')
    else:
        app_main.main(arguments + (['--open'] if entry == 'module' else []))

    if entry == 'service':
        assert calls == [(False, 9001)]
    else:
        assert calls == ['acquire', *([(True, 9001)] if primary else []), 'release']
