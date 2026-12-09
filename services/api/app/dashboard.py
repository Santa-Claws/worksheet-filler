from __future__ import annotations

DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Worksheet Automation</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#101419;color:#edf5fb;font:16px system-ui,sans-serif}main{max-width:900px;margin:auto;padding:28px}section,details{background:#18212a;border:1px solid #314150;border-radius:12px;padding:20px;margin:18px 0}p,.meta{color:#a7b5c3}.steps{display:grid;gap:12px;padding-left:24px}button,input,select,textarea{font:inherit}button{background:#5dd7b2;border:0;border-radius:7px;padding:10px 14px;cursor:pointer;color:#071a15;font-weight:600}button:disabled{opacity:.45;cursor:not-allowed}textarea{width:100%;min-height:85px;background:#0e151c;color:white;border:1px solid #536779;border-radius:6px;padding:10px;margin:10px 0}input[type=url]{width:100%;margin:12px 0}.slot{border-top:1px solid #314150;padding:14px 0}.warning{color:#ffd08a}.status{white-space:pre-wrap;min-height:24px}.row{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0}summary{cursor:pointer;font-weight:600}input[type=number]{width:90px}button:focus-visible,summary:focus-visible{outline:3px solid white}
.badge{display:inline-block;padding:2px 9px;border:1px solid #536779;border-radius:12px;font-size:.85em}.badge[data-state=verified]{color:#5dd7b2}.badge[data-state=writing]{color:#8fcaff}.badge[data-state=uncertain],.badge[data-state=failed]{color:#ffd08a}progress{width:100%;accent-color:#5dd7b2}
</style>
</head>
<body><main>
<h1>Worksheet Automation</h1>
<p>Fill text answer markers in the Google Doc you confirm. Images, drawings and observation fields stay untouched. Nothing is written until you approve and Apply.</p>
<section aria-label="Google Docs workflow">
<h2>Complete your worksheet</h2>
<ol class="steps">
<li><button id="open-server-browser">Open browser</button> <span class="meta">Sign in to Google there and open your worksheet.</span></li>
<li><button id="use-current-google-doc">Confirm current Google Doc</button></li>
<li><button id="simple-generate" disabled>Generate drafts</button></li>
<li><button id="simple-approve" disabled>Approve reviewed answers</button></li>
<li><button id="apply-google-doc-answers" disabled>Apply answers to Google Doc</button></li>
</ol>
<p id="typing-summary" class="meta">Typing settings: waiting for writer defaults… Change speed in Advanced.</p>
<p id="browser-health" class="meta" role="status" aria-live="polite">Browser connection not checked yet. Open browser to sign in manually.</p>
<p id="status" class="status" role="status" aria-live="polite">Open your worksheet in the server browser, then confirm it here.</p>
</section>
<section id="writing-panel" hidden aria-label="Durable writing progress">
<h2>Writing progress</h2>
<p id="writing-summary" role="status" aria-live="polite"></p>
<p id="writing-current" class="meta"></p>
<progress id="writing-count" max="1" value="0" aria-label="Verified answers"></progress>
<div id="writing-entries"></div>
<div class="row"><button id="cancel-writing" disabled>Cancel writing</button><button id="resume-writing" disabled>Inspect and resume safely</button></div>
<p class="meta">Writing runs on the server. Closing this page does not cancel it. Resume checks the document before continuing; uncertain text is never blindly overwritten.</p>
</section>
<section><h2>Review answers</h2><div id="slots"><p>Confirm a document to find answer slots.</p></div></section>
<details id="advanced-mode">
<summary>Advanced — upload, export and manual writing</summary>
<p id="job-meta">No active document.</p>
<form id="upload-form"><label>DOCX <input id="docx-file" name="file" type="file" accept=".docx" required></label><button id="upload">Upload and analyze DOCX</button></form>
<div class="row"><label>Draft style <select id="preset"><option value="direct">Direct</option><option value="student">Student-like</option><option value="formal">Formal</option></select></label><button id="generate" disabled>Generate drafts</button><button id="approve" disabled>Approve reviewed answers</button><button id="export" disabled>Export DOCX</button></div>
<h3>Manual mapping fallback</h3>
<p>Blank cells and noncanonical markers require manual mapping. This fallback types into the location you focus; it does not verify anchor replacement. Confirm the target and focus each intended location yourself.</p>
<label>Google Docs edit URL <input id="docs-target" type="url" placeholder="https://docs.google.com/document/d/.../edit" disabled></label>
<div class="row"><button id="prepare-server-write" disabled>Prepare server document</button><button id="type-server-answer" disabled>Type next reviewed answer</button></div>
<textarea id="server-answer-preview" readonly hidden aria-label="Next manual answer preview"></textarea>
<div class="row">
<label>Typing <select id="typing-mode" disabled><option value="character_by_character">Character by character (paced)</option><option value="normal">Instant (explicit)</option></select></label>
<label>Min ms <input id="typing-min-delay" type="number" min="5" max="1000" placeholder="Writer default" disabled></label>
<label>Max ms <input id="typing-max-delay" type="number" min="5" max="1000" placeholder="Writer default" disabled></label>
<label>Pause <input id="typing-pause" type="number" min="0" max="3" step="0.1" placeholder="Writer default" disabled></label>
<label>Start delay ms <input id="inter-answer-delay" type="number" min="0" max="30000" step="100" placeholder="Writer default" disabled></label>
</div>
<p id="browser-status" class="status" aria-live="polite"></p>
<pre id="diagnostics"></pre>
</details>
<script>
const $ = id => document.getElementById(id);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let jobId = null, slots = [], jobState = null, importedTarget = null;
let busy = false, approved = false, browserPackage = null, browserSequence = 1, autoAttempted = false;
let writingRun = null, writingTimer = null, writingPolling = false, writingRecovery = false;
const activeWriting = () => ['queued','running'].includes(writingRun?.status);
const status = text => $('status').textContent = text;
const escapeHtml = value => String(value ?? '').replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
const typingFields = {mode:'typing-mode',minDelayMs:'typing-min-delay',maxDelayMs:'typing-max-delay',pauseIntensity:'typing-pause',interAnswerDelayMs:'inter-answer-delay'};
const preferenceKey = 'worksheet.typingOverrides.v1';
let settingsReady = false, effectiveTypingSettings = null, browserHealth = null, settingsRevision = 0;
let typingOverrides = loadTypingPreferences();
function loadTypingPreferences() {
  try {
    const saved = JSON.parse(window.localStorage?.getItem(preferenceKey) || '{}');
    if (!saved || typeof saved !== 'object' || Array.isArray(saved)) return {};
    return Object.fromEntries(Object.entries(saved).filter(([key,value]) => Object.hasOwn(typingFields,key) &&
      (key === 'mode' ? ['normal','character_by_character'].includes(value) : typeof value === 'number' && Number.isFinite(value))));
  } catch { return {}; }
}
function typingSettings() {
  if (!settingsReady || !effectiveTypingSettings) throw new Error('Typing settings are not ready. Recheck the browser connection before Apply.');
  return {...effectiveTypingSettings,typoRate:0};
}
function displayTypingSettings(settings) {
  effectiveTypingSettings = {...settings,typoRate:0};
  for (const [key,id] of Object.entries(typingFields)) $(id).value = settings[key] ?? '';
  $('typing-summary').textContent = `Typing: ${settings.mode === 'normal' ? 'Instant (explicit)' : 'Character by character (paced)'} · base ${settings.minDelayMs}–${settings.maxDelayMs} ms · pause ${settings.pauseIntensity}. Change in Advanced.`;
}
async function normalizeTypingPreferences() {
  const revision = settingsRevision;
  const result = await api('/api/typing-settings', {settings:{...typingOverrides}});
  if (revision !== settingsRevision) throw new Error('Typing settings changed during normalization. Review the effective settings and try again.');
  if (!result.settings || typeof result.settings !== 'object') throw new Error('Writer did not return effective typing settings.');
  displayTypingSettings(result.settings); settingsReady = true; renderSimpleStep();
  return typingSettings();
}
async function changeTypingSetting(key, value) {
  if (!Object.hasOwn(typingFields,key)) return;
  settingsRevision += 1; settingsReady = false;
  if (value === '') delete typingOverrides[key];
  else typingOverrides[key] = key === 'mode' ? value : Number(value);
  try { window.localStorage?.setItem(preferenceKey, JSON.stringify(typingOverrides)); } catch { /* Storage may be blocked; this tab still works. */ }
  $('typing-summary').textContent = 'Checking changed typing settings with the writer…'; renderSimpleStep();
  await normalizeTypingPreferences();
}
async function refreshBrowserStatus() {
  try {
    browserHealth = await api('/api/browser/status');
    const auth = browserHealth.authentication;
    $('browser-health').textContent = browserHealth.connected !== true
      ? 'Writer/browser disconnected. Open browser and sign in manually, then recheck the connection.'
      : auth === 'account_selection_required'
        ? 'Open browser and select the intended Google account. Another editor may already be signed in; drafts and writing progress stay saved.'
      : auth === 'reauthentication_required'
        ? 'Google sign-in may need renewal. Open browser to sign in manually; drafts and any writing run stay saved.'
        : `${auth === 'signed_in' ? 'Google sign-in detected' : 'Google sign-in status unknown'} · ${browserHealth.editor_ready ? 'editor appears ready' : 'open and focus the intended Google Doc in the browser'}${browserHealth.busy ? ' · writer busy' : ''}.`;
    if (!settingsReady && browserHealth.typing_defaults) {
      displayTypingSettings({...browserHealth.typing_defaults,...typingOverrides});
      if (Object.keys(typingOverrides).length) await normalizeTypingPreferences();
      else settingsReady = true;
    }
  } catch (error) {
    browserHealth = {connected:false};
    $('browser-health').textContent = `Cannot reach the writer/browser: ${error.message} Open browser for manual sign-in, then recheck.`;
  }
  renderSimpleStep();
}

function renderWriting(current) {
  const cancellationPending = activeWriting() && writingRun.cancel_requested;
  writingRun = current?.status === 'idle' ? null : current && {...current,
    cancel_requested: !!current.cancel_requested || (!!cancellationPending && ['queued','running'].includes(current.status))};
  $('writing-panel').hidden = !writingRun;
  if (!writingRun) { renderSimpleStep(); return; }
  const run = writingRun;
  if (run.settings && typeof run.settings === 'object') displayTypingSettings(run.settings);
  const count = value => Number.isFinite(Number(value)) ? Math.max(0, Number(value)) : 0;
  const completed = count(run.completed), total = count(run.total);
  const elapsed = Math.round(count(run.elapsed_ms) / 1000);
  const eta = run.estimated_remaining_ms == null ? 'estimate unavailable' : `estimate ${Math.ceil(count(run.estimated_remaining_ms) / 1000)} s remaining`;
  const label = run.status === 'completed' ? 'Complete' : run.cancel_requested && activeWriting() ? 'Cancellation requested — waiting for the server checkpoint' : run.status;
  $('writing-summary').textContent = `${label} · ${completed}/${total} answers verified · elapsed ${elapsed} s · ${eta}${run.error_code ? ` · ${run.error_code}` : ''}`;
  const recoveryHelp = {
    EDITOR_AUTOCORRECT: 'Google changed punctuation. Review Tools → Preferences → smart quotes, capitalization, spelling and substitutions in the automation account; restore a known document boundary before Resume. Account preferences were not changed automatically.',
    EDITOR_FOCUS_LOST: 'The Google Docs editor focus was lost. Inspect the partially written answer and restore a known boundary before Resume; no blind retry is safe.',
    PRE_REPLACEMENT_FAILED: 'Target or answer-marker preparation could not be proved. No blind retry was made. Inspect the document; Resume verifies the exact known state before retrying and preserves conflicting edits.',
    STRUCTURED_VERIFICATION_FAILED: 'The literal document DOCX did not match the approved text. TXT spaces alone do not prove tabs; inspect and restore a known boundary before Resume.',
    DOCUMENT_CONFLICT: 'The document changed outside this run. Preserve those changes; do not blindly replay. Restore an exact known boundary or safely resolve and reimport.',
    BROWSER_UNCERTAIN: 'Browser outcome is uncertain. Reconnect the existing browser and inspect this run before another write; do not force-clear its reservation.'
  }[run.error_code];
  $('writing-current').textContent = run.status === 'completed' ? 'All answers verified.' : `Current answer: ${run.current_sequence ?? 'waiting'}${recoveryHelp ? `. ${recoveryHelp}` : run.status === 'paused' || run.status === 'cancelled' ? '. Inspect and resume explicitly; divergent text remains paused.' : '. Do not edit or switch the server document.'}`;
  $('writing-count').max = Math.max(1,total); $('writing-count').value = completed;
  $('writing-entries').innerHTML = (run.entries || []).map(entry => {
    const state = ['pending','writing','verified','failed','uncertain'].includes(entry.status) ? entry.status : 'uncertain';
    return `<p class="meta">Answer ${escapeHtml(entry.sequence)} <span class="badge" data-state="${state}">${state}</span></p>`;
  }).join('');
  autoAttempted = true;
  if (run.status === 'completed') jobState = 'COMPLETED';
  else if (activeWriting()) jobState = 'BROWSER_WRITING';
  else jobState = 'NEEDS_TARGET_REVIEW';
  renderSimpleStep(); renderAdvancedDiagnostics();
}
function scheduleWritingPoll(delay = 1000) {
  if (!window.setTimeout || !jobId) return;
  if (writingTimer !== null && window.clearTimeout) window.clearTimeout(writingTimer);
  writingTimer = window.setTimeout(() => { writingTimer = null; pollWriting(); }, delay);
}
async function pollWriting() {
  if (!jobId || writingPolling) return;
  const activeJob = jobId; writingPolling = true;
  try {
    const current = await api(`/api/jobs/${encodeURIComponent(activeJob)}/writing`);
    if (jobId !== activeJob) return;
    renderWriting(current);
    if (activeWriting()) scheduleWritingPoll();
  } catch (error) {
    if (jobId === activeJob) {
      $('writing-summary').textContent = `Cannot read writing status: ${error.message} The server run may still be active; do not start another run. Reconnecting…`;
      scheduleWritingPoll(5000);
    }
  } finally { writingPolling = false; }
}
async function cancelWriting() {
  if (!jobId || !activeWriting() || writingRun.cancel_requested) return;
  const activeJob = jobId;
  renderWriting({...writingRun,cancel_requested:true});
  try {
    const current = await api(`/api/jobs/${encodeURIComponent(activeJob)}/writing/cancel`, {});
    if (jobId === activeJob) renderWriting(current);
  } catch (error) {
    $('writing-summary').textContent = `Cancellation not confirmed: ${error.message} Checking the server; do not assume it stopped.`;
  } finally { if (jobId === activeJob) scheduleWritingPoll(0); }
}
async function resumeWriting() {
  if (!jobId || writingRecovery || !['paused','cancelled'].includes(writingRun?.status)) return;
  const activeJob = jobId; writingRecovery = true; renderSimpleStep();
  try {
    const current = await api(`/api/jobs/${encodeURIComponent(activeJob)}/writing/resume`, {});
    if (jobId === activeJob) {
      renderWriting(current);
      if (activeWriting()) scheduleWritingPoll();
    }
  } catch (error) { $('writing-summary').textContent = `Resume stopped safely: ${error.message} No blind retry was requested.`; }
  finally { writingRecovery = false; renderSimpleStep(); }
}

async function api(path, body) {
  const options = body === undefined ? {} : {method:'POST'};
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) { options.headers = {'content-type':'application/json'}; options.body = JSON.stringify(body); }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    const error = new Error('Dashboard session expired. Sign in to the dashboard again; your Google browser login is separate.');
    error.httpStatus = 401;
    throw error;
  }
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : data.detail?.message || JSON.stringify(data.detail || `Request failed (${response.status})`));
  return data;
}
function renderSimpleStep() {
  const parsed = ['PARSED','FAILED'].includes(jobState) && slots.length > 0 && !autoAttempted;
  const review = jobState === 'NEEDS_ANSWER_REVIEW' && slots.length > 0;
  const canWrite = approved && ['APPROVED','DOCX_READY'].includes(jobState) && !autoAttempted;
  $('open-server-browser').disabled = busy;
  for (const id of ['use-current-google-doc','upload']) $(id).disabled = busy || activeWriting();
  for (const id of ['simple-generate','generate']) $(id).disabled = busy || !parsed;
  for (const id of ['simple-approve','approve']) $(id).disabled = busy || !review;
  $('apply-google-doc-answers').disabled = busy || !canWrite || !importedTarget || !settingsReady || browserHealth?.connected === false || slots.some(slot => slot.placeholder !== '[Answer Here]');
  $('export').disabled = busy || !canWrite;
  $('docs-target').disabled = busy || !canWrite || !!importedTarget;
  $('prepare-server-write').disabled = busy || !canWrite;
  $('type-server-answer').disabled = busy || !browserPackage || jobState !== 'BROWSER_WRITING' || autoAttempted;
  for (const input of document.querySelectorAll('textarea[data-slot]')) input.disabled = busy || approved || autoAttempted;
  for (const id of Object.values(typingFields)) $(id).disabled = busy || activeWriting() || !effectiveTypingSettings;
  $('cancel-writing').disabled = !activeWriting() || !!writingRun?.cancel_requested;
  $('resume-writing').disabled = writingRecovery || !['paused','cancelled'].includes(writingRun?.status);
}
function renderAdvancedDiagnostics(current) {
  $('job-meta').textContent = jobId ? `Job ${jobId} · ${jobState}` : 'No active document.';
  if (current) $('diagnostics').textContent = (current.events || []).map(event => `${event.new_status}: ${event.detail}`).join('\n');
}
function resetDocumentState() {
  if (writingTimer !== null && window.clearTimeout) window.clearTimeout(writingTimer);
  writingTimer = null; writingRun = null; $('writing-panel').hidden = true;
  jobId = null; slots = []; jobState = null; importedTarget = null;
  approved = false; browserPackage = null; browserSequence = 1; autoAttempted = false;
  $('docs-target').value = ''; $('server-answer-preview').value = ''; $('server-answer-preview').hidden = true;
  $('browser-status').textContent = ''; $('diagnostics').textContent = '';
  $('slots').innerHTML = '<p>Reading and analyzing the new document…</p>';
  renderAdvancedDiagnostics(); renderSimpleStep();
}
function render(current) {
  jobState = current.status;
  slots = current.analysis?.analysis?.answer_slots || [];
  const answers = Object.fromEntries((current.answers || []).map(answer => [answer.slot_id, answer.answer]));
  $('slots').innerHTML = slots.length ? slots.map((slot, index) => `<div class="slot"><b>${index+1}. ${escapeHtml(slot.prompt)}</b>${slot.placeholder !== '[Answer Here]' ? '<p class="warning">Needs manual mapping — automatic Apply is unavailable.</p>' : ''}<textarea data-slot="${escapeHtml(slot.slot_id)}" aria-label="Answer ${index+1}">${escapeHtml(answers[slot.slot_id] || '')}</textarea></div>`).join('') : '<p>No text answer slots found. Check the document and required observation fields.</p>';
  renderAdvancedDiagnostics(current); renderSimpleStep();
}
async function runAction(action) {
  if (busy) return;
  busy = true; renderSimpleStep();
  try { await action(); }
  catch (error) { status(`Stopped: ${error.message}`); }
  finally { busy = false; renderSimpleStep(); renderAdvancedDiagnostics(); }
}
async function waitForState(expected, label) {
  const activeJob = jobId;
  for (let attempt = 0; attempt < 360; attempt++) {
    const current = await api(`/api/jobs/${activeJob}`);
    if (jobId !== activeJob) throw new Error('Document changed; confirm it again.');
    jobState = current.status; renderAdvancedDiagnostics(current);
    if (jobState === expected) return current;
    if (jobState === 'FAILED' && expected === 'NEEDS_ANSWER_REVIEW') throw new Error('Draft generation failed before any document writing. Check Advanced diagnostics, then retry Generate drafts.');
    if (jobState === 'NEEDS_TARGET_REVIEW') throw new Error(`${label} stopped after an uncertain write. Confirm and reimport before another writing attempt.`);
    if (['FAILED','CANCELLED'].includes(jobState)) throw new Error(`${label} ${jobState.toLowerCase()}. Check Advanced diagnostics.`);
    status(`${label}… ${jobState}`); await sleep(500);
  }
  throw new Error(`${label} is taking longer than expected. Confirm the document again before continuing.`);
}
async function waitForAnalysis() { render(await waitForState('PARSED','Analyzing document')); }
async function waitForGeneration() { render(await waitForState('NEEDS_ANSWER_REVIEW','Generating drafts')); }
async function confirmCurrentDocument() {
  resetDocumentState(); status('Reading the current Google Doc…');
  const imported = await api('/api/jobs/import-current-google-doc', {});
  jobId = imported.id; importedTarget = imported.target_url; $('docs-target').value = importedTarget;
  if (window.history) window.history.replaceState(null, '', `?job=${encodeURIComponent(jobId)}`);
  await waitForAnalysis(); status(`Confirmed document. Found ${slots.length} answer slot(s). Generate drafts next.`);
}
async function resumeDocument(savedId) {
  resetDocumentState(); status('Loading saved drafts…');
  const current = await api(`/api/jobs/${encodeURIComponent(savedId)}`);
  jobId = current.id; importedTarget = current.target_url || null;
  $('docs-target').value = importedTarget || '';
  approved = ['APPROVED','DOCX_READY'].includes(current.status);
  autoAttempted = ['BROWSER_WRITING','NEEDS_TARGET_REVIEW','COMPLETED'].includes(current.status);
  render(current);
  status(current.status === 'NEEDS_ANSWER_REVIEW' ? 'Saved drafts ready. Review every answer before approving; nothing has been written.' : `Loaded saved document: ${current.status}.`);
  await pollWriting();
}
async function generateDrafts() {
  await api(`/api/jobs/${jobId}/generate`, {preset:$('preset').value, additional_instruction:''});
  await waitForGeneration(); status('Drafts ready. Review every answer, then explicitly approve.');
}
async function approveReviewedAnswers() {
  const answers = Object.fromEntries([...document.querySelectorAll('textarea[data-slot]')].map(input => [input.dataset.slot,input.value]));
  await api(`/api/jobs/${jobId}/approve`, {answers});
  approved = true; jobState = 'APPROVED';
  status(slots.some(slot => slot.placeholder !== '[Answer Here]') ? 'Approved. Manual mapping is required; use Advanced controls or export.' : 'Approved. Apply will replace the confirmed document’s answer markers.');
}
async function applyAnswers() {
  status('Checking typing settings and the saved document before editing…');
  const settings = await normalizeTypingPreferences();
  const ready = await api(`/api/jobs/${jobId}/server-browser/preflight`, {settings});
  if (ready.status !== 'ready' || ready.source_verified !== true || ready.entry_count !== slots.length) throw new Error('Read-only preflight was incomplete. No document edits started; approved drafts are saved.');
  autoAttempted = true; status('Read-only checks passed. Starting a durable server writing run…');
  try {
    renderWriting(await api(`/api/jobs/${jobId}/writing`, {settings}));
    status('Writing run saved on the server. You may close this page and return to observe progress.');
    if (activeWriting()) scheduleWritingPoll();
  } catch (error) {
    jobState = 'NEEDS_TARGET_REVIEW'; approved = false;
    $('writing-panel').hidden = false;
    scheduleWritingPoll(0);
    throw new Error(`${error.message} Start status is uncertain; reconnect to this job to inspect its durable writing status. Do not reapply or blindly retry.`);
  }
}
function openServerBrowser() {
  if (busy) return;
  const portal = window.open('', 'worksheet-server-browser');
  return runAction(async () => {
    try {
      if (!portal) throw new Error('Popup blocked. Allow popups and try again.');
      const connected = await api('/api/browser/connect', {}); portal.location = connected.url;
      status('Browser opened. Sign in there and open your worksheet, then Confirm current Google Doc.');
    } catch (error) {
      if (portal) {
        if (error.httpStatus === 401) portal.location = '/login';
        else portal.document.body.textContent = `Could not open the server browser: ${error.message}. Return to the dashboard to retry.`;
      }
      throw error;
    }
  });
}
$('open-server-browser').addEventListener('click', openServerBrowser);
$('use-current-google-doc').addEventListener('click', () => runAction(confirmCurrentDocument));
for (const id of ['generate','simple-generate']) $(id).addEventListener('click', () => runAction(generateDrafts));
for (const id of ['approve','simple-approve']) $(id).addEventListener('click', () => runAction(approveReviewedAnswers));
$('apply-google-doc-answers').addEventListener('click', () => runAction(applyAnswers));
$('cancel-writing').addEventListener('click', cancelWriting);
$('resume-writing').addEventListener('click', resumeWriting);
$('upload-form').addEventListener('submit', event => {
  event.preventDefault(); runAction(async () => {
    const file = $('docx-file').files[0]; if (!file) throw new Error('Choose a DOCX file first.');
    resetDocumentState(); const body = new FormData(); body.append('file', file);
    jobId = (await api('/api/jobs/upload', body)).id;
    await api(`/api/jobs/${jobId}/analyze`, {}); await waitForAnalysis();
    status(`Found ${slots.length} slots. Generate and review answers. Uploaded files are manual-write or export only.`);
  });
});
$('export').addEventListener('click', () => runAction(async () => {
  await api(`/api/jobs/${jobId}/export-docx`, {answers:{}});
  const current = await waitForState('DOCX_READY','Creating DOCX'); jobState = current.status;
  window.location = `/api/jobs/${jobId}/artifact`; status('Download started.');
}));
$('prepare-server-write').addEventListener('click', () => runAction(async () => {
  const target_url = $('docs-target').value.trim();
  if (!target_url) throw new Error('Provide the canonical edit URL for manual writing.');
  browserPackage = await api(`/api/jobs/${jobId}/server-browser/prepare`, {target_url});
  browserSequence = browserPackage.next_entry.sequence; jobState = 'BROWSER_WRITING';
  $('server-answer-preview').value = browserPackage.next_entry.answer; $('server-answer-preview').hidden = false;
  status('Manual mode: focus the intended blank in the server browser before typing.');
}));
$('type-server-answer').addEventListener('click', () => runAction(async () => {
  const settings = await normalizeTypingPreferences();
  const result = await api(`/api/jobs/${jobId}/server-browser/type`, {sequence:browserSequence,settings});
  jobState = result.status;
  if (result.completed) { browserPackage = null; status('Manual typing recorded complete. This fallback does not verify anchor replacement.'); return; }
  browserSequence = result.next_sequence;
  $('server-answer-preview').value = browserPackage.entries.find(entry => entry.sequence === browserSequence).answer;
  status(`Manual answer ${browserSequence} ready. Focus its intended location first.`);
}));
for (const [key,id] of Object.entries(typingFields)) $(id).addEventListener('change', () => {
  changeTypingSetting(key, $(id).value).catch(error => status(`Settings not saved by writer: ${error.message}`));
});
renderSimpleStep();
let dashboardStarted = false, healthTimer = null;
async function refreshBrowserHealthLoop() {
  await refreshBrowserStatus();
  if (window.setTimeout) {
    if (healthTimer !== null && window.clearTimeout) window.clearTimeout(healthTimer);
    healthTimer = window.setTimeout(refreshBrowserHealthLoop, document.visibilityState === 'hidden' ? 30000 : 8000);
  }
}
async function initializeDashboard() {
  if (dashboardStarted) return;
  dashboardStarted = true;
  await refreshBrowserHealthLoop();
  const savedJob = new URLSearchParams(window.location?.search || '').get('job');
  if (savedJob) await runAction(() => resumeDocument(savedJob));
}
if (window.addEventListener) window.addEventListener('load', initializeDashboard, {once:true});
</script>
</main></body></html>"""
