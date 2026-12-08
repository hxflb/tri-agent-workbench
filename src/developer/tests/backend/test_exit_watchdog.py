import subprocess
import sys
import time
import uuid

import pytest

from backend.app.panel_host import build


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows desktop watchdog')
@pytest.mark.parametrize('stalled', [False, True])
def test_exit_watchdog_respects_deadline(tmp_path, monkeypatch, stalled):
    import _winapi

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    host = build()
    name = f'Local\\TriAgentWorkbench.Exit.Test.{uuid.uuid4().hex}'
    with subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE) as backend, \
         subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE) as panel, \
         subprocess.Popen([str(host), '--exit-watchdog', str(backend.pid), str(panel.pid), name],
                          stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as monitor:
        try:
            assert monitor.stdout.readline().strip() == b'ready'
            event = _winapi.OpenEventW(2, False, name)
            try:
                start = time.monotonic()
                _winapi.SetEvent(event)
                if not stalled:
                    panel.stdin.close()
                    backend.stdin.close()
                codes = [process.wait(timeout=2) for process in (panel, backend, monitor)]
                elapsed = time.monotonic() - start
            finally:
                _winapi.CloseHandle(event)
            print(f'Exit elapsed: {elapsed:.3f}s, stalled={stalled}')
            assert codes == ([1, 1, 0] if stalled else [0, 0, 0])
            assert elapsed < 2
        finally:
            for process in (monitor, panel, backend):
                if process.poll() is None:
                    process.kill()
