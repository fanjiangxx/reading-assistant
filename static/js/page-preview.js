import { paintPageBlocks } from "./reading-layout.js";
import {
  pageNextBtn,
  pagePos,
  pagePrevBtn,
  pageSheet,
  pageSheetBackdrop,
  pageSheetImg,
  pageSheetMeta,
  pageSheetTitle,
  pageStructureBtn,
  pageStructureEl,
  state,
  viewOriginalBtn
} from "./state.js";

let infoRequest, pageRequest, pageImage;
let imageElement = pageSheetImg;

const versionHeader = "X-Document-Version";
let pageVersion;

function versionOf(response) {
  return response.headers?.get(versionHeader) ?? null;
}

function validVersion(value) {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}

function beginRequest(doc, version) {
  const {currentUser, bookLoadToken, bookSwitchToken} = state;
  const controller = new AbortController();
  return {
    controller,
    options: {
      signal: controller.signal,
      cache: "no-store",
      headers: version ? {[versionHeader]:version} : {}
    },
    accepts: response => response.ok && versionOf(response) === version,
    current: () => !controller.signal.aborted && doc === state.selectedBook &&
      currentUser === state.currentUser && bookLoadToken === state.bookLoadToken &&
      bookSwitchToken === state.bookSwitchToken
  };
}

function setPageCount(total) {
  state.bookPageTotal = total;
  if (!viewOriginalBtn) return;
  viewOriginalBtn.disabled = viewOriginalBtn.hidden = !total;
  viewOriginalBtn.title = total
    ? "查看 PDF 原件页"
    : "这个格式没有页面图像，原文请看中间阅读区";
}

function resetPages() {
  infoRequest?.abort();
  infoRequest = null;
  pageVersion = null;
  closePageSheet();
  setPageCount(0);
}

export async function refreshPageInfo(doc, version = null) {
  resetPages();
  state.bookPageCurrent = 1;
  if (!doc || doc !== state.selectedBook || (version !== null && !validVersion(version))) return;
  const request = beginRequest(doc, version);
  infoRequest = request.controller;
  try {
    const res = await fetch("/book/pages?doc_id=" + encodeURIComponent(doc), request.options);
    const data = await res.json();
    if (!request.current() || !res.ok || !data?.ok) return;
    const received = versionOf(res);
    if (received !== null && !validVersion(received)) return;
    if (version !== null && received !== version) return;
    const total = Number(data.pages);
    if (!Number.isSafeInteger(total) || total <= 0) return;
    pageVersion = received;
    setPageCount(total);
  } catch {
    if (request.current()) setPageCount(0);
  }
}

function clearStructure() {
  state.pageStructBlocks = [];
  if (pageStructureEl) {
    pageStructureEl.hidden = true;
    pageStructureEl.textContent = "";
  }
  if (pageStructureBtn) {
    pageStructureBtn.disabled = true;
    pageStructureBtn.textContent = "结构";
  }
}

async function loadPageStructure(doc, page, request) {
  try {
    const query = new URLSearchParams({doc_id:doc, page});
    const res = await fetch("/book/structure?" + query, request.options);
    const data = await res.json();
    if (!request.current() || !request.accepts(res) || !data?.ok || !Array.isArray(data.blocks)) return;
    state.pageStructBlocks = data.blocks;
    if (pageStructureEl) paintPageBlocks(pageStructureEl,data.blocks);
    if (pageStructureBtn) pageStructureBtn.disabled = !data.blocks.length;
  } catch {
    if (request.current()) clearStructure();
  }
}

function releasePage() {
  pageRequest?.abort();
  pageRequest = null;
  clearStructure();
  imageElement.removeAttribute("src");
  if (pageImage) URL.revokeObjectURL(pageImage);
  pageImage = null;
}

async function loadPageImage(doc, page, request) {
  try {
    const query = new URLSearchParams({doc_id:doc, page, dpi:130});
    const response = await fetch("/book/page?" + query, request.options);
    if (!request.accepts(response)) throw new Error();
    const blob = await response.blob();
    if (!request.current()) return;
    // An error queued on the previous image carries no request identity.
    const image = imageElement.cloneNode(false);
    imageElement.replaceWith(image);
    imageElement = image;
    image.addEventListener("error", () => {
      if (request.current()) pageSheetMeta.textContent = "原件页加载失败（可能还在转换，稍后再试）。";
    }, {once:true});
    pageImage = URL.createObjectURL(blob);
    image.src = pageImage;
  } catch {
    if (request.current()) pageSheetMeta.textContent = "原件页加载失败，请稍后再试。";
  }
}

function renderPageSheet() {
  if (!state.selectedBook || state.bookPageTotal < 1) return;
  const total = state.bookPageTotal;
  const page = Math.min(Math.max(1, state.bookPageCurrent), total);
  state.bookPageCurrent = page;
  const fmt = (state.selectedBook.split(".").pop() || "").toUpperCase();
  pageSheetTitle.textContent = state.selectedBook;
  pageSheetMeta.textContent =
    (fmt ? fmt + " 原件 · " : "") + "第 " + page + " / " + total + " 页";
  releasePage();
  const request = beginRequest(state.selectedBook, pageVersion ?? null);
  pageRequest = request.controller;
  loadPageImage(state.selectedBook, page, request);
  imageElement.alt = "第 " + page + " 页";
  pagePos.textContent = page + " / " + total;
  pagePrevBtn.disabled = page <= 1;
  pageNextBtn.disabled = page >= total;
  loadPageStructure(state.selectedBook, page, request);
}

function openPageSheet(page) {
  if (!state.selectedBook || state.bookPageTotal < 1 || !pageSheet) return;
  state.bookPageCurrent = Number(page) || 1;
  renderPageSheet();
  pageSheet.classList.add("open");
  pageSheet.setAttribute("aria-hidden", "false");
  if (pageSheetBackdrop) {
    pageSheetBackdrop.hidden = false;
    pageSheetBackdrop.classList.add("open");
  }
}

export function closePageSheet() {
  if (!pageSheet) return;
  releasePage();
  pageSheet.classList.remove("open");
  pageSheet.setAttribute("aria-hidden", "true");
  if (pageSheetBackdrop) {
    pageSheetBackdrop.classList.remove("open");
    pageSheetBackdrop.hidden = true;
  }
}

export function bindOriginalPage() {
  document.addEventListener("reader-loading", resetPages);
  document.addEventListener("account-clearing", resetPages);
  if (viewOriginalBtn) {
    viewOriginalBtn.addEventListener("click", () => openPageSheet(state.bookPageCurrent));
  }
  const closePageSheetBtn = document.querySelector("#close-page-sheet");
  if (closePageSheetBtn) closePageSheetBtn.addEventListener("click", closePageSheet);
  if (pageSheetBackdrop) pageSheetBackdrop.addEventListener("click", closePageSheet);
  if (pagePrevBtn) {
    pagePrevBtn.addEventListener("click", () => {
      state.bookPageCurrent = Math.max(1, state.bookPageCurrent - 1);
      renderPageSheet();
    });
  }
  if (pageNextBtn) {
    pageNextBtn.addEventListener("click", () => {
      state.bookPageCurrent = Math.min(state.bookPageTotal, state.bookPageCurrent + 1);
      renderPageSheet();
    });
  }
  if (pageStructureBtn) {
    pageStructureBtn.addEventListener("click", () => {
      if (!pageStructureEl || state.pageStructBlocks.length === 0) return;
      pageStructureEl.hidden = !pageStructureEl.hidden;
      pageStructureBtn.textContent = pageStructureEl.hidden ? "结构" : "收起结构";
    });
  }
}
