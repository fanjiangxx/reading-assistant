import { answerExcerpt, bindExcerpt, noteContent } from "./note-links.js";
import { collect } from "./collect.js";
import { notifyUndo, operation } from "./journal.js";
import { icon } from "./illustrations.js";
import { setSelectedBook, showToast } from "./library.js";
import { saveNote } from "./notes.js";
import { tableMarkdown } from "./reading-layout.js";
import { accountKey, readerBody, evidenceBody, noteReference, state, thread, turnProofs } from "./state.js";

const get=id=>document.getElementById(id);

function tool(name,label,action) {
  const button=document.createElement("button");
  button.type="button";
  button.title=label;
  button.setAttribute("aria-label",label);
  button.innerHTML=icon(name);
  button.onclick=action;
  return button;
}

async function copy(button,text) {
  try {
    await navigator.clipboard.writeText(text);
    const html=button.innerHTML;
    button.innerHTML=icon("tick");
    button.disabled=true;
    setTimeout(()=>{button.innerHTML=html;button.disabled=false;},1200);
  } catch {
    showToast("无法复制，请检查剪贴板权限。","err");
  }
}

function place(panel,rect,above) {
  const width=panel.offsetWidth, height=panel.offsetHeight;
  const x=(rect.left+rect.right-width)/2;
  const top=rect.top-height-8, bottom=rect.bottom+8;
  const y=above && top>6 || bottom+height>innerHeight ? top : bottom;
  panel.style.left=Math.max(6,Math.min(x,innerWidth-width-6))+"px";
  panel.style.top=Math.max(6,Math.min(y,innerHeight-height-6))+"px";
}

function placeSelection(toolbar,rect) {
  const range=window.getSelection().getRangeAt(0);
  const node=range.commonAncestorContainer;
  const grid=(node.nodeType===1?node:node.parentElement)?.closest(".reading-grid");
  const table=grid?.getBoundingClientRect();
  if (table && rect.bottom+toolbar.offsetHeight+8<innerHeight) {
    // Keep the column headings readable when the selected row is just below them.
    const bottom=table.bottom-rect.bottom<32 && table.bottom+toolbar.offsetHeight+8<innerHeight?table.bottom:rect.bottom;
    place(toolbar,{left:rect.left,right:rect.right,top:rect.top,bottom},false);
  } else if (table && table.top>toolbar.offsetHeight+8 && rect.top-table.top<toolbar.offsetHeight+8) {
    place(toolbar,table,true);
  } else place(toolbar,rect,true);
}

function menuFor(button,menu) {
  menu.className="reader-menu";
  menu.popover="auto";
  button.popoverTargetElement=menu;
  menu.addEventListener("toggle",()=>{
    const shown=menu.matches(":popover-open");
    button.setAttribute("aria-expanded",String(shown));
    if (shown) place(menu,button.getBoundingClientRect(),true);
  });
  menu.addEventListener("click",ev=>{
    if (ev.target.closest("button") && menu.matches(":popover-open")) menu.hidePopover();
  });
}

function heading(text) {
  const value=text.replace(/^#+\s*/u,"").split(/[\n。！？?！]/u,1)[0].trim();
  const chars=Array.from(value);
  return (chars.length>22 ? chars.slice(0,20).join("")+"…" : value) || "阅读笔记";
}

function editor() {
  const sheet=document.createElement("dialog");
  sheet.className="clip-editor";
  sheet.setAttribute("aria-labelledby","clip-label");
  sheet.innerHTML='<form><header><h2 id="clip-label">存为笔记</h2><button type="button" title="取消" aria-label="取消">'+
    icon("close")+'</button></header><small></small>'+
    '<input name="title" aria-label="笔记标题" maxlength="80" required autofocus>'+
    '<textarea name="body" aria-label="笔记正文" required></textarea>'+
    '<footer><span role="status"></span><button class="btn" type="submit">保存</button></footer></form>';
  document.body.append(sheet);
  const form=sheet.querySelector("form"), title=form.elements.namedItem("title"), body=form.elements.namedItem("body");
  const submit=form.querySelector("[type=submit]"), status=form.querySelector("[role=status]");
  let active, request;
  function close() {
    active=request=null;
    sheet.close();
    form.reset();
    status.textContent=sheet.querySelector("small").textContent="";
  }
  for (const event of ["account-clearing","book-changed"]) document.addEventListener(event,close);
  sheet.oncancel=event=>{
    event.preventDefault();
    if (!submit.disabled) close();
  };
  form.querySelector("header button").onclick=()=>{if (!submit.disabled) close();};
  form.onsubmit=async event=>{
    event.preventDefault();
    const clip=active;
    if (!clip || submit.disabled || !clip.valid()) return close();
    if (!title.value.trim() || !body.value.trim()) {
      status.textContent="请填写标题和正文。";
      return;
    }
    const current=()=>clip===active && clip.valid();
    const payload={title:title.value.trim(),body:body.value.trim(),doc_id:clip.doc};
    const fingerprint=JSON.stringify(payload);
    if (fingerprint!==request?.fingerprint) request={fingerprint,op:operation("create",{
      origins:[clip.origin || {doc:clip.doc}],anchors:bindExcerpt(clip,payload.body)
    })};
    payload.operation=request.op;
    title.readOnly=body.readOnly=true;
    const id=await saveNote(payload,submit,current,text=>{ if (current()) status.textContent=text; });
    if (clip!==active) return;
    title.readOnly=body.readOnly=false;
    if (!current()) return close();
    if (id) {
      close();
      notifyUndo("已保存到笔记",[{note:id}]);
    }
  };
  return clip=>{
    if (active || !clip.valid()) return;
    active=clip;
    sheet.querySelector("small").textContent=clip.source || clip.doc;
    title.readOnly=body.readOnly=false;
    title.value=heading(clip.question || clip.answer);
    body.value=clip.question ? (clip.passage || "")+ "## 问题\n\n"+clip.question+"\n\n## 回答\n\n"+clip.answer : clip.answer;
    sheet.showModal();
    title.select();
  };
}

function bookmarks() {
  const opener=get("saved-turns");
  const menu=document.createElement("div");
  document.body.append(menu);
  menuFor(opener,menu);
  const records=new WeakMap();
  const marked=()=>Array.from(thread.querySelectorAll(".answer-star[aria-pressed=true]"));
  const refresh=()=>{ opener.hidden=!marked().length; };
  new MutationObserver(refresh).observe(thread,{childList:true});
  opener.onclick=()=>{
    menu.replaceChildren();
    for (const star of marked()) {
      const item=document.createElement("button");
      const {row,label}=records.get(star);
      item.textContent=label;
      item.onclick=()=>{
        if (!thread.contains(row)) return;
        row.scrollIntoView({block:"center"});
        star.focus({preventScroll:true});
      };
      menu.append(item);
    }
  };
  document.addEventListener("account-clearing",()=>{
    menu.replaceChildren();
    opener.hidden=true;
  });
  return async (star,row,clip,identity)=>{
    star.disabled=true;
    star.className="answer-star";
    try {
      const ref=await noteReference(state.currentUser,identity);
      if (ref===identity || !clip.valid()) { star.hidden=true; return; }
      const key=accountKey("zhiye.star")+"."+ref;
      records.set(star,{row,label:heading(clip.question || clip.answer)});
      function paint() {
        const on=localStorage.getItem(key)==="1";
        star.setAttribute("aria-pressed",String(on));
        star.title=on?"取消收藏":"收藏回答";
        refresh();
      }
      paint();
      star.disabled=false;
      star.onclick=()=>{
        if (!clip.valid()) return;
        try {
          if (localStorage.getItem(key)==="1") localStorage.removeItem(key);
          else localStorage.setItem(key,"1");
          paint();
        } catch {showToast("无法保存收藏，请检查浏览器存储。","err");}
      };
    } catch { star.hidden=true; }
  };
}

function bindAnswers(edit) {
  const favorite=bookmarks();
  state.answerActions=(row,round,answer,turn)=>{
    if (!answer.trim()) return;
    const {currentUser:user,currentSessionId:sid,selectedBook:doc}=state;
    const question=round?.question || "";
    const valid=()=>user===state.currentUser && sid===state.currentSessionId && doc===state.selectedBook && thread.contains(row);
    const origin={doc,label:heading(question || answer),session:sid || "",turn:turn || "",edition:state.reading?.doc===doc ? state.reading.version || "" : ""};
    const clip={question,doc,valid,origin,passage:state.passageForNote?.(round?.passage) || "",get answer(){return this.excerpt.text},
      get excerpt(){return answerExcerpt(turnProofs.get(row),answer)}};
    noteContent.set(row,clip);
    if (turn) row.dataset.noteTurn=turn;
    const actions=row.querySelector(".turn-tools") || document.createElement("div");
    if (actions.querySelector(".clip-note")) return;
    actions.className="turn-tools";
    const duplicate=tool("copy","复制回答",()=>{ if (valid()) copy(duplicate,clip.answer); });
    const note=tool("save","存为笔记",()=>edit(clip));
    note.className="clip-note";
    const more=tool("more","更多回答操作");
    more.className="answer-more";
    const menu=document.createElement("div");
    menuFor(more,menu);
    const exportText=document.createElement("button");
    exportText.textContent="复制问答";
    exportText.onclick=()=>{ if (valid()) copy(duplicate,(question?question+"\n\n":"")+clip.answer); };
    if (question) menu.append(exportText);
    const download=document.createElement("button");
    download.textContent="导出 Markdown";
    download.onclick=()=>{
      if (!valid()) return;
      const link=document.createElement("a");
      link.download="知页摘记.md";
      link.href=URL.createObjectURL(new Blob([(question?"## "+question+"\n\n":"")+clip.answer],{type:"text/markdown"}));
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),1000);
    };
    menu.append(download);
    const group=document.createElement("button");
    group.className="collect-answers";
    group.textContent="多选整理";
    group.onclick=()=>collect(clip);
    menu.prepend(group);
    actions.append(duplicate);
    const star=tool("star","收藏回答");
    actions.append(star,note,more,menu);
    row.append(actions);
    favorite(star,row,clip,JSON.stringify([doc,sid,round?.id,turn,answer]));
  };
}

function bindPick(edit) {
  const toolbar=get("pick-tools"), menu=get("proof-extras");
  menuFor(get("proof-more"),menu);
  const table=document.createElement("button");
  table.textContent="摘记表格";
  table.hidden=true;
  menu.prepend(table);
  const hide=()=>{ toolbar.hidden=true; };
  document.addEventListener("proof-located",()=>{
    const grid=get("evidence-hit")?.querySelector(".reading-grid");
    const text=grid && tableMarkdown(grid);
    const source=state.proof?.current;
    table.hidden=!text || !source?.located || get("evidence-hit").querySelectorAll(".reading-grid").length!==1;
    table.onclick=()=>{
      if (!text || !grid.isConnected || state.proof?.current!==source) return;
      const doc=source.info.doc_id, label=doc+" · 第 "+source.info.page+" 页";
      edit({doc,source:label,origin:{doc,page:source.info.page,edition:source.edition?.version || ""},answer:label+"\n\n"+text,valid:()=>source.located && grid.isConnected && state.proof?.current===source});
    };
  });
  toolbar.onmousedown=e=>e.preventDefault();
  for (const name of ["account-clearing","book-changed","proof-clear"]) document.addEventListener(name,hide);
  window.addEventListener("resize",hide);
  evidenceBody.addEventListener("scroll",hide);
  document.addEventListener("keydown",e=>{
    if (e.key==="Escape" && !toolbar.hidden) { e.preventDefault(); hide(); }
  },true);
  state.selectionTools=(quote,source,proof)=>{
    const selection=document.getSelection();
    if (!quote || !quote.trim() || !selection?.rangeCount || !source?.located) return hide();
    const rect=selection.getRangeAt(0).getBoundingClientRect();
    if (!rect.height) return hide();
    const valid=()=>proof===state.proof && source===proof.current && source.located && proof.currentTurn();
    const doc=source.info.doc_id, label=doc+" · 第 "+source.info.page+" 页";
    get("pick-copy").onclick=()=>{ if (valid()) copy(get("pick-copy"),quote); };
    get("pick-note").onclick=()=>{
      hide();
      edit({doc,source:label,origin:{doc,page:source.info.page,edition:source.edition?.version || ""},answer:quote+"\n\n— "+label,valid});
    };
    toolbar.hidden=false;
    placeSelection(toolbar,rect);
  };
}

export function bindClips() {
  const edit=editor();
  bindAnswers(edit);
  bindPick(edit);
  bindReaderPick(edit);
}

function bindReaderPick(edit) {
  const toolbar=get("reader-pick"), ask=get("ask-from-selection");
  let picked, dragging=false, frame;
  function hide() {
    picked=null;
    toolbar.hidden=true;
    cancelAnimationFrame(frame);
  }
  function refresh() {
    if (dragging || toolbar.contains(document.activeElement) && !toolbar.hidden) return;
    const selection=window.getSelection();
    if (!selection?.rangeCount || selection.isCollapsed) return hide();
    const range=selection.getRangeAt(0), root=range.commonAncestorContainer;
    const article=(root.nodeType===1?root:root.parentElement)?.closest("#reader-body,article[data-reading-book]");
    const text=range.toString().trim(), main=article===readerBody;
    const doc=main?state.selectedBook:article?.dataset.readingBook;
    if (!doc || !text || !article?.offsetWidth || article.classList.contains("empty")) return hide();
    const edition=main?state.reading?.version:article.dataset.edition;
    const owner=state.currentUser;
    const valid=()=>owner===state.currentUser && article.isConnected &&
      (main?doc===state.selectedBook && state.reading?.version===edition:article.dataset.edition===edition);
    const rect=range.getBoundingClientRect();
    if (!rect.height || rect.bottom<=0 || rect.top>=innerHeight) return hide();
    const before=range.cloneRange();
    before.selectNodeContents(article);
    before.setEnd(range.startContainer,range.startOffset);
    const preface=article.firstElementChild?.matches("p.empty") ? article.firstElementChild.textContent : "";
    const offset=(article.windowStart || 0)+before.toString().length-preface.length+range.toString().indexOf(text);
    picked={doc,edition,text,owner,valid,offset};
    ask.disabled=false;
    toolbar.hidden=false;
    placeSelection(toolbar,rect);
  }
  toolbar.onmousedown=e=>e.preventDefault();
  get("reader-copy").onclick=()=>{
    if (picked?.valid()) copy(get("reader-copy"),picked.text);
  };
  get("reader-note").onclick=()=>{
    if (!picked?.valid()) return hide();
    const {doc,text,edition,valid}=picked;
    hide();
    edit({doc,source:doc,answer:text,origin:{doc,edition:edition || ""},valid});
  };
  ask.addEventListener("click",async e=>{
    if (!picked) return;
    const {doc,edition,text,valid,owner,offset}=picked;
    const capture=()=>{
      const full=state.bookFullText;
      const index=full.startsWith(text,offset)?offset:full.indexOf(text);
      const exact=index>=0 && (index===offset || full.indexOf(text,index+1)<0);
      state.selectionOffset={doc,edition,text,start:exact?Array.from(full.slice(0,index)).length:null};
      state.liveSelection=text;
    };
    if (!valid()) {e.stopImmediatePropagation();return hide();}
    hide();
    if (state.selectedBook===doc) {capture();return;}
    e.stopImmediatePropagation();
    const switching=setSelectedBook(doc);
    const token=state.bookSwitchToken;
    await switching;
    if (token!==state.bookSwitchToken || owner!==state.currentUser || doc!==state.selectedBook) return;
    await state.readerReady;
    if (token!==state.bookSwitchToken || owner!==state.currentUser || doc!==state.selectedBook) return;
    if (!edition || state.reading?.version!==edition || state.reading.doc!==doc) {
      showToast("原书已变化，请重新选取原文。","err");
      return;
    }
    capture();
    ask.disabled=false;
    ask.click();
  },true);
  const schedule=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(refresh);};
  document.addEventListener("pointerdown",e=>{
    if (!toolbar.contains(e.target)) {dragging=true;hide();}
  },true);
  for (const type of ["pointerup","pointercancel"]) document.addEventListener(type,()=>{
    if (!dragging) return;
    dragging=false;
    schedule();
  },true);
  document.addEventListener("selectionchange",schedule);
  document.addEventListener("scroll",e=>{
    if (e.target===readerBody || e.target?.dataset?.readingBook) hide();
  },true);
  window.addEventListener("resize",hide);
  document.addEventListener("keydown",e=>{
    if (toolbar.hidden) return;
    if (e.key==="Escape") {
      e.preventDefault();hide();window.getSelection()?.removeAllRanges();
    } else if (e.key==="Tab" && !toolbar.contains(e.target) && !e.shiftKey) {
      e.preventDefault();get("reader-copy").focus({preventScroll:true});
    }
  },true);
  toolbar.addEventListener("focusout",e=>{if (!toolbar.contains(e.relatedTarget)) hide();});
  for (const evt of ["book-changed","reader-loading","account-clearing","reading-leave"]) document.addEventListener(evt,hide);
}
