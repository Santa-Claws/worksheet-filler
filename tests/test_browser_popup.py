import subprocess

from app.dashboard import DASHBOARD_HTML


def test_open_browser_keeps_popup_open_and_offers_reauth_after_expired_session():
    script = DASHBOARD_HTML.split('<script>')[1].split('</script>')[0]
    harness = r'''
const assert = require('node:assert/strict');
const elements = new Map();
global.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, {value:'normal', disabled:false, hidden:false, textContent:'', innerHTML:'', addEventListener(){}});
    return elements.get(id);
  }, querySelectorAll() { return []; }
};
const portal = { location:'about:blank', document:{body:{textContent:''}}, close(){throw new Error('popup must never auto-close');} };
global.window = {open: () => portal};
'''
    checks = r'''
(async () => {
  global.fetch = async () => ({ok:false,status:401,json:async()=>({detail:'authentication required'})});
  await openServerBrowser();
  assert.equal(portal.location, '/login');
  assert.match($('status').textContent, /session expired/i);
  assert.equal(busy, false);
  global.fetch = async () => ({ok:false,status:503,json:async()=>({detail:'browser unavailable'})});
  await openServerBrowser();
  assert.match(portal.document.body.textContent, /browser unavailable/);
  global.fetch = async () => ({ok:true,status:201,json:async()=>({url:'/remote-browser/test/vnc.html'})});
  await openServerBrowser();
  assert.equal(portal.location, '/remote-browser/test/vnc.html');
})().catch(error => {console.error(error);process.exitCode=1;});
'''
    result = subprocess.run(['node'], input=harness + script + checks, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
