# File-first document service: implementation and test report

## Result

A working native file-first service was deployed in a **dedicated unprivileged Proxmox LXC with its own static LAN IP**, separate from the assistant host and the existing browser worksheet deployment. The app runs as `hermit-documents`; nginx serves port 80 and the API binds only to loopback port 8080. The guest has 2 vCPUs, 3 GiB RAM, 512 MiB swap, a 16 GiB local root disk, autostart and nested namespaces for bubblewrap. No privileged mode, unconfined AppArmor, Docker, Chromium or Node process is needed by the core runtime.

Existing file-job history, original documents, plans, outputs and the dashboard password were migrated from an offline snapshot. The transfer archive's SHA-256 matched on the destination host. The old file-service units were stopped; their data and an offline rollback backup were retained. The unrelated browser worksheet service and the assistant container were not stopped or modified.

Branch: `feat/document-agent-lxc`. This is a feature branch, not a merge into main. Publication and CI are checked separately from local test results.

## What is implemented

- Multi-file target/reference/data/unknown roles and persisted instructions.
- Source-bound DOCX markers (including split runs/repeated occurrences), physical blank merged/nested cells, response paragraphs and explicit underscore ranges.
- Conservative manual/ambiguous classifications, target review, bounded reference excerpts and strict JSON proposals.
- Immutable plan revisions and source/digest approval, safe deterministic edits, authenticated artifact downloads, history and cancellation.
- DOCX reopen/text checks, geometry/merge/section preservation, media and other package-part verification.
- Locally rendered PDF previews with private profiles, read-only system mounts, network namespaces, macro restrictions, process/resource limits and cancellation checkpoints.
- Conservative native PDF text form fields; static/scanned pages remain manual.
- JSON/Markdown completion reports, visibly named partial outputs, idempotent apply recovery and offline backup/restore.
- Separate reasoning/vision configuration, redacted secret handling, new-route CSRF checks, configurable secure cookies and login throttling. Vision extraction is not implemented by merely saving a vision role.

## Verification performed

| Check | Actual result |
|---|---|
| Full offline Python suite | **243 passed**, 5 opt-in deployed cases skipped, 0 failures/errors; 243.054 seconds |
| Legacy Node suite | **105 passed**, 0 failed |
| Dedicated live HTTP suite | **5 passed**, none skipped; 7.864 seconds |
| Browser UI smoke against the dedicated IP | **Passed**, 9 observable checks, no page errors, edited plan revision 2 |
| Original migrated job | Download/reopen verification passed after migration |
| Real two-worksheet workflow | 2 completed DOCX + 2 PDF previews + JSON/Markdown reports downloaded and verified |
| Offline guest backup/restore | SQLite integrity and original hash verification passed |
| Whole LXC reboot | API/worker/nginx returned active; latest edited files and all six current artifacts passed download/hash/reopen checks |
| Syntax/config | Python compile, JavaScript and shell syntax, Git whitespace checks and targeted Ruff checks passed |
| Compose | YAML structural validation only; Docker Engine build/runtime **not run** |
| Credential/source audit | Explicit file inventory excluded private documents/data/keys; scanner findings were reviewed as paths, allowlists, public source hashes, synthetic test passwords and a vendored dictionary word |

The Python run reports upstream OpenTelemetry/Starlette deprecation warnings. It does not report application test failures. Headless Chromium was installed on a separate test machine solely for the UI smoke; it is not a runtime dependency in the deployed guest. The optional test browser uses its documented root-only no-sandbox flag; the production file renderer remains bubblewrap-isolated.

### Measured synthetic sample (not a load benchmark)

The live suite used two small synthetic worksheets with four total editable targets and a UTF-8 reference. It supplied **explicit reviewed answers**, not a model response:

- analysis: **0.0284 s**
- apply/verification/final previews: **2.258 s**
- complete HTTP smoke including draft previews and downloads: **6.122 s**
- real model calls: **0**; token/cost usage: **not evaluated**

The UI smoke checks authentication, history, target review, unsaved-answer approval blocking, immutable revision saving, draft rendering, digest approval, apply and settings. The deployed HTTP suite additionally checks auth boundaries, private settings, malformed uploads, Origin/CSRF enforcement, cancellation/deletion cleanup, and a new-process download/reopen pass.

## Bugs caught and covered

- Draft files must not be labeled/counted as completed outputs.
- Moving the default dashboard must preserve the legacy browser page and test it at `/browser`.
- Unsaved edits must block preview/approval; loading actions must disable controls rather than silently lose rapid clicks.
- A reclaimed operation after publication but before queue acknowledgement must preserve artifact IDs and hashes, not apply again.
- Missing measurements/photos must stay unresolved, with partial files visibly named as partial.
- Restore validation must inspect **all jobs**, not the UI's newest-100 history page. A corruption regression beyond that boundary now passes.

## Exact scope limits / remaining work

1. **No live reasoning endpoint was configured or evaluated.** HTTP role transports and strict generation behavior have synthetic/fake-boundary tests. The deployed smoke used reviewed answers. Configure a tool-free OpenAI-compatible/local endpoint in Settings for automatic drafting. No account/key was fabricated, copied from the assistant, or exposed in Git.
2. Vision/OCR/Docling, charts, static/rotated PDF regions, overflow pages, calculation dependencies, rich equations, new-anchor insertion, image generation/insertion, selected regeneration, web research and generic browser-control extraction remain unimplemented.
3. Structural checks prove placement/preservation, not scientific accuracy or universal Word layout fidelity. Preview text is checked; manual visual review is still necessary. The synthetic dashboard screenshot was inspected and had no overlapping/broken main layout; long revision/download lists remain visually dense and the action message can retain the prior queued text beside the current status badge.
4. The optional legacy browser and external Google Docs behavior were not exercised against a signed-in real account. No online assignment/document was submitted.
5. The service is single-admin/private-LAN HTTP. Use VPN/SSH tunneling or an authenticated HTTPS reverse proxy for untrusted networks. New route CSRF protection does not retroactively harden every legacy endpoint.
6. Offline backup/restore was tested and rollback copies retained. No new recurring Proxmox/PBS backup policy was configured or verified.
7. Native LXC deployment is the verified delivery. Docker Compose builds and its host-specific namespace policy still require their own smoke test on a Docker host.

## Reproduce

See [operations/install/migration guide](file-first-operations.md). Primary commands:

```bash
make test
make lint
make compose-config
# Dedicated fresh VM/LXC only; installs a non-root app and optional port-80 front end.
sudo bash scripts/install-native.sh --install-packages --nginx
# Explicit opt-in live test target; private password file never enters Git.
DOCUMENT_TEST_URL=http://YOUR-TEST-IP DOCUMENT_TEST_PASSWORD_FILE=/private/password make test-deployed
# Optional UI test must use a synthetic job created by the live suite.
node scripts/document_ui_smoke.mjs --help
```

Runtime reports, databases, screenshots, passwords, source documents and private migration archives are intentionally outside the repository. Every document fixture in the repository's tests is generated at runtime; no DOCX/PDF/image binary is committed.
