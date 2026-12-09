import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { createTypingPlan, iterateTypingPlan, normalizeSettings } from '../services/writer/src/typing-plan.js';
import { createTypingPlan as upstreamPlan } from '../services/writer/vendor/man-typer/src/typing-plan.js';

const vendor = new URL('../services/writer/vendor/man-typer/', import.meta.url);

test('vendored portable modules match the pinned SHA-256 provenance', async () => {
  const provenance = JSON.parse(await readFile(new URL('provenance.json', vendor)));
  assert.equal(provenance.commit, '876e9582e39bb3bd0411a63e6d5dfaac9e830d63');
  assert.deepEqual(Object.keys(provenance.files).sort(), ['LICENSE', 'src/playback.js', 'src/text-analysis.js', 'src/typing-plan.js', 'src/typing-rhythm.js', 'src/word-previews.js']);
  for (const [file, hash] of Object.entries(provenance.files)) {
    assert.equal(createHash('sha256').update(await readFile(new URL(file, vendor))).digest('hex'), hash, file);
  }
});

test('worksheet planner is the actual upstream rhythm with all textual edits disabled', () => {
  const text = 'A quick actor began writing!\r\n\r\ne\u0301 👩🏽‍💻 🇨🇦\t中文。次 3.14…';
  for (let seed = 0; seed < 32; seed += 1) {
    const settings = { seed, typoRate: 0.4, previewRate: 1, previewWordChanges: true, wordPreviewRate: 1, correctionsEnabled: true };
    const plan = createTypingPlan(text, settings);
    assert.deepEqual(plan, upstreamPlan(text, normalizeSettings(settings)));
    assert.equal(plan.filter(action => action.type === 'insert').map(action => action.text).join(''), text);
    assert.ok(!plan.some(action => action.type === 'backspace'));
    assert.equal(plan.at(-1).type, 'insert');
  }
});

test('streaming iterator does not materialize or sample the remaining document', () => {
  let samples = 0;
  const plan = iterateTypingPlan('word '.repeat(100_000), {}, () => { samples += 1; return 0.5; });
  assert.equal(samples, 0);
  assert.deepEqual(plan.next().value, { type: 'insert', text: 'w' });
  assert.equal(samples, 0);
  assert.equal(plan.next().value.type, 'pause');
  assert.equal(samples, 2);
  plan.return();
});
