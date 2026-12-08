import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
const sha256 = text => createHash('sha256').update(text, 'utf8').digest('hex');
import { BrowserController } from '../services/writer/src/browser-controller.js';

const targetUrl = 'https://docs.google.com/document/d/fresh-test/edit';
const entries = [1, 2].map(sequence => ({ sequence, slot_id: `s${sequence}`, anchor: '[Answer Here]', answer: sequence === 1 ? 'Café ✓' : 'Blue\n水' }));
function fixture({ corrupt = false, partial = false, changeWhileTyping = false, extraTab = false, throttleOnce = false, listMarkers = false, missingCounter = false } = {}) {
  let text = (listMarkers ? '• 1.\t' : '') + 'Q1: [Answer Here]\n[Paste Image Here]\nQ2: [Answer Here]';
  let url = targetUrl;
  const events = [];
  let query = '', ordinal = 2;
  const page = { url: () => url, keyboard: { press: async key => events.push(key) }, locator: selector => ({ focus: async () => {}, fill: async value => { query = value; ordinal = Math.min(2, text.split('[Answer Here]').length - 1); events.push(selector); events.push(value); }, waitFor: async () => {}, count: async () => missingCounter ? 0 : 1, isVisible: async () => true, isEnabled: async () => true, innerText: async () => query ? `${ordinal} of ${text.split('[Answer Here]').length - 1}` : '', click: async () => { ordinal--; events.push('previous'); } }), waitForTimeout: async ms => events.push(`wait:${ms}`) };
  let throttled = false;
  const context = { pages: () => extraTab ? [page, { url: () => 'about:blank' }] : [page], newCDPSession: async () => ({ detach: async () => {} }), request: { get: async () => {
    if (throttleOnce && !throttled) {
      throttled = true;
      return { ok: () => false, status: () => 429, headers: () => ({ 'retry-after': '5' }) };
    }
    return { ok: () => true, headers: () => ({ 'content-type': 'text/plain' }), body: async () => Buffer.from(text) };
  } } };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }), type: async (_cdp, answer, _settings, controls) => {
    if (changeWhileTyping) { url = 'https://docs.google.com/document/d/other/edit'; controls.cancelled(); }
    events.push('type');
    text = corrupt ? text.replace('[Answer Here]', '') + answer : text.replace('[Answer Here]', answer);
    return { status: partial ? 'cancelled' : 'completed' };
  } });
  return { controller, events, text: () => text, changeTarget: () => { url = 'https://docs.google.com/document/d/other/edit'; } };
}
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
