import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {readFileSync as read} from "node:fs";

const source=read("tests/test_round_activity.mjs","utf8").split("for(const [i,want]")[0]
  .replace('"./round_fixture.mjs"', JSON.stringify(pathToFileURL("tests/round_fixture.mjs").href))
  .replace("q=rows[2*i]","q=rows.at(-2)").replace("rows.slice(0,i*2)","rows.slice(0,-2)");
const kit=source+"\nexport {play,archived,walk,summary};";
const {play,archived,walk,summary}=await import("data:text/javascript;base64,"+Buffer.from(kit).toString("base64"));

const samples=JSON.parse(read("tests/note_cut.json","utf8"));
const cases=[];
const test=(name,fn)=>cases.push([name,fn]);
for (const [key,status] of [
  ["afterlength0","saved"],["lost0","unconfirmed"],["incomplete0","incomplete"],
  ["normal0",undefined],["general0",undefined]
]) test(key,async()=>{
  const [wire,rows]=samples[key];
  const {run,d,row}=await play(2,wire,rows);
  const past=await archived(rows);
  const {content,meta}=rows.at(-1);
  assert.equal(d.count("/tutor"),1);
  assert.equal(past.count("/tutor"),0);
  assert.ok(walk(past.thread).includes(content));
  assert.equal(run.outcome,key==="normal0"?"ok":"error");
  assert.equal(run.noteStatus,status);
  assert.equal(meta.note_status,status);
  if (key==="general0") {
    assert.match(run.answer,/重试/);
    assert.match(content,/重试/);
    return;
  }
  assert.equal(run.answer,content);
  assert.ok(walk(row).includes(content));
  if (status) {
    assert.equal(meta.interrupted,true);
    assert.match(content,/先查看笔记/);
    assert.doesNotMatch(walk(row)+walk(past.thread),/重试/);
  }
  if (status==="saved") {
    assert.equal(meta.finish_reason,"length");
    assert.match(content,/输出上限.*不完整/);
    assert.match(content,/笔记已保存/);
  }
});
const [stream,history]=samples.afterlength0;
const received=stream.slice(0,stream.lastIndexOf("event: token"));
for(const [name,rest] of [
  ["no-notice","event: done\ndata: error\n\n"],
  ["eof",""],
  ["no-receipt",stream.slice(received.length,stream.indexOf("event: receipt"))+"event: done\ndata: error\n\n"]
]) test(name,async()=>{
  const {run,d}=await play(2,received+rest,history);
  assert.equal(run.phase,"error");
  assert.equal(run.noteStatus,"saved");
  assert.equal(d.count("/tutor"),1);
  assert.match(run.answer,/先查看笔记/);
  assert.equal(run.answer.match(/笔记已保存/g)?.length,1);
  assert.doesNotMatch(run.answer,/重试|保存未确认/);
});
test("no-structured-result", async()=>{
  const unmarked=stream.replace(/event: note_result\n[^\n]+\n\n/,"");
  const {run}=await play(2,unmarked,history);
  assert.equal(run.noteStatus,undefined);
  assert.equal(run.phase,"error");
  assert.ok(run.answer.includes("笔记已保存"));
});
let count=0;
for(const [name,fn] of cases) {
  try {await fn();count++;}
  catch(e){console.log("FAIL",name,e.message.slice(0,200));}
}
console.log("proof",count,"/",cases.length);
assert.equal(count,cases.length);
