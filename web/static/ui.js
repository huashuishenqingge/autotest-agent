'use strict';
// All evidence strings enter the page as text, never HTML.
const el = id => document.getElementById(id);
function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
function icon(name) {
  const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg');
  svg.setAttribute('aria-hidden','true'); svg.setAttribute('class','icon');
  const use=document.createElementNS(ns,'use');
  use.setAttribute('href','/icons.svg#'+name);
  svg.append(use); return svg;
}
function button(text, action, cls='') {
  const b=node('button',text,cls); b.type='button'; b.onclick=action; return b;
}
function tag(text, tone='') {
  return node('span',text,'tag '+tone);
}
function applyTheme(dark) {
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const label=dark?'切换为浅色':'切换为深色';
  el('theme').setAttribute('aria-label',label);
  el('theme').title=label;
  el('theme').replaceChildren(icon(dark?'sun':'moon'));
}
function initShell() {
  let dark=false;
  try { dark=localStorage.getItem('theme')==='dark'; } catch {}
  applyTheme(dark);
  el('theme').onclick=()=>{
    applyTheme(document.documentElement.dataset.theme!=='dark');
    try {localStorage.setItem('theme',document.documentElement.dataset.theme);} catch {}
  };
  for(const item of document.querySelectorAll('[data-icon]'))item.prepend(icon(item.dataset.icon));
  for(const opener of document.querySelectorAll('[data-open]')) {
    opener.onclick=()=>el(opener.dataset.open).showModal();
  }
  for(const dlg of document.querySelectorAll('dialog')) {
    dlg.querySelector('.dismiss').onclick=()=>dlg.close();
    dlg.addEventListener('click',e=>{
      if (e.target!==dlg)return;
      const rect=dlg.getBoundingClientRect();
      if(e.clientX<rect.left || e.clientX>rect.right || e.clientY<rect.top || e.clientY>rect.bottom)dlg.close();
    });
  }
}
function activateTab(group, id) {
  const tabs=[...group.querySelectorAll('[aria-controls]')];
  for (const t of tabs) {
    const active=t.getAttribute('aria-controls')===id;
    t.setAttribute('aria-selected',String(active)); t.tabIndex=active?0:-1;
    el(t.getAttribute('aria-controls')).hidden=!active;
  }
}
function setupTabs(id) {
  const group=el(id), tabs=[...group.querySelectorAll('button')];
  for (const [i,t] of tabs.entries()){
    const key=t.getAttribute('aria-controls');
    t.setAttribute('role','tab'); t.id='tab-'+key;
    el(key).setAttribute('role','tabpanel');el(key).setAttribute('aria-labelledby',t.id);
    t.onclick=()=>activateTab(group,key);
    t.onkeydown=e=>{
      const j={ArrowLeft:(i+tabs.length-1)%tabs.length, ArrowRight:(i+1)%tabs.length,Home:0,End:tabs.length-1}[e.key];
      if(j!==undefined){e.preventDefault();tabs[j].focus();tabs[j].click();}
    };
  }
  tabs[0].click();
}
function codeBlock(host,title,content,open=false) {
  const box=node('details',undefined,'code-block');
  box.open=open;
  const summary=node('summary',title);
  const code=node('pre',content);
  if (title.includes('源码差异')) diffView(code,content);
  box.append(summary,code);host.append(box);
}
function diffView(host,text) {
  const lines=text.replace(/\r+/g,'').trimEnd().split('\n');
  const block=document.createDocumentFragment();
  for(const line of lines) {
    const cls=/^\+(?!\+\+)/.test(line)?'plus':/^-(?!--)/.test(line)?'minus':/^@@/.test(line)?'hunk':'';
    block.append(node('span',line+'\n',cls));
  }
  host.replaceChildren(block);
}
async function copyValue(value) {
  try {
    await navigator.clipboard.writeText(value);
    el('snack').textContent='已复制到剪贴板';
  } catch {el('snack').textContent='无法访问剪贴板，请手动复制';}
  clearTimeout(copyValue.timer);
  copyValue.timer=setTimeout(()=>el('snack').textContent='',1700);
}
initShell();
