import { button, byId as $, describe, downloadNote, draftSlot, notifyUndo, operation, readJournal, shortTitle, writeJournal } from "./journal.js";
import { icon } from "./illustrations.js";
import { setSelectedBook, showToast } from "./library.js";
import { paintRich } from "./markdown.js";
import { closeNoteSheet, refreshNotes } from "./notes.js";
import { state } from "./state.js";

const sheet=$("note-sheet"), page=$("journal-page"), pane=$("journal-list");
const paper=$("journal-paper"), bar=$("journal-bar"), scroll=$("journal-scroll");
const source=$("note-sheet-path"), title=$("note-sheet-title"), body=$("note-sheet-body");
const launcher=$("open-journal"), app=document.querySelector(".app");
const visible=()=>sheet.classList.contains("open");
const narrow=()=>matchMedia("(max-width:739px)").matches;
const node=(tag,cls,text="")=>{
  const el=document.createElement(tag);
  el.className=cls;
  el.textContent=text;
  return el;
};
let current, writing, ticket=0, sequence=0, loading, draft, busy=false, previous, timer;
const filter={q:"",book:"",tag:"",sort:"updated",trash:false,offset:0};

function date(value) {
  const time=new Date(value);
  return Number.isNaN(+time) ? "" : time.toLocaleString("zh-CN",{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
}

function status(text,error=false) {
  const el=$("journal-status");
  el.textContent=text;
  el.classList.toggle("problem",error);
}

function choices(id,label,values) {
  const select=$(id);
  select.replaceChildren(new Option(label,""),...values.map(v=>new Option(v,v)));
  select.value=values.includes(filter[select.name]) ? filter[select.name] : "";
}

function row(item,action) {
  const el=button("",item.title,action);
  el.className="journal-row";
  el.replaceChildren();
  const name=node("strong","",item.title);
  if (item.pinned) name.insertAdjacentHTML("afterbegin",icon("pin"));
  el.append(name,node("span","",(item.preview || "").replace(/(^|\s)#{1,6}\s+/gu,"$1").replaceAll("**","")),node("small","",
    [date(item.updated),item.tags?.map(t=>"#"+t).join(" ")].filter(Boolean).join("   ")));
  el.setAttribute("aria-current",String(item.id===current?.id));
  el.dataset.id=item.id;
  return el;
}

async function list(auto=false) {
  if (!visible()) return;
  const key=++sequence, root=$("journal-rows");
  root.setAttribute("aria-busy","true");
  try {
    const data=await readJournal(filter);
    if (key!==sequence) return;
    const focused=root.contains(document.activeElement);
    if (!data.notes.length && filter.offset) {
      filter.offset=0;
      return list(auto);
    }
    choices("journal-book","所有书籍",data.books);
    choices("journal-tag","全部标签",data.tags);
    $("journal-count").textContent=data.total;
    const rows=data.notes.map(n=>row(n,()=>load(n.id)));
    const pager=node("div","journal-pager");
    for (const step of [-50,50]) {
      if (filter.offset+step<0 || filter.offset+step>=data.total) continue;
      pager.append(button("",step<0?"上一页":"下一页",()=>{filter.offset+=step;list();}));
    }
    const empty=filter.tag || filter.book || filter.q ? "没有匹配的笔记" : filter.trash ? "回收站是空的" : "还没有笔记";
    root.replaceChildren(...rows.length ? rows : [node("p","journal-empty",empty)],pager);
    if (focused) (root.querySelector('[aria-current="true"]') || $("journal-search")).focus();
    if (data.skipped) root.prepend(node("p","problem",data.skipped+" 份笔记暂时无法读取"));
    if (auto && !writing && !current && rows.length && !narrow()) load(data.notes[0].id,false);
    else if (!current && !writing && !loading) emptyPage();
  } catch (error) {
    if (key===sequence) root.replaceChildren(node("p","problem",describe(error)),button("","重试",()=>list(auto)));
  } finally {
    if (key===sequence) root.removeAttribute("aria-busy");
  }
}

function focusRow() {
  for (const el of pane.querySelectorAll(".journal-row")) {
    el.setAttribute("aria-current",String(current?.id===el.dataset.id));
  }
}

function actions(...items) {
  $("journal-actions").replaceChildren(...items);
  $("journal-actions").hidden=!items.length;
}

function emptyPage() {
  actions();
  status("");
  source.replaceChildren();
  title.textContent=filter.trash?"回收站":"我的笔记";
  body.replaceChildren(node("p","",filter.trash?"选择笔记以恢复":"选择一篇笔记，或开始写作。"));
  focusRow();
}

function originButton(o,i) {
  const name=o.turn && o.label?o.label:o.doc+(o.page?" · 第 "+o.page+" 页":o.turn?" · 回答 "+(i+1):"");
  const el=button(o.turn?"chat":"book",name,()=>jump(o),true);
  el.title=o.turn && o.label?o.doc+" · 回到回答":name;
  return el;
}

function tools(note) {
  const entries=[];
  if (!note.trashed) {
    const edit=button("new","编辑",()=>start(note),true);
    edit.className="journal-primary";
    entries.push(edit,button("pin",note.pinned?"取消置顶":"置顶",()=>savePin(note)));
    entries[1].setAttribute("aria-pressed",String(note.pinned));
  } else {
    entries.push(button("restore","恢复",()=>mutate(note,"recover"),true));
  }
  entries.push(button("download","导出 Markdown",()=>exportNote(note)));
  if (!note.trashed) {
    entries.push(button("history","版本历史",()=>history(note)),button("trash","移到回收站",()=>mutate(note,"trash")));
  }
  actions(...entries);
}

function display(note) {
  current=note;
  paper.classList.remove("editing");
  source.replaceChildren();
  const meta=node("div","journal-properties",date(note.updated || note.created));
  for (const tag of note.tags || []) meta.append(node("span","","#"+tag));
  source.append(meta);
  const links=note.origins?.length ? note.origins : note.doc_id ? [{doc:note.doc_id}] : [];
  if (links.length) {
    const targets=node("div","journal-origins");
    links.forEach((o,i)=>targets.append(originButton(o,i)));
    source.append(targets);
  }
  title.textContent=note.title;
  paintRich(body,note.body,{hits:[]});
  scroll.scrollTop=0;
  status("");
  tools(note);
  focusRow();
}

async function load(id,focus=true) {
  if (busy) return;
  leaveEditor();
  const key=++ticket;
  loading=id;
  if (focus) sheet.classList.add("show-page");
  actions();
  status("正在打开…");
  try {
    const {note}=await readJournal({note_id:id});
    if (key!==ticket || note.id!==id) return;
    display(note);
    if (focus) scroll.focus({preventScroll:true});
  } catch (error) {
    if (key!==ticket) return;
    current=null;
    emptyPage();
    status(describe(error),true);
  } finally {
    if (key===ticket) loading=null;
  }
}

function backToList() {
  leaveEditor();
  sheet.classList.remove("show-page");
  (pane.querySelector('.journal-row[aria-current="true"]') || $("journal-search")).focus();
}

function toolbar() {
  const listBtn=button("left","笔记列表",()=>{
    if (busy) return;
    backToList();
  });
  listBtn.id="journal-show";
  const group=node("div","journal-tools");
  group.id="journal-actions";
  const info=node("div","journal-status");
  info.setAttribute("role","status");
  info.id="journal-status";
  page.append(info);
  const close=$("close-note-sheet");
  close.setAttribute("aria-label","返回阅读");
  close.title="返回阅读";
  close.innerHTML=icon("close");
  bar.replaceChildren(listBtn,group,close);
  scroll.tabIndex=0;
}

function exportNote(note) {
  const links=(note.origins || []).map(o=>o.doc+(o.page?" · 第 "+o.page+" 页":""));
  const props="---\ntitle: "+JSON.stringify(note.title)+"\ntags: "+JSON.stringify(note.tags || [])+
    "\nsources: "+JSON.stringify([...new Set(links.length?links:[note.doc_id].filter(Boolean))])+"\n---\n\n";
  const a=downloadNote(props+"# "+note.title+"\n\n"+note.body+"\n");
  a.download=note.title.replace(/[\\/:*?"<>|]/g,"_")+".md";
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
}

function draftButton() {
  const has=!!draft?.read();
  $("journal-draft").hidden=!has;
}

function cache() {
  if (!writing) return true;
  const value={title:$("journal-title").value,body:$("journal-text").value,tags:$("journal-tags").value,
    id:current?.id,base:current?.version,pinned:current?.pinned,operation:writing.operation};
  writing.dirty=true;
  const ok=draft.save(value);
  if (!ok) status("当前浏览器无法保留草稿，请先保存。",true);
  draftButton();
  return ok;
}

function leaveEditor() {
  if (!writing) return;
  if (writing.dirty) cache();
  writing=null;
  paper.classList.remove("editing");
  if (current) display(current);
  else emptyPage();
}

function start(note=null,recovered=null) {
  if (busy || writing) return;
  if (!note && filter.trash) switchList(false);
  const previousDraft=draft.read();
  if (previousDraft && !recovered) {
    sheet.classList.add("show-page");
    status("有未保存的草稿");
    actions(button("","继续草稿",recoverDraft),button("","放弃草稿",()=>{
      draft.clear();draftButton();start(note);
    }),button("","取消",()=>current?display(current):emptyPage()));
    return;
  }
  ticket++;
  loading=null;
  current=note;
  sheet.classList.add("show-page");
  paper.classList.add("editing");
  source.replaceChildren();
  const name=node("input",""), tags=node("input",""), text=node("textarea","");
  for (const [el,key,placeholder,value] of [[name,"title","标题",recovered?.title??note?.title],
      [tags,"tags","添加标签，用逗号分隔",recovered?.tags??note?.tags?.join("，")],
      [text,"text","写下你的想法…",recovered?.body??note?.body]]) {
    el.id="journal-"+key;
    el.placeholder=placeholder;
    el.setAttribute("aria-label",placeholder);
    el.value=value || "";
    el.oninput=()=>{writing.operation=null;status("");cache();};
  }
  name.maxLength=256;
  text.maxLength=1000000;
  title.replaceChildren(name);
  source.append(tags);
  const preview=node("div","md-body");
  preview.hidden=true;
  body.replaceChildren(text,preview);
  const toggle=button("","预览",()=>{
    text.hidden=!text.hidden;
    preview.hidden=!text.hidden;
    toggle.textContent=text.hidden?"继续编辑":"预览";
    if (text.hidden) paintRich(preview,text.value,{hits:[]});
    else text.focus();
  });
  const save=button("tick","保存",()=>saveEditor(),true);
  save.className="journal-primary";
  save.id="journal-save";
  const cancel=button("","取消",()=>{
    if (busy) return;
    if (writing.dirty) {
      status("保留草稿，还是放弃本次修改？");
      actions(button("","保留草稿",leaveEditor),button("","放弃修改",()=>{
        draft.clear();writing.dirty=false;draftButton();leaveEditor();
      }),button("","继续编辑",()=>{actions(toggle,cancel,save);status("");}));
    } else leaveEditor();
  });
  actions(toggle,cancel,save);
  writing={operation:recovered?.operation,dirty:!!recovered};
  status(recovered?"已恢复本页草稿":"");
  focusRow();
  scroll.scrollTop=0;
  (note?text:name).focus();
}
async function recoverDraft() {
  const held=draft.read();
  if (!held || busy) return;
  leaveEditor();
  const key=++ticket;
  try {
    const note=held.id?(await readJournal({note_id:held.id})).note:null;
    if (key!==ticket) return;
    if (note && (note.version!==held.base || note.trashed)) {
      start(null,{...held,operation:null});
      status("原笔记已变化。草稿将另存为新笔记。");
    } else start(note,held);
  } catch (error) {
    if (key===ticket) status(describe(error),true);
  }
}

async function saveEditor() {
  if (!writing || busy) return;
  const content=$("journal-text").value.trim();
  if (!content) return status("请填写笔记正文。",true);
  const name=$("journal-title").value.trim() || shortTitle(content);
  const tags=$("journal-tags").value.split(/[，,\n]/).map(t=>t.trim()).filter(Boolean);
  writing.operation??=operation(current?"edit":"create",{title:name,body:content,tags,
    base:current?.version,pinned:!!current?.pinned});
  cache();
  await mutate(current,writing.operation.action,writing.operation);
}

function savePin(note) {
  return mutate(note,"edit",operation("edit",{base:note.version,body:note.body,
    title:note.title,tags:note.tags,pinned:!note.pinned}));
}

async function mutate(note,action,payload=operation(action,{base:note.version})) {
  if (busy) return;
  const key=++ticket, owner=state.currentUser;
  busy=true;
  const saving=writing;
  const slot=draft;
  pane.inert=paper.inert=bar.inert=true;
  status("正在保存…");
  try {
    const row=await writeJournal(note?.id,payload);
    if (owner!==state.currentUser) return;
    if (saving && slot.read()?.operation?.op_id===payload.op_id) slot.clear();
    notifyUndo(action==="trash"?"已移到回收站":action==="recover"?"已恢复":"笔记已保存",
      [{note:row,base:action==="recover"?null:note?.version}]);
    refreshNotes();
    if (key!==ticket) return;
    writing=null;
    draftButton();
    paper.classList.remove("editing");
    busy=false;
    if (row.trashed!==filter.trash) {
      current=null;
      sheet.classList.remove("show-page");
      emptyPage();
      list(true);
    } else {
      list();
      await load(row.id);
    }
  } catch (error) {
    if (key!==ticket) return;
    status(describe(error),true);
    if (error.status===409 && saving) {
      actions(button("","另存副本",()=>{
        current=null;writing.operation=null;saveEditor();
      }),button("","查看最新版",()=>load(note.id)));
    }
  } finally {
    if (owner===state.currentUser) {
      busy=false;
      pane.inert=paper.inert=bar.inert=false;
      if (visible() && document.activeElement===document.body) {
        if (writing) $("journal-text").focus();
        else (narrow() && !sheet.classList.contains("show-page") ? $("journal-search") : scroll).focus();
      }
    }
  }
}

async function history(note,offset=0) {
  const key=++ticket;
  status("正在读取…");
  try {
    const data=await readJournal({note_id:note.id,history:true,offset});
    if (key!==ticket) return;
    if (note.version!==data.note.version) return load(note.id);
    title.textContent="版本历史";
    source.textContent=note.title;
    body.replaceChildren();
    if (!data.history.length) body.append(node("p","","还没有历史版本"));
    for (const [index,h] of data.history.entries()) {
      const item=row(h,async()=>{
        const previewKey=++ticket;
        try {
          const past=await readJournal({note_id:note.id,version:h.version});
          if (previewKey!==ticket) return;
          display(past.note);
          current=note;
          actions(button("","返回历史",()=>history(note,offset)),
            button("restore","恢复此版",()=>mutate(note,"restore",operation("restore",{base:note.version,target:h.version})),true));
          status("正在预览历史版本");
        } catch (e) { if (previewKey===ticket) status(describe(e),true); }
      });
      item.removeAttribute("aria-current");
      item.querySelector("small").prepend("前 "+(offset+index+1)+" 版 · ");
      body.append(item);
    }
    if (offset) body.append(button("","上一页",()=>history(note,offset-50)));
    if (data.more) body.append(button("","下一页",()=>history(note,offset+50)));
    actions(button("","返回笔记",()=>display(note)));
    status("");
    scroll.scrollTop=0;
  } catch (e) { if (key===ticket) status(describe(e),true); }
}

async function jump(origin) {
  if (![...document.querySelectorAll(".book-select")].some(el=>el.dataset.name===origin.doc)) {
    return status("原书已不在书库中。",true);
  }
  const owner=state.currentUser;
  closeNoteSheet();
  if (state.selectedBook!==origin.doc) await setSelectedBook(origin.doc);
  else document.dispatchEvent(new Event("show-current-book"));
  const token=state.bookSwitchToken;
  const valid=()=>state.currentUser===owner && state.selectedBook===origin.doc && state.bookSwitchToken===token && !visible();
  const go=detail=>document.dispatchEvent(new CustomEvent("desk-go",{detail}));
  if (!valid()) return;
  go("reader");
  const wait=async check=>{
    for (let i=0;i<60 && valid();i++) {
      const found=check();
      if (found) return found;
      await new Promise(resolve=>setTimeout(resolve,80));
    }
  };
  if (origin.edition || origin.page) {
    await wait(()=>state.reading?.doc===origin.doc && state.reading?.version);
    if (!valid()) return;
    if (origin.edition && origin.edition!==state.reading?.version) {
      return showToast("原书版本已变化，已打开当前版本。","err");
    }
  }
  if (origin.page) {
    const btn=await wait(()=>!$("view-original").disabled && state.bookPageTotal>=origin.page && $("view-original"));
    if (!valid()) return;
    if (!btn) return showToast("原页暂时不可用。","err");
    state.bookPageCurrent=origin.page;
    return btn.click();
  }
  if (!origin.session || !origin.turn) return;
  const link=await wait(()=>[...document.querySelectorAll(".session-item")].find(el=>el.dataset.session===origin.session));
  if (!link || !valid()) {
    if (valid()) showToast("原会话不可用，已打开书籍。","err");
    return;
  }
  if (state.currentSessionId!==origin.session) link.querySelector(".session-main").click();
  const answer=await wait(()=>state.currentSessionId===origin.session &&
    [...document.querySelectorAll(".assistant-turn")].find(el=>el.dataset.noteTurn===origin.turn));
  if (!valid() || state.currentSessionId!==origin.session) return;
  go("chat");
  if (!answer) return showToast("未找到原回答。","err");
  state.stickToBottom=false;
  answer.scrollIntoView({block:"center"});
  answer.querySelector(".clip-note")?.focus({preventScroll:true});
}

function switchList(trash) {
  if (busy) return;
  leaveEditor();
  ++ticket;
  loading=current=null;
  Object.assign(filter,{trash,q:"",offset:0,tag:"",book:""});
  $("journal-search").value="";
  $("journal-trash").setAttribute("aria-pressed",String(trash));
  $("journal-trash").textContent=trash?"返回笔记":"回收站";
  $("journal-heading").textContent=trash?"回收站":"我的笔记";
  sheet.classList.remove("show-page");
  emptyPage();
  list(true);
}

function initList() {
  pane.innerHTML='<header><h2 id="journal-heading">我的笔记</h2><span id="journal-count"></span></header>'+
    '<label class="journal-query">'+icon("search")+'<input id="journal-search" type="search" placeholder="搜索标题、正文、标签" aria-label="搜索笔记"></label>'+
    '<div class="journal-filters"><select id="journal-book" name="book" aria-label="按书籍筛选"></select>'+
    '<select id="journal-tag" name="tag" aria-label="按标签筛选"></select>'+
    '<select id="journal-sort" name="sort" aria-label="排序"><option value="updated">最近修改</option><option value="created">最近创建</option><option value="title">按标题</option></select></div>'+
    '<button id="journal-draft" hidden>继续未保存的草稿</button><div id="journal-rows"></div>'+
    '<footer><button id="journal-trash">回收站</button><button id="journal-exit">返回阅读</button></footer>';
  const add=button("plus","新建",()=>{if (!busy) {leaveEditor();start();}},true);
  add.id="journal-new";
  add.className="journal-primary";
  pane.firstElementChild.append(add);
  $("journal-draft").onclick=recoverDraft;
  $("journal-trash").onclick=()=>switchList(!filter.trash);
  $("journal-exit").onclick=closeNoteSheet;
  $("journal-search").oninput=e=>{
    filter.q=e.target.value;
    filter.offset=0;
    clearTimeout(timer);
    ++sequence;
    timer=setTimeout(()=>list(),140);
  };
  for (const el of pane.querySelectorAll("select")) el.onchange=()=>{
    filter[el.name]=el.value;
    filter.offset=0;
    list();
  };
}

export function bindNotebook() {
  toolbar();
  initList();
  const open=(note=null)=>{
    if (!state.currentUser || busy) return;
    draft=draftSlot("notebook");
    previous=document.activeElement;
    sheet.classList.add("open");
    sheet.classList.toggle("show-page",!!note);
    sheet.setAttribute("aria-hidden","false");
    launcher.setAttribute("aria-pressed","true");
    current=note;
    Object.assign(filter,{trash:false,q:"",book:"",tag:"",offset:0});
    $("journal-search").value="";
    $("journal-trash").textContent="回收站";
    $("journal-heading").textContent="我的笔记";
    $("journal-trash").setAttribute("aria-pressed","false");
    draftButton();
    if (note) display(note);
    else emptyPage();
    list(!note);
    (note?scroll:$("journal-search")).focus();
  };
  state.journalOpen=open;
  state.journalClose=()=>{
    clearTimeout(timer);
    ++ticket; ++sequence;
    writing=current=loading=null;
    paper.classList.remove("editing");
    launcher.setAttribute("aria-pressed","false");
    $("journal-rows").replaceChildren();
    actions();
    status("");
    sheet.classList.remove("show-page");
    if (previous?.isConnected) previous.focus({preventScroll:true});
    previous=null;
  };
  launcher.onclick=()=>{if (!visible()) open();};
  $("manage-journal").onclick=()=>open();
  for (const item of app.querySelectorAll(".primary [data-go]")) {
    item.addEventListener("click",()=>{if (visible()) closeNoteSheet();},true);
  }
  document.addEventListener("keydown",event=>{
    if (!visible() || $("settings").open || document.querySelector("dialog[open]")) return;
    if (event.key==="Escape") {
      event.preventDefault();
      if (writing) {leaveEditor();scroll.focus();}
      else if (narrow() && sheet.classList.contains("show-page")) backToList();
      else closeNoteSheet();
    }
    if (writing && (event.ctrlKey || event.metaKey) && event.key.toLowerCase()==="s") {
      event.preventDefault();saveEditor();
    }
  },true);
  document.addEventListener("account-clearing",()=>{
    busy=false;
    pane.inert=paper.inert=bar.inert=false;
    draft=null;
    $("journal-search").value="";
    $("journal-tag").replaceChildren();
    $("journal-book").replaceChildren();
  });
  document.addEventListener("notebook-change",event=>{
    if (!visible()) return;
    if (current?.id!==event.detail || writing) return list();
    current=null;
    emptyPage();
    list(true);
  });
}
