// node tests/desk_browser.js --layout
const assert=require("node:assert/strict");
const {inspect}=require("./desk_position");
const books=["北岸春日观察记录与沿线小站特别调查（上册）：河流交通、道路和村落空间的变迁","南岸年鉴与航道观察"].map(n=>n+".pdf");
const quotes=["三月渡口开通。","三月南岸仍在修桥。"];
const hits=books.map((doc_id,i)=>({id:"sample_"+i,doc_id,page:7,text:quotes[i]}));
const packet=require("./desk_record");
const sources=hits.map(h=>packet.source(h));
const content="两岸的记录分属不同地点。[sample_0 p.7] [sample_1 p.7]";
const evidence=packet.record("river",content,sources,[[content]]);
const messages=[{role:"user",content:"三月能过河吗？"},{role:"assistant",content,hits,meta:{evidence_v1:evidence}}];
const context="早晨出发的人顺着河岸往前走，拐过小石桥，路两边的花开了。\n\n".repeat(60);
const visits=[];
exports.label="Workspace";
exports.fixture=(url,req,res)=>{
  const route=url.pathname,doc=url.searchParams.get("doc_id"),i=books.indexOf(doc);
  const json=body=>{
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify(body));
    return true;
  };
  if(require("./desk_assets").has(route)){
    res.writeHead(200,{"Content-Type":"text/javascript"});
    res.end(require("node:fs").readFileSync(route.slice(1)));
    return true;
  }
  if(route==="/library")return json({books:books.map(name=>({name,suffix:".pdf",size:7120}))});
  if(route==="/sessions")return json({sessions:[{session_id:"river",messages:2,title:"过河"}]});
  if(route==="/sessions/messages")return json({messages,ok:true});
  if(route==="/book/text"){
    const text=context+quotes[i]+"\n\n"+context;
    return json({ok:true,text,char_count:text.length});
  }
  if(route==="/book/locate"){
    assert.equal(url.searchParams.get("chunk_id"),hits[i].id);
    visits.push(i);
    return json({ok:true,doc_id:doc,chunk_id:hits[i].id,page:7,start:context.length,end:context.length+quotes[i].length,
      char_count:context.length*2+2+quotes[i].length,span_sha256:require("node:crypto").createHash("sha256").update(quotes[i]).digest("hex")});
  }
  return false;
};

function boxes(){
  const q=s=>document.querySelector(s), pair=el=>{
    const r=el.getBoundingClientRect();
    return [r.left,r.right,r.top,r.bottom];
  };
  const reader=q("#reader"), proof=q("#sources"), chat=q("#chat-panel");
  const panes=[q("#shelf"),reader,proof,chat].map(pair);
  const overlap=panes.some(([x,end,y,bottom],i)=>panes.slice(i+1).some(([l,r,t,b])=>
    Math.min(end,r)>Math.max(x,l)+1 && Math.min(bottom,b)>Math.max(y,t)+1));
  const overflow=["html",".workspace-main","#reader .bar","#reader-body","#assistant","#assistant .bar","#thread",
    "#sources",".proof-bar","#evidence-actions","#evidence-body","#chat-panel","#ask-form"]
    .filter(s=>q(s).scrollWidth>q(s).clientWidth+1);
  return {width:innerWidth,panes:panes.map(([x,end])=>[x,end]),overlap,overflow,
    inputHeight:q("#problem").offsetHeight,top:q("#reader-body").scrollTop,draft:q("#problem").value,search:q("#book-search").value};
}
function geometry(){
  const btn=document.querySelector("#type-settings"), dialog=document.querySelector("#reading-panel");
  const a=btn.getBoundingClientRect(), r=dialog.getBoundingClientRect();
  const gap=Math.min(Math.abs(a.bottom-r.top),Math.abs(a.top-r.bottom));
  return {width:innerWidth,button:[a.left,a.right,a.top,a.bottom],box:[r.left,r.right,r.top,r.bottom],
    anchored:gap<=12 && r.left<=a.right && r.right>=a.left && (r.top>=a.bottom || r.bottom<=a.top),
    inside:r.top>=0 && r.left>=0 && r.right<=innerWidth && r.bottom<=innerHeight && dialog.scrollWidth<=dialog.clientWidth+1,
    clean:!/(缺字.*系统补足|保存在此浏览器)/.test(dialog.innerText)};
}

exports.check=async ({js,click,load,size,drag,shot,press,until,settle,text,tab,send})=>{
  const issues=[];
  const check=(value,msg)=>{if(!value)issues.push(msg);};
  const read=async label=>{
    await settle();
    const data=await js("("+boxes+")()");
    console.log(label,JSON.stringify(data));
    check(!data.overlap && !data.overflow.length,label+" pane bounds");
    return data;
  };
  const anchor=async label=>{
    await settle();
    await settle();
    const m=await js("("+geometry+")()");
    console.log(label,JSON.stringify(m));
    check(m.inside && m.anchored,label+" anchor");
    check(m.clean,label+" copy");
    return m;
  };
  const open=async i=>{
    await click(".cite[data-cite-id='sample_"+i+"']");
    await until("document.querySelector('#evidence-hit')?.textContent==="+JSON.stringify(quotes[i]));
    await settle();
  };
  const visible=()=>js("!document.querySelector('#sources').hidden");
  const widths=()=>js("['#shelf','#reader','#assistant'].map(s=>document.querySelector(s).offsetWidth)");
  const focus=id=>js("document.querySelector('#"+id+"').focus({preventScroll:true})");
  await load("layout",1680,920);
  await click("#book-search");
  await text("北岸");
  await click("#problem");
  await text("草稿未发送");
  await drag("left",185);
  check((await widths())[0]>400,"wider shelf");
  await drag("left",-126);
  await drag("right",-246);
  check((await widths())[2]>520,"wider chat");
  await js(`(()=>{
    const b=document.querySelector('#type-settings'),measure=b.getBoundingClientRect.bind(b);
    window.readCount=0;
    b.getBoundingClientRect=()=>{window.readCount++;return measure()};
  })()`);
  await click("#type-settings");
  await anchor("after drag");
  await shot("aa");
  await size(1280,760);
  await anchor("resize");
  await js("document.querySelector('.pref-body').scrollTop=60;document.querySelector('#type-settings').style.transform='translateY(50vh)'");
  const flipped=await anchor("flip");
  check(flipped.box[3]<=flipped.button[2],"flipped above");
  await js(`(()=>{
    const b=document.querySelector('#type-settings'),bar=b.parentElement;
    b.style.transform='';
    bar.style.cssText="height:120px;flex-wrap:wrap;overflow:auto";
    b.style.marginLeft="70%";
  })()`);
  const wrap=await anchor("wrapped toolbar");
  await js(`(()=>{
    const bar=document.querySelector('#type-settings').parentElement;
    bar.style.height="72px";
    bar.scrollTop=bar.scrollHeight;
  })()`);
  const scrolled=await anchor("scrolled toolbar");
  assert(scrolled.button[2]<wrap.button[2]);
  await js(`(()=>{
    const b=document.querySelector('#type-settings');
    b.parentElement.style.cssText="";
    b.style.marginLeft="";
    b.style.transform="translateX("+ (3-b.getBoundingClientRect().left)+"px)";
  })()`);
  await anchor("left edge");
  await js("document.querySelector('#type-settings').style.transform=''");
  await press("Escape");
  const stopped=await js("window.readCount");
  await size(1440,900);
  assert.equal(await js("window.readCount"),stopped,"closed Aa still measuring");
  await drag("right",130);
  await click("#type-settings");
  await anchor("second drag");
  await press("Escape");
  await js("document.querySelector('#reader-body').scrollTop=1350");
  const initial=await read("before preview");
  const initialWidths=await widths();
  await focus("problem");
  await js("document.querySelector('.cite').focus()");
  await until("!document.querySelector('#cite-preview').hidden");
  assert.deepEqual(await widths(),initialWidths);
  assert.equal(visits.length,0);
  await open(0);
  const opened=await read("compare");
  check(opened.panes[2][1]>opened.panes[2][0],"proof width");
  check(initial.inputHeight>0 && opened.inputHeight===initial.inputHeight,"input height");
  await shot("compare");
  await click("#problem");
  check(await visible(),"composer interaction");
  if(!await visible())await open(0);
  await click(".assistant-turn .body");
  check(await visible(),"chat interaction");
  if(!await visible())await open(0);
  for (const id of ["relation-toggle","pin-proof","close-proof"]){
    check(await js("(()=>{const b=document.getElementById('"+id+"');return b.tabIndex===0 && b.getAttribute('aria-label') && !!b.querySelector('svg')})()"),id+" icon");
  }
  await press("Escape");
  const restored=await read("closed");
  check(Math.abs(restored.top-initial.top)<=2,"reader anchor");
  check(restored.draft==="草稿未发送" && restored.search==="北岸","draft and filter");
  check(JSON.stringify(await widths())===JSON.stringify(initialWidths),"original widths");
  assert.deepEqual(issues,[]);
  const snapshot=index=>js("("+inspect+")("+ (index??"") +")");
  const samePoint=async (start,label,exact=false)=>{
    await settle();
    const end=await snapshot(start.line);
    console.log(label,JSON.stringify([end.line,end.inset,end.top,end.progress]));
    assert(start.line!=null && end.line===start.line && Math.abs(start.inset-end.inset)<=2,label);
    assert.equal(end.progress,start.progress);
    if (exact) assert(Math.abs(start.top-end.top)<=2,label);
  };
  const keyToggle=async id=>{
    if (id) await focus(id);
    for(const type of ["keyDown","keyUp"]) await send("Input.dispatchKeyEvent",
      {type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,text:type==="keyDown"?"\r":""});
    await settle();
  };
  const onScreen=async id=>assert(await js(`(()=>{
    const b=document.getElementById('${id}'),r=b.getBoundingClientRect();
    return r.width>=24 && r.height>=24 && b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
  })()`),id);
  const hitVisible=async()=>assert(await js(`(()=>{
    const r=document.querySelector('#evidence-hit').getBoundingClientRect();
    const b=document.querySelector('#evidence-body').getBoundingClientRect();
    return r.top>=b.top-1 && r.bottom<=b.bottom+1 && r.height>0;
  })()`),"highlight occluded");
  const start=await snapshot();
  for (const [side,i] of [["left",0],["right",2]]) {
    await keyToggle("split-"+side);
    assert.equal((await widths())[i],0);
    assert.equal(await js("document.activeElement.id"),"toggle-"+side);
    await keyToggle();
    assert.equal(await js("document.activeElement.id"),"split-"+side);
    assert.deepEqual(await widths(),initialWidths);
    await drag(side,(i?1:-1)*(initialWidths[i]-20));
    assert.equal((await widths())[i],0);
    await click("#toggle-"+side);
    assert.deepEqual(await widths(),initialWidths);
    await samePoint(start,"restore "+side,true);
  }
  const settings=()=>js("localStorage.getItem('reading-desk-v1')");
  const saved=await settings();
  await open(0);
  await samePoint(start,"open");
  await click("#reader-body");
  await click("#evidence-hit");
  await click("#proof-more");await click("#add-paragraph");
  assert(await visible());
  await open(1);
  assert.equal(await js("document.querySelectorAll('#chosen-evidence button').length"),1);
  await hitVisible();
  const proofWidth=await js("document.querySelector('#sources').offsetWidth");
  await drag("right",-125);
  await read("resized comparison");
  assert.equal(await js("document.querySelector('#sources').offsetWidth"),proofWidth+125);
  await hitVisible();
  await samePoint(start,"moved proof divider");
  assert.equal(await settings(),saved);
  await keyToggle("maximize-chat");
  await read("full");
  assert.equal((await widths())[2],1440);
  await hitVisible();
  await keyToggle();
  await samePoint(start,"restore maximize");
  for (const id of ["relation-toggle","pin-proof","close-proof"]) {
    await onScreen(id);
    const position=await js("(()=>{const r=document.getElementById('"+id+"').getBoundingClientRect();return {x:r.x+10,y:r.y+10}})()");
    const tip=()=>js("(()=>{const b=document.getElementById('"+id+"');return getComputedStyle(b,'::after').content===JSON.stringify(b.getAttribute('aria-label'))})()");
    await send("Input.dispatchMouseEvent",{type:"mouseMoved",...position});
    assert(await tip(),"hover "+id);
    await send("Input.dispatchMouseEvent",{type:"mouseMoved",x:1,y:1});
    await press("ArrowRight");
    await focus(id);
    assert(await tip(),"focus "+id);
  }
  await keyToggle("relation-toggle");
  assert(await js("!document.querySelector('#relations').hidden && document.querySelector('#relation-toggle').ariaExpanded==='true'"));
  await keyToggle();
  await keyToggle("pin-proof");
  await press("Escape");
  await click("#reader .bar h2");
  assert(await visible());
  await keyToggle("close-proof");
  assert(!await visible());
  assert.deepEqual(await widths(),initialWidths);
  await samePoint(start,"restore pinned",true);
  await open(1);
  await drag("right",-172);
  await js("document.querySelector('#reader-body').scrollTop=2460");
  await settle();
  const moved=await snapshot();
  assert(moved.line>start.line);
  await press("Escape");
  await samePoint(moved,"manual scroll during comparison");
  await js("document.querySelector('#reader-body').scrollTop="+start.top);
  await samePoint(start,"revisit",true);
  assert.equal(await settings(),saved);
  await keyToggle("focus-mode");
  await read("focus");
  await press("Escape");
  await samePoint(start,"restore focus",true);
  await size(2048,1040);
  const wide=await widths();
  await focus("split-left");
  await press("End");
  await settle();
  const slim=await snapshot();
  console.log("wide window narrow reader",slim.outer,slim.content);
  check(slim.content>=265,"reader squeezed by viewport margins");
  await drag("left",wide[0]-(await widths())[0]);
  assert.deepEqual(await widths(),wide);
  await open(0);
  await read("wide");
  assert((await widths())[0]>0);
  await drag("left",-66);
  await drag("right",100);
  await read("wide reallocated");
  await shot("wide");
  await click("#reader .bar h2");
  assert.deepEqual(await widths(),wide);
  assert.equal(await settings(),saved);
  await open(1);
  const count=visits.length;
  for (const [w,h] of [[1024,768],[1023,768],[801,768],[320,700],[390,844],[1280,800]]) {
    await size(w,h);
    await read("compare "+w);
    await hitVisible();
    const currentSource=await js(`(()=>{
      const r=document.querySelector('.hit.active button').getBoundingClientRect();
      const list=document.querySelector('#sources-list').getBoundingClientRect();
      const body=document.querySelector('#evidence-body'), css=getComputedStyle(body);
      const lines=(body.clientHeight-parseFloat(css.paddingTop)-parseFloat(css.paddingBottom))/parseFloat(css.lineHeight);
      return {aligned:r.top>=list.top-1 && r.bottom<=list.bottom+1,lines};
    })()`);
    console.log("current source",w,currentSource);
    check(currentSource.aligned,"hidden selected source "+w);
    check(currentSource.lines>=3,"context height "+w);
    for (const id of ["relation-toggle","pin-proof","close-proof"]) await onScreen(id);
    if (w===320 || w===390) {
      await shot("mobile"+w);
      check(await js(`(()=>{
        const a=document.querySelector('.cite[data-cite-id=sample_1]').getBoundingClientRect();
        const b=document.querySelector('#thread').getBoundingClientRect();
        return a.top>=b.top-1 && a.bottom<=b.bottom+1;
      })()`),"citation no longer visible "+w);
    }
  }
  await size(320,700);
  await js("document.querySelector('#thread').scrollTop=0");
  await settle();
  await size(320,722);
  assert.equal(await js("document.querySelector('#thread').scrollTop"),0,"manual thread reading");
  await size(1280,800);
  assert.equal(visits.length,count);
  const current=await js("document.querySelector('#current-book-title').title");
  const own=books.indexOf(current);
  assert(own>=0);
  await open(1-own);
  assert(await js("document.querySelector('#sync-to-mid').disabled"));
  await open(own);
  await click("#sync-to-mid");
  await until("!!document.querySelector('#mid-hit')");
  assert.equal(await js("document.querySelector('#mid-hit').textContent"),quotes[own]);
  assert(!await visible());
  for (const [w,h] of [[390,844],[320,700]]) {
    await size(w,h);
    await tab("reader");
    await click("#type-settings");
    await anchor("phone "+w);
    await shot("type"+w);
    await press("Escape");
    const before=await snapshot();
    await tab("chat");
    await open(own);
    await click("#close-proof");
    assert(!await visible());
    await tab("reader");
    await samePoint(before,"phone return "+w,true);
  }
  await size(1440,900);
  const end=await read("end");
  assert.equal(end.draft,initial.draft);
  assert.equal(end.search,initial.search);
  await open(own);
  await click("#assistant [data-go=chat]");
  check(await visible() && await js("document.activeElement.id==='problem'"),"chat tab while reading proof");
  if (await visible()) await click("#close-proof");
  await size(2048,1040);
  await open(own);
  await keyToggle("split-left");
  check(await visible() && (await widths())[0]===0,"fold shelf within comparison");
  await click("#close-proof");
  check(await settings()===saved,"comparison overwrote preferences");
  if (!(await widths())[0]) await click("#toggle-left");
  await click("#toggle-right");
  const hidden=await settings();
  await size(390,844);
  await tab("chat");
  await open(own);
  await size(1280,800);
  check(await js("document.querySelector('#sources').offsetWidth>0"),"mobile to hidden desktop");
  if (await js("document.querySelector('#close-proof').offsetWidth>0")) await click("#close-proof");
  check(await settings()===hidden && (await widths())[2]===0,"hidden pane restored");
  assert.deepEqual(issues,[]);
};
