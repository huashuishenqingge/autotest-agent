'use strict';
const methods = ['B0', 'B1', 'B2', 'A0'];
const statusNames = {baseline_survives:'原测试未检出',verified:'技术验证通过',generation_failed:'生成失败',invalid_test_oracle:'参考版本未通过',generation_execution_failed:'生成测试执行失败',repair_not_reproducible:'复现门槛未通过'};
const semanticNames = {confirmed:'确认正确',rejected:'不符合语义',uncertain:'尚不确定',not_verified:'未获技术验证'};
const defectNames = {boundary:'边界条件',null_type:'空值 / 类型',exception_handling:'异常处理'};
let offset = 0, total = 0, listVersion = 0, detailVersion = 0;
const pageSize = 20;
function row(values) { const tr = node('tr'); for (const value of values) tr.appendChild(node('td', value)); return tr; }
async function api(path) {
  const response = await fetch(path);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '结果暂不可用');
  return data;
}
function options(id, values, names = {}) {
  for (const value of values) { const option = node('option', names[value] || value); option.value = value; el(id).appendChild(option); }
}

const projectNames={click:'Click',jinja:'Jinja',itsdangerous:'ItsDangerous',markupsafe:'MarkupSafe',dateutil:'dateutil'};
const descriptions={B0:'原有测试',B1:'单轮生成',B2:'两轮生成 · 带反馈',A0:'两轮生成 · 无反馈'};
const metricNotes={
  semantic_confirmed:'通过技术验证且补丁符合需求的记录占比',
  technical_verified:'可见测试和独立验证均通过的记录占比',
  detected:'生成的测试通过参考版本并能检出缺陷的记录占比'
};
function filterCell(project,group){
  for(const sel of el('experiment-filters').querySelectorAll('select'))sel.value='';
  el('filter-project').value=project;
  el('filter-method').value=group;
  // The matrix provides a starting point for exploring all 18 trials.
  offset=0;hideDetail();loadRecords();
  el('records').scrollIntoView({block:'start'});
}
function charts(data) {
  const metric=el('metric').value;
  const label=el('metric').selectedOptions[0].text;
  el('metric-note').textContent=metricNotes[metric]+'，每组 90 条。';
  el('project-note').textContent='每格为 18 条中'+label+'的记录数，点击可查看该组。';
  el('method-rows').replaceChildren();
  el('project-rows').replaceChildren();
  const max=Math.max(...data.projects.flatMap(p=>methods.map(g=>data.by_project[p.id][g][metric])));
  for(const g of methods){
    const v=data.groups[g], count=v[metric];
    const rate=count/v.planned*100;
    const bar=node('div',undefined,'bar-line');
    const name=node('span',undefined,'method-name');name.append(tag(g,'violet'),node('span',descriptions[g]));
    const rail=node('div',undefined,'meter'),fill=node('i');
    fill.style.width=rate+'%';rail.append(fill);
    bar.append(name,rail,node('span',count+'/'+v.planned),node('b',rate.toFixed(2)+'%'));
    el('method-rows').append(bar);
  }
  for (const project of data.projects) {
    const tr=node('tr'),td=node('td'),name=projectNames[project.id]||project.id;
    td.append(node('strong',name),node('small',project.tag));tr.append(td);
    for(const g of methods){
      const v=data.by_project[project.id][g];
      const cell=node('td'),count=v[metric];
      const heat=button(String(count),()=>filterCell(project.id,g),'level-'+(count?Math.ceil(5*count/max):0));
      heat.title=name+' · '+g+' · '+label+' '+count+'/'+v.planned+'，查看本组全部记录';
      heat.setAttribute('aria-label',heat.title);
      cell.append(heat);tr.append(cell);
    }
    el('project-rows').append(tr);
  }
}
function drawSummary(data) {
  el('experiment-notice').textContent='四种方法在同一批注入缺陷上各运行三次。浏览历史结果不会重新调用模型。';
  const sum=metric=>methods.reduce((n,g)=>n+data.groups[g][metric],0);
  const calls=methods.reduce((n,g)=>n+data.groups[g].usage.request_attempts,0);
  const stats=[
    ['box','violet',data.projects_count,'开源项目','每个项目 6 个函数'],
    ['bug','orange',data.tasks_count,'注入缺陷','三种类型各 10 个'],
    ['stack','blue',data.records_count,'实验记录',calls+' 次历史模型请求'],
    ['pass','teal',sum('semantic_confirmed'),'语义确认',sum('technical_verified')+' 条通过技术验证']
  ];
  for (const [glyph,color,value,label,caption] of stats){
    const item=node('div',undefined,'panel stat');
    const txt=node('div'),tile=node('span',undefined,'tile '+color);
    tile.append(icon(glyph));txt.append(node('span',label),node('strong',value),node('small',caption));item.append(tile,txt);
    el('experiment-stats').append(item);
  }
  for(const g of methods){
    const m=data.methods[g],v=data.groups[g];
    el('method-data').append(row([g,m.repair_attempts+' 次',v.detected,v.technical_verified,v.semantic_confirmed,(100*v.semantic_rate).toFixed(2)+'%']));
  }
  const scale=el('scale');scale.append(node('span','少'));
  for(let i=0;i<=5;i++)scale.append(node('i',undefined,'level-'+i));
  scale.append(node('span','多'));
  el('metric').onchange=()=>charts(data);charts(data);
  for(const text of data.limits)el('experiment-limits').append(node('li',text));
  options('filter-project',data.projects.map(p=>p.id),projectNames);options('filter-method',methods);
  options('filter-defect', data.defect_types, defectNames);options('filter-status',data.statuses,statusNames);
}
const drawer=el('experiment-detail');
function hideDetail(){
  detailVersion++;if(drawer.open)drawer.close();
  el('detail-project').hidden=true;
  el('detail-content').hidden=true;el('detail-download').hidden=true;
}
drawer.addEventListener('close',()=>{if(!drawer.open)detailVersion++;});
function fillRecord(record) {
  const tr=node('tr');
  const name=node('td'),kind=node('td'),method=node('td'),status=node('td'),semantic=node('td');
  const value=record.task_id.replace(/^v\d+_/,'');
  const pretty=value.startsWith(record.project_id+'_')?value.slice(record.project_id.length+1):value;
  name.append(node('strong',projectNames[record.project_id]||record.project_id),node('small',pretty));
  name.title=record.task_id;
  kind.append(node('span',defectNames[record.defect_type]||record.defect_type));
  method.append(tag(record.group,'violet'),node('span',' 第 '+record.repeat+' 次'));
  status.append(tag(statusNames[record.status]||record.status,record.status==='verified'?'teal':record.status==='baseline_survives'?'neutral':'orange'));
  semantic.append(tag(semanticNames[record.semantic],record.semantic==='confirmed'?'teal':record.semantic==='rejected'?'red':'neutral'));
  const action=node('td'),open=button('查看',()=>showDetail(record.slot_id),'plain');
  open.append(icon('next'));open.setAttribute('aria-label','查看 '+record.task_id+' '+record.group+' 第'+record.repeat+'次');
  action.append(open);tr.append(name,method,kind,status,semantic,node('td',record.elapsed_seconds.toFixed(1)+' 秒'),action);
  el('record-rows').append(tr);
}
async function loadRecords() {
  const version = ++listVersion;
  el('records-prev').disabled = true; el('records-next').disabled = true;
  el('record-count').textContent = '正在载入记录…'; el('record-rows').replaceChildren();
  const query = new URLSearchParams(new FormData(el('experiment-filters')));
  for (const [key,value] of [...query]) if (!value) query.delete(key);
  query.set('limit',pageSize); query.set('offset',offset);
  try {
    const data = await api(`/api/experiments/records?${query}`);
    if (version !== listVersion) return;
    total = data.total;
    for (const record of data.records) fillRecord(record);
    el('record-count').textContent = total ? `筛选匹配 ${total} 条` : '没有匹配的记录，可调整筛选条件。';
    el('records-page').textContent = total ? `第 ${Math.floor(offset/pageSize)+1} / ${Math.ceil(total/pageSize)} 页` : '0 条';
    el('records-prev').disabled = offset === 0; el('records-next').disabled = offset+pageSize >= total;
  } catch (error) { if(version === listVersion){el('records-page').textContent='';el('record-count').textContent=error.message;el('record-count').append(button('重试',loadRecords,'plain'));} }
}
function coverageText(value) { return value && value.total > 0 ? `${value.covered}/${value.total} · ${(100*value.covered/value.total).toFixed(2)}%` : 'N/A'; }
function runText(value) {
  if (!value) return '未执行或未保存对应记录';
  const passed = value.exit_code===0 && value.passed>0 && value.failed===0 && value.errors===0 && value.cleanup_ok;
  const verdict = passed ? (value.skipped ? '按历史规则通过' : '通过') : value.failure_kind==='test_assertion' ? '断言失败' : '未通过';
  const skipped = Number.isInteger(value.skipped) ? `${value.skipped} 项跳过` : '跳过数未记录';
  return `${verdict} · ${value.passed} 项通过 / ${value.failed} 项失败 / ${value.errors} 项错误 / ${skipped}`;
}
function drawChineseGuide(data) {
  const guide=data.explanation,host=el('detail-chinese');host.replaceChildren();
  host.append(node('h3','中文讲解'),node('small',guide.notice),node('p',`这段功能应该怎样工作：${guide.expected_behavior}`),node('p',`举个例子：${guide.example}`));
  const conclusion=node('p',`本条结果怎么理解：${guide.conclusion}`);conclusion.className='guide-conclusion';host.appendChild(conclusion);
  const dictionary=node('details');dictionary.appendChild(node('summary','JSON里的英文、代码符号是什么意思？'));
  const table=node('table');const head=node('thead');const hr=node('tr');hr.append(node('th','字段 / 符号'),node('th','中文意思'));head.appendChild(hr);table.appendChild(head);
  const body=node('tbody');for(const item of guide.glossary)body.appendChild(row([item.field,item.meaning]));table.appendChild(body);
  const scroll=node('div');scroll.className='table-scroll';scroll.appendChild(table);dictionary.appendChild(scroll);host.appendChild(dictionary);
}
function drawSavedResponses(data) {
  const saved=data.saved_model_responses, host=el('saved-replies');
  el('saved-replies-notice').textContent=saved.notice+' 保存了JSON不代表该回复通过了协议或测试验证。';
  host.replaceChildren();
  function reply(title, candidate, guide) {
    const box=node('article');box.className='model-step';box.appendChild(node('h4',title));
    if(guide) {
      box.appendChild(node('p','中文讲解（与下方模型原文分开）：'));
      for(const key of ['purpose','output','validation','change','semantic'])if(guide[key])box.appendChild(node('p',guide[key]));
    }
    if(candidate===null) box.appendChild(node('p','本次未保存可展示的模型回复JSON，不能恢复或重新构造原回复。'));
    else {
      const explanation=candidate && typeof candidate==='object' && !Array.isArray(candidate) ? candidate.rationale || candidate.diagnosis : null;
      if(typeof explanation==='string')codeBlock(box,'展开模型英文原文（生成理由 / 问题诊断）',explanation);
      codeBlock(box,'展开模型实际返回的完整 JSON（解析后）',JSON.stringify(candidate,null,2));
    }
    host.appendChild(box);return box;
  }
  for(const generation of saved.generation) {
    const guide=data.explanation.generation.find(item=>item.round===generation.round);
    const box=reply(`生成测试 · 第${generation.round}轮`,generation.parsed_response,guide);
    codeBlock(box,'程序实际状态流转（不是模型回复）',JSON.stringify(generation.transitions,null,2));
    if(generation.failure)box.appendChild(node('p',`程序记录的生成失败：${generation.failure.message}`));
  }
  for(const repair of saved.repair) {
    const guide=data.explanation.repair.find(item=>item.attempt===repair.attempt);
    const box=reply(`源码修复 · 第${repair.attempt}次`,repair.parsed_response,guide);
    box.appendChild(node('p',repair.patch_applied?'程序记录：已应用补丁，源码差异见下方。':'程序未记录实际应用的补丁。'));
    box.appendChild(node('p',`应用后的可见测试：${runText(repair.visible_run)}`));
    box.appendChild(node('p',`原测试回归执行：${runText(repair.regression_run)}`));
    box.appendChild(node('p',`回滚结果：${repair.rollback_ok===null?'未记录':repair.rollback_ok?'成功':'失败'}`));
  }
  if(!saved.generation.length&&!saved.repair.length)host.appendChild(node('p','B0没有调用模型，因此没有模型回复或修复操作。'));
}
function drawModelActivity(data) {
  const activity=data.model_activity, host=el('model-activity');
  host.replaceChildren(); el('model-call-rows').replaceChildren();
  el('model-activity-notice').textContent=activity.input_description_notice;
  if (!activity.requests.length) {
    host.appendChild(node('p','本条是B0原测试基线，没有调用模型，没有生成测试或修复提案。'));
  }
  const step = (title, lines) => { const card=node('article');card.className='model-step';card.appendChild(node('h4',title));for(const line of lines)card.appendChild(node('p',line));host.appendChild(card); };
  step('程序：先运行原有测试',[runText(activity.baseline)]);
  for(const generation of activity.generation) {
    step(`模型：第${generation.round}轮生成测试`,[
      `输入用途：需求、目标函数上下文及可见测试${generation.coverage_feedback?'；本轮还加入上一轮覆盖率反馈':''}。`,
      generation.output_paths.length?`已接受的输出：${generation.output_paths.join('、')}。测试代码见下方“生成测试”。`:'本轮没有已接受的测试文件。',
      generation.failure?`生成失败：${generation.failure.message}`:'生成结果已保存；实际有效性看下面的执行结果。'
    ]);
    step(`程序：执行第${generation.round}轮测试`,[
      `正确参考版本：${runText(generation.reference_run)}`,
      `缺陷版本：${runText(generation.mutant_run)}`,
      '这些是测试执行结果；参考版本未通过时不能把生成测试当作有效缺陷证据。'
    ]);
  }
  if(activity.repair) {
    if(activity.repair.attempts>0) step('模型：根据失败证据提出源码修复',[
      '输入用途：需求、当前源码和失败测试证据；模型输出源码修改提案，不修改测试。',
      `修复会话状态：${activity.repair.status}；保存的尝试数：${activity.repair.attempts}。实际补丁和逐次语义审查见下方。`
    ]);
    else step('程序：修复前置检查终止',[
      `修复会话状态：${activity.repair.status}。未请求模型修复，未产生修复提案。`
    ]);
    step('程序记录与独立审查结果',[
      `独立保留测试验证：${runText(activity.repair.independent_validation)}`,
      `最终语义结果：${semanticNames[data.record.semantic]}。测试通过与语义正确分别判断。`
    ]);
  } else if(activity.requests.length) host.appendChild(node('p','本条没有进入修复会话，不能据模型返回内容认定已修复。'));
  for(const request of activity.requests) {
    const status=request.status==='returned'?'已返回（不等于生成有效或修复成功）':`请求异常${request.error_type?' · '+request.error_type:''}`;
    el('model-call-rows').appendChild(row([
      `${request.request_index} · ${request.role==='test_generation'?'生成测试':'源码修复'} 第${request.round}次`,
      request.model||'未取得返回模型名',request.time,status,
      request.usage?`${request.usage.total_tokens}（输入${request.usage.prompt_tokens} / 输出${request.usage.completion_tokens}）`:'未知，不填0'
    ]));
  }
}
async function showDetail(slot) {
  const version = ++detailVersion;
  if(!drawer.open)drawer.showModal();
  el('detail-title').textContent='记录详情';
  el('detail-project').hidden = true;
  el('detail-content').hidden = true; el('detail-download').hidden = true;
  el('detail-summary').textContent = '正在读取本条实验…';
  try {
    const data = await api(`/api/experiments/records/${slot}`);
    if(version !== detailVersion) return;
    const r = data.record;
    el('detail-title').textContent=data.explanation.task_title;
    drawChineseGuide(data);
    drawSavedResponses(data);
    drawModelActivity(data);
    el('detail-project').href='/projects?task='+encodeURIComponent(r.task_id);
    el('detail-project').hidden=false;
    el('detail-summary').textContent = `${r.project_id} · ${r.group} · 第${r.repeat}次 · ${statusNames[r.status]} · ${semanticNames[r.semantic]}\n记录 ${slot}`;
    el('detail-download').href = `/api/experiments/records/${slot}/download`; el('detail-download').hidden = false;
    el('detail-requirements').textContent = `${data.project.id} ${data.project.tag}\n提交 ${data.project.commit}\n${data.target.path} :: ${data.target.qualified_name}\n\n${data.requirements.join('\n')}\n\n需求出处\n${data.requirement_sources.map(s=>`${s.path}:${s.start_line}-${s.end_line}\n${s.excerpt}`).join('\n\n')}`;
    el('detail-tests').replaceChildren(); el('detail-patches').replaceChildren(); el('detail-coverage').replaceChildren();
    for(const test of data.tests) codeBlock(el('detail-tests'),`第${test.round}轮 · ${test.path}`,test.content);
    if(!data.tests.length) el('detail-tests').appendChild(node('p','本条没有已接受的生成测试输出。B0不生成测试。'));
    for(const patch of data.patches) {
      const review = patch.review;
      const box = node('div',undefined,'model-step');
      box.append(node('h4',`第${patch.attempt}次补丁 · ${review.is_last_attempt?'最后一次提案':'中间提案'} · ${semanticNames[review.status]}`),node('p',`审查：${review.reviewer}\n${review.notes}`));
      codeBlock(box,'查看源码差异',patch.diff,review.is_last_attempt); el('detail-patches').appendChild(box);
    }
    if(!data.patches.length) el('detail-patches').appendChild(node('p','本条没有实际应用的修复补丁。'));
    for(const [stage,value] of Object.entries(data.coverage)) el('detail-coverage').appendChild(row([stage,coverageText(value.lines),coverageText(value.branches)]));
    const u = data.usage;
    el('detail-usage').textContent = `请求次数：${u.requests}\n原包装层已知 tokens：${u.known_tokens}\n未知用量请求：${u.unknown_requests}\n总 tokens：${u.total_tokens===null?'未知':u.total_tokens}\n\n生成轮次记录\n${JSON.stringify(data.generation_rounds,null,2)}`;
    el('detail-log-notice').textContent = data.log_notice;
    el('detail-raw').textContent = JSON.stringify(data,null,2);
    el('detail-content').hidden = false;
    activateTab(el('detail-tabs'),'responses');
    drawer.scrollTop=0;
  } catch(error) { if(version===detailVersion) el('detail-summary').textContent=error.message; }
}
el('experiment-filters').addEventListener('submit',event=>event.preventDefault());
el('experiment-filters').addEventListener('change',()=>{offset=0;hideDetail();loadRecords();});
el('experiment-filters').addEventListener('reset',()=>setTimeout(()=>{offset=0;hideDetail();loadRecords();},0));
el('records-prev').onclick=()=>{offset=Math.max(0,offset-pageSize);hideDetail();loadRecords();el('records').scrollIntoView();};
el('records-next').onclick=()=>{offset+=pageSize;hideDetail();loadRecords();el('records').scrollIntoView();};
async function example(id,semantic){
  const trigger=el(id), version=++detailVersion;
  trigger.disabled=true;
  try {
    const result=await api('/api/experiments/records?status=verified&semantic='+semantic+'&limit=1');
    if(version!==detailVersion)return;
    if(!result.records.length)throw new Error('没有匹配的实例。');
    await showDetail(result.records[0].slot_id);
  }catch(error){if(version===detailVersion)el('experiment-message').textContent=error.message;}
  finally{trigger.disabled=false;}
}
el('model-example').onclick=()=>example('model-example','confirmed');
el('reject-example').onclick=()=>example('reject-example','rejected');
document.addEventListener('click',e=>{
  const menu=document.querySelector('.dropdown');
  if(!menu.querySelector('summary').contains(e.target))menu.open=false;
});
document.addEventListener('keydown',e=>{if(e.key==='Escape')document.querySelector('.dropdown').open=false;});
setupTabs('detail-tabs');
(async()=>{
  try{
    const data=await api('/api/experiments/summary');drawSummary(data);
    el('network').textContent='数据校验通过';el('network').classList.add('online');
    el('results').hidden=false;el('exports').hidden=false;
    await loadRecords();
  }catch(error){
    el('network').textContent='数据不可用';el('experiment-notice').textContent='未能载入实验数据。';
    el('experiment-message').textContent=error.message;
  }
})();
