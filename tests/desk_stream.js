const assert = require("node:assert/strict");

exports.label = "Stream text";
let pending;

function frame(name, data) {
  const lines = data.split("\n").map(line => "data: " + line);
  return "event: " + name + "\n" + lines.join("\n") + "\n\n";
}

exports.fixture = (url, req, res, messages) => {
  if (!["/ask", "/tutor"].includes(url.pathname)) return false;
  pending = {url, res, messages};
  res.writeHead(200, {"Content-Type":"text/event-stream"});
  res.write(frame("phase", JSON.stringify({phase:"answering"})));
  return true;
};

exports.check = async ({load, js, until, click, text}) => {
  const failures = [];
  const compare = (stage, expected, actual) => {
    if (actual !== expected) failures.push({stage, expected, actual});
  };
  async function open() {
    await load("stream", 1280, 800);
    await js("import('/static/js/state.js').then(({state,runs})=>{" +
      "window.currentRun=()=>runs.get(state.currentSessionId);" +
      "window.lastAnswer=()=>state.lastAnswerText;})");
  }
  async function checkAnswer(stage, expected, done) {
    const actual = await js("({answer:currentRun().answer, last:lastAnswer(), " +
      "paint:document.querySelector('.answer').textContent, done:currentRun().done})");
    assert.equal(actual.done, done);
    for (const field of ["answer","last","paint"]) compare(stage+" "+field, expected, actual[field]);
    return actual.answer;
  }
  async function turn(parts, expected, replace) {
    const tutor = replace !== undefined;
    const question = "请核对数字 " + parts[0];
    await click("#problem");
    await text(question);
    if (await js("document.querySelector('#deep-ask').getAttribute('aria-pressed')==='true'")!==!!tutor) await click("#deep-ask");
    await click("#go");
    await until("currentRun()?.phase==='answering'");
    const {res, url, messages} = pending;
    assert.equal(url.pathname, tutor ? "/tutor" : "/ask");
    assert.equal(url.searchParams.get("problem"), question);
    if (tutor) {
      res.write(frame("step", JSON.stringify({type:"tool_call", name:"search_book", label:"查阅原文"})));
      await until("currentRun().steps[0]?.text==='查阅原文'");
    }
    let prefix = "", previous = "";
    for (const part of parts) {
      res.write(frame("token", part));
      prefix += part;
      await until("currentRun().answer!==" + JSON.stringify(previous));
      previous = await checkAnswer("token", prefix, false);
    }
    if (tutor) {
      res.write(frame("replace", replace));
      await until("currentRun().answer!==" + JSON.stringify(previous));
      previous = await checkAnswer("replace", replace, false);
    }
    const original = tutor ? replace : parts.join("");
    assert.equal(original, expected);
    const meta={question_id:"q-"+messages.length};
    messages.push({role:"user", content:question, meta}, {role:"assistant", content:original, meta});
    res.end(frame("done", "ok"));
    await until("currentRun().phase==='done'");
    const completed = await checkAnswer("done", expected, true);
    await open();
    assert(await js("!currentRun()"));
    const history = await js("Array.from(document.querySelectorAll('.assistant-turn .body')).at(-1).textContent");
    compare("history paint", expected, history);
    compare("history text", expected, await js("lastAnswer()"));
    console.log(JSON.stringify({expected, live:previous, completed, history}));
  }

  await open();
  await turn(["金额为", "1.00", "元。"], "金额为1.00元。");
  await turn(["同比增长", "1.00", "5%。"], "同比增长1.005%。");
  await turn(["导师原文", '"带引号"', '{"金额":1.00}', "  \n\n\t保留空白 \n", "90071992547409931234"],
    '"1.00"', '"1.00"');
  assert.deepEqual(failures, []);
};
