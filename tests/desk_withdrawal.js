async function absent(d,action="remove",empty=false) {
  d.lists.push(listing(rev,empty?[]:[b]));
  if(!empty)d.texts.push(book(peer));
  if(action==="remove"){
    d.deletes.push(reply(200,{ok:true,doc_id:a,mode:"remove",job_id:"j1",revision:2,removed_file:false}));
    d.remove();
  }else{
    d.posts.push(reply(409,{ok:false,job_id:"j1",committed:true,status:"deleted",availability:"deleted"}));
    d.gets.push(receipt("put",{current:false,status:"deleted",availability:"deleted"}));
    begin(d,"put");await d.tick(2100);check(d,"put");
  }
  await idle();
  assert.equal(d.state.selectedBook,empty?"":b);
  assert.equal(d.state.pendingPassage,"");
  assert.equal(d.get("passage-preview").textContent,"");
  assert(!d.snap().draft);
  assert(!d.wire.length);
}
async function rebuild(d,version=newer) {
  await catalogAt(d,version);
  await jump(d,{...revised,version});
  assert.equal(d.state.bookFullText,revised.text);
  assert.equal(d.snap().draft,question);
}
function redacted(d) {
  assert(d.get("passage-chip").classList.contains("on"));
  assert.equal(d.state.pendingPassage,"");
  assert(!JSON.stringify(d.state.passageRef).includes(oldPiece));
  assert(!d.state.passageReady());
}
const selected=(area,name,fn)=>test(area,name,async(d,row)=>{
  pick(d,oldPiece);await fn(d,row);
});
for(const op of ["remove","retired"])for(const width of [320,1480]){
  await selected("withdrawal",op+"-"+width,async(d,row)=>{
    page(d,width,298);
    await absent(d,op);
    await rebuild(d);
    row.reference=!!d.state.passageRef;
    await send(d);retained(d);redacted(d);
  });
}
await selected("draft","no-other-books",async d=>{
  await absent(d,"remove",true);await rebuild(d);
  await send(d);assert.equal(d.wire.length,0);redacted(d);
  assert.equal(d.snap().draft,question);
  assert.deepEqual([...d.snap().scope],[]);
});
await selected("draft","reopen-twice",async d=>{
  await absent(d);await rebuild(d);await jump(d,{...peer,version:newer});await jump(d,revised);
  await send(d);retained(d);redacted(d);
});
await selected("draft","explicit-clear",async d=>{
  await absent(d);await rebuild(d);redacted(d);
  d.get("clear-passage").click();assert(!d.wire.length);
  await send(d);sent(d,undefined);
});
await selected("draft","select-current",async d=>{
  await absent(d);await rebuild(d);redacted(d);
  pick(d,"新选段");assert(!d.wire.length);
  await send(d);sent(d,"新选段");
});
await selected("draft","absence-even-if-version-reused",async d=>{
  await absent(d);await catalogAt(d,rev);await jump(d,original);
  await send(d);retained(d);redacted(d);
});
await selected("draft","other-book",async d=>{
  await absent(d);d.get("problem").value=question;pick(d,peer.text);
  await send(d);sent(d,peer.text,b);
});
await selected("draft","switched-before-absence",async d=>{
  await jump(d,peer);
  d.lists.push(listing(rev,[b]));await d.library.refreshLibrary();await idle();
  await rebuild(d);await send(d);retained(d);redacted(d);
});
await selected("draft","account",async d=>{
  await absent(d);d.clearAccountState();d.state.currentUser={username:"另一读者"};
  await catalogAt(d,newer);await jump(d,revised);
  assert(!d.state.passageRef&&!d.snap().draft);
  d.get("problem").value=question;await send(d);assert.equal(d.wire.length,1);
  assert.equal(d.wire[0].query.passage,undefined);
});
await test("draft","plain-stays-plain",async d=>{
  await absent(d);await rebuild(d);await send(d);sent(d,undefined);
});
await selected("draft","history-delayed",async d=>{
  const hold=defer();d.history.push(hold.wait);await send(d);
  await absent(d);await rebuild(d);hold.resolve(messages(a));await idle();
  assert(!d.wire.length);await send(d,true);retained(d);redacted(d);
});
const versionHeader=d=>d.wire[0].headers["x-document-version"];
for(const multi of [true,false])await selected("transport","primary-"+multi,async d=>{
  if(!multi)d.state.scopeBooks=[];
  await send(d);assert.equal(d.wire.length,1);
  assert.equal(d.wire[0].query.passage,oldPiece);
  assert.equal(d.wire[0].query.doc_id,a);
  assert.equal(versionHeader(d),rev);
});
await test("transport","verbatim-input",async d=>{
  d.get("problem").value=oldPiece;await send(d);
  assert.equal(d.wire.length,1);
  assert.equal(d.wire[0].query.problem,oldPiece);
  assert.equal(d.wire[0].query.passage,undefined);assert.equal(versionHeader(d),undefined);
});
await selected("transport","reselection",async d=>{
  await swapped(d);pick(d,"新选段");await send(d);sent(d,"新选段");assert.equal(versionHeader(d),newer);
});
const stale=(status=409,reason="stale",extra={})=>new Response(JSON.stringify({detail:"opaque"}),{
  status,headers:{"Content-Type":"application/json","X-FinRAG-Evidence-Error":reason,...extra}
});
const currentRun=d=>d.load("state").namespace.runs.get(a);
for(const mode of ["hold","replace","clear","new-input","away","switch-user","gone"]){
  await selected("reject",mode,async(d,row)=>{
    const hold=defer();
    d.context.replyToAsk=()=>hold.wait;
    await send(d);sent(d,oldPiece);
    const run=currentRun(d);
    if(mode==="new-input")d.get("problem").value="新草稿";
    if(mode==="away")await jump(d,peer);
    if(mode==="switch-user"){d.clearAccountState();d.state.currentUser={username:"新账号"};}
    if(mode==="gone")await catalogAt(d,newer);
    hold.resolve(stale());
    await idle();
    assert.equal(d.wire.length,1);
    if(mode==="switch-user"){
      assert(!d.state.passageRef&&!d.snap().draft);return;
    }
    row.outcome=run.outcome;
    row.answer=run.answer;
    assert.equal(run.outcome,"error");assert(run.done);
    assert.match(run.answer,/重选|重新选/);
    if(mode==="new-input"){
      assert.equal(d.snap().draft,"新草稿");assert(!d.state.passageRef);return;
    }
    if(mode==="away"){
      assert(!d.state.passageRef&&!d.snap().draft);await jump(d,original);
    }
    redacted(d);
    assert.equal(d.snap().draft,question);assert.deepEqual([...d.snap().scope],[b]);
    await send(d);assert.equal(d.wire.length,1);
    delete d.context.replyToAsk;
    if(mode==="replace"||mode==="clear"){
      if(mode==="replace"){await swapped(d);pick(d,"新选段");}
      else d.get("clear-passage").click();
      await send(d);assert.equal(d.wire.length,2);
      const last=d.wire[1];
      assert.equal(last.query.problem,question);
      assert.equal(last.query.passage,mode==="replace"?"新选段":undefined);
      assert.equal(last.headers["x-document-version"],mode==="replace"?newer:undefined);
    }
  });
}
for(const [name,status,reason] of [["forbidden",403,"stale"],["plain",409,""],["busy",503,"stale"]]){
  await selected("reject",name,async(d,row)=>{
    const reply=defer();
    d.context.replyToAsk=()=>reply.wait;await send(d);
    const run=currentRun(d);
    reply.resolve(stale(status,reason));await idle();row.answer=run.answer;
    assert.equal(d.wire.length,1);
    assert.doesNotMatch(run.answer,/重选|重新选/);
    assert.equal(d.snap().draft,question);assert.notEqual(run.phase,"done");
  });
}
await selected("reject","sse-error",async(d,row)=>{
  d.context.replyToAsk=()=>new Response("event: done\ndata: error\n\n",{
    headers:{"Content-Type":"text/event-stream"}});
  await send(d);sent(d,oldPiece);
  const run=currentRun(d);row.outcome=run.outcome;
  assert.equal(run.outcome,"error");assert(run.done);
});
await selected("reject","account-wins",async d=>{
  d.context.replyToAsk=()=>stale(409,"stale",{"X-FinRAG-Account-Changed":"1"});
  await send(d);assert(!d.state.currentUser);assert(!d.snap().draft);
  assert(!d.state.passageRef);assert.equal(d.wire.length,1);
});
await test("transport","unicode",async d=>{
  const quote="首行 \n  é"+"山".repeat(791)+"🌊末";
  const doc={...revised,version:rev,text:quote};await jump(d,peer);await jump(d,doc);
  pick(d,quote);await send(d);
  assert.equal(d.wire.length,0);
  assert.equal(d.snap().draft,question);
  assert.match(d.snap().toast,/800/);
  const exact=quote.slice(0,-1);
  assert.equal(Array.from(exact).length,800);
  pick(d,exact);await send(d);sent(d,exact);
  assert.equal(versionHeader(d),rev);
});
await selected("transport","mismatch",async d=>{
  d.state.passageRef={quote:oldPiece,origin:{...d.state.reading,doc:b}};
  d.state.refreshPassage();await send(d);retained(d);
});
await selected("transport","delayed-unchanged",async d=>{
  const hold=defer();d.history.push(hold.wait);await send(d);
  await catalogAt(d,rev);hold.resolve(messages(a));await idle();
  sent(d,oldPiece);assert.equal(versionHeader(d),rev);
});
for(const start of [9128,8126])for(const mode of ["clamp","user","manual","bottom"]){
  await test("reflow",mode+"-"+start,async(d,row)=>{
    const thread=page(d,320,298);
    thread.scrollHeight=11251;thread.scrollTop=mode==="bottom"?11251:start;
    const grid=turns(d,thread);
    row.before=grid.point();
    hidden(d);await jump(d,peer);visible(d,thread);
    assert.equal(thread.scrollTop,10953);
    hidden(d);
    const pending=defer();
    d.history.push(pending.wait);d.texts.push(content("第三本","第三本"));
    d.library.setSelectedBook("第三本");await idle();
    await jump(d,original);
    thread.clientWidth=390;thread.clientHeight=298;thread.scrollHeight=10050;
    grid.line=thread.scrollHeight/thread.children.length;
    thread.scrollTop=mode==="manual"?4451:thread.scrollTop;
    if(mode!=="manual")thread.scrollTop=thread.scrollHeight;
    if(mode==="user")thread.dispatchEvent(new Event("wheel"));
    thread.dispatchEvent(new Event("scroll"));
    visible(d,thread,298,10050);
    row.after=grid.point();
    pending.resolve(messages("第三本"));await idle();
    assert.equal(row.after.px,thread.scrollTop);
    assert.equal(d.snap().draft,question);assert.equal(d.wire.length,0);
    if(mode==="clamp"){
      assert.equal(row.before.anchor,row.after.anchor);
      assert(Math.abs(row.before.inset-row.after.inset)<1e-6);
    }else assert.equal(thread.scrollTop,mode==="manual"?4451:9752);
  });
}
await test("transport","unbound",async d=>{
  d.state.pendingPassage=oldPiece;
  await send(d);assert.equal(d.wire.length,0);assert.equal(d.snap().draft,question);
});
await selected("transport","distinct-version",async d=>{
  d.state.passageRef={quote:oldPiece,origin:{...d.state.reading,version:newer}};
  d.state.refreshPassage();await send(d);retained(d);
});
await selected("transport","different-extra-edition",async d=>{
  const items=shelf();
  items.books.find(entry=>entry.name===b).version=newer;
  d.lists.push(reply(200,items));await d.library.refreshLibrary("",{background:true});
  await idle();await send(d);sent(d,oldPiece);assert.equal(versionHeader(d),rev);
});
await selected("transport","review-post",async d=>{
  const proof={sid:a,turn:"round-1",version:"v",sources:[{info:{id:"other",provided:true}}],
    currentTurn:()=>true,confirmHistory:async()=>true};
  d.state.proof=d.state.following=proof;
  const selections=[{source_id:"other",quote:"有效材料"}];
  d.load("state").namespace.followDraft(proof).selections=selections;
  d.get("ask-form").dispatchEvent(new CustomEvent("submit",{detail:{proof,question,selections}}));
  await idle();
  assert.equal(d.wire.length,1);assert.equal(versionHeader(d),undefined);
  assert.equal(d.wire[0].route,"/ask/evidence");assert.equal(d.wire[0].method,"POST");
  assert.deepEqual(JSON.parse(d.wire[0].body).selections,selections);
});
await selected("reject","late-reselect",async d=>{
  const hold=defer();d.context.replyToAsk=()=>hold.wait;
  await send(d);await swapped(d);d.get("problem").value="另一份草稿";
  pick(d,"新选段");hold.resolve(stale());await idle();
  assert.equal(d.wire.length,1);assert.equal(d.snap().draft,"另一份草稿");
  assert.equal(d.state.pendingPassage,"新选段");assert(d.state.passageReady());
});
await selected("reject","signed-out",async d=>{
  d.context.replyToAsk=()=>stale(401);await send(d);
  assert.equal(d.wire.length,1);assert(!d.state.currentUser);
  assert(!d.state.passageRef&&!d.snap().draft);
});
await selected("draft","remove-confirmed-refresh-fails",async d=>{
  d.lists.push(reply(503,{}));
  d.deletes.push(reply(200,{ok:true,doc_id:a,mode:"remove",job_id:"j1",revision:2,removed_file:false}));
  d.remove();await idle();assert.equal(d.state.selectedBook,"");
  await rebuild(d);await send(d);retained(d);redacted(d);
});
console.log(JSON.stringify(results));
