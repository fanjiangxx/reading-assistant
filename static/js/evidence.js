import { indexedExcerpt, markSource, originalExcerpt, readingTables } from "./reading-layout.js";
import { bindRelations, selectRelation } from "./relations.js";
import { showToast } from "./library.js";
import { isEpubDoc, paintBookWindow, paintMidPane } from "./reader.js";
import { shortBookName } from "./scope.js";
import {
  CITE_RE,
  LARGE_BOOK_CHARS,
  bookList,
  bookTextCache,
  evidenceBody,
  evidenceMeta,
  readerBody,
  readerMeta,
  sourcesList,
  state,
  syncToMidBtn,
  sourceWindow,
  uniqueQuote,
  viewOriginalBtn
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
    if (!id || matches.length !== 1 || matches[0].ambiguous) {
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

async function bookTextFor(doc,active) {
  if (bookTextCache.has(doc)) return {text:bookTextCache.get(doc)};
  const user=state.currentUser;
  const res = await fetch("/book/text?doc_id=" + encodeURIComponent(doc),{cache:"no-store"});
  if (!res.ok) return {status:res.status};
  const data = await res.json();
  if (!active() || user!==state.currentUser || !data?.ok || typeof data.text!=="string" ||
      (data.doc_id!=null && data.doc_id!==doc)) return {};
  const version=data.doc_id===doc?res.headers?.get?.("X-Document-Version"):null;
  if (data.text) bookTextCache.set(doc,data.text,readingTables(data.text,data.tables),version);
  return {text:data.text};
}

const byAccount=new WeakMap();
let synced, target;

state.sourceReview=function(proof,entry) {
  const s=entry?.info, user=state.currentUser;
  if (!user || !entry?.key || !s) return;
  if (!byAccount.has(user)) byAccount.set(user,{blocks:new Map(),sources:new Map()});
  const {blocks,sources}=byAccount.get(user);
  const blockId=JSON.stringify([s.doc_id,s.chunk_id,String(s.page),s.chunk_version]);
  if (!blocks.has(blockId)) blocks.set(blockId,{epoch:0});
  const id=JSON.stringify([state.selectedBook,proof.sid,proof.turn,proof.version,entry.key,s.id,
    blockId,s.version,s.boundary,s.start,s.end,s.window_breaks===undefined,s.window_breaks,proof.parent,s.parent_source_id]);
  if (!sources.has(id)) sources.set(id,{
    block:blocks.get(blockId),epoch:0,revision:0,phase:"",denied:false,
    get issue() { return this.denied ? "denied" : this.epoch!==this.block.epoch ? "changed" : this.phase; }
  });
  return sources.get(id);
};

function ownsReader(owner) {
  return owner?.user===state.currentUser && owner.doc===state.selectedBook &&
    owner.load===state.bookLoadToken && owner.text===state.bookFullText;
}

function swapReaderNode(from,to) {
  const selection=document.getSelection();
  const map=(node,offset)=>node===from || node===from.firstChild
    ? [to.firstChild || to,node===from && from.firstChild && offset ? from.textContent.length : offset]
    : [node,offset];
  const range=selection?.rangeCount===1 && !selection.isCollapsed &&
    (from.contains(selection.anchorNode) || from.contains(selection.focusNode)) &&
    [...map(selection.anchorNode,selection.anchorOffset),...map(selection.focusNode,selection.focusOffset)];
  from.replaceWith(to);
  if (range) selection.setBaseAndExtent(...range);
}

function updateReview(check,phase,range) {
  if (!check) return;
  check.revision++;
  check.phase=phase;
  if (phase==="changed") check.block.epoch++;
  if (phase==="denied") check.denied=true;
  if (!phase) {
    check.epoch=check.block.epoch;
    check.denied=false;
  }
  const old=synced;
  if (!old || (old.check!==check && !(phase==="changed" && old.check?.block===check.block))) return;
  synced=null;
  if (!ownsReader(old)) return;
  if (!old.plain) {
    if (readerBody.contains(old.mark)) {
      old.plain=document.createTextNode(old.mark.textContent);
      swapReaderNode(old.mark,old.plain);
    }
    if (readerMeta.firstChild===old.notice) {
      readerMeta.textContent=old.meta;
      old.restored=readerMeta.firstChild;
    }
  }
  if (phase==="checking") synced=old;
  if (!phase && range && old.range.start===range.start && old.range.end===range.end &&
      old.plain && readerBody.contains(old.plain) && old.restored && readerMeta.firstChild===old.restored) {
    swapReaderNode(old.plain,old.mark);
    old.plain=null;
    readerMeta.textContent="已同步原文";
    old.notice=readerMeta.firstChild;
    synced=old;
  }
}

document.addEventListener?.("account-clearing",()=>{
  byAccount.delete(state.currentUser);
  if (synced) updateReview(synced.check,"denied");
  synced=target=null;
});
document.addEventListener?.("reader-loading",()=>{synced=target=null;});

function readerOffsets(data,text,pdf) {
  const {start,end,char_count:count}=data;
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) ||
      start<0 || end<=start || end>text.length) return null;
  if (!pdf && (count==null || count===text.length)) return data;
  if (!Number.isSafeInteger(count) || end>count || count>text.length) return null;
  if (!/[\uD800-\uDBFF][\uDC00-\uDFFF]/.test(text)) return count===text.length ? data : null;
  let left=0, right=0, n=0;
  for (const char of text) {
    if (n<start) left+=char.length;
    if (n<end) right+=char.length;
    n++;
  }
  return n===count ? {...data,start:left,end:right} : null;
}

function boundPdfSource(entry,data) {
  const proof=state.proof;
  const info=entry?.info;
  if (!entry?.key || !info || !proof.turn || !state.currentUser?.username ||
      !state.sessionReady || proof.sid!==state.currentSessionId) return false;
  return data.ok===true && data.doc_id===info.doc_id && data.chunk_id===info.chunk_id &&
    Number.isSafeInteger(data.page) && data.page>0 && data.page===Number(info.page) &&
    typeof data.span_sha256==="string" && /^[0-9a-f]{64}$/.test(data.span_sha256);
}

async function matchesSpan(entry,data,chunk,pdf) {
  const info=entry?.info;
  if (pdf && !boundPdfSource(entry,data)) return false;
  if (!info) return true;
  if (!globalThis.crypto?.subtle) return false;
  const bytes=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(chunk));
  const digest=Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,"0")).join("");
  const excerpt=indexedExcerpt(info,data,chunk,digest);
  if (excerpt) {
    entry.readingInfo=excerpt;
    return true;
  }
  if (digest!==info.chunk_version || (pdf && digest!==data.span_sha256)) return false;
  // 同页摘录的坐标相对原回答窗口，不能拿来切当前检索块。
  if (!pdf || info.boundary==="page_window") return true;
  if (info.boundary!=="chunk" || !Number.isSafeInteger(info.start) ||
      !Number.isSafeInteger(info.end) || info.start<0 || info.end<=info.start) return false;
  const chars=Array.from(chunk);
  return info.end<=chars.length && chars.slice(info.start,info.end).join("")===info.text;
}

function jumpEvidenceToLocate(data,entry,link,check,active,version) {
  const sameBook = state.evidenceDoc === state.selectedBook && state.evidenceText===state.bookFullText;
  state.lastLocate = sameBook ? data : null;
  evidenceMeta.className = "reader-meta";
  evidenceMeta.textContent =
    "《" + (entry?.title || state.evidenceDoc) + "》· " +
    hitLocator({
      id: data.chunk_id,
      page: data.page,
      doc_id: state.evidenceDoc || state.selectedBook,
    });
  evidenceMeta.title=evidenceMeta.textContent;
  const info=entry?.readingInfo || entry?.info;
  let text=state.evidenceText, range=data;
  const chunk=text.slice(data.start,data.end);
  if (info?.boundary==="chunk") {
    const offset=Array.from(chunk).slice(0,info.start).join("").length;
    range={start:data.start+offset,end:data.start+offset+info.text.length};
    state.lastLocate=sameBook ? range : null;
    if (info.text!==chunk) evidenceMeta.textContent+=" · 选段";
  } else if (info?.boundary==="page_window") {
    text=info.text;
    range={start:0,end:text.length};
    evidenceMeta.textContent="《"+entry.title+"》· "+hitLocator(entry.hit);
    syncToMidBtn.textContent="定位原段";
  }
  if (entry?.shortTitle) {
    const full=evidenceMeta.textContent;
    const details=document.createElement("details");
    const summary=document.createElement("summary");
    summary.textContent=entry.shortTitle+" · "+hitLocator(entry.hit);
    summary.title=full;
    summary.setAttribute("aria-label",full);
    details.append(summary,full);
    evidenceMeta.replaceChildren(details);
  }
  const mark = paintBookWindow(evidenceBody, text, {
    highlight: range,
    forceWindow: text.length > LARGE_BOOK_CHARS,
    markId: "evidence-hit",
    doc:state.evidenceDoc,
  });
  const quote=link?.quote;
  if (mark && info?.boundary==="page_window") mark.title="回答时的同页摘录";
  const focus=mark && info && mark.textContent===info.text ? markSource(mark,quote,sourceWindow(info)?.points || [],uniqueQuote(info.text,quote)) : mark;
  if (entry) {
    entry.located=!!mark && !!entry.key && info?.provided===true && !!info.text && mark.textContent===info.text;
    state.proof.current=entry;
    updateReview(check,mark ? "" : "unverified",state.lastLocate);
  }
  target=state.lastLocate && mark && {
    user:state.currentUser,doc:state.selectedBook,load:state.bookLoadToken,text:state.bookFullText,
    check,range:state.lastLocate,active
  };
  if (!sameBook && mark && entry?.located && !check?.issue && /^[a-f0-9]{64}$/.test(version)) {
    const other={doc:state.evidenceDoc,version,text:state.evidenceText,page:data.page,
      range:info.boundary==="page_window" ? data : range,active,check};
    if (state.canLocateReference?.(other)) {
      target={other};
      syncToMidBtn.textContent="在原书中看";
    }
  }
  syncToMidBtn.disabled=!target;
  if (entry) document.dispatchEvent(new Event("proof-located"));
  if (mark) document.dispatchEvent(new CustomEvent("evidence-located",{detail:focus}));
  else evidenceBody.scrollTop = 0;
  // 右栏的职责是"不打断阅读"：中间阅读区停在用户自己读到的地方，
  // 要跟过去由用户点「同步到我正在读」决定。这里只提示按钮可用了。
  if (target) {
    syncToMidBtn.classList.add("attention");
    setTimeout(() => syncToMidBtn.classList.remove("attention"), 1800);
  }
}

function inLibrary(doc) {
  return Array.from(bookList.querySelectorAll(".book-node")).some(node=>node.dataset.book===doc);
}

function canReadPage(doc,page) {
  return doc===state.selectedBook && /\.pdf$/i.test(doc) && !!state.bookFullText &&
    Number.isSafeInteger(page) && page>0 && page<=state.bookPageTotal &&
    !viewOriginalBtn.hidden && !viewOriginalBtn.disabled;
}

function offerPage(doc,page,active,deny) {
  const button=document.createElement("button");
  button.type="button";
  button.className="btn secondary";
  button.textContent="查看当前版第 "+page+" 页";
  const status=document.createElement("div");
  status.setAttribute("role","status");
  const content=document.createElement("div");
  evidenceBody.append(button,status,content);
  const current=()=>active() && evidenceBody.contains(button);
  const available=()=>inLibrary(doc) && canReadPage(doc,page);
  function unavailable(clear,code) {
    const focused=document.activeElement===button;
    if (code===403) deny();
    if (!active()) return;
    if (clear || [401,403,404].includes(code)) {
      evidenceBody.textContent="未能读取当前页。";
    } else {
      button.disabled=true;
      status.textContent="未能核实当前页，请按书名和页码核对。";
    }
    if (!focused || !active() || evidenceBody.isConnected===false || evidenceBody.closest?.("[hidden], [inert]")) return;
    if (document.activeElement===document.body || document.activeElement===button) {
      evidenceBody.focus({preventScroll:true});
    }
  }
  button.onclick=async()=>{
    if (!current() || button.getAttribute("aria-disabled")==="true") return;
    button.setAttribute("aria-disabled","true");
    if (!available()) return unavailable(true);
    status.textContent="正在读取当前页…";
    try {
      const query=new URLSearchParams({doc_id:doc,section_id:String(page)});
      const res=await fetch("/book/section?"+query,{cache:"no-store"});
      if (!current()) return;
      if (!res.ok) return unavailable(!available(),res.status);
      const data=await res.json();
      if (!current()) return;
      if (!available()) return unavailable(true);
      if (data?.ok!==true || data.doc_id!==doc || data.page!==page ||
          data.section_id!==String(page) || typeof data.text!=="string" || !data.text.trim()) {
        return unavailable(false);
      }
      content.textContent=data.text;
      function expand(show) {
        content.hidden=!show;
        status.textContent=show ? "当前版本 · 第 "+page+" 页" : "";
        button.textContent=show ? "收起当前页" : "查看当前版第 "+page+" 页";
        button.setAttribute("aria-expanded",String(show));
      }
      button.setAttribute("aria-disabled","false");
      button.onclick=()=>{
        if (!current()) return;
        if (!available()) return unavailable(true);
        expand(content.hidden);
      };
      expand(true);
    } catch {
      if (current()) unavailable(!available());
    }
  };
}

function showUnlocated(hit,entry,reason,active,deny) {
  if (!active()) return;
  const doc=hit.doc_id;
  const title=entry?.title || doc;
  evidenceMeta.className="reader-meta";
  evidenceMeta.textContent=reason;
  evidenceMeta.scrollTop=0;
  if (!state.currentUser?.username) return;
  if (title) evidenceMeta.append(hitLocator(hit)+" · 《"+title+"》");
  evidenceBody.className="book-stream empty";
  evidenceBody.textContent="";
  evidenceBody.scrollTop=0;
  const info=entry?.info;
  if (!entry?.key || info?.provided!==true || !info.text ||
      !state.sessionReady || state.proof.sid!==state.currentSessionId || !inLibrary(doc) ||
      doc!==info.doc_id || doc!==state.evidenceDoc || !state.evidenceText) return;
  evidenceBody.className="book-stream";
  const page=Number(info.page);
  if (canReadPage(doc,page)) offerPage(doc,page,active,deny);
  const label=document.createElement("strong");
  label.textContent="回答时的摘录";
  const snapshot=document.createElement("div");
  snapshot.textContent=/\.(docx|pptx)$/i.test(doc)?originalExcerpt(info.text):info.text;
  evidenceBody.append(label,snapshot);
}

export async function openEvidence(hit,link) {
  if (!hit) return;
  const proof=state.proof;
  const entry=proof?.sources.find(source=>source.hit===hit);
  if (proof && (!proof.currentTurn() || !entry?.info || (link && !entry.links.includes(link)))) return;
  const check=state.sourceReview(proof,entry);
  target=null;
  state.clearReferenceMark?.();
  updateReview(check,"checking");
  if (proof) proof.current=null;
  if (entry) {
    entry.located=false;
    entry.readingInfo=null;
    selectRelation(entry,link);
  }
  document.dispatchEvent?.(new Event("proof-located"));
  const info=entry?.info, turn=proof?.turn, version=proof?.version;
  const doc = hit.doc_id || state.selectedBook;
  const chunkId=info?.chunk_id || hit.id;
  let book;
  syncToMidBtn.textContent="同步到正文";
  const ticket = ++state.evidenceToken;
  const {currentUser,currentSessionId,sessionChoice,bookSwitchToken,bookLoadToken,selectedBook}=state;
  const active=()=>ticket===state.evidenceToken && proof===state.proof &&
    state.currentUser===currentUser && state.currentSessionId===currentSessionId &&
    state.sessionChoice===sessionChoice && state.bookLoadToken===bookLoadToken &&
    state.bookSwitchToken===bookSwitchToken && state.selectedBook===selectedBook &&
    (book===undefined || state.evidenceDoc===doc && state.evidenceText===book) &&
    (!proof || proof.currentTurn() && proof.turn===turn && proof.version===version &&
      proof.selected===entry && proof.link===link && entry.info===info &&
      state.sourceReview(proof,entry)===check);
  function failed(message,source=entry,phase="unverified") {
    if (!active()) return;
    updateReview(check,phase);
    showUnlocated(hit,check?.denied ? null : source,message,active,()=>failed("未能读取原文。",null,"denied"));
    document.dispatchEvent?.(new Event("proof-located"));
  }
  state.lastLocate = null;
  syncToMidBtn.disabled = true;
  document.dispatchEvent?.(new CustomEvent("desk-go",{detail:"sources"}));
  evidenceBody.textContent = "";
  evidenceBody.className = "book-stream empty";
  document.querySelectorAll(".hit").forEach((el) => {
    el.classList.toggle("active", el.dataset.hitId === String(hit.id || "") && el.dataset.doc===String(hit.doc_id || ""));
  });
  revealCurrentSource();
  if (!doc || !hit.id) {
    return failed("书名或位置缺失，无法定位。",null);
  }
  if (state.evidenceDoc !== doc || !state.evidenceText ||
      bookTextCache.has(doc) && bookTextCache.get(doc)!==state.evidenceText) {
    // 右栏可以脱离中间阅读区：只把右栏切到这本书，中间不动。
    evidenceMeta.className = "reader-meta";
    evidenceMeta.textContent = "正在加载《" + shortBookName(doc) + "》原文…";
    let result;
    try {
      result=await bookTextFor(doc,active);
    } catch {
      return failed("原文加载失败，请稍后再试。",null);
    }
    if (!active()) return;
    if ([401,403].includes(result.status)) return failed("未能读取原文。",null,"denied");
    if (!result.text) {
      return failed(result.status>=400 && result.status<500 ? "未能读取原文。" : "原文加载失败，请稍后再试。",null);
    }
    state.evidenceText=result.text;
    state.evidenceDoc=doc;
  }
  evidenceMeta.className = "reader-meta";
  book=state.evidenceText;
  evidenceMeta.textContent = "正在定位原文…";
  try {
    const res = await fetch(
      "/book/locate?doc_id=" +
        encodeURIComponent(doc) +
        "&chunk_id=" +
        encodeURIComponent(chunkId)
    );
    if (!active()) return;
    if (!res.ok) {
      if (res.status===401 || res.status===403) return failed("未能读取原文。",null,"denied");
      return failed(res.status===404 ? "未能定位该段原文。" : "原文加载失败，请稍后再试。");
    }
    const data = await res.json();
    if (!active()) return;
    if (!data?.ok) return failed("未能定位该段原文。");
    if (String(data.chunk_id || "").trim() !== String(chunkId).trim() ||
        (data.doc_id != null && data.doc_id !== doc) ||
        (hit.page != null && String(data.page ?? "").trim() !== String(hit.page).trim())) {
      return failed("原文位置与出处不符，未能核实。");
    }
    const pdf=/\.pdf$/i.test(doc);
    if (pdf && boundPdfSource(entry,data) && /^[0-9a-f]{64}$/.test(info.chunk_version) &&
        Number.isSafeInteger(data.start) && Number.isSafeInteger(data.end) &&
        Number.isSafeInteger(data.char_count) && data.start>=0 && data.end>data.start &&
        data.end<=data.char_count && data.span_sha256!==info.chunk_version) {
      return failed("原文版本有变。",entry,"changed");
    }
    const offsets=readerOffsets(data,book,pdf);
    if (!offsets || !await matchesSpan(entry,data,book.slice(offsets.start,offsets.end),pdf)) {
      return failed("未能核实原文位置或版本。");
    }
    if (!active()) return;
    const revision=res.headers?.get?.("X-Document-Version");
    const bodyVersion=bookTextCache.versions?.get(doc);
    if (bodyVersion && revision && revision!==bodyVersion) {
      return failed("原文版本有变。",entry,"changed");
    }
    jumpEvidenceToLocate(offsets,entry,link,check,active,revision);
    if (active() && doc === state.selectedBook) state.bookPageCurrent = Number(data.page) || state.bookPageCurrent;
  } catch {
    failed("原文加载失败，请稍后再试。");
  }
}

function applyLocateToMid() {
  const other=target?.other;
  if (other) {
    if (!other.active() || other.check?.issue || !state.sessionReady) return;
    if (!state.locateReference?.(other)) {
      syncToMidBtn.disabled=true;
      showToast("原书已变化，请重新打开来源。","err");
    }
    return;
  }
  const owner=target;
  const ready=()=>owner && owner===target && owner.range===state.lastLocate &&
    !owner.check?.issue && state.sessionReady && ownsReader(owner) && owner.active();
  if (!ready()) return;
  document.dispatchEvent?.(new CustomEvent("desk-go",{detail:"reader"}));
  if (!ready()) return;
  const meta=synced && ownsReader(synced) && readerMeta.firstChild===synced.notice
    ? synced.meta : readerMeta.textContent;
  const mark=paintMidPane(null,owner.range);
  if (!mark) return;
  readerMeta.className="reader-meta";
  readerMeta.textContent="已同步原文";
  const {user,doc,load,text,check,range}=owner;
  synced={user,doc,load,text,check,range,mark,meta,notice:readerMeta.firstChild};
  mark.scrollIntoView?.({block:"center",behavior:"instant"});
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
  const proof=state.proof;
  sourcesList.classList.toggle("compact",!!proof?.turn && proof.sources.every(s=>s.info));
  state.lastHits.forEach((hit, index) => {
    if (!hit || typeof hit!=="object") return;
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
    preview.textContent = originalExcerpt(hit.text || "");
    box.addEventListener("click", () => {
      const selection=document.getSelection();
      if (state.proof!==proof || toggle.disabled || !box.isConnected) return;
      if (!selection?.toString() || !box.contains(selection.anchorNode)) openEvidence(hit);
    });
    box.append(toggle, preview);
    const entry=state.proof?.sources.find(s=>s.hit===hit);
    if (proof) {
      toggle.disabled=!entry?.key || !entry.info;
      const title=entry?.title || hit.doc_id;
      toggle.title=(index+1)+" · "+title+" · "+hitLocator(hit)+" · "+sourceStatus(entry);
      toggle.setAttribute("aria-label",toggle.title);
      if (proof.turn && entry?.info) {
        toggle.textContent=String(index+1);
        box.dataset.usage=entry.links.length || entry.listed ? "cited" : "other";
      }
    }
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
  if (row.left<list.left || row.right>list.right) sourcesList.scrollLeft+=row.left-list.left;
}

export function bindEvidenceSync() {
  bindRelations(openEvidence);
  new ResizeObserver(revealCurrentSource).observe(sourcesList);
  syncToMidBtn.addEventListener("click", () => applyLocateToMid());
}

function sourceStatus(entry) {
  const s=entry?.info;
  if (!s) return "未记录资料使用情况";
  return [
    s.retrieved===true?"检索命中":s.retrieved===false?"另选材料":"检索未记录",
    s.provided===true?"已提供给助手":s.provided===false?"未提供":"提供未记录",
    entry.links.length?"已引用":entry.listed?"文末来源":s.cited===false?"未引用":"引用未核实"
  ].join(" · ");
}
