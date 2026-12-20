import { accountKey, currentBookTitle, readerBody, state, bookTextCache } from "./state.js";
import { action, bindChoices, bindColumns, bindDocking, contains } from "./docking.js";
import { createCompanion } from "./reading-view.js";

const keyOf=(kind,id)=>JSON.stringify([kind,id]);
const $=s=>document.querySelector(s);
const clamp=(value,min,max)=>Math.max(min,Math.min(max,value));

export function bindWorkbench(reveal) {
  const grid=$(".workspace-main"),reader=$("#reader");
  const strip=document.createElement("div");
  strip.className="view-strip";
  strip.setAttribute("role","group");
  strip.setAttribute("aria-label","打开的书和笔记");
  strip.hidden=true;
  const tabs=document.createElement("div");
  tabs.className="view-tabs";
  const arrange=action("arrange-views","调整并读与标签顺序","split");
  arrange.setAttribute("aria-haspopup","dialog");
  strip.append(tabs,arrange);
  const stage=document.createElement("div");
  stage.id="reading-stage";
  const main=document.createElement("section");
  main.className="reading-view";
  main.setAttribute("aria-label","当前书");
  const divider=document.createElement("div");
  divider.id="split-books";
  divider.className="divider";
  divider.hidden=true;
  divider.tabIndex=0;
  divider.setAttribute("role","separator");
  divider.setAttribute("aria-orientation","vertical");
  divider.setAttribute("aria-label","并读分隔，方向键调整，双击等宽");
  main.append(readerBody,$(".progress-bar"));
  stage.append(main,divider);
  reader.append(strip,stage);

  const choose=bindChoices();
  const columns=bindColumns(grid,choose,save);
  const catalog=new Map(),views=new Map(),buttons=new Map();
  let owner="",active="",opened=[],pair=[],ratio=.5,pending;
  const storageKey=()=>accountKey("view-set-v1");
  const title=key=>catalog.get(key)?.title || "";
  function snapshot() {
    return {owner,active,opened:[...opened],pair:[...pair],ratio,order:columns.order};
  }
  function save() {
    if (!state.currentUser || !owner) return;
    const data=snapshot();
    if (pending) {
      data.opened.push(...pending.opened.filter(key=>noteKey(key) && !catalog.has(key)));
      pending=data;
    }
    try {sessionStorage.setItem(storageKey(),JSON.stringify(data))} catch {}
  }
  function noteKey(key) {
    try {
      const [kind,ref]=JSON.parse(key);
      return kind==="note" && typeof ref==="string" && /^[a-f0-9]{64}$/.test(ref) && key===keyOf(kind,ref);
    } catch { return false; }
  }
  function restoreViews(data) {
    const keys=Array.isArray(data.opened)?[...new Set(data.opened)]:[];
    const deferred=keys.filter(key=>!catalog.has(key) && noteKey(key));
    pending=deferred.length?data:null;
    opened=keys.filter(key=>catalog.has(key));
    if (!opened.length) opened=[owner];
    pair=Array.isArray(data.pair)?[...new Set(data.pair.filter(k=>opened.includes(k)))]:[];
    active=opened.includes(data.active)?data.active:pair[0] || opened[0];
    if (pair.length!==2 || !pair.includes(active)) pair=[];
    paint(!pending);
  }
  function restore() {
    let data;
    try { data=JSON.parse(sessionStorage.getItem(storageKey())); } catch {}
    if (data?.owner!==owner) return restoreViews({opened:[owner]});
    columns.arrange(data.order);
    if (Number.isFinite(data.ratio)) ratio=clamp(data.ratio,0,1);
    restoreViews(data);
  }

  function discard(key) {
    views.get(key)?.dispose();
    views.delete(key);
  }
  function remove(key) {
    const i=opened.indexOf(key);
    if (i<0) return;
    discard(key);
    opened.splice(i,1);
    if (active===key) active=pair.find(k=>k!==key) || opened[i] || opened.at(-1);
    if (pair.includes(key)) pair=[];
    if (!opened.length && owner && catalog.has(owner)) opened=[active=owner];
  }
  function reset() {
    finishSizing(false);
    for (const key of views.keys()) discard(key);
    opened=[];
    pair=[];
    active=owner="";
    pending=null;
    ratio=.5;
    catalog.clear();
    columns.arrange();
    paint();
  }

  const minimum=()=>parseFloat(getComputedStyle(stage).fontSize)*14;
  const canSplit=()=>stage.clientWidth>=2*minimum() && stage.clientWidth>0;
  function divide(value) {
    const limit=minimum()/stage.clientWidth;
    const part=clamp(value,limit,1-limit);
    stage.style.setProperty("--first",part*100+"%");
    divider.setAttribute("aria-valuemin",Math.ceil(limit*100));
    divider.setAttribute("aria-valuemax",Math.floor((1-limit)*100));
    divider.setAttribute("aria-valuenow",Math.round(part*100));
    return part;
  }
  function labelPane(el,key) {
    let caption=el.querySelector(".pane-name");
    if (!caption) {
      caption=document.createElement("h3");
      caption.className="pane-name";
      el.prepend(caption);
    }
    const name=title(key);
    if (caption.textContent!==name) caption.textContent=caption.title=name;
    el.setAttribute("aria-label",(key===owner?"当前书 · ":"")+name);
  }
  function unverifiedNote(key,item) {
    const el=document.createElement("section");
    el.className="reading-view companion";
    el.dataset.kind="note";
    const body=document.createElement("article");
    body.className="empty view-error";
    body.textContent="这份笔记尚未核实。";
    const retry=document.createElement("button");
    retry.className="btn secondary";
    retry.type="button";
    retry.textContent="重新读取";
    retry.onclick=()=>{
      if (catalog.get(key)!==item || !item.unverified) return;
      discard(key);
      item.unverified=false;
      layout();
    };
    body.append(retry);
    el.append(body);
    return {el,dispose:()=>el.remove()};
  }
  function suspendNote(key,item) {
    if (item.unverified) return;
    discard(key);
    item.unverified=true;
  }

  function layout() {
    const split=pair.length===2 && canSplit();
    const shown=split?pair:[active];
    stage.classList.toggle("parallel",split);
    divider.hidden=!split;
    if (split) divide(ratio);
    main.hidden=!!active && !shown.includes(owner);
    main.toggleAttribute("data-active",active===owner);
    labelPane(main,owner);
    main.style.order=shown.indexOf(owner)*2;
    main.toggleAttribute("data-first",shown[0]===owner);
    for (const key of shown) {
      if (key && key!==owner && catalog.has(key) && !views.has(key)) {
        const item=catalog.get(key);
        const view=item.unverified?unverifiedNote(key,item):createCompanion(item);
        views.set(key,view);
        stage.append(view.el);
      }
    }
    for (const [key,{el}] of views) {
      el.hidden=!shown.includes(key);
      el.toggleAttribute("data-active",active===key);
      labelPane(el,key);
      el.style.order=shown.indexOf(key)*2;
      el.toggleAttribute("data-first",shown[0]===key);
    }
    reader.toggleAttribute("data-reference",main.hidden);
    const heading=main.hidden?active:owner;
    const name=title(heading) || "正文阅读";
    if (currentBookTitle.textContent!==name) currentBookTitle.textContent=name;
    currentBookTitle.title=catalog.get(heading)?.kind==="note"?name:catalog.get(heading)?.id || "";
    for (const [key,b] of buttons) {
      b.setAttribute("aria-pressed",String(key===active));
      b.toggleAttribute("data-visible",shown.includes(key));
    }
    const selected=buttons.get(active)?.parentElement;
    if (selected && tabs.clientWidth) {
      const rect=selected.getBoundingClientRect(), box=tabs.getBoundingClientRect();
      if (rect.left<box.left) tabs.scrollLeft+=rect.left-box.left;
      else if (rect.right>box.right) tabs.scrollLeft+=rect.right-box.right;
    }
  }
  new ResizeObserver(layout).observe(stage);
  document.addEventListener("type-changed",layout);
  let sizing;
  divider.onpointerdown=e=>{
    if (e.button!==0 || sizing) return;
    e.preventDefault();
    divider.focus({preventScroll:true});
    divider.setPointerCapture(e.pointerId);
    sizing={id:e.pointerId,original:ratio};
  };
  divider.onpointermove=e=>{
    if (sizing?.id!==e.pointerId || divider.hidden) return;
    ratio=divide((e.clientX-stage.getBoundingClientRect().left)/stage.clientWidth);
  };
  function finishSizing(commit) {
    if (!sizing) return;
    const {id,original}=sizing;
    sizing=null;
    if (!commit) ratio=original;
    if (divider.hasPointerCapture(id)) divider.releasePointerCapture(id);
    if (!divider.hidden) divide(ratio);
    if (commit) save();
  }
  divider.onpointerup=e=>{if (sizing?.id===e.pointerId)finishSizing(true)};
  divider.onlostpointercapture=()=>finishSizing(false);
  divider.ondblclick=()=>{ratio=divide(.5);save()};
  divider.onkeydown=e=>{
    const step=16/stage.clientWidth;
    const current=divide(ratio);
    const value={ArrowLeft:current-step,ArrowRight:current+step,Home:0,End:1,Enter:.5}[e.key];
    if (!Number.isFinite(value)) return;
    e.preventDefault();
    ratio=divide(value);
    save();
  };
  document.addEventListener("keydown",e=>{
    if (sizing && e.key==="Escape") {
      e.preventDefault();
      e.stopPropagation();
      finishSizing(false);
    }
  },true);
  window.addEventListener("resize",()=>finishSizing(false));

  function focusActive() {
    const target=strip.hidden?readerBody:buttons.get(active);
    target?.focus({preventScroll:true});
    target?.scrollIntoView({block:"nearest",inline:"nearest"});
  }
  function moveTab(key,to) {
    opened.splice(opened.indexOf(key),1);
    opened.splice(to,0,key);
    paint();
    buttons.get(key).focus();
  }
  function selectNoteView(key) {
    if (catalog.get(key)?.kind==="note") document.dispatchEvent(new Event("note-view-selected"));
  }
  function select(key) {
    selectNoteView(key);
    if (!pair.includes(key)) pair=[];
    active=key;
    reveal();
    layout();
    save();
  }
  for (const type of ["wheel","pointerdown","keydown"]) {
    stage.addEventListener(type,()=>{
      if (pending && (pending.active!==active || pending.pair?.length!==pair.length)) save();
    },{passive:true});
  }
  stage.addEventListener("focusin",e=>{
    const pane=e.target.closest(".reading-view");
    if (!pane || pane.hidden || pane.hasAttribute("data-active")) return;
    if (pane===main) select(owner);
    else for (const [key,view] of views) if (pane===view.el) select(key);
  });
  function paint(persist=true) {
    const focused=document.activeElement;
    const previous=[...buttons].find(([,b])=>b===focused || b.nextElementSibling===focused);
    buttons.clear();
    tabs.replaceChildren();
    strip.hidden=!opened.length || opened.length===1 && opened[0]===owner;
    for (const key of opened) {
      const item=catalog.get(key);
      const group=document.createElement("div");
      group.className="tab-group";
      const b=action("view-tab",item.title+(key===owner?" · 当前问答书":""),item.kind==="book"?"book":"page");
      b.dataset.kind=item.kind;
      b.toggleAttribute("data-owner",key===owner);
      const label=document.createElement("span");
      label.textContent=item.title;
      b.append(label);
      buttons.set(key,b);
      b.onclick=()=>select(key);
      const close=action("close-view","关闭 "+item.title,"close");
      close.onclick=()=>{remove(key);paint();focusActive()};
      b.onkeydown=e=>{
        if (e.key==="Delete") return close.click();
        if (!["ArrowLeft","ArrowRight","Home","End"].includes(e.key)) return;
        e.preventDefault();
        const step=e.key==="ArrowLeft"?-1:1;
        const dest=e.key==="Home"?0:e.key==="End"?opened.length-1:
          clamp(opened.indexOf(key)+step,0,opened.length-1);
        if (e.shiftKey) moveTab(key,dest);
        else {select(opened[dest]);focusActive()}
      };
      group.append(b,close);
      tabs.append(group);
    }
    layout();
    if (previous && !strip.hidden) {
      const tab=buttons.get(previous[0]);
      const target=focused===previous[1]?tab:tab?.nextElementSibling;
      target?.focus({preventScroll:true});
    }
    if (persist) save();
  }
  function open(key,side) {
    if (!catalog.has(key)) return;
    selectNoteView(key);
    if (!opened.includes(key)) opened.push(key);
    const other=active===key ? pair.find(k=>k!==key) || opened.find(k=>k!==key) : active;
    pair=side==="tab" || !other ? [] : side==="left"?[key,other]:[other,key];
    active=key;
    reveal();
    paint();
    focusActive();
  }
  function choices(key) {
    const actions=[["tab","标签打开","new",()=>open(key,"tab")]];
    if (opened.some(k=>k!==key)) {
      actions.push(["left","在左侧并读","left",()=>open(key,"left")],
        ["right","在右侧并读","right",()=>open(key,"right")]);
    }
    return actions;
  }
  arrange.onclick=()=>{
    const actions=choices(active);
    if (pair.length) actions.push(["swap","交换左右","restore",()=>{pair.reverse();paint()}]);
    if (opened.length>1) actions.push(["first","移到标签首位","arrow",()=>moveTab(active,0)]);
    if (!opened.includes(owner) && owner) actions.push(["owner","打开当前问答书","book",()=>open(owner,"tab")]);
    choose(title(active),actions);
  };

  function showCurrent() {
    if (!owner) return;
    if (!opened.includes(owner)) opened.push(owner);
    if (!pair.includes(owner)) pair=[];
    active=owner;
    paint();
  }
  document.addEventListener("show-current-book",showCurrent);
  document.addEventListener("desk-go",e=>{if (e.detail==="reader") showCurrent()});
  document.addEventListener("reset-columns",()=>{columns.arrange();save()});
  document.addEventListener("account-clearing",reset);
  document.addEventListener("book-changed",()=>{
    const next=state.selectedBook && keyOf("book",state.selectedBook);
    if (next===owner || next && !catalog.has(next)) return;
    const old=owner;
    owner=next;
    if (!next) {
      opened=opened.filter(k=>catalog.get(k)?.kind==="note");
      active=opened[0];
      pair=[];
      paint();
      return;
    }
    if (!old) return restore();
    pending=null;
    discard(next);
    if (opened.includes(old)) {
      if (opened.length>1 && catalog.has(old)) {
        document.dispatchEvent(new Event("reader-loading"));
        const previous=createCompanion(catalog.get(old),state.bookFullText);
        views.set(old,previous);
        stage.append(previous.el);
      } else remove(old);
    }
    showCurrent();
  });

  document.addEventListener("note-unreadable",e=>{
    for (const [key,item] of catalog) {
      if (item.kind==="note" && item.id===e.detail) suspendNote(key,item);
    }
    layout();
  });
  document.addEventListener("view-catalog",e=>{
    const {kind,items,complete,skipped}=e.detail;
    const authoritative=kind==="note" && complete===true && skipped===0;
    const before=kind==="note" && owner && (pending || snapshot());
    const live=new Set();
    for (const item of items) {
      const id=kind==="book"?item.name:item.id;
      if (!id || typeof id!=="string") continue;
      const key=keyOf(kind,kind==="note"?item.ref:id);
      const revision=JSON.stringify([item.size,item.mtime,item.created,item.updated_at,item.updated,item.doc_id]);
      if (catalog.get(key)?.unverified || catalog.get(key)?.revision!==revision) {
        discard(key);
        if (kind==="book") bookTextCache.delete(id);
      }
      const name=kind==="book"?id.replace(/\.[^.]+$/,""):item.title;
      catalog.set(key,{kind,id,ref:item.ref,revision,title:name || id,doc:item.doc_id});
      live.add(key);
    }
    for (const [key,item] of catalog) {
      if (item.kind!==kind || live.has(key)) continue;
      if (kind==="note" && !authoritative) {
        suspendNote(key,item);
        continue;
      }
      catalog.delete(key);
      remove(key);
      if (kind==="book") bookTextCache.delete(item.id);
    }
    if (before && before.owner===owner && before.opened.some(noteKey)) {
      if (authoritative) before.opened=before.opened.filter(k=>!noteKey(k) || live.has(k));
      restoreViews(before);
    } else if (catalog.has(owner) || kind==="note" && !owner) paint(false);
  });

  const keyFor=el=>el.dataset.noteId?keyOf("note",el.dataset.noteRef):keyOf("book",el.dataset.name);
  function populate(list) {
    for (const row of list.children) {
      const source=row.querySelector(".book-select,[data-note-id]");
      if (!source || row.querySelector(".open-view")) continue;
      const key=keyFor(source);
      const item=catalog.get(key);
      if (!item) continue;
      const trigger=action("open-view","打开方式 · "+item.title,"split");
      trigger.setAttribute("aria-haspopup","dialog");
      trigger.onclick=()=>{if(catalog.has(key)) choose(title(key),choices(key))};
      source.after(trigger);
    }
  }
  for (const list of [$("#book-list"),$("#notes-list")])
    new MutationObserver(()=>populate(list)).observe(list,{childList:true});

  function identify(target,pointer) {
    const header=target.closest(".shelf-head,#reader .bar,#assistant .bar");
    const heading=pointer!=="touch" && target.closest("[data-shelf],[data-go]");
    if (header && header.querySelector(".move-column").offsetWidth &&
        (heading || !target.closest("button") || target.closest(".move-column")))
      return {column:header.parentElement.id};
    const tab=target.closest(".view-tab");
    if (tab) return {key:opened[[...buttons.values()].indexOf(tab)],fromTab:true};
    const source=target.closest(".book-select,[data-note-id]");
    if (source && pointer!=="touch" && stage.clientWidth) return {key:keyFor(source)};
  }
  bindDocking(grid,identify,(item,x,y)=>{
    if (item.column) return columns.locate(item.column,x,y);
    const {key}=item;
    if (!catalog.has(key)) return;
    if (item.fromTab) {
      for (const [other,b] of buttons) {
        const r=b.parentElement.getBoundingClientRect();
        if (other!==key && contains(r,x,y)) return {
          left:r.left,top:r.top,width:r.width,height:r.height,label:"移动标签",
          run:()=>moveTab(key,opened.indexOf(other))
        };
      }
    }
    const box=stage.getBoundingClientRect();
    if (!contains(box,x,y)) return;
    const part=(x-box.left)/box.width;
    const both=canSplit() && opened.some(k=>k!==key);
    const side=!both?"tab":part<1/3?"left":part>2/3?"right":"tab";
    const fraction=clamp(ratio,minimum()/box.width,1-minimum()/box.width);
    const width=box.width*(side==="tab"?1:side==="left"?fraction:1-fraction);
    const prefix={tab:"新标签",left:"左侧并读",right:"右侧并读"}[side];
    return {left:side==="right"?box.right-width:box.left,top:box.top,width,height:box.height,
      label:prefix+" · "+title(key),run:()=>open(key,side)};
  });
}
