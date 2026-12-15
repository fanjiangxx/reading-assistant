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
  syncToMidBtn,
  uniqueQuote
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
  const following = resized && anchor.centeredAt === evidenceBody.scrollTop &&
    document.querySelector("#selection-summary:not([hidden])");
  if (resized && anchor.visible && (!anchor.height || following || top < 0 || bottom > height)) {
    const offset = bottom - top >= height ? top : (top + bottom - height) / 2;
    evidenceBody.scrollTop += offset;
    anchor.centeredAt = evidenceBody.scrollTop;
  } else if (!resized) {
    anchor.visible = top < height && bottom > 0;
  }
  anchor.width = width;
  anchor.height = height;
}

function readerOffsets(data,text) {
  if (!data.char_count || data.char_count===text.length) return data;
  let start=0, end=0, n=0;
  for (const char of text) {
    if (n>=data.end) break;
    if (n<data.start) start+=char.length;
    end+=char.length;
    n++;
  }
  return {...data,start,end};
}

function jumpEvidenceToLocate(data,entry,link) {
  const sameBook = state.evidenceDoc === state.selectedBook;
  state.lastLocate = sameBook ? data : null;
  syncToMidBtn.disabled = !(state.lastLocate && state.bookFullText);
  evidenceMeta.className = "reader-meta";
  evidenceMeta.textContent =
    "《" + (entry?.info?.title || state.evidenceDoc) + "》· " +
    hitLocator({
      id: data.chunk_id,
      page: data.page,
      doc_id: state.evidenceDoc || state.selectedBook,
    }) +
    " · 原文";
  const info=entry?.info;
  let text=state.evidenceText, range=data;
  const chunk=text.slice(data.start,data.end);
  const offset=info?.text && uniqueQuote(chunk,info.text) ? chunk.indexOf(info.text) : -1;
  if (offset>=0 && info.text!==chunk) {
    range={start:data.start+offset,end:data.start+offset+info.text.length};
    state.lastLocate=sameBook ? range : null;
    evidenceMeta.textContent+="选段";
  } else if (info?.text && info.boundary==="page_window" && offset<0) {
    text=info.text;
    range={start:0,end:text.length};
    evidenceMeta.textContent="《"+(info.title || info.doc_id)+"》· "+hitLocator(entry.hit)+" · 回答时的同页摘录";
    syncToMidBtn.textContent="定位原段";
  }
  const mark = paintBookWindow(evidenceBody, text, {
    highlight: range,
    forceWindow: text.length > LARGE_BOOK_CHARS,
    markId: "evidence-hit",
  });
  const quote=link?.quote;
  let focus=mark;
  if (mark && uniqueQuote(mark.textContent,quote) && uniqueQuote(entry?.info?.text,quote)) {
    const text=mark.textContent, start=text.indexOf(quote);
    focus=document.createElement("mark");
    focus.textContent=quote;
    mark.replaceChildren(text.slice(0,start),focus,text.slice(start+quote.length));
  }
  if (entry) {
    entry.located=!!mark && info?.provided===true && !!info.text && mark.textContent===info.text;
    state.proof.current=entry;
    document.dispatchEvent(new Event("proof-located"));
  }
  anchor = mark && {mark:focus, doc:state.evidenceDoc, token:state.evidenceToken, visible:true};
  if (mark) trackEvidence();
  else evidenceBody.scrollTop = 0;
  // 右栏的职责是"不打断阅读"：中间阅读区停在用户自己读到的地方，
  // 要跟过去由用户点「同步到我正在读」决定。这里只提示按钮可用了。
  if (sameBook) {
    syncToMidBtn.classList.add("attention");
    setTimeout(() => syncToMidBtn.classList.remove("attention"), 1800);
  }
}

export async function openEvidence(hit,link) {
  if (!hit) return;
  const entry=state.proof?.sources.find(source=>source.hit===hit);
  if (state.proof) state.proof.current=null;
  if (entry) {
    if (!link && entry.links.length===1) link=entry.links[0];
    entry.located=false;
    selectRelation(entry,link);
  }
  document.dispatchEvent?.(new Event("proof-located"));
  const chunkId=entry?.info?.chunk_id || hit.id;
  syncToMidBtn.textContent="同步到正文";
  const ticket = ++state.evidenceToken;
  state.lastLocate = null;
  syncToMidBtn.disabled = true;
  document.dispatchEvent?.(new CustomEvent("desk-go",{detail:"sources"}));
  evidenceBody.textContent = "";
  evidenceBody.className = "book-stream empty";
  document.querySelectorAll(".hit").forEach((el) => {
    el.classList.toggle("active", el.dataset.hitId === String(hit.id || "") && el.dataset.doc===String(hit.doc_id || ""));
  });
  revealCurrentSource();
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
        encodeURIComponent(chunkId)
    );
    const data = await res.json();
    if (ticket !== state.evidenceToken) return;
    if (!res.ok || !data || !data.ok) {
      evidenceMeta.className = "reader-meta empty";
      evidenceMeta.textContent =
        "未能定位该段原文，请重新打开资料。";
      return;
    }
    if (String(data.chunk_id || "").trim() !== String(chunkId).trim() ||
        (data.doc_id != null && data.doc_id !== doc) ||
        (hit.page != null && String(data.page ?? "").trim() !== String(hit.page).trim())) {
      evidenceMeta.className = "reader-meta empty";
      evidenceMeta.textContent = "原文位置与出处不符，未能核实。";
      return;
    }
    if (entry && state.proof?.selected!==entry) return;
    jumpEvidenceToLocate(readerOffsets(data,state.evidenceText),entry,link);
    if (doc === state.selectedBook) state.bookPageCurrent = Number(data.page) || state.bookPageCurrent;
  } catch (err) {
    if (ticket !== state.evidenceToken) return;
    evidenceMeta.className = "reader-meta empty";
    evidenceMeta.textContent =
      "暂时无法加载原文，请稍后再试。";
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
    box.dataset.doc = String(hit.doc_id || "");
    const toggle = document.createElement("button");
    toggle.type = "button";
    // 与正文里的引用角标同号，用户才对得上「第 3 条」是哪段。
    toggle.textContent = (index + 1) + "　" + shortBookName(hit.doc_id || state.selectedBook) + " · " + hitLocator(hit);
    toggle.title = hit.doc_id || state.selectedBook;
    const preview = document.createElement("p");
    preview.className = "preview";
    preview.textContent = hit.text || "";
    box.addEventListener("click", () => {
      const selection=document.getSelection();
      if (!selection?.toString() || !box.contains(selection.anchorNode)) openEvidence(hit);
    });
    box.append(toggle, preview);
    const entry=state.proof?.sources.find(s=>s.hit===hit);
    const status=document.createElement("small");
    status.className="source-status";
    status.textContent=sourceStatus(entry);
    box.appendChild(status);
    sourcesList.appendChild(box);
  });
  // 不自动抢走中间阅读位置；仅在右侧列表就绪
}

function revealCurrentSource() {
  const item=sourcesList.querySelector(".hit.active");
  if (!item || !sourcesList.clientHeight) return;
  const row=item.getBoundingClientRect(), list=sourcesList.getBoundingClientRect();
  if (row.top<list.top || row.bottom>list.bottom) sourcesList.scrollTop+=row.top-list.top;
}

export function bindEvidenceSync() {
  bindRelations();
  new ResizeObserver(revealCurrentSource).observe(sourcesList);
  new ResizeObserver(trackEvidence).observe(evidenceBody);
  evidenceBody.addEventListener("scroll",trackEvidence);
  syncToMidBtn.addEventListener("click", () => applyLocateToMid());
}

function sourceStatus(entry) {
  const s=entry?.info;
  if (!s) return "未记录资料使用情况";
  return [
    s.retrieved===true?"检索命中":s.retrieved===false?"另选材料":"检索未记录",
    s.provided===true?"已提供给助手":s.provided===false?"未提供":"提供未记录",
    s.cited===true?"已引用":s.cited===false?"未引用":"引用未记录"
  ].join(" · ");
}

const relations=()=>document.querySelector("#relations");
const relationToggle=()=>document.querySelector("#relation-toggle");
let graphMode=true;

function selectRelation(entry,link) {
  const proof=state.proof;
  proof.selected=entry;
  proof.link=link;
  const panel=relations();
  panel.querySelectorAll("[data-source]").forEach(el=>{
    const active=el.dataset.source===String(entry.index);
    el.setAttribute("aria-pressed",String(active));
  });
  panel.querySelectorAll("[data-claim]").forEach(el=>{
    el.setAttribute("aria-pressed",String(proof.claims[Number(el.dataset.claim)]===link?.claim));
  });
  const status=document.querySelector("#relation-status");
  status.textContent=(link?.quote?"原句逐字匹配":"仅定位到段")+
    " · "+(link?.support===true?"支持该结论":link?.support===false?"不支持该结论":"尚未评估是否支持结论");
  drawLinks();
}

function relationButton(parent,label,action) {
  const button=document.createElement("button");
  button.type="button";
  button.textContent=label;
  button.onclick=action;
  parent.append(button);
  return button;
}

function drawLinks() {
  const board=relations().querySelector(".relation-map");
  if (!board || !board.offsetWidth) return;
  const svg=board.querySelector("svg");
  svg.replaceChildren();
  const proof=state.proof;
  const claims=board.querySelectorAll(".claim-node");
  const nodes=board.querySelectorAll(".source-node");
  proof.claims.forEach((claim,i)=>{
    for (const link of claim.links) {
      const a=claims[i], b=nodes[link.source.index];
      const x=a.offsetLeft+a.offsetWidth, y=a.offsetTop+a.offsetHeight/2;
      const mid=(x+b.offsetLeft)/2, end=b.offsetTop+b.offsetHeight/2;
      const path=document.createElementNS(svg.namespaceURI,"path");
      path.setAttribute("d","M"+x+" "+y+" C"+mid+" "+y+" "+mid+" "+end+" "+b.offsetLeft+" "+end);
      if (link.claim===proof.link?.claim || link.source===proof.selected) path.classList.add("related");
      svg.append(path);
    }
  });
}

function sourceName(entry) {
  return (entry.index+1)+" · "+(entry.info?.title || shortBookName(entry.hit.doc_id))+" · "+hitLocator(entry.hit);
}

function renderRelations() {
  const panel=relations(), proof=state.proof;
  panel.replaceChildren();
  const toggle=relationToggle();
  const many=proof?.claims.length>1 || proof?.claims[0]?.links.length>1;
  toggle.hidden=!many;
  if (!many) toggle.setAttribute("aria-expanded","false");
  panel.hidden=toggle.getAttribute("aria-expanded")!=="true";
  sourcesList.hidden=!panel.hidden;
  toggle.setAttribute("aria-label",panel.hidden?"关系图":"收起关系图");
  if (panel.hidden) return;
  const head=document.createElement("div");
  head.className="relation-head";
  head.textContent="回答结论与原文";
  relationButton(head,graphMode?"看列表":"看图",()=>{
    graphMode=!graphMode;
    renderRelations();
  });
  const board=document.createElement("div");
  board.className=graphMode?"relation-map":"relation-list";
  const left=document.createElement("div");
  const right=document.createElement("div");
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("aria-hidden","true");
  if (graphMode) board.append(svg,left,right);
  proof.claims.forEach((claim,index)=>{
    if (graphMode) {
      const node=relationButton(left,claim.text,()=>openEvidence(claim.links[0].source.hit,claim.links[0]));
      node.className="claim-node";
      node.dataset.claim=index;
      node.title=claim.text;
      node.setAttribute("aria-label",claim.text+"。来源 "+claim.links.map(link=>link.source.index+1).join("、"));
    } else {
      const summary=document.createElement("p");
      summary.textContent=claim.text;
      board.append(summary);
      for (const link of claim.links) {
        const node=relationButton(board,sourceName(link.source),()=>openEvidence(link.source.hit,link));
        node.dataset.source=link.source.index;
      }
    }
  });
  if (graphMode) {
    for (const entry of proof.sources) {
      const node=relationButton(right,sourceName(entry),()=>openEvidence(entry.hit,
        entry.links.find(link=>link.claim===proof.link?.claim)));
      node.className="source-node";
      node.dataset.source=entry.index;
      node.title=sourceStatus(entry);
    }
  }
  panel.append(head,board);
  if (proof.selected) selectRelation(proof.selected,proof.link);
  requestAnimationFrame(drawLinks);
}

function bindRelations() {
  const button=relationToggle();
  button.onclick=()=>{
    button.setAttribute("aria-expanded",String(relations().hidden));
    renderRelations();
  };
  const refresh=()=>{
    document.querySelector("#relation-status").textContent="";
    renderRelations();
  };
  document.addEventListener("proof-change",refresh);
  document.addEventListener("proof-clear",refresh);
  new ResizeObserver(drawLinks).observe(relations());
}
