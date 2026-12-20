import { icon } from "./illustrations.js";
import { refreshNotes } from "./notes.js";
import { accountKey, state } from "./state.js";

export const byId=id=>document.getElementById(id);

export function button(symbol,label,action,text=false) {
  const el=document.createElement("button");
  el.type="button";
  if (symbol) el.innerHTML=icon(symbol);
  if (text || !symbol) el.append(label);
  el.setAttribute("aria-label",label);
  el.title=label;
  el.onclick=action;
  return el;
}

export function shortTitle(text) {
  const line=text.trim().replace(/^#+\s*/,"").split(/[\n。？！?!]/u,1)[0].trim();
  const chars=Array.from(line);
  return (chars.length>24 ? chars.slice(0,22).join("")+"…" : line) || "阅读笔记";
}

export function operation(action,params={}) {
  const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,"0")).join("");
  return {...params,action,reader:state.currentUser.id,op_id:id};
}

async function request(url,init={}) {
  const owner=state.currentUser;
  const response=await fetch(url,{...init,cache:"no-store"});
  const data=await response.json();
  if (state.currentUser!==owner) throw Error("账号已切换。");
  if (!response.ok || !data?.ok) {
    const error=Error(data?.error || "笔记暂时不可用。");
    error.status=response.status;
    throw error;
  }
  return data;
}

export function readJournal(query={}) {
  return request("/notebook?"+new URLSearchParams({...query,reader:state.currentUser.id}));
}

export async function writeJournal(id,payload) {
  if (payload.reader!==state.currentUser?.id) throw Error("账号已切换。");
  const path=id?"/notes/"+encodeURIComponent(id):"/notes";
  const {note}=await request(path,{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify(payload)});
  if (!note?.id || !note.version || id && id!==note.id) throw Error("保存未确认，请重试。");
  return note;
}

export function describe(error) {
  return error?.status || error?.name==="Error" ? error.message : "连接中断，请重试。";
}

export function downloadNote(note) {
  const link=document.createElement("a");
  link.href=URL.createObjectURL(new Blob([note],{type:"text/markdown;charset=utf-8"}));
  return link;
}

export function draftSlot(name) {
  const owner=state.currentUser;
  function key() {
    if (owner!==state.currentUser) throw Error();
    return accountKey("zhiye."+name);
  }
  return {
    read(){try {return JSON.parse(sessionStorage.getItem(key()));} catch {return null;}},
    save(data){try {sessionStorage.setItem(key(),JSON.stringify(data));return true;} catch {return false;}},
    clear(){try {sessionStorage.removeItem(key());} catch { /* Storage is optional. */ }}
  };
}

let clearNotice;
export function notifyUndo(message,entries,returnTo) {
  clearNotice?.();
  const owner=state.currentUser;
  const el=document.createElement("div");
  el.className="journal-notice";
  const status=document.createElement("span");
  status.setAttribute("role","status");
  status.title=message;
  status.textContent=innerWidth<=360?message.split(" · ")[0].replace(/^已保存 .*$/u,"已保存")
    .replace("笔记已保存","已保存").replace("已移到回收站","已移入回收站"):message;
  el.append(status);
  document.querySelector(".app .masthead").after(el);
  const pending=entries.filter(e=>e.note.version).map(({note,base})=>({
    id:note.id,payload:operation(note.trashed?"recover":base?"restore":"trash",
      {base:note.version,target:base || null})
  }));
  let timer;
  const close=()=>{
    el.remove();
    clearTimeout(timer);
    document.removeEventListener("account-clearing",close);
  };
  clearNotice=close;
  document.addEventListener("account-clearing",close);
  const undo=button("","撤销",async()=>{
    if (state.currentUser!==owner) return close();
    clearTimeout(timer);
    undo.disabled=true;
    try {
      while (pending.length && owner===state.currentUser) {
        const {id,payload}=pending[0];
        await writeJournal(id,payload);
        pending.shift();
        if (owner===state.currentUser) document.dispatchEvent(new CustomEvent("notebook-change",{detail:id}));
      }
      if (owner!==state.currentUser) return;
      await refreshNotes();
      if (owner!==state.currentUser || !el.isConnected) return;
      status.textContent="已撤销";
      const destination=returnTo?.isConnected?returnTo:
        byId("note-sheet")?.classList.contains("open")?byId("journal-search"):
          document.querySelector(".reading-view[data-active] article") || document.querySelector(".answer-more");
      if (destination?.offsetWidth) destination.focus({preventScroll:true});
      else if (byId("journal-scroll")?.offsetWidth) byId("journal-scroll").focus();
      undo.remove();
      timer=setTimeout(close,2500);
    } catch (error) {
      status.textContent=describe(error);
      undo.disabled=false;
      if (owner===state.currentUser) refreshNotes();
    }
  });
  if (pending.length) el.append(undo);
  el.append(button("close","关闭提示",()=>{
    close();
    const target=[returnTo,byId("journal-search"),document.querySelector(".reading-view[data-active] article"),
      byId("problem"),byId("book-search")].find(item=>item?.isConnected && item.offsetWidth);
    target?.focus({preventScroll:true});
  }));
  timer=setTimeout(close,9000);
  el.onfocusin=el.onpointerenter=()=>clearTimeout(timer);
  el.onpointerleave=el.onfocusout=()=>{
    clearTimeout(timer);
    if (!undo.disabled) timer=setTimeout(close,9000);
  };
}
