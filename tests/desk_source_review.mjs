import assert from "node:assert/strict";
import {cut,desk,locationFor,sha,turn} from "./tests/desk_review_surface.mjs";

const reports={};

function pick(c,lo,hi) {
  const mark=c.get("evidence-hit");
  assert.ok(mark);
  const at=i=>cut(mark.textContent,0,i).length;
  c.document.getSelection=()=>({rangeCount:1,getRangeAt:()=>({
    startContainer:mark,endContainer:mark,startOffset:at(lo),endOffset:at(hi)
  })});
  c.document.createRange=()=>({selectNodeContents(){},setEnd(node,i){this.prefix=node.textContent.slice(0,i);},
    toString(){return this.prefix;}});
  c.document.dispatchEvent(new Event("selectionchange"));
  c.get("add-excerpt").onclick();
  c.document.getSelection=()=>null;
}

function edit(c) {
  c.get("ask-proof").onclick();
  c.input.value="保留我的追问";
  c.input.oninput();
}
function sync(c) { c.syncToMidBtn.dispatchEvent(new Event("click")); }
function report(c,expected) {
  const {readerBody,readerMeta,get,input,state,logs}=c;
  const mark=readerBody.children.find(n=>n.id==="mid-hit");
  const buttons=get("chosen-evidence").children;
  return {expected,logs,meta:readerMeta.textContent,text:readerBody.textContent===c.book,
    scroll:readerBody.scrollTop,mark:mark?sha(mark.textContent):"",pending:state.pendingPassage,
    picks:c.draft().selections.length,hint:get("proof-hint").textContent,
    labels:buttons.map(b=>b.getAttribute("aria-label")),focus:c.document.activeElement===input,
    draft:input.value,whole:!get("add-paragraph").disabled,sync:!c.syncToMidBtn.disabled};
}

async function impact(name,pair) {
  const {locate:d,text:{text}}=pair.exact;
  const c=await desk(text,{[d.chunk_id]:d});
  await turn(c);
  await c.open(0);
  sync(c);
  const change=["inside","pendingUse"].includes(name);
  if (name==="pendingUse") pick(c,150,220);
  if (change) c.locators[d.chunk_id]=pair.changed.locate;
  if (name==="outside") {
    const updated=cut(text,0,44)+"改"+cut(text,45);
    c.locators[d.chunk_id]=locationFor(d.chunk_id,d.page,updated,d.start,d.end,d.doc_id);
  }
  await c.open(0);
  if (name==="inside") await c.evidenceBody.children.find(n=>n.tag==="button").onclick();
  if (name==="pendingUse") {edit(c);await c.press();}
  reports[name]=report(c,change?0:1);
  reports[name].digest=d.span_sha256;
}

async function small() {
  const book="pqrsabcd";
  const c=await desk(book,{a:locationFor("a",3,book,0,4),b:locationFor("b",4,book,4,8)});
  await turn(c);
  return c;
}

function conflict(c) { c.locators.a={...c.locators.a,span_sha256:sha("pqRt")}; }

async function matrix(name,expected) {
  const c=await small();
  if (name!=="never") {
    await c.open(0);
    if (!["onlyB","all"].includes(name)) pick(c,0,1);
    if (name==="twoA") pick(c,3,4);
    if (name==="unknown") c.draft().selections[0].quote="x";
    await c.open(1);
    if (["both","onlyB","remove"].includes(name)) pick(c,1,2);
  }
  edit(c);
  let resume;
  if (name==="history") {
    c.wait=new Promise(done=>{resume=done;});
    const sending=c.press();
    assert.equal(c.logs.history,1);
    conflict(c);
    await c.open(0);
    resume();
    await sending;
  } else {
    if (!["valid","never","unknown"].includes(name)) {conflict(c);await c.open(0);}
    if (name==="remove") c.get("chosen-evidence").children[0].onclick();
    await c.press();
  }
  reports[name]=report(c,expected);
}

async function retry(name,status) {
  const c=await small();
  const d=c.locators.a;
  await c.open(0);
  sync(c);
  pick(c,0,1);
  edit(c);
  if (name==="replaced") conflict(c);
  else if (name==="badDigest") c.locators.a={...d,span_sha256:"bad"};
  else c.status=status;
  await c.open(0);
  await c.press();
  const before=report(c,0);
  assert.equal(c.logs.history,0);
  assert.equal(c.logs.posts.length,0);
  assert.equal(before.picks,1);
  assert.ok(!before.mark && !before.sync && !before.whole);
  if (status===403) {
    assert.equal(c.evidenceBody.textContent,"");
    assert.ok(!before.labels[0].endsWith(" · p"));
    assert.ok(!c.get("chosen-evidence").children[0].title.endsWith(" · p"));
  }
  c.status=0;
  c.locators.a=d;
  await c.open(0);
  if (name==="replaced") {
    await c.press();
    assert.equal(c.logs.history,0);
    c.get("chosen-evidence").children[0].onclick();
    pick(c,0,1);
  }
  assert.equal(c.logs.posts.length,0);
  await c.press();
  reports[name]=report(c,1);
}

async function deferred(name) {
  const c=await small();
  await c.open(0);
  sync(c);
  pick(c,0,1);
  edit(c);
  const d=c.locators.a;
  let resume;
  if (name==="lateConflict" || name==="otherSync") conflict(c);
  c.hold=new Promise(done=>{resume=done;});
  const checking=c.open(0);
  await c.press();
  assert.equal(c.logs.history,0);
  assert.equal(report(c,0).mark,"");
  c.hold=null;
  c.locators.a=d;
  if (name==="lateMatch") conflict(c);
  if (name!=="pending") {
    await c.open(name==="otherSync"?1:0);
    if (name!=="lateMatch") sync(c);
  }
  resume();
  await checking;
  assert.equal(c.logs.posts.length,0);
  await c.press();
  reports[name]=report(c,["lateMatch","otherSync"].includes(name)?0:1);
}

async function revision(name) {
  const c=await small();
  await c.open(0);
  pick(c,0,1);
  edit(c);
  let resume;
  c.wait=new Promise(done=>{resume=done;});
  const sending=c.press();
  if (name==="reseated") {
    c.get("chosen-evidence").children[0].onclick();
    pick(c,0,1);
  }
  if (name==="reload") c.state.bookLoadToken++;
  if (name==="switchChoice") c.state.sessionChoice={};
  if (name==="switchAccount") c.clearAccountState();
  if (name==="switchBook") c.state.bookSwitchToken++;
  if (name==="switchTurn") c.state.proof=null;
  if (name==="reverified") await c.open(0);
  if (name==="lostWhileVerifying") {
    c.state.proof.confirmHistory=async()=>{conflict(c);await c.open(0);return true;};
  }
  resume();
  await sending;
  reports[name]={logs:c.logs,draft:c.input.value};
}

async function alias(name) {
  const c=await small();
  const origin=c.state.proof;
  await c.open(0);
  sync(c);
  pick(c,0,1);
  const original=c.locators.a;
  if (name==="sameIdOtherBook") {
    c.locators.a={...original,doc_id:"Other.pdf"};
    c.state.evidenceDoc="Other.pdf";
  }
  await turn(c,"other",name==="child"?origin:null);
  if (name==="temporaryAlias") c.status=503;
  else conflict(c);
  await c.open(0);
  c.state.proof=origin;
  edit(c);
  await c.press();
  reports[name]=report(c,["temporaryAlias","sameIdOtherBook"].includes(name)?1:0);
}

async function windows() {
  const c=await small();
  await turn(c,"parts",null,{text:"pq\n\nrs",breaks:[2,3]});
  await c.open(0);
  pick(c,1,5);
  assert.equal(c.draft().selections.length,0);
  c.get("add-paragraph").onclick();
  edit(c);
  await c.press();
  reports.parts=report(c,1);
  conflict(c);
  await c.open(0);
  await c.press();
  reports.partsInvalid=report(c,1);
}

async function replaceSync() {
  const c=await small();
  await c.open(0);
  sync(c);
  await c.open(1);
  sync(c);
  conflict(c);
  await c.open(0);
  const first=report(c,0);
  assert.equal(first.mark,sha("abcd"));
  assert.equal(first.meta,"已同步原文");
  c.status=404;
  await c.open(1);
  reports.replaceSync=report(c,0);
}

async function liveSelection(name) {
  const c=await small();
  await c.open(0);
  sync(c);
  const mark=c.readerBody.children.find(n=>n.id==="mid-hit");
  const selection={
    anchorNode:mark.firstChild,anchorOffset:1,focusNode:mark.firstChild,focusOffset:3,
    rangeCount:1,isCollapsed:false,
    setBaseAndExtent(a,i,b,j) { Object.assign(this,{anchorNode:a,anchorOffset:i,focusNode:b,focusOffset:j}); }
  };
  c.document.getSelection=()=>selection;
  if (name==="unwrapped") conflict(c);
  if (name==="detached") c.readerBody.textContent=c.book;
  await c.open(0);
  const current=c.readerBody.children.find(n=>n.id==="mid-hit");
  const node=current?.firstChild || c.readerBody.children.find(n=>n.textContent==="pqrs");
  const kept=node===selection.anchorNode && node===selection.focusNode &&
    node?.textContent.slice(selection.anchorOffset,selection.focusOffset)==="qr";
  reports[name]={...report(c,0),kept};
}

async function switchAtSync() {
  const c=await small();
  await c.open(0);
  c.document.addEventListener("desk-go",()=>{c.state.bookLoadToken++;});
  sync(c);
  reports.syncGate=report(c,0);
}

async function extra() {
  for (const [name,status] of Object.entries({replaced:0,badDigest:0,missing:404,denied:403,temporary:503})) {
    await retry(name,status);
  }
  for (const name of ["lateConflict","lateMatch","otherSync","pending"]) await deferred(name);
  for (const name of ["reseated","reload","switchChoice","switchAccount","switchBook","switchTurn","reverified","lostWhileVerifying"]) {
    await revision(name);
  }
  for (const name of ["temporaryAlias","sameIdOtherBook","sameBlock","child"]) await alias(name);
  await windows();
  await replaceSync();
  for (const name of ["unwrapped","restored","detached"]) await liveSelection(name);
  await switchAtSync();
}

async function run(pair) {
  for (const name of ["inside","outside","unchanged","pendingUse"]) await impact(name,pair);
  for (const [name,expected] of Object.entries({
    valid:1,twoA:0,both:0,onlyB:1,all:0,history:0,unknown:0,never:1,remove:1
  })) await matrix(name,expected);
  await extra();
  console.log(JSON.stringify(reports));
}
