import { paintRich } from "./markdown.js";
import {
  closeNoteSheetBtn,
  closeNoteSheetOk,
  copyNotePathBtn,
  noteSheet,
  noteSheetBackdrop,
  noteSheetBody,
  noteSheetPath,
  noteSheetTitle,
  noteReference,
  notesList,
  notesStatus,
  runs,
  saveNoteBtn,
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

export function closeNoteSheet() {
  selection++;
  setNotesStatus("");
  selectedId = "";
  if (noteSheetBody) noteSheetBody.replaceChildren();
  if (noteSheetTitle) noteSheetTitle.textContent = "";
  if (noteSheetPath) noteSheetPath.textContent = "";
  if (noteSheet) {
    noteSheet.classList.remove("open");
    noteSheet.setAttribute("aria-hidden", "true");
  }
  if (noteSheetBackdrop) {
    noteSheetBackdrop.classList.remove("open");
    noteSheetBackdrop.hidden = true;
  }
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
  noteSheetPath.textContent = state.openNotePath
    ? "文件：" + state.openNotePath + "（可用 Obsidian 打开 data/notes）"
    : "";
  paintRich(noteSheetBody, note.body || "", { closeNoteOnCite: true });
  noteSheet.classList.add("open");
  noteSheet.setAttribute("aria-hidden", "false");
  if (noteSheetBackdrop) {
    noteSheetBackdrop.hidden = false;
    noteSheetBackdrop.classList.add("open");
  }
}

function context() {
  const {currentUser, selectedBook, bookSwitchToken, currentSessionId, sessionChoice} = state;
  return () => state.currentUser === currentUser && state.selectedBook === selectedBook &&
    state.bookSwitchToken === bookSwitchToken && state.currentSessionId === currentSessionId &&
    state.sessionChoice === sessionChoice;
}

async function openNoteById(id, savedAnswer) {
  closeNoteSheet();
  selectedId = id;
  const ticket = selection, matches = context();
  const relevant = () => matches() && (!savedAnswer || savedAnswer());
  const current = () => ticket === selection && relevant();
  const prefix = savedAnswer ? "已保存。" : "";
  setNotesStatus(prefix + "正在读取…");
  try {
    const response = await fetch("/notes/" + encodeURIComponent(id), {cache:"no-store"});
    const data = await response.json();
    if (!current()) return;
    const note = data?.note;
    if (!response.ok || data?.ok !== true || typeof note?.body !== "string" ||
        (note.id != null && note.id !== id)) throw new Error();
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
  btn.textContent = note.title || note.id;
  const meta = document.createElement("span");
  meta.className = "note-meta";
  meta.textContent = [note.source && "标注：" + note.source, String(note.created || "").slice(0, 19)]
    .filter(Boolean).join(" · ");
  btn.append(meta);
  btn.title = note.preview || "";
  btn.addEventListener("click", () => {
    if (row.parentElement === notesList) openNoteById(note.id);
  });
  row.appendChild(btn);
  notesList.appendChild(row);
}

function showCatalog(items, complete, skipped, message) {
  if (selectedId && !items.some(item => item.id === selectedId)) {
    closeNoteSheet();
    setNotesStatus("当前笔记未在本次列表中确认。");
  }
  document.dispatchEvent(new CustomEvent("view-catalog", {
    detail:{kind:"note", items, complete, skipped}
  }));
  notesList.replaceChildren();
  items.forEach(noteRow);
  if (message) listMessage(message);
  markSelection();
}

function catalogMessage({notes, complete, skipped}) {
  if (complete === undefined && skipped === undefined) return "旧版目录，读取范围未知。";
  if (typeof complete !== "boolean" || !Number.isSafeInteger(skipped) || skipped < 0) throw new Error();
  if (complete && skipped === 0 && !notes.length) return "还没有笔记。回答后可将它存为笔记。";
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
    const res = await fetch("/notes?limit=30", {cache:"no-store"});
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

async function saveCurrentAnswerAsNote() {
  if (saving) return;
  const question = state.lastQuestionText || "", answer = (state.lastAnswerText || "").trim();
  if (!answer) {
    setNotesStatus("还没有可保存的回答。先提问一次。", "err");
    return;
  }
  const title = question.trim().slice(0, 40) ||
    (state.selectedBook ? state.selectedBook + " · 要点" : "学习笔记");
  const body = (question ? "## 问题\n\n" + question + "\n\n" : "") + "## 回答\n\n" + answer;
  const ticket = selection, matches = context();
  const action = saving = {};
  const run = runs.get(state.currentSessionId);
  const read = state.sessionChoice?.read;
  const sameAnswer = () => saving === action && matches() && runs.get(state.currentSessionId) === run &&
    state.sessionChoice?.read === read && (state.lastQuestionText || "") === question &&
    (state.lastAnswerText || "").trim() === answer;
  const current = () => ticket === selection && sameAnswer();
  saveNoteBtn.disabled = true;
  setNotesStatus("正在保存…");
  try {
    const response = await fetch("/notes", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({title, body, doc_id:state.selectedBook || "", source:"user"})
    });
    const data = await response.json();
    if (!current()) return;
    const id = data?.note?.id;
    if (!response.ok || data?.ok !== true || typeof id !== "string" || !id) {
      setNotesStatus(saveProblem(response, data), "err");
      return;
    }
    setNotesStatus("笔记已保存。", "ok");
    if (await refreshNotes({valid:current}) && current()) await openNoteById(id, sameAnswer);
  } catch {
    if (current()) setNotesStatus(saveProblem(), "err");
  } finally {
    if (saving === action) {
      if (ticket === selection && !current()) setNotesStatus("");
      saving = null;
      saveNoteBtn.disabled = false;
    }
  }
}

export function bindNoteSave() {
  if (saveNoteBtn) saveNoteBtn.addEventListener("click", saveCurrentAnswerAsNote);
}

function resetSheet() {
  closeNoteSheet();
  saving = null;
  if (saveNoteBtn) saveNoteBtn.disabled = false;
}

export function bindNoteSheet() {
  document.addEventListener("book-changed", resetSheet);
  document.addEventListener("note-view-selected", closeNoteSheet);
  document.addEventListener("account-clearing", () => {
    listRequest++;
    resetSheet();
  });
  if (closeNoteSheetBtn) closeNoteSheetBtn.addEventListener("click", closeNoteSheet);
  if (closeNoteSheetOk) closeNoteSheetOk.addEventListener("click", closeNoteSheet);
  if (noteSheetBackdrop) noteSheetBackdrop.addEventListener("click", closeNoteSheet);
  if (copyNotePathBtn) {
    copyNotePathBtn.addEventListener("click", async () => {
      if (!state.openNotePath) {
        setNotesStatus("没有可复制的路径", "err");
        return;
      }
      const ticket = selection;
      try {
        await navigator.clipboard.writeText(state.openNotePath);
        if (ticket !== selection) return;
        setNotesStatus("已复制路径：" + state.openNotePath, "ok");
      } catch (_) {
        if (ticket === selection) setNotesStatus("复制失败，请手动选中路径", "err");
      }
    });
  }
}
