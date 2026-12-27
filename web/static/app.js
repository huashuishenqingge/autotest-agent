'use strict';
const catalog=new Map(), suites=new Map();
// Retain search by the original three titles and support services without case_catalog.
const originalTitles={age_threshold:'成年年龄判断',take_first:'列表前缀截取',sum_inclusive:'闭区间求和'};
const caseIcons={age_threshold:'user',take_first:'list',sum_inclusive:'sum',
  pilot_null_type:'file',null_preserve_falsy:'box',null_strict_count:'code',
  pilot_exception:'bug',exception_propagate:'git',exception_translate:'stack'};
const suiteColors={boundary:'violet',null_type:'blue',exception_handling:'orange'};
const labels={queued:'排队中',running:'运行中',succeeded:'验证通过',failed:'未通过',cancelled:'已取消',interrupted:'服务中断'};
const modes={demo:'模拟演示',real:'真实执行',evidence:'历史回放'};
const blurbs={demo:'通过预设测试和补丁演示修复过程，不调用模型或容器。',real:'提交后将调用本机配置的模型和 Docker，可能产生费用。任务逐个执行。',evidence:'只读查看已保存的真实运行结果。覆盖率反馈子任务单独列出，不计入独立案例。'};
const pageSize=25;
let info, selected, shown, activeSuite, list=[], total=0, offset=0;
let generation=0, pollVersion=0, loading=false, lastRender='', busy=false;
let selectionVersion=0;
const pending=new Set();
function meta(id) {
  if(catalog.has(id))return catalog.get(id);
  const parent=catalog.get(id?.replace(/-coverage-child$/,''));
  if(parent)return {name:parent.name+' · 覆盖率反馈',suite:parent.suite,category:parent.category,
    icon:'git',color:'teal',about:'沿用父任务的修复和全部测试，再生成补充测试，检查是否仍有未执行的分支。'};
  return {name:originalTitles[id]||id,icon:'file',color:'violet',about:''};
}
const active=t=>['running','queued'].includes(t?.status);
const message=text=>{el('message').textContent=text;};
async function api(path,body) {
  const options=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Task-Token':info.token},body:JSON.stringify(body)};
  const response=await fetch(path,options);
  const data=await response.json();
  if(!response.ok){
    if(response.status===403&&body!==undefined)throw new Error('服务可能已重启，请刷新任务并核对当前模式后再操作。');
    throw new Error(data.error||'请求失败');
  }
  return data;
}
function badge(task) {
  const status=task.cancel&&active(task)?'cancelling':task.status;
  const text=status==='cancelling'?'取消中':task.mode==='demo'&&status==='succeeded'?'模拟完成':labels[status]||status;
  const b=tag(text,status==='succeeded'?'teal':status==='failed'?'red':active(task)?'blue':'neutral');
  b.prepend(icon(status==='succeeded'?'pass':status==='failed'?'close':'clock'));
  return b;
}
function paintList(force=false) {
  const q=el('search').value.trim().toLowerCase();
  const key=JSON.stringify([q,list,total,offset,selected]);
  if(!force&&lastRender===key)return;
  lastRender=key;
  el('total').textContent=total;
  const host=el('tasks');
  const previous=host.querySelector('[aria-pressed=true]')?.dataset.id;
  const focusId=host.contains(document.activeElement)?document.activeElement.dataset.id:null;
  host.replaceChildren();
  for(const task of list){
    const c=meta(task.case_id);
    if(![task.case_id,task.id,c.name,c.category,c.function,originalTitles[task.case_id],labels[task.status]]
      .join(' ').toLowerCase().includes(q))continue;
    const b=button('',()=>selectTask(task.id),'record');
    b.dataset.id=task.id;
    b.setAttribute('aria-pressed',String(task.id===selected));
    const tile=node('span',undefined,'tile '+c.color);tile.append(icon(c.icon));
    const name=node('span',undefined,'record-name');
    const subtitle=task.mode==='evidence'?(c.category||task.case_id):[c.category,modes[task.mode],task.id.slice(0,8)].filter(Boolean).join(' · ');
    name.append(node('strong',c.name),node('small',subtitle));
    const state=badge(task);state.classList.add('compact');
    b.title=c.name+' · '+task.case_id+' · '+state.textContent;
    state.setAttribute('aria-label',state.textContent); state.title=state.textContent;
    b.append(tile,name,state);host.append(b);
    if(task.id===focusId)b.focus({preventScroll:true});
  }
  const current=host.querySelector('[aria-pressed=true]');
  if(current&&previous!==selected){
    // Reveal a direct selection inside the scrolling rail, without moving the page.
    const row=current.getBoundingClientRect(),box=host.getBoundingClientRect();
    if(row.left<box.left||row.right>box.right)host.scrollLeft+=row.left-box.left;
    if(row.top<box.top||row.bottom>box.bottom)host.scrollTop+=row.top-box.top;
  }
  if(!host.children.length)host.append(node('p',q?'当前页没有匹配的任务':'还没有任务','muted'));
  const pager=el('pagination');pager.hidden=total<=pageSize;pager.replaceChildren();
  for(const [name,disabled,to] of [['上一页',offset===0,offset-pageSize],['下一页',offset+pageSize>=total,offset+pageSize]]){
    const b=button(name,()=>{selectionVersion++;offset=to;el('search').value='';clearTask('正在载入任务…');refresh();});
    b.disabled=disabled;pager.append(b);
  }
}
function clearTask(text,id=null) {
  generation++;selected=id;shown=null;loading=false;
  for(const b of el('case-options').children)b.removeAttribute('aria-current');
  el('task-body').hidden=true;el('cancel').disabled=true;el('cancel').hidden=true;
  el('download').hidden=true;el('download').removeAttribute('href');
  el('empty').hidden=false;el('empty').replaceChildren(node('h3',text));
  el('summary').textContent='';
}
function syncControls() {
  const ready=shown && shown.id===selected && !loading;
  const cancellable=ready && info.can_submit && shown.mode!=='evidence' && active(shown);
  el('cancel').disabled=!cancellable||!!shown?.cancel||pending.has(selected);
  el('cancel').hidden=!cancellable;
  el('cancel').textContent=pending.has(selected)||shown?.cancel?'正在取消…':'取消任务';
  el('download').hidden=!ready;
  if (ready)el('download').href='/api/tasks/'+shown.id+'/download';
  else el('download').removeAttribute('href');
}
async function selectTask(id,automatic=false) {
  if(!automatic)selectionVersion++;
  if(!automatic || selected!==id) {
    clearTask('正在读取详情…',id);
    activateTab(el('tabs'),'overview');
    paintList();
  }
  const version=++generation;
  loading=true;syncControls();if(!automatic)message('');
  try {
    const task=await api('/api/tasks/'+id);
    if(version!==generation)return;
    if(task.id!==id)throw new Error('任务标识不一致，已停止本次操作。');
    if(!shown||task.updated>=shown.updated)render(task);
  } catch(error) {
    if(version!==generation)return;
    clearTask('任务详情暂不可用',id);
    el('empty').append(node('p',error.message),button('重新加载',()=>selectTask(id),'btn'));
  } finally {
    if(version===generation){loading=false;syncControls();}
  }
}
async function cancelTask() {
  const id=shown?.id;
  if(!id||selected!==id||el('cancel').disabled||!active(shown)||pending.has(id))return;
  const version=generation;
  pending.add(id);syncControls();
  try {
    const result=await api('/api/tasks/'+id+'/cancel',{});
    if(version!==generation||selected!==id||result.id!==id)return;
    render(result);
    message(result.status==='cancelled'?'任务已取消。':active(result)?'已请求取消，当前执行阶段结束后生效。':'任务已结束。');
  } catch(e) {if(version===generation)message(e.message);}
  finally {pending.delete(id);syncControls();refresh();}
}
function casePreview(c) {
  if(!c.example)return node('p',c.about,'muted');
  const preview=node('dl',undefined,'case-preview');
  for(const [label,text] of [['示例输入',c.example],['修复前',c.observed],['预期结果',c.expected]]){
    preview.append(node('dt',label),node('dd',text));
  }
  return preview;
}
function chooseCase(c) {
  if(info.can_submit){
    setFormCases(c.suite,c.case_id);
    el('create-dialog').showModal();
    return;
  }
  // Opening an archived example must never enqueue a new task.
  const taskId=c.task_id||list.find(t=>t.mode==='evidence'&&t.case_id===c.case_id)?.id;
  if(!taskId){message('没有找到该案例的历史记录。');return;}
  el('search').value='';
  selectTask(taskId);
}
function previewCase(c) {
  const host=el('empty').querySelector('.case-intro');
  if(!host||host.dataset.caseId===c.case_id)return;
  host.dataset.caseId=c.case_id;
  const heading=node('div',undefined,'line');
  heading.append(node('h2',c.name),tag('案例预览',c.color));
  const action=button('使用此案例',()=>chooseCase(c),'plain push');
  action.append(icon('arrow'));heading.append(action);
  host.replaceChildren(heading,casePreview(c));
  if(c.guide){
    for(const [label,text] of [['测试要点',c.guide.testing],['修复要点',c.guide.repair]]){
      const line=node('p');
      line.append(node('strong',label),document.createTextNode(text));
      host.append(line);
    }
  }
}
function showSuite(suite) {
  if(!suites.has(suite)||suite===activeSuite)return;
  activeSuite=suite;
  for(const b of el('suite-options').children)b.setAttribute('aria-pressed',String(b.dataset.suite===suite));
  const options=el('case-options');
  options.replaceChildren();
  for(const c of suites.get(suite)){
    const tile=node('span',undefined,'tile '+c.color),pick=button('',()=>chooseCase(c));
    tile.append(icon(c.icon));
    pick.dataset.caseId=c.case_id;
    pick.onpointerenter=pick.onfocus=()=>previewCase(c);
    pick.append(tile,node('strong',c.name),node('small',c.function||c.case_id),icon('arrow'));
    if(shown?.mode==='evidence'&&shown.case_id===c.case_id)pick.setAttribute('aria-current','true');
    options.append(pick);
  }
  previewCase(suites.get(suite)[0]);
}
function initCatalog() {
  catalog.clear();suites.clear();activeSuite=null;
  el('suite').replaceChildren();el('suite-options').replaceChildren();
  for(const id of info.cases){
    const entry=info.case_catalog?.find(c=>c.case_id===id);
    const suite=entry?.suite||'boundary',category=entry?.category||'边界条件';
    const c={...entry,case_id:id,suite,category,name:entry?.title||originalTitles[id]||id,
      icon:caseIcons[id]||'file',color:suiteColors[suite]||'violet'};
    catalog.set(id,c);
    if(!suites.has(suite)){
      suites.set(suite,[]);
      el('suite').append(new Option(category,suite));
      const b=button(category,()=>showSuite(suite));
      b.dataset.suite=suite;b.setAttribute('aria-controls','case-options');
      el('suite-options').append(b);
    }
    suites.get(suite).push(c);
  }
  el('catalog').hidden=!catalog.size;
  el('case-count').textContent=suites.size+' 类 · '+catalog.size+' 例';
  el('catalog-hint').textContent=info.can_submit?'选择案例，预览后提交':'选择案例，查看历史修复';
  showSuite(el('suite').value);
}
function emptyState(){
  if(el('empty').querySelector('.case-intro'))return;
  clearTask(info.can_submit?'选择一个案例开始修复':'没有可展示的历史记录');
  if(!info.can_submit||!activeSuite)return;
  el('empty').replaceChildren(node('section',undefined,'case-intro'));
  previewCase(suites.get(activeSuite)[0]);
}
async function refresh(manual=false) {
  const version=++pollVersion;
  try {
    const data=await api('/api/tasks?limit='+pageSize+'&offset='+offset);
    if(version!==pollVersion)return;
    if(offset>0&&offset>=data.total){offset=Math.max(0,offset-pageSize);return refresh();}
    total=data.total;list=data.tasks;
    if(info.mode==='evidence')list.sort((a,b)=>{
      const rank=id=>catalog.has(id)?info.cases.indexOf(id):info.cases.length;
      return rank(a.case_id)-rank(b.case_id);
    });
    paintList();
    el('network').textContent='本地服务在线';el('network').classList.add('online');
    if(!list.length){
      emptyState();
    } else if(!selected) {
      selectTask(list[0].id,true);
    } else if(!loading&&!pending.has(selected)){
      const current=list.find(t=>t.id===selected);
      if(manual || shown && (current?current.updated>shown.updated:active(shown)))selectTask(selected,true);
    }
  } catch(error) {
    if(version!==pollVersion)return;
    el('network').textContent='服务未连接';el('network').classList.remove('online');
    message('任务列表加载失败，请刷新重试。'+error.message);
  }
}
function pipeline(task,w) {
  const host=el('pipeline');host.replaceChildren();host.hidden=!w?.events?.length;
  if(host.hidden)return;
  const final=w.repair?.independent_validation||w.independent_validation;
  const steps=[['解析仓库',w.events.some(e=>e.phase==='parsed')],['生成测试',w.generation?.files?.length],
    ['执行测试',!!w.full_before?.run],...(w.parent_task_id?[['覆盖率反馈',!!w.coverage?.['full-before']]]:[['修复源码',w.repair?.attempts?.some(a=>a.patch_diff)]]),
    ['独立验证',w.status==='verified'&&final?.run?.exit_code===0]];
  for (const [name,done] of steps) {
    const item=node('div',name,done?'done':'');
    const mark=node('span',done?'':String(host.children.length+1));if(done)mark.append(icon('check'));
    item.prepend(mark);host.append(item);
  }
}
function coverageView(data) {
  const host=el('coverage');host.replaceChildren(node('h3','测试覆盖率'));
  if(!data?.baseline){host.append(node('p','暂无覆盖率记录。','muted'));return;}
  const final=data['repaired-visible']||data['full-before'];
  const stages=[['baseline','原有基线'],['full-before','生成测试后'],['repaired-visible','修复后']].filter(([k])=>data[k]);
  const table=node('table'),head=node('tr');
  ['执行阶段','行覆盖率','分支覆盖率'].forEach(s=>head.append(node('th',s)));table.append(head);
  const pct=v=>v?.total>0?v.covered/v.total*100:null;
  const value=v=>pct(v)===null?'N/A':Number(pct(v).toFixed(1))+'%';
  for(const [k,label] of stages) {
    const tr=node('tr');tr.append(node('td',label));
    for(const v of [data[k].lines,data[k].branches])tr.append(node('td',pct(v)===null?'N/A':v.covered+'/'+v.total+' · '+value(v)));
    table.append(tr);
  }
  for(const [key,name] of [['lines','行覆盖率'],['branches','分支覆盖率']]) {
    const a=data.baseline[key],b=final?.[key];
    const line=node('div',undefined,'rate');
    line.append(node('span',name),node('span',value(a),'before'),icon('arrow'),node('b',value(b)));
    const comparable=pct(a)!==null&&pct(b)!==null&&a.total===b.total;
    const delta=comparable?Number((pct(b)-pct(a)).toFixed(1)):null;
    const change=node('span',delta===null?'不可比':delta===0?'持平':(delta>0?'+':'')+delta+' pp','delta');
    change.title=delta===null?'缺少数据或统计分母不同':'相对基线的百分点变化';
    line.append(change);
    const bar=node('div',undefined,'meter');
    for(const [v,cls] of [[b,'after'],[a,'initial']]){
      if(pct(v)===null)continue;
      const fill=node('i',undefined,cls);fill.style.width=pct(v)+'%';bar.append(fill);
    }
    host.append(line,bar);
  }
  const detail=node('details',undefined,'table-detail');detail.append(node('summary','各阶段明细'),table);
  host.append(detail);
}
function validationView(run) {
  const host=el('validation');host.replaceChildren(node('h3','独立验证'));
  if(!run){host.append(node('p','当前记录没有独立验证数据。','muted'));return;}
  const rows=[['通过',run.passed,'ok'],['失败',run.failed,'bad'],['错误',run.errors,'warn'],['跳过',run.skipped,'skip']];
  const total=rows.reduce((a,b)=>a+b[1],0);
  const viz=node('div',undefined,'verdict'),ring=node('div',undefined,'ring'),key=node('div',undefined,'legend');
  const inner=node('div');inner.append(node('strong',total),node('small','测试总数'));ring.append(inner);
  let last=0;
  const colors=[];
  for(const [label,count,color] of rows) {
    const end=total?last+100*count/total:0;
    colors.push('var(--'+color+') '+last+'% '+end+'%');last=end;
    const entry=node('div',undefined,color);
    entry.append(node('i'),node('span',label),node('b',count));key.append(entry);
  }
  if(total)ring.style.background='conic-gradient('+colors.join(',')+')';
  viz.append(ring,key);host.append(viz);
}
function guide(host,label,text) {
  host.replaceChildren();
  if(!text)return;
  const p=node('p',undefined,'case-guide');
  p.append(node('strong',label),document.createTextNode(text));
  host.append(p);
}
function changes(task,w) {
  const result=task.result||{}, host=el('change'), full=el('patch');
  const attempts=w.repair?.attempts||[];
  const patch=attempts.at(-1)?.patch_diff||result.diff;
  const c=meta(task.case_id);
  full.replaceChildren();
  guide(el('patch-guide'),'修复要点',c.guide?.repair);
  if(result.diagnosis&&(!c.guide||!result.diagnosis.includes(c.guide.repair)))full.append(node('p',result.diagnosis));
  if(result.diff)codeBlock(full,'模拟源码差异',result.diff,true);
  for(const a of attempts) {
    const title='第 '+a.attempt+' 次修复';
    full.append(node('h4',title+(a.completion?.model?' · '+a.completion.model:'')));
    if(a.proposal?.diagnosis)codeBlock(full,'模型的修复诊断',a.proposal.diagnosis,true);
    else full.append(node('p',a.proposal?.failure?.message||'没有保存诊断。'));
    if(a.model_candidate)codeBlock(full,'模型修复回复 · 解析后的 JSON',JSON.stringify(a.model_candidate,null,2));
    if(a.patch_diff)codeBlock(full,'查看源码差异',a.patch_diff,true);
    if(a.rollback_ok!==null&&a.rollback_ok!==undefined)full.append(node('p',a.rollback_ok?'补丁已回滚':'回滚失败，请检查执行记录。'));
  }
  if(!full.childElementCount)full.append(node('p','本次任务没有修复补丁。','muted'));
  const heading=node('div',undefined,'line');
  heading.append(node('h3',patch?'修复对比':'任务说明'));
  host.replaceChildren(heading,casePreview(c));
  if(task.mode==='demo')host.append(node('p','模拟演示使用预设内容，未执行测试或独立验证。','muted'));
  if(task.mode==='real'&&active(task)){
    const note=task.status==='queued'?'任务已进入队列。轮到该任务时才会调用模型。'
      :'任务正在执行，结束后会自动显示模型回复、程序日志和验证结果。';
    host.append(node('p',task.cancel?'正在等待当前步骤结束，随后停止执行。':note,'muted'));
  }
  const before=w.full_before?.run, after=attempts.at(-1)?.visible_run?.run;
  if(before&&after&&w.status==='verified'){
    host.append(node('p','修复前有 '+before.failed+' 项测试失败。修复后通过 '+after.passed+' 项可见测试，独立验证还会加入保留测试。','muted'));
  }
  if(!patch)return;
  const more=button('完整补丁',()=>el('tab-patch-panel').click(),'plain push');
  more.append(icon('next'));heading.append(more);
  const lines=patch.replace(/\r+/g,'').split('\n');
  const diff=lines.filter(l=>/^[-+]/.test(l)&&!/^(---|\+\+\+)/.test(l));
  const keyLines=diff.filter(l=>!diff.includes((l[0]==='-'?'+':'-')+l.slice(1)));
  const code=node('pre',undefined,'diff');
  diffView(code,(keyLines.length?keyLines:diff).slice(0,6).join('\n'));
  host.append(code);
  if(task.status!=='succeeded')host.append(node('p','此处展示最后一次提案，任务尚未成功。'));
}
function feedbackView(task,w) {
  const host=el('feedback'), child=task.result?.feedback_child;
  host.replaceChildren();
  if(!child&&!w.parent_task_id){host.hidden=true;return;}
  host.hidden=false;
  const id=child?.task_id||w.parent_task_id;
  const description=child?'反馈子任务 · '+(child.status==='verified'?'验证通过':'查看执行情况'):'继承父任务的修复源码和生成测试';
  const link=button(description,()=>{
    if (task.mode==='evidence'&&id)selectTask(id);
    else el('tab-log-panel').click();
  },'plain');
  link.prepend(icon('git'));link.append(icon('arrow'));host.append(link);
  if(id)host.append(node('small',id,'muted'));
  if(child)codeBlock(el('logs'),'反馈子任务详情',JSON.stringify(child,null,2));
}
function render(task) {
  const w=task.result?.workflow||{},result=task.result||{},c=meta(task.case_id);
  if(!shown)showSuite(c.suite);
  if(task.mode==='evidence'){
    for(const b of el('case-options').children){
      if(b.dataset.caseId===task.case_id)b.setAttribute('aria-current','true');
    }
  }
  el('task-name').textContent=c.name;
  el('task-category').hidden=!c.category;
  el('task-category').textContent=c.category||'';
  el('task-category').className='tag '+c.color;
  el('status').replaceChildren(badge(task));
  el('summary').textContent=task.case_id+'  /  '+task.id.slice(0,8);
  el('summary').title=task.id;
  el('copy-id').onclick=()=>copyValue(task.id);
  el('model').textContent=[modes[task.mode],w.generation_completion?.model].filter(Boolean).join(' · ');
  pipeline(task,w);
  el('overview').querySelector('.analytics').hidden=!result.coverage?.baseline&&!w.coverage?.baseline&&!w.repair?.independent_validation&&!w.independent_validation;
  coverageView(result.coverage||w.coverage);
  validationView((w.repair?.independent_validation||w.independent_validation)?.run);
  changes(task,w);
  const tests=el('tests');tests.replaceChildren();
  guide(el('test-guide'),'测试要点',c.guide?.testing||c.about);
  if(result.tests)codeBlock(tests,'模拟测试',result.tests,true);
  if(w.generation?.rationale)codeBlock(tests,'模型的生成理由',w.generation.rationale);
  if(w.generation_candidate)codeBlock(tests,'模型生成回复 · 解析后的 JSON',JSON.stringify(w.generation_candidate,null,2));
  else if(w.generation?.files?.length)tests.append(node('p','当前记录保留了生成提案，未单独保存模型生成回复。','muted'));
  for(const f of w.generation?.files||[])codeBlock(tests,f.path,f.content,true);
  if(!tests.childElementCount)tests.append(node('p','暂无生成测试。'));
  const logs=el('logs');logs.replaceChildren();
  if(result.logs?.length)logs.append(node('pre',result.logs.join('\n')));
  if(w.events)codeBlock(logs,'程序状态流转',JSON.stringify(w.events,null,2));
  if(!logs.childElementCount)logs.append(node('p',result.error||labels[task.status]));
  if(task.status==='failed')el('change').prepend(node('p',result.error||w.generation?.failure?.message||'执行未通过，请查看日志。','notice'));
  feedbackView(task,w);
  el('raw').textContent=JSON.stringify(task,null,2);
  el('empty').hidden=true;
  el('task-body').hidden=false;
  shown=task;
  syncControls();
}
el('cancel').onclick=cancelTask;
el('search').oninput=()=>paintList();
el('refresh').onclick=async()=>{
  el('refresh').disabled=true;
  try {
    message('');
    if(!info){await start();return;}
    const latest=await api('/api/info');
    if(latest.token!==info.token||latest.mode!==info.mode){
      location.reload();
      return;
    }
    await refresh(true);
  }catch(error){message('刷新失败。'+error.message);}
  finally {el('refresh').disabled=false;}
};
function setFormCases(suite,id) {
  el('suite').value=suite;
  el('case').replaceChildren();
  for(const c of suites.get(suite)||[]){
    el('case').append(new Option(c.name+' · '+(c.function||c.case_id),c.case_id));
  }
  if(id)el('case').value=id;
  el('case').onchange();
}
el('new-task').onclick=()=>{
  setFormCases(activeSuite);
  el('create-dialog').showModal();
};
el('suite').onchange=()=>setFormCases(el('suite').value);
el('case').onchange=()=>{
  el('case-about').replaceChildren(casePreview(meta(el('case').value)));
  el('create-note').textContent=blurbs[info.mode];
};
el('create').onsubmit=async e=>{
  e.preventDefault();if(busy||!info.can_submit)return;
  busy=true;el('submit').disabled=true;
  const current=selectionVersion;
  try {
    const task=await api('/api/tasks',{case_id:el('case').value});
    el('create-dialog').close();
    if(current===selectionVersion) {
      offset=0;el('search').value='';
      clearTask('正在载入…',task.id);loading=false;
      activateTab(el('tabs'),'overview');
      render(task);
    }
    message(meta(task.case_id).name+'已提交，任务 ID '+task.id.slice(0,8)+'。');
    await refresh();
  }catch(error){el('create-note').textContent=error.message+' '+blurbs[info.mode];}
  finally{el('submit').disabled=false;busy=false;}
};
async function start(){
  try {
    const settings=await api('/api/info');
    if(settings.schema!==1)throw new Error('服务接口版本不兼容');
    info=settings;
    el('mode').textContent=blurbs[info.mode];
    el('mode-tag').hidden=false;el('mode-tag').textContent=modes[info.mode];
    el('mode-tag').prepend(icon(info.mode==='evidence'?'eye':'play'));
    initCatalog();
    el('new-task').hidden=!info.can_submit||!catalog.size;
    el('submit').disabled=!info.can_submit||!catalog.size;
    if(info.can_submit)el('submit').replaceChildren(icon('play'),info.mode==='demo'?'开始模拟演示':'提交真实任务');
    await refresh();
    if(info.can_submit){
      const poll=async()=>{
        if(!document.hidden)await refresh();
        setTimeout(poll,1500);
      };
      setTimeout(poll,1500);
    }
  }catch(e){
    message(e.message);el('mode').textContent='暂时无法连接任务服务。';
    el('network').textContent='服务未连接';clearTask('请刷新重试');
  }
}
setupTabs('tabs');
start();
