import { escapeHtml, paintRich } from "./markdown.js";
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
  saveNoteBtn,
  state
} from "./state.js";

function setNotesStatus(text, kind) {
  if (!notesStatus) return;
  notesStatus.textContent = text || "";
  notesStatus.className = "notes-status" + (kind ? " " + kind : "");
}

export function closeNoteSheet() {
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

async function openNoteById(noteId, activateBtn) {
  const user=state.currentUser;
  try {
    const r = await fetch("/notes/" + encodeURIComponent(noteId),{cache:"no-store"});
    const d = await r.json();
    if (user!==state.currentUser) return;
    if (!r.ok || !d.ok || (d.note?.id!=null && d.note.id!==noteId)) {
      setNotesStatus((d && d.error) || "读取失败", "err");
      return;
    }
    notesList &&
      notesList.querySelectorAll("button.active").forEach((b) => {
        b.classList.remove("active");
      });
    if (activateBtn) activateBtn.classList.add("active");
    openNoteSheet(d.note);
    setNotesStatus("正在阅读：" + (d.note.title || noteId), "ok");
  } catch (err) {
    if (user!==state.currentUser) return;
    setNotesStatus(
      "读取失败：" + (err && err.message ? err.message : err),
      "err"
    );
  }
}

let notesRequest=0;

export async function refreshNotes() {
  if (!notesList) return;
  const user=state.currentUser, request=++notesRequest;
  const current=()=>state.currentUser===user && request===notesRequest;
  try {
    const res = await fetch("/notes?limit=30",{cache:"no-store"});
    const data = await res.json();
    if (!current()) return;
    if (!res.ok || !Array.isArray(data?.notes)) throw new Error("请稍后重试");
    const notes=await Promise.all(data.notes.map(async n=>({...n,ref:await noteReference(user,n.id)})));
    if (!current()) return;
    document.dispatchEvent(new CustomEvent("view-catalog",{detail:{kind:"note",items:notes}}));
    notesList.innerHTML = "";
    if (!notes.length) {
      const li = document.createElement("li");
      li.innerHTML =
        '<p class="empty">还没有笔记。回答完成后，点击问答栏右上角的「将回答存为笔记」。</p>';
      notesList.appendChild(li);
      return;
    }
    notes.forEach((n) => {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.dataset.noteId = n.id;
      btn.dataset.noteRef = n.ref;
      btn.innerHTML =
        escapeHtml(n.title || n.id) +
        '<span class="note-meta">' +
        escapeHtml(n.source || "") +
        (n.created ? " · " + escapeHtml(String(n.created).slice(0, 19)) : "") +
        "</span>";
      btn.title = n.preview || n.path || "";
      btn.addEventListener("click", () => openNoteById(n.id, btn));
      li.appendChild(btn);
      notesList.appendChild(li);
    });
  } catch {
    if (!current()) return;
    notesList.innerHTML =
      '<li><p class="empty">笔记加载失败</p><button type="button" class="retry-notes">重新加载</button></li>';
    const retry=notesList.querySelector(".retry-notes");
    retry.onclick=()=>{
      retry.disabled=true;
      refreshNotes();
    };
  }
}

async function saveCurrentAnswerAsNote() {
  const answer = (state.lastAnswerText || "").trim();
  if (!answer) {
    setNotesStatus("还没有可保存的回答。先提问一次。", "err");
    return;
  }
  const title =
    (state.lastQuestionText || "").trim().slice(0, 40) ||
    (state.selectedBook ? state.selectedBook + " · 要点" : "学习笔记");
  const body =
    (state.lastQuestionText ? "## 问题\n\n" + state.lastQuestionText + "\n\n" : "") +
    "## 回答\n\n" +
    answer;
  try {
    const res = await fetch("/notes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: title,
        body: body,
        doc_id: state.selectedBook || "",
        source: "user",
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      setNotesStatus((data && data.error) || "保存失败", "err");
      return;
    }
    await refreshNotes();
    setNotesStatus(
      "已保存到 " + ((data.note && data.note.path) || "data/notes/"),
      "ok"
    );
    if (data.note && data.note.id) {
      const btn = notesList.querySelector(
        'button[data-note-id="' + data.note.id + '"]'
      );
      await openNoteById(data.note.id, btn);
    }
  } catch (err) {
    setNotesStatus(
      "保存失败：" + (err && err.message ? err.message : err),
      "err"
    );
  }
}

export function bindNoteSave() {
  if (saveNoteBtn) saveNoteBtn.addEventListener("click", saveCurrentAnswerAsNote);
}

export function bindNoteSheet() {
  if (closeNoteSheetBtn) closeNoteSheetBtn.addEventListener("click", closeNoteSheet);
  if (closeNoteSheetOk) closeNoteSheetOk.addEventListener("click", closeNoteSheet);
  if (noteSheetBackdrop) noteSheetBackdrop.addEventListener("click", closeNoteSheet);
  if (copyNotePathBtn) {
    copyNotePathBtn.addEventListener("click", async () => {
      if (!state.openNotePath) {
        setNotesStatus("没有可复制的路径", "err");
        return;
      }
      try {
        await navigator.clipboard.writeText(state.openNotePath);
        setNotesStatus("已复制路径：" + state.openNotePath, "ok");
      } catch (_) {
        setNotesStatus("复制失败，请手动选中路径", "err");
      }
    });
  }
}
