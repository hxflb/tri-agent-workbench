"""Real Codex MCP delegation acceptance run against a running workbench.

Usage: set WORKBENCH_VERIFY_TOKEN to the local service token, then
    python developer/scripts/verify_mcp.py [--port 8765]

Creates a 2-Agent / L1 session (Top and Low both Codex CLI + CC Switch) with
mcp_delegation enabled. Top must delegate two independent calculations through
the delegate_task MCP tool and sum the Low workers' results (17+25 and 36+53,
expected 131). Prints only redacted evidence: states, event kinds, worker ids
and the final text. Never prints the token or service URL query.
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

EXPECTED = str((17 + 25) + (36 + 53))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--timeout', type=int, default=420)
    args = parser.parse_args()
    base = f'http://127.0.0.1:{args.port}'
    token = os.environ['WORKBENCH_VERIFY_TOKEN']
    workspace = Path(__file__).resolve().parents[2] / '.runtime' / 'mcp-acceptance'
    workspace.mkdir(parents=True, exist_ok=True)

    def api(path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            base + path, data=data,
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode())

    def runtime(slot):
        return {'slot': slot, 'harness_id': 'codex_cli',
                'route': {'kind': 'ccswitch', 'auth_mode': 'ccswitch'},
                'model_config': {'model': 'gpt-6.2-sol', 'reasoning_effort': 'medium'},
                'permission_preset': 'on-request', 'persona': ''}

    created = api('/api/sessions', {
        'workspace': str(workspace),
        'task': ('最终答案需要两个数之和。请把两个独立计算分别分派给唯一直接下级：'
                 '子任务 T1 计算 17+25，子任务 T2 计算 36+53。'
                 '两个子任务相互独立，可同一批分派。拿到两个结果后相加，最终正文直接给出总和数字。'),
        'level': 'L1', 'topology': '2-agent', 'high_order_mode': 'hierarchical_gate',
        'mcp_delegation': True,
        'runtimes': [runtime('Top'), runtime('Low')],
    })
    session_id = created['session_id']
    print('SESSION', session_id)
    deadline = time.time() + args.timeout
    snapshot = {}
    while time.time() < deadline:
        snapshot = api(f'/api/sessions/{session_id}')
        pending = snapshot.get('pending') or []
        if pending:
            print('PENDING_DECISION', [(item.get('kind'), item.get('name')) for item in pending])
        if not snapshot.get('active'):
            break
        time.sleep(3)
    events = snapshot.get('events') or []
    print('STATE', snapshot.get('state'), 'ERROR', snapshot.get('error') or '-')
    print('EVENT_COUNTS', json.dumps({kind: sum(1 for e in events if e['kind'] == kind)
                                      for kind in sorted({e['kind'] for e in events})}))
    tool_types = sorted({str(e['payload'].get('type')) for e in events
                         if e['kind'] == 'tool_call' and e['payload'].get('type')})
    print('TOOL_TYPES', tool_types)
    workers = sorted({e['payload']['worker_id'] for e in events if e['payload'].get('worker_id')})
    print('WORKERS', workers)
    mcp_marks = [e['payload'].get('text') for e in events
                 if e['kind'] == 'thought' and e['payload'].get('mcp_delegation')]
    print('MCP_DISPATCH_EVENTS', mcp_marks)
    finals = [e for e in events if e['kind'] == 'message' and e['payload'].get('final')
              and e['slot'] == 'Top']
    final_text = finals[-1]['payload'].get('text', '') if finals else ''
    print('FINAL_TEXT', final_text[:600])
    low_calls = sum(1 for e in events if e['kind'] == 'message' and e['payload'].get('worker_id'))
    checks = {
        'done': snapshot.get('state') == 'DONE',
        'expected_sum': EXPECTED in final_text,
        'low_workers_executed': len(workers) >= 2,
        'mcp_dispatch_marked': len(mcp_marks) >= 2,
        'low_results_returned': low_calls >= 2,
    }
    print('CHECKS', json.dumps(checks))
    sys.exit(0 if all(checks.values()) else 1)


if __name__ == '__main__':
    main()
