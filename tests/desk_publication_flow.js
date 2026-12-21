// Runs after the offline desk harness. Only explicit reader actions start writes.
const report={};
const catalog=(names=[b,a,x],version="b")=>reply(200,collection(names,version));
function collection(names,version="a"){
  return {ok:true,publication_protocol:1,books:books(...names).books.map(item=>({
    ...item,version:version.repeat(64)
  }))};
}
const sync=(id="j1",name=x)=>reply(200,{ok:true,...job(id,{},name),mode:"sync-fallback"});
function receipt(status="ready",id="j1",doc=x,extra={},ok=true){
  const past=["superseded","deleted"].includes(status);
  const current=status==="ready";
  const base=past?{}:{filename:doc,chunks:current?3:0};
  return result({operation:"put",job_id:id,doc_id:doc,status,
    outcome:past?"ready":status,current,committed:current||past,
    availability:past?status:current?"available":"unpublished",...base,...extra},ok);
}
const done=receipt();
const denied=reply(403,{ok:false,error:"internal"});
const changed=reply(409,{},null,{"X-FinRAG-Account-Changed":"1"});
const unknown=()=>reply(503,{ok:false,retryable:true},"2");
function replace(d,index=0){
  const button=d.action(index);
  assert.equal(button?.textContent,"确认替换");
  button.click();
}
function twice(button){
  button?.click();
  button?.click();
}
async function once(label,post,replies=[],list=catalog(),name=x){
  const d=await desk();
  d.posts.push(post);
  d.gets.push(...replies);
  d.lists.push(list);
  d.upload(name);
  await d.drain(95);
  report[label]=d.snap();
  return d;
}
await once("pending",pending("j1","3"),[pending("j1","4"),done]);
await once("date",pending("j1",new Date(6000).toUTCString()),[done]);
await once("queue",queued(),[receipt("queued"),receipt("running"),done]);
{
  const d=await desk(),y="another.txt",hold=defer();
  d.posts.push(sync(),sync("j2",y));
  d.lists.push(hold.wait,catalog([a,b,x,y]));
  d.upload(x,y);
  await flush();
  hold.resolve(catalog([a,b,x]));
  await d.drain();
  for (const index of [0,1]) {
    assert.equal(d.snap(index).status,"done");
    assert.equal(d.snap(index).action,undefined,"parallel receipts must not invalidate each other's refresh");
  }
}
await once("ready",reply(200,{ok:true,...job("j1")}));
await once("sync",sync());
await once("refreshFail",sync(),[],reply(503,{}));
await once("invalidList",sync(),[],reply(200,{ok:false,books:[]}));
await once("invalid",null,[],catalog(),"空.mobi");
for(const [name,post] of Object.entries({
  lost:"lost",timeout:"timeout",empty:reply(200,null),junk:reply(200,{ok:1,status:"ready"}),
  noId:reply(202,{ok:true,status:"queued"}),blank:pending(" "),weird:pending("x?z"),
  pendingNoId:unknown(),fake:reply(200,{ok:true,status:"ready",chunks:1}),
  fakeSync:reply(200,{...legacy().data,job_id:"j1"}),bad202:reply(202,legacy().data),
  noAccess:denied,replaced:changed,expired:reply(401,{}),tooLarge:reply(413,{ok:false}),
  noReceipt:legacy(),unsent:reply(503,{ok:false,sent:false}),conflict:reply(409,{ok:false}),
  partialReady:reply(200,{ok:true,...job("j1",{availability:undefined})}),
  pendingBad:reply(503,{ok:true,status:"ready",job_id:"j1",retryable:true}),
  tooLong:pending("a".repeat(65)),mustWait:pending("j1","65")
})){
  const d=await once(name,post);
  if(name==="mustWait"){twice(d.action());await flush();report.early=d.snap();}
}
for(const [name,resp] of Object.entries({
  wrong:receipt("ready","other"),missing:receipt("ready","j1",x,{job_id:undefined}),
  mismatch:receipt("ready","j1",b),stale:receipt("ready","j1",x,{availability:"deleted"}),
  false:receipt("ready","j1",x,{},false),string:receipt("ready","j1",x,{},"true"),
  unsigned:receipt("ready","j1",x,{availability:undefined}),
  noChunks:receipt("ready","j1",x,{chunks:undefined}),unknown:result({}),wrongPending:pending("other"),
  uncommitted:receipt("deleted","j1",x,{committed:false}),broken:"lost",denied,
  swapped:changed,unauth:reply(401,{}),notFound:reply(404,{ok:false}),
  wrongOp:receipt("ready","j1",x,{operation:"delete"})
}))await once("get_"+name,queued(),[resp]);
for(const [name,resp] of Object.entries({
  contradiction:receipt("ready","j1",x,{error:"failed"}),
  shadow:reply(200,{ok:true,job_id:"j2",job:done.data.job}),
  invalidRetry:receipt("failed","j1",x,{availability:"available"}),
  committed:receipt("failed","j1",x,{committed:true})
}))await once(name,queued(),[resp]);

function pastWrite(status,committed=true){
  return reply(409,{ok:false,committed,job_id:"j1",status,availability:status});
}
await once("oddHistory",pastWrite("deleted",false));
for(const status of ["deleted","superseded"]){
  await once(status,queued(),[receipt(status)]);
  const d=await once("first_"+status,pastWrite(status),[receipt(status)]);
  twice(d.action());
  await d.drain();
  report["post_"+status]=d.snap();
}
for(const [name,extra] of Object.entries({
  falseOk:{ok:true},notSent:{sent:false},wrongDoc:{doc_id:b},wrongOp:{operation:"delete"},
  noId:{job_id:undefined},current:{current:true},noProof:{committed:"true"},wrongTarget:{filename:b},
  wrongVersion:{availability:"deleted"},wrongOutcome:{outcome:"failed"}
}))await once("badPrior_"+name,reply(409,{...pastWrite("superseded").data,...extra}));
for(const [name,value] of Object.entries({
  current:done,failed:receipt("failed"),waiting:receipt("queued"),
  different:receipt("deleted","old"),wrongOp:receipt("deleted","j1",x,{operation:"delete"}),
  differentBook:receipt("superseded","j1",b),uncommitted:receipt("deleted","j1",x,{committed:false})
})){
  const d=await once("prior_"+name,pastWrite("deleted"),[value]);
  twice(d.action());
  await d.drain();
  report["check_"+name]=d.snap();
}
{
  const d=await once("lostAck","lost",[unknown(),done]);
  twice(d.action());
  await flush();
  report.earlyCheck=d.snap();
  await d.drain();
  report.checked=d.snap();
  await d.library.refreshLibrary("",{background:true});
  report.checkedShelf=d.snap();
  d.lists.push(catalog());
  twice(d.action());
  await d.drain();
  report.found=d.snap();
}
{
  const d=await once("limit",pending(),Array(35).fill(pending()));
  d.gets.splice(0,d.gets.length,done);
  twice(d.action());
  await d.drain();
  report.manual=d.snap();
}
for(const duplicate of [false,true]){
  const d=await once(duplicate?"oneRetry":"failed",queued(),[receipt("failed")]);
  const id=duplicate?"j1":"j2";
  d.posts.push(queued(id));
  d.gets.push(receipt("ready",id));
  twice(d.action());
  await d.drain();
  report[duplicate?"oldReceipt":"retry"]=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.posts.push(queued(),queued("j2",b));
  d.gets.push(hold.wait,receipt("ready","j2",b));
  d.lists.push(catalog([a,b]),catalog());
  d.upload(x,b);
  await flush();
  report.confirmSecond=d.snap(1);
  replace(d,1);
  await d.drain();
  report.parallel=d.snap(1);
  hold.resolve(done);
  await d.drain();
  report.both=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.posts.push(queued());
  d.gets.push(hold.wait);
  d.upload(x);
  await d.step();
  await d.library.setSelectedBook(b);
  d.lists.push(catalog());
  hold.resolve(done);
  await d.drain();
  report.switched=d.snap();
}
for(const when of ["pending","xhr","get","list"]){
  const d=await desk(),hold=defer();
  d.posts.push(when==="xhr"?hold.wait:queued());
  d.gets.push(when==="get"?hold.wait:done);
  d.lists.push(hold.wait);
  d.upload(x);
  await flush();
  if(when==="get"||when==="list")await d.step();
  d.clearAccountState();
  d.state.currentUser={username:"合成乙"};
  d.state.selectedBook=b;
  hold.resolve(when==="xhr"?changed:when==="list"?catalog([x]):done);
  await d.drain();
  report["late_"+when]=d.snap();
}
for(const [name,answer,list] of [
  ["removed",removed(),catalog([b])],["legacyDel",reply(200,{...removed().data,job_id:"original-delete",revision:12}),catalog([b])],
  ["rebuilt",removed(),catalog([a,b])],["refreshLost",removed(),"lost"],
  ["rejected",denied,catalog([b])],["ambiguous",pending("delete-1"),catalog([a,b])],
  ["lost","lost",reply(503,{})],["wrong",reply(200,{...removed().data,doc_id:b}),catalog([a,b])],
  ["bad",reply(200,{ok:true}),catalog([a,b])],["swapped",changed,catalog([a,b])],
  ["newUser",removed(),catalog([b])],["switch",removed(),catalog([b,a])],
  ["gone",reply(404,{ok:false}),catalog([b,a])],
  ["noJob",reply(200,{ok:true,mode:"remove_rebuilt",doc_id:a,removed_file:true,deleted_chunks:1,
    chunks:2,docs:[b]}),catalog([b])],["conflict",reply(409,{ok:false}),catalog([a,b])]
]){
  const d=await desk(),hold=defer();
  d.deletes.push(hold.wait);
  d.lists.push(list);
  d.remove();
  await flush();
  report["pre_"+name]=d.snap();
  if(name==="switch")await d.library.setSelectedBook(b);
  if(name==="newUser"){d.clearAccountState();d.state.currentUser={username:"合成乙"};d.state.selectedBook=b;}
  hold.resolve(answer);
  await flush();
  report["del_"+name]=d.snap();
}
{
  const d=await desk();
  d.lists.push(reply(200,{books:[{name:a},{name:b}]}));
  await d.library.refreshLibrary();
  d.upload(x);
  await flush();
  report.boot=d.snap();
}
for (const reuse of [false,true]){
  const d=await desk();
  d.posts.push(reuse?sync():queued(),queued("j1",b));
  d.gets.push(done);
  d.lists.push(catalog());
  if(reuse){
    d.upload(x);
    await flush();
    d.upload(b);
  }else d.upload(x,b);
  replace(d,1);
  await d.drain();
  report[reuse?"reused":"duplicate"]=d.snap(1);
}
{
  const d=await desk(),hold=defer();
  d.posts.push(sync());d.lists.push(hold.wait);
  d.upload(x);await flush();await d.library.setSelectedBook(b);
  hold.resolve(catalog());await flush();report.lateSelection=d.snap();
}
{
  const d=await desk(),late=defer();
  d.deletes.push(removed());d.lists.push(late.wait);
  d.remove();await flush();await d.library.setSelectedBook(b);
  late.resolve(catalog([a]));await flush();report.olderList=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.deletes.push(hold.wait);d.lists.push(catalog(),catalog([a,b]));
  d.remove();await flush();
  d.posts.push(sync("j1",a));d.upload(a);
  replace(d);await flush();
  report.beforeRebuild=d.snap();
  d.remove();await flush();hold.resolve(removed());await flush();
  report.reupload=d.snap();
}
{
  const d=await desk();
  d.deletes.push(removed());d.lists.push("lost",catalog([a,b]));
  d.remove();await flush();d.remove();await flush();report.recheck=d.snap();
}
await once("pendingGet",queued(),[pending(),done]);
{
  const d=await desk();
  d.posts.push(pending());d.gets.push(done);d.lists.push(catalog());
  d.upload(x);await flush();d.action()?.click();await d.drain();report.legacyRetry=d.snap();
}
{
  const d=await desk(true);
  d.posts.push(queued());d.gets.push(done);d.lists.push(catalog());
  d.upload(x);await d.drain();report.storage=d.snap();
}
{
  const d=await desk(),one=defer(),two=defer();
  d.posts.push(one.wait,two.wait,reply(413,{ok:false}));
  d.upload(x,b,a);
  replace(d,1);replace(d,2);
  await flush();report.concurrency=d.snap();
  two.resolve(denied);await flush();one.resolve(denied);await flush();report.capacity=d.snap();
}
{
  const d=await desk();d.state.bookPageTotal=9;d.get("view-original").disabled=false;
  d.deletes.push(removed());d.lists.push(catalog([]));d.remove(a,false);await flush();
  report.last={...d.snap(),pages:d.state.bookPageTotal,disabled:d.get("view-original").disabled};
}
{
  const d=await desk();d.lists.push(catalog([a,b]));
  d.get("book-list").querySelectorAll(".book-node")[1].querySelector(".book-delete").click();
  await d.library.refreshLibrary();d.get("confirm-ok").click();await flush();report.detach=d.snap();
}
{
  const d=await desk(),hold=defer();
  d.posts.push(hold.wait,sync());d.lists.push(catalog([b,a]),catalog());
  d.upload(x);await flush();d.clearAccountState();d.state.currentUser={username:"合成乙"};
  await d.library.refreshLibrary();
  d.upload(x);await flush();hold.resolve(changed);await d.drain();report.newOwner=d.snap();
}
{
  const d=await desk();
  d.posts.push(sync());d.lists.push("lost",catalog());
  d.upload(x);await flush();d.action()?.click();await flush();report.reviewAfterReady=d.snap();
}

for(const name of ["checkWait","laterBook","laterAccount","changedQuery"]){
  const d=await desk();
  const hold=defer();
  d.posts.push(reply(409,pastWrite("superseded").data,"4"));
  d.gets.push(hold.wait);
  d.lists.push(catalog());
  d.upload(x);
  await flush();
  const button=d.action();
  twice(button);
  await flush();
  report["early_"+name]=d.snap();
  await d.step();
  if(name==="laterBook")await d.library.setSelectedBook(b);
  if(name==="laterAccount"){
    d.clearAccountState();
    d.state.currentUser={username:"合成乙"};
    d.state.selectedBook=b;
  }
  d.get("problem").value="保留草稿";
  hold.resolve(name==="changedQuery"?changed:receipt("superseded"));
  await d.drain();
  report[name]={...d.snap(),draft:d.get("problem").value};
}
console.log(JSON.stringify(report));
