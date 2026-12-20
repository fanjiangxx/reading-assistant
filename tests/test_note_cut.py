"""A note receipt and the end of a model reply are independent."""

import json
from itertools import count
from unittest.mock import patch

import pytest

import notes_store as store
import tutor_agent as tutor
from tests import test_late_session as tx
from tests import test_output_limit as sdk
from tests import test_round_identity as rounds
from tests.test_note_outcome import QUESTION, Recorder
from tests.test_notes_feedback import directory as directory
from tests.test_tutor_calls import WRITE

medium = tx.medium
lab = sdk.lab


class LimitModel(Recorder):
    def _generate(self, messages, **kwargs):
        result = super()._generate(messages, **kwargs)
        if self.calls == 2:
            result.generations[0].message.response_metadata["finish_reason"] = "length"
        return result


@pytest.mark.parametrize("loss", ["", "before", "after"])
def test_saved_and_cut(medium, directory, monkeypatch, loss):
    medium.seed(tx.SID)
    model = LimitModel(plan=[[WRITE]])
    monkeypatch.setattr(tutor, "_llm", lambda: model)
    monkeypatch.setattr(tutor, "load_chunks", list)
    monkeypatch.setattr(tutor, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor, "ensure_bm25", lambda _: None)

    def publish(*args, **kwargs):
        note = store.save_note(*args, **kwargs)
        medium.lose = loss
        return note

    with patch.object(tutor, "persist_note", side_effect=publish) as writes:
        response = tx.ask(medium, "/tutor", text=QUESTION)
    rows = rounds.history(medium)
    print("CAPTURE", loss or "saved", json.dumps([response.text, rows], ensure_ascii=False))
    assert model.calls == 2
    assert writes.call_count == len(list((directory / "reader-7").glob("*.md"))) == 1
    events = list(rounds.proof.events(response))
    assert [v for k, v in events if k == "done"] == ["error"]
    assert len(rows) == (2 if loss == "before" else 3)
    assert "event: notes\n" not in response.text
    assert rounds.payload(response, "note_result") == {"status": "saved"}
    body = "".join(
        "\n".join(line.removeprefix("data: ") for line in frame.splitlines()[1:])
        for frame in response.text.split("\n\n") if frame.startswith("event: token\n")
    )
    assert body.startswith("已回答")
    assert body.count("输出上限") == body.count("笔记已保存") == 1
    assert "先查看笔记" in body
    assert "不完整" in body
    assert "重试" not in body
    if loss:
        assert rounds.payload(response, "session_error")["status"] == "unconfirmed"
        assert "event: receipt" not in response.text
    else:
        assert rounds.reconcile(response, *rows[-2:])
    if loss != "before":
        meta = rows[-1]["meta"]
        assert rows[-1]["content"] == body
        assert meta["note_status"] == "saved"
        assert meta["finish_reason"] == "length"
        assert meta["interrupted"] is True


@pytest.mark.parametrize("text", ["", "一半"])
def test_saved_limit_sdk_without_question_number(lab, directory, text):
    lab.plan = [sdk.tool_stream(WRITE), sdk.text_stream(text, "length")]
    with patch.object(tutor, "persist_note", wraps=store.save_note) as writes:
        events = sdk.ask(lab, "/tutor", problem=QUESTION)
    sdk.check_usage(lab, 2)
    assert writes.call_count == len(list((directory / "reader-7").glob("*.md"))) == 1
    assert events[-1] == ("done", "error")
    assert [json.loads(v) for k, v in events if k == "note_result"] == [{"status": "saved"}]
    answer = sdk.history(lab)[-1]
    live = "".join(v for k, v in events if k == "token")
    assert answer["meta"]["finish_reason"] == "length"
    assert answer["meta"]["interrupted"] is True
    assert live.startswith(text)
    assert live == answer["content"]
    assert "笔记已保存" in live
    assert "输出上限" in live
    assert "重试" not in live


def batch(inputs, ids):
    calls = [
        dict(index=i, id=key, type="function", function=dict(name=WRITE, arguments=json.dumps(args)))
        for i, (key, args) in enumerate(zip(ids, inputs, strict=True))
    ]
    return [sdk.frame({"role": "assistant"}), sdk.frame({"tool_calls": calls}),
            sdk.frame({}, "tool_calls"), sdk.USAGE]


CASES = {
    "exact": ({}, {}),
    "extra": ({"unused": "same"}, {"unused": "same"}),
    "mixed": ({}, {"x": {"raw": ["ignored"]}}),
    "unequal": ({"unused": 0}, {"unused": 1}),
    "spaces": ({"title": " 要点 "}, {"body": " 内容\n"}),
    "default": ({"title": ""}, {"title": "未命名笔记"}),
    "body": ({"x": 1}, {"body": "内容乙", "x": 1}),
    "title": ({"title": "甲"}, {"title": "乙"}),
}


@pytest.mark.parametrize("variant", CASES)
@pytest.mark.parametrize("repeat_id", [False, True])
@pytest.mark.parametrize("lose_first", [False, True])
def test_tool_batch(lab, directory, monkeypatch, variant, repeat_id, lose_first):
    first, second = CASES[variant]
    inputs = [{"title": "要点", "body": "内容", **first}, {"body": "内容", "title": "要点", **second}]
    keys = ["first", "first" if repeat_id else "second"]
    expected = [(a["title"].strip() or "未命名笔记", a["body"].strip()) for a in inputs]
    raw = store._publish
    serial = count()
    dropped = []

    def publish(tmp, path):
        index = next(serial)
        raw(tmp, path)
        if lose_first and index == 0:
            dropped.append(path.stem)
            raise OSError("NOT-PUBLIC")

    monkeypatch.setattr(store, "_publish", publish)
    lab.plan = [batch(inputs, keys), sdk.text_stream("完成", "stop")]
    with patch.object(tutor, "persist_note", wraps=store.save_note) as writes:
        events = sdk.ask(lab, "/tutor", problem=QUESTION)
    notes = {p.stem: store.get_note(p.stem, owner_id=7) for p in (directory / "reader-7").glob("*.md")}
    messages = [m for b in lab.bodies[1:] for m in b["messages"] if m["role"] == "tool"]
    print("BATCH", variant, repeat_id, lose_first, writes.call_count, len(notes), len(lab.bodies),
          [m["tool_call_id"] for m in messages])
    assert writes.call_count == len(notes) == len(set(expected))
    assert {(n["title"], n["body"]) for n in notes.values()} == set(expected)
    assert len(dropped) == int(lose_first)
    assert all(key in notes for key in dropped)
    sdk.check_usage(lab, 1 if lose_first else 2)
    if lose_first:
        assert events[-1] == ("done", "error")
        assert [json.loads(v) for k, v in events if k == "note_result"] == [{"status": "unconfirmed"}]
        assert not messages
        assert not any(k == "notes" for k, _ in events)
        assert "先查看笔记" in sdk.history(lab)[-1]["content"]
        assert all(word not in str(events) for word in ("重试", "NOT-PUBLIC"))
    else:
        assert events[-1] == ("done", "ok")
        assert [m["tool_call_id"] for m in messages] == keys
        for reply, target in zip(messages, expected, strict=True):
            note, = [n for key, n in notes.items() if key in reply["content"]]
            assert (note["title"], note["body"]) == target
        sent, = [json.loads(v) for k, v in events if k == "notes"]
        assert sorted(n["id"] for n in sent) == sorted(notes)
