# Google Docs replacement and opt-in live testing

For architecture and detailed failure semantics, see [TECHNICAL.md](../TECHNICAL.md). Normal unit tests require neither Google credentials nor real documents.

## Private writer API

The writer binds to `127.0.0.1:3100` by default. These are privileged internal endpoints, not public APIs.

### Snapshot import

`GET /browser/current-document.docx` reads the actually focused Google Doc. It disables Playwright's per-tab focus emulation when resolving focus; ambiguous current-tab identity fails closed.

The controller captures **TXT → DOCX → TXT** using the authenticated browser session. It accepts the pair only when the before/after TXT SHA-256 values match. TXT hashing removes only a leading BOM and normalizes CRLF to LF; it preserves bullets, spaces, tabs, and trailing newlines. The response includes:

- `x-google-doc-document-id`
- `x-google-doc-source-sha256`

The API stores the document identity and exact TXT baseline hash with the imported job. Comparing DOCX-parsed text directly to Google TXT is unsafe: export-added list markers can differ without the source having changed.

### Read-only preflight and automatic apply

Both endpoints accept the same request shape:

```json
{
  "targetUrl": "https://docs.google.com/document/d/DOCUMENT_ID/edit",
  "sourceTextSha256": "LOWERCASE_SHA256_OF_IMPORTED_GOOGLE_TXT",
  "entries": [
    {"sequence": 1, "slot_id": "unique-slot-id", "anchor": "[Answer Here]", "answer": "Reviewed answer"}
  ],
  "settings": {"mode": "normal", "interAnswerDelayMs": 0}
}
```

`POST /browser/preflight` checks request/settings validity, the already-open target document, exact source baseline, and complete marker mapping. It does not navigate, focus, delete, or type. Success:

```json
{"status":"ready","documentId":"DOCUMENT_ID","entry_count":1,"source_verified":true}
```

`POST /browser/replace-anchors` repeats the shared preflight checks before editing. Only an explicitly prepared document ID is selected; CDP tab enumeration order is not used as a current-document signal. Entries must:

- Number 1–100 in actual document order, with contiguous integer sequences starting at 1.
- Have unique, nonempty slot IDs and the exact canonical `[Answer Here]` anchor.
- Account for every remaining canonical marker.
- Contain nonempty approved answers within the writer's length/control-character limits. Answers cannot contain the canonical marker.

For each replacement, the writer clears/reopens Google Find, waits for stable results, and checks the exact expected total. It navigates the real **Previous** control until the counter is **1 of N**, then reconfirms it. Find-input focus is restored before Escape hands the selected range back to Docs. A real Backspace key deletes the selected marker before Unicode-safe CDP insertion: `Input.insertText` alone does not reliably replace Docs' canvas selection.

Success is returned only after each entire exported document matches the expected text:

```json
{"status":"completed","verified":true,"completed_sequences":[1]}
```

The dashboard calls the authenticated API's read-only preflight route before starting Apply. Preflight failure leaves approved drafts intact. Apply failures are conservative: uncertain writes require target review rather than blind replay.

### Errors and concurrency

Failure responses retain `error` and add an `error_code`. When the controller can prove it, they include `stage`, `mutation_started`, and verified-only `completed_sequences`. Unknown unannotated controller failures do **not** assert that no editing occurred. Mutation is marked immediately before Backspace, not after insertion.

All `/browser/` routes share one per-server lock. External humans, other CDP clients, and separate writer instances are outside that lock; reserve exclusive use during Apply. The API also uses a durable document claim for automatic writes and records sanitized settings/error codes without recording answer text in job events.

## Verification and limitations

- Full-text verification is stricter than counting markers or finding answer strings. It detects a correct answer placed at the wrong marker.
- Reads are paced. TXT and DOCX exports retry HTTP 429 with bounded exponential backoff and numeric `Retry-After`; general network/5xx retries and HTTP-date `Retry-After` handling are not implemented.
- Writes are fail-stop, **not rollback/transactional**. A later export failure can occur after an answer was saved. Never resend the original batch without reconciling actual saved text.
- `scripts/refresh_google_doc_baseline.py` is an operator-only recovery tool. It restores approval only after original/current parsed text and answer locations, exact TXT baseline when available, embedded-media bytes, and image placements pass its checks. It does not edit Google Docs.
- `scripts/resume_approved_google_doc.py` provides a read-only exact-prefix reconciliation helper. It is **not** a complete automated resume service. An operator must separately prove the source identity/media and verify any remaining-only write.
- Per-entry text verification does not itself prove image-byte preservation. DOCX-media checks are a separate acceptance step. No images, drawings, or photo requests are generated or filled.
- Only canonical text markers are automatic targets. Blank table cells and alternate marker formats are rejected rather than guessed.

## Run the tests

From the repository root after installing Python and Node dependencies:

```sh
make test
make lint
make compose-config

# Describe the synthetic fixture without contacting Google:
node scripts/google_docs_e2e.mjs --manifest
```

On the isolated deployment host, with a signed-in persistent browser and no active writer operation:

```sh
# Fresh three-question document; actual writer endpoint and independent read-back:
node scripts/google_docs_e2e.mjs

# Eight sections, repeated markers, long virtualized document, stale Find index:
E2E_COMPLEX=1 node scripts/google_docs_e2e.mjs

# Fresh document plus real analysis/provider/review/apply API pipeline:
python3 scripts/google_docs_api_e2e.py
```

The API test is an operator/root-only harness: it creates a short-lived local dashboard test session in SQLite, then removes it in `finally`. It uses explicitly reviewed fixture answers for writes, after checking real generated drafts against fixture facts. It does not expose a public session-creation endpoint.

The harness creates new documents and records their IDs in private run manifests before mutating their content. Repeated runs close only tabs whose IDs are already recorded as suite-owned. Cloud files are left intact; there is no title-based deletion or general cloud-cleanup command. Never run against personal documents as fixtures.

Set `E2E_REPORT_DIR` to a private directory. The default is under the operator's home cache directory. Reports use mode 0600 and can contain synthetic source/answer content and test-document identifiers; they must not be committed or attached publicly. Do not copy Google cookies, browser profiles, runtime databases, real worksheets, or screenshots into the repository.

Google Docs virtualizes rendered pages: two visible page canvases do not mean a document has only two pages. The complex fixture checks page offsets after moving to the end rather than relying only on DOM element count.

## Deploy without losing sign-in

The entrypoint uses `node --watch src/server.js`. Copy writer source changes only while idle and allow the Node worker to reload without intentionally restarting Chromium. Never deploy during typing. Full writer-service restarts restart Chromium and may require sign-in again.

A crashed page can block Playwright's initial CDP attachment even while the browser-level endpoint responds. Inspect the actual desktop before assuming authentication failed. Reopening only the already-saved crashed document tab can recover a renderer without restarting the whole browser; verify the saved document before any further writes.

## Release verification

Release preparation passed **91 Python tests**, **53 Node tests**, and lint. Live acceptance covered contextual questions, Unicode/multiline text, repeated anchors, a deliberately stale Find index, and a multi-page synthetic worksheet. A separately authorized field run also compared the complete saved text and embedded image bytes/placements. Exact document IDs, private deployment addresses, runtime reports, and real worksheet content are intentionally omitted here.

Intermittent export failures have occurred, and some historical upstream causes could not be reconstructed. A successful field run or test suite is not a guarantee of reliability for every layout, account, Google UI revision, or network condition.
