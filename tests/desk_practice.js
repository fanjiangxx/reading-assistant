// Run from the project root. Only the practice transport is scripted here.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const {start} = require("./desk_chrome");
const explore = require("./desk_explore");
const entry = require("./desk_practice_entry");
const question = "春季的记录能说明全年通行的情况吗？";
const quote = "春季记录了 36 次通行。";
const text = "样点设在北岸。" + quote + "观测期为三个月。";
const answer = "我认为这是全年通行的总次数。";
const source = {sid:"one",turn_id:"turn-1",source_id:"s0",doc_id:"流域观察.pdf",title:"流域观察",page:7};
const card = {id:"a1",status:"answering",version:1,question,source,hint:null,draft:"",assisted:false,
  answer:null,feedback:null,due_at:null,timezone:"Asia/Shanghai",rating:null,retry:false,disputed:false};
const feedback = {kind:"conflict",quote,message:"核对一下「全年」与原文的观测时间。"};
const checked = {...card,status:"feedback",version:2,answer,source:{...source,text:quote},feedback};
const active = (row=card)=>({id:row.id,status:row.status,version:row.version,due_at:row.due_at});
let overview = {active:null,due:null}, account="测试甲";
const requests=[], pending=[], errors=[];
function expect(action,data,code=200,headers={}) {
  pending.push({action,data,code,headers});
}
const server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,"http://127.0.0.1");
  const path=url.pathname;
  const json=(body,code=200,headers={})=>{
    res.writeHead(code,{"Content-Type":"application/json","Cache-Control":"no-store",...headers});
    res.end(JSON.stringify(body));
  };
  if(entry.respond(req,res,path,json))return;
  if(path==="/" || require("./desk_assets").has(path) || /^\/static\/(?:js\/|css\/)?[\w.-]+\.(css|js)$/.test(path)) {
    const file=path==="/"?"static/index.html":path.slice(1);
    if(!fs.existsSync(file)) return json({},404);
    res.writeHead(200,{"Content-Type":({"html":"text/html",css:"text/css",js:"text/javascript"})[file.split(".").pop()]});
    return res.end(fs.readFileSync(file));
  }
  if(path==="/favicon.ico")return res.writeHead(204).end();
  if(path==="/auth/me" || path==="/auth/login")return json({user:{username:account,id:account==="测试甲"?1:2}});
  if(path==="/notes")return json({notes:[]});
  if(path==="/book/pages")return json({pages:9});
  if(path.startsWith("/practice")) {
    let raw="";
    for await (const part of req)raw+=part;
    const body=raw?JSON.parse(raw):null;
    const action=body?.action || (body?"start":path==="/practice"?"overview":"detail");
    requests.push({action,body,path,account});
    if(req.headers["x-finrag-account"]!==encodeURIComponent(account) || url.search ||
       (body && (req.method!=="POST" || req.headers["content-type"]!=="application/json" || !body.event_id)) ||
       (!body && req.method!=="GET")) errors.push("bad request "+action);
    if(action==="overview")return json(overview);
    const reply=pending.shift();
    if(reply?.action!==action || path!==(action==="start"?"/practice":"/practice/a1")) {
      errors.push("expected "+reply?.action+", got "+action);
      return json({},500);
    }
    return json(await reply.data,reply.code,reply.headers);
  }
  if(["/library","/sessions","/sessions/messages","/book/text","/book/locate"].includes(path)
      && explore.fixture(url,req,res)) return;
  errors.push(path);
  json({},404);
});

async function check(origin) {
  const {send,close,navigate}=await start(origin,errors);
  const js=async expression=>{
    const out=await send("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true});
    if(out.exceptionDetails) throw Error(out.exceptionDetails.exception?.description || expression);
    return out.result.value;
  };
  const settle=()=>js("new Promise(r=>requestAnimationFrame(()=>r(true)))");
  async function until(condition) {
    const start=Date.now();
    while(!await js(condition)) {
      if(Date.now()-start>4500) throw Error(condition+" "+JSON.stringify(errors)+" "+await js("document.querySelector('dialog.practice')?.innerText"));
      await settle();
    }
    await settle();
  }
  const element=key=>"document.querySelector('[data-practice="+key+"]')";
  const shown=key=>until(element(key)+(["start","turn"].includes(key) ? "?.hidden===false" : "?.getClientRects().length"));
  const done=()=>until("!document.querySelector('dialog.practice[open]')");
  async function click(key) {
    if(key==="start" && !await js("document.querySelector('#proof-extras')?.matches(':popover-open')")) await click("#proof-more");
    const query=/^[.#]/.test(key)? "document.querySelector('"+key+"')":element(key);
    await until(query+"?.getClientRects().length && !"+query+".disabled");
    const at=await js("(()=>{const e="+query+";e.scrollIntoView({block:'nearest'});const b=e.getBoundingClientRect();return {x:b.left+b.width/2,y:b.top+b.height/2}})()");
    assert(at.y>0 && at.x>0,key);
    for(const type of ["mousePressed","mouseReleased"]) await send("Input.dispatchMouseEvent",
      {type,...at,button:"left",clickCount:1});
    await settle();
  }
  const press=async (key,code)=>{
    for(const type of ["keyDown","keyUp"])await send("Input.dispatchKeyEvent",
      {key,code:key,type,windowsVirtualKeyCode:code,text:key==="Enter" && type==="keyDown"?"\r":""});
    await settle();
  };
  async function shot(name) {
    if(process.argv.includes("--shots"))console.log("image:"+name+":"+(await send("Page.captureScreenshot",{format:"jpeg",quality:84})).data);
  }
  const size=(width,height)=>send("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:false});
  async function load() {
    const count=requests.length;
    await navigate(origin+"/");
    await until("document.querySelector('.explore-turn') && document.querySelector('#current-user').textContent");
    await until("document.querySelectorAll('dialog.practice').length===1");
    await until("Array.from(document.styleSheets).some(s=>s.href?.endsWith('/static/css/practice.css'))");
    await shown("turn");
    assert.equal(requests.slice(count).filter(r=>r.action==="overview").length,1);
    assert(!await js("document.querySelector('dialog.practice').open"));
  }
  const body=()=>js("document.querySelector('dialog.practice').innerText");
  const type=async value=>{
    await click("answer");
    await send("Input.insertText",{text:value});
    await settle();
  };
  const noOverflow=async()=>{
    const bad=await js("Array.from(document.querySelectorAll('dialog.practice,dialog.practice *,#evidence-actions,.proof-tools')).filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+1).map(e=>e.className||e.tagName)");
    assert.deepEqual(bad,[]);
  };
  const reading=async()=>{
    await click(".explore-turn");
    await shown("start");
    await until("!"+element("start")+".disabled");
  };
  try {
    await size(1280,800);
    expect("start",{},503);
    await entry.check({origin,send,navigate,js,until,click,requests,shown,load,done,press,shot,size,expect,card});
    await load();
    assert(!await js(element("resume")+".getClientRects().length"));
    await reading();
    const scroll=await js("document.querySelector('#reader-body').scrollTop=186");
    await js("(()=>{const el=document.querySelector('#evidence-hit'),r=document.createRange();r.selectNodeContents(el);"+
      "const s=document.getSelection();s.removeAllRanges();s.addRange(r);s.collapse(el,0);"+
      "for(let i=0;i<7;i++)s.modify('move','forward','character');"+
      "for(let i=0;i<"+quote.length+";i++)s.modify('extend','forward','character');})()");
    assert.equal(await js("getSelection().toString()"),quote);
    expect("start",card);
    await click("start");
    await shown("answer");
    const first=requests.at(-1).body;
    assert.equal(first.quote,quote);
    assert.deepEqual(Object.keys(first).sort(),["event_id","quote","sid","source_id","timezone","turn_id"]);
    assert.equal(first.sid,"one");assert.equal(first.turn_id,"turn-1");assert.equal(first.source_id,"s0");
    assert(first.timezone);
    assert.equal(await js(element("answer")+".value"),"");
    assert(await js(element("submit")+".disabled"));
    assert((await body()).includes(question));
    assert(!(await body()).includes(quote));
    assert(!await js("!!document.querySelector('.practice-focus')"));
    await press("Tab",9);
    assert.equal(await js("document.activeElement.dataset.practice"),"answer");
    const hover=await js("(()=>{const b="+element("submit")+".getBoundingClientRect();return {x:b.x+15,y:b.y+15}})()");
    await send("Input.dispatchMouseEvent",{type:"mouseMoved",...hover});
    await settle();
    assert(await js("(()=>{const s=getComputedStyle("+element("submit")+");return s.color!==s.backgroundColor})()"),
      "disabled action turns invisible on hover");
    await noOverflow(); await shot("question");
    await type(answer);
    await js("getSelection().removeAllRanges()");
    const saved={...card,version:2,draft:answer};
    expect("draft",saved);
    await press("Escape",27);await done();
    assert.equal(await js("document.activeElement.id"),"proof-more");
    assert.equal(await js(element("start")+".textContent"),"试着讲一遍");
    assert.equal(await js("document.querySelector('#reader-body').scrollTop"),scroll);
    assert.equal(requests.at(-1).body.draft,answer);
    overview={active:active(saved),due:null};
    await load();
    expect("detail",saved);
    await click("resume");await shown("answer");
    assert.equal(await js(element("answer")+".value"),answer);
    const hinted={...saved,version:3,assisted:true,hint:"注意时间范围。"};
    expect("hint",hinted);
    await click("hint");await until("document.querySelector('dialog.practice').innerText.includes('注意时间范围')");
    assert(!(await body()).includes(quote));
    expect("reveal",{...hinted,version:4,source:checked.source});
    await click("reveal");await until("document.querySelector('dialog.practice').innerText.includes('春季记录了')");
    assert(!(await body()).includes("样点设在北岸"));
    const helpCount=requests.length;
    assert(await js("!!document.querySelector('[data-practice=fold]')"),"reader cannot close assistance");
    await click("fold");
    assert(!(await body()).includes(quote));
    assert(!(await body()).includes("注意时间范围"));
    await click("fold");
    assert((await body()).includes(quote));
    assert.equal(requests.length,helpCount);
    assert.equal(await js(element("answer")+".value"),answer);
    let release;
    expect("submit",new Promise(r=>{release=r}));
    await click("submit");
    await js(element("submit")+"?.click()");
    assert.equal(requests.filter(r=>r.action==="submit").length,1);
    assert.equal(requests.at(-1).body.version,4);
    assert.equal(requests.at(-1).body.answer,answer);
    release({...checked,version:5,assisted:true});
    await shown("dispute");
    assert.equal(await js("document.querySelector('dialog.practice mark').textContent"),quote);
    assert((await body()).includes(answer));assert((await body()).includes(feedback.message));
    await shot("feedback");
    expect("dispute",{...checked,version:6,disputed:true,feedback:{kind:"self_check"}});
    await click("dispute");await until("!document.querySelector('dialog.practice mark')");
    assert(!(await body()).includes(feedback.message));
    assert.equal(await js("document.querySelector('.practice-focus h3').innerText"),"自己核对");
    expect("retry",{...card,retry:true,version:7});
    await click("retry");await shown("answer");
    assert(!(await body()).includes(quote));assert.equal(await js(element("answer")+".value"),"");
    await type("再试的讲解");
    expect("submit",{...checked,answer:"再试的讲解",retry:true,version:8});
    await click("submit");await shown("Good");
    assert(!await js("document.querySelector('dialog.practice mark')!==null"));
    assert(!(await body()).includes(feedback.message));
    assert.equal(await js("document.querySelector('.practice-focus h3').innerText"),"自己核对");
    const scheduled={...card,status:"scheduled",version:9,due_at:new Date(Date.now()+86400000).toISOString()};
    expect("rate",scheduled);
    await click("Good");await click("rate");await shown("finish");
    assert.equal(requests.at(-1).body.rating,"Good");
    assert((await body()).includes("明天"));
    await click("finish");await done();
    assert(!await js(element("resume")+".getClientRects().length"));
    console.log("Selection, draft, reload, hint, reveal, dispute, retry and self-rating passed");
    overview={active:null,due:active({...scheduled,due_at:"2026-01-01T00:00:00Z"})};
    await load();
    expect("detail",{...scheduled,due_at:overview.due.due_at});
    expect("review",{...card,version:10});
    await click("resume");await shown("answer");
    await click("skip");await done();
    assert(!await js(element("resume")+".getClientRects().length"));
    assert(!requests.some(r=>r.action==="skip"));
    assert(await js("document.activeElement.matches('#book-search,#reader-body')"),"lost reading focus after skip");
    overview={active:active(),due:null};
    await load();
    await size(320,620);
    await click(".mobile-tabs [data-go=library]");
    await js("(()=>{const theme=document.querySelector('#reading-panel [name=theme]');"+
      "theme.value='night';theme.dispatchEvent(new Event('input',{bubbles:true}))})()");
    await until("document.documentElement.dataset.theme==='night'");
    expect("detail",{...card,self_check_only:true,answer,source:{...source,text},hint:"未申请的提示"});
    await click("resume");await shown("answer");
    assert.equal(await js(element("answer")+".value"),"");
    assert(!(await body()).includes("未申请的提示"));
    assert(!(await body()).includes(quote));
    await noOverflow();await shot("phone");
    await type(answer);
    expect("submit",{},503);
    await click("submit");await shown("resend");
    assert.equal(await js(element("answer")+".value"),answer);
    const failed=requests.at(-1).body;
    expect("submit",{...checked,source:{...source,text},feedback:{...feedback,quote:"不在正文内"}});
    await click("resend");await shown("Good");
    assert.deepEqual(requests.at(-1).body,failed);
    assert(!(await body()).includes(feedback.message));
    assert(!await js("!!document.querySelector('dialog.practice mark')"));
    assert.equal(await js("document.querySelector('.practice-focus h3').innerText"),"自己核对");
    await noOverflow();await shot("self");
    expect("rate",{detail:"unsafe-internal"},409);
    expect("detail",scheduled);
    await click("Again");await click("rate");await shown("finish");
    assert(!(await body()).includes("unsafe-internal"));
    await click("finish");await done();
    assert(await js("document.activeElement.matches('#book-search')"),"return focus to the visible mobile shelf");
    console.log("Due return, skip, 320px night, missing support, 503 idempotency and 409 refresh passed");
    overview={active:active(checked),due:null};
    await size(1280,800);await load();await size(320,620);
    await click(".mobile-tabs [data-go=library]");
    const reported="有人说「这是全年数据」。我不同意，这是春季的记录。";
    const prompts=[];
    const suggestions=[
      {kind:"aligned",quote,message:"请核对讲解「"+reported+"」与原句的条件和结论一致吗？"},
      {kind:"omission",quote,message:"对照这句原文，看看讲解里是否还缺少一个条件。"}
    ];
    for(const note of [
      {kind:"aligned",quote:"样点设在北岸。",message:"你说的「这是全年数据」与这句原文相符。可以再核对一下适用范围。"},
      {kind:"conflict",quote,message:"你说「这是全年数据」。这处说法和下面的原文有出入，请对照引句修正这一点。"},
      ...suggestions
    ]) {
      expect("detail",{...checked,answer:reported,source:{...source,text},feedback:note});
      await click("resume");await shown("dispute");
      assert.equal(await js("document.querySelector('.practice-written').innerText"),reported);
      assert.equal(await js("document.querySelector('.practice-passage').innerText"),text);
      assert.equal(await js("document.querySelector('.practice-passage mark').innerText"),note.quote);
      assert(!await js("!!document.querySelector('.practice-written mark')"));
      if(suggestions.includes(note))assert((await body()).includes(note.message));
      await noOverflow();
      await press("Tab",9);
      if(note.kind==="conflict")await shot("context");
      prompts.push(await js("({title:document.querySelector('.practice-focus h3').innerText,"+
        "tip:document.querySelector('.practice-observation').innerText,focus:document.activeElement.className})"));
      await click("locate");
      assert(await js("document.activeElement.matches('.practice-passage mark')"));
      await press("Escape",27);await done();
    }
    console.log("320px comparison",JSON.stringify(prompts));
    for(const {title,tip,focus} of prompts) {
      assert.match(title,/模型/);
      assert.doesNotMatch(tip,/你说|与这句原文相符|请对照引句修正这一点/);
      assert.equal(focus,"practice-written");
    }
    overview={active:active(),due:null};
    await size(1280,800);
    await load();
    expect("detail",card);await click("resume");await shown("answer");
    await type("第一段");
    expect("draft",new Promise(r=>{release=r}));
    await js("window.dispatchEvent(new Event('pagehide'))");
    await settle();
    assert.equal(requests.at(-1).body.draft,"第一段");
    await type("和第二段");
    await click("back");
    assert(await js("document.querySelector('dialog.practice').open"),"exit must finish saving the last edit");
    expect("draft",{...card,version:3,draft:"第一段和第二段"});
    release({...card,version:2,draft:"第一段"});
    await done();
    assert.equal(requests.at(-1).body.version,2);
    assert.equal(requests.at(-1).body.draft,"第一段和第二段");
    console.log("Saving during edits before returning passed");
    overview={active:active({...card,version:7}),due:null};
    await load();
    const stale={detail:"资料有更新，请从最新回答重新练习。"};
    const initial=requests.length;
    expect("detail",stale,409);
    await click("resume");await shown("abandon");
    assert((await body()).includes("无法核对原文"));
    assert(!(await body()).includes(question));
    await click("back");await done();await shown("resume");
    assert.deepEqual(requests.slice(initial).map(r=>r.action),["detail"]);
    expect("detail",{...card,version:7});
    await click("resume");await shown("answer");
    const unsaved="我刚才写下的解释，尚未保存。";
    await type(unsaved);
    expect("draft",{},503);
    await click("back");await shown("keep");await click("keep");await done();
    const startStale=requests.length;
    expect("detail",stale,409);
    await click("resume");await shown("abandon");
    assert((await body()).includes(unsaved),"stale source lost this account's unsaved draft");
    await shot("stale");
    await click("abandon");await shown("confirm");await click("cancel");
    assert((await body()).includes(unsaved));
    await click("back");await done();await shown("resume");
    expect("detail",stale,409);
    await click("resume");await shown("abandon");await click("abandon");
    assert.deepEqual(requests.slice(startStale).map(r=>r.action),["detail","detail"]);
    expect("abandon",{id:card.id,version:8,status:"abandoned",due_at:null});
    await click("confirm");await done();
    assert.deepEqual(requests.slice(startStale).map(r=>r.action),["detail","detail","abandon"]);
    const abandoned=requests.at(-1);
    assert.equal(abandoned.body.version,7);
    assert.equal(abandoned.path,"/practice/a1");
    assert.deepEqual(Object.keys(abandoned.body).sort(),["action","event_id","version"]);
    assert(!await js(element("resume")+".getClientRects().length"));
    console.log("Stale active v7: return, preserve draft, cancel and confirm once with summary id/version passed");
    await reading();
    await js("(()=>{const el=document.querySelector('#evidence-hit'),r=document.createRange();r.selectNodeContents(el);"+
      "const s=document.getSelection();s.removeAllRanges();s.addRange(r);s.collapse(el,0);"+
      "for(let i=0;i<6;i++)s.modify('move','forward','character');s.modify('extend','forward','character')})()");
    await until(element("start")+".textContent==='练这句话'");
    const before=requests.length;
    await click("start");await shown("whole");
    assert.equal(requests.length,before);
    await press("Escape",27);await done();
    await js("getSelection().removeAllRanges()");
    await until(element("start")+".textContent==='试着讲一遍'");
    expect("start",new Promise(r=>{release=r}));
    await click("start");await shown("back");
    assert(!("quote" in requests.at(-1).body));
    await click("back");await done();
    release(card);await settle();await settle();
    assert(!await js("document.querySelector('dialog.practice').open"));
    await load();expect("detail",card);await click("resume");await shown("answer");
    await type(answer);
    expect("submit",{},401);
    await click("submit");await until("document.querySelector('#auth-gate.open')");
    await done();
    account="测试乙";overview={active:null,due:null};
    await js("document.querySelector('#auth-user').value='测试乙';document.querySelector('#auth-pass').value='synthetic';document.querySelector('#auth-form').requestSubmit()");
    await until("document.querySelector('#current-user').textContent==='测试乙' && !!document.querySelector('.explore-turn')");
    await reading();
    assert(!(await body()).includes(answer));
    expect("start",{},409,{"X-FinRAG-Account-Changed":"1"});
    await click("start");await until("document.querySelector('#auth-gate.open')");await done();
    assert(!(await js("document.querySelector('dialog.practice').textContent")).includes(question));
    const local=await js("JSON.stringify([localStorage,sessionStorage])");
    for(const secret of ["测试甲","测试乙",answer,quote,question])assert(!local.includes(secret));
    assert.deepEqual(pending,[]);assert.deepEqual(errors,[]);
    console.log("Stale sources, abandonment, cancellation, late replies, 401, two accounts and 409 identity passed");
    console.log("Unexpected requests and browser errors: 0");
  } finally {await close();}
}

const watchdog=setTimeout(()=>process.exit(2),60000);
server.listen(0,"127.0.0.1",()=>{
  check("http://127.0.0.1:"+server.address().port).catch(e=>{console.error(e);process.exitCode=1;})
    .finally(()=>{clearTimeout(watchdog);server.close();server.closeAllConnections();});
});
