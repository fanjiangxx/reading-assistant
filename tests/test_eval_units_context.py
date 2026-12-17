"""Check synthetic evaluation decisions and the original measurements separately."""

import pytest

import gateway
from eval import demo_query_rewrite as demo
from eval import run_baseline as baseline
from eval import run_office_struct as structured
from eval import run_tutor_hard as hard
from tests.test_eval_entry_guards import CASE, HIT, answer, command, exit_code
from tests.test_eval_verdict_guards import AMOUNT, assess


@pytest.mark.parametrize(("gold", "reply", "matched"), [
    ("0.001万元", "95元", False), ("10元", "95元", False),
    ("0.001万元", "10元", True), ("10元", "0.001万元", True),
    ("0.001万元", "10.1元", True), ("10元", "10.10001元", False),
    ("-0.001万元", "-9.91元", True), ("-0.001万元", "10元", False),
    ("-0.001万元", "-95元", False), ("0万元", "95元", False),
    ("0件", "0.001件", False), ("0.001元", "-0.001元", False),
    ("-0.001元", "−0.001元", True), ("0.001元", "−0.001元", False),
    ("0万元", "0元", True), ("0元", "0.001元", False),
    ("12.34%", "12.3%", True), ("12.34%", "123.4‰", True),
    ("0.01%", "0.019%", False), ("0%", "0.001%", False),
    ("1%", "1个百分点", False), ("-3.01%", "-30‰", True),
    ("9.999万元", "10万元", True), ("10万元", "10.11万元", False),
])
def test_converted_tolerance(gold, reply, matched):
    assert hard._numeric_match(gold, reply) is matched


@pytest.mark.parametrize(("gold", "reply", "attrs", "ok"), [
    ("本期收入53元", "上期收入53元", {"period": "本期"}, False),
    ("本期收入53元", "本期收入为53元", {"period": "本期"}, True),
    ("甲部本期收入53元", "乙部本期收入53元", {"subject": "甲部"}, False),
    ("甲部本期收入53元", "甲部本期收入0.0053万元", {"subject": "甲部"}, True),
    ("甲部本期收入53元", "甲部本期利润53元", {}, False),
    ("甲部本期收入53元", "53元", {}, False),
    ("含税收入53元", "不含税收入53元", {}, False),
    ("含税收入53元", "含税收入53元", {}, True),
    ("含税收入53元", "含税且不含税收入53元", {}, False),
    ("53元", "本月支出为53元", {"question": "本月支出是多少？"}, True),
    ("53元", "上月支出为53元", {"question": "本月支出是多少？"}, False),
    ("53元", "本月支出为53元", {"question": "本月收入是多少？"}, False),
    ("53元", "乙部上期收入53元", {"subject": "甲部", "period": "本期"}, False),
    ("53元", "53元", {"unit": "件"}, False),
    ("53", "53", {"unit": "元"}, False),
    ("53", "53元", {"unit": "元"}, True),
])
def test_context_precedes_numeric_credit(monkeypatch, gold, reply, attrs, ok):
    item = dict(AMOUNT, gold_answer=gold, **attrs)
    state = command(monkeypatch, hard, [item], "--no-judge", "--no-embed")
    state.calls.run.return_value = answer(reply)
    hard.main()
    row, = state.records()
    assert row["location_status"] == "matched"
    assert (row["verdict"] == "pass") is ok
    state.calls.judge.assert_not_called()
    state.calls.init.assert_not_called()


@pytest.mark.parametrize("case", [CASE, AMOUNT])
@pytest.mark.parametrize("complete", [0, 1])
def test_negative_verdict_blocks_pass(monkeypatch, case, complete):
    judge = dict(correct=1, faithful=1, complete=complete, verdict="fail")
    row = assess(monkeypatch, hard, case, answer(case["gold_answer"]), judge)
    assert row["verdict"] == "review"
    assert row["judge"] == judge


@pytest.mark.parametrize(("attrs", "expected"), [
    ({}, None), ({"source_page": None}, None), ({"source_page": 2}, False),
    ({"source_page": 1}, True),
])
def test_missing_page_is_not_an_exemption(attrs, expected):
    assert structured._location_ok(dict(CASE, **attrs), "8 [a p.1]", [HIT]) is expected


@pytest.mark.parametrize("gap", ["", "  ", "\t", "\n", "　"])
def test_concat_is_not_a_rewrite(monkeypatch, capsys, gap):
    def reply(user, *args, **kwargs):
        return gap.join(line.partition("：")[2] for line in user.splitlines()[:2])

    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    monkeypatch.setattr(gateway, "chat_once", reply)
    code = exit_code(demo.main)
    output = capsys.readouterr().out
    assert "method=rewrite" in output
    assert code == 1
    assert "OK:" not in output


def test_default_report_keeps_details_out_of_console(monkeypatch, capsys):
    item = dict(id="short", type="numeric", question="ask-token", doc_id="A", source_page=1, gold="42元")
    state = command(monkeypatch, baseline, [item])
    result = dict(answer="answer-token 42元", hits=[dict(HIT, text="source-token")])
    monkeypatch.setattr(baseline, "run_case", lambda q, **kwargs: baseline.score_case(q, result))
    baseline.main()
    trace = capsys.readouterr().out
    row, = state.records()
    for key in ("ask-token", "answer-token", "source-token"):
        assert key in str(row)
        assert key not in trace
