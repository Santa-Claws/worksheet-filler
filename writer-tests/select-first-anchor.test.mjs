import test from 'node:test';
import assert from 'node:assert/strict';
import * as module from '../services/writer/src/browser-controller.js';
function fixture({ bad = false, missing = false, ambiguous = false, stuck = false, total = 6 } = {}) {
 let ordinal = 2, query = '', reads = 0; const events = [];
 const page = { keyboard: { press: async k => events.push(k) }, waitForTimeout: async () => {}, locator: selector => ({
 waitFor: async () => {}, focus: async () => events.push('search-focused'), fill: async value => { query = value; reads = 0; events.push(['fill', value]); },
 count: async () => selector.startsWith('[aria-label') && selector !== '[aria-label="Previous"]' ? 0 : missing ? 0 : ambiguous ? 2 : 1, isVisible: async () => true, isEnabled: async () => true,
 innerText: async () => ++reads < 3 ? '' : query ? (bad ? '2 of 7' : `${Math.min(ordinal, total)} of ${total}`) : '',
 click: async () => { if (!stuck) ordinal--; events.push('previous'); }
 }) };
 return { page, events };
}
test('clears stale query, waits asynchronous results and selects ordinal one', async () => {
 assert.equal(typeof module.selectFirstAnchor, 'function');
 const f = fixture();
 assert.deepEqual(await module.selectFirstAnchor({ page: f.page, anchor: '[Answer Here]', expectedCount: 6, timeoutMs: 100 }), { ordinal: 1, total: 6 });
 assert.ok(f.events.some(e => Array.isArray(e) && e[1] === ''));
 assert.ok(f.events.includes('previous'));
 assert.ok(f.events.includes('search-focused'), 'restore Find input focus before Escape hands selection to Docs');
 assert.ok(!f.events.includes('Backspace'));
});
for (const options of [{bad:true}, {missing:true}, {ambiguous:true}, {stuck:true}]) {
 test(`rejects unsafe find state without deleting: ${JSON.stringify(options)}`, async () => {
  const f = fixture(options);
  await assert.rejects(module.selectFirstAnchor({page:f.page,anchor:'[Answer Here]',expectedCount:6,timeoutMs:20}), /counter|timed out/);
  assert.ok(!f.events.includes('Backspace'));
 });
}
test('supports unique literal answer searches for recovery', async () => {
 const f=fixture({total:1});
 assert.deepEqual(await module.selectFirstAnchor({page:f.page,anchor:'Café ✓ answer [literal]',expectedCount:1}), {ordinal:1,total:1});
 assert.ok(!f.events.includes('previous'));
});
test('target guard aborts before any keyboard event', async () => {
 const f=fixture();
 await assert.rejects(module.selectFirstAnchor({page:f.page,anchor:'answer',expectedCount:1,checkTarget:()=>{throw Error('wrong target')}}), /wrong target/);
 assert.deepEqual(f.events,[]);
});
test('hung CDP counter read is bounded by whole-helper deadline', {timeout:200}, async () => {
 const f=fixture();
 f.page.locator=()=>({waitFor:async()=>{},fill:async()=>{},count:()=>new Promise(()=>{})});
 await assert.rejects(module.selectFirstAnchor({page:f.page,anchor:'answer',expectedCount:1,timeoutMs:15}), /timed out/);
});
