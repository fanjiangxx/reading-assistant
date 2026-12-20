import { readingTables } from "./reading-layout.js";
import { bookTextCache, LARGE_BOOK_CHARS, state } from "./state.js";
import { paintReadingView, extendReadingWindow } from "./reader.js";
import { paintRich } from "./markdown.js";
import { trackPosition } from "./position.js";
import { setSelectedBook } from "./library.js";

export function createCompanion(item,initialText) {
  const {kind,id,title}=item;
  const book=kind==="book";
  const user=state.currentUser;
  const lifetime=new AbortController();
  const {signal}=lifetime;
  const el=document.createElement("section");
  el.className="reading-view companion";
  el.dataset.kind=kind;
  el.setAttribute("aria-label",title);
  el.innerHTML=`
    <article tabindex="0"></article>
    <footer class="progress-bar">
      <span class="view-meta"></span>
      <input type="range" min="0" max="1000" disabled>
      <output>0%</output>
    </footer>`;
  const body=el.querySelector("article");
  const slider=el.querySelector("input");
  const meta=el.querySelector(".view-meta");
  const output=el.querySelector("output");
  slider.setAttribute("aria-label",title+" 阅读进度");
  const model={readingDoc:id,bookFullText:"",bookIsLarge:false,midWindowCenter:0};
  const position=trackPosition(body,slider,output,model,center=>{
    if (book) paintReadingView(body,model,center,null);
    else {
      body.className="book-stream";
      paintRich(body,model.bookFullText);
    }
  });
  let timer;
  body.addEventListener("scroll",()=>{
    if (!model.bookIsLarge) return;
    clearTimeout(timer);
    timer=setTimeout(extendReadingWindow,120,body,model);
  });
  if (book) {
    const choose=document.createElement("button");
    choose.className="make-current";
    choose.textContent="设为当前书";
    choose.title="将问答切换到《"+title+"》";
    choose.setAttribute("aria-label",choose.title);
    choose.onclick=()=>setSelectedBook(id);
    meta.replaceWith(choose);
  }
  function render(text,doc,tables) {
    model.bookFullText=text;
    model.bookIsLarge=book && text.length>LARGE_BOOK_CHARS;
    if (book) bookTextCache.set(id,text,tables);
    else {
      const source=doc || item.doc;
      meta.textContent=source ? "摘自《"+source+"》" : "未标明关联书";
      meta.title=meta.textContent;
    }
    position.ready(kind,book?id:item.ref);
  }
  async function load() {
    body.className="empty";
    body.textContent="正在打开…";
    const url=(book?"/book/text?doc_id=":"/notes/")+encodeURIComponent(id);
    try {
      const res=await fetch(url,{signal,cache:"no-store"});
      const data=await res.json();
      if (signal.aborted || user!==state.currentUser) return;
      const entry=book?data:data?.note;
      const identity=book?entry?.doc_id:entry?.id;
      const text=book?entry?.text:entry?.body;
      if (!res.ok || !data?.ok || typeof text!=="string" ||
          (identity!=null && String(identity)!==id)) throw new Error();
      render(text,entry.doc_id,book?readingTables(text,entry.tables):undefined);
    } catch {
      if (signal.aborted || user!==state.currentUser) return;
      body.className="empty view-error";
      body.textContent="暂时无法打开，请检查资料是否仍可用。";
      const retry=document.createElement("button");
      retry.className="btn secondary";
      retry.textContent="重新加载";
      retry.onclick=load;
      body.append(retry);
    }
  }
  if (book && initialText) render(initialText);
  else load();
  function dispose() {
    lifetime.abort();
    clearTimeout(timer);
    position.dispose();
    if (book && bookTextCache.get(id)===model.bookFullText) bookTextCache.delete(id);
    el.remove();
  }
  return {el,body,dispose};
}
