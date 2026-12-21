import { layoutText, readingTables } from "./reading-layout.js";
import { refreshPageInfo } from "./page-preview.js";
import {
  BOOK_WINDOW_RADIUS,
  LARGE_BOOK_CHARS,
  askFromSelectionBtn,
  bookTextCache,
  clearPassageBtn,
  evidenceBody,
  evidenceMeta,
  input,
  readerBody,
  readerMeta,
  state,
  syncToMidBtn
} from "./state.js";

export function showReaderEmpty(meta, body) {
  document.dispatchEvent(new Event("reader-loading"));
  state.bookLoadToken++;
  state.bookFullText = "";
  state.bookIsLarge = false;
  state.midWindowCenter = 0;
  state.lastLocate = null;
  syncToMidBtn.disabled = true;
  readerMeta.className = "reader-meta empty";
  readerMeta.textContent = meta;
  readerBody.className = "book-stream empty";
  readerBody.textContent = body;
  if (state.selectedBook) {
    const retry = document.createElement("button");
    retry.className = "btn secondary";
    retry.textContent = "重新加载";
    retry.onclick = () => loadBook(state.selectedBook);
    readerBody.append(retry);
  }
  evidenceMeta.className = "reader-meta empty";
  evidenceMeta.textContent = "原文对照";
  evidenceBody.className = "book-stream empty";
  evidenceBody.textContent =
    "选择来源";
}

function windowBounds(fullLen, center, radius) {
  let start = Math.max(0, Math.floor(center) - radius);
  let end = Math.min(fullLen, Math.floor(center) + radius);
  const want = radius * 2;
  if (end - start < want) {
    if (start === 0) end = Math.min(fullLen, want);
    else if (end === fullLen) start = Math.max(0, fullLen - want);
  }
  return { start: start, end: end };
}

export function paintBookWindow(el,full,opts={}) {
  const mark=paintTextWindow(el,full,opts);
  el.windowStart=opts.windowStart || 0;
  const doc=opts.doc;
  const tables=doc && full && bookTextCache.get(doc)===full ? bookTextCache.tables?.get(doc) || [] : [];
  const flow=!!doc && /\.(?:pdf|docx|pptx)$/i.test(doc);
  if (full && (tables.length || flow)) layoutText(el,full,opts.windowStart || 0,tables,flow);
  return mark;
}

function paintTextWindow(el, full, opts) {
  opts = opts || {};
  el.className = "book-stream";
  el.textContent = "";
  const text = full || "";
  if (!text) {
    el.textContent = "（空书）";
    return null;
  }
  const useWindow = opts.forceWindow ?? text.length > LARGE_BOOK_CHARS;
  if (!useWindow) {
    if (!opts.highlight || opts.highlight.start == null || opts.highlight.end == null) {
      el.textContent = text;
      return null;
    }
    const hs = Math.max(0, Math.min(Number(opts.highlight.start), text.length));
    const he = Math.max(hs, Math.min(Number(opts.highlight.end), text.length));
    el.appendChild(document.createTextNode(text.slice(0, hs)));
    const markFull = document.createElement("mark");
    markFull.className = "hit-mark";
    markFull.id = opts.markId || "evidence-hit";
    markFull.textContent = text.slice(hs, he);
    el.appendChild(markFull);
    el.appendChild(document.createTextNode(text.slice(he)));
    return markFull;
  }

  let center = opts.center != null ? Number(opts.center) : 0;
  if (opts.highlight && opts.highlight.start != null) {
    const hs0 = Number(opts.highlight.start);
    const he0 =
      opts.highlight.end != null ? Number(opts.highlight.end) : hs0;
    center = Math.floor((hs0 + he0) / 2);
  }
  const bounds = windowBounds(text.length, center, BOOK_WINDOW_RADIUS);

  opts.windowStart=bounds.start;
  if (bounds.start > 0) {
    const tip = document.createElement("p");
    tip.className = "empty";
    tip.textContent =
      "……上文已省略（约前 " + bounds.start + " 字）。滚到顶部可加载更前。";
    el.appendChild(tip);
  }
  const slice = text.slice(bounds.start, bounds.end);
  let mark = null;
  if (opts.highlight && opts.highlight.start != null && opts.highlight.end != null) {
    const hs = Number(opts.highlight.start);
    const he = Number(opts.highlight.end);
    const localS = Math.max(0, Math.min(hs - bounds.start, slice.length));
    const localE = Math.max(localS, Math.min(he - bounds.start, slice.length));
    if (hs < bounds.end && he > bounds.start) {
      el.appendChild(document.createTextNode(slice.slice(0, localS)));
      mark = document.createElement("mark");
      mark.className = "hit-mark";
      mark.id = opts.markId || "evidence-hit";
      mark.textContent = slice.slice(localS, localE);
      el.appendChild(mark);
      el.appendChild(document.createTextNode(slice.slice(localE)));
    } else {
      el.appendChild(document.createTextNode(slice));
    }
  } else {
    el.appendChild(document.createTextNode(slice));
  }
  if (bounds.end < text.length) {
    const tip2 = document.createElement("p");
    tip2.className = "empty";
    tip2.textContent =
      "……下文已省略（还剩约 " +
      (text.length - bounds.end) +
      " 字）。滚到底部可加载更后。";
    el.appendChild(tip2);
  }
  return mark;
}

export function paintReadingView(body,model,center,highlight) {
  const mark = paintBookWindow(body, model.bookFullText, {
    center: center != null ? center : model.midWindowCenter,
    highlight: highlight || null,
    forceWindow: model.bookIsLarge,
    markId: model.readingDoc ? "reference-hit" : "mid-hit",
    doc:model.readingDoc ?? model.selectedBook,
  });
  if (model.bookIsLarge) {
    model.midWindowCenter=highlight ? Math.floor((highlight.start+highlight.end)/2) : center ?? model.midWindowCenter;
  }
  if (model.midWindowCenter <= BOOK_WINDOW_RADIUS) {
    const node = body.firstChild;
    const heading = node?.nodeType === 3 && node.data.match(/^\s*[^\n]{1,36}(?=\n)/);
    if (heading && !/[。！？]$/.test(heading[0])) {
      node.deleteData(0,heading[0].length);
      const title = document.createElement("strong");
      title.className = node.data.startsWith("\n\n") ? "opening spaced" : "opening";
      title.textContent = heading[0];
      body.prepend(title);
    }
  }
  return mark;
}

export function paintMidPane(center,highlight) {
  return paintReadingView(readerBody,state,center,highlight);
}

export function extendReadingWindow(body,model) {
  if (!model.bookIsLarge || !model.bookFullText || !body.clientHeight) return;
  const el = body;
  const nearTop = el.scrollTop < 48;
  const nearBottom =
    el.scrollTop + el.clientHeight > el.scrollHeight - 48;
  if (!nearTop && !nearBottom) return;
  const win = windowBounds(
    model.bookFullText.length,
    model.midWindowCenter,
    BOOK_WINDOW_RADIUS
  );
  if ((nearBottom && win.end === model.bookFullText.length) || (nearTop && !win.start)) return;
  const fraction = el.scrollTop / Math.max(1,el.scrollHeight-el.clientHeight);
  const offset = win.start + fraction * (win.end - win.start);
  paintReadingView(body,model,offset,null);
  const next = windowBounds(model.bookFullText.length,offset,BOOK_WINDOW_RADIUS);
  el.scrollTop = (el.scrollHeight-el.clientHeight)*(offset-next.start)/(next.end-next.start);
}

export async function loadBook(docId) {
  document.dispatchEvent(new Event("reader-loading"));
  state.reading=null;
  state.liveSelection="";
  askFromSelectionBtn.disabled=true;
  state.refreshPassage();
  clearTimeout(state.readerScrollTimer);
  state.bookFullText = "";
  state.bookIsLarge = false;
  const token = ++state.bookLoadToken;
  state.lastLocate = null;
  syncToMidBtn.disabled = true;
  state.midWindowCenter = 0;
  state.bookPageTotal = 0;
  document.querySelector("#view-original").hidden = true;
  readerMeta.className = "reader-meta";
  readerMeta.textContent = "正在打开「" + docId + "」…";
  readerBody.className = "book-stream empty";
  readerBody.textContent = "加载全书中…";
  evidenceMeta.className = "reader-meta";
  evidenceMeta.textContent = "准备阅读区…";
  evidenceBody.className = "book-stream empty";
  evidenceBody.textContent = "加载中…";
  try {
    const res = await fetch("/book/text?doc_id=" + encodeURIComponent(docId),{cache:"no-store"});
    const data = await res.json();
    if (token !== state.bookLoadToken) return;
    if (!res.ok || !data?.ok || typeof data.text!=="string" ||
        (data.doc_id!=null && data.doc_id!==docId)) {
      showReaderEmpty(
        "无法打开",
        "暂时无法读取这本书。"
      );
      return;
    }
    state.bookFullText = data.text || "";
    const version=res.headers?.get("X-Document-Version");
    state.openReading(docId,data.doc_id===docId ? version : null);
    bookTextCache.set(docId,state.bookFullText,readingTables(state.bookFullText,data.tables),state.reading?.version);
    if (!state.evidenceDoc) {
      state.evidenceDoc = docId;
      state.evidenceText = state.bookFullText;
    }
    const chars =
      data.char_count != null ? data.char_count : state.bookFullText.length;
    state.bookIsLarge = chars > LARGE_BOOK_CHARS;
    readerMeta.className = "reader-meta";
    readerMeta.textContent = Number(chars).toLocaleString("zh-CN") + " 字";
    if (state.lastLocate && state.evidenceDoc === docId) syncToMidBtn.disabled = !state.bookFullText;
    readerBody.scrollTop = 0;
    if (!state.lastLocate && state.evidenceDoc === docId) {
      evidenceMeta.textContent = "原文对照";
      evidenceBody.textContent = "选择来源";
    }
    document.dispatchEvent(new Event("reader-ready"));
    refreshPageInfo(docId,version);
  } catch (err) {
    if (token !== state.bookLoadToken) return;
    showReaderEmpty(
      "无法打开",
      "加载失败，请检查连接。"
    );
  }
}

export function isEpubDoc(doc) {
  return /\.epub$/i.test(String(doc || ""));
}

export function setPendingPassage(text) {
  const quote=(text || "").trim();
  state.passageRef=quote ? {quote,origin:state.reading} : null;
  state.pendingPassage=quote;
  state.refreshPassage();
}

function selectionInsideReader() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return "";
  const text = String(sel.toString() || "").trim();
  if (!text) return "";
  const range = sel.getRangeAt(0);
  const node = range.commonAncestorContainer;
  const el = node.nodeType === 1 ? node : node.parentElement;
  if (!el || !readerBody.contains(el)) return "";
  return range.toString().trim();
}

function refreshSelectionButton() {
  state.liveSelection = selectionInsideReader();
  askFromSelectionBtn.disabled = !state.liveSelection;
}

export function bindReaderScroll() {
  readerBody.addEventListener("scroll", () => {
    if (!state.bookIsLarge) return;
    if (state.readerScrollTimer) clearTimeout(state.readerScrollTimer);
    state.readerScrollTimer = setTimeout(extendReadingWindow, 120, readerBody, state);
  });
}

export function bindSelectionActions() {
  input.addEventListener("input",()=>{
    if (state.passageRef?.suggestion) delete state.passageRef.suggestion;
  });
  document.addEventListener("selectionchange", refreshSelectionButton);
  askFromSelectionBtn.addEventListener("click", () => {
    const text = state.liveSelection || selectionInsideReader();
    if (!text) return;
    const generated = state.passageRef?.suggestion===input.value;
    setPendingPassage(text);
    const picked=state.selectionOffset;
    if (picked?.text===text && picked.doc===state.selectedBook && picked.edition===state.reading?.version)
      state.passageRef.start=picked.start;
    state.selectionOffset=null;
    const suggest = !input.value.trim();
    if (suggest) input.value = "请解释我选中的这段话";
    if (suggest || generated) state.passageRef.suggestion=input.value;
    document.dispatchEvent(new CustomEvent("desk-go",{detail:"chat"}));
    input.focus();
    if (suggest) input.select();
  });
  clearPassageBtn.addEventListener("click", () => setPendingPassage(""));
}
