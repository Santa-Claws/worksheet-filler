import { spawnSync } from 'node:child_process';
import test from 'node:test';
import assert from 'node:assert/strict';
import { exportDocumentText } from '../services/writer/src/browser-controller.js';
import { buildComplexManifest, buildManifest, assertOwnedDocument, focusFreshDocument, prepareOnly, closeOwnedSuiteTabs, verifyComplexPagination } from '../scripts/google_docs_e2e.mjs';
test('fixture focuses the document page rather than the sidebar-covered editor container', async () => {
  const calls = [];
  await focusFreshDocument({ locator: selector => ({ first: () => ({ click: async options => calls.push({ selector, options }) }) }) });
  assert.deepEqual(calls, [{ selector: '.kix-page-paginated', options: { position: { x: 120, y: 120 } } }]);
});
test('harness export transport backs off on Google throttling', async () => {
  let calls = 0;
  const waits = [];
  const context = { request: { get: async () => ++calls === 1
    ? { ok: () => false, status: () => 429, headers: () => ({ 'retry-after': '5' }) }
    : { ok: () => true, headers: () => ({ 'content-type': 'text/plain' }), body: async () => Buffer.from('\uFEFFfixture\r\ntext') } } };
  assert.equal(await exportDocumentText({ context, page: { waitForTimeout: async ms => waits.push(ms) }, documentId: 'test' }), 'fixture\ntext');
  assert.ok(waits.includes(5000));
});
test('API harness can prepare a fresh fixture without applying answers', () => {
  assert.equal(prepareOnly({ E2E_PREPARE_ONLY: '1' }), true);
  assert.equal(prepareOnly({}), false);
});
test('repeat runs release only tabs whose IDs are recorded as suite-owned', async () => {
  const closed = [];
  const pages = ['ours', 'personal'].map(id => ({ url: () => `https://docs.google.com/document/d/${id}/edit`, close: async () => closed.push(id) }));
  await closeOwnedSuiteTabs({ pages: () => pages }, [{ created_by_suite: true, documentId: 'ours' }, { documentId: 'personal' }]);
  assert.deepEqual(closed, ['ours']);
});
test('manifest CLI exits promptly without connecting to any browser', () => {
  const result = spawnSync(process.execPath, ['scripts/google_docs_e2e.mjs', '--manifest'], { encoding: 'utf8', timeout: 3000 });
  assert.equal(result.status, 0);
  assert.equal(JSON.parse(result.stdout).created_by_suite, true);
});
test('harness creates unique contextual fresh-only manifest and rejects foreign IDs', () => {
  const manifest = buildManifest('test-run');
  assert.equal(manifest.created_by_suite, true);
  assert.match(manifest.title, /^Worksheet Automation E2E — test-run/u);
  assert.equal(manifest.entries.length, 3);
  assert.match(manifest.sourceTextSha256, /^[a-f0-9]{64}$/);
  assert.ok(manifest.source.includes('Café ✓ on the first line and 水 on the second'));
  assert.ok(manifest.source.includes('[Paste Image Here'));
  assert.ok(manifest.expected.includes('Café'));
  assert.ok(manifest.expected.includes('水'));
  assert.throws(() => assertOwnedDocument(manifest, 'foreign'), /not created/);
  manifest.documentId = 'own';
  assert.doesNotThrow(() => assertOwnedDocument(manifest, 'own'));
});
test('multipage evidence uses virtual page offsets instead of visible canvas count', async () => {
  const evidence = await verifyComplexPagination({ keyboard: { press: async () => {} }, waitForFunction: async () => {}, evaluate: async () => ({ furthestPageTopPx: 9599, pageHeightPx: 1056, visiblePageCount: 2 }) });
  assert.equal(evidence.visiblePageCount, 2);
  assert.ok(evidence.furthestPageTopPx >= evidence.pageHeightPx * 2);
});
test('complex fixture has eight sections and enough paragraphs for multiple pages', () => {
 const m=buildComplexManifest('complex-test');
 assert.equal(m.entries.length,8);
 assert.equal(m.source.split('[Answer Here]').length-1,8);
 assert.ok(m.source.split('\n').length>120);
 assert.ok(m.source.length>15000);
 assert.ok(!m.expected.includes('[Answer Here]'));
 assert.equal(m.fixtureKind,'complex-multipage');
 assert.ok(!m.source.includes('\n\n'), 'fixture insertion must avoid Docs expanding empty paragraphs');
});
