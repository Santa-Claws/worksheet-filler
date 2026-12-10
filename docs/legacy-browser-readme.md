> Historical browser workflow; the current default is [file-first](../README.md).

# Worksheet Filler

Self-hosted, single-user worksheet automation with reviewed text answers and a server-side Google Docs browser. The internal application/package name is **Worksheet Automation**.

**Start with [TECHNICAL.md](../TECHNICAL.md) for the implementation and review guide.** See [docs/google-docs-e2e.md](google-docs-e2e.md) for opt-in live testing.

## Workflow

1. **Open browser** and sign in to Google in the protected remote-browser view.
2. **Confirm current Google Doc** to capture a read-only source snapshot and queue analysis.
3. **Generate drafts** using document text and your configured model provider.
4. **Review and approve** the editable answers explicitly.
5. **Apply answers**. Read-only preflight checks the target, source snapshot, markers, and effective typing settings, then queues a durable writing operation. Watch verified progress, cancel, or explicitly reconcile a stopped operation. Closing the dashboard does not stop the worker.

Advanced mode contains DOCX upload/export, raw target URLs, typing controls, and the manual focused-location fallback.

### What is supported

- FastAPI dashboard/API, SQLite WAL metadata, and a renewing leased queue for analysis, generation, DOCX export, and per-answer-checkpointed browser writing.
- Canonical `[Answer Here]` markers, paragraph/table reading order, and conservative classification of blank table cells and image requests.
- Codex CLI and configurable JSON/chat-model providers. Large CLI prompts travel over stdin, not command arguments.
- Exact Google TXT source baselines paired with DOCX snapshots. Each replacement is checked against the entire expected exported text.
- Paced grapheme-safe CDP typing through the pinned portable Man-Typer engine; no generated typos/previews/substitutions. Instant mode is explicit, not the dashboard default. See [typing-engine.md](typing-engine.md).
- Independent browser/writer lifecycles, persistent private browser state, bounded reconnects, browser/authentication hints, and persistent explicit dashboard preferences.
- Read-only inspection of existing DOCX images, optional local OCR, and media-preserving DOCX export. Image/drawing/photo requests are never generated or filled.

## Local development

Prerequisites: Python 3.11+ compatible with the pinned dependencies, Node.js 18+ for writer/tests, npm, and Make. The supplied browser supervisor requires Node.js 22; use Node.js 22 for a complete deployment.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest PyYAML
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
- `compose.legacy-browser.yaml` shares the browser's network namespace so control ports stay loopback-only; only the dashboard is published. Docker build/runtime testing is still required before treating it as a turnkey deployment. Do not publish raw browser-control ports.
- See [docs/setup-proxmox.md](setup-proxmox.md) for migration from the combined service and independent systemd browser/writer units. Never launch two Chromium processes against the same profile.

## Known limitations — important before review or use

- Automatic Google Docs placement supports exact `[Answer Here]` markers, not arbitrary blank boxes. Unanchored table cells require manual mapping.
- Google Docs is a changing canvas-based UI. Its selectors and keyboard behavior are not a stable API; English Find controls are currently assumed.
- Google sign-in is interactive in the server browser. This is not a cookie-import, CAPTCHA-bypass, or automated MFA system.
- Writes are **fail-stop, not transactional**. Durable verified checkpoints and exact-state reconciliation prevent blind replay; partial/divergent text still requires restoration to a known boundary rather than guessed repair. Unsettled tasks retain the browser claim. See [durable-writing.md](durable-writing.md).
- Google TXT export remains an external dependency. Bounded HTTP 429/network/5xx retries do not guarantee availability; failed verification never becomes success.
- Google's smart quotes/capitalization/spelling/substitution settings can alter literal text independently of Man-Typer. Configure the dedicated automation account appropriately; the app does not silently change account-wide preferences. Smart punctuation mismatches stop unverified. Literal tabs additionally require paired DOCX verification because Google TXT exports them as spaces.
- OCR is disabled by default. Unreadable or image-only evidence must not be presented as analysed when OCR is unavailable. Vision configuration fields are not proof of an implemented vision pipeline.
- The writer entrypoint uses Chromium `--no-sandbox` for restricted environments. Treat deployment isolation, the service account, and private control ports as essential—not equivalent to a normal Chromium sandbox.
- Writer restarts no longer intentionally restart Chromium under the separated deployment. Updates during a write may still interrupt the active answer; recovery inspects actual state. Google may expire a persisted login independently. Do not infer reboot/session guarantees from local tests.

## Verification and review

See [the refinement report](refinement-report.md) for current commands, actual test results, live acceptance evidence and unverified scenarios. The original public baseline passed 91 Python and 53 Node tests; those historical counts are not the current suite or evidence of complete new-architecture cloud acceptance. No test guarantees every Google Docs layout or future UI revision.

For another reviewing agent, provide the repository URL and ask it to read `TECHNICAL.md`, run the local checks, and focus on the safety/limitations checklist there. Do not provide runtime credentials or real worksheets as review fixtures.

See [SECURITY.md](../SECURITY.md) for private-data and deployment boundaries. Third-party typing-code attribution is retained in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).