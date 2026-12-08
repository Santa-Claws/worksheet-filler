import assert from 'node:assert/strict';
import test from 'node:test';

import { createWriterServer, writerBindHost } from '../services/writer/src/server.js';

async function withServer(options, run) {
  const server = createWriterServer(options);
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  try {
    const { port } = server.address();
    await run(`http://127.0.0.1:${port}`);
  } finally {
    await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
}

test('replacement endpoint validates exact completion and locks concurrent browser mutations', async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  let entered;
  const started = new Promise(resolve => { entered = resolve; });
  const payload = { targetUrl: 'https://docs.google.com/document/d/fresh/edit', entries: [{ sequence: 1, slot_id: 'one', anchor: '[Answer Here]', answer: 'Blue' }], settings: { mode: 'normal' } };
  await withServer({ controller: { replaceAnchoredAnswers: async () => { entered(); await pending; return { status: 'completed', verified: true, completed_sequences: [] }; }, navigate: async () => ({}) } }, async base => {
    const first = fetch(`${base}/browser/replace-anchors`, { method: 'POST', body: JSON.stringify(payload) });
    // A missing endpoint must fail promptly instead of waiting on an uncalled controller.
    const startedOrResponse = await Promise.race([started.then(() => 'started'), first.then(() => 'response')]);
    assert.equal(startedOrResponse, 'started');
    const second = await fetch(`${base}/browser/navigate`, { method: 'POST', body: JSON.stringify({ targetUrl: payload.targetUrl }) });
    assert.equal(second.status, 409);
    const preflight = await fetch(`${base}/browser/preflight`, { method: 'POST', body: JSON.stringify(payload) });
    assert.equal(preflight.status, 409);
    const busy = await preflight.json();
    assert.equal(busy.error_code, 'BROWSER_BUSY');
    assert.equal(Object.hasOwn(busy, 'mutation_started'), false);
    release();
    const response = await first;
    assert.equal(response.status, 400);
    assert.equal((await response.json()).verified, false);
  });
});

test('replacement API returns only fully verified ordered batches and rejects malformed input', async () => {
  let calls = 0;
  const payload = { targetUrl: 'https://docs.google.com/document/d/fresh/edit', entries: [{ sequence: 1, slot_id: 'one', anchor: '[Answer Here]', answer: 'Blue' }], settings: { mode: 'normal' } };
  await withServer({ controller: { replaceAnchoredAnswers: async body => {
    calls++; assert.deepEqual(body, payload);
    return { status: 'completed', verified: true, completed_sequences: [1] };
  } } }, async base => {
    const send = body => fetch(`${base}/browser/replace-anchors`, { method: 'POST', body: JSON.stringify(body) });
    const response = await send(payload);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { status: 'completed', verified: true, completed_sequences: [1] });
    for (const body of [{ ...payload, entries: [] }, { ...payload, settings: [] }, { ...payload, targetUrl: 'http://example.com' }]) {
      const bad = await send(body); assert.equal(bad.status, 400); assert.equal((await bad.json()).verified, false);
    }
    assert.equal(calls, 1);
  });
});

test('writer defaults its control API to loopback', () => {
  assert.equal(writerBindHost(), '127.0.0.1');
  assert.equal(writerBindHost('127.0.0.2'), '127.0.0.2');
});

test('writer browser API navigates only through its controller', async () => {
  const calls = [];
  await withServer({ controller: {
    navigate: async (targetUrl) => {
      calls.push(targetUrl);
      return { documentId: 'test-document-id' };
    },
    typeAtFocusedDocument: async () => assert.fail('must not type'),
  },
  }, async (baseUrl) => {
    const response = await fetch(`${baseUrl}/browser/navigate`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ targetUrl: 'https://docs.google.com/document/d/test-document-id/edit' }),
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { documentId: 'test-document-id' });
  });
  assert.deepEqual(calls, ['https://docs.google.com/document/d/test-document-id/edit']);
});

test('writer browser API forwards approved text and settings to a target-verified controller', async () => {
  const calls = [];
  await withServer({ controller: {
    navigate: async () => assert.fail('must not navigate'),
    typeAtFocusedDocument: async (request) => {
      calls.push(request);
      return { status: 'completed' };
    },
  },
  }, async (baseUrl) => {
    const response = await fetch(`${baseUrl}/browser/type`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        targetUrl: 'https://docs.google.com/document/d/test-document-id/edit',
        text: 'Reviewed answer',
        settings: { mode: 'normal', minDelayMs: 20, maxDelayMs: 65 },
      }),
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { status: 'completed' });
  });
  assert.deepEqual(calls, [{
    targetUrl: 'https://docs.google.com/document/d/test-document-id/edit',
    text: 'Reviewed answer',
    settings: { mode: 'normal', minDelayMs: 20, maxDelayMs: 65 },
  }]);
});

test('writer waits the configured delay before typing the next reviewed answer', async () => {
  const events = [];
  await withServer({
    controller: {
      navigate: async () => assert.fail('must not navigate'),
      typeAtFocusedDocument: async () => {
        events.push('type');
        return { status: 'completed' };
      },
    },
    sleep: async (milliseconds) => events.push(`delay:${milliseconds}`),
  }, async (baseUrl) => {
    const response = await fetch(`${baseUrl}/browser/type`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        targetUrl: 'https://docs.google.com/document/d/test-document-id/edit',
        text: 'Reviewed answer',
        settings: { mode: 'normal', interAnswerDelayMs: 1250 },
      }),
    });
    assert.equal(response.status, 200);
  });
  assert.deepEqual(events, ['delay:1250', 'type']);
});

test('writer exposes the current Google Doc as a DOCX download only through its controller', async () => {
  await withServer({ controller: {
    navigate: async () => assert.fail('must not navigate'),
    typeAtFocusedDocument: async () => assert.fail('must not type'),
    exportCurrentDocument: async () => ({ documentId: 'test-document-id', sourceTextSha256: 'a'.repeat(64), content: Buffer.from('PK test document') }),
  } }, async (baseUrl) => {
    const response = await fetch(`${baseUrl}/browser/current-document.docx`);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('x-google-doc-document-id'), 'test-document-id');
    assert.equal(response.headers.get('x-google-doc-source-sha256'), 'a'.repeat(64));
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), Buffer.from('PK test document'));
  });
});
