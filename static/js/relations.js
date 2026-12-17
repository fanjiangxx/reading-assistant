import {state,sourcesList} from "./state.js";

const panel=()=>document.querySelector("#relations");
const toggle=()=>document.querySelector("#relation-toggle");
let graph=true;
let open;

function button(parent,label,click,title=label) {
  const control=document.createElement("button");
  control.type="button";
  control.textContent=label;
  control.title=title;
  control.setAttribute("aria-label",title);
  control.onclick=click;
  parent.append(control);
  return control;
}

function draw(board) {
  if (!board?.offsetWidth) return;
  const svg=board.querySelector("svg");
  svg.replaceChildren();
  const box=svg.getBoundingClientRect();
  svg.setAttribute("viewBox","0 0 "+box.width+" "+box.height);
  const claims=board.querySelectorAll(".claim-node");
  for (const node of board.querySelectorAll(".source-node")) {
    const a=claims[Number(node.dataset.owner)].getBoundingClientRect(), b=node.getBoundingClientRect();
    const x=a.right-box.left, y=a.top+a.height/2-box.top;
    const to=b.left-box.left, mid=(x+to)/2, end=b.top+b.height/2-box.top;
    const path=document.createElementNS(svg.namespaceURI,"path");
    path.setAttribute("d","M"+x+" "+y+" C"+mid+" "+y+" "+mid+" "+end+" "+to+" "+end);
    if (node.getAttribute("aria-pressed")==="true") path.classList.add("related");
    svg.append(path);
  }
}

function controls(head,board,viewport) {
  let scale=1, drag;
  function zoom(value) {
    scale=Math.max(.8,Math.min(value,2));
    board.style.zoom=String(scale);
    board.style.width=scale*100+"%";
    draw(board);
  }
  button(head,"−",()=>zoom(scale-.2),"缩小");
  button(head,"＋",()=>zoom(scale+.2),"放大");
  button(head,"⟲",()=>{zoom(1);viewport.scrollTo(0,0);},"复位");
  viewport.tabIndex=0;
  viewport.setAttribute("aria-label","引文图，可拖动或用方向键平移");
  viewport.onpointerdown=e=>{
    if (e.button!==0 || e.target.closest("button") || e.pointerType==="touch") return;
    viewport.setPointerCapture(e.pointerId);
    drag={id:e.pointerId,x:e.clientX+viewport.scrollLeft,y:e.clientY+viewport.scrollTop};
  };
  viewport.onpointermove=e=>{
    if (drag?.id===e.pointerId) viewport.scrollTo(drag.x-e.clientX,drag.y-e.clientY);
  };
  viewport.onlostpointercapture=()=>{drag=null;};
  viewport.onkeydown=e=>{
    if (e.target!==viewport) return;
    if (["=","+","-","0"].includes(e.key)) {
      e.preventDefault();
      zoom(e.key==="0"?1:scale+(e.key==="-"?-.2:.2));
    }
  };
}

function showDetail(proof,index,box) {
  if (!proof.currentTurn() || proof!==state.proof || box.dataset.index===String(index)) return;
  box.dataset.index=index;
  box.replaceChildren();
  const entry=proof.entries[index], detail=document.createElement("details");
  const summary=document.createElement("summary");
  summary.textContent=entry.summary;
  const full=document.createElement("div");
  full.className="typeset";
  detail.append(summary,full);
  box.append(detail);
  proof.paint(full,entry);
  for (const link of entry.links) {
    const excerpt=document.createElement("p");
    excerpt.textContent=(link.source.index+1)+" · "+(link.quote || "仅引至原段");
    box.append(excerpt);
  }
}

export function selectRelation(entry,link) {
  const proof=state.proof;
  proof.selected=entry;
  proof.link=link;
  const root=panel();
  for (const node of root.querySelectorAll("[data-source]")) {
    const active=node.dataset.source===String(entry.index) &&
      (!link || proof.claims[Number(node.dataset.owner)]===link.claim);
    node.setAttribute("aria-pressed",String(active));
  }
  for (const node of root.querySelectorAll("[data-claim]")) {
    node.setAttribute("aria-pressed",String(proof.claims[Number(node.dataset.claim)]===link?.claim));
  }
  const status=document.querySelector("#relation-status");
  status.textContent=link ? "尚未评估是否支持结论" : "";
  const box=root.querySelector(".relation-detail");
  if (link && box) {
    showDetail(proof,proof.claims.indexOf(link.claim),box);
    const node=root.querySelector(".source-node[aria-pressed=true]");
    if (node) {
      const viewport=root.querySelector(".relation-viewport");
      const target=node.getBoundingClientRect(), frame=viewport.getBoundingClientRect();
      if (target.top<frame.top || target.bottom>frame.bottom)
        viewport.scrollTop+=target.top-frame.top-(frame.height-target.height)/2;
    }
  }
  draw(root.querySelector(".relation-map"));
}

function buildNodes(proof,board,box) {
  const choose=link=>{if (state.proof===proof && proof.currentTurn()) open(link.source.hit,link);};
  const left=document.createElement("div"),right=document.createElement("div");
  if (graph) {
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    svg.setAttribute("aria-hidden","true");
    board.style.gridTemplateRows="repeat("+proof.entries.length+",auto)";
    board.append(svg,left,right);
  }
  proof.entries.forEach((entry,i)=>{
    const show=()=>showDetail(proof,i,box);
    const words=entry.summary;
    const group=document.createElement("section");
    if (graph) {
      const node=button(left,words,()=>choose(entry.links[0]),words+"。来源 "+entry.links.map(l=>l.source.index+1).join("、"));
      node.className="claim-node";
      node.dataset.claim=i;
      node.onfocus=show;
      right.append(group);
    } else {
      const text=document.createElement("p");
      text.textContent=words;
      group.append(text);
      board.append(group);
    }
    for (const link of entry.links) {
      const {index,info}=link.source;
      const name=(index+1)+" · "+link.source.title+" · 第 "+info.page+" 页";
      const quote=link.quote || info.text;
      const label=link.source.shortTitle
        ? (index+1)+" · "+link.source.shortTitle+" · 第 "+info.page+" 页" : name;
      const node=button(group,label,()=>choose(link),name+"，"+quote);
      node.className="source-node";
      node.dataset.source=index;
      node.dataset.owner=i;
      node.onfocus=show;
      const snippet=document.createElement("span");
      snippet.textContent=quote;
      node.append(snippet);
    }
  });
}

let observer;
function render() {
  const root=panel(), proof=state.proof, control=toggle();
  observer?.disconnect();
  root.replaceChildren();
  control.hidden=!proof?.entries?.length;
  if (control.hidden) control.setAttribute("aria-expanded","false");
  root.hidden=control.getAttribute("aria-expanded")!=="true";
  sourcesList.hidden=!root.hidden;
  control.setAttribute("aria-label",root.hidden?"关系图":"收起关系图");
  if (root.hidden) return;
  const head=document.createElement("div"), viewport=document.createElement("div");
  const board=document.createElement("div"), box=document.createElement("div");
  head.className="relation-head";
  box.className="relation-detail";
  viewport.className="relation-viewport";
  board.className=graph?"relation-map":"relation-list";
  button(head,graph?"看列表":"看图",()=>{
    graph=!graph;
    render();
    root.querySelector(".relation-head button").focus();
  });
  if (graph) controls(head,board,viewport);
  viewport.append(board);
  root.append(head,viewport,box);
  buildNodes(proof,board,box);
  if (proof.selected) selectRelation(proof.selected,proof.link);
  if (graph) {
    observer=new ResizeObserver(()=>draw(board));
    observer.observe(board);
  }
}

export function bindRelations(openEvidence) {
  open=openEvidence;
  const control=toggle();
  control.onclick=()=>{
    control.setAttribute("aria-expanded",String(panel().hidden));
    render();
  };
  for (const name of ["proof-change","proof-clear"]) document.addEventListener(name,()=>{
    document.querySelector("#relation-status").textContent="";
    render();
  });
}
