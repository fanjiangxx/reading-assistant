// Run with node tests/desk_browser.js --model using the existing loopback desk.
const assert = require("node:assert/strict");
const {randomUUID} = require("node:crypto");

exports.label = "Model";
const addresses = ["https://first.example.test/v1", "https://second.example.test/v1"];
const defaults = {source:"default",base_url:addresses[0],model:"paper",has_key:true,
  allowed_base_urls:addresses,persistence:"session",scopes:["ask","tutor","practice"]};
const calls = [];
const secret = "sample-"+randomUUID();
let current = defaults, next, release, username="林川";
const draft = {base_url:addresses[1],model:"leaf-2"};
const saved = {...defaults,...draft,source:"custom"};

exports.fixture = (url,req,res) => {
  const reply = (data,code=200)=>{
    res.writeHead(code,{"Content-Type":"application/json"});
    res.end(JSON.stringify(data));
  };
  assert(!req.url.includes(secret) && !JSON.stringify(req.headers).includes(secret));
  if(url.pathname==="/auth/me") {
    reply({user:{username}});
    return true;
  }
  if(url.pathname==="/auth/login") {
    req.resume();
    username="访客乙";
    reply({user:{username}});
    return true;
  }
  if(!url.pathname.startsWith("/settings/")) return false;
  let body="";
  req.on("data",part=>{body+=part;});
  req.on("end",()=>{
    const method=req.method;
    assert(["GET","POST","PUT","DELETE"].includes(method));
    assert(req.url==="/settings/model"+(method==="POST"?"/test":""));
    if(method==="PUT" || method==="POST") {
      assert(req.headers["content-type"]?.startsWith("application/json"));
      const values=JSON.parse(body);
      if(method==="PUT") {
        assert.deepEqual(Object.keys(values).sort(),["api_key","base_url","model"]);
        assert(values.api_key===secret && values.base_url===draft.base_url && values.model===draft.model);
      } else assert.deepEqual(values,{});
    } else assert(!body);
    calls.push(method);
    const scenario=next;
    next=null;
    if(scenario==="hold") {
      release=()=>reply(current);
    } else if(scenario==="invalid") reply({ok:true});
    else if(scenario==="mismatch") reply(defaults);
    else if(scenario) reply({detail:"DO_NOT_DISPLAY upstream diagnostic"},scenario);
    else {
      if(method==="PUT") current=saved;
      if(method==="DELETE") current=defaults;
      reply(current);
    }
  });
  return true;
};

exports.check=async ({send,js,load,click,settle,size,until,text,shot,asks,press})=>{
  await send("Page.addScriptToEvaluateOnNewDocument",{source:`(()=>{
    const intercept=(obj,method)=>{
      const original=obj[method];
      obj[method]=function(...args){
        if(JSON.stringify(args).includes("${secret}")) window.secretExposed=true;
        return original.apply(this,args);
      };
    };
    intercept(Storage.prototype,"setItem");
    for(const method of ["log","error","warn","info","debug"]) intercept(console,method);
    window.preferenceEvents=0;
    document.addEventListener("type-changed",()=>window.preferenceEvents++);
  })()`});
  const q = id=>"document.querySelector('#"+id+"')";
  const active=()=>js(q("model-active")+".innerText");
  const status=()=>js(q("model-status")+".innerText");
  const kind=type=>until(q("model-status")+".dataset.kind==='"+type+"'");
  const clickForStatus=async (expected,...selectors)=>{
    for(const selector of selectors)
      await click(selector);
    await kind(expected);
  };
  const fill=async (id,value)=>{
    await click("#"+id);
    await js(q(id)+".select()");
    await text(value);
  };
  const clear=async ()=>{
    assert(await js(q("model-key")+".value==='' && "+q("model-key")+".type==='password'"));
  };
  const clean=async ()=>{
    assert(!await js("window.secretExposed"));
    const exposed=await js("[JSON.stringify(localStorage),JSON.stringify(sessionStorage),location.href,document.documentElement.outerHTML].join(' ')");
    assert(!exposed.includes(secret) && !exposed.includes("DO_NOT_DISPLAY"));
    assert(!exposed.includes("api_key="));
  };
  const open=async (canEdit=true)=>{
    const before=calls.length;
    await click("#open-settings");
    assert(await js("!!document.querySelector('#settings #model-tab')?.offsetWidth"),"模型服务入口应在打开设置时可见");
    assert.equal(calls.length,before);
    await click("#model-tab");
    await until("!"+q("model-editor")+".hidden");
    assert.equal(await js(q("model-save")+".disabled"),!canEdit);
    assert.deepEqual(calls.slice(before),["GET"]);
    await clear();
  };
  const edit=async ()=>{
    await fill("model-address",draft.base_url);
    await fill("model-name",draft.model);
    await fill("model-key",secret);
  };
  const enter=async ()=>{
    for(const type of ["keyDown","keyUp"]) await send("Input.dispatchKeyEvent",
      {type,key:"Enter",code:"Enter",windowsVirtualKeyCode:13,text:type==="keyDown"?"\r":""});
    await settle();
  };
  const nextField=async ()=>{
    for(const type of ["rawKeyDown","keyUp"]) await send("Input.dispatchKeyEvent",{type,key:"Tab",code:"Tab",windowsVirtualKeyCode:9});
    await settle();
  };
  const layout=async (width,height)=>{
    const result=await js(`(()=> {
      const ids=['settings','model-panel','model-editor','model-active'];
      const overflow=ids.filter(id=>{const el=document.getElementById(id);return el.scrollWidth>el.clientWidth+1;});
      const r=document.getElementById('settings').getBoundingClientRect();
      return {width:innerWidth,height:innerHeight,overflow,visible:r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight};
    })()`);
    console.log("model layout",JSON.stringify(result));
    assert.deepEqual(result,{width,height,overflow:[],visible:true});
  };

  await load("model",1280,800);
  await click("#problem");
  await text("保留未发的问题");
  await js("document.querySelector('#reader-body').scrollTop=237");
  await open();
  assert.match(await active(),/默认/);
  assert.match(await active(),/paper/);
  assert.match(await active(),/问答.*导师/);
  assert.match(await active(),/问答.*深入查证.*读后练习/);
  assert.doesNotMatch(await active(),/其他服务/);
  assert.match(await active(),/同一账号.*1 小时.*重启/);
  assert.equal(await js("document.querySelector('#model-choices').options.length"),3);
  assert(await js("(()=>{const tip=document.querySelector('#model-probe'),area=document.querySelector('.model-scroll');return tip.getBoundingClientRect().bottom<=area.getBoundingClientRect().bottom})()"),"点击测试前应可见费用提示");
  await layout(1280,800);
  await shot("model");
  assert.equal(await js("document.querySelector('#reader-body').scrollTop"),237);
  await clickForStatus("error","#model-save");
  await fill("model-address","https://another.example.test/v1");
  await fill("model-key",secret);
  await click("#model-save");
  assert.match(await status(),/支持|列表/);
  await clear();
  await js("document.querySelector('#model-choices').focus()");
  await press("ArrowDown");
  assert.equal(await js(q("model-address")+".value"),addresses[0]);
  await fill("model-key",secret);
  assert(await js(q("model-key")+".type==='password'"));
  await click("#model-see");
  assert(await js(q("model-key")+".type==='text'"));
  await js("document.querySelector('#model-address').value=document.querySelector('#model-choices').options[2].value");
  await clickForStatus("error","#model-save");
  await clear();
  await fill("model-address",draft.base_url);
  await clear();
  await fill("model-name",draft.model);
  await fill("model-key","••••••");
  await clickForStatus("error","#model-save");
  assert.deepEqual(calls,["GET"]);
  await fill("model-key",secret);
  const prefs=await js("localStorage.getItem('reading-desk-v1')");
  assert.equal(await js("window.preferenceEvents"),0);
  assert.equal(await js("document.querySelector('#reader-body').scrollTop"),237);
  await size(1024,768);
  await clickForStatus("success","#model-test");
  assert.match(await status(),/当前.*(连通|正常|可用|成功)/);
  assert.doesNotMatch(await status(),/已保存/);
  assert.match(await active(),/paper/);
  assert(await js(q("model-name")+".value==='leaf-2'"));
  assert.deepEqual(calls,["GET","POST"]);
  await clean();
  await fill("model-key",secret);
  next=403;
  await clickForStatus("error","#model-save");
  assert.match(await active(),/paper/);
  await clear();
  await clean();
  await shot("modelError");
  assert.equal(await js("localStorage.getItem('reading-desk-v1')"),prefs);
  await fill("model-key",secret);
  next="hold";
  await clickForStatus("busy","#model-save");
  await clear();
  assert(await js(q("model-save")+".disabled && "+q("model-test")+".disabled"));
  await js("document.querySelector('#model-editor').requestSubmit()");
  await settle();
  assert.deepEqual(calls,["GET","POST","PUT","PUT"]);
  current=saved;
  release();
  await kind("success");
  assert.match(await status(),/已保存/);
  assert.match(await active(),/自定义/);
  assert.match(await active(),/leaf-2/);
  await clear();
  await clean();
  await shot("modelSaved");
  await press("Escape");
  await until("document.activeElement.id==='open-settings'");
  assert(await js("document.querySelector('#problem').value==='保留未发的问题'"));
  assert.equal(asks.length,0);
  console.log("Validation, address change, current test, rejection and duplicate submit passed.");
  await load("model",390,844);
  await open();
  assert.match(await active(),/leaf-2/);
  assert.equal(await js(q("model-address")+".value"),draft.base_url);
  await layout(390,844);
  await shot("model390");
  await fill("model-key",secret);
  await enter();
  await kind("success");
  await clear();
  assert.equal(calls.at(-1),"PUT");
  await fill("model-key",secret);
  await click("#account-tab");
  await clear();
  await press("Escape");
  await click("#type-settings");
  assert(await js("!!document.querySelector('#reset-prefs').offsetHeight"));
  await press("Escape");
  await click("#open-settings");
  await click("#model-tab");
  await until("!"+q("model-save")+".disabled");
  await clear();
  await click("#model-reset");
  await shot("modelConfirm");
  await click("#model-cancel");
  assert(!calls.includes("DELETE"));
  await click("#model-reset");
  next=503;
  await clickForStatus("error","#model-restore");
  assert.match(await active(),/leaf-2/);
  await clickForStatus("success","#model-reset","#model-restore");
  assert.match(await active(),/默认/);
  await clear();
  await press("Escape");

  current={...defaults,base_url:"",model:"",has_key:false,persistence:"session",scopes:["ask"]};
  await load("model",320,700);
  await open();
  assert.match(await active(),/未配置/);
  assert.match(await active(),/同一账号.*1 小时.*重启/);
  assert.match(await active(),/私人密钥/);
  assert(await js(q("model-test")+".disabled"));
  assert.doesNotMatch(await active(),/导师/);
  assert.doesNotMatch(await active(),/深入查证|读后练习/);
  await layout(320,700);
  await shot("model320");
  await size(320,440);
  await edit();
  await layout(320,440);
  await nextField();
  assert.equal(await js("document.activeElement.id"),"model-see");
  await enter();
  assert(await js(q("model-key")+".type==='text'"));
  await nextField();
  assert.equal(await js("document.activeElement.id"),"model-save");
  await enter();
  await kind("success");
  await clear();
  await layout(320,440);
  await js("document.querySelector('#model-key').focus()");
  await text(secret);
  await js("document.querySelector('#model-choices').focus()");
  await press("ArrowDown");
  await clear();
  await shot("modelShort");
  await clickForStatus("success","#model-reset","#model-restore");
  await clean();
  assert.match(await active(),/默认/);
  console.log("Reload, cancel, restore, keyboard and short viewport passed.");

  await size(1280,800);
  for(const scenario of ["invalid","mismatch"]) {
    await edit();
    next=scenario;
    await clickForStatus("error","#model-save");
    assert.doesNotMatch(await status(),/已保存/);
    await clear();
    await press("Escape");
    await open();
  }
  next="hold";
  await js("window.realTimer=window.setTimeout;window.setTimeout=(fn,ms,...args)=>realTimer(fn,ms>=5000?120:ms,...args)");
  await edit();
  await clickForStatus("error","#model-save");
  await js("window.setTimeout=realTimer");
  assert.match(await status(),/超时/);
  release();
  await clear();
  assert(await js(q("model-save")+".disabled"));
  await click("#model-retry");
  await until("!"+q("model-save")+".disabled");
  assert.match(await active(),/paper/);
  await press("Escape");
  await open();
  await fill("model-key",secret);
  await click("#model-see");
  await click("#close-settings");
  await until("!"+q("settings")+".open");
  await clear();
  await clean();

  next=503;
  await clickForStatus("error","#open-settings","#model-tab");
  assert(await js(q("model-editor")+".hidden"));
  await click("#model-retry");
  await until("!"+q("model-save")+".disabled");
  await press("Escape");

  await js(`window.originalFetch=window.fetch;
    window.fetch=async (...args)=>{
      const response=await originalFetch(...args);
      if(args[0]==='/settings/model' && !window.resumeRead) {
        const data=await response.json();
        response.json=()=>new Promise(resolve=>{window.resumeRead=()=>resolve(data);});
      }
      return response;
    }`);
  current=saved;
  await click("#open-settings");
  await click("#model-tab");
  await until("!!window.resumeRead");
  await press("Escape");
  current=defaults;
  await open();
  await js("window.fetch=originalFetch;window.resumeRead()");
  await settle();
  assert.match(await active(),/paper/);
  assert.doesNotMatch(await active(),/leaf-2/);
  console.log("Malformed and mismatched success, timeout, close and stale response passed.");

  await edit();
  next=401;
  await click("#model-test");
  await until("!!document.querySelector('#auth-gate.open') && !document.querySelector('#settings').open");
  await clear();
  assert(!await js(q("model-name")+".value"));
  await js("new Promise(resolve=>setTimeout(resolve,100))");
  assert.equal(await js("document.activeElement.id"),"auth-user");
  await fill("auth-user","访客乙");
  await fill("auth-pass","fixture-only");
  await click("#auth-submit");
  await until("!document.querySelector('#auth-gate.open') && document.querySelector('#current-user').textContent==='访客乙'");
  current={...defaults,model:"next-reader",persistence:"server",allowed_base_urls:[]};
  await open(false);
  assert.match(await active(),/next-reader/);
  assert.match(await active(),/服务器/);
  await clean();
  await press("Escape");
  next=404;
  await click("#type-settings");
  assert(await js("!!document.querySelector('[name=size]').offsetWidth"));
  const n=calls.length;
  await press("Escape");
  await clickForStatus("error","#open-settings","#model-tab");
  assert.equal(calls.length,n+1);
  await clean();
  await click("#account-tab");
  await press("Escape");
  await click("#type-settings");
  await click("#reset-prefs");
  await press("Escape");
  for(let i=1;i<=3;i++) {
    await click("#problem");
    await text("再问一次"+i);
    await click("#go");
    await until("!document.querySelector('#go').disabled && !document.querySelector('#problem').value");
    assert.equal(asks.length,i);
    assert.equal(asks.at(-1)[1].problem,"再问一次"+i);
  }
  assert.equal(calls.length,n+1);
  await clean();
  console.log("Expired session, next reader and unavailable settings with 3 questions passed.");
  current=defaults;
  await open();
  await edit();
  const count=calls.length;
  username="访客丙";
  await click("#model-save");
  await until("!document.querySelector('#settings').open || !document.querySelector('#model-save').disabled");
  assert.equal(calls.length,count,"账户已切换，不得发送旧页面的密钥");
  await clear();
  assert(!await js(q("model-name")+".value"));
  console.log("Account change before submit passed.");
};
