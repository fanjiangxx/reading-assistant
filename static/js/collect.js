import { button, describe, draftSlot, notifyUndo, operation, readJournal, shortTitle, writeJournal } from "./journal.js";
import { paintRich } from "./markdown.js";
import { refreshNotes } from "./notes.js";
import { state, thread } from "./state.js";

const clips=new WeakMap();
export function registerClip(row,clip) {
  clips.set(row,clip);
}

export function collect(anchor) {
  if (!anchor.valid()) return;
  const opener=[...thread.querySelectorAll(".assistant-turn")].find(row=>clips.get(row)===anchor)?.querySelector(".answer-more");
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
  const slot=draftSlot("collect");
  const held=slot.read();
  let queue=null, stored=[], working=false, sequence=0, timer;
  const options=[...thread.querySelectorAll(".assistant-turn")].map(row=>clips.get(row))
    .filter(c=>c?.valid()).map((c,index)=>({question:c.question,answer:c.answer,origin:c.origin,index,chosen:c===anchor}));
  let selected=options.filter(c=>c.chosen);
  const text=c=>pairs.checked && c.question ? "## "+c.question+"\n\n"+c.answer : c.answer;
  function close(event) {
    dialog.close();
    if (!event && opener?.isConnected) opener.focus({preventScroll:true});
    dialog.remove();
    clearTimeout(timer);
    for (const event of ["book-changed","account-clearing"]) document.removeEventListener(event,close);
  }
  for (const event of ["book-changed","account-clearing"]) document.addEventListener(event,close);
  const exit=button("close","关闭",()=>{if (!working) close();});
  get("header").append(exit);
  dialog.oncancel=e=>{e.preventDefault();if (!working) close();};
  function remember() {
    if (!slot.save({doc:sourceBook,session,options:selected,mode:mode.value,pairs:pairs.checked,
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
    for (const c of [...selected,...options.filter(c=>!c.chosen)]) {
      const row=document.createElement("div");
      const label=document.createElement("label");
      const box=document.createElement("input");
      box.type="checkbox";
      box.checked=c.chosen;
      box.dataset.index=c.index;
      box.onchange=()=>{
        c.chosen=box.checked;
        if (c.chosen) selected.push(c);
        else selected=selected.filter(q=>q!==c);
        redraw();
        list.querySelector('[data-index="'+c.index+'"]').focus();
      };
      const caption=(c.index+1)+" · "+shortTitle(c.question || c.answer);
      label.append(box,caption);
      row.append(label);
      if (c.chosen && count>1) {
        const position=selected.indexOf(c);
        for (const step of [-1,1]) {
          const next=position+step;
          const move=button("",step<0?"上移":"下移",()=>{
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
  name.oninput=remember;
  function prepare() {
    const title=name.value.trim() || shortTitle(selected[0].question || selected[0].answer);
    if (mode.value==="separate") {
      return selected.map(c=>({payload:operation("create",{doc_id:sourceBook,title:shortTitle(c.question || c.answer),
        body:text(c),origins:[c.origin]})}));
    }
    const value={body:selected.map(text).join("\n\n"),origins:selected.map(c=>c.origin)};
    if (mode.value==="append") {
      const base=select.selectedOptions[0].dataset.version;
      return [{id:select.value,payload:operation("append",{...value,base})}];
    }
    return [{payload:operation("create",{...value,doc_id:sourceBook,title})}];
  }
  const discard=button("","放弃草稿",()=>{
    if (working) return;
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
  function resume() {
    sourceBook=held.doc;
    selected=held.options;
    const remaining=sourceBook===doc && session===held.session ?
      options.filter(c=>!selected.some(x=>x.index===c.index)).map(c=>({...c,chosen:false})) : [];
    options.splice(0,options.length,...selected,...remaining);
    mode.value=held.mode;
    pairs.checked=held.pairs;
    name.value=held.title;
    queue=held.queue;
    stored=held.stored;
    search.value=held.search;
    redraw();
    if (queue) pending();
    else if (mode.value==="append") targets(held.target);
  }
  dialog.showModal();
  name.value=shortTitle(anchor.question || anchor.answer);
  if (held?.options) {
    const prompt=nodePrompt();
    get(".collect-view").hidden=submit.hidden=discard.hidden=true;
    get("footer").before(prompt);
    prompt.querySelector("button").focus();
    function nodePrompt() {
      const root=document.createElement("div");
      root.className="recover-collection";
      const label=document.createElement("p");
      label.textContent="继续《"+held.doc+"》的整理草稿？";
      const begin=fn=>()=>{
        root.remove();
        get(".collect-view").hidden=submit.hidden=discard.hidden=false;
        fn();
        (queue?submit:name.hidden?mode:name).focus();
      };
      root.append(label,button("","继续整理",begin(resume)),button("","放弃并重新选择",begin(redraw)));
      return root;
    }
  } else redraw();
}
