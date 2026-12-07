"""Per-provider usage normalization and aggregation (README §3.7).

Each adapter emits `usage` events in its own shape; this module normalizes them
into one aggregatable structure and accumulates per session/provider/slot/worker.
Missing values stay None -- we never invent token counts (Qoder reports credits,
Codex/OpenAI report tokens).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

FIELDS = ('input_tokens', 'output_tokens', 'cached_tokens', 'total_tokens', 'credits', 'cost_usd')


def usage_model_id(*values):
    return next((value.strip() for value in values if isinstance(value, str)
                 and value.strip() and value.strip().casefold() != 'auto'), '')


def usage_provider_id(provider_id, options):
    if provider_id == 'ccswitch' and options.get('route_label'):
        return f"CC Switch · {options['route_label']}"
    if provider_id in ('ccswitch', 'openai_compat', 'codex_cli', 'dsh', 'qoder'):
        try:
            hostname = urlsplit(options.get('base_url') or '').hostname
        except ValueError:
            hostname = None
        if hostname:
            return hostname
    return provider_id


def normalize_usage(payload) -> dict:
    payload = dict(payload or {})
    nested = payload.get('usage')
    if isinstance(nested, dict):
        merged = dict(nested)
        merged.update({k: v for k, v in payload.items() if k != 'usage'})
        payload = merged

    def pick(*names):
        for name in names:
            value = payload.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return value
        return None

    input_tokens = pick('input_tokens', 'prompt_tokens', 'inputTokens')
    output_tokens = pick('output_tokens', 'completion_tokens', 'outputTokens')
    total = pick('total_tokens', 'totalTokens')
    if total is None and input_tokens is not None and output_tokens is not None:
        total = input_tokens + output_tokens
    return {
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'cached_tokens': pick('cached_tokens', 'cached_input_tokens', 'cache_read_input_tokens', 'cachedInputTokens'),
        'total_tokens': total,
        'credits': pick('credits', 'total_credits'),
        'cost_usd': pick('cost_usd', 'total_cost_usd'),
    }


@dataclass
class UsageRecord:
    session_id: str
    provider_id: str
    slot: str = ''
    worker_id: str = ''
    harness_id: str = ''
    calls: int = 0
    values: dict = field(default_factory=lambda: {k: None for k in FIELDS})

    def add(self, normalized):
        self.calls += 1
        for key in FIELDS:
            value = normalized.get(key)
            if value is not None:
                self.values[key] = (self.values[key] or 0) + value

    def as_dict(self):
        return {'session_id': self.session_id, 'provider_id': self.provider_id,
                'slot': self.slot, 'worker_id': self.worker_id, 'harness_id': self.harness_id,
                'calls': self.calls, **self.values}


class UsageAccumulator:
    def __init__(self, records=()):
        self._records = {}
        for item in records:
            record = UsageRecord(
                item['session_id'], item['provider_id'], item.get('slot', ''),
                item.get('worker_id', ''), item.get('harness_id', ''), item.get('calls', 0),
                {key: item.get(key) for key in FIELDS})
            key = (record.session_id, record.provider_id, record.slot, record.worker_id, record.harness_id)
            self._records[key] = record

    def record(self, session_id, provider_id, payload, *, slot='', worker_id='', harness_id='') -> UsageRecord:
        key = (session_id, provider_id, slot, worker_id, harness_id)
        rec = self._records.get(key)
        if rec is None:
            rec = self._records[key] = UsageRecord(session_id, provider_id, slot, worker_id, harness_id)
        rec.add(normalize_usage(payload))
        return rec

    def records(self, session_id: Optional[str] = None):
        return [r.as_dict() for key, r in self._records.items()
                if session_id is None or key[0] == session_id]

    def totals(self, session_id: Optional[str] = None) -> dict:
        totals = {k: None for k in FIELDS}
        calls = 0
        for key, rec in self._records.items():
            if session_id is not None and key[0] != session_id:
                continue
            calls += rec.calls
            for name in FIELDS:
                value = rec.values.get(name)
                if value is not None:
                    totals[name] = (totals[name] or 0) + value
        totals['calls'] = calls
        return totals
