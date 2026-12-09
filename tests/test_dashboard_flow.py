from html.parser import HTMLParser
import subprocess

from app.dashboard import DASHBOARD_HTML


class Controls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.advanced = False
        self.controls = {}
        self.details = {}
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'details' and attrs.get('id') == 'advanced-mode':
            self.advanced = True
            self.details = attrs
        if 'id' in attrs:
            self.controls[attrs['id']] = self.advanced
    def handle_endtag(self, tag):
        if tag == 'details':
            self.advanced = False


def test_simple_five_steps_keep_technical_controls_in_collapsed_advanced():
    controls = Controls()
    controls.feed(DASHBOARD_HTML)
    for name in ['open-server-browser', 'use-current-google-doc', 'simple-generate', 'simple-approve', 'apply-google-doc-answers']:
        assert controls.controls[name] is False
    for name in ['docx-file', 'docs-target', 'prepare-server-write', 'type-server-answer', 'typing-mode', 'export', 'job-meta']:
        assert controls.controls[name] is True
    assert 'open' not in controls.details
    assert '/writing`' in DASHBOARD_HTML
    assert '/server-browser/apply' not in DASHBOARD_HTML
    assert 'manual mapping' in DASHBOARD_HTML.lower()
    assert 'aria-live="polite"' in DASHBOARD_HTML


def test_dashboard_script_is_valid_javascript():
    script = DASHBOARD_HTML.split('<script>')[1].split('</script>')[0]
    result = subprocess.run(['node', '--check'], input=script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_dashboard_runtime_clears_stale_import_state_and_blocks_overlap():
    script = DASHBOARD_HTML.split('<script>')[1].split('</script>')[0]
    harness = r'''
const assert = require('node:assert/strict');
const elements = new Map();
global.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, {value:'normal', disabled:false, hidden:false, textContent:'', innerHTML:'', addEventListener(){}});
    return elements.get(id);
  },
  querySelectorAll() { return []; }
};
global.window = {};
'''
    checks = r'''
(async () => {
  assert.equal($('simple-generate').disabled, true);
  const defaults = {mode:'character_by_character',humanLike:true,minDelayMs:70,maxDelayMs:245,pauseIntensity:1,interAnswerDelayMs:1000,typoRate:0};
  displayTypingSettings(defaults); settingsReady = true;
  jobId = 'old'; importedTarget = 'https://docs.google.com/document/d/old/edit';
  approved = true; jobState = 'APPROVED'; slots = [{placeholder:'[Answer Here]'}];
  browserPackage = {entries:[]}; browserSequence = 8;
  $('docs-target').value = importedTarget;
  renderSimpleStep(); assert.equal($('apply-google-doc-answers').disabled, false);
  let calls = 0;
  global.fetch = async () => { calls++; throw new Error('offline'); };
  await runAction(confirmCurrentDocument);
  assert.equal(calls, 1); assert.equal(jobId, null); assert.equal(importedTarget, null);
  assert.equal(approved, false); assert.equal(browserPackage, null); assert.equal(browserSequence, 1);
  assert.equal($('docs-target').value, ''); assert.equal($('apply-google-doc-answers').disabled, true);
  assert.match($('status').textContent, /offline/); assert.equal(busy, false);
  let release; const gate = new Promise(resolve => release = resolve);
  const first = runAction(async () => { await gate; });
  assert.equal($('use-current-google-doc').disabled, true);
  await runAction(async () => { throw new Error('overlap executed'); });
  release(); await first; assert.equal(busy, false);
  jobId = 'confirmed'; approved = true; jobState = 'APPROVED'; importedTarget = 'confirmed';
  slots = [{placeholder:null}]; renderSimpleStep();
  assert.equal($('apply-google-doc-answers').disabled, true);
  slots = [{placeholder:'[Answer Here]'}];
  global.fetch = async path => {
    if (path === '/api/typing-settings') return {ok:true,json:async()=>({settings:defaults})};
    if (path.endsWith('/preflight')) return {ok:true,json:async()=>({status:'ready',source_verified:true,entry_count:1})};
    throw new Error('offline');
  };
  await runAction(applyAnswers);
  assert.equal(jobState, 'NEEDS_TARGET_REVIEW'); assert.equal(autoAttempted, true);
  assert.equal($('apply-google-doc-answers').disabled, true);
  assert.match($('status').textContent, /uncertain.*inspect|inspect.*durable/i);
  resetDocumentState(); jobId = 'draft-failure'; slots = [{placeholder:'[Answer Here]'}];
  global.fetch = async () => ({ok:true,json:async()=>({status:'FAILED',events:[{detail:'generate failed'}]})});
  await runAction(waitForGeneration);
  assert.match($('status').textContent, /retry Generate drafts/i);
  assert.doesNotMatch($('status').textContent, /reimport|interrupted writes/i);
  assert.equal($('simple-generate').disabled, false);
  assert.equal($('apply-google-doc-answers').disabled, true);
  resetDocumentState(); jobId = 'preflight-failure'; jobState = 'APPROVED'; approved = true;
  importedTarget = 'confirmed'; slots = [{placeholder:'[Answer Here]'}];
  let preflightCalls = 0;
  global.fetch = async path => {
    if (path === '/api/typing-settings') return {ok:true,json:async()=>({settings:defaults})};
    preflightCalls++;
    return {ok:false,status:409,json:async()=>({detail:{message:'Preflight failed (INVALID_SETTINGS). No document edits were started.',code:'INVALID_SETTINGS',mutation_started:false}})};
  };
  await runAction(applyAnswers);
  assert.equal(preflightCalls, 1); assert.equal(autoAttempted, false);
  assert.equal(jobState, 'APPROVED'); assert.equal(approved, true);
  assert.match($('status').textContent, /No document edits were started/);
  assert.doesNotMatch($('status').textContent, /reimport|\{"/);
  assert.equal($('apply-google-doc-answers').disabled, false);
  global.fetch = async path => ({ok:true,json:async()=>path.endsWith('/writing') ? {status:'idle'} : {id:'saved-job',status:'NEEDS_ANSWER_REVIEW',target_url:'https://docs.google.com/document/d/saved-doc/edit',analysis:{analysis:{answer_slots:[{slot_id:'s1',prompt:'Question',placeholder:'[Answer Here]'}]}},answers:[{slot_id:'s1',answer:'Saved draft'}],events:[]}});
  await runAction(() => resumeDocument('saved-job'));
  assert.equal(jobId, 'saved-job');
  assert.equal(importedTarget, 'https://docs.google.com/document/d/saved-doc/edit');
  assert.match($('slots').innerHTML, /Saved draft/);
  assert.equal($('simple-approve').disabled, false);
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    result = subprocess.run(['node'], input=harness + script + checks, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
