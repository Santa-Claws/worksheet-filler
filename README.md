# Worksheet Filler

Self-hosted, single-user worksheet automation with reviewed text answers and a server-side Google Docs browser. The internal application/package name is **Worksheet Automation**.

**Start with [TECHNICAL.md](TECHNICAL.md) for the implementation and review guide.** See [docs/google-docs-e2e.md](docs/google-docs-e2e.md) for opt-in live testing.

## Workflow

1. **Open browser** and sign in to Google in the protected remote-browser view.
2. **Confirm current Google Doc** to capture a read-only source snapshot and queue analysis.
3. **Generate drafts** using document text and your configured model provider.
4. **Review and approve** the editable answers explicitly.
5. **Apply answers**. Read-only preflight checks the target, source snapshot, markers, and typing settings before automatic replacement.

Advanced mode contains DOCX upload/export, raw target URLs, typing controls, and the manual focused-location fallback.

### What is supported

- FastAPI dashboard/API, SQLite WAL job metadata, and a leased Python operation queue for analysis, generation, and DOCX export.
- Canonical `[Answer Here]` markers, paragraph/table reading order, and conservative classification of blank table cells and image requests.
- Codex CLI and configurable JSON/chat-model providers. Large CLI prompts travel over stdin, not command arguments.
- Exact Google TXT source baselines paired with DOCX snapshots. Each replacement is checked against the entire expected exported text.
- Instant or character-by-character CDP typing, with no generated typos in the writer path.
- Read-only inspection of existing DOCX images, optional local OCR, and media-preserving DOCX export. Image/drawing/photo requests are never generated or filled.

## Local development

Prerequisites: Python 3.11+ compatible with the pinned dependencies, Node.js 18+ (Node.js 22 recommended for development), npm, and Make.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
npm ci --prefix services/writer --ignore-scripts
make test
make lint
make compose-config
```

Unit tests create synthetic documents in temporary directories. No real worksheets, committed DOCX fixtures, Google login, or model credentials are required for these checks.

To start the local dashboard/API:

```sh
mkdir -p runtime
umask 077
python3 -c "import getpass,pathlib; pathlib.Path('runtime/admin_password').write_text(getpass.getpass('Dashboard password: '))"
APP_DATA_DIR=./runtime ADMIN_PASSWORD_FILE=./runtime/admin_password \
  PYTHONPATH=shared/python:services/api \
  .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080
```

In another terminal, start the operation worker with the same application-data directory and your chosen provider configuration:

```sh
APP_DATA_DIR=./runtime PYTHONPATH=shared/python:services/worker \
  .venv/bin/python -m app.main
```

Visit `http://127.0.0.1:8080/`. Generation needs an explicitly configured provider; browser writing additionally needs the private Chromium/writer/VNC stack described in the technical guide.

## Deployment and credentials

- `.env.example` contains configuration names and placeholders, not credentials. Copy it to an ignored `.env` only for a private deployment.
- Keep dashboard passwords, API keys, browser profiles, Codex credentials, source documents, and SQLite databases outside Git.
- Bind the dashboard to loopback or a trusted private interface. Use an authenticated HTTPS reverse proxy or SSH tunnel for remote access. The application is **not hardened for direct public-Internet exposure**.
- CDP, VNC, noVNC, and writer-control endpoints must remain private. They provide powerful access to an authenticated browser.
- `compose.yaml` is a deployment scaffold, not a verified one-command Google Docs setup. The API's default writer/noVNC URLs and the writer's loopback binds assume same-host operation; isolated Compose services require deliberate private networking/proxy configuration. Do not solve connectivity by publishing raw browser-control ports.
- See [docs/setup-proxmox.md](docs/setup-proxmox.md) and the illustrative systemd writer unit under `deploy/`.

## Known limitations — important before review or use

- Automatic Google Docs placement supports exact `[Answer Here]` markers, not arbitrary blank boxes. Unanchored table cells require manual mapping.
- Google Docs is a changing canvas-based UI. Its selectors and keyboard behavior are not a stable API; English Find controls are currently assumed.
- Google sign-in is interactive in the server browser. This is not a cookie-import, CAPTCHA-bypass, or automated MFA system.
- Writes are **fail-stop, not transactional**. An interrupted operation can leave a correctly filled prefix or an uncertain edit. Never blindly replay the full batch. There is no complete automatic durable checkpoint/resume workflow yet.
- Google TXT export is an external dependency. Intermittent verification-export failures have occurred; not every historical upstream cause was recoverable. The current implementation retries HTTP 429 with bounded backoff, but does not generally retry network/5xx failures.
- OCR is disabled by default. Unreadable or image-only evidence must not be presented as analysed when OCR is unavailable. Vision configuration fields are not proof of an implemented vision pipeline.
- The writer entrypoint uses Chromium `--no-sandbox` for restricted environments. Treat deployment isolation, the service account, and private control ports as essential—not equivalent to a normal Chromium sandbox.
- `node --watch` reloads the writer without intentionally restarting Chromium, but deployments during a write can interrupt it. Full writer-service restarts can also require Google sign-in again.

## Verification and review

The release preparation passed **91 Python tests** and **53 Node writer tests**, plus `make lint`. Live acceptance has also covered contextual questions, Unicode/multiline answers, repeated markers, deliberately stale Find positions, multi-page synthetic documents, and an operator-authorized field worksheet with independent full-text and embedded-media checks. These tests do not guarantee every Google Docs layout or future UI revision.

For another reviewing agent, provide the repository URL and ask it to read `TECHNICAL.md`, run the local checks, and focus on the safety/limitations checklist there. Do not provide runtime credentials or real worksheets as review fixtures.

See [SECURITY.md](SECURITY.md) for private-data and deployment boundaries. Third-party typing-code attribution is retained in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
