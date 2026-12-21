import { layoutText, readingTables, reflowDocument } from "./reading-layout.js";
import { paintBoundText, paintRich } from "./markdown.js";
import { state, thread } from "./state.js";

export const noteContent=new WeakMap();
const digest=/^[a-f0-9]{64}$/u;
const length=text=>Array.from(text).length;

export function answerExcerpt(proof,answer) {
  let text="", last=0, at=0;
  const anchors=[];
  if (!proof?.currentTurn()) return {text:answer,anchors};
  for (const {from,to,raw,link} of proof.inline) {
    const source=link?.source, info=source?.info;
    if (!source?.key || !info || from<last || answer.slice(from,to)!==raw) continue;
    const label="〔《"+(source.title || info.doc_id)+"》第 "+info.page+" 页〕";
    const prefix=answer.slice(last,from);
    at+=length(prefix);
    const doc=info.doc_id, edition=state.editions.get(doc)?.version;
    if (info.provided && digest.test(info.chunk_version) && info.chunk_id && Number(info.page)>0) {
      anchors.push({at,label,doc,page:Number(info.page),chunk:info.chunk_id,digest:info.chunk_version,
        edition:digest.test(edition)?edition:null});
    }
    at+=length(label);
    text+=prefix+label;
    last=to;
  }
  return {text:text+answer.slice(last),anchors};
}

// Only carry the parsed answer, never a similarly spelled citation typed by a reader.
export function bindExcerpt(clip,body) {
  const excerpt=clip.excerpt;
  if (!excerpt?.text || !excerpt.anchors.length) return [];
  const offset=body.indexOf(excerpt.text);
  if (offset<0 || offset!==body.lastIndexOf(excerpt.text)) return [];
  const shift=length(body.slice(0,offset));
  return excerpt.anchors.map(a=>({...a,at:a.at+shift}));
}

export function joinedNotes(clips,withQuestion) {
  const parts=[], anchors=[];
  let start=0;
  for (const clip of clips) {
    const prefix=withQuestion && clip.question?"## "+clip.question+"\n\n":"";
    const part=(prefix+clip.answer).trim();
    for (const a of bindExcerpt(clip,part)) anchors.push({...a,at:start+a.at});
    start+=length(part)+2;
    parts.push(part);
  }
  return {body:parts.join("\n\n"),anchors,origins:clips.map(c=>c.origin)};
}

function legacy(note) {
  const found=[];
  for (const row of thread.querySelectorAll(".assistant-turn")) {
    const clip=noteContent.get(row);
    if (!clip?.valid() || !clip.origin.turn || !note.origins?.some(o=>o.doc===clip.doc &&
      o.turn===clip.origin.turn && o.session===clip.origin.session)) continue;
    found.push(...bindExcerpt(clip,note.body));
  }
  const seen=new Set();
  for (const a of found) {
    if (seen.has(a.at)) return [];
    seen.add(a.at);
  }
  return found.sort((a,b)=>a.at-b.at);
}

export function paintNote(el,note) {
  const links=note.anchors?.length?note.anchors:legacy(note);
  if (!links.length) return paintRich(el,note.body,{hits:[]});
  const chars=Array.from(note.body), items=[];
  let offset=0, index=0;
  for (const link of links) {
    if (link.at<offset || link.at>chars.length) continue;
    index+=chars.slice(offset,link.at).join("").length;
    offset=link.at;
    if (note.body.startsWith(link.label,index)) items.push({index,raw:link.label,link});
  }
  paintBoundText(el,note.body,items,({link})=>{
    const btn=document.createElement("button");
    btn.type="button";
    btn.className="note-cite";
    btn.dataset.target=JSON.stringify([link.doc,link.edition,link.page,link.chunk,link.digest]);
    btn.textContent=link.label;
    btn.title="查看原文 · "+link.doc;
    btn.onclick=()=>openNoteSource(link,btn);
    return btn;
  });
}

const header="X-Document-Version";

async function readPart(part,ref,signal,version,params={}) {
  const q=new URLSearchParams({doc_id:ref.doc,...params});
  const r=await fetch("/book/"+part+"?"+q,{signal,cache:"no-store",headers:version?{[header]:version}:{}});
  const actual=r.headers.get(header);
  if (r.status===409 || r.ok && version && actual!==version) throw Error("原书版本已变化，暂时无法核对。");
  if (!r.ok || !digest.test(actual)) throw Error("原书或原页暂时不可用。");
  return {r,actual};
}

async function loadSource(ref,box,signal) {
  const {r,actual}=await readPart("locate",ref,signal,ref.edition,{chunk_id:ref.chunk});
  const loc=await r.json();
  if (!loc.ok || loc.doc_id!==ref.doc || loc.chunk_id!==ref.chunk || Number(loc.page)!==ref.page ||
      (loc.indexed_sha256 || loc.span_sha256)!==ref.digest) {
    throw Error("原文位置或内容已变化，暂时无法核对。");
  }
  try {
    const page=await readPart("page",ref,signal,actual,{page:ref.page,dpi:130});
    const blob=await page.r.blob();
    if (signal.aborted) return;
    const url=URL.createObjectURL(blob);
    signal.addEventListener("abort",()=>URL.revokeObjectURL(url),{once:true});
    const img=new Image();
    img.alt=ref.doc+" · 第 "+ref.page+" 页";
    img.src=url;
    await img.decode();
    if (!signal.aborted) box.replaceChildren(img);
  } catch {
    if (signal.aborted) return;
    const text=await readPart("text",ref,signal,actual);
    const data=await text.r.json();
    const chars=Array.from(data.text || "");
    if (!data.ok || data.doc_id!==ref.doc || !Number.isInteger(loc.start) || loc.start<0 ||
      !Number.isInteger(loc.end) || loc.end<=loc.start || loc.end>chars.length) throw Error("原页暂时不可用。");
    const part=chars.slice(loc.start,loc.end).join("");
    const bytes=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(part));
    const sum=Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,"0")).join("");
    if (sum!==loc.span_sha256) throw Error("原文内容已变化，暂时无法核对。");
    if (signal.aborted) return;
    box.textContent=part;
    const base=chars.slice(0,loc.start).join("").length;
    layoutText(box,data.text,base,readingTables(data.text,data.tables),reflowDocument(ref.doc));
  }
}

export function openNoteSource(ref,opener) {
  const controller=new AbortController(), dialog=document.createElement("dialog");
  dialog.className="note-source";
  dialog.innerHTML='<header><strong></strong><button aria-label="返回笔记">×</button></header><section tabindex="0" role="status">正在打开原文…</section>';
  const title=ref.doc+" · 第 "+ref.page+" 页";
  dialog.setAttribute("aria-label",title);
  dialog.querySelector("strong").textContent=title;
  const box=dialog.querySelector("section");
  const close=()=>dialog.close();
  dialog.querySelector("button").onclick=close;
  dialog.onclose=()=>{
    controller.abort();
    document.removeEventListener("account-clearing",close);
    dialog.remove();
    if (opener.isConnected) opener.focus({preventScroll:true});
  };
  document.addEventListener("account-clearing",close);
  document.body.append(dialog);
  dialog.showModal();
  document.dispatchEvent(new CustomEvent("note-source-open",{detail:{dialog,opener}}));
  loadSource(ref,box,controller.signal).catch(e=>{
    if (!controller.signal.aborted) box.textContent=e.name==="Error"?e.message:"无法打开原文，请重试。";
  });
}
