# Durable browser writing

## Integration contract

`worksheet_core.writing.WritingStore(database_path)` adds three SQLite tables without changing existing job/operation rows. Initialize the normal `JobStore` first (it creates jobs, events, operations, and `automatic_write_claims`).

- `enqueue(job_id, payload) -> status`: requires an approved/DOCX-ready job, the imported document URL and exact lowercase SHA-256 baseline, canonical ordered entries, and **already resolved/validated effective settings**. API code must obtain effective defaults from `POST /typing-settings {}` and merge/validate the user's choices before enqueueing. Workers never re-resolve settings. Payloads are private database data, not operation-queue payloads.
- `status(job_id) -> dict | None`: public fields are status, operation_id, completed, total, current_sequence, entries (sequence/slot_id/status only), cancel_requested, error_code, elapsed_ms, estimated_remaining_ms, settings. No document text or approved answer is returned. ETA is an approximate elapsed-per-verified-answer estimate; it is unknown before the first checkpoint. Elapsed time is wall time since first execution, including interruptions.
- `cancel(job_id) -> status`: sets a durable flag. A running worker cancels the Node task and waits for terminal status/absence before releasing claims. Cancellation is not rollback. A queued cancellation is consumed by the worker without a mutation.
- `resume(job_id) -> status`: accepts paused/cancelled work only after its prior queue operation is terminal. It queues inspection; it never blindly retries typing. Busy/invalid states raise `ValueError` (API maps to HTTP 409).

`BrowserWritingHandler(store_or_database_path, *, queue=None, request=None, poll_interval=0.1, writer_url=None, max_task_seconds=None, document_export=None)` is callable with the existing `Operation` dataclass. Injectable `request(path, payload)` returns a dictionary and raises on HTTP failures; unknown tasks must raise an exception with `.status_code == 404` or an `httpx.HTTPStatusError` carrying response status 404. Default transport uses `BROWSER_WRITER_BASE_URL`, falling back to `http://127.0.0.1:3100`; requests have a 15-second HTTP timeout, except TXT snapshot requests at 30 seconds. These bound individual RPCs, not an answer or the whole job. There is no whole-job 600-second HTTP request.

The worker entrypoint dispatches `browser_write` to this handler and preserves `DocumentOperationHandler` for all other operation kinds. Queue lease renewal remains the runner's responsibility. The handler checks `queue.is_owned` (or compatible `owns_operation`, then SQL fallback) around every RPC and fences checkpoints under a SQLite write transaction. Lost ownership permits only best-effort cancellation of its known Node task; no further exports, typing, or durable checkpoints.

## Invariants and checkpoints

Enqueue transactionally inserts the queue operation, private payload and ordered entries, sets job `BROWSER_WRITING`/`auto_apply_started`, records an event, and acquires both a singleton browser claim and the existing document claim. Only one asynchronous job can hold this browser at a time. Existing legacy claims block enqueue even for other documents. Claims survive a crash or uncertain transport failure.

Store connections commit or roll back their transaction and always close. Job state changes validate the central transition graph; same-state checkpoint events remain allowed. `CANCELLED -> BROWSER_WRITING` is the explicit durable-resume edge, not permission to retry a cancelled mutation blindly: Resume requires a stopped prior operation and queues exact-text inspection.

**Legacy API integration requirement:** `JobStore.claim_automatic_write()` must also reject an existing `browser_writing_claim` under its own `BEGIN IMMEDIATE` transaction. Its original document-only claim already excludes the same document, but cannot exclude another document during the gaps between asynchronous answers. The API owner must add this reciprocal global-claim check; the worker module deliberately does not edit API code. The API should likewise honor this claim before advanced/manual browser mutations.

Before any edit, the handler exports exact TXT, validates document identity and digest, compares the imported source baseline, checks canonical anchor count, and durably stores expected text. Before every answer it exports again and requires the complete expected text, not a substring/count-only match. A new UUID task ID, before/after digests, and `writing` status are committed **before** submitting the Node task. Each Node task contains one answer with sequence 1; Python's durable sequence stays stable across retries.

Normal non-tab completion trusts only the strict Node full-text-verification contract (`completed`, `verified: true`, exactly integer `[1]`, no structured-verification requirement). Literal-tab answers require both verification channels described below. Checkpoint transaction commits per-answer verified time/digests, next expected text, and a content-free audit event. Status progress advances once per verified answer, not once per dispatched request. Final normal completion uses the verified result without an extra final TXT export.

Python honors persisted `interAnswerDelayMs` between verified answers, since each Node task now contains only one answer. It never delays the first answer. It waits only the remaining interval since the previous durable verification, in slices no longer than 100 ms, checking ownership and cancellation between slices. Recovery does not repeat an already elapsed interval. A fresh exact-text snapshot after the pause catches edits during waiting. The 100 ms slice bounds the sleep, not SQLite/RPC latency.

## Literal tabs: two independent verification channels

Google Docs can preserve a real literal tab (`<w:tab>` in its DOCX export) while representing that same tab as **eight spaces in TXT export**. TXT alone therefore cannot distinguish a correctly inserted tab from eight actual spaces. Approved answers remain literal and unchanged; this is an export representation rule, not permission to substitute spaces while typing.

For each newly inserted answer, `_after_txt` replaces only that answer's `\t` characters with eight spaces when constructing expected TXT. It never normalizes whitespace or tabs in the original imported TXT or previously persisted text. Before/after SHA-256 checkpoints and all recovery comparisons use that precise expected TXT representation.

For a tab-containing answer, the only accepted normal Node completion is:

```json
{"status":"completed","verified":false,"text_verified":true,"requires_structured_verification":true,"completed_sequences":[1]}
```

This means TXT passed, **not** that the answer is verified. Python must additionally export DOCX before advancing the durable checkpoint. `document_export()` is an optional zero-argument injectable callable returning `(docx_bytes, document_id, paired_txt_sha256)`. Its default uses `GET {writer_url}/browser/current-document.docx` with a **60-second HTTP timeout**, reading `x-google-doc-document-id` and `x-google-doc-source-sha256`. The endpoint must capture a consistent TXT–DOCX–TXT snapshot. Python validates the exact target document ID and paired TXT digest against expected-after TXT **before opening either DOCX for comparison**. Lease ownership is checked around this extra RPC and again in the checkpoint transaction.

The second channel reconstructs expected literal text from the job's original `source_path` DOCX using existing `python-docx`. It walks body paragraphs and table cells in document order, recursively including nested tables, preserving every `Paragraph.text`, tabs, line breaks, whitespace, and empty paragraphs; paragraph texts are joined with LF. Merged positions referencing one cell are traversed once. It applies approved answers for the verified prefix plus the current entry by first-marker replacement, without changing their literal tabs. The exported DOCX must match this entire literal body text exactly. There is no stripping, whitespace folding, tab expansion, lossy worksheet parser, or substring-only check in this channel. DOCX files are read, never rewritten; images/layout are not modified or claimed verified by this text comparison.

On exact-after TXT recovery of a tab entry (including a restarted Node process with no task record), Python repeats literal DOCX verification before checkpointing. Cancellation checkpoints use the same rule. Recovery after all answers were checkpointed rechecks literal DOCX if any answer contained tabs before marking the job completed. A DOCX/identity/digest mismatch, unreadable source/export, or export error pauses with `STRUCTURED_VERIFICATION_FAILED`, retaining claims for safe reconciliation. Malformed Node completion flags pause with `UNVERIFIED_RESULT`. Neither failure starts a replacement answer or logs document/answer contents. Non-tab jobs need no DOCX export and retain their existing protocol.

Normal Node `failed` receipts propagate only these exact safe `error_code` strings: `EDITOR_AUTOCORRECT`, `EDITOR_FOCUS_LOST`, `SOURCE_CHANGED`, `EXPORT_FAILED`, `TARGET_MISMATCH`, `ANCHOR_COUNT_MISMATCH`, `REPLACEMENT_FAILED`, and `PREFLIGHT_FAILED`. Unknown/missing codes fall back to `UNVERIFIED_RESULT`; raw browser error text is never persisted or exposed. No account preferences are changed to work around editor autocorrection.

## Recovery and interruption

A reclaimed or resumed operation with a persisted task ID queries/polls **that ID first**. It never starts a second task while the previous task is running. After terminal status or confirmed absence, it independently exports TXT:

- Exact expected-after: checkpoint without repeating the answer.
- Exact expected-before: safe to create a fresh task and retry.
- Anything else: pause with `DOCUMENT_CONFLICT`; do not edit.

Recovery after the final checkpoint also checks current complete text before marking the job completed. Unknown response shapes and transport failures pause conservatively with fixed safe diagnostics. They never expose raw response/exception strings. Unsettled tasks retain the browser/document claims until resumed reconciliation.

Per-answer stale-task budget is `min(cap, max(120, answer_length * (maxDelayMs / 1000 + 1) + 120))` seconds, measured from the durable task-start timestamp. The default cap is **four hours (14400 seconds)**, permitting a 10000-character answer at 1000 ms per character with additional slack. Set worker environment `BROWSER_WRITING_MAX_TASK_SECONDS` to override the default, or pass `max_task_seconds` explicitly (takes precedence). Caps must be finite, strictly positive, and at most 86400 seconds; zero, negative, boolean, invalid, NaN, infinite, or larger values fail at construction. A job containing many answers has no fixed whole-job deadline; queue heartbeats must continue throughout execution and inter-answer waits.

A running task that exceeds its budget is cancelled, allowed up to 45 seconds to settle, then paused. A task already terminal/absent can still be reconciled after that budget. If cancellation/status RPCs fail or the task does not settle, claims remain held. Cancellation checkpoints are fenced under the same live-lease transaction as other durable checkpoints, so a stale owner cannot mark a successor's entry uncertain.

Partial-character cancellation can leave the document different from both exact before and exact after. Resume then pauses without mutation. Restore the document to the exact known checkpoint (using Google Docs version history or carefully reviewed manual restoration), or reimport the changed document as a new job and review its answers. The system does not delete prefixes, guess cursor placement, overwrite collaborator changes, or roll back Google Docs edits. A retained uncertain claim should be reconciled through Resume before starting other browser writes; never clear it merely because a dashboard closed.

Reimporting does not bypass a retained uncertain browser claim, even for another document. Settle/reconcile the old task first; after restoring the exact checkpoint, explicit Resume can safely continue. There is no automatic abandon/force-clear control.

These SQLite checkpoints contain full TXT and approved answers. Protect the existing application data directory and backups accordingly; this change does not encrypt the database. Text verification does not verify image/layout preservation and cannot prevent simultaneous human/CDP clients from modifying the document.

## Automated verification

`tests/test_durable_writing.py` uses real temporary SQLite databases and an injected asynchronous Node-protocol boundary, with synthetic worksheet text only. It covers enqueue/exclusivity/privacy/persistence, per-answer progress, cancellation/resume/partial-text conflict, lost leases, process interruption with exact-before/after/running/unknown task recovery, strict completion validation, stale-task cancellation, worker dispatch, and bounded HTTP transport configuration. These tests do not represent a live authenticated Google Docs/browser acceptance run.

```sh
PYTHONPATH=shared/python:services/api:tests .venv/bin/python -m pytest tests/test_durable_writing.py -q
```
