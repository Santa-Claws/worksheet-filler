# Technical implementation and review guide

## Current default: file-first document completion

The default dashboard and Compose stack now use direct file editing. The browser architecture below is retained as a **legacy subsystem**, not a prerequisite for file jobs. See [operations and limitations](docs/file-first-operations.md) and [measured verification](docs/file-first-report.md).

```text
File dashboard -> authenticated /api/document-jobs -> SQLite file_jobs + operations
                                                       |
                                                 renewing worker
                                                       |
                     immutable originals -> maps/target registry -> bounded HTTP completion
                                                       |
                              immutable, strict plan -> explicit digest approval
                                                       |
                                   deterministic DOCX/native PDF edits in staging
                                                       |
                         reopen + placement/structure/hash checks -> isolated PDF preview
                                                       |
                                         atomic versioned artifacts + reports
```

| Module | Current responsibility |
|---|---|
| `file_jobs.py` | Additive job metadata; original file roles/hashes; immutable registry/plan access; transactional stage submission, revisions, approval and deletion |
| `file_docx.py` | Body reading order; physical-cell/marker/blank discovery; conservative manual-input rules; narrow run-preserving edits and package verification |
| `file_pdf.py` | Native text-form discovery/editing and reference text extraction; non-form pages explicitly manual |
| `file_plans.py` | Pydantic `extra=forbid` proposals/operations/plans; canonical digest; known IDs/actions/evidence, complete coverage and duplicate checks |
| `file_operations.py` | Analyze/generate/preview/apply stages; source checks, bounded evidence/batches, one schema-repair retry, live lease/cancel checkpoints, fenced artifact publication |
| `file_settings.py` | Saved non-secret reasoning/vision role configuration; controlled secret paths; legacy HTTP environment inheritance; honest capability flags |
| `file_render.py` | Unique LibreOffice profile in bubblewrap read-only system mounts, private work mount, no network, disabled macros, argv/resource bounds and killable process group |
| `file_backup.py` | Explicit offline SQLite backup plus artifacts; new-destination restore and original-hash verification |
| `services/api/app/file_routes.py`, `file_dashboard.py` | Isolated API namespace and default UI; escaped model/document text; manual revision editing, history, previews and downloads |
| Existing `operations.py`, `worker.py` | Reused transactional claims, renewal, stale-owner refusal, sanitized handler errors and restart recovery |

### Data and revision rules

`file_jobs` stores bounded JSON metadata in the same WAL database as existing jobs/operations. The new namespace avoids changing old clients' marker-centric contracts. Originals live under `jobs/ID/originals/FILE_ID/source.ext`; names never determine storage paths. Per-file maps and immutable registry revisions live under `maps/`; strict plans under `plans/REVISION.json`; completed artifacts under `outputs/REVISION/`, unapproved ones under `drafts/REVISION/`. A cancelled attempt may leave unadvertised staging data after a hard kill; normal completion/failure cleans its private staging directory. Do not treat such data as published outputs. Retention cleanup beyond explicit job deletion remains future work.

Targets bind to file ID, source SHA-256 and exact structural path/range plus precondition digest. The editor never accepts a model-provided locator. DOCX marker edits operate in reverse range order within the original paragraph's runs. Empty physical cells use their existing paragraph. Non-target paragraph sequences, table/merge/section geometry and other package parts are checked after reopen. Multiple markers can have the same text but distinct occurrence IDs. Unsupported fields/drawings/content controls are not treated as empty cells. Word reflow is permitted; previews are not a Microsoft Word layout guarantee.

Source/role additions lock at analysis. Target corrections produce a new registry; plan changes produce a new plan and invalidate approval. Approval covers canonical plan data, not an editable answer dictionary supplied at apply time. Apply checks current registry/revision/digest and every original input hash. Previously applied digests return their original operation ID instead of applying twice. The handler checks a running matching unexpired lease after taking a write transaction before every durable publication. Queues serialize active stages per job. Late model results cannot publish after cancellation.

The inference pipeline is deliberately bounded: a maximum configured batch, lexically ranked local reference chunks, strict JSON, and at most one schema repair per batch. It is **not yet the tool-requesting evidence/calculation loop proposed for P1**. Quotes/citations require human review: evidence IDs have validated provenance, but exact-quote matching/automatic factual review are not implemented. Token usage/cost are `null` when the provider did not report them; no invented usage is shown. The legacy Codex CLI agent is not exposed to new file jobs because its shell/read tools are not an appropriate document-completion boundary.

### Deployment and compatibility

Base `compose.yaml` contains only non-root API/worker, with an operator-stable data volume and loopback-published API. It does not share a browser network namespace. `compose.legacy-browser.yaml` retains the old standalone four-service topology; use it deliberately, not as an override on top of the base file. `/browser` serves the prior dashboard. Existing native browser units and source trees are not restarted by the new native installation.

The file API uses a same-origin custom-header requirement and Origin validation for mutations in addition to existing cookie auth; legacy route CSRF remains unchanged. Secure cookies are an operator HTTPS option and login attempts are throttled per client in process. Defaults are for a trusted single administrator, not public multi-user hosting. Parser processes run as the application account in deployment; general Python document parsing is not independently process-sandboxed. LibreOffice conversion has a stricter filesystem/network sandbox and fails closed when namespaces are unavailable. Docker build/runtime verification is separate from YAML checks; see the report for exactly what ran.

## Legacy browser subsystem (preserved reference)

This describes the server-side browser implementation, including durable writing. It is an evolutionary refactor: FastAPI, SQLite, the parser/providers, Chromium, Playwright/CDP and noVNC remain. No Google Docs API, browser extension, broker or additional production dependency was introduced. Publication/deployment credentials and real worksheets do not belong in this repository.

## 1. Components and responsibilities

```text
Dashboard -> authenticated FastAPI -> SQLite operations/jobs/checkpoints
                                       ^              |
                                  leased worker -------+-> Node command executor
                                                            |
                                                           CDP
                                                            |
                              browser service: Chromium + display + VNC/noVNC
                                               persistent private profile
```

| Path | Responsibility |
| --- | --- |
| `services/api/app/main.py` | Dashboard authentication, uploads/imports, approval, queue submission/status/cancellation/resume, artifact serving and authenticated remote-browser proxy. |
| `services/api/app/dashboard.py` | Existing embedded frontend; five-step workflow, advanced settings, persistent explicit preferences, progress and browser hints. |
| `shared/python/worksheet_core/parser.py`, `models.py`, `media.py` | DOCX/table analysis, answer slots, document context, media inventory and optional OCR. |
| `generation.py`, `llm.py`, `exporter.py` in the same package | Validated draft generation, configured provider transport and separate completed-DOCX export. |
| `operations.py`, `worker.py`, `document_operations.py` | SQLite operation leases, renewing runner and existing analysis/generation/export handlers. |
| `shared/python/worksheet_core/writing.py` | Durable browser reservation, per-answer journal, execution coordination, cancellation, exact-state reconciliation and verified checkpoints. |
| `services/worker/app/main.py` | Serial dispatcher: `browser_write` goes to the writing handler; other kinds retain the existing handler. |
| `services/writer/src/server.js`, `writer-tasks.js` | Private command HTTP API, bounded CDP reconnection and asynchronous single-answer task handles. |
| `services/writer/src/browser-controller.js` | Target selection, snapshot exports, marker navigation, editor-focus guards, replacement and whole-document verification. |
| `typing-plan.js`, `cdp-typing.js`, `services/writer/vendor/man-typer/` | Thin adapter around the pinned portable Man-Typer planner and playback. |
| `services/writer/browser-entrypoint.sh` | Chromium/display/VNC supervisor; sole owner of the persistent profile. |
| `services/writer/entrypoint.sh`, `deploy/` | Writer-only process and independent systemd browser/writer units. |
| `compose.yaml` | Browser-owned network namespace shared by application processes; only dashboard port published. |

## 2. Normal workflow and API contracts

1. **Open browser:** the authenticated dashboard opens the protected noVNC portal. Google login is manual; dashboard and Google sessions are separate.
2. **Confirm document:** `POST /api/jobs/import-current-google-doc` captures a consistent TXT–DOCX–TXT snapshot, saves the original DOCX privately, records its Google identity/exact TXT SHA-256, and queues analysis.
3. **Generate:** the existing worker parses the document, then handles queued draft generation. Neither step writes to Google Docs.
4. **Review/approve:** the user edits and explicitly approves every answer. The API persists validated text. Automatic writing never accepts client-supplied replacement answers.
5. **Apply:** settings are resolved by the writer, displayed, and checked by the existing read-only preflight. `POST /api/jobs/{id}/writing` returns HTTP 202 after an atomic queue/journal/reservation transaction. The worker, not that HTTP request or dashboard tab, owns execution.

Main endpoints:

- `GET /api/browser/status`: connection/editor/authentication hints plus effective deployment typing defaults. A disconnected writer returns a clear unavailable status, not evidence of logout.
- `POST /api/typing-settings`: resolve explicit overrides through the writer's normalization; no separate Python timing defaults.
- `GET /api/jobs/{id}/writing`: durable status, verified count, current sequence, per-entry states, elapsed time and an estimated remaining time. It does not return raw checkpoint text or answers.
- `POST /api/jobs/{id}/writing/cancel`: persist a cooperative cancellation request.
- `POST /api/jobs/{id}/writing/resume`: enqueue explicit reconciliation of a paused/cancelled operation; it does not authorize overwriting divergent text.

The dashboard reconnects through `?job=` and polls the persisted writing state separately from its ordinary action lock. Closing the page never cancels execution. Explicit user typing overrides are stored in the dashboard browser's localStorage, not synchronized across devices. Writer defaults load first; absent preferences do not silently override deployment settings. Browser status refresh is slower while the page is hidden.

The older `/server-browser/apply`, `/prepare` and `/type` APIs remain compatibility/advanced surfaces. The normal dashboard no longer uses synchronous Apply. Legacy Apply retains its batch timeout and does not acquire the new per-answer recovery semantics. Global durable claims block legacy/manual browser mutations while a durable operation owns the browser. Manual focused typing remains weaker than verified marker replacement and must not be represented as equivalent.

## 3. Literal input and Man-Typer

The prior pipeline could select instant entry twice: the dashboard selected/sent `normal`, and the controller injected a `normal` fallback. Both main-path overrides are removed. Only explicitly resolved `normal` requests use bulk insertion; the ordinary path is paced.

The portable modules are vendored byte-exact from `Santa-Claws/man-typer`, branch `behavioral-engine`, commit `876e9582e39bb3bd0411a63e6d5dfaac9e830d63`. See [typing-engine.md](docs/typing-engine.md), its provenance manifest and [third-party notices](THIRD_PARTY_NOTICES.md). Vendoring was chosen because the upstream package is private/unpublished and installing its whole extension or requiring recursive Git checkouts would add unrelated machinery. Hash tests make upstream updates deliberate and reviewable.

Execution uses upstream lazy planning and upstream playback, preserving graphemes and the input UTF-16 sequence. Corrections, temporary substitutions and word previews are forced off, regardless of supplied aliases. A repeatable seed permits deterministic timing tests. The compatibility `createTypingPlan()` still materializes an array; actual execution uses the iterator. Input storage/native segmentation is still O(n); do not claim constant total memory.

`normalizeSettings()` is the authority for deployment defaults and explicit settings. It reads `TYPING_MODE` and delay bounds, and returns normalized effective values. The upstream balanced profile defaults to 70–245 ms; the supplied Compose environment explicitly selects 20–65 ms. These are distinct configurations, not two silent frontend defaults. Inter-answer delay is honored by the Python coordinator between verified answers, with ownership/cancellation checks in at most 100 ms sleep slices.

CDP playback awaits an editor-focus guard before each insertion and checks cancellation before sends and after waits. Focus inspection has a three-second default deadline and checks target/cancellation every 25 ms while waiting. A timeout stops before deletion when possible; after deletion it remains an uncertain partial write. A late readonly focus result cannot resume insertion. Timers are cleaned on every exit. This abandons only the wait for a readonly evaluation, not an in-flight mutation. A separate 25 ms bridge interrupts long planned pauses; already dispatched CDP/HTTP work cannot be revoked. Progress counts acknowledged UTF-16 units, not grapheme counts or a guarantee that Google has synchronized the text.

**Google Docs can change input independently of the engine.** Live probes reproduced straight-quote/apostrophe conversion through Google's smart quotes. The writer never normalizes that difference into success; it reports `EDITOR_AUTOCORRECT` and leaves the entry unverified. Automatic capitalization, spelling correction and substitutions can also interfere. For exact literal input, configure the dedicated automation account's Tools → Preferences appropriately. The application does not silently change those account-wide preferences. Partial edits require reconciliation/restoration, not an automatic undo.

## 4. Document identity, placement and verification

### Baseline

Import exports authenticated **TXT → DOCX → TXT**. The two exact TXT digests must agree before the API accepts the snapshot. TXT normalization removes only an initial BOM and converts CRLF to LF: whitespace, list prefixes and trailing characters otherwise matter. A weak legacy DOCX-context fallback is not accepted as the baseline for new durable writes.

The current-document importer identifies actual focused tabs rather than trusting enumeration order. Writing targets the stored document explicitly. Target identity is rechecked around exports, selection and insertions. A matching tab alone does not prove editor focus.

### Marker selection and focus

Automatic placement supports the literal, case-sensitive `[Answer Here]` marker. The parser recognizes additional structures, but arbitrary blanks/noncanonical markers require mapping or the advanced fallback.

The writer clears Find, waits for a stable empty counter, searches the exact marker, validates one English `ordinal of total` counter, walks backward to ordinal one, and independently confirms the expected remaining count. The selector helper has a whole-operation deadline. Missing, localized or ambiguous controls stop before deletion. Escape closes Find; the writer requires actual editor focus before Backspace deletes the selected canvas range. During insertion it continues checking document identity and editor focus. Losing focus does not cause automatic clicks into an unproven destination.

Each command executes one approved answer. It validates a fresh full source export before selection and compares the entire expected TXT afterward. The first answer reuses that just-validated source read instead of immediately exporting the same source again. Later entries in the legacy batch still require a fresh pre-edit read. Post-edit verification is never removed. The equality loop is bounded by attempts and elapsed time.

### Tabs require a second verification channel

Live probes showed a real document tab (`w:tab` in authenticated DOCX) exported as eight spaces by Google TXT. Comparing literal `\t` directly to TXT wrongly rejects a correct document; treating spaces alone as proof of a tab would wrongly accept a corrupt one.

For tab-bearing answers, the writer compares Google's TXT projection but returns **`verified:false`**, `text_verified:true`, and `requires_structured_verification:true`. Only the durable Python coordinator may complete verification, using a consistent paired DOCX export, matching document identity/TXT hash, and an exact literal DOCX text comparison against the original plus approved replacements. Recovery must repeat that structured check before checkpointing a tab answer. The projection applies only to newly inserted tabs; source text is not generally whitespace-normalized. Legacy batch clients cannot treat a structured-verification request as full success.

## 5. Durable execution, concurrency and recovery

SQLite WAL remains the only queue/database. Additive tables retain a private run payload and expected text, per-entry states/digests/task handles/timing, and a single-browser reservation. The existing per-document claim also protects compatibility paths. A run transaction reserves the browser and inserts the queue item before returning 202; duplicates/conflicts are rejected rather than silently creating another writer.

`OperationRunner` renews the lease in a background thread, defaulting to one third of the lease duration. Ownership includes status, owner and unexpired lease. Expired owners cannot renew, complete or fail. A lost/errored heartbeat sets a lease-loss event; handlers check ownership around side effects. This is cooperative fencing, not revocation of an already dispatched remote command. Use unique worker IDs. Exceptions are logged/persisted as fixed safe details rather than raw document/provider tracebacks.

The Node executor has an in-process browser mutex and a bounded cache of task metadata. Start/status/cancel are short requests; an answer can continue while the initiating connection closes. Task status, cancellation and health remain accessible while a task runs. Node memory is deliberately **not** the durable journal: after a writer restart the Python coordinator inspects the recorded task/document state before deciding anything.

Entry states include pending, writing, verified and uncertain/failed outcomes. A verified checkpoint atomically stores the expected after-state and sequence before the next answer. Completed answers are not replayed. Elapsed timing informs an approximate ETA; it is not a deadline or synchronization guarantee.

Reconciliation rules:

- Known live task: observe/cancel that same task, never submit a duplicate.
- Exact full before-state with no live task: an inspected retry can proceed.
- Exact full after-state: independently satisfy all applicable verification, then checkpoint without retyping.
- Partial text, external modifications, ambiguous state, wrong target or failed verification: pause without editing.
- Cancellation: stop further work and settle/reconcile the active command. Unsettled commands retain the browser claim. There is deliberately no force-clear/abandon shortcut that could allow overlapping writers.

Resume is explicit and follows the state graph, including the inspected cancelled-to-writing path. A partial answer usually needs restoration to an exact known boundary or a new import after safe resolution; it is not arbitrary substring repair. Operator-only legacy helpers remain separate from the durable recovery protocol.

**Writes are not transactional and have no rollback.** A stopped answer may have had its marker deleted or some characters inserted. Collaborator edits can race any observation; full verification detects divergence but does not provide a Google server-side compare-and-swap. No autonomous destructive repair is promised.

HTTP calls have bounded timeouts, not a single 600-second budget for a whole slow worksheet. Default per-answer execution cap is four hours, configurable up to one day with `BROWSER_WRITING_MAX_TASK_SECONDS`. Export requests have explicit per-request timeouts and a bounded total retry window; HTTP 429 uses paced backoff, and transient network/5xx failures have bounded retries. Errors never skip verification. The writer reconnects stale CDP handles with two bounded attempts, coalescing concurrent connection requests.

## 6. Browser persistence and deployment

Browser infrastructure and the writer now have independent lifecycles. The browser supervisor alone owns Xvfb/Chromium/VNC/noVNC and the private persistent profile. The writer attaches through CDP; restarting it does not terminate Chromium. The browser service checks ownership, enforces restrictive permissions and an advisory lock, refuses an existing Chromium singleton rather than deleting it blindly, and restores the previous session. Shutdown verifies the CDP browser PID before requesting `Browser.close`, then stops/reaps its owned children. The supplied browser supervisor requires Node 22 for its built-in WebSocket support.

Read-only inspection of the existing deployment found a consistent persistent profile path, correct ownership/private permissions and loopback controls. It did not establish local profile loss or the cause of Google's previous authentication expiry. The legacy combined service did demonstrably couple writer restarts to the browser/display control group. Google can still expire/revoke a session independently of local persistence.

[Deployment/migration instructions](docs/setup-proxmox.md) cover the independent systemd units and an idle maintenance window. Never start two browsers against the same profile. Back up profile/state privately while stopped, preserve UID/GID/path, and do not remove singleton files from a live browser. Code updates must not silently restart an active writer. Migrating the existing combined browser service requires a controlled browser restart; this is not the same as updating only Node.

Compose shares the browser network namespace with API/worker/writer so loopback CDP/writer/noVNC remains private while the dashboard port alone is published. This avoids adding an unauthenticated cross-container CDP proxy. Recreating the namespace owner can require recreating namespace-sharing services; follow the documented maintenance sequence. Docker runtime/build validation is separate from YAML structural testing.

Browser/auth status uses bounded DOM/connection evidence; `unknown` is not proof of logout, and an editor hint is not proof of permission to modify a particular document. An account chooser yields `account_selection_required` unless an actually focused, signed-in editor is detected. For mixed states the probe disables Playwright's emulated focus before checking actual document focus; a stale background chooser must not override the active editor. Document probes run concurrently with individual deadlines instead of ignoring tabs after an arbitrary first-three cutoff. Temporary inspection sessions are detached after success/failure/timeout, and a late attachment is released without later focus changes or evaluation. This distinction was reproduced after successful production document creation despite old chooser tabs. Manual account selection/reauthentication remains available through the protected browser portal. No Google password storage, cookie importer, automated credential entry or MFA bypass was added.

## 7. Existing parsing/provider/security boundaries

The parser is heuristic, not arbitrary-form understanding. It walks document text/tables, assigns stable slots and distinguishes image requests/manual evidence. OCR defaults off. OCR/media evidence is not currently fed into the draft model: image-only instructional context remains a limitation. The application never generates images or fills drawing/photo/image placeholders. Completed DOCX export is a separate python-docx serialization, not byte-preservation of every Word feature.

Draft generation retains full textual context, validated structured answers and a human approval gate. OpenAI-compatible HTTP transport and subscription-backed Codex CLI remain. Codex must be separately installed/authenticated in an isolated home; large prompts use stdin. Compose does not provision that login or every Codex-specific setting. The worker's provider configuration is decisive for queued generation. There is no independent browsing/research agent or token-aware chunking.

Dashboard authentication is single-administrator bcrypt plus random expiring SQLite sessions; no built-in TLS, login throttling or explicit CSRF-token layer was added. Cookies remain HttpOnly/SameSite=Lax with `secure=False`; review proxy/TLS hardening before remote use. noVNC portal access remains session-bound and expiring. Raw writer/CDP/VNC endpoints are unauthenticated private capabilities, not public APIs. Profile/state/checkpoint databases contain sensitive content and must stay outside Git.

Chromium still uses `--no-sandbox` in the supplied restricted-container launcher. Service isolation and no-new-privileges do not restore Chromium's sandbox. Review that deployment decision; do not expose this prototype directly to the Internet. See [SECURITY.md](SECURITY.md).

## 8. Tests, evidence and review

Run `make test`, `make lint` and `make compose-config` after installing the documented development dependencies. Most regression tests use generated documents, real temporary SQLite databases, fake provider/browser boundaries and local HTTP servers. Upstream portable-engine tests also exercise its optional features, but the worksheet adapter always disables text-altering effects. Counts, final results and limitations belong in [the refinement report](docs/refinement-report.md).

Live acceptance is opt-in and uses only newly created ownership-recorded Google Docs. `scripts/durable_google_docs_fixture.mjs` prepares/restores an owned fixture; `scripts/durable_browser_acceptance.py` exercises real import/analysis/approval/queue/worker/writer with a deterministic draft provider, observes intermediate typing, closes the dashboard client, and checks persistence/final contents. It is not a real-model-generation test. Set private report paths and `E2E_CDP_URL`/`BROWSER_WRITER_BASE_URL` explicitly as needed. `E2E_LITERAL_QUOTES=1` exercises the account-preference-sensitive quote case. Never commit generated DOCX, reports, screenshots or cloud identities.

Review priorities: malformed completion receipts; tab-vs-spaces structural verification; losing a lease during an in-flight insertion; active-task recovery after writer loss; source divergence; cancellation-settle timeouts; focus theft/localized Find UI; profile ownership and graceful shutdown; portal expiry; private control ports; and differences between isolated synthetic evidence and live Google behavior. A server reboot and an authenticated Google-session restart require separately documented evidence, not inference from unit tests.
