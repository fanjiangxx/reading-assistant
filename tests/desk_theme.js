const assert = require("node:assert/strict");
const explore = require("./desk_explore");

let practice=false;
function learningFixture(url,req,res) {
  const json=body=>{
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify(body));
    return true;
  };
  if (url.pathname==="/auth/me") return json({user:{id:17,username:"读者"}});
  if (url.pathname!=="/practice") return explore.fixture(url,req,res);
  assert.equal(req.headers["x-finrag-account"],encodeURIComponent("读者"));
  if (req.method==="GET") return json({active:null,due:null});
  assert.equal(req.method,"POST");
  let body="";
  req.on("data",chunk=>body+=chunk);
  req.on("end",()=>{
    const {sid,turn_id,source_id}=JSON.parse(body);
    assert(sid && turn_id && source_id);
    json({id:"p1",version:1,status:"answering",question:"一季的记录能说明全年变化吗？",
      source:{sid,turn_id,source_id,page:7,title:"流域观察",doc_id:"流域观察.pdf"},draft:"",assisted:false});
  });
  return true;
}

exports.label="Appearance";
exports.fixture=(url,req,res)=>{
  if (practice) return learningFixture(url,req,res);
  if (url.pathname==="/notes") {
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({notes:[]}));
    return true;
  }
  if (!url.pathname.startsWith("/settings/model")) return false;
  res.writeHead(404,{"Content-Type":"application/json"});
  res.end("{}");
  return true;
};

function contrast() {
  const ctx=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
  const rgb=color=>{
    ctx.fillStyle=color;
    ctx.fillRect(0,0,1,1);
    return Array.from(ctx.getImageData(0,0,1,1).data).slice(0,3);
  };
  const luminance=color=>rgb(color).reduce((sum,n,i)=>{
    const f=n/255;
    return sum+[.2126,.7152,.0722][i]*(f<=.04045?f/12.92:((f+.055)/1.055)**2.4);
  },0);
  const swatch=document.createElement("span");
  document.body.append(swatch);
  const ratio=(a,b)=>(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
  const readings=[];
  for (const [bg,fgs] of [["paper","ink muted mark err ok amber"],["sidebar","ink muted mark err"],
    ["card","ink muted mark err ok amber deep"],["glow","ink amber"],["mark-soft","ink mark deep muted"]]) {
    for(const fg of fgs.split(" ")) {
      swatch.style.cssText="background:var(--"+bg+");color:var(--"+fg+")";
      const css=getComputedStyle(swatch);
      readings.push([ratio(luminance(css.color),luminance(css.backgroundColor)),fg,bg]);
    }
  }
  swatch.remove();
  for (const [selector,container] of [[".cite",".cite"],["#evidence-hit","#evidence-hit"],
    ["#reader-body","#reader"],[".book-name","#shelf"],["#model-status","#settings"],["#reading-heading","#reading-panel"],
    [".practice-question","dialog.practice"],[".practice-writing",".practice-writing"],[".practice-caption","dialog.practice"],
    [".practice-main",".practice-main"],["#evidence-hit mark","#evidence-hit mark"]]) {
    const el=document.querySelector(selector);
    if (!el?.offsetHeight) continue;
    let bg=getComputedStyle(document.querySelector(container)).backgroundColor;
    if(selector==="#evidence-hit") {
      ctx.fillStyle=getComputedStyle(document.querySelector("#assistant")).backgroundColor;
      ctx.fillRect(0,0,1,1);
    }
    const base=luminance(bg);
    readings.push([ratio(luminance(getComputedStyle(el).color),base),selector,container]);
  }
  const selected=getComputedStyle(document.querySelector("#reader-body"),"::selection");
  readings.push([ratio(luminance(selected.color),luminance(selected.backgroundColor)),"selection","reader"]);
  return readings.sort((a,b)=>a[0]-b[0])[0];
}

exports.check=async({load,js,click,until,settle,press,shot,size,send,text,tab})=>{
  const pref="reading-desk-v1";
  const query=s=>"document.querySelector("+JSON.stringify(s)+")";
  const read=()=>js("JSON.parse(localStorage.getItem('"+pref+"'))");
  const seed=value=>js("localStorage.setItem('"+pref+"',"+JSON.stringify(JSON.stringify(value))+")");
  const checkColors=async label=>{
    const [value,fg,bg]=await js("("+contrast+")()");
    assert(value>=4.5,[label,value,fg,bg].join(" "));
    console.log("minimum contrast",label,value.toFixed(3),fg,bg);
  };
  const set=async(name,value)=>{
    const field=query("#reading-panel [name="+name+"]");
    await js("(()=>{const f="+field+";f.value="+JSON.stringify(value)+";f.dispatchEvent(new Event('input',{bubbles:true}))})()");
    await settle();
  };
  const open=async()=>{
    await click("#type-settings");
    assert(await js(query("#reading-panel")+".open && !"+query("#settings")+".open"),"Aa opens its own panel");
  };
  const close=async()=>{
    await press("Escape");
    await until("document.activeElement.id==='type-settings'");
  };
  const choose=name=>click("input[name=theme][value="+name+"]");
  const progress=()=>js("Number("+query("#progress")+".value)");
  const layout=()=>js("['#shelf','#reader','#assistant'].map(s=>document.querySelector(s).clientWidth)");
  const fit=async()=>assert(await js("['html','.masthead','#reader .bar','#reading-panel','.pref-body','#thread'].every(s=>{const e=document.querySelector(s);return e.scrollWidth<=e.clientWidth+1})"));
  await load("theme",1440,900);
  const columns=await layout();
  assert.deepEqual(columns,[264,804,372]);
  await shot("paper");
  await click("[data-shelf=notes]");
  await until("!!document.querySelector('#notes-list .empty')");
  const empty=await js("document.querySelector('#notes-list').textContent");
  assert.doesNotMatch(empty,/Tutor|勾选/);
  assert(!await js("document.querySelector('#save-note-btn')"));
  await click("[data-shelf=books]");
  await open();
  assert(await js("getComputedStyle(document.querySelector('#reader-body')).backgroundImage!=='none'"));
  assert(await js("getComputedStyle(document.querySelector('#shelf')).backgroundImage!=='none'"));
  await checkColors("paper");
  await shot("aa");
  assert(await js(query("#focus-mode")+".textContent.includes('专注')"));
  assert(await js(query("#reading-panel")+".contains(document.activeElement)"));
  await press("Tab");
  assert(await js("document.activeElement.matches(':focus-visible') && getComputedStyle(document.activeElement).outlineStyle!=='none'"));
  await choose("night");
  await checkColors("night");
  await click("#undo-prefs");
  assert.equal(await js("document.documentElement.dataset.theme"),"paper");
  await js("window.FontFace=class {load(){throw Error('missing')}}");
  await set("font","kai");
  await until("document.querySelector('#font-note').textContent.includes('系统替代字体')");
  await click("#undo-prefs");
  await close();
  await click("#open-settings");
  assert(await js(query("#settings")+".open && !"+query("#settings [name=size]")+" && !"+query("#reading-panel")+".open"));
  await press("Escape");
  await seed({left:286,right:396,size:20,line:2,font:"sans",theme:"white",obsolete:"no"});
  await load("theme",1440,900);
  await checkColors("white");
  assert.deepEqual(await layout(),[286,758,396]);
  assert(await js("document.documentElement.dataset.theme==='white' && getComputedStyle("+query("#reader-body")+").fontSize==='20px'"));
  await click("#problem");await text("先别发送这条草稿");
  await js(query("#reader-body")+".scrollTop=1600");
  await settle();
  const before=await progress();
  assert(before>0);
  await open();
  assert.equal(await js(query("[name=latin]")+".value"),"sans","keep legacy sans-serif Latin");
  await set("size",23);
  await set("line",2.2);
  await set("font","kai");
  await set("latin","sans");
  await until("!!document.querySelector('#font-note').textContent.trim()");
  await choose("night");
  await click("input[name=texture]");
  assert(await js("['#reader-body','#shelf'].every(s=>getComputedStyle(document.querySelector(s)).backgroundImage==='none')"));
  assert(await js("getComputedStyle(document.querySelector('#reader-body')).fontFamily.includes('KaiTi')"));
  await close();
  assert(Math.abs(await progress()-before)<=2);
  const current=await read();
  assert.equal(current.font,"kai");
  assert.equal(current.latin,"sans");
  assert.equal(current.size,23);
  assert.equal(current.line,2.2);
  assert.equal(current.texture,false);
  assert(!Object.hasOwn(current,"obsolete"));
  assert.equal(await js(query("#problem")+".value"),"先别发送这条草稿");
  await click("#focus-mode");
  assert.deepEqual(await layout(),[0,1440,0]);
  assert(Math.abs(await progress()-before)<=2);
  await press("Escape");
  assert.deepEqual(await layout(),[286,758,396]);
  await settle();
  assert(Math.abs(await progress()-before)<=2);
  await load("theme",1440,900);
  console.log("progress before focus and after reload",before,await progress());
  assert.equal(await js("document.documentElement.dataset.theme"),"night");
  assert.equal(await js("getComputedStyle("+query("#reader-body")+").fontSize"),"23px");
  assert(Math.abs(await progress()-before)<=2);
  await js(query("#reader-body")+".scrollTop=0");
  await shot("night");
  await click("#open-settings");
  await click("#model-tab");
  await until("document.querySelector('#model-status').dataset.kind==='error'");
  await checkColors("night error");
  await press("Escape");
  await click(".cite");
  await until("!!document.querySelector('#evidence-hit')");
  await checkColors("night evidence");
  assert(await js("getComputedStyle(document.querySelector('#page-sheet-img')).backgroundColor==='rgb(255, 255, 255)'"));
  await shot("cite");
  await press("Escape");
  await click("#maximize-chat");
  assert(await js(query("#assistant")+".clientWidth>innerWidth*.95"));
  await click("#maximize-chat");
  await open();
  await choose("custom");
  for (const color of ["#000001","#fffffd","#808080","#ff0000","#4474ff","#7eff01","#f7d9df"]) {
    await set("color",color);
    assert.equal((await read()).color,color);
    await checkColors(color);
  }
  await close();
  await load("theme",1280,800);
  assert.equal(await js("document.documentElement.dataset.theme"),"custom");
  assert.equal((await read()).color,"#f7d9df");
  await shot("custom");
  await open();
  await click("#reset-prefs");
  await close();
  assert.deepEqual(await layout(),[264,644,372]);
  assert.equal((await read()).theme,"paper");
  for (const [w,h] of [[390,844],[320,700],[320,440]]) {
    await size(w,h);
    await tab("reader");
    await open();
    await fit();
    const at=await js("(()=>{const r="+query("input[value=night]")+".getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()");
    await send("Emulation.setTouchEmulationEnabled",{enabled:true});
    await send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[at]});
    await send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    await until("document.documentElement.dataset.theme==='night'");
    await send("Emulation.setTouchEmulationEnabled",{enabled:false});
    await shot("aa"+w+"x"+h);
    await choose("paper");
    await close();
    await fit();
    await shot("reader"+w+"x"+h);
    await click("#focus-mode");
    assert(await js("!document.querySelector('.mobile-tabs').clientHeight"));
    await click("#focus-mode");
    assert(await js("!!document.querySelector('.mobile-tabs').clientHeight"));
  }
  practice=true;
  for(const [w,h,theme] of [[1280,800,"paper"],[1600,900,"white"],[1440,900,"night"],[390,844,"night"],[320,700,"paper"]]){
    await seed({theme});
    await load("theme",w,h);
    if (w<1024) await tab("chat");
    await until("!!document.querySelector('[data-practice=turn]')");
    await click("#maximize-chat");
    await click(".explore-turn");
    await until("!!document.querySelector('#evidence-hit mark') && !document.querySelector('[data-practice=start]').hidden");
    assert(await js("['#thread','#evidence-body','#sources','#evidence-actions'].every(s=>{const n=document.querySelector(s);return n.clientHeight>0 && n.scrollWidth<=n.clientWidth+1})"));
    assert(await js("document.querySelector('#assistant').classList.contains('full-chat')"));
    await checkColors(theme+" max "+w);
    await shot("compare"+w);
    await click("#proof-more");await click("[data-practice=start]");
    await until("!!document.querySelector('#practice-answer')");
    await checkColors(theme+" practice "+w);
    assert(await js("Array.from(document.querySelectorAll('dialog.practice,dialog.practice *')).every(n=>!n.clientWidth||n.scrollWidth<=n.clientWidth+1)"));
    await shot("practice"+w);
    await press("Escape");
    await until("!document.querySelector('dialog.practice').open");
    assert(await js("!!document.querySelector('#evidence-hit mark').offsetHeight"));
    await click("#close-proof");
    await click("#maximize-chat");
    assert(!await js("document.querySelector('#assistant').classList.contains('full-chat')"));
  }
  practice=false;
  await seed({theme:"custom",font:"bad",size:50,texture:"0",color:"url(bad)",latin:"bad"});
  await load("theme",1280,800);
  assert(await js("!document.documentElement.style.cssText.includes('bad') && getComputedStyle(document.querySelector('#reader-body')).fontSize==='18px'"));
  await open();
  await js("Storage.prototype.setItem=()=>{throw Error('blocked')}");
  await choose("night");
  assert(await js("document.querySelector('#pref-status').textContent.includes('仅本次') && document.documentElement.dataset.theme==='night'"));
  console.log("legacy, keyboard, focus, restore, custom, account settings, touch and narrow widths verified");
};
