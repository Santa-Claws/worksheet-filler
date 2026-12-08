# Technical implementation and review guide

This describes the current implementation, not a roadmap. Paths are relative to the repository root. It contains no deployment credentials, document identities, or worksheet content. The application is a single-administrator worksheet assistant with an explicit human review gate, a persistent interactive Chromium session, and separate document-processing and browser-writing processes. It is not an unattended Google login service or a transactional document editor.

## 1. Components and file map

| Path | Responsibility |
| --- | --- |
| `services/api/app/main.py` | FastAPI application factory, password/session authentication, SQLite `JobStore`, uploads/imports, queued work submission, approval, artifacts, browser orchestration, authenticated noVNC proxy. |
| `services/api/app/dashboard.py` | Embedded HTML/JavaScript dashboard; simple Google Docs flow plus advanced upload/export/manual typing. No separate frontend build. |
| `shared/python/worksheet_core/parser.py`, `models.py` | DOCX text/table analysis, stable answer-slot identities, locations, document context and excluded/manual fields. |
| `shared/python/worksheet_core/media.py` | Embedded-media hashes/dimensions and optional Tesseract OCR evidence. |
| `shared/python/worksheet_core/generation.py`, `llm.py` | Structured draft request/validation and OpenAI-compatible HTTP or Codex CLI completion transports. |
| `shared/python/worksheet_core/exporter.py` | Save a separate completed DOCX, replacing textual slots without deliberately replacing media. |
| `shared/python/worksheet_core/states.py` | Job-state enum and allowed-transition graph. |
| `shared/python/worksheet_core/operations.py`, `worker.py` | Durable SQLite operation queue and claim/execute/complete-or-fail runner. |
| `shared/python/worksheet_core/document_operations.py` | Worker handlers for `analyze`, `generate`, and `export_docx`, including job events. |
| `shared/python/worksheet_core/browser_write.py` | Python Google Docs target parsing and expiring write-session secret helpers. |
| `services/worker/app/main.py` | Serial polling worker, configured provider, signal handling. |
| `services/writer/src/server.js` | Node HTTP writer, validation/body limits, in-process browser-request exclusion, Playwright CDP connection. |
| `services/writer/src/browser-controller.js` | Current-tab discovery, paired import snapshot, preflight, deterministic marker selection/replacement, full-text export verification. |
| `services/writer/src/cdp-typing.js`, `typing-plan.js` | CDP text insertion and Unicode-aware character pacing. |
| `services/writer/entrypoint.sh` | Xvfb, window manager, Chromium, VNC/noVNC services and watched Node server. |
| `compose.yaml`, service `Dockerfile`s, `deploy/worksheet-writer.service` | Container definitions and a host writer unit; these are not equivalent, turnkey deployments. |
| `scripts/google_docs_e2e.mjs`, `google_docs_api_e2e.py`, `google_docs_verify.mjs` | Opt-in real-cloud fixture creation, writer/API exercise, and independent final TXT assertion. |
| `scripts/refresh_google_doc_baseline.py`, `resume_approved_google_doc.py` | Restricted operator recovery and exact-prefix reconciliation helpers, not general automatic resume. |
| `tests/`, `writer-tests/`, `Makefile` | Python/Node regression suites and executable verification targets. |

## 2. Normal Google Docs workflow

1. **Open browser.** The dashboard opens a popup immediately in the click handler, then requests `/api/browser/connect`. The user signs into Google in that remote browser and opens/selects the intended worksheet. Dashboard authentication and Google authentication are separate.
2. **Confirm/import.** `/api/jobs/import-current-google-doc` asks the writer for `/browser/current-document.docx`, saves an immutable-by-convention `original.docx` under the job data directory, records the Google target and source-text digest, and queues `analyze`. An ordinary DOCX upload does not acquire a Google target or an automatic-write baseline.
3. **Queued analysis.** The worker parses the saved DOCX and media, stores analysis JSON and moves `UPLOADED` to `PARSED`. The UI polls the job endpoint; this is not synchronous model processing inside the request.
4. **Generate drafts.** `/generate` queues `generate`. The worker records `ANSWERING`, calls the configured completion provider, saves validated drafts, then records `NEEDS_ANSWER_REVIEW`. Generation does not edit Google Docs.
5. **Review and approve.** The user edits the displayed answers and explicitly approves them. `/approve` validates known slot IDs, nonempty answers and the 10,000-character per-answer limit, persists the reviewed text and transitions to `APPROVED`. Every detected slot needs an answer. The UI locks approved answers; there is no simple post-approval editing loop.
6. **Read-only preflight.** The dashboard calls `/server-browser/preflight` before Apply. It validates settings, target, current exported text and exact canonical marker count without keyboard input or deletion. A failure preserves approval and adds diagnostics. Preflight does not prove that Google Find selectors will work later, reserve the document, or prevent collaborator edits.
7. **Apply.** `/server-browser/apply` builds a batch from persisted approved answers, claims the document durably, then invokes `/browser/replace-anchors`. The writer repeats source checks before editing. Only a fully verified ordered batch becomes `COMPLETED`. The API can be called directly without the separate preflight request, but Apply itself still performs source validation.

The automatic path requires every slot to have the literal, case-sensitive placeholder `[Answer Here]`. The parser accepts more marker spelling/spacing variants than this path supports. Blank answer cells and noncanonical markers use export or the advanced manual-focus fallback, not guessed browser coordinates.

The dashboard can reload a persisted job through its `?job=` query parameter. This restores saved drafts/status, not an interrupted automatic writer process. Its polling loop is bounded and may time out before a slow worker finishes; a UI timeout is not proof that the underlying operation stopped.

## 3. Snapshot and browser-write invariants

### Paired import baseline

`BrowserController.exportCurrentDocument()` exports **TXT → DOCX → TXT** with the browser's authenticated request context. Each stage checks target identity and is paced. The two TXT SHA-256 values must match before the DOCX and digest are returned. The API validates the identity/digest response headers and persists the digest as `source_text_sha256`.

“Exact text” here means UTF-8 TXT export after removing an initial BOM and normalizing CRLF to LF. It is not a hash of raw HTTP bytes or the DOCX archive. New imports use this exact exported-text digest for later source checks, avoiding lossy comparisons between DOCX-extracted text and Google's TXT serialization. The controller retains a whitespace-normalized `sourceContext` fallback when no digest is supplied; that fallback is weaker and is not the normal current import path.

This detects text changes across the import window, not every possible transient edit or image/layout-only change. Automatic Apply verifies text, not a complete document/media/layout snapshot.

### Focus, Find, and replacement

For current-document import, `currentPage()` uses the only page when there is at most one; with multiple tabs it disables Playwright's CDP focus emulation and requires exactly one page reporting actual `document.hasFocus()`. Ambiguous focus fails rather than relying on tab enumeration. Automatic batches find a page matching the prepared target in the first browser context and repeatedly check that the page remains present and on that document.

`selectFirstAnchor()` does not edit the document. It:

- Opens Find with `Control+f`, clears any stale query, and waits for a stable empty counter.
- Uses `input[aria-label="Find in document"]` and `.appsDocsUiWizFindbarFindInputCounter`.
- Requires exactly one counter with English `ordinal of total` text and the expected remaining marker count, stable across three polls.
- Steps backward using the uniquely visible/enabled `[aria-label="Previous"]` control until ordinal one, then focuses the search input and independently confirms that counter again.
- Enforces a whole-helper deadline (eight seconds by default) and target checks. Missing, ambiguous, stale, localized or changed Find UI fails closed.

The caller closes Find with Escape, checks target identity, then sends a real Backspace to delete Google's selected canvas range. CDP `Input.insertText` alone does not replace that range. It inserts the approved answer only after deletion. Before each replacement it requires the entire current TXT export to equal the expected text; after insertion it checks the entire expected export, polling up to twenty times for export visibility. Success adds the sequence to the in-memory completed list. This is stronger than counting removed markers, but it is not rollback.

### CDP typing and limits

`typeWithCdp()` uses one `Input.insertText` action in normal mode, or a character/pause plan in character-by-character mode. Executed plans force `typoRate: 0`; optional pause/cancel callbacks exist, but automatic Apply does not expose a durable pause/resume control loop. Its callback checks target identity before actions. Unicode and newlines are tested. Focus within the matching page is still an important trust boundary, especially for manual typing.

The writer accepts at most 100 replacement entries, contiguous sequence numbers starting at one, unique slot IDs, canonical anchors and nonempty safe answers without embedded anchors. Its answer limit is 20,000 characters, while approval is stricter at 10,000. The HTTP body limit is 128 KiB: a batch can exceed it even when individual answers are valid. The API's Apply timeout is 600 seconds; a long character-paced batch can outlive that request budget.

## 4. Persistence, concurrency, and failure semantics

SQLite `worksheet.db` stores jobs/source paths, analysis/answers/artifacts, login sessions, job events, remote-browser sessions, manual browser-write sessions, operation records and `automatic_write_claims`. Jobs and transitions survive process restarts. `JobStore.transition()` validates the state graph and atomically writes status plus an event. Same-state diagnostic notes also enter `job_events`; this is an application audit trail, not a tamper-evident log.

The main successful state paths are:

```text
UPLOADED -> PARSED -> ANSWERING -> NEEDS_ANSWER_REVIEW -> APPROVED
APPROVED -> DOCX_READY                         (separate DOCX export)
APPROVED or DOCX_READY -> BROWSER_WRITING -> COMPLETED
```

The state graph also contains mapping review, login, pause, target review, failure and cancellation states. Their presence does not mean every state has a complete dashboard action or automatic recovery implementation. Failed generation can be requeued when analysis exists; the endpoint and transition graph constrain other retries.

### Document-operation queue

`OperationQueue` uses WAL, a busy timeout, `BEGIN IMMEDIATE` claims, and exclusive expiring leases. A partial unique index deduplicates active `(job_id, kind)` operations. Claims increment attempts; completion/failure updates require the current owner. The worker defaults to a 30-second lease and a two-second idle poll interval.

**Important limitation:** although `heartbeat()` exists, `OperationRunner` does not renew leases during handler execution. A second worker can reclaim a long-running operation after expiry. This is lease-based recovery, not exactly-once processing. Handler state checks may reject replay rather than resume it. Exceptions mark the operation failed; job failure is recorded only where the state graph permits it. Failed operations are not automatically retried by the runner.

### Automatic writing

`claim_automatic_write()` atomically sets `BROWSER_WRITING` and `auto_apply_started=1` and inserts a per-document claim before contacting the writer. This blocks duplicate automatic starts across API processes. The Node server additionally rejects concurrent `/browser/` requests with `BROWSER_BUSY` inside that one process; it is not a distributed lock against users or other CDP clients.

A normal API return/error releases the document claim in `finally`. On an automatic-write exception or invalid completion response the API records `NEEDS_TARGET_REVIEW` and requires reimport, even if no edit is known to have started. A process crash can leave a stale claim and a writing state for operator reconciliation. The code does not silently clear these on restart.

**Partial writes are not rolled back.** Deletion, partial typing or earlier verified replacements can remain in the live Doc after a later failure. The writer returns stage, mutation flag and completed sequences where known; unknown errors must not be interpreted as proof of no mutation. The API saves conservative fixed diagnostics and emits per-entry automatic verification events only after the entire batch succeeds. There is **no durable automatic per-entry checkpoint** and no automatic remaining-only resume.

The older/manual write-session APIs do persist ordered confirmations, expiry and a secret digest. That sequence bookkeeping is distinct from the automatic replacement loop. Advanced `/server-browser/type` checks target and inserts at the operator-focused location, then records progress; it does not verify where the text landed or compare a full export before declaring manual completion.

### Export/network errors and recovery

Exports are paced at roughly 1.5 seconds between successful TXT reads. `exportWithBackoff()` retries HTTP **429 only**, for at most four total attempts, using exponential waits starting at five seconds and considering `Retry-After`; a value over sixty seconds stops retrying. Network exceptions and HTTP 5xx are **not retried** by this helper. The post-edit equality loop retries mismatched text, not an exception thrown by an export request. Provider transports likewise do not implement a general retry policy.

Historical export failures cannot be assigned a root cause from current code/tests alone. An operator-reported recovery split of 23 completed entries plus 4 remaining entries is not evidence of built-in automatic resume, nor a result reproduced by this review.

- `refresh_google_doc_baseline.py` is an operator-only tool for an unchanged stopped legacy job. It checks target, paired-export digest, original/current analysis, embedded-image hashes and image placement, and absence of active claims; it rechecks job state transactionally before restoring approval and recording an event. It does not edit the cloud document. It must not be used to reset an arbitrary partially edited source.
- `resume_approved_google_doc.py:verified_prefix()` is a read-only pure function. It accepts only one exact match between current text and a successive prefix of approved replacements. Divergence/ambiguity fails. It does not obtain exports, verify media/identity itself, reset a job or submit a remaining batch. Constructing and verifying remaining-only recovery is an operator responsibility.

## 5. DOCX interpretation and model context

The parser walks top-level paragraphs/tables in document order, accumulates text context, uses the previous paragraph or row context as a prompt, and assigns UUID5 slot IDs from location/prompt/placeholder. Table row zero is treated as headers. Explicit text markers become answer slots; recognizable image/drawing requests are classified separately. Empty table cells under answer-like headers may become text slots, while observation/evidence keywords and ambiguous blanks require user input. This is heuristic classification, not arbitrary-form understanding: nested structures, repeated markers in a single block, unusual headers and image-only questions need review.

Media inspection reports embedded-file SHA-256, byte counts, dimensions and optional OCR. OCR defaults to false. It rejects oversized media/pixel dimensions and records unavailable/empty output; declared evidence statuses do not imply implemented confidence scoring. OCR results are stored alongside analysis but **are not fed into `generate_drafts()`**. Generation uses `Analysis.document_context`, not image bytes or OCR evidence. Image-only instructional context is therefore unavailable to the model even when the DOCX contains an image. Compose's vision-related environment fields do not constitute an implemented vision-generation path.

Generation supplies every slot with question plus the full document context, preset and a bounded additional instruction in one JSON request. Document text is explicitly labeled untrusted, but prompt instructions are not a security sandbox. Repeating context for each slot can make requests large; there is no token-aware chunking. Responses are filtered to known unique slot IDs and nonempty text; missing answers remain for review. Confidence values and HTTP(S) source links are normalized, not independently fact-checked or fetched. No browsing/research agent is implemented.

`export_completed_docx()` saves `Completed.docx` separately from the original, replaces marker spans across runs, and fills mapped blank cells. It does not intentionally rewrite image content, but this is a python-docx serialization, not a byte-preservation guarantee for arbitrary Word features. Some unusual paragraph/cell structures are outside its replacement assumptions.

## 6. Providers and dependencies

`requirements.txt` pins FastAPI, Uvicorn (standard extras), python-multipart, python-docx, Pydantic, Pillow, pytesseract, bcrypt and httpx. The writer manifest pins Playwright; its Docker image uses system Chromium and Node 22. Python service images use Python 3.12 and install Tesseract. The checked local tests ran with the existing virtual environment, not freshly rebuilt containers. `pytest` and YAML tooling used by development targets are not listed as production requirements; `websockets` is imported by the API and currently supplied through the Uvicorn standard dependency set.

Public-release preparation updated Playwright from 1.52.0 to 1.55.1 to resolve the reported browser-download certificate-verification advisory while retaining Node 18 compatibility. The public snapshot passed all Node tests and `npm audit` reported no known vulnerabilities at preparation time. This dependency update was not applied to a running authenticated browser as part of publication; repeat live browser acceptance when upgrading an installation. Neither this audit result nor earlier live evidence guarantees future advisories or compatibility with every Chromium version.

- **`ChatProvider`:** OpenAI-compatible `/v1/chat/completions` HTTP JSON transport, with optional bearer key or key file, configured model/temperature/timeout and `response_format: json_object`. Provider labels do not select separate vendor SDKs. Other services must implement that protocol; no independent vendor integrations are implied.
- **`CodexCliProvider`:** worker configuration selects it with `LLM_PROVIDER=codex-cli`. The CLI must already be installed and have a separately provisioned subscription/OAuth login in the configured isolated `LLM_CODEX_HOME`. It executes ephemeral, read-only-sandbox Codex with user config/rules ignored and an isolated working directory. Prompt JSON goes via **stdin** (`-`), not a large command-line argument; the response is read from a temporary output file. CLI stderr/output are not exposed as provider errors. There is no dashboard Codex-login wizard or bundled CLI installation in the Dockerfiles.
- **Configuration divergence:** the worker calls `configured_provider_from_environment()`, which supports Codex; the API's separate `_configured_llm_provider()` only constructs `ChatProvider`. Current draft generation is queued to the worker, so that worker's configuration is decisive. Compose does not wire all Codex-specific paths/installation settings. Review this before treating any provider as configured end to end.

## 7. Authentication and deployment boundaries

The API requires `ADMIN_PASSWORD_FILE` outside explicit test injection, hashes the password with bcrypt at startup, and stores random eight-hour session tokens in SQLite. Its cookie is HttpOnly, SameSite=Lax and **`secure=False`**. Remote-browser portal tokens last ten minutes by default and are bound to the digest of the owning dashboard session; both HTTP assets and WebSocket access validate ownership and expiry. There is one shared administrator scope, not per-user job authorization. There is no explicit CSRF-token layer, login throttling or built-in TLS termination.

The writer API has no application authentication: loopback/private-network placement is its security boundary. Current defaults bind the writer control HTTP port, Chromium CDP, noVNC/websockify and VNC to loopback. The authenticated API proxy is the intended remote route. Do not publish those raw control endpoints; a browser profile is a logged-in account capability. Keep data directories, reports, profiles and secret mounts outside public repository content and restrict their filesystem access. Model providers receive extracted worksheet text by design.

**Compose is not currently a verified working browser deployment.** API/writer are separate containers, but API writer/remote URLs default to its own loopback; writer/noVNC also bind their own container loopback. `expose` does not fix those bindings, and the current Compose environment does not connect these services by internal service URLs. Review bind hosts, internal authentication/network isolation, shared-volume permissions and service addresses deliberately before deployment. Do not solve this by exposing unauthenticated browser controls publicly. Secret-file references and declared volumes are deployment inputs, not supplied credentials.

Chromium is launched with **`--no-sandbox`**; no-new-privileges and an unprivileged service user do not restore its browser sandbox. This requires an explicit isolation decision. TLS and hardened cookie/proxy settings must be supplied/reviewed for remote access. The writer entrypoint uses **`node --watch`** to reload HTTP code without intentionally restarting Chromium; deploy only when no write is active. Reloading resets in-memory locks/progress and can interrupt a partial edit. A full service restart also affects the browser session. Health endpoints are liveness checks, not proof of Google login, export availability or safe focus.

## 8. Verification and reproducible commands

Observed local verification of this working tree:

- `make test`: **91 Python tests passed**, with one Starlette/httpx deprecation warning; **53 Node tests passed**.
- `make lint`: Python compilation, Node syntax checks and `git diff --check` passed.
- `make compose-config`: YAML structural check passed; Docker was unavailable, so this was **not** `docker compose config`, an image build or a service-connectivity test.

Run from repository root with the required development tools already installed:

```sh
make test                         # defaults to .venv/bin/python; override PYTHON if needed
make lint
make compose-config
make fixture                      # tests/test_core.py, not a cloud test
```

Most Python tests use temporary databases/generated DOCX documents, fake providers or injected writer transports. Node tests use simulated pages/CDP/export responses or local HTTP servers. They exercise queue leases/state gates, approval, source hashes, selector/counter safety, focus selection, partial-write rejection, redaction, preflight and recovery invariants. They do not prove that today's live Google UI/network/authentication behaves like those simulations.

Opt-in cloud commands are separate and **create/modify real test Google Docs**:

```sh
make e2e-google-docs
E2E_COMPLEX=1 make e2e-google-docs
make e2e-google-docs-api
```

These require an already signed-in persistent browser, locally reachable CDP/writer endpoints, and for the API harness a running API/worker with a real provider and the expected local data-directory configuration. They are operator-local harnesses, not portable Compose smoke tests. Set `E2E_REPORT_DIR` to a private example location such as `/var/lib/example-app/e2e-reports` rather than relying on machine-specific defaults. The API harness uses local database access to create/delete a short-lived dashboard session, verifies fixture ownership before approving deterministic reviewed answers, checks real provider draft facts, and independently asserts final exported TXT. Reports can contain generated answers and live document identities: do not publish them. No live cloud run was performed as part of this documentation verification, and the local unit counts must not be presented as cloud E2E passes.

## 9. Reviewing-agent checklist

- [ ] Follow the persisted approved-answer path; ensure no client-supplied text bypasses approval in the automatic API.
- [ ] Check exact TXT normalization/hash semantics and paired-snapshot race limits; do not substitute DOCX context equality for the current digest.
- [ ] Exercise missing/ambiguous/localized Find controls, focus changes, target navigation and collaborator edits; verify no mutation is claimed safe without evidence.
- [ ] Treat timeouts, failed exports and partial typing as uncertain document state; test no blind replay, stale claims and operator reconciliation.
- [ ] Address the missing durable automatic per-entry checkpoint and worker lease renewal before promising unattended restart/resume or multiple-worker safety.
- [ ] Keep arbitrary blanks/manual-focus typing distinct from verified anchor replacement; inspect parser/exporter structural assumptions.
- [ ] Do not claim OCR/vision supplies image-only model context; inspect the actual generation payload.
- [ ] Validate provider installation/login and worker configuration, especially subscription-backed Codex and stdin transport, without publishing credentials.
- [ ] Review 128 KiB batch limits, repeated full context, character-typing time budgets, 429-only retries and unhandled transient network/5xx failures.
- [ ] Verify real deployment connectivity/bindings, private control surfaces, TLS/cookie/CSRF/login-hardening decisions, no-sandbox isolation and idle-only code reloads.
- [ ] Separate synthetic regression results from opt-in fresh-document cloud evidence; audit generated artifacts and repository history separately before publication.
