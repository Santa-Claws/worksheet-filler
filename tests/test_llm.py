from __future__ import annotations

import json
import stat
from pathlib import Path

import httpx
import pytest

from worksheet_core.llm import (
    ChatProvider,
    CodexCliConfig,
    CodexCliProvider,
    ProviderConfig,
    ProviderError,
    configured_provider_from_environment,
)


def test_openai_compatible_provider_sends_model_and_parses_json_response() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("authorization")
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"answer":"direct"}'}}]})

    provider = ChatProvider(
        ProviderConfig("openrouter", "https://example.invalid/v1", "test-model", "secret"),
        transport=httpx.MockTransport(handler),
    )

    assert provider.complete_json([{"role": "user", "content": "question"}]) == {"answer": "direct"}
    assert captured["authorization"] == "Bearer secret"
    assert captured["payload"]["model"] == "test-model"


def test_local_provider_omits_authorization_header_without_an_api_key() -> None:
    captured: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    provider = ChatProvider(
        ProviderConfig("ollama", "http://ollama:11434/v1", "local", ""),
        transport=httpx.MockTransport(handler),
    )

    assert provider.complete_json([{"role": "user", "content": "question"}]) == {}
    assert captured["authorization"] is None


def test_provider_rejects_non_json_model_output() -> None:
    provider = ChatProvider(
        ProviderConfig("ollama", "http://ollama:11434/v1", "local", "ollama"),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})),
    )
    with pytest.raises(ProviderError, match="valid JSON"):
        provider.complete_json([{"role": "user", "content": "question"}])


def test_codex_cli_provider_returns_last_json_message_from_isolated_cli(tmp_path: Path) -> None:
    command = tmp_path / "codex"
    command.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, sys\n"
        "output = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "output.write_text('{\\\"answer\\\": \\\"from-codex\\\"}')\n",
        encoding="utf-8",
    )
    command.chmod(command.stat().st_mode | stat.S_IXUSR)
    provider = CodexCliProvider(CodexCliConfig(
        command=str(command),
        codex_home=str(tmp_path / "oauth"),
        working_dir=str(tmp_path / "workspace"),
        model="gpt-5.3-codex",
        timeout_seconds=5,
    ))

    assert provider.complete_json([{"role": "user", "content": "question"}]) == {"answer": "from-codex"}


def test_codex_cli_provider_uses_account_default_model_when_not_configured(tmp_path: Path) -> None:
    command = tmp_path / "codex"
    arguments = tmp_path / "arguments.json"
    command.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"pathlib.Path({str(arguments)!r}).write_text(json.dumps(sys.argv))\n"
        "output = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "output.write_text('{\\\"answer\\\": \\\"from-codex\\\"}')\n",
        encoding="utf-8",
    )
    command.chmod(command.stat().st_mode | stat.S_IXUSR)
    provider = CodexCliProvider(CodexCliConfig(
        command=str(command),
        codex_home=str(tmp_path / "oauth"),
        working_dir=str(tmp_path / "workspace"),
        model="",
        timeout_seconds=5,
    ))

    provider.complete_json([{"role": "user", "content": "question"}])

    assert "-m" not in json.loads(arguments.read_text(encoding="utf-8"))


def test_codex_cli_provider_does_not_apply_a_schema_to_arbitrary_worksheet_json(tmp_path: Path) -> None:
    command = tmp_path / "codex"
    command.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "assert '--output-schema' not in sys.argv\n"
        "output = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])\n"
        "output.write_text('{\\\"answer\\\": \\\"from-codex\\\"}')\n",
        encoding="utf-8",
    )
    command.chmod(command.stat().st_mode | stat.S_IXUSR)
    provider = CodexCliProvider(CodexCliConfig(
        command=str(command),
        codex_home=str(tmp_path / "oauth"),
        working_dir=str(tmp_path / "workspace"),
        model="",
        timeout_seconds=5,
    ))

    assert provider.complete_json([{"role": "user", "content": "question"}]) == {"answer": "from-codex"}


def test_configured_provider_builds_codex_cli_subscription_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "codex-cli")
    monkeypatch.setenv("LLM_MODEL", "gpt-5.3-codex")
    monkeypatch.setenv("LLM_CODEX_COMMAND", "/usr/local/bin/codex")
    monkeypatch.setenv("LLM_CODEX_HOME", "/var/lib/worksheet-codex")
    monkeypatch.setenv("LLM_CODEX_WORKING_DIR", "/var/lib/worksheet-codex/workspace")

    provider = configured_provider_from_environment()

    assert isinstance(provider, CodexCliProvider)
    assert provider.config.command == "/usr/local/bin/codex"
    assert provider.config.model == "gpt-5.3-codex"


def test_configured_codex_cli_provider_uses_subscription_default_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "codex-cli")
    monkeypatch.delenv("LLM_MODEL", raising=False)

    provider = configured_provider_from_environment()

    assert isinstance(provider, CodexCliProvider)
    assert provider.config.model == ""


def test_configured_provider_reads_worker_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "qwen3:8b")
    monkeypatch.delenv("LLM_API_KEY_FILE", raising=False)

    provider = configured_provider_from_environment()

    assert provider is not None
    assert provider.config.model == "qwen3:8b"
    assert provider.config.base_url == "http://ollama:11434/v1"
