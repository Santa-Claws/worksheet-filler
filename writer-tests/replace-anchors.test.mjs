import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
const sha256 = text => createHash('sha256').update(text, 'utf8').digest('hex');
import { BrowserController } from '../services/writer/src/browser-controller.js';

const targetUrl = 'https://docs.google.com/document/d/fresh-test/edit';
const entries = [1, 2].map(sequence => ({ sequence, slot_id: `s${sequence}`, anchor: '[Answer Here]', answer: sequence === 1 ? 'Café ✓' : 'Blue\n水' }));
function fixture({ corrupt = false, partial = false, changeWhileTyping = false, extraTab = false, throttleOnce = false, listMarkers = false, missingCounter = false, focusLost = false, focusTimeoutMs } = {}) {
  let text = (listMarkers ? '• 1.\t' : '') + 'Q1: [Answer Here]\n[Paste Image Here]\nQ2: [Answer Here]';
  let url = targetUrl;
  const events = [];
  let query = '', ordinal = 2;
  const page = { url: () => url, keyboard: { press: async key => events.push(key) }, locator: selector => ({ focus: async () => {}, fill: async value => { query = value; ordinal = Math.min(2, text.split('[Answer Here]').length - 1); events.push(selector); events.push(value); }, waitFor: async () => {}, count: async () => missingCounter ? 0 : 1, isVisible: async () => true, isEnabled: async () => true, innerText: async () => query ? `${ordinal} of ${text.split('[Answer Here]').length - 1}` : '', click: async () => { ordinal--; events.push('previous'); } }), waitForTimeout: async ms => events.push(`wait:${ms}`) };
  page.evaluate = async () => !focusLost;
  page.bringToFront = async () => {};
  let throttled = false, exportCount = 0;
  const context = { pages: () => extraTab ? [page, { url: () => 'about:blank' }] : [page], newCDPSession: async () => ({ send: async () => {}, detach: async () => {} }), request: { get: async () => {
    exportCount++;
    if (throttleOnce && !throttled) {
      throttled = true;
      return { ok: () => false, status: () => 429, headers: () => ({ 'retry-after': '5' }) };
    }
    return { ok: () => true, headers: () => ({ 'content-type': 'text/plain' }), body: async () => Buffer.from(text) };
  } } };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }), focusTimeoutMs, type: async (_cdp, answer, _settings, controls) => {
    if (changeWhileTyping) { url = 'https://docs.google.com/document/d/other/edit'; controls.cancelled(); }
    events.push('type');
    text = corrupt ? text.replace('[Answer Here]', '') + answer : text.replace('[Answer Here]', answer);
    return { status: partial ? 'cancelled' : 'completed' };
  } });
  return { controller, page, events, text: () => text, exports: () => exportCount, changeTarget: () => { url = 'https://docs.google.com/document/d/other/edit'; } };
}

test('a hung editor-focus read fails closed within its deadline before marker deletion', async () => {
  const f = fixture({ focusTimeoutMs: 20 });
  f.page.evaluate = () => new Promise(() => {});
  const operation = f.controller.replaceAnchoredAnswers({ targetUrl, entries });
  let deadline;
  const outcome = await Promise.race([
    operation.then(() => 'unexpected completion', error => error),
    new Promise(resolve => { deadline = setTimeout(() => resolve('hung focus read'), 150); }),
  ]);
  clearTimeout(deadline);
  assert.notEqual(outcome, 'hung focus read', 'focus inspection must have a bounded deadline');
  assert.equal(outcome.error_code, 'EDITOR_FOCUS_LOST');
  assert.equal(outcome.mutation_started, false);
  assert.equal(f.events.includes('Backspace'), false);
  assert.equal(f.events.includes('type'), false);
});
test('cancellation interrupts a hung focus read without waiting for its timeout', async () => {
  const f = fixture({ focusTimeoutMs: 1000 });
  let cancelled = false, trigger, deadline;
  f.page.evaluate = () => {
    trigger = setTimeout(() => { cancelled = true; }, 10);
    return new Promise(() => {});
  };
  const operation = f.controller.replaceAnchoredAnswers({ targetUrl, entries }, { cancelled: () => cancelled });
  const outcome = await Promise.race([
    operation.then(() => 'unexpected completion', error => error),
    new Promise(resolve => { deadline = setTimeout(() => resolve('cancellation stuck'), 150); }),
  ]);
  clearTimeout(trigger); clearTimeout(deadline);
  assert.notEqual(outcome, 'cancellation stuck');
  assert.equal(outcome.error_code, 'CANCELLED');
  assert.equal(outcome.mutation_started, false);
  assert.equal(f.events.includes('Backspace'), false);
});

test('a focus timeout after deletion remains uncertain and a late read cannot insert text', async () => {
  const f = fixture({ focusTimeoutMs: 20 });
  let reads = 0, finishRead;
  f.page.evaluate = () => ++reads === 1 ? Promise.resolve(true) : new Promise(resolve => { finishRead = resolve; });
  f.controller.type = async (_cdp, _answer, _settings, controls) => {
    await controls.beforeInsert();
    f.events.push('late insertion');
    return { status: 'completed' };
  };
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }), error => error.error_code === 'EDITOR_FOCUS_LOST' && error.mutation_started === true);
  assert.equal(f.events.includes('Backspace'), true);
  finishRead(true);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.events.includes('late insertion'), false);
});

test('replaces repeated anchors from document start and verifies entire export after each edit', async () => {
  const f = fixture();
  assert.deepEqual(await f.controller.replaceAnchoredAnswers({ targetUrl, entries, settings: { mode: 'normal' } }), { status: 'completed', verified: true, completed_sequences: [1, 2] });
  assert.equal(f.text(), 'Q1: Café ✓\n[Paste Image Here]\nQ2: Blue\n水');
  assert.equal(f.events.filter(x => x === 'Control+Home').length, 0);
  assert.equal(f.events.filter(x => x === 'input[aria-label="Find in document"]').length, 4);
  assert.equal(f.events.filter(x => x === 'previous').length, 1);
  assert.equal(f.events.filter(x => x === 'Backspace').length, entries.length);
});
test('inter-answer delay applies between verified replacements', async () => {
  const f = fixture();
  await f.controller.replaceAnchoredAnswers({ targetUrl, entries, settings: { interAnswerDelayMs: 1250 } });
  assert.equal(f.events.filter(x => x === 'wait:1250').length, 1);
});
test('explicit prepared target is independent of CDP tab enumeration order', async () => {
  const f = fixture({ extraTab: true });
  assert.equal((await f.controller.replaceAnchoredAnswers({ targetUrl, entries })).verified, true);
});
test('export verification is paced to avoid back-to-back Google export throttling', async () => {
  const f = fixture();
  await f.controller.replaceAnchoredAnswers({ targetUrl, entries });
  assert.ok(f.events.some(event => /^wait:1[0-9]{3}$/.test(event)));
});
test('rate-limited exports back off before verification and never skip it', async () => {
  const f = fixture({ throttleOnce: true });
  assert.equal((await f.controller.replaceAnchoredAnswers({ targetUrl, entries })).verified, true);
  assert.ok(f.events.includes('wait:5000'));
});
test('exact Google TXT hash supersedes lossy DOCX source context', async () => {
  const f = fixture({ listMarkers: true });
  const sourceTextSha256 = sha256(f.text());
  assert.equal((await f.controller.replaceAnchoredAnswers({ targetUrl, entries, sourceTextSha256, sourceContext: 'lossy DOCX list formatting' })).verified, true);
});
test('changed bullet or missing text fails exact hash preflight before deletion', async () => {
  for (const original of ['• ' + fixture().text(), fixture().text() + '\nmissing line']) {
    const f = fixture();
    await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries, sourceTextSha256: sha256(original) }), /changed since import/);
    assert.equal(f.events.filter(x => x === 'Backspace' || x === 'type').length, 0);
  }
});
test('invalid source digest fails before mutation', async () => {
  for (const sourceTextSha256 of ['', null, 'a'.repeat(63), 'A'.repeat(64), 'g'.repeat(64)]) {
    const f = fixture();
    await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries, sourceTextSha256 }), /SHA256/);
    assert.equal(f.events.length, 0);
  }
});
test('imported source context is checked before deleting any marker', async () => {
  const f = fixture();
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries, sourceContext: 'A different worksheet [Answer Here] [Answer Here]' }), /changed since import/);
  assert.equal(f.events.filter(x => x === 'Backspace' || x === 'type').length, 0);
});
test('rejects malformed or ambiguous batches before browser mutation', async () => {
  for (const bad of [[], [entries[0]], [{ ...entries[0], anchor: '' }], [{ ...entries[0], sequence: 2 }, entries[1]], [{ ...entries[0], answer: '[Answer Here]' }, entries[1]]]) {
    const f = fixture();
    await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries: bad }), /entries|anchor|sequence|answer/);
    assert.equal(f.events.filter(event => !String(event).startsWith('wait:')).length, 0);
  }
});
test('full text verification rejects misplaced answer despite correct anchor count', async () => {
  const f = fixture({ corrupt: true });
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }), error => /full document/.test(error.message) && error.mutation_started === true && error.error_code === 'REPLACEMENT_FAILED' && error.completed_sequences.length === 0);
  assert.equal(f.events.filter(x => x === 'type').length, 1);
});
test('partial typing never yields completed verification', async () => {
  const f = fixture({ partial: true });
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }), /did not complete/);
});
test('typing control rechecks the target before each CDP insert', async () => {
  const f = fixture({ changeWhileTyping: true });
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }), /does not match/);
  assert.equal(f.events.filter(x => x === 'type').length, 0);
});
test('target changes fail before any mutation', async () => {
  const f = fixture(); f.changeTarget();
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }), /does not match/);
  assert.equal(f.events.length, 0);
});
test('missing find proof fails controller before deletion or typing', async () => {
 const f=fixture({missingCounter:true});
 await assert.rejects(f.controller.replaceAnchoredAnswers({targetUrl,entries}), /find counter/);
 assert.equal(f.events.filter(x=>x==='Backspace'||x==='type').length,0);
});

test('one checkpointed answer validates the full remaining marker count without writing later answers', async () => {
  const f = fixture();
  const result = await f.controller.replaceAnchoredAnswers({ targetUrl, entries: [entries[0]], expectedAnchorCount: 2, sourceTextSha256: sha256(f.text()) });
  assert.equal(result.verified, true);
  assert.equal(f.text(), 'Q1: Café ✓\n[Paste Image Here]\nQ2: [Answer Here]');
  assert.equal(f.events.filter(x => x === 'type').length, 1);
});

test('cancellation before selection never sends input and reports no mutation', async () => {
  const f = fixture();
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }, { cancelled: () => true }), error => error.error_code === 'CANCELLED' && error.mutation_started === false);
  assert.equal(f.events.filter(x => x === 'Backspace' || x === 'type' || x === 'Control+f').length, 0);
});

test('single-answer tasks reuse their fresh validated source export, never their post-edit verification', async () => {
  const f = fixture();
  await f.controller.replaceAnchoredAnswers({ targetUrl, entries: [entries[0]], expectedAnchorCount: 2, sourceTextSha256: sha256(f.text()) });
  assert.equal(f.exports(), 2, 'one fresh source validation plus one full-document post-edit verification');
});

test('Google smart punctuation is diagnosed as an unverified editor transformation, never normalized into success', async () => {
  const f = fixture();
  const insert = f.controller.type;
  f.controller.type = (cdp, answer, settings, controls) => insert(cdp, answer.replace(/"/gu, '“'), settings, controls);
  const request = { targetUrl, expectedAnchorCount: 2, entries: [{ ...entries[0], answer: 'Keep "ASCII" exactly.' }] };
  await assert.rejects(f.controller.replaceAnchoredAnswers(request), error => error.error_code === 'EDITOR_AUTOCORRECT' && error.mutation_started === true);
  assert.equal(f.exports(), 2, 'known transformation should stop without twenty futile export polls');
});

test('tab TXT projection requires independent structured verification and never asserts full verification', async () => {
  const f = fixture();
  const insert = f.controller.type;
  f.controller.type = (cdp, answer, settings, controls) => insert(cdp, answer.replace(/\t/gu, '        '), settings, controls);
  const result = await f.controller.replaceAnchoredAnswers({ targetUrl, expectedAnchorCount: 2, entries: [{ ...entries[0], answer: 'Keep\tTabs' }] });
  assert.equal(result.status, 'completed');
  assert.equal(result.verified, false);
  assert.equal(result.text_verified, true);
  assert.equal(result.requires_structured_verification, true);
});

test('lost editor focus aborts before deletion and insertion receives an awaited focus guard', async () => {
  const f = fixture({ focusLost: true });
  await assert.rejects(f.controller.replaceAnchoredAnswers({ targetUrl, entries }), error => error.error_code === 'EDITOR_FOCUS_LOST' && error.mutation_started === false);
  assert.equal(f.events.includes('Backspace'), false);
  const ready = fixture();
  const type = ready.controller.type;
  ready.controller.type = async (cdp, answer, settings, controls) => {
    assert.equal(typeof controls.beforeInsert, 'function');
    await controls.beforeInsert();
    return type(cdp, answer, settings, controls);
  };
  assert.equal((await ready.controller.replaceAnchoredAnswers({ targetUrl, entries })).verified, true);
});
