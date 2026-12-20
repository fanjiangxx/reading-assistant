import { BOOK_WINDOW_RADIUS, accountKey, evidenceBody, readerBody, state } from "./state.js";
import { paintMidPane } from "./reader.js";

function locationKey(kind,id,text) {
  return accountKey("read-position")+":"+JSON.stringify([kind,id,...fingerprint(text)]);
}

function fingerprint(text) {
  let hash=0, check=2166136261;
  for (let i=0;i<text.length;i++) {
    const c=text.charCodeAt(i);
    hash=(hash*31+c)>>>0;
    check=Math.imul(check^c,16777619)>>>0;
  }
  return [text.length,hash,check];
}

function bounds(model) {
  const length = model.bookFullText.length;
  if (!model.bookIsLarge) return [0,1];
  const start = Math.max(0,Math.min(length-2*BOOK_WINDOW_RADIUS,model.midWindowCenter-BOOK_WINDOW_RADIUS));
  return [start/length, Math.min(1,(start+2*BOOK_WINDOW_RADIUS)/length)];
}

function textPoint(body,index) {
  const nodes=document.createTreeWalker(body,NodeFilter.SHOW_TEXT);
  const range=document.createRange();
  const top=body.getBoundingClientRect().top;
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

export function trackPosition(body,slider,output,model,paint) {
  const controller=new AbortController();
  const {signal}=controller;
  let loaded=false, progress=0, key="", saveTimer, anchor=null, alignedTop=0;
  const distance=()=>Math.max(0,body.scrollHeight-body.clientHeight);
  function update() {
    slider.value=Math.round(progress*1000);
    slider.style.setProperty("--filled", progress*100+"%");
    output.value=Math.round(progress*100)+"%";
    slider.disabled=!loaded || (!distance() && !model.bookIsLarge);
  }
  function save() {
    if (!key) return;
    try {
      localStorage.setItem(key,progress);
      localStorage.setItem(key+":point",JSON.stringify(anchor && {progress,...anchor}));
    } catch {}
  }
  function capture() {
    alignedTop=body.scrollTop;
    anchor=alignedTop>0 && alignedTop<distance()?textPoint(body):null;
    if (anchor) anchor.center=model.bookIsLarge?model.midWindowCenter:0;
  }
  function align() {
    if (!loaded || !body.clientHeight) return;
    const target=anchor && textPoint(body,anchor.index);
    if (target) {
      body.scrollTop+=target.inset-anchor.inset;
      alignedTop=body.scrollTop;
    } else {
      const [start,end]=bounds(model);
      body.scrollTop=distance()*(progress-start)/(end-start);
      capture();
    }
    update();
  }
  function seek(value,point=null) {
    progress=Number.isFinite(value) && value>=0 && value<=1 ? value : 0;
    const {index,inset,center}=point || {};
    const valid=point?.progress===progress && Number.isInteger(index) && index>=0 &&
      index<model.bookFullText.length && Number.isFinite(inset) && inset>=0 &&
      Number.isFinite(center) && center>=0 && center<=model.bookFullText.length;
    anchor=valid ? {index,inset,center} : null;
    if (model.bookIsLarge) paint(anchor?.center ?? progress*model.bookFullText.length);
    align();
  }
  function flush() {
    if (!loaded || !body.clientHeight || body.scrollTop===alignedTop) return;
    if (alignedTop>distance() && body.scrollTop===distance()) align();
    else measure();
  }
  function unload() {
    flush();
    clearTimeout(saveTimer);
    save();
    loaded=false;
    key="";
    progress=0;
    anchor=null;
    alignedTop=0;
    update();
  }
  function checkpoint() {
    flush();
    return loaded?{progress,anchor,text:model.bookFullText}:null;
  }
  function ready(kind,id,previous) {
    let initial=0, point=null;
    loaded=true;
    key="";
    try {
      key=locationKey(kind,id,model.bookFullText);
      initial=Number(localStorage.getItem(key));
      point=JSON.parse(localStorage.getItem(key+":point"));
    } catch {}
    if (!model.bookIsLarge) paint(0);
    if (kind==="note" && previous?.text && model.bookFullText.startsWith(previous.text)) {
      initial=previous.progress;
      point={progress:initial,...previous.anchor};
    }
    seek(initial,point);
  }
  const observer=new ResizeObserver(align);
  observer.observe(body);
  function measure() {
    if (!loaded || !body.clientHeight || !distance()) return;
    const [start,end]=bounds(model);
    progress=Math.min(1,Math.max(0,start+body.scrollTop/distance()*(end-start)));
    capture();
    update();
    clearTimeout(saveTimer);
    saveTimer=setTimeout(save,250);
  }
  body.addEventListener("scroll",flush,{signal});
  slider.oninput=()=>{seek(slider.valueAsNumber/1000); save();};
  document.addEventListener("reading-leave",flush,{signal});
  window.addEventListener("pagehide",save,{signal});
  document.addEventListener("type-changed",align,{signal});
  function dispose() {
    unload();
    controller.abort();
    observer.disconnect();
    slider.oninput=null;
  }
  return {unload,ready,measure,dispose,checkpoint};
}

function bindEvidencePosition(body) {
  let target, manual, alignedTop, width, height, extent;

  function valid() {
    return target && body.contains(target) && body.clientHeight && body.clientWidth;
  }
  function align() {
    if (!valid()) return;
    width=body.clientWidth;
    height=body.clientHeight;
    extent=body.scrollHeight;
    if (manual) {
      const point=manual.point && textPoint(body,manual.point.index);
      if (point) body.scrollTop+=point.inset-manual.point.inset;
      else body.scrollTop=manual.fraction*(extent-height);
    } else {
      const box=body.getBoundingClientRect(), rect=target.getBoundingClientRect();
      const grid=target.closest?.(".reading-grid");
      if (grid) {
        const viewport=grid.getBoundingClientRect();
        if (rect.left<viewport.left || rect.right>viewport.right) {
          grid.scrollLeft+=rect.left-viewport.left+Math.min(0,(rect.width-grid.clientWidth)/2);
        }
      }
      const top=rect.top-box.top;
      body.scrollTop+=rect.height>=height ? top : top+(rect.height-height)/2;
    }
    alignedTop=body.scrollTop;
  }
  function capture() {
    if (!valid() || body.scrollTop===alignedTop) return;
    if (width!==body.clientWidth || height!==body.clientHeight || extent!==body.scrollHeight) {
      align();
      return;
    }
    const distance=extent-height;
    if (distance<=0) return;
    alignedTop=body.scrollTop;
    manual={
      fraction:alignedTop/distance,
      point:alignedTop>0 && alignedTop<distance ? textPoint(body) : null
    };
  }
  document.addEventListener("evidence-located",e=>{
    target=e.detail;
    manual=null;
    align();
  });
  document.addEventListener("proof-clear",()=>{target=manual=null});
  document.addEventListener("type-changed",align);
  new ResizeObserver(align).observe(body);
  body.addEventListener("scroll",capture);
}

function bindHistoryPosition(thread) {
  const positions=new Map();
  let pending;
  const key=()=>state.sessionKey(state.selectedBook,state.currentSessionId);
  const signature=()=>fingerprint(thread.textContent).join(":");

  function remember() {
    if (!thread.clientHeight || !state.currentSessionId || !state.sessionReady) return;
    const id=key();
    if (thread.scrollTop+thread.clientHeight>=thread.scrollHeight) {
      positions.delete(id);
      return;
    }
    const point=textPoint(thread);
    if (point) positions.set(id,{point,signature:signature(),token:state.bookSwitchToken});
  }
  function align() {
    if (!pending || !thread.clientHeight) return;
    const {choice,id,last}=pending;
    pending=null;
    if (!state.ownsChoice(choice) || !state.sessionReady || key()!==id ||
        last!==thread.children[thread.children.length-1]) return;
    const saved=positions.get(id);
    positions.delete(id);
    if (!saved || saved.token===state.bookSwitchToken || saved.signature!==signature()) {
      thread.scrollTop=thread.scrollHeight;
      state.stickToBottom=true;
      return;
    }
    const target=textPoint(thread,saved.point.index);
    if (target) {
      thread.scrollTop+=target.inset-saved.point.inset;
      state.stickToBottom=thread.scrollTop+thread.clientHeight>=thread.scrollHeight;
    }
  }
  document.addEventListener("reading-leave",remember);
  document.addEventListener("history-rendered",()=>{
    const choice=state.sessionChoice;
    pending=choice && state.currentSessionId ? {
      id:key(),choice,last:thread.children[thread.children.length-1]
    } : null;
    align();
  });
  const cancel=()=>{if (thread.clientHeight) pending=null;};
  thread.addEventListener("scroll",()=>{
    // 显示隐藏栏时，浏览器会先把旧滚动值压到新上限，再通知 ResizeObserver。
    if (pending && thread.scrollTop+thread.clientHeight<thread.scrollHeight) cancel();
  },{passive:true});
  for (const event of ["wheel","touchmove","pointerdown","keydown"]) {
    thread.addEventListener(event,cancel,{passive:true});
  }
  document.addEventListener("account-clearing",()=>{positions.clear();pending=null;});
  new ResizeObserver(align).observe(thread);
}

export function bindPosition() {
  bindHistoryPosition(document.querySelector("#thread"));
  bindEvidencePosition(evidenceBody);
  const slider=document.querySelector("#progress");
  const output=document.querySelector(".progress-bar output");
  const position=trackPosition(readerBody,slider,output,state,center=>paintMidPane(center,null));
  document.addEventListener("reader-loading",position.unload);
  document.addEventListener("reader-ready",()=>position.ready("book",state.selectedBook));
  document.addEventListener("reader-located",position.measure);
  document.addEventListener("account-clearing",position.unload);
}
