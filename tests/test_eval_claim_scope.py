"""Offline evidence for amount dimensions and the scope attached to each value."""

import json
from contextlib import nullcontext
from io import StringIO
from pathlib import PurePath

import pytest

import pipeline
import store
from eval import run_office_struct as structured
from eval import run_tutor_hard as hard
from eval.answer_checks import numeric_match
from tests.test_eval_entry_guards import HIT, Memory, answer, command
from tests.test_eval_verdict_guards import AMOUNT


@pytest.mark.parametrize(("gold", "reply", "expected"), [
    ("12元", "12元/吨", False),
    ("12元/吨", "12元", False),
    ("12元/吨", "12元/件", False),
    ("12元/吨", "0.0012万元每吨", True),
    ("12元", "12元（每吨）", False),
    ("12元/件", "12元／件", True),
    ("12元/件", "12元/件/天", None),
    ("12元", "12元/未知", None),
    ("12元", "12元每", None),
    ("12元", "12元（说明不明）", None),
    ("12元", "12元/2件", None),
    ("12元/2件", "12元和2件", False),
    ("12元/2件", "2件/12元", False),
    ("12元/吨", "13元/吨", False),
    ("12元/吨", "12元/吨 [k p.9]", True),
    ("12元和9件", "9件和12元", True),
    ("收入12元和数量9件", "数量9件和收入12元", True),
    ("收入12元和数量9件", "收入9件和数量12元", None),
    ("12元", "12元/吨和9件", None),
])
def test_quantity_boundaries(gold, reply, expected):
    assert numeric_match(gold, reply) is expected


@pytest.mark.parametrize(("gold", "reply", "attrs", "ok"), [
    ("12元", "成本12元", {"metric": "收入"}, False),
    ("收入12元", "成本12元", {}, False),
    ("青组收入12元", "白组收入12元", {}, False),
    ("青组收入12元", "青组收入为0.0012万元", {}, True),
    ("青组收入12元", "收入12元", {}, False),
    ("12元", "收入12元", {"metric": "收入"}, True),
    ("12元", "收入12元", {"question": "收入是多少？"}, True),
    ("12元", "收入12元", {"question": "收入增幅是多少？"}, False),
    ("12元", "收入12元", {"question": "收入和成本各是多少？"}, False),
    ("12元", "白组收入12元", {"subject": "青组", "metric": "收入"}, False),
    ("12元", "青组收入为12元", {"subject": "青组", "metric": "收入"}, True),
    ("12元", "青组支出为12元", {"subject": "青组", "metric": "收入"}, False),
    ("白组收入12元", "白组收入12元", {"subject": "青组", "metric": "收入"}, False),
    ("12元", "青组收入12元", {"subject": "青", "metric": "收入"}, False),
    ("12元", "青组净收入12元", {"subject": "青组", "metric": "收入"}, False),
    ("12元", "成本12元", {"question": "收入是多少？"}, False),
    ("12元", "收入12元", {}, False),
    ("12元和9件", "12元和9件", {"subject": "青组", "period": "本期"}, False),
])
def test_assignment(monkeypatch, gold, reply, attrs, ok):
    item = dict(AMOUNT, gold_answer=gold, **attrs)
    run = command(monkeypatch, hard, [item], "--no-judge", "--no-embed")
    run.calls.run.return_value = answer(reply)
    hard.main()
    row, = run.records()
    assert row["location_status"] == "matched"
    assert (row["verdict"] == "pass") is ok
    if not ok:
        assert row["verdict"] == "review"
    run.calls.run.assert_called_once()
    run.calls.judge.assert_not_called()
    run.calls.init.assert_not_called()


@pytest.mark.parametrize(("reply", "ok"), [
    ("10元/件", False), ("10元", True), ("0.001万元", True),
])
def test_structured_amount_is_not_a_rate(reply, ok):
    assert structured._numeric_ok("10元", reply + " [k p.9]") is ok


@pytest.mark.parametrize(("reply", "expected"), [
    ("收入10元", "pass"), ("成本10元", "review"), ("10元/件", "fail"),
])
def test_structured_scope_and_location(monkeypatch, reply, expected):
    data, out = Memory([]), StringIO()
    case = dict(AMOUNT, doc_id=AMOUNT["doc_id"] + ".docx", gold_answer="10元", metric="收入", source_page=1)
    hit = dict(HIT, doc_id=case["doc_id"], page=1)
    data.is_file = lambda: True
    data.open = lambda *a, **kw: nullcontext(out)
    monkeypatch.setattr(structured, "require_isolation", lambda: None)
    monkeypatch.setattr(structured, "results_dir", lambda: data)
    monkeypatch.setattr(store, "_CACHE_FILE", PurePath("run/cache/index"))
    monkeypatch.setattr(store, "_DATA_DIR", data)
    monkeypatch.setattr(store, "load_chunks", lambda: [hit])
    response = dict(answer=reply + " [a p.1]", hits=[hit])
    monkeypatch.setattr(pipeline, "run_once", lambda *a, **kw: response)
    rc = structured._evaluate([case], False)
    row = json.loads(out.getvalue())
    assert row["location_ok"] is True
    assert row["verdict"] == expected
    assert row["ok"] is (expected == "pass")
    assert rc == int(not row["ok"])
