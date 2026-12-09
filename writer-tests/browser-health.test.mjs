import assert from 'node:assert/strict';
import test from 'node:test';
import * as writer from '../services/writer/src/server.js';
import { BrowserController, exportDocumentText } from '../services/writer/src/browser-controller.js';

test('CDP connector reconnects stale browsers with bounded attempts and coalesces callers', async () => {
  assert.equal(typeof writer.createBrowserConnector, 'function');
  let calls = 0, connected = true;
  const first = { isConnected: () => connected, on() {} };
  const second = { isConnected: () => true, on() {} };
  const connect = writer.createBrowserConnector({ connect: async () => (++calls === 1 ? first : second), sleep: async () => {} });
  assert.equal(await connect(), first);
  connected = false;
  const results = await Promise.all([connect(), connect()]);
  assert.deepEqual(results, [second, second]); assert.equal(calls, 2);
  let failed = 0;
  const unavailable = writer.createBrowserConnector({ connect: async () => { failed++; throw new Error('offline'); }, sleep: async () => {} });
  await assert.rejects(unavailable(), /unavailable/); assert.equal(failed, 2);
});

test('read-only targeted text inspection returns exact normalized export and hash without keyboard input', async () => {
  const page = { url: () => 'https://docs.google.com/document/d/test-disposable/edit', waitForTimeout: async () => {} };
  const context = { pages: () => [page], request: { get: async () => ({ ok: () => true, headers: () => ({ 'content-type': 'text/plain' }), body: async () => Buffer.from('\ufeffQ\r\n[Answer Here]\t \n') }) } };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  assert.equal(typeof controller.readTargetText, 'function');
  const result = await controller.readTargetText('https://docs.google.com/document/d/test-disposable/edit');
  assert.equal(result.text, 'Q\n[Answer Here]\t \n');
  assert.match(result.sha256, /^[a-f0-9]{64}$/u);
  assert.equal(result.documentId, 'test-disposable');
  await assert.rejects(controller.readTargetText('https://docs.google.com/document/d/test-other/edit'), /does not match/);
});

test('browser status reports bounded DOM authentication hints without reading cookies or document text', async () => {
  const page = { url: () => 'https://docs.google.com/document/d/test-disposable/edit', evaluate: async () => ({ signed_in: true, editor_ready: true, reauthentication_required: false }) };
  const context = { pages: () => [page], cookies: () => assert.fail('must not inspect credential material') };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  assert.equal(typeof controller.status, 'function');
  assert.deepEqual(await controller.status(), { connected: true, authentication: 'signed_in', editor_ready: true, document_open: true });
});

test('an account chooser is reported even when another restored editor still has a signed-in hint', async () => {
  const editor = { url: () => 'https://docs.google.com/document/d/test-disposable/edit', evaluate: async () => ({ signed_in: true, editor_ready: true, focused: false }) };
  const chooser = { url: () => 'https://accounts.google.com/v3/signin/accountchooser?service=wise' };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [{ pages: () => [editor, chooser], newCDPSession: async () => ({ send: async () => {}, detach: async () => {} }) }] }) });
  const status = await controller.status();
  assert.equal(status.authentication, 'account_selection_required');
  assert.equal(status.editor_ready, true);
});

test('a stale background chooser does not override the actually focused signed-in editor', async () => {
  let focusReset = false, detached = false;
  const editor = { url: () => 'https://docs.google.com/document/d/test-disposable/edit', evaluate: async () => ({ signed_in: true, editor_ready: true, focused: focusReset }) };
  const chooser = { url: () => 'https://accounts.google.com/v3/signin/accountchooser?service=wise' };
  const context = {
    pages: () => [editor, chooser],
    newCDPSession: async target => {
      assert.equal(target, editor);
      return { send: async (method, value) => {
        assert.equal(method, 'Emulation.setFocusEmulationEnabled');
        assert.deepEqual(value, { enabled: false }); focusReset = true;
      }, detach: async () => { detached = true; } };
    },
  };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  const status = await controller.status();
  assert.equal(status.authentication, 'signed_in');
  assert.equal(status.editor_ready, true);
  assert.equal(focusReset, true);
  assert.equal(detached, true);
});

test('the focused editor is detected beyond the first three document tabs', async () => {
  const editors = [0, 1, 2, 3].map(index => ({
    url: () => `https://docs.google.com/document/d/test-disposable-${index}/edit`,
    evaluate: async () => ({ signed_in: true, editor_ready: true, focused: index === 3 }),
  }));
  const chooser = { url: () => 'https://accounts.google.com/v3/signin/accountchooser' };
  let sessions = 0;
  const context = { pages: () => [...editors, chooser], newCDPSession: async () => { sessions++; return { send: async () => {}, detach: async () => {} }; } };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  assert.equal((await controller.status()).authentication, 'signed_in');
  assert.equal(sessions, 4);
});

test('timed-out status inspection releases its temporary CDP session', { timeout: 4000 }, async () => {
  let detached = 0;
  const editor = { url: () => 'https://docs.google.com/document/d/test-disposable/edit', evaluate: () => new Promise(() => {}) };
  const chooser = { url: () => 'https://accounts.google.com/v3/signin/accountchooser' };
  const context = { pages: () => [editor, chooser], newCDPSession: async () => ({ send: async () => {}, detach: async () => { detached++; } }) };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  const status = await controller.status();
  assert.equal(status.authentication, 'account_selection_required');
  assert.equal(detached, 1, 'periodic status checks must not leak attached sessions when a renderer hangs');
});

test('a late status session is detached without changing focus or reading a page', { timeout: 4000 }, async () => {
  let attach, sent = 0, detached = 0, evaluated = 0;
  const editor = { url: () => 'https://docs.google.com/document/d/test-disposable/edit', evaluate: async () => { evaluated++; return {}; } };
  const chooser = { url: () => 'https://accounts.google.com/v3/signin/accountchooser' };
  const context = { pages: () => [editor, chooser], newCDPSession: () => new Promise(resolve => { attach = resolve; }) };
  const controller = new BrowserController({ connect: async () => ({ contexts: () => [context] }) });
  await controller.status();
  attach({ send: async () => { sent++; }, detach: async () => { detached++; } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(detached, 1);
  assert.equal(sent, 0);
  assert.equal(evaluated, 0);
});

test('transient export failures retry bounded read-only requests with explicit timeouts', async () => {
  let calls = 0;
  const context = { request: { get: async (_url, options) => {
    assert.ok(options?.timeout > 0 && options.timeout <= 8000);
    if (++calls === 1) return { ok: () => false, status: () => 503, headers: () => ({}) };
    return { ok: () => true, headers: () => ({ 'content-type': 'text/plain' }), body: async () => Buffer.from('exact\t\n') };
  } } };
  assert.equal(await exportDocumentText({ context, page: { waitForTimeout: async () => {} }, documentId: 'test-disposable' }), 'exact\t\n');
  assert.equal(calls, 2);
});
