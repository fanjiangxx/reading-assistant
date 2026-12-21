"""Regression for a right page and wrong sailing date."""
import pytest

from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from eval.check_timeline import screen
from tests.test_eval_entry_guards import CASE, HIT, answer
from tests.test_eval_verdict_guards import assess


def test_correct_header_cannot_mask_a_wrong_date_in_the_body():
    text = "九月十八日首班船。春汛之后自九月一日起改到南岸七点半。二十七人。"
    assert screen("change", text)
    assert not screen("change", text + "十月十八日当天也记录为从南岸出发 [ship_2 p.1]。")


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize(("date", "supported"), [
    ("十月十八日", False), ("10月18号", False), ("九月十八日", True), ("09月18日", True),
])
def test_cannot_borrow_date_from_uncited_candidate(monkeypatch, runner, date, supported):
    shown = dict(HIT, text="九月十八日金额8元")
    reply = answer(f"{date}金额8元 [a p.1]", hits=[shown, dict(HIT, id="b", text="十月十八日金额8元")])
    reply.windows = reply.hits
    good = dict(correct=1, faithful=1, complete=1, verdict="pass")
    row = assess(monkeypatch, runner, dict(CASE, require_citation=True), reply, good)
    assert row["citation_status"] == "matched"
    assert row["unsupported_dates"] == ([] if supported else ["10-18"])
    assert (row["strict_ok"] if runner is basic else row["verdict"] == "pass") == supported


def test_date_normalization_keeps_year_precision_and_ignores_citation_keys():
    from eval.date_checks import unsupported_dates

    texts = ["二〇二四年九月十八日，自9月1日起。"]
    assert unsupported_dates("２０２４-０９-１８、9 月 1 号 [十月十八日 p.3]", texts) == []
    assert unsupported_dates("2025年9月18日，九月十一日。", texts) == ["09-11", "2025-09-18"]
    assert unsupported_dates("2025年2月29日", texts) == ["2025年2月29日"]
    assert unsupported_dates("9月1日", ["九月十一日"]) == ["09-01"]


@pytest.mark.parametrize(("text", "missing"), [
    ("9月18日甲 [a p.1]、10月18日乙 [b p.2]", []),
    ("10月18日甲 [a p.1]。9月18日乙 [b p.2]", ["09-18", "10-18"]),
    ("10月18日甲 [a p.1]。[b p.2]", ["10-18"]),
    ("9月18日甲、10月18日乙 [b p.2]、[a p.1]", []),
    ("10月18当天 [a p.1]。", ["10-18"]),
    ("乘坐9月1号线 [a p.1]", []),
])
def test_dates_follow_their_own_reference_group(text, missing):
    from eval.date_checks import cited_date_gaps

    rows = [dict(HIT, text="9月18日甲"), dict(HIT, id="b", page=2, text="10月18日乙")]
    assert cited_date_gaps(text, rows) == missing


@pytest.mark.parametrize("separator", ["。\n", "！", "；", "\n"])
def test_citations_on_the_next_line_still_belong_to_the_previous_claim(separator):
    from eval.date_checks import cited_date_gaps

    hits = [dict(HIT, text="9月18日"), dict(HIT, id="b", page=2, text="10月18日")]
    text = f"10月18号车票8元{separator}[a p.1]，9月18，车票19元{separator}[b p.2]"
    assert cited_date_gaps(text, hits) == ["09-18", "10-18"]
