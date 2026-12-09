import subprocess

from app.dashboard import DASHBOARD_HTML


HARNESS = r'''
const assert = require('node:assert/strict');
const elements = new Map();
global.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, {value:'', disabled:false, hidden:false, textContent:'', innerHTML:'', dataset:{}, listeners:{}, addEventListener(name, fn){this.listeners[name]=fn;}});
    return elements.get(id);
  }, querySelectorAll() { return []; }
};
global.window = {};
const response = data => ({ok:true,status:200,json:async()=>data});
const defaults = {mode:'character_by_character',humanLike:true,minDelayMs:70,maxDelayMs:245,pauseIntensity:1,interAnswerDelayMs:1000,typoRate:0};
'''


def run_js(checks, setup=''):
    script = DASHBOARD_HTML.split('<script>')[1].split('</script>')[0]
    result = subprocess.run(['node'], input=HARNESS + setup + script + '\n(async()=>{\n' + checks + '\n})().catch(error=>{console.error(error);process.exitCode=1;});', text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_writer_failure_codes_explain_literal_text_and_focus_recovery_without_blind_retry():
    run_js(r'''
      const run = {status:'paused',completed:0,total:1,current_sequence:1,entries:[]};
      renderWriting({...run,error_code:'EDITOR_AUTOCORRECT'});
      assert.match($('writing-current').textContent, /Tools.*Preferences/);
      assert.match($('writing-current').textContent, /smart quotes/i);
      renderWriting({...run,error_code:'EDITOR_FOCUS_LOST'});
      assert.match($('writing-current').textContent, /editor focus/i);
      renderWriting({...run,error_code:'STRUCTURED_VERIFICATION_FAILED'});
      assert.match($('writing-current').textContent, /literal.*DOCX/i);
      renderWriting({...run,error_code:'PRE_REPLACEMENT_FAILED'});
      assert.match($('writing-current').textContent, /marker/i);
      assert.match($('writing-current').textContent, /Resume.*verif/i);
    ''')


def test_account_selection_is_not_reported_as_a_fully_signed_in_browser():
    run_js(r'''
      global.fetch = async () => response({connected:true,authentication:'account_selection_required',editor_ready:true,typing_defaults:defaults});
      await refreshBrowserStatus();
      assert.match($('browser-health').textContent, /select.*account/i);
      assert.doesNotMatch($('browser-health').textContent, /sign-in detected/);
    ''')


def test_defaults_come_from_writer_and_only_explicit_preferences_override_them():
    run_js(r'''
      assert.equal(settingsReady, false);
      assert.equal($('apply-google-doc-answers').disabled, true);
      const calls = [];
      global.fetch = async (path, options) => {
        calls.push([path, options.body && JSON.parse(options.body)]);
        if (path === '/api/browser/status') return response({connected:true,authentication:'unknown',editor_ready:false,typing_defaults:defaults});
        assert.equal(path, '/api/typing-settings');
        return response({settings:{...defaults,...JSON.parse(options.body).settings,maxDelayMs:333}});
      };
      await refreshBrowserStatus();
      assert.equal(typingSettings().mode, 'character_by_character');
      assert.equal($('typing-min-delay').value, 70);
      assert.match($('typing-summary').textContent, /paced|character/i);
      assert.match($('browser-health').textContent, /unknown/i);
      $('typing-max-delay').value = '333';
      await changeTypingSetting('maxDelayMs', '333');
      assert.deepEqual(calls.at(-1), ['/api/typing-settings', {settings:{maxDelayMs:333}}]);
      assert.equal(typingSettings().maxDelayMs, 333);
      assert.equal(typingSettings().typoRate, 0);
      assert.deepEqual(JSON.parse(savedPreference), {maxDelayMs:333});
    ''', setup=r'''
let savedPreference;
window.localStorage = {getItem:()=>null,setItem:(key,value)=>{savedPreference=value;}};
''')


def test_apply_preflights_then_queues_and_polling_does_not_hold_generic_busy_lock():
    run_js(r'''
      jobId = 'job-1'; importedTarget = 'confirmed'; approved = true; jobState = 'APPROVED';
      slots = [{slot_id:'s1',placeholder:'[Answer Here]'}];
      const calls = [];
      global.fetch = async (path, options) => {
        calls.push([path,options.method || 'GET',options.body && JSON.parse(options.body)]);
        if (path === '/api/typing-settings') return response({settings:defaults});
        if (path.endsWith('/preflight')) return response({status:'ready',source_verified:true,entry_count:1});
        if (options.method === 'POST') return response({status:'queued',completed:0,total:1,current_sequence:1,entries:[{sequence:1,slot_id:'s1',status:'pending'}],settings:defaults});
        return response({status:'running',completed:0,total:1,current_sequence:1,elapsed_ms:1000,estimated_remaining_ms:4500,entries:[{sequence:1,slot_id:'s1',status:'writing'}]});
      };
      await runAction(applyAnswers);
      assert.deepEqual(calls.map(item=>item[0]), ['/api/typing-settings','/api/jobs/job-1/server-browser/preflight','/api/jobs/job-1/writing']);
      assert.deepEqual(calls[1][2].settings, defaults);
      assert.deepEqual(calls[2][2].settings, defaults);
      assert.equal(busy, false); assert.equal(writingRun.status, 'queued');
      assert.equal($('cancel-writing').disabled, false);
      await pollWriting();
      assert.equal(writingRun.status, 'running');
      assert.match($('writing-summary').textContent, /0.*1.*verified/i);
      assert.match($('writing-current').textContent, /1/);
      assert.match($('writing-summary').textContent, /estimate/i);
      assert.match($('writing-entries').innerHTML, /writing/);
      assert.equal($('apply-google-doc-answers').disabled, true);
      assert.equal($('use-current-google-doc').disabled, true);
      assert.equal($('typing-mode').disabled, true);
    ''')


def test_reload_reattaches_and_cancel_stays_usable_outside_generic_busy_then_safe_resume():
    run_js(r'''
      const calls = [];
      const run = {status:'running',completed:1,total:3,current_sequence:2,entries:[
        {sequence:1,slot_id:'s1',status:'verified'}, {sequence:2,slot_id:'s2',status:'writing'}, {sequence:3,slot_id:'s3',status:'pending'}]};
      global.fetch = async (path, options) => {
        calls.push([path, options.method || 'GET']);
        if (!path.includes('/writing')) return response({id:'saved',status:'BROWSER_WRITING',target_url:'confirmed',analysis:{analysis:{answer_slots:[]}}});
        if (path.endsWith('/cancel')) return response({...run,cancel_requested:true});
        if (path.endsWith('/resume')) return response({...run,status:'paused',error_code:'DOCUMENT_DIVERGED',entries:[{sequence:2,slot_id:'s2',status:'uncertain'}]});
        return response(run);
      };
      await resumeDocument('saved');
      assert.deepEqual(calls, [['/api/jobs/saved','GET'],['/api/jobs/saved/writing','GET']]);
      assert.equal(writingRun.status, 'running'); assert.equal(autoAttempted, true);
      assert.match($('writing-entries').innerHTML, /verified/);
      assert.match($('writing-entries').innerHTML, /pending/);
      busy = true; renderSimpleStep();
      assert.equal($('cancel-writing').disabled, false);
      await cancelWriting();
      assert.deepEqual(calls.at(-1), ['/api/jobs/saved/writing/cancel','POST']);
      assert.match($('writing-summary').textContent, /Cancellation requested/);
      assert.equal(writingRun.status, 'running');
      renderWriting({...run,status:'cancelled',cancel_requested:false});
      assert.equal($('resume-writing').disabled, false);
      await resumeWriting();
      assert.equal(writingRun.status, 'paused');
      assert.match($('writing-summary').textContent, /DOCUMENT_DIVERGED/);
      assert.match($('writing-entries').innerHTML, /uncertain/);
      assert.match($('writing-current').textContent, /divergent text remains paused/);
      assert.ok(!calls.some(([path])=>path.includes('/server-browser/apply')));
    ''')


def test_startup_is_guarded_and_visible_health_polling_slows_in_background():
    run_js(r'''
      assert.equal(calls.length, 0); // Installing listeners must not make harness requests.
      assert.ok(listeners.load);
      await initializeDashboard();
      assert.deepEqual(calls, ['/api/browser/status','/api/jobs/reload','/api/jobs/reload/writing']);
      assert.equal(writingRun.status, 'paused');
      assert.equal(timers.at(-1).delay, 8000);
      document.visibilityState = 'hidden';
      await timers.at(-1).callback();
      assert.equal(timers.at(-1).delay, 30000);
      assert.equal(calls.at(-1), '/api/browser/status');
      assert.ok(!Object.keys(listeners).some(name=>['beforeunload','unload','pagehide'].includes(name)));
    ''', setup=r'''
const calls = [], timers = [], listeners = {};
window.location = {search:'?job=reload'};
window.addEventListener = (name,fn) => {listeners[name]=fn;};
window.setTimeout = (callback,delay) => {timers.push({callback,delay}); return timers.length;};
window.clearTimeout = () => {};
document.visibilityState = 'visible';
global.fetch = async path => {
  calls.push(path);
  if (path === '/api/browser/status') return response({connected:true,authentication:'signed_in',editor_ready:true,typing_defaults:defaults});
  if (path.endsWith('/writing')) return response({status:'paused',completed:0,total:1,entries:[]});
  return response({id:'reload',status:'BROWSER_WRITING',target_url:'confirmed'});
};
''')


def test_saved_explicit_preferences_survive_reload_without_persisting_hardcoded_defaults():
    run_js(r'''
      assert.deepEqual(typingOverrides, {mode:'normal',minDelayMs:22});
      const calls = [];
      global.fetch = async (path, options) => {
        calls.push([path,options.body && JSON.parse(options.body)]);
        if (path.endsWith('/status')) return response({connected:true,authentication:'unknown',typing_defaults:defaults});
        return response({settings:{...defaults,mode:'normal',minDelayMs:22}});
      };
      await refreshBrowserStatus();
      assert.deepEqual(calls.at(-1), ['/api/typing-settings',{settings:{mode:'normal',minDelayMs:22}}]);
      assert.equal(typingSettings().mode,'normal');
      assert.match($('typing-summary').textContent,/Instant.*explicit/);
    ''', setup=r'''
window.localStorage = {getItem:()=>JSON.stringify({mode:'normal',minDelayMs:22,typoRate:0.4,evil:'<script>'}),setItem:()=>{throw new Error('blocked');}};
''')


def test_invalid_settings_stay_editable_and_fail_before_preflight_or_queue():
    run_js(r'''
      global.fetch = async () => response({connected:true,authentication:'signed_in',typing_defaults:defaults});
      await refreshBrowserStatus();
      jobId = 'settings-failure'; approved = true; jobState = 'APPROVED'; importedTarget = 'confirmed';
      slots = [{placeholder:'[Answer Here]'}];
      const calls = [];
      global.fetch = async path => {
        calls.push(path);
        return {ok:false,status:422,json:async()=>({detail:'Settings need correction'})};
      };
      await assert.rejects(changeTypingSetting('minDelayMs','bad'), /Settings need correction/);
      assert.equal($('typing-min-delay').disabled,false);
      assert.equal($('apply-google-doc-answers').disabled,true);
      await runAction(applyAnswers);
      assert.deepEqual(calls, ['/api/typing-settings','/api/typing-settings']);
      assert.equal(autoAttempted,false); assert.equal(approved,true);
      assert.equal(jobState,'APPROVED');
    ''')


def test_cancel_request_is_retained_until_a_server_terminal_checkpoint_even_if_poll_lags():
    run_js(r'''
      jobId='cancel-lag';
      const run = {status:'running',completed:0,total:1,entries:[]};
      renderWriting(run);
      global.fetch=async path=>response(run); // A lagging replica/status read must not clear the local request.
      await cancelWriting();
      await pollWriting();
      assert.equal($('cancel-writing').disabled,true);
      assert.match($('writing-summary').textContent,/Cancellation requested/);
      global.fetch=async()=>response({...run,status:'cancelled',cancel_requested:true,entries:[{sequence:1,status:'uncertain'}]});
      await pollWriting();
      assert.equal(writingRun.status,'cancelled');
      assert.match($('writing-summary').textContent,/cancelled.*verified/);
      assert.doesNotMatch($('writing-summary').textContent,/waiting for the server checkpoint/);
      assert.equal($('resume-writing').disabled,false);
    ''')


def test_blocked_storage_unknown_auth_and_untrusted_progress_are_safe_runtime_values():
    run_js(r'''
      global.fetch=async path=>path === '/api/browser/status'
        ? response({connected:true,authentication:'unknown',editor_ready:false,typing_defaults:defaults})
        : response({settings:defaults});
      await refreshBrowserStatus();
      await changeTypingSetting('pauseIntensity','1'); // setItem is also blocked.
      jobId='safe'; importedTarget='confirmed'; jobState='APPROVED'; approved=true; slots=[{placeholder:'[Answer Here]'}];
      renderSimpleStep();
      assert.equal($('apply-google-doc-answers').disabled,false); // DOM hints are not an authorization gate.
      renderWriting({status:'paused',completed:0,total:2,current_sequence:'<img src=x>',error_code:'<script>bad</script>',entries:[{sequence:'<img src=x>',status:'<script>bad</script>'},{sequence:2,status:'verified'}]});
      assert.doesNotMatch($('writing-entries').innerHTML,/<img|<script>/);
      assert.match($('writing-entries').innerHTML,/&lt;img/);
      assert.match($('writing-entries').innerHTML,/uncertain/);
      assert.match($('writing-current').textContent,/<img src=x>/); // literal textContent, never HTML.
      assert.match($('writing-summary').textContent,/<script>bad/);
      global.fetch=async()=>{throw new Error('offline');};
      await pollWriting();
      assert.equal(writingRun.status,'paused');
      assert.match($('writing-summary').textContent,/may still be active/);
    ''', setup=r'''
Object.defineProperty(window,'localStorage',{get(){throw new Error('blocked');}});
''')


def test_reattached_run_displays_its_actual_effective_settings_not_new_tab_preferences():
    run_js(r'''
      displayTypingSettings(defaults); settingsReady=true;
      renderWriting({status:'running',completed:0,total:1,entries:[],settings:{...defaults,minDelayMs:30,maxDelayMs:60}});
      assert.equal($('typing-min-delay').value,30);
      assert.match($('typing-summary').textContent,/30–60/);
      assert.deepEqual(typingOverrides,{}); // Observing a run must never become an explicit user preference.
    ''')


def test_advanced_manual_write_also_normalizes_effective_settings_before_input():
    run_js(r'''
      jobId='manual'; jobState='BROWSER_WRITING'; browserSequence=1; browserPackage={entries:[]};
      displayTypingSettings(defaults); settingsReady=true;
      const calls=[];
      global.fetch=async(path,options)=>{
        calls.push([path,JSON.parse(options.body)]);
        return response(path === '/api/typing-settings' ? {settings:defaults} : {status:'COMPLETED',completed:true});
      };
      await $('type-server-answer').listeners.click();
      assert.deepEqual(calls.map(([path])=>path),['/api/typing-settings','/api/jobs/manual/server-browser/type']);
      assert.deepEqual(calls[1][1].settings,defaults);
    ''')
