from .base import (AgentAdapter, AuthMode, AuthProfile, EventKind, ModelConfig,
                   ProviderMetadata, SlotBinding, Status, StreamEvent)
from .registry import ProviderRegistry, default_registry, register
from .qoder import QoderAdapter
from .codex_cli import CodexAdapter
from .dsh_cli import DshAdapter
from .openai_compat import OpenAICompatAdapter

__all__ = [
    'AgentAdapter', 'AuthMode', 'AuthProfile', 'EventKind', 'ModelConfig',
    'ProviderMetadata', 'SlotBinding', 'Status', 'StreamEvent',
    'ProviderRegistry', 'default_registry', 'register', 'QoderAdapter', 'CodexAdapter',
    'DshAdapter', 'OpenAICompatAdapter', 'build_registry',
]


def build_registry():
    registry = ProviderRegistry()
    registry.register(QoderAdapter())
    registry.register(CodexAdapter())
    registry.register(DshAdapter())
    registry.register(OpenAICompatAdapter())
    return registry
