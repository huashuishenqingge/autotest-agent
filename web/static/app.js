'use strict';
const cases={
  age_threshold:{name:'成年年龄判断',icon:'user',color:'violet',
    about:'年满 18 岁即为成年人。原条件漏掉了刚满 18 岁的情况。'},
  take_first:{name:'列表前缀截取',icon:'list',color:'blue',
    about:'截取前 n 项时，原循环少取了一项。输入 [1, 2, 3] 和 2，应返回 [1, 2]。'},
  sum_inclusive:{name:'闭区间求和',icon:'sum',color:'orange',
    about:'从 1 累加到 n 时需要包含 n 本身。输入 3 应得到 6，原实现只加到了 2。'},
  'age_threshold-coverage-child':{name:'年龄判断 · 覆盖率反馈',icon:'git',color:'teal',
    about:'沿用父任务的修复和全部测试，再生成补充测试，检查是否仍有未执行的分支。'}
};
const labels={queued:'排队中',running:'运行中',succeeded:'验证通过',failed:'未通过',cancelled:'已取消',interrupted:'服务中断'};
const modes={demo:'模拟演示',real:'真实执行',evidence:'历史回放'};
const blurbs={demo:'使用模拟结果演练任务流程，不调用模型或容器。',real:'提交后将调用本机配置的模型和 Docker。同一时间执行一个任务。',evidence:'查看已保存的真实运行结果，追踪从测试生成到修复验证的全过程。'};
const pageSize=25;
let info, selected, shown, list=[], total=0, offset=0;
let generation=0, pollVersion=0, loading=false, lastRender='', busy=false;
let selectionVersion=0;
const pending=new Set();
const meta=id=>cases[id]||{name:id,icon:'file',color:'violet',about:''};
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
  const focusId=host.contains(document.activeElement)?document.activeElement.dataset.id:null;
  host.replaceChildren();
  for(const task of list){
    const c=meta(task.case_id);
    if(![task.case_id,task.id,c.name,labels[task.status]].join(' ').toLowerCase().includes(q))continue;
    const b=button('',()=>selectTask(task.id),'record');
    b.dataset.id=task.id;
    b.setAttribute('aria-pressed',String(task.id===selected));
    b.title=c.name+' · '+task.case_id+' · '+(labels[task.status]||'');
    const tile=node('span',undefined,'tile '+c.color);tile.append(icon(c.icon));
    const name=node('span',undefined,'record-name');
    name.append(node('strong',c.name),node('small',task.mode==='evidence'?task.case_id.replace('-coverage-child',' · feedback'):modes[task.mode]+' · '+task.id.slice(0,8)));
    const state=badge(task);state.classList.add('compact');
    state.setAttribute('aria-label',state.textContent); state.title=state.textContent;
    b.append(tile,name,state);host.append(b);
    if(task.id===focusId)b.focus({preventScroll:true});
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
function offerCases(){
  if(el('empty').querySelector('.case-options'))return;
  clearTask('开始一次测试与修复');
  if(!info.can_submit){el('empty').append(node('p','没有可展示的历史记录。'));return;}
  const options=node('div',undefined,'case-options');
  for(const id of info.cases){
    const c=meta(id),tile=node('span',undefined,'tile '+c.color);
    tile.append(icon(c.icon));
    const pick=button('',()=>{
      el('case').value=id;el('case').onchange();el('create-dialog').showModal();
    });
    pick.append(tile,node('strong',c.name),node('small',c.about),icon('arrow'));
    options.append(pick);
  }
  el('empty').append(node('p','选择一个边界案例，查看测试、修复与验证结果。'),options);
}
async function refresh(manual=false) {
  const version=++pollVersion;
  try {
    const data=await api('/api/tasks?limit='+pageSize+'&offset='+offset);
    if(version!==pollVersion)return;
    if(offset>0&&offset>=data.total){offset=Math.max(0,offset-pageSize);return refresh();}
    total=data.total;list=data.tasks;
    if(info.mode==='evidence')list.sort((a,b)=>{
      const order=Object.keys(cases);return order.indexOf(a.case_id)-order.indexOf(b.case_id);
    });
    paintList();
    el('network').textContent='本地服务在线';el('network').classList.add('online');
    if(!list.length){
      offerCases();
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
function changes(task,w) {
  const result=task.result||{}, host=el('change'), full=el('patch');
  const attempts=w.repair?.attempts||[];
  const patch=attempts.at(-1)?.patch_diff||result.diff;
  const c=meta(task.case_id);
  full.replaceChildren();
  if(result.diagnosis)full.append(node('p',result.diagnosis));
  if(result.diff)codeBlock(full,'模拟源码差异',result.diff,true);
  for(const a of attempts) {
    const title='第 '+a.attempt+' 次修复';
    full.append(node('h4',title));
    full.append(node('p',a.proposal?.diagnosis||a.proposal?.failure?.message||'没有保存诊断。'));
    if(a.patch_diff)codeBlock(full,'查看源码差异',a.patch_diff,true);
    if(a.rollback_ok!==null&&a.rollback_ok!==undefined)full.append(node('p',a.rollback_ok?'补丁已回滚':'回滚失败，请检查执行记录。'));
  }
  if(!full.childElementCount)full.append(node('p','本次任务没有修复补丁。','muted'));
  const heading=node('div',undefined,'line');
  heading.append(node('h3',patch?'修复对比':'任务说明'));
  host.replaceChildren(heading,node('p',c.about,'muted'));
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
  el('task-name').textContent=c.name;
  el('status').replaceChildren(badge(task));
  el('summary').textContent=task.case_id+'  /  '+task.id.slice(0,8);
  el('summary').title=task.id;
  el('copy-id').onclick=()=>copyValue(task.id);
  el('model').textContent=w.generation_completion?.model||modes[task.mode];
  pipeline(task,w);
  el('overview').querySelector('.analytics').hidden=!result.coverage?.baseline&&!w.coverage?.baseline&&!w.repair?.independent_validation&&!w.independent_validation;
  coverageView(result.coverage||w.coverage);
  validationView((w.repair?.independent_validation||w.independent_validation)?.run);
  changes(task,w);
  const tests=el('tests');tests.replaceChildren();
  el('test-guide').textContent=c.about;
  if(result.tests)codeBlock(tests,'模拟测试',result.tests,true);
  for(const f of w.generation?.files||[])codeBlock(tests,f.path,f.content,true);
  if(w.generation?.rationale)codeBlock(tests,'模型的生成理由',w.generation.rationale);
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
el('case').onchange=()=>{
  el('case-about').textContent=meta(el('case').value).about;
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
  }catch(error){el('create-note').textContent=error.message;}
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
    el('new-task').hidden=!info.can_submit;el('submit').disabled=!info.can_submit;
    el('case').replaceChildren();
    for(const id of info.cases)el('case').append(new Option(meta(id).name+' · '+id,id));
    el('case').onchange();
    el('create-note').textContent=blurbs[info.mode];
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
