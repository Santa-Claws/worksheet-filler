import { createTypingPlan } from './typing-plan.js';

const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

/**
 * Execute a verified plan through Playwright's CDPSession-compatible `send` API.
 * The caller owns focus/context checks and supplies cancellation/pause callbacks.
 */
export async function typeWithCdp(cdp, text, settings, controls = {}) {
  const plan = settings.mode === 'normal'
    ? [{ type: 'insert', text }]
    : createTypingPlan(text, { ...settings, typoRate: 0 });
  for (const action of plan) {
    if (controls.cancelled?.()) return { status: 'cancelled' };
    while (controls.paused?.()) {
      if (controls.cancelled?.()) return { status: 'cancelled' };
      await sleep(100);
    }
    if (action.type === 'insert') await cdp.send('Input.insertText', { text: action.text });
    if (action.type === 'pause') await sleep(action.durationMs);
    if (action.type === 'backspace') {
      for (let index = 0; index < action.count; index += 1) {
        await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 });
        await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Backspace', code: 'Backspace', windowsVirtualKeyCode: 8 });
      }
    }
  }
  return { status: 'completed' };
}
