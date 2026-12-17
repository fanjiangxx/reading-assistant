import {test} from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

async function scenario(width){
  const document=new EventTarget(), window=new EventTarget(), nodes=new Map();
  const events=[], timers=new Map();
  let sync,sequence=0;
  class Element extends EventTarget {
    hidden=false; disabled=false; style={}; dataset={}; children=[]; isConnected=true;
    classList=Object.assign(new Set(),{remove(s){this.delete(s);},contains(s){return this.has(s);}});
    constructor(id){super();this.id=id;}
    contains(el){return el===this || this.children.some(e=>e.contains(el));}
    querySelector(q){return get(q);}
    querySelectorAll(){return [];}
    close(){this.open=false;}
    append(...items){this.children.push(...items);}
    replaceChildren(){this.children=[];}
    replaceWith(node){this.replacement=node;}
    removeAttribute(k){delete this[k];}
    setAttribute(k,v){this[k]=v;}
    matches(q){return q.includes("hover")&&this.hover || q.includes("focus")&&document.activeElement===this;}
    closest(q){return q==="#thread"?get("thread"):null;}
    getBoundingClientRect(){
      return this.id==="thread"?{top:72,bottom:340}:{top:220,bottom:238,left:40,width:34};
    }
    get offsetHeight(){return Math.min(210,parseFloat(this.style.maxHeight)||210);}
    get offsetWidth(){return Math.min(width-20,320);}
    focus(){
      if (this.hidden||this.disabled||gate.inert&&gate.contains(this))return;
      const prev=document.activeElement;
      if (prev===this)return;
      document.activeElement=this;
      prev?.onblur?.({relatedTarget:this});
      this.onfocus?.();
      const ev=new Event("focusin");
      Object.defineProperty(ev,"target",{value:this});
      document.dispatchEvent(ev);
    }
  }
  function get(id){if(!nodes.has(id))nodes.set(id,new Element(id));return nodes.get(id);}
  const gate=get("auth-gate"), submit=get("auth-submit"), username=get("auth-user"), pass=get("auth-pass");
  gate.append(username,pass,submit);
  Object.assign(document,{querySelector:q=>get(q.replace(/^#/,"")),querySelectorAll:()=>[],
    createElement:name=>new Element(name),getSelection:()=>null,documentElement:{clientWidth:width},
    body:get("BODY"),activeElement:get("BODY")});
  const state={currentUser:{username:"合成甲"},selectedBook:"本册",draft:"问题"};
  const stub={authGate:gate,authUser:username,authPass:pass,authSubmit:submit,authForm:get("auth-form"),
    authError:get("auth-error"),state,readPrefs:()=>({}),turnProofs:new WeakMap(),
    clearAccountState:()=>{state.currentUser=null;document.activeElement=document.body;},
    hitLocator:()=>"第 3 页",openEvidence:()=>events.push("open"),citeChipLabel:()=>"1"};
  const context=vm.createContext({document,window,innerWidth:width,innerHeight:width===320?700:870,
    AbortController,Event,Request,Headers,URL,location:new URL("https://offline.invalid/"),
    MutationObserver:class{constructor(fn){sync=fn;}observe(){}},
    clearTimeout:k=>timers.delete(k),setTimeout:f=>{timers.set(++sequence,f);return sequence;},
    fetch:()=>{events.push("fetch");throw Error("unexpected");}});
  async function load(key,expose){
    const source=fs.readFileSync("static/js/"+key+".js","utf8");
    const mod=new vm.SourceTextModule(source+"\nexport {"+expose+"};",{context});
    await mod.link(path=>{
      const entry=[...source.matchAll(/import\s*\{([^}]*)\}\s*from\s*"([^"]+)"/g)].find(m=>m[2]===path);
      const names=entry[1].split(",").map(s=>s.trim()).filter(Boolean);
      return new vm.SyntheticModule(names,function(){
        for(const k of names)this.setExport(k,stub[k]??(()=>{}));
      },{context});
    });
    await mod.evaluate();
    return mod.namespace;
  }
  const auth=await load("auth","checkIdentity");
  const desk=await load("desk","bindOverlays");
  const md=await load("markdown","renderCitation");
  desk.bindOverlays();sync();
  md.bindCitationPreview();
  const focus=()=>document.activeElement.id;
  const settle=()=>{for(const fn of timers.values())fn();timers.clear();sync();};
  const failed=code=>assert.throws(()=>auth.checkIdentity(code,code===409?"1":null),code===409?/更换/:/重新登录/);
  const box=get("cite-preview");
  const text="旧摘录".repeat(95);
  const hit={doc_id:state.selectedBook,text};
  const button=rich=>{
    if(rich){
      const slot=new Element("slot");
      md.renderCitation(slot,{hit,id:"r",page:3,raw:"[1]"},{hits:[hit]});
      return slot.replacement;
    }
    const b=new Element("cite");
    md.bindPreview(b,{source:{hit,title:hit.doc_id,info:{text}}});
    return b;
  };
  return {get,events,box,text,gate,button,focus,settle,failed,sync,state,document,username,submit,pass};
}

for(const width of [320,1480]){
  for (const code of [409,401]){
    test(width+" gate "+code,async()=>{
      const s=await scenario(width);
      s.failed(code);s.sync();
      assert.equal(s.gate.inert,false);
      assert.equal(s.focus(),code===409?"auth-submit":"auth-user");
      s.settle();
      assert.equal(s.focus(),code===409?"auth-submit":"auth-user");
      assert.deepEqual(s.events,[]);
    });
  }
  test(width+" respect deliberate focus",async()=>{
    const s=await scenario(width);
    s.failed(401);s.sync();s.pass.focus();s.settle();
    assert.equal(s.focus(),"auth-pass");
  });
  test(width+" delayed prior 401 never takes focus from locked gate",async()=>{
    const s=await scenario(width);
    s.failed(401);s.sync();s.failed(409);s.settle();
    assert.equal(s.focus(),"auth-submit");
    assert.equal(s.username.disabled,true);
    s.failed(409);s.settle();assert.equal(s.focus(),"auth-submit");
  });
  for(const rich of [false,true]){
    for(const kind of ["keyboard","mouse"]){
      test([width,rich,kind,"excerpt"].join(" "),async()=>{
        const s=await scenario(width), b=s.button(rich);
        if(kind==="mouse")b.onpointerenter({pointerType:"mouse"});else b.focus();
        assert.equal(s.box.hidden,false);
        assert.equal(s.box.children[1].textContent,s.text.slice(0,210)+"…");
        assert.match(s.box.children[0].textContent,/回答时.*摘录/);
        assert.ok(s.box.children[0].textContent.includes("本册")&&s.box.children[0].textContent.includes("第 3 页"));
        assert.equal(b["aria-describedby"],s.box.id);
        const y=parseFloat(s.box.style.top);
        assert.ok(y>=72 && y+s.box.offsetHeight<=340);
        assert.ok(y>=238 || y+s.box.offsetHeight<=220);
        assert.equal(s.state.draft,"问题");
        assert.deepEqual(s.events,[]);
      });
    }
    test([width,rich,"mixed input"].join(" "),async()=>{
      const s=await scenario(width), b=s.button(rich);
      b.focus();s.box.hover=true;s.box.onpointerenter();
      s.get("send-followup").focus();s.settle();
      assert.equal(s.focus(),"send-followup");
      assert.equal(s.box.hidden,true);
      assert.equal(b["aria-describedby"],undefined);
      assert.deepEqual(s.events,[]);
    });
    test([width,rich,"clear after switch"].join(" "),async()=>{
      const s=await scenario(width), b=s.button(rich);
      b.focus();
      s.document.dispatchEvent(new Event("proof-clear"));
      s.get("problem").focus();s.settle();
      assert.equal(s.box.hidden,true);assert.equal(s.box.children.length,0);
      assert.equal(s.focus(),"problem");assert.deepEqual(s.events,[]);
    });
  }
}

function key(s,name){
  const event=new Event("keydown",{cancelable:true});
  Object.defineProperties(event,{key:{value:name},target:{value:s.document.activeElement}});
  s.document.dispatchEvent(event);
  return event.defaultPrevented;
}

test("partial window remains keyboard readable after a page refusal",async()=>{
  const s=await scenario(320), b=s.button(false);
  s.get("thread").getBoundingClientRect=()=>({top:102,bottom:242,left:0,right:320});
  b.getBoundingClientRect=()=>({top:161.125,bottom:182.8125,left:130,width:18});
  b.focus();
  const top=parseFloat(s.box.style.top);
  assert.ok(top>=102 && top+s.box.offsetHeight<=242);
  Object.assign(s.box,{clientHeight:s.box.offsetHeight,scrollHeight:410,scrollTop:0});
  assert.ok(key(s,"ArrowDown"));
  assert.ok(s.box.scrollTop>0);
  assert.ok(key(s,"ArrowUp"));
  assert.equal(s.box.scrollTop,0);
  assert.equal(s.document.activeElement,b);
  assert.ok(key(s,"Escape"));
  assert.ok(s.box.hidden);
  assert.deepEqual(s.events,[]);
});
test("stay inside the answer column beside proof controls",async()=>{
  const s=await scenario(1480), b=s.button(false);
  s.get("thread").getBoundingClientRect=()=>({top:108,bottom:720,left:1080,right:1480});
  b.getBoundingClientRect=()=>({top:341,bottom:367,left:1090,width:21});
  b.focus();
  assert.ok(parseFloat(s.box.style.left)>=1080);
  assert.equal(s.document.activeElement,b);
  assert.deepEqual(s.events,[]);
});
