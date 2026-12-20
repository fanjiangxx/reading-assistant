const key = "reading-desk-v1";
export const defaults = Object.freeze({
  left: 264, right: 372, hideLeft: false, hideRight: false, focus: false,
  font: "serif", latin: "serif", size: 18, line: 1.9,
  theme: "paper", color: "#dce9df", texture: true
});
export const panes={left:{min:208,ideal:400},right:{min:312,ideal:520}};
const limits = {
  left:[panes.left.min,Number.MAX_SAFE_INTEGER], right:[panes.right.min,Number.MAX_SAFE_INTEGER],
  size:[14,24], line:[1.5,2.3]
};
const options = {font:["serif","sans","kai"], latin:["serif","sans"], theme:["paper","white","night","custom"]};
const clamp = (n, min, max) => Math.min(max, Math.max(min, n));

function sanitize(data) {
  const clean = {...defaults};
  for (const [name, fallback] of Object.entries(defaults)) {
    const value = data?.[name];
    if (typeof value !== typeof fallback) continue;
    if (name==="color" && !/^#[0-9a-f]{6}$/i.test(value)) continue;
    if (options[name] && !options[name].includes(value)) continue;
    if (limits[name]) {
      const [min, max] = limits[name];
      const scaled = name === "line" ? value * 10 : value;
      if (!Number.isInteger(scaled) || value < min || value > max) continue;
    }
    clean[name] = value;
  }
  if (data?.latin===undefined && clean.font==="sans") clean.latin="sans";
  return clean;
}

export function readPrefs(storage) {
  try { return sanitize(JSON.parse((storage || localStorage).getItem(key))); }
  catch { return {...defaults}; }
}

export function savePrefs(storage, prefs) {
  try {
    (storage || localStorage).setItem(key, JSON.stringify(sanitize(prefs)));
    return true;
  } catch { return false; }
}

export function panel(view, tab, width) {
  if (view === "library") return view;
  return width < 1024 ? tab : "all";
}

export function toggleFocus(prefs) {
  prefs.focus = !prefs.focus;
}

const readerMin=432, pageMeasure=36;

export function fit(prefs,width) {
  const left=prefs.hideLeft || prefs.focus ? 0 : prefs.left;
  const right=prefs.hideRight || prefs.focus ? 0 : prefs.right;
  const budget=Math.max(panes.left.min+panes.right.min,width-readerMin);
  const l=Math.min(left,budget-(right?panes.right.min:0));
  return {left:l,right:Math.min(right,budget-l)};
}

export function workspaceColumns(prefs,width,comparison=null) {
  const normal=fit(prefs,width);
  const min=panes.right.min;
  if (!comparison) {
    const available=width-readerMin;
    return {...normal,proof:0,chat:normal.right,
      maxLeft:Math.max(panes.left.min,available-normal.right),
      maxRight:Math.max(min,available-normal.left)};
  }
  const available=Math.max(2*min,width-readerMin);
  const chat=clamp(prefs.right,min,Math.min(panes.right.ideal,available-min));
  const room=available-chat;
  const shelfRoom=room-panes.right.ideal;
  const canShowShelf=shelfRoom>=panes.left.min;
  const showShelf=canShowShelf && !(comparison.hideLeft ?? (prefs.hideLeft || prefs.focus));
  const left=showShelf ? Math.min(comparison.left,shelfRoom) : 0;
  const maxRight=Math.min(panes.right.ideal,room-left);
  const preferred=Math.min(prefs.right,width-left-chat-pageMeasure*prefs.size);
  const proof=clamp(comparison.right ?? preferred,min,maxRight);
  const squeeze=Math.max(0,left+proof+chat-normal.left-normal.right);
  return {left,right:proof+chat,proof,chat,squeeze,canShowShelf,maxLeft:Math.max(panes.left.min,shelfRoom),maxRight};
}

export function bindDivider(el,side,prefs,width,paint,save,controls={}) {
  const direction=()=>Number(el.dataset?.direction) || (side==="left"?1:-1);
  const {min,ideal}=panes[side];
  const other=side==="left"?"right":"left";
  const columns=()=>controls.columns?.() || fit(prefs,width());
  const current=()=>{
    const sizes=columns();
    return side==="right" && sizes.proof ? sizes.proof : sizes[side];
  };
  let drag=null;
  function resize(value) {
    const sizes=columns();
    const maximum=sizes[side==="left"?"maxLeft":"maxRight"] ?? Math.min(ideal,width()-readerMin-sizes[other]);
    const target=controls.target?.() || prefs;
    if (!sizes.proof && sizes[other]) target[other]=sizes[other];
    target[side]=clamp(Math.round(value),min,maximum);
    paint();
  }
  el.addEventListener("pointerdown",e=>{
    if (e.button!==0 || drag) return;
    e.preventDefault();
    el.focus({preventScroll:true});
    el.setPointerCapture(e.pointerId);
    drag={id:e.pointerId,x:e.clientX,start:current()};
  });
  el.addEventListener("pointermove",e=>{
    if (!drag || drag.id!==e.pointerId) return;
    const value=drag.start+direction()*(e.clientX-drag.x);
    drag.collapse=value<min/2;
    resize(value);
  });
  function finish(e) {
    if (!drag || drag.id!==e.pointerId) return;
    const {collapse,start}=drag;
    drag=null;
    if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
    if (collapse && e.type==="pointerup" && controls.collapse) {
      resize(start);
      controls.collapse();
    } else save();
  }
  for (const event of ["pointerup","pointercancel","lostpointercapture"]) el.addEventListener(event,finish);
  el.addEventListener("dblclick",()=>{resize(defaults[side]);save();});
  el.addEventListener("keydown",e=>{
    if (e.key==="Enter" && controls.collapse) {
      e.preventDefault();
      controls.collapse();
      return;
    }
    const delta=direction()*(e.shiftKey?32:8);
    const values={ArrowLeft:current()-delta,ArrowRight:current()+delta,Home:min,End:Infinity,Enter:defaults[side]};
    if (!Object.hasOwn(values,e.key)) return;
    e.preventDefault();
    resize(values[e.key]);
    save();
  });
}

const fonts={
  serif:["Songti SC","STSong","SimSun","Noto Serif CJK SC"],
  sans:["PingFang SC","Microsoft YaHei","Noto Sans CJK SC"],
  kai:["Kaiti SC","STKaiti","KaiTi"],
  latinSerif:["Georgia","Times New Roman"],
  latinSans:["Segoe UI","Helvetica Neue","Arial"]
};

const fontNames=names=>names.map(name=>'"'+name+'"').join(",");
const western=prefs=>prefs.latin==="serif"?fonts.latinSerif:fonts.latinSans;
function stack(prefs) {
  const fallbacks=prefs.font==="sans"?"sans-serif":"var(--serif)";
  return fontNames([...western(prefs),...fonts[prefs.font]])+","+fallbacks;
}

function paperTone(color) {
  const rgb=color.slice(1).match(/../g).map(pair=>parseInt(pair,16));
  const lightness=values=>values.reduce((sum,n,i)=>{
    const c=n/255;
    return sum+[.2126,.7152,.0722][i]*(c<=.04045?c/12.92:((c+.055)/1.055)**2.4);
  },0);
  const dark=lightness(rgb)<.22;
  const safe=dark?n=>n<=.03:n=>n>=.73;
  let result=rgb;
  for(let i=1;i<=40 && !safe(lightness(result));i++) {
    result=rgb.map(c=>Math.round(c+((dark?0:255)-c)*i/40));
  }
  return {dark,adjusted:result!==rgb,value:"rgb("+result.join(",")+")"};
}

export function syncReading(prefs) {
  const root=document.documentElement;
  root.dataset.theme=prefs.theme;
  root.dataset.texture=prefs.texture?"on":"off";
  const tone=paperTone(prefs.color);
  root.toggleAttribute("data-low-light",prefs.theme==="night" || (prefs.theme==="custom" && tone.dark));
  root.style.setProperty("--custom-paper",tone.value);
  root.style.setProperty("--reading-font",stack(prefs));
  root.style.setProperty("--reading-size",prefs.size+"px");
  root.style.setProperty("--page-measure",pageMeasure+"em");
  root.style.setProperty("--leading",String(prefs.line));
  const dialog=document.querySelector("#reading-panel");
  if (!dialog) return;
  for (const field of dialog.querySelectorAll("[name]")) {
    const value=prefs[field.name];
    if (field.type==="radio") field.checked=field.value===value;
    else if (field.type==="checkbox") field.checked=field.name==="texture"?value:!value;
    else if (field.value!==String(value)) field.value=value;
    const output=field.closest("label")?.querySelector("output");
    if (output) output.value=field.name==="size"?value+" px":value.toFixed(1);
  }
  dialog.querySelector("#custom-row").hidden=prefs.theme!=="custom";
  dialog.querySelector("#tone-note").textContent=tone.adjusted?"已微调明暗，保证文字清晰":"";
  const label=prefs.focus?"退出专注":"专注阅读";
  document.querySelector("#focus-mode span").textContent=label;
  dialog.querySelector("#reading-focus").textContent=label;
  dialog.querySelector("#reading-focus").setAttribute("aria-pressed",String(prefs.focus));
}

const readingForm=`
  <header><h2 id="reading-heading">阅读外观</h2><button id="reading-close">完成</button></header>
  <div class="pref-body">
    <fieldset class="papers"><legend>纸张</legend>
      <label><input name="theme" type="radio" value="paper"><span>暖纸</span></label>
      <label><input name="theme" type="radio" value="white"><span>柔白</span></label>
      <label><input name="theme" type="radio" value="night"><span>夜墨</span></label>
      <label><input name="theme" type="radio" value="custom"><span>自选</span></label>
    </fieldset>
    <label id="custom-row">纸色 <small id="tone-note"></small><input type="color" name="color"></label>
    <label class="paper-grain">纸纹与书布<input type="checkbox" name="texture"></label>
    <div class="sample">风过书页，字里有光。<br><span lang="en">A quiet page · 123</span></div>
    <label>字号<input name="size" type="range" min="14" max="24"><output></output></label>
    <label>行距<input name="line" type="range" min="1.5" max="2.3" step="0.1"><output></output></label>
    <div class="font-pair">
      <label>中文<select name="font"><option value="serif">宋体</option><option value="sans">黑体</option><option value="kai">楷体</option></select></label>
      <label>西文<select name="latin"><option value="serif">衬线</option><option value="sans">无衬线</option></select></label>
    </div>
    <p id="font-note" aria-live="polite"></p>
    <div class="focus-row"><button id="reading-focus"></button>
      <details><summary>三栏布局</summary>
        <label>显示书库<input type="checkbox" name="hideLeft"></label>
        <label>显示问答与来源<input type="checkbox" name="hideRight"></label>
        <button id="reset-layout">还原栏宽与布局</button>
      </details>
    </div>
  </div>
  <footer><span id="pref-status" role="status"></span>
    <button id="undo-prefs" disabled>撤回</button>
    <button id="reset-prefs">恢复默认</button>
  </footer>`;

async function localFamily(families) {
  for (const family of families) {
    try {
      await new FontFace("ReadingPreview",'local("'+family+'")').load();
      return family;
    } catch {}
  }
  return "系统替代字体";
}

function followAnchor(box,opener) {
  let frame, last;
  const place=()=>{
    if (!box.open) return;
    const rect=opener.getBoundingClientRect();
    if (!rect.width || !rect.height || getComputedStyle(opener).visibility!=="visible") {
      box.close();
      return;
    }
    const vv=window.visualViewport;
    const x=vv?.offsetLeft ?? 0, y=vv?.offsetTop ?? 0;
    const width=vv?.width ?? innerWidth, height=vv?.height ?? innerHeight;
    const next=[rect.top,rect.bottom,rect.right,x,y,width,height];
    if (!last || next.some((n,i)=>n!==last[i])) {
      last=next;
      const margin=12, gap=6;
      const top=clamp(rect.top-gap,y+margin,y+height-margin);
      const bottom=clamp(rect.bottom+gap,y+margin,y+height-margin);
      const above=top-y-margin, below=y+height-margin-bottom;
      const flip=above>below;
      box.style.maxWidth=Math.max(0,width-2*margin)+"px";
      box.style.maxHeight=Math.max(above,below)+"px";
      box.style.left=clamp(rect.right-box.offsetWidth,x+margin,x+width-margin-box.offsetWidth)+"px";
      box.style.top=(flip?top:bottom)+"px";
      box.style.transform=flip?"translateY(-100%)":"";
    }
    frame=requestAnimationFrame(place);
  };
  place();
  box.addEventListener("close",()=>cancelAnimationFrame(frame),{once:true});
}

export function bindReading(prefs,paint,save) {
  const opener=document.querySelector("#type-settings");
  opener.setAttribute("aria-label","阅读外观");
  opener.setAttribute("aria-haspopup","dialog");
  opener.setAttribute("aria-controls","reading-panel");
  const focus=document.querySelector("#focus-mode");
  focus.append(document.createElement("span"));
  const box=document.createElement("dialog");
  box.id="reading-panel";
  box.setAttribute("aria-labelledby","reading-heading");
  box.innerHTML=readingForm;
  document.body.append(box);
  const get=s=>box.querySelector(s);
  const undo=get("#undo-prefs");
  let original, preview=0;
  async function describeFonts() {
    const token=++preview;
    const [cn,latin]=await Promise.all([localFamily(fonts[prefs.font]),localFamily(western(prefs))]);
    if (token===preview && box.open) get("#font-note").textContent=cn+" · "+latin;
  }
  function apply(name) {
    paint(name);
    document.dispatchEvent(new Event("type-changed"));
    save();
    undo.disabled=!original || Object.keys(defaults).every(k=>prefs[k]===original[k]);
  }
  box.addEventListener("input",({target})=>{
    const key=target.name;
    if (!Object.hasOwn(defaults,key)) return;
    if (key==="hideLeft" || key==="hideRight") {
      prefs.focus=false;
      prefs[key]=!target.checked;
    } else {
      const value=target.type==="checkbox"?target.checked:target.type==="range"?target.valueAsNumber:target.value;
      prefs[key]=sanitize({[key]:value})[key];
    }
    apply(key);
    if (key==="font" || key==="latin") describeFonts();
  });
  opener.onclick=()=>{
    original={...prefs};
    undo.disabled=true;
    syncReading(prefs);
    box.showModal();
    followAnchor(box,opener);
    get(".pref-body").scrollTop=0;
    get("#reading-close").focus({preventScroll:true});
    describeFonts();
  };
  get("#reading-focus").onclick=()=>{
    box.close();
    focus.click();
  };
  get("#reset-layout").onclick=()=>{
    for (const key of ["left","right","hideLeft","hideRight","focus"]) prefs[key]=defaults[key];
    document.dispatchEvent(new Event("reset-columns"));
    apply();
  };
  function restore(values) {
    Object.assign(prefs,values);
    apply();
    describeFonts();
  }
  undo.onclick=()=>restore(original);
  get("#reset-prefs").onclick=()=>restore(defaults);
  get("#reading-close").onclick=()=>box.close();
  box.onclick=e=>{if(e.target===box) box.close();};
  box.addEventListener("keydown",e=>{if (e.key==="Escape") e.stopPropagation();});
  const dismiss=()=>{if(box.open) box.close();};
  window.addEventListener("pagehide",dismiss);
  document.addEventListener("proof-reset",dismiss);
  new MutationObserver(dismiss).observe(document.querySelector("#current-user"),{childList:true});
}
