import { icon } from "./illustrations.js";
import { paintRich } from "./markdown.js";
import {
  closeNoteSheetBtn,
  noteSheet,
  noteSheetBody,
  noteSheetPath,
  noteSheetTitle,
  noteReference,
  notesList,
  notesStatus,
  state
} from "./state.js";

let listRequest = 0;
let selection = 0;
let selectedId = "";
let saving;

function setNotesStatus(text, kind) {
  if (!notesStatus) return;
  notesStatus.textContent = text || "";
  notesStatus.className = "notes-status" + (kind ? " " + kind : "");
}

export function cancelNoteRead() {
  selection++;
  setNotesStatus("");
  selectedId = "";
}

export function closeNoteSheet() {
  cancelNoteRead();
  if (noteSheetBody) noteSheetBody.replaceChildren();
  if (noteSheetTitle) noteSheetTitle.textContent = "";
  if (noteSheetPath) noteSheetPath.textContent = "";
  if (noteSheet) {
    noteSheet.classList.remove("open");
    noteSheet.setAttribute("aria-hidden", "true");
  }
  state.journalClose?.();
  state.openNotePath = "";
  notesList &&
    notesList.querySelectorAll("button.active").forEach((b) => {
      b.classList.remove("active");
    });
}

function openNoteSheet(note) {
  if (!noteSheet || !note) return;
  state.openNotePath = note.path || "";
  noteSheetTitle.textContent = note.title || note.id || "笔记";
  noteSheetPath.textContent = note.doc_id || "";
  paintRich(noteSheetBody, note.body || "", { closeNoteOnCite: true });
  noteSheet.classList.add("open");
  noteSheet.setAttribute("aria-hidden", "false");
  state.journalOpen?.(note);
}

function context() {
  const {currentUser, selectedBook, bookSwitchToken, currentSessionId, sessionChoice} = state;
  return () => state.currentUser === currentUser && state.selectedBook === selectedBook &&
    state.bookSwitchToken === bookSwitchToken && state.currentSessionId === currentSessionId &&
    state.sessionChoice === sessionChoice;
}

async function openNoteById(id, savedAnswer, edit=false) {
  if (state.editBusy?.()) return;
  closeNoteSheet();
  selectedId = id;
  const ticket = selection, matches = context();
  const relevant = () => matches() && (!savedAnswer || savedAnswer());
  const current = () => ticket === selection && relevant();
  const prefix = savedAnswer ? "已保存。" : "";
  setNotesStatus(prefix + "正在读取…");
  try {
    const response = await fetch("/notes/" + encodeURIComponent(id), {cache:"no-store",headers:{"X-Note-Reader":String(state.currentUser.id)}});
    const data = await response.json();
    if (!current()) return;
    const note = data?.note;
    if (!response.ok || data?.ok !== true || typeof note?.body !== "string" ||
        (note.id != null && note.id !== id)) throw new Error();
    if (edit && note.version && state.editNote) {setNotesStatus("");return state.editNote(note);}
    openNoteSheet(note);
    markSelection();
    setNotesStatus(prefix + "正在阅读：" + (note.title || id), "ok");
  } catch {
    if (!current()) return;
    closeNoteSheet();
    document.dispatchEvent(new CustomEvent("note-unreadable", {detail:id}));
    setNotesStatus(prefix + "读取失败，请重新打开。", "err");
  } finally {
    if (ticket === selection && !relevant()) closeNoteSheet();
  }
}

function markSelection() {
  notesList.querySelectorAll("[data-note-id]").forEach(btn =>
    btn.classList.toggle("active", btn.dataset.noteId === selectedId));
}

function listMessage(text) {
  const row = document.createElement("li");
  const message = document.createElement("p");
  message.className = "empty";
  message.setAttribute("role", "status");
  message.textContent = text;
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "retry-notes";
  retry.textContent = "重新加载";
  retry.onclick = () => {
    retry.disabled = true;
    refreshNotes();
  };
  row.append(message, retry);
  notesList.appendChild(row);
}

function noteRow(note) {
  const row = document.createElement("li");
  const btn = document.createElement("button");
  btn.type = "button";
  btn.dataset.noteId = note.id;
  btn.dataset.noteRef = note.ref;
  const books=new Set([note.doc_id,...[...(note.origins || []),...(note.anchors || [])].map(o=>o.doc)].filter(Boolean));
  btn.noteGroups=[...books].map(doc=>"book:"+doc).concat((note.tags || []).map(tag=>"tag:"+tag));
  if (!books.size) btn.noteGroups.push("unbound");
  btn.textContent = note.title || note.id;
  const meta = document.createElement("span");
  meta.className = "note-meta";
  meta.textContent = [note.doc_id, ...(note.tags || []).map(t=>"#"+t),
    String(note.updated || note.created || "").slice(0, 10)].filter(Boolean).join(" · ");
  meta.title=meta.textContent;
  if (note.pinned) btn.insertAdjacentHTML("afterbegin",icon("pin"));
  btn.append(meta);
  btn.title = note.preview || "";
  btn.addEventListener("click", () => {
    if (row.parentElement === notesList)
      document.dispatchEvent(new CustomEvent("read-note",{detail:{ref:note.ref}}));
  });
  const manage=document.createElement("button");
  manage.className="manage-entry";
  manage.type="button";
  manage.title="编辑 · "+(note.title || note.id);
  manage.setAttribute("aria-label",manage.title);
  manage.innerHTML=icon("new");
  manage.addEventListener("click",()=>{
    if (row.parentElement===notesList) openNoteById(note.id,null,true);
  });
  row.append(btn,manage);
  state.noteMenu?.(note,btn,row,manage);
  notesList.appendChild(row);
}

function showCatalog(items, complete, skipped, message) {
  if (selectedId && !items.some(item => item.id === selectedId)) {
    if (state.journalOpen && noteSheet.classList.contains("open")) {
      // The editor owns its own versioned record and may have moved it to trash.
      selectedId="";
      setNotesStatus("");
    } else {
      closeNoteSheet();
      setNotesStatus("当前笔记未在本次列表中确认。");
    }
  }
  document.dispatchEvent(new CustomEvent("view-catalog", {
    detail:{kind:"note", items, complete, skipped}
  }));
  notesList.replaceChildren();
  [...items].sort((a,b)=>Number(!!b.pinned)-Number(!!a.pinned)).forEach(noteRow);
  if (message) listMessage(message);
  markSelection();
}

function catalogMessage({notes, complete, skipped}) {
  if (complete === undefined && skipped === undefined) return "旧版目录，读取范围未知。";
  if (typeof complete !== "boolean" || !Number.isSafeInteger(skipped) || skipped < 0) throw new Error();
  if (complete && skipped === 0 && !notes.length) return "还没有笔记。";
  const warnings = [];
  if (skipped) warnings.push("已发现 " + skipped + " 份笔记未能读取，原件保留。");
  if (!complete) warnings.push("目录未扫完，仅显示本次读到的笔记。");
  return warnings.join("");
}

export async function refreshNotes({valid = () => true} = {}) {
  if (!notesList) return;
  const user = state.currentUser, request = ++listRequest;
  const current = () => state.currentUser === user && request === listRequest && valid();
  try {
    const res = await fetch("/notes?limit=200", {cache:"no-store"});
    const data = await res.json();
    if (!current()) return;
    const legacy = data?.ok === undefined && data?.skipped === undefined && data?.complete === undefined;
    if (!res.ok || (!legacy && data?.ok !== true) || !Array.isArray(data?.notes)) throw new Error();
    const message = catalogMessage(data);
    const ids = new Set();
    const items = await Promise.all(data.notes.map(async note => {
      if (typeof note?.id !== "string" || !note.id || ids.has(note.id)) throw new Error();
      ids.add(note.id);
      return {...note, ref:await noteReference(user, note.id)};
    }));
    if (current()) showCatalog(items, data.complete, data.skipped, message);
  } catch {
    if (current()) showCatalog([], false, undefined, "笔记加载失败，请重试。");
  }
  return current();
}

function saveProblem(response, data) {
  if (data?.ok === false && !response.ok) {
    if (data.status === "invalid") return "笔记内容有误，请检查。";
    if (data.status === "failed") return "笔记保存失败，请稍后重试。";
    if ([401,403,409].includes(response.status)) return "保存被拒绝，请检查登录状态。";
  }
  return "保存未确认，请先查看笔记列表，避免重复保存。";
}

export async function saveNote({title,body,doc_id,operation},submit,valid,report=setNotesStatus) {
  if (saving || !valid()) return;
  const ticket = selection, matches = context();
  const action = saving = {submit};
  const sameAnswer = () => saving===action && matches() && valid();
  const current = () => ticket === selection && sameAnswer();
  submit.disabled = true;
  report("正在保存…");
  try {
    const response = await fetch("/notes", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({title, body, doc_id, source:"user", ...operation})
    });
    const data = await response.json();
    if (!current()) return;
    const id = data?.note?.id;
    if (!response.ok || data?.ok !== true || typeof id !== "string" || !id) {
      report(saveProblem(response, data), "err");
      return;
    }
    report("笔记已保存。", "ok");
    if (await refreshNotes({valid:current}) && current() && report===setNotesStatus) await openNoteById(id, sameAnswer);
    return data.note;
  } catch {
    if (current()) report(saveProblem(), "err");
  } finally {
    if (saving === action) {
      if (ticket === selection && !current()) report("");
      saving = null;
      submit.disabled = false;
    }
  }
}

function resetSheet() {
  closeNoteSheet();
  if (saving) saving.submit.disabled=false;
  saving = null;
}

export function bindNoteSheet() {
  document.addEventListener("book-changed", resetSheet);
  document.addEventListener("click",e=>{
    if (selectedId && e.target.closest?.(".primary [data-go],.mobile-tabs [data-go],[data-shelf],#quick-note,#open-journal"))
      cancelNoteRead();
  },true);
  document.addEventListener("note-view-selected", closeNoteSheet);
  document.addEventListener("account-clearing", () => {
    listRequest++;
    resetSheet();
  });
  if (closeNoteSheetBtn) closeNoteSheetBtn.addEventListener("click", closeNoteSheet);
}
