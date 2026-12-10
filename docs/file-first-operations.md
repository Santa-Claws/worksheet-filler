# File-first installation, operations and limits

## Supported release scope

The default application is now a **file-first, single-administrator document service**. It needs Python, SQLite and an operator-selected OpenAI-compatible completion endpoint. Node, Chromium, Google and a browser profile are not needed. Native DOCX editing works without LibreOffice; PDF previews additionally require an isolated renderer.

Supported:
- Jobs containing up to 20 files / 50 MiB each by default; explicit target/reference/data/unknown roles, immutable original bytes, persisted instructions.
- DOCX body paragraphs and tables in XML reading order, including nested tables and physical merged-cell deduplication. Repeated/split-run markers, contextual empty cells, a blank paragraph after a question, and inline runs of 3+ underscores. Underscore replacement deliberately removes **only the approved underscore range**, preserving surrounding text and styling.
- Conservative classifications, target-review corrections, batched reasoning over bounded reference excerpts with source locations, strict target IDs/evidence IDs, editable immutable plan revisions, digest approval and cancellation.
- Deterministic DOCX edits with re-opened text-placement checks, table/merge/section geometry checks, media hashes and preservation checks for other package parts. Headers, footers and figures are preserved, not new edit surfaces. Complex OOXML is read-only.
- Local PDF previews from LibreOffice using a private profile, bubblewrap mount/network namespaces and process/resource limits. Rendered text checks are **not** a declaration of visual correctness. Original DOCX is authoritative.
- PDF native **unique writable text form fields** with conservative single-line Latin-font/size checks; native PDF reference extraction. Static/scanned pages remain manual. Filled fields are not silently overwritten.
- Restart-safe SQLite leased operations, source-bound plans, authenticated downloads, draft/final reports, history, cancellation and deletion. Deletion removes the live job, not independent backups.

Not implemented: automatic vision/OCR/Docling, chart interpretation, static PDF rectangle editing, rotated/cropped overlay transforms, overflow pages, rich math/OMML, image insertion, missing-response anchor insertion, calculation/dependency engine, selected-target regeneration, public research, a reusable extracted browser-control package or a new online editor adapter. Vision role settings are saved independently and their transports are unit-tested; the document pipeline does **not** invoke them yet. Do not enable a feature by changing its label. Image/photo/drawing placeholders remain manual. No automatic submission or fabricated observations.

## Container first run

Requirements: Docker Engine with Compose v2, a Linux VM, local storage. For isolated PDF rendering the host/container policy must permit unprivileged user/mount/network namespaces. **Do not add privileged mode, host networking or an unconfined security policy to work around a failed renderer.** Namespace failures are explicit; editable DOCX can still be downloaded with a preview warning. Container runtime verification must be done on the target host; YAML validation alone is not a container smoke test.

```bash
cp .env.example .env
install -d -m 0700 secrets
openssl rand -base64 24 > secrets/admin_password
install -m 0444 /dev/null secrets/llm_api_key
install -m 0444 /dev/null secrets/vision_api_key
chmod 0444 secrets/admin_password
# Store a real key in the corresponding file when your endpoint requires one.
# The containing secrets/ directory remains 0700; do not commit it.
# Configure LLM_BASE_URL / LLM_MODEL in .env, or use Settings after startup.
docker compose config --quiet
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/readyz
```

Open `http://127.0.0.1:8080`, log in with the locally stored admin password. Remote access should use an SSH tunnel/VPN or authenticated HTTPS reverse proxy; the default bind is loopback. Set `APP_SECURE_COOKIES=true` behind HTTPS. The API and worker run as UID/GID 10001, share only the app-data volume, and do not depend on browser readiness. No CDP, VNC or writer port is published by the base stack.

`APP_VOLUME_NAME` defaults to `worksheet-filler_app_data`; keep it stable. An existing volume may need a **stopped, backed-up** ownership migration to UID 10001. Never use `docker compose down -v` for updates. `requirements.lock` pins the complete tested Python dependency set. Native tests used Python 3.11; images specify Python 3.12, whose actual build is a separate deployment test.

## Provider setup and migration

Settings persists to `APP_DATA_DIR/settings.json`. Reasoning/vision endpoints and models are independent. Select an operator-controlled `http(s)://.../v1` endpoint, model ID and key file; endpoint URLs cannot be proposed by uploaded files or models. A local endpoint can omit the key. API key values are never accepted or returned by the settings API.

Key paths written through Settings must be under `APP_SECRET_DIR` (default `/run/secrets`). Compose mounts `llm_api_key` and `vision_api_key`; their server-side paths are `/run/secrets/llm_api_key` and `/run/secrets/vision_api_key`. Legacy `LLM_*` HTTP settings remain unchanged and are inherited until explicitly overridden. `REASONING_BASE_URL`, `REASONING_MODEL` and `REASONING_API_KEY_FILE` provide new environment defaults when all required values exist. A saved settings file takes precedence over those defaults.

The old **Codex CLI agent** remains in the legacy code, but is intentionally **not used by the new document solver**: read-only shell tools are still tools with access to files. Configure a tool-free HTTP completion endpoint for file jobs instead of relying on prompt instructions to prevent CLI tool use. No credentials are deleted or rewritten. The new agent cannot execute shell, XML/HTML payloads, arbitrary links, research or browser actions. Provider failures and model output are not logged with document content.

The settings transports have fake HTTP tests, not a claim that a real provider/account was evaluated. A live test is opt-in and consumes the operator's tokens:

```bash
.venv/bin/python scripts/document_smoke.py --url http://127.0.0.1:8080 \
  --password-file secrets/admin_password --outdir /private/smoke-results --generate
```

Omit `--generate` to use explicitly reviewed synthetic answers and test the file pipeline with **no inference call**. That is not a mock-provider deployment and must not be reported as real inference.

## Native systemd installation

For a **dedicated** fresh Debian VM/LXC, the tested installer automates the account, pinned venv, units and optional nginx front end:

```bash
sudo bash scripts/install-native.sh --install-packages --nginx
```

This serves the machine's own IP on port 80 while the non-root API stays on `127.0.0.1:8080`. It preserves existing credentials/environment on rerun. It is not intended to take over an existing multi-site nginx host. New installs use `APP_DATA_DIR=/var/lib/hermit-document-agent/data`; hand-written existing environments retain their previous data path. To migrate, use `--no-start`, restore the offline data backup into that new path, restore private key/password files separately, set ownership to `hermit-documents`, then start the units. The old service must be quiesced before creating the transfer snapshot. Do not destroy the shared machine that formerly hosted this application.

The LXC acceptance used an unprivileged guest with 2 vCPUs, 3 GiB RAM, 512 MiB swap and a 16 GiB root disk; `nesting=1` permits the renderer's nested namespaces without privileged mode or an unconfined AppArmor profile. No Docker, Node or Chromium is required inside this native guest. Optional headless UI tests run from a separate development/test machine.

The reference units are `deploy/hermit-documents-{api,worker}.service`. They use:
- non-login account/group `hermit-documents`;
- code/venv `/opt/hermit-document-agent`;
- data `/var/lib/hermit-document-agent`, mode 0700, owned by that account;
- environment `/etc/hermit-document-agent/service.env`, private;
- `ADMIN_PASSWORD_FILE` pointing to a private password readable by the service;
- environment `APP_BIND_HOST`, `APP_PORT`, `APP_DATA_DIR`, `APP_SECRET_DIR`, `TMPDIR`, plus optional `LLM_*`.

Install system packages `python3 python3-venv libreoffice-writer bubblewrap util-linux fonts-liberation fonts-dejavu-core`. Create the account/directories, copy the source, build a venv with `pip install -r requirements.lock`, and set environment values (loopback bind unless deliberately serving the private LAN). Install the units, then:

```bash
sudo systemd-analyze verify deploy/hermit-documents-*.service
sudo install -m 0644 deploy/hermit-documents-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hermit-documents-api hermit-documents-worker
sudo systemctl status hermit-documents-api hermit-documents-worker
```

Neither unit starts or restarts an existing worksheet/browser service. They use `ProtectHome`, a read-only system filesystem, narrow writable data directory, non-root identity and a 0077 umask. Private per-conversion data is under the app's staging directory, not a shared workspace. An interrupted conversion is killed as a process group; late inference/render responses are fenced before publication. Native installation does not require Node even when optional dashboard JS syntax tests use it.

## Updates and additive schema

Back up first. Stop API/worker, replace code and install the lockfile into the same venv, then restart. No persistent data is removed. Existing browser jobs remain in their original tables/API. File-first jobs add `file_jobs` and reuse `operations`; maps/plans/output paths are versioned. Older workers do not understand `file_*` operations: **drain/cancel jobs and stop both workers before switching versions**. Downgrades should restore a matching code/data backup, not replay new jobs with old handlers.

## Offline backup and restore

Quiesce the application first; the backup helper refuses queued/running operations but cannot guarantee consistency against an independently writing administrator. It uses SQLite's backup API, includes jobs and non-secret settings, and excludes staging/temp data. Secrets and optional browser profiles require separate private, offline backups.

```bash
sudo systemctl stop hermit-documents-api hermit-documents-worker
PYTHONPATH=shared/python .venv/bin/python -m worksheet_core.file_backup backup \
  --source /var/lib/hermit-document-agent --destination /private/backups/document-agent-unique
sudo systemctl start hermit-documents-api hermit-documents-worker
# Restore only into a NEW destination; existing destinations are rejected.
PYTHONPATH=shared/python .venv/bin/python -m worksheet_core.file_backup restore \
  --source /private/backups/document-agent-unique --destination /private/restored-document-agent
```

Restore checks database integrity and original source hashes. Restore the password/key files separately, set ownership before using the restored data, and point the stopped application's `APP_DATA_DIR` at it. Never restore over the live directory. Backups retain deleted jobs until the operator deletes/ages those backups.

For Compose, stop both services, then use `docker compose run --rm --no-deps -v /private/backups:/backups worker python -m worksheet_core.file_backup ...` with `/data` as source and a new `/backups/...` destination. The backup mount must be writable by UID 10001. Restart both services afterwards.

## Optional legacy browser

The prior four-service stack is preserved as **a standalone** `compose.legacy-browser.yaml`, not merged with the new base file. This is a deliberate P2 deferral, not a claimed generic browser extraction. Use `/browser` for its existing dashboard and explicitly authorized disposable documents. Never start both old/new workers on the same active queue. When choosing the legacy stack, stop the base stack first and use `docker compose -f compose.legacy-browser.yaml up -d --build`. Existing native browser deployments need no restart for file-service installation. The legacy restricted-container browser uses its pre-existing `--no-sandbox` fallback; that exception is **not** used by the file renderer or new core stack.

## API and reproducible checks

New routes use `/api/document-jobs` and `/api/document-settings` so existing `/api/jobs` browser clients stay compatible. Every new mutation requires authentication plus `X-Document-Request: 1` and a matching Origin when present. Downloads require authentication. Health/readiness reveal no job content. Legacy API CSRF is unchanged; the product remains a trusted single-user LAN application, not a hardened public multi-tenant system.

Flow: create → multipart files with roles → analyze (202) → targets → generate (202), or PATCH plans/0 with reviewed text → PATCH plans/revision to revise → preview → approve `{revision,digest}` → apply the same digest → authenticated artifacts. Source files/roles lock at analysis; use a new job when adding new evidence. Target classification changes increment registry revision and invalidate approval. A plan revision change never mutates an older output.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock pytest pyyaml ruff
make test-core        # New file-first slices; previews need renderer packages.
make lint
make compose-config  # Reports YAML-only validation when Docker is absent.
npm ci --prefix services/writer --ignore-scripts
make test            # Full legacy + new Python tests, then Node tests.
```

The live smoke CLI downloads outputs, verifies SHA-256, reopens both DOCX files, checks the exact marker/cell placement, formatting and reference-table content, opens previews, and checks reports. Use `--resume-job ID` after restarting to verify the same immutable artifacts. Test files are generated at runtime; DOCX/PDF/images must never be committed.

## Dedicated-deployment acceptance suite

Run these tests only against a disposable/test instance, or the new service during an explicit maintenance window. They create synthetic jobs and never invoke an LLM. Keep the password file outside the repository and the test artifacts in a private directory.

```bash
export DOCUMENT_TEST_URL=http://YOUR-DEDICATED-IP
export DOCUMENT_TEST_PASSWORD_FILE=/private/admin_password
export DOCUMENT_TEST_MANIFEST=/private/live-manifest.json
make test-deployed
# Optional UI test: use the job_id from that manifest, on a separate test machine.
node services/writer/node_modules/playwright/cli.js install chromium
node scripts/document_ui_smoke.mjs --url "$DOCUMENT_TEST_URL" \
  --password-file "$DOCUMENT_TEST_PASSWORD_FILE" --job-id SYNTHETIC-JOB-ID --outdir /private/ui-results
```

The HTTP suite checks health, auth, private settings, CSRF/Origin enforcement, invalid upload cleanup, cancellation/deletion, and the real two-worksheet preview/approval/apply/download/reopen path. The UI smoke refuses non-synthetic jobs, edits an answer into a new plan revision, checks unsaved-change approval blocking, previews/approves/applies, and verifies history/settings with no page errors. Run the Python smoke again with `--resume-job` after restarting both services or rebooting the guest to verify retained files and hashes. These tests do not claim live reasoning-provider or general visual/document accuracy.

GitHub Actions runs the full offline Python/Node regressions and syntax checks on feature branches. The deployed suite is skipped unless its explicit environment variables are present; a skipped live test is not evidence of a passed deployment.
