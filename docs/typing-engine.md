# Portable typing engine

## Source and audit

Worksheet Filler uses the actual portable Man-Typer engine from
<https://github.com/Santa-Claws/man-typer> at immutable commit
`876e9582e39bb3bd0411a63e6d5dfaac9e830d63`, not the former reduced approximation.
The upstream package is private (not a published registry dependency). We vendor
only its five portable `src/*.js` modules and MIT license under
`services/writer/vendor/man-typer/`. No extension, clipboard access, manifest,
icons, external runtime dependencies, or browser lifecycle code is included.

Audit covered all portable modules, README, behavioral-engine documentation, and
upstream planner/playback tests. The upstream planner includes correlated tempo,
Unicode grapheme segmentation, structural boundaries, deterministic seeds,
optional transient typo corrections, and temporary dictionary substitutions.
Upstream playback consumes an iterable and implements abortable waits.
The Worksheet wrapper **always disables corrections and substitutions** before
planning, including when saved/UI settings request them. The unused dictionary
remains an exact vendored dependency because the upstream planner imports it.

`provenance.json` records the source revision and SHA-256 of each exact source file
and license, including final newlines. Node tests verify these checksums. Upstream
tests are retained as `writer-tests/engine-upstream-*.test.mjs` (only module import
paths and an attribution comment differ). Tests of the vendor's optional effects
do not imply that Worksheet execution permits those effects.

## Application API

`services/writer/src/typing-plan.js` exports:

- `normalizeSettings(settings = {}, env = process.env)`: deployment defaults merged
  with explicit settings; this is the settings function for callers to use.
- `iterateTypingPlan(text, settings = {}, random?)`: lazy, exact upstream action
  stream with corrections/previews disabled.
- `createTypingPlan(text, settings = {}, random?)`: array-returning compatibility
  helper for previews/tests, **not execution**. It still creates a paced plan even
  for `mode: 'normal'`; only the CDP executor interprets normal mode.

Text must be a string; no Unicode normalization or whitespace rewriting occurs.
An explicit random function takes precedence over the seed. A nonempty seed
reproduces the plan for the same engine/Unicode segmentation. The input string is
retained (O(n) input storage), but the safety-disabled execution branch does not
allocate an action array, a per-word array, or a whole-document grapheme array.
Application streaming state consists of the current grapheme, timers and counters;
the engine's fixed dictionary is loaded once. `Intl.Segmenter` retains the input
and its native implementation can have additional input-sized storage; this is
not a claim of constant total memory. Upstream's corrections/previews branch uses
per-word arrays and preview pre-scans; Worksheet never enters it. The compatibility
helper intentionally materializes the full plan (O(n) actions).

### Settings

Precedence is explicit valid UI numeric value, then the corresponding deployment
environment value, then the selected upstream profile default. Reversed final
bounds are sorted. Invalid explicit mode fails safe to paced mode, not the env's
normal mode. Null/absent mode uses the deployment setting.

| Setting | Contract |
| --- | --- |
| `mode` / `TYPING_MODE` | Only exact string `normal` selects a single bulk CDP insertion. All other values (including legacy `human`, `character_by_character`, invalid strings, objects, and booleans) normalize to `character_by_character`. Absent env defaults to paced. |
| `profile` | `balanced` (default), `deliberate`, or `steady`; unknown profiles fall back to balanced. |
| `minDelayMs`, `maxDelayMs` / `TYPING_DELAY_MS_MIN`, `TYPING_DELAY_MS_MAX` | Finite numbers or nonblank numeric strings, rounded and clamped to 5–1000 ms. Booleans, objects, arrays, blanks, NaN and infinities are not accepted as numbers. Balanced defaults 70–245, deliberate 125–420, steady 120–120 ms. Existing deployment 20–65 ms env values remain honored. |
| `humanLike` | Actual boolean only, default true. False selects independent uniform base intervals, still incremental. |
| `pauseIntensity` | Finite number/numeric string clamped to 0–3, default 1. Structural costs are outside base bounds. |
| `extendedSentencePauses` | Only actual true enables optional long sentence rests. Default false. |
| `typoRate`, `previewRate`, `previewWordChanges` | Always effectively zero/disabled. `TYPING_TYPO_RATE` cannot enable textual alterations. |
| `correctionDelayMs` | Retained for API compatibility, clamped to 50–3000 ms; inactive because corrections are disabled. |
| `seed` | String or finite number converted to string; blank uses Math.random. |

The old planner's 1 ms minimum and trailing wait are intentionally replaced by the
upstream engine's 5 ms floor and no trailing pause. Structural costs are applied
once before the next visible grapheme: word gap 20 ms, clause 65 ms, sentence
160 ms, newline 175 ms, paragraph 300 ms at intensity 1. Steady omits these costs.
This is synthetic timing, not a claim of human behavior or detection avoidance.

## CDP playback and controls

`typeWithCdp(cdp, text, settings = {}, controls = {})` uses the **vendored
`playTypingPlan`**, passing the lazy upstream action stream through an adapter.
CDP must expose `send(method, payload)` as a promise-compatible API. The adapter
sends only `Input.insertText`; it does not simulate typing errors or Backspaces.
It sends complete graphemes (combining sequences, emoji ZWJ/skin-tone sequences,
flags, and CRLF included). Explicit normal mode preserves the legacy single call.

Fourth-argument controls remain backward-compatible:

```js
const result = await typeWithCdp(cdp, approvedText, normalizeSettings({}), {
  cancelled: () => task.cancelRequested, // synchronous predicate
  paused: () => task.paused,             // optional synchronous predicate
  beforeInsert: async () => verifyEditorFocus(), // optional async guard
  onProgress: ({ characters_sent, characters_total }) => {
    // Counts UTF-16 code units acknowledged by CDP, not editor verification.
  },
});
// result is exactly { status: 'completed' } or { status: 'cancelled' }
```

Cancellation is checked before every send, after sleeps, when advancing the
stream, and after playback. A 25 ms poll bridges the existing predicate to the
upstream AbortSignal, waking long engine waits; pause polling also uses abortable
25 ms waits. The timer is cleared on success, cancellation, and rejection. Tests
assert cancellation within 100 ms during engine waits and paused waits, including
the cancellation/unpause race. This bound assumes a responsive Node event loop;
already-in-flight CDP commands cannot be revoked. Keep predicates fast and
nonthrowing. `onProgress` is awaited after each successful insertion; use a fast
callback (a slow callback or CDP call delays completion/cancellation settlement).
`beforeInsert` is awaited before every send, including the explicit normal-mode
send, and cancellation is rechecked immediately afterward. Use it for asynchronous
actual-editor-focus checks. `cancelled` itself is synchronous, not awaitable.
Throwing cancellation/target guards abort pending timers and reject playback
without an uncaught interval exception. Errors from `beforeInsert` also reject
before sending. Failures from CDP/progress reject playback immediately; unacknowledged sends do
not increment progress. No text contents are included in progress callbacks.

The caller still owns destination/focus verification, document mutation locks,
answer-boundary checkpointing, and exact editor readback. A CDP acknowledgement
is not proof that a destination preserved edits: textareas canonicalize CRLF to
LF and Google Docs may apply formatting. Cancellation leaves an exact prefix of
submitted text, subject to destination behavior. No live documents or browser
profiles are required or read by the engine tests.

## Verification

```sh
node --test writer-tests/typing-plan.test.mjs writer-tests/cdp-typing.test.mjs writer-tests/engine-*.test.mjs
node --test writer-tests/*.test.mjs
```

Coverage includes actual upstream equivalence, 32 seeded worksheet streams with
all alterations disabled, exact Unicode/tab/newline/punctuation replay, grapheme
atomicity, bounded lazy consumption of a large input, CDP ordered failure,
acknowledged progress, explicit normal mode, cancellation races/latency,
configuration precedence, and checksum provenance.

Compatibility was exercised with Node 18.20.4 as well as Node 22.23.1. An isolated,
fresh Chromium 149 textarea smoke check using Node 18 replayed multilingual text,
combining accents, emoji, tabs, punctuation and LF exactly, awaited 24 focus guards
for 24 insertions, reported 34/34 acknowledged UTF-16 units, and settled timer
cancellation in 18 ms. This does not establish Google Docs destination fidelity;
that remains the controller's export/readback responsibility.

## Updating the vendor

1. Obtain the upstream source separately and select an immutable full commit hash;
   do not add a whole-extension submodule or install an unverified registry package.
2. Read all portable source, README, behavioral documentation, license and tests.
   Check especially for new text-altering options or new eager allocations.
3. Export **exact bytes** using `git show <full-hash>:src/<module>.js` and
   `git show <full-hash>:LICENSE`, keeping source relative paths. Do not copy via
   text extractors that trim final newlines or truncate large files. Keep all five
   modules unmodified; make safety adaptations only in the application wrapper.
4. Update `provenance.json` with repository, full hash, license and SHA-256 digests
   of every vendored source/license file. Independently compare each vendored file
   to `git show` at that commit, not merely to the new manifest.
5. Refresh upstream tests with import paths changed to the vendor location. Keep
   upstream attribution and MIT license. Update THIRD_PARTY_NOTICES.md and this doc.
6. Add failing application regression tests for changed behavior, then adapt the
   wrapper. Confirm textual alterations remain disabled even for hostile saved
   settings, cancellation is checked before every send, and playback stays lazy.
7. Run focused and full Node suites; perform isolated synthetic Chromium/editor
   verification as appropriate. Never use real worksheet binaries, credentials,
   signed-in profiles, or private document exports as public test fixtures.
