"""Real end-to-end Qoder acceptance run in an isolated data dir.

Usage: python developer/scripts/qoder_smoke.py [task]
Spawns the same run_turn worker as the desktop app: planning -> drafting ->
approve -> write deliverable.md -> verify. Prints states and evidence; exit 0
only when Top verifies the written file (state == 'done').
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'prototype'))
from workbench import ACTIVE, Workbench  # noqa: E402


def pump(wb, job, timeout=320):
    start = time.monotonic()
    last = None
    while time.monotonic() - start < timeout:
        row = wb.get(job)
        state = row['state']
        if state != last:
            print(f'[{round(time.monotonic()-start,1):6}s] state={state}', flush=True)
            last = state
        if state not in (*ACTIVE, 'review'):
            return state
        if state == 'review':
            return state
        wb.tick(job)
        time.sleep(0.3)
    raise TimeoutError('smoke timed out')


def main():
    revise = '--revise' in sys.argv
    task = next((a for a in sys.argv[1:] if not a.startswith('--')),
                '写一份包含 5 条要点的发布前检查清单，Markdown 格式。')
    root = tempfile.mkdtemp(prefix='qoder-smoke-')
    wb = Workbench(root)
    try:
        job = wb.create(task, provider='qoder')
        print('job:', job, '| data dir:', root, flush=True)
        state = pump(wb, job)
        if state != 'review':
            print('FLOW STOPPED:', state)
            print('\n'.join(wb.log(job)))
            return 1
        row = wb.get(job)
        print('\n--- PLAN ---\n' + (row['plan'] or ''))
        print('\n--- DRAFT (head) ---\n' + row['draft'][:600])
        if revise:
            feedback = '每条检查项精简到 25 字以内，并再补充一条安全扫描检查。'
            print('\n--- REQUEST REVISION ---\n' + feedback, flush=True)
            wb.request_revision(job, row['revision'], feedback)
            if pump(wb, job) != 'review':
                print('REVISE STOPPED:', wb.get(job)['state'])
                print('\n'.join(wb.log(job)))
                return 1
            row = wb.get(job)
            print('\n--- REVISED DRAFT (head) ---\n' + row['draft'][:600])
            print('\n--- DIFF ---\n' + wb.draft_diff(row))
        wb.approve(job, row['revision'])
        state = pump(wb, job)
        target = wb.target(job)
        print('\n--- VERIFY ---')
        print('\n'.join(wb.log(job)))
        print('deliverable exists:', target.exists(), '| path:', target)
        print('final state:', state)
        return 0 if state == 'done' else 1
    finally:
        wb.close()


if __name__ == '__main__':
    sys.exit(main())
