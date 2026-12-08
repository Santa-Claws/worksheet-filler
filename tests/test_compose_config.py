from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _env_keys(path: Path) -> set[str]:
    return {
        line.split("=", 1)[0]
        for line in path.read_text().splitlines()
        if line and not line.startswith("#") and "=" in line
    }


def test_compose_security_defaults_are_documented_and_not_public() -> None:
    env_keys = _env_keys(ROOT / ".env.example")
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())

    required = {
        "APP_BIND_IP", "APP_PORT", "ADMIN_PASSWORD_SECRET_FILE", "OCR_ENABLED", "OCR_LANGUAGES",
        "VISION_ENABLED", "VISION_API_KEY_SECRET_FILE", "LLM_API_KEY_SECRET_FILE", "TYPING_MODE",
        "TYPING_DELAY_MS_MIN", "TYPING_DELAY_MS_MAX", "TYPING_TYPO_RATE",
    }
    assert required <= env_keys
    assert "VISION_ENABLED=false" in (ROOT / ".env.example").read_text()
    assert compose["services"]["api"]["ports"] == ["${APP_BIND_IP:-127.0.0.1}:${APP_PORT:-8080}:8080"]
    assert "ports" not in compose["services"]["writer"]
    assert compose["services"]["api"]["environment"]["ADMIN_PASSWORD_FILE"] == "/run/secrets/admin_password"
    assert compose["secrets"]["admin_password"]["file"].startswith("${ADMIN_PASSWORD_SECRET_FILE")


def test_writer_raw_debug_ports_are_loopback_only() -> None:
    entrypoint = (ROOT / "services/writer/entrypoint.sh").read_text()
    assert "x11vnc -localhost" in entrypoint
    assert "websockify --web=/usr/share/novnc 127.0.0.1:6080 localhost:5900" in entrypoint


def test_makefile_offers_reproducible_local_checks() -> None:
    makefile = (ROOT / "Makefile").read_text()
    for target in ("test:", "lint:", "compose-config:", "fixture:"):
        assert target in makefile
    assert "services/writer/src/browser-controller.js" in makefile
    assert (ROOT / "secrets" / ".gitkeep").is_file()
    assert "e2e-google-docs:" in makefile
    assert "e2e-google-docs-api:" in makefile


def test_writer_runtime_keeps_its_control_surfaces_on_loopback() -> None:
    entrypoint = (ROOT / "services" / "writer" / "entrypoint.sh").read_text()

    assert "websockify --web=/usr/share/novnc 127.0.0.1:6080 localhost:5900" in entrypoint
    # Restricted containers can deny user namespaces, so Chromium cannot use its normal
    # sandbox. The writer is instead isolated as a non-login user with only local
    # control ports and a private writable profile directory.
    assert "--no-sandbox" in entrypoint
    assert "--remote-debugging-address=127.0.0.1" in entrypoint


def test_writer_code_updates_do_not_require_restarting_the_signed_in_browser() -> None:
    entrypoint = (ROOT / "services/writer/entrypoint.sh").read_text()
    assert "exec node --watch src/server.js" in entrypoint
