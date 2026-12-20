import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const tick = () => new Promise(resolve => setImmediate(resolve));
async function waitFor(test) {
  for (let i=0;i<500;i++) {
    if (test()) return;
    await tick();
  }
  assert.fail("condition did not settle");
}

class El extends EventTarget {
  constructor(name="div") {
    super();
    this.name=name;
    this.children=[];
    this.dataset={};
    this.style={setProperty(){}};
    this.attrs={};
    this.className="";
    this.classList={
      contains:c=>this.className.split(" ").includes(c),
      toggle:(c,on)=>{
        const set=new Set(this.className.split(" "));
        if (on) set.add(c); else set.delete(c);
        this.className=[...set].join(" ");
      },
      add:c=>this.classList.toggle(c,true),
      remove:c=>this.classList.toggle(c,false)
    };
    this.clientWidth=900;
  }
  getBoundingClientRect(){return {left:0,top:0,width:900,right:900,height:800}}
  get textContent(){return (this.text||"")+this.children.map(x=>x.textContent).join("")}
  set textContent(value){this.text=value;this.children=[]}
  set innerHTML(value){
    this.textContent=value;
    if (value.includes("<article")) {
      const meta=new El("span");
      meta.className="view-meta";
      this.append(new El("article"),new El("input"),meta,new El("output"));
    }
    if (value.includes("retry-notes")) {
      const button=new El("button");
      button.className="retry-notes";
      this.append(button);
    }
  }
  setAttribute(k,v){this.attrs[k]=v}
  toggleAttribute(k,v){this.attrs[k]=v}
  append(...nodes){for (const el of nodes) this.appendChild(el)}
  appendChild(el){el.parentElement=this;this.children.push(el);return el}
  replaceChildren(...nodes){this.textContent="";this.append(...nodes)}
  prepend(el){el.parentElement=this;this.children.unshift(el)}
  remove(){const p=this.parentElement;if(p) p.children=p.children.filter(el=>el!==this)}
  matches(sel){
    if (sel.startsWith(".")) return this.classList.contains(sel.slice(1));
    if (sel.includes("data-note-id")) return this.dataset.noteId &&
      (!sel.includes("=") || sel.includes('"'+this.dataset.noteId+'"'));
    if (sel==="button.active") return this.name==="button" && this.classList.contains("active");
    return this.name===sel;
  }
  querySelectorAll(sel){return this.children.flatMap(c=>[...(c.matches(sel)?[c]:[]),...c.querySelectorAll(sel)])}
  querySelector(sel){return this.querySelectorAll(sel)[0]||null}
  focus(){}
  scrollIntoView(){}
  click(){if (!this.disabled){this.dispatchEvent(new Event("click"));this.onclick?.()}}
}
const id=k=>data[k][1].note.id;
const a=id("a"), b=id("b");
async function app() {
  const elements=new Map(),document=new EventTarget(),calls=[],queue=[],stored=new Map();
  const $=s=>{
    if(!elements.has(s)) elements.set(s,new El());
    return elements.get(s);
  };
  document.querySelector=$;
  document.createElement=name=>new El(name);
  const event=(k,d)=>document.dispatchEvent(new CustomEvent(k,{detail:d}));
  let drop;
  const noop=class{observe(){}};
  const context=vm.createContext({
    document,window:new EventTarget(),Event,CustomEvent,AbortController,TextEncoder,
    ResizeObserver:noop,MutationObserver:noop,crypto:globalThis.crypto,setTimeout,clearTimeout,
    getComputedStyle:()=>({fontSize:"16px"}),
    sessionStorage:{getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)},
    onDrop:f=>{drop=f},fetch:async (path,opts={})=>{
      calls.push([path,opts.method||"GET",opts.body]);
      const pair=await queue.shift();
      if(!pair) throw new Error("DO-NOT-SHOW");
      const [status,value]=pair;
      return {ok:status>=200 && status<300,status,json:async()=>structuredClone(value)};
    }
  });
  const stubs={
    "illustrations.js":"export const icon=()=>''",
    "docking.js":'export const contains=()=>true,bindDocking=(el,id,fn)=>onDrop(fn),bindChoices=()=>()=>{},bindColumns=()=>({order:[],arrange(){}}),action=c=>{const b=document.createElement("button");b.className=c;return b}',
    "library.js":"export const setSelectedBook=()=>{}",
    "position.js":"export const trackPosition=(a,b,c,d,f)=>({ready(){f(0)},dispose(){}})",
    "reader.js":"export const paintReadingView=()=>{},extendReadingWindow=()=>{}",
    "note-links.js":"export const paintNote=(el,note)=>{el.textContent=note.body}",
    "markdown.js":"export const escapeHtml=String,paintRich=(el,raw)=>{el.textContent=raw}"
  };
  const modules=new Map();
  function module(key){
    const name=key.slice(2);
    assert.ok(Object.hasOwn(stubs,name)||["state.js","notes.js","workbench.js","split-layout.js","reading-view.js","reading-layout.js"].includes(name));
    if(!modules.has(key)) modules.set(key,new vm.SourceTextModule(stubs[name]??readFileSync("static/js/"+name,"utf8"),{context,identifier:key}));
    return modules.get(key);
  }
  async function use(key){
    const entry=module(key);
    if(entry.status==="unlinked")await entry.link(module);
    await entry.evaluate();
    return entry.namespace;
  }
  const {state,prepareStorage}=await use("./state.js");
  const notes=await use("./notes.js");
  $("#reader").append($("#reader .bar"));
  const bench=await use("./workbench.js");
  const user={id:"1",username:"one"};
  await prepareStorage(user);
  state.currentUser=user;
  state.selectedBook="原册";
  state.currentSessionId="一";
  state.lastQuestionText="原题";
  state.lastAnswerText="原稿";
  notes.bindNoteSheet();
  bench.bindWorkbench(()=>{});
  event("view-catalog",{kind:"book",items:[{name:"原册"},{name:"乙册"}]});
  event("book-changed");
  const list=$("#notes-list"),reader=$("#reader"),save=document.createElement("button");
  const captured={title:"原题",body:"## 问题\n\n原题\n\n## 回答\n\n原稿",doc_id:"原册"};
  save.addEventListener("click",()=>notes.saveNote(captured,save,()=>true));
  const button=k=>list.querySelectorAll("[data-note-id]").find(el=>el.dataset.noteId===k);
  const send=(...args)=>queue.push(...args.map(x=>typeof x==="string"?data[x]:x));
  const load=r=>{send(r);return notes.refreshNotes()};
  const choose=(k,r)=>{send(r);button(k).parentElement.querySelector(".manage-entry").click()};
  const status=()=>$("#notes-status").textContent;
  const body=()=>$("#note-sheet-body").textContent;
  const open=()=>$("#note-sheet").classList.contains("open");
  const tabs=()=>reader.querySelectorAll(".view-tab").filter(b=>b.dataset.kind==="note");
  const pane=()=>reader.querySelector(".companion");
  const different=kind=>{
    if(kind==="account"){
      event("account-clearing");
      state.currentUser={id:2,username:"two"};
    }else if(kind==="book"){
      state.selectedBook="乙册";
      state.bookSwitchToken++;
      event("book-changed");
    }else if(kind==="session") state.currentSessionId="二";
    else if(kind==="close")$("#close-note-sheet").click();
  };
  async function tab(key){
    const ref=button(key).dataset.noteRef;
    send(key===a?"detail_a":"detail_b");
    drop({key:JSON.stringify(["note",ref])},450,50).run();
    await tick();
    assert.equal(tabs().length,1);
    assert.equal(pane().querySelector("article").textContent,key===a?"a":"b");
  }
  return {state,notes,list,reader,save,button,send,load,choose,status,open,body,tabs,pane,different,tab,calls,queue};
}

const tests={};
const legacy=notes=>[200,{ok:true,notes}];
for(const [name,packet,pattern,count] of [
  ["empty","empty",/还没有笔记/,0],
  ["all-bad","all",/1 份.*未能读取/,0],
  ["mixed","mixed",/1 份.*未能读取/,2],
  ["limit","limit",/未扫完/,1],
  ["legacy",legacy([]),/范围未知/,0],
  ["legacy-good",legacy(data.mixed[1].notes),/范围未知/,2],
  ["broken-response",[200,{...data.empty[1],skipped:-1}],/加载失败/,0],
  ["invalid-status",[200,{ok:false,notes:[]}],/加载失败/,0]
])tests[name]=async e=>{
  await e.load(packet);
  assert.equal(e.calls.length,1);
  assert.equal(e.calls[0][0],"/notes?limit=200");
  assert.equal(e.list.querySelectorAll("[data-note-id]").length,count);
  assert.match(e.list.textContent,pattern);
  if(name!=="empty"){
    assert.doesNotMatch(e.list.textContent,/还没有笔记/);
    assert.ok(e.list.querySelector(".retry-notes"));
  }
};
tests.retry=async e=>{
  await e.load("io");
  assert.match(e.list.textContent,/加载失败/);
  e.send("mixed");
  e.list.querySelector(".retry-notes").click();
  await waitFor(()=>e.button(a));
  assert.equal(e.calls.length,2);
  assert.match(e.list.textContent,/未能读取/);
};
for(const [name,reply] of [["bad-detail","bad"],["read-io","read_io"],["wrong-id","detail_a"]]){
  tests[name]=async e=>{
    await e.load("mixed");
    e.choose(a,"detail_a");
    await tick();
    assert.equal(e.body(),"a");
    e.choose(b,reply);
    await tick();
    assert.equal(e.open(),false);
    assert.equal(e.body(),"");
    assert.equal(e.state.openNotePath,"");
    assert.match(e.status(),/读取失败|无法读取/);
    assert.equal(e.calls.length,3);
  };
}
for(const name of ["race","close","book","account"])tests[name]=async e=>{
  await e.load("mixed");
  const slow=Promise.withResolvers();
  e.choose(a,slow.promise);
  if(name==="race")e.choose(b,"detail_b");
  else e.different(name);
  await tick();
  slow.resolve(data.detail_a);
  await tick();
  assert.equal(e.body(),name==="race"?"b":"");
  assert.equal(e.open(),name==="race");
  assert.equal(e.calls.length,name==="race"?3:2);
};
tests["edit-race"]=async e=>{
  await e.load("mixed");
  const slow=Promise.withResolvers();
  e.choose(a,slow.promise);
  await tick();
  e.notes.cancelNoteRead();
  slow.resolve(data.detail_a);
  await tick();
  assert.equal(e.open(),false);
  assert.equal(e.body(),"");
  assert.equal(e.status(),"");
};
tests["list-race"]=async e=>{
  const slow=Promise.withResolvers();
  const old=e.load(slow.promise);
  await e.load("mixed");
  slow.resolve(data.empty);
  await old;
  assert.ok(e.button(a));
};
for(const [name,reply,pattern] of [
  ["failed","collision",/保存失败/],["lost","after",/未确认/],["network",null,/未确认/],
  ["invalid","invalid",/不能为空|内容有误/],["save-broken",[200,{ok:"true",note:{id:"x"}}],/未确认/]
]) tests[name]=async e=>{
  e.send(reply);
  e.save.click();
  await tick();
  assert.equal(e.calls.length,1);
  assert.match(e.status(),pattern);
  assert.equal(e.state.lastAnswerText,"原稿");
  assert.equal(e.state.lastQuestionText,"原题");
  assert.ok(!e.save.disabled);
};
for(const name of ["double","save-refresh"])tests[name]=async e=>{
  const slow=Promise.withResolvers();
  e.send(slow.promise,name==="double"?"mixed":"io","detail_a");
  e.save.click();
  if(name==="double") e.save.dispatchEvent(new Event("click"));
  assert.equal(e.calls.length,1);
  const payload=JSON.parse(e.calls[0][2]);
  assert.equal(payload.body,"## 问题\n\n原题\n\n## 回答\n\n原稿");
  assert.equal(payload.doc_id,"原册");
  slow.resolve(data.a);
  await waitFor(()=>e.open());
  assert.equal(e.body(),"a");
  assert.match(e.list.textContent,name==="double"?/未能读取/:/加载失败/);
  assert.ok(!e.save.disabled);
  assert.deepEqual(e.calls.map(c=>c.slice(0,2)),[["/notes","POST"],["/notes?limit=200","GET"],["/notes/"+encodeURIComponent(a),"GET"]]);
};
for(const name of ["save-book","save-account","save-select","save-close","save-session"])tests[name]=async e=>{
  await e.load("mixed");
  const slow=Promise.withResolvers();
  e.send(slow.promise);
  e.save.click();
  if(name==="save-select")e.choose(b,"detail_b");
  else e.different(name.slice(5));
  await tick();
  slow.resolve(data.a);
  await tick();
  assert.equal(e.calls.length,name==="save-select"?3:2);
  assert.equal(e.body(),name==="save-select"?"b":"");
  assert.ok(!e.save.disabled);
};
for(const name of ["tabs-partial","tabs-io","tabs-damage","tabs-empty","tabs-account","tabs-recover"])tests[name]=async e=>{
  const key=data.limit[1].notes[0].id===a?b:a;
  await e.load("mixed");
  await e.tab(key);
  const prev=e.pane();
  const before=e.calls.length;
  if(name==="tabs-account") e.different("account");
  else await e.load({"tabs-io":"io","tabs-empty":"empty","tabs-damage":"all"}[name]||"limit");
  const keep=!["tabs-empty","tabs-account"].includes(name);
  assert.equal(e.tabs().length,keep?1:0);
  assert.notEqual(e.pane(),prev);
  assert.equal(e.calls.length,before+Number(name!=="tabs-account"));
  if(keep){
    assert.equal(e.tabs()[0].attrs["aria-pressed"],"true");
    assert.match(e.pane().textContent,/未核实|未确认/);
    assert.ok(e.pane().querySelector("button"));
  }
  if(name==="tabs-recover"){
    e.send(key===a?"detail_a":"detail_b");
    e.pane().querySelector("button").click();
    await tick();
    assert.equal(e.pane().querySelector("article").textContent,key===a?"a":"b");
    assert.equal(e.calls.length,before+2);
  }
};
tests.selection=async e=>{
  await e.load("mixed");
  await e.tab(a);
  const original=e.pane();
  await e.load("mixed");
  assert.equal(e.pane(),original);
  assert.equal(e.tabs()[0].attrs["aria-pressed"],"true");
  assert.equal(e.calls.length,3);
};
tests["no-flag"]=async e=>{
  await e.load([200,{notes:data.mixed[1].notes}]);
  assert.ok(e.button(a));
  assert.equal(e.list.querySelector("button"),e.button(data.mixed[1].notes[0].id));
  e.choose(a,[200,{ok:true,note:{title:"旧笔记",body:"旧正文"}}]);
  await tick();
  assert.equal(e.body(),"旧正文");
};
for(const name of ["tabs-legacy","tabs-detail"])tests[name]=async e=>{
  await e.load("mixed");
  await e.tab(a);
  const prev=e.pane();
  if(name==="tabs-detail"){e.choose(a,"bad");await tick()}
  else await e.load(legacy([]));
  assert.equal(e.tabs().length,1);
  assert.notEqual(e.pane(),prev);
  assert.equal(e.calls.length,3);
};
tests["list-account"]=async e=>{
  const slow=Promise.withResolvers();
  const old=e.load(slow.promise);
  e.different("account");
  await e.load("empty");
  slow.resolve(data.mixed);
  await old;
  assert.equal(e.button(a),undefined);
};
tests["detail-list"]=async e=>{
  await e.load("mixed");
  const slow=Promise.withResolvers();
  e.choose(a,slow.promise);
  await e.load("all");
  slow.resolve(data.detail_a);
  await tick();
  assert.equal(e.body(),"");
};
tests["save-late-load"]=async e=>{
  await e.load("mixed");
  const slow=Promise.withResolvers();
  e.send("a",slow.promise);
  e.save.click();
  await tick();
  e.choose(b,"detail_b");
  slow.resolve(data.mixed);
  await waitFor(()=>!e.save.disabled);
  assert.equal(e.body(),"b");
  assert.equal(e.calls.length,4);
};
for(const name of ["tab-over-modal","stale-status","save-to-tab"])tests[name]=async e=>{
  await e.load("mixed");
  const slow=Promise.withResolvers();
  if(name==="tab-over-modal")e.choose(a,slow.promise);
  else { e.send(slow.promise); e.save.click() }
  if(name==="stale-status") e.different("session");
  else await e.tab(b);
  slow.resolve(name==="tab-over-modal"?data.detail_a:data.a);
  await tick();
  assert.doesNotMatch(e.status(),/正在保存|正在读取/);
  assert.equal(e.body(),"");
  assert.equal(e.calls.length,name==="stale-status"?2:3);
};
tests["save-exact"]=async e=>{
  e.send("exact","saved_list","saved_detail");
  e.save.click();
  await waitFor(()=>e.open());
  assert.deepEqual(JSON.parse(e.calls[0][2]),data.payload);
  assert.equal(e.body(),data.payload.body);
  assert.match(e.status(),/已保存/);
  assert.match(e.list.textContent,/未能读取/);
  assert.equal(e.calls.length,3);
  assert.equal(e.calls[2][0],"/notes/"+encodeURIComponent(id("exact")));
};
const result={};
for(const [name,run] of Object.entries(tests)){
  try{
    const e=await app();
    await run(e);
    assert.ok(e.calls.every(([url])=>url.startsWith("/notes")));
    assert.doesNotMatch(e.list.textContent+e.status()+e.body(),/DO-NOT-SHOW/);
    result[name]=true;
  }catch(err){result[name]=String(err.stack).split("\n").slice(0,6).join(" ").slice(0,300)}
}
console.log(JSON.stringify(result));
