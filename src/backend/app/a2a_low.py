"""Single-process, loopback-only A2A v0.3 message/send pilot for Low."""
import asyncio
from dataclasses import dataclass
from secrets import token_hex
import re

import httpx
from fastapi import Request

from .attachments import AttachmentError


PATH = '/internal/a2a/low'


@dataclass
class Grant:
    context: str
    prompt: str
    execute: object
    worker: asyncio.Task | None = None


class LocalLowAgent:
    def __init__(self, base_url, token, *, transport=None):
        if not re.fullmatch(r'http://127\.0\.0\.1:[0-9]+', base_url):
            raise ValueError('A2A pilot requires an IPv4 loopback URL')
        self.url = base_url + PATH
        self.token = token
        self.transport = transport
        self.pending = {}

    async def send(self, context, prompt, execute):
        message_id = token_hex(24)
        grant = Grant(context, prompt, execute)
        self.pending[message_id] = grant
        try:
            request = {'jsonrpc': '2.0', 'id': message_id, 'method': 'message/send', 'params': {
                'message': {'kind': 'message', 'role': 'user', 'messageId': message_id, 'contextId': context,
                            'parts': [{'kind': 'text', 'text': prompt}]}}}
            async with httpx.AsyncClient(transport=self.transport, trust_env=False,
                                         timeout=httpx.Timeout(10, read=None)) as client:
                response = await client.post(self.url, json=request, headers={'Authorization': 'Bearer ' + self.token})
                response.raise_for_status()
                reply = response.json()
            result = reply.get('result', {})
            if (reply.get('id') != message_id or reply.get('jsonrpc') != '2.0' or
                    result.get('role') != 'agent' or result.get('contextId') != context):
                raise ValueError('Invalid A2A Low response; no automatic retry')
            return result['parts'][0]['data']
        finally:
            self.pending.pop(message_id, None)
            if grant.worker and not grant.worker.done():
                grant.worker.cancel()
                await asyncio.gather(grant.worker, return_exceptions=True)

    def register(self, app, read_json):
        @app.post(PATH)
        async def receive(request: Request):
            try:
                body = await read_json(request)
            except (ValueError, AttachmentError):
                return self.error(None, -32700, 'Invalid JSON or request size')
            return await self.handle(body)

    @staticmethod
    def error(request_id, code, message):
        return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}

    async def handle(self, body):
        if not isinstance(body, dict) or body.get('jsonrpc') != '2.0' or 'id' not in body:
            return self.error(None, -32600, 'Invalid request')
        request_id = body['id']
        if body.get('method') != 'message/send':
            return self.error(request_id, -32601, 'Method not found')
        params = body.get('params')
        message = params.get('message') if isinstance(params, dict) else None
        if not isinstance(message, dict) or not isinstance(message.get('messageId'), str):
            return self.error(request_id, -32602, 'Invalid message')
        grant = self.pending.get(message['messageId'])
        if (not grant or grant.worker is not None or message.get('contextId') != grant.context or
                message.get('kind') != 'message' or message.get('role') != 'user' or
                message.get('parts') != [{'kind': 'text', 'text': grant.prompt}]):
            return self.error(request_id, -32602, 'No matching pending delegation')
        grant.worker = asyncio.create_task(grant.execute(message['parts'][0]['text']))
        result = await grant.worker
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {
            'kind': 'message', 'role': 'agent', 'messageId': token_hex(16), 'contextId': grant.context,
            'parts': [{'kind': 'data', 'data': result}]}}
