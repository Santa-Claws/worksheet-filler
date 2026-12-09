import assert from 'node:assert/strict';
import test from 'node:test';

import { createTypingPlan, normalizeSettings } from '../services/writer/src/typing-plan.js';

test('typing plan preserves unicode and newlines with no generated typos', () => {
  const plan = createTypingPlan('Café\n✓', { typoRate: 0, minDelayMs: 1, maxDelayMs: 1 }, () => 0.5);
  assert.deepEqual(plan.filter((action) => action.type === 'insert').map((action) => action.text).join(''), 'Café\n✓');
  assert.equal(plan.some((action) => action.type === 'backspace'), false);
});

test('typing plan normalizes inverted delay range', () => {
  const plan = createTypingPlan('AB', { humanLike: false, typoRate: 0, minDelayMs: 9, maxDelayMs: 2 }, () => 0);
  assert.equal(plan[1].durationMs, 5);
});

test('deployment defaults are paced and numeric input is strict', () => {
  const env = { TYPING_MODE: 'normal', TYPING_DELAY_MS_MIN: '23', TYPING_DELAY_MS_MAX: '45' };
  assert.equal(normalizeSettings({}, {}).mode, 'character_by_character');
  assert.equal(normalizeSettings({}, env).mode, 'normal');
  const settings = normalizeSettings({ mode: 'NORMAL', minDelayMs: false, maxDelayMs: '', humanLike: 'false', typoRate: 0.4, previewRate: 1 }, env);
  assert.equal(settings.mode, 'character_by_character');
  assert.equal(settings.minDelayMs, 23);
  assert.equal(settings.maxDelayMs, 45);
  assert.equal(settings.humanLike, true);
  assert.equal(settings.typoRate, 0);
  assert.equal(settings.previewRate, 0);
  assert.equal(normalizeSettings({ minDelayMs: '31', maxDelayMs: '32' }, env).minDelayMs, 31);
});

test('profile defaults and each explicit bound take precedence independently', () => {
  assert.equal(normalizeSettings({ profile: 'deliberate' }, {}).minDelayMs, 125);
  assert.equal(normalizeSettings({ profile: 'steady' }, {}).maxDelayMs, 120);
  const settings = normalizeSettings({ minDelayMs: 30 }, { TYPING_DELAY_MS_MIN: '100', TYPING_DELAY_MS_MAX: '20' });
  assert.equal(settings.minDelayMs, 20);
  assert.equal(settings.maxDelayMs, 30);
});
