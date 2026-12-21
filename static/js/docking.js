import { icon } from "./illustrations.js";

export function action(name,label,art) {
  const button=document.createElement("button");
  button.type="button";
  button.className=name;
  button.title=label;
  button.setAttribute("aria-label",label);
  button.innerHTML=icon(art);
  return button;
}

export function bindChoices() {
  const dialog=document.createElement("dialog");
  dialog.className="view-choices";
  dialog.setAttribute("aria-labelledby","choice-title");
  dialog.innerHTML='<header><h2 id="choice-title"></h2></header><section></section>';
  const close=action("icon-btn","关闭","close");
  close.onclick=()=>dialog.close();
  dialog.querySelector("header").append(close);
  dialog.onclick=e=>{if(e.target===dialog)dialog.close()};
  dialog.onkeydown=e=>e.stopPropagation();
  document.body.append(dialog);
  document.addEventListener("account-clearing",()=>{
    dialog.close();
    dialog.querySelector("h2").textContent="";
    dialog.querySelector("section").replaceChildren();
  });
  return (title,choices)=>{
    dialog.querySelector("h2").textContent=title;
    const buttons=choices.map(([value,name,art,run])=>{
      const b=action("choice",name,art);
      b.dataset.open=value;
      b.append(name);
      b.onclick=()=>{dialog.close();run()};
      return b;
    });
    dialog.querySelector("section").replaceChildren(...buttons);
    dialog.showModal();
    buttons[0].focus();
  };
}

export function bindDocking(root,identify,locate) {
  let drag,blocked;
  const preview=document.createElement("div");
  preview.className="drop-preview";
  preview.setAttribute("aria-hidden","true");
  const label=document.createElement("span");
  preview.append(label);
  const card=document.createElement("div");
  card.className="reading-card";
  card.setAttribute("aria-hidden","true");
  function cancel() {
    if (!drag) return;
    const {id,started}=drag;
    drag=null;
    preview.remove();
    card.remove();
    card.replaceChildren();
    if (started) blocked=id;
    if (root.hasPointerCapture(id)) root.releasePointerCapture(id);
  }
  document.addEventListener("pointerdown",e=>{
    blocked=null;
    if (drag) cancel();
    if (!e.isPrimary || e.button!==0 || !root.contains(e.target)) return;
    const item=identify(e.target,e.pointerType);
    if (item) drag={id:e.pointerId,x:e.clientX,y:e.clientY,item};
  },true);
  document.addEventListener("pointermove",e=>{
    if (drag?.id!==e.pointerId) return;
    if (!drag.started) {
      if (Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<6) return;
      drag.started=true;
      root.setPointerCapture(e.pointerId);
      const entry=drag.item.card;
      if (entry) {
        card.dataset.kind=entry.kind;
        card.innerHTML=icon(entry.kind==="note"?"page":"book");
        const title=document.createElement("span");
        title.textContent=entry.title;
        card.append(title);
        document.body.append(card);
      }
    }
    if (card.isConnected) {
      const x=e.clientX+card.offsetWidth+22>innerWidth?e.clientX-card.offsetWidth-14:e.clientX+14;
      const y=e.clientY+card.offsetHeight+22>innerHeight?e.clientY-card.offsetHeight-14:e.clientY+14;
      card.style.transform="translate("+Math.max(6,x)+"px,"+Math.max(6,y)+"px) rotate(var(--tilt,0deg))";
    }
    const target=locate(drag.item,e.clientX,e.clientY);
    if (!target) return preview.remove();
    const {left,top,width,height}=target;
    Object.assign(preview.style,{left:left+"px",top:top+"px",width:width+"px",height:height+"px"});
    label.textContent=target.label;
    preview.classList.toggle("pane-drop",!!drag.item.card);
    if (!preview.isConnected) document.body.append(preview);
  });
  document.addEventListener("pointerup",e=>{
    if (drag?.id!==e.pointerId) return;
    const target=drag.started && locate(drag.item,e.clientX,e.clientY);
    cancel();
    if (target) target.run();
  },true);
  document.addEventListener("click",e=>{
    if (blocked===e.pointerId && e.detail) {
      e.preventDefault();
      e.stopImmediatePropagation();
      blocked=null;
    }
  },true);
  document.addEventListener("keydown",e=>{
    if (drag && e.key==="Escape") {
      cancel();
      e.preventDefault();
      e.stopPropagation();
    }
  },true);
  root.addEventListener("lostpointercapture",e=>{if (e.target===root)cancel()});
  document.addEventListener("pointercancel",cancel);
  document.addEventListener("account-clearing",cancel);
  for (const event of ["resize","blur","pagehide"]) window.addEventListener(event,cancel);
}

export function contains(box,x,y) {
  return box.width && box.height && x>=box.left && x<=box.right && y>=box.top && y<=box.bottom;
}

export function bindColumns(grid,choose,save) {
  const names={shelf:"书库",reader:"阅读",assistant:"问答"};
  const tracks={shelf:"var(--left)",reader:"minmax(0,1fr)",assistant:"var(--right)"};
  const sides={shelf:"left",assistant:"right"};
  const pane=id=>document.getElementById(id);
  const standard=Object.keys(names);
  let order=standard;
  function arrange(ids) {
    order=Array.isArray(ids) && ids.length===standard.length && standard.every(id=>ids.includes(id))
      ? [...ids] : [...standard];
    const reader=order.indexOf("reader");
    const template=[];
    function place(el,width) {
      template.push(width);
      el.style.setProperty("--dock",template.length);
    }
    order.forEach((id,index)=>{
      if (index===reader) return place(pane(id),tracks[id]);
      const divider=pane("split-"+sides[id]);
      divider.dataset.direction=index<reader?"1":"-1";
      if (index>reader) place(divider,"0");
      place(pane(id),tracks[id]);
      if (index<reader) place(divider,"0");
    });
    grid.style.gridTemplateColumns=template.join(" ");
  }
  function move(id,to) {
    const next=order.filter(v=>v!==id);
    next.splice(to,0,id);
    arrange(next);
    save();
    pane(id).querySelector(".move-column").focus({preventScroll:true});
  }
  for (const id of standard) {
    const handle=action("move-column","移动"+names[id]+"栏，左右键换位","grip");
    handle.setAttribute("aria-haspopup","dialog");
    handle.onclick=()=>{
      const choices=order.flatMap((other,i)=>other===id?[]:[
        [other,"移到"+names[other]+(i<order.indexOf(id)?"左侧":"右侧"),
          i<order.indexOf(id)?"left":"right",()=>move(id,i)]
      ]);
      choose("移动"+names[id]+"栏",[...choices,["reset","还原栏序","restore",()=>{arrange();save()}]]);
    };
    handle.onkeydown=e=>{
      if (!["ArrowLeft","ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      const i=order.indexOf(id)+(e.key==="ArrowLeft"?-1:1);
      if (i>=0 && i<order.length) move(id,i);
    };
    pane(id).querySelector(".shelf-head,.bar").prepend(handle);
  }
  function locate(id,x,y) {
    for (const other of order) {
      const box=pane(other).getBoundingClientRect();
      if (other===id || !contains(box,x,y)) continue;
      const dest=order.indexOf(other);
      const before=dest<order.indexOf(id);
      return {left:box.left,top:box.top,width:box.width,height:box.height,
        label:names[id]+" → "+names[other]+(before?"左侧":"右侧"),run:()=>move(id,dest)};
    }
  }
  return {arrange,locate,get order(){return order}};
}

export function pairLibrary($,restore) {
  const pair=document.createElement("button"), divider=document.createElement("div");
  pair.id="library-pair";
  pair.textContent="并排";
  pair.hidden=true;
  pair.onclick=restore;
  $("#open-import").before(pair);
  divider.id="library-divider";
  divider.tabIndex=0;
  divider.setAttribute("role","separator");
  divider.setAttribute("aria-label","调整书籍与笔记宽度");
  divider.setAttribute("aria-orientation","vertical");
  divider.setAttribute("aria-valuemin","35");
  divider.setAttribute("aria-valuemax","65");
  let size;
  function set(value) {
    size=Math.max(35,Math.min(65,Math.round(value)));
    divider.setAttribute("aria-valuenow",size);
    $("#shelf").style.setProperty("--books",size+"%");
  }
  set(50);
  divider.onpointerdown=e=>divider.setPointerCapture(e.pointerId);
  divider.onpointermove=e=>{
    if (!divider.hasPointerCapture(e.pointerId)) return;
    const left=$("#books-pane").getBoundingClientRect().left;
    set(100*(e.clientX-left)/($("#notes-pane").getBoundingClientRect().right-left));
  };
  divider.ondblclick=()=>set(50);
  divider.onkeydown=e=>{
    if (["ArrowLeft","ArrowRight","Enter"].includes(e.key)) {
      e.preventDefault();
      set(e.key==="Enter"?50:size+(e.key==="ArrowLeft"?-3:3));
    }
  };
  $("#notes-pane").before(divider);
  document.addEventListener("account-clearing",()=>{restore();set(50);});

}
