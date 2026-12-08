import assert from 'node:assert/strict';
import test from 'node:test';

import { createTypingPlan } from '../services/writer/src/typing-plan.js';

test('typing plan preserves unicode and newlines with no generated typos', () => {
  const plan = createTypingPlan('Café\n✓', { typoRate: 0, minDelayMs: 1, maxDelayMs: 1 }, () => 0.5);
  assert.deepEqual(plan.filter((action) => action.type === 'insert').map((action) => action.text).join(''), 'Café\n✓');
  assert.equal(plan.some((action) => action.type === 'backspace'), false);
});

test('typing plan normalizes inverted delay range', () => {
  const plan = createTypingPlan('A', { typoRate: 0, minDelayMs: 9, maxDelayMs: 2 }, () => 0);
  assert.equal(plan[1].durationMs, 2);
});
