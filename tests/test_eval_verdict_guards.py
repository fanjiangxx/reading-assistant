"""Exercise only synthetic cases and in-memory reports."""

import json
from contextlib import nullcontext
from io import StringIO
from pathlib import PurePath
from unittest.mock import Mock

import pytest

import pipeline
import store
from eval import calibrate_t4 as matrix
from eval import embed_ab as comparison
from eval import run_office_struct as structured
from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from tests.test_eval_entry_guards import CASE, HIT, Memory, answer, command, exit_code

AMOUNT = dict(CASE, type="numeric", gold_answer="42元")


def assess(monkeypatch, runner, case, response, judge=None):
    state = command(monkeypatch, runner, [case])
    state.calls.run.return_value = response
    if judge is not None:
        state.calls.judge.return_value = judge
    runner.main()
    row, = state.records()
    return row


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize(("doc", "page", "matched"), [("A", 1, True), ("B", 1, False), ("A", 2, False)])
def test_position_and_support_are_separate(monkeypatch, runner, doc, page, matched):
    row = assess(monkeypatch, runner, CASE, answer(hits=[dict(HIT, doc_id=doc, page=page, text="无关")]))
    assert row["evidence_ok"] is matched
    assert row["location_status"] == ("matched" if matched else "miss")
    assert row["support_status"] == ("unmeasured" if runner is basic else "judge_positive")


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize("scenario", ["empty", "absent", "no_target", "page_exemption", "refusal"])
def test_missing_is_not_an_exemption(monkeypatch, runner, scenario):
    case = CASE.copy()
    text = "8元"
    if scenario == "empty":
        text = "   "
    elif scenario == "absent":
        case.pop("gold_pages")
    elif scenario == "no_target":
        case.pop("gold_answer")
        case.pop("must_include")
    elif scenario == "page_exemption":
        case["gold_pages"] = []
    else:
        case = dict(case, type="refuse")
        case.pop("gold_pages")
        text = "无法确认"
    row = assess(monkeypatch, runner, case, answer(text))
    assert row["run_status"] == "ok"
    exempt = scenario in ("page_exemption", "refusal")
    passed = row["strict_ok"] if runner is basic else row["verdict"] == "pass"
    assert passed is exempt
    if exempt:
        assert row["location_status"] == "exempt"
    if scenario == "absent":
        assert row["location_status"] == "unmeasured"


@pytest.mark.parametrize(("requirements", "expected"), [
    ({}, False), ({"must_include": [""]}, False), ({"must_include_any": [[" "]]}, False),
    ({"must_include_any": [["八元", "8元"]]}, True), ({"must_include": ["8元"]}, True),
])
def test_basic_requires_an_actual_condition(requirements, expected):
    assert basic.answer_ok(dict(type="text", **requirements), "8元") is expected


@pytest.mark.parametrize(("gold", "actual", "expected"), [
    ("42元", "42件", False), ("42元", "42万元", False),
    ("42元", "41.8元", True), ("42元", "42元 [x p.7]", True),
    ("42元/17件", "42元/99件", False), ("42元/17件", "42元/17件", True),
    ("42元", "91元", False), ("42元", "0.0042万元", True),
    ("42元", "并非42元", None), ("42元", "42元或91元", None),
    ("42", "42", True), ("42", "0 [x p.42]", False),
    ("42元", "42", None), ("金额不详", "42元", None),
])
def test_numeric_scope(gold, actual, expected):
    assert hard._numeric_match(gold, actual) is expected


@pytest.mark.parametrize(("gold", "text"), [
    ("42元/17件", "42元/99件"), ("42元", "42件"), ("42元", "42元"), ("42元", "并非42元"),
])
def test_partial_or_disputed_match_never_outvotes_negative(monkeypatch, gold, text):
    row = assess(monkeypatch, hard, dict(AMOUNT, gold_answer=gold), answer(text),
                 {"correct": 0, "faithful": 0, "verdict": "fail"})
    assert row["gate_ok"]
    assert row["verdict"] in {"fail", "review"}
    assert row["support_status"] == "judge_negative"


@pytest.mark.parametrize("text", ["42", "并非42元", "42元或91元"])
def test_unclear_numeric_needs_review(monkeypatch, text):
    row = assess(monkeypatch, hard, AMOUNT, answer(text))
    assert row["verdict"] == "review"


@pytest.mark.parametrize(("doc", "page", "body", "expected"), [
    ("A", 1, "42", True), ("B", 1, "42", False), ("A", 2, "42", False),
    ("A", 1, "不是42", False), ("A", 1, "91", False),
])
def test_structured_claim_with_citation(monkeypatch, doc, page, body, expected):
    state = Memory([])
    chunk = dict(HIT, doc_id=doc + ".docx", page=page, text="42")
    case = dict(AMOUNT, doc_id=CASE["doc_id"] + ".docx", gold_answer="42", source_page=1)
    out = StringIO()
    state.is_file = lambda: True
    state.open = lambda *a, **kw: nullcontext(out)
    monkeypatch.setattr(structured, "require_isolation", lambda: None)
    monkeypatch.setattr(structured, "results_dir", lambda: state)
    monkeypatch.setattr(store, "_CACHE_FILE", PurePath("run/cache/index"))
    monkeypatch.setattr(store, "_DATA_DIR", state)
    monkeypatch.setattr(store, "load_chunks", lambda: [dict(HIT, doc_id=case["doc_id"]), chunk])
    monkeypatch.setattr(pipeline, "run_once", lambda *a, **k: {"answer": f"{body} [a p.{page}]", "hits": [chunk]})
    result = structured._evaluate([case], False)
    row = json.loads(out.getvalue())
    assert (result == 0) is expected
    assert row["ok"] is expected
    assert row["location_ok"] is (doc == "A" and page == 1)
    assert row["support_status"] == "unmeasured"


@pytest.mark.parametrize(("doc", "page", "matched"), [("A", 1, True), ("A copy", 1, False), ("A", 2, False)])
def test_embedding_uses_exact_source(monkeypatch, capsys, doc, page, matched):
    command(monkeypatch, comparison, [CASE])
    monkeypatch.setattr(comparison, "load_chunks", lambda: [dict(HIT, doc_id=doc, page=page)])
    backend = Mock()
    backend.return_value.embed_documents.return_value = [[1]]
    backend.return_value.embed_query.return_value = [1]
    monkeypatch.setattr(comparison, "HuggingFaceEmbeddings", backend)
    comparison.main()
    log = capsys.readouterr().out
    assert log.count(" HIT rank=1") == (3 if matched else 0)
    assert backend.return_value.embed_query.call_count == 3


def summary(tag):
    return dict(tag=tag, batch="round", profile=tag, dataset_version="set", grading_version="rule",
                case_ids=["a", "b"], total=2, verdicts={"pass": 1, "review": 1, "fail": 0},
                results=[dict(id="a", verdict="pass", gate_ok=True), dict(id="b", verdict="review", gate_ok=True)])


def matrix_run(monkeypatch, other):
    groups = {"left": summary("left"), "right": other}
    target = Mock()
    command(monkeypatch, matrix, [], "--tags", "left,right")
    monkeypatch.setattr(matrix, "_latest", groups.__getitem__)
    monkeypatch.setattr(matrix, "RUNS", type("Folder", (), {"__truediv__": lambda self, name: target})())
    return exit_code(matrix.main), target.write_text


@pytest.mark.parametrize("bad", [
    "batch", "dataset_version", "grading_version", "missing", "duplicate", "extra", "unmarked", "counts", "total",
])
def test_incompatible_reports_do_not_write(monkeypatch, bad):
    other = summary("right")
    rows = other["results"]
    if bad == "duplicate":
        rows.append(rows[0])
    elif bad == "extra":
        rows.append(dict(rows[0], id="c"))
    elif bad == "missing":
        rows.pop()
    elif bad == "unmarked":
        other.pop("batch")
    elif bad == "counts":
        other["verdicts"]["fail"] += 1
    else:
        other[bad] = "different"
    result, write = matrix_run(monkeypatch, other)
    assert result
    write.assert_not_called()


def test_compare_labels(monkeypatch):
    other = summary("right")
    other["results"].reverse()
    result, write = matrix_run(monkeypatch, other)
    assert not result
    body = write.call_args.args[0]
    assert "加权" in body
    assert "| left | 1 | 1 | 0 | 0.50 | 0.75 |" in body
    assert "有区分度" in body


def test_producer_records_batch_and_selected_version(monkeypatch):
    state = command(monkeypatch, hard, [CASE], "--batch", "demo", "--tag", "A")
    hard.main()
    assert state.summary["batch"] == "demo"
    assert state.summary["case_ids"] == ["one"]
    assert state.summary["tag"] == "A"
    assert state.summary["grading_version"]
    assert len(state.summary["dataset_version"]) == 64

@pytest.mark.parametrize(("value", "verdict"), [("42元", "pass"), ("42件", "fail")])
def test_explicit_unit_for_bare_target(monkeypatch, value, verdict):
    case = dict(AMOUNT, gold_answer="42", unit="元")
    state = command(monkeypatch, hard, [case], "--no-judge")
    state.calls.run.return_value = answer(value)
    hard.main()
    assert state.records()[0]["verdict"] == verdict


def test_counts_and_unscored_are_independent(monkeypatch):
    case = dict(CASE, must_include=[], must_include_any=[])
    response = answer()
    response.calls.executions *= 2
    row = assess(monkeypatch, basic, case, response)
    assert row["tool_executions"] == ["search_book"] * 2
    assert row["tool_ok"]
    assert not row["strict_ok"]
    assert row["answer_status"] == "unmeasured"


def test_no_page_requirement_must_be_explicit(monkeypatch):
    case = AMOUNT.copy()
    case.pop("gold_pages")
    row = assess(monkeypatch, hard, case, answer("42元"))
    assert row["verdict"] == "review"
    assert row["tool_ok"]
    assert row["location_status"] == "unmeasured"
