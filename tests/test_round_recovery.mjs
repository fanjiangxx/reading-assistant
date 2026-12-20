// node --experimental-vm-modules --test tests/test_round_recovery.mjs
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {waitForRun} from "./round_fixture.mjs";

const read = name => readFileSync(new URL(name, import.meta.url), "utf8");
const prelude = read("test_frontend_stop.py").split('BROWSER = r"""')[1].split("const actual =")[0];
const surface = read("session_receipts.mjs").split("const invalid=")[0]
  .replace("if (question) input.value", "state.deepMode=!!deep; if (question) input.value")
  .replace("async(question)=>", "async(question,deep)=>")
  .replace("const document = {", "const document = {dispatchEvent:none,")
  .replace("window,document,crypto,fetch,", "window,document,crypto,fetch,CustomEvent,");
const code = prelude + `
const response = payload => ({ok:true,status:200,json:async()=>payload});
` + surface + "\nexport {desk,response};";
const {desk,response} = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
const old = "旧答：北岸六点", latest = "新答：南岸七点半";
const sha = text => createHash("sha256").update(text).digest("hex");
const first = "1".repeat(32), second = "2".repeat(32);
function pair(id, text) {
  return [
    {role:"user",content:"首班船几点开？",meta:{question_id:id}},
    {role:"assistant",content:text,meta:{question_id:id,answer_version:sha(text)}}
  ];
}

for (const route of ["/ask","/tutor"]) {
  for (const mode of ["current","old digest","old round"]) {
    test(route + " stopped after first token, " + mode, async () => {
      const d = await desk();
      const base = pair(first, old);
      d.stateOf.set("a", base);
      await d.sessions.enterBookSessions("D");
      await d.send("首班船几点开？", route === "/tutor");
      const es = d.streams[0], run = d.runs.get("a");
      assert.equal(new URL(es.url,"http://local.invalid").pathname, route);
      es.emit("turn", JSON.stringify({question_id:second}));
      es.emit("token", "新答");
      d.input.value = "下一问草稿";
      d.stateOf.set("a", [...base, ...pair(second, latest)]);
      const headers = new Map([
        ["X-Question-Id", mode === "old round" ? first : second],
        ["X-Answer-SHA256", sha(mode === "current" ? latest : old)]
      ]);
      d.next("/sessions/stop", () => ({...response({status:"finished",session_id:"a",rid:run.rid}),headers}));
      await d.stream.stopRun(run);
      es.emit("error");
      await waitForRun(run);
      assert.equal(d.count("/sessions/stop"), 1);
      assert.equal(d.input.value, "下一问草稿");
      if (mode === "current") {
        assert.equal(run.outcome,"ok");
        assert.equal(run.answer,latest);
      } else {
        assert.notEqual(run.outcome,"ok");
        assert.doesNotMatch(run.answer,/旧答/);
        assert.match(run.answer,/未收全/);
      }
    });
  }
}
