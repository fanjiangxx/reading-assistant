const pending=()=>response({ok:false,status:"unconfirmed"},503);
const first="首问草稿", rename="/sessions/rename";
const reply=([code,body])=>response(body,code);
const menu=ids=>response({sessions:ids.map(session_id=>({session_id,title:"同名",messages:1}))});
const offer=e=>e.dom.get(".scope-row")?.children.find(b=>b.textContent==="取回首稿"&&!b.hidden);
const questions=e=>e.streams.map(s=>Object.fromEntries(new URL(s.url,"http://local.invalid").searchParams));
const current=e=>e.state.currentSessionId;

async function enter(e,book,list) {
  e.common.keepDraft();
  e.common.clearEvidence();
  e.input.value="";
  e.state.scopeBooks=[];
  e.state.selectedBook=book;
  e.state.passageRef=null;
  e.state.openReading(book,"a".repeat(64));
  e.state.pendingPassage="";
  ++e.state.bookSwitchToken;
  e.state.bookSwitching=true;
  e.state.currentSessionId="";
  for (const id of ["a","b",data.sid]) e.stateOf.set(id,[{role:"user",content:"已读"}]);
  if (list) e.next(tree,list);
  await e.sessions.enterBookSessions(book);
  e.state.bookSwitching=false;
  await drain();
}

async function failed(ids=["a"],via=()=>pending()) {
  const e=await desk({rows:[]});
  e.next(make,via);
  e.next(tree,()=>menu(ids));
  e.state.scopeBooks=["附册"];
  e.state.bookFullText="原选段";
  e.state.openReading(e.state.selectedBook,"a".repeat(64));
  e.state.passageRef={quote:e.state.bookFullText,origin:e.state.reading};
  e.state.pendingPassage="原选段";
  await e.send(first);
  assert.equal(e.input.value,first);
  assert(e.button.disabled);
  assert.equal(e.count(make),1);
  assert.equal(e.streams.length,0);
  return e;
}

async function select(e,id="a",ids=[id]) {
  e.next(tree,()=>menu(ids));
  e.next(hist,()=>response({messages:[{role:"user",content:"另一次"}]}));
  await e.pick(id);
  await drain();
  assert.equal(current(e),id);
  assert(!e.button.disabled);
}

function unchanged(e) {
  assert.equal(e.streams.length,0);
  assert.equal(e.count(make),1);
  assert(!e.text().includes("已创建"));
}

const {withDigestHeld,routeRequests,waitForRun,waitFor}=await import("./tests/round_fixture.mjs");

async function recovered(when) {
  const x=data.recovered,e=await desk({rows:[],real:true});
  const [question,answer]=x.recent[1].messages;
  assert.deepEqual(e.requests,[[tree,null,"D","GET"]]);
  const {expect,check}=routeRequests(e);
  const listing=packet=>[tree,null,"D","GET",()=>reply(packet)];
  const detail=packet=>[hist,x.sid,"D","GET",()=>reply(packet)];
  expect("create",[make,null,"D","POST",()=>reply(x.create)],listing(x.menu));
  await e.send(first);
  assert.equal(e.count("/ask"),0);
  assert.equal(current(e),"");
  expect("pick",listing(x.menu),detail(x.detail),listing(x.menu));
  await e.pick(x.sid);
  try { await waitFor(()=>e.state.sessionReady && current(e)===x.sid,"picked session"); }
  finally { check(); }
  assert.equal(e.input.value,"");
  expect("send",detail(x.detail),listing(x.menu),
    ["/ask",x.sid,"D","GET",()=>new Response(x.stream,{headers:{"Content-Type":"text/event-stream"}})],
    listing(x.current),listing(x.current));
  await withDigestHeld(answer.content,async gate=>{
    await e.send("手动续问");
    try { await gate.pending(); } finally { check(); }
    const run=e.runs.get(x.sid);
    assert(run.closing && !run.done && e.button.disabled);
    const finish=async()=>{
      assert.equal(e.state.selectedBook,when==="away"?"F":"D");
      expect("finish",...(when==="away"?[]:[listing(x.current)]));
      await gate.release();
      await waitForRun(run);
      check();
      assert.equal(run.phase,"done");
      assert.equal(run.question,question.content);
      assert.equal(run.answer,answer.content);
      if(e.state.selectedBook==="D")assert.equal(e.button.disabled,false);
    };
    if(when==="early")await finish();
    const locks=[];
    for(let i=0;i<2;i++){
      expect("F"+i,[tree,null,"F","GET",()=>menu([])]);
      await enter(e,"F");
      check();
      assert.equal(current(e),"");
      assert.deepEqual(e.messages(),[]);
      if(i===0 && when==="away")await finish();
      expect("D"+i,listing(x.current),...(when==="late"?[]:[detail(x.recent)]));
      await enter(e,"D");
      check();
      assert.equal(current(e),x.sid);
      locks.push(e.button.disabled);
      if(when==="late"){
        assert(run.closing && !run.done && e.button.disabled);
        await e.pick(x.sid);
        assert(e.button.disabled);
      } else {
        assert.equal(e.messages().length,2);
        assert.equal(e.state.lastQuestionText,question.content);
        assert.equal(e.state.lastAnswerText,answer.content);
      }
    }
    if(when==="late"){
      assert.deepEqual(locks,[true,true]);
      await finish();
    } else assert.deepEqual(locks,[false,false]);
  });
  check();
  assert.equal(e.count(make),1);
  assert.equal(e.count("/ask"),1);
  assert.deepEqual(e.requests.find(r=>r[0]==="/ask").slice(1,3),[x.sid,"D"]);
  assert.equal(current(e),x.sid);
  assert.equal(e.button.disabled,false);
  assert.equal(e.input.value,"");
  assert(!e.state.uncertainCreates.has("D"));
  assert(offer(e));
}

item("after",async()=>{
  for(const when of ["early","away","late"])await recovered(when);
});

item("before",async()=>{
  const e=await failed([],()=>reply(data.create.before.create));
  await enter(e,"F",()=>menu([]));
  await enter(e,"D",()=>reply(data.create.before.menu));
  await e.send();
  assert.equal(e.input.value,first);
  assert(e.state.uncertainCreates.has("D"));
  assert(e.button.disabled);
  unchanged(e);
});

item("success",async()=>{
  const x=data.create.ok,e=await desk({rows:[]});
  e.next(make,()=>reply(x.create));
  e.next(tree,()=>reply(x.menu));
  e.next(hist,()=>reply(x.detail));
  await e.send("已确认首问");
  assert.equal(e.count(make),1);
  assert.equal(questions(e)[0].session_id,x.sid);
  assert.equal(questions(e)[0].problem,"已确认首问");
  assert(!offer(e));
});

item("move",async()=>{
  const e=await failed();
  await select(e);
  assert.equal(e.input.value,"");
  assert.equal(e.state.scopeBooks.length,0);
  assert.equal(e.state.pendingPassage,"");
  const button=offer(e);
  assert.equal(button.type,"button");
  button.onclick();
  assert.equal(e.input.value,first);
  assert.equal(e.state.scopeBooks.join(","),"附册");
  assert.equal(e.state.pendingPassage,"原选段");
  assert(!offer(e));
  unchanged(e);
  e.next(hist,()=>response({ok:true,messages:[]}));
  e.next(tree,()=>menu(["a"]));
  await e.send();
  assert.equal(e.count(tree),4);
  assert.equal(e.streams.length,1);
  const [q]=questions(e);
  assert.equal(q.session_id,"a");
  assert.equal(q.doc_id,"D");
  assert.equal(q.doc_ids,"D,附册");
  assert.equal(q.passage,"原选段");
  assert.equal(q.problem,first);
  assert.equal(e.state.currentUser.username,"甲");
});

item("selection",async()=>{
  const e=await failed();
  await select(e);
  const b=offer(e);
  for(const [field,value] of [["text","另稿"],["scopeBooks",["新书"]],["pendingPassage","新选段"],["following",{}]]){
    const target=field==="text"?e.input:e.state;
    const key=field==="text"?"value":field, prior=target[key];
    target[key]=value;
    b.onclick();
    assert.equal(target[key],value);
    assert(offer(e));
    target[key]=prior;
  }
  b.onclick();
  assert.equal(e.input.value,first);
  unchanged(e);
});

item("other-book",async()=>{
  const e=await failed();
  await select(e);
  const b=offer(e);
  await enter(e,"F",()=>menu(["b"]));
  assert(!offer(e));
  b.onclick?.();
  assert.equal(e.input.value,"");
  await e.send("另书提问");
  const [q]=questions(e);
  assert.equal(q.doc_id,"F");
  assert.equal(q.session_id,"b");
  assert.equal(q.problem,"另书提问");
  await enter(e,"D",()=>menu(["a"]));
  assert(!e.button.disabled);
  offer(e).onclick();
  assert.equal(e.input.value,first);
  assert.equal(e.count(make),1);
  assert.equal(e.streams.length,1);
});

item("account",async()=>{
  const e=await failed();
  await select(e);
  const old=offer(e);
  e.common.clearAccountState();
  e.state.currentUser={username:"乙"};
  await enter(e,"D",()=>menu(["a"]));
  old.onclick?.();
  assert(!offer(e));
  assert.equal(e.input.value,"");
  e.common.clearAccountState();
  e.state.currentUser={username:"甲"};
  await enter(e,"D",()=>menu(["a"]));
  assert(!offer(e));
  unchanged(e);
});

item("double",async()=>{
  const e=await desk({rows:[]}), gate=deferred();
  e.next(make,()=>gate.promise);
  e.next(tree,()=>menu(["a"]));
  const sending=e.send(first);
  await drain();
  await e.send();
  gate.resolve(pending());
  await sending;
  unchanged(e);
});

item("retry",async()=>{
  const e=await failed();
  e.next(tree,()=>menu(["a"]));
  e.next(hist,lost);
  await e.pick("a");
  assert(e.button.disabled&&e.state.uncertainCreates.has("D"));
  await enter(e,"F",()=>menu([]));
  await enter(e,"D",()=>menu(["a"]));
  assert(e.button.disabled);
  assert.equal(e.input.value,first);
  await select(e);
  assert(!e.state.uncertainCreates.has("D"));
  assert(offer(e));
  unchanged(e);
});

item("late-create",async()=>{
  const e=await desk({rows:[]}), gate=deferred();
  e.next(make,()=>gate.promise);
  const sending=e.send(first);
  await drain();
  await enter(e,"F",()=>menu([]));
  await enter(e,"D",()=>menu(["a","b"]));
  await select(e,"b",["a","b"]);
  gate.resolve(pending());
  await sending;
  assert(!e.state.uncertainCreates.has("D"));
  assert(offer(e));
  unchanged(e);
});

item("late-detail",async()=>{
  const e=await failed(), gate=deferred();
  e.next(tree,()=>menu(["a"]));
  e.next(hist,()=>gate.promise);
  await e.pick("a");
  await enter(e,"F",()=>menu(["b"]));
  gate.resolve(response({messages:[]}));
  await drain();
  assert(e.state.uncertainCreates.has("D"));
  assert.equal(current(e),"b");
  assert(!offer(e));
  unchanged(e);
});

for(const n of [99,100]) item(n===100?"cap":"absent",async()=>{
  const e=await failed();
  e.next(tree,()=>menu(Array.from({length:n},(_,i)=>"z"+i)));
  e.next(hist,()=>response({messages:[{role:"user",content:first}]}));
  await e.pick("a");
  assert.equal(e.count(hist),+(n===100));
  assert.equal(e.state.uncertainCreates.has("D"),n===99);
  assert.equal(current(e),n===100?"a":"");
  unchanged(e);
});

item("missing",async()=>{
  const e=await failed();
  e.next(tree,()=>menu(["a"]));
  e.next(hist,()=>response({ok:false,status:"missing"},404));
  await e.pick("a");
  assert(e.button.disabled&&e.state.uncertainCreates.has("D"));
  assert.equal(e.state.sessionOp("D","a").phase,"missing");
  unchanged(e);
});

item("same-name",async()=>{
  const e=await failed(["a","b"]);
  await select(e,"b",["a","b"]);
  assert(!e.state.uncertainCreates.has("D"));
  assert.equal(e.input.value,"");
  e.input.value="乙稿";
  await select(e,"a",["a","b"]);
  assert.equal(e.input.value,"");
  await select(e,"b",["a","b"]);
  assert.equal(e.input.value,"乙稿");
  offer(e).onclick();
  assert.equal(e.input.value,"乙稿");
  unchanged(e);
});

item("new",async()=>{
  const e=await failed();
  e.next(make,()=>response({ok:true,session_id:"z"}));
  e.next(tree,()=>menu(["z"]));
  e.next(hist,()=>response({messages:[]}));
  await e.sessions.startNewSession();
  assert.equal(e.count(make),2);
  assert.equal(e.input.value,"");
  assert(offer(e));
  assert.equal(e.streams.length,0);
});

item("recheck",async()=>{
  const e=await failed();
  e.next(tree,()=>menu(["a"]));
  e.next(hist,()=>response({messages:[]}));
  e.next(tree,lost);
  await e.pick("a");
  assert(e.button.disabled&&e.state.uncertainCreates.has("D"));
  assert.equal(e.input.value,first);
  unchanged(e);
});

for(const action of ["delete","clear"]) item("pending-"+action,async()=>{
  const e=await failed(["a","b"]);
  const gate=deferred();
  e.next(action==="delete"?del:"/session/clear",pending);
  e.next(hist,()=>gate.promise);
  if(action==="delete") await e.drop("b");
  else {void e.sessions.clearSession("b");await drain();}
  await select(e,"a",["a","b"]);
  assert(!e.state.uncertainCreates.has("D"));
  assert.equal(e.state.sessionOp("D","b").phase,"unconfirmed");
  gate.resolve(response({ok:false,status:"missing"},404));
  await drain();
  assert.equal(e.state.sessionOp("D","b").phase,"missing");
  assert.equal(current(e),"a");
  assert(offer(e));
  unchanged(e);
});

async function named(x=data.rename.after){
  const e=await desk({rows:[data.sid,"b"]});
  e.next(tree,()=>reply(x.old));
  e.next(hist,()=>reply(x.detail));
  await e.sessions.refreshSessionTree();
  assert.equal(e.row(data.sid).children[0].title,"初题");
  e.input.value="未发";
  return e;
}
for(const key of ["before","after","ok"]) item("title-"+key,async()=>{
  const x=data.rename[key],e=await named(x);
  e.next(rename,()=>reply(x.result));
  e.next(tree,()=>reply(x.menu));
  e.next(hist,()=>reply(x.detail));
  await e.sessions.renameSession(data.sid,"新题");
  assert.equal(e.count(rename),1);
  assert.equal(e.count(tree),3);
  assert.equal(e.row(data.sid).children[0].title,key==="before"?"初题":"新题");
  assert.equal(e.input.value,"未发");
  if(key!=="ok"){
    assert.match(e.text(),/未确认/);
    assert.doesNotMatch(e.text(),/已改名/);
    assert.equal(e.count(hist),3);
  }
  assert.equal(e.streams.length,0);
});

for(const reason of ["unreadable","no-id","other"]) item("title-"+reason,async()=>{
  const x=data.rename.after,e=await named(x);
  e.next(rename,()=>reply(x.result));
  e.next(tree,reason==="unreadable"?lost:()=>response({sessions:reason==="no-id"?[]:
    [{session_id:"b",title:"新题",messages:2}]}));
  e.next(hist,()=>reply(x.detail));
  await e.sessions.renameSession(data.sid,"新题");
  assert.equal(e.count(tree),3);
  assert.equal(e.count(rename),1);
  assert.equal(current(e),data.sid);
  assert.match(e.text(),/未确认/);
  assert.doesNotMatch(e.text(),/已改名/);
  assert.equal(e.input.value,"未发");
  assert.equal(e.streams.length,0);
});

for(const target of ["old-account","late"]) item("title-"+target,async()=>{
  const x=data.rename.after,e=await named(x), gate=deferred();
  e.next(rename,()=>reply(x.result));
  e.next(tree,()=>gate.promise);
  const saving=e.sessions.renameSession(data.sid,"新题");
  await drain();
  assert.equal(e.count(tree),3);
  if(target==="old-account"){
    e.common.clearAccountState();
    e.state.currentUser={username:"乙"};
  }
  await enter(e,"F",()=>menu(["b"]));
  await enter(e,"D",()=>menu([data.sid]));
  e.input.value="新的";
  gate.resolve(reply(x.menu));
  await saving;
  assert.equal(e.row(data.sid).children[0].title,"同名");
  assert.equal(e.input.value,"新的");
  assert.equal(e.count(rename),1);
  assert.equal(e.streams.length,0);
});

item("title-retry",async()=>{
  const x=data.rename.after,e=await named(x);
  e.next(rename,()=>reply(x.result));
  e.next(tree,lost);
  e.next(hist,lost);
  await e.sessions.renameSession(data.sid,"新题");
  assert(e.button.disabled);
  e.next(tree,()=>reply(x.menu));
  e.next(hist,()=>reply(x.detail));
  await e.retry();
  assert(!e.button.disabled);
  assert.equal(e.row(data.sid).children[0].title,"新题");
  assert.equal(e.input.value,"未发");
  assert.equal(e.count(rename),1);
  assert.equal(e.streams.length,0);
});

item("title-double",async()=>{
  const x=data.rename.after,e=await named(x), gate=deferred();
  e.next(rename,()=>gate.promise);
  e.next(tree,()=>reply(x.menu));
  e.next(hist,()=>reply(x.detail));
  const saving=e.sessions.renameSession(data.sid,"新题");
  await e.sessions.renameSession(data.sid,"新题");
  gate.resolve(reply(x.result));
  await saving;
  assert.equal(e.count(rename),1);
  assert.equal(e.count(tree),3);
  assert.equal(e.streams.length,0);
});

item("missing-new",async()=>{
  const e=await failed();
  e.next(tree,()=>menu(["a"]));
  e.next(hist,()=>response({ok:false,status:"missing"},404));
  await e.pick("a");
  assert(e.button.disabled);
  e.next(make,()=>response({ok:true,session_id:"z"}));
  e.next(tree,()=>menu(["z"]));
  e.next(hist,()=>response({messages:[]}));
  await e.sessions.startNewSession();
  assert.equal(e.count(make),2);
  assert.equal(current(e),"z");
  assert.equal(e.input.value,"");
  assert(offer(e));
  assert.equal(e.streams.length,0);
});

item("title-lost",async()=>{
  const x=data.rename.after,e=await named(x);
  e.next(rename,lost);
  e.next(tree,()=>reply(x.menu));
  e.next(hist,()=>reply(x.detail));
  await e.sessions.renameSession(data.sid,"新题");
  assert.equal(e.count(rename),1);
  assert.equal(e.count(tree),3);
  assert.equal(e.row(data.sid).children[0].title,"新题");
  assert.match(e.text(),/未确认/);
  assert.doesNotMatch(e.text(),/已改名/);
});

item("title-return",async()=>{
  const x=data.rename.after,e=await named(x),gate=deferred();
  e.next(rename,()=>gate.promise);
  const saving=e.sessions.renameSession(data.sid,"新题");
  await enter(e,"F",()=>menu(["b"]));
  await enter(e,"D",()=>reply(x.old));
  assert(e.button.disabled);
  e.next(tree,()=>reply(x.menu));
  e.next(hist,()=>reply(x.detail));
  gate.resolve(reply(x.result));
  await saving;
  assert.equal(e.count(rename),1);
  assert.equal(e.row(data.sid).children[0].title,"新题");
  assert(!e.button.disabled);
  assert.equal(e.input.value,"未发");
  assert.equal(e.streams.length,0);
});

item("pending-return",async()=>{
  const e=await desk({rows:[]}), gate=deferred();
  e.next(make,()=>gate.promise);
  const sending=e.send(first);
  await drain();
  await enter(e,"F",()=>menu([]));
  await enter(e,"D",()=>menu(["a"]));
  assert(e.button.disabled);
  await select(e);
  const locks=[];
  for(let i=0;i<2;i++) {
    await enter(e,"F",()=>menu([]));
    await enter(e,"D",()=>menu(["a"]));
    locks.push(e.button.disabled);
  }
  gate.resolve(pending());
  await sending;
  assert.deepEqual(locks,[false,false]);
  assert.equal(current(e),"a");
  assert.equal(e.input.value,"");
  assert(offer(e));
  unchanged(e);
});

const result={};
for(const [name,check] of calls){
  try {await check();result[name]=true;}
  catch(err){result[name]=err.stack.split('\n').slice(0,4).join(' ').slice(0,280);}
}
console.log(JSON.stringify(result));
