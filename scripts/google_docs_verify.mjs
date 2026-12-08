// Read-only final assertion for a manifest-owned suite document.
import { createRequire } from 'node:module';
import { readFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { assertOwnedDocument } from './google_docs_e2e.mjs';
import { exportDocumentText } from '../services/writer/src/browser-controller.js';
const require = createRequire(new URL('../services/writer/package.json', import.meta.url));
const { chromium } = require('playwright');
try {
  const manifest = JSON.parse(await readFile(process.argv[2], 'utf8'));
  assertOwnedDocument(manifest, manifest.documentId);
  const browser = await chromium.connectOverCDP('http://127.0.0.1:9222');
  const context = browser.contexts()[0];
  const page = context.pages().find(p => p.url().split('/')[5] === manifest.documentId);
  assert.ok(page, 'suite document must still be open');
  await page.waitForTimeout(2000);
  const text = await exportDocumentText({ context, page, documentId: manifest.documentId });
  assert.equal(text, manifest.expected);
  console.log(JSON.stringify({ verified: true, documentId: manifest.documentId }));
  process.exit(0);
} catch (error) {
  console.log(JSON.stringify({ verified: false, error: error.message }));
  process.exit(1);
}
