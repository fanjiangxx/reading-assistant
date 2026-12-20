"""Only a confirmed publication counts. Exercise the graph, stream and history together."""

import json
from unittest.mock import patch

import pytest
from langchain_core.messages import ToolMessage

import notes_store as store
import stream_lifecycle as life
import tutor_agent as tutor
from tests import test_late_session as tx
from tests import test_round_identity as rounds
from tests.test_notes_feedback import directory as directory
from tests.test_notes_feedback import interrupt
from tests.test_tutor_calls import WRITE, LocalModel
from tutor_budget import TutorFailure

medium = tx.medium
QUESTION = "请保存笔记"


class Recorder(LocalModel):
    other: str = ""
    replies: list[tuple] = []

    def _generate(self, messages, **kwargs):
        self.replies.extend(
            (m.tool_call_id, m.content) for m in messages if isinstance(m, ToolMessage)
        )
        result = super()._generate(messages, **kwargs)
        if self.other and self.calls == 1:
            result.generations[0].message.tool_calls[-1]["args"][self.other] += "另"
        return result


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.setattr(tutor, "load_chunks", list)
    monkeypatch.setattr(tutor, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor, "ensure_bm25", lambda _: None)

    def serve(plan, other=""):
        model = Recorder(plan=plan, other=other)
        monkeypatch.setattr(tutor, "_llm", lambda: model)
        return model

    return serve


@pytest.mark.parametrize("other", ["", "title", "body"])
def test_one_operation_keeps_both_call_ids(directory, graph, other):
    model = graph([[WRITE, WRITE]], other)
    result = tutor.run_tutor(QUESTION)
    count = 2 if other else 1
    assert len(list(directory.glob("*.md"))) == len(result.notes_saved) == count
    assert model.calls == result.calls.model_calls == 2
    assert result.calls.requests == [WRITE, WRITE]
    assert result.calls.executions == result.calls.results == [WRITE] * count
    assert sorted(key for key, _ in model.replies) == ["1-0", "1-1"]
    assert len({text for _, text in model.replies}) == count
    for key, text in model.replies:
        suffix = "另" if other and key == "1-1" else ""
        note, = [row for row in result.notes_saved if row["id"] in text]
        assert note["title"] == "要点" + (suffix if other == "title" else "")
        assert store.get_note(note["id"])["body"] == "内容" + (suffix if other == "body" else "")
    assert sum(s["type"] == "tool_result" for s in result.steps) == count


def test_new_operation_is_independent(directory, graph):
    for i in (1, 2):
        model = graph([[WRITE], [WRITE]])
        result = tutor.run_tutor(QUESTION)
        assert model.calls == 3
        assert len(result.notes_saved) == 2
        assert len(list(directory.glob("*.md"))) == i * 2


@pytest.mark.parametrize("fault", ["before", "after"])
def test_loss_stops_graph_once(directory, graph, monkeypatch, fault):
    attempts = interrupt(directory, monkeypatch, fault)
    model = graph([[WRITE, WRITE], [WRITE]])
    with pytest.raises(TutorFailure) as error:
        tutor.run_tutor(QUESTION)
    assert len(attempts) == model.calls == 1
    assert error.value.calls.requests == [WRITE, WRITE]
    assert error.value.calls.executions == [WRITE]
    assert error.value.calls.results == []
    assert error.value.note_status == "unconfirmed"
    assert "重试" not in str(error.value)
    assert len(list(directory.glob("*.md"))) == int(fault == "after")


@pytest.mark.parametrize("fault", ["before", "after", "collision", "ok", "general"])
@pytest.mark.parametrize("copies", [1, 2])
def test_receipt(medium, directory, graph, monkeypatch, fault, copies):
    medium.seed(tx.SID)
    generic, ok = fault == "general", fault == "ok"
    model = graph([["fail"]] if generic else [[WRITE] * copies])
    attempts = interrupt(directory, monkeypatch, fault)
    outcomes = []
    monkeypatch.setattr(life.metrics, "record_request", lambda **kw: outcomes.append(kw["outcome"]))
    with patch.object(tutor, "persist_note", wraps=store.save_note) as writes:
        response = tx.ask(medium, "/tutor", text=QUESTION)
    rows = rounds.history(medium)
    seed, question, answer = rows
    assert (seed['role'], seed['content']) == ("user", "初题")
    key = rounds.reconcile(response, question, answer)
    assert key
    assert question["content"] == QUESTION
    events = list(rounds.proof.events(response))
    done = [v for k, v in events if k == "done"]
    assert done == outcomes == (["ok"] if ok else ["error"])
    assert model.calls == 1 + int(ok)
    assert model.requests == ([] if generic else [WRITE] * copies)
    files = list((directory / "reader-7").glob("*.md"))
    print("CASE", fault, copies, "writes", writes.call_count, "disk", len(files),
          "model", model.calls, "done", done, "qid", key)
    if copies == 1:
        print("WIRE", fault, json.dumps([response.text, rows], ensure_ascii=False))
    assert writes.call_count == int(not generic)
    assert len(attempts) == {"before": 1, "after": 1, "collision": 8}.get(fault, 0)
    assert len(files) == int(ok or fault == "after")
    if files:
        assert store.get_note(files[0].stem, owner_id=7)["body"] == "内容"
    assert "DO-NOT-SHOW" not in response.text + str(rows)
    assert str(directory) not in response.text + str(rows)
    meta = answer["meta"]
    assert "actions_v1" not in meta
    assert sum(k == "notes" for k, _ in events) == int(ok)
    steps = [json.loads(v) for k, v in events if k == "step"]
    assert sum(s["type"] == "tool_result" for s in steps) == int(ok)
    assert all(not s["args"] for s in steps)
    states = [json.loads(v) for k, v in events if k == "note_result"]
    if ok:
        assert not states
        assert len(rounds.payload(response, "notes")) == 1
        return
    assert meta["interrupted"] is True
    assert "已保存" not in response.text + answer["content"]
    if generic:
        assert not states
        assert "重试" in response.text
        assert "重试" in answer["content"]
        return
    status = "failed" if fault == "collision" else "unconfirmed"
    assert states == [{"status": status}]
    assert meta["note_status"] == status
    assert answer["content"] == "".join(v for k, v in events if k == "token")
    if status == "unconfirmed":
        assert "先查看笔记" in answer["content"]
        assert "重试" not in response.text + answer["content"]


@pytest.mark.parametrize("loss", ["before", "after"])
def test_history_failure_cannot_hide_a_lost_note_receipt(medium, directory, graph, monkeypatch, loss):
    medium.seed(tx.SID)
    model = graph([[WRITE]])
    publish = store._publish

    def lose_ack(tmp, target):
        publish(tmp, target)
        medium.lose = loss
        raise OSError("DO-NOT-SHOW")

    monkeypatch.setattr(store, "_publish", lose_ack)
    response = tx.ask(medium, "/tutor", text=QUESTION)
    assert model.calls == 1
    assert len(list((directory / "reader-7").glob("*.md"))) == 1
    assert len(medium.rows(tx.SID)) == (3 if loss == "after" else 2)
    assert rounds.payload(response, "session_error")["status"] == "unconfirmed"
    assert "DO-NOT-SHOW" not in response.text
    assert "重试" not in response.text
    assert "先查看笔记" in response.text
    assert rounds.payload(response, "note_result") == {"status": "unconfirmed"}
    assert response.text.count("event: done\n") == 1


def test_model_error_after_publication_is_not_a_safe_retry(medium, directory, graph):
    medium.seed(tx.SID)
    model = graph([[WRITE], ["fail"]])
    response = tx.ask(medium, "/tutor", text=QUESTION)
    assert model.calls == 2
    assert len(list((directory / "reader-7").glob("*.md"))) == 1
    msg = rounds.history(medium)[-1]
    assert "先查看笔记" in msg["content"]
    assert "重试" not in response.text + msg["content"]
    assert rounds.payload(response, "note_result") == {"status": "incomplete"}
    assert msg["meta"]["note_status"] == "incomplete"
    assert "event: notes\n" not in response.text
    assert response.text.endswith("event: done\ndata: error\n\n")
