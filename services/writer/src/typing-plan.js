import { normalizeSettings as normalizeEngineSettings, iterateTypingPlan as iterateEnginePlan } from '../vendor/man-typer/src/typing-plan.js';

export function normalizeSettings(settings = {}, env = process.env) {
  if (!settings || typeof settings !== 'object' || Array.isArray(settings)) settings = {};
  const normalized = normalizeEngineSettings({
    ...settings,
    minDelayMs: numeric(settings.minDelayMs) ? settings.minDelayMs : env.TYPING_DELAY_MS_MIN,
    maxDelayMs: numeric(settings.maxDelayMs) ? settings.maxDelayMs : env.TYPING_DELAY_MS_MAX,
    humanLike: typeof settings.humanLike === 'boolean' ? settings.humanLike : true,
    typoRate: 0,
    previewRate: 0,
    previewWordChanges: false,
  });
  const mode = settings.mode ?? env.TYPING_MODE;
  return { ...normalized, mode: mode === 'normal' ? 'normal' : 'character_by_character' };
}

/** Compatibility helper: execution uses the lazy iterator, not this array. */
export function createTypingPlan(text, settings = {}, random) {
  return [...iterateTypingPlan(text, settings, random)];
}

export function* iterateTypingPlan(text, settings = {}, random) {
  yield* iterateEnginePlan(text, normalizeSettings(settings), random);
}

function numeric(value) {
  return (typeof value === 'number' || (typeof value === 'string' && value.trim() !== '')) && Number.isFinite(Number(value));
}
