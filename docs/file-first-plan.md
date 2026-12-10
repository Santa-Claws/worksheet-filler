# File-first document service implementation plan

**Goal:** Preserve the browser implementation while delivering a browser-free, durable multi-file document completion workflow with original-format verified output.

**Architecture:** Add an isolated document job namespace using the existing SQLite database/leased operation runner and authentication. Keep legacy browser jobs/API intact. New strict plan contracts and source-bound DOCX/PDF adapters never execute model code. Default dashboard uses direct files; legacy browser UI remains explicitly accessible.

**Baseline/audit:** Start from the clean published browser branch at cef47b4; preserve unrelated uncommitted source and the existing browser deployment. Baseline: 208 Python tests passed. Reuse the renewing queue and fence durable commits against live ownership/cancellation. Implementation is now on `feat/document-agent-lxc`; actual release evidence is recorded separately in `file-first-report.md`.

## Ordered slices
1. Add strict target-plan contracts and revision/digest validation; test invented IDs, duplicate/overlapping edits, manual items and stale source/approval rejection.
2. Add durable multi-file store, ingestion guards, roles, immutable original/map/plan/output artifacts and atomic publication. Use synthetic runtime fixtures only; never commit DOCX.
3. Implement/test safe DOCX structural discovery and targeted editing independently in `file_docx.py` (tested native adapter). Preserve runs/media/merge grids and reopen outputs.
4. Add HTTP create/upload/analyze/generate/review/approve/apply/download integration with existing renewing worker. Reuse auth, isolate new API under `/api/document-jobs` to avoid breaking browser clients. Add cancellation and lease-loss tests.
5. Add independent model settings/evidence and bounded generation; no arbitrary tools/network/code. Run fake-provider tests separately from any actual model evaluation.
6. Add local LibreOffice PDF previews, safe timeouts/private profiles and capability warnings. Add tested PDF forms/manual regions and typed calculation helpers as time permits; do not claim unavailable scan/vision/research capabilities.
7. Switch dashboard to file-first, retain `/browser` legacy dashboard, add capability/settings/history views and review/download links. Escape content and enforce authenticated, CSRF-protected new writes.
8. Make Compose API/worker browser-free by default; optional browser/writer profile. Update requirements/locks, README/TECHNICAL/setup/backup/migration and actual test report.
9. Start isolated native installation, exercise upload-through-download against real HTTP, reopen DOCX, render preview and restart to prove persistence. Move the file service to a dedicated unprivileged LXC and publish the tested source on a feature branch; retain the unrelated browser production service. Docker smoke only if Docker is genuinely available.

## Verification
Run narrow RED/GREEN tests per slice, relevant legacy regressions, full Python and Node suites, lint and Compose configuration. Record benchmark durations with execution environment. Distinguish structural/visual verification, fake/live inference, optional capabilities, blocked and not-run tests. Stop optional scope from blocking an accessible P0 installation. No automatic submissions, invented observations, generated images, private committed fixtures, public exposure or secret disclosure.
