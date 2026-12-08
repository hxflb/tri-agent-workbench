"""Workbench delegation MCP server (stdio, newline-delimited JSON-RPC).

A parent Harness (Codex CLI) launches this process as an MCP server. It is a
thin proxy: every delegate_task call is forwarded to the workbench core over
loopback HTTP, so scheduling, guardrails, permissions, usage accounting and
aborts all stay in the core (README §2). No third-party dependencies.

Configuration arrives via environment variables:
  WORKBENCH_MCP_URL      loopback /internal/delegate endpoint (required)
  WORKBENCH_MCP_TOKEN    API bearer token (forwarded by the parent Harness)
  WORKBENCH_MCP_SESSION  workbench session id
  WORKBENCH_MCP_SLOT     caller slot (Top or Mid)
Only JSON-RPC may be written to stdout; diagnostics belong on stderr.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.request

TOOL_NAME = 'delegate_task'
REVIEW_TOOL_NAME = 'review_task'
TOOL = {
    'name': TOOL_NAME,
    'description': ('选择下级执行一个独立子任务，并由当前调用方审批结果。'
                    '相互独立的子任务可以并行多次调用；有依赖的任务等结果返回后再调用。'),
    'inputSchema': {
        'type': 'object',
        'properties': {
            'id': {'type': 'string', 'description': '本次分派内唯一的子任务标识，如 T1'},
            'target_slot': {'type': 'string', 'enum': ['Mid', 'Low'], 'description': '选择当前启用的下级；省略时选最近下级'},
            'prompt': {'type': 'string', 'description': '具体、独立、可验收的子任务说明'},
        },
        'required': ['id', 'prompt'],
    },
}
REVIEW_TOOL = {
    'name': REVIEW_TOOL_NAME,
    'description': '由直接上级提交审批结论与评价。changes_requested 自动重做；要终止本轮且不重试时使用 terminated，在 evaluation 中说明原因。',
    'inputSchema': {
        'type': 'object',
        'properties': {
            'review_id': {'type': 'string', 'description': 'delegate_task 返回的 review_id'},
            'verdict': {'type': 'string', 'enum': ['approved', 'changes_requested', 'terminated']},
            'evaluation': {'type': 'string', 'maxLength': 8000, 'description': '验收依据或需要修改的事项'},
        },
        'required': ['review_id', 'verdict', 'evaluation'],
    },
}


def _post(url, token, payload):
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'})
    with urllib.request.urlopen(request, timeout=3600) as response:
        return json.loads(response.read().decode('utf-8'))


def _debug(record):
    """Optional local diagnostics; never logs the token or prompt content."""
    path = os.environ.get('WORKBENCH_MCP_DEBUG_LOG', '')
    if not path:
        return
    try:
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        pass


class DelegationServer:
    def __init__(self, env=None, post=None):
        env = env if env is not None else os.environ
        self.url = env.get('WORKBENCH_MCP_URL', '')
        self.token = env.get('WORKBENCH_MCP_TOKEN', '')
        self.session = env.get('WORKBENCH_MCP_SESSION', '')
        self.slot = env.get('WORKBENCH_MCP_SLOT', '')
        self.scope = env.get('WORKBENCH_MCP_SCOPE', '')
        self._post = post or _post
        _debug({'kind': 'start', 'url_set': bool(self.url), 'session': self.session,
                'slot': self.slot, 'token_present': bool(self.token)})

    def _delegate(self, arguments):
        task_id = str(arguments.get('id') or '').strip()
        prompt = str(arguments.get('prompt') or '').strip()
        if not task_id or not prompt:
            return {'id': task_id, 'status': 'error', 'error': 'id 和 prompt 不能为空。'}
        if not self.url:
            return {'id': task_id, 'status': 'error', 'error': '缺少 WORKBENCH_MCP_URL 配置。'}
        try:
            return self._post(self.url, self.token, {
                'session_id': self.session, 'caller': self.slot,
                **({'target_slot': arguments['target_slot']} if 'target_slot' in arguments else {}),
                'task_id': task_id, 'prompt': prompt, **({'review_scope': self.scope} if self.scope else {})})
        except Exception as error:
            _debug({'kind': 'http_error', 'task_id': task_id, 'error': str(error)[:300]})
            return {'id': task_id, 'status': 'error', 'error': f'中枢分派请求失败：{error}'}

    def handle(self, message):
        method = message.get('method')
        if method == 'initialize':
            requested = (message.get('params') or {}).get('protocolVersion')
            return {'protocolVersion': requested or '2024-11-05',
                    'capabilities': {'tools': {}},
                    'serverInfo': {'name': 'tri-agent-workbench', 'version': '1.0'}}
        if method == 'ping':
            return {}
        if method == 'tools/list':
            return {'tools': [TOOL, REVIEW_TOOL]}
        if method == 'tools/call':
            params = message.get('params') or {}
            arguments = params.get('arguments') or {}
            if params.get('name') == TOOL_NAME:
                result = self._delegate(arguments)
                _debug({'kind': 'delegate', 'task_id': result.get('id'), 'status': result.get('status')})
            elif params.get('name') == REVIEW_TOOL_NAME:
                try:
                    result = self._post(self.url, self.token, {
                        'session_id': self.session, 'caller': self.slot, 'operation': 'review',
                        'review_scope': self.scope,
                        **{key: arguments.get(key) for key in REVIEW_TOOL['inputSchema']['required']},
                    })
                except Exception as error:
                    result = {'status': 'error', 'error': f'中枢审批请求失败：{error}'}
            else:
                raise ValueError(f'未知工具：{params.get("name")}')
            return {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                    'isError': result.get('status') != 'done'}
        raise ValueError(f'不支持的方法：{method}')

    def response(self, message):
        """JSON-RPC response dict, or None for notifications."""
        if 'id' not in message:
            return None
        try:
            return {'jsonrpc': '2.0', 'id': message['id'], 'result': self.handle(message)}
        except Exception as error:
            return {'jsonrpc': '2.0', 'id': message['id'],
                    'error': {'code': -32602, 'message': str(error)}}


def main():
    server = DelegationServer()
    lock = threading.Lock()
    workers = []

    def emit(message):
        if message is None:
            return
        with lock:
            sys.stdout.write(json.dumps(message, ensure_ascii=False) + '\n')
            sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if message.get('method') == 'tools/call':
            # Parallel tool calls each wait on their own subtask in a thread.
            thread = threading.Thread(target=lambda m=message: emit(server.response(m)), daemon=True)
            thread.start()
            workers.append(thread)
        else:
            emit(server.response(message))
    # A closed stdin must not discard in-flight tool responses.
    for thread in workers:
        thread.join()


if __name__ == '__main__':
    main()
