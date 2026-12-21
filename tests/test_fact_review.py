"""Fact checks use only the evidence the answer actually cited."""
import pytest

from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from eval.date_checks import fact_review
from tests.test_eval_entry_guards import CASE, HIT, answer
from tests.test_eval_verdict_guards import assess


def review(claim, source, question="9月18日何时办理？"):
    return fact_review(question, claim + " [a p.1]", [dict(HIT, text=source)])


@pytest.mark.parametrize(("source", "field"), [
    ("自九月一日起改在七点半办理", "rule_dates"),
    ("自九月二十日起改在七点半办理", "question_dates"),
    ("九月一日七点半办理", "question_dates"),
    ("九月一日起至九月七日七点半办理", "question_dates"),
])
def test_question_is_not_evidence(source, field):
    result = review("9月18日七点半办理", source)
    assert result[field] == ["09-18"]
    assert not result["unsupported_dates"]
    assert not result["unsupported_times"]


def test_never_credit_an_uncited_rule_or_borrow_a_date():
    r = fact_review("9月18日在哪办理？", "9月18日大厅办理 [a p.1]。窗口调整 [b p.2]",
                    [dict(HIT, text="大厅办理"), dict(HIT, id="b", page=2, text="自9月1日起窗口调整")])
    assert r["question_dates"] == ["09-18"]
    assert not r["rule_dates"]


@pytest.mark.parametrize(("claim", "source", "missing"), [
    ("下午两点半", "14:30", []), ("７：２０", "七时二十分", []),
    ("19:20", "早上七点二十分", ["19:20"]), ("七点半", "07 时 30 分", []),
    ("七日二十分停止检票", "07:20 停止检票", ["七日二十分"]),
    ("九月七日二十分钟办结", "九月七日办结", []),
    ("三点建议", "三条建议", []), ("08:05", "8点05分", []),
])
def test_time_values(claim, source, missing):
    assert review(claim, source)["unsupported_times"] == missing


def test_repeated_citation_is_checked_against_the_correct_page():
    first = dict(HIT, text="07:20入场")
    second = dict(HIT, id="b", page=2, text="07:30开演")
    r = fact_review("", "07:20入场 [a p.1]。07:30开演 [b p.2]。07:30入场 [a p.1]", [first, second, first])
    assert r["unsupported_times"] == ["07:30"]


@pytest.mark.parametrize(("claim", "flag"), [
    ("第二封信的信封邮戳为9月18日", True),
    ("邮戳日期只说明写信当天", True),
    ("邮戳不能证明写信日期", False),
    ("不能确定这是第二封信的邮戳", False),
    ("信封邮戳为9月18日", False),
])
def test_metadata_and_event(claim, flag):
    assert bool(review(claim, "信封邮戳为9月18日")["attribution_flags"]) == flag


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize(("claim", "field"), [("第三份申请的邮戳日期为9月18日", "attribution_flags"),
                                            ("9月18日上午8点半", "unsupported_times")])
def test_positive_judge_cannot_override_flags(monkeypatch, runner, claim, field):
    shown = dict(HIT, text="9月18日邮戳，金额8元")
    reply = answer(claim + "，金额8元 [a p.1]", hits=[shown])
    reply.windows = reply.hits
    good = dict(correct=1, faithful=1, complete=1, verdict="pass")
    row = assess(monkeypatch, runner, dict(CASE, require_citation=True), reply, good)
    assert row[field]
    assert (not row["strict_ok"] if runner is basic else row["verdict"] == "review")


def test_attribution_control_requires_both_sources_and_keeps_baseline_sample_size():
    from eval.run_search_trials import plan

    assert len(list(plan(1))) == 14
    cases = list(plan(1, attribution=True))
    assert len(cases) == 2
    assert {c.name for _, c, _ in cases} == {"attribution"}
    assert all(len(c.required) == 2 for _, c, _ in cases)


def test_shared_generation_policy_for_plain_and_tool_answers():
    from answer_contract import FACT_RULE
    from generate import build_prompt
    from tutor_agent import _SYSTEM

    assert FACT_RULE in _SYSTEM
    assert FACT_RULE in build_prompt([HIT], "日期？")[1]


def test_two_times_on_one_page_can_still_be_assigned_to_the_wrong_actions():
    src = "08:10入场，09:30开演。"
    assert not review("八点十分入场，九点半开演", src)["attribution_flags"]
    assert review("九点半入场，八点十分开演", src)["attribution_flags"] == ["time_event"]


@pytest.mark.parametrize(("claim", "source", "issue"), [
    ("2号申请的邮戳为9月18日", "12号申请的邮戳为9月18日", True),
    ("邮戳是9月18日，因此写信日为9月18日", "邮戳为9月18日", True),
    ("这封信写于9月18日", "邮戳为9月18日", True),
    ("合同签署日期为9月18日", "登记日期9月18日", True),
    ("合同签署日期为9月18日", "登记日期9月18日。合同签署日期9月18日", False),
    ("邮戳日期不意味着写信日期", "邮戳为9月18日", False),
    ("第二封信的邮戳为9月18日", "第二封信的邮戳为9月18日，寄信人没有落款", False),
])
def test_marker_support_uses_local_negative_and_identifier_boundaries(claim, source, issue):
    assert bool(review(claim, source)["attribution_flags"]) == issue


@pytest.mark.parametrize(("claim", "source", "missing"), [
    ("早上七点停止检票", "07:30 停止检票", ["07:00"]), ("凌晨十二点半", "00:30", []),
    ("强调三点。", "强调三条。", []), ("07:75 开门", "07:30 开门", ["07:75"]),
    ("晚上九点一刻", "21:30", ["21:15"]),
])
def test_clock_edges(claim, source, missing):
    assert review(claim, source)["unsupported_times"] == missing


def test_role_reversal_and_negation_across_comma():
    assert review("签收日期为9月18日", "合同于9月18日签署")["attribution_flags"]
    assert not review("不能断言，第二封信的邮戳是9月18日", "邮戳为9月18日")["attribution_flags"]
    assert not review("比例为1:10", "比例一比十")["unsupported_times"]
    assert review("上午九点入场", "10:00入场")["unsupported_times"] == ["09:00"]
