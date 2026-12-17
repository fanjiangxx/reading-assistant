const none = () => {};
const calls = [];
function item(name, handler) {
  calls.push([name,handler]);
}

async function desk({rows=["a","b"], sid=rows[0], real=false}={}) {
  const dom = new Map(), events=[], requests=[], streams=[], faults={}, list=new Element();
  const stateOf = new Map(rows.map(k=>[k,[{role:"user",content:"问题"+k}]]));
  const panel = new Element(), alerts=[];
  Object.assign(Element.prototype,{
    setAttribute:none, replaceChildren(...nodes) { this.children=nodes; },
    remove() { list.children=list.children.filter(v=>v!==this); }
  });
  const document = {
    createElement:()=>new Element(),
    querySelector(key) {
      if (!dom.has(key)) dom.set(key,new Element());
      return dom.get(key);
    }
  };
  panel.querySelector=()=>list;
  const books=document.querySelector("#book-list");
  books.querySelector=()=>panel;
  books.querySelectorAll=s=>s===".session-list"?[list]:[];
  function fetch(url,options={}) {
    const {pathname:path,searchParams:q}=new URL(url,"http://local.invalid");
    requests.push([path,q.get("session_id"),q.get("doc_id"),options.method||"GET"]);
    if (faults[path]?.length) return Promise.resolve().then(faults[path].shift());
    const id=q.get("session_id");
    if (path==="/sessions") return Promise.resolve(response({sessions:rows.map(session_id=>({session_id}))}));
    if (path==="/sessions/messages") return Promise.resolve(response({messages:stateOf.get(id)||[]}));
    if (path==="/auth/me") return Promise.resolve(response({user:{username:"甲"}}));
    throw Error("unexpected route");
  }
  function next(path,fn) { (faults[path]??=[]).push(fn); }
  let seq=0;
  const crypto={randomUUID:()=>"run-"+(++seq),subtle:globalThis.crypto.subtle};
  const window=Object.assign(new Element(),{crypto,confirm:()=>true});
  const context=vm.createContext({
    window,document,crypto,fetch,Event,MessageEvent,EventTarget,AbortController,
    TextEncoder,TextDecoder,URLSearchParams,
    setTimeout:()=>1,clearTimeout:none,requestAnimationFrame:()=>1,cancelAnimationFrame:none
  });
  const modules=new Map();
  const mock={
    "./auth.js":{showAuthGate:none},
    "./library.js":{showToast:msg=>alerts.push(msg),formatWhen:none},
    "./notes.js":{refreshNotes:none},
    "./markdown.js":{bindPreview:none,paintRich:(el,t)=>{el.textContent=t;},stripCiteNote:s=>s},
    "./reader.js":{setPendingPassage:text=>{state.pendingPassage=text.trim();state.passageRef=text?{quote:text.trim(),origin:state.reading}:null;}},
    "./scope.js":{renderScopeChips:none,shortBookName:s=>s},
    "./evidence.js":{renderHits:none,openEvidence:none},
    "./answer.js":{queueAnswer:none}
  };
  if (!real) mock["./account-stream.js"]={
    openStream(url) {
      const es=Object.assign(new Element(),{url,close(){this.closed=true;}});
      streams.push(es);
      return es;
    },
    stopOnUnload:none
  };
  for(const [id,stub] of Object.entries(mock))
    modules.set(id,new vm.SyntheticModule(Object.keys(stub),function(){
      for(const [n,v] of Object.entries(stub)) this.setExport(n,v);
    },{context}));
  function load(id) {
    if (!modules.has(id)) modules.set(id,new vm.SourceTextModule(
      fs.readFileSync("static/js/"+id.slice(2),"utf8"),{context,identifier:id}));
    return modules.get(id);
  }
  const chat=load("./chat.js");
  await chat.link(load);
  await chat.evaluate();
  chat.namespace.bindComposer();
  const common=load("./state.js").namespace;
  const {state,runs,form,input,button,thread}=common;
  const sessions=load("./sessions.js").namespace;
  const stream=load("./chat-stream.js").namespace;
  state.currentUser={username:"甲"};
  state.selectedBook="D";
  await sessions.enterBookSessions("D");
  const row=k=>list.children.find(r=>r.dataset.session===k);
  const click=async(k,i)=>{
    const el=row(k).children[i];
    if (!el.disabled) el.handlers.get("click")({stopPropagation:none});
    await drain();
  };
  const send=async(question)=>{
    if (question) input.value=question;
    await form.emit("submit",null,button);
    await drain();
  };
  const messages=()=>thread.children.map(n=>n.children[1]?.textContent);
  const text=()=>thread.children.flatMap(n=>n.children.map(v=>v.textContent)).concat(alerts).join(" ");
  const count=path=>requests.filter(([v])=>v===path).length;
  const retry=async()=>{
    thread.children.at(-1)?.children.find(v=>v.className==="session-retry")?.onclick();
    await drain();
  };
  return {row,drop:k=>click(k,1),pick:k=>click(k,0),retry,input,button,thread,sessions,stream,
    state,stateOf,common,runs,send,messages,text,count,next,requests,streams,sid,alerts,events};
}

const del="/sessions/delete", hist="/sessions/messages", tree="/sessions", make="/sessions/new";
const lost=()=>{throw Error("synthetic private detail");};
const invalid=[
  ["false-string",()=>response({ok:"false"})],["true-string",()=>response({ok:"true"})],
  ["false",()=>response({ok:false})],["absent",()=>response({})],["empty",()=>response(null)],
  ["broken",()=>({ok:true,status:200,json:lost})],["network",lost],
  ["server",()=>response({ok:true},503)],["number",()=>response({ok:1})]
];
for(const [name,reply] of invalid) {
  item("delete-"+name,async()=>{
    const e=await desk();
    e.input.value="草稿";
    e.next(del,reply);
    await e.drop("a");
    assert.ok(e.row("a"),"removed without receipt");
    assert.equal(e.input.value,"草稿");
    assert.equal(e.count(del),1);
    assert.doesNotMatch(e.text(),/已删除|synthetic/);
    assert.match(e.text(),/失败|未确认|未能确认|未完成/);
    assert.equal(e.streams.length,0);
  });
  item("new-"+name,async()=>{
    const e=await desk({rows:[]});
    e.next(make,async()=>{
      const r=reply(), b=await r.json();
      return response(b && {...b,session_id:"fresh"},r.status);
    });
    e.next(tree,()=>response({sessions:[{session_id:"fresh"}]}));
    await e.send("保留首问");
    assert.equal(e.count(make),1);
    assert.equal(e.streams.length,0);
    assert.equal(e.input.value,"保留首问");
    assert.notEqual(e.state.currentSessionId,"fresh");
    assert.match(e.text(),/失败|未确认|未能确认|未完成/);
  });
}
for(const [name,frame] of Object.entries(packets)) item("ASGI-"+name,async()=>{
  const e=await desk({rows:[frame.sid,"b"]});
  e.input.value="待核草稿";
  e.next(del,()=>response(frame.reply,frame.http));
  e.next(hist,()=>response(frame.read,frame.code));
  e.next(tree,()=>response(frame.menu));
  const n=e.count(hist);
  await e.drop(frame.sid);
  assert.equal(e.input.value,"待核草稿");
  assert.equal(e.count(del),1);
  assert.equal(e.streams.length,0);
  if(name==="before" || name==="after") {
    assert.equal(e.count(hist)-n,1,"exact read-back");
    assert.match(e.text(),/未确认|未能确认/);
    assert.doesNotMatch(e.text(),/已删除/);
    assert.equal(e.button.disabled,name==="after");
    if(name==="before") assert.equal(e.messages()[0],"初题");
  } else if (name==="ok") {
    assert.equal(e.row(frame.sid),undefined);
    assert.equal(e.button.disabled,true);
  } else {
    assert.ok(e.row(frame.sid));
    assert.match(e.text(),name==="offline"?/不可用|暂时/:/失败|未完成/);
    assert.equal(e.count(hist),n);
  }
});

item("pending-A-B-A",async()=>{
  const e=await desk(), gate=deferred();
  e.input.value="草稿甲";
  e.next(del,()=>gate.promise);
  await e.drop("a");
  await e.pick("b");
  await e.send("在乙提问");
  assert.equal(e.streams.length,1);
  await e.pick("a");
  await e.send();
  assert.equal(e.streams.length,1,"pending id was reused");
  assert.equal(e.input.value,"草稿甲");
  gate.resolve(response({ok:true}));
  await drain();
  assert.equal(e.input.value,"草稿甲");
  assert.equal(e.count(del),1);
  assert.ok(!e.runs.get("b").done);
  assert.equal(e.button.disabled,true);
});
item("unchanged-other-on-refresh-failure",async()=>{
  const e=await desk();
  e.input.value="当前草稿";
  e.next(del,()=>response({ok:true}));
  e.next(tree,lost);
  await e.drop("b");
  assert.equal(e.state.currentSessionId,"a");
  assert.equal(e.button.disabled,false);
  assert.equal(e.row("b"),undefined);
  assert.match(e.text(),/已删除.*刷新/);
  await e.send();
  assert.equal(e.streams.length,1);
});
item("active-delete-refresh-failure",async()=>{
  const e=await desk();
  e.next(del,()=>response({ok:true}));
  e.next(tree,lost);
  e.input.value="留住";
  await e.drop("a");
  assert.equal(e.row("a"),undefined);
  assert.match(e.text(),/已删除.*刷新/);
  await e.send();
  assert.equal(e.streams.length,0);
});
item("book-switch",async()=>{
  const e=await desk(), g=deferred();
  e.next(del,()=>g.promise);
  await e.drop("a");
  e.state.selectedBook="next";
  ++e.state.bookSwitchToken;
  await e.sessions.enterBookSessions("next");
  await e.send("新书");
  const b=e.runs.get("a");
  g.resolve(response({ok:true}));
  await drain();
  assert.equal(e.streams.length,1);
  assert.equal(e.runs.get("a"),b);
  assert.ok(!b.done);
});
item("changed-account",async()=>{
  const e=await desk(), g=deferred();
  e.next(del,()=>g.promise);
  await e.drop("a");
  e.common.clearAccountState();
  e.state.currentUser={username:"乙"};
  e.state.selectedBook="D";
  await e.sessions.enterBookSessions("D");
  e.input.value="乙草稿";
  g.resolve(response({ok:true}));
  await drain();
  assert.equal(e.state.currentSessionId,"a");
  assert.equal(e.input.value,"乙草稿");
  assert.equal(e.button.disabled,false);
  assert.doesNotMatch(e.text(),/删除/);
});
item("readback-stale",async()=>{
  const e=await desk(), g=deferred();
  e.next(del,lost);
  e.next(hist,()=>g.promise);
  await e.drop("a");
  assert.equal(e.count(hist),2);
  await e.pick("b");
  e.input.value="乙草稿";
  g.resolve(response({messages:[]}));
  await drain();
  assert.equal(e.state.currentSessionId,"b");
  assert.equal(e.input.value,"乙草稿");
  assert.equal(e.messages()[0],"问题b");
  assert.equal(e.count(del),1);
});
item("unconfirmed-persistent",async()=>{
  const e=await desk();
  e.next(del,lost);
  e.next(hist,lost);
  e.input.value="原草稿";
  await e.drop("a");
  await e.send();
  assert.equal(e.count(hist),2);
  assert.equal(e.streams.length,0);
  assert.equal(e.button.disabled,true);
  await e.retry();
  assert.equal(e.input.value,"原草稿");
  assert.equal(e.button.disabled,false);
  assert.equal(e.count(del),1);
});
item("capped-list",async()=>{
  const e=await desk();
  e.next(tree,()=>response({sessions:Array.from({length:100},(_,i)=>({session_id:"sid"+i}))}));
  await e.pick("b");
  assert.equal(e.state.currentSessionId,"b");
  assert.equal(e.messages()[0],"问题b");
  assert.equal(e.count(hist),2);
});
item("active-then-fresh",async()=>{
  const e=await desk();
  await e.send("甲本地");
  const a=e.streams[0];
  a.emit("token","回答");
  await e.pick("b");await e.pick("a");
  assert.ok(!e.runs.get("a").done);
  assert.equal(e.count(hist),3);
  a.emit("done","ok");await drain();
  e.stateOf.set("a",[{role:"user",content:"另一端追加"}]);
  await e.pick("b");await e.pick("a");
  assert.equal(e.messages()[0],"另一端追加");
  assert.equal(e.streams.length,1);
});
item("fresh-after-old-response",async()=>{
  const e=await desk(), gate=deferred();
  e.next(hist,()=>gate.promise);
  await e.pick("b");await e.pick("a");
  gate.resolve(response({messages:[{role:"user",content:"迟到"}]}));
  await drain();
  assert.equal(e.messages()[0],"问题a");
  assert.equal(e.button.disabled,false);
});
item("memory",async()=>{
  const e=await desk({rows:[]});
  e.next(make,()=>response({ok:true,storage:"memory",session_id:"m"}));
  e.next(tree,()=>response({sessions:[{session_id:"m"}]}));
  await e.sessions.startNewSession();
  assert.match(e.text(),/内存|临时/);
  assert.equal(e.state.currentSessionId,"m");
});
for(const status of ["missing","failed","unavailable","unconfirmed"]) item("session_error-"+status,async()=>{
  const e=await desk();
  await e.send("原问");
  const a=e.streams[0], run=e.runs.get("a");
  a.emit("token","首字");
  e.input.value="草稿乙";
  a.emit("session_error",JSON.stringify({session_id:"a",rid:"old",ok:false,status}));
  assert.ok(!run.done);
  const n=e.count(hist);
  a.emit("session_error",JSON.stringify({session_id:"a",rid:run.rid,ok:false,status,error:"hidden"}));
  a.emit("done","error");
  await drain();
  assert.equal(run.phase,"error");
  assert.equal(e.input.value,"草稿乙");
  assert.doesNotMatch(e.text(),/hidden/);
  assert.equal(e.streams.length,1);
  if(status==="unconfirmed")assert.equal(e.count(hist)-n,1);
  if(status==="missing")assert.equal(e.button.disabled,true);
  assert.match(e.text(),{missing:/失效|不可用/,failed:/未保存|失败/,unavailable:/不可用|暂时/,unconfirmed:/未确认|未能确认/}[status]);
});
const {addRaces}=await import("./tests/session_races.mjs");
addRaces({desk,item,wire,cycle,response,deferred,drain,lost,del,hist,tree,make});

const result={};
for(const [name,check] of calls) {
  try {await check();result[name]=true;}
  catch(err){result[name]=err.stack.split('\n').slice(0,4).join(' ').slice(0,280);}
}
console.log(JSON.stringify(result));
