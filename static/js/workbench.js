import { bindSplits, keys, measure, placeRect, replace, restoreTree, splitAt, without } from "./split-layout.js";
import { accountKey, currentBookTitle, readerBody, state, bookTextCache } from "./state.js";
import { action, bindChoices, bindColumns, bindDocking, contains } from "./docking.js";
import { createCompanion } from "./reading-view.js";

const keyOf=(kind,id)=>JSON.stringify([kind,id]);
const $=s=>document.querySelector(s);
const clamp=(value,min,max)=>Math.max(min,Math.min(max,value));

export function bindWorkbench(reveal,available,readingChanged) {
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
  const more=action("all-tabs","全部标签","more");
  more.textContent="⋯";
  const exit=action("exit-split","退出分屏，保留标签","page");
  exit.textContent="退出分屏";
  strip.append(tabs,more,exit,arrange);
  const stage=document.createElement("div");
  stage.id="reading-stage";
  const main=document.createElement("section");
  main.className="reading-view";
  main.setAttribute("aria-label","当前书");
  const splits=bindSplits(stage,layout,save);
  main.append(readerBody,$(".progress-bar"));
  stage.append(main);
  $("#reader .bar").append(strip);
  reader.append(stage);

  const choose=bindChoices();
  const columns=bindColumns(grid,choose,save);
  const catalog=new Map(),views=new Map(),buttons=new Map();
  let owner="",active="",opened=[],tree=null,pending;
  let ready=false, previousTree=null;
  const storageKey=()=>accountKey("view-set-v1");
  const title=key=>catalog.get(key)?.title || "";
  function snapshot() {
    return {owner,active,opened:[...opened],tree,order:columns.order};
  }
  function save() {
    if (!state.currentUser || !owner && !opened.length && !ready) return;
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
    const saved=Array.isArray(data.opened)?[...new Set(data.opened)]:[];
    const deferred=saved.filter(key=>!catalog.has(key) && noteKey(key));
    pending=deferred.length?data:null;
    opened=saved.filter(key=>catalog.has(key));
    if (!opened.length && owner) opened=[owner];
    tree=restoreTree(data,opened);
    active=opened.includes(data.active)?data.active:keys(tree)[0] || opened[0];
    paint(!pending);
  }
  function restore() {
    let data;
    try { data=JSON.parse(sessionStorage.getItem(storageKey())); } catch {}
    if (data?.owner!==owner) return restoreViews({opened:[owner]});
    columns.arrange(data.order);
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
    const member=keys(tree).includes(key);
    tree=without(tree,key);
    if (active===key) active=(member && keys(tree)[0]) || opened[i] || opened.at(-1);
    if (!opened.length && owner && catalog.has(owner)) opened=[active=owner];
  }
  function reset() {
    previousTree=null;
    ready=false;
    state.clearReferenceMark();
    splits.finish();
    for (const key of views.keys()) discard(key);
    opened=[];
    tree=null;
    active=owner="";
    pending=null;

    catalog.clear();
    columns.arrange();
    paint();
  }

  function bounds() {
    const {width,height}=stage.getBoundingClientRect();
    return {left:0,top:0,width,height};
  }
  function unit() {
    const size=parseFloat(getComputedStyle(stage).fontSize);
    return {width:Math.max(222,13*size),height:Math.max(206,10*size)};
  }
  function geometry() {
    const rect=bounds(),min=unit();
    const group=keys(tree).includes(active) && measure(tree,rect,min);
    return group || measure(active || "empty",rect,min);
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
    const {panes,bars}=geometry();
    const shown=[...panes.keys()];
    exit.hidden=!bars.length;
    stage.classList.toggle("parallel",!!bars.length);
    splits.draw(bars);
    main.hidden=!!active && !shown.includes(owner);
    main.toggleAttribute("data-active",active===owner);
    labelPane(main,owner);
    if (!main.hidden) placeRect(main,panes.get(owner) || bounds());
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
      if (!el.hidden) placeRect(el,panes.get(key));
    }
    reader.toggleAttribute("data-reference",active!==owner);
    const source=active!==owner && views.get(active)?.original || null;
    document.dispatchEvent(new CustomEvent("reading-reference",{detail:source}));
    const heading=main.hidden?active:owner;
    const name=title(heading) || "正文阅读";
    if (currentBookTitle.textContent!==name) currentBookTitle.textContent=name;
    currentBookTitle.title=catalog.get(heading)?.kind==="note"?name:catalog.get(heading)?.id || "";
    for (const [key,b] of buttons) {
      b.setAttribute("aria-pressed",String(key===active));
      b.toggleAttribute("data-visible",shown.includes(key));
    }
    for (const btn of $("#notes-list").querySelectorAll("[data-note-id]"))
      btn.setAttribute("aria-current",String(keyOf("note",btn.dataset.noteRef)===active));
    revealTab();
    state.alignEditor?.();
    state.alignOriginal?.();
  }
  state.notePane=id=>{
    const pair=[...catalog].find(([,v])=>v.kind==="note" && v.id===id);
    if (pair && pair[0]!==active) open(pair[0],"tab");
    return views.get(active)?.el || main;
  };
  document.addEventListener("original-closed",revealTab);
  function revealTab() {
    if (!strip.clientWidth) return;
    const width=strip.clientWidth-arrange.offsetWidth-exit.offsetWidth-12;
    more.hidden=opened.length*104<=width || opened.length<2;
    const slots=Math.max(1,Math.floor((width-(more.hidden?0:36))/104));
    const first=clamp(opened.indexOf(active)-slots+1,0,Math.max(0,opened.length-slots));
    opened.forEach((key,i)=>{buttons.get(key).parentElement.hidden=i<first || i>=first+slots;});
  }
  new ResizeObserver(revealTab).observe(strip);
  new ResizeObserver(layout).observe(stage);
  document.addEventListener("type-changed",layout);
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
    active=key;
    reveal();
    layout();
    save();
  }
  for (const type of ["wheel","pointerdown","keydown"]) {
    stage.addEventListener(type,()=>{
      if (pending && (pending.active!==active || keys(pending.tree).length!==keys(tree).length)) save();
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
    readingChanged?.(!!active);
    if (previous && !strip.hidden) {
      const tab=buttons.get(previous[0]);
      const target=focused===previous[1]?tab:tab?.nextElementSibling;
      target?.focus({preventScroll:true});
    }
    if (persist) save();
  }
  function partner(key) {
    if (key!==active) return active;
    return keys(tree).find(k=>k!==key) || opened.find(k=>k!==key);
  }
  function open(key,side,target=partner(key)) {
    if (!catalog.has(key)) return;
    selectNoteView(key);
    if (!opened.includes(key)) opened.push(key);
    if (side!=="tab") {
      const next=splitAt(tree,target,key,side);
      if (next) tree=next;
    }
    active=key;
    reveal();
    paint();
    focusActive();
  }
  function choices(key) {
    const actions=[["tab","标签打开","new",()=>open(key,"tab")]];
    const target=partner(key);
    if (!target) return actions;
    for (const [side,name,art] of [["left","左","left"],["right","右","right"],
      ["top","上","left"],["bottom","下","right"]]) {
      const next=splitAt(tree,target,key,side);
      const space=stage.clientWidth?bounds():available();
      if (!next || !measure(next,space,unit())) continue;
      actions.push([side,"在"+name+"方并读",art,()=>open(key,side,target)]);
    }
    return actions;
  }
  exit.onclick=()=>{
    previousTree=tree;tree=null;paint();focusActive();
  };
  more.onclick=()=>choose("全部标签",opened.map((key,i)=>["view-"+i,title(key),
    catalog.get(key).kind==="note"?"page":"book",()=>{select(key);focusActive();}]));
  function substitute(target,key) {
    if (!keys(tree).includes(target) || keys(tree).includes(key) || !catalog.has(key)) return;
    tree=replace(tree,target,key);
    open(key,"tab");
  }
  arrange.onclick=()=>{
    const actions=choices(active);
    if (geometry().bars.length) {
      actions[0]=["tab","仅看此页","page",exit.onclick];
      const other=[...catalog.keys()].filter(k=>!keys(tree).includes(k) && !catalog.get(k).unverified);
      if (other.length) actions.push(["replace","替换当前窗格","book",()=>choose("替换当前窗格",
        other.map((key,i)=>["pick-"+i,title(key),catalog.get(key).kind==="note"?"page":"book",()=>substitute(active,key)]))]);
      actions.push(["swap",tree.axis==="x"?"交换左右":"交换上下","restore",()=>{
        tree={...tree,a:tree.b,b:tree.a,ratio:1-tree.ratio};paint();
      }]);
    }
    if (previousTree && !geometry().bars.length && keys(previousTree).every(k=>opened.includes(k)) &&
        measure(previousTree,bounds(),unit())) actions.push(["restore","恢复分屏","restore",()=>{
      tree=previousTree;previousTree=null;
      if (!keys(tree).includes(active)) active=keys(tree)[0];
      paint();focusActive();
    }]);
    if (opened.length>1) actions.push(["first","移到标签首位","arrow",()=>moveTab(active,0)]);
    if (!opened.includes(owner) && owner) actions.push(["owner","打开当前问答书","book",()=>open(owner,"tab")]);
    choose(title(active),actions);
  };

  let referenceMark;
  state.clearReferenceMark=()=>{
    if (referenceMark?.isConnected) referenceMark.replaceWith(document.createTextNode(referenceMark.textContent));
    referenceMark=null;
  };
  state.canLocateReference=({doc,version,text})=>{
    const key=keyOf("book",doc), item=catalog.get(key);
    return !!item && key!==owner && (!item.version || item.version===version) &&
      bookTextCache.versions.get(doc)===version && bookTextCache.get(doc)===text &&
      (!views.has(key) || views.get(key).matches(version,text));
  };
  state.locateReference=source=>{
    if (!state.canLocateReference(source)) return false;
    const {doc,version,text,range,page}=source;
    const key=keyOf("book",doc);
    if (!views.has(key)) {
      const view=createCompanion(catalog.get(key),text,version);
      views.set(key,view);
      stage.append(view.el);
    }
    state.clearReferenceMark();
    reveal(true);
    open(key,"tab");
    referenceMark=views.get(key).locate(range);
    if (!referenceMark) return false;
    document.dispatchEvent(new CustomEvent("source-page",{detail:{doc,version,page}}));
    return true;
  };

  function showCurrent() {
    if (!owner) return;
    if (!opened.includes(owner)) opened.push(owner);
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
      tree=null;
      paint();
      return;
    }
    if (!old && !opened.length) return restore();
    pending=null;
    discard(next);
    if (opened.includes(old)) {
      if (opened.length>1 && catalog.has(old)) {
        document.dispatchEvent(new Event("reader-loading"));
        const oldBook=catalog.get(old),reading=state.reading;
        const version=reading?.doc===oldBook.id?reading.version:null;
        const previous=createCompanion(oldBook,state.bookFullText,version);
        views.set(old,previous);
        stage.append(previous.el);
      } else remove(old);
    }
    showCurrent();
  });

  document.addEventListener("read-note",e=>{
    const {ref,note}=e.detail;
    const key=keyOf("note",ref);
    if (note && !note.trashed && note.id) {
      if (!catalog.has(key) || catalog.get(key).unverified) {
        discard(key);
        catalog.set(key,{kind:"note",id:note.id,ref,title:note.title,doc:note.doc_id});
      }
    }
    if (!catalog.has(key)) return;
    if (!note || keys(tree).includes(key) || !partner(key)) return open(key,"tab");
    const target=partner(key);
    reveal();
    const side=["right","bottom"].find(dir=>measure(splitAt(tree,target,key,dir),bounds(),unit()));
    open(key,side || "tab",target);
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
    const before=kind==="note" && (pending || snapshot());
    const live=new Set();
    for (const item of items) {
      const id=kind==="book"?item.name:item.id;
      if (!id || typeof id!=="string") continue;
      const key=keyOf(kind,kind==="note"?item.ref:id);
      const revision=JSON.stringify([item.size,item.mtime,item.created,item.updated_at,item.updated,item.op_id,item.doc_id,item.version]);
      let previous;
      if (catalog.get(key)?.unverified || catalog.get(key)?.revision!==revision) {
        if (kind==="note") previous=views.get(key)?.checkpoint?.();
        discard(key);
        if (kind==="book") bookTextCache.delete(id);
      }
      const name=kind==="book"?id.replace(/\.[^.]+$/,""):item.title;
      const version=kind==="book" && /^[a-f0-9]{64}$/.test(item.version)?item.version:null;
      catalog.set(key,{kind,id,ref:item.ref,revision,previous,version,title:name || id,doc:item.doc_id});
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
    if (kind==="book") ready=true;
    if (!owner && !opened.length && ready && ![...catalog.values()].some(i=>i.kind==="book")) {
      restore();
      return;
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
      if (source.dataset.noteId) source.setAttribute("aria-current",String(key===active));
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
    if (!target.closest(".view-strip") && header && header.querySelector(".move-column").offsetWidth &&
        (heading || !target.closest("button") || target.closest(".move-column")))
      return {column:header.parentElement.id};
    const tab=target.closest(".view-tab");
    if (tab) {
      const key=opened[[...buttons.values()].indexOf(tab)];
      return {key,fromTab:true,card:catalog.get(key)};
    }
    const source=target.closest(".book-select,[data-note-id]");
    if (source && pointer!=="touch" && stage.clientWidth) return {key:keyFor(source),card:catalog.get(keyFor(source))};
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
    const u=x-box.left,v=y-box.top;
    const {panes}=geometry();
    const hit=[...panes].find(([,r])=>u>=r.left && u<=r.left+r.width && v>=r.top && v<=r.top+r.height);
    if (!hit) return;
    const [target,r]=hit;
    const dx=(u-r.left)/r.width,dy=(v-r.top)/r.height;
    const edges=[["left",dx],["right",1-dx],["top",dy],["bottom",1-dy]];
    const [side,distance]=edges.sort((a,b)=>a[1]-b[1])[0];
    const next=distance<.27 && target!=="empty" && splitAt(tree,target,key,side);
    const dest=next && measure(next,bounds(),unit())?.panes.get(key);
    const swap=!dest && distance>=.27 && panes.size>1 && !panes.has(key);
    const spot=dest || (swap?r:panes.get(key)) || bounds();
    const prefix=dest?{left:"左侧并读",right:"右侧并读",top:"上方并读",bottom:"下方并读"}[side]:
      swap?"替换此格":opened.includes(key)?"切换标签":"新标签";
    return {...spot,left:box.left+spot.left,top:box.top+spot.top,
      label:prefix,run:()=>swap?substitute(target,key):open(key,dest?side:"tab",target)};
  });
}
