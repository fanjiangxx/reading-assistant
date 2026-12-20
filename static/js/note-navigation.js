import { button, byId as $ } from "./journal.js";
import { setSelectedBook, showToast } from "./library.js";
import { closeNoteSheet } from "./notes.js";
import { state, noteReference } from "./state.js";

const visible=()=>$("note-sheet").classList.contains("open");

export function focusAfterNotes(previous) {
  const target=previous?.isConnected && previous.offsetWidth ? previous :
    [".reading-view[data-active] article","#open-journal","#reader-body","#book-search"]
      .map(s=>document.querySelector(s)).find(el=>el?.offsetWidth);
  target?.focus({preventScroll:true});
}

export async function readTogether(note,valid,status) {
  try {
    const owner=state.currentUser;
    const ref=await noteReference(owner,note.id);
    if (!valid() || owner!==state.currentUser || !visible()) return;
    closeNoteSheet();
    document.dispatchEvent(new CustomEvent("read-note",{detail:{note,ref}}));
  } catch {
    if (valid()) status("暂时无法打开笔记。",true);
  }
}

export function originButton(o,i,status) {
  const name=o.turn && o.label?o.label:o.doc+(o.page?" · 第 "+o.page+" 页":o.turn?" · 回答 "+(i+1):"");
  const el=button(o.turn?"chat":"book",name,()=>jump(o,status),true);
  el.title=o.turn && o.label?o.doc+" · 回到回答":name;
  return el;
}

async function jump(origin,status) {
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


// The browser stores only a page-local token. Source and account data stay in memory.
export function bindNoteHistory({snapshot,restore}) {
  const routes=new Map();
  const prefix=crypto.randomUUID?.() || String(Date.now());
  let serial=0, active, applying=false, generation=0;
  const desk=()=>document.querySelector(".primary [data-go=library]")?.getAttribute("aria-pressed")==="true"?"library":"reader";
  function saveCurrent() {
    if (active?.kind==="notes" && visible()) Object.assign(active,snapshot());
  }
  function visit(kind,extra={}) {
    if (applying || !state.currentUser) return;
    if (!active) {
      active={kind:desk(),owner:state.currentUser,key:prefix+serial++};
      routes.set(active.key,active);
      history.replaceState({...history.state,zpage:active.key},"");
    }
    if (kind===active.kind && kind!=="source") return;
    saveCurrent();
    active={kind,...extra,owner:state.currentUser,key:prefix+serial++};
    routes.set(active.key,active);
    if (routes.size>100) routes.delete(routes.keys().next().value);
    history.pushState({...history.state,zpage:active.key},"");
  }
  document.addEventListener("account-clearing",()=>{
    generation++;active=null;routes.clear();applying=false;
  });
  document.addEventListener("note-source-open",event=>{
    const {dialog,opener}=event.detail;
    const node=opener.closest("#note-sheet-body") || opener.closest("article");
    const index=[...node.querySelectorAll(".note-cite")].indexOf(opener);
    visit("source",{index,opener});
    const entry=active;
    dialog.addEventListener("close",()=>{
      if (!applying && active===entry && entry?.kind==="source" && history.state?.zpage===entry.key) history.back();
    },{once:true});
  });
  document.addEventListener("click",event=>{
    const target=event.target.closest(".primary [data-go],.mobile-tabs [data-go]");
    if (!target || !["library","reader"].includes(target.dataset.go)) return;
    visit(target.dataset.go);
  },true);
  window.addEventListener("popstate",async event=>{
    const route=routes.get(event.state?.zpage);
    if (!route || route.owner!==state.currentUser) return;
    const turn=++generation;
    saveCurrent();
    const previous=active;
    active=route;
    applying=true;
    try {
      document.querySelector(".note-source[open]")?.close();
      if (route.kind==="source") {
        const source=route.opener.isConnected?route.opener:$("note-sheet-body").querySelectorAll(".note-cite")[route.index];
        if (source?.dataset.target===route.opener.dataset.target) source?.click();
      } else if (route.kind==="notes") {
        if (previous?.kind!=="source" || !visible()) await restore(route);
      } else {
        if (visible()) closeNoteSheet();
        if (previous?.kind!=="source" && desk()!==route.kind) {
          document.dispatchEvent(new CustomEvent("desk-go",{detail:route.kind}));
        }
      }
    } finally {
      if (turn===generation) applying=false;
    }
  });
  return {
    enter(){visit("notes");},
    leave(){
      if (!applying && active?.kind==="notes") {
        Object.assign(active,snapshot());
        visit("reader");
      }
    }
  };
}
