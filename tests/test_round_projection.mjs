import {waitForRun as wait, withDigestHeld} from "./round_fixture.mjs";
import {createHash} from "node:crypto";
import {readFileSync as read} from "node:fs";
import {desk as modelDesk,locationFor,turn as makeProof} from "./desk_review_surface.mjs";

const readText=p=>read(p,"utf8");
const header=readText("tests/test_frontend_stop.py").split('BROWSER = r"""')[1].split("async function setup(")[0];
const surface=readText("tests/session_receipts.mjs").split("const invalid=")[0];
const rig=surface.replace("const document = {","const document = {dispatchEvent: none,").replace("return {row,drop:", "return {context,row,drop:")
  .replace("renderHits:none","renderHits:h=>{state.lastHits=h;}")
  .replace("queueAnswer:none","queueAnswer:(row,body,source,actions)=>{ body.textContent=source.raw;events.push(source);actions.ready({sources:[]},{items:[]}); }")
  .replace("window,document,crypto,fetch,","window,document,crypto,fetch,CustomEvent,navigator:{clipboard:{writeText:t=>alerts.push(t)}},");
const fixture=header.split("const actual =")[0]+
  "const response=(payload,status=200)=>({status,ok:status===200,json:async()=>payload});\n"+
  rig+"\nexport {desk,response,drain};";
const {desk,response,drain}=await import("data:text/javascript;base64,"+Buffer.from(fixture).toString("base64"));
const sha=s=>createHash("sha256").update(s).digest("hex");
const packet=name=>JSON.parse(readText("../"+name+".json"));
const trace=packet("trace"), legacy=packet("original");
const qid=i=>String(i).repeat(32);
const user=i=>({role:"user",content:"Q"+i,meta:{question_id:qid(i)}});
const reply=(i,text="same")=>({role:"assistant",content:text,
  hits:[{doc_id:"B"+i,id:"B"+i+"_001"}],meta:{question_id:qid(i),
    evidence_v1:{turn_id:"T"+i,answer_version:sha(text),sources:[]}}});
let passed=0,failed=0;
async function check(name,test) {
  try {
    const result=await test();
    if(result!==true) throw Error(String(result));
    passed++;
  } catch (e) {
    failed++;
    console.log("FAIL",name,String(e).slice(0,130));
  }
}
async function history(rows) {
  const d=await desk();
  d.stateOf.set("a",rows);
  await d.sessions.enterBookSessions("D");
  await drain();
  return d;
}
const last=d=>[d.state.lastQuestionText,d.state.lastAnswerText,d.state.lastHits[0]?.doc_id].join("/");
const path="/sessions/messages";
async function start() {
  const d=await desk();
  await d.send("Q1");
  const es=d.streams[0],run=d.runs.get("a");
  return {d,run,es,json:(k,v)=>es.emit(k,JSON.stringify(v))};
}
async function stream({turn=1,receipt=1,graph=1,text="same",digest=sha(text),done="ok",early,actions,base}={}) {
  const x=await start(),{run,json,es}=x;
  if(base)run.base=base;
  if(turn)json("turn",{question_id:qid(turn)});
  es.emit("token",text);
  json("sources",reply(graph).hits);
  if(receipt)json("receipt",{question_id:qid(receipt),answer_version:digest,
    turn_id:"T1",actions_v1:actions});
  json("evidence",reply(graph,text).meta.evidence_v1);
  if(early)early(x);
  if(done)es.emit("done",done);
  es.emit("error");
  await wait(run);
  return x;
}
async function recover(rows,key=1,seen=1) {
  const x=await start(),{d,es,json,run}=x;
  if(seen)json("turn",{question_id:qid(seen)});
  es.emit("token","sa");
  d.stateOf.set("a",rows);
  const headers=new Map([["X-Answer-SHA256",sha("same")]]);
  if(key)headers.set("X-Question-Id",qid(key));
  d.next("/sessions/stop",()=>({...response({status:"finished",session_id:"a",rid:run.rid}),headers}));
  await d.stream.stopRun(run);
  es.emit("error");
  await wait(run);
  return x;
}

async function play(i,data=trace) {
  const d=await desk({real:true}), rows=data.rows;
  d.stateOf.set("a",rows.slice(0,2*i));
  const seq=data.events[i];
  const run={question:rows[2*i].content,sid:"a",rid:"rid",docId:"D",base:rows.slice(0,2*i),
    parent:rows[2*i].meta?.parent_turn_id,answer:"",think:"",steps:[],hits:[],phase:"starting"};
  d.runs.set("a",run);
  const route=["/ask","/ask/evidence","/tutor","/ask"][i];
  d.next(route,()=>new Response(seq.map(([e,v])=>"event: "+e+"\ndata: "+v+"\n\n").join(""),
    {headers:{"content-type":"text/event-stream"}}));
  d.stream.bindRun(run,route,i===1?{sid:"a",rid:"rid",turn_id:run.parent,selections:rows[2*i].meta.selections}:undefined);
  await wait(run);
  return {d,run,route};
}

async function ownership(){
  const swapped=[user(1),user(2),reply(2,"other"),reply(1)];
  await check("order",async()=>{
    const d=await history(swapped);
    return d.messages().join(",")==="Q1,Q2,other,same" && last(d)==="Q1/same/B1" &&
      d.thread.children.at(-1).children[0].textContent.includes("第 1 问") || last(d);
  });
  await check("identical-click",async()=>{
    const d=await history([user(1),user(2),reply(2),reply(1)]);
    const clicks=[];
    for(const row of d.thread.children.slice(-2)){
      row.handlers.get("click")({target:{closest:()=>null}});
      clicks.push(d.state.lastHits[0]?.id);
    }
    return clicks.join()==="B2_001,B1_001" && !d.streams.length;
  });
  for(const [key,tail] of Object.entries({empty:[user(2),{...reply(2),hits:[]}],pending:[user(2)],
    supplied:[user(2),{...reply(2),meta:{question_id:qid(2),hits_source:"citations"}}]})){
    await check(key,async()=>{
      const d=await history([user(1),reply(1),...tail]);
      const first=!d.state.lastHits.length;
      const click=row=>row.handlers.get("click")?.({target:{closest:()=>null}});
      click(d.thread.children[1]);click(d.thread.children.at(-1));
      return first && !d.state.lastHits.length && (key!=="pending"||!d.state.lastAnswerText) || last(d);
    });
  }
  const changed=f=>{const a=reply(1);f(a.meta);return a;};
  for(const [name,rows] of Object.entries({
    missing:[{...user(1),meta:{}},reply(1)],wrong:[user(2),reply(1)],
    doubleUser:[user(1),user(1),reply(1)],doubleReply:[user(1),reply(1),reply(1,"again")],
    reverse:[reply(1),user(1)],malformed:[user(1),changed(m=>m.question_id=null)],
    duplicateTurn:[user(2),reply(2),user(1),changed(m=>m.evidence_v1.turn_id="T2")],
    parentLate:[trace.rows[2],trace.rows[3],trace.rows[0],trace.rows[1]],
    meta:[user(1),changed(m=>m.turn_id="T2")],
    badVersion:[user(1),changed(m=>m.evidence_v1.answer_version=sha("wrong"))]
  })){
    await check(name,async()=>{
      const d=await history(rows);
      if (!d.state.sessionReady) throw Error("history not ready");
      if(name==="parentLate")return !d.events.some(x=>x.record?.parent_turn_id);
      return !d.state.lastHits.length&&!d.events.some(x=>x.record) || last(d);
    });
  }
  await check("legacy",async()=>{
    const d=await history(legacy.rows);
    return d.events.filter(x=>x.record).length===4&&!d.state.lastQuestionText;
  });
  for(const [name,params] of Object.entries({
    ok:{},old:{turn:0,receipt:0},noTurn:{turn:0},noReceipt:{receipt:0},conflict:{receipt:2},
    digest:{digest:sha("other")},evidence:{graph:2},eof:{done:""},reused:{base:[user(1)]},
    doubled:{early:({json})=>json("turn",{question_id:qid(1)})},
    issue:{early:({json,run})=>json("session_error",{session_id:"a",rid:run.rid,ok:false,
      status:"unconfirmed",question_id:qid(1)})}
  })){
    await check(name,async()=>{
      const {d,run}=await stream(params);
      const good=name==="ok"||name==="old";
      return d.streams.length===1 && run.done && (good?run.outcome==="ok" && run.hits.length===1:
        run.outcome!=="ok" && !run.hits.length && !run.evidence) ||
        [run.outcome,run.hits.length,run.sessionIssue];
    });
  }
  for(const [name,rows,key,seen] of [
    ["owned",swapped],["foreign",[user(2),reply(2)]],["onlyDigest",swapped,0],
    ["changedQ",[{...user(1),content:"other"},reply(1)]],["mismatch",swapped,1,2],
    ["ambiguous",[user(1),reply(1),reply(1)]]]){
    await check("stop-"+name,async()=>{
      const {d,run}=await recover(rows,key,seen);
      return run.done && d.streams.length===1 && d.count("/sessions/stop")===1 &&
        (name==="owned"?run.answer==="same"&&run.outcome==="ok":run.outcome!=="ok") || run.answer;
    });
  }
  for(const [i,events] of trace.events.entries()){
    await check("asgi-"+i,async()=>{
      const {d,run,route}=await play(i);
      return run.done&&run.outcome==="ok"&&run.answer===trace.rows[2*i+1].content&&d.count(route)===1 &&
        run.evidence.turn_id===trace.rows[2*i+1].meta.evidence_v1.turn_id&&events.at(-1)[0]==="done" &&
        run.round?.id===trace.rows[2*i].meta.question_id || [run.done,run.outcome,run.answer.length];
    });
  }
  const c=await modelDesk("pqxy",{a:locationFor("a",3,"pqxy",0,4)});
  const parent=await makeProof(c,"P"), child=await makeProof(c,"C",parent);
  const [a,b]=c.messages;
  a.meta.question_id=qid(1); b.meta.question_id=qid(2);
  const second=user(2);
  Object.assign(second.meta,{parent_turn_id:"P",selections:b.meta.evidence_v1.selections});
  const rows=[user(1),a,second,b];
  parent.round={id:qid(1),question:"Q1"};
  child.round={id:qid(2),question:"Q2"};
  await check("parent-good",()=>child.confirmHistory(rows,[]));
  for(const [name,change] of Object.entries({
    swap:r=>r[1].meta.question_id=qid(2),both:r=>{r[0].meta.question_id=r[1].meta.question_id=qid(3);},
    drop:r=>delete r[2].meta.question_id,alter:r=>r[0].content="new",parent:r=>r[2].meta.parent_turn_id="Z"
  }))await check("fresh-"+name,async()=>{
    const fresh=structuredClone(rows);change(fresh);
    return !await child.confirmHistory(fresh,[]);
  });
}
await ownership();

async function edgeCases(){
  for(const [name,bad] of Object.entries({
    badHeader:({run})=>{run.committed=true;run.stopId=qid(2);run.digest=sha("same");},
    badTurn:({run})=>{run.evidence.rid="unrelated";},
    duplicateAck:({json,run})=>json("receipt",run.receipt),
    missingGraph:({run})=>{run.evidence=null;},
    parentFromElsewhere:({run})=>{run.parent="not-here";run.evidence.parent_turn_id=run.parent;},
    missingId:({run})=>{run.receipt.question_id=null;},
    mismatchedSource:({run})=>{run.evidence.question_id=qid(2);},
    emptyReceipt:({run})=>{run.receipt=null;}
  }))await check(name,async()=>{
    const {run,d}=await stream({early:bad});
    return run.done && run.sessionIssue==="unconfirmed" && !run.evidence && !run.hits.length &&
      d.streams.length===1 && d.count(path)===3;
  });
  for(const status of ["error","aborted","refused","stopped"])await check("terminal-"+status,async()=>{
    const {run,d}=await stream({done:status});
    return run.done && run.outcome===status && d.streams.length===1;
  });
  await check("without-graph",async()=>{
    const {es,run,json}=await start();
    json("turn",{question_id:qid(1)});
    es.emit("token","answer");
    json("receipt",{question_id:qid(1),answer_version:sha("answer")});
    es.emit("done","ok");
    await wait(run);
    return run.outcome==="ok" && run.round?.id===qid(1) && !run.evidence;
  });
  await check("unpadded-storage",async()=>{
    const text=" \u001dA📙e\u0301\r\nB \n", stored="A📙e\u0301\r\nB";
    const {run}=await stream({text,digest:sha(stored),early:({run})=>run.evidence.answer_version=sha(stored)});
    return run.outcome==="ok" && run.answer===text;
  });
  await check("post-close",async()=>{
    const {run,es,json,d}=await start();
    json("turn",{question_id:qid(1)});
    es.emit("token","same");
    json("receipt",{question_id:qid(1),answer_version:sha("same")});
    es.emit("done","ok");
    es.emit("error");es.emit("token","late");
    json("session_error",{status:"unconfirmed",ok:false,rid:run.rid,session_id:"a"});
    await wait(run);
    return run.outcome==="ok" && run.answer==="same" && d.count(path)===2;
  });
  await check("account-change",async()=>{
    const {run,es,json,d}=await start();
    json("turn",{question_id:qid(1)}); es.emit("token","same");
    json("receipt",{question_id:qid(1),answer_version:sha("same")});
    await withDigestHeld("same",async gate=>{
      es.emit("done","ok");
      await gate.pending();
      d.runs.clear();d.state.currentUser={username:"乙"};d.input.value="other";
      await gate.release();
    });
    return !run.round && !d.state.proof && d.input.value==="other";
  });
  for(const bad of [false,true])await check("post-"+bad,async()=>{
    const c=await modelDesk("pqxy",{a:locationFor("a",3,"pqxy",0,4)});
    const p=await makeProof(c,"P");
    p.round={id:qid(1),question:"Q1"};
    c.messages[0].meta.question_id=qid(1);
    c.messages.unshift(user(1));
    await c.open(0);c.get("ask-proof").onclick();
    c.input.value="保留我的追问";c.input.oninput();
    let release;
    c.wait=new Promise(ok=>release=ok);
    const sending=c.press();
    if(bad)c.messages[1].meta.question_id=qid(2);
    release();await sending;
    const posts=c.logs.posts;
    return c.logs.history===1 && c.logs.runs===posts.length && c.input.value==="保留我的追问" &&
      (bad?posts.length===0:posts.length===1&&posts[0][0]==="/ask/evidence"&&posts[0][1].turn_id==="P"&&
        posts[0][1].sid==="s"&&posts[0][1].selections.length===0);
  });
}
await edgeCases();

console.log({passed,failed});
process.exitCode=failed?1:0;
