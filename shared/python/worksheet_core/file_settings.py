"""Persist non-secret operator settings; preserve legacy LLM_* environments."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .file_jobs import atomic_write, canonical
from .llm import ChatProvider, ProviderConfig, configured_provider_from_environment


class Role(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Literal['inherit', 'openai-compatible', 'off'] = 'inherit'
    base_url: str = Field(default='', max_length=2048)
    model: str = Field(default='', max_length=200)
    api_key_file: str = Field(default='', max_length=1000)
    timeout_seconds: float = Field(default=120, ge=1, le=600, allow_inf_nan=False)
    max_output_tokens: int = Field(default=4096, ge=128, le=32768)

    @field_validator('base_url')
    @classmethod
    def endpoint(cls, value):
        if value:
            parsed = urlsplit(value)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.path.rstrip('/').endswith('/v1'):
                raise ValueError('INVALID_OPERATOR_ENDPOINT')
        return value


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reasoning: Role = Field(default_factory=Role)
    vision: Role = Field(default_factory=lambda: Role(provider='off'))
    vision_mode: Literal['off', 'auto', 'full'] = 'off'
    layout_engine: Literal['native'] = 'native'
    research_enabled: Literal[False] = False
    ocr_enabled: Literal[False] = False


def load_settings(root: Path) -> Settings:
    path = Path(root) / 'settings.json'
    if path.is_file():
        return Settings.model_validate_json(path.read_text())
    roles = {}
    for role in ('reasoning', 'vision'):
        prefix = role.upper()
        endpoint, model = os.getenv(prefix + '_BASE_URL', ''), os.getenv(prefix + '_MODEL', '')
        if endpoint and model:
            roles[role] = {'provider': 'openai-compatible', 'base_url': endpoint, 'model': model,
                           'api_key_file': os.getenv(prefix + '_API_KEY_FILE', '')}
    return Settings.model_validate({**roles, 'vision_mode': os.getenv('VISION_MODE', 'off')})


def save_settings(root: Path, settings: Settings):
    secret_root = Path(os.getenv('APP_SECRET_DIR', '/run/secrets')).resolve()
    for role in (settings.reasoning, settings.vision):
        if role.api_key_file and not Path(role.api_key_file).resolve().is_relative_to(secret_root):
            raise ValueError('SECRET_PATH_NOT_ALLOWED')
    atomic_write(Path(root) / 'settings.json', canonical(settings.model_dump()))


def role_provider(root: Path, role: str = 'reasoning', *, transport=None):
    if role not in {'reasoning', 'vision'}:
        raise ValueError('UNKNOWN_PROVIDER_ROLE')
    settings = load_settings(root)
    config = getattr(settings, role)
    if role == 'vision' and settings.vision_mode == 'off':
        return None
    if config.provider == 'off':
        return None
    if config.provider == 'inherit':
        if role == 'vision':
            return role_provider(root, 'reasoning', transport=transport)
        inherited = configured_provider_from_environment()
        # The old CLI is an agent with shell/read tools, not a tool-free
        # completion transport. Preserve it for legacy workflows only.
        return inherited if isinstance(inherited, ChatProvider) else None
    if not config.base_url or not config.model:
        return None
    try:
        key = Path(config.api_key_file).read_text().strip() if config.api_key_file else ''
    except OSError:
        return None
    return ChatProvider(ProviderConfig(provider=config.provider, base_url=config.base_url, model=config.model,
                                       api_key=key, timeout_seconds=config.timeout_seconds,
                                       max_tokens=config.max_output_tokens), transport=transport)


def public_settings(root: Path) -> dict:
    settings = load_settings(root)
    result = settings.model_dump()
    for role in ('reasoning', 'vision'):
        cfg = getattr(settings, role)
        key_file = cfg.api_key_file
        result[role]['key_configured'] = bool(key_file and Path(key_file).is_file())
        if role == 'reasoning' and cfg.provider == 'inherit':
            result[role]['legacy_provider'] = os.getenv('LLM_PROVIDER', '')
            result[role]['legacy_model'] = os.getenv('LLM_MODEL', '')
            result[role]['legacy_configured'] = bool(os.getenv('LLM_MODEL') and os.getenv('LLM_BASE_URL') and os.getenv('LLM_PROVIDER') != 'codex-cli')
            result[role]['legacy_cli_requires_http_migration'] = os.getenv('LLM_PROVIDER') == 'codex-cli'
    result['capabilities'] = {'browser_required': False, 'docx': True, 'pdf_forms': True,
                              'isolated_preview_tools': all(shutil.which(tool) for tool in ('soffice', 'bwrap', 'prlimit')),
                              'vision_reference_images': False, 'scan_understanding': False, 'research': False,
                              'ocr': False, 'docling': False, 'layout_engine': 'native'}
    result['limits'] = {name: int(os.getenv(name, str(default))) for name, default in
                        [('MAX_UPLOAD_BYTES', 52428800), ('MAX_JOB_FILES', 20), ('MAX_RENDER_PAGES', 200)]}
    return result
