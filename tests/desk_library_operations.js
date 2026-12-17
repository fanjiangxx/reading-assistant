import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const flush=()=>new Promise(resolve=>setImmediate(resolve));
const user={username:"合成甲"}, a="甲.pdf", b="乙.pdf", x="上传.pdf";
const books=(...names)=>({ok:true,books:names.map(name=>({name,suffix:".pdf",size:100}))});
const reply=(status,data,after="",extra={})=>({status,data,headers:new Headers({
  ...(after?{"Retry-After":after}:{}),...extra
})});
const queued=(job_id="j1",name=x)=>reply(202,{ok:true,job_id,status:"queued",filename:name,doc_id:name});
const pending=(job_id="j1",after="2")=>reply(503,{ok:false,job_id,retryable:true},after);
const job=(id,fields={},name=x)=>({job_id:id,filename:name,doc_id:name,status:"ready",
  chunks:3,availability:"available",...fields});
const result=(j,ok=true)=>reply(200,{ok,job:j});
const legacy=()=>reply(200,{ok:true,job_id:null,mode:"sync-fallback",status:"ready",
  filename:x,doc_id:x,chunks:8,added_chunks:1,docs:[x]});
const removed=()=>reply(200,{ok:true,mode:"remove",doc_id:a,job_id:"delete-1",removed_file:false,revision:3});
function defer() {
  let resolve;
  const wait=new Promise(r=>{resolve=r;});
  return {wait,resolve};
}

async function desk(storage=false) {
  const document=new EventTarget(),nodes=new Map(),writes=[],visits=[];
  class El extends EventTarget {
    constructor(tag) {
      super();this.tag=tag;this.attrs={};this.dataset={};this.children=[];this.className="";
      this.value="";this.style={};this.text="";this.disabled=false;
      const classes=new Set();
      this.classList={add:s=>classes.add(s),remove:s=>classes.delete(s),
        contains:s=>classes.has(s),toggle:(s,on)=>on?classes.add(s):classes.delete(s)};
    }
    append(...kids){for (const k of kids) {this.children.push(k);if(typeof k==="object") k.parentElement=this;}}
    appendChild(k){this.append(k);return k;}
    replaceChildren(...kids){this.children=[];this.text="";this.append(...kids);}
    remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(c=>c!==this);}
    get textContent(){return this.text+this.children.map(c=>c.textContent??c).join("");}
    set textContent(t){this.replaceChildren();this.text=t;}
    set innerHTML(s){
      this.replaceChildren();
      this.text=s.replace(/<[^>]*>/g,"");
      const match=s.match(/<button[^>]*(?:data-retry="(\d+)")?[^>]*>([^<]*)/);
      if(match){const btn=new El("button");btn.textContent=match[2];
        const retry=s.match(/data-retry="(\d+)"/);if(retry)btn.setAttribute("data-retry",retry[1]);this.append(btn);}
    }
    querySelectorAll(q){
      return this.children.flatMap(c=>typeof c==="string"?[]:[
        ...((q===c.tag || q==="."+c.className || q==="[data-retry]"&&c.getAttribute("data-retry"))?[c]:[]),
        ...c.querySelectorAll(q)]);
    }
    querySelector(q){return this.querySelectorAll(q)[0]??(q===".auth-sub"?get(q):null);}
    setAttribute(k,v){this.attrs[k]=String(v);}
    getAttribute(k){return this.attrs[k]??null;}
    contains(node){return this===node||this.children.some(c=>c.contains?.(node));}
    focus(){document.activeElement=this;}
    close(){}
    click(){this.focus();this.dispatchEvent(new Event("click"));this.onclick?.();}
  }
  function get(id){if(!nodes.has(id))nodes.set(id,new El(id));return nodes.get(id);}
  Object.assign(document,{querySelector:q=>get(q.slice(1)),getElementById:get,
    querySelectorAll:()=>[],createElement:t=>new El(t)});
  let now=0,next=0;
  const timers=new Map();
  function later(fn,ms,...args){
    const id=++next;timers.set(id,{at:now+ms,run:()=>fn(...args)});return id;
  }
  async function step(){
    await flush();
    const first=[...timers].sort((l,r)=>l[1].at-r[1].at)[0];
    if(!first)return false;
    timers.delete(first[0]);now=first[1].at;first[1].run();await flush();return true;
  }
  async function drain(limit=160){for(let i=0;i<limit&&await step();i++);}
  const calls=[],errors=[],posts=[],gets=[],lists=[],deletes=[];
  const location=new URL("https://offline.invalid/");
  function record(method,path,header){
    const url=new URL(path,location);
    if(url.origin!==location.origin||header!==encodeURIComponent(state.currentUser.username))errors.push("account");
    calls.push([method,url.pathname,url.searchParams.get("job_id")||url.searchParams.get("doc_id"),now,header]);
    return url.pathname;
  }
  async function fetch(path,opts={}){
    if(path==="/auth/me")return {ok:true,json:async()=>({user})};
    const route=record(opts.method??"GET",path,opts.headers.get("X-FinRAG-Account"));
    const table={"/upload/status":gets,"/library":lists,"/library/delete":deletes};
    if(!table[route] || opts.mode!=="same-origin")errors.push("route");
    const data=await (table[route]?.shift()??reply(500,{}));
    if(data==="lost")throw Error("offline");
    return {...data,ok:data.status===200,json:async()=>data.data};
  }
  class Xhr extends EventTarget {
    upload={};headers=new Headers();
    open(method,path){this.method=method;this.path=path;}
    setRequestHeader(k,v){this.headers.set(k,v);}
    getResponseHeader(k){return this.responseHeaders.get(k);}
    abort(){this.onabort?.();this.dispatchEvent(new Event("loadend"));}
    async send(form){
      record(this.method,this.path,this.headers.get("X-FinRAG-Account"));
      calls.at(-1)[2]=form.name;
      const value=await (posts.shift()??reply(500,{}));
      if(value==="lost")this.onerror();
      else if(value==="timeout")this.ontimeout?.();
      else {
        this.status=value.status;this.response=value.data;this.responseHeaders=value.headers;this.onload();
      }
      this.dispatchEvent(new Event("loadend"));
    }
  }
  const context=vm.createContext({
    document,fetch,location,Event,CustomEvent,TextEncoder,
    crypto:storage?{subtle:{digest:async()=>new Uint8Array([1,2,3])}}:undefined,AbortSignal,AbortController,URL,Headers,Request,
    URLSearchParams,XMLHttpRequest:Xhr,FormData:class {append(k,f,name){this.name=name;}},
    clearTimeout:id=>timers.delete(id),setTimeout:later,Date:class extends Date{static now(){return now;}},
    localStorage:{setItem:(k,v)=>writes.push([k,v]),removeItem:k=>writes.push([k]),getItem:()=>null},
    requestAnimationFrame:f=>f()
  });
  context.window=context;
  const stubs={"chat-render":["showEmptyThread","syncComposer"],illustrations:["cover","icon","landscape"],
    "page-preview":["closePageSheet"],reader:["loadBook","setPendingPassage","showReaderEmpty"],
    sessions:["enterBookSessions","refreshSessionTree","renderSessions","startNewSession"],
    notes:["closeNoteSheet","refreshNotes"],markdown:["escapeHtml"]};
  const modules=new Map();
  function load(key){
    if(modules.has(key))return modules.get(key);
    const names=stubs[key];
    const mod=names?new vm.SyntheticModule(names,function(){
      for(const name of names)this.setExport(name, name==="landscape"?"": name==="loadBook"?doc=>{
        visits.push(doc);state.bookFullText="合成正文";
      }:name==="enterBookSessions"?async()=>{}:name==="cover"?()=>new El("cover"):s=>s);
    },{context}):new vm.SourceTextModule(fs.readFileSync("static/js/"+key+".js","utf8"),{context});
    modules.set(key,mod);return mod;
  }
  const mod=load("upload");
  await mod.link(k=>load(k.slice(2,-3)));await mod.evaluate();
  const {state,clearAccountState}=load("state").namespace;
  const library=load("library").namespace;
  lists.push(reply(200,books(b,a)));
  library.bindLibraryDeletion();mod.namespace.bindImportFiles();load("auth").namespace.bindAuth();
  await flush();
  assert.equal(state.selectedBook,a);
  calls.length=visits.length=0;
  const upload=(...names)=>{
    get("book-file").files=names.map(name=>({name}));get("book-file").dispatchEvent(new Event("change"));
  };
  const action=(n=0)=>get("import-queue").children[n]?.querySelector("button");
  function snap(n=0){
    const item=state.queue[n];
    return {calls:calls.map(c=>[...c]),selected:state.selectedBook,visits:[...visits],errors:[...errors],
      shown:get("book-list").querySelectorAll(".book-node").map(e=>e.dataset.book),writes:[...writes],
      status:item?.status,msg:item?.message,action:action(n)?.textContent,focus:document.activeElement?.tag,
      toast:get("toast-stack").textContent,queue:state.queue.length};
  }
  function remove(name=a,twice=true){
    const node=get("book-list").querySelectorAll(".book-node").find(n=>n.dataset.book===name);
    if(!node){errors.push("delete-row-missing");return;}
    node.querySelector(".book-delete").click();get("confirm-ok").click();if(twice)get("confirm-ok").click();
  }
  return {get,state,upload,remove,action,snap,step,drain,calls,posts,gets,lists,deletes,library,clearAccountState};
}

const report={};
async function once(name,post,statuses=[],files=[x],catalog=reply(200,books(a,b,x))){
  const d=await desk();
  d.posts.push(post);d.gets.push(...statuses);d.lists.push(catalog);
  d.upload(...files);await flush();await d.drain(90);
  report[name]=d.snap();
  return d;
}
const wait=job("j1",{status:"queued",availability:"unpublished",chunks:0});
const done=result(job("j1"));
const retired=status=>({status,job_id:"j1",availability:status,committed:true});
const denied=reply(403,{ok:false,error:"internal"});
const changed=reply(409,{},null,{"X-FinRAG-Account-Changed":"1"});
await once("pending",pending("j1","3"),[pending("j1","4"),done]);
await once("queue",queued(),[result(wait),result({job_id:"j1",status:"running"}),done]);
await once("date",pending("j1",new Date(6000).toUTCString()),[done]);
await once("ready",reply(200,{ok:true,...job("j1")}));
await once("sync",legacy());
await once("refreshFail",legacy(),[],[x],reply(503,{}));
for(const [name,post] of Object.entries({
  lost:"lost",timeout:"timeout",empty:reply(200,null),junk:reply(200,{ok:1,status:"ready"}),
  noId:reply(202,{ok:true,status:"queued"}),blank:pending(" "),weird:pending("x?z"),
  pendingNoId:reply(503,{ok:false,retryable:true}),fake:reply(200,{ok:true,status:"ready",chunks:1}),
  fakeSync:reply(200,{...legacy().data,job_id:"j1"}),bad202:reply(202,legacy().data),
  noAccess:denied,replaced:changed,expired:reply(401,{}),tooLarge:reply(413,{ok:false})
}))await once(name,post);
for(const [name,resp] of Object.entries({
  wrong:result(job("other")),missing:result(job(undefined)),mismatch:result(job("j1",{},b)),
  stale:result(job("j1",{availability:"deleted"})),false:result(job("j1"),false),
  string:result(job("j1"),"true"),unsigned:result(job("j1",{availability:undefined})),
  noChunks:result(job("j1",{chunks:undefined})),unknown:result({}),wrongPending:pending("other"),
  uncommitted:result({...retired("deleted"),committed:false}),broken:"lost",denied,
  swapped:changed,unauth:reply(401,{}),notFound:reply(404,{ok:false})
}))await once("get_"+name,queued(),[resp]);
for (const status of ["deleted","superseded"]){
  await once(status,queued(),[result(retired(status))]);
  await once("post_"+status,reply(409,{ok:false,...retired(status)}));
}
await once("invalid",null,[],["空.mobi"]);
{
  const d=await once("limit",pending(),Array(95).fill(pending()));
  d.gets.splice(0,d.gets.length,done);
  const btn=d.action();btn?.click();btn?.click();await d.drain();report.manual=d.snap();
}
{
  const d=await once("failed",queued(),[result(job("j1",{status:"failed",availability:"unpublished"}))]);
  d.posts.push(queued("j2"));d.gets.push(result(job("j2")));
  const btn=d.action();btn?.click();btn?.click();await d.drain();report.retry=d.snap();
}
{
  const d=await once("lostAck","lost");
  d.action()?.click();await flush();report.checked=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.posts.push(queued("j1"),queued("j2",b));
  d.gets.push(hold.wait,result(job("j2",{},b)));
  d.lists.push(reply(200,books(a,b)),reply(200,books(a,b,x)));
  d.upload(x,b);await flush();await d.drain();
  report.parallel=d.snap(1);
  hold.resolve(done);await d.drain();report.both=d.snap();
}
{
  const d=await desk(),hold=defer();d.posts.push(queued());d.gets.push(hold.wait);
  d.upload(x);await flush();await d.step();await d.library.setSelectedBook(b);
  d.lists.push(reply(200,books(a,b,x)));hold.resolve(done);await d.drain();report.switched=d.snap();
}
for(const when of ["pending","xhr","get","list"]){
  const d=await desk(),hold=defer();d.posts.push(when==="xhr"?hold.wait:queued());
  d.gets.push(when==="get"?hold.wait:done);d.lists.push(hold.wait);
  d.upload(x);await flush();
  if(when==="get"||when==="list")await d.step();
  d.clearAccountState();d.state.currentUser={username:"合成乙"};d.state.selectedBook=b;
  hold.resolve(when==="xhr"?changed:when==="list"?reply(200,books(x)):done);
  await d.drain();report["late_"+when]=d.snap();
}
for(const [name,answer,catalog] of [
  ["removed",removed(),reply(200,books(b))],["legacyDel",reply(200,{ok:true,mode:"remove_rebuilt",
    doc_id:a,removed_file:true,deleted_chunks:1,chunks:2,docs:[b]}),reply(200,books(b))],
  ["rebuilt",removed(),reply(200,books(a,b))],["refreshLost",removed(),"lost"],
  ["rejected",denied,reply(200,books(b))],["ambiguous",pending("delete-1"),reply(200,books(a,b))],
  ["lost","lost",reply(503,{})],["wrong",reply(200,{...removed().data,doc_id:b}),reply(200,books(a,b))],
  ["bad",reply(200,{ok:true}),reply(200,books(a,b))],["swapped",changed,reply(200,books(a,b))],
  ["newUser",removed(),reply(200,books(b))],["switch",removed(),reply(200,books(b,a))],
  ["gone",reply(404,{ok:false}),reply(200,books(b,a))]
]){
  const d=await desk(),hold=defer();d.deletes.push(hold.wait);d.lists.push(catalog);
  d.remove();await flush();report["pre_"+name]=d.snap();
  if(name==="switch")await d.library.setSelectedBook(b);
  if(name==="newUser"){d.clearAccountState();d.state.currentUser={username:"合成乙"};d.state.selectedBook=b;}
  hold.resolve(answer);await flush();await flush();
  report["del_"+name]=d.snap();
}

{
  const d=await desk();
  d.lists.push(reply(200,{books:[{name:a},{name:b}]}));
  await d.library.refreshLibrary();
  report.boot=d.snap();
}
{
  const d=await desk();d.posts.push(queued(),queued("j1",b));d.gets.push(done);
  d.lists.push(reply(200,books(a,b,x)));d.upload(x,b);await d.drain();
  report.duplicate=d.snap(1);
}
{
  const d=await desk();d.posts.push(reply(200,{ok:true,...job("j1")}),queued("j1",b));
  d.lists.push(reply(200,books(a,b,x)));d.upload(x);await flush();d.upload(b);await d.drain();
  report.reused=d.snap(1);
}
{
  const fail=result(job("j1",{status:"failed",availability:"unpublished"}));
  const d=await once("oneRetry",queued(),[fail]);
  d.posts.push(queued());d.gets.push(done);
  d.action()?.click();await d.drain();
  report.oldReceipt=d.snap();
}
{
  const d=await once("mustWait",pending("j1","65"));
  d.action()?.click();await flush();report.early=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.posts.push(legacy());d.lists.push(hold.wait);
  d.upload(x);await flush();await d.library.setSelectedBook(b);
  hold.resolve(reply(200,books(a,b,x)));await flush();report.lateSelection=d.snap();
}
{
  const d=await desk(),late=defer();
  d.deletes.push(removed());d.lists.push(late.wait);
  d.remove();await flush();
  await d.library.setSelectedBook(b);late.resolve(reply(200,books(a)));await flush();
  report.olderList=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.deletes.push(hold.wait);d.lists.push(reply(200,books(a,b,x)),reply(200,books(a,b)));
  d.remove();await flush();
  d.posts.push(reply(200,{ok:true,...job("j1",{},a)}));d.upload(a);await flush();
  d.remove();await flush();hold.resolve(removed());await flush();await flush();
  report.reupload=d.snap();
}
{
  const d=await desk();d.deletes.push(removed());d.lists.push("lost",reply(200,books(a,b)));
  d.remove();await flush();await flush();
  d.remove();await flush();report.recheck=d.snap();
}
{
  const d=await desk();d.posts.push(queued());d.gets.push(pending(),done);
  d.upload(x);await d.drain();report.pendingGet=d.snap();
}
{
  const d=await desk();d.posts.push(queued());d.gets.push(result(job("j1",{error:"failed"})));
  d.upload(x);await d.drain();report.contradiction=d.snap();
}
await once("partialReady",reply(200,{ok:true,...job("j1",{availability:undefined})}));
await once("pendingBad",reply(503,{ok:true,status:"ready",job_id:"j1",retryable:true}));
await once("tooLong",pending("a".repeat(65)));
await once("shadow",queued(),[reply(200,{ok:true,job_id:"j2",job:job("j1")})]);
await once("invalidRetry",queued(),[result(job("j1",{status:"failed",availability:"available"}))]);
await once("invalidList",legacy(),[],[x],reply(200,{ok:false,books:[]}));


{
  const d=await desk();
  d.posts.push(pending());d.gets.push(done);d.lists.push(reply(200,books(a,b,x)));
  d.upload(x);await flush();d.action()?.click();await d.drain();report.legacyRetry=d.snap();
}
{
  const d=await desk(true);
  d.posts.push(queued());d.gets.push(done);d.lists.push(reply(200,books(a,b,x)));
  d.upload(x);await d.drain();report.storage=d.snap();
}
{
  const d=await desk(),one=defer(),two=defer();d.posts.push(one.wait,two.wait,reply(413,{ok:false}));
  d.upload(x,b,a);await flush();report.concurrency=d.snap();
  two.resolve(denied);await flush();one.resolve(denied);await flush();report.capacity=d.snap();
}
{
  const d=await desk();d.state.bookPageTotal=9;d.get("view-original").disabled=false;
  d.deletes.push(removed());d.lists.push(reply(200,books()));d.remove(a,false);await flush();
  report.last={...d.snap(),pages:d.state.bookPageTotal,disabled:d.get("view-original").disabled};
}
{
  const d=await desk();d.lists.push(reply(200,books(a,b)));
  d.get("book-list").querySelectorAll(".book-node")[1].querySelector(".book-delete").click();
  await d.library.refreshLibrary();d.get("confirm-ok").click();await flush();report.detach=d.snap();
}
await once("committed",queued(),[result(job("j1",{status:"failed",availability:"unpublished",committed:true}))]);
await once("oddHistory",reply(409,{ok:false,...retired("deleted"),committed:false}));
{
  const d=await desk(),hold=defer();
  d.posts.push(hold.wait,legacy());d.lists.push(reply(200,books(a,b,x)));
  d.upload(x);await flush();d.clearAccountState();d.state.currentUser={username:"合成乙"};
  d.upload(x);await flush();hold.resolve(changed);await d.drain();report.newOwner=d.snap();
}
{
  const d=await desk();d.posts.push(legacy());d.lists.push("lost",reply(200,books(a,b,x)));
  d.upload(x);await flush();d.action()?.click();await flush();report.reviewAfterReady=d.snap();
}

console.log(JSON.stringify(report));
