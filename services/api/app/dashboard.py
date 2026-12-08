from __future__ import annotations

DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Worksheet Automation</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#101419;color:#edf5fb;font:16px system-ui,sans-serif}main{max-width:900px;margin:auto;padding:28px}section,details{background:#18212a;border:1px solid #314150;border-radius:12px;padding:20px;margin:18px 0}p,.meta{color:#a7b5c3}.steps{display:grid;gap:12px;padding-left:24px}button,input,select,textarea{font:inherit}button{background:#5dd7b2;border:0;border-radius:7px;padding:10px 14px;cursor:pointer;color:#071a15;font-weight:600}button:disabled{opacity:.45;cursor:not-allowed}textarea{width:100%;min-height:85px;background:#0e151c;color:white;border:1px solid #536779;border-radius:6px;padding:10px;margin:10px 0}input[type=url]{width:100%;margin:12px 0}.slot{border-top:1px solid #314150;padding:14px 0}.warning{color:#ffd08a}.status{white-space:pre-wrap;min-height:24px}.row{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0}summary{cursor:pointer;font-weight:600}input[type=number]{width:90px}button:focus-visible,summary:focus-visible{outline:3px solid white}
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
<p id="status" class="status" role="status" aria-live="polite">Open your worksheet in the server browser, then confirm it here.</p>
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
<label>Typing <select id="typing-mode"><option value="normal">Instant</option><option value="character_by_character">Character by character</option></select></label>
<label>Min ms <input id="typing-min-delay" type="number" min="1" max="1000" value="20"></label>
<label>Max ms <input id="typing-max-delay" type="number" min="1" max="1000" value="65"></label>
<label>Pause <input id="typing-pause" type="number" min="0" max="3" step="0.1" value="1"></label>
<label>Start delay ms <input id="inter-answer-delay" type="number" min="0" max="30000" step="100" value="1000"></label>
</div>
<p id="browser-status" class="status" aria-live="polite"></p>
<pre id="diagnostics"></pre>
</details>
<script>
const $ = id => document.getElementById(id);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let jobId = null, slots = [], jobState = null, importedTarget = null;
let busy = false, approved = false, browserPackage = null, browserSequence = 1, autoAttempted = false;
const status = text => $('status').textContent = text;
const escapeHtml = value => String(value ?? '').replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
const typingSettings = () => ({mode:$('typing-mode').value,humanLike:true,minDelayMs:Number($('typing-min-delay').value),maxDelayMs:Number($('typing-max-delay').value),pauseIntensity:Number($('typing-pause').value),interAnswerDelayMs:Number($('inter-answer-delay').value),typoRate:0});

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
  for (const id of ['open-server-browser','use-current-google-doc','upload']) $(id).disabled = busy;
  for (const id of ['simple-generate','generate']) $(id).disabled = busy || !parsed;
  for (const id of ['simple-approve','approve']) $(id).disabled = busy || !review;
  $('apply-google-doc-answers').disabled = busy || !canWrite || !importedTarget || slots.some(slot => slot.placeholder !== '[Answer Here]');
  $('export').disabled = busy || !canWrite;
  $('docs-target').disabled = busy || !canWrite || !!importedTarget;
  $('prepare-server-write').disabled = busy || !canWrite;
  $('type-server-answer').disabled = busy || !browserPackage || jobState !== 'BROWSER_WRITING' || autoAttempted;
  for (const input of document.querySelectorAll('textarea[data-slot]')) input.disabled = busy || approved || autoAttempted;
}
function renderAdvancedDiagnostics(current) {
  $('job-meta').textContent = jobId ? `Job ${jobId} · ${jobState}` : 'No active document.';
  if (current) $('diagnostics').textContent = (current.events || []).map(event => `${event.new_status}: ${event.detail}`).join('\n');
}
function resetDocumentState() {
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
  const ready = await api(`/api/jobs/${jobId}/server-browser/preflight`, {settings:typingSettings()});
  if (ready.status !== 'ready' || ready.source_verified !== true || ready.entry_count !== slots.length) throw new Error('Read-only preflight was incomplete. No document edits started; approved drafts are saved.');
  autoAttempted = true; status(`Replacing and verifying ${slots.length} answer marker(s)… Do not edit or switch the server document.`);
  try {
    const result = await api(`/api/jobs/${jobId}/server-browser/apply`, {settings:typingSettings()});
    if (result.status !== 'COMPLETED' || result.verified !== true) throw new Error('Verification incomplete.');
    jobState = result.status; status(`Complete — ${result.completed_sequences.length} answers replaced and verified.`);
  } catch (error) {
    jobState = 'NEEDS_TARGET_REVIEW'; approved = false;
    throw new Error(`${error.message} Confirm and reimport the current Google Doc before another attempt. No blind retry is allowed.`);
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
  const result = await api(`/api/jobs/${jobId}/server-browser/type`, {sequence:browserSequence,settings:typingSettings()});
  jobState = result.status;
  if (result.completed) { browserPackage = null; status('Manual typing recorded complete. This fallback does not verify anchor replacement.'); return; }
  browserSequence = result.next_sequence;
  $('server-answer-preview').value = browserPackage.entries.find(entry => entry.sequence === browserSequence).answer;
  status(`Manual answer ${browserSequence} ready. Focus its intended location first.`);
}));
renderSimpleStep();
const savedJob = new URLSearchParams(window.location?.search || '').get('job');
if (savedJob) runAction(() => resumeDocument(savedJob));
</script>
</main></body></html>"""
