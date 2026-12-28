// Use Chrome locally, with no login, remote resources, real tasks, or model requests.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {cases}=require('../evidence/p08c4-case-catalog.json');
const [evidence,demo]=process.argv.slice(2);
const screenshots=process.env.WEB_UI_SCREENSHOTS;
const suites=['boundary','null_type','exception_handling'];
const fixes={
  age_threshold:'age >= 18',take_first:'range(min(n, len(items)))',sum_inclusive:'range(1, n + 1)',
  pilot_null_type:'return ""',null_preserve_falsy:'value is None',null_strict_count:'type(value) is not int',
  pilot_exception:'return default',exception_propagate:'except KeyError',exception_translate:'from exc'
};
const waitText=(page,selector,text)=>page.waitForFunction(([s,t])=>document.querySelector(s)?.textContent.includes(t),[selector,text]);
// The diff renderer normalizes CRLF from the original Windows fixture.
const displayedDiff=diff=>diff.replace(/\r/g,'').trimEnd();
async function snapshot(page,name,fullPage=true) {
  if(!screenshots)return;
  fs.mkdirSync(screenshots,{recursive:true});
  await page.screenshot({path:path.join(screenshots,name+'.png'),fullPage,animations:'disabled'});
}
async function download(page,locator) {
  const event=page.waitForEvent('download');
  await page.locator(locator).click();
  return fs.readFileSync(await (await event).path(),'utf8');
}
async function screen(page) {
  for(const width of [320,390,768,960,1440]){
    await page.setViewportSize({width,height:860});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow at '+width);
  }
}
async function chooseCase(page,row) {
  await page.locator('#catalog [data-suite="'+row.suite+'"]').click();
  const cards=page.locator('.case-options button[data-case-id]');
  const ids=await cards.evaluateAll(nodes=>nodes.map(n=>n.dataset.caseId));
  assert.equal(ids.length,3);
  assert.deepEqual(ids.sort(),cases.filter(c=>c.suite===row.suite).map(c=>c.case_id).sort());
  const button=page.locator('.case-options button[data-case-id="'+row.case_id+'"]');
  assert((await button.textContent()).includes(row.title));
  await button.click();
}
async function checkDescription(page,selector,row) {
  const text=await page.locator(selector).innerText();
  for(const field of ['example','observed','expected']){
    assert(text.includes(row[field]),row.case_id+' missing '+field+' in '+selector);
  }
}
async function checkRecorded(page) {
  const settings=page.waitForResponse(evidence+'/api/info');
  await page.goto(evidence);
  await waitText(page,'#mode-tag','历史回放');
  const info=await (await settings).json();
  assert.equal(info.can_submit,false);
  assert.equal(info.case_catalog_version,'p08c5-v1');
  assert.equal(info.case_catalog.length,9);
  await page.locator('#tasks button').first().waitFor();
  assert(await page.locator('#new-task').isHidden());
  assert(await page.locator('#cancel').isDisabled());
  assert.equal(await page.locator('#tasks button').count(),10,'nine independent runs and one feedback child');
  await waitText(page,'#feedback','子任务');
  await waitText(page,'#change','age >= 18');
  await screen(page);
  await page.locator('#feedback button').click();
  await waitText(page,'#validation','141');
  await waitText(page,'#feedback','父任务');
  await page.locator('#feedback button').click();
  await waitText(page,'#validation','130');
  for(const row of cases){
    await chooseCase(page,row);
    await waitText(page,'#summary',row.case_id);
    await waitText(page,'#task-category',row.category);
    await waitText(page,'#model',row.generation_model);
    await waitText(page,'#validation',String(row.counts.final));
    assert.equal(await page.locator('.case-options [aria-current=true]').getAttribute('data-case-id'),row.case_id);
    assert.equal(await page.locator('#download').getAttribute('href'),'/api/tasks/'+row.task_id+'/download');
    assert(await page.locator('#create-dialog').isHidden());
    assert(await page.locator('#cancel').isDisabled());
    assert.equal(await page.locator('#task-name').innerText(),row.title);
    await checkDescription(page,'#change',row);
    await waitText(page,'#change .diff',fixes[row.case_id]);
    if(row.case_id==='exception_propagate'){
      await screen(page);
      await snapshot(page,'history');
      await page.setViewportSize({width:390,height:844});
    }
    if(row.case_id==='exception_translate'){
      assert(await page.locator('#tasks [aria-pressed=true]').evaluate(item=>{
        const rail=item.parentNode.getBoundingClientRect(),card=item.getBoundingClientRect();
        return card.left>=rail.left-1&&card.right<=rail.right+1;
      }),'mobile task list must reveal the selected record');
      await snapshot(page,'history-mobile');
    }
    const {guide}=info.case_catalog.find(c=>c.case_id===row.case_id);
    const task=JSON.parse(await page.locator('#raw').textContent());
    assert.equal(task.id,row.task_id);
    assert.equal(task.result.evidence,'saved-real');
    const workflow=task.result.workflow;
    const attempt=workflow.repair.attempts[0];
    for(const [panel,host,description,candidate] of [
      ['test','#tests',guide.testing,workflow.generation_candidate],
      ['patch','#patch',guide.repair,attempt.model_candidate]
    ]){
      await page.locator('#tab-'+panel+'-panel').click();
      await waitText(page,'#'+panel+'-panel',description);
      await waitText(page,host,panel==='test'?row.function:displayedDiff(attempt.patch_diff));
      if(candidate){
        const reply=page.locator(host+' details').filter({hasText:'解析后的 JSON'}).first();
        await reply.locator('summary').click();
        assert.deepEqual(JSON.parse(await reply.locator('pre').innerText()),candidate);
      }
    }
  }
  await page.setViewportSize({width:1440,height:860});
  await page.locator('#search').fill('空值与类型');
  assert.equal(await page.locator('#tasks button').count(),3);
  await page.locator('#search').fill('截取');
  await page.locator('#tasks button').click();
  await waitText(page,'#validation','61');
  assert.equal(JSON.parse(await download(page,'#download')).case_id,'take_first');
  await page.locator('#tab-test-panel').click();
  await waitText(page,'#tests','take_first');
  await page.locator('#theme').click();
  await page.locator('nav a[href="/experiments"]').click();
  await waitText(page,'#method-rows','35/90');
  assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
  await page.locator('#theme').click();
  await screen(page);
  await page.selectOption('#metric','technical_verified');await waitText(page,'#method-rows','16/90');
  await page.selectOption('#metric','detected');await waitText(page,'#method-rows','41/90');
  await page.selectOption('#metric','semantic_confirmed');
  await page.locator('#project-rows button').nth(1).click();
  await waitText(page,'#record-count','18 条');
  assert.equal(await page.locator('#filter-method').inputValue(),'B1');
  await page.locator('[type=reset]').click();
  await waitText(page,'#record-count','360 条');
  await page.locator('#records-next').click();await waitText(page,'#records-page','第 2 /');
  await page.selectOption('#filter-status','generation_failed');await waitText(page,'#record-count','125 条');
  await page.selectOption('#filter-status','verified');await waitText(page,'#record-count','66 条');
  await page.locator('#model-example').click();await waitText(page,'#detail-chinese','0点');
  await waitText(page,'#detail-chinese','64 项跳过');
  await page.locator('#saved-replies details').filter({hasText:'实际返回的完整 JSON'}).first().locator('summary').click();
  await waitText(page,'#saved-replies','test_hour_zero');
  await page.locator('#tab-activity').click();assert.equal(await page.locator('#model-call-rows tr').count(),2);
  await waitText(page,'#model-activity','64 项跳过');
  await page.keyboard.press('Escape');
  await page.locator('#reject-example').click();
  await waitText(page,'#detail-summary','不符合语义');
  await page.locator('#tab-changes').click();
  assert.equal(await page.locator('#detail-patches h4').count(),3);
  assert.equal(JSON.parse(await download(page,'#detail-download')).record.semantic,'rejected');
  await screen(page);await page.locator('button[aria-label="关闭详情"]').click();
  await page.locator('.dropdown summary').click();
  assert.match(await download(page,'a[href$="format=csv"]'),/B2,90,21,16,15/);
  console.log('PASS nine saved cases, parent/child, guides, model JSON, charts, filters, rejected patch, downloads, 320–1440 px');
}
async function checkDemo(page) {
  const posted=[];
  page.on('request',request=>{
    if(request.method()==='POST')posted.push(request.postDataJSON());
  });
  await page.goto(demo);
  await page.locator('.case-options button').first().waitFor();
  await waitText(page,'#mode-tag','模拟演示');
  await page.locator('#empty .case-intro').waitFor();
  await screen(page);
  await snapshot(page,'catalog');
  await page.locator('[data-case-id="take_first"]').first().hover();
  await waitText(page,'#empty','take_first(');
  await page.locator('.case-options button[data-case-id="sum_inclusive"]').focus();
  await waitText(page,'#empty','sum_inclusive(');
  await page.locator('#empty .case-intro button').click();
  assert.equal(await page.locator('#case').inputValue(),'sum_inclusive');
  await page.keyboard.press('Escape');
  assert.deepEqual(posted,[]);
  const patches=new Set();
  for(const row of cases){
    await chooseCase(page,row);
    assert.equal(await page.locator('#suite').inputValue(),row.suite);
    assert.equal(await page.locator('#case').inputValue(),row.case_id);
    await checkDescription(page,'#case-about',row);
    if(row.case_id==='null_preserve_falsy'){
      await snapshot(page,'choose-case',false);
      await page.setViewportSize({width:320,height:720});
      assert(await page.locator('#create-dialog').evaluate(d=>d.scrollWidth<=d.clientWidth));
    }
    await page.locator('#submit').click();await waitText(page,'#summary',row.case_id);
    await waitText(page,'#status','模拟完成');
    await checkDescription(page,'#change',row);
    await waitText(page,'#change .diff',fixes[row.case_id]);
    const task=JSON.parse(await page.locator('#raw').textContent());
    assert.equal(task.case_id,row.case_id);
    assert.equal(task.result.evidence,'simulated');
    assert(!task.result.coverage);
    assert(await page.locator('#validation').isHidden());
    assert.match(task.result.diff,/^\+[^+]/m);
    patches.add(task.result.diff);
    await page.locator('#tab-test-panel').click();
    await waitText(page,'#tests',row.function);
    await page.locator('#tab-patch-panel').click();
    await waitText(page,'#patch',displayedDiff(task.result.diff));
    await page.locator('#tab-log-panel').click();
    await waitText(page,'#logs','模拟');
  }
  assert.equal(patches.size,9);
  assert.deepEqual(posted,cases.map(({case_id})=>({case_id})));
  assert.equal(JSON.parse(await download(page,'#download')).result.evidence,'simulated');
  console.log('PASS all nine demos, case previews, distinct patches, tests, logs and download');
}
async function checkRealForm(page) {
  // Simulate the mode and intercept every write. No model or Docker is involved.
  const posted=[];
  const previous={id:'c'.repeat(32),case_id:'pilot_null_type',mode:'real',status:'interrupted',updated:1,result:{}};
  await page.route('**/api/**',async route=>{
    const request=route.request();
    if(request.method()!=='GET'){
      posted.push(request.postDataJSON());
      return route.fulfill({status:400,json:{error:'synthetic refusal'}});
    }
    if(request.url().endsWith('/api/info')){
      const info=await (await route.fetch()).json();
      return route.fulfill({json:{...info,mode:'real',token:'fake'}});
    }
    if(request.url().endsWith(previous.id))return route.fulfill({json:previous});
    return route.fulfill({json:{tasks:[previous],total:1}});
  });
  await page.goto(demo);
  await waitText(page,'#mode-tag','真实执行');
  await waitText(page,'#status','服务中断');
  assert(await page.locator('#cancel').isDisabled());
  assert(await page.locator('#validation').isHidden());
  await page.locator('#new-task').click();
  for(const suite of suites){
    await page.selectOption('#suite',suite);
    const choices=await page.locator('#case option').evaluateAll(options=>options.map(o=>o.value));
    assert.deepEqual(choices.sort(),cases.filter(c=>c.suite===suite).map(c=>c.case_id).sort());
  }
  await page.selectOption('#case','exception_translate');
  await waitText(page,'#create-note','Docker');
  assert.deepEqual(posted,[]);
  await page.locator('#submit').click();
  await waitText(page,'#create-note','synthetic refusal');
  assert.deepEqual(posted,[{case_id:'exception_translate'}]);
  console.log('PASS mocked real-mode interruption, selector, confirmation and case-only POST, no model call');
}
async function checkRace(page) {
  const a='a'.repeat(32), b='b'.repeat(32);
  const tasks=[{id:a,case_id:'take_first',mode:'demo',status:'running',updated:1},{id:b,case_id:'sum_inclusive',mode:'demo',status:'queued',updated:1}];
  const cancelled=[];
  let fail=true,release,delayCancel=true,oldResponse;
  const gate=new Promise(resolve=>{release=resolve;});
  const gotResponse=new Promise(resolve=>{oldResponse=resolve;});
  page.on('response',res=>{if(res.url().endsWith('/cancel'))oldResponse();});
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/info')return route.fulfill({json:{mode:'demo',can_submit:true,cases:[],schema:1,token:'fake'}});
    if(path==='/api/tasks')return route.fulfill({json:{tasks,total:2}});
    if(path.endsWith('/cancel')){
      cancelled.push(path);if(delayCancel)await gate;
      return route.fulfill({json:{...tasks[0],status:'cancelled'}});
    }
    if(path.endsWith(b)&&fail)return route.fulfill({status:503,json:{error:'synthetic failure'}});
    return route.fulfill({json:tasks[path.endsWith(b)?1:0]});
  });
  await page.goto(demo);await waitText(page,'#summary','take_first');
  await page.locator('#tasks button').last().click();await waitText(page,'#empty','synthetic failure');
  assert(await page.locator('#cancel').isDisabled());
  assert(await page.locator('#download').isHidden());
  assert.equal(await page.locator('#download').getAttribute('href'),null);
  fail=false;
  await page.locator('#tasks button').first().click();await waitText(page,'#summary','take_first');
  await page.locator('#cancel').click();
  await page.locator('#tasks button').last().click();await waitText(page,'#summary','sum_inclusive');
  release();delayCancel=false;
  await gotResponse;
  await page.waitForLoadState('networkidle');
  assert.deepEqual(cancelled,['/api/tasks/'+a+'/cancel']);
  assert.equal(await page.locator('#download').getAttribute('href'),'/api/tasks/'+b+'/download');
  assert.match(await page.locator('#summary').textContent(),/sum_inclusive/);
  console.log('PASS failed switch locks actions, delayed cancellation stays bound to the displayed ID');
}
async function checkSlowUpdates(page) {
  const a='a'.repeat(32),b='b'.repeat(32);
  const first={id:a,case_id:'age_threshold',mode:'demo',status:'queued',updated:1,result:{}};
  const second={id:b,case_id:'sum_inclusive',mode:'demo',status:'queued',updated:1,result:{}};
  let reads=0,submissions=0,mode='demo',send;
  const ready=new Promise(resolve=>{send=resolve;});
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/info')return route.fulfill({json:{mode,can_submit:mode==='demo',cases:['age_threshold','sum_inclusive'],schema:1,token:'fake-'+mode}});
    if(path==='/api/tasks'&&route.request().method()==='POST'){
      submissions++;await ready;
      return route.fulfill({status:202,json:second});
    }
    if(path==='/api/tasks'){
      reads++;
      if(reads===2){
        await new Promise(resolve=>setTimeout(resolve,1750));
        first.updated++;first.status='running';
      }
      const tasks=submissions&&reads>2?[second,first]:[first];
      return route.fulfill({json:{tasks,total:tasks.length}});
    }
    return route.fulfill({json:path.endsWith(a)?first:second});
  });
  await page.goto(demo);await waitText(page,'#summary','age_threshold');
  await page.locator('#new-task').click();await page.selectOption('#case','sum_inclusive');
  await page.locator('#submit').click();
  await waitText(page,'#status','运行中');
  assert.equal(reads,2);
  send();
  await waitText(page,'#message','已提交');
  await waitText(page,'#summary','sum_inclusive');
  mode='evidence';
  await page.locator('#refresh').click();
  await waitText(page,'#mode-tag','历史回放');
  assert(await page.locator('#new-task').isHidden());
  assert.equal(submissions,1);
  console.log('PASS slow polls, concurrent submission and mode changes without replaying writes');
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH,channel:process.env.CHROME_PATH?undefined:'chrome'});
  const errors=[];
  try{
    for(const check of [checkRecorded,checkDemo,checkRealForm,checkRace,checkSlowUpdates]){
      const page=await browser.newPage();
      page.setDefaultTimeout(10000);
      page.on('pageerror',err=>errors.push(err.message));
      await check(page);await page.close();
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
