import assert from "node:assert/strict";
import {createHash, webcrypto} from "node:crypto";
import fs from "node:fs";
import vm from "node:vm";

const sha=text=>createHash("sha256").update(text).digest("hex");
const cut=(text,a,b)=>[...text].slice(a,b).join("");
const doc="D.pdf", sid="s";
const next=()=>new Promise(ok=>setImmediate(ok));
export {cut,desk,locationFor,sha,turn};

function surface() {
  const nodes=new Map();
  class Element extends EventTarget {
    constructor(tag) {
      super();
      Object.assign(this,{tag,children:[],dataset:{},attrs:{},value:"",hidden:false,
        classList:{toggle(){},add(){},remove(){}}});
    }
    get childNodes() { return this.children; }
    get firstChild() { return this.tag==="text" ? null : this.children[0]; }
    get textContent() { return this.children.map(c=>typeof c==="string"?c:c.textContent).join(""); }
    set textContent(s) { this.replaceChildren(this.tag==="mark"?document.createTextNode(s):s); }
    append(...parts) {
      this.children.push(...parts);
      for (const node of parts) if (typeof node!=="string") node.parentNode=this;
    }
    appendChild(node) { this.append(node); }
    replaceChildren(...parts) { this.children=[];this.append(...parts); }
    replaceWith(...parts) {
      const list=this.parentNode.children;
      assert.ok(list.includes(this));
      list.splice(list.indexOf(this),1,...parts);
      for (const node of parts) if (typeof node!=="string") node.parentNode=this.parentNode;
    }
    contains(child) { return child===this || this.children.includes(child); }
    before(node) { nodes.set(node.id,node); }
    setAttribute(k,v) { this.attrs[k]=String(v); }
    getAttribute(k) { return this.attrs[k]; }
    querySelector() { return null; }
    querySelectorAll(q) { return q===".book-node"?this.children:[]; }
    focus() { document.activeElement=this; }
    scrollIntoView() { this.parentNode.scrollTop=579; }
  }
  function get(id) {
    if (id==="evidence-hit") return get("evidence-body").children.find(n=>n.id===id);
    if (!nodes.has(id)) nodes.set(id,new Element(id));
    return nodes.get(id);
  }
  const document=Object.assign(new EventTarget(),{
    getElementById:get,querySelector:s=>get(s.slice(1)),querySelectorAll:()=>[],
    getSelection:()=>null,createElement:t=>new Element(t),createTextNode:s=>Object.assign(new Element("text"),{textContent:s})
  });
  return {document,get};
}

function locationFor(id,page,book,start,end,name=doc) {
  return {ok:true,doc_id:name,chunk_id:id,page,start,end,char_count:[...book].length,
    span_sha256:sha(cut(book,start,end))};
}

async function desk(book,locators) {
  const {document,get}=surface();
  const logs={lookups:[],history:0,runs:0,posts:[],manual:0};
  const main=Object.values(locators)[0].doc_id;
  const ctx={book,locators,logs,document,get,messages:[]};
  async function fetch(url,init={}) {
    if (init.method==="POST") {
      logs.posts.push([url,JSON.parse(init.body)]);
      return {ok:false,status:409,headers:{get:n=>n==="X-FinRAG-Evidence-Error"?"stale":null}};
    }
    const u=new URL(url,"https://desk.invalid/"), name=u.searchParams.get("doc_id");
    if (u.pathname==="/book/section") {
      logs.manual++;
      return {ok:true,json:async()=>({ok:true,doc_id:name,page:3,section_id:"3",text:"当前版本"})};
    }
    const id=u.searchParams.get("chunk_id");
    logs.lookups.push([u.pathname,name,id]);
    const data=ctx.locators[id], status=ctx.status;
    if (ctx.hold) await ctx.hold;
    return {ok:!status,status:status||200,json:async()=>data};
  }
  const context=vm.createContext({document,fetch,crypto:webcrypto,URLSearchParams,TextEncoder,Event,
    MessageEvent,CustomEvent,AbortController,EventTarget,ResizeObserver:class {observe() {}},
    setTimeout(){},matchMedia:()=>Object.assign(new EventTarget(),{matches:false})});
  context.window=context;
  const stubs={
    "chat-render":"activeRunCount isRunActive renderRun syncComposer paintRun pruneRuns renderSourcesFor schedulePaint syncLastAnswer updateJumpButton",
    "scope":"renderScopeChips shortBookName",library:"showToast",auth:"showAuthGate",
    notes:"refreshNotes","page-preview":"refreshPageInfo",
    sessions:"createSessionForBook fetchMessages refreshSessionTree receiptFailure reconcileRun"
  };
  const overrides={shortBookName:x=>x,fetchMessages:async id=>{
    logs.history++;assert.equal(id,sid);
    if (ctx.wait) await ctx.wait;
    return ctx.messages;
  }};
  const modules=new Map();
  function load(key) {
    if (modules.has(key)) return modules.get(key);
    const names=stubs[key]?.split(" ");
    const mod=names ? new vm.SyntheticModule(names,function(){
      for (const name of names) this.setExport(name,overrides[name]||(()=>{}));
    },{context}) : new vm.SourceTextModule(fs.readFileSync("static/js/"+key+".js","utf8"),{context});
    modules.set(key,mod);
    return mod;
  }
  for (const key of ["evidence-model","chat","evidence"]) {
    const mod=load(key);
    if (mod.status==="unlinked") await mod.link(id=>load(id.replace(/^\.\//,"").slice(0,-3)));
    await mod.evaluate();
  }
  Object.assign(ctx,load("state").namespace,load("evidence-model").namespace,load("evidence").namespace);
  const {state,readerBody,readerMeta,form,input,runs}=ctx;
  const set=runs.set.bind(runs);
  runs.set=(k,v)=>{logs.runs++;return set(k,v);};
  Object.assign(state,{currentUser:{username:"合成甲"},selectedBook:main,currentSessionId:sid,
    evidenceDoc:main,evidenceText:book,bookFullText:book,bookPageTotal:4,pendingPassage:"普通框选"});
  ctx.bookList.append({dataset:{book:main}});
  readerBody.textContent=book;
  readerMeta.textContent="原始字数";
  input.value="普通草稿";
  const submit=[];
  form.addEventListener=(name,fn,capture)=>{if (name==="submit") submit[capture?0:1]=fn;};
  form.dispatchEvent=e=>{ctx.sent=submit[1](e);};
  load("chat").namespace.bindFollowups();
  load("chat").namespace.bindComposer();
  ctx.bindEvidenceSync();
  ctx.press=async()=>{
    ctx.sent=null;
    submit[0](new Event("submit"));
    await ctx.sent;
    await next();
  };
  return ctx;
}

async function turn(c,turnId="t",parent=null,window=null) {
  const raw="ok", sources=(parent?[c.locators.a]:Object.values(c.locators)).map(d=>{
    const text=window?.text??cut(c.book,d.start,d.end);
    return {id:d.chunk_id,chunk_id:d.chunk_id,doc_id:d.doc_id,page:d.page,provided:true,
      text,start:0,end:[...text].length,boundary:window?"page_window":"chunk",
      window_breaks:window?.breaks??[],version:sha(text),chunk_version:d.span_sha256};
  });
  const extra={};
  if (parent) {
    const s=sources[0];
    Object.assign(s,{id:"sub",origin:"selection",parent_source_id:s.id,text:"pq",end:2});
    Object.assign(extra,{parent_turn_id:parent.turn,selections:[{source_id:s.chunk_id,quote:s.text}]});
  }
  const hits=sources.map(({id,doc_id,page,text})=>({id,doc_id,page,text}));
  const record={version:1,turn_id:turnId,answer_version:sha(raw),sources,claims:[],...extra};
  const meta={evidence_v1:record};
  c.messages.push({role:"assistant",content:raw,hits,meta});
  const proof=await c.buildEvidenceModel({sid,turnId,raw,hits,record,meta,status:"history"});
  proof.currentTurn=()=>true;
  proof.confirmHistory=(messages,picks)=>c.confirmHistory(proof,messages,picks);
  if (parent) await c.verifyParents({proof,entries:[]},{done:Promise.resolve(parent)});
  assert.ok(proof.sources.every(e=>e.key));
  c.state.proof=proof;
  c.open=i=>c.openEvidence(c.state.proof.sources[i].hit);
  c.draft=()=>c.followDraft(c.state.proof);
  return proof;
}
