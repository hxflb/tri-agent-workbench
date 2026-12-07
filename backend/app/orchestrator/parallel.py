"""Parallel Low worker dispatch (README §2.9).

The parent slot (Mid in 3-Agent, Top in 2-Agent) splits independent subtasks onto
N Low workers. Each worker gets its OWN adapter instance so native sessions,
permission presets and subprocess trees stay isolated and independently
abortable. One worker's failure never aborts or retries the others.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..adapters.base import AgentAdapter, AuthProfile, EventKind, ModelConfig
from ..attachments import prepare_turn


@dataclass
class WorkerTask:
    worker_id: str
    prompt: str
    context: dict = field(default_factory=dict)
    model_config: Optional[ModelConfig] = None
    permission_mode: str = ''
    session_ref: Optional[str] = None
    attachments: tuple = ()


@dataclass
class WorkerResult:
    worker_id: str
    text: str = ''
    usages: list = field(default_factory=list)
    error: Optional[str] = None

    @property
    def ok(self):
        return self.error is None


async def _run_worker(adapter: AgentAdapter, task: WorkerTask, profile, on_event) -> WorkerResult:
    result = WorkerResult(task.worker_id)
    prompt, attachments = prepare_turn(task.prompt, task.attachments, adapter)
    context = dict(task.context)
    context['attachment_dirs'] = tuple(dict.fromkeys(item.path.parent for item in task.attachments))
    if task.attachments:
        context['text_only'] = False
    async for event in adapter.stream_turn(
            prompt, context=context, model_config=task.model_config,
            permission_mode=task.permission_mode, session_ref=task.session_ref, profile=profile,
            attachments=attachments):
        if on_event:
            on_event(task.worker_id, event)
        if event.kind == EventKind.MESSAGE:
            if not event.payload.get('delta'):
                result.text = event.payload.get('text', '')
        elif event.kind == EventKind.USAGE:
            result.usages.append(event.payload)
        elif event.kind == EventKind.ERROR:
            result.error = event.payload.get('text', 'error')
    return result


async def dispatch_parallel(adapter_factory: Callable[[str], AgentAdapter], tasks,
                            *, profile: Optional[AuthProfile] = None, on_event=None) -> dict:
    """Run independent subtasks concurrently. Returns {worker_id: WorkerResult}."""
    adapters = {}

    async def run(task):
        adapter = adapter_factory(task.worker_id)
        adapters[task.worker_id] = adapter
        try:
            return await _run_worker(adapter, task, profile, on_event)
        except Exception as error:  # isolate: never let one worker kill the gather
            return WorkerResult(task.worker_id, error=str(error))

    results = await asyncio.gather(*(run(t) for t in tasks))
    return {r.worker_id: r for r in results}


def abort_all(adapters) -> None:
    for adapter in adapters.values():
        try:
            adapter.abort()
        except Exception:
            pass
