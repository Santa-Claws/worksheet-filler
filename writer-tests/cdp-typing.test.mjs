import assert from 'node:assert/strict';
import test from 'node:test';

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
