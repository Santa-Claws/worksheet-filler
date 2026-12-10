// Opt-in disposable-worksheet acceptance, run outside the production service.
import assert from 'node:assert/strict';
import {readFile, writeFile, mkdir} from 'node:fs/promises';
import path from 'node:path';
const args=process.argv.slice(2);
if(args.includes('--help')) {
  console.log('Usage: node scripts/document_ui_smoke.mjs --url URL --password-file PATH --job-id ID --outdir DIR');
  console.log('Requires npm ci --prefix services/writer and playwright install chromium. Edits only the synthetic smoke job. No model call.');
  process.exit(0);
}
const options={};
for(let i=0;i<args.length;i+=2){
  if(!['--url','--password-file','--job-id','--outdir'].includes(args[i])||!args[i+1])throw Error('Invalid arguments; use --help');
  options[args[i].slice(2)]=args[i+1];
}
for(const name of ['url','password-file','job-id','outdir'])if(!options[name])throw Error('Missing --'+name);
const {chromium,request}=await import('../services/writer/node_modules/playwright/index.mjs');
const api=await request.newContext({baseURL:options.url});
const password=(await readFile(options['password-file'],'utf8')).trim();
assert.equal((await api.post('/login',{form:{password},maxRedirects:0})).status(),303);
const jobId=options['job-id'];
const previous=await (await api.get(`/api/document-jobs/${jobId}`)).json();
assert.match(previous.instructions,/Synthetic disposable smoke test/,'Refusing to edit a non-smoke job');
assert.equal(previous.status,'COMPLETED');
const revision=previous.plan_revision+1;
const oldPreviews=previous.artifacts.filter(a=>a.kind==='preview_pdf').length;
await mkdir(options.outdir,{recursive:true});
// Root's disposable test browser cannot use Chromium's regular sandbox. This
// is not a production runtime flag: the Python service has no Chromium process.
const browser=await chromium.launch({headless:true,args:process.getuid?.()===0?['--no-sandbox']:[]});
let page;
try {
  const context=await browser.newContext({storageState:await api.storageState(),viewport:{width:1440,height:1000}});
  page=await context.newPage();
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  await page.goto(options.url);
  await page.getByRole('heading',{name:'Document Completion',exact:true}).waitFor();
  await page.locator(`[data-job="${jobId}"]`).click();
  await page.waitForFunction(()=>document.querySelectorAll('textarea[data-target]').length===4);
  await page.locator('textarea[data-target]').first().fill('Compression is a squeezing force.');
  assert.equal(await page.locator('#approve').isDisabled(),true);
  await page.locator('#save-answers').click(); // Must wait for enabled UI, not a private busy variable.
  await page.waitForFunction(rev=>document.getElementById('job-meta').textContent.includes('plan '+rev),revision);
  await page.locator('#preview').click();
  await page.waitForFunction(count=>document.getElementById('job-state').textContent==='NEEDS_ANSWER_REVIEW'&&document.querySelectorAll('[data-preview]').length>count,oldPreviews,{timeout:60000});
  await page.locator('#approve').click();
  await page.waitForFunction(()=>document.getElementById('job-state').textContent==='APPROVED');
  await page.locator('#apply').click();
  await page.waitForFunction(()=>document.getElementById('job-state').textContent==='COMPLETED',null,{timeout:60000});
  await page.screenshot({path:path.join(options.outdir,'dashboard.png'),fullPage:true});
  await page.locator('#show-settings').click();
  await page.waitForFunction(()=>!document.getElementById('setup').hidden&&document.getElementById('capabilities').textContent.includes('browser_required'));
  await page.screenshot({path:path.join(options.outdir,'settings.png'),fullPage:true});
  assert.deepEqual(errors,[]);
  const job=await (await api.get(`/api/document-jobs/${jobId}`)).json();
  assert.equal(job.plan_revision,revision);
  assert.equal(job.status,'COMPLETED');
  assert.equal(job.artifacts.filter(a=>a.revision===revision&&a.kind==='completed_docx'&&!a.draft).length,2);
  const result={status:'passed',job_id:jobId,plan_revision:revision,page_errors:errors,model_calls:0,
    checks:['authentication','history','target review','unsaved approval blocked','new revision','preview','digest approval','apply','settings']};
  await writeFile(path.join(options.outdir,'ui-result.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));
  await context.close();
} catch(error) {
  if(page){
    console.error(JSON.stringify(await page.evaluate(()=>({status:document.getElementById('job-state')?.textContent,message:document.getElementById('message')?.textContent}))));
    await page.screenshot({path:path.join(options.outdir,'failure.png'),fullPage:true}).catch(()=>{});
  }
  throw error;
} finally { await browser.close(); await api.dispose(); }
