import assert from "node:assert/strict";
import {pathToFileURL} from "node:url";
import {readFileSync as read} from "node:fs";

const source=read("tests/test_round_activity.mjs","utf8").split("for(const [i,want]")[0]
  .replace('"./round_fixture.mjs"', JSON.stringify(pathToFileURL("tests/round_fixture.mjs").href))
  .replace("q=rows[2*i]","q=rows.at(-2)").replace("rows.slice(0,i*2)","rows.slice(0,-2)");
const kit=source+"\nexport {play,archived,walk,summary};";
const {play,archived,walk,summary}=await import("data:text/javascript;base64,"+Buffer.from(kit).toString("base64"));
const packets=JSON.parse(read("tests/note_streams.json","utf8"));
const expected={before:"unconfirmed",after:"unconfirmed",collision:"failed"};
let passed=0;
for (const name of ["before","after","collision","general","ok"]) {
  try {
    const [events,rows]=packets[name];
    const {run,d}=await play(2,events,rows);
    const past=await archived(rows);
    const text=rows.at(-1).content;
    console.log(name,run.outcome,run.noteStatus,d.count("/tutor"),run.answer.length,text.length);
    assert.equal(run.outcome,name==="ok"?"ok":"error");
    assert.equal(run.noteStatus,expected[name]);
    assert.equal(d.count("/tutor"),1);
    assert.equal(past.count("/tutor"),0);
    assert.equal(past.streams.length,0);
    assert.ok(walk(past.thread).includes(text));
    if(name==="general") {
      assert.match(run.answer,/重试/);
      assert.match(text,/重试/);
    } else {
      assert.equal(text,run.answer);
      assert.ok(walk(run.ui.turn).includes(text));
      if(expected[name]==="unconfirmed") {
        assert.match(text,/先查看笔记/);
        assert.doesNotMatch(walk(run.ui.turn)+walk(past.thread),/重试|已保存|DO-NOT-SHOW/);
      }
    }
    passed++;
  } catch(e) {console.log("FAIL",name,e.message.slice(0,170));}
}
console.log("wire",passed,"/ 5");
assert.equal(passed,5);

const after=packets.after;
const cut=after[0].split("event: token")[0]+"event: done\ndata: error\n\n";
const fallback=await play(2,cut,after[1]);
assert.equal(fallback.run.noteStatus,"unconfirmed");
assert.match(fallback.run.answer,/先查看笔记/);
assert.doesNotMatch(fallback.run.answer,/重试|已保存/);
const quoted=packets.general[0].replace("本轮问答出错，请重试。","笔记保存未确认，请先查看笔记列表，避免重复保存。");
const plain=await play(2,quoted,packets.general[1]);
assert.equal(plain.run.noteStatus,undefined);
assert.equal(plain.run.answer,"笔记保存未确认，请先查看笔记列表，避免重复保存。");
console.log("missing-token and plain-text controls passed");
