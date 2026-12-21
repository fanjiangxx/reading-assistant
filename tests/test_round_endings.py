"""Replay full SSE and archived turns through the desk without a server."""

import json

import pytest

from tests import test_answer_evidence as proof
from tests.test_frontend_stop import run_browser

desk = proof.desk
lab = proof.lab
CLIENT = r"""
import {readFileSync as read} from "node:fs";
import {waitForRun} from "./tests/round_fixture.mjs";
const base=read("tests/test_round_projection.mjs","utf8");
const rig=base.slice(base.indexOf("const readText="),base.indexOf("const sha="))
 .replace("return {context,row,drop:",'return {paint:load(\'./chat-render.js\').namespace.renderRun,context,row,drop:');
const {desk,response,drain}=await import("data:text/javascript;base64,"+
 Buffer.from('import {readFileSync as read} from "node:fs";\n'+rig+'\nexport {desk,response,drain};').toString("base64"));
"""

PLAY = r"""
const d=await desk({real:true});
const {route,raw,rows}=packet;
const question=rows.at(-2);
const run={question:question.content,sid:"a",rid:"review",docId:"D",base:rows.slice(0,-2),
 parent:question.meta.parent_turn_id,answer:"",think:"",steps:[],hits:[],phase:"starting"};
d.runs.set("a",run);
d.paint(run);
if(packet.disconnect) d.stateOf.set("a",rows);
d.next(route,()=>new Response(raw,{headers:{"content-type":"text/event-stream"}}));
d.stream.bindRun(run,route,run.parent?{sid:"a",rid:run.rid,turn_id:run.parent,selections:question.meta.selections}:undefined);
await waitForRun(run);
const h=await desk();
h.stateOf.set("a",rows);
await h.sessions.enterBookSessions("D");
await drain();
const count=x=>["/ask","/ask/evidence","/tutor"].reduce((n,k)=>n+x.count(k),0);
console.log(JSON.stringify({live:run.ui.answer.textContent,archive:h.thread.children.at(-1).children.find(n=>n.className==="body").textContent,
 phase:run.phase,sent:count(d),reload:count(h),draft:d.input.value,
 round:run.round?.id,turn:run.evidence?.turn_id,stops:d.count("/sessions/stop")}));
"""


def replay_response(desk, route, reason):
    if route == proof.POST:
        parent = proof.graph(desk, proof.first(desk))
        desk.plan.append(proof.sdk.text_stream(proof.REVIEW, reason))
        return desk.client.post(route, json=proof.review(desk, parent))
    return proof.first(desk, route=route, reason=reason, rid="review")


@pytest.mark.parametrize("route", ["/ask", "/tutor", proof.POST])
@pytest.mark.parametrize("reason", ["length", "stop"])
def test_round_copy(desk, route, reason):
    response = replay_response(desk, route, reason)
    rows = proof.history(desk)
    packet = dict(route=route, raw=response.text, rows=rows)
    result = run_browser(CLIENT + "const packet=" + json.dumps(packet) + ";\n" + PLAY)
    print("ENDING", json.dumps([packet, result], ensure_ascii=False))
    assert rows[-2]["meta"]["question_id"] == rows[-1]["meta"]["question_id"]
    assert result["sent"] == 1
    assert result["reload"] == 0
    assert len(desk.bodies) == len(rows) // 2 == (2 if route == proof.POST else 1)
    assert not desk.plan
    assert result["archive"] == rows[-1]["content"]
    events = proof.events(response)
    if reason == "length":
        assert result["phase"] == "error"
        assert events[-1] == ("done", "error")
        assert rows[-1]["meta"]["interrupted"] is True
        assert rows[-1]["meta"]["finish_reason"] == "length"
        assert result["live"].count("输出上限") == 1
        assert "note_status" not in rows[-1]["meta"]
        assert "重试" not in result["live"]
    else:
        assert result["phase"] == "done"
        assert events[-1] == ("done", "ok")
    assert result["archive"] == result["live"]


STOP = r"""
import {createHash} from "node:crypto";
const id="c".repeat(32), other="d".repeat(32);
const user=i=>({role:"user",content:"A",meta:{question_id:i}});
const answer=i=>({role:"assistant",content:"A1A2",meta:{question_id:i}});
const results={};
for(const mode of ["legacy","stale","wrong","reverse","interleaved","paired","switch"]){
 const d=await desk();
 const prior=[user(id),answer(id)];
 const rows={
  legacy:[{role:"user",content:"A"},{role:"assistant",content:"A1A2"}],
  stale:prior,wrong:[user(other),answer(other)],reverse:prior.slice().reverse(),
  interleaved:[user(id),user(other),answer(other),answer(id)],paired:prior,switch:prior
 }[mode];
 if(mode==="stale")d.stateOf.set("a",prior);
 await d.send("A");
 const run=d.runs.get("a"),es=run.es;
 es.emit("token","A1");
 const headers=new Map([["X-Answer-SHA256",createHash("sha256").update("A1A2").digest("hex")]]);
 if(mode!=="legacy")headers.set("X-Question-Id",id);
 d.next("/sessions/stop",()=>({...response({status:"finished",session_id:"a",rid:run.rid}),headers}));
 await d.stream.stopRun(run);
 if(mode==="switch"){
  await d.pick("b");
  d.input.value="保留草稿";
 }
 d.stateOf.set("a",rows);
 es.emit("error");
 await waitForRun(run);
 results[mode]=[run.phase,run.answer,run.round?.id,d.streams.length,d.count("/sessions/stop"),
   d.state.currentSessionId,d.input.value,d.messages()];
}
console.log(JSON.stringify(results));
"""


def test_replay_identity():
    results = run_browser(CLIENT + STOP)
    assert len(results) == 7
    for mode, (phase, answer, key, streams, stops, sid, draft, displayed) in results.items():
        assert streams == stops == 1
        if mode in ("paired", "interleaved", "switch"):
            assert (phase, answer, key) == ("done", "A1A2", "c" * 32), mode
        else:
            assert phase == "error", mode
            assert "未收全" in answer
            assert not key
        if mode == "switch":
            assert sid == "b"
            assert draft == "保留草稿"
            assert "A1A2" not in displayed


@pytest.mark.parametrize("route", ["/ask", "/tutor", proof.POST])
@pytest.mark.parametrize("reason", ["stop", "length"])
def test_disconnect_after_receipt(desk, route, reason):
    if route == "/tutor":
        # Keep search terms below half the fixture corpus for BM25.
        desk.chunks.extend(dict(id=f"B_{i:03}", doc_id="B", page=i, text="其他章节") for i in range(2, 5))
        desk.plan.append(proof.sdk.tool_stream())
        response = proof.first(desk, "本期金额为12元 [A_001 p.3]。", route, reason, rid="review")
    else:
        response = replay_response(desk, route, reason)
    rows = proof.history(desk)
    raw, marker, _ = response.text.partition("event: done")
    assert marker
    assert "event: receipt" in raw
    for wire in {raw, raw.partition("event: evidence")[0]}:
        packet = dict(route=route, raw=wire, rows=rows, disconnect=True)
        result = run_browser(CLIENT + "const packet=" + json.dumps(packet) + ";\n" + PLAY)
        assert result["sent"] == 1
        assert result["stops"] == 0
        if reason == "length":
            assert result["phase"] == "error"
            assert "round" not in result
        else:
            assert result["phase"] == "done"
            assert result["draft"] == ""
            assert result["round"] == rows[-1]["meta"]["question_id"]
            assert "evidence_v1" in rows[-1]["meta"], list(rows[-1]["meta"])
            assert result["turn"] == rows[-1]["meta"]["evidence_v1"]["turn_id"]
            assert result["live"] == result["archive"] == rows[-1]["content"]


def test_lost_end_does_not_requeue_note_writes():
    results = run_browser(CLIENT + r"""
const samples=JSON.parse(read("tests/note_cut.json","utf8"));
const results={};
for (const key of ["afterlength0","lost0","incomplete0","normal0"]) {
  const [wire,rows]=samples[key];
  const d=await desk({real:true});
  d.state.deepMode=true;
  d.next("/tutor",()=>new Response(wire.slice(0,wire.lastIndexOf("event: done")),
    {headers:{"Content-Type":"text/event-stream"}}));
  d.next("/sessions/messages",()=>{
    d.stateOf.set("a",rows);
    if(key==="normal0") d.next("/sessions/messages",()=>response({},503));
    return response({messages:rows.slice(0,-2)});
  });
  await d.send(rows.at(-2).content);
  await drain();
  results[key]=[d.input.value,d.count("/tutor"),d.messages().includes(rows.at(-1).content)];
}
console.log(JSON.stringify(results));
""")
    assert len(results) == 4
    for key, values in results.items():
        assert values == ["", 1, True], key


def test_receipt_recovery_stays_with_its_session():
    results = run_browser(CLIENT + r"""
import {createHash} from "node:crypto";
const id="a".repeat(32), other="b".repeat(32);
const results={};
for(const mode of ["switch","newDraft","missing","wrong","digest","stopped","duplicate"]) {
  const d=await desk();
  await d.send("问题");
  const run=d.runs.get("a"), es=run.es;
  const message={role:"assistant",content:"结果",meta:{question_id:id,stopped:mode==="stopped"}};
  const rows=[{role:"user",content:"问题",meta:{question_id:id}},message];
  if(mode==="duplicate") rows.push(message);
  d.stateOf.set("a",rows);
  es.emit("turn",JSON.stringify({question_id:id}));
  es.emit("token","结果");
  if(mode!=="missing") es.emit("receipt",JSON.stringify({
    question_id:mode==="wrong"?other:id,
    answer_version:createHash("sha256").update(mode==="digest"?"别的回答":"结果").digest("hex")
  }));
  if(mode==="switch") await d.pick("b");
  d.input.value="新草稿";
  es.emit("error");
  await waitForRun(run);
  results[mode]=[run.phase,d.input.value,d.state.currentSessionId,d.streams.length,d.count("/sessions/stop")];
}
console.log(JSON.stringify(results));
""")
    assert len(results) == 7
    for mode, (phase, draft, sid, streams, stops) in results.items():
        assert phase == ("done" if mode in {"switch", "newDraft"} else "error"), mode
        assert draft == "新草稿", mode
        assert sid == ("b" if mode == "switch" else "a"), mode
        assert streams == 1
        assert stops == 0


def test_expired_evidence_does_not_release_receipt(desk, monkeypatch):
    from evidence_delivery import Delivery, Expired

    class Revoked:
        names = {"A"}

        def authorize(self):
            raise Expired

    deliver = Delivery.events

    def revoke_at_delivery(self, events):
        def expire():
            for event in events:
                if event.event == "evidence":
                    self.corpus = Revoked()
                yield event

        yield from deliver(self, expire())

    monkeypatch.setattr(Delivery, "events", revoke_at_delivery)
    response = proof.first(desk)
    assert "evidence_v1" in proof.history(desk)[-1]["meta"]
    events = proof.events(response)
    assert events[-1] == ("done", "error")
    assert not ({"receipt", "evidence"} & {name for name, _ in events})
