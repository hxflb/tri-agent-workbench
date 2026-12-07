"""Credential storage + CC Switch route discovery for the Phase 1 backend.

Mirrors the validated MVP helpers (developer/prototype/credentials.py and cc_route.py) so the
backend is self-contained; the Tkinter MVP keeps its own copies. Secrets are
protected with user-scoped Windows DPAPI and never appear in logs or reprs.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import tomllib
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


class _Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]


def _transform(data, *, protect):
    crypto = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    operation = crypto.CryptProtectData if protect else crypto.CryptUnprotectData
    operation.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.addressof(buffer))
    result = _Blob()
    try:
        if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise OSError('Windows 无法保护或读取此凭据。')
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buffer, 0, len(buffer))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            kernel.LocalFree(result.data)


class CredentialStore:
    """User-scoped DPAPI storage. An empty record means explicit sign-out."""

    def __init__(self, root, name='openai'):
        import re
        if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', name):
            raise ValueError('凭据名称只能包含字母、数字、点、下划线和连字符。')
        self.path = Path(root) / f'{name}.dpapi'

    def load(self):
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return None
        return _transform(data, protect=False).decode('ascii') if data else ''

    def save(self, key):
        data = _transform(key.encode('ascii'), protect=True) if key else b''
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as temp:
            name = Path(temp.name)
        try:
            name.write_bytes(data)
            os.replace(name, self.path)
        finally:
            name.unlink(missing_ok=True)


@dataclass(frozen=True)
class Route:
    provider: str
    base: str
    model: str
    wire: str
    key: str = field(repr=False)

    @property
    def stamp(self):
        return hashlib.sha256(json.dumps([self.provider, self.base, self.model, self.wire]).encode()).hexdigest()

    @property
    def label(self):
        return f'{urlsplit(self.base).netloc} · {self.model} · {self.wire}'


def read_route():
    """Read the live CC Switch Codex route; callers re-read per turn (§3.6)."""
    home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex')
    try:
        cfg = tomllib.loads((home / 'config.toml').read_text('utf-8-sig'))
        provider = cfg['model_provider']
        spec = cfg['model_providers'][provider]
        model = cfg['model']
        base = spec['base_url'].rstrip('/')
        url = urlsplit(base)
        wire = spec.get('wire_api', 'responses')
        if not (url.scheme == 'https' or url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')):
            raise ValueError
        if not url.hostname or url.username is not None or url.query or url.fragment or not isinstance(model, str) or not model or wire not in ('responses', 'chat'):
            raise ValueError
        if any(spec.get(name) for name in ('http_headers', 'env_http_headers', 'query_params', 'auth')):
            raise ValueError
        if spec.get('env_key'):
            key = os.getenv(spec['env_key'])
        elif spec.get('experimental_bearer_token'):
            key = spec['experimental_bearer_token']
        else:
            auth = json.loads((home / 'auth.json').read_text('utf-8-sig'))
            key = auth.get('OPENAI_API_KEY') if auth.get('auth_mode') in (None, 'apikey') else None
        if not isinstance(key, str) or not key or not key.isascii() or any(not 33 <= ord(ch) <= 126 for ch in key):
            raise ValueError
        return Route(provider, base, model, wire, key)
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        raise ValueError('未找到可用的 Codex 中转配置。请在 CC Switch 的 Codex 页启用 API Key 供应商，检查端点、模型和密钥。') from None
