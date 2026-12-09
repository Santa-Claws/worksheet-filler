import assert from 'node:assert/strict';
import test from 'node:test';
import { createWriterServer } from '../services/writer/src/server.js';

const payload = {
  taskId: 'test-task-1', targetUrl: 'https://docs.google.com/document/d/test-disposable/edit',
  sourceTextSha256: 'a'.repeat(64), expectedAnchorCount: 2,
  entries: [{ sequence: 1, slot_id: 'slot-one', anchor: '[Answer Here]', answer: 'Café ✓\n水' }],
  settings: { mode: 'normal' },
};
async function withServer(controller, run) {
  const server = createWriterServer({ controller });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  const post = async (path, body = {}) => {
    const response = await fetch(base + path, { method: 'POST', body: JSON.stringify(body) });
    return { code: response.status, body: await response.json() };
  };
  try { await run(post); } finally { await new Promise(resolve => server.close(resolve)); }
}

test('asynchronous single-answer execution survives the start request and exposes verified completion', async () => {
  let finish, entered;
  const gate = new Promise(resolve => { finish = resolve; });
  const started = new Promise(resolve => { entered = resolve; });
  let calls = 0;
  await withServer({ replaceAnchoredAnswers: async (body, controls) => {
    calls++; assert.equal(body.expectedAnchorCount, 2);
    assert.equal(body.settings.mode, 'normal');
    assert.equal(typeof controls.cancelled, 'function');
    entered(); await gate;
    return { status: 'completed', verified: true, completed_sequences: [1] };
  } }, async post => {
    const accepted = await post('/browser/tasks', payload);
    assert.equal(accepted.code, 202);
    await started;
    assert.equal((await post('/browser/tasks/status', { taskId: payload.taskId })).body.status, 'running');
    assert.equal((await post('/browser/tasks', payload)).code, 202);
    assert.equal(calls, 1, 'idempotent start must not replay text');
    assert.equal((await post('/browser/navigate', { targetUrl: payload.targetUrl })).code, 409);
    assert.equal((await post('/browser/tasks', { ...payload, taskId: 'other-task' })).code, 409);
    finish();
    for (let i = 0; i < 30; i++) {
      const status = (await post('/browser/tasks/status', { taskId: payload.taskId })).body;
      if (status.status === 'completed') {
        assert.equal(status.verified, true); assert.deepEqual(status.completed_sequences, [1]);
        assert.equal(JSON.stringify(status).includes(payload.entries[0].answer), false);
        await new Promise(resolve => setTimeout(resolve, 10));
        const later = (await post('/browser/tasks/status', { taskId: payload.taskId })).body;
        assert.equal(later.progress.elapsed_ms, status.progress.elapsed_ms, 'completed execution duration must not keep increasing');
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    assert.fail('task did not finish');
  });
});

test('settings have one authoritative deployment default and status remains available while busy', async () => {
  await withServer({ status: async () => ({ connected: true, authentication: 'unknown', editor_ready: true, document_open: true }) }, async post => {
    const defaults = await post('/typing-settings');
    assert.equal(defaults.code, 200);
    assert.equal(defaults.body.settings.mode, 'character_by_character');
    assert.equal(defaults.body.settings.typoRate, 0);
    const status = await post('/browser/status');
    assert.equal(status.code, 200);
    assert.equal(status.body.connected, true);
    assert.deepEqual(status.body.typing_defaults, defaults.body.settings);
    assert.equal(status.body.busy, false);
  });
});
