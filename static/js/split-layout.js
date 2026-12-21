// Leaves are opaque catalog keys. Removing a leaf promotes its sibling in place.
const leaf=node=>typeof node==="string";
export const keys=node=>!node?[]:leaf(node)?[node]:[...keys(node.a),...keys(node.b)];
const join=(node,a,b)=>a && b?{...node,a,b}:a || b || null;

export function restoreTree(data,opened) {
  const allowed=new Set(opened);
  let branches=0;
  function parse(node) {
    if (leaf(node)) return allowed.delete(node)?node:null;
    if (!node || ++branches>3 || !["x","y"].includes(node.axis)) return null;
    const ratio=Number.isFinite(node.ratio)?Math.min(.95,Math.max(.05,node.ratio)):.5;
    return join({axis:node.axis,ratio},parse(node.a),parse(node.b));
  }
  const legacy=Array.isArray(data.pair) && data.pair.length===2 &&
    {axis:"x",a:data.pair[0],b:data.pair[1],ratio:data.ratio};
  return parse(data.tree || legacy);
}

export function replace(node,from,to) {
  if (!node || leaf(node)) return node===from?to:node;
  return join(node,replace(node.a,from,to),replace(node.b,from,to));
}
export const without=(node,key)=>replace(node,key,null);

export function splitAt(node,target,key,side) {
  if (!target || target===key || !key) return null;
  const base=keys(node).includes(target)?without(node,key):target;
  if (keys(base).length>=4) return null;
  const axis=["left","right"].includes(side)?"x":"y";
  const [a,b]=["left","top"].includes(side)?[key,target]:[target,key];
  return replace(base,target,{axis,ratio:.5,a,b});
}

function minimum(node,unit) {
  if (leaf(node)) return unit;
  const a=minimum(node.a,unit),b=minimum(node.b,unit);
  return {
    width:node.axis==="x"?a.width+b.width:Math.max(a.width,b.width),
    height:node.axis==="y"?a.height+b.height:Math.max(a.height,b.height)
  };
}

// Use the same geometry for preview, pointer hit testing and the final panes.
export function measure(node,box,unit) {
  if (!node) return null;
  const needed=minimum(node,unit);
  if (!leaf(node) && (needed.width>box.width || needed.height>box.height)) return null;
  const panes=new Map(),bars=[];
  function place(n,rect) {
    if (leaf(n)) return panes.set(n,rect);
    const horizontal=n.axis==="y";
    const length=horizontal?"height":"width",offset=horizontal?"top":"left";
    const size=rect[length];
    const low=minimum(n.a,unit)[length],high=size-minimum(n.b,unit)[length];
    const part=Math.max(low,Math.min(high,Math.round(n.ratio*size)));
    const start=rect[offset]+part;
    bars.push({node:n,horizontal,low,high,size,part,origin:rect[offset],
      rect:{...rect,[offset]:start-6,[length]:12}});
    place(n.a,{...rect,[length]:part});
    place(n.b,{...rect,[offset]:start,[length]:size-part});
  }
  place(node,box);
  return {panes,bars};
}

export function placeRect(el,rect) {
  for (const name of ["width","height","left","top"]) el.style[name]=rect[name]+"px";
}

export function bindSplits(stage,layout,save) {
  let sizing;
  const bars=[];
  function finish(commit=false) {
    if (!sizing) return;
    const {bar,id,original,node}=sizing;
    sizing=null;
    if (bar.hasPointerCapture(id)) bar.releasePointerCapture(id);
    if (!commit) {node.ratio=original;layout();}
    else save();
  }
  function resize(bar,px) {
    const {node,low,high,size}=bar.split;
    node.ratio=Math.max(low,Math.min(high,px))/size;
    layout();
  }
  function makeBar(i) {
    const bar=document.createElement("div");
    bar.id=i?"split-books-"+i:"split-books";
    bar.className="pane-divider";
    bar.tabIndex=0;
    bar.setAttribute("role","separator");
    bar.onpointerdown=e=>{
      if (e.button!==0 || sizing) return;
      e.preventDefault();
      bar.focus({preventScroll:true});
      bar.setPointerCapture(e.pointerId);
      const {node,horizontal,part}=bar.split;
      sizing={bar,node,original:node.ratio,id:e.pointerId,part,start:horizontal?e.clientY:e.clientX};
    };
    bar.onpointermove=e=>{
      if (sizing?.id!==e.pointerId || sizing.bar!==bar) return;
      resize(bar,sizing.part+(bar.split.horizontal?e.clientY:e.clientX)-sizing.start);
    };
    bar.onpointerup=e=>{if (sizing?.id===e.pointerId) finish(true);};
    bar.onlostpointercapture=()=>{if (sizing?.bar===bar) finish();};
    bar.ondblclick=()=>{resize(bar,bar.split.size/2);save();};
    bar.onkeydown=e=>{
      if (sizing) return;
      const {part,size,horizontal}=bar.split;
      const steps=horizontal?{ArrowUp:-16,ArrowDown:16}:{ArrowLeft:-16,ArrowRight:16};
      const value={Home:0,End:size,Enter:size/2}[e.key] ?? part+steps[e.key];
      if (!Number.isFinite(value)) return;
      e.preventDefault();
      resize(bar,value);
      save();
    };
    stage.append(bar);
    bars.push(bar);
    return bar;
  }
  document.addEventListener("keydown",e=>{
    if (sizing && e.key==="Escape") {e.preventDefault();e.stopPropagation();finish();}
  },true);
  for (const event of ["resize","blur","pagehide"]) window.addEventListener(event,()=>finish());
  function draw(specs) {
    if (sizing && !specs.some(s=>s.node===sizing.node)) finish();
    bars.forEach((bar,i)=>{bar.hidden=i>=specs.length;});
    specs.forEach((s,i)=>{
      const bar=bars[i] || makeBar(i);
      bar.split=s;
      placeRect(bar,s.rect);
      bar.setAttribute("aria-orientation",s.horizontal?"horizontal":"vertical");
      bar.setAttribute("aria-label",(s.horizontal?"上下":"左右")+"分隔 "+(i+1));
      bar.title="拖动或按方向键调整，双击等分";
      for (const [k,n] of [["min",s.low],["max",s.high],["now",s.part]])
        bar.setAttribute("aria-value"+k,Math.round(n/s.size*100));
    });
  }
  return {draw,finish};
}
