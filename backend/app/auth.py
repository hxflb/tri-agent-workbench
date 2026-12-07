"""Unified auth layer (README §3.6): account / api_key / ccswitch.

account    -> rely on the CLI's own login state; no secret is stored.
api_key    -> explicit secret for this process, or the DPAPI CredentialStore.
ccswitch   -> re-read the live CC Switch route on every resolution so switching
              providers takes effect without restarting the workbench.
"""
from __future__ import annotations

import os
from pathlib import Path

from .adapters.base import AuthMode, AuthProfile
from .security import CredentialStore, read_route


class AuthManager:
    def __init__(self, store_root=None, route_reader=read_route):
        root = store_root or (Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'TriAgentWorkbench')
        Path(root).mkdir(parents=True, exist_ok=True)
        self.store = CredentialStore(root)
        self._stores = {(root, 'openai'): self.store}
        self._route_reader = route_reader

    def _store(self, credential_ref='openai'):
        root = self.store.path.parent
        key = (root, credential_ref)
        if key not in self._stores:
            self._stores[key] = CredentialStore(root, credential_ref)
        return self._stores[key]

    def save_key(self, key, credential_ref='openai'):
        self._store(credential_ref).save(key)

    def clear_key(self, credential_ref='openai'):
        self._store(credential_ref).save('')

    def stored_key(self, credential_ref='openai'):
        return self._store(credential_ref).load()

    def resolve(self, provider_id, mode=AuthMode.ACCOUNT, *, secret=None, options=None):
        options = dict(options or {})
        if mode == AuthMode.ACCOUNT:
            return AuthProfile(provider_id, auth_mode=mode, options=options)
        if mode == AuthMode.API_KEY:
            key = secret or self._store(options.get('credential_ref', 'openai')).load()
            if not key:
                raise ValueError('未保存 API Key；请先登录或粘贴密钥。')
            return AuthProfile(provider_id, auth_mode=mode, secret=key, options=options)
        if mode == AuthMode.CCSWITCH:
            route = self._route_reader()
            options.update({'base_url': route.base, 'model': route.model, 'wire': route.wire,
                            'route_stamp': route.stamp, 'route_label': route.label})
            return AuthProfile(provider_id, auth_mode=mode, secret=route.key, options=options)
        raise ValueError(f'未知认证模式：{mode}')
