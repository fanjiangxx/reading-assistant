import { showToast } from "./library.js";
import { isEpubDoc, paintBookWindow, paintMidPane } from "./reader.js";
import { shortBookName } from "./scope.js";
import {
  CITE_RE,
  LARGE_BOOK_CHARS,
  bookTextCache,
  evidenceBody,
  evidenceMeta,
  readerBody,
  readerMeta,
  sourcesList,
  state,
  syncToMidBtn
} from "./state.js";

export function resolveCitations(text, hits) {
  const pool = Array.isArray(hits) ? hits : [];
  const items = [];
  const unknown = new Set();
  const mismatches = new Set();
  let incomplete = !pool.length;
  for (const match of text.matchAll(CITE_RE)) {
    const id = match[1].trim();
    const page = match[2];
    const tag = "[" + id + " p." + page + "]";
    const item = { raw: match[0], index: match.index, id, page, tag, hit: null };
    items.push(item);
    const exact = pool.filter(h => String(h?.id || "").trim() === id);
    const matches = exact.length ? exact : pool.filter(h => String(h?.id || "").endsWith("_" + id));
    if (!id || matches.length !== 1) {
      if (exact.length > 1) incomplete = true;
      unknown.add(tag);
      continue;
    }
    const hit = matches[0];
    const actual = String(hit.page || "").trim();
    if (!actual || !String(hit.doc_id || "").trim()) {
      incomplete = true;
    } else if (actual !== page) {
      mismatches.add(tag + "（实际 p." + actual + "）");
    } else {
      item.hit = hit;
    }
  }
  return { items, unknown: [...unknown], mismatches: [...mismatches], incomplete };
}

export function citeChipLabel(hit, hits) {
  const idx = hits.findIndex(candidate => candidate === hit);
  return String(idx + 1);
}

export function hitLocator(hit) {
  const doc = (hit && hit.doc_id) || state.selectedBook || "";
  const page = hit && hit.page != null ? hit.page : "?";
  if (isEpubDoc(doc)) {
    return "第 " + page + " 部分";
  }
  if (/\.(txt|md|markdown)$/i.test(doc)) return "全文";
  return "第 " + page + " 页";
}

function questionTerms(q) {
  const s = String(q || "").replace(
    /[\s，。；：！？、“”’（）()《》〈〉【】\[\]0-9.,;:!?"'()\-]/g,
    ""
  );
  const grams = new Set();
  for (let i = 0; i + 2 <= s.length; i += 1) grams.add(s.slice(i, i + 2));
  return Array.from(grams).slice(0, 40);
}

function sentenceHighlight(data, question, fullText) {
  const start = Number(data && data.start);
  const end = Number(data && data.end);
  const source = typeof fullText === "string" ? fullText : state.bookFullText;
  if (!source || !Number.isFinite(start) || !Number.isFinite(end)) {
    return data;
  }
  if (end <= start) return data;
  const chunk = source.slice(start, end);
  const grams = questionTerms(question);
  if (!grams.length || chunk.length < 80) return data;
  const parts = chunk.split(/(?<=[。！？；\n])/);
  let best = null;
  let bestScore = 0;
  let cursor = 0;
  parts.forEach((piece) => {
    const pieceStart = cursor;
    cursor += piece.length;
    if (!piece.trim()) return;
    let hits = 0;
    grams.forEach((g) => {
      if (piece.includes(g)) hits += 1;
    });
    if (!hits) return;
    const score = hits / Math.sqrt(Math.max(piece.length, 1));
    if (score > bestScore) {
      bestScore = score;
      best = { from: pieceStart, to: pieceStart + piece.length };
    }
  });
  if (!best) return data;
  return Object.assign({}, data, {
    start: start + best.from,
    end: start + best.to,
  });
}

async function bookTextFor(doc) {
  if (!doc) return "";
  if (bookTextCache.has(doc)) return bookTextCache.get(doc);
  const res = await fetch("/book/text?doc_id=" + encodeURIComponent(doc));
  const data = await res.json();
  const text = (data && data.text) || "";
  if (res.ok && text) bookTextCache.set(doc, text);
  return text;
}

let anchor = null;

function evidenceBounds(mark) {
  const box = evidenceBody.getBoundingClientRect();
  const rect = mark.getBoundingClientRect();
  return {top: rect.top - box.top, bottom: rect.bottom - box.top};
}

function trackEvidence() {
  if (!anchor) return;
  const { mark, doc, token } = anchor;
  if (state.evidenceToken !== token || state.evidenceDoc !== doc || !evidenceBody.contains(mark)) {
    anchor = null;
    return;
  }
  const width = evidenceBody.clientWidth;
  const height = evidenceBody.clientHeight;
  if (!height || !width) return;
  const resized = width !== anchor.width || height !== anchor.height;
  const {top, bottom} = evidenceBounds(mark);
  if (resized && anchor.visible && (!anchor.height || top < 0 || bottom > height)) {
    const offset = bottom - top >= height ? top : (top + bottom - height) / 2;
    evidenceBody.scrollTop += offset;
  } else if (!resized) {
    anchor.visible = top < height && bottom > 0;
  }
  anchor.width = width;
  anchor.height = height;
}

function jumpEvidenceToLocate(data) {
  // 段落级 → 句子级：只高亮与问题最相关的那一句，减少"满屏黄底"。
  const narrowed = sentenceHighlight(data, state.lastQuestionText, state.evidenceText);
  const sameBook = state.evidenceDoc === state.selectedBook;
  state.lastLocate = sameBook ? narrowed : null;
  syncToMidBtn.disabled = !(state.lastLocate && state.bookFullText);
  const cross = state.evidenceDoc && state.evidenceDoc !== state.selectedBook;
  evidenceMeta.className = "reader-meta";
  evidenceMeta.textContent =
    (cross ? "《" + shortBookName(state.evidenceDoc) + "》· " : "") +
    hitLocator({
      id: data.chunk_id,
      page: data.page,
      doc_id: state.evidenceDoc || state.selectedBook,
    }) +
    " · 原文";
  const mark = paintBookWindow(evidenceBody, state.evidenceText, {
    highlight: narrowed,
    forceWindow: state.evidenceText.length > LARGE_BOOK_CHARS,
    markId: "evidence-hit",
  });
  anchor = mark && {mark, doc:state.evidenceDoc, token:state.evidenceToken, visible:true};
  if (mark) trackEvidence();
  else evidenceBody.scrollTop = 0;
  // 右栏的职责是"不打断阅读"：中间阅读区停在用户自己读到的地方，
  // 要跟过去由用户点「同步到我正在读」决定。这里只提示按钮可用了。
  if (sameBook) {
    syncToMidBtn.classList.add("attention");
    setTimeout(() => syncToMidBtn.classList.remove("attention"), 1800);
  }
}

export async function openEvidence(hit) {
  if (!hit) return;
  const ticket = ++state.evidenceToken;
  state.lastLocate = null;
  syncToMidBtn.disabled = true;
  document.dispatchEvent?.(new CustomEvent("desk-go",{detail:"sources"}));
  evidenceBody.textContent = "";
  evidenceBody.className = "book-stream empty";
  document.querySelectorAll(".hit").forEach((el) => {
    el.classList.toggle("active", el.dataset.hitId === String(hit.id || ""));
  });
  const doc = hit.doc_id || state.selectedBook;
  if (!doc || !hit.id) {
    evidenceMeta.className = "reader-meta empty";
    evidenceMeta.textContent = "书名或位置缺失，无法定位";
    return;
  }
  if (state.evidenceDoc !== doc || !state.evidenceText) {
    // 右栏可以脱离中间阅读区：只把右栏切到这本书，中间不动。
    evidenceMeta.className = "reader-meta";
    evidenceMeta.textContent = "正在加载《" + shortBookName(doc) + "》原文…";
    try {
      const text = await bookTextFor(doc);
      if (ticket !== state.evidenceToken) return;
      state.evidenceText = text;
      state.evidenceDoc = doc;
    } catch (_) {
      if (ticket !== state.evidenceToken) return;
      state.evidenceText = "";
    }
    if (!state.evidenceText) {
      evidenceMeta.className = "reader-meta empty";
      evidenceMeta.textContent = "这本书的原文没加载出来";
      return;
    }
  }
  evidenceMeta.className = "reader-meta";
  evidenceMeta.textContent = "正在定位原文…";
  try {
    const res = await fetch(
      "/book/locate?doc_id=" +
        encodeURIComponent(doc) +
        "&chunk_id=" +
        encodeURIComponent(hit.id)
    );
    const data = await res.json();
    if (ticket !== state.evidenceToken) return;
    if (!res.ok || !data || !data.ok) {
      evidenceMeta.className = "reader-meta empty";
      evidenceMeta.textContent =
        (data && data.error) || "定位失败（HTTP " + res.status + "）";
      return;
    }
    if (String(data.chunk_id || "").trim() !== String(hit.id).trim() ||
        (data.doc_id != null && data.doc_id !== doc) ||
        (hit.page != null && String(data.page ?? "").trim() !== String(hit.page).trim())) {
      evidenceMeta.className = "reader-meta empty";
      evidenceMeta.textContent = "原文位置与出处不符，未能核实。";
      return;
    }
    jumpEvidenceToLocate(data);
    if (doc === state.selectedBook) state.bookPageCurrent = Number(data.page) || state.bookPageCurrent;
  } catch (err) {
    if (ticket !== state.evidenceToken) return;
    evidenceMeta.className = "reader-meta empty";
    evidenceMeta.textContent =
      "定位失败：" + (err && err.message ? err.message : String(err));
  }
}

function applyLocateToMid() {
  if (state.evidenceDoc && state.evidenceDoc !== state.selectedBook) {
    showToast(
      "这条证据来自《" + shortBookName(state.evidenceDoc) + "》，中间阅读区保持不变"
    );
    return;
  }
  if (!state.lastLocate || !state.bookFullText) return;
  document.dispatchEvent?.(new CustomEvent("desk-go",{detail:"reader"}));
  const mark = paintMidPane(null, state.lastLocate);
  readerMeta.className = "reader-meta";
  readerMeta.textContent = "已同步原文";
  if (mark && mark.scrollIntoView) {
    mark.scrollIntoView({ block: "center", behavior: "instant" });
  } else {
    readerBody.scrollTop = Math.min(120, readerBody.scrollHeight / 4);
  }
  document.dispatchEvent?.(new Event("reader-located"));
}

export function renderHits(hits) {
  state.lastHits = Array.isArray(hits) ? hits : [];
  sourcesList.innerHTML = "";
  if (!state.lastHits.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "没有命中段落。";
    sourcesList.appendChild(p);
    return;
  }
  state.lastHits.forEach((hit, index) => {
    const box = document.createElement("div");
    box.className = "hit";
    box.dataset.hitId = String(hit.id || "");
    const toggle = document.createElement("button");
    toggle.type = "button";
    // 与正文里的引用角标同号，用户才对得上「第 3 条」是哪段。
    toggle.textContent = (index + 1) + "　" + shortBookName(hit.doc_id || state.selectedBook) + " · " + hitLocator(hit);
    toggle.title = hit.doc_id || state.selectedBook;
    const preview = document.createElement("p");
    preview.className = "preview";
    preview.textContent = hit.text || "";
    box.addEventListener("click", () => openEvidence(hit));
    box.append(toggle, preview);
    sourcesList.appendChild(box);
  });
  // 不自动抢走中间阅读位置；仅在右侧列表就绪
}

export function bindEvidenceSync() {
  new ResizeObserver(trackEvidence).observe(evidenceBody);
  evidenceBody.addEventListener("scroll",trackEvidence);
  syncToMidBtn.addEventListener("click", () => applyLocateToMid());
}
