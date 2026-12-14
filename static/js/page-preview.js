import {
  closePageSheetBtn,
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

export async function refreshPageInfo(doc) {
  state.bookPageTotal = 0;
  state.bookPageCurrent = 1;
  if (viewOriginalBtn) viewOriginalBtn.disabled = true;
  if (!doc) return;
  try {
    const res = await fetch("/book/pages?doc_id=" + encodeURIComponent(doc));
    const data = await res.json();
    if (state.selectedBook !== doc) return;
    state.bookPageTotal = data && data.ok ? Number(data.pages) || 0 : 0;
    if (viewOriginalBtn) {
      // EPUB 没有"原件页"（页面图像只有 PDF 才有），别留一个点了没反应的按钮。
      const noPages = state.bookPageTotal < 1;
      viewOriginalBtn.disabled = noPages;
      viewOriginalBtn.hidden = noPages;
      viewOriginalBtn.title = noPages
        ? "这个格式没有页面图像，原文请看中间阅读区"
        : "查看 PDF 原件页";
    }
  } catch (err) {
    state.bookPageTotal = 0;
  }
}

async function loadPageStructure(doc, page) {
  state.pageStructBlocks = [];
  if (pageStructureEl) {
    pageStructureEl.hidden = true;
    pageStructureEl.textContent = "";
  }
  if (pageStructureBtn) {
    pageStructureBtn.disabled = true;
    pageStructureBtn.textContent = "结构";
  }
  try {
    const res = await fetch(
      "/book/structure?doc_id=" +
        encodeURIComponent(doc) +
        "&page=" +
        encodeURIComponent(page)
    );
    const data = await res.json();
    if (!res.ok || !data || !data.ok) return;
    if (state.selectedBook !== doc || state.bookPageCurrent !== page) return;
    state.pageStructBlocks = data.blocks || [];
    if (pageStructureEl) {
      pageStructureEl.textContent = state.pageStructBlocks.join("\n\n");
    }
    if (pageStructureBtn) {
      pageStructureBtn.disabled = state.pageStructBlocks.length === 0;
    }
  } catch (err) {
    state.pageStructBlocks = [];
  }
}

let pageRequest, pageImage;

function releasePage() {
  pageRequest?.abort();
  if (pageImage) URL.revokeObjectURL(pageImage);
  pageImage = null;
  pageSheetImg.removeAttribute("src");
}

async function loadPageImage(doc,page) {
  releasePage();
  pageRequest = new AbortController();
  const {signal} = pageRequest;
  try {
    const query = new URLSearchParams({doc_id:doc,page,dpi:130});
    const response = await fetch("/book/page?"+query,{signal});
    if (!response.ok) throw new Error();
    const blob = await response.blob();
    if (signal.aborted || state.selectedBook!==doc) return;
    pageImage = URL.createObjectURL(blob);
    pageSheetImg.src = pageImage;
  } catch {
    if (!signal.aborted) pageSheetMeta.textContent = "原件页加载失败，请稍后再试。";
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
  loadPageImage(state.selectedBook,page);
  pageSheetImg.alt = "第 " + page + " 页";
  pagePos.textContent = page + " / " + total;
  pagePrevBtn.disabled = page <= 1;
  pageNextBtn.disabled = page >= total;
  loadPageStructure(state.selectedBook, page);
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
  if (pageStructureEl) {
    pageStructureEl.hidden = true;
  }
  if (pageStructureBtn) {
    pageStructureBtn.textContent = "结构";
  }
  if (pageSheetBackdrop) {
    pageSheetBackdrop.classList.remove("open");
    pageSheetBackdrop.hidden = true;
  }
}

export function bindOriginalPage() {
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
  if (pageSheetImg) {
    pageSheetImg.addEventListener("error", () => {
      pageSheetMeta.textContent = "原件页加载失败（可能还在转换，稍后再试）。";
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
