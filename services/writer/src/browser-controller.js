import { createHash } from 'node:crypto';
const textSha256 = text => createHash('sha256').update(text, 'utf8').digest('hex');
import { typeWithCdp } from './cdp-typing.js';

const DOCS_PATH = /^\/document\/d\/([^/]+)\/edit$/u;

// Selects, but NEVER closes Find or edits the document. Callers must recheck
// target identity before Escape/Backspace. Arbitrary single-line literal queries
// are supported for unique-answer recovery (expectedCount: 1).
export async function selectFirstAnchor(options) {
  const timeoutMs = options?.timeoutMs ?? 8000;
  if (!Number.isFinite(timeoutMs) || timeoutMs < 1) throw new Error('invalid anchor selection timeout');
  let expired = false, timer;
  const checkTarget = () => {
    if (expired) throw new Error('anchor selection timed out');
    options.checkTarget?.();
  };
  try {
    return await Promise.race([
      selectFirstAnchorWithinDeadline({ ...options, timeoutMs, checkTarget }),
      new Promise((_, reject) => { timer = setTimeout(() => { expired = true; reject(new Error('anchor selection timed out')); }, timeoutMs); }),
    ]);
  } finally { expired = true; clearTimeout(timer); }
}

async function selectFirstAnchorWithinDeadline({ page, anchor, expectedCount, timeoutMs = 8000, checkTarget = () => {} }) {
  if (typeof anchor !== 'string' || !anchor || /[\r\n]/u.test(anchor) || !Number.isSafeInteger(expectedCount) || expectedCount < 1 || !Number.isFinite(timeoutMs) || timeoutMs < 1) throw new Error('invalid anchor selection request');
  const deadline = Date.now() + timeoutMs;
  const remaining = () => {
    checkTarget();
    const ms = deadline - Date.now();
    if (ms <= 0) throw new Error('anchor selection timed out: missing or ambiguous find counter');
    return ms;
  };
  const counter = page.locator('.appsDocsUiWizFindbarFindInputCounter');
  const read = async () => {
    if (await counter.count() !== 1) throw new Error('missing or ambiguous find counter');
    return (await counter.innerText({ timeout: remaining() })).trim();
  };
  const poll = async predicate => {
    let stable = 0, previous;
    while (true) {
      remaining();
      const value = await read();
      if (predicate(value)) {
        stable = value === previous ? stable + 1 : 1;
        if (stable >= 3) return value;
      } else stable = 0;
      previous = value;
      await page.waitForTimeout(Math.min(100, remaining()));
    }
  };
  await page.keyboard.press('Escape', { timeout: remaining() });
  await page.keyboard.press('Control+f', { timeout: remaining() });
  const search = page.locator('input[aria-label="Find in document"]');
  await search.waitFor({ state: 'visible', timeout: remaining() });
  await search.fill('', { timeout: remaining() });
  await poll(value => value === '' || /^0 of 0$/u.test(value));
  await search.fill(anchor, { timeout: remaining() });
  const parse = value => {
    const match = value.match(/^(\d+) of (\d+)$/u);
    if (!match) return null;
    const ordinal = Number(match[1]), total = Number(match[2]);
    return total === expectedCount && ordinal >= 1 && ordinal <= total ? { ordinal, total } : null;
  };
  let selected = parse(await poll(value => parse(value) !== null));
  for (let steps = 0; selected.ordinal !== 1; steps++) {
    if (steps >= expectedCount - 1) throw new Error('could not select first anchor');
    const previous = page.locator('[aria-label="Previous"]');
    if (await previous.count() !== 1 || !await previous.isVisible() || !await previous.isEnabled()) throw new Error('missing or ambiguous previous-match control');
    await previous.click({ timeout: remaining() });
    const wanted = selected.ordinal - 1;
    selected = parse(await poll(value => parse(value)?.ordinal === wanted));
  }
  // Final independent stable read before handing the selected range to caller.
  await search.focus({ timeout: remaining() });
  await poll(value => parse(value)?.ordinal === 1);
  remaining();
  return { ordinal: 1, total: expectedCount };
}

export class BrowserController {
  constructor({ connect, type = typeWithCdp, focusTimeoutMs = 3000 }) {
    this.connect = connect;
    this.type = type;
    this.focusTimeoutMs = focusTimeoutMs;
    this.lastTextExportAt = 0;
  }

  async navigate(targetUrl) {
    const target = parseGoogleDocsTarget(targetUrl);
    const { page } = await this.currentPage();
    await page.goto(target.href);
    return { documentId: target.documentId };
  }

  async status() {
    const browser = await this.connect();
    const context = browser.contexts().at(0);
    const pages = context?.pages() || [];
    const documentPages = pages.filter(page => {
      try { parseGoogleDocsTarget(page.url()); return true; } catch { return false; }
    });
    let signedIn = false, editorReady = false, focusedSignedInEditor = false;
    const accountSelection = pages.some(page => /^https:\/\/accounts\.google\.com\/(?:v\d+\/signin\/accountchooser|AccountChooser)(?:[/?]|$)/u.test(page.url()));
    let reauthentication = pages.some(page => /^https:\/\/accounts\.google\.com\//u.test(page.url()));
    await Promise.all(documentPages.map(async page => {
      let timer, session, finished = false, released = false;
      const release = () => {
        if (session && !released) {
          released = true;
          try { Promise.resolve(session.detach()).catch(() => {}); } catch { /* A lost connection cannot be detached again. */ }
        }
      };
      try {
        const hint = await Promise.race([
          (async () => {
            if (accountSelection) {
              session = await context.newCDPSession(page);
              if (finished) { release(); return {}; }
              await session.send('Emulation.setFocusEmulationEnabled', { enabled: false });
              if (finished) return {};
            }
            return await page.evaluate(() => ({
              signed_in: !!document.querySelector('a[aria-label^="Google Account:"],button[aria-label^="Google Account:"]'),
              editor_ready: !!document.querySelector('.kix-appview-editor'),
              focused: document.hasFocus(),
              reauthentication_required: !!document.querySelector('a[href*="accounts.google.com/ServiceLogin"]'),
            }));
          })(),
          new Promise(resolve => { timer = setTimeout(() => resolve({}), 1500); }),
        ]);
        signedIn ||= hint.signed_in === true;
        editorReady ||= hint.editor_ready === true;
        focusedSignedInEditor ||= hint.focused === true && hint.signed_in === true && hint.editor_ready === true;
        reauthentication ||= hint.reauthentication_required === true;
      } catch { /* Navigation/crash is an unknown hint, not proof of login. */ }
      finally { finished = true; clearTimeout(timer); release(); }
    }));
    return { connected: true, authentication: accountSelection && !focusedSignedInEditor ? 'account_selection_required' : signedIn ? 'signed_in' : reauthentication ? 'reauthentication_required' : 'unknown', editor_ready: editorReady, document_open: documentPages.length > 0 };
  }

  async readTargetText(targetUrl) {
    const target = parseGoogleDocsTarget(targetUrl);
    const browser = await this.connect();
    const context = browser.contexts().at(0);
    const page = context?.pages().find(candidate => matchesGoogleDocsTarget(candidate.url(), target));
    if (!page) throw new Error('persistent browser does not match the prepared Google Doc');
    const checkTarget = () => {
      if (!matchesGoogleDocsTarget(page.url(), target) || !context.pages().includes(page)) throw new Error('persistent browser does not match the prepared Google Doc');
    };
    const waitMs = this.lastTextExportAt ? 1500 - (Date.now() - this.lastTextExportAt) : 1500;
    if (waitMs > 0) await page.waitForTimeout(waitMs);
    try {
      const text = await exportDocumentText({ context, page, documentId: target.documentId, checkTarget });
      return { documentId: target.documentId, text, sha256: textSha256(text) };
    } finally { this.lastTextExportAt = Date.now(); }
  }

  async typeAtFocusedDocument({ targetUrl, text, settings }) {
    const target = parseGoogleDocsTarget(targetUrl);
    const { context, page } = await this.currentPage();
    if (!matchesGoogleDocsTarget(page.url(), target)) {
      throw new Error('persistent browser does not match the prepared Google Doc');
    }
    const cdp = await context.newCDPSession(page);
    try {
      return await this.type(cdp, text, settings);
    } finally {
      await cdp.detach?.();
    }
  }

  async prepareAnchoredAnswers({ targetUrl, entries, sourceContext, sourceTextSha256, expectedAnchorCount = entries?.length }, progress, controls = {}) {
    progress.stage = 'validation';
    validateReplacementEntries(entries);
    if (!Number.isSafeInteger(expectedAnchorCount) || expectedAnchorCount < entries.length || expectedAnchorCount > 100) throw new Error('invalid expected anchor count');
    if (sourceTextSha256 !== undefined && (typeof sourceTextSha256 !== 'string' || !/^[a-f0-9]{64}$/u.test(sourceTextSha256))) throw new Error('sourceTextSha256 must be a lowercase SHA256 digest');
    const target = parseGoogleDocsTarget(targetUrl);
    progress.stage = 'target';
    const browser = await this.connect();
    const context = browser.contexts().at(0);
    const page = context?.pages().find(candidate => matchesGoogleDocsTarget(candidate.url(), target));
    if (!page) throw new Error('persistent browser does not match the prepared Google Doc');
    const checkTarget = () => {
      if (controls.cancelled?.()) throw Object.assign(new Error('writing cancelled; reconcile before resuming'), { error_code: 'CANCELLED' });
      if (!matchesGoogleDocsTarget(page.url(), target) || !context.pages().includes(page)) {
        throw new Error('persistent browser does not match the prepared Google Doc');
      }
    };
    const readText = async () => {
      checkTarget();
      const waitMs = this.lastTextExportAt ? 1500 - (Date.now() - this.lastTextExportAt) : 1500;
      if (waitMs > 0) await page.waitForTimeout(waitMs);
      const text = await exportDocumentText({ context, page, documentId: target.documentId, checkTarget });
      this.lastTextExportAt = Date.now();
      checkTarget();
      return text;
    };
    progress.stage = 'export';
    const expected = await readText();
    progress.stage = 'source';
    if (sourceTextSha256 !== undefined) {
      if (textSha256(expected) !== sourceTextSha256) throw new Error('document changed since import; reimport before applying answers');
    } else if (sourceContext !== undefined) {
      const normalized = value => value.replace(/\s+/gu, ' ').trim();
      if (typeof sourceContext !== 'string' || !sourceContext.trim() || normalized(expected) !== normalized(sourceContext)) {
        throw new Error('document changed since import; reimport before applying answers');
      }
    }
    progress.stage = 'anchors';
    if (expected.split('[Answer Here]').length - 1 !== expectedAnchorCount) throw new Error('anchor mapping is missing or ambiguous');
    return { target, context, page, checkTarget, readText, expected };
  }

  async preflightAnchoredAnswers(request) {
    const progress = { stage: 'validation', mutation_started: false, completed_sequences: [] };
    try {
      const { target } = await this.prepareAnchoredAnswers(request, progress);
      return { status: 'ready', documentId: target.documentId, entry_count: request.entries.length, source_verified: true };
    } catch (error) { throw annotateReplacementError(error, progress); }
  }

  async replaceAnchoredAnswers(request, controls = {}) {
    const progress = { stage: 'validation', mutation_started: false, completed_sequences: [] };
    try {
    const { entries, settings = {} } = request;
    const { context, page, checkTarget, readText, expected: initialText } = await this.prepareAnchoredAnswers(request, progress, controls);
    let expected = initialText;
    progress.stage = 'selection';
    const cdp = await context.newCDPSession(page);
    const completed_sequences = progress.completed_sequences;
    try {
      await cdp.send('Emulation.setFocusEmulationEnabled', { enabled: false });
      checkTarget();
      await page.bringToFront();
      const checkEditorFocus = async () => {
        checkTarget();
        let deadline, cancellation;
        try {
          const ready = await Promise.race([
            page.evaluate(() => {
              const active = document.activeElement;
              return document.hasFocus() && !!active && (active.matches('iframe.docs-texteventtarget-iframe') || !!active.closest('.kix-appview-editor'));
            }),
            new Promise((_, reject) => {
              deadline = setTimeout(() => reject(Object.assign(new Error('Google Docs editor focus inspection timed out; writing stopped'), { error_code: 'EDITOR_FOCUS_LOST' })), this.focusTimeoutMs);
            }),
            new Promise((_, reject) => {
              cancellation = setInterval(() => {
                try { checkTarget(); } catch (error) { reject(error); }
              }, 25);
            }),
          ]);
          checkTarget();
          if (!ready) throw Object.assign(new Error('Google Docs editor focus was lost; writing stopped'), { error_code: 'EDITOR_FOCUS_LOST' });
        } finally { clearTimeout(deadline); clearInterval(cancellation); }
      };
      for (const entry of entries) {
        if (completed_sequences.length && settings.interAnswerDelayMs) await page.waitForTimeout(settings.interAnswerDelayMs);
        // prepareAnchoredAnswers just exported and validated this exact source.
        // Later legacy-batch entries still need a fresh pre-edit read.
        if (completed_sequences.length && await readText() !== expected) throw new Error('document changed before replacement');
        checkTarget();
        const selectionStarted = Date.now();
        controls.onProgress?.({ sequence: entry.sequence, stage: 'selection' });
        await selectFirstAnchor({ page, anchor: entry.anchor, expectedCount: (request.expectedAnchorCount ?? entries.length) - completed_sequences.length, checkTarget });
        await page.keyboard.press('Escape');
        await checkEditorFocus();
        // Docs keeps the found range selected, but CDP insertText does not replace
        // its canvas selection. Delete through a real key event before insertion.
        progress.stage = 'mutation';
        progress.mutation_started = true;
        controls.onProgress?.({ sequence: entry.sequence, stage: 'typing', selection_ms: Date.now() - selectionStarted });
        await page.keyboard.press('Backspace');
        const typingStarted = Date.now();
        const result = await this.type(cdp, entry.answer, settings, {
          cancelled: () => { checkTarget(); return false; },
          beforeInsert: checkEditorFocus,
          onProgress: value => controls.onProgress?.({ ...value, sequence: entry.sequence, stage: 'typing' }),
        });
        if (result?.status !== 'completed') throw new Error('typing did not complete');
        // Google TXT projects a literal document tab as eight spaces. This
        // projection alone is NOT proof of a tab: the durable Python worker
        // must additionally verify literal DOCX text before checkpointing.
        expected = expected.replace(entry.anchor, () => entry.answer.replace(/\t/gu, '        '));
        const verificationStarted = Date.now();
        controls.onProgress?.({ sequence: entry.sequence, stage: 'verification', typing_ms: verificationStarted - typingStarted });
        let verified = false;
        for (let attempt = 0; attempt < 20 && Date.now() - verificationStarted < 30000; attempt += 1) {
          const actual = await readText();
          if (actual === expected) { verified = true; break; }
          // Diagnostic comparison only: never accept normalized punctuation.
          const straight = value => value.replace(/[“”]/gu, '"').replace(/[‘’]/gu, "'");
          if (straight(actual) === straight(expected)) throw Object.assign(new Error('Google Docs automatic punctuation changed approved text; disable smart quotes before resuming'), { error_code: 'EDITOR_AUTOCORRECT' });
          await page.waitForTimeout(500);
        }
        if (!verified) throw new Error('full document export verification failed');
        completed_sequences.push(entry.sequence);
        controls.onProgress?.({ sequence: entry.sequence, stage: 'verification', verification_ms: Date.now() - verificationStarted });
      }
      const structured = entries.some(entry => entry.answer.includes('\t'));
      return { status: 'completed', verified: !structured, completed_sequences,
        ...(structured ? { text_verified: true, requires_structured_verification: true } : {}) };
    } finally {
      await cdp.detach?.();
    }
    } catch (error) { throw annotateReplacementError(error, progress); }
  }

  async exportCurrentDocument() {
    const { context, page } = await this.currentPage();
    const target = parseGoogleDocsTarget(page.url());
    const checkTarget = () => {
      if (!matchesGoogleDocsTarget(page.url(), target) || !context.pages().includes(page)) throw new Error('persistent browser does not match the prepared Google Doc');
    };
    const paced = async operation => {
      const waitMs = this.lastTextExportAt ? 1500 - (Date.now() - this.lastTextExportAt) : 1500;
      if (waitMs > 0) await page.waitForTimeout(waitMs);
      checkTarget();
      try { return await operation(); } finally { this.lastTextExportAt = Date.now(); }
    };
    const before = await paced(() => exportDocumentText({ context, page, documentId: target.documentId, checkTarget }));
    const content = await paced(async () => {
      const response = await exportWithBackoff({ context, page, documentId: target.documentId, format: 'docx', checkTarget });
      if (!response.ok()) throw new Error('could not export the current Google Doc');
      const body = await response.body();
      checkTarget();
      return body;
    });
    const after = await paced(() => exportDocumentText({ context, page, documentId: target.documentId, checkTarget }));
    const sourceTextSha256 = textSha256(before);
    if (sourceTextSha256 !== textSha256(after)) throw new Error('source changed during import; reimport before applying answers');
    return { documentId: target.documentId, content, sourceTextSha256 };
  }

  async currentPage() {
    const browser = await this.connect();
    const context = browser.contexts().at(0);
    if (!context) throw new Error('persistent browser has no available context');
    const pages = context.pages();
    if (pages.length <= 1) return { context, page: pages[0] || await context.newPage() };
    const focused = [];
    for (const candidate of pages) {
      const session = await context.newCDPSession(candidate);
      try {
        // Playwright emulates focus on every CDP tab. Disable that override
        // before asking which tab the human actually selected in Chromium.
        await session.send('Emulation.setFocusEmulationEnabled', { enabled: false });
        if (await candidate.evaluate(() => document.hasFocus())) focused.push(candidate);
      } finally {
        await session.detach();
      }
    }
    if (focused.length !== 1) throw new Error('Select the intended Google Doc tab in the server browser first');
    return { context, page: focused[0] };
  }
}

function annotateReplacementError(error, progress) {
  const codes = { validation: 'INVALID_REQUEST', target: 'TARGET_MISMATCH', export: 'EXPORT_FAILED', source: 'SOURCE_CHANGED', anchors: 'ANCHOR_COUNT_MISMATCH', selection: 'PRE_REPLACEMENT_FAILED', mutation: 'REPLACEMENT_FAILED' };
  return Object.assign(error, { error_code: ['CANCELLED', 'EDITOR_AUTOCORRECT', 'EDITOR_FOCUS_LOST'].includes(error.error_code) ? error.error_code : codes[progress.stage] || 'CONTROLLER_FAILED', stage: progress.stage, mutation_started: progress.mutation_started, completed_sequences: [...progress.completed_sequences] });
}

async function exportWithBackoff({ context, page, documentId, format, checkTarget }) {
  let response;
  const deadline = Date.now() + 25000;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    checkTarget();
    const remaining = deadline - Date.now();
    if (remaining <= 0) break;
    try {
      response = await context.request.get(`https://docs.google.com/document/d/${documentId}/export?format=${format}`, { timeout: Math.min(8000, remaining) });
    } catch {
      if (attempt >= 2 || Date.now() + 500 >= deadline) throw new Error('document export network unavailable');
      await page.waitForTimeout(500 * (attempt + 1));
      continue;
    }
    const status = response.status?.();
    if (response.ok() || attempt === 3 || (status !== 429 && !(status >= 500 && status <= 599))) break;
    if (status !== 429) {
      if (attempt >= 2 || Date.now() + 500 >= deadline) break;
      await page.waitForTimeout(500 * (attempt + 1));
      continue;
    }
    const retrySeconds = Number(response.headers()['retry-after']);
    if (retrySeconds > 60) break;
    const delay = Math.max(5000 * (2 ** attempt), Number.isFinite(retrySeconds) ? retrySeconds * 1000 : 0);
    if (Date.now() + delay >= deadline) break;
    await page.waitForTimeout(delay);
  }
  checkTarget();
  if (!response) throw new Error('document export network unavailable');
  return response;
}

export async function exportDocumentText({ context, page, documentId, checkTarget = () => {} }) {
  const response = await exportWithBackoff({ context, page, documentId, format: 'txt', checkTarget });
  if (!response.ok() || !response.headers()['content-type']?.includes('text/plain')) {
    throw new Error(`could not export Google Doc text (HTTP ${response.status()}, ${response.headers()['content-type'] || 'unknown type'})`);
  }
  const text = (await response.body()).toString('utf8').replace(/^\uFEFF/u, '').replace(/\r\n/gu, '\n');
  checkTarget();
  return text;
}

export function validateReplacementEntries(entries) {
  if (!Array.isArray(entries) || !entries.length || entries.length > 100) throw new Error('entries must contain 1 to 100 replacements');
  const ids = new Set();
  entries.forEach((entry, index) => {
    if (!entry || entry.sequence !== index + 1) throw new Error('sequence must be contiguous document order starting at 1');
    if (typeof entry.slot_id !== 'string' || !entry.slot_id || ids.has(entry.slot_id)) throw new Error('entries require unique slot_id values');
    ids.add(entry.slot_id);
    if (entry.anchor !== '[Answer Here]') throw new Error('anchor must be [Answer Here]');
    if (typeof entry.answer !== 'string' || !entry.answer || entry.answer.length > 20000 || entry.answer.includes('[Answer Here]') || /[\r\u0000-\u0008\u000b-\u001f]/u.test(entry.answer)) throw new Error('answer must be nonempty safe text without anchors, up to 20000 characters');
  });
}

export function parseGoogleDocsTarget(targetUrl) {
  let target;
  try {
    target = new URL(targetUrl);
  } catch {
    throw new Error('target must be a canonical Google Docs edit URL');
  }
  const match = target.pathname.match(DOCS_PATH);
  if (target.protocol !== 'https:' || target.hostname !== 'docs.google.com' || !match) {
    throw new Error('target must be a canonical Google Docs edit URL');
  }
  return { href: target.href, documentId: match[1] };
}

function matchesGoogleDocsTarget(currentUrl, target) {
  try {
    const current = parseGoogleDocsTarget(currentUrl);
    return current.documentId === target.documentId;
  } catch {
    return false;
  }
}
