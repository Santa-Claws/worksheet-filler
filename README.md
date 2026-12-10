# Hermit Document Completion · Worksheet Filler

Self-hosted, single-administrator **file-first** document completion. Upload multiple DOCX/PDF worksheets and references, review a source-bound edit plan, and download the actual original-format files with PDF previews and verification reports. No Google service, Chromium, Node, browser profile, Redis or hosted SaaS is required for the core workflow. Reasoning uses your configured OpenAI-compatible endpoint, including a local endpoint.

## Start here

- [Installation, provider setup, update, backup/restore and exact limits](docs/file-first-operations.md)
- [Technical architecture and legacy compatibility](TECHNICAL.md)
- [Implementation report and verification results](docs/file-first-report.md)
- [Preserved browser workflow](docs/legacy-browser-readme.md) · [Optional live browser tests](docs/google-docs-e2e.md)

## Workflow

1. Upload one or more targets and reference/data files; select each role and add instructions.
2. **Analyze & draft** discovers structural response areas, classifies them, and queues bounded draft generation. Jobs continue after closing the dashboard. Configure a provider first, or enter reviewed answers manually.
3. Review table row/column labels, classifications, answer text and evidence. Missing measurements/images remain manual. Save changes as a new immutable plan revision.
4. **Preview draft**, then approve the exact revision/digest.
5. **Apply & verify** edits only new local copies. Download completed DOCX/native-form PDF, LibreOffice previews, and JSON/Markdown reports. Originals are never overwritten; old output revisions stay available.

| Input / target | Implemented scope |
|---|---|
| DOCX | Specific repeated/split-run marker occurrences, contextual empty physical table cells (merged/nested tables included), empty paragraph after a question, explicit underscore ranges |
| DOCX preservation | Non-target text/runs, table grids/merges, sections, media and other package parts; complex OOXML is read-only |
| Reference DOCX / PDF / UTF-8 text | Bounded excerpts with file/hash/location provenance; no arbitrary embedded links followed |
| PDF targets | Unique writable native **text** form fields; conservative single-line Latin/font/size checks |
| Images / static or scanned PDF | Stored and disclosed as manual input; no invented visual interpretation or generic overlay editing |
| Output verification | Source preconditions, exact structural placement, preserved content, hashes, reopened previews and rendered answer-text checks; user visual review remains required |

**Not yet implemented:** visual/OCR chart understanding, static/rotated PDF overlays and overflow pages, calculation dependencies, rich editable equations, inserting images or new response paragraphs, selected regeneration, public research and extracted generic browser-control APIs. Separate vision settings are saved, but visual extraction is not enabled by them. No automatic assignment submission or simulated authorship.

## Quick start (Linux VM / Docker Compose v2)

```bash
cp .env.example .env
install -d -m 0700 secrets
openssl rand -base64 24 > secrets/admin_password
install -m 0444 /dev/null secrets/llm_api_key
install -m 0444 /dev/null secrets/vision_api_key
chmod 0444 secrets/admin_password
# Configure your endpoint/model and any required key file; no fake endpoint is supplied.
docker compose config --quiet
docker compose up -d --build
curl -fsS http://127.0.0.1:8080/readyz
```

Open **http://127.0.0.1:8080** and use the password in your private `secrets/admin_password`. Configure reasoning in Settings or with `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY_FILE`. The containing secrets directory stays 0700; key values are never entered in the dashboard or committed. Use an SSH tunnel/VPN or authenticated HTTPS reverse proxy for remote access; enable secure cookies behind HTTPS. No control/debug port is published.

The two default services run as UID 10001 and share the stable `worksheet-filler_app_data` volume. The worker includes LibreOffice, packaged fonts and bubblewrap. **PDF preview isolation needs user/mount/network namespace support on the target host.** It fails closed instead of enabling privileged/unconfined containers. A native non-root systemd installation is also provided and exercised; see the operations guide. Docker-unavailable test environments cannot establish that a container build or namespace policy works.

## Safety and migration

Strict model schemas forbid arbitrary operations, invented/duplicate IDs and unknown evidence. Revision/hash checks invalidate stale approval. SQLite operations renew leases and fence durable commits against cancellation and expired owners. Output publication is staged; errors do not overwrite originals. Document strings are escaped in the dashboard. New private routes are authenticated and new writes have CSRF protection. This is not a hardened public multi-user product.

The existing browser code, queue runner and auth are preserved; the old dashboard is now `/browser`, its full stack is `compose.legacy-browser.yaml`, and legacy API routes stay intact. File-first routes live under `/api/document-jobs`. The migration adds metadata rather than deleting existing jobs. Stop/drain workers and back up before upgrades or downgrades; older workers cannot process new `file_*` operations. Keep `.env`, key files, private documents and browser profiles out of Git. Never remove persistent volumes to update.

Legacy HTTP `LLM_*` configuration is inherited without rewriting secrets. The old Codex CLI agent stays in legacy workflows, but the new solver intentionally requires a tool-free HTTP transport so uploaded instructions cannot gain CLI shell/file tools. Configure that endpoint explicitly if you previously used CLI-only inference.

## Development and live verification

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock pytest pyyaml ruff
make test-core
make lint
make compose-config
npm ci --prefix services/writer --ignore-scripts
make test
```

`requirements.lock` contains the fully pinned Python dependency set. Fixtures are generated in tests; **never commit DOCX/PDF/image fixtures**. Some legacy/JS tests use Node even though the running core does not.

Run `scripts/document_smoke.py --help` for the actual HTTP upload → analyze → review → preview → approve → apply → download/reopen smoke. Default mode supplies explicit synthetic reviewed answers with no model call; `--generate` opts into real configured inference. `--resume-job ID` verifies artifacts after restart. Offline backup/restore commands and limitations are in the operations guide.
