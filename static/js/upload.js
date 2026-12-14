import { refreshLibrary } from "./library.js";
import { bindUploadAccount } from "./auth.js";
import { escapeHtml } from "./markdown.js";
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

function renderQueue() {
  importQueueEl.innerHTML = "";
  if (!state.queue.length) {
    importQueueEl.innerHTML = '<li><p class="empty">还没有排队的文件。</p></li>';
    return;
  }
  state.queue.forEach((item) => {
    const li = document.createElement("li");
    li.dataset.id = String(item.id);
    const statusClass =
      item.status === "done" ? "ok" : item.status === "error" ? "err" : "";
    let progressHtml = "";
    if (item.status === "uploading") {
      progressHtml =
        '<div class="progress"><i style="width:' +
        (item.progress || 0) +
        '%"></i></div>';
    } else if (item.status === "indexing") {
      progressHtml = '<div class="progress indeterminate"><i></i></div>';
    }
    let actions = "";
    if (item.status === "error") {
      actions =
        '<div class="q-actions"><button type="button" class="btn secondary" data-retry="' +
        item.id +
        '">重试</button></div>';
    }
    li.innerHTML =
      '<div class="q-name">' +
      escapeHtml(item.name) +
      '</div><div class="q-status ' +
      statusClass +
      '">' +
      escapeHtml(item.message) +
      "</div>" +
      progressHtml +
      actions;
    importQueueEl.appendChild(li);
  });
  importQueueEl.querySelectorAll("[data-retry]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-retry"));
      const item = state.queue.find((q) => q.id === id);
      if (!item || !item.file) return;
      item.status = "queued";
      item.message = "排队中…";
      item.progress = 0;
      item.error = "";
      renderQueue();
      pumpQueue();
    });
  });
}

function enqueueFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  files.forEach((file) => {
    state.queueSeq += 1;
    const id = state.queueSeq;
    if (DEFERRED_EXT.test(file.name)) {
      state.queue.push({
        id,
        file: null,
        name: file.name,
        status: "error",
        progress: 0,
        message: "本版暂不支持 MOBI/AZW3。",
      });
      return;
    }
    if (!ALLOWED_EXT.test(file.name)) {
      state.queue.push({
        id,
        file: null,
        name: file.name,
        status: "error",
        progress: 0,
        message: "不支持的格式。请用 PDF / TXT / MD / EPUB / DOCX / PPTX。",
      });
      return;
    }
    state.queue.push({
      id,
      file,
      name: file.name,
      status: "queued",
      progress: 0,
      message: "排队中…",
    });
  });
  renderQueue();
  openDrawer();
  pumpQueue();
}

function uploadWithProgress(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/upload");
    const verify = bindUploadAccount(xhr);
    xhr.responseType = "json";
    xhr.upload.onprogress = (evt) => {
      if (!evt.lengthComputable) return;
      onProgress(Math.max(1, Math.round((evt.loaded / evt.total) * 100)));
    };
    xhr.onload = () => {
      try { verify(); } catch (error) { reject(error); return; }
      const data = xhr.response;
      if (xhr.status >= 200 && xhr.status < 300 && data && data.ok) {
        resolve(data);
      } else {
        const msg =
          (data && data.error) || "导入失败（HTTP " + xhr.status + "）。";
        reject(new Error(msg));
      }
    };
    xhr.onerror = () => reject(new Error("网络错误，上传中断。"));
    xhr.onabort = () => reject(new Error("导入已中止。"));
    const body = new FormData();
    body.append("file", file, file.name);
    xhr.send(body);
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function pollJob(jobId, item) {
  // 后台 worker 可能几十秒到几分钟；轮询到 ready/failed。
  for (let i = 0; i < 600; i += 1) {
    await sleep(1200);
    const res = await fetch("/upload/status?job_id=" + encodeURIComponent(jobId));
    let data = {};
    try {
      data = await res.json();
    } catch (_) {}
    if (!res.ok) {
      throw new Error((data && data.error) || "查询索引任务失败（HTTP " + res.status + "）。");
    }
    const job = data.job || {};
    if (job.status === "failed") {
      throw new Error(job.error || "后台索引失败。");
    }
    if (job.status === "ready") {
      item.status = "done";
      item.progress = 100;
      item.message = "完成 · " + (job.chunks || "?") + " 段";
      renderQueue();
      return job;
    }
    item.status = "indexing";
    item.message =
      job.status === "running" ? "正在后台索引…" : "已上传，等待处理…";
    renderQueue();
  }
  throw new Error("索引超时，请稍后刷新书库。");
}

async function pumpQueue() {
  if (state.queueRunning) return;
  state.queueRunning = true;
  try {
    while (true) {
      const item = state.queue.find((q) => q.status === "queued");
      if (!item) break;
      item.status = "uploading";
      item.message = "正在上传…";
      item.progress = 0;
      renderQueue();
      try {
        item.status = "uploading";
        const data = await uploadWithProgress(item.file, (pct) => {
          item.progress = pct;
          if (pct >= 100) {
            item.status = "indexing";
            item.message = "正在写入检索库…";
          } else {
            item.message = "正在上传 " + pct + "%";
          }
          renderQueue();
        });
        // P1：202 返回 job_id，后续轮询状态；Redis 不可用时服务端会退回同步。
        if (data.job_id) {
          item.status = "indexing";
          item.message = "已上传，后台索引中…";
          renderQueue();
          const job = await pollJob(data.job_id, item);
          item.file = null;
          await refreshLibrary(job.filename || item.name);
          renderQueue();
          continue;
        }
        // 同步降级：服务端已在本请求里完成索引
        if (item.status !== "indexing") {
          item.status = "indexing";
          item.message = "正在写入检索库…";
          renderQueue();
        }
        item.status = "done";
        item.progress = 100;
        item.message =
          "完成 · " + (data.chunks || "?") + " 段";
        item.file = null;
        await refreshLibrary(data.filename || item.name);
        renderQueue();
      } catch (err) {
        item.status = "error";
        item.message = err && err.message ? err.message : String(err);
        renderQueue();
      }
    }
  } finally {
    state.queueRunning = false;
  }
}

export function bindImportDrawer() {
  openImportBtns.forEach((btn) => btn && btn.addEventListener("click", openDrawer));
  closeImportBtn.addEventListener("click", closeDrawer);
  backdrop.addEventListener("click", closeDrawer);
}

export function bindImportFiles() {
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
