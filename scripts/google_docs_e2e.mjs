import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { mkdir, writeFile, readFile, readdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { homedir } from 'node:os';
import assert from 'node:assert/strict';
import { exportDocumentText } from '../services/writer/src/browser-controller.js';

export function buildManifest(runId = `${new Date().toISOString().replace(/[:.]/gu, '-')}-${process.pid}`) {
  const source = 'Context: Trial A grew 7 cm; trial B grew 3 cm. The two-line label is Café ✓ on the first line and 水 on the second.\nQuestion 1: Which trial grew more, and by how much?\n[Answer Here]\nQuestion 2: Copy the label in two lines.\n[Answer Here]\n[Paste Image Here: leave this drawing unchanged]\nQuestion 3: What was trial B growth?\n[Answer Here]';
  const answers = ['Trial A grew 4 cm more than trial B.', 'Café ✓\n水', 'Trial B grew 3 cm.'];
  const entries = answers.map((answer, i) => ({ sequence: i + 1, slot_id: `fixture-${i + 1}`, anchor: '[Answer Here]', answer }));
  let expected = source;
  for (const entry of entries) expected = expected.replace(entry.anchor, () => entry.answer);
  return { runId, title: `Worksheet Automation E2E — ${runId} — context-unicode-repeated`, created_by_suite: true, source, sourceTextSha256: createHash('sha256').update(source, 'utf8').digest('hex'), entries, expected, status: 'pending' };
}
export function buildComplexManifest(runId) {
  const manifest = buildManifest(runId);
  const sections = Array.from({ length: 8 }, (_, i) => [
    `Section ${i + 1}: independent materials investigation`,
    ...Array.from({ length: 16 }, (_, j) => `Section ${i + 1}, observation ${j + 1}: Preserve this paragraph exactly. Aerospace materials must balance strength, density, corrosion resistance, and manufacturing cost. Trial A grew 7 cm and trial B grew 3 cm.`),
    `Question ${i + 1}: record the section-specific answer.`, '[Answer Here]',
    '[Paste Image Here: keep this section drawing unchanged]',
  ].join('\n'));
  manifest.source = sections.join('\n');
  manifest.entries = sections.map((_, i) => ({ sequence: i + 1, slot_id: `complex-${i + 1}`, anchor: '[Answer Here]', answer: `Verified answer for section ${i + 1}: Café ✓ 水.` }));
  manifest.expected = manifest.source;
  for (const entry of manifest.entries) manifest.expected = manifest.expected.replace(entry.anchor, () => entry.answer);
  manifest.sourceTextSha256 = createHash('sha256').update(manifest.source, 'utf8').digest('hex');
  manifest.fixtureKind = 'complex-multipage';
  manifest.title = manifest.title.replace('context-unicode-repeated', 'complex-multipage-eight-sections');
  return manifest;
}

export function assertOwnedDocument(manifest, id) {
  if (!manifest.created_by_suite || !manifest.documentId || manifest.documentId !== id) throw new Error('document not created by this suite run');
}

export async function focusFreshDocument(page) {
  await page.locator('.kix-page-paginated').first().click({ position: { x: 120, y: 120 } });
}

export function prepareOnly(env = process.env) {
  return env.E2E_PREPARE_ONLY === '1';
}

export async function closeOwnedSuiteTabs(context, manifests) {
  const owned = new Set(manifests.filter(m => m.created_by_suite === true && m.documentId).map(m => m.documentId));
  for (const page of context.pages()) {
    const url = new URL(page.url());
    if (url.hostname === 'docs.google.com' && owned.has(url.pathname.split('/')[3])) await page.close();
  }
}

export async function verifyComplexPagination(page) {
  await page.keyboard.press('Control+End');
  await page.waitForFunction(() => Array.from(document.querySelectorAll('.kix-page-paginated')).some(e => parseFloat(e.style.top) >= e.getBoundingClientRect().height * 2), {}, { timeout: 10000 });
  const evidence = await page.evaluate(() => {
    const pages = Array.from(document.querySelectorAll('.kix-page-paginated'));
    return { furthestPageTopPx: Math.max(...pages.map(e => parseFloat(e.style.top))), pageHeightPx: pages[0]?.getBoundingClientRect().height, visiblePageCount: pages.length };
  });
  assert.ok(evidence.pageHeightPx > 0 && evidence.furthestPageTopPx >= evidence.pageHeightPx * 2, 'complex fixture must span at least three pages');
  return evidence;
}

export async function run() {
  const require = createRequire(new URL('../services/writer/package.json', import.meta.url));
  const { chromium } = require('playwright');
  const manifest = process.env.E2E_COMPLEX === '1' ? buildComplexManifest() : buildManifest();
  const dir = resolve(process.env.E2E_REPORT_DIR || resolve(homedir(), '.cache', 'worksheet-automation', 'google-docs-e2e'));
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const reportPath = resolve(dir, `${manifest.runId}.json`);
  const save = async () => writeFile(reportPath, JSON.stringify(manifest, null, 2), { mode: 0o600 });
  await save();
  try {
    const browser = await chromium.connectOverCDP('http://127.0.0.1:9222', { timeout: 20000 });
    const context = browser.contexts()[0];
    if (!context) throw new Error('signed-in browser context unavailable');
    const previous = [];
    for (const filename of await readdir(dir)) {
      if (filename.endsWith('.json')) previous.push(JSON.parse(await readFile(resolve(dir, filename), 'utf8')));
    }
    await closeOwnedSuiteTabs(context, previous);
    // Never reuse or navigate any existing tab.
    const page = await context.newPage();
    await page.goto('https://docs.google.com/document/create', { waitUntil: 'domcontentloaded' });
    await page.waitForURL(/\/document\/d\/[^/]+\/edit/u, { timeout: 30000 });
    manifest.documentId = new URL(page.url()).pathname.split('/')[3];
    manifest.targetUrl = `https://docs.google.com/document/d/${manifest.documentId}/edit`;
    // Durable ownership record MUST precede any content or title mutation.
    await save();
    assertOwnedDocument(manifest, manifest.documentId);
    await page.locator('.kix-appview-editor').waitFor({ state: 'visible', timeout: 30000 });
    manifest.editorReady = true;
    await page.locator('input.docs-title-input').fill(manifest.title);
    await page.keyboard.press('Enter');
    await focusFreshDocument(page);
    const cdp = await context.newCDPSession(page);
    await cdp.send('Input.insertText', { text: manifest.source });
    await cdp.detach();
    const exportText = async () => {
      assertOwnedDocument(manifest, new URL(page.url()).pathname.split('/')[3]);
      await page.waitForTimeout(1500);
      return exportDocumentText({ context, page, documentId: manifest.documentId,
        checkTarget: () => assertOwnedDocument(manifest, new URL(page.url()).pathname.split('/')[3]) });
    };
    const eventually = async expected => {
      for (let i = 0; i < 30; i++) {
        if (await exportText() === expected) return;
        await page.waitForTimeout(500);
      }
      throw new Error('fixture full-text export mismatch');
    };
    await eventually(manifest.source);
    manifest.preflightVerified = true; await save();
    if (prepareOnly()) {
      manifest.status = 'prepared';
      return;
    }
    if (manifest.fixtureKind === 'complex-multipage') {
      manifest.paginationEvidence = await verifyComplexPagination(page);
      await page.keyboard.press('Control+Home');
      await page.keyboard.press('Control+f');
      const search = page.locator('input[aria-label="Find in document"]');
      await search.fill('[Answer Here]');
      const counter = page.locator('.appsDocsUiWizFindbarFindInputCounter');
      for (let attempt = 0; attempt < 40; attempt++) {
        const value = (await counter.innerText({ timeout: 2000 })).trim();
        if (value === `2 of ${manifest.entries.length}`) { manifest.seededStaleCounter = value; break; }
        if (/^\d+ of 8$/u.test(value)) await page.keyboard.press('Enter');
        await page.waitForTimeout(150);
      }
      assert.equal(manifest.seededStaleCounter, `2 of ${manifest.entries.length}`);
      manifest.findControls = await page.locator('[aria-label]').evaluateAll(elements => elements.map(e => e.getAttribute('aria-label')).filter(label => /match|previous|next/iu.test(label)));
      await page.keyboard.press('Escape');
      await save();
    }
    const response = await fetch('http://127.0.0.1:3100/browser/replace-anchors', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ targetUrl: manifest.targetUrl, entries: manifest.entries, sourceTextSha256: manifest.sourceTextSha256, settings: { mode: 'normal' } }) });
    manifest.writerResponse = await response.json();
    await save();
    assert.equal(response.status, 200);
    assert.deepEqual(manifest.writerResponse, { status: 'completed', verified: true, completed_sequences: manifest.entries.map(entry => entry.sequence) });
    await eventually(manifest.expected);
    manifest.status = 'passed'; manifest.fullTextVerified = true;
  } catch (error) {
    manifest.status = 'failed';
    manifest.error = error.message.includes('waitForURL') ? 'Fresh document creation did not reach Google Docs editor; check server-browser sign-in' : error.message;
    process.exitCode = 1;
  } finally {
    await save();
    // Do not call browser.close(): this is the shared persistent browser.
    console.log(JSON.stringify({ status: manifest.status, documentId: manifest.documentId, reportPath, error: manifest.error }));
  }
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (process.argv.includes('--manifest')) console.log(JSON.stringify(buildManifest(), null, 2));
  else await run();
  // CDP transport stays connected; exit this client without closing the shared browser.
  process.exit(process.exitCode || 0);
}
