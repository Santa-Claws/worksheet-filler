import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';

import { typeWithCdp } from '../services/writer/src/cdp-typing.js';

test('CDP writer sends normal-mode text as a single Unicode-safe insert action', async () => {
  const calls = [];
  const cdp = { send: async (method, payload) => calls.push({ method, payload }) };
  const result = await typeWithCdp(cdp, 'Café\n✓', { mode: 'normal' });
  assert.deepEqual(result, { status: 'completed' });
  assert.deepEqual(calls, [{ method: 'Input.insertText', payload: { text: 'Café\n✓' } }]);
});

test('CDP writer stops before input when cancelled', async () => {
  const cdp = { send: async () => assert.fail('must not send after cancellation') };
  assert.deepEqual(await typeWithCdp(cdp, 'answer', { mode: 'human' }, { cancelled: () => true }), { status: 'cancelled' });
});

test('default playback streams complete graphemes and reports acknowledged UTF-16 progress', async () => {
  const units = ['e\u0301', '👩🏽‍💻', '\t', '\r\n', '。'];
  const sent = [];
  const progress = [];
  const result = await typeWithCdp({ send: async (method, payload) => sent.push([method, payload.text]) }, units.join(''),
    { minDelayMs: 5, maxDelayMs: 5, pauseIntensity: 0, typoRate: 0.4, previewRate: 1 },
    { onProgress: value => progress.push(value) });
  assert.deepEqual(result, { status: 'completed' });
  assert.deepEqual(sent, units.map(unit => ['Input.insertText', unit]));
  assert.deepEqual(progress.at(-1), { characters_sent: units.join('').length, characters_total: units.join('').length });
});

test('cancellation interrupts a long engine wait within 100 ms without another send', async () => {
  let cancelled = false;
  let cancellationTime;
  const calls = [];
  const result = await typeWithCdp({ send: async (method, payload) => {
    calls.push(payload.text);
    setTimeout(() => { cancelled = true; cancellationTime = performance.now(); }, 10);
  } }, 'ab', { minDelayMs: 1000, maxDelayMs: 1000 }, { cancelled: () => cancelled });
  assert.equal(result.status, 'cancelled');
  assert.ok(performance.now() - cancellationTime <= 100);
  assert.deepEqual(calls, ['a']);
});

test('unpausing and cancellation in the same callback never sends input', async () => {
  let cancelled = false;
  let paused = true;
  let polls = 0;
  const result = await typeWithCdp({ send: async () => assert.fail('send after cancelled') }, 'abc', { mode: 'normal' }, {
    cancelled: () => cancelled,
    paused: () => {
      polls += 1;
      if (polls === 2) { paused = false; cancelled = true; }
      return paused;
    },
  });
  assert.equal(result.status, 'cancelled');
});

test('paused playback cancels within 100 ms', async () => {
  let cancelled = false;
  let cancellationTime;
  const timer = setTimeout(() => { cancelled = true; cancellationTime = performance.now(); }, 10);
  try {
    const result = await typeWithCdp({ send: async () => assert.fail('paused send') }, 'abc', {}, {
      cancelled: () => cancelled, paused: () => true,
    });
    assert.equal(result.status, 'cancelled');
    assert.ok(performance.now() - cancellationTime <= 100);
  } finally { clearTimeout(timer); }
});

test('failed CDP insertion stops the stream and reports no unacknowledged progress', async () => {
  let sends = 0;
  const progress = [];
  const error = new Error('CDP disconnected');
  await assert.rejects(typeWithCdp({ send: async () => { sends += 1; throw error; } }, 'abc', {}, {
    onProgress: value => progress.push(value),
  }), error);
  assert.equal(sends, 1);
  assert.deepEqual(progress, []);
});

test('large execution starts streaming and stops after its first acknowledged insertion', async () => {
  let cancelled = false;
  let sends = 0;
  const text = 'A quick text. '.repeat(50_000);
  const result = await typeWithCdp({ send: async (_, { text: unit }) => {
    assert.equal(unit, 'A');
    sends += 1;
    cancelled = true;
  } }, text, {}, { cancelled: () => cancelled });
  assert.deepEqual(result, { status: 'cancelled' });
  assert.equal(sends, 1);
});

test('a throwing target/cancellation guard during a wait rejects instead of crashing the worker', () => {
  const moduleUrl = new URL('../services/writer/src/cdp-typing.js', import.meta.url).href;
  const child = spawnSync(process.execPath, ['--input-type=module', '-e', `
    import { typeWithCdp } from ${JSON.stringify(moduleUrl)};
    let changed = false;
    try {
      await typeWithCdp({ send: async () => { setTimeout(() => { changed = true; }, 10); } }, 'ab',
        { minDelayMs: 1000, maxDelayMs: 1000 },
        { cancelled: () => { if (changed) throw new Error('target changed'); return false; } });
      process.exitCode = 2;
    } catch (error) {
      if (error.message !== 'target changed') throw error;
      console.log('guard failure safely rejected');
    }
  `], { encoding: 'utf8', timeout: 1500 });
  assert.equal(child.status, 0, child.stderr);
  assert.match(child.stdout, /guard failure safely rejected/);
});

test('beforeInsert is awaited before every CDP send and cancellation is rechecked afterward', async () => {
  const events = [];
  let cancelled = false;
  let checks = 0;
  const result = await typeWithCdp({ send: async (_, { text }) => events.push(`send:${text}`) }, 'ab',
    { minDelayMs: 5, maxDelayMs: 5 }, {
      cancelled: () => cancelled,
      beforeInsert: async () => {
        events.push('checking');
        await Promise.resolve();
        events.push('checked');
        checks += 1;
        if (checks === 2) cancelled = true;
      },
    });
  assert.deepEqual(result, { status: 'cancelled' });
  assert.deepEqual(events, ['checking', 'checked', 'send:a', 'checking', 'checked']);
});
