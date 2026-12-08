const WORD_PATTERN = /[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*/gu;

export function normalizeSettings(settings = {}) {
  const normalized = {
    humanLike: Boolean(settings.humanLike ?? true),
    typoRate: clamp(Number(settings.typoRate ?? 0), 0, 0.4),
    correctionDelayMs: clamp(Math.round(Number(settings.correctionDelayMs ?? 450)), 50, 3000),
    minDelayMs: clamp(Math.round(Number(settings.minDelayMs ?? 20)), 1, 1000),
    maxDelayMs: clamp(Math.round(Number(settings.maxDelayMs ?? 65)), 1, 1000),
    pauseIntensity: clamp(Number(settings.pauseIntensity ?? 1), 0, 3),
  };
  if (normalized.maxDelayMs < normalized.minDelayMs) {
    [normalized.minDelayMs, normalized.maxDelayMs] = [normalized.maxDelayMs, normalized.minDelayMs];
  }
  return normalized;
}

/** Pure, Unicode-safe plan ported from man-typer's MIT-licensed algorithm. */
export function createTypingPlan(text, settings = {}, random = Math.random) {
  const config = normalizeSettings(settings);
  const actions = [];
  let cursor = 0;
  for (const match of text.matchAll(WORD_PATTERN)) {
    appendLiteral(actions, text.slice(cursor, match.index), config, random);
    appendLiteral(actions, match[0], config, random);
    cursor = match.index + match[0].length;
  }
  appendLiteral(actions, text.slice(cursor), config, random);
  return actions;
}

function appendLiteral(actions, text, settings, random) {
  for (const character of text) {
    actions.push({ type: 'insert', text: character });
    actions.push({ type: 'pause', durationMs: characterDelay(character, settings, random) });
  }
}

function characterDelay(character, settings, random) {
  const base = randomInt(settings.minDelayMs, settings.maxDelayMs, random);
  if (!settings.humanLike) return base;
  if (/[,;:]/u.test(character)) return base + 80 * settings.pauseIntensity;
  if (/[.!?]/u.test(character)) return base + 220 * settings.pauseIntensity;
  if (/\s/u.test(character)) return base + 25 * settings.pauseIntensity;
  return base;
}

function randomInt(min, max, random) {
  return Math.floor(random() * (max - min + 1)) + min;
}

function clamp(value, min, max) {
  return Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : min;
}
