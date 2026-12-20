// node tests/desk_browser.js --thinking
const assert=require("node:assert/strict");
const {createHash}=require("node:crypto");
exports.label="Thinking";
let stream,scope=["ask","tutor"];
const calls=[];
const output="首班船在七点半出发。";
const emit=(type,data)=>stream.write("event: "+type+"\ndata: "+(["token","done"].includes(type)?data:JSON.stringify(data))+"\n\n");
const base="https://dashscope.aliyuncs.com/compatible-mode/v1";
exports.fixture=(url,req,res)=>{
  if (url.pathname==="/settings/model") {
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify({source:"default",base_url:base,model:"deepseek-v4.1-flash-1214",has_key:true,
      allowed_base_urls:[base],persistence:"session",scopes:["ask","tutor"],thinking_scopes:scope}));
    return true;
  }
  if (!["/ask","/tutor"].includes(url.pathname)) return false;
  calls.push([url.pathname,req.headers["x-zhiye-thinking"]]);
  stream=res;
  stream.writeHead(200,{"Content-Type":"text/event-stream"});
  emit("turn",{question_id:"desk-"+calls.length});
  emit("phase",{phase:"thinking"});
  return true;
};

exports.check=async({js,load,text,click,press,settle,until,shot,tab})=>{
  const checkbox="document.getElementById('model-thinking')";
  const panel="document.querySelector('.assistant-turn:last-child .think-block')";
  const enter=async(narrow=false)=>{
    await load("thinking",narrow?375:1440,narrow?812:900);
    if (narrow) await tab("chat");
    await until("!document.querySelector('#go').disabled");
    assert(!await js("!!document.querySelector('.trace-block')"));
  };
  const settings=async()=>{
    await click("#open-settings");
    await click("#model-tab");
    await until("document.querySelector('#model-current').textContent.includes('deepseek')");
  };
  for (const [deep,on,reading] of [[false,true],[true,true],[false,true,true],[true,false],[false,false]]) {
    await enter(deep || reading);
    await settings();
    if (calls.length===0) await shot("thinking-settings");
    if (calls.length===3) {
      await js(checkbox+".focus()");
      await press(" ","Space");
    }
    assert.equal(await js(checkbox+".checked"),on);
    await click("#close-settings");
    if (await js("document.querySelector('#deep-ask').getAttribute('aria-pressed')")!==String(deep)) await click("#deep-ask");
    await click("#problem");
    await text("首班船几点出发？");
    await click("#go");
    await until("!!document.querySelector('.assistant-turn:last-child .stop-btn')");
    assert.deepEqual(calls.at(-1),[deep?"/tutor":"/ask",on?"on":"off"]);
    emit("reasoning_delta","先看值班记录");
    if (on) await until(panel+"?.innerText.includes('先看值班记录')");
    emit("reasoning_delta","，再核对时刻。");
    if (deep) {
      for (let n=0;n<2;n++) emit("step",{type:"tool_call",name:"search_book",preview:"机密参数"});
      emit("step",{type:"tool_result",name:"search_book",label:"检索返回片段",preview:"机密片段"});
      emit("reasoning_delta","两份资料里的时间一致。");
      await until(panel+"?.innerText.includes('找到相关段落')");
      await shot(on?"thinking-open":"thinking-tools");
    }
    await settle();
    const parts=await js("Array.from(document.querySelectorAll('.think-text > div'),e=>e.textContent)");
    assert.deepEqual(parts,[...(on?["先看值班记录，再核对时刻。"]:[]),...(deep?["查阅资料 × 2","找到相关段落"]:[]),
      ...(deep && on?["两份资料里的时间一致。"]:[])]);
    if (deep && on) {
      await click(".think-block summary");
      emit("reasoning_delta","<b>检查</b>");
      await settle();
      assert.equal(await js(panel+".open"),false);
      await click(".think-block summary");
      assert(!await js(panel+".querySelector('b')!==null"));
    }
    const top="document.querySelector('#thread').scrollTop";
    if (reading) {
      emit("reasoning_delta","核对时刻和地点。".repeat(120));
      await until("document.querySelector('.think-text').scrollTop>0");
      await js("document.querySelector('.think-text').focus()");
      await press("Home");
      await until("document.querySelector('.think-text').scrollTop===0");
      const position=await js(top);
      emit("reasoning_delta","再核对一次。".repeat(12));
      await until("document.querySelector('.think-text').innerText.includes('再核对一次')");
      assert.equal(await js(top),position);
    }
    emit("token",output);
    const items=(deep?["requested","returned"]:["returned"]).map(status=>({action:"search",status}));
    emit("receipt",{question_id:"desk-"+calls.length,actions_v1:{items,truncated:false},
      answer_version:createHash("sha256").update(output).digest("hex")});
    emit("done","ok");
    stream.end();
    await until("!document.querySelector('#go').disabled && !!document.querySelector('.answer') && !document.querySelector('.stop-btn').offsetWidth");
    assert.equal(await js("document.querySelector('.answer').innerText.trim()"),output);
    assert.equal(await js("!!"+panel),deep||on);
    if (deep||on) {
      assert.equal(await js(panel+".open"),!!reading || deep && on);
      assert(await js(panel+".nextElementSibling.matches('.answer')"));
    }
    assert(!await js("JSON.stringify(localStorage).includes('值班记录')"));
    if (reading) {
      assert(await js("document.activeElement.matches('.think-text') && document.activeElement.scrollTop===0"));
      continue;
    }
    await shot(deep?(on?"thinking-both":"thinking-folded"):(on?"thinking-plain":"thinking-off"));
  }
  scope=[];
  await enter();
  await settings();
  assert(await js("document.getElementById('model-thinking-row').hidden"));
  assert.equal(calls.length,5);
};
