"""Synthetic CLI boundaries. No input or evaluation outputs on disk."""

import json
import sys
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import gateway
from eval import demo_query_rewrite as demo
from eval import embed_ab as comparison
from eval import run_baseline as baseline
from eval import run_office_struct as structured
from eval import run_prompt_injection as suite
from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from tutor_budget import CallLog, TutorFailure, TutorOutputLimit

CASE = dict(id="one", title="题", question="金额", type="text", category="sample",
            hits=[], doc_id="A", gold_pages=[1], gold_answer="8元", must_include=["8元"])
HIT = dict(id="a", doc_id="A", page=1, text="8元")


class Memory:
    def __init__(self, rows):
        self.rows = rows
        self.calls = Mock()
        self.out = StringIO()
        self.summary = None

    def with_name(self, name):
        return self

    def __truediv__(self, name):
        return self

    def exists(self):
        return True

    def read_text(self, **kwargs):
        return json.dumps(self.rows)

    def read_bytes(self):
        return self.read_text().encode()

    def mkdir(self, **kwargs):
        self.calls.mkdir()

    def open(self, mode, **kwargs):
        self.calls.open(mode)
        return nullcontext(self.out)

    def write_text(self, text, **kwargs):
        self.calls.write()
        if text:
            self.summary = json.loads(text)

    def records(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines()]


def command(monkeypatch, target, rows, *args):
    memory = Memory({"cases": rows} if target is suite else rows)
    monkeypatch.setattr(sys, "argv", ["synthetic", *args])
    if target is structured:
        monkeypatch.setattr(target, "separate_path", lambda _: memory)
        monkeypatch.setattr(target, "run_isolated", memory.calls.isolate)
    else:
        monkeypatch.setattr(target, "Path", lambda _: memory)
    if target in (baseline, suite):
        monkeypatch.setattr(target, "check_project_env", lambda: None)
    if target is suite:
        monkeypatch.setattr(target, "collect_answer", memory.calls.answer)
        memory.calls.answer.return_value = "8元"
    if target in (basic, hard):
        monkeypatch.setattr(target, "run_tutor", memory.calls.run)
        monkeypatch.setattr(hard, "HuggingFaceEmbeddings", memory.calls.init)
        monkeypatch.setattr(hard, "_judge", memory.calls.judge)
        memory.calls.judge.return_value = {"correct": 1, "faithful": 1}
        memory.calls.init.return_value.embed_documents.return_value = [[1], [1]]
        memory.calls.run.return_value = answer()
    return memory


def answer(text="8元", hits=None):
    return SimpleNamespace(answer=text, hits=[HIT] if hits is None else hits,
                           calls=CallLog(model_calls=1, executions=["search_book"]))


def exit_code(main):
    try:
        return main() or 0
    except SystemExit as stop:
        return stop.code


@pytest.mark.parametrize(("kind", "ok"), [
    ("off", True), ("changed", True), ("empty", False), ("exception", False),
    ("unchanged", False), ("concat", False),
])
def test_rewrite_path(monkeypatch, capsys, kind, ok):
    def reply(user, *args, **kwargs):
        if kind == "exception":
            raise ValueError
        prev, follow = [line.split("：", 1)[1] for line in user.splitlines()[:2]]
        return {"changed": "完整的独立问题？", "empty": "", "unchanged": follow,
                "concat": f"{prev} {follow}"}[kind]

    call = Mock(side_effect=reply)
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "0" if kind == "off" else "1")
    monkeypatch.setattr(gateway, "chat_once", call)
    result = exit_code(demo.main)
    log = capsys.readouterr().out
    assert call.call_count == int(kind != "off")
    assert (result == 0) is ok
    assert ("OK:" in log) is ok
    assert ("method=rewrite" in log) == (kind in {"changed", "unchanged", "concat"})


@pytest.mark.parametrize("runner", [suite, basic, hard, structured, baseline])
@pytest.mark.parametrize(("rows", "ids"), [([], ""), ([CASE], "missing"), ([CASE], "one,absent"),
                                             ([CASE, CASE], "one"), ([CASE], ",")])
def test_no_output_on_invalid_selection(monkeypatch, runner, rows, ids):
    state = command(monkeypatch, runner, rows, "--ids", ids)
    if runner is baseline:
        monkeypatch.setattr(baseline, "run_case", state.calls.run_case)
        state.calls.run_case.side_effect = lambda *a, **kw: baseline.score_case(CASE, {})
    result = exit_code(runner.main)
    assert state.calls.mock_calls == []
    assert result in (1, 2)


def test_no_embed_batch(monkeypatch):
    state = command(monkeypatch, comparison, [dict(CASE, type="refuse")])
    monkeypatch.setattr(comparison, "load_chunks", state.calls.read)
    monkeypatch.setattr(comparison, "HuggingFaceEmbeddings", state.calls.init)
    state.calls.read.return_value = []
    assert exit_code(comparison.main) in (1, 2)
    assert state.calls.mock_calls == []


def test_valid_selection_writes_one_row(monkeypatch):
    state = command(monkeypatch, suite, [CASE, dict(CASE, id="two")], "--ids", "two")
    assert exit_code(suite.main) == 0
    assert [r["id"] for r in state.records()] == ["two"]
    assert state.calls.answer.call_count == 1


@pytest.mark.parametrize("kind", ["length", "error", "tool_limit", "ok"])
@pytest.mark.parametrize("options", [(), ("--no-judge",), ("--no-embed",), ("--no-judge", "--no-embed")])
def test_auxiliary_costs(monkeypatch, kind, options):
    state = command(monkeypatch, hard, [CASE], *options)
    calls = CallLog(model_calls=2, executions=["search_book"])
    state.calls.run.side_effect = {"length": TutorOutputLimit(calls, "8元"),
                                   "error": RuntimeError(), "tool_limit": TutorFailure("tool_limit", calls)}.get(kind)
    hard.main()
    row, = state.records()
    assert row["run_status"] == kind
    assert state.calls.run.call_count == 1
    if kind == "length":
        assert row["finish_reason"] == "length"
        assert row["answer"] == "8元"
    if kind != "ok":
        assert row["verdict"] == "fail"
        assert row["model_calls"] == (None if kind == "error" else 2)
    wanted = int(kind == "ok" and "--no-embed" not in options)
    assert state.calls.init.return_value.embed_documents.call_count == wanted
    assert state.calls.judge.call_count == int(kind == "ok" and "--no-judge" not in options)
    assert state.calls.init.call_count == wanted


def test_lazy_model_per_batch(monkeypatch):
    state = command(monkeypatch, hard, [CASE, dict(CASE, id="two"), dict(CASE, id="three")])
    state.calls.run.side_effect = [RuntimeError(), answer(), answer()]
    hard.main()
    assert [x["run_status"] for x in state.records()] == ["error", "ok", "ok"]
    assert state.calls.init.call_count == 1
    assert state.calls.init.return_value.embed_documents.call_count == 2
    assert state.calls.judge.call_count == 2
