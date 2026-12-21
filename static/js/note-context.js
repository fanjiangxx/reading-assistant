import { refreshNotes } from "./notes.js";
import { button, byId as $, shortTitle, operation, notifyUndo, writeJournal, readJournal, describe } from "./journal.js";

let active;
export function dismissMenu() {
  if (!active) return false;
  active.hidePopover();
  active.remove();
  active=null;
  return true;
}

export function listEntry(item,row,act,parent) {
  const wrap=parent || document.createElement("div");
  if (!parent) wrap.className="journal-entry";
  const more=button("more","更多操作 · "+item.title,()=>show());
  more.className="entry-more";
  more.textContent="⋯";
  more.setAttribute("aria-haspopup","menu");
  let original;
  function show(event) {
    if (active===menu && active?.matches(":popover-open")) return dismissMenu();
    dismissMenu();
    const editor=$("journal-text");
    const focus=editor || original || row;
    menu=document.createElement("div");
    menu.className="reader-menu note-context";
    menu.popover="auto";
    menu.setAttribute("role","menu");
    menu.setAttribute("aria-label",item.title);
    const items=item.trashed?[["recover","restore","恢复"],["export","download","导出 Markdown"]]:
      [["open","book","打开"],["edit","new","编辑"],["pin","pin",item.pinned?"取消置顶":"置顶"],
       ["history","history","版本历史"],["export","download","导出 Markdown"],["trash","trash","移到回收站"]];
    for (const [key,symbol,label] of items) {
      const el=button(symbol,label,()=>{
        dismissMenu();
        act(item,key,focus);
      },true);
      el.setAttribute("role","menuitem");
      el.dataset.action=key;
      menu.append(el);
    }
    menu.onkeydown=e=>{
      const all=[...menu.children];
      const step=e.key==="ArrowDown"?1:e.key==="ArrowUp"?-1:0;
      if (step) {
        e.preventDefault();
        all[(all.indexOf(document.activeElement)+step+all.length)%all.length].focus();
      }
    };
    const showing=active=menu;
    showing.ontoggle=()=>{
      if (showing.matches(":popover-open")) return;
      showing.remove();
      if (active===showing) active=null;
      more.setAttribute("aria-expanded","false");
      if (document.activeElement===document.body && row.isConnected) row.focus({preventScroll:true});
    };
    document.body.append(menu);
    menu.showPopover();
    more.setAttribute("aria-expanded","true");
    const rect=more.getBoundingClientRect();
    const x=event?.clientX || rect.left, y=event?.clientY || rect.bottom;
    menu.style.left=Math.max(6,Math.min(x,innerWidth-menu.offsetWidth-6))+"px";
    menu.style.top=Math.max(6,Math.min(y,innerHeight-menu.offsetHeight-6))+"px";
    menu.firstElementChild.focus({preventScroll:true});
  }
  let menu=null;
  wrap.onpointerdown=()=>{original=document.activeElement;};
  wrap.oncontextmenu=e=>{e.preventDefault();show(e);};
  wrap.onkeydown=e=>{
    if (e.key==="ContextMenu" || e.key==="F10" && e.shiftKey) {
      e.preventDefault();show();
    }
  };
  if (parent) wrap.append(more);
  else wrap.append(row,more);
  return wrap;
}

export function createRowActions({context,visible,sheet,lock,clear,status,list,load,start,leaveEditor,display,history,exportNote}) {
  return async (item,action,focus)=>{
    const {busy,ticket,current,writing}=context();
    if (busy || !visible()) return;
    const editing=writing;
    if (action==="open") return load(item.id);
    if (editing && current?.id===item.id) {
      status("请先保存正在编辑的笔记。");
      return;
    }
    const key=ticket;
    try {
      if (action==="trash" || action==="recover") {
        lock(true);
        const result=await writeJournal(item.id,operation(action,{base:item.version}));
        const label=(result.trashed?"已移到回收站":"已恢复")+" · "+shortTitle(item.title);
        notifyUndo(label,[{note:result}],focus);
        refreshNotes();
        if (!visible() || key!==context().ticket) return;
        if (current?.id===item.id) {
          sheet.classList.remove("show-page");
          clear();
        }
        await list();
      } else {
        const {note}=await readJournal({note_id:item.id});
        if (key!==context().ticket || !visible() || editing!==context().writing) return;
        if (note.version!==item.version) return status("笔记有更新，请刷新列表。",true);
        if (action==="export") return exportNote(note);
        if (action==="pin") {
          const result=await writeJournal(note.id,operation("edit",{base:note.version,title:note.title,
            body:note.body,tags:note.tags,pinned:!note.pinned}));
          notifyUndo(result.pinned?"已置顶":"已取消置顶",[{note:result,base:note.version}],focus);
          if (key!==context().ticket || !visible()) return;
          if (!context().writing && context().current?.id===note.id) await load(note.id,false);
          await list();
        } else {
          leaveEditor();
          display(note);
          sheet.classList.add("show-page");
          if (action==="history") return history(note);
          start(note);
          return;
        }
      }
    } catch (error) {
      if (visible() && key===context().ticket) {status(describe(error),true);list();}
    } finally {
      if (action==="trash" || action==="recover") lock(false);
    }
    if (visible() && focus?.isConnected) focus.focus({preventScroll:true});
    else if (visible()) $("journal-search").focus({preventScroll:true});
  };
}

export function bindShelfMenu(state,history,exportNote,report) {
  let pending=false;
  state.noteMenu=(item,button,row,pencil)=>listEntry(item,button,async (_,action)=>{
    if (pending || !row.isConnected) return;
    if (action==="open") return button.click();
    if (action==="edit") return pencil.click();
    if (state.editBusy() || $("note-sheet").classList.contains("open")) return report("请先结束当前编辑。");
    pending=true;
    try {
      const {note}=await readJournal({note_id:item.id});
      if (!row.isConnected || !note.version || note.trashed || note.id!==item.id) return;
      if (item.version && item.version!==note.version || item.updated && item.updated!==note.updated ||
          item.title!==note.title || !!item.pinned!==!!note.pinned) {
        refreshNotes();
        return report("笔记已更新，请重新选择。");
      }
      if (action==="export") return exportNote(note);
      if ($("note-sheet").classList.contains("open")) return;
      if (action==="history") return history(note);
      const pin=action==="pin";
      if (!pin && action!=="trash") return;
      const change=pin?operation("edit",{base:note.version,title:note.title,body:note.body,
        tags:note.tags,pinned:!note.pinned}):operation("trash",{base:note.version});
      const result=await writeJournal(note.id,change);
      notifyUndo(pin?(result.pinned?"已置顶":"已取消置顶"):"已移到回收站 · "+shortTitle(note.title),
        [{note:result,base:pin?note.version:undefined}],button);
      await refreshNotes();
    } catch (err) {if (row.isConnected) report(describe(err));}
    finally {pending=false;}
  },row);
}

export function editorDock(state,sheet,closeNoteSheet) {
  const observer=new ResizeObserver(()=>state.alignEditor?.());
  function dock(host) {
    const align=()=>{
      const r=host.getBoundingClientRect();
      if (!r.width || !r.height || !host.isConnected) return closeNoteSheet();
      Object.assign(sheet.style,{top:r.top+"px",left:r.left+"px",width:r.width+"px",height:r.height+"px"});
    };
    state.alignEditor=align;
    observer.observe(host);
    observer.observe(document.body);
    align();
  }
  return {dock,observer};
}
