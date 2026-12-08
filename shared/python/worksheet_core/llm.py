from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


class ProviderError(RuntimeError):
    """A sanitized provider error safe to show in the dashboard."""


@dataclass(frozen=True)
class ProviderConfig:
    provider: str
    base_url: str
    model: str
    api_key: str
    temperature: float = 0.2
    timeout_seconds: float = 120.0
    max_tokens: int = 2048


class ChatProvider:
    def __init__(self, config: ProviderConfig, *, transport: httpx.BaseTransport | None = None) -> None:
        if not config.base_url.rstrip("/").endswith("/v1"):
            raise ProviderError("provider base URL must end in /v1")
        self.config = config
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        self.client = httpx.Client(
            base_url=config.base_url.rstrip("/"),
            headers=headers,
            timeout=config.timeout_seconds,
            transport=transport,
        )

    def complete_json(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "response_format": {"type": "json_object"},
        }
        try:
            response = self.client.post("/chat/completions", json=payload)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise ProviderError("provider did not return valid JSON") from exc
        if not isinstance(parsed, dict):
            raise ProviderError("provider did not return a JSON object")
        return parsed


@dataclass(frozen=True)
class CodexCliConfig:
    command: str
    codex_home: str
    working_dir: str
    model: str
    timeout_seconds: float = 300.0


class CodexCliProvider:
    """Use an isolated Codex CLI OAuth login as a JSON completion provider."""

    def __init__(self, config: CodexCliConfig) -> None:
        self.config = config

    def complete_json(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        codex_home = Path(self.config.codex_home)
        working_dir = Path(self.config.working_dir)
        codex_home.mkdir(parents=True, exist_ok=True)
        working_dir.mkdir(parents=True, exist_ok=True)
        prompt = (
            "Return only a JSON object that satisfies the requested task. "
            "Do not run shell commands or inspect files.\n\n"
            + json.dumps(messages)
        )
        try:
            with tempfile.TemporaryDirectory(prefix="worksheet-codex-") as directory:
                output_path = Path(directory) / "response.json"
                command = [
                    self.config.command,
                    "exec",
                    "--ephemeral",
                    "--ignore-user-config",
                    "--ignore-rules",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only",
                    "-C",
                    str(working_dir),
                ]
                if self.config.model:
                    command.extend(["-m", self.config.model])
                command.extend([
                    "-o",
                    str(output_path),
                    "-",  # Read stdin: real worksheets can exceed OS per-argument limits.
                ])
                result = subprocess.run(
                    command,
                    input=prompt,
                    cwd=working_dir,
                    env={
                        "CODEX_HOME": str(codex_home),
                        "HOME": str(codex_home),
                        "PATH": os.environ.get("PATH", ""),
                    },
                    capture_output=True,
                    text=True,
                    timeout=self.config.timeout_seconds,
                    check=False,
                )
                if result.returncode != 0 or not output_path.exists():
                    raise ProviderError("Codex CLI subscription provider failed")
                parsed = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            raise ProviderError("Codex CLI subscription provider failed") from exc
        if not isinstance(parsed, dict):
            raise ProviderError("Codex CLI did not return a JSON object")
        return parsed


def configured_provider_from_environment() -> ChatProvider | CodexCliProvider | None:
    """Build the optional OpenAI-compatible provider from the shared worker/API environment."""
    provider_name = os.getenv("LLM_PROVIDER", "openai-compatible").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if provider_name == "codex-cli":
        return CodexCliProvider(CodexCliConfig(
            command=os.getenv("LLM_CODEX_COMMAND", "codex"),
            codex_home=os.getenv("LLM_CODEX_HOME", "/var/lib/worksheet-codex"),
            working_dir=os.getenv("LLM_CODEX_WORKING_DIR", "/var/lib/worksheet-codex/workspace"),
            model=model,
            timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "300")),
        ))
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    if not base_url or not model or model == "replace-me":
        return None
    key = os.getenv("LLM_API_KEY", "")
    key_file = os.getenv("LLM_API_KEY_FILE")
    if key_file:
        try:
            key = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return None
    try:
        return ChatProvider(ProviderConfig(
            provider=provider_name,
            base_url=base_url,
            model=model,
            api_key=key,
            temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
            timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "120")),
        ))
    except (ProviderError, ValueError):
        return None
