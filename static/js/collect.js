import { button, describe, draftSlot, notifyUndo, operation, readJournal, shortTitle, writeJournal } from "./journal.js";
import { paintRich } from "./markdown.js";
import { refreshNotes } from "./notes.js";
import { state, thread } from "./state.js";

import { joinedNotes, noteContent as clips } from "./note-links.js";
import { chooseTurns } from "./select-turns.js";

export function collect(anchor) {
  if (!anchor.valid()) return;
  const options=[];
  let opener;
  for (const row of thread.querySelectorAll(".assistant-turn")) {
    const c=clips.get(row);
    if (!c?.valid()) continue;
    if (c===anchor) opener=row.querySelector(".answer-more");
    const excerpt=c.excerpt;
    options.push({question:c.question,passage:c.passage,answer:excerpt.text,excerpt,origin:c.origin,index:options.length,chosen:c===anchor,row});
  }
  if (!opener) return;
  const slot=draftSlot("collect."+JSON.stringify([state.selectedBook,state.currentSessionId]));
  const previous=draftSlot("collect");
  const legacy=previous.read();
  if (legacy?.queue?.length && legacy.doc===state.selectedBook && legacy.session===state.currentSessionId &&
      !slot.read() && slot.save(legacy)) previous.clear();
  const held=slot.read();
  if (held?.queue?.length) return previewTurns(held.options,slot,opener,held);
  chooseTurns(options,slot,opener,previewTurns);
}

function previewTurns(selected,slot,opener,held,returnToSelection,finish) {
  const dialog=document.createElement("dialog");
  dialog.className="collect";
  dialog.setAttribute("aria-labelledby","collect-label");
  dialog.innerHTML='<header><h2 id="collect-label">整理问答</h2><span id="collect-count"></span></header>'+
    '<section class="collect-view"><div class="collect-list"></div><section class="collect-content">'+
    '<div class="collect-options"><select id="collect-mode" aria-label="保存方式">'+
    '<option value="merge">合并为一篇</option><option value="separate">分开保存</option><option value="append">追加到笔记</option></select>'+
    '<label><input id="collect-pairs" type="checkbox" checked>包含问题</label></div>'+
    '<input id="collect-name" maxlength="256" aria-label="笔记标题" placeholder="笔记标题">'+
    '<div id="collect-target" hidden><input type="search" placeholder="搜索目标笔记" aria-label="搜索目标笔记">'+
    '<select aria-label="目标笔记"></select></div><div class="collect-preview md-body" tabindex="0"></div></section></section>'+
    '<footer><span role="status"></span><button id="collect-save" class="journal-primary">保存</button></footer>';
  document.body.append(dialog);
  const get=q=>dialog.querySelector(q);
  const mode=get("#collect-mode"), pairs=get("#collect-pairs"), name=get("#collect-name");
  const list=get(".collect-list"), preview=get(".collect-preview"), target=get("#collect-target");
  const submit=get("#collect-save"), info=get("[role=status]"), search=target.querySelector("input");
  const select=target.querySelector("select");
  const session=state.currentSessionId, user=state.currentUser, doc=state.selectedBook;
  let sourceBook=doc;
  const valid=()=>dialog.open && session===state.currentSessionId && user===state.currentUser && doc===state.selectedBook;
  let queue=null, stored=[], working=false, sequence=0, timer;
  const text=c=>pairs.checked && c.question ? (c.passage || "")+"## "+c.question+"\n\n"+c.answer : c.answer;
  function close(event) {
    dialog.close();
    if (!event && returnToSelection && !queue && !discarded) returnToSelection();
    else {
      finish?.();
      if (!event && opener?.isConnected) opener.focus({preventScroll:true});
    }
    dialog.remove();
    clearTimeout(timer);
    for (const event of ["book-changed","account-clearing"]) document.removeEventListener(event,close);
  }
  for (const event of ["book-changed","account-clearing"]) document.addEventListener(event,close);
  const exit=button("close","关闭",()=>{if (!working) close();});
  get("header").append(exit);
  dialog.oncancel=e=>{e.preventDefault();if (!working) close();};
  let dirty=!!held, discarded=false, manualOrder=!!held?.manualOrder;
  function remember() {
    if (!dirty && !queue) return;
    if (!slot.save({doc:sourceBook,session,manualOrder,options:selected,mode:mode.value,pairs:pairs.checked,
      title:name.value,queue,stored,search:search.value,target:select.value})) {
      info.textContent="浏览器无法保留草稿，请勿刷新。";
    }
  }
  function redraw() {
    const count=selected.length;
    get("#collect-count").textContent="已选 "+count+" 条";
    name.hidden=mode.value!=="merge";
    target.hidden=mode.value!=="append";
    submit.disabled=!count || count>80 || mode.value==="append" && !select.value;
    if (count>80) info.textContent="每次最多选择 80 条。";
    else if (info.textContent.startsWith("每次最多")) info.textContent="";
    submit.textContent=mode.value==="separate"?"保存 "+count+" 篇":mode.value==="append"?"追加":"保存";
    list.replaceChildren();
    for (const c of selected) {
      const row=document.createElement("div");
      const label=document.createElement("label");
      label.textContent=shortTitle(c.question || c.answer);
      label.tabIndex=-1;
      label.dataset.index=c.index;
      row.append(label);
      if (count>1) {
        const position=selected.indexOf(c);
        for (const step of [-1,1]) {
          const next=position+step;
          const move=button("",step<0?"上移":"下移",()=>{
            dirty=manualOrder=true;
            [selected[next],selected[position]]=[selected[position],selected[next]];
            redraw();
            list.querySelector('[data-index="'+c.index+'"]').focus();
          });
          move.disabled=next<0 || next>=count;
          move.textContent=step<0?"↑":"↓";
          move.setAttribute("aria-label",move.title+"第 "+(c.index+1)+" 条");
          row.append(move);
        }
      }
      list.append(row);
    }
    preview.replaceChildren();
    for (const c of selected) {
      const part=document.createElement("article");
      paintRich(part,text(c),{hits:[]});
      preview.append(part);
    }
    remember();
  }
  async function targets(saved) {
    const key=++sequence;
    select.replaceChildren();
    submit.disabled=true;
    try {
      const {notes,total}=await readJournal({q:search.value});
      if (key!==sequence || !valid() || queue) return;
      const prompt=notes.length?"选择目标笔记":"没有匹配的笔记";
      select.append(new Option(prompt,""));
      for (const item of notes) {
        const option=new Option(item.title+" · "+item.updated.slice(0,10),item.id);
        option.dataset.version=item.version;
        select.append(option);
      }
      if (saved && notes.some(n=>n.id===saved)) select.value=saved;
      info.textContent=total>notes.length?"请搜索以缩小范围。":"";
      redraw();
    } catch (error) {if (valid()) info.textContent=describe(error);}
  }
  mode.onchange=()=>{
    if (mode.value==="append") targets();
    redraw();
  };
  search.oninput=()=>{
    clearTimeout(timer);
    sequence++;
    submit.disabled=true;
    select.replaceChildren();
    timer=setTimeout(targets,170);
  };
  select.onchange=pairs.onchange=redraw;
  name.oninput=()=>{dirty=true;remember();};
  dialog.addEventListener("change",()=>{dirty=true;},true);
  function prepare() {
    const title=name.value.trim() || shortTitle(selected[0].question || selected[0].answer);
    if (mode.value==="separate") {
      return selected.map(c=>({payload:operation("create",{doc_id:sourceBook,title:shortTitle(c.question || c.answer),
        ...joinedNotes([c],pairs.checked)})}));
    }
    const value=joinedNotes(selected,pairs.checked);
    if (mode.value==="append") {
      const base=select.selectedOptions[0].dataset.version;
      return [{id:select.value,payload:operation("append",{...value,base})}];
    }
    return [{payload:operation("create",{...value,doc_id:sourceBook,title})}];
  }
  const discard=button("","取消整理",()=>{
    if (working) return;
    discarded=true;
    slot.clear();
    if (stored.length) notifyUndo("已保存 "+stored.length+" 篇",stored);
    close();
  });
  get("footer").insertBefore(discard,submit);
  function pending() {
    get(".collect-view").inert=true;
    submit.textContent="重试剩余 "+queue.length+" 项";
    submit.disabled=false;
  }
  submit.onclick=async()=>{
    if (!valid() || working) return;
    queue??=prepare();
    remember();
    working=submit.disabled=true;
    get(".collect-view").inert=true;
    try {
      while (queue.length && valid()) {
        const {id,payload}=queue[0];
        info.textContent="正在保存 "+(stored.length+1)+" / "+(queue.length+stored.length);
        const note=await writeJournal(id,payload);
        stored.push({note,base:payload.base});
        queue.shift();
        if (queue.length) remember();
        else slot.clear();
      }
      if (!valid()) return;
      close();
      notifyUndo(mode.value==="append"?"已追加到笔记":"已保存 "+stored.length+" 篇笔记",stored);
    } catch (error) {
      if (!valid()) return;
      info.textContent="已完成 "+stored.length+" 项。"+describe(error);
      if ((error.status===409 && mode.value==="append") || (error.status===400 && !stored.length)) {
        queue=null;
        get(".collect-view").inert=false;
        if (mode.value==="append") targets();
        redraw();
      } else {pending();submit.focus();}
    } finally {
      working=false;
      if (user===state.currentUser && stored.length) refreshNotes();
    }
  };
  dialog.showModal();
  mode.value=held?.mode || "merge";
  pairs.checked=held?.pairs ?? true;
  name.value=held?.title ?? shortTitle(selected[0].question || selected[0].answer);
  queue=held?.queue || null;
  stored=held?.stored || [];
  search.value=held?.search || "";
  if (queue) discard.textContent="放弃剩余项";
  else if (returnToSelection) {
    const back=button("left","继续选择",()=>{if (!working) close();},true);
    get("footer").prepend(back);
  }
  redraw();
  if (queue) pending();
  else if (mode.value==="append") targets(held?.target);
  (queue?submit:name.hidden?mode:name).focus();
}
