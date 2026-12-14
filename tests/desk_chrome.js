const path = require("node:path");
const {spawn} = require("node:child_process");
const {randomUUID} = require("node:crypto");
const os = require("node:os");

exports.start=async function start(origin,errors) {
  const exe=process.env.CHROME_BIN||path.join(process.env.ProgramFiles,"Google","Chrome","Application","chrome.exe");
  const browser=spawn(exe,["--headless","--disable-renderer-backgrounding","--disable-background-timer-throttling","--disable-extensions","--no-default-browser-check","--no-first-run",
    "--disable-background-networking","--disable-sync","--disable-component-update","--disable-default-apps",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1","--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=127.0.0.1","--disable-gpu","--incognito","--lang=zh-CN","--remote-debugging-pipe",
    "--user-data-dir="+path.join(os.tmpdir(),"reading-desk-"+randomUUID()),"about:blank"],
    {windowsHide:true,stdio:["ignore","ignore","ignore","pipe","pipe"]});
  const [,,,writer,reader]=browser.stdio;
  const calls=new Map();
  let seq=0,sessionId,loaded;
  function receive(frame){
    const msg=JSON.parse(frame);
    if(msg.method==="Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description);
    if(msg.method==="Network.requestWillBeSent"){
      const url=new URL(msg.params.request.url);
      if(url.origin!==origin || !["http:","blob:"].includes(url.protocol)) errors.push("Unexpected external request");
    }
    if(msg.method==="Page.loadEventFired" && msg.sessionId===sessionId) loaded?.();
    if(!msg.id || !calls.has(msg.id))return;
    const [resolve,reject]=calls.get(msg.id);
    calls.delete(msg.id);
    if(msg.error) reject(Error(msg.error.message)); else resolve(msg.result);
  }
  let pending="";
  reader.setEncoding("utf8");
  reader.on("data",data=>{
    const frames=(pending+data).split("\0");
    pending=frames.pop();
    for(const frame of frames) receive(frame);
  });
  function closed(code){
    const error=Error("Browser connection closed: "+code);
    for(const [,fail] of calls.values()) fail(error);
    if(loaded) loaded(error);
    calls.clear();
  }
  browser.once("exit",closed);
  browser.once("error",closed);
  writer.on("error",closed);
  reader.on("error",closed);
  const send=(method,params={},channel=sessionId)=>new Promise((resolve,reject)=>{
    if(!writer.writable) return reject(Error("Browser unavailable"));
    const id=++seq;
    const timer=setTimeout(()=>{calls.delete(id);reject(Error("No response: "+method));},5000);
    calls.set(id,[value=>{clearTimeout(timer);resolve(value);},e=>{clearTimeout(timer);reject(e);}]);
    writer.write(JSON.stringify({id:seq,method,params,sessionId:channel})+"\0");
  });
  const timeout=setTimeout(()=>browser.kill(),12000);
  const {targetId}=await send("Target.createTarget",{url:"about:blank"});
  ({sessionId}=await send("Target.attachToTarget",{targetId,flatten:true}));
  await send("Runtime.enable");
  await send("Network.enable");
  await send("Page.enable");
  await send("Page.bringToFront");
  await send("Emulation.setFocusEmulationEnabled",{enabled:true});
  clearTimeout(timeout);
  const navigate=async url=>{
    const ready=new Promise((resolve,reject)=>{loaded=err=>err?reject(err):resolve();});
    await Promise.all([send("Page.navigate",{url}),ready]);
    loaded=null;
  };
  return {send,navigate,close:async()=>{
    sessionId=undefined;
    try {
      await send("Browser.close");
    } catch (err) {
      if(browser.exitCode==null) browser.kill();
      console.warn("Browser shutdown",err.message);
    } finally {writer.end();}
  }};
};
