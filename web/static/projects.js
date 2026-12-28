'use strict';
const projectNames={click:'Click',jinja:'Jinja',itsdangerous:'ItsDangerous',markupsafe:'MarkupSafe',dateutil:'dateutil'};
const projectColors={click:'violet',jinja:'red',itsdangerous:'orange',markupsafe:'teal',dateutil:'blue'};
const categories={boundary:['边界条件','violet'],null_type:['空值与类型','teal'],exception_handling:['异常处理','orange']};
let token='', currentProject, currentTask, archive;

async function request(path, body, signal) {
  const options={signal,cache:'no-store',redirect:'error'};
  if(body!==undefined) {
    const zip=body instanceof File;
    options.method='POST';
    options.headers={'Content-Type':zip?'application/zip':'application/json','X-Task-Token':token};
    options.body=zip?body:JSON.stringify(body);
  }
  const response=await fetch(path,options);
  const data=await response.json();
  if(!response.ok)throw Object.assign(new Error(data.error||'请求失败，请刷新页面。'),{status:response.status});
  return data;
}
function reportError(error) {
  return error.status ? error.message : '暂时无法连接本机服务，请检查服务后重试。';
}
function chooseTask(task) {
  currentTask=task;
  for(const b of el('target-list').children)b.setAttribute('aria-pressed',String(b.dataset.task===task.id));
  const [label,color]=categories[task.defect_type];
  el('defect').textContent=label;el('defect').className='tag '+color;
  el('target-title').textContent=task.title;
  el('func').textContent=task.qualified_name;
  el('module-line').textContent=task.path+' · L'+task.line+'–'+task.end_line;
  el('explanation').textContent=task.explanation;
  el('example').textContent=task.example;
  if(archive) {
    const saved=archive[task.id];
    el('run-note').textContent=saved.status==='succeeded'?'首次实跑通过独立验证，待人工复核。':
      saved.recheck?'首次运行中断，详情中另附补测记录。':'首次实跑未通过，可查看停止原因。';
  }
  const query=new URLSearchParams({task:task.id});
  history.replaceState(null,'','/projects?'+query);
}
function drawTargets(selected) {
  const file=el('module-filter').value;
  const items=currentProject.tasks.filter(t=>!file||t.path===file);
  el('target-count').textContent=items.length;
  const list=el('target-list');
  list.replaceChildren();
  for(const t of items) {
    const b=button(undefined,event=>{
      chooseTask(t);
      if(event.detail && matchMedia('(max-width:780px)').matches)
        document.querySelector('.inspect').scrollIntoView({block:'nearest'});
    });
    b.dataset.task=t.id;
    const text=node('span');
    text.append(node('code',t.qualified_name),node('small',t.title));
    b.append(node('span',undefined,'dot '+t.defect_type),text);
    if(archive){
      const record=archive[t.id], passed=record.status==='succeeded';
      const mark=tag(record.recheck?'中断':passed?'通过':'未通过',
                     record.recheck?'orange':passed?'teal':'neutral');
      mark.classList.add('target-result');
      b.append(mark);
    }else b.append(icon('next'));
    list.append(b);
  }
  chooseTask(items.find(t=>t.id===selected)||items[0]);
}
function selectProject(p, target) {
  currentProject=p;
  for(const b of el('project-options').children){
    b.setAttribute('aria-pressed', String(b.dataset.project===p.id));
    b.querySelector('.icon').toggleAttribute('hidden',b.dataset.project!==p.id);
  }
  el('project-url').replaceChildren(icon('git'),document.createTextNode(p.url));
  el('project-commit').textContent='固定版本 '+p.tag+' · '+p.commit.slice(0,10);
  el('project-commit').title=p.commit;
  const paths=[...new Set(p.tasks.map(t=>t.path))];
  el('module-filter').replaceChildren(new Option('全部模块 ('+paths.length+')',''),
    ...paths.map(path=>new Option(path.split('/').pop(),path)));
  drawTargets(target);
}
function mountCatalog(data) {
  const all=data.projects;
  archive=data.archive;
  for(const p of all) {
    const b=button(undefined,()=>selectProject(p));
    b.dataset.project=p.id;b.title=p.url+' @ '+p.commit;
    const label=node('span'),name=projectNames[p.id];
    label.append(node('strong',name),node('small','v'+p.tag));
    if(archive){
      const count=p.tasks.filter(t=>archive[t.id].status==='succeeded').length;
      label.append(node('span',count+'/'+p.tasks.length+' 首次通过','project-score'));
    }
    const letter=node('span',name.charAt(0),'initial '+projectColors[p.id]);
    letter.setAttribute('aria-hidden','true');
    b.append(letter,label,icon('pass'));
    el('project-options').append(b);
    el('git-suggestions').append(new Option(name,p.url));
  }
  el('copy-url').onclick=()=>copyValue(currentProject.url);
  el('module-filter').onchange=()=>drawTargets(currentTask.id);
  el('git-dialog').addEventListener('close',()=>{
    el('git-address').value='';el('git-error').textContent='';
  });
  el('git-form').onsubmit=event=>{
    event.preventDefault();
    const url=el('git-address').value.trim().replace(/\/$/,'');
    const match=all.find(p=>p.url===url||p.url.slice(0,-4)===url);
    if(!match){
      el('git-error').textContent='地址不在五项目清单中。请从建议中选择，不要添加分支或查询参数。';
      return;
    }
    selectProject(match);
    el('git-dialog').close();
    el('project-options').querySelector('[aria-pressed=true]').focus();
  };
  el('mode-tag').append(icon(data.enabled?'play':'eye'),data.enabled?'真实运行':archive?'验收回放':'预览模式');
  el('mode-tag').classList.toggle('live',data.enabled);
  el('run-note').textContent=data.enabled?'单次提交一个任务，可能产生模型费用。':'当前服务只提供浏览与 ZIP 预览。';
  el('enable-help').hidden=data.enabled;
  el('project-workspace').hidden=false;
  const target=new URLSearchParams(location.search).get('task');
  const project=all.find(p=>p.tasks.some(t=>t.id===target));
  if(target&&!project)el('message').textContent='未找到这个已审核函数，已展示第一个可选目标。';
  selectProject(project||all[0],target);
  if(data.enabled||archive)initRuns(all,()=>({project:currentProject,task:currentTask}),archive);
}

let previewData, pendingPreview;
function zipMessage(text,error=false) {
  el('zip-message').textContent=text;
  el('zip-message').classList.toggle('error',error);
}
function clearZip() {
  pendingPreview?.abort(); pendingPreview=null;
  previewData=null;
  el('zip-results').hidden=true;
  el('zip-file').value='';el('zip-filter').value='';
  for(const id of ['zip-name','zip-count','zip-modules','zip-functions','zip-path','zip-issues'])el(id).replaceChildren();
  el('choose-zip').disabled=!token;
  zipMessage('');
}
function drawModules() {
  const term=el('zip-filter').value.trim().toLowerCase();
  const modules=previewData.modules.flatMap(m=>{
    if(m.path.toLowerCase().includes(term))return [m];
    const matches=m.functions.filter(f=>f.name.toLowerCase().includes(term));
    return matches.length?[{...m,functions:matches}]:[];
  });
  const list=el('zip-modules'),functions=el('zip-functions');
  list.replaceChildren();list.scrollTop=0;
  function select(m, b) {
    for(const child of list.children)child.setAttribute('aria-pressed',String(child===b));
    el('zip-path').textContent=m.path;
    functions.replaceChildren();functions.scrollTop=0;
    for(const f of m.functions){
      const row=node('div',undefined,'function-row');
      row.append(node('code',(f.async?'async ':'')+f.name),
                 node('span','L'+f.line+(f.end_line===f.line?'':'–'+f.end_line),'muted'));
      functions.append(row);
    }
    if(!m.functions.length)functions.append(node('p','这个模块没有定义函数。','muted'));
  }
  for(const m of modules){
    const b=button(undefined,()=>select(m,b));
    b.append(node('span',m.path),m.kind==='source'?tag('源码','violet'):tag('测试','teal'));
    list.append(b);
  }
  if(modules.length)select(modules[0],list.firstElementChild);
  else {
    el('zip-path').textContent=term?'没有匹配的模块或函数':'没有可解析的模块';
    functions.replaceChildren();
  }
}
async function previewFile(file) {
  clearZip();
  if(!file)return;
  if(!token)return zipMessage('请等待本机服务连接。',true);
  if(!file.name.toLowerCase().endsWith('.zip'))return zipMessage('请选择 ZIP 文件。',true);
  if(!file.size||file.size>4194304)return zipMessage('请选择大小不超过 4 MiB 的非空 ZIP 文件。',true);
  const controller=new AbortController();
  pendingPreview=controller;
  el('choose-zip').disabled=true;
  zipMessage('正在本机读取项目结构…');
  try{
    const data=await request('/api/projects/preview',file,controller.signal);
    if(pendingPreview!==controller)return;
    previewData=data;
    const total=data.modules.reduce((n,m)=>n+m.functions.length,0);
    const sources=data.modules.filter(m=>m.kind==='source').length;
    el('zip-name').textContent=file.name;
    el('zip-count').textContent=sources+' 个源码模块 · '+(data.modules.length-sources)+' 个测试模块 · '+
      total+' 个函数 · '+data.ignored+' 个文件已忽略';
    const issues=el('zip-issues');
    issues.hidden=data.issues.length===0;
    if(data.issues.length){
      const reason={encoding:'非 UTF-8 编码',syntax:'无法解析 Python 语法',size:'文件超过 256 KiB'};
      issues.append(node('h3','未解析的文件 · '+data.issues.length));
      for(const item of data.issues)issues.append(node('p',item.path+'　'+reason[item.reason]));
    }
    drawModules();el('zip-results').hidden=false;zipMessage('');
  }catch(error){
    if(!controller.signal.aborted)zipMessage(reportError(error),true);
  }finally{
    if(pendingPreview===controller){pendingPreview=null;el('choose-zip').disabled=false;}
  }
}
function mountZip(){
  el('choose-zip').disabled=true;
  el('choose-zip').onclick=()=>el('zip-file').click();
  el('zip-file').onchange=()=>previewFile(el('zip-file').files[0]);
  el('clear-zip').onclick=()=>{clearZip();el('choose-zip').focus();};
  el('zip-filter').oninput=()=>{if(previewData)drawModules();};
  const drop=el('drop-zone');
  drop.ondragover=e=>{e.preventDefault();drop.classList.add('drag-over');};
  drop.ondragleave=()=>drop.classList.remove('drag-over');
  drop.ondrop=e=>{
    e.preventDefault();drop.classList.remove('drag-over');
    if(e.dataTransfer.files.length!==1){clearZip();zipMessage('一次请选择一个 ZIP。',true);return;}
    previewFile(e.dataTransfer.files[0]);
  };
}
async function boot(){
  setupTabs('source-tabs');mountZip();
  el('copy-start').onclick=async()=>{
    const cmd=el('start-command').textContent;
    try{await navigator.clipboard.writeText(cmd);el('copy-start').textContent='启动命令已复制';}
    catch{el('copy-start').textContent='请手动选择并复制上方命令';}
  };
  try{
    const info=await request('/api/info');
    token=info.token;el('choose-zip').disabled=false;
    el('network').classList.add('online');el('network').textContent='已连接';
    mountCatalog(await request('/api/projects'));
  }catch(error){
    el('message').textContent=reportError(error);
    if(!token)el('network').textContent='连接失败';
  }
}
boot();
