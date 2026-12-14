"""Exercise the desk's stream handlers without a server or a model."""

import pytest

from tests.test_frontend_stop import BROWSER, run_browser

CHUNKS = r"""
const samples = [
  ["金额为", "1.00", "元。"],
  ["同比增长", "1.00", "5%。"],
  ["比例 ", "-0", " / ", "0.0100", " / ", "1.20e+02"],
  ["编号", "900719925474099312345678901234567890", "。"],
  ['"带引号"', ' "\\n" ', '"\\u4e00"', '""'],
  ['{"金额":1.00}', '[1,2,3]', "true", "false", "null"],
  ["  ", "\t1.00 ", "\n", "", "\n  前后空格  \n", "🍀"],
  ["见 ", "[chunk-1 p.", "10", "]", "\n\n> ", "1.00", " 元。"],
];
const env = await setup();
let checks = 0;
for (const sample of samples) {
  const expected = sample.join("");
  const chars = Array.from(expected);
  const cuts = chars.map((_, i) => [chars.slice(0, i).join(""), chars.slice(i).join("")]);
  for (const parts of [sample, [expected], chars, ...cuts]) {
    await env.submit("S &1", "分段", tutor);
    const run = env.runs.get("S &1");
    const es = run.es;
    let prefix = "";
    for (const part of parts) {
      es.emit("token", part);
      prefix += part;
      assert.equal(run.answer, prefix);
      assert.equal(env.state.lastAnswerText, prefix);
    }
    es.emit("done", "ok");
    assert.equal(run.phase, "done");
    assert.equal(run.answer, expected);
    assert.equal(run.ui.answer.textContent, expected);
    assert.equal(env.state.lastAnswerText, expected);
    checks++;
  }
}
console.log(JSON.stringify(checks));
"""


@pytest.mark.parametrize("route", ["ask", "tutor"])
def test_answer_is_independent_of_token_boundaries(route):
    tutor = "true" if route == "tutor" else "false"
    assert run_browser(BROWSER + f"const tutor = {tutor};\n" + CHUNKS) > 100


STRUCTURED = r"""
const env = await setup();
const sid = "S &1";
await env.submit(sid, "检索", false);
const ask = env.runs.get(sid);
const emit = (name, value) => ask.es.emit(name, JSON.stringify(value));
const hit = {id:"chunk-1", doc_id:"D", page:10, text:"参见原文"};
emit("rewrite", {method:"rewrite", retrieve_query:"查询词"});
emit("sources", [hit]);
emit("near_miss", [{...hit, id:"chunk-2"}]);
emit("phase", {phase:"thinking"});
emit("think", '思路\n"1.00"');
assert.equal(ask.phase, "thinking");
assert.equal(ask.think, '思路\n"1.00"');
assert.equal(ask.hits[0].id, hit.id);
assert.equal(ask.nearMiss[0].id, "chunk-2");
assert.match(ask.rewriteNote, /查询词/);
emit("phase", {phase:"answering"});
ask.es.emit("token", "参见 [chunk-1 p.10]");
emit("cite_warning", {count:1, cites:["未知出处"]});
assert.equal(ask.citeWarning.cites[0], "未知出处");
ask.es.emit("done", "ok");
assert.equal(ask.phase, "done");

await env.submit(sid, "导师", true);
const tutor = env.runs.get(sid);
tutor.es.emit("step", JSON.stringify({type:"tool_call",name:"search_book",args:{query:"原文"}}));
tutor.es.emit("step", JSON.stringify({type:"tool_result",preview:"一条结果"}));
assert.deepEqual(Array.from(tutor.steps, step => step.kind), ["call", "result"]);
assert.match(tutor.steps[0].text, /原文/);
assert.equal(tutor.steps[1].text, "一条结果");
tutor.es.emit("token", "草稿");
const final = '"1.00"';
tutor.es.emit("replace", final);
assert.equal(tutor.answer, final);
const before = env.events.length;
tutor.es.emit("notes", JSON.stringify([{title:"笔记"}]));
assert.equal(env.events[before][0], "notes");
tutor.es.emit("done", "ok");
assert.equal(tutor.answer, final);
assert.equal(tutor.phase, "done");

await env.submit(sid, "限流", false);
const limited = env.runs.get(sid);
limited.es.emit("rate_limited", JSON.stringify({limit:7,retry_after:12}));
assert.equal(limited.phase, "error");
assert.match(limited.answer, /7.*12/);
console.log(JSON.stringify(true));
"""


def test_structured_metadata_and_literal_tutor_replace():
    assert run_browser(BROWSER + STRUCTURED) is True
