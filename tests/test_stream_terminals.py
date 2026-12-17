"""Stop acknowledgements and stream outcomes can arrive in either order."""

import asyncio
from hashlib import sha256
from types import SimpleNamespace

import pytest
from starlette.requests import ClientDisconnect

import session_store
import stream_lifecycle as life
from routers import chat
from tests.test_frontend_stop import BROWSER, run_browser
from tests.test_stream_stop import prepare, request, values

ROUTES = ("/ask", "/tutor")
TURN = dict(session_id="S", rid="rA")


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def replay(on_send=None):
    return await request("/sessions/stop", TURN, method="POST", on_send=on_send)


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES)
async def test_stop_before_admission_then_limit(monkeypatch, path):
    gates, _, _, records, seen, _, _, _ = prepare(monkeypatch, "limit")
    gate = gates["A"]
    loop = asyncio.get_running_loop()

    def limit(identity):
        loop.call_soon_threadsafe(gate.parked.set)
        assert gate.release.wait(6)
        return False, {"retry_after": 2}

    monkeypatch.setattr(life.rate_limit, "check", limit)
    async with asyncio.timeout(5), asyncio.TaskGroup() as jobs:
        stream = jobs.create_task(request(path, dict(**TURN, problem="A"), gate.token))
        try:
            await gate.parked.wait()
            assert life._RID_ACTIVE == {"rA"}
            assert not life._LIVE
            assert await replay() == dict(ok=False, status="not_found")
        finally:
            gate.release.set()
    assert stream.result()[-1] == ("done", "rate_limited")
    assert not life._RID_ACTIVE
    assert not life._RID_DONE
    assert not records
    assert not seen
    assert not session_store.messages("S")


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES)
async def test_finished_during_tail_delivery(monkeypatch, path):
    gates, _, _, records, _, _, _, _ = prepare(monkeypatch, "tail")
    gate = gates["A"]
    gate.release.set()
    waiting, flush = asyncio.Event(), asyncio.Event()
    headers = {}

    async def hold(msg):
        if b"event: done" in msg.get("body", b""):
            waiting.set()
            await flush.wait()

    async def collect(msg):
        if "headers" in msg:
            headers.update(msg["headers"])

    async with asyncio.timeout(5), asyncio.TaskGroup() as jobs:
        stream = jobs.create_task(request(path, dict(**TURN, problem="A"), gate.token, on_send=hold))
        try:
            await waiting.wait()
            assert not stream.done()
            assert values(session_store.messages("S")) == ["A", "A1A2"]
            assert await replay(collect) == dict(ok=True, status="finished")
            assert await replay() == dict(ok=True, status="finished")
            assert records == ["ok"]
        finally:
            flush.set()
    assert stream.result()[-3:] == [("token", "A1"), ("token", "A2"), ("done", "ok")]
    assert records == ["ok"]
    assert headers.get(b"x-answer-sha256") == sha256(b"A1A2").hexdigest().encode()


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES)
async def test_error_saved_before_terminal_frame(monkeypatch, path):
    gates, _, _, records, _, _, _, _ = prepare(monkeypatch, "late_error")
    gates["A"].release.set()
    req = SimpleNamespace(state=SimpleNamespace(user={"id": 7}))
    route = chat.ask_api if path == "/ask" else chat.tutor_api
    stream = route(req, "A", **TURN)
    try:
        end = next(frame for frame in stream if frame.event == "done")
        assert end.raw_data == "error"
        assert records == ["error"]
        history = session_store.messages("S")
        assert len(history) == 2
        assert history[-1]["meta"] == {"interrupted": True}
        assert await replay() == dict(ok=False, status="error")
    finally:
        stream.close()
    assert records == ["error"]


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES)
async def test_lost_stop_reply_replays_once(monkeypatch, path):
    gates, _, _, records, _, _, _, _ = prepare(monkeypatch, "lost")
    gate = gates["A"]

    async def lose_body(msg):
        if msg.get("body"):
            raise OSError("lost acknowledgement")

    async with asyncio.timeout(5), asyncio.TaskGroup() as jobs:
        stream = jobs.create_task(request(path, dict(**TURN, problem="A"), gate.token))
        try:
            await gate.token.wait()
            with pytest.raises(OSError, match="lost acknowledgement"):
                await replay(lose_body)
            assert await replay() == dict(ok=True, status="stopped")
        finally:
            gate.release.set()
    assert stream.result()[-1] == ("done", "stopped")
    assert values(session_store.messages("S")) == ["A", "A1（已停止）"]
    assert records == ["aborted"]


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("outcome", ["aborted", "error"])
async def test_failed_turn_stop_replay(monkeypatch, path, outcome):
    gates, _, _, records, _, timeouts, _, _ = prepare(monkeypatch, "late_error")
    gate = gates["A"]
    lost = False

    async def on_send(msg):
        if b"event: token" in msg.get("body", b""):
            await gate.parked.wait()
            asyncio.get_running_loop().call_soon(gate.release.set)
            if outcome == "aborted":
                raise OSError("disconnected")

    try:
        frames = await request(path, dict(**TURN, problem="A"), gate.token, on_send=on_send, spec="2.4")
        assert frames[-1] == ("done", "error")
    except* ClientDisconnect:
        lost = True
    finally:
        gate.release.set()
    assert lost == (outcome == "aborted")
    assert not timeouts
    for _ in range(2):
        assert await replay() == dict(ok=False, status=outcome)
    assert records == [outcome]
    history = session_store.messages("S")
    assert len(history) == 2
    assert history[-1]["meta"] == {"interrupted": True}


SCENARIOS = BROWSER + r"""
import {createHash} from "node:crypto";
const sid = "S &1";
function snapshot(e, a) {
  return {
    done:a.done, phase:a.phase, stopped:!!a.stopped, retry:!!a.stopFailed,
    pending:!!a.stopping, closed:!!e.streams[0].closed, disabled:e.button.disabled,
    answer:a.answer, rendered:a.ui.answer.textContent, draft:e.input.value,
    history:e.events.filter(x=>x[0]==="history").length, streams:e.streams.length,
  };
}

async function begin(tutor,history) {
  const e=await setup(history);
  await e.submit(sid,"A",tutor);
  const a=e.runs.get(sid), source=a.es;
  if (history!==null) source.emit("token","A1");
  const pending=a.ui.stop.emit("click");
  await e.submit(sid,"B",tutor);
  return {e,a,source,pending};
}

async function manual(env,tutor,late) {
  const {e,a,source,pending}=env;
  const before=snapshot(e,a);
  await e.submit(sid,"B",tutor);
  const b=e.runs.get(sid);
  if(b!==a) b.es.emit("token","B1");
  const mark=e.events.length;
  if(late) e.reply(late);
  await pending;
  source.emit("token","late");
  source.emit("replace","old");
  source.emit("sources",'[{"id":"stale"}]');
  source.emit("done","stopped");
  source.emit("error");
  await drain();
  return {before, after:snapshot(e,a), sideEffects:e.events.slice(mark),
    rid:b.rid, answer:b.answer, hits:b.hits, stops:e.stops.map(s=>s.rid)};
}

async function terminal(tutor,status,order) {
  const env=await begin(tutor,status==="rate_limited"?null:[]);
  const {e,a,source,pending}=env;
  const reply={ok:false,status:status==="rate_limited"?"not_found":status};
  if(order==="after") {
    e.reply({ok:false,status:"not_found"});
    await pending;
  }
  if(order==="post") {
    source.emit("error");
    e.reply(reply);
    await pending;
  } else if(order==="event") {
    source.emit(status,status==="rate_limited"?'{"retry_after":2}':status);
  } else {
    source.emit("done",status);
  }
  await drain();
  const settled=snapshot(e,a);
  if(!a.done) {
    if(["before","event"].includes(order)) e.reply(reply);
    await pending;
    for(let i=0;i<2;i++) {
      e.reset();
      const repeat=a.ui.stop.emit("click");
      e.reply(reply);
      await repeat;
    }
  }
  const result=await manual(env,tutor,["before","event"].includes(order)?reply:null);
  return {tutor,status,order,settled,...result};
}

async function successful(tutor,order) {
  const env=await begin(tutor,[]);
  const {source,e,a,pending}=env;
  const reply={ok:true,status:"finished"};
  if(order==="post") {
    e.reply(reply);
    await pending;
  }
  const early=snapshot(e,a);
  source.emit("token","A2");
  const during=snapshot(e,a);
  source.emit("done","ok");
  return {tutor,order,early,during,...await manual(env,tutor,order==="before"?reply:null)};
}

async function retry(tutor,mode) {
  const env=await begin(tutor,[]);
  const {source,e,a,pending}=env;
  source.emit("error");
  if(mode==="timeout") e.timers.filter(t=>t.ms===4000).forEach(t=>t.fn());
  else e.reply({ok:false,status:"not_found"});
  await pending;
  if(mode==="timeout") e.reply({ok:true,status:"stopped"});
  await drain();
  await e.submit(sid,"B",tutor);
  const failed=snapshot(e,a);
  e.reset();
  const again=a.ui.stop.emit("click");
  e.reply({ok:false,status:"aborted"});
  await again;
  return {tutor,mode,failed,...await manual(env,tutor)};
}

async function recover(tutor,mode) {
  const history=[];
  const {source,e,a,pending}=await begin(tutor,history);
  const question_id="c".repeat(32);
  history.push({role:"user",content:"A",meta:{question_id}},
    {role:"assistant",content:"A1A2",meta:{question_id}},
    {role:"assistant",content:"A1-other"});
  const proof=createHash("sha256").update(mode==="bad"?"missing":"A1A2").digest("hex");
  if(mode==="before") source.emit("error");
  e.reply({ok:true,status:"finished"},new Map([
    ["X-Question-Id",question_id],["X-Answer-SHA256",proof],
  ]));
  await pending;
  if(mode==="timeout") e.timers.forEach(t=>t.fn());
  else if(mode!=="before") source.emit("error");
  await a.recovery;
  return {mode,...snapshot(e,a)};
}

const terminals=[], completed=[], retries=[], recovered=[];
for(const tutor of [false,true]) {
  for(const status of ["rate_limited","aborted","error"]) {
    for(const order of ["before","after","post","event"]) {
      if(order==="post" && status==="rate_limited") continue;
      terminals.push(await terminal(tutor,status,order));
    }
  }
  for(const order of ["post","before"]) completed.push(await successful(tutor,order));
  for(const mode of ["timeout","not_found"]) retries.push(await retry(tutor,mode));
  for(const mode of ["after","before","timeout","bad"]) recovered.push(await recover(tutor,mode));
}
console.log(JSON.stringify({terminals,completed,retries,recovered}));
"""


@pytest.fixture(scope="module")
def scenarios():
    return run_browser(SCENARIOS)


def check_manual(case):
    before = case["before"]
    assert before["draft"] == "B"
    assert before["streams"] == before["history"] == 1
    assert before["done"]
    assert before["closed"]
    assert not before["disabled"]
    assert not before["retry"]
    assert not before["pending"]
    assert not before["stopped"]
    assert "已停止" not in before["answer"]
    assert case["rid"] == "rB"
    assert case["answer"] == "B1"
    assert not case["hits"]
    assert case["after"]["history"] == case["after"]["streams"] == 2
    assert not case["sideEffects"]


@pytest.mark.parametrize("i", range(22))
def test_terminal_releases_only_its_turn(scenarios, i):
    case = scenarios["terminals"][i]
    assert case["settled"]["done"], case
    assert case["settled"]["phase"] == "error"
    assert case["stops"] == ["rA"]
    check_manual(case)


@pytest.mark.parametrize("i", range(4))
def test_wait_for_success_tail_and_done(scenarios, i):
    case = scenarios["completed"][i]
    for part, answer in [("early", "A1"), ("during", "A1A2")]:
        state = case[part]
        assert not state["done"]
        assert not state["closed"]
        assert state["disabled"]
        assert state["answer"] == answer
    assert case["before"]["phase"] == "done"
    assert case["before"]["rendered"] == case["before"]["answer"] == "A1A2"
    check_manual(case)


@pytest.mark.parametrize("i", range(4))
def test_transport_error_is_not_a_terminal(scenarios, i):
    case = scenarios["retries"][i]
    failed = case["failed"]
    assert failed["retry"]
    assert not failed["done"]
    assert failed["disabled"]
    assert failed["draft"] == "B"
    assert failed["history"] == failed["streams"] == 1
    assert case["stops"] == ["rA", "rA"]
    check_manual(case)


@pytest.mark.parametrize("i", range(8))
def test_recover_interrupted_tail_by_exact_receipt(scenarios, i):
    case = scenarios["recovered"][i]
    assert case["done"]
    assert not case["disabled"]
    assert case["draft"] == "B"
    if case["mode"] == "bad":
        assert case["phase"] == "error"
        assert "未收全" in case["answer"]
        assert "A1-other" not in case["answer"]
    else:
        assert case["phase"] == "done"
        assert case["answer"] == case["rendered"] == "A1A2"
