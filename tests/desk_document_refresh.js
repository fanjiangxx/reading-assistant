import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const flush=()=>new Promise(resolve=>setImmediate(resolve));
const user={username:"合成甲"}, a=globalThis.sample?.name || "甲.pdf", b="乙.pdf", x=a;
const books=(...names)=>({ok:true,books:names.map(name=>({name,suffix:".pdf",size:100}))});
const reply=(status,data,after="",extra={})=>({status,data,headers:new Headers({
  ...(after?{"Retry-After":after}:{}),...extra
})});
const queued=(job_id="j1",name=x)=>reply(202,{ok:true,job_id,status:"queued",filename:name,doc_id:name});
const pending=(job_id="j1",after="2")=>reply(503,{ok:false,job_id,retryable:true},after);
const job=(id,fields={},name=x)=>({job_id:id,filename:name,doc_id:name,status:"ready",
  chunks:3,availability:"available",...fields});
const result=(j,ok=true)=>reply(200,{ok,job:j});
function defer() {
  let resolve;
  const wait=new Promise(r=>{resolve=r;});
  return {wait,resolve};
}

async function desk() {
  const document=new EventTarget(),nodes=new Map(),writes=[],visits=[];
  class El extends EventTarget {
    constructor(tag) {
      super();this.tag=tag;this.attrs={};this.dataset={};this.children=[];this.className="";
      this.value="";this.style={setProperty(){}};
      this.clientHeight=100;this.scrollHeight=1100;this.scrollTop=0;this.text="";this.disabled=false;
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
    getBoundingClientRect(){return {top:0};}
    get valueAsNumber(){return Number(this.value);}
    click(){this.focus();this.dispatchEvent(new Event("click"));this.onclick?.();}
  }
  function get(id){if(!nodes.has(id))nodes.set(id,new El(id));return nodes.get(id);}
  Object.assign(document,{querySelector:q=>get(q.slice(1)),getElementById:get,
    querySelectorAll:()=>[],createElement:t=>new El(t),createTreeWalker:()=>({nextNode:()=>false}),createRange:()=>({})});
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
  async function tick(ms) {
    await flush();
    const end=now+ms;
    while([...timers.values()].some(t=>t.at<=end))await step();
    now=end;
    await flush();
  }
  const texts=[],calls=[],errors=[],posts=[],gets=[],lists=[],deletes=[];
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
    const table={"/book/text":texts,"/upload/status":gets,"/library":lists,"/library/delete":deletes};
    if(!table[route] || opts.mode!=="same-origin")errors.push("route");
    const data=await (table[route]?.shift()??reply(500,{}));
    if(data==="lost")throw Error("offline");
    return {...data,ok:data.status===200,json:async()=>{if(data.broken)throw Error("bad");return data.data;}};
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
    getComputedStyle:node=>node.style,
    document,fetch,location,Event,CustomEvent,TextEncoder,
    NodeFilter:{SHOW_TEXT:4},ResizeObserver:class{observe(){}},AbortSignal,AbortController,URL,Headers,Request,
    URLSearchParams,XMLHttpRequest:Xhr,FormData:class {append(k,f,name){this.name=name;}},
    clearTimeout:id=>timers.delete(id),setTimeout:later,Date:class extends Date{static now(){return now;}},
    localStorage:{setItem:(k,v)=>writes.push([k,v]),removeItem:k=>writes.push([k]),getItem:()=>null},
    requestAnimationFrame:f=>f()
  });
  context.window=context;
  context.addEventListener=()=>{};
  const stubs={"chat-render":["showEmptyThread","syncComposer"],illustrations:["cover","icon","landscape"],
    "page-preview":["closePageSheet","refreshPageInfo"],
    sessions:["enterBookSessions","refreshSessionTree","renderSessions","startNewSession"],
    notes:["closeNoteSheet","refreshNotes"],markdown:["escapeHtml"]};
  const modules=new Map();
  function load(key){
    if(modules.has(key))return modules.get(key);
    const names=stubs[key];
    const mod=names?new vm.SyntheticModule(names,function(){
      for(const name of names)this.setExport(name, name==="landscape"?"": name==="enterBookSessions"?async doc=>{visits.push(doc);state.currentSessionId=doc;}:name==="cover"?()=>new El("cover"):s=>s);
    },{context}):new vm.SourceTextModule(fs.readFileSync("static/js/"+key+".js","utf8"),{context});
    modules.set(key,mod);return mod;
  }
  const mod=load("upload");
  await mod.link(k=>load(k.slice(2,-3)));await mod.evaluate();
  const position=load("position");
  await position.link(k=>load(k.slice(2,-3)));await position.evaluate();
  position.namespace.bindPosition();
  const {state,clearAccountState,bookTextCache}=load("state").namespace;
  const library=load("library").namespace;
  lists.push(reply(200,books(b,a)));
  texts.push(content(a,"旧正文"));
  library.bindLibraryDeletion();mod.namespace.bindImportFiles();load("auth").namespace.bindAuth();
  await flush();
  assert.equal(state.selectedBook,a);
  assert.equal(state.bookFullText,"旧正文");
  const progress=get("progress");
  progress.addEventListener("input",()=>progress.oninput());
  progress.value="741";progress.dispatchEvent(new Event("input"));
  calls.length=visits.length=0;
  get("problem").value="待发问题";
  state.scopeBooks=[b];
  state.liveSelection="旧正文";
  load("reader").namespace.setPendingPassage("旧正文");
  state.lastLocate={start:0,end:3};
  const upload=(...names)=>{
    get("book-file").files=names.map(name=>({name}));get("book-file").dispatchEvent(new Event("change"));
  };
  const action=(n=0)=>get("import-queue").children[n]?.querySelector("button");
  function snap(n=0){
    const item=state.queue[n];
    return {text:state.bookFullText,body:get("reader-body").textContent,cache:bookTextCache.get(a),
      sid:state.currentSessionId,scope:[...state.scopeBooks],passage:state.pendingPassage,live:state.liveSelection,
      draft:get("problem").value,located:!!state.lastLocate,progress:progress.value,scroll:get("reader-body").scrollTop,
      calls:calls.map(c=>[...c]),selected:state.selectedBook,visits:[...visits],errors:[...errors],
      shown:get("book-list").querySelectorAll(".book-node").map(e=>e.dataset.book),writes:[...writes],
      status:item?.status,msg:item?.message,action:action(n)?.textContent,focus:document.activeElement?.tag,
      toast:get("toast-stack").textContent,queue:state.queue.length};
  }
  function remove(name=a,twice=true){
    const node=get("book-list").querySelectorAll(".book-node").find(n=>n.dataset.book===name);
    if(!node){errors.push("delete-row-missing");return;}
    node.querySelector(".book-delete").click();get("confirm-ok").click();if(twice)get("confirm-ok").click();
  }
  return {get,state,upload,remove,action,snap,step,tick,texts,reader:load("reader").namespace,calls,posts,gets,lists,deletes,library,clearAccountState};
}

const content=(doc_id,text)=>reply(200,{ok:true,doc_id,text});
const catalog=()=>reply(200,books(b,a));
const {sample}=globalThis;
function packet(record,fallback) {
  return record?reply(record.status,record.body,null,record.headers):fallback;
}
const ready=()=>packet(sample?.sync,reply(200,{ok:true,...job("j1")}));
const report={};
function again(d) {
  const btn=d.action();
  btn?.click();
  if(d.action()===btn)btn?.click();
  d.action()?.click();
}
for (const [name,bad,ms,delay] of [
  ["wrong",pending("other","3"),337,3000],
  ["partial",reply(503,{ok:false},"4"),129,4000],
  ["bad",{...reply(503,null,"2"),broken:true},16,2000],
  ["date",reply(503,null,new Date(8000).toUTCString()),100,6000],
  ["logout",pending("other","3"),337,3000],
]) {
  const d=await desk();
  d.posts.push(queued());
  d.gets.push(bad,result(job("j1")));
  d.lists.push(catalog());
  d.texts.push(content(a,"新正文"));
  d.upload(a);
  await d.tick(2000+ms);
  report[name+"Idle"]=d.snap();
  again(d);
  if(name==="logout")d.clearAccountState();
  await d.tick(delay-ms-1);
  report[name+"Early"]=d.snap();
  await d.tick(1);
  report[name]=d.snap();
}
{
  const d=await desk();
  d.posts.push(pending());
  d.gets.push(...Array.from({length:31},()=>pending()));
  d.upload(a);
  await d.tick(63000);
  report.limit=d.snap();
  again(d);
  await d.tick(10000);
  report.manual=d.snap();
}
for (const op of ["upload","delete"]) {
  for (const [name,data] of Object.entries({
    unsent:{ok:false,sent:false},unknown:{ok:false},str:{ok:false,sent:"false"},
    contradictory:{ok:false,sent:false,job_id:"j1"},lost:null,
  })) {
    const d=await desk();
    const response=name==="lost"?"lost":name==="unsent"?
      packet(sample?.[op],reply(503,data)):reply(503,data);
    d.lists.push(catalog());
    if(op==="upload"){d.posts.push(response);d.upload(a);}
    else {d.deletes.push(response);d.remove();}
    await d.tick(100);
    const {toast}=d.snap();
    await d.tick(19900);
    report[op+name]={...d.snap(),toast};
  }
}
for(const mode of ["sync","async","oldRead","switch","same","owner","fail","listFail","second","draft","active"]) {
  const d=await desk();
  const slow=defer(),older=defer();
  if(mode==="oldRead") {
    d.texts.push(older.wait);
    d.reader.loadBook(a);
    await flush();
  }
  if(mode==="async") {
    d.posts.push(packet(sample?.start,queued()));
    d.gets.push(packet(sample?.progress,result(job("j1",{status:"queued",availability:"unpublished"}))),
      packet(sample?.end,result(job("j1"))));
  } else d.posts.push(ready());
  d.lists.push(mode==="listFail"?reply(503,{}):catalog());
  if(["owner","switch","draft","second"].includes(mode))d.texts.push(slow.wait);
  else if(mode==="fail")d.texts.push(reply(503,{}));
  else d.texts.push(content(a,mode==="same"?"旧正文":"新正文"));
  d.upload(a);
  await d.tick(4100);
  if(mode==="switch"){
    d.texts.push(content(b,"乙正文"));
    await d.library.setSelectedBook(b);
    d.get("problem").value="新书稿";
  }
  if(mode==="owner"){
    d.clearAccountState();
    d.state.currentUser={username:"另一个人"};
    d.state.selectedBook=a;
    d.state.bookFullText="另账号正文";
    d.get("problem").value="另账号问题";
  }
  if(mode==="draft")d.get("problem").value="改过的稿";
  if(mode==="second"){
    d.posts.push(reply(200,{ok:true,...job("j2")}));
    d.lists.push(catalog());
    d.texts.push(content(a,"第三份"));
    d.upload(a);
    await flush();
  }
  if(mode==="fail"||mode==="active"){
    report[mode+"First"]=d.snap();
    d.texts.push(content(a,"再读正文"));
    d.get("book-list").querySelectorAll(".book-select").find(t=>t.dataset.name===a).click();
  }
  slow.resolve(content(a,"新正文"));
  older.resolve(content(a,"原始迟到"));
  await flush();
  report[mode]=d.snap();
}
{
  const d=await desk();
  const slow=defer();
  d.posts.push(slow.wait);
  d.upload(a);
  d.texts.push(content(b,"乙正文"));
  await d.library.setSelectedBook(b);
  d.get("problem").value="新书稿";
  d.lists.push(catalog());
  slow.resolve(ready());
  await flush();
  report.moved=d.snap();
}
console.log(JSON.stringify(report));
