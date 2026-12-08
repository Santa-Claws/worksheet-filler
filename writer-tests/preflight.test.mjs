import test from 'node:test';
import assert from 'node:assert/strict';
import { BrowserController } from '../services/writer/src/browser-controller.js';
import { createWriterServer } from '../services/writer/src/server.js';
const targetUrl = 'https://docs.google.com/document/d/test/edit';
const entries = [{ sequence: 1, slot_id: 's', anchor: '[Answer Here]', answer: 'SECRET ANSWER' }];
function fixture(text = '[Answer Here]', network = false) {
 const events=[];
 const page={url:()=>targetUrl,waitForTimeout:async()=>{},keyboard:{press:async()=>assert.fail('readonly keyboard')},goto:async()=>assert.fail('readonly navigation')};
 const context={pages:()=>[page],newCDPSession:async()=>assert.fail('readonly CDP'),request:{get:async()=>{events.push('export');if(network)throw new Error('network SECRET ANSWER');return {ok:()=>true,headers:()=>({'content-type':'text/plain'}),body:async()=>Buffer.from(text)};}}};
 return {controller:new BrowserController({connect:async()=>({contexts:()=>[context]})}),events};
}
test('controller readonly preflight shares source and anchor checks without any input',async()=>{
 const f=fixture();
 assert.deepEqual(await f.controller.preflightAnchoredAnswers({targetUrl,entries,sourceContext:'[Answer Here]'}),{status:'ready',documentId:'test',entry_count:1,source_verified:true});
 for(const [request,code] of [[{sourceContext:'changed'},'SOURCE_CHANGED'],[{sourceTextSha256:'a'.repeat(64)},'SOURCE_CHANGED'],[{entries:[...entries,{...entries[0],sequence:2,slot_id:'t'}]},'ANCHOR_COUNT_MISMATCH'],[{targetUrl:'https://docs.google.com/document/d/missing/edit'},'TARGET_MISMATCH']]){
  await assert.rejects(f.controller.preflightAnchoredAnswers({targetUrl,entries,...request}),e=>e.error_code===code&&e.mutation_started===false);
 }
});
test('network export failure is provably before deletion',async()=>{
 await assert.rejects(fixture('',true).controller.replaceAnchoredAnswers({targetUrl,entries}),e=>e.mutation_started===false&&e.error_code==='EXPORT_FAILED'&&e.completed_sequences.length===0);
});
async function serve(controller,run){const s=createWriterServer({controller});await new Promise(r=>s.listen(0,'127.0.0.1',r));try{await run(`http://127.0.0.1:${s.address().port}`);}finally{await new Promise(r=>s.close(r));}}
test('preflight endpoint defaults settings and validates same settings as replacement',async()=>{
 await serve(fixture().controller,async base=>{
  const send=(body,path='preflight')=>fetch(`${base}/browser/${path}`,{method:'POST',body:JSON.stringify(body)});
  const response=await send({targetUrl,entries});assert.equal(response.status,200);assert.deepEqual(await response.json(),{status:'ready',documentId:'test',entry_count:1,source_verified:true});
  for(const path of ['preflight','replace-anchors']){const r=await send({targetUrl,entries,settings:{interAnswerDelayMs:-1}},path);const b=await r.json();assert.equal(r.status,400);assert.equal(b.mutation_started,false);assert.equal(b.error_code,'INVALID_REQUEST');}
 });
});
test('unknown controller failures never assert no mutation and redact answer contents',async()=>{
 await serve({replaceAnchoredAnswers:async()=>{throw new Error('network SECRET ANSWER');}},async base=>{const r=await fetch(`${base}/browser/replace-anchors`,{method:'POST',body:JSON.stringify({targetUrl,entries})});const b=await r.json();assert.notEqual(b.mutation_started,false);assert.equal(b.error_code,'CONTROLLER_FAILED');assert.ok(!JSON.stringify(b).includes('SECRET ANSWER'));});
});
