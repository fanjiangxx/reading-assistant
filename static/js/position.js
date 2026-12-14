import { BOOK_WINDOW_RADIUS, readerBody, state } from "./state.js";
import { paintMidPane } from "./reader.js";

function locationKey() {
  let hash = 0;
  for (const c of state.selectedBook) hash = (hash * 31 + c.codePointAt(0)) >>> 0;
  return "read-position:" + hash + ":" + state.bookFullText.length;
}

function bounds() {
  const length = state.bookFullText.length;
  if (!state.bookIsLarge) return [0,1];
  const start = Math.max(0,Math.min(length-2*BOOK_WINDOW_RADIUS,state.midWindowCenter-BOOK_WINDOW_RADIUS));
  return [start/length, Math.min(1,(start+2*BOOK_WINDOW_RADIUS)/length)];
}

export function bindPosition() {
  const slider=document.querySelector("#progress");
  const output=document.querySelector(".progress-bar output");
  let progress=0, key="", saveTimer;
  const distance=()=>Math.max(0,readerBody.scrollHeight-readerBody.clientHeight);
  function update() {
    slider.value=Math.round(progress*1000);
    slider.style.setProperty("--filled", progress*100+"%");
    output.value=Math.round(progress*100)+"%";
    slider.disabled=!key || (!distance() && !state.bookIsLarge);
  }
  function save() {
    if (!key) return;
    try { localStorage.setItem(key,progress); } catch {}
  }
  function align() {
    if (!key || !readerBody.clientHeight) return;
    const [start,end]=bounds();
    readerBody.scrollTop=distance()*(progress-start)/(end-start);
    update();
  }
  function seek(value) {
    progress=Number.isFinite(value) && value>=0 && value<=1 ? value : 0;
    if (state.bookIsLarge) paintMidPane(progress*state.bookFullText.length,null);
    align();
  }
  document.addEventListener("reader-loading",()=>{
    clearTimeout(saveTimer);
    save();
    key="";
    progress=0;
    update();
  });
  document.addEventListener("reader-ready",()=>{
    key=locationKey();
    let initial=0;
    try { initial=Number(localStorage.getItem(key)); } catch {}
    if (!state.bookIsLarge) paintMidPane(0,null);
    seek(initial);
  });
  new ResizeObserver(align).observe(readerBody);
  function measure() {
    if (!key || !readerBody.clientHeight || !distance()) return;
    const [start,end]=bounds();
    progress=Math.min(1,Math.max(0,start+readerBody.scrollTop/distance()*(end-start)));
    update();
    clearTimeout(saveTimer);
    saveTimer=setTimeout(save,250);
  }
  readerBody.addEventListener("scroll",measure);
  document.addEventListener("reader-located",measure);
  slider.oninput=()=>{seek(slider.valueAsNumber/1000); save();};
  window.addEventListener("pagehide",save);
  document.addEventListener("type-changed",align);
}
