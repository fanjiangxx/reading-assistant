"""Real tutor graph and SDK decoder, with a synthetic in-memory HTTP transport."""

import json
from types import SimpleNamespace as NS

import httpx
import pytest
from langchain_core.messages import AIMessageChunk

import metrics
import tutor_agent
from tests import test_answer_evidence as graph
from tests import test_output_limit as wire

lab = graph.lab
desk = graph.desk
FULL = wire.USAGE["usage"]
INPUT = {"prompt_tokens": 7}
OUTPUT = {"completion_tokens": 12}
ZERO = dict(prompt_tokens=7, completion_tokens=0, total_tokens=7)
RECORD = metrics.record_llm_call
REQUEST = metrics.record_request


@pytest.fixture
def ledger(desk, monkeypatch):
    metrics.reset()
    monkeypatch.setattr(metrics, "record_llm_call", RECORD)
    monkeypatch.setattr(metrics, "record_request", REQUEST)
    monkeypatch.setenv("FINRAG_PRICE_INPUT_PER_M", "50")
    monkeypatch.setenv("FINRAG_PRICE_OUTPUT_PER_M", "70")
    yield desk
    metrics.reset()


def ask(desk, frames):
    desk.plan.append(frames)
    response = desk.client.get("/tutor", params=dict(problem=wire.QUESTION, doc_id="A", doc_ids="A,B",
                                                      session_id=desk.sid, rid="ledger"))
    assert graph.events(response)[-1] == ("done", "ok")
    stats = desk.client.get("/stats").json()
    assert stats == metrics.snapshot()
    assert stats["requests"]["count"] == 1
    assert stats["llm"]["calls"] == len(desk.bodies)
    assert stats["llm"]["stages"] == {"tutor": len(desk.bodies)}
    assert graph.ANSWER not in json.dumps(stats, ensure_ascii=False)
    return stats["llm"]


def stream(*reports):
    return wire.text_stream(graph.ANSWER, "stop")[:-1] + [dict(wire.USAGE, usage=u) for u in reports]


@pytest.mark.parametrize(("reports", "expected"), [
    ([], None), ([INPUT], None), ([OUTPUT], None), ([{"total_tokens": 7}], None),
    ([dict(prompt_tokens=0, completion_tokens=0, total_tokens=0)], (0, 0)),
    ([ZERO], (7, 0)), ([FULL], (7, 1024)), ([FULL, FULL], (7, 1024)),
    ([INPUT, FULL], (7, 1024)), ([OUTPUT, INPUT], None), ([FULL, OUTPUT], (7, 1024)),
    ([ZERO, FULL], None), ([dict(FULL, total_tokens=19)], None),
    ([dict(prompt_tokens=0, completion_tokens=5)], (0, 5)),
])
def test_tutor_wire_reports(ledger, reports, expected):
    item = ask(ledger, stream(*reports))
    assert len(ledger.bodies) == 1
    assert item["usage_missing"] == int(expected is None)
    assert item["usage_reported"] == int(expected is not None)
    assert (item["cost_usd"] is None) == (expected is None)
    assert (item["input_tokens"], item["output_tokens"]) == (expected or (0, 0))


def test_ambiguous_non_terminal_usage_is_not_a_whole_report(ledger):
    chunks = stream()
    chunks[1]["usage"] = FULL
    chunks[2]["usage"] = FULL
    assert ask(ledger, chunks)["usage_missing"] == 1


def test_foreign_completion_cannot_supply_a_report(ledger):
    frames = stream(FULL)
    frames[-1]["id"] = "unrelated-completion"
    stats = ask(ledger, frames)
    assert stats["usage_missing"] == 1
    assert "unrelated-completion" not in str(metrics.snapshot())


@pytest.mark.parametrize("first", [INPUT, FULL, None])
def test_three_step_tool_round_independent_reports(ledger, monkeypatch, first):
    ledger.chunks.append(dict(id="B_002", doc_id="B", page=4, text="其他章节"))
    text = ledger.chunks[0]["text"]
    opened = []

    def locate(doc_id, cid):
        opened.append((doc_id, cid))
        return dict(start=0, end=len(text))

    monkeypatch.setattr(tutor_agent, "book_locate", locate)
    monkeypatch.setattr(tutor_agent, "book_text", lambda *_: {"text": text})
    monkeypatch.setitem(wire.ARGS, "open_passage", {"chunk_id": "A_001"})
    search = wire.tool_stream()[:-1]
    if first:
        search.append(dict(wire.USAGE, usage=first))
    ledger.plan.extend([search, wire.tool_stream("open_passage")])
    item = ask(ledger, stream(FULL))
    assert ledger.actions == [wire.SEARCH]
    assert opened == [("A", "A_001")]
    assert len(ledger.bodies) == 3
    assert sum(msg["role"] == "tool" for msg in ledger.bodies[-1]["messages"]) == 2
    count = 3 if first == FULL else 2
    assert item["usage_reported"] == count
    assert item["usage_missing"] == 3 - count
    assert (item["input_tokens"], item["output_tokens"]) == (7 * count, 1024 * count)
    assert (item["cost_usd"] is None) == (count < 3)


def test_native_langchain_incremental_usage_is_additive_and_late_end_ignored():
    metrics.reset()
    callback, = metrics.usage_callback()
    callback.on_chat_model_start({}, [], run_id="first")
    callback.on_chat_model_start({}, [], run_id="next")
    piece = AIMessageChunk(content="", usage_metadata=dict(input_tokens=2, output_tokens=3, total_tokens=5))
    result = NS(generations=[[NS(message=piece + piece)]])
    callback.on_llm_end(result, run_id="next")
    callback.on_llm_error(GeneratorExit(), run_id="first")
    callback.on_llm_end(result, run_id="first")
    callback.on_llm_end(result, run_id="next")
    stats = metrics.snapshot()["llm"]
    assert stats["calls"] == 2
    assert stats["usage_missing"] == 1
    assert stats["total_tokens"] == 10
    assert stats["cost_usd"] is None
    metrics.reset()


def test_sdk_retry_before_first_frame_is_still_one_tutor_run(ledger, monkeypatch):
    send = httpx.Client.send
    attempts = []

    def retry(client, request, **kwargs):
        if not kwargs.get("stream"):
            return send(client, request, **kwargs)
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("synthetic")
        return send(client, request, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", retry)
    stats = ask(ledger, stream(FULL))
    assert len(attempts) == 2
    assert stats["calls"] == stats["usage_reported"] == 1
    assert stats["total_tokens"] == 1031


def test_guarded_transport_failure_has_no_success_or_implicit_retry(ledger, monkeypatch):
    attempts = []

    def fail(transport, request):
        attempts.append(1)
        raise httpx.ReadTimeout("synthetic")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fail)
    response = graph.first(ledger, route="/tutor")
    assert graph.events(response)[-1] == ("done", "error")
    assert len(attempts) == 1
    item = metrics.snapshot()["llm"]
    assert item["usage_missing"] == item["calls"] == 1
    assert item["outcomes"] == {"error": 1}
    assert item["cost_usd"] is None


def test_unidentified_stream_cannot_claim_usage(ledger):
    frames = stream(FULL)
    for frame in frames:
        frame["id"] = "  "
    assert ask(ledger, frames)["usage_missing"] == 1


def test_incomplete_raw_report_cannot_be_filled_from_normalized_metadata():
    synthesized = AIMessageChunk(content="", usage_metadata=dict(input_tokens=7, output_tokens=0, total_tokens=7))
    result = NS(llm_output={"token_usage": INPUT}, generations=[[NS(message=synthesized)]])
    usage, _ = metrics.usage_from_langchain(result)
    assert usage is None


def test_late_terminal_frame_never_moves_to_another_model_run(ledger):
    callback, = metrics.usage_callback()
    model = tutor_agent._llm()
    try:
        frame = model._convert_chunk_to_generation_chunk(dict(wire.USAGE, id="private-id"), AIMessageChunk, {})
        assert "private-id" not in frame.model_dump_json()
        callback.on_chat_model_start({}, [], run_id="old")
        callback.on_llm_error(GeneratorExit(), run_id="old")
        callback.on_chat_model_start({}, [], run_id="new")
        callback.on_llm_new_token("", run_id="old", chunk=frame)
        callback.on_llm_end(NS(), run_id="new")
        assert metrics.snapshot()["llm"]["usage_missing"] == 2
        assert not ledger.bodies
    finally:
        model.root_client.close()
