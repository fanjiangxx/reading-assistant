const results=[];
const messages=doc=>Array.from({length:80},(_,i)=>({
  role:i%2?"assistant":"user",content:doc+" 第"+i+"行 海岸观察。潮汐时间和风向。"
}));
const idle=async()=>{await flush();await flush();};
const oldPiece=sample?.ask.passage??"原选段 🌊é";
const original=sample?.reads[0]??{doc:a,text:oldPiece+" · 其他位置",version:rev};
const revised=sample?.reads.at(-1)??{doc:a,text:"新选段 🌊é · 其他位置",version:newer};
const peer=sample?.reads[1]??{doc:b,text:"配套读物",version:rev};
const question=sample?.ask.problem??"保留问题与首稿#《"+b+"》";
const book=({doc,text,version})=>reply(200,{ok:true,doc_id:doc,text},"",
  version?{"X-Document-Version":version}:{});
async function jump(d,source,packet=book(source)){
  d.texts.push(packet);
  await d.library.setSelectedBook(source.doc);
  await idle();
}
function pick(d,quote){
  assert(d.state.bookFullText.includes(quote));
  const node=d.get("reader-body");
  node.nodeType=1;
  d.context.getSelection=()=>({rangeCount:1,toString:()=>quote,
    getRangeAt:()=>({commonAncestorContainer:node,toString:()=>quote})});
  d.document.dispatchEvent(new Event("selectionchange"));
  d.get("ask-from-selection").click();
  assert.equal(d.state.liveSelection,quote);
  assert(d.get("passage-chip").classList.contains("on"));
}
async function send(d,deep=false){
  const ev=new Event("submit",{cancelable:true});
  d.state.deepMode=deep;
  d.get("ask-form").dispatchEvent(ev);
  await idle();
}
async function test(area,name,fn,first=original){
  const row={area,name};results.push(row);
  let d;
  try{
    d=await desk(sample?.begin.body??shelf(),true,book(first));
    assert.equal(d.state.currentSessionId,sample?.ask.session_id??a);
    d.get("problem").value=question;
    if(area==="passage")pick(d,oldPiece);
    await fn(d,row);
    assert.equal(d.snap().errors.length,0);
  }catch(e){row.error=e.stack;}
  if(d){
    const {draft,selected,scope,toast,sid,passage}=d.snap();
    Object.assign(row,{draft,selected,scope,toast,sid,passage,wire:d.wire,
      calls:d.calls.map(([m,p,n])=>[m,p,n])});
  }
}
const attempt=(name,fn,first)=>test("passage",name,fn,first);
function retained(d){
  assert.equal(d.wire.length,0);
  assert.equal(d.snap().draft,question);
  assert.deepEqual([...d.snap().scope],[b]);
  assert.equal(d.get("passage-preview").textContent,"");
  assert.match(d.snap().toast,/重选|移除|清除/);
}
async function checkOld(d,row){
  d.posts.push(packet(sample?.old,reply(409,{ok:false,job_id:"j1",committed:true,
    status:"deleted",availability:"deleted"})));
  d.gets.push(packet(sample?.detail,receipt("put",{current:false,status:"deleted",availability:"deleted"})));
  d.lists.push(packet(sample?.end,listing(newer)));
  begin(d,"put");await d.tick(2100);check(d,"put");await idle();
  const [post,lookup]=d.calls.filter(c=>c[1].startsWith("/upload"));
  assert.equal(post[5],lookup[5]);
  assert.equal(lookup[2],sample?.old.body.job_id??"j1");
  await d.library.setSelectedBook(a);await idle();
  await jump(d,peer);await jump(d,revised);
  assert.equal(d.state.bookFullText,revised.text);
  assert(!d.state.bookFullText.includes(oldPiece));
  assert.equal(d.wire.length,0);
  assert.equal(d.snap().draft,question);
  row.preview=d.get("passage-preview").textContent;
  await send(d);
  retained(d);
}
await attempt(sample?.id??"same-name",checkOld);
function hidden(d){
  hide(d);
  const el=d.get("thread");
  el.clientHeight=0;
  el.scrollHeight=0;
}
function visible(d,view,height=298,total=11251){
  d.get('assistant').hidden=false;
  view.clientHeight=height;view.scrollHeight=total;
  for(const [el,fn] of d.watchers)if(el===view)fn();
}
async function cross(d,row,mode){
  const thread=page(d,320,298);thread.scrollHeight=11251;thread.scrollTop=9003;
  turns(d,thread);
  hidden(d);await jump(d,peer);visible(d,thread);
  row.firstGap=thread.scrollHeight-thread.clientHeight-thread.scrollTop;
  thread.scrollTop=6553;
  hidden(d);await jump(d,original);visible(d,thread);
  row.back=thread.scrollTop;thread.scrollTop=thread.scrollHeight;
  hidden(d);await jump(d,peer);visible(d,thread);
  row.peer=thread.scrollTop;
  hidden(d);await jump(d,original);visible(d,thread);
  row.endGap=thread.scrollHeight-thread.clientHeight-thread.scrollTop;
  assert.equal(row.back,9003);assert.equal(row.peer,6553);
  assert.equal(mode==="first"?row.firstGap:row.endGap,0);
}
async function catalogAt(d,version){
  d.lists.push(listing(version));
  await d.library.refreshLibrary("",{background:true});await idle();
}
async function swapped(d){
  await jump(d,peer);
  await catalogAt(d,newer);
  await jump(d,revised);
}
function sent(d,expected,doc=a){
  assert.equal(d.wire.length,1);
  const [{query,method,route}]=d.wire;
  assert.equal(query.doc_id,doc);
  assert.equal(query.passage,expected);
  assert.equal(query.problem,question);
  assert.equal(query.session_id,doc);
  assert.equal(method,"GET");
  assert.equal(route,"/ask");
  if(doc===a)assert.equal(query.doc_ids,a+","+b);
}
if(!sample){
  await attempt("matching",async d=>{
    await jump(d,peer);await jump(d,original);
    await send(d);sent(d,oldPiece);
  });
  await attempt("changed-same-text",async d=>{
    await jump(d,peer);await catalogAt(d,newer);
    await jump(d,{...original,version:newer});await send(d);retained(d);
  });
  await attempt("changed-same-version",async d=>{
    await jump(d,peer);await jump(d,{...revised,version:rev});
    await send(d);retained(d);
  });
  await attempt("before-reload",async d=>{
    await catalogAt(d,newer);await send(d);retained(d);
    assert.equal(d.state.bookFullText,original.text);
  });
  await attempt("never-resurrect",async d=>{
    await jump(d,peer);await catalogAt(d,newer);await catalogAt(d,rev);
    await jump(d,original);await send(d);retained(d);
  });
  await attempt("clear",async d=>{
    await swapped(d);await send(d);retained(d);
    d.get("clear-passage").click();await send(d);sent(d,undefined);
  });
  await attempt("pick-again",async d=>{
    await swapped(d);pick(d,"新选段 🌊é");await send(d);sent(d,"新选段 🌊é");
  });
  await attempt("deep",async d=>{await swapped(d);await send(d,true);retained(d);});
  await attempt("no-version",async d=>{
    await jump(d,peer);await jump(d,{...original,version:null});
    await send(d);retained(d);
  });
  await attempt("no-initial-version",async d=>{
    await send(d);retained(d);
  },{...original,version:"unconfirmed"});
  await attempt("text-delayed",async d=>{
    const hold=defer();
    await jump(d,peer);await jump(d,original,hold.wait);
    await send(d);retained(d);
    hold.resolve(book(original));await idle();
    await send(d);sent(d,oldPiece);
  });
  await attempt("wrong-late",async d=>{
    const hold=defer();
    await jump(d,peer);await jump(d,original,hold.wait);
    await swapped(d);hold.resolve(book(original));await idle();
    await send(d);retained(d);assert.equal(d.state.bookFullText,revised.text);
  });
  await attempt("delete-unknown",async d=>{
    d.deletes.push("lost");d.remove();await idle();
    await send(d);assert(!d.wire.length);assert.equal(d.snap().draft,question);
    assert.equal(d.calls.filter(c=>c[1]==="/library/delete").length,1);
  });
  await attempt("put-unknown",async d=>{
    d.posts.push("lost");begin(d,"put");await idle();await send(d);
    assert(!d.wire.length);assert.equal(d.snap().draft,question);
    assert.equal(d.calls.filter(c=>c[1]==="/upload").length,1);
  });
  await attempt("unsent",async d=>{
    d.posts.push(stop());begin(d,"put");await idle();
    await send(d);sent(d,oldPiece);
  });
  await attempt("replace-ready",async d=>{
    d.texts.push(book(revised));d.posts.push(ready());d.lists.push(listing(newer));
    begin(d,"put");await idle();assert.equal(d.state.bookFullText,revised.text);
    await send(d);retained(d);
  });
  await attempt("another-book",async d=>{
    await jump(d,peer);d.get("problem").value=question;pick(d,peer.text);
    const data=shelf(rev);data.books.find(r=>r.name===a).version=newer;
    d.lists.push(reply(200,data));await d.library.refreshLibrary("",{background:true});
    await send(d);sent(d,peer.text,b);
  });
  await attempt("changed-back-before-text",async d=>{
    const hold=defer();await jump(d,peer);await jump(d,original,hold.wait);
    await catalogAt(d,newer);hold.resolve(book(original));await idle();
    await send(d);retained(d);
  });
  await attempt("valid-while-peer-unknown",async d=>{
    d.deletes.push("lost");d.remove(b);await idle();await send(d);sent(d,oldPiece);
  });
  await attempt("first-without-session",async d=>{
    d.menus.push([]);await jump(d,peer);d.get("problem").value=question;pick(d,peer.text);
    await catalogAt(d,newer);await send(d);
    assert(!d.calls.some(c=>c[1].includes("create")));
    assert(!d.wire.length);assert.equal(d.snap().draft,question);
  });
  for(const mode of ["edition","clear","reselect","book","user","reload"]){
    await attempt("history-"+mode,async d=>{
      const hold=defer();
      d.history.push(hold.wait);await send(d);
      assert.equal(d.calls.at(-1)[1],"/sessions/messages");
      if(mode==="edition")await catalogAt(d,newer);
      if(mode==="clear")d.get("clear-passage").click();
      if(mode==="reselect")pick(d,"其他位置");
      if(mode==="book")await jump(d,peer);
      if(mode==="user"){d.clearAccountState();d.state.currentUser={username:"读者乙"};}
      if(mode==="reload"){
        d.texts.push(book(revised));await d.library.publicationReady(a);
      }
      hold.resolve(messages(a));await idle();assert.equal(d.wire.length,0);
      if(!["book","user"].includes(mode))assert.equal(d.snap().draft,question);
      if(mode==="reselect"){await send(d);sent(d,"其他位置");}
      if(mode==="user")assert(!d.snap().passage&&!d.snap().draft);
    });
  }
  await attempt("first-draft",async d=>{
    d.menus.push([]);await jump(d,peer);
    d.get("problem").value=question;pick(d,peer.text);
    await jump(d,original);await catalogAt(d,newer);
    await jump(d,{...peer,version:newer,text:"新附册"});
    const take=d.get("scope-row").children.find(c=>c.id==="recover-first-draft");
    assert(take);take.click();await send(d);
    assert(!d.wire.length);assert.equal(d.snap().draft,question);
    assert(!d.snap().passage);
  });
  for(const m of ["first","bottom"])await test("layout",m,(d,r)=>cross(d,r,m));
  await attempt("valid-proof-separate",async d=>{
    await swapped(d);
    const proof={sid:a,turn:"round-1",version:"v",sources:[{info:{id:"other",provided:true}}],
      currentTurn:()=>true,confirmHistory:async()=>true};
    d.state.following=d.state.proof=proof;
    const selections=[{source_id:"other",quote:"有效材料"}];
    d.load("state").namespace.followDraft(proof).selections=selections;
    const ev=new CustomEvent("submit",{detail:{proof,question,selections}});
    d.get("ask-form").dispatchEvent(ev);await idle();
    const [call]=d.wire;assert.equal(d.wire.length,1);
    assert.equal(call.route,"/ask/evidence");assert.equal(call.method,"POST");
    assert.equal(JSON.stringify(call).includes(oldPiece),false);
    assert.deepEqual(JSON.parse(call.body).selections,selections);
  });
  await attempt("upload-status-list-unavailable",async d=>{
    d.posts.push(reply(409,{ok:false,job_id:"j1",committed:true,status:"deleted",availability:"deleted"}));
    d.gets.push(receipt("put",{current:false,status:"deleted",availability:"deleted"}));
    d.lists.push(reply(503,{}));begin(d,"put");await d.tick(2100);check(d,"put");await idle();
    await send(d);assert(!d.wire.length);assert.equal(d.snap().draft,question);
  });
  await attempt("ack-before-list",async d=>{
    const hold=defer();d.texts.push(book(revised));d.posts.push(ready());d.lists.push(hold.wait);
    begin(d,"put");await idle();assert.equal(d.state.bookFullText,revised.text);
    hold.resolve(listing(newer));await idle();await send(d);retained(d);
    pick(d,"新选段 🌊é");await send(d);sent(d,"新选段 🌊é");
  });
  await attempt("returned-run",async d=>{
    const api=d.load("state").namespace;
    await send(d);sent(d,oldPiece);
    const run=api.runs.get(a);run.done=true;
    await catalogAt(d,newer);api.returnQuestion(run);
    assert.equal(d.snap().draft,question);
    await send(d);assert.equal(d.wire.length,1);
    assert.equal(d.get("passage-preview").textContent,"");
  });
  await attempt("reselected-same-quote",async d=>{
    const hold=defer();d.history.push(hold.wait);
    await send(d);pick(d,oldPiece);hold.resolve(messages(a));await idle();
    assert.equal(d.wire.length,0);
    await send(d);sent(d,oldPiece);
  });
  for(const mode of ["manual","gesture","user","wide","late","resize","new-turn","x2","again","notes"]){
    await test("layout",mode,async(d,row)=>{
      const thread=page(d,320,298);
      thread.scrollHeight=11251;thread.scrollTop=mode==="resize"?9256:9003;
      const grid=turns(d,thread);row.before=grid.point();
      if(mode!=="wide")hidden(d);
      await jump(d,peer);
      if(mode==="wide"){
        assert.equal(thread.scrollTop,10953);
        await jump(d,original);assert.equal(thread.scrollTop,9003);return;
      }
      if(mode==="manual"||mode==="gesture"||mode==="user"||mode==="new-turn"){
        if(mode==="user")d.clearAccountState();
        if(mode==="new-turn")thread.append("新的回答");
        thread.clientHeight=298;thread.scrollHeight=11251;
        thread.scrollTop=4850;
        if(mode==="gesture")thread.dispatchEvent(new Event("wheel"));
        if(mode==="manual")thread.dispatchEvent(new Event("scroll"));
        visible(d,thread);assert.equal(thread.scrollTop,4850);return;
      }
      if(mode==="late"){
        const pending=defer();
        d.history.push(pending.wait);d.texts.push(content("第三本","第三本"));
        d.library.setSelectedBook("第三本");await idle();
        await jump(d,original);pending.resolve(messages("第三本"));await idle();
      }else if(mode==="x2"){
        await jump(d,original);await jump(d,peer);
      }else if(mode==="resize"){
        await jump(d,original);grid.line=9540/80;
        visible(d,thread,315,9540);row.after=grid.point();
        assert.equal(row.before.anchor,row.after.anchor);
        assert(Math.abs(row.before.inset-row.after.inset)<1e-6);return;
      }else if(mode==="notes"){
        d.document.dispatchEvent(new CustomEvent("view-catalog",{detail:{kind:"note",items:[]}}));
        d.get("notes-list").textContent="同轮笔记";
      }
      visible(d,thread);
      assert.equal(thread.scrollTop,mode==="late"?9003:10953);
      if(mode==="again"){
        thread.scrollTop=4850;thread.dispatchEvent(new Event("scroll"));
        visible(d,thread);assert.equal(thread.scrollTop,4850);
      }
      assert(!d.wire.length);assert.equal(d.get("reader-body").scrollTop,mode==="late"?741:0);
    });
  }
}
console.log(JSON.stringify(results));
