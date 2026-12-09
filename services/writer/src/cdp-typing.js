import { iterateTypingPlan, normalizeSettings } from './typing-plan.js';
import { playTypingPlan, wait } from '../vendor/man-typer/src/playback.js';

/**
 * Execute a verified plan through Playwright's CDPSession-compatible `send` API.
 * The caller owns focus/context checks and supplies cancellation/pause callbacks.
 */
export async function typeWithCdp(cdp, text, settings = {}, controls = {}) {
  if (typeof text !== 'string') throw new TypeError('Typing text must be a string');
  const config = normalizeSettings(settings);
  const plan = config.mode === 'normal'
    ? [{ type: 'insert', text }]
    : iterateTypingPlan(text, config);
  const cancellation = new AbortController();
  let guardFailure;
  const checkCancellation = () => {
    if (guardFailure) return true;
    try {
      if (controls.cancelled?.()) cancellation.abort();
    } catch (error) {
      guardFailure = error;
      cancellation.abort();
    }
    return cancellation.signal.aborted;
  };
  let insertedCodeUnits = 0;
  // Bridge the legacy predicate to upstream's abortable timer.
  const poll = setInterval(checkCancellation, 25);
  try {
    function* guardedPlan() {
      for (const action of plan) {
        if (checkCancellation()) return;
        yield action;
      }
      checkCancellation();
    }
    await playTypingPlan(guardedPlan(), {
      async insert(unit) {
        if (checkCancellation()) return;
        while (controls.paused?.()) {
          await wait(25, cancellation.signal);
          if (checkCancellation()) return;
        }
        if (checkCancellation()) return;
        await controls.beforeInsert?.();
        if (checkCancellation()) return;
        await cdp.send('Input.insertText', { text: unit });
        insertedCodeUnits += unit.length;
        await controls.onProgress?.({ characters_sent: insertedCodeUnits, characters_total: text.length });
      },
      backspace() { throw new Error('Corrections are disabled for worksheet execution'); },
    }, cancellation.signal);
    const cancelled = checkCancellation();
    if (guardFailure) throw guardFailure;
    return { status: cancelled ? 'cancelled' : 'completed' };
  } finally {
    clearInterval(poll);
  }
}
