import { showEmptyThread, syncComposer } from "./chat-render.js";
import { cover, icon, landscape } from "./illustrations.js";
import { closePageSheet } from "./page-preview.js";
import { loadBook, setPendingPassage, showReaderEmpty } from "./reader.js";
import { enterBookSessions, refreshSessionTree, renderSessions, startNewSession } from "./sessions.js";
import {
  clearEvidence,
  keepDraft,
  input,
  accountKey,
  prepareStorage,
  SELECTED_KEY,
  bookList,
  confirmBackdrop,
  confirmCancel,
  confirmMsg,
  confirmOk,
  confirmStatus,
  currentBookTitle,
  deletingBooks,
  state,
  toastStack,
  viewOriginalBtn
} from "./state.js";

function formatSize(n) {
  if (!n || n < 1024) return (n || 0) + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

export function formatWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, "0");
  return (
    p(d.getMonth() + 1) +
    "-" +
    p(d.getDate()) +
    " " +
    p(d.getHours()) +
    ":" +
    p(d.getMinutes())
  );
}

export function setSelectedBook(name) {
  if (name && name === state.selectedBook && state.bookSwitching) return Promise.resolve();
  if (name && name === state.selectedBook && state.bookFullText) {
    document.dispatchEvent(new Event("show-current-book"));
    refreshSessionTree();
    return Promise.resolve();
  }
  keepDraft();
  clearEvidence();
  closePageSheet();
  input.value = "";
  state.scopeBooks = [];
  state.selectedBook = name || "";
  document.dispatchEvent(new CustomEvent("draft-changed",{detail:""}));
  setPendingPassage(""); // 框选是“这本书”的，换书不能带到下一本
  try { if (name) localStorage.setItem(accountKey(SELECTED_KEY),name); } catch {}
  currentBookTitle.textContent = state.selectedBook.replace(/\.[^.]+$/, "") || "正文阅读";
  currentBookTitle.title = state.selectedBook;
  const switchToken = ++state.bookSwitchToken;
  state.bookSwitching = true;
  state.currentSessionId = "";
  bookList.querySelectorAll(".book-node").forEach((node) => {
    node.classList.toggle("active", node.dataset.book === state.selectedBook);
  });
  document.dispatchEvent(new Event("book-changed"));
  input.disabled = true;
  if (!state.selectedBook) {
    state.bookSwitching = false;
    showReaderEmpty("请先在左侧选一本书", "选书后加载全书连续正文。");
    renderSessions([]);
    showEmptyThread("在书库里选择或导入一本书，即可提问。");
    syncComposer();
    return Promise.resolve();
  }
  showEmptyThread("正在读取会话…",true);
  loadBook(state.selectedBook);
  // 换书必须换会话：否则会拿 A 书的历史去问 B 书。
  return enterBookSessions(state.selectedBook).finally(() => {
    if (switchToken === state.bookSwitchToken) {
      state.bookSwitching = false;
      input.disabled = false;
      syncComposer();
    }
  });
}

export function showToast(text, kind) {
  if (!toastStack || !text) return;
  const el = document.createElement("div");
  el.className = "toast" + (kind ? " " + kind : "");
  el.textContent = text;
  toastStack.appendChild(el);
  requestAnimationFrame(() => el.classList.add("show"));
  const life = kind === "err" ? 6000 : 3200;
  setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => el.remove(), 260);
  }, life);
}

function setConfirmStatus(text, kind) {
  if (!confirmStatus) return;
  confirmStatus.textContent = text || "";
  confirmStatus.className =
    "confirm-status" + (kind ? " " + kind : "");
}

function closeConfirm() {
  if (state.confirmBusy) return;
  state.pendingDeleteName = "";
  if (confirmBackdrop) {
    confirmBackdrop.classList.remove("open");
    confirmBackdrop.setAttribute("aria-hidden", "true");
  }
  setConfirmStatus("");
  if (confirmOk) confirmOk.disabled = false;
  if (confirmCancel) confirmCancel.disabled = false;
}

function openDeleteConfirm(name) {
  state.pendingDeleteName = (name || "").trim();
  if (!state.pendingDeleteName || !confirmBackdrop) return;
  if (confirmMsg) {
    confirmMsg.textContent =
      "确定从书库删除《" +
      state.pendingDeleteName +
      "》？文件与检索索引会一并移除，不可恢复。";
  }
  setConfirmStatus("");
  state.confirmBusy = false;
  if (confirmOk) confirmOk.disabled = false;
  if (confirmCancel) confirmCancel.disabled = false;
  confirmBackdrop.classList.add("open");
  confirmBackdrop.setAttribute("aria-hidden", "false");
  confirmOk && confirmOk.focus();
}

async function runDeleteBook(docId) {
  const name = docId;
  // 1) 先给用户"已删除"的即时反馈：关确认框、列表先藏起来，不等后端
  state.confirmBusy = false;
  if (confirmOk) confirmOk.disabled = false;
  if (confirmCancel) confirmCancel.disabled = false;
  setConfirmStatus("");
  closeConfirm();
  deletingBooks.add(name);
  if (state.selectedBook === name) {
    try { localStorage.removeItem(accountKey(SELECTED_KEY)); } catch {}
    state.selectedBook = "";
    state.bookPageTotal = 0;
    state.bookPageCurrent = 1;
    if (viewOriginalBtn) viewOriginalBtn.disabled = true;
    closePageSheet();
  }
  await refreshLibrary();
  showToast("已删除《" + name + "》，正在后台清理索引…", "ok");
  // 2) 真正的删除在后台跑：全程不挡页面，结果用右下角提示
  try {
    const res = await fetch(
      "/library/delete?doc_id=" + encodeURIComponent(name),
      { method: "POST" }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      throw new Error(
        (data && data.error) || "删除失败（HTTP " + res.status + "）"
      );
    }
    showToast("《" + name + "》已删除", "ok");
  } catch (err) {
    const msg = err && err.message ? err.message : String(err);
    showToast("删除失败：" + msg, "err");
  } finally {
    deletingBooks.delete(name);
    await refreshLibrary();
  }
}

function deleteBook(name) {
  openDeleteConfirm(name);
}

let loadId = 0;

function libraryNotice(failed) {
  const li = document.createElement("li");
  li.className = "library-notice";
  li.innerHTML = landscape + (failed
    ? '<h2>暂时无法打开书库</h2><p>请检查连接后重试。</p><button class="btn">重新加载</button>'
    : '<h2>你的第一本书</h2><p>导入文档，边读边问，随时对照原文。</p><button class="btn choose-import">导入书籍</button>');
  if (failed) li.querySelector("button").onclick = () => refreshLibrary();
  bookList.replaceChildren(li);
}

export async function refreshLibrary(preferName) {
  const id = ++loadId, user=state.currentUser;
  try {
    if (!state.selectedBook) bookList.innerHTML = '<li class="empty">正在加载书库…</li>';
    const [res]=await Promise.all([fetch("/library",{cache:"no-store"}),prepareStorage(user)]);
    const data = await res.json();
    if (id !== loadId || user!==state.currentUser) return;
    if (!res.ok || !Array.isArray(data?.books)) throw new Error();
    const books = data.books.filter(
      (b) => !(b && deletingBooks && deletingBooks.has(b.name))
    );
    bookList.innerHTML = "";
    document.dispatchEvent(new CustomEvent("view-catalog",{detail:{kind:"book",items:books}}));
    if (!books.length) {
      libraryNotice(false);
      setSelectedBook("");
      return;
    }
    books.forEach((b) => {
      const node = document.createElement("li");
      node.className = "book-node";
      node.dataset.book = b.name;
      const row = document.createElement("div");
      row.className = "book-row";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "book-select";
      btn.dataset.name = b.name;
      const fmt = (b.suffix || "").toUpperCase().replace(".", "");
      btn.title = b.name + " · " + fmt + " · " + formatSize(b.size);
      const info = document.createElement("span");
      info.className = "book-info";
      const title = document.createElement("span");
      title.className = "book-name";
      title.textContent = b.name.replace(/\.[^.]+$/,"");
      const meta = document.createElement("span");
      meta.className = "book-format";
      meta.textContent = [fmt,b.size ? formatSize(b.size) : ""].filter(Boolean).join(" · ");
      info.append(title,meta);
      btn.append(cover(b.name),info);
      btn.addEventListener("click", () => setSelectedBook(b.name));
      const add = document.createElement("button");
      add.type = "button";
      add.className = "book-add";
      add.title = "在这本书下新建会话";
      add.setAttribute("aria-label", "在 " + b.name + " 下新建会话");
      add.innerHTML = icon("plus");
      add.addEventListener("click", async (ev) => {
        if (state.selectedBook !== b.name) await setSelectedBook(b.name);
        if (state.selectedBook === b.name) await startNewSession();
      });
      const del = document.createElement("button");
      del.type = "button";
      del.className = "book-delete";
      del.title = "从书库删除";
      del.setAttribute("aria-label", "删除 " + b.name);
      del.innerHTML = icon("trash");
      del.addEventListener("click", (ev) => {
        ev.stopPropagation();
        deleteBook(b.name);
      });
      row.append(btn, add, del);
      const sub = document.createElement("ul");
      sub.className = "session-list";
      node.append(row, sub);
      bookList.appendChild(node);
    });
    let saved;
    try { saved=localStorage.getItem(accountKey(SELECTED_KEY)); } catch {}
    const want = preferName || state.selectedBook || saved;
    if (books.some(b=>b.name===want) && want===state.selectedBook) {
      bookList.querySelectorAll(".book-node").forEach(node=>node.classList.toggle("active",node.dataset.book===want));
      document.dispatchEvent(new Event("book-changed"));
      refreshSessionTree();
    } else {
      setSelectedBook(books.find(b=>b.name===want)?.name || books.at(-1).name);
    }
  } catch {
    if (id !== loadId || user!==state.currentUser) return;
    libraryNotice(true);
    document.dispatchEvent(new Event("book-changed"));
  }
}

export function bindLibraryDeletion() {
  if (confirmCancel) {
    confirmCancel.addEventListener("click", () => closeConfirm());
  }
  if (confirmOk) {
    confirmOk.addEventListener("click", () => {
      if (state.confirmBusy || !state.pendingDeleteName) return;
      runDeleteBook(state.pendingDeleteName);
    });
  }
  if (confirmBackdrop) {
    confirmBackdrop.addEventListener("click", (ev) => {
      if (ev.target === confirmBackdrop) closeConfirm();
    });
  }
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && confirmBackdrop && confirmBackdrop.classList.contains("open")) {
      closeConfirm();
    }
  });
}
