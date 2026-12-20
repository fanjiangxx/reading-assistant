import {waitForRun} from "./round_fixture.mjs";
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {readFileSync as read} from "node:fs";

const readText=p=>read(p,"utf8");
const header=readText("tests/test_frontend_stop.py").split('BROWSER = r"""')[1].split("async function setup(")[0];
const surface=readText("tests/session_receipts.mjs").split("const invalid=")[0];
const rig=surface.replace("const document = {","const document = {dispatchEvent: none,").replace("return {row,drop:", "return {render:load('./chat-render.js').namespace,context,row,drop:")
  .replace("renderHits:none","renderHits:h=>{state.lastHits=h;}")
  .replace("queueAnswer:none","queueAnswer:(row,body,source,actions)=>{ body.textContent=source.raw;events.push(source);actions.ready({sources:[]},{items:[]}); }")
  .replace("window,document,crypto,fetch,","window,document,crypto,fetch,CustomEvent,navigator:{clipboard:{writeText:t=>alerts.push(t)}},");
const fixture=header.split("const actual =")[0]+
  "const response=(payload,status=200)=>({status,ok:status===200,json:async()=>payload});\n"+
  rig+"\nexport {desk,response,drain};";
const {desk,response,drain}=await import("data:text/javascript;base64,"+Buffer.from(fixture).toString("base64"));
const trace={rows:[],events:[]},legacy={rows:[{role:"user",content:"Q"},{role:"assistant",content:"A"}]};
const wire=seq=>seq.map(([type,v])=>"event: "+type+"\ndata: "+v+"\n\n").join("");
const results=[];
async function check(name,test) {
  try {await test();results.push([name,true]);}
  catch (e) {results.push([name,false]);console.log("FAIL",name,e.message.slice(0,120));}
}
const find=(row,cls)=>row?.className===cls?row:
  row?.children?.map(e=>find(e,cls)).find(Boolean);
const walk=row=>[row?.textContent,...(row?.children?.map(walk)??[])].join(" ");
const action=(action,status)=>({action,status});
const journal=(...items)=>({items,truncated:false});
const forbidden=/SENSITIVE|✓|private|secret|原始推理|保存笔记：要点/;
for (const [i,pairs] of [
  [action("search","returned")],[action("review","selected")],
  [action("search","requested"),action("search","returned")],[action("search","empty")]
].entries()) {
  const turn={question_id:"q"+i}, content="回答内容"+i;
  const meta={...turn,answer_version:createHash("sha256").update(content).digest("hex"),actions_v1:journal(...pairs)};
  const selection=i===1 ? {parent_turn_id:"t0",selections:[{source_id:"src",quote:"原文"}]} : {};
  const graph={...turn,...selection,answer_version:meta.answer_version,turn_id:"t"+i,sources:[]};
  trace.rows.push({role:"user",content:"Q"+i,meta:{...turn,...selection}},
    {role:"assistant",content,meta:{...meta,evidence_v1:graph}});
  trace.events.push([["turn",JSON.stringify(turn)],["token",content],["evidence",JSON.stringify(graph)],
    ["receipt",JSON.stringify({...meta,turn_id:graph.turn_id})],["done","ok"]]);
}
async function summary(d,row) {
  assert.doesNotMatch(walk(row),forbidden);
  const pane=find(row,"trace-block");
  if (!pane) return "";
  assert.equal(pane.open,false);
  assert.ok(!find(pane,"trace-copy"));
  const lines=find(pane,"trace-list").children.map(line=>line.textContent);
  assert.ok(lines.length>0);
  return lines.join("\n");
}
async function archived(rows) {
  const d=await desk();
  d.stateOf.set("a",rows);
  await d.sessions.enterBookSessions("D");
  await drain();
  return d;
}
async function play(i,payload=wire(trace.events[i]),rows=trace.rows) {
  const d=await desk({real:true}), q=rows[2*i];
  const base=rows.slice(0,i*2);
  d.stateOf.set("a",base);
  const run={question:q.content,sid:"a",rid:"rid",docId:"D",base,answer:"",think:"",
    parent:q.meta?.parent_turn_id,steps:[],hits:[],phase:"starting"};
  d.runs.set("a",run);
  d.render.renderRun(run);
  const route=["/ask","/ask/evidence","/tutor","/ask"][i];
  d.next(route,()=>new Response(payload,{headers:{"content-type":"text/event-stream"}}));
  d.stream.bindRun(run,route,i===1?{sid:"a",rid:"rid",turn_id:run.parent,selections:q.meta.selections}:undefined);
  await waitForRun(run);
  assert.equal(run.done,true);
  assert.equal(d.count("/ask")+d.count("/ask/evidence")+d.count("/tutor"),1);
  return {d,run,row:run.ui.turn};
}
const paired=actions=>{
  const rows=structuredClone(trace.rows.slice(0,2));
  rows[1].meta.actions_v1=actions;
  return rows;
};
async function archiveText(rows){
  const d=await archived(rows);
  const s=await summary(d,d.thread.children.at(-1));
  assert.equal(d.streams.length,0);
  return s;
}
for(const [i,want] of ["","","查阅资料\n找到相关段落",""].entries()){
  await check("wire-history-"+i,async()=>{
    const {d,run,row}=await play(i);
    assert.equal(run.outcome,"ok");
    assert.equal(run.answer,trace.rows[2*i+1].content);
    const visible=await summary(d,row);
    assert.equal(visible,want);
    assert.equal(await archiveText(trace.rows.slice(0,i*2+2)),visible);
    assert.equal(d.count("/sessions/messages"),1);
    console.log("route",i,visible.split("\n"),run.round.id);
  });
}
const labels={
  search:{requested:"查阅资料",returned:"找到相关段落",empty:"未找到相关段落",unknown:"查阅结果待确认"},
  open:{requested:"核对原文",opened:"已打开原文",unavailable:"原文暂不可用",unknown:"原文状态待确认"},
  review:{selected:"复核选文"}
};
for(const [a,statuses] of Object.entries(labels))for(const [s,title] of Object.entries(statuses)){
  await check(a+"-"+s,async()=>{
    const rows=paired(journal({...action(a,s),args:"SENSITIVE",label:"private",preview:"secret"}));
    assert.equal(await archiveText(rows),s==="requested"?title:"");
    if (s!=="requested") {
      rows[1].meta.actions_v1.items.unshift(action("open","requested"));
      assert.equal(await archiveText(rows),"核对原文\n"+title);
    }
  });
}
for(const bad of [null,{},[],{items:[],truncated:false},{items:[action("open","opened")],truncated:"false"},
  journal(action("review","opened")),journal(action("save_note","returned")),journal(action("search","wrong")),
  journal(action("__proto__","constructor")),journal(action("open",["opened"])),journal(null),
  journal(...Array(25).fill(action("search","returned"))),{items:[action("review","selected")],truncated:true}
].entries())await check("invalid-"+bad[0],async()=>{
  assert.match(await archiveText(paired(bad[1])),/^$/);
});
await check("legacy",async()=>assert.equal(await archiveText(legacy.rows),""));
await check("fallback",async()=>{
  const rows=paired(null);
  delete rows[1].meta.actions_v1;
  rows[1].meta.hits_source="citations";
  assert.equal(await archiveText(rows),"");
});
await check("truncated",async()=>{
  const items=Array(24).fill(action("search","empty"));
  items[0]=action("search","requested");
  for(const truncated of [false,true]){
    const text=await archiveText(paired({items,truncated}));
    assert.equal(text.split("\n").length,2+Number(truncated));
    assert.equal(text.includes("仅显示前 24 项"),truncated);
  }
});
await check("bound",async()=>{
  const rows=structuredClone(trace.rows);
  const d=await archived([rows[0],rows[4],rows[5],rows[1]]);
  assert.equal(await summary(d,d.thread.children[2]),"查阅资料\n找到相关段落");
  assert.equal(await summary(d,d.thread.children[3]),"");
});
await check("cross",async()=>{
  const rows=paired(journal(action("open","opened")));
  rows[0].meta.question_id="wrong";
  const d=await archived(rows);
  assert.ok(!walk(d.thread).includes("已打开原文"));
});
await check("unknown-step",async()=>{
  const d=await desk();
  await d.send("check");
  const es=d.streams[0],run=d.runs.get("a");
  for (const [name,data] of [["think","原始推理"],["step",{type:"tool_call",name:"search_book",args:{query:"private"}}],
    ["step",{type:"tool_result",preview:"SENSITIVE"}],["step",{type:"tool_result",label:"secret"}]]){
    es.emit(name,JSON.stringify(data));
    d.render.paintRun(run,true);
    assert.doesNotMatch(walk(run.ui.turn),forbidden);
  }
  es.emit("token","ok");
  es.emit("done","ok");
  assert.equal(await summary(d,run.ui.turn),"");
});
for(const [key,value] of Object.entries({partial:wire([["token","片段"],["done","error"]]),failed:wire([["token","暂时无法作答"],["done","error"]])}))await check(key,async()=>{
  const {run,d,row}=await play(2,value);
  const original=value.split("\n\n").filter(v=>v.startsWith("event: token")).map(v=>v.split("data: ")[1]).join("");
  console.log(key,"tokens",original.length,"output",run.answer.length,"retries",run.answer.split("请重试").length-1,
    "sessionIssue",run.sessionIssue,"outcome",run.outcome,"requests",d.count("/tutor"));
  assert.equal(run.outcome,"error");
  assert.equal(run.answer,original);
  assert.equal(run.sessionIssue,undefined);
  assert.equal(await summary(d,row),"");
});
for(const status of ["error","aborted"])await check("preserve-"+status,async()=>{
  const original="正文，标点和换行。\n\n末段。";
  const {run}=await play(2,wire([["token",original.replaceAll("\n","\ndata: ")],["done",status]]));
  assert.equal(run.answer,original);
  assert.equal(run.phase,"error");
  assert.equal(run.ui.label.textContent,status==="error"?"本轮出错":"本轮已中断");
});

for(const mode of ["matching","journal-conflict","bad-id","missing-actions"])await check("recovery-"+mode,async()=>{
  const d=await desk();
  const rows=structuredClone(trace.rows.slice(0,2));
  await d.send(rows[0].content);
  const es=d.streams[0],run=d.runs.get("a");
  const receipt=JSON.parse(trace.events[0].find(([k])=>k==="receipt")[1]);
  const headers=new Map([["X-Question-Id",receipt.question_id],["X-Answer-SHA256",receipt.answer_version]]);
  if(mode==="journal-conflict")receipt.actions_v1=journal(action("open","opened"));
  if(mode==="bad-id")receipt.question_id="stale";
  if(mode==="missing-actions")delete rows[1].meta.actions_v1;
  es.emit("turn",JSON.stringify({question_id:rows[0].meta.question_id}));
  es.emit("token",rows[1].content.slice(0,3));
  es.emit("receipt",JSON.stringify(receipt));
  d.stateOf.set("a",rows);
  d.next("/sessions/stop",()=>({...response({status:"finished",session_id:"a",rid:run.rid}),headers}));
  await d.stream.stopRun(run);
  es.emit("error");
  await waitForRun(run);
  assert.equal(d.streams.length,1);
  assert.equal(d.count("/sessions/stop"),1);
  if(mode==="bad-id"){
    assert.equal(run.outcome,"error");
    assert.ok(!run.round);
    return;
  }
  assert.equal(run.outcome,"ok");
  assert.equal(run.answer,rows[1].content);
  assert.equal(await summary(d,run.ui.turn),"");
});
await check("session-error",async()=>{
  const seq=trace.events[0].slice(0,-1);
  seq.push(["session_error",JSON.stringify({rid:"rid",session_id:"a",ok:false,status:"unconfirmed",
    question_id:trace.rows[0].meta.question_id})],["done","error"]);
  const {run,d,row}=await play(0,wire(seq));
  assert.equal(run.sessionIssue,"unconfirmed");
  assert.equal(run.outcome,"error");
  assert.equal(await summary(d,row),"");
});
await check("timing",async()=>{
  const d=await desk();
  await d.send(trace.rows[0].content);
  const es=d.streams[0], run=d.runs.get("a");
  for(const [k,v] of trace.events[0].slice(0,-1))es.emit(k,v.replaceAll("\ndata: ","\n"));
  d.render.paintRun(run,true);
  assert.ok(!find(run.ui.turn,"trace-block"));
  es.emit("done","ok");
  es.emit("error");
  await waitForRun(run);
  assert.equal(await summary(d,run.ui.turn),"");
  assert.equal(d.streams.length,1);
  assert.equal(run.steps.length,0);
  assert.equal(run.think,"");
});
console.log("passed",results.filter(x=>x[1]).length,"of",results.length);
process.exitCode=results.every(x=>x[1])?0:1;
