import { shortTitle } from "./journal.js";
import { state, thread } from "./state.js";

function same(a,b) {
  return a.origin.turn===b.origin.turn && a.question===b.question && a.answer===b.answer &&
    (a.origin.turn || a.index===b.index);
}

export function chooseTurns(options,slot,opener,preview) {
  if (document.querySelector(".selection-bar")) return;
  const panel=thread.closest("#chat-panel");
  const bar=document.createElement("section");
  bar.className="selection-bar";
  bar.innerHTML='<div><output></output><button class="pick-next">定位已选</button><button class="pick-reset">清空</button></div>'+
    '<div><input type="search" placeholder="查找问答" aria-label="查找问答"><button class="pick-find" aria-label="下一个匹配">↓</button>'+
    '<button class="pick-cancel">退出</button><button class="pick-save">存为笔记</button></div>';
  const get=q=>bar.querySelector(q);
  const out=get("output"), save=get(".pick-save"), search=get("input");
  const boxes=[], controller=new AbortController(), {signal}=controller;
  const first=options.find(c=>c.chosen);
  const session=state.currentSessionId, book=state.selectedBook;
  let last=first.index, cursor=-1, suspended=false, edited=false;
  const data=c=>({index:c.index,answer:c.answer,question:c.question,origin:c.origin,chosen:true,excerpt:c.excerpt});
  function restore() {
    const held=slot.read();
    if (!held?.options) return;
    for (const c of options) c.chosen=held.options.some(a=>same(a,c));
    edited=true;
  }
  restore();
  function update(changed=false) {
    const chosen=options.filter(c=>c.chosen);
    boxes.forEach((b,i)=>{
      b.checked=options[i].chosen;
      options[i].row.classList.toggle("chosen-turn",b.checked);
    });
    out.textContent=chosen.length>80?"最多 80 条":"已选 "+chosen.length+" 条";
    save.disabled=!chosen.length || chosen.length>80;
    get(".pick-next").disabled=!chosen.length;
    get(".pick-reset").disabled=!chosen.length && !slot.read();
    if (!changed) return;
    edited=true;
    if (!chosen.length) slot.clear();
    else {
      const lastState=slot.read(), ordered=chosen.map(data);
      if (lastState?.manualOrder) {
        const rank=c=>lastState.options.findIndex(x=>same(x,c));
        ordered.sort((a,b)=>(rank(a)<0?Infinity:rank(a))-(rank(b)<0?Infinity:rank(b)));
      }
      if (!slot.save({...lastState,doc:book,session,options:ordered})) out.textContent="草稿未保存";
    }
  }
  function finish() {
    observer.disconnect();
    controller.abort();
    for (const c of options) c.row.classList.remove("chosen-turn","selectable-turn");
    for (const box of boxes) box.remove();
    panel.classList.remove("choosing-turns");
    bar.remove();
    if (opener.isConnected) {opener.focus();opener.scrollIntoView({block:"nearest"});}
  }
  function locate(onlyChosen) {
    const term=search.value.trim().toLocaleLowerCase();
    const matches=options.filter(c=>onlyChosen?c.chosen:(c.question+" "+c.answer).toLocaleLowerCase().includes(term));
    if (!matches.length) {out.textContent="没有匹配项";return;}
    const hit=matches.find(c=>c.index>cursor) || matches[0];
    cursor=hit.index;
    hit.row.scrollIntoView({block:"center"});
    boxes[cursor].focus({preventScroll:true});
    update();
  }
  const observer=new MutationObserver(()=>{
    if (!suspended && (state.currentSessionId!==session || !first.row.isConnected)) finish();
  });
  observer.observe(thread,{childList:true});
  document.addEventListener("book-changed",finish,{signal});
  document.addEventListener("account-clearing",finish,{signal});
  document.addEventListener("keydown",e=>{
    if (!suspended && e.key==="Escape" && !document.querySelector("dialog[open]")) {
      e.preventDefault();finish();
    }
  },{signal});
  const before=first.row.getBoundingClientRect().top;
  for (const c of options) {
    const box=document.createElement("input");
    box.className="pick-turn";
    box.type="checkbox";
    box.dataset.index=c.index;
    box.setAttribute("aria-label","选择 · "+shortTitle(c.question || c.answer));
    box.onclick=e=>{
      e.stopPropagation();
      const start=e.shiftKey?Math.min(last,c.index):c.index;
      const end=e.shiftKey?Math.max(last,c.index):c.index;
      for (let i=start;i<=end;i++) options[i].chosen=box.checked;
      last=c.index;
      update(true);
    };
    boxes.push(box);
    c.row.classList.add("selectable-turn");
    (c.row.querySelector(".role") || c.row).prepend(box);
    c.row.addEventListener("click",e=>{
      if (e.target.closest("button,a,summary,details,select")) return;
      if (e.target===box) return;
      e.stopImmediatePropagation();
      if (window.getSelection()?.isCollapsed) box.click();
    },{signal,capture:true});
  }
  panel.classList.add("choosing-turns");
  panel.append(bar);
  thread.scrollTop+=first.row.getBoundingClientRect().top-before;
  get(".pick-next").onclick=()=>locate(true);
  get(".pick-find").onclick=()=>locate(false);
  search.oninput=()=>{cursor=-1;update();};
  search.onkeydown=e=>{if (e.key==="Enter" && !e.isComposing) locate(false);};
  get(".pick-reset").onclick=()=>{
    for (const c of options) c.chosen=false;
    slot.clear();update(true);
  };
  get(".pick-cancel").onclick=finish;
  save.onclick=()=>{
    if (state.currentSessionId!==session || book!==state.selectedBook) return finish();
    const held=slot.read();
    const selected=options.filter(c=>c.chosen).map(data);
    if (held?.options) selected.sort((a,b)=>held.options.findIndex(x=>same(a,x))-held.options.findIndex(x=>same(b,x)));
    if (!selected.length) return;
    suspended=true;
    preview(selected,slot,opener,edited?held:null,()=>{
      suspended=false;
      restore();update();save.focus();
    },finish);
  };
  update();
  if (edited) out.textContent+=" · 已恢复";
  boxes[first.index].focus({preventScroll:true});
}
