# Architecture refinement — implementation report

## Delivery state

Implemented on `feat/reliable-browser-writing` and subsequently deployed after explicit approval for the idle maintenance migration. The separate local private checkout was left untouched. Review the development branch rather than assuming `main` matches the deployed refinement.

The refactor retains FastAPI, Node, SQLite, the existing document/provider workflow, Playwright/CDP, Chromium and noVNC. No production dependency, message broker, database or frontend framework was added.

## What was wrong and what changed

| Previous problem | Implemented change |
| --- | --- |
| Dashboard sent instant mode and controller injected an instant fallback. | Writer-authoritative effective settings, paced dashboard default, explicit persisted overrides, and no controller instant injection. |
| Local planner duplicated typing behavior and materialized execution actions. | Pinned portable Man-Typer planner/playback, streaming execution, grapheme-safe input, deterministic seeds, and forced-disabled text-altering effects. |
| Writer service owned Chromium/display/VNC as children. | Independent browser supervisor and systemd unit; writer attaches through CDP. Profile ownership/permissions/locks and graceful shutdown are checked. |
| Whole writes depended on long HTTP requests and in-memory batch progress. | Existing SQLite queue now handles `browser_write`; short start/status/cancel commands coordinate each answer independently of the dashboard connection. |
| Lease expiry could allow another worker to reclaim a legitimate long operation. | Background renewal, ownership/expiry checks, bounded heartbeat cleanup and fenced checkpoint updates. |
| Completed answers were not durably checkpointed until the whole batch ended. | Durable per-answer journal with expected before/after digests, task handles, verified timestamps and exact-state recovery. |
| A per-document legacy claim did not protect another document between asynchronous answers. | Single-browser durable reservation plus transactional legacy exclusion and guarded advanced mutations. |
| CDP connection caching did not recover stale handles. | Two bounded, coalesced connection attempts and separate connection/editor/auth hints. |
| Matching a document did not prove its editor retained focus. | Guard before marker deletion and an awaited editor-focus/identity check before each insertion. |
| Export failures were poorly classified, and duplicate reads added latency. | Explicit read timeouts, bounded 429/network/5xx retries, stage timing, reuse of the just-validated initial source, and fixed safe error codes. |
| Google smart quotes changed approved punctuation. | Live repro, fail-closed `EDITOR_AUTOCORRECT` diagnosis and actionable UI guidance. Account-wide preferences are not silently changed. |
| Correct literal tabs failed TXT comparison because Google exported them as spaces. | TXT projection is not called full verification; a consistent paired DOCX and exact literal-document check are required before tab checkpoints, including recovery. |

## Architectural decisions

- **Vendor the portable engine at an immutable commit:** upstream is not a published reusable npm package. A submodule would pull in an unrelated extension and add checkout/update failure modes. Byte-exact modules, license, provenance hashes and tests preserve an explicit upgrade boundary.
- **Keep durability in Python/SQLite:** Node owns bounded browser commands, navigation and playback, not a second durable queue. Its task cache may disappear on restart; the Python journal inspects actual state rather than assuming a missing handle means no edit occurred.
- **Keep strong verification:** marker counts alone cannot prove correct placement. Whole TXT equality remains; tabs additionally require DOCX evidence, not whitespace normalization into success.
- **Separate lifecycles without exposing CDP:** host systemd services have a one-way browser dependency. Compose shares a browser-owned network namespace and publishes only the dashboard. Recreating that namespace owner is a documented maintenance operation.
- **Recover conservatively:** exact-before/exact-after boundaries can be reconciled; divergent partial text is never repaired by guessing. In-flight remote commands cannot be fenced retroactively. Unsettled commands retain their reservation rather than enabling a force-clear shortcut.

## Verified results

Final regression gate:

- **208 Python tests passed**, one existing Starlette/httpx deprecation warning.
- **105 Node tests passed**, no failures/skips.
- `make lint` passed, including Python compilation, Node checks, entrypoint shell syntax and whitespace checks.
- `make compose-config` passed its YAML structural fallback. Docker is unavailable; this is not a container build/runtime pass.
- `npm audit --prefix services/writer --audit-level=low` reported **zero known vulnerabilities**. This is an npm audit, not a Python dependency audit.
- Source hygiene checks covered 100 candidate files: no private deployment markers/live fixture identities or forbidden runtime artifacts, no broken relative documentation links, and no detected leaks from a redacted Gitleaks tree scan. This is a point-in-time scan, not a guarantee against all future vulnerabilities or disclosure.

The Python suite includes real temporary SQLite journals/leases, runtime-generated DOCX, state transitions, recovery, ownership loss, cancellation, malformed receipts, tab-versus-spaces counterexamples, external edits and UI JavaScript execution. Node tests cover actual upstream provenance/planning/playback, Unicode/graphemes, long streaming input, cancellation, target/focus guards, bounded exports, HTTP task execution, settings and completion validation. Optional mistake/preview tests exercise upstream code only; worksheet execution forcibly disables those features.

### Live Google Docs acceptance

Tests used an isolated local writer attached through a private tunnel to the existing signed-in server browser. Only newly created ownership-recorded disposable documents were mutated. Two different documents were exercised consecutively. The application stack used real import/analysis/approval/SQLite/worker/CDP/export paths and a **deterministic draft provider**, not a real model-generation request.

| Scenario | Result |
| --- | --- |
| Full queued worksheet, two answers | Passed; independent final TXT and literal DOCX assertions. |
| Incremental paced text | Intermediate acknowledged progress observed, not just a terminal completion. |
| Unicode, combining accent, emoji, multiline answer | Passed live. |
| Literal tab | Passed live with independent DOCX evidence; a TXT-only spaces match is insufficient. |
| Dashboard client closed during execution | Passed; worker continued. |
| API recreated against the same persisted data | Passed; verified progress retained. |
| Cancellation during entry | Passed; partial answer was not marked verified. |
| Explicit resume after restoring the disposable source boundary | Passed; two final verified answers, exact final contents and no duplicates. |
| External edit after approval, before worker execution | Passed; `DOCUMENT_CONFLICT`, zero answers written, external note preserved. |
| Isolated writer restarted while Chromium stayed running | Browser instance identity remained unchanged and the signed-in editor remained available. Production writer service was not restarted. |
| Approved production browser/service migration | Completed with private offline backups, the same browser account/HOME/profile, and isolated Node 22 for browser/writer services. One restored editor retained a signed-in hint; another document and new-document creation required Google's account chooser. |
| Production writer-only restart after migration | Passed; browser-instance identity remained unchanged. |
| Deployed dashboard and protected remote browser | Authenticated dashboard/new controls/status and noVNC HTML passed; the WebSocket transport delivered the real RFB protocol banner. Temporary test sessions were revoked afterward. |
| Deployed worker and real model | A runtime-generated synthetic upload was analyzed and generated two real-provider drafts: `Trial A` and `4 cm`. No Google document was written by this test. |
| Complete production Google Docs workflow after login | Passed on a newly created disposable document: actual import, deployed worker analysis/real-provider generation, explicit approval, preflight, queued writing and two verified answers. Observed checkpoint counts `[0, 1, 2]`, ten intermediate progress observations, exact final TXT and independent literal DOCX/tab validation. |
| Consecutive production stress worksheet | Passed after an initial fail-closed selection pause was inspected against the exact original text. Actual cancellation, operator restoration of the owned fixture, explicit resume, two verified answers, eight concurrent health checks and exact TXT/literal DOCX assertions passed. No duplicate answers or writes to existing user worksheets. |
| Stale background account-chooser warning | Reproduced after new-document creation worked. Status now distinguishes an actually focused signed-in editor from a genuinely active/unresolved chooser, without closing user tabs or entering credentials. |
| Google smart quotes enabled | Negative test reproduced transformed text; strict verification stopped safely. No positive literal-quote pass is claimed with those preferences enabled. |

The regular tab-bearing live run took **143.718 seconds**, with measured typing stages of **1483 ms and 725 ms**. The cancellation/restoration/resume run took **190.268 seconds** including recovery and verification. Exports, synchronization and snapshot coordination dominate total time; these are tiny-workload observations, not a general benchmark. Some export reads incur bounded retries. Completed Node command durations are now frozen at completion rather than increasing with later status reads.

### Not verified live

- Server reboot. A controlled browser restart was performed during migration, with mixed Google account/session outcomes as described above; complete Google authentication restoration is not claimed.
- Writer crash halfway through an active live answer; recovery is covered with injected failures/journal reopen tests, while real writer-only restart was exercised idle.
- Docker image builds or running Compose containers.
- Very long/slow worksheets against Google, every layout/table variant, localized Find controls, or automatic expiry/revocation of Google authentication.
- New image/OCR context behavior or a full security-hardening assessment.


## Reproduce

Install dependencies as described in `README.md`, then run:

```sh
make test
make lint
make compose-config
npm audit --prefix services/writer --audit-level=low
```

Opt-in live tests require an already signed-in private browser and an isolated writer. Supply private report paths outside the repository:

```sh
E2E_CDP_URL=http://127.0.0.1:9222 \
  node scripts/durable_google_docs_fixture.mjs prepare /private/reports/fixture.json

E2E_CDP_URL=http://127.0.0.1:9222 \
BROWSER_WRITER_BASE_URL=http://127.0.0.1:3100 \
  python scripts/durable_browser_acceptance.py /private/reports/fixture.json
```

Before repeating a fixture, use its ownership-checked `restore` command. `E2E_CANCEL_RESUME=1` exercises cancellation plus explicit restoration/resume. `E2E_EXTERNAL_EDIT=1` exercises preservation of an outside edit. `E2E_LITERAL_QUOTES=1` deliberately exercises preference-sensitive ASCII quotes. `E2E_SKIP_TAB=1` isolates the non-tab path. These helpers modify real disposable Google documents; do not run them against existing user worksheets or publish their reports.

## Deployment/migration

Follow [setup-proxmox.md](setup-proxmox.md) for the detailed systemd and Compose sequences. Important requirements:

1. Install the new source/vendor tree and dependencies in a controlled deployment directory; use Node 22 for the supplied browser supervisor.
2. Back up SQLite and the credential-bearing browser profile privately. Record its actual path/UID/GID, verify no write is active, and plan an idle maintenance window.
3. Stop the legacy combined service gracefully before introducing the browser unit. Never start two Chromium instances against the same profile and never delete an active singleton lock.
4. Start the browser service with the same persistent profile, then the writer-only unit and updated API/worker. Verify CDP/remote-control bindings remain private and check the Google session through the protected portal.
5. Schema additions are initialized idempotently by the stores. Keep API and worker versions aligned. Legacy jobs without an exact source digest require reimport for durable writing; unresolved old claims need inspection, not deletion.
6. Run a fresh disposable worksheet before relying on production writes. Verify writer-only restarts preserve the browser instance. Test a full browser restart/reboot separately when authorized; Google may still require reauthentication.

The initial isolated-test SSH tunnel and writer were stopped and only ownership-recorded test tabs were closed. Production migration was subsequently approved and completed through the existing Proxmox console-management route because direct container SSH stalled after its banner. No server reboot or SSH authentication-policy change was made.

Private offline profile/data/application/unit backups were created and their hashes verified before replacing code. The existing browser account, HOME, profile path and sensitive permissions were preserved. Node 22 was installed in an application-specific runtime directory and selected only for the browser/writer units; the global Node installation and provider-worker environment were not replaced. Curated public source permissions were normalized to service-readable modes after an import preflight exposed root-only edited files; no broad chmod was applied to profiles, secrets or application data.

All four services reached active/running state. The production HTTP health endpoint returned 200, authenticated status reported paced defaults, and the remote-browser transport passed. A writer-only restart preserved the new browser instance. Google initially required account selection; subsequently new-document creation and a full production worksheet completed successfully after the user's login. A signed-out label in an old chooser was stale, not proof that the new login had failed. Status now uses actual focused-editor evidence for that mixed case. Google may still require manual selection/reauthentication in future; no unconditional session-restoration guarantee is claimed.

## Remaining limitations and next improvements

- A user/account can enable Google text transformations that change approved literal text. The application diagnoses and stops; it does not bypass those rules or silently change account preferences.
- Partial writes are not transactions and cannot be rolled back safely. Restore a known boundary before resume; unsettled reservations intentionally have no force-clear UI.
- Cancellation is prompt in engine waits, but cannot revoke already dispatched CDP, SQLite or HTTP operations. Lease ownership is cooperative, not Google-side transactional fencing.
- Authentication hints are not proof of edit permission or a guarantee against Google expiry. Profile persistence cannot prevent provider-side logout.
- Browser UI selectors/counters remain English-specific; arbitrary blank-box placement is not automated.
- Text checks are not bytewise snapshots of every image, layout or unsupported Word feature. The application does not generate/fill image placeholders, and the new tab check is a literal-text check rather than a complete media/layout diff.
- Private deployment remains essential: unauthenticated control endpoints, Chromium `--no-sandbox`, TLS/cookie/CSRF/login-hardening debt and external network dependencies remain.
- Further performance work should target safely redundant snapshot/coordination overhead, with end-to-end correctness proofs. Do not remove per-answer verification to improve a benchmark.

## Follow-up: bounded editor-focus waits

A focused regression reproduced a never-resolving renderer evaluation that could keep the writing command waiting indefinitely. The focus guard now has a default three-second timeout plus 25 ms cancellation/target polling while the readonly check is pending. Timeout before marker deletion reports no mutation; timeout after deletion remains uncertain and cannot yield verification. A late-resolving check cannot subsequently insert text. The fix does not attempt to revoke already dispatched mutating CDP commands.

Tests observed the missing timeout and cancellation failures before the fix, then passed timeout, prompt cancellation, and late-result/no-insertion cases. The focused cancellation case completed in approximately 26 ms with injected browser responses; this is not a live renderer-crash or a hard real-time scheduling guarantee. Google sign-in remains distinct from dashboard login. Subsequent production acceptance demonstrated that an old chooser's signed-out label can be stale: actual creation and filling succeeded after login. Authentication-status regression tests now cover both an active chooser and a valid focused editor with stale chooser tabs in the background.

The mixed-state status probe also cleans temporary CDP sessions on timeout. A regression exposed cleanup deferred behind a never-resolving evaluation; cleanup now belongs to the outer deadline scope. A session arriving after the deadline is detached without sending later focus commands or evaluating the page, preventing periodic health polling from accumulating abandoned inspection sessions.

A further regression covered a focused editor after the first three document tabs. Health inspection now probes document tabs concurrently under the existing per-probe deadlines, so successive worksheets do not make the active editor disappear from status or multiply timeout waits serially.

## Follow-up: capacity and actionable preparation failures

The consecutive live stress run initially paused before deletion with `PRE_REPLACEMENT_FAILED`. Inspection confirmed the full original text was unchanged. Resource measurements also showed a constrained 2 GiB guest, nearly exhausted 512 MiB swap and substantial memory/I/O stalls while the host had available RAM. Only this application's memory limit was raised online to 4 GiB; its effective ancestor cgroup limit was verified and swap capacity was left unchanged. Chromium was not restarted. This addresses observed capacity pressure, not a claim that every historical Google/export failure had the same cause.

Afterward a read-only selection probe completed within the existing eight-second deadline. The paused test was explicitly resumed only after exact-before-state inspection, then exercised real cancellation, restoration of the disposable source boundary, and safe resume. The finished run observed checkpoints `[0, 1, 2]`, 103 intermediate progress observations, eight health checks during execution, and exact final TXT/DOCX equality including a literal tab. The app did not perform destructive automatic restoration; the test operator restored only its ownership-recorded fixture.

The worker now preserves the fixed, known-safe `PRE_REPLACEMENT_FAILED` code instead of reducing it to `UNVERIFIED_RESULT`. The dashboard explains marker/target preparation and that Resume verifies the known state before retrying. Unknown or arbitrary error content is still redacted. Backend and executed-JavaScript regression tests failed before this mapping/guidance fix and passed afterward.
