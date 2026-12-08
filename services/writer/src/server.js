import http from 'node:http';
import { pathToFileURL } from 'node:url';

import { chromium } from 'playwright';

import { BrowserController, parseGoogleDocsTarget, validateReplacementEntries } from './browser-controller.js';
import { createTypingPlan, normalizeSettings } from './typing-plan.js';

const port = Number(process.env.WORKER_PORT || 3100);
const MAX_REQUEST_BYTES = 128 * 1024;
const MAX_TEXT_CHARS = 20_000;
const MAX_INTER_ANSWER_DELAY_MS = 30_000;

const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

export function writerBindHost(value = process.env.WRITER_BIND_HOST) {
  return value || '127.0.0.1';
}

function json(response, status, body) {
  response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  response.end(JSON.stringify(body));
}

async function readJson(request) {
  let size = 0;
  const chunks = [];
  for await (const chunk of request) {
    size += chunk.length;
    if (size > MAX_REQUEST_BYTES) throw new Error('request body too large');
    chunks.push(chunk);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    throw new Error('request body must be valid JSON');
  }
}

function createPersistentBrowserController() {
  let browser;
  return new BrowserController({
    connect: async () => {
      browser ||= await chromium.connectOverCDP('http://127.0.0.1:9222');
      return browser;
    },
  });
}

function errorStatus(error) {
  return error.message.includes('does not match') ? 409 : 400;
}

function interAnswerDelay(settings) {
  const value = settings?.interAnswerDelayMs ?? 0;
  if (!Number.isInteger(value) || value < 0 || value > MAX_INTER_ANSWER_DELAY_MS) {
    throw new Error(`interAnswerDelayMs must be an integer from 0 to ${MAX_INTER_ANSWER_DELAY_MS}`);
  }
  return value;
}

export function createWriterServer({ controller = createPersistentBrowserController(), sleep: wait = sleep } = {}) {
  let browserBusy = false;
  return http.createServer(async (request, response) => {
    const browserRequest = request.url.startsWith('/browser/');
    if (browserRequest && browserBusy) {
      json(response, 409, { error: 'browser is busy', error_code: 'BROWSER_BUSY', verified: false });
      return;
    }
    if (browserRequest) browserBusy = true;
    try {
    if (request.method === 'POST' && ['/browser/replace-anchors', '/browser/preflight'].includes(request.url)) {
      let controllerEntered = false;
      let body;
      try {
        body = await readJson(request);
        parseGoogleDocsTarget(body?.targetUrl);
        validateReplacementEntries(body?.entries);
        if (body.settings !== undefined && (!body.settings || typeof body.settings !== 'object' || Array.isArray(body.settings))) throw new Error('settings must be an object');
        interAnswerDelay(body.settings);
        normalizeSettings(body.settings || {});
        controllerEntered = true;
        if (request.url === '/browser/preflight') {
          const result = await controller.preflightAnchoredAnswers({ ...body, settings: body.settings || {} });
          if (result?.status !== 'ready' || result.source_verified !== true || result.entry_count !== body.entries.length || result.documentId !== parseGoogleDocsTarget(body.targetUrl).documentId) throw new Error('preflight was not fully verified');
          json(response, 200, { status: 'ready', documentId: result.documentId, entry_count: result.entry_count, source_verified: true });
          return;
        }
        const result = await controller.replaceAnchoredAnswers({ ...body, settings: body.settings || {} });
        if (result?.status !== 'completed' || result.verified !== true || JSON.stringify(result.completed_sequences) !== JSON.stringify(body.entries.map(entry => entry.sequence))) throw new Error('replacement batch was not fully verified');
        json(response, 200, result);
      } catch (error) {
        let message = String(error.message || 'writer request failed');
        for (const value of [body?.sourceContext, ...(Array.isArray(body?.entries) ? body.entries.map(entry => entry?.answer) : [])]) {
          if (typeof value === 'string' && value) message = message.split(value).join('[redacted]');
        }
        const failure = { status: 'failed', verified: false, error: message, error_code: error.error_code || (controllerEntered ? 'CONTROLLER_FAILED' : 'INVALID_REQUEST') };
        if (!controllerEntered) Object.assign(failure, { mutation_started: false, completed_sequences: [] });
        else {
          if (typeof error.mutation_started === 'boolean') failure.mutation_started = error.mutation_started;
          if (typeof error.stage === 'string') failure.stage = error.stage;
          if (Array.isArray(error.completed_sequences) && error.completed_sequences.every(Number.isSafeInteger)) failure.completed_sequences = error.completed_sequences;
        }
        json(response, errorStatus(error), failure);
      }
      return;
    }
    if (request.method === 'GET' && request.url === '/health') {
      json(response, 200, { status: 'ok', profile: process.env.BROWSER_PROFILE_DIR || '/browser-profile' });
      return;
    }
    if (request.method === 'GET' && request.url === '/browser/current-document.docx') {
      try {
        const exported = await controller.exportCurrentDocument();
        response.writeHead(200, {
          'content-type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          'content-length': exported.content.length,
          'x-google-doc-document-id': exported.documentId,
          'x-google-doc-source-sha256': exported.sourceTextSha256,
          'cache-control': 'no-store',
        });
        response.end(exported.content);
      } catch (error) {
        json(response, errorStatus(error), { error: error.message });
      }
      return;
    }
    if (request.method === 'POST' && request.url === '/typing-plan') {
      try {
        const body = await readJson(request);
        if (!body || typeof body.text !== 'string' || body.text.length > MAX_TEXT_CHARS) {
          json(response, 400, { error: `text must be a string up to ${MAX_TEXT_CHARS} characters` });
          return;
        }
        const settings = normalizeSettings(body.settings && typeof body.settings === 'object' ? body.settings : {});
        const actions = createTypingPlan(body.text, settings);
        json(response, 200, { actions, settings });
      } catch (error) {
        json(response, 400, { error: error.message });
      }
      return;
    }
    if (request.method === 'POST' && request.url === '/browser/navigate') {
      try {
        const body = await readJson(request);
        if (!body || typeof body.targetUrl !== 'string') throw new Error('targetUrl is required');
        json(response, 200, await controller.navigate(body.targetUrl));
      } catch (error) {
        json(response, errorStatus(error), { error: error.message });
      }
      return;
    }
    if (request.method === 'POST' && request.url === '/browser/type') {
      try {
        const body = await readJson(request);
        if (!body || typeof body.targetUrl !== 'string') throw new Error('targetUrl is required');
        if (typeof body.text !== 'string' || !body.text || body.text.length > MAX_TEXT_CHARS) {
          throw new Error(`text must be a non-empty string up to ${MAX_TEXT_CHARS} characters`);
        }
        if (body.settings !== undefined && (body.settings === null || typeof body.settings !== 'object' || Array.isArray(body.settings))) {
          throw new Error('settings must be an object');
        }
        const delay = interAnswerDelay(body.settings);
        if (delay) await wait(delay);
        json(response, 200, await controller.typeAtFocusedDocument({
          targetUrl: body.targetUrl,
          text: body.text,
          settings: body.settings || {},
        }));
      } catch (error) {
        json(response, errorStatus(error), { error: error.message });
      }
      return;
    }
    json(response, 404, { error: 'not found' });
    } finally {
      if (browserRequest) browserBusy = false;
    }
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  createWriterServer().listen(port, writerBindHost());
}