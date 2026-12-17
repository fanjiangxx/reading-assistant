"""Real SDK and Tutor graph with text and tool deltas sharing a frame."""

import json
from hashlib import sha256

import pytest
from langchain_core.messages import AIMessageChunk

import tutor_agent
from answer_contract import OUTPUT_LIMIT_NOTICE
from routers import chat
from tests import test_output_limit as scenario
from tests.test_output_limit import (
    ANSWER,
    SEARCH,
    ask,
    check_usage,
    history,
    receipt,
    text_stream,
    tool_stream,
)
from tests.test_sdk_stream import frame
from tutor_budget import TutorOutputLimit

lab = scenario.lab


def proposal(text, *, split=0, reason="length"):
    role, tool, finish, usage = tool_stream(reason=reason)
    frames = [role]
    if split:
        frames.append(frame({"content": text[:split]}))
    if text[split:]:
        tool["choices"][0]["delta"]["content"] = text[split:]
    return [*frames, tool, finish, usage]


def tokens(events):
    return "".join(value for kind, value in events if kind == "token")


@pytest.mark.parametrize("split", [len(ANSWER), 0, 4], ids=["separate", "together", "suffix"])
def test_mixed_limit_keeps_the_entire_prefix_once(lab, monkeypatch, split):
    failures = []

    def observe(*args, **kwargs):
        try:
            yield from tutor_agent.stream_tutor(*args, **kwargs)
        except TutorOutputLimit as exc:
            failures.append(exc)
            raise

    monkeypatch.setattr(chat, "stream_tutor", observe)
    frames = proposal(ANSWER, split=split)
    lab.plan = [frames]
    events = ask(lab, "/tutor")
    failure, = failures
    assert failure.partial == ANSWER
    assert failure.calls.model_calls == 1
    assert failure.calls.requests == [SEARCH]
    assert failure.calls.executions == failure.calls.results == lab.actions == []
    check_usage(lab, 1)
    assert lab.wires[0].read == len(frames)
    assert lab.records == ["error"]
    assert [data for kind, data in events if kind == "done"] == ["error"]
    assert not any(kind in {"replace", "step", "notes"} for kind, _ in events)
    status = receipt(lab)
    assert status.json()["status"] == "error"
    assert "X-Answer-SHA256" not in status.headers
    _, assistant = history(lab)
    assert assistant["meta"]["interrupted"] is True
    assert assistant["meta"]["finish_reason"] == "length"
    visible = tokens(events)
    stored = assistant["content"]
    assert visible.count(OUTPUT_LIMIT_NOTICE) == stored.count(OUTPUT_LIMIT_NOTICE) == 1
    assert stored == visible == ANSWER + "\n\n" + OUTPUT_LIMIT_NOTICE


def test_mixed_search_then_stop_keeps_sources_and_final_answer(lab):
    preface = "正在查阅。"
    first = proposal(preface, reason="tool_calls")
    first[1]["choices"][0]["delta"]["reasoning_content"] = "内部推理"
    lab.plan = [first, text_stream(ANSWER, "stop")]
    events = ask(lab, "/tutor")
    assert lab.actions == [SEARCH]
    assert "S_001" in lab.bodies[-1]["messages"][-1]["content"]
    assert [json.loads(value)["type"] for kind, value in events if kind == "step"] == [
        "tool_call", "tool_result",
    ]
    assert tokens(events) == preface + ANSWER
    assert [value for kind, value in events if kind == "replace"] == [ANSWER]
    assert events[-1] == ("done", "ok")
    _, saved = history(lab)
    assert saved["content"] == ANSWER
    sources = [json.loads(data) for kind, data in events if kind == "sources"]
    assert sources[-1] == saved["hits"]
    assert sources[-1][0]["id"] == "S_001"
    assert receipt(lab).headers["X-Answer-SHA256"] == sha256(ANSWER.encode()).hexdigest()
    assert lab.records == ["ok"]
    check_usage(lab, 2)


def test_mixed_limit_does_not_replay_history_or_collapse_repeated_text(lab):
    prior = "上轮回答。"
    repeated = "再核对。"
    current = repeated * 2 + ANSWER
    turn = proposal(current, split=len(repeated))
    delta = turn[2]["choices"][0]["delta"]
    delta["reasoning_content"] = "内部推理"
    delta["tool_calls"][0]["function"]["arguments"] = json.dumps({"query": "仅供工具"})
    lab.plan = [text_stream(prior, "stop"), turn]
    assert ask(lab, "/tutor")[-1] == ("done", "ok")
    events = ask(lab, "/tutor", rid="next", problem="请再核对")
    assert any(m.get("content") == prior for m in lab.bodies[-1]["messages"])
    assert all("内部推理" not in data and "仅供工具" not in data for _, data in events)
    assert tokens(events) == current + "\n\n" + OUTPUT_LIMIT_NOTICE
    assert events[-1] == ("done", "error")
    assert not lab.actions
    _, previous, _, latest = history(lab)
    assert previous["content"] == prior
    assert latest["content"] == tokens(events)
    assert latest["meta"]["interrupted"] is True
    assert latest["meta"]["finish_reason"] == "length"
    assert lab.records == ["ok", "error"]
    check_usage(lab, 2)


def test_only_visible_text_blocks_enter_the_answer():
    chunk = AIMessageChunk(content=[
        "正文",
        {"type": "reasoning", "text": "内部推理"},
        {"type": "tool_call_chunk", "text": "工具参数"},
        {"type": "text", "text": "片段"},
    ])
    assert tutor_agent._message_text(chunk.content) == chunk.text == "正文片段"
