// Browser checks. All real-mode responses below are local test doubles.
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const base = process.argv[2];
const shots = process.env.WEB_UI_SCREENSHOTS;
const waitText = (p, s, txt) => p.waitForFunction(
  ([s, txt]) => document.querySelector(s)?.textContent.includes(txt), [s, txt]);
async function screen(p, name) {
  for (const width of [320, 390, 641, 768, 820, 960, 1440]) {
    await p.setViewportSize({width, height: 900});
    const overflow = await p.evaluate(() => {
      const items = [document.documentElement, ...document.querySelectorAll('dialog[open]')];
      return items.filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.id || e.tagName);
    });
    assert.deepEqual(overflow, [], name+' overflow '+width);
    if (shots && (width===390 || width===1440)) {
      fs.mkdirSync(shots, {recursive:true});
      const modal=await p.locator('dialog[open]').count()!==0;
      if(modal && width===1440)await p.setViewportSize({width,height:1040});
      await p.screenshot({path:path.join(shots, name+'-'+width+'.png'), fullPage:!modal, animations:'disabled'});
    }
  }
}
async function download(p, selector) {
  const event=p.waitForEvent('download');
  await p.locator(selector).click();
  return fs.readFileSync(await (await event).path());
}
async function catalog(p) {
  const data=await (await p.request.get(base+'/api/projects')).json();
  await p.goto(base);
  await p.locator('nav [href="/projects"]').click();
  await p.locator('#project-options [data-project]').first().waitFor();
  assert.equal(await p.locator('#project-options [data-project]').count(),5);
  assert(await p.locator('#start-run').isDisabled());
  assert(await p.locator('#run-history').isHidden());
  await screen(p, 'projects');
  await p.setViewportSize({width:390,height:780});
  assert(await p.locator('#target-list').evaluate(list=>list.scrollHeight<=list.clientHeight+1),
         'The six approved functions should not require a second scroll area');
  await p.locator('#target-list button').first().click();
  assert(await p.locator('#start-run').evaluate(b=>b.getBoundingClientRect().bottom<=innerHeight),
         'Show the selected target and action on mobile');
  await p.setViewportSize({width:1440,height:900});
  const targets=new Set();
  for (const project of data.projects) {
    await p.locator('[data-project="'+project.id+'"]').click();
    assert((await p.locator('#project-url').textContent()).includes(project.url));
    const modules = [...new Set(project.tasks.map(t=>t.path))];
    for (const file of modules) {
      await p.selectOption('#module-filter',file);
      const subset=project.tasks.filter(t=>t.path===file);
      assert.equal(await p.locator('#target-list button').count(),subset.length);
      for (const t of subset) {
        await p.locator('[data-task="'+t.id+'"]').click();
        assert.equal(await p.locator('#target-title').innerText(),t.title);
        const text=await p.locator('#target-description').innerText();
        for (const field of [t.qualified_name,t.path,t.example,t.explanation]) assert(text.includes(field),field);
        targets.add(t.id);
      }
    }
  }
  assert.equal(targets.size,30);
  await p.locator('#git-open').click();
  await p.fill('#git-address','https://github.com/pallets/click.git?checkout=other');
  await p.click('#git-match');
  await waitText(p,'#git-error','清单');
  await p.fill('#git-address',data.projects[1].url);
  await p.click('#git-match');
  await p.waitForSelector('#git-dialog:not([open])',{state:'attached'});
  assert.equal(await p.locator('#project-options [aria-pressed=true]').getAttribute('data-project'),'jinja');
  await p.locator('#theme').click();
  await screen(p, 'projects-dark');
  await p.click('#theme');
  await p.goto(base+'/projects?task='+data.projects[0].tasks[3].id);
  await waitText(p, '#target-title', data.projects[0].tasks[3].title);
  await p.locator('nav [href="/experiments"]').click();
  await p.locator('#records tbody button').first().click();
  const jump=p.locator('#detail-project');
  await jump.waitFor();
  const dest=new URL(await jump.getAttribute('href'),base);
  assert(targets.has(dest.searchParams.get('task')));
  await jump.click();
  await p.waitForSelector('#target-list [aria-pressed=true]');
  assert.equal(await p.locator('#target-list [aria-pressed=true]').getAttribute('data-task'),dest.searchParams.get('task'));
  console.log('PASS approved URLs, modules, all 30 targets, archive link, light/dark and responsive layouts');
}
async function zip(p) {
  await p.goto(base+'/projects');
  await p.click('[aria-controls="zip-panel"]');
  const sample=await download(p,'#sample-zip');
  assert.equal(sample.slice(0,2).toString(),'PK');
  const upload=(name,buffer)=>p.locator('#zip-file').setInputFiles({name,mimeType:'application/zip',buffer});
  await upload('bad.zip', Buffer.from('bad'));
  await waitText(p,'#zip-message','ZIP');
  await upload('large.zip',Buffer.alloc(4194305));
  await waitText(p,'#zip-message','4 MiB');
  await upload('example.zip',sample);
  await p.waitForSelector('#zip-results:not([hidden])');
  await waitText(p,'#zip-functions','delivery_fee');
  assert.equal(await p.locator('#zip-modules button').count(),2);
  await p.locator('#zip-modules button').last().click();
  await waitText(p,'#zip-functions','test_delivery_fee');
  assert(await p.locator('#start-run').isHidden());
  await screen(p,'projects-zip');
  await p.fill('#zip-filter','TEST_DELIVERY_FEE');
  assert.equal(await p.locator('#zip-modules button').count(),1);
  await waitText(p,'#zip-path','tests/test_delivery.py');
  await p.fill('#zip-filter','unlisted_target');
  assert.equal(await p.locator('#zip-functions .function-row').count(),0);
  await waitText(p,'#zip-path','没有匹配');
  await p.fill('#zip-filter','');
  assert.equal(await p.locator('#zip-modules button').count(),2);
  await p.click('#clear-zip');
  assert(await p.locator('#zip-results').isHidden());
  assert.equal(await p.locator('#zip-modules button').count(),0);
  assert.equal(await p.locator('#zip-file').inputValue(),'');
  console.log('PASS ZIP sample, local parser, limits, clear, source/test selection');
}

async function localProjects(p) {
  const folder=process.argv[5];
  if(!folder)return;
  const data=await (await p.request.get(base+'/api/projects')).json();
  const posts=[];
  p.on('request',r=>{if(r.method()==='POST')posts.push(new URL(r.url()).pathname);});
  await p.goto(base+'/projects');
  await p.click('[aria-controls="zip-panel"]');
  let total=0;
  for(const project of data.projects) {
    const name=project.id+'-'+project.tag;
    await p.locator('#zip-file').setInputFiles(path.join(folder,name+'.zip'));
    await waitText(p,'#zip-name',name+'.zip');
    assert(await p.locator('#zip-issues').isHidden());
    for(const task of project.tasks){
      await p.fill('#zip-filter',task.qualified_name);
      const file=name+'/'+task.path;
      await p.locator('#zip-modules button').filter({hasText:file}).first().click();
      assert.equal(await p.locator('#zip-path').innerText(),file);
      const rows=await p.locator('#zip-functions .function-row').evaluateAll(nodes=>nodes.map(n=>
        [n.querySelector('code').textContent.replace(/^async /,''),n.querySelector('span').textContent]));
      assert(rows.some(([fn,line])=>fn===task.qualified_name && line.split('–')[0]==='L'+task.line),
             project.id+'/'+task.qualified_name+' line '+task.line);
      total++;
    }
    if(project.id==='click')await screen(p,'projects-zip-click');
    await p.click('#clear-zip');
  }
  assert.equal(total,30);
  assert.deepEqual(posts,Array(5).fill('/api/projects/preview'));
  console.log('PASS five pinned Git archives in Chrome, search functions and check 30 source line numbers, preview POSTs only');
}

async function submission(p) {
  const url=process.argv[3];
  const page=await (await p.request.get(url+'/api/projects')).json();
  const [first,second]=page.projects[0].tasks;
  const writes=[];
  let original;
  // Drop the first response *after* the real server has persisted the request.
  await p.route('**/api/projects/runs',async route=>{
    if(route.request().method()!=='POST')return route.continue();
    writes.push(route.request().postDataJSON());
    if(writes.length===1) {
      const response=await route.fetch();
      original=await response.json();
      return route.abort();
    }
    return route.continue();
  });
  await p.goto(url+'/projects');
  await p.click('#history-next');
  await waitText(p,'#history-page','2 / 2');
  assert.equal(await p.locator('#history-list button').count(),1);
  await waitText(p,'#history-list','已中断');
  await p.locator('#history-list button').first().click();
  await waitText(p,'#run-state','已中断');
  await waitText(p,'#run-result','回滚后复查');
  await p.click('#run-view .dismiss');
  await p.click('#history-prev');
  await waitText(p,'#history-page','1 / 2');
  await p.locator('#history-list button').first().click();
  await waitText(p,'#run-result','未能检出');
  await p.click('#run-view .dismiss');
  await p.click('#start-run');
  await p.click('#confirm-run');
  await waitText(p, '#submit-error','确认');
  await p.click('#confirm-run');
  await p.waitForSelector('#run-view[open]');
  assert.equal(writes.length,2);
  assert.deepEqual(writes[0],writes[1]);
  assert.deepEqual(Object.keys(writes[0]).sort(),['project_id','request_id','task_id']);
  assert.equal(writes[0].task_id,first.id);
  await waitText(p,'#run-context',original.id);
  await waitText(p,'#run-result','模型正在生成测试');
  await p.click('#cancel-run');
  await waitText(p,'#run-state','已取消');
  await p.click('#run-view .dismiss');
  await p.locator('[data-task="'+second.id+'"]').click();
  await p.click('#start-run');
  await p.click('#confirm-run');
  await waitText(p,'#run-state','验证通过');
  await waitText(p,'#run-result','独立验证');
  await waitText(p,'#run-result','模拟');
  await waitText(p,'#run-result','<script>');
  assert.equal(await p.locator('#run-result img, #run-result script').count(),0);
  assert((await p.locator('#run-result').textContent()).includes('人工'));
  const job=JSON.parse((await download(p,'#result-download')).toString());
  assert.equal(job.case_id,second.id);
  assert.equal(job.result.evidence,'simulated');
  assert.equal((await download(p,'#patch-download')).toString(),job.result.patch_diff);
  await screen(p,'projects-result-fixture');
  await p.click('#run-view .dismiss');
  await p.click('#history-refresh');
  await waitText(p,'#history-count','9');
  assert.equal(writes.length,3);
  console.log('PASS temporary queue, pagination, dropped response, cancellation, safe details, result/patch downloads');
}
async function acceptance(p) {
  const url=process.argv[4];
  const page=await (await p.request.get(url+'/api/projects')).json();
  let posts=0;
  p.on('request',req=>{if(req.method()==='POST')posts++;});
  assert(!page.enabled && Object.keys(page.archive).length===30);
  assert.equal(Object.values(page.archive).filter(record=>record.observation).length,2);
  await p.goto(url+'/projects');
  await waitText(p,'#history-count','30');
  await waitText(p,'#mode-tag','验收回放');
  assert.equal(await p.locator('#project-options .project-score').count(),5);
  assert.equal(await p.locator('#target-list .target-result').count(),6);
  await screen(p,'projects-history');
  let inspected=0,shown=false;
  for(const project of page.projects){
    await p.locator('[data-project="'+project.id+'"]').click();
    const verified=project.tasks.filter(t=>page.archive[t.id].status==='succeeded').length;
    await waitText(p,'#project-options [aria-pressed=true] .project-score',verified+'/6');
    for(const task of project.tasks){
      await p.locator('[data-task="'+task.id+'"]').click();
      const saved=page.archive[task.id];
      await waitText(p,'#target-list [aria-pressed=true] .target-result',
        saved.recheck?'中断':saved.status==='succeeded'?'通过':'未通过');
      await p.click('#start-run');
      await waitText(p,'#run-context',saved.id);
      assert(await p.locator('#cancel-run').isHidden());
      assert(await p.locator('#confirm-dialog').isHidden());
      assert.equal(await p.locator('#result-download').getAttribute('href'),'/api/projects/runs/'+saved.id+'/download');
      const record=await (await p.request.get(url+'/api/projects/runs/'+saved.id)).json();
      assert.equal(record.case_id,task.id);assert.equal(record.status,saved.status);
      if(saved.observation){
        await waitText(p,'#run-result .observation',saved.observation);
        assert(!record.result.observation);
        if(task.id==='dateutil_relativedelta__fix')await screen(p,'projects-observation');
      }else assert.equal(await p.locator('#run-result .observation').count(),0);
      if(!shown&&record.status==='succeeded'){
        assert.deepEqual(JSON.parse((await download(p,'#result-download')).toString()),record);
        assert.equal((await download(p,'#patch-download')).toString(),record.result.patch_diff);
        await screen(p,'projects-verified');
        shown=true;
      }
      if(record.status==='failed')assert((await p.locator('#run-result .result-note').textContent()).length>8);
      if(saved.recheck){
        await waitText(p,'#run-state','中断');
        await p.click('#related-run');
        await waitText(p,'#run-context',saved.recheck);
        await waitText(p,'#run-context','补测');
        const extra=await (await p.request.get(url+'/api/projects/runs/'+saved.recheck+'/download')).json();
        assert.equal(extra.case_id,task.id);
        assert.notEqual(extra.id,record.id);
        assert.equal(await p.locator('#result-download').getAttribute('href'),'/api/projects/runs/'+extra.id+'/download');
        const end=extra.result.stages.at(-1);
        if(extra.status==='succeeded')await waitText(p,'#run-state','验证通过');
        if(end.exit_code===125 && !end.passed && !end.failed && !end.errors && !end.skipped){
          await waitText(p,'#run-state','中断');
          await waitText(p,'#run-result','容器未返回');
        }
        await p.click('#related-run');
        await waitText(p,'#run-context',saved.id);
      } else assert(await p.locator('#related-run').isHidden());
      await p.click('#run-view .dismiss');
      inspected++;
    }
  }
  assert(shown);assert.equal(inspected,30);assert.equal(posts,0);
  console.log('PASS read-only acceptance history, all 30 jobs, actual JSON/patch and zero writes');
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH,
                                      channel:process.env.CHROME_PATH?undefined:'chrome'});
  try {
    for(const check of [catalog,zip,localProjects,submission,acceptance]){
      const p=await browser.newPage();
      p.setDefaultTimeout(9000);
      const errors=[];
      p.on('pageerror',e=>errors.push(e.message));
      p.on('request',req=>{
        if(![...process.argv.slice(2),'blob:'].some(prefix=>req.url().startsWith(prefix)))errors.push(req.url());
      });
      await check(p);
      assert.deepEqual(errors,[]);
      await p.close();
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
