'use strict';
// Bind live controls only after the local server explicitly advertises project runs.
function initRuns(projects, selected, archive) {
  const route='/api/projects/runs', limit=6;
  const targets=new Map(projects.flatMap(p=>p.tasks.map(t=>[t.id,{project:p,task:t}])));
  const stateNames={queued:'排队中',running:'运行中',cancelled:'已取消',interrupted:'已中断',
                    succeeded:'验证通过',failed:'未通过'};
  const colors={queued:'neutral',running:'violet',cancelled:'neutral',interrupted:'orange',
                succeeded:'teal',failed:'red'};
  const pending=job=>job.status==='queued'||job.status==='running';
  function displayStatus(job) {
    const record=archive?.[job.case_id];
    if(job.execution_interrupted || (record?.recheck && record.id===job.id))return 'interrupted';
    if(job.status==='failed' && job.result?.stages?.some(emptyExecution))return 'interrupted';
    return job.status;
  }
  const label=job=>pending(job)&&job.cancel?'正在取消':stateNames[displayStatus(job)]||job.status;
  const view=el('run-view'),confirm=el('confirm-dialog');
  let offset=0, listVersion=0, detailVersion=0, historyTimer, detailTimer, active='', intent, sending=false;
  const keyFor=task=>'p08d6-intent-'+task.id;
  const remembered=new Map();
  function savedRequest(task) {
    try{return sessionStorage.getItem(keyFor(task))||remembered.get(task.id);}
    catch{return remembered.get(task.id);}
  }
  function remember(task,value) {
    if(value)remembered.set(task.id,value);else remembered.delete(task.id);
    try{
      if(value)sessionStorage.setItem(keyFor(task),value);
      else sessionStorage.removeItem(keyFor(task));
    }catch{}
  }

  el('run-history').hidden=false;el('start-run').disabled=false;
  if(archive){
    const count=Object.values(archive).filter(j=>j.status==='succeeded').length;
    el('history-title').textContent='本轮验收记录';
    const rechecks=Object.values(archive).filter(j=>j.recheck).length;
    el('history-about').textContent='首次单轮运行中，'+count+' 个任务通过独立验证。'+
      (rechecks?rechecks+' 个任务中断，可在对应详情中查看单独补测。':'')+'结果只读，未并入原 360 条实验。';
    el('start-run').replaceChildren(icon('eye'),'查看本次记录');
  }
  el('start-run').onclick=()=>{
    const {project,task}=selected();
    if(archive){openJob(archive[task.id].id);return;}
    const previous=savedRequest(task);
    intent={project_id:project.id,task_id:task.id,request_id:previous||crypto.randomUUID().replaceAll('-','')};
    el('confirm-target').textContent=projectNames[project.id]+' '+project.tag+' · '+task.qualified_name;
    el('confirm-run').disabled=false;
    el('confirm-run').textContent=previous?'查找或提交原任务':'确认并提交';
    el('submit-error').textContent=previous?'上次提交尚未确认。继续使用原编号，避免重复运行。':'';
    confirm.showModal();
  };
  el('confirm-run').onclick=async()=>{
    if(sending||archive||!intent)return;
    sending=true;
    const submission=intent, task=targets.get(submission.task_id).task;
    remember(task,submission.request_id);
    el('submit-error').textContent='';el('confirm-run').disabled=true;
    el('start-run').disabled=true;el('confirm-run').textContent='正在提交…';
    try{
      const job=await request(route,submission,AbortSignal.timeout(15000));
      remember(task,null);
      offset=0;refresh();
      if(confirm.open){confirm.close();openJob(job.id);}
      else el('message').textContent='任务已提交，可在单次运行记录中查看。';
    }catch(error){
      const message=error.status&&error.status<500?reportError(error):
          '暂时无法确认提交结果。请重试，系统将使用原编号查找任务。';
      el('submit-error').textContent=message;
      if(!confirm.open)el('message').textContent=message;
      el('confirm-run').disabled=false;
      el('confirm-run').textContent='使用原编号重试';
    }finally{sending=false;el('start-run').disabled=false;}
  };
  function drawRow(job) {
    const target=targets.get(job.case_id);
    const b=button(undefined,()=>openJob(job.id));
    const time=node('time',new Date(job.created*1000).toLocaleString('zh-CN',{hour12:false}));
    time.dateTime=new Date(job.created*1000).toISOString();
    b.append(node('strong',target?projectNames[target.project.id]:'未知项目'),
             node('code',target?.task.qualified_name||job.case_id),tag(label(job),colors[displayStatus(job)]),time,icon('next'));
    b.dataset.run=job.id;
    return b;
  }
  let lastList='';
  async function refresh(){
    const turn=++listVersion;
    clearTimeout(historyTimer);
    try{
      const data=await request(route+'?limit='+limit+'&offset='+offset);
      if(turn!==listVersion)return;
      if(!data.tasks.length&&offset){offset=0;return refresh();}
      el('history-count').textContent=data.total;
      el('history-note').className='muted';
      el('history-note').textContent=data.total?'':'还没有单次记录。提交任务后，可以在这里查看进度和下载结果。';
      const signature=JSON.stringify(data.tasks);
      if(signature!==lastList){
        lastList=signature;
        const focus=document.activeElement?.dataset?.run;
        el('history-list').replaceChildren(...data.tasks.map(drawRow));
        if(focus)el('history-list').querySelector('[data-run="'+focus+'"]')?.focus({preventScroll:true});
      }
      el('history-pager').hidden=data.total<=limit;
      el('history-page').textContent=(Math.floor(offset/limit)+1)+' / '+Math.ceil(data.total/limit);
      el('history-prev').disabled=offset===0;
      el('history-next').disabled=offset+limit>=data.total;
      if(data.tasks.some(pending))historyTimer=setTimeout(refresh,2200);
    }catch(error){
      if(turn!==listVersion)return;
      el('history-note').className='error';el('history-note').textContent=reportError(error);
    }
  }
  el('history-prev').onclick=()=>{offset=Math.max(0,offset-limit);refresh();};
  el('history-next').onclick=()=>{offset+=limit;refresh();};
  el('history-refresh').onclick=()=>refresh();
  function openJob(id) {
    active=id;
    if(!view.open)view.showModal();
    view.scrollTop=0;
    el('run-title').textContent='运行详情';
    el('run-state').textContent='正在读取…';el('run-state').className='tag neutral';
    el('run-context').textContent='';el('run-result').replaceChildren();
    el('view-error').textContent='';
    for(const k of ['result-download','patch-download','cancel-run','related-run'])el(k).hidden=true;
    loadJob(id);
  }
  async function loadJob(id,cancel=false){
    const turn=++detailVersion;
    clearTimeout(detailTimer);
    try{
      const job=await request(route+'/'+id+(cancel?'/cancel':''),cancel?{}:undefined);
      if(!view.open||turn!==detailVersion||id!==active)return;
      el('view-error').textContent='';
      const target=targets.get(job.case_id);
      el('run-title').textContent=target?projectNames[target.project.id]+' · '+target.task.title:'运行详情';
      const record=archive?.[job.case_id], extra=record?.recheck===job.id;
      const origin=archive?(extra?'独立补测 · 不计入首次结果 · ':'首次验收回放 · '):'';
      el('run-context').textContent=origin+(target?target.task.qualified_name+' · ':'')+'任务 '+job.id;
      if(record?.recheck){
        el('related-run').hidden=false;
        el('related-run').textContent=extra?'返回首次中断记录':'查看单独补测';
        el('related-run').onclick=()=>openJob(extra?record.id:record.recheck);
      }
      el('run-state').textContent=label(job);el('run-state').className='tag '+colors[displayStatus(job)];
      el('cancel-run').hidden=!!archive||!pending(job);el('cancel-run').disabled=!!archive||!!job.cancel;
      const result=el('run-result');
      result.replaceChildren();
      if(pending(job)){
        const stage=job.result?.stage;
        const activity=liveStages[stage]||'正在准备项目测试';
        const text=job.cancel?'正在等待当前步骤结束，取消后不会继续下一步。':
          job.status==='queued'?'前面的任务完成后将依次运行。':activity+'。关闭详情后任务会继续运行。';
        result.append(node('p',text,'result-note'));
        detailTimer=setTimeout(()=>loadJob(id),2000);
      }else{
        el('result-download').href=route+'/'+id+'/download';el('result-download').hidden=false;
        renderRun(result,job,!extra && record?.observation);
      }
      if(cancel||!pending(job))refresh();
    }catch(error){
      if(!view.open||turn!==detailVersion)return;
      el('view-error').textContent=reportError(error)+' 正在重新查询。';
      if(cancel)el('cancel-run').disabled=false;
      detailTimer=setTimeout(()=>loadJob(id),3500);
    }
  }
  el('cancel-run').onclick=()=>{el('cancel-run').disabled=true;loadJob(active,true);};
  view.addEventListener('close',()=>{if(!view.open){
    detailVersion++;clearTimeout(detailTimer);active='';el('patch-download').onclick=null;refresh();
  }});
  refresh();
}

const liveStages={baseline:'正在运行注入版的原测试','reference-baseline':'正在检查参考版原测试',
  generate:'模型正在生成测试','reference-1':'正在用参考版核对新测试','round-1':'正在运行修复前的完整测试',
  'generated-only':'正在单独检查模型生成的测试',reproduce:'正在确认失败能否重复出现',
  repair:'模型正在根据失败证据提出补丁',visible:'正在应用补丁并运行可见测试',
  'post-patch':'正在复核补丁并检查独立验证条件',regression:'正在复查原测试和补丁回滚情况'};
const stageNames={baseline:'注入版原测试','reference-baseline':'参考版原测试','reference-1':'参考版检查新测试',
  'round-1':'修复前完整测试','generated-only':'只运行新测试','repair-baseline':'修复前复查原测试',
  initial:'确认初次失败',reproduction:'再次复现',visible:'修复后可见测试','repaired-visible':'修复后可见测试',
  regression:'修复后原测试','after-rollback':'回滚后复查',independent:'独立验证'};
const outcomes={
  verified:'已通过独立验证。补丁是否完全符合需求还需人工复核。',
  cancelled:'任务已取消。下方仅保留取消时已经取得的结果。',
  interrupted:'服务关闭或重启，未完成的运行已中断，不会自动重试。',
  not_detected:'生成的测试在注入版上也通过了，未能检出目标缺陷。没有进入修复。',
  invalid_test_oracle:'新测试在参考版上未通过，无法用来判定缺陷。没有进入修复。',
  generation_failed:'没有得到符合约定的测试提案。请核对模型可用性和输出格式。',
  context_budget:'目标资料超出模型输入上限，本次未完成生成。',
  baseline_environment:'注入版的原测试或执行环境未满足前置条件。',
  reference_environment:'参考版本未能通过原测试，请先检查运行环境。',
  generation_execution_failed:'运行新测试遇到收集、环境或执行错误，未取得可用于修复的断言。',
  generated_execution_failed:'单独运行新测试未产生可用于修复的断言。',
  full_suite_not_repairable:'完整测试未得到满足修复条件的失败记录。',
  coverage_unavailable:'本次缺少必要的覆盖率记录。',
  repair_not_reproducible:'重复运行的失败证据不一致，已停止修复。',
  repair_independent_validation_failed:'候选补丁未通过独立验证，已回滚。',
  repair_budget_exhausted:'一次修复后仍有断言失败，已用完本次修复机会。',
  repair_patch_execution_failed:'补丁应用后测试执行异常，已停止修复。',
  repair_restored_state_not_repairable:'已回滚候选补丁，复查没有取得可继续修复的断言失败。',
  repair_invalid_output:'模型返回的源码提案没有通过格式或范围检查。',
  repair_baseline_failed:'原测试在复查时失败，已停止修复。',
  repair_not_a_repairable_assertion:'复查未得到符合修复条件的断言失败。'
};
function coverageRatio(value){
  if(!value?.total)return '无有效分母';
  return (100*value.covered/value.total).toFixed(1)+'% ('+value.covered+'/'+value.total+')';
}
function emptyExecution(s){
  return ((s.exit_code===125&&s.failure_kind==='environment')||(s.exit_code===124&&s.failure_kind==='timeout'))
    && !s.passed&&!s.failed&&!s.errors&&!s.skipped;
}
function describeStop(status,stages){
  const last=stages?.at(-1);
  if(!last||['verified','cancelled','interrupted'].includes(status))return '';
  const prefix=(stageNames[last.label]||'最近一步')+'中，';
  if(last.failure_kind==='timeout')return prefix+'执行超时，无法确认测试结果。';
  if(emptyExecution(last))
    return prefix+'容器未返回有效结果。此步没有可统计的测试，执行已经停止。';
  if(last.failure_kind==='test_collection')return prefix+'有测试未能正常收集或运行，已停止自动修复。';
  if(last.label==='reference-1'&&last.failed)return '模型生成的测试在参考版上也有 '+last.failed+
    ' 项失败。不能据此判断注入版的行为有误，已停止修复。';
  if(last.failure_kind==='environment'&&last.failed && ['round-1','generated-only'].includes(last.label))
    return prefix+last.failed+' 项测试失败，未满足仅有断言失败且必测项均执行的条件。程序没有修改源码。';
  return '';
}
function renderRun(host,job,observation){
  const r=job.result||{},status=['cancelled','interrupted'].includes(job.status)?job.status:r.status;
  const outcome=describeStop(status,r.stages)||outcomes[status]||r.error||(status?.startsWith('repair_')?
    '修复未通过全部检查，请核对下方的执行记录。':'未获得完整的验证结果。');
  if(r.evidence==='simulated')host.append(tag('模拟演示 · 不计入实测','orange'));
  host.append(node('p',outcome,'result-note'));
  if(observation) {
    const aside=node('aside',undefined,'observation');
    aside.append(node('strong','补充对照 · 不计入首次成绩'),node('p',observation));
    host.append(aside);
  }
  if(r.project)host.append(node('p','注入任务 · '+r.project.tag+' · '+r.project.commit.slice(0,10)+
    ' · '+r.elapsed_seconds+' 秒 · '+status,'muted'));
  if(r.stages?.length) {
    host.append(node('h3','执行记录'));
    const table=node('div',undefined,'steps');
    const add=(items,header=false)=>{
      const row=node('div',undefined,'step-row');
      for(const [index,x] of items.entries()){
        const c=!header&&x?(index===1?'passed':[2,3].includes(index)?'failed':''):'';
        row.append(node('span',String(x),c));
      }
      table.append(row);
    };
    add(['测试阶段','通过','失败','错误','跳过'],true);
    for(const s of r.stages){
      add([(stageNames[s.label]||s.label)+(s.cleanup_ok?'':' · 环境清理异常'),s.passed,s.failed,s.errors,s.skipped]);
    }
    host.append(table);
    if(r.stages.some(s=>s.skipped))host.append(node('p','跳过的测试没有计入通过数。必测项跳过会阻止验证通过。','muted'));
  }
  if(r.coverage&&Object.keys(r.coverage).length){
    host.append(node('h3','可见测试覆盖率'));
    for(const [name,v] of Object.entries(r.coverage))host.append(node('p',
      (stageNames[name]||name)+'　行 '+coverageRatio(v.lines)+'　分支 '+coverageRatio(v.branches)));
  }
  if(r.calls?.length){
    host.append(node('h3','已收到的模型回复'));
    for(const c of r.calls){
      const line=node('div',undefined,'result-model');
      line.append(tag(c.role==='generate'?'生成测试':'修复源码','violet'),node('code',c.model),
        node('span',c.usage?.total_tokens==null?'用量未知':c.usage.total_tokens+' 词元','muted'));
      host.append(line);
    }
  }
  if(r.tests?.length||r.rationale){
    host.append(node('h3','生成测试'),node('p','模型给出断言依据和测试代码。程序先在参考版上检查测试是否合理。','muted'));
    if(r.rationale)codeBlock(host,'模型的测试依据',r.rationale);
    for(const t of r.tests||[])codeBlock(host,t.path,t.content);
  }
  if(r.diagnosis||r.patch_diff){
    host.append(node('h3','候选补丁'));
    if(r.diagnosis)codeBlock(host,'模型诊断',r.diagnosis);
    if(r.patch_diff){
      host.append(node('p','差异基于注入缺陷后的临时副本。下载后请先人工复核，原项目未修改。','muted'));
      codeBlock(host,'源码差异',r.patch_diff,true);
      el('patch-download').hidden=false;
      el('patch-download').onclick=()=>{
        const url=URL.createObjectURL(new Blob([r.patch_diff],{type:'application/octet-stream'}));
        const link=node('a');link.href=url;link.download=job.case_id+'-'+job.id.slice(0,8)+'.patch';
        link.click();setTimeout(()=>URL.revokeObjectURL(url),15000);
      };
    }
  }
}
