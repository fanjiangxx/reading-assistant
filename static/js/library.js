import { showEmptyThread, syncComposer } from "./chat-render.js";
import { cover, icon, landscape } from "./illustrations.js";
import { closePageSheet } from "./page-preview.js";
import { loadBook, setPendingPassage, showReaderEmpty } from "./reader.js";
import { enterBookSessions, refreshSessionTree, renderSessions, startNewSession } from "./sessions.js";
import {
  clearEvidence,
  askFromSelectionBtn,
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
  bookTextCache,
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

let replacement = null;

export function publicationReady(name) {
  bookTextCache.delete(name);
  if (name !== state.selectedBook) {
    if (state.evidenceDoc === name) resetComparison();
    return;
  }
  const progress = document.querySelector("#progress");
  const reading = state.bookFullText;
  const position = reading ? progress?.valueAsNumber : replacement?.position;
  replacement = {name, position};
  return reloadCurrent(replacement);
}

function resetComparison() {
  document.dispatchEvent(new Event("proof-reset"));
  clearEvidence();
}

async function reloadCurrent(ticket) {
  const {name, position} = ticket;
  resetComparison();
  closePageSheet();
  const pending = loadBook(name);
  const token = state.bookLoadToken;
  await pending;
  if (replacement !== ticket || token !== state.bookLoadToken || name !== state.selectedBook) return;
  const progress = document.querySelector("#progress");
  if (state.bookFullText && progress && !progress.disabled && !progress.valueAsNumber && position > 0) {
    progress.value = String(position);
    progress.dispatchEvent(new Event("input"));
  }
}

export function setSelectedBook(name) {
  if (name && needsRefresh.has(name)) {
    return refreshLibrary(name,{background:true,reconcile:name,token:state.bookSwitchToken});
  }
  if (name && name === state.selectedBook && replacement?.name === name) {
    document.dispatchEvent(new Event("show-current-book"));
    return publicationReady(name);
  }
  if (name && name === state.selectedBook && state.bookSwitching) return Promise.resolve();
  if (name && name === state.selectedBook && state.bookFullText) {
    document.dispatchEvent(new Event("show-current-book"));
    refreshSessionTree();
    return Promise.resolve();
  }
  replacement = null;
  document.dispatchEvent(new Event("reading-leave"));
  keepDraft();
  state.liveSelection = "";
  askFromSelectionBtn.disabled = true;
  clearEvidence();
  closePageSheet();
  input.value = "";
  state.scopeBooks = [];
  state.bookOffsets = new Map();
  state.deepMode = false;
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
  state.readerReady=loadBook(state.selectedBook);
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
  const previous=toastStack.lastElementChild;
  if (previous?.textContent===text && previous.classList.contains("show")) return previous;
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
  return el;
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
  if (opener && bookList.contains(opener)) opener.focus({preventScroll:true});
  opener = null;
  if (confirmBackdrop) {
    confirmBackdrop.classList.remove("open");
    confirmBackdrop.setAttribute("aria-hidden", "true");
  }
  setConfirmStatus("");
  if (confirmOk) confirmOk.disabled = false;
  if (confirmCancel) confirmCancel.disabled = false;
}

function openDeleteConfirm(name) {
  state.pendingDeleteName = name;
  if (!state.pendingDeleteName || !confirmBackdrop) return;
  if (confirmMsg) {
    confirmMsg.textContent =
      "确定从书库删除《" +
      state.pendingDeleteName +
      "》？此操作无法在这里撤销。";
  }
  setConfirmStatus("");
  state.confirmBusy = false;
  if (confirmOk) confirmOk.disabled = false;
  if (confirmCancel) confirmCancel.disabled = false;
  confirmBackdrop.classList.add("open");
  confirmBackdrop.setAttribute("aria-hidden", "false");
  confirmOk && confirmOk.focus();
}

export function validJobId(value) {
  return typeof value === "string" && value.length > 0 && value.length <= 64 && !/[^a-zA-Z0-9_-]/.test(value);
}

export function notSent(status, data) {
  return status === 503 && data?.ok === false && data.sent === false &&
    data.job_id === undefined && data.job === undefined && data.committed === undefined;
}

let versions;
let versionOwner;

function rememberVersions(user, data, atLoad) {
  const entries = new Map(data.books.map(b => [b.name,b.version]));
  if (data.ok === true && data.publication_protocol === 1 && entries.size === data.books.length) {
    versions = entries;
    state.observeCatalog(entries,atLoad);
    versionOwner = user;
  }
}

export function targetVersion(name) {
  if (!versions || versionOwner !== state.currentUser || !globalThis.crypto?.randomUUID) return;
  if (!versions.has(name)) return null;
  const value = versions.get(name);
  if (typeof value === "string" && /^[0-9a-f]{64}$/.test(value)) return value;
}

export function newIntent(operation, name, version) {
  if (version === undefined || targetVersion(name) !== version || (!version && operation === "delete")) return;
  const key = crypto.randomUUID();
  return {operation, name, key, version, job:"", owner:state.currentUser, token:state.bookSwitchToken};
}

export function writeHeaders(intent) {
  const headers = {"Idempotency-Key":intent.key};
  if (intent.version) headers["X-Document-Version"] = intent.version;
  return headers;
}

export function waitTime(after, checks = 0) {
  const normal = Math.min(15000, 2000 * (1 + Math.floor(checks / 3)));
  if (!after) return normal;
  const delay = /^\d+$/.test(after) ? Number(after) * 1000 : Date.parse(after) - Date.now();
  return !Number.isNaN(delay) ? Math.max(1000, delay) : normal;
}

export async function lookupIntent(intent) {
  const query = intent.job ? "?job_id=" + encodeURIComponent(intent.job) : "";
  const response = await fetch("/upload/status"+query, {
    headers:{"Idempotency-Key":intent.key}, cache:"no-store", signal:AbortSignal.timeout(30000)
  });
  const data = await response.json().catch(() => null);
  return {status:response.status, data, after:response.headers.get("Retry-After")};
}

export function consistentWrite(data,operation,ready) {
  return (data.operation === undefined || data.operation === operation) &&
    (data.current === undefined || data.current === ready) &&
    (data.committed === undefined || data.committed === ready) &&
    (data.outcome === undefined || data.outcome === (ready ? "ready" : data.status));
}

export function readReceipt(intent, response) {
  const {status, data} = response;
  const job = data?.job;
  if (status !== 200 || data?.ok !== true || data.sent === false ||
      !validJobId(job?.job_id) || (intent.job && job.job_id !== intent.job) ||
      (data.job_id !== undefined && data.job_id !== job.job_id) ||
      job.doc_id !== intent.name || job.operation !== intent.operation) return;
  const {outcome, availability, current, committed} = job;
  if (outcome === "ready" && committed === true) {
    if (current === true) {
      const put = intent.operation === "put";
      if (job.status === (put ? "ready" : "deleted") && availability === (put ? "available" : "deleted"))
        return "ready";
    } else if (current === false && availability === job.status &&
        (job.status === "superseded" || (intent.operation === "put" && job.status === "deleted"))) {
      return job.status;
    }
  }
  if (committed === false && current === false && outcome === job.status &&
      ["failed","queued","running"].includes(outcome) && availability === "unpublished") return outcome;
}

const pendingRemovals = new Map();
const needsRefresh = new Set();
let opener = null;

function paintDelete(name, button) {
  const busy = deletingBooks.has(name);
  if (!busy && pendingRemovals.has(name)) {
    button.title = "核对删除进度";
    button.setAttribute("aria-disabled", "false");
    button.setAttribute("aria-label", button.title + " " + name);
    button.textContent = "↻";
    return;
  }
  const label = busy ? "正在删除" : needsRefresh.has(name) ? "刷新书库后再核对" : "删除";
  button.title = busy ? label : needsRefresh.has(name) ? "刷新书库" : "从书库删除";
  button.setAttribute("aria-disabled", String(busy));
  button.setAttribute("aria-label", label + " " + name);
  button.innerHTML = busy ? "…" : needsRefresh.has(name) ? "↻" : icon("trash");
}

function updateDelete(name) {
  for (const row of bookList.querySelectorAll(".book-node")) {
    if (row.dataset.book === name) paintDelete(name, row.querySelector(".book-delete"));
  }
}

async function requestRemoval(intent, lookup) {
  if (lookup) return lookupIntent(intent);
  const res = await fetch("/library/delete?doc_id=" + encodeURIComponent(intent.name), {
    method:"POST", headers:writeHeaders(intent), signal:AbortSignal.timeout(30000)
  });
  return {status:res.status, data:await res.json().catch(()=>null), after:res.headers.get("Retry-After")};
}

async function resolveRemoval(intent, lookup) {
  const {name,owner,token} = intent;
  if (owner !== state.currentUser || deletingBooks.has(name)) return;
  deletingBooks.add(name);
  updateDelete(name);
  try {
    const reply = await requestRemoval(intent,lookup).catch(()=>({}));
    if (owner !== state.currentUser) return;
    const {status,data,after} = reply;
    pendingRemovals.delete(name);
    intent.notice?.remove();
    if (!lookup && notSent(status,data)) return showToast("书库服务暂时不可用，本次删除请求未送出。","err");
    if ([401,403].includes(status)) return showToast("无法继续，删除结果未确认。","err");
    if ([400,409].includes(status) || (!lookup && status === 404)) {
      needsRefresh.add(name);
      return showToast("未能删除，请刷新书库核对。","err");
    }
    const result = lookup ? readReceipt(intent,reply) : undefined;
    if (result === "failed") return showToast("未能删除，请核对书库。","err");
    const confirmed = lookup ? ["ready","superseded"].includes(result) :
      status === 200 && data?.ok === true && data.sent !== false && data.doc_id === name &&
      consistentWrite(data,"delete",true) && validJobId(data.job_id) && data.mode === "remove" && data.removed_file === false &&
      Number.isSafeInteger(data.revision) && data.revision > 0;
    if (!confirmed) {
      if (result) intent.job = data.job.job_id;
      if (!lookup && status === 503 && data?.ok === false && data.retryable === true &&
          data.sent !== false && validJobId(data.job_id)) intent.job = data.job_id;
      intent.due = Date.now() + waitTime(after);
      pendingRemovals.set(name,intent);
      intent.notice = showToast("删除结果未确认，请稍后点 ↻ 核对。","err");
      return;
    }
    const retired = result === "superseded" || targetVersion(name) !== intent.version;
    const books = await refreshLibrary("", {
      background:true, removed:retired ? "" : name, historical:retired ? intent : null, token
    });
    if (owner !== state.currentUser) return;
    if (!books) needsRefresh.add(name);
    const rebuilt = books?.some(b => b.name === name);
    const detail = !books ? "书库未刷新，请刷新后核对。" : rebuilt ? "当前仍有同名资料，请核对。" : "";
    showToast("已删除《" + name + "》的原版本。" + detail, books ? "ok" : "err");
  } finally {
    if (owner === state.currentUser) {
      deletingBooks.delete(name);
      updateDelete(name);
    }
  }
}

function runDeleteBook(name) {
  const intent = opener && bookList.contains(opener) && newIntent("delete",name,confirmedVersion);
  closeConfirm();
  if (!intent) return showToast("书库已变化，请刷新后核对。","err");
  resolveRemoval(intent,false);
}

let confirmedVersion;

function checkRemoval(pending) {
  if (pendingRemovals.get(pending.name) !== pending || pending.timer) return;
  const delay = pending.due - Date.now();
  if (delay <= 0) return resolveRemoval(pending,true);
  if (delay > 60000) return showToast("尚未到查询时间，请稍后核对。");
  pending.timer = setTimeout(() => {
    pending.timer = null;
    checkRemoval(pending);
  },delay);
}

async function deleteBook(name, button) {
  if (deletingBooks.has(name) || !bookList.contains(button)) return;
  const pending = pendingRemovals.get(name);
  if (pending) return checkRemoval(pending);
  confirmedVersion = targetVersion(name);
  if (needsRefresh.has(name) || !confirmedVersion) {
    const user = state.currentUser;
    const reconcile = needsRefresh.has(name) ? name : "";
    const books = await refreshLibrary("", {background:true, reconcile, token:state.bookSwitchToken});
    if (user === state.currentUser) showToast(books && !books.some(b=>b.name===name)
      ? "书库已刷新，已无此资料。" : books && targetVersion(name) ? "已刷新，请重新核对。" : "无法核对版本，未删除。");
    return;
  }
  opener = button;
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

function releaseBook(name) {
  bookTextCache.delete(name);
  state.withdrawPassages(doc=>doc===name);
  state.bookPageTotal = 0;
  state.bookPageCurrent = 1;
  if (viewOriginalBtn) viewOriginalBtn.disabled = true;
  try { localStorage.removeItem(accountKey(SELECTED_KEY)); } catch {}
}

export async function refreshLibrary(preferName, options = {}) {
  const id = ++loadId, user=state.currentUser, atLoad=state.bookLoadToken;
  try {
    if (!options.background && !state.selectedBook) bookList.innerHTML = '<li class="empty">正在加载书库…</li>';
    const [res]=await Promise.all([fetch("/library?versions=1",{cache:"no-store", signal:AbortSignal.timeout(30000)}),prepareStorage(user)]);
    const data = await res.json();
    if (id !== loadId || user!==state.currentUser) return;
    const success = data?.ok === true || (!options.background && data?.ok === undefined);
    const before = targetVersion(state.selectedBook);
    if (res.status !== 200 || !success || !Array.isArray(data?.books) ||
        data.books.some(b => typeof b?.name !== "string" || !b.name)) throw new Error();
    const books = data.books;
    const has = name => books.some(book => book.name === name);
    const selected = state.selectedBook;
    const item = options.withdrawn;
    const retired = item && item.book === selected && item.name === selected && !has(selected) &&
      item.load === state.bookLoadToken && (before === undefined || item.version === before) &&
      data.publication_protocol === 1 && new Set(books.map(b=>b.name)).size === books.length &&
      books.every(b=>typeof b.version === "string" && /^[a-f0-9]{64}$/.test(b.version));
    const affected = options.removed || options.reconcile || (retired && selected);
    const mayClear = selected && selected === affected && options.token === state.bookSwitchToken;
    if ([...deletingBooks].some(name => name !== options.removed && !has(name))) return;
    if (options.background && selected && !has(selected) && !mayClear) return;
    if (options.removed) bookTextCache.delete(options.removed);
    const restoreFocus = bookList.contains(document.activeElement);
    if (mayClear && !has(selected)) releaseBook(selected);
    versions = null;
    rememberVersions(user,data,atLoad);
    needsRefresh.clear();
    bookList.innerHTML = "";
    document.dispatchEvent(new CustomEvent("view-catalog",{detail:{kind:"book",items:books}}));
    if (!books.length) {
      libraryNotice(false);
      if (state.selectedBook || !options.background) setSelectedBook("");
      if (restoreFocus) bookList.querySelector("button")?.focus();
      return books;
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
      paintDelete(b.name, del);
      del.addEventListener("click", (ev) => {
        ev.stopPropagation();
        deleteBook(b.name, del);
      });
      row.append(btn, add, del);
      const sub = document.createElement("ul");
      sub.className = "session-list";
      node.append(row, sub);
      bookList.appendChild(node);
    });
    let saved;
    try { saved=localStorage.getItem(accountKey(SELECTED_KEY)); } catch {}
    const want = options.background ?
      (options.token === state.bookSwitchToken && has(preferName) ? preferName : selected) :
      preferName || selected || saved;
    const after = targetVersion(selected);
    const changedDuringRemoval = (pendingRemovals.has(selected) || deletingBooks.has(selected)) &&
      before && after && before !== after;
    const replaced = options.historical?.name === selected && options.historical.version === before &&
      options.token === state.bookSwitchToken;
    if (has(selected) && selected === want && (mayClear || changedDuringRemoval || replaced)) {
      publicationReady(selected);
    }
    if (options.background && !want) {
      if (restoreFocus) bookList.querySelector(".book-select")?.focus();
      return books;
    } else if (has(want) && want === selected) {
      bookList.querySelectorAll(".book-node").forEach(node=>node.classList.toggle("active",node.dataset.book===want));
      document.dispatchEvent(new Event("book-changed"));
      if (options.background) renderSessions(state.sessionChoice?.list || []);
      else refreshSessionTree();
    } else {
      setSelectedBook(books.find(b=>b.name===want)?.name || books.at(-1).name);
    }
    if (restoreFocus) {
      const active = [...bookList.querySelectorAll(".book-node")].find(node => node.dataset.book === state.selectedBook);
      (active || bookList).querySelector(".book-select")?.focus({preventScroll:true});
    }
    return books;
  } catch {
    if (id !== loadId || user!==state.currentUser) return;
    versions = null;
    if (options.removed && options.removed === state.selectedBook && options.token === state.bookSwitchToken) {
      releaseBook(options.removed);
      setSelectedBook("");
    }
    if (options.background) return;
    libraryNotice(true);
    document.dispatchEvent(new Event("book-changed"));
  }
}

export function bindLibraryDeletion() {
  state.publicationPending=name=>deletingBooks.has(name) || pendingRemovals.has(name) ||
    needsRefresh.has(name) || state.queue.some(item=>item.name===name && item.owner===state.currentUser &&
      (["queued","uploading","indexing","unknown"].includes(item.status) ||
       item.status==="past" && item.version===state.reading?.version));
  document.addEventListener("account-clearing", () => {
    replacement = null;
    loadId++;
    versions = versionOwner = confirmedVersion = null;
    for (const item of pendingRemovals.values()) clearTimeout(item.timer);
    pendingRemovals.clear();
    opener = null;
    state.pendingDeleteName = "";
    deletingBooks.clear();
    needsRefresh.clear();
    confirmMsg.textContent = "";
    toastStack.replaceChildren();
  });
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
