"""Unified AgentAdapter contract and stream event definitions (README §3.1).

Every provider (Antigravity, Codex, DSH, Qoder, OpenAI-compatible, ...) is exposed
to the orchestrator through this single contract so slots can be rebound without
touching the state machine. Adapters only produce events/text; they never decide
workflow, and local file writes stay behind the approval gate in the orchestrator.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Mapping, Optional


class AuthMode:
    ACCOUNT = 'account'
    API_KEY = 'api_key'
    CCSWITCH = 'ccswitch'


@dataclass(frozen=True)
class ProviderMetadata:
    provider_id: str
    display_name: str
    auth_modes: tuple = (AuthMode.ACCOUNT, AuthMode.API_KEY)
    models: tuple = ()
    reasoning_efforts: tuple = ('low', 'medium', 'high')
    default_reasoning_effort: str = 'medium'
    permission_modes: tuple = ()
    supports_images: bool = False
    supports_files: bool = False
    supports_file_references: bool = False
    supports_readonly_sandbox: bool = False
    supports_resume: bool = False


@dataclass(frozen=True)
class ModelConfig:
    model: str = 'auto'
    reasoning_effort: str = ''
    context_window: Optional[int] = None


@dataclass(frozen=True)
class AuthProfile:
    """Resolved credential/material for one configured provider (README §5.3).

    secret is never logged; for ccswitch mode it stays empty and the adapter reads
    the live relay config itself. Extra keys (base_url, wire_format, cli_path) go
    in options.
    """
    provider_id: str
    auth_mode: str = AuthMode.ACCOUNT
    secret: str = field(default='', repr=False)
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Status:
    ok: bool
    detail: str = ''
    version: str = ''


class EventKind:
    TURN_LIFECYCLE = 'turn_lifecycle'
    THOUGHT = 'thought'
    PROGRESS = 'progress'
    TOOL_CALL = 'tool_call'
    PERMISSION_REQUEST = 'permission_request'
    MESSAGE = 'message'
    NATIVE_SESSION_ID = 'native_session_id'
    USAGE = 'usage'
    ERROR = 'error'
    HANDOFF_PROMPT = 'handoff_prompt'


@dataclass(frozen=True)
class StreamEvent:
    kind: str
    payload: Mapping[str, Any] = field(default_factory=dict)

    @staticmethod
    def message(text):
        return StreamEvent(EventKind.MESSAGE, {'text': text, 'final': True})

    @staticmethod
    def error(text):
        return StreamEvent(EventKind.ERROR, {'text': text})


@dataclass(frozen=True)
class SlotBinding:
    slot: str  # 'Top' | 'Mid' | 'Low'
    provider_id: str
    model_config: ModelConfig = field(default_factory=ModelConfig)
    persona: str = ''
    permission_preset: str = ''
    harness_id: str = ''
    route_id: str = ''


class AgentAdapter:
    """Base class / protocol. Subclasses set metadata and implement the methods."""

    metadata: ProviderMetadata

    def check_health(self, profile: AuthProfile) -> Status:
        raise NotImplementedError

    def check_auth(self, profile: AuthProfile) -> Status:
        raise NotImplementedError

    def list_models(self, profile: AuthProfile) -> list:
        return list(self.metadata.models)

    async def stream_turn(self, prompt: str, *, context: Optional[Mapping] = None,
                          attachments: tuple = (), model_config: Optional[ModelConfig] = None,
                          permission_mode: str = '', session_ref: Optional[str] = None,
                          profile: Optional[AuthProfile] = None) -> AsyncIterator[StreamEvent]:
        raise NotImplementedError
        yield  # pragma: no cover - marks this as an async generator

    def abort(self) -> None:
        """Child-first, safe termination of the current inference/subprocess tree."""
        raise NotImplementedError
