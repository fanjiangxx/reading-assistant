const report={};
const rev="a".repeat(64), newer="b".repeat(64), other="新册.pdf";
function shelf(version=rev, names=[b,a]) {
  return {ok:true,publication_protocol:1,books:books(...names).books.map(t=>({...t,version}))};
}
const listing=(v,n)=>reply(200,shelf(v,n));
const stop=()=>reply(503,{ok:false,sent:false});
const unclear=()=>reply(503,{ok:false,retryable:true},"2");
const receipt=(op,fields={},doc=a)=>result({
  job_id:"j1",operation:op,doc_id:doc,outcome:"ready",committed:true,current:true,
  ...(op==="put"?{filename:doc,status:"ready",availability:"available",chunks:3}:
    {status:"deleted",availability:"deleted"}),...fields
});
function select(d,name=a) {
  return d.get("book-list").querySelectorAll(".book-node").find(n=>n.dataset.book===name);
}
function confirm(d) {
  const btn=d.action();
  if(btn?.textContent.includes("替换")){btn.click();btn.click();}
}
function check(d,op) {
  const btn=op==="put"?d.action():select(d)?.querySelector(".book-delete");
  btn?.click();btn?.click();
}
function begin(d,op) {
  if(op==="put"){d.upload(a);confirm(d);}
  else d.remove();
}
const make=async (catalog=shelf(),crypto=true)=>{
  const d=await desk(catalog,crypto);
  d.lists.push(listing(newer));
  d.texts.push(content(a,"新版"));
  return d;
};
for(const [name,catalog] of Object.entries({
  legacy:books(b,a),absent:shelf(null),upper:shelf("A".repeat(64)),short:shelf("b"),
  string:{...shelf(),publication_protocol:"1"},duplicate:shelf(rev,[b,a,a]),noCrypto:shelf(),
})) {
  const d=await make(catalog,name!=="noCrypto");
  d.upload(a);
  confirm(d);
  d.remove();
  await flush();
  report[name]=d.snap();
}
{
  const d=await make({ok:true,books:[]});
  d.upload(other);
  await flush();
  report.emptyOld=d.snap();
}
{
  const d=await make(shelf(rev,[]));
  d.posts.push(stop(),stop(),stop());
  d.upload(a,b);
  await flush();
  d.upload(a);
  await flush();
  report.emptyNew=d.snap();
}
for (const op of ["put","delete"]) {
  for(const [name,response] of Object.entries({
    lost:"lost",unsent:stop(),unknown:unclear(),pending:pending(),
    denied:reply(403,{}),conflict:reply(409,{ok:false}),expired:reply(401,{}),
    swapped:reply(409,{},null,{"X-FinRAG-Account-Changed":"1"}),
    bad:reply(503,null,"4"),badFlag:reply(503,{ok:false,sent:"false"},"3"),
  })) {
    const d=await make();
    (op==="put"?d.posts:d.deletes).push(response);
    const past={status:"superseded",availability:"superseded",current:false};
    d.gets.push(receipt(op,op==="delete"?past:{}));
    begin(d,op);
    await d.tick(100);
    report[op+name+"Start"]=d.snap();
    if(["lost","pending","unknown","bad","badFlag"].includes(name)) {
      if(name!=="pending"||op==="delete")check(d,op);
      await d.tick(4100);
    }
    report[op+name]=d.snap();
  }
  for (const [name,fields] of Object.entries({
    wrongAction:{operation:op==="put"?"delete":"put"},wrongDoc:{doc_id:b},
    noTarget:{doc_id:null},badCommit:{committed:"true"},badCurrent:{current:1},
    wrongOutcome:{outcome:"failed"},noId:{job_id:null},wrongId:{job_id:"foreign"},
    impossible:{current:false},wrongStatus:{status:"superseded",availability:"superseded"},
  })) {
    const d=await make();
    (op==="put"?d.posts:d.deletes).push(name==="wrongId"?pending():"lost");
    d.gets.push(receipt(op,fields));
    begin(d,op);
    await d.tick(2000);
    if(!d.calls.some(c=>c[1]==="/upload/status"))check(d,op);
    await d.tick(100);
    report[op+name]=d.snap();
  }
  {
    const d=await make();
    (op==="put"?d.posts:d.deletes).push("lost");
    d.gets.push(unclear(),receipt(op));
    begin(d,op);
    await d.tick(2000);
    if(!d.calls.some(c=>c[1]==="/upload/status"))check(d,op);
    await d.tick(100);
    report[op+"keyWait"]=d.snap();
    check(d,op);
    await d.tick(1900);
    check(d,op);
    await flush();
    report[op+"keyDone"]=d.snap();
  }
  {
    const d=await make(),hold=defer();
    (op==="put"?d.posts:d.deletes).push(hold.wait);
    begin(d,op);
    await flush();
    d.clearAccountState();
    d.state.currentUser={username:"他人"};
    d.get("problem").value="无关草稿";
    hold.resolve(pending());
    await d.tick(4000);
    report[op+"switch"]=d.snap();
  }
  {
    const d=await make();
    if(op==="put")d.upload(a);
    else select(d).querySelector(".book-delete").click();
    report[op+"prompt"]=d.snap();
    await d.library.refreshLibrary("",{background:true});
    if(op==="put")confirm(d);
    else d.get("confirm-ok").click();
    await flush();
    report[op+"changed"]=d.snap();
  }
}
{
  const d=await make();
  d.upload(a);
  const row=d.get("import-queue").children[0];
  row.querySelectorAll("button").find(t=>t.textContent==="取消")?.click();
  confirm(d);
  await flush();
  report.cancel=d.snap();
}
{
  const d=await make();
  d.posts.push("lost");
  d.gets.push(receipt("put",{status:"deleted",availability:"deleted",current:false}));
  begin(d,"put");await d.tick(2000);
  if(!d.calls.some(c=>c[1]==="/upload/status"))check(d,"put");
  await flush();
  report.removed=d.snap();
}
{
  const d=await make();
  d.posts.push("lost");
  d.gets.push(receipt("put",{status:"queued",availability:"unpublished",outcome:"queued",
    committed:false,current:false}),receipt("put"));
  begin(d,"put");await d.tick(2000);
  if(!d.calls.some(c=>c[1]==="/upload/status"))check(d,"put");
  await d.tick(2500);report.adopt=d.snap();
}
for (const [name,first,delay] of [["wrong",pending("bad","3"),3000],["missing",reply(503,{ok:false},"4"),4000]]) {
  const d=await make();
  d.posts.push(queued());
  d.gets.push(first,receipt("put"));
  begin(d,"put");await d.tick(2129);check(d,"put");await d.tick(delay);
  report[name]=d.snap();
}
{
  const d=await make();
  d.posts.push(reply(200,{ok:true,...job("j1")}));
  begin(d,"put");await flush();report.sync=d.snap();
}
{
  const d=await make();
  d.deletes.push(reply(200,{ok:true,job_id:"d1",doc_id:a,mode:"remove",revision:9,removed_file:false}));
  d.remove();await flush();report.rebuilt=d.snap();
}
{
  const d=await make();
  d.posts.push(pending());
  d.gets.push(...Array.from({length:30},()=>pending()),receipt("put"));
  begin(d,"put");await d.tick(60000);
  report.end=d.snap();check(d,"put");await d.tick(2000);report.oneMore=d.snap();
}
{
  const d=await make();
  d.posts.push(queued(),stop());
  d.gets.push(receipt("put",{committed:false,current:false,outcome:"failed",
    status:"failed",availability:"unpublished",error:"失败"}));
  begin(d,"put");await d.tick(2000);
  report.retryPrompt=d.snap();check(d,"put");await flush();report.retry=d.snap();
}
{
  const d=await make();
  d.deletes.push("lost");
  d.gets.push(receipt("delete",{current:false,status:"superseded",availability:"superseded"}));
  d.lists.push(listing(newer));
  d.remove();await flush();check(d,"delete");
  await d.library.refreshLibrary("",{background:true});
  await d.tick(2100);report.redraw=d.snap();
}
for(const op of ["put","delete"]) {
  for(const name of ["deniedRead","pendingSwitch","notDelivered","malformed"]) {
    const d=await make();
    const direct=op==="put"?{ok:true,...job("j1"),current:"false",outcome:"failed"}:
      {ok:true,job_id:"d1",doc_id:a,mode:"remove",revision:9,removed_file:false,operation:"put"};
    (op==="put"?d.posts:d.deletes).push(name==="malformed"?reply(200,direct):"lost");
    d.gets.push(name==="deniedRead"?reply(403,{}):stop());
    begin(d,op);await d.tick(100);
    if(name!=="malformed")check(d,op);
    if(name==="pendingSwitch"){
      d.clearAccountState();d.state.currentUser={username:"新账号"};
    }
    await d.tick(2000);
    report[op+name]=d.snap();
  }
}
{
  const d=await make();
  d.posts.push("lost");
  d.gets.push(receipt("put",{job_id:"foreign",operation:"delete"}),receipt("put"));
  begin(d,"put");await flush();check(d,"put");await d.tick(2000);
  check(d,"put");await d.tick(2000);report.poison=d.snap();
}
{
  const d=await make();
  d.posts.push("lost",stop());
  d.gets.push(receipt("put",{committed:false,current:false,outcome:"failed",
    status:"failed",availability:"unpublished",error:"失败"}));
  begin(d,"put");await flush();check(d,"put");await d.tick(2200);
  report.recoveredFailure=d.snap();
  if(d.action()?.textContent==="重新上传")check(d,"put");
  await flush();report.retryRecovered=d.snap();
}
{
  const d=await make();
  const hold=defer();
  d.deletes.push("lost");
  d.gets.push(hold.wait);
  d.remove();await flush();
  check(d,"delete");await d.tick(2100);
  await d.library.refreshLibrary("",{background:true});
  d.lists.push(listing(newer,[]));
  hold.resolve(receipt("delete",{current:false,status:"superseded",availability:"superseded"}));
  await flush();
  report.historical=d.snap();
}
console.log(JSON.stringify(report));
