import {
  refreshLibrary, validJobId, publicationReady, notSent, targetVersion, newIntent,
  writeHeaders, lookupIntent, readReceipt, waitTime, consistentWrite
} from "./library.js";
import { bindUploadAccount } from "./auth.js";
import {
  ALLOWED_EXT,
  DEFERRED_EXT,
  backdrop,
  bookFile,
  closeImportBtn,
  drawer,
  dropzone,
  importQueueEl,
  openImportBtns,
  state
} from "./state.js";

function openDrawer() {
  drawer.classList.add("open");
  backdrop.classList.add("open");
  drawer.setAttribute("aria-hidden", "false");
}

function closeDrawer() {
  drawer.classList.remove("open");
  backdrop.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
}

const MAX_CHECKS = 30;
const MAX_ACTIVE = 2;
const actions = { replace:"确认替换", check: "查进度", review: "核对书库", retry: "重新上传" };

function render(item) {
  const { status, row, message, action } = item;
  const text = document.createElement("div");
  text.className = "q-status" + (status === "done" ? " ok" : status === "error" ? " err" : "");
  text.textContent = message;
  const name = document.createElement("div");
  name.className = "q-name";
  name.textContent = item.name;
  const focused = row.contains(document.activeElement);
  row.replaceChildren(name, text);
  if (status === "uploading" || status === "indexing") {
    const progress = document.createElement("div");
    progress.className = status === "indexing" ? "progress indeterminate" : "progress";
    const bar = document.createElement("i");
    if (status === "uploading") bar.style.width = item.progress + "%";
    progress.append(bar);
    row.append(progress);
  }
  let focus = row;
  if (action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn secondary";
    button.textContent = actions[action];
    button.setAttribute("aria-label", actions[action] + " · " + item.name);
    const controls = document.createElement("div");
    controls.className = "q-actions";
    controls.append(button);
    if (action === "replace") {
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "btn secondary";
      cancel.textContent = "取消";
      cancel.onclick = () => {
        if (!row.contains(cancel) || !owns(item)) return;
        item.file = null;
        show(item,"cancelled","已取消。");
      };
      controls.append(cancel);
    }
    row.append(controls);
    button.onclick = () => {
      if (row.contains(button) && owns(item) && !item.busy && item.action === action) {
        schedule(item, action);
      }
    };
    focus = button;
  }
  if (focused) focus.focus({preventScroll:true});
}

function show(item, status, message, action = "") {
  Object.assign(item, {status, message, action});
  render(item);
}

function owns(item) {
  return state.currentUser === item.owner && state.queue.includes(item);
}

function enqueueFiles(files) {
  if (!state.currentUser || !files?.length) return;
  if (!state.queue.length) importQueueEl.replaceChildren();
  for (const file of files) {
    const row = document.createElement("li");
    const id = ++state.queueSeq;
    row.dataset.id = String(id);
    row.tabIndex = -1;
    row.setAttribute("aria-live", "polite");
    importQueueEl.appendChild(row);
    const item = {id, row, owner:state.currentUser, name:file.name, job:"", progress:0};
    state.queue.push(item);
    if (!ALLOWED_EXT.test(file.name)) {
      show(item, "error", DEFERRED_EXT.test(file.name) ? "本版暂不支持 MOBI/AZW3。" :
        "不支持的格式。请用 PDF / TXT / MD / EPUB / DOCX / PPTX。");
      continue;
    }
    item.file = file;
    item.version = targetVersion(item.name);
    if (item.version) show(item, "confirm", "书库有同名资料，替换当前版本？", "replace");
    else schedule(item, "submit");
  }
  openDrawer();
}

function schedule(item, operation) {
  if (["submit","retry","replace"].includes(operation)) {
    if (!item.file) return;
    const intent = newIntent("put",item.name,item.version);
    if (!intent) {
      item.file = null;
      return show(item, "error", "无法核对版本，未上传。请刷新后重新选择。");
    }
    item.intent = intent;
    if (operation === "retry") item.previousJob = item.job;
    item.job = "";
    item.notBefore = 0;
    item.filename = item.name;
    item.progress = 0;
    item.switchToken = state.bookSwitchToken;
    item.book = state.selectedBook;
    item.load = state.bookLoadToken;
  }
  if (operation !== "check") item.checks = 0;
  if (operation === "check" && item.notBefore > Date.now()) {
    const delay = item.notBefore - Date.now();
    if (delay > 60000) {
      uncertain(item, "尚未到查询时间，结果未确认。");
      return;
    }
    show(item, "indexing", "等待查询…");
    queueCheck(item, delay);
    return;
  }
  item.next = operation;
  show(item, "queued", operation === "check" ? "正在查询…" : "排队中…");
  pumpQueue();
}

function pumpQueue() {
  const queue = state.queue.filter(item => item.owner === state.currentUser);
  let slots = MAX_ACTIVE - queue.filter(item => item.busy).length;
  for (const item of queue) {
    if (slots <= 0) break;
    if (!item.next || item.busy) continue;
    slots--;
    const operation = item.next;
    item.next = "";
    item.busy = true;
    run(item, operation).finally(() => {
      if (!owns(item)) return;
      item.busy = false;
      pumpQueue();
    });
  }
}

function upload(item) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/upload");
    const verify = bindUploadAccount(xhr);
    for (const [key,value] of Object.entries(writeHeaders(item.intent))) xhr.setRequestHeader(key,value);
    item.transfer = xhr;
    xhr.addEventListener("loadend", () => {
      if (item.transfer === xhr) item.transfer = null;
    });
    xhr.responseType = "json";
    xhr.timeout = 300000;
    xhr.upload.onprogress = event => {
      if (!owns(item) || item.transfer !== xhr || !event.lengthComputable || !event.total) return;
      item.progress = Math.min(100, Math.round(event.loaded * 100 / event.total));
      show(item, "uploading", item.progress === 100 ? "等待确认…" : "正在上传 " + item.progress + "%");
    };
    xhr.onload = () => {
      if (!owns(item) || item.transfer !== xhr) return reject();
      try {
        verify();
        resolve({status:xhr.status, data:xhr.response, after:xhr.getResponseHeader("Retry-After")});
      } catch (error) { reject(error); }
    };
    xhr.onerror = xhr.onabort = xhr.ontimeout = () => reject();
    const body = new FormData();
    body.append("file", item.file, item.name);
    xhr.send(body);
  });
}

async function query(item) {
  item.checks++;
  item.intent.job = item.job;
  return lookupIntent(item.intent);
}

function uncertain(item, message = "导入结果未确认。") {
  show(item, "unknown", message, "check");
}

function waitForJob(item, running) {
  const delay = Math.max(0, item.notBefore - Date.now());
  if (item.checks >= MAX_CHECKS || delay > 60000) {
    uncertain(item, "导入结果未确认，请稍后查进度。");
    return;
  }
  show(item, "indexing", running ? "正在处理…" : "等待确认…");
  queueCheck(item, delay);
}

function queueCheck(item, delay) {
  item.timer = setTimeout(() => {
    if (!owns(item)) return;
    if (item.notBefore > Date.now()) return schedule(item, "check");
    item.next = "check";
    pumpQueue();
  }, delay);
}

function consistentName(data, filename) {
  return typeof data.filename === "string" && data.filename.trim() &&
    data.doc_id === data.filename && (!filename || data.filename === filename);
}

function currentJob(item, job) {
  return validJobId(job?.job_id) && (!item.job || job.job_id === item.job) &&
    !state.queue.some(other => other.previousJob === job.job_id ||
      (other !== item && other.job === job.job_id));
}

function priorUpload(item, data) {
  return data?.ok === false && data.committed === true && data.sent !== false &&
    ["deleted","superseded"].includes(data.status) && data.availability === data.status &&
    (data.operation === undefined || data.operation === "put") &&
    (data.outcome === undefined || data.outcome === "ready") &&
    (data.current === undefined || data.current === false) &&
    (data.doc_id === undefined || data.doc_id === item.filename) &&
    (data.filename === undefined || data.filename === item.filename) && currentJob(item,data);
}

function interpret(item, response, lookup) {
  const {status, data} = response;
  if (status === 401 || status === 403) return "denied";
  if (status === 409) {
    if (!lookup && priorUpload(item,data)) {
      item.job = data.job_id;
      item.file = null;
      item.checkingHistory = true;
      return "unknown";
    }
    return "conflict";
  }
  if (!data || typeof data !== "object") return "unknown";
  if (!lookup && notSent(status,data)) return "unsent";
  if (data.sent === false) return "unknown";
  if (lookup) {
    if (status === 503 && item.job && data.ok === false && data.retryable === true &&
        data.job_id === item.job) return "queued";
    const outcome = readReceipt(item.intent,response);
    const job = data.job;
    if (!outcome || !currentJob(item,job)) return "unknown";
    if (item.checkingHistory && !["deleted","superseded"].includes(outcome)) return "unknown";
    if (job.filename !== undefined && job.filename !== item.filename) return "unknown";
    if (outcome === "ready" && (!consistentName(job,item.filename) ||
        !Number.isSafeInteger(job.chunks) || job.chunks < 0 || job.error)) return "unknown";
    item.job = job.job_id;
    return outcome;
  }
  if ((status === 400 || status === 413) && data.ok === false) return "invalid";
  if (!currentJob(item,data)) return "unknown";
  if (status === 503 && data.ok === false && data.retryable === true) {
    item.job = data.job_id;
    return "queued";
  }
  if (data.ok !== true || !consistentName(data,item.filename) ||
      !consistentWrite(data,"put",status === 200)) return "unknown";
  if (status === 202 && ["queued","running"].includes(data.status) &&
      (data.availability === undefined || data.availability === "unpublished")) {
    item.job = data.job_id;
    return data.status;
  }
  if (status === 200 && data.status === "ready" && data.availability === "available" &&
      !data.error &&
      Number.isSafeInteger(data.chunks) && data.chunks >= 0) {
    item.job = data.job_id;
    return "ready";
  }
  return "unknown";
}

// Uploads can finish together. Only one refresh per account queue may update the
// same library at a time, or the newer request invalidates the first receipt.
const refreshTails = new WeakMap();
function refreshReceipt(item, prefer = "") {
  const queue = state.queue;
  const previous = refreshTails.get(queue) || Promise.resolve();
  const refresh = previous.then(() => {
    if (!owns(item)) return;
    return refreshLibrary(prefer, {
      background:true, token:item.switchToken,
      withdrawn:item.confirmed?.withdrawn ? item : null
    });
  });
  refreshTails.set(queue, refresh.then(() => {}, () => {}));
  return refresh;
}

async function run(item, operation) {
  const lookup = operation === "check";
  try {
    if (operation === "review") {
      const books = await refreshReceipt(item);
      if (!owns(item)) return;
      if (item.confirmed) {
        const {status, message} = item.confirmed;
        show(item, status, books ? message : message + " 书库未刷新。", books ? "" : "review");
      } else uncertain(item, books ? "书库已刷新，导入结果仍未确认。" : "书库未刷新，导入结果未确认。");
      return;
    }
    if (!lookup && targetVersion(item.name) !== item.version) {
      item.file = null;
      return show(item, "error", "版本已变化，未上传。请刷新后重新选择。");
    }
    show(item, lookup ? "indexing" : "uploading", lookup ? "正在查询…" : "正在上传…");
    const response = await (lookup ? query(item) : upload(item));
    if (!owns(item)) return;
    const outcome = interpret(item, response, lookup);
    if (lookup || item.job || response.after) {
      item.notBefore = Math.max(item.notBefore, Date.now() + waitTime(response.after, item.checks));
    }
    if (["queued","running"].includes(outcome)) {
      waitForJob(item, outcome === "running");
      return;
    }
    if (outcome === "unknown") return uncertain(item);
    if (outcome === "failed") {
      if (item.previousJob) item.file = null;
      show(item, "error", "导入失败。", item.file ? "retry" : "");
      return;
    }
    item.file = null;
    if (outcome === "unsent") return show(item, "error", "书库服务暂时不可用，本次上传请求未送出。");
    if (outcome === "denied") return show(item, "unknown", "无法继续，导入结果未确认。");
    if (outcome === "invalid") return show(item, "error", response.status === 413 ?
      "文件过大，请拆分后再上传。" : "请检查文件格式和内容。");
    if (outcome === "conflict") {
      const past = ["deleted","superseded"].includes(response.data?.status);
      return show(item, "error", past ? "发布结果未确认，请核对书库。" : "未能发布，请核对书库。");
    }
    const ready = outcome === "ready";
    const job = lookup ? response.data.job : response.data;
    const message = ready ? "完成 · " + job.chunks + " 段" :
      outcome === "deleted" ? "已提交，该版本已删除。" : "已提交，该版本已被替换。";
    item.confirmed = {status:ready ? "done" : "past", message, withdrawn:outcome === "deleted"};
    show(item, item.confirmed.status, message);
    if (ready) publicationReady(job.filename);
    const untouched = item.book === state.selectedBook && item.switchToken === state.bookSwitchToken;
    const prefer = ready && untouched ? job.filename : "";
    const result = await refreshReceipt(item,prefer);
    if (owns(item) && !result) show(item, item.status, message + " 书库未刷新。", "review");
  } catch {
    if (!owns(item)) return;
    if (item.confirmed) show(item, item.confirmed.status, item.confirmed.message + " 书库未刷新。", "review");
    else {
      item.notBefore = Date.now() + waitTime(null,item.checks);
      uncertain(item);
    }
  }
}

export function bindImportDrawer() {
  openImportBtns.forEach((btn) => btn && btn.addEventListener("click", openDrawer));
  closeImportBtn.addEventListener("click", closeDrawer);
  backdrop.addEventListener("click", closeDrawer);
}

export function bindImportFiles() {
  document.addEventListener("account-clearing", () => {
    for (const item of state.queue) clearTimeout(item.timer);
  });
  bookFile.addEventListener("change", () => {
    // FileList 是"活"的：先转成数组，再清空 input，否则清空会把列表一起清掉，
    // 表现为"点选择文件、选完什么也没发生"（拖拽走的是另一条路径，所以没事）。
    const files = Array.from(bookFile.files || []);
    bookFile.value = "";
    enqueueFiles(files);
  });
  ["dragenter", "dragover"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    dropzone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.remove("dragover");
    });
  });
  dropzone.addEventListener("drop", (e) => {
    enqueueFiles(e.dataTransfer && e.dataTransfer.files);
  });
}
