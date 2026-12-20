"""In-memory browser surfaces for the real ES modules. No HTTP requests."""

import json
import os
import subprocess
from pathlib import Path

import pytest

BROWSER = r"""
import fs from "node:fs";
import vm from "node:vm";
import assert from "node:assert/strict";

class Element {
  constructor() {
    this.handlers = new Map();
    this.children = [];
    this.style = {};
    this.dataset = {};
    this.classList = {add() {}, remove() {}, toggle() {}};
    this.value = "";
  }
  set innerHTML(html) { this.html = html; this.children = []; }
  get innerHTML() { return this.html; }
  append(...kids) { this.children.push(...kids); }
  appendChild(kid) { this.append(kid); return kid; }
  insertBefore(kid) { this.children.unshift(kid); }
  get firstChild() { return this.children[0]; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener(name, fn) { this.handlers.set(name, fn); }
  emit(name, data, submitter) { return this.handlers.get(name)?.({data,submitter,preventDefault() {}}); }
  focus() {}
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((r, j) => {resolve = r; reject = j;});
  return {promise, resolve, reject};
}

const drain = () => new Promise(resolve => setImmediate(resolve));
const actual = ["reading-layout","rounds","chat", "chat-stream", "chat-render", "sessions", "state", "evidence", "answer", "relations",
                "illustrations"];
const sources = new Map(actual.map(name =>
  ["./"+name+".js", fs.readFileSync("static/js/"+name+".js", "utf8")]));
const no = () => {};
const response = (payload, status = 200) => ({status, ok:status===200,json:async()=>payload});

async function setup(history = null) {
  const events = [], beacons = [], timers = [], stops = [], streams = [];
  let gate = deferred();
  const dom = new Map();
  const document = {
    createElement: () => new Element(),
    querySelector(key) {
      if (!dom.has(key)) dom.set(key,new Element());
      return dom.get(key);
    },
  };
  const window = new Element();
  let seq = 0;
  const crypto = window.crypto = {subtle:globalThis.crypto.subtle,randomUUID: () => "r" + String.fromCharCode(65 + seq++)};
  const parse = url => new URL(url, "https://placeholder.invalid");
  const args = url => Object.fromEntries(parse(url).searchParams);
  const emit = (...parts) => events.push(parts);
  const navigator = {sendBeacon(url) { beacons.push(args(url)); return true; }};
  let confirmed = false;
  class EventSource extends Element {
    constructor(url) {
      super();
      this.url = url;
      this.args = args(url);
      streams.push(this);
      emit(parse(url).pathname, this.args.session_id, this.args.rid);
    }
    close() { this.closed = true; }
  }
  function fetch(url, init) {
    const path = parse(url).pathname, query = args(url);
    if (path === "/sessions/stop" || path === "/stop") {
      stops.push({path, method:init?.method, ...query});
      emit("stop",query.session_id,query.rid);
      return gate.promise;
    }
    if (path === "/sessions/messages") {
      emit("history",query.session_id,confirmed);
      if (history) return Promise.resolve(response({messages:history}));
      const messages = [];
      if (stops.length && query.session_id === "S &1") {
        messages.push({role:"user", content:"A"});
        if (confirmed) messages.push({role:"assistant", content:"A1（已停止）"});
      }
      return Promise.resolve(response({messages}));
    }
    if (path === "/sessions") return Promise.resolve(response({sessions:[]}));
    if (path === "/auth/me") {
      emit("auth-check");
      return Promise.resolve(response({}));
    }
    throw new Error("Unexpected fetch: "+path);
  }
  const context = vm.createContext({
    window, crypto, navigator, document, TextEncoder, fetch, EventSource, URL, URLSearchParams, AbortController,
    setTimeout: (fn, ms) => {timers.push({fn,ms}); return timers.length;},
    clearTimeout:no, requestAnimationFrame: () => 1, cancelAnimationFrame:no,
  });
  const stubs = {
    "./account-stream.js": {openStream:url=>new EventSource(url),stopOnUnload:url=>navigator.sendBeacon(url)},
    "./auth.js": {showAuthGate:no},
    "./notes.js": {refreshNotes:()=>emit("notes")},
    "./library.js": {showToast:msg=>emit("toast",msg),formatWhen:no},
    "./markdown.js": {bindPreview:no,paintRich:(node,text)=>{node.textContent=text;},stripCiteNote:s=>s},
    "./scope.js": {renderScopeChips:no, shortBookName:s=>s},
    "./reader.js": {setPendingPassage:no,isEpubDoc:()=>false,paintBookWindow:no,paintMidPane:no},
  };
  const modules = new Map();
  for (const [id,src] of sources) {
    modules.set(id,new vm.SourceTextModule(src,{context,identifier:id}));
  }
  for (const [id,stub] of Object.entries(stubs)) {
    modules.set(id,new vm.SyntheticModule(Object.keys(stub),function() {
      for (const [k,v] of Object.entries(stub)) this.setExport(k,v);
    },{context,identifier:id}));
  }
  const chat=modules.get("./chat.js");
  await chat.link(id=>{ assert(modules.has(id),id); return modules.get(id); });
  await chat.evaluate();
  const {state, runs, form, input, button, sourcesList} = modules.get("./state.js").namespace;
  const sse = modules.get("./chat-stream.js").namespace;
  chat.namespace.bindComposer();
  sse.bindRunUnload();
  state.selectedBook="D";
  async function submit(sid, question, tutor) {
    state.currentSessionId = sid;
    input.value=question;
    const before=streams.length;
    state.deepMode=!!tutor;
    await form.emit("submit",null,button);
    if (streams.length>before) assert.equal(parse(streams.at(-1).url).pathname,tutor?"/tutor":"/ask");
  }
  function confirm(mode) {
    confirmed = mode === "ok";
    emit("ack",mode);
    if(mode==="network") gate.reject(new Error("offline"));
    else if (mode==="denied") gate.resolve(response({ok:false}));
    else if (mode==="bad-json") gate.resolve({ok:true, json:()=>Promise.reject(new Error())});
    else gate.resolve(response({ok:confirmed},confirmed?200:500));
  }
  return {runs,state,window,input,button,events,stops,beacons,streams,sourcesList,timers,submit,confirm,
    reply: (payload,headers) => gate.resolve({...response(payload),headers}),
    reset: () => {gate=deferred();}};
}
"""


NODE = BROWSER + r"""
async function probe(first, second, mode) {
  const env=await setup();
  const {runs,state,window,button,events,stops,beacons,streams,sourcesList,timers,submit,confirm}=env;
  const s="S &1", t=mode==="cross"?"T":s;
  await submit(s,"A",first);
  const old=runs.get(s), a=old.es;
  assert.equal(a.args.rid,"rA");
  if(mode!=="pretoken") {
    a.emit("token","A1");
    assert.equal(old.answer,"A1");
  }
  const stopResult=old.ui.stop.emit("click");
  const disabled=button.disabled;
  if (mode==="after") {confirm("ok"); await drain();}
  const pending=submit(t,"B",second);
  await drain();
  const beforeAck = {streams:streams.length, histories:events.filter(x=>x[0]==="history").length};
  if(mode!=="after") confirm(["cross","pretoken"].includes(mode)?"ok":mode);
  await Promise.all([pending,stopResult]);
  await drain();
  if (runs.get(t)===old && ["ok","pretoken"].includes(mode)) await submit(t,"B",second);
  const next=runs.get(t);
  const result={first,second,mode,disabled,beforeAck,stops,events,beacons,started:!!next && next!==old};
  if (!result.started) return result;
  const b=next.es;
  assert.equal(b.args.rid,"rB");
  result.base=Array.from(next.base,m=>m.content);
  b.emit("token","B1");
  b.emit("sources",JSON.stringify([{id:"B-hit",doc_id:"D",text:"B",page:7}]));
  const snapshot=()=>({
    question:state.lastQuestionText,answer:state.lastAnswerText,
    hits:Array.from(state.lastHits,h=>h.id),
    panel:sourcesList.children.map(k=>k.dataset.hitId || k.className),
    current:runs.get(t)===next, done:next.done, bHits:Array.from(next.hits,h=>h.id)
  });
  result.before=snapshot();
  assert.equal(state.lastHits[0].id,"B-hit");
  const lastEvent=events.length;
  if (mode==="pretoken") a.emit("sources",'[]');
  else for (const [name,data] of [
    ["phase",'{"phase":"thinking"}'], ["token","late"], ["replace","stale"],
    ["rewrite",'{"retrieve_query":"late"}'], ["sources",'[{"id":"stale"}]'],
    ["think","old-think"], ["step",'{"label":"old-step"}']
  ]) a.emit(name,data);
  result.afterTokens=snapshot();
  if (mode!=="pretoken") a.emit("cite_warning",'{"count":9}');
  result.warn=[old.citeWarning?.count,next.citeWarning?.count];
  a.emit("near_miss",'[{"id":"A-late","text":"old","page":8}]');
  result.afterNear=snapshot();
  if(mode!=="pretoken") a.emit("notes","[]");
  a.emit("done","stopped");
  if(mode!=="pretoken") a.emit("error");
  for(const timer of timers) if(timer.ms===4000) timer.fn();
  await drain();
  result.late=snapshot();
  result.sideEffects=events.slice(lastEvent);
  result.open=[!!a.closed,!!b.closed];
  b.emit("token","B2");
  b.emit("done","ok");
  result.final=snapshot();
  assert.equal(result.final.answer,"B1B2");
  return result;
}

async function unload() {
  const {submit,window,beacons,streams}=await setup();
  await submit("S &1","A",false);
  await submit("T","B",true);
  window.emit("beforeunload");
  const sent=beacons.splice(0);
  streams[0].emit("done","ok");
  window.emit("beforeunload");
  return {active:streams.map(x=>x.args),sent,remaining:beacons};
}

const results=[];
for(const [a,b,m] of [
  [false,false,"ok"],[true,true,"ok"],[false,true,"ok"],[true,false,"ok"],
  [false,false,"after"],[true,true,"after"],[false,true,"cross"],[true,false,"cross"],
  [false,false,"network"],[true,true,"500"],[false,false,"pretoken"]
]) results.push(await probe(a,b,m));
async function failure(mode,tutor) {
  const e=await setup();
  const sid="S &1";
  await e.submit(sid,"A",tutor);
  const old=e.runs.get(sid);
  old.es.emit("token","A1");
  const click=old.ui.stop.emit("click");
  await e.submit(sid,"B",tutor);
  if (mode==="timeout") e.timers.forEach(timer=>timer.fn());
  else e.confirm(mode);
  await click;
  await drain();
  if (mode==="timeout") {
    e.confirm("ok");
    await drain();
  }
  const failureState={draft:e.input.value,active:e.runs.get(sid)===old && !old.done,
    streams:e.streams.length,history:e.events.filter(x=>x[0]==="history").length,
    toasts:e.events.filter(x=>x[0]==="toast").map(x=>x[1])};
  e.reset();
  const retry=old.ui.stop.emit("click");
  e.confirm("ok");
  await retry;
  await drain();
  return {failureState,stops:e.stops.length,afterRetry:e.streams.length,done:old.done,draft:e.input.value};
}
const failures=[];
for(const mode of ["network","500","timeout","denied","bad-json"]) {
  for(const tutor of [false,true]) failures.push(await failure(mode,tutor));
}
const leaving=await unload();
console.log(JSON.stringify({results,leaving,failures}));

"""


@pytest.fixture(scope="module")
def browser_probes():
    return run_browser(NODE)


def run_browser(source):
    env = {key: os.environ[key] for key in ("PATH", "SystemRoot") if key in os.environ}
    env["NODE_DISABLE_COMPILE_CACHE"] = "1"
    proc = subprocess.run(
        ["node", "--experimental-vm-modules", "--input-type=module", "-"],
        input=source,
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        encoding="utf-8",
        timeout=12,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_active_unload(browser_probes):
    report = browser_probes["leaving"]
    expected = [
        dict(session_id=s["session_id"], rid=s["rid"]) for s in report["active"]
    ]
    assert report["sent"] == expected
    assert report["remaining"] == expected[1:]


@pytest.mark.parametrize("i", range(4))
def test_stop_identity(browser_probes, i):
    row = browser_probes["results"][i]
    (stop,) = row["stops"]
    assert stop["method"] == "POST"
    assert stop["session_id"] == "S &1"
    assert stop.get("rid") == "rA"


@pytest.mark.parametrize("i", range(4))
def test_history_waits_for_ack(browser_probes, i):
    row = browser_probes["results"][i]
    assert row["beforeAck"] == dict(streams=1, histories=1)
    assert row["disabled"] is True
    assert row["base"] == ["A", "A1（已停止）"]


@pytest.mark.parametrize("i", [*range(8), 10])
def test_late_stream_events(browser_probes, i):
    row = browser_probes["results"][i]
    assert row["started"]
    assert row["before"] == row["afterTokens"] == row["afterNear"] == row["late"]
    assert row["open"] == [True, False]
    assert row["final"]["answer"] == "B1B2"
    assert row["final"]["hits"] == ["B-hit"]


@pytest.mark.parametrize("i", [4, 5, 6, 7])
def test_resend_controls(browser_probes, i):
    row = browser_probes["results"][i]
    assert row["started"]
    if row["mode"] == "cross":
        assert row["beforeAck"]["streams"] == 2
        assert row["base"] == []
    else:
        assert row["base"] == ["A", "A1（已停止）"]
    assert row["final"]["answer"] == "B1B2"


@pytest.mark.parametrize("i", range(10))
def test_failed_stop_keeps_draft_for_retry(browser_probes, i):
    case = browser_probes["failures"][i]
    info = case["failureState"]
    assert info["draft"] == "B"
    assert info["active"]
    assert info["streams"] == info["history"] == 1
    assert any("重试" in msg for msg in info["toasts"])
    assert case["stops"] == 2
    assert case["done"]
    assert case["draft"] == "B"
    assert case["afterRetry"] == 1


def test_superseded_handlers_have_no_side_effects(browser_probes):
    for row in browser_probes["results"][:8]:
        assert row["warn"] == [None, None]
        assert row["sideEffects"] == []


def test_round_activity():
    proc = subprocess.run(
        ["node", "--experimental-vm-modules", "tests/test_round_activity.mjs"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8",
        timeout=45, env={k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
