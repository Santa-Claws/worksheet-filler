// Opt-in helper: mutate only a document recorded as newly created by this run.
import { createRequire } from 'node:module';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { dirname } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash, randomUUID } from 'node:crypto';
import { exportDocumentText } from '../services/writer/src/browser-controller.js';
import { focusFreshDocument, assertOwnedDocument } from './google_docs_e2e.mjs';

const require = createRequire(new URL('../services/writer/package.json', import.meta.url));
const { chromium } = require('playwright');
const digest = text => createHash('sha256').update(text, 'utf8').digest('hex');

export async function runFixture(command, reportPath) {
  if (!reportPath) throw new Error('A private report path is required');
  const browser = await chromium.connectOverCDP(process.env.E2E_CDP_URL || 'http://127.0.0.1:9222', { timeout: 10000 });
  const context = browser.contexts()[0];
  if (!context) throw new Error('No browser context');
  let manifest;
  const save = async () => {
    await mkdir(dirname(reportPath), { recursive: true, mode: 0o700 });
    await writeFile(reportPath, JSON.stringify(manifest, null, 2), { mode: 0o600 });
  };
  if (command === 'prepare') {
    // Never navigate, replace, close, or clear an existing document.
    manifest = { runId: randomUUID(), created_by_suite: true, source: 'Context: A grew 7 cm and B grew 3 cm.\nWhich grew more?\n[Answer Here]\nCopy the label on two lines.\n[Answer Here]\n[Paste Image Here: preserve this placeholder]' };
    const page = await context.newPage();
    await page.goto('https://docs.google.com/document/create', { waitUntil: 'domcontentloaded' });
    await page.waitForURL(/\/document\/d\/[^/]+\/edit/u, { timeout: 30000 });
    manifest.documentId = new URL(page.url()).pathname.split('/')[3];
    manifest.targetUrl = `https://docs.google.com/document/d/${manifest.documentId}/edit`;
    await save(); // Ownership record precedes every content/title mutation.
    assertOwnedDocument(manifest, manifest.documentId);
    await page.locator('.kix-appview-editor').waitFor({ state: 'visible', timeout: 30000 });
    await page.locator('input.docs-title-input').fill(`Worksheet Filler disposable durable test ${manifest.runId}`);
    await page.keyboard.press('Enter');
    await focusFreshDocument(page);
    const cdp = await context.newCDPSession(page);
    try { await cdp.send('Input.insertText', { text: manifest.source }); } finally { await cdp.detach(); }
    await verifyText(context, page, manifest, manifest.source);
    manifest.sourceTextSha256 = digest(manifest.source);
    manifest.status = 'prepared';
    manifest.focus = await page.evaluate(() => ({ tag: document.activeElement?.tagName, className: document.activeElement?.className }));
    await save();
  } else {
    manifest = JSON.parse(await readFile(reportPath, 'utf8'));
    const page = context.pages().find(p => p.url().startsWith(manifest.targetUrl));
    if (!page) throw new Error('Owned fixture tab is missing');
    assertOwnedDocument(manifest, new URL(page.url()).pathname.split('/')[3]);
    if (command === 'restore') {
      await page.bringToFront();
      await focusFreshDocument(page);
      await page.keyboard.press('Control+a');
      await page.keyboard.press('Backspace');
      const cdp = await context.newCDPSession(page);
      try { await cdp.send('Input.insertText', { text: manifest.source }); } finally { await cdp.detach(); }
      await verifyText(context, page, manifest, manifest.source);
    } else if (command === 'external-edit') {
      await page.bringToFront();
      await focusFreshDocument(page);
      await page.keyboard.press('Control+End');
      const cdp = await context.newCDPSession(page);
      try { await cdp.send('Input.insertText', { text: '\nExternally edited test note.' }); } finally { await cdp.detach(); }
      await verifyText(context, page, manifest, manifest.source + '\nExternally edited test note.');
    } else if (command === 'inspect') {
      const text = await exportDocumentText({ context, page, documentId: manifest.documentId });
      console.log(JSON.stringify({ sha256: digest(text), text }));
      return;
    } else if (command === 'close') {
      await page.close();
    } else throw new Error('Unknown fixture command');
  }
  console.log(JSON.stringify({ status: manifest.status || 'ok', reportPath, focus: manifest.focus }));
  // Do not close a shared authenticated browser; CLI exits only this client.
}

async function verifyText(context, page, manifest, expected) {
  for (let attempt = 0; attempt < 12; attempt++) {
    assertOwnedDocument(manifest, new URL(page.url()).pathname.split('/')[3]);
    await page.waitForTimeout(1500);
    if (await exportDocumentText({ context, page, documentId: manifest.documentId }) === expected) return;
  }
  throw new Error('Disposable fixture failed exact full-text export verification');
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try { await runFixture(process.argv[2], process.argv[3]); process.exit(0); }
  catch (error) {
    const reason = String(error.message || 'unknown failure').split('\n')[0].replace(/https?:\/\/\S+/gu, '[private URL]').slice(0, 240);
    console.error(`Disposable fixture unavailable (${error.name}: ${reason}). No existing document was intentionally modified.`);
    process.exit(1);
  }
}
