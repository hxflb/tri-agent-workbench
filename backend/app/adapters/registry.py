"""Pluggable ProviderRegistry (README §3.1).

Adapters self-register by provider_id. Slots resolve a provider at runtime, so
rebinding a slot needs no orchestrator changes. Health is probed lazily and
failures mark only that provider unavailable without blocking others.
"""
from __future__ import annotations

from typing import Dict, Iterable, Optional

from .base import AgentAdapter, AuthProfile, Status


class ProviderRegistry:
    def __init__(self):
        self._adapters: Dict[str, AgentAdapter] = {}

    def register(self, adapter: AgentAdapter) -> AgentAdapter:
        provider_id = adapter.metadata.provider_id
        if not provider_id:
            raise ValueError('provider_id is required')
        if provider_id in self._adapters:
            raise ValueError(f'duplicate provider_id: {provider_id}')
        self._adapters[provider_id] = adapter
        return adapter

    def get(self, provider_id: str) -> AgentAdapter:
        try:
            return self._adapters[provider_id]
        except KeyError:
            raise KeyError(f'unknown provider: {provider_id}') from None

    def has(self, provider_id: str) -> bool:
        return provider_id in self._adapters

    def list(self) -> Iterable[AgentAdapter]:
        return list(self._adapters.values())

    def metadata(self):
        return [a.metadata for a in self._adapters.values()]

    def probe(self, profile: AuthProfile) -> Status:
        """check_health + check_auth, never raising; unavailable -> Status(ok=False)."""
        adapter = self.get(profile.provider_id)
        try:
            health = adapter.check_health(profile)
        except Exception as error:  # adapters must not break other slots
            return Status(False, f'health check failed: {error}')
        if not health.ok:
            return health
        try:
            return adapter.check_auth(profile)
        except Exception as error:
            return Status(False, f'auth check failed: {error}')


default_registry = ProviderRegistry()


def register(adapter: AgentAdapter) -> AgentAdapter:
    return default_registry.register(adapter)
