import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {finishedRound, projectRounds, receivedRound} from "../static/js/rounds.js";

const digest=text=>createHash("sha256").update(text).digest("hex");
const actions={items:[{action:"search",status:"returned"}],truncated:false};
const picks=[{source_id:"a",quote:"📖e\u0301"},{source_id:"b",quote:"甲\n乙"}];

function pair(id,text,review) {
  const answer_version=digest(text);
  const link=review ? {parent_turn_id:"first",selections:structuredClone(review)} : {};
  return [
    {role:"user",content:"同一问题",meta:{question_id:id,...structuredClone(link)}},
    {role:"assistant",content:text,meta:{question_id:id,actions_v1:actions,
      evidence_v1:{turn_id:id,answer_version,...link}}}
  ];
}

function fixture(review) {
  const base=pair("first","同一回答");
  const rows=[...base,...pair("second","同一回答",review)];
  const [question,answer]=rows.slice(-2);
  const evidence=structuredClone(answer.meta.evidence_v1);
  const turn={question_id:question.meta.question_id};
  const receipt={...turn,answer_version:evidence.answer_version,turn_id:evidence.turn_id,actions_v1:actions};
  const run={base,rid:"request",sid:"session",question:question.content,answer:answer.content,
    parent:question.meta.parent_turn_id,reviewPicks:structuredClone(review),turn,evidence,receipt,
    stopId:turn.question_id,digest:evidence.answer_version,committed:true};
  return {run,rows};
}

let passed=0,failed=0;
async function check(name,fn) {
  try {
    await fn();
    console.log("PASS",name);
    passed++;
  } catch (error) {
    console.error("FAIL",name,error.stack);
    failed++;
  }
}

for (const [label,selection] of [["ask",undefined],["quotes",picks],["all",[]]]) {
  const conflicts={
    request:g=>g.rid="other",
    question:g=>g.question_id="first",
    parent:g=>g.parent_turn_id="another",
    turn:g=>g.turn_id="first",
    answer:g=>g.answer_version=digest("不同")
  };
  if (selection) {
    conflicts.absent=g=>delete g.selections;
    conflicts.extra=g=>g.selections.push({source_id:"extra",quote:"更多"});
    conflicts.noParent=g=>delete g.parent_turn_id;
  }
  if (selection?.length) {
    conflicts.order=g=>g.selections.reverse();
    conflicts.source=g=>g.selections[0].source_id="b";
    conflicts.quote=g=>g.selections[0].quote=g.selections[0].quote.normalize("NFC");
  }
  for (const [key,change] of Object.entries(conflicts)) {
    await check(label+"-conflict-"+key,async()=>{
      const {run,rows}=fixture(selection);
      change(run.evidence);
      const stored=(await projectRounds(rows)).at(-1);
      assert.equal(stored.round.id,"second");
      assert.equal(await receivedRound(run),null);
      assert.equal(await finishedRound(run,rows),null);
      assert.deepEqual((await projectRounds(rows)).at(-1).round,stored.round);
    });
  }
  await check(label+"-consistent",async()=>{
    const {run,rows}=fixture(selection);
    assert.equal((await receivedRound(run)).id,"second");
    Object.assign(run.evidence,{rid:run.rid,question_id:run.stopId});
    assert.equal((await finishedRound(run,rows)).round.id,"second");
    delete run.receipt;
    assert.equal((await finishedRound(run,rows)).round.id,"second");
    delete run.evidence;
    delete run.turn;
    assert.equal((await finishedRound(run,rows)).round.id,"second");
  });
  await check(label+"-lost-after-graph",async()=>{
    const {run,rows}=fixture(selection);
    delete run.receipt;
    run.evidence.question_id="first";
    assert.equal(await finishedRound(run,rows),null);
  });
}

for (const [label,text] of [["empty",""],["blank"," \n\r\t　"],["separator","\u001d\u0085"]]) {
  for (const graph of [true,false]) {
    await check(label+"-graph-"+graph,async()=>{
      const {run,rows}=fixture();
      const answer=rows.at(-1);
      answer.content=text;
      run.digest=digest(text);
      answer.meta.evidence_v1.answer_version=run.digest;
      if (!graph) delete answer.meta.evidence_v1;
      delete run.evidence;
      delete run.receipt;
      const result=await projectRounds(rows);
      assert.equal(result[1].round.id,"first");
      assert.equal(result.at(-1).message.content,text);
      assert.ok(result.at(-1).blocked && !result.at(-1).round);
      assert.equal(await finishedRound(run,rows),null);
    });
  }
}
await check("without-graph",async()=>{
  const {run,rows}=fixture();
  delete run.evidence;
  delete run.receipt.turn_id;
  delete rows.at(-1).meta.evidence_v1;
  assert.equal((await receivedRound(run)).id,"second");
  assert.equal((await finishedRound(run,rows)).round.id,"second");
});
await check("legacy-readable-no-ownership",async()=>{
  const rows=await projectRounds([{role:"assistant",content:"旧记录"}]);
  assert.ok(rows[0].legacy && !rows[0].blocked && !rows[0].round);
});
await check("late-answers",async()=>{
  const [a,b]=pair("first","同文");
  const [c,d]=pair("second","同文");
  const rows=await projectRounds([a,c,d,b]);
  assert.deepEqual(rows.slice(2).map(row=>row.round.number),[2,1]);
});
console.log("SCORE",passed,passed+failed);
process.exitCode=failed?1:0;
