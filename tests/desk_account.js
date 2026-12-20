// node tests/desk_browser.js --account — two tabs, one disposable login.
const assert = require("node:assert/strict");
const {randomUUID} = require("node:crypto");

exports.label="Account";
const name="读者 甲+%";
const config={source:"custom",base_url:"https://one.example.test/v1",has_key:true,
  model:"old",allowed_base_urls:["https://one.example.test/v1"],persistence:"session",scopes:["ask","tutor"]};
const defaults={...config,source:"default",model:"restored"};
let user=name,waitFor,release,current=config,conflict,failRead,stream;
const calls=[], missing=[];
const stopPath="/sessions/stop";

let emptyHistory=false;
exports.fixture=(url,req,res,messages)=>{
  const path=url.pathname;
  if (path==="/" || path==="/favicon.ico" || path.startsWith("/static/")) return false;
  const header=req.headers["x-finrag-account"];
  const matches=header===encodeURIComponent(user);
  const json=(obj,code=200)=>{
    res.writeHead(code,{"Content-Type":"application/json","Cache-Control":"no-store"});
    res.end(JSON.stringify(obj));
  };
  const send=(obj,code)=>{
    if(path===waitFor) {
      waitFor=null;
      release=()=>json(obj,code);
    } else json(obj,code);
  };
  if (path==="/auth/me") {
    if (user) send({user:{username:user}});
    else json({},401);
    return true;
  }
  if (path==="/auth/login") {
    assert(!header);
    req.resume();
    user="读者乙";
    json({user:{username:user}});
    return true;
  }
  if (!header) missing.push(path);
  const changed=!!header && !matches;
  const record={path,method:req.method,changed,rid:url.searchParams.get("rid"),sid:url.searchParams.get("session_id")};
  calls.push(record);
  if(changed) {
    req.resume();
    res.setHeader("X-FinRAG-Account-Changed","1");
    json({},409);
    return true;
  }
  if(path==="/auth/logout") {
    user="";
    json({});
    return true;
  }
  if(path==="/settings/model") {
    req.resume();
    if (req.method==="GET") {
      if (failRead) json({},503);
      else send(current);
    } else if(conflict) {
      current=defaults;
      failRead=conflict==="failed";
      json({},409);
    } else json({...config,model:"new"});
    return true;
  }
  if(path==="/sessions/messages" && path===waitFor) {
    send({messages:emptyHistory?[]:messages.slice()});
    return true;
  }
  if (path==="/ask" || path==="/tutor") {
    stream=res;
    res.writeHead(200,{"Content-Type":"text/event-stream; charset=utf-8"});
    const data=Buffer.from(': heartbeat\r\nevent: token\r\ndata: 上半句\r\n\r\nevent: token\ndata: 下半句\n\n');
    const i=data.indexOf("上")+1;
    res.write(data.subarray(0,i));
    setTimeout(()=>res.write(data.subarray(i)),25);
    return true;
  }
  if (path===stopPath) {
    assert.equal(req.method,"POST");
    json({ok:true,status:"stopped"});
    stream?.end();
    return true;
  }
  if(path==="/book/page") {
    res.writeHead(200,{"Content-Type":"image/svg+xml","X-Document-Version":"a".repeat(64)});
    res.end('<svg xmlns="http://www.w3.org/2000/svg" width="3" height="3"/>');
    return true;
  }
  if(path==="/book/structure" || path==="/upload") {
    req.resume();
    json({ok:false});
    return true;
  }
  return false;
};

async function eventually(test,label) {
  const start=Date.now();
  while(!test()){
    if(Date.now()-start>3500) throw Error(label);
    await new Promise(r=>setTimeout(r,20));
  }
}

async function secondTab({send,origin}) {
  const {targetId}=await send("Target.createTarget",{url:origin+"/",background:true});
  const {sessionId}=await send("Target.attachToTarget",{targetId,flatten:true});
  await send("Runtime.enable",{},sessionId);
  await send("Network.enable",{},sessionId);
  const evalTab=async expression=>{
    const {result,exceptionDetails}=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},sessionId);
    if(exceptionDetails) throw Error("second tab interaction failed");
    return result.value;
  };
  const ready=async (selector,label)=>{
    const start=Date.now();
    while(Date.now()-start<3500) {
      try {
        if(await evalTab("!!document.querySelector("+JSON.stringify(selector)+")")) return;
      } catch(error) {
        if(!/context/i.test(error.message)) throw error;
      }
      await new Promise(r=>setTimeout(r,25));
    }
    throw Error(label+" "+calls.map(r=>r.path).join(" "));
  };
  await ready(".cite","second tab opening");
  return async ()=>{
    await evalTab("document.querySelector('#logout-btn').click()");
    await eventually(()=>!user,"second tab did not log out");
    await ready("#auth-gate.open","second tab logout");
    await evalTab(`document.querySelector('#auth-user').value="读者乙";
      document.querySelector('#auth-pass').value=crypto.randomUUID();
      document.querySelector('#auth-form').requestSubmit()`);
    await eventually(()=>user==="读者乙","second tab did not log in");
    await ready("#current-user:not(:empty)","second tab login");
    assert(await evalTab("document.querySelector('#current-user').textContent==='读者乙'"));
    await send("Target.closeTarget",{targetId});
    await send("Page.bringToFront");
  };
}

exports.check=async ctx=>{
  const {load,click,js,text,until,settle,navigate,origin,press}=ctx;
  const launch=async ()=>{
    user=name;
    waitFor=release=failRead=conflict=stream=null;
    current=config;
    calls.length=0;
    await load("account",1280,800);
  };
  const compose=async ()=>{
    await click("#problem");
    await text("待发送的提问");
  };
  const editor=async ()=>{
    await click("#open-settings");
    await click("#model-tab");
    await until("!document.querySelector('#model-editor').hidden");
    await click("#model-name");
    await js("document.querySelector('#model-name').select()");
    await text("new");
    await click("#model-key");
    await text(randomUUID());
  };
  const count=p=>calls.filter(r=>r.path===p);
  const ignored=async ()=>{
    await until("!!document.querySelector('#auth-gate.open') && !document.querySelector('#settings').open");
    assert(await js("['problem','model-key','model-name','model-address','auth-pass'].every(id=>!document.getElementById(id).value)"));
    assert(await js("document.querySelector('#auth-gate').textContent.includes('重新进入')"));
    console.log("blocked routes",calls.filter(r=>r.changed).map(r=>r.path));
    assert.equal(calls.filter(r=>r.changed).length,1);
    assert.equal(calls.filter(r=>r.path==='/ask'||r.path==='/tutor').filter(r=>!r.changed).length,0);
    const total=calls.length;
    await js("fetch('/library').catch(()=>null)");
    assert.equal(calls.length,total);
  };
  async function switched(when,empty=false) {
    emptyHistory=empty;
    await launch();
    const switchUser=await secondTab(ctx);
    await compose();
    if (when==="history") {
      await js("getSelection().selectAllChildren(document.querySelector('#reader-body .opening'))");
      await until("!document.querySelector('#ask-from-selection').disabled");
      await click("#ask-from-selection");
      assert(await js("!!document.querySelector('#passage-chip.on')"));
    }
    if (when==="save") await editor();
    if (when==="save" || when==="ask" || when==="tutor") {
      waitFor=when==="save"?"/auth/me":"/sessions/messages";
      if(when==="tutor") await click("#deep-ask");
      await click(when==="save"?"#model-save":"#go");
      await eventually(()=>!!release,"old response was not held");
      await switchUser();
      release();
    } else {
      await switchUser();
      if (when==="new") await click("#new-session");
      if (when==="history") await click("#go");
      if (when==="settings") {
        await click("#open-settings");
        await click("#model-tab");
      }
    }
    if (when==="settings") {
      await until("!!document.querySelector('#auth-gate.open')");
      assert.equal(count("/settings/model").length,0);
      assert(!await js("document.querySelector('#problem').value"));
    } else if (empty) {
      await ignored();
      assert.equal(calls.find(r=>r.changed).path,"/sessions");
      assert.equal(count("/ask").length,0);
      assert.equal(count("/tutor").length,0);
      console.log("empty history rechecked before",when);
    } else {
      const path={ask:"/ask",tutor:"/tutor",new:"/sessions/new",history:"/sessions/messages",save:"/settings/model"}[when];
      await eventually(()=>count(path).length>0,"expected account check absent");
      await ignored();
      assert.equal(calls.find(r=>r.changed).path,path);
      if (when==="save") assert.equal(calls.filter(r=>r.method==="PUT").length,1);
      if (when==="history") {
        assert(!await js("!!document.querySelector('#passage-chip.on')"));
        assert(!await js("document.querySelector('#passage-preview').textContent"));
        await click("#auth-submit");
        await until("document.querySelector('#current-user')?.textContent==='读者乙' && !!document.querySelector('.cite')");
        assert(!await js("document.querySelector('#problem').value"));
        assert.equal(count("/ask").length,0);
      }
    }
    console.log("account switch blocked",when);
  }
  async function resetRace(status) {
    await launch();
    await editor();
    conflict=status;
    await click("#model-save");
    await until("document.querySelector('#model-status').dataset.kind==='error'");
    assert.deepEqual(count("/settings/model").map(r=>r.method),["GET","PUT","GET"]);
    const summary=await js("document.querySelector('#model-panel').innerText");
    assert(!summary.includes("原连接未更改") && !summary.includes("已保存并生效"));
    if (status==="failed") {
      assert(!summary.includes("当前生效"));
      assert.match(summary,/无法确认|未知/);
      assert(await js("!document.querySelector('#model-retry').hidden"));
    } else {
      assert(summary.includes("应用默认") && summary.includes("restored"));
    }
    assert(!await js("document.querySelector('#model-key').value"));
    await press("Escape");
    console.log("unmarked 409 readback",status);
  }
  async function streams() {
    await launch();
    await until("!document.querySelector('#view-original').hidden");
    await click("#view-original");
    await until("document.querySelector('#page-sheet-img').naturalWidth===3");
    await press("Escape");
    await js(`(()=>{
      const input=document.getElementById("book-file"),dt=new DataTransfer();
      dt.items.add(new File(["sample"],"sample.txt",{type:"text/plain"}));
      input.files=dt.files;
      input.dispatchEvent(new Event("change"));
    })()`);
    await eventually(()=>count("/upload").length===1,"upload check missing");
    await press("Escape");
    await compose();
    await click("#go");
    const live="document.querySelector('.answer')?.textContent==='上半句下半句'";
    await until(live);
    await compose();
    await click(".stop-btn");
    await until("!document.querySelector('#go').disabled");
    assert.equal(await js("document.querySelector('#problem').value"),"待发送的提问");
    const first=count("/ask")[0];
    const stopped=count(stopPath)[0];
    assert(first.rid && first.sid && first.rid===stopped.rid && first.sid===stopped.sid);
    assert.equal(count("/tutor").length,0);
    await click("#deep-ask");await click("#go");
    await until(live);
    assert.equal(count("/ask").length,1);
    assert.equal(count("/tutor").length,1);
    const second=count("/tutor")[0];
    assert(second.rid && second.rid!==first.rid && second.sid===first.sid);
    await navigate(origin+"/");
    await eventually(()=>count(stopPath).length>=2,"unload did not stop tutor");
    const unloading=count(stopPath)[1];
    assert.equal(count(stopPath).length,2);
    assert(second.sid===unloading.sid && second.rid===unloading.rid);
    assert.deepEqual([...new Set(missing)],[]);
    console.log("stream, stop, manual resend and unload verified with account and request identity");
  }
  const only=process.argv.slice(3);
  const run=label=>!only.length || only.includes(label);
  if(run("streams")) await streams();
  if(run("reset")) for(const code of ["success","failed"]) await resetRace(code);
  for(const stage of ["save","history","new","ask","tutor","settings"]) if(run(stage)) {
    await switched(stage);
    if(stage==="ask" || stage==="tutor")await switched(stage,true);
  }
  assert.deepEqual([...new Set(missing)],[]);
};
