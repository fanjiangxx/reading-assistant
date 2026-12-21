import { state, readerBody } from "./state.js";
import { showToast } from "./library.js";
import { paintMidPane } from "./reader.js";

function locationOf(p) {
  const r=state.reading;
  if (!r || r.user!==state.currentUser || state.selectedBook!==p.doc || r.doc!==p.doc ||
      r.version!==p.version || !r.edition || r.edition.invalid || r.load!==state.bookLoadToken) return;
  const text=state.bookFullText;
  let start;
  if (Number.isSafeInteger(p.start) && p.start>=0 && p.start<text.length) {
    let n=0;
    start=0;
    for (const c of text) {
      if (n++===p.start) break;
      start+=c.length;
    }
  } else if (p.start==null) {
    start=text.indexOf(p.quote);
    if (start<0 || text.indexOf(p.quote,start+1)>=0) return;
  }
  if (start!=null && text.startsWith(p.quote,start)) return {start,end:start+p.quote.length};
}

let request=0;
async function locate(p,button) {
  const token=++request;
  const reader=state.reading, sid=state.currentSessionId;
  const active=()=>token===request && button.isConnected && sid===state.currentSessionId && reader===state.reading;
  button.disabled=true;
  try {
    if (!locationOf(p)) throw Error();
    const res=await fetch("/book/pages?doc_id="+encodeURIComponent(p.doc),{
      cache:"no-store",headers:{"X-Document-Version":p.version}
    });
    if (!active()) return;
    const span=locationOf(p);
    if (!res.ok || !span || res.headers.get("X-Document-Version")!==p.version) throw Error();
    document.dispatchEvent(new CustomEvent("desk-go",{detail:"reader"}));
    if (!active() || !locationOf(p)) return;
    paintMidPane(null,span);
    const mark=readerBody.querySelector("#mid-hit");
    if (!mark) throw Error();
    mark.scrollIntoView({block:"center",behavior:"instant"});
    readerBody.focus({preventScroll:true});
  } catch {
    if (active()) showToast("无法核实原段，已保留当时的选文。","err");
  } finally {
    button.disabled=false;
  }
}

function valid(p) {
  return typeof p?.doc==="string" && p.doc && typeof p.quote==="string" && p.quote.trim() &&
    /^[a-f0-9]{64}$/.test(p.version);
}

export function bindPassageHistory() {
  state.passageForNote=p=>valid(p)?"> 《"+p.doc+"》\n> "+p.quote.replaceAll("\n","\n> ")+"\n\n":"";
  state.renderPassage=(row,p)=>{
    if (!valid(p)) return;
    const card=document.createElement("section");
    card.className="question-quote";
    const link=document.createElement("button");
    link.type="button";
    link.textContent="《"+p.doc+"》 ↗";
    link.title="回到原文 · "+p.doc;
    link.onclick=()=>locate(p,link);
    const quote=document.createElement("blockquote");
    quote.textContent=p.quote;
    const toggle=document.createElement("button");
    toggle.type="button";
    toggle.textContent="展开";
    toggle.setAttribute("aria-expanded","false");
    toggle.onclick=()=>{
      const expanded=card.classList.toggle("expanded");
      toggle.textContent=expanded?"收起":"展开";
      toggle.setAttribute("aria-expanded",String(expanded));
    };
    const copy=document.createElement("button");
    copy.type="button";
    copy.textContent="复制";
    copy.onclick=async()=>{
      try {await navigator.clipboard.writeText(p.quote);copy.textContent="已复制";}
      catch {showToast("请选中文字后复制。","err");}
    };
    card.append(link,quote,toggle,copy);
    row.insertBefore(card,row.querySelector(".body"));
    const observer=new ResizeObserver(()=>{
      if (!card.isConnected) return observer.disconnect();
      if (!card.classList.contains("expanded")) toggle.hidden=quote.scrollHeight<=quote.clientHeight+1;
    });
    observer.observe(quote);
  };
}
