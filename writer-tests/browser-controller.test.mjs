import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';

import { BrowserController } from '../services/writer/src/browser-controller.js';

function buildController(currentUrl = 'https://docs.google.com/document/d/test-document-id/edit', { changed = false, throttleDocx = false } = {}) {
  let docxExported = false;
  let throttled = false;
  const calls = [];
  const page = {
    waitForTimeout: async ms => calls.push({ type: 'wait', ms }),
    url: () => currentUrl,
    goto: async (url) => {
      calls.push({ type: 'goto', url });
      currentUrl = url;
    },
  };
  const cdp = { send: async (method, payload) => calls.push({ type: 'cdp', method, payload }) };
  const context = {
    pages: () => [page],
    newPage: async () => page,
    newCDPSession: async () => cdp,
    request: {
      get: async (url) => {
        calls.push({ type: 'export', url });
        const docx = url.endsWith('format=docx');
        if (docx && throttleDocx && !throttled) { throttled = true; return { ok: () => false, status: () => 429, headers: () => ({ 'retry-after': '7' }) }; }
        if (docx) docxExported = true;
        return { ok: () => true, status: () => 200, headers: () => ({ 'content-type': docx ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' : 'text/plain' }), body: async () => Buffer.from(docx ? 'PK test document' : '\uFEFF• Q1\r\n1. Q2' + (changed && docxExported ? ' changed' : '')) };
      },
    },
  };
  const browser = { contexts: () => [context] };
  return { controller: new BrowserController({ connect: async () => browser }), calls };
}

test('current document resolves actual browser focus rather than tab enumeration order', async () => {
  const focused = { evaluate: async () => true };
  const background = { evaluate: async () => false };
  const commands = [];
  const context = { pages: () => [focused, background], newCDPSession: async () => ({
    send: async (method, value) => commands.push({ method, value }), detach: async () => {},
  }) };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  assert.equal((await controller.currentPage()).page, focused);
  assert.equal(commands.filter(x => x.method === 'Emulation.setFocusEmulationEnabled' && x.value.enabled === false).length, 2);
  focused.evaluate = async () => false;
  await assert.rejects(controller.currentPage(), /select.*tab/i);
});
test('server writer navigates only to a canonical Google Docs edit URL', async () => {
  const { controller, calls } = buildController('about:blank');

  const result = await controller.navigate('https://docs.google.com/document/d/test-document-id/edit');

  assert.deepEqual(result, { documentId: 'test-document-id' });
  assert.deepEqual(calls, [{ type: 'goto', url: 'https://docs.google.com/document/d/test-document-id/edit' }]);
  await assert.rejects(
    controller.navigate('https://example.test/document/d/test-document-id/edit'),
    /canonical Google Docs edit URL/,
  );
});

test('server writer refuses to type unless the persistent browser is on the prepared document', async () => {
  const { controller } = buildController('https://docs.google.com/document/d/another-document/edit');

  await assert.rejects(
    controller.typeAtFocusedDocument({
      targetUrl: 'https://docs.google.com/document/d/test-document-id/edit',
      text: 'blue',
      settings: { mode: 'normal' },
    }),
    /does not match the prepared Google Doc/,
  );
});

test('server writer sends normal-mode text through CDP only after target verification', async () => {
  const { controller, calls } = buildController();

  assert.deepEqual(
    await controller.typeAtFocusedDocument({
      targetUrl: 'https://docs.google.com/document/d/test-document-id/edit',
      text: 'Café\n✓',
      settings: { mode: 'normal' },
    }),
    { status: 'completed' },
  );
  assert.deepEqual(calls, [{
    type: 'cdp',
    method: 'Input.insertText',
    payload: { text: 'Café\n✓' },
  }]);
});

test('snapshot import rejects source changes during DOCX export', async () => {
  const { controller } = buildController(undefined, { changed: true });
  await assert.rejects(controller.exportCurrentDocument(), /source changed during import/);
});
test('DOCX export throttling backs off and still verifies text snapshot', async () => {
  const { controller, calls } = buildController(undefined, { throttleDocx: true });
  assert.match((await controller.exportCurrentDocument()).sourceTextSha256, /^[a-f0-9]{64}$/);
  assert.ok(calls.some(call => call.type === 'wait' && call.ms >= 7000));
});
test('server writer exports the currently open Google Doc using its browser session', async () => {
  const { controller, calls } = buildController();

  const exported = await controller.exportCurrentDocument();

  assert.equal(exported.documentId, 'test-document-id');
  assert.deepEqual(exported.content, Buffer.from('PK test document'));
  assert.equal(exported.sourceTextSha256, createHash('sha256').update('• Q1\n1. Q2').digest('hex'));
  assert.deepEqual(calls.filter(call => call.type === 'export').map(call => new URL(call.url).searchParams.get('format')), ['txt', 'docx', 'txt']);
  assert.ok(calls.some(call => call.type === 'wait' && call.ms > 0));
});
