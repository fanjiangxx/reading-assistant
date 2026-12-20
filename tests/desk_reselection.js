{
const newQuote=sample?.quote??"新选段 🌊é";
const refusal=(status=409,headers={})=>new Response(JSON.stringify(sample?.reply.body??{detail:"opaque"}),{
  status,headers:{...(sample?.reply.headers??{"Content-Type":"application/json","X-FinRAG-Evidence-Error":"stale"}),...headers}
});
const sid=sample?.ask.session_id??a;
async function pending(d){
  const input=d.get("problem");
  input.select??=function(){
    this.selectionStart=0;this.selectionEnd=this.value.length;
    this.dispatchEvent(new Event("select"));
  };
  const answer=defer();
  d.context.replyToAsk=()=>answer.wait;
  pick(d,oldPiece);
  await send(d);
  assert.equal(d.wire.length,1);
  const first=d.wire[0];
  assert.equal(first.query.problem,question);
  assert.equal(first.query.passage,oldPiece);
  assert.equal(first.query.session_id,sid);
  assert.equal(first.query.doc_ids,a+","+b);
  assert.equal(first.headers["x-document-version"],original.version);
  return async(response=refusal())=>{
    answer.resolve(response);await idle();delete d.context.replyToAsk;
    assert.equal(d.wire.length,1);
  };
}
function snapshot(d){
  return {draft:d.snap().draft,scope:d.snap().scope,quote:d.state.pendingPassage,
    version:d.state.reading?.version,edition:d.state.reading?.edition?.version,
    catalog:d.library.targetVersion(a),preview:d.get("passage-preview").textContent,
    marker:d.state.passageRef?.withdrawn===true,ready:!!d.state.passageReady()};
}
async function blocked(d){
  const n=d.calls.length;
  await send(d);
  assert.equal(d.wire.length,1);
  assert.equal(d.calls.length,n);
  assert.equal(d.snap().draft,question);
}
async function again(d,quote=newQuote,version=revised.version,problem=question,extra=true){
  assert.equal(d.wire.length,1);
  await send(d);
  assert.equal(d.wire.length,2);
  const last=d.wire.at(-1);
  assert.equal(last.route,"/ask");
  assert.equal(last.method,"GET");
  assert.equal(last.query.passage,quote);
  assert.equal(last.query.problem,problem);
  assert.equal(last.query.session_id,sid);
  assert.equal(last.query.doc_id,a);
  assert.equal(last.query.doc_ids,extra?a+","+b:undefined);
  assert.equal(last.headers["x-document-version"],version);
  assert.notEqual(last.query.rid,d.wire[0].query.rid);
}
async function switched(d,doc=revised){
  await jump(d,peer);await jump(d,doc);
  assert.equal(d.state.bookFullText,doc.text);
}
function order(width,late){
  return test("orders",sample?.id??(late?"late":"first")+width,async(d,row)=>{
    page(d,width,298);
    const finish=await pending(d);
    if(!late){
      await finish();
      assert(d.state.passageRef.withdrawn);
      assert.equal(d.state.pendingPassage,"");
      assert.equal(d.get("passage-preview").textContent,"");
      await blocked(d);
    }
    await jump(d,peer);
    if(late){
      d.lists.push(packet(sample?.end,listing(newer)));
      await d.library.refreshLibrary("",{background:true});await idle();
    }
    await jump(d,revised);
    assert.equal(d.state.bookFullText,revised.text);
    if(!late)await blocked(d);
    pick(d,newQuote);
    row.before=snapshot(d);
    if(late)await finish();
    row.after=snapshot(d);
    assert.equal(d.calls.filter(c=>c[1]==="/library").length,late?1:0);
    await again(d);
    assert.equal(row.after.preview,newQuote);
    assert.equal(row.after.edition,revised.version);
    assert.deepEqual([...row.after.scope],[b]);
    assert.equal(row.after.draft,question);
  });
}
if(sample){
  await order(sample.width,!!sample.end);
}else{
  for(const width of [320,1480])for(const late of [false,true])await order(width,late);
  for(const edit of ["typed","same-as-suggestion","new-scope","saved","twice","no-change"]){
    await test("editing",edit,async(d,row)=>{
      const finish=await pending(d);
      await swapped(d);pick(d,newQuote);
      const box=d.get("problem");
      if(edit==="typed")box.value="另写的问题";
      if(edit==="same-as-suggestion"||edit==="typed")box.dispatchEvent(new Event("input"));
      if(edit==="new-scope"){d.state.scopeBooks=[b];box.value+="#《"+b+"》";}
      if(edit==="twice")pick(d,newQuote);
      const prior=box.value;
      if(edit==="saved")await jump(d,peer);
      await finish();
      if(edit==="saved"){
        assert(!d.snap().draft);await jump(d,revised);
      }
      row.after=snapshot(d);
      const manual=["typed","same-as-suggestion","new-scope"].includes(edit);
      assert.equal(row.after.draft,manual?prior:question);
      assert.equal(row.after.quote,newQuote);
      await again(d,newQuote,newer,manual?prior:question,!manual||edit==="new-scope");
    });
  }
  for(const kind of ["same-text","missing","bad","stale-body","other-doc","revoked","unchanged","clear"]){
    await test("version",kind,async(d,row)=>{
      const finish=await pending(d);
      await finish();
      if(kind==="clear"){
        d.get("clear-passage").click();
        await send(d);
        assert.equal(d.wire.length,2);
        assert.equal(d.wire[1].query.problem,question);
        assert.equal(d.wire[1].query.passage,undefined);
        assert.equal(d.wire[1].headers["x-document-version"],undefined);return;
      }
      if(kind==="stale-body"){
        pick(d,oldPiece);await blocked(d);return;
      }
      await jump(d,peer);
      if(kind==="other-doc"||kind==="revoked"){
        await jump(d,revised,kind==="other-doc"?book(peer):reply(403,{}));
        assert(!d.state.reading&&!d.state.bookFullText);
        await blocked(d);return;
      }
      const next=kind==="unchanged"?original:
        kind==="same-text"?{...original,version:newer}:
        {...revised,version:kind==="missing"?null:"invalid"};
      await jump(d,next);await blocked(d);
      const phrase=next.text===original.text?oldPiece:newQuote;
      pick(d,phrase);row.after=snapshot(d);
      if(["bad","missing"].includes(kind))await blocked(d);
      else await again(d,phrase,next.version);
    });
  }
  for(const kind of ["pending-denied","late-denied","same-response","fresh-authority","missing-doc","missing-account"]){
    await test("authorization",kind,async(d,row)=>{
      const finish=await pending(d);
      if(kind==="missing-account"){
        await finish();await jump(d,peer);
        const h=defer();await jump(d,revised,h.wait);d.clearAccountState();
        h.resolve(book(revised));await idle();
        assert(!d.state.reading&&!d.state.currentUser&&!d.snap().draft&&!d.state.passageRef);
        assert.equal(d.wire.length,1);return;
      }
      if(kind==="fresh-authority"||kind==="missing-doc"){
        await finish(refusal(403));
        await jump(d,peer);
        if(kind==="missing-doc"){
          await jump(d,revised,book({...revised,doc:undefined}));
          if(d.state.bookFullText)pick(d,newQuote);
          await blocked(d);
        }else{
          await jump(d,revised);pick(d,newQuote);await again(d);
        }
        return;
      }
      await jump(d,peer);
      const h=defer(),item=kind==="same-response"?original:revised;
      await jump(d,item,h.wait);
      if(kind==="late-denied"){h.resolve(book(item));await idle();}
      await finish(refusal(kind==="same-response"?409:403));
      h.resolve(book(item));await idle();
      if(d.state.bookFullText)pick(d,item===original?oldPiece:newQuote);
      row.after=snapshot(d);
      await blocked(d);
      await switched(d);pick(d,newQuote);await again(d);
    });
  }
  for(const timing of ["earlier","after","missing","newer"]){
    await test("catalog",timing,async(d,row)=>{
      const finish=await pending(d);
      const h=defer();
      const lookup=()=>{
        d.lists.push(h.wait);
        return d.library.refreshLibrary("",{background:true});
      };
      const first=timing==="earlier"||timing==="newer"?lookup():null;
      await finish();
      await switched(d);pick(d,newQuote);
      const result=first||lookup();
      h.resolve(listing(timing==="newer"?"3".repeat(64):rev,timing==="missing"?[b]:[b,a]));
      await result;await idle();row.after=snapshot(d);
      if(timing==="earlier")await again(d);
      else if(timing==="missing"){
        assert.equal(d.state.selectedBook,a);assert.equal(d.wire.length,1);
      }else await blocked(d);
    });
  }
  for(const kind of ["account","denied","catalog-during-read","older-response","read-before-error","extra-removed"]){
    await test("scope",kind,async(d,row)=>{
      const finish=await pending(d);
      if(kind==="account"){
        d.clearAccountState();d.state.currentUser={username:"别的读者"};
        await finish();assert(!d.snap().draft&&!d.state.passageRef&&!d.state.reading);return;
      }
      if(kind==="denied"){
        await finish(refusal(403));
        assert(d.state.passageRef.withdrawn);
        pick(d,oldPiece);await blocked(d);return;
      }
      if(kind==="catalog-during-read"){
        await finish();await jump(d,peer);
        const h=defer();await jump(d,revised,h.wait);
        await catalogAt(d,newer);h.resolve(book(original));await idle();
        pick(d,oldPiece);await blocked(d);return;
      }
      if(kind==="older-response"){
        await finish();await jump(d,peer);
        const h=defer();await jump(d,original,h.wait);
        await switched(d);pick(d,newQuote);h.resolve(book(original));await idle();
        assert.equal(d.state.bookFullText,revised.text);await again(d);return;
      }
      if(kind==="extra-removed"){
        await swapped(d);pick(d,newQuote);
        d.lists.push(listing(newer,[a]));await d.library.refreshLibrary("",{background:true});
        await idle();await finish();row.after=snapshot(d);
        assert.equal(d.snap().draft,question);
        assert.deepEqual([...d.snap().scope],[]);
        await again(d,newQuote,newer,question,false);return;
      }
      await switched(d);pick(d,newQuote);await finish();row.after=snapshot(d);
      await again(d);
    });
  }
}
console.log(JSON.stringify(results));
}
