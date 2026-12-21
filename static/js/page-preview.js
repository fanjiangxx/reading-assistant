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
let pageVersion, reference, activeSheet;
const positions=new Map();
const positionId=(doc,version)=>JSON.stringify([doc,version]);

function selectReference(item) {
  if (reference===item) return;
  if (activeSheet?.source) closePageSheet();
  reference=item;
  const btn=document.querySelector("#reference-original");
  btn.hidden=!item || !validVersion(item.version) || !/\.(?:pdf|docx|pptx)$/i.test(item.doc);
  if (!btn.hidden) {
    btn.title="查看《"+item.doc+"》原件";
    btn.setAttribute("aria-label",btn.title);
  }
}

function versionOf(response) {
  return response.headers?.get(versionHeader) ?? null;
}

function validVersion(value) {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}

function beginRequest(doc, version, source=null) {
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
    current: () => !controller.signal.aborted && currentUser === state.currentUser &&
      (source ? source===reference && source.valid() : doc===state.selectedBook &&
        bookLoadToken===state.bookLoadToken && bookSwitchToken===state.bookSwitchToken)
  };
}

function setPageCount(total) {
  state.bookPageTotal = total;
  if (!viewOriginalBtn) return;
  viewOriginalBtn.disabled = viewOriginalBtn.hidden = !total;
  viewOriginalBtn.title = total
    ? "查看《"+state.selectedBook+"》原件"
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
    if (!request.current() || !res.ok || !data?.ok || data.doc_id!=null && data.doc_id!==doc) return;
    const received = versionOf(res);
    if (received !== null && !validVersion(received)) return;
    if (version !== null && received !== version) return;
    const total = Number(data.pages);
    if (!Number.isSafeInteger(total) || total <= 0) return;
    pageVersion = received;
    const previous=received && positions.get(positionId(doc,received));
    if (previous && previous<=total) state.bookPageCurrent=previous;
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
    pageStructureBtn.setAttribute?.("aria-pressed","false");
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
    if (data.doc_id!=null && data.doc_id!==doc || data.page!=null && data.page!==page) return;
    state.pageStructBlocks = data.blocks;
    if (pageStructureEl) paintPageBlocks(pageStructureEl,data.blocks);
    if (pageStructureBtn) pageStructureBtn.disabled = !data.blocks.length || activeSheet?.cursor!==page;
  } catch {
    if (request.current()) clearStructure();
  }
}

function releasePage(keep=false) {
  pageRequest?.abort();
  pageRequest = null;
  clearStructure();
  if (keep) return;
  state.originalLayout?.clear();
  imageElement.removeAttribute("src");
  if (pageImage) URL.revokeObjectURL(pageImage);
  pageImage = null;
}

async function loadPageImage(doc, page, request) {
  let next;
  try {
    const query = new URLSearchParams({doc_id:doc, page, dpi:130});
    const response = await fetch("/book/page?" + query, request.options);
    if (!request.accepts(response)) throw new Error();
    const blob = await response.blob();
    if (!request.current()) return;
    // An error queued on the previous image carries no request identity.
    const image = imageElement.cloneNode(false);
    next=URL.createObjectURL(blob);
    image.src=next;
    if (image.decode) await image.decode();
    if (!request.current()) return;
    image.hidden=false;
    image.alt="第 "+page+" 页";
    state.originalLayout?.clear();
    imageElement.replaceWith(image);
    if (pageImage) URL.revokeObjectURL(pageImage);
    pageImage=next;
    next=null;
    imageElement = image;
    image.addEventListener("error", () => {
      if (request.current()) pageSheetMeta.textContent = "原件页加载失败（可能还在转换，稍后再试）。";
    }, {once:true});
    pageSheetMeta.textContent="第 "+page+" / "+activeSheet.total+" 页";
    pagePos.textContent=page+" / "+activeSheet.total;
    state.originalLayout?.paint(activeSheet,image,request,goPage,n=>{
      if (activeSheet.version) positions.set(positionId(doc,activeSheet.version),n);
      if (!activeSheet.source) state.bookPageCurrent=n;
    });
  } catch {
    if (request.current()) {
      state.originalLayout?.clear();
      imageElement.removeAttribute("src");
      imageElement.alt="";
      imageElement.hidden=true;
      pageSheetMeta.textContent = "原件页加载失败，请稍后再试。";
      pagePos.textContent=page+" / "+activeSheet.total;
    }
  } finally {
    if (next) URL.revokeObjectURL(next);
  }
}

function renderPageSheet() {
  if (!activeSheet) return;
  const {doc,version,total,source}=activeSheet;
  if (!total || source && !source.valid()) return;
  const page=activeSheet.page=Math.min(Math.max(1,activeSheet.page),total);
  if (!source) state.bookPageCurrent=page;
  if (version) positions.set(positionId(doc,version),page);
  activeSheet.cursor=page;
  pageSheetTitle.textContent=doc;
  pageSheetMeta.textContent="正在打开第 "+page+" 页…";
  releasePage(true);
  const request=beginRequest(doc,version,source);
  pageRequest=request.controller;
  loadPageImage(doc,page,request);
  pagePos.textContent="加载中…";
  const focus=document.activeElement;
  pagePrevBtn.disabled=page<=1;
  pageNextBtn.disabled=page>=total;
  if (focus===pageNextBtn && pageNextBtn.disabled) pagePrevBtn.focus();
  if (focus===pagePrevBtn && pagePrevBtn.disabled) pageNextBtn.focus();
  const scroll=document.querySelector("#page-sheet-body");
  if (scroll && !pageImage) scroll.scrollTop=scroll.scrollLeft=0;
  loadPageStructure(doc,page,request);
}

function goPage(n) {
  if (!activeSheet || !activeSheet.total) return;
  activeSheet.page=n;
  renderPageSheet();
}

function showSheet(sheet) {
  releasePage();
  activeSheet=sheet;
  pageSheetTitle.textContent=sheet.doc;
  pageSheetMeta.textContent="正在打开…";
  pagePos.textContent="";
  pagePrevBtn.disabled=pageNextBtn.disabled=true;
  pageSheet.classList.add("open");
  pageSheet.setAttribute("aria-hidden", "false");
  if (pageSheetBackdrop) {
    pageSheetBackdrop.hidden = false;
    pageSheetBackdrop.classList.add("open");
  }
}

function openPageSheet(page) {
  if (!state.selectedBook || !state.bookPageTotal || !pageSheet) return;
  showSheet({doc:state.selectedBook,version:pageVersion ?? null,
    page:Number(page) || 1,total:state.bookPageTotal});
  renderPageSheet();
}

async function openReference() {
  const source=reference;
  if (!source?.valid() || !validVersion(source.version)) return;
  const {doc,version}=source;
  const sheet={source,doc,version,total:0,page:positions.get(positionId(doc,version)) || 1};
  showSheet(sheet);
  const request=beginRequest(doc,version,source);
  pageRequest=request.controller;
  try {
    const res=await fetch("/book/pages?doc_id="+encodeURIComponent(doc),request.options);
    if (!request.current()) return;
    if (res.status===409 || res.ok && !request.accepts(res)) {
      pageSheetMeta.textContent="原件版本已变化，请重新打开这本书。";
      return;
    }
    if (!res.ok) throw Error();
    const data=await res.json();
    if (!request.current()) return;
    if (!data.ok || data.doc_id!=null && data.doc_id!==doc ||
        !Number.isSafeInteger(data.pages) || data.pages<1) throw Error();
    sheet.total=data.pages;
    renderPageSheet();
  } catch {
    if (request.current()) pageSheetMeta.textContent="暂时无法读取原件。";
  }
}

export function closePageSheet() {
  const wasOpen=!!activeSheet;
  activeSheet=null;
  if (!pageSheet) return;
  releasePage();
  state.originalLayout?.close();
  pageSheet.classList.remove("open");
  pageSheet.setAttribute("aria-hidden", "true");
  if (pageSheetBackdrop) {
    pageSheetBackdrop.classList.remove("open");
    pageSheetBackdrop.hidden = true;
  }
  if (wasOpen && typeof Event==="function") document.dispatchEvent(new Event("original-closed"));
}

export function bindOriginalPage() {
  document.addEventListener("reader-loading", resetPages);
  document.addEventListener("account-clearing",()=>{
    resetPages();
    selectReference(null);
    positions.clear();
    pageSheetTitle.textContent=pageSheetMeta.textContent=pagePos.textContent="";
  });
  document.addEventListener("reading-reference",e=>selectReference(e.detail));
  document.addEventListener("source-page",e=>{
    const {doc,version,page}=e.detail;
    if (validVersion(version) && Number.isSafeInteger(page) && page>0)
      positions.set(positionId(doc,version),page);
  });
  document.querySelector("#reference-original")?.addEventListener("click",openReference);
  if (viewOriginalBtn) {
    viewOriginalBtn.addEventListener("click", () => openPageSheet(state.bookPageCurrent));
  }
  const closePageSheetBtn = document.querySelector("#close-page-sheet");
  if (closePageSheetBtn) closePageSheetBtn.addEventListener("click", closePageSheet);
  if (pageSheetBackdrop) pageSheetBackdrop.addEventListener("click", closePageSheet);
  if (pagePrevBtn) {
    pagePrevBtn.addEventListener("click", () => {
      if (activeSheet) goPage(activeSheet.cursor-(activeSheet.step || 1));
    });
  }
  if (pageNextBtn) {
    pageNextBtn.addEventListener("click", () => {
      if (activeSheet) goPage(activeSheet.cursor+(activeSheet.step || 1));
    });
  }
  if (pageStructureBtn) {
    pageStructureBtn.addEventListener("click", () => {
      if (!pageStructureEl || state.pageStructBlocks.length === 0) return;
      const scroll=document.querySelector("#page-sheet-body");
      const show=pageStructureEl.hidden;
      if (show && activeSheet) activeSheet.imageTop=scroll?.scrollTop;
      pageStructureEl.hidden=!show;
      pageStructureBtn.textContent=show?"原图":"结构";
      pageStructureBtn.setAttribute?.("aria-pressed",String(show));
      if (scroll) scroll.scrollTop=show?0:(activeSheet?.imageTop || 0);
      if (show) pageStructureEl.focus?.({preventScroll:true});
    });
  }
}
