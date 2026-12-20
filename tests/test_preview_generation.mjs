import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {test} from "node:test";

const source=fs.readFileSync("static/js/page-preview.js","utf8");
const idle=()=>new Promise(resolve=>setImmediate(resolve));
const first="甲.pdf", second="乙.pdf";

async function reader() {
  const calls=[], revoked=[], nodes=new Map(), document=new EventTarget();
  class Element extends EventTarget {
    hidden=false; disabled=false; textContent=""; src="";
    classList=Object.assign(new Set(),{remove(name){this.delete(name);},contains(name){return this.has(name);}});
    constructor(key){super();this.key=key;}
    click(){if(!this.disabled)this.dispatchEvent(new Event("click"));}
    removeAttribute(key){this[key]="";}
    setAttribute(key,value){this[key]=value;}
    cloneNode(){return new Element(this.key);}
    replaceWith(other){nodes.set(this.key,other);}
  }
  const get=name=>{
    if(!nodes.has(name))nodes.set(name,new Element(name));
    return nodes.get(name);
  };
  document.querySelector=sel=>get(sel==="#close-page-sheet"?"closePageSheetBtn":sel);
  const state={selectedBook:first,currentUser:{},bookLoadToken:1,bookSwitchToken:1,
    bookPageCurrent:1,bookPageTotal:4,progress:741,draft:"保留",pageStructBlocks:[]};
  const fetch=(path,opts={})=>new Promise((resolve,reject)=>{
    const u=new URL(path,"https://offline.invalid");
    assert.equal(u.origin,"https://offline.invalid");
    assert.equal(opts.method??"GET","GET");
    // A response may finish after cancellation, including while the body is being read.
    calls.push({options:opts,url:u.pathname,doc:u.searchParams.get("doc_id"),page:u.searchParams.get("page"),
      signal:opts.signal,fail:()=>reject(Error("late")),ok:(value,status=true,version=null)=>resolve({
        headers:{get:name=>name==="X-Document-Version"?version:null},
        ok:status,json:async()=>({ok:true,pages:value,blocks:[value]}),blob:async()=>value,
      })});
  });
  const context=vm.createContext({document,URLSearchParams,AbortController,fetch,
    URL:{createObjectURL:value=>"blob:"+value,revokeObjectURL:s=>revoked.push(s)}});
  const module=new vm.SourceTextModule(source,{context});
  const names=source.match(/import\s*\{([^{}]+)\}\s*from "\.\/state\.js"/)[1].split(",").map(s=>s.trim()).filter(Boolean);
  await module.link(path=>path==="./reading-layout.js" ? new vm.SyntheticModule(["paintPageBlocks"],function(){
    this.setExport("paintPageBlocks",(el,blocks)=>{el.textContent=blocks.join("\n\n")});
  },{context}) : new vm.SyntheticModule(names,function(){
    for(const k of names)this.setExport(k,k==="state"?state:get(k));
  },{context}));
  await module.evaluate();
  module.namespace.bindOriginalPage();
  const request=(kind,i=-1)=>calls.filter(x=>x.url==="/book/"+kind).at(i);
  const click=key=>get(key).click();
  const show=()=>click("viewOriginalBtn");
  const close=()=>click("closePageSheetBtn");
  const change=(book=first)=>{
    document.dispatchEvent(new Event("reader-loading"));
    state.selectedBook=book; state.bookLoadToken++; state.bookSwitchToken++;
  };
  const pair=()=>[request("structure"),request("page")];
  const valid=()=>{
    assert.equal(state.progress,741);
    assert.equal(state.draft,"保留");
    assert.ok(calls.every(c=>["/book/pages","/book/structure","/book/page"].includes(c.url)));
  };
  return {get,state,document,info:module.namespace.refreshPageInfo,click,show,close,change,calls,
    pair,request,valid,revoked};
}

for(const mode of ["hold","same","turn","reject","old-last","plain"]) {
  test("page "+mode,async()=>{
    const r=await reader(), el=r.get("pageStructureEl");
    r.show();
    const old=r.pair();
    if(mode==="plain"){
      old.forEach(c=>c.ok("旧"));await idle();r.click("pageStructureBtn");
      assert.equal(el.hidden,false);
    }
    if(mode==="turn"){
      r.click("pageNextBtn");r.click("pagePrevBtn");
    } else {
      r.close();
      if(mode!=="same"){
        r.change();const load=r.info(first);r.request("pages").ok(4);await load;
      }
      r.show();
    }
    const current=r.pair();
    assert.ok(old.concat(current).every(c=>c.page==="1" && c.doc===first));
    const previous=()=>old.forEach(c=>mode==="reject"?c.fail():c.ok("旧"));
    if(mode!=="old-last" && mode!=="reject"){
      previous();await idle();r.click("pageStructureBtn");
      assert.ok(!el.textContent.includes("旧") || el.hidden,"older structure visible under new book");
      assert.equal(el.textContent,"");
      assert.equal(r.get("pageStructureBtn").disabled,true);
      assert.ok(!r.get("pageSheetImg").src);
    }
    current.forEach(c=>c.ok("新"));await idle();
    if(mode==="old-last" || mode==="reject"){previous();await idle();}
    r.click("pageStructureBtn");
    assert.equal(el.textContent,"新");
    assert.equal(el.hidden,false);
    assert.ok(!r.get("pageSheetMeta").textContent.includes("失败"));
    assert.equal(r.get("pageSheetImg").src,"blob:新");
    assert.equal(r.calls.filter(x=>x.url==="/book/page").length,mode==="turn"?3:2);
    assert.equal(r.calls.filter(x=>x.url==="/book/structure").length,mode==="turn"?3:2);
    r.close();assert.ok(r.revoked.includes("blob:新"));r.valid();
  });
}

for(const mode of ["account","book","version","close","loading"]){
  test("detached "+mode,async()=>{
    const r=await reader();
    r.show();const stale=r.pair();
    if(mode==="account")r.state.currentUser={};
    if(mode==="book")r.state.selectedBook=second;
    if(mode==="version")r.state.bookLoadToken++;
    if(mode==="close")r.close();
    if(mode==="loading")r.change();
    stale[0].ok("旧");stale[1].fail();await idle();
    assert.equal(r.get("pageStructureEl").textContent,"");
    assert.ok(!r.get("pageSheetMeta").textContent.includes("失败"));
    if(mode==="close" || mode==="loading")assert.ok(stale.every(x=>x.signal?.aborted));
    r.valid();
  });
}

test("late image error after a new page loads",async()=>{
  const r=await reader();
  r.show();r.pair().forEach(c=>c.ok("旧"));await idle();
  const old=r.get("pageSheetImg");
  r.close();r.show();r.pair().forEach(c=>c.ok("新"));await idle();
  old.dispatchEvent(new Event("error"));
  assert.ok(!r.get("pageSheetMeta").textContent.includes("失败"));
  r.get("pageSheetImg").dispatchEvent(new Event("error"));
  assert.match(r.get("pageSheetMeta").textContent,/失败/);r.valid();
});

for(const mode of ["failure","ABA","owner","again","zero","negative","version","late-body"]){
  test("count "+mode,async()=>{
    const r=await reader(), old=r.info(first), stale=r.request("pages");
    if(mode==="owner")r.state.currentUser={};
    else if(mode==="version")r.state.bookLoadToken++;
    else if(mode!=="again"){
      r.change(second);
      if(mode==="ABA"){
        const interim=r.info(second);r.request("pages").ok(3);await interim;
        r.change(first);
      }
    }
    if(mode==="late-body")stale.ok(8);
    if(mode!=="version" && mode!=="owner"){
      const latest=r.info(r.state.selectedBook);r.request("pages").ok(5);await latest;
    }
    const snapshot=[r.state.bookPageTotal,r.get("viewOriginalBtn").disabled,r.get("viewOriginalBtn").hidden];
    if(mode==="failure")stale.fail();
    else stale.ok(mode==="zero"?0:mode==="negative"?-2:9);
    await old;
    assert.deepEqual([r.state.bookPageTotal,r.get("viewOriginalBtn").disabled,r.get("viewOriginalBtn").hidden],snapshot);
    assert.equal(snapshot[0],mode==="version"||mode==="owner"?0:5);r.valid();
  });
}
for(const value of [0,-1,1.5,"fail",5]) {
  test("current count "+value,async()=>{
    const r=await reader(), done=r.info(first);
    const req=r.request("pages");
    if(value==="fail")req.fail();else req.ok(value);
    await done;
    assert.equal(r.state.bookPageTotal,value===5?5:0);
    assert.equal(r.get("viewOriginalBtn").disabled,value!==5);
    r.show();assert.equal(r.calls.length,value===5?3:1);r.valid();
  });
}

const rev="a".repeat(64), next="b".repeat(64);
for(const [label,version] of [["changed",next],["missing",null],["invalid","a"]]) {
  test("mismatching page count "+label,async()=>{
    const r=await reader();
    const count=r.info(first,rev);
    r.request("pages").ok(7,true,version);
    await count;
    assert.equal(r.state.bookPageTotal,0);
    assert.equal(r.get("viewOriginalBtn").disabled,true);
    r.show();assert.equal(r.calls.length,1);
  });
  test("mismatching structure and image "+label,async()=>{
    const r=await reader();
    const count=r.info(first,rev);
    r.request("pages").ok(7,true,rev);await count;r.show();
    for(const call of r.pair())call.ok("异版",true,version);
    await idle();
    assert.equal(r.get("pageStructureEl").textContent,"");
    assert.equal(r.get("pageStructureBtn").disabled,true);
    assert.equal(r.get("pageSheetImg").src,"");
    assert.match(r.get("pageSheetMeta").textContent,/失败|无法/);
  });
}
test("the reader revision travels with all three requests",async()=>{
  const r=await reader();
  const count=r.info(first,rev);
  r.request("pages").ok(2,true,rev);await count;
  r.show();
  const firstOpen=r.pair();
  r.close();
  r.change();
  const changed=r.info(first,next);
  r.request("pages").ok(2,true,next);await changed;
  r.show();firstOpen.forEach(c=>c.ok("旧",true,rev));await idle();
  assert.equal(r.get("pageStructureEl").textContent,"");
  assert.equal(r.get("pageSheetImg").src,"");
  r.pair().forEach(c=>c.ok("新",true,next));await idle();
  assert.equal(r.get("pageStructureEl").textContent,"新");
  assert.equal(r.get("pageSheetImg").src,"blob:新");
  assert.deepEqual(r.calls.map(c=>new Headers(c.options.headers).get("X-Document-Version")),
    [rev,rev,rev,next,next,next]);
  r.valid();
});
test("page count can establish the preview revision on its own",async()=>{
  const r=await reader();
  const count=r.info(first);
  r.request("pages").ok(2,true,rev);await count;
  r.show();
  assert.ok(r.pair().every(c=>new Headers(c.options.headers).get("X-Document-Version")===rev));
});
for(const status of [403,409,503]) {
  test("rejection "+status+" cannot replace a newer open",async()=>{
    const r=await reader();
    const count=r.info(first,rev);
    r.request("pages").ok(2,true,rev);await count;
    r.show();const old=r.pair();
    r.close();r.show();r.pair().forEach(c=>c.ok("新",true,rev));await idle();
    old.forEach(c=>c.ok(status,false,null));await idle();
    assert.equal(r.get("pageStructureEl").textContent,"新");
    assert.equal(r.get("pageSheetImg").src,"blob:新");
    assert.ok(!r.get("pageSheetMeta").textContent.includes("失败"));
    r.valid();
  });
}
