// Use Chrome locally, with no login, remote resources, real tasks, or model requests.
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const [evidence,demo]=process.argv.slice(2);
const waitText=(page,selector,text)=>page.waitForFunction(([s,t])=>document.querySelector(s)?.textContent.includes(t),[selector,text]);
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
async function checkRecorded(page) {
  await page.goto(evidence);
  await waitText(page,'#feedback','子任务');
  assert(await page.locator('#new-task').isHidden());
  assert(await page.locator('#cancel').isDisabled());
  assert.equal(await page.locator('#tasks button').count(),4);
  await waitText(page,'#change','age >= 18');
  await screen(page);
  await page.locator('#feedback button').click();
  await waitText(page,'#validation','141');
  await waitText(page,'#feedback','父任务');
  await page.locator('#feedback button').click();
  await waitText(page,'#validation','130');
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
  await page.locator('#saved-replies details').filter({hasText:'实际返回的完整 JSON'}).first().locator('summary').click();
  await waitText(page,'#saved-replies','test_hour_zero');
  await page.locator('#tab-activity').click();assert.equal(await page.locator('#model-call-rows tr').count(),2);
  await page.keyboard.press('Escape');
  await page.locator('#reject-example').click();
  await waitText(page,'#detail-summary','不符合语义');
  await page.locator('#tab-changes').click();
  assert.equal(await page.locator('#detail-patches h4').count(),3);
  assert.equal(JSON.parse(await download(page,'#detail-download')).record.semantic,'rejected');
  await screen(page);await page.locator('button[aria-label="关闭详情"]').click();
  await page.locator('.dropdown summary').click();
  assert.match(await download(page,'a[href$="format=csv"]'),/B2,90,21,16,15/);
  console.log('PASS evidence, parent/child, charts, filters, real JSON, rejected patch, downloads, 320–1440 px');
}
async function checkDemo(page) {
  await page.goto(demo);
  await page.locator('.case-options button').first().waitFor();
  for(const [id,text] of [['age_threshold','age >= 18'],['take_first','range(min(n, len(items)))'],['sum_inclusive','range(1, n + 1)']]){
    await page.locator('#new-task').click();await page.selectOption('#case',id);
    await page.locator('#submit').click();await waitText(page,'#summary',id);
    await waitText(page,'#change',text);
    await waitText(page,'#status','模拟完成');
  }
  console.log('PASS three demo cases and distinct patches');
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
    for(const check of [checkRecorded,checkDemo,checkRace,checkSlowUpdates]){
      const page=await browser.newPage();
      page.setDefaultTimeout(10000);
      page.on('pageerror',err=>errors.push(err.message));
      await check(page);await page.close();
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
