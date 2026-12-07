import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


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
    home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex')
    try:
        cfg = tomllib.loads((home / 'config.toml').read_text('utf-8-sig'))
        provider = cfg['model_provider']
        spec = cfg['model_providers'][provider]
        model = cfg['model']
        base = spec['base_url'].rstrip('/')
        url = urlsplit(base)
        wire = spec.get('wire_api', 'responses')
        if not (url.scheme == 'https' or url.scheme == 'http' and url.hostname in ('localhost','127.0.0.1','::1')):
            raise ValueError
        if not url.hostname or url.username is not None or url.query or url.fragment or not isinstance(model, str) or not model or wire not in ('responses','chat'):
            raise ValueError
        if any(spec.get(name) for name in ('http_headers','env_http_headers','query_params','auth')):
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
