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

function textPoint(index) {
  const nodes=document.createTreeWalker(readerBody,NodeFilter.SHOW_TEXT);
  const range=document.createRange();
  const top=readerBody.getBoundingClientRect().top;
  let offset=0;
  while(nodes.nextNode()) {
    const node=nodes.currentNode;
    if (!node.length || node.parentElement.classList.contains("empty")) continue;
    const boundsAt=i=>{
      range.setStart(node,i);
      range.setEnd(node,i+1);
      return range.getBoundingClientRect();
    };
    let i=index-offset;
    if (index==null) {
      let left=0,right=node.length;
      while (left<right) {
        const mid=Math.floor((left+right)/2);
        if (boundsAt(mid).top<top) left=mid+1;
        else right=mid;
      }
      i=left;
      while (i<node.length && !node.data[i].trim()) i++;
    }
    if (i>=0 && i<node.length) {
      const rect=boundsAt(i);
      if (rect.height>0) return {index:offset+i,inset:rect.top-top};
    }
    offset+=node.length;
  }
  return null;
}

export function bindPosition() {
  const slider=document.querySelector("#progress");
  const output=document.querySelector(".progress-bar output");
  let progress=0, key="", saveTimer, anchor=null, alignedTop=0;
  const distance=()=>Math.max(0,readerBody.scrollHeight-readerBody.clientHeight);
  function update() {
    slider.value=Math.round(progress*1000);
    slider.style.setProperty("--filled", progress*100+"%");
    output.value=Math.round(progress*100)+"%";
    slider.disabled=!key || (!distance() && !state.bookIsLarge);
  }
  function save() {
    if (!key) return;
    try {
      localStorage.setItem(key,progress);
      localStorage.setItem(key+":point",JSON.stringify(anchor && {progress,...anchor}));
    } catch {}
  }
  function capture() {
    alignedTop=readerBody.scrollTop;
    anchor=alignedTop>0 && alignedTop<distance()?textPoint():null;
    if (anchor) anchor.center=state.bookIsLarge?state.midWindowCenter:0;
  }
  function align() {
    if (!key || !readerBody.clientHeight) return;
    const target=anchor && textPoint(anchor.index);
    if (target) {
      readerBody.scrollTop+=target.inset-anchor.inset;
      alignedTop=readerBody.scrollTop;
    } else {
      const [start,end]=bounds();
      readerBody.scrollTop=distance()*(progress-start)/(end-start);
      capture();
    }
    update();
  }
  function seek(value,point=null) {
    progress=Number.isFinite(value) && value>=0 && value<=1 ? value : 0;
    const {index,inset,center}=point || {};
    const valid=point?.progress===progress && Number.isInteger(index) && index>=0 &&
      index<state.bookFullText.length && Number.isFinite(inset) && inset>=0 &&
      Number.isFinite(center) && center>=0 && center<=state.bookFullText.length;
    anchor=valid ? {index,inset,center} : null;
    if (state.bookIsLarge) paintMidPane(anchor?.center ?? progress*state.bookFullText.length,null);
    align();
  }
  document.addEventListener("reader-loading",()=>{
    clearTimeout(saveTimer);
    save();
    key="";
    progress=0;
    anchor=null;
    alignedTop=0;
    update();
  });
  document.addEventListener("reader-ready",()=>{
    key=locationKey();
    let initial=0, point=null;
    try {
      initial=Number(localStorage.getItem(key));
      point=JSON.parse(localStorage.getItem(key+":point"));
    } catch {}
    if (!state.bookIsLarge) paintMidPane(0,null);
    seek(initial,point);
  });
  new ResizeObserver(align).observe(readerBody);
  function measure() {
    if (!key || !readerBody.clientHeight || !distance()) return;
    const [start,end]=bounds();
    progress=Math.min(1,Math.max(0,start+readerBody.scrollTop/distance()*(end-start)));
    capture();
    update();
    clearTimeout(saveTimer);
    saveTimer=setTimeout(save,250);
  }
  readerBody.addEventListener("scroll",()=>{
    if (!readerBody.clientHeight || readerBody.scrollTop===alignedTop) return;
    if (alignedTop>distance() && readerBody.scrollTop===distance()) align();
    else measure();
  });
  document.addEventListener("reader-located",measure);
  slider.oninput=()=>{seek(slider.valueAsNumber/1000); save();};
  window.addEventListener("pagehide",save);
  document.addEventListener("type-changed",align);
}
