const path = require("node:path");
const {spawn} = require("node:child_process");
const {randomUUID} = require("node:crypto");
const os = require("node:os");

const fs = require("node:fs");

function failure(code,message) {
  return Object.assign(new Error(message),{code});
}

function absolute(file) {
  return typeof file==="string" && path.isAbsolute(file) &&
    (process.platform!=="win32" || path.parse(file).root.length>1);
}

function executable(file) {
  if (!absolute(file)) return false;
  try {
    if (!fs.statSync(file).isFile()) return false;
    if (process.platform==="win32") return path.extname(file).toLowerCase()===".exe";
    fs.accessSync(file,fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

function* candidates() {
  const {env,platform}=process;
  if (platform==="win32") {
    for (const dir of [env.ProgramFiles,env["ProgramFiles(x86)"],env.LOCALAPPDATA]) {
      if (!absolute(dir)) continue;
      yield path.join(dir,"Google","Chrome","Application","chrome.exe");
      yield path.join(dir,"Chromium","Application","chrome.exe");
    }
  } else if (platform==="darwin") {
    const roots=["/Applications"];
    if (env.HOME && path.isAbsolute(env.HOME)) roots.push(path.join(env.HOME,"Applications"));
    for (const dir of roots) {
      for (const app of ["Google Chrome","Chromium"]) yield path.join(dir,app+".app","Contents","MacOS",app);
    }
  }
  const names=platform==="win32" ? ["chrome.exe","chromium.exe"] :
    ["google-chrome","google-chrome-stable","chromium","chromium-browser"];
  for (const dir of (env.PATH || "").split(path.delimiter)) {
    if (!absolute(dir)) continue;
    for (const name of names) yield path.join(dir,name);
  }
}

function resolveChrome(file=process.env.CHROME_BIN) {
  if (file) {
    if (executable(file)) return file;
    throw failure("CHROME_INVALID","Browser rehearsal not run. Check the absolute executable path in CHROME_BIN.");
  }
  for (const candidate of candidates()) if (executable(candidate)) return candidate;
  throw failure("CHROME_MISSING","Browser rehearsal not run. Set CHROME_BIN to an installed Chrome or Chromium executable.");
}

function within(work,ms,code,message) {
  let timer;
  const timeout=new Promise((_,reject)=>{
    timer=setTimeout(()=>reject(failure(code,message)),ms);
  });
  return Promise.race([work,timeout]).finally(()=>clearTimeout(timer));
}

exports.start=async function start(origin,errors,{executablePath}={}) {
  const exe=resolveChrome(executablePath);
  const browser=spawn(exe,["--headless","--disable-renderer-backgrounding","--disable-background-timer-throttling","--disable-extensions","--no-default-browser-check","--no-first-run",
    "--disable-background-networking","--disable-sync","--disable-component-update","--disable-default-apps",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1","--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=127.0.0.1","--disable-gpu","--incognito","--lang=zh-CN","--remote-debugging-pipe",
    "--user-data-dir="+path.join(os.tmpdir(),"reading-desk-"+randomUUID()),"about:blank"],
    {windowsHide:true,stdio:["ignore","ignore","ignore","pipe","pipe"]});
  const [,,,writer,reader]=browser.stdio || [];
  const calls=new Map();
  let seq=0,sessionId,loaded,disconnected,closing;
  const exited=new Promise(resolve=>browser.once("exit",resolve));

  function disconnect(error) {
    if (disconnected) return;
    disconnected=error;
    for (const [,fail] of calls.values()) fail(error);
    calls.clear();
    loaded?.reject(error);
  }
  function receive(frame) {
    const msg=JSON.parse(frame);
    if(msg.method==="Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.exception?.description);
    if(msg.method==="Network.requestWillBeSent"){
      const url=new URL(msg.params.request.url);
      if(url.origin!==origin || !["http:","blob:"].includes(url.protocol)) errors.push("Unexpected external request");
    }
    if (sessionId && msg.sessionId===sessionId && msg.method==="Page.loadEventFired") loaded?.resolve();
    const call=calls.get(msg.id);
    if (!call) return;
    calls.delete(msg.id);
    if (msg.error) call[1](Error(msg.error.message));
    else call[0](msg.result);
  }
  let pending="";
  reader?.setEncoding("utf8");
  reader?.on("data",data=>{
    if (disconnected) return;
    const frames=(pending+data).split("\0");
    pending=frames.pop();
    try {
      for (const frame of frames) receive(frame);
    } catch (error) {
      disconnect(error);
    }
  });
  browser.once("exit",code=>disconnect(Error("Browser connection closed: "+code)));
  browser.on("error",disconnect);
  writer?.on("error",disconnect);
  reader?.on("error",disconnect);
  reader?.once("end",()=>disconnect(Error("Browser pipe ended")));

  async function send(method,params={},channel=sessionId) {
    if (disconnected) throw disconnected;
    if (closing || !writer?.writable) throw Error("Browser unavailable");
    const id=++seq;
    const request=new Promise((resolve,reject)=>{
      calls.set(id,[resolve,reject]);
      writer.write(JSON.stringify({id,method,params,sessionId:channel})+"\0");
    });
    try {
      return await within(request,5000,"CHROME_COMMAND_TIMEOUT","No response: "+method);
    } finally {
      calls.delete(id);
    }
  }

  async function shutdown() {
    sessionId=undefined;
    try {
      if (!disconnected) {
        await send("Browser.close");
        await within(exited,2000,"CHROME_EXIT_TIMEOUT","Browser did not exit");
      }
    } catch (error) {
      if (!disconnected) console.warn("Browser shutdown",error.message);
    } finally {
      disconnect(Error("Browser closed"));
      writer?.end();
      if (browser.pid && browser.exitCode==null && browser.signalCode==null) {
        browser.kill("SIGKILL");
        await within(exited,2000,"CHROME_EXIT_TIMEOUT","Could not confirm browser exit");
      }
    }
  }
  const close=()=>closing??=shutdown();

  async function connect() {
    const {targetId}=await send("Target.createTarget",{url:"about:blank"});
    ({sessionId}=await send("Target.attachToTarget",{targetId,flatten:true}));
    await send("Runtime.enable");
    await send("Network.enable");
    await send("Page.enable");
    await send("Page.bringToFront");
    await send("Emulation.setFocusEmulationEnabled",{enabled:true});
  }
  try {
    await within(connect(),12000,"CHROME_START_TIMEOUT","Browser startup timed out");
  } catch (error) {
    await close();
    throw error;
  }

  async function navigate(url) {
    if (disconnected || closing) throw Error("Browser unavailable");
    if (loaded) throw Error("Navigation already pending");
    const ready=new Promise((resolve,reject)=>{loaded={resolve,reject};});
    const navigation=send("Page.navigate",{url}).then(result=>{
      if (result.errorText) throw Error(result.errorText);
    });
    try {
      await within(Promise.all([navigation,ready]),12000,"CHROME_LOAD_TIMEOUT","No page load event");
    } catch (error) {
      await close();
      throw error;
    } finally {
      loaded=null;
    }
  }
  return {send,navigate,close};
};
