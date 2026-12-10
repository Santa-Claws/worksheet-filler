import subprocess

from fastapi.testclient import TestClient

from app.main import create_app


def test_default_dashboard_is_file_first_and_legacy_browser_is_preserved(tmp_path):
    with TestClient(create_app(data_dir=tmp_path, admin_password='testing-password')) as client:
        assert client.get('/').url.path == '/login'
        client.post('/login', data={'password': 'testing-password'})
        html = client.get('/').text
        for label in ('Document Completion', 'Analyze &amp; draft', 'Download', 'Reference', 'Settings', 'History'):
            assert label in html
        assert '/api/document-jobs' in html
        assert 'Google' not in html
        assert 'Open browser' in client.get('/browser').text
        script = html.split('<script>')[1].split('</script>')[0]
        result = subprocess.run(['node', '--check'], input=script, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr


def test_unsaved_answers_cannot_be_previewed_or_approved():
    from app.file_dashboard import FILE_DASHBOARD_HTML
    script = FILE_DASHBOARD_HTML.split('<script>')[1].split('</script>')[0]
    harness = r'''
const assert=require('node:assert/strict'); const elements=new Map();
global.document={getElementById(id){if(!elements.has(id))elements.set(id,{disabled:false,hidden:false,value:'',innerHTML:'',textContent:'',querySelectorAll(){return[];}});return elements.get(id);}};
global.localStorage={getItem(){return null;},setItem(){},removeItem(){}};
global.setInterval=()=>0;global.fetch=async()=>({ok:true,status:200,json:async()=>[]});
'''
    checks = r'''
assert.equal(typeof markDirty,'function');
$('targets').oninput();
assert.equal(dirty,true);
for(const id of ['preview','approve','apply'])assert.equal($(id).disabled,true);
assert.equal($('save-answers').disabled,false);
'''
    result = subprocess.run(['node'], input=harness + script + checks, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_loading_action_disables_controls_instead_of_losing_clicks():
    from app.file_dashboard import FILE_DASHBOARD_HTML
    script = FILE_DASHBOARD_HTML.split('<script>')[1].split('</script>')[0]
    harness = r'''
const assert=require('node:assert/strict'); const elements=new Map();
global.document={getElementById(id){if(!elements.has(id))elements.set(id,{disabled:false,hidden:false,value:'',innerHTML:'',textContent:'',querySelectorAll(){return[];}});return elements.get(id);}};
global.localStorage={getItem(){return null;},setItem(){},removeItem(){}};
global.setInterval=()=>0;global.fetch=async()=>({ok:true,status:200,json:async()=>[]});
'''
    checks = r'''
(async()=>{let release;const gate=new Promise(resolve=>release=resolve);
const pending=action(async()=>{await gate;});
assert.equal($('analyze').disabled,true);
assert.equal($('save-answers').disabled,true);
release();await pending;assert.equal($('analyze').disabled,false);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    result = subprocess.run(['node'], input=harness + script + checks, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
