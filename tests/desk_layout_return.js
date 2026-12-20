// node tests/desk_browser.js --layout_return
const assert=require("node:assert/strict");
const {inspect}=require("./desk_position");
const books=["西岸候船室开放时段与航线调度情况跟踪记录.pdf","东岸短途客运时刻观察.pdf"];
const context="从老车站出发，先经过一段石阶，再沿着河堤走到客运码头。\n\n".repeat(48);
const passages=["西岸下午加开。","东岸九点启航。"];
const calls=[];
function answer(turn,order) {
  const hits=order.map((i,n)=>({id:"dock_"+n,doc_id:books[i],page:9,text:passages[i]}));
  const packet=require("./desk_record");
  const sources=hits.map(h=>packet.source(h));
  const content="两处码头的发船安排各有不同。"+hits.map(hit=>"["+hit.id+" p.9]").join(" ");
  return {role:"assistant",hits,content,meta:{evidence_v1:packet.record(turn,content,sources,[[content]])}};
}
let legacy=false;
const messages=[
  {role:"user",content:"东岸先写吗？"},answer("first",[1,0]),
  {role:"user",content:"西岸先写呢？"},answer("last",[0,1])
];

exports.label="Reading anchor and active turn";
exports.fixture=(url,req,res)=>{
  const route=url.pathname,doc=url.searchParams.get("doc_id"),index=books.indexOf(doc);
  const json=value=>{
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify(value));
    return true;
  };
  if (route.startsWith("/static/") || route==="/") return false;
  calls.push(route);
  if (route==="/library") return json({books:books.map(name=>({name,suffix:".pdf",size:6500}))});
  if (route==="/sessions") return json({sessions:[{session_id:"dock",messages:4,title:"停靠时间"}]});
  if (route==="/sessions/messages") return json({messages:legacy ? messages.map(({meta,...m})=>m) : messages,ok:true});
  if (route==="/book/text") {
    const text=context+passages[index]+"\n\n"+context;
    return json({ok:true,text,char_count:text.length});
  }
  if (route==="/book/locate") return json({ok:true,doc_id:doc,chunk_id:url.searchParams.get("chunk_id"),
    page:9,start:context.length,end:context.length+passages[index].length,
    char_count:context.length*2+passages[index].length+2,
    span_sha256:require("node:crypto").createHash("sha256").update(passages[index]).digest("hex")});
  return false;
};

function textPoint(selector,offset) {
  const body=document.querySelector(selector);
  body.scrollIntoView({block:"nearest"});
  const walk=document.createTreeWalker(body,NodeFilter.SHOW_TEXT);
  while(walk.nextNode()) {
    const node=walk.currentNode;
    if (node.length<=offset || node.parentElement.closest("button,a,summary")) continue;
    const range=document.createRange();
    range.setStart(node,offset);
    range.setEnd(node,offset+1);
    const r=range.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
    const hit=document.elementFromPoint(x,y);
    if (hit===node.parentElement && hit.closest(".body")===body) return {x,y};
  }
}

function current() {
  const q=s=>document.querySelector(s), rect=el=>el.getBoundingClientRect();
  const visible=(child,parent)=>{
    if (!child) return false;
    const a=rect(child), b=rect(parent);
    return a.width>0 && a.height>0 && a.top>=b.top-1 && a.bottom<=b.bottom+1;
  };
  const list=q("#sources-list"), active=q(".hit.active"), body=q("#evidence-body"), mark=q("#evidence-hit");
  return {
    count:document.querySelectorAll(".hit.active").length,active:active?.dataset.hitId,doc:active?.dataset.doc,
    rowVisible:visible(active?.querySelector("button"),list),marked:visible(mark,body),
    text:mark?.textContent,meta:q("#evidence-meta").textContent,sourceTop:list.scrollTop,top:body.scrollTop
  };
}

function placement() {
  const q=s=>document.querySelector(s),v=visualViewport;
  const a=q("#type-settings").getBoundingClientRect(), d=q("#reading-panel"), b=d.getBoundingClientRect();
  const panel=document.documentElement.dataset.panel;
  const fit=r=>r.width>0 && r.height>0 && r.left>=v.offsetLeft-1 && r.right<=v.offsetLeft+v.width+1 &&
    r.top>=v.offsetTop-1 && r.bottom<=v.offsetTop+v.height+1;
  const dy=Math.min(Math.abs(a.bottom-b.top),Math.abs(a.top-b.bottom));
  return {width:innerWidth,panel,scale:v.scale,button:a.width,left:b.left,dy,
    valid:["reader","all"].includes(panel) && d.open && d.contains(document.activeElement) &&
      fit(a) && fit(b) && b.left<=a.right && b.right>=a.left && (b.top>=a.bottom || b.bottom<=a.top) &&
      dy<=12 && d.scrollWidth<=d.clientWidth+1};
}

exports.check=async({js,load,click,size,drag,press,until,settle,send,shot,text,asks})=>{
  const issues=[];
  const check=(ok,label)=>{if (!ok) issues.push(label);};
  const read=()=>js("("+current+")()");
  const prefs=()=>js("localStorage.getItem('reading-desk-v1')");
  const total=()=>calls.filter(path=>path==="/book/locate").length;
  const row=n=>".assistant-turn:nth-child("+n+")";
  const fire=(type,pt,held)=>send("Input.dispatchMouseEvent",{type,...pt,button:"left",buttons:held?1:0,clickCount:1});
  const key=async selector=>{
    await js("document.querySelector("+JSON.stringify(selector)+").focus()");
    for (const type of ["keyDown","keyUp"]) await send("Input.dispatchKeyEvent",
      {type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,text:type==="keyDown"?"\r":""});
    await settle();
  };
  const plain=async (n,select=false)=>{
    const selector=row(n)+" .body";
    const pt=i=>js("("+textPoint+")("+JSON.stringify(selector)+","+i+")");
    const first=await pt(1), end=select?await pt(6):first;
    assert(first && end,"text hit");
    await js("window.clicked=null;document.addEventListener('click',e=>{window.clicked=e.target.closest('.body')===document.querySelector("+
      JSON.stringify(selector)+") && !e.target.closest('button,a,summary,.cite,.cite-invalid')},{capture:true,once:true})");
    await fire("mousePressed",first,true);
    if (select) await fire("mouseMoved",end,true);
    await fire("mouseReleased",end,false);
    await settle();
    assert(await js("window.clicked"),"plain text event target");
    if (select) assert((await js("getSelection().toString()")).length>=3);
  };
  const source=async (label,i,n)=>{
    const v=await read();
    console.log(label,JSON.stringify([v.active,v.rowVisible,v.marked,v.top,v.sourceTop]));
    check(v.count===1 && v.active==="dock_"+i && v.doc===books[n] && v.rowVisible,label+" source");
    // A PDF without a persisted source identity cannot be highlighted as verified.
    const correct=legacy ? !v.marked && !v.text && v.meta.includes("未能核实") :
      v.marked && v.text===passages[n];
    check(correct && v.meta.includes(books[n].slice(0,-4)),label+" evidence");
    return v;
  };
  const locate=async (turn,i,n)=>{
    const before=total();
    await click(row(turn)+" .cite[data-cite-id=dock_"+i+"]");
    if (legacy) await until("document.querySelector('#evidence-meta').textContent.includes('未能核实')");
    else await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(passages[n]));
    assert.equal(total(),before+1);
    return source("locate "+turn+"/"+i,i,n);
  };
  const aa=async label=>{
    await settle();
    await settle();
    const v=await js("("+placement+")()");
    console.log(label,JSON.stringify(v));
    check(v.valid,label+" anchor "+v.width);
  };
  const restored=async label=>{
    await press("Escape");
    await settle();
    check(await js("!document.querySelector('#reading-panel').open && document.activeElement.id==='type-settings' && document.activeElement.offsetWidth>0"),label+" focus");
  };
  const reload=async()=>{
    await load("layout_return",1440,900);
    await until("document.querySelectorAll('.cite').length===4 && document.querySelector('#reader-body').textContent.length>2000");
  };
  for (const mode of ["default","resized","compact","compact-resized"]) {
    legacy=mode==="default" || mode==="resized";
    await reload();
    if (mode.endsWith("resized")) {
      await drag("left",43);
      await drag("right",-83);
    }
    await js("document.querySelector('#reader-body').scrollTop=1120");
    await settle();
    const point=await js("("+inspect+")()"), saved=await prefs();
    const before=await locate(4,1,1), count=calls.length;
    await js("window.originHit=document.querySelector('.hit.active');window.originMark=document.querySelector('#evidence-hit')");
    await plain(4);
    const after=await source(mode+" ordinary text",1,1);
    check(before.top===after.top && before.sourceTop===after.sourceTop &&
      await js("window.originHit===document.querySelector('.hit.active') && window.originMark===document.querySelector('#evidence-hit')"),mode+" identity");
    await plain(4,true);
    await click("#problem");
    await text("待核对");
    await source(mode+" selection + draft",1,1);
    await size(320,700);
    const narrow=await source(mode+" narrow",1,1);
    await plain(4);
    const narrowAfter=await source(mode+" narrow text",1,1);
    if (legacy) check(narrow.sourceTop>0,mode+" legacy list scrolled");
    else check(await js("document.querySelector('#sources-list.compact .hit.active button').textContent==='2'"),mode+" active compact number");
    check(narrowAfter.sourceTop===narrow.sourceTop &&
      narrowAfter.top===narrow.top,mode+" list scroll");
    await shot(mode+"-source");
    await size(1440,900);
    await click("#close-proof");
    if (mode==="default") await click("#type-settings");
    else await key("#type-settings");
    await aa(mode+" open");
    if (mode.endsWith("resized")) {
      await size(1440,550);
      await js("document.querySelector('.pref-body').scrollTop=90");
      assert(await js("document.querySelector('.pref-body').scrollTop>0"));
      await aa(mode+" scroll");
    }
    for (const [w,h] of [[1023,768],[801,768],[390,844],[320,700]]) {
      await size(w,h);
      await aa(mode);
      if (w===801 || w===320) await shot(mode+"-aa"+w);
    }
    if (!mode.endsWith("resized")) await restored(mode);
    await size(1440,900);
    if (mode.endsWith("resized")) {
      await aa("wide again");
      await send("Emulation.setPageScaleFactor",{pageScaleFactor:1.3});
      await aa("zoom");
      await send("Emulation.setPageScaleFactor",{pageScaleFactor:1});
      await restored(mode);
    }
    assert.equal(await prefs(),saved);
    assert.equal(calls.length,count,"unexpected read");
    assert.equal(await js("document.querySelector('#problem').value"),"待核对");
    const back=await js("("+inspect+")()");
    check(point.line===back.line && Math.abs(point.top-back.top)<=2,mode+" reading point");
  }
  await locate(4,0,0);
  await locate(4,1,1);
  const count=calls.length;
  await plain(2);
  assert.equal(calls.length,count);
  assert(await js("!document.querySelector('#evidence-hit,.hit.active') && document.querySelector('.hit').dataset.doc==="+JSON.stringify(books[1])));
  await locate(2,1,0);
  await plain(2);
  await source("other turn",1,0);
  await locate(4,1,1);
  await click("#close-proof");
  await click("#type-settings");
  await size(390,844);
  await js("document.dispatchEvent(new CustomEvent('desk-go',{detail:'chat'}))");
  await settle();
  await settle();
  check(await js("!document.querySelector('#reading-panel').open && document.documentElement.dataset.panel==='chat' && document.activeElement!==document.body && document.activeElement.offsetWidth>0"),"leave reading");
  await size(1440,900);
  await key("#type-settings");
  await js("document.querySelector('#type-settings').style.visibility='hidden'");
  await settle();
  await settle();
  check(await js("!document.querySelector('#reading-panel').open && document.activeElement!==document.body && document.activeElement.offsetWidth>0 && getComputedStyle(document.activeElement).visibility==='visible'"),"hidden anchor fallback");
  await reload();
  await locate(4,1,1);
  await plain(4);
  await source("reloaded",1,1);
  assert.equal(asks.length,0);
  assert.deepEqual(issues,[]);
};
