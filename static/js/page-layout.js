import { state } from "./state.js";

export function bindPageLayout() {
  const $=id=>document.getElementById(id);
  const sheet=$("page-sheet"), body=$("page-sheet-body"), back=$("page-sheet-backdrop");
  const tools=document.createElement("div");
  tools.className="original-tools";
  tools.innerHTML='<select aria-label="页面布局"><option value="fit">整页</option><option value="width">适合宽度</option>'+
    '<option value="pair">双页</option><option value="flow">连续</option></select>'+
    '<button title="缩小" aria-label="缩小">−</button><button title="还原缩放">100%</button>'+
    '<button title="放大" aria-label="放大">＋</button><button title="在阅读窗格内查看">靠窗</button>';
  $("close-page-sheet").before(tools);
  const [mode,less,reset,more,dock]=tools.children;
  let scale=1, entry,host,frame;
  const extras=new Map();
  function zoom(x) {
    const anchor=entry && (mode.value==="flow"?
      body.querySelector('[data-page="'+entry.data.cursor+'"]'):entry.img);
    const y=anchor && (body.scrollTop-anchor.offsetTop)/anchor.offsetHeight;
    scale=Math.min(3,Math.max(.5,x));
    less.disabled=scale<=.5;
    more.disabled=scale>=3;
    reset.textContent=Math.round(scale*100)+"%";
    body.style.setProperty("--magnify",scale);
    if (Number.isFinite(y)) body.scrollTop=anchor.offsetTop+y*anchor.offsetHeight;
  }
  less.onclick=()=>zoom(scale-.25);
  more.onclick=()=>zoom(scale+.25);
  reset.onclick=()=>zoom(1);
  function align() {
    if (!host) return;
    const r=host.getBoundingClientRect();
    if (!r.width || !r.height || !host.isConnected) return $("close-page-sheet").click();
    Object.assign(sheet.style,{top:r.top+"px",left:r.left+"px",width:r.width+"px",height:r.height+"px"});
  }
  const observer=new ResizeObserver(align);
  function dockAt(el) {
    observer.disconnect();
    host=el;
    sheet.classList.toggle("docked",!!host);
    back.hidden=!!host;
    sheet.querySelector(".note-sheet-head").classList.toggle("compact",!!host);
    dock.textContent=host?"大窗口":"靠窗";
    dock.title=host?"返回大窗口":"在阅读窗格内查看";
    if (host) {
      observer.observe(host);
      observer.observe(document.body);
      align();
    } else sheet.removeAttribute("style");
  }
  dock.onclick=()=>dockAt(host?null:document.querySelector(".reading-view[data-active]"));
  state.alignOriginal=align;
  function remove(el) {
    const url=extras.get(el);
    if (url) URL.revokeObjectURL(url);
    extras.delete(el);
    el.remove();
  }
  function clear() {
    cancelAnimationFrame(frame);
    body.onscroll=null;
    for (const el of extras.keys()) remove(el);
    $("page-sheet-img").hidden=false;
    entry=null;
  }
  async function neighbor(n,el,token) {
    const {data,request}=token;
    try {
      const query=new URLSearchParams({doc_id:data.doc,page:n,dpi:130});
      const response=await fetch("/book/page?"+query,request.options);
      if (!request.accepts(response)) throw Error();
      const blob=await response.blob();
      if (!request.current() || entry!==token || !extras.has(el)) return;
      const url=URL.createObjectURL(blob);
      extras.set(el,url);
      el.src=url;
      await el.decode();
    } catch {
      if (entry===token && extras.has(el)) el.alt="第 "+n+" 页加载失败";
    }
  }
  function paint(data,img,request,go,remember) {
    const token=entry={data,img,request,go,remember};
    const {page,total}=data;
    const style=mode.value;
    body.dataset.layout=style;
    data.step=style==="pair"?2:1;
    data.cursor=page;
    body.scrollTop=body.scrollLeft=0;
    const ratio=img.naturalWidth/img.naturalHeight || .707;
    function add(n,before) {
      if (n<1 || n>total) return;
      const el=document.createElement("img");
      el.alt="第 "+n+" 页";
      el.dataset.page=n;
      el.style.aspectRatio="auto "+ratio;
      extras.set(el,null);
      if (before) body.prepend(el);
      else $("page-structure").before(el);
      if (n===page) el.src=img.src;
      else neighbor(n,el,token);
    }
    if (style==="pair") {
      add(page+1,false);
      $("page-next").disabled=page+1>=total;
    }
    if (style!=="flow") return;
    img.hidden=true;
    add(page,false);
    const first=img.nextElementSibling;
    for (let i=1;i<=2;i++) {add(page-i,true);add(page+i,false);}
    body.scrollTop=first.offsetTop-body.querySelector("[data-page]").offsetTop;
    body.onscroll=()=>{
      cancelAnimationFrame(frame);
      frame=requestAnimationFrame(()=>{
        if (entry!==token || !request.current() || !$("page-structure").hidden) return;
        const y=body.getBoundingClientRect().top+body.clientHeight*.45;
        const pages=[...body.querySelectorAll("img[data-page]")];
        const center=pages.find(el=>el.getBoundingClientRect().bottom>y) || pages.at(-1);
        const n=Number(center.dataset.page);
        if (data.cursor===n) return;
        data.cursor=n;
        remember(n);
        $("page-pos").textContent=n+" / "+total;
        $("page-sheet-meta").textContent="第 "+n+" / "+total+" 页";
        $("page-prev").disabled=n===1;
        $("page-next").disabled=n===total;
        $("page-structure-btn").disabled=n!==page || !state.pageStructBlocks.length;
        const left=Number(pages[0].dataset.page), right=Number(pages.at(-1).dataset.page);
        const top=center.offsetTop, oldScroll=body.scrollTop;
        for (let i=right+1;i<=n+2;i++) add(i,false);
        for (let i=left-1;i>=n-2;i--) add(i,true);
        for (const el of extras.keys()) if (Math.abs(Number(el.dataset.page)-n)>3) remove(el);
        body.scrollTop=oldScroll+center.offsetTop-top;
      });
    };
  }
  mode.onchange=()=>{
    zoom(1);
    if (!entry || !entry.request.current()) return;
    const {data,img,request,go,remember}=entry;
    if (data.cursor!==data.page) return go(data.cursor);
    clear();
    $("page-next").disabled=data.page===data.total;
    paint(data,img,request,go,remember);
  };
  sheet.addEventListener("keydown",e=>{
    if (e.target===mode || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key==="ArrowRight" || e.key==="ArrowLeft") {
      e.preventDefault();
      $(e.key==="ArrowRight"?"page-next":"page-prev").click();
    }
  });
  state.originalLayout={paint,clear,close(){dockAt(null);zoom(1);mode.value="fit";body.dataset.layout="fit";}};
}
