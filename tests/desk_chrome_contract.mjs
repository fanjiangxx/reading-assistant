import assert from "node:assert/strict";
import {EventEmitter} from "node:events";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const source=fs.readFileSync("tests/desk_chrome.js","utf8");
const origin="http://127.0.0.1";
const explicit="/tools/Chrome Test/chrome";
const flush=()=>new Promise(resolve=>setImmediate(resolve));

function harness({platform="linux",env={},files=[],mode="",blocked=[]}={}) {
  const paths=platform==="win32"?path.win32:path.posix;
  const timers=new Map(), children=[], seen=[], errors=[];
  let now=0, seq=0;
  function schedule(fn,delay) {
    assert(Number.isFinite(delay) && delay>0);
    timers.set(++seq,{fn,at:now+delay});
    return seq;
  }
  async function advance(delta=30000) {
    const end=now+delta;
    await flush();
    while (timers.size) {
      const [id,{at,fn}]=[...timers].sort((a,b)=>a[1].at-b[1].at)[0];
      if(at>end)break;
      timers.delete(id);
      now=at;
      fn();
      await flush();
    }
    now=end;
  }
  const fileSystem={
    constants:{X_OK:1},
    statSync(file){
      seen.push(file);
      if(!files.includes(file))throw Error("not found");
      return {isFile:()=>!file.endsWith("/directory")};
    },
    accessSync(file,mask){
      assert.equal(mask,1);
      if(blocked.includes(file))throw Error("not executable");
    }
  };
  function spawn(exe,args,opts) {
    const proc=new EventEmitter(), input=new EventEmitter(), output=new EventEmitter();
    Object.assign(proc,{exe,args,opts,pid:700+children.length,exitCode:null,kills:0,frames:[],
      stdio:[null,null,null,input,output],ends:0});
    children.push(proc);
    if(mode==="spawn-race"){
      proc.stdio=undefined;
      proc.pid=undefined;
      queueMicrotask(()=>proc.emit("error",Error("missing at spawn")));
      proc.on("error",()=>{});
      return proc;
    }
    proc.exit=()=>{
      if(proc.exitCode===null){proc.exitCode=0;proc.emit("exit",0);}
    };
    proc.kill=()=>{proc.kills++;proc.exit();return true;};
    const frame=obj=>{
      const bytes=JSON.stringify(obj)+"\0";
      output.emit("data",bytes.slice(0,3));
      output.emit("data",bytes.slice(3));
    };
    proc.event=(sessionId="s")=>frame({method:"Page.loadEventFired",sessionId});
    input.writable=true;
    input.end=()=>{proc.ends++;input.writable=false;};
    output.setEncoding=enc=>assert.equal(enc,"utf8");
    input.write=raw=>{
      assert.equal(raw.at(-1),"\0");
      const call=JSON.parse(raw.slice(0,-1));
      proc.frames.push(call);
      const {id,method}=call;
      if(method==="Target.createTarget"){
        if(mode==="launch-error"){queueMicrotask(()=>proc.emit("error",Error("launch denied")));return;}
        if(mode==="startup-stall")return;
        if(mode==="startup-fault"){frame({id,error:{message:"invalid startup"}});return;}
      }
      if(method==="Page.navigate"){
        assert.equal(call.sessionId,"s");
        if(mode==="command-stall")return;
        if(mode==="early")proc.event();
        if(mode==="broken"){output.emit("data","{\0");return;}
        if(mode==="nack"){frame({id,error:{message:"navigation rejected"}});return;}
        if(mode==="load-error"){frame({id,result:{errorText:"navigation failed"}});return;}
      }
      if(method==="Browser.close" && mode==="stop-stall")return;
      const result=method==="Target.createTarget"?{targetId:"t"}:
        method==="Target.attachToTarget"?{sessionId:"s"}:{};
      frame({id,result});
      if(method==="Browser.close" && mode!=="lingering")queueMicrotask(proc.exit);
      if(method==="Page.navigate" && !["early","no-load","foreign","wait"].includes(mode))proc.event();
      if(method==="Page.navigate" && mode==="foreign")proc.event("other");
    };
    return proc;
  }
  const mock={
    "node:path":paths,"node:os":{tmpdir:()=>platform==="win32"?"C:\\Synthetic space":"/tmp/fake"},
    "node:child_process":{spawn},"node:fs":fileSystem,"node:crypto":{randomUUID:()=>"stub-"+(++seq)}
  };
  const api={};
  vm.runInNewContext(source,{
    require:name=>{assert(Object.hasOwn(mock,name),name);return mock[name];},
    exports:api,process:{platform,env},URL,console:{warn(){}},
    setTimeout:schedule,clearTimeout:id=>timers.delete(id)
  });
  async function settle(promise) {
    const state={};
    promise.then(value=>Object.assign(state,{done:true,value}),e=>Object.assign(state,{done:true,error:e}));
    await advance();
    assert(state.done,"still waiting after deadline");
    return state;
  }
  return {open:options=>api.start(origin,errors,options),children,timers,seen,settle,advance};
}
const records=[];
async function check(group,name,fn){
  const row={group,name};
  try {await fn(row);}
  catch(e){row.error=String(e.message).slice(0,220);}
  records.push(row);
}
const windows="C:\\Program Files";
const standard=windows+"\\Google\\Chrome\\Application\\chrome.exe";
const mac="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const folder="/opt/fake path";
const unix=folder+"/chromium";
const found=[
  ["explicit",explicit,{env:{CHROME_BIN:explicit}}],
  ["argument",explicit,{env:{CHROME_BIN:"/other"}},{executablePath:explicit}],
  ["win-space",standard,{platform:"win32",env:{ProgramFiles:windows}}],
  ["win-local",standard,{platform:"win32",env:{LOCALAPPDATA:windows}}],
  ["win-path","D:\\Chrome test\\chrome.exe",{platform:"win32",env:{PATH:"C:\\Absent;D:\\Chrome test"}}],
  ["linux-path",unix,{env:{PATH:":.:relative:/no:"+folder}}],
  ["linux-denied",unix,{env:{PATH:folder},blocked:[folder+"/google-chrome"]}],
  ["mac-bundle",mac,{platform:"darwin"}],
  ["mac-path",unix,{platform:"darwin",env:{PATH:folder}}]
];
for(const [name,exe,conf,param] of found)await check("discover",name,async row=>{
  const h=harness({...conf,files:[exe,...conf.blocked||[]]});
  const {value,error}=await h.settle(h.open(param));
  if(error)throw error;
  const [p]=h.children;
  assert.equal(p.exe,exe);
  assert.equal(h.children.length,1);
  assert(!p.opts.shell && p.opts.windowsHide);
  assert.deepEqual([...p.opts.stdio],["ignore","ignore","ignore","pipe","pipe"]);
  for(const arg of ["--incognito","--headless","--remote-debugging-pipe","--disable-background-networking"])
    assert(p.args.includes(arg));
  assert(p.args.some(a=>a.startsWith("--user-data-dir=")));
  assert(!h.seen.some(x=>!path.posix.isAbsolute(x)&&!path.win32.isAbsolute(x)));
  await h.settle(value.close());
  assert.equal(h.timers.size,0);
  row.spawn=h.children.length;
});
for(const [name,conf,code] of [
  ["empty-win",{platform:"win32"}],["empty-linux",{}],["empty-mac",{platform:"darwin"}],
  ["no-tool",{env:{PATH:folder}}],["directory",{env:{CHROME_BIN:"/directory"},files:["/directory"]},"CHROME_INVALID"],
  ["not-executable",{env:{CHROME_BIN:explicit},files:[explicit],blocked:[explicit]},"CHROME_INVALID"],
  ["win-root",{platform:"win32",env:{CHROME_BIN:"\\App\\chrome.exe"},files:["\\App\\chrome.exe"]},"CHROME_INVALID"],
  ["relative",{env:{CHROME_BIN:"bin/chrome"}},"CHROME_INVALID"],
  ["no-fallback",{env:{CHROME_BIN:"/wrong",PATH:folder},files:[unix]},"CHROME_INVALID"]
])await check("discover",name,async row=>{
  const h=harness(conf);
  const {error}=await h.settle(h.open());
  row.spawn=h.children.length;
  row.code=error?.code;
  assert.equal(h.children.length,0);
  assert.equal(error?.code,code||"CHROME_MISSING");
  assert.match(error.message,/CHROME_BIN/);
  assert.equal(h.timers.size,0);
});
const kit=mode=>harness({mode,env:{CHROME_BIN:explicit},files:[explicit]});
for(const mode of ["no-load","foreign","command-stall","nack","load-error","broken","early","normal"]){
  await check("navigation",mode,async row=>{
    const h=kit(mode);
    const api=await h.open();
    const [p]=h.children;
    const result=await h.settle(api.navigate(origin+"/"));
    row.code=result.error?.code;
    if(mode==="early"||mode==="normal")assert.ifError(result.error);
    else {
      assert(result.error,"invalid navigation accepted");
      if(mode==="foreign"||mode==="no-load")assert.equal(result.error.code,"CHROME_LOAD_TIMEOUT");
      p.event();
      const later=await h.settle(api.navigate(origin+"/late"));
      assert(later.error);
      assert.equal(p.frames.filter(x=>x.method==="Page.navigate").length,1);
    }
    await h.settle(api.close());
    assert.equal(p.ends,1);
    assert.equal(p.exitCode,0);
    assert.equal(h.timers.size,0);
  });
}
for(const mode of ["startup-stall","startup-fault","launch-error"])await check("shutdown",mode,async row=>{
  const h=kit(mode);
  const result=await h.settle(h.open());
  assert(result.error);
  const [p]=h.children;
  row.kills=p.kills;
  assert.equal(h.timers.size,0);
  assert.equal(p.exitCode,0);
  assert.equal(p.ends,1);
});
for(const mode of ["normal","stop-stall","lingering"])await check("shutdown","close-"+mode,async row=>{
  const h=kit(mode),api=await h.open(),[p]=h.children;
  await h.settle(Promise.all([api.close(),api.close()]));
  row.kills=p.kills;
  assert.equal(p.frames.filter(f=>f.method==="Browser.close").length,1);
  assert.equal(p.kills,mode==="normal"?0:1);
  assert.equal(p.exitCode,0);
  assert.equal(p.ends,1);
  assert.equal(h.timers.size,0);
});
await check("shutdown","two-owners",async()=>{
  const h=kit("wait"),a=await h.open(),b=await h.open(),[x,y]=h.children;
  const profile=p=>p.args.find(arg=>arg.startsWith("--user-data-dir="));
  assert.notEqual(profile(x),profile(y));
  const nav=a.navigate(origin).then(()=>false,()=>true);
  await flush();
  x.exit();
  assert(await nav);
  await h.settle(a.close());
  assert.equal(y.frames.filter(f=>f.method==="Browser.close").length,0);
  assert.equal(y.exitCode,null);
  const next=b.navigate(origin);
  await flush();y.event();
  assert.ifError((await h.settle(next)).error);
  await h.settle(b.close());
  assert.equal(x.kills+y.kills,0);
  assert.equal(h.timers.size,0);
});
await check("shutdown","vanished-after-stat",async()=>{
  const h=kit("spawn-race");
  const result=await h.settle(h.open());
  assert(result.error);
  assert.match(result.error.message,/missing at spawn|Browser unavailable/);
  assert.equal(h.timers.size,0);
});
await check("navigation","sequential",async()=>{
  const h=kit("wait"),api=await h.open(),[p]=h.children;
  const first=api.navigate(origin).then(()=>true,()=>false);
  await flush();
  let rejected=false;
  const second=api.navigate(origin+"/other").catch(()=>{rejected=true;});
  await flush();
  assert(rejected);
  await second;
  p.event();
  assert(await first);
  const third=api.navigate(origin+"/next");
  await flush();p.event();
  assert.ifError((await h.settle(third)).error);
  await h.settle(api.close());
  assert.equal(h.timers.size,0);
});
console.log(JSON.stringify(records));
