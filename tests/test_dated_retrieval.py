"""Use the same public rows as the controlled search experiments."""
import pytest

from dated_retrieval import focus, select
from eval.evidence_cases import trials
from eval.evidence_ranking import lexical, search_once
from source_identity import key
from tutor_evidence import TutorEvidence


@pytest.mark.parametrize("k", [3, 5])
def test_date_and_shift_recover_the_log_without_losing_the_letters(k):
    case = next(t for t in trials() if t.name == "pair")
    hits = search_once(case, lexical(case.rows), k=k)
    assert len(hits) == k
    assert set(case.required) <= {h["id"] for h in hits}


def _rows(*texts):
    return [dict(doc_id="A", page=i, id=str(i), text=text) for i, text in enumerate(texts)]


@pytest.mark.parametrize(("wanted", "other"), [("三号泵", "十三号泵"), ("3号泵", "13号泵"), ("A厂", "AA厂")])
@pytest.mark.parametrize("template", ["{}夜班", "夜班的{}"])
def test_numbered_equipment_is_not_a_substring(wanted, other, template):
    query = "4月9日" + template.format(wanted) + "维修费是多少？"
    rows = _rows(query.replace("9日", "8日"), query.replace(wanted, other), query.replace("是多少？", "100元"))
    assert select(rows[:2], 1, focus(query)) == rows[:1]
    assert select(rows, 1, focus(query)) == [rows[2]]
    assert [key(hit) for hit in lexical(rows)(query, 1, ["A"])] == [key(rows[2])]


def test_keep_previous_notice_and_replace_yesterdays_shift():
    q = "3月18日东厂早班的开工时间为何与旧通知不同？"
    rows = _rows("3月1日旧通知：东厂早班开工时间为7点", "3月17日东厂早班开工时间8点",
                 "3月18日西厂早班开工时间为7点", "3月18日东厂早班开工时间8点")
    trace = {}
    assert select(rows, 2, focus(q), trace=trace) == [rows[0], rows[3]]
    assert trace["dated_replacements"] == 1
    assert select(rows, 2, focus(q), protected=key(rows[1])) == rows[:2]


def test_keep_effective_rule_even_if_older_than_trip():
    q = "3月18日首班地铁几点从哪里出发？票价是多少？"
    rows = _rows("3月15日新规生效：首班地铁票价10元", "3月18日首班地铁从北门出发", "首班地铁限载50人")
    rows[-1]["doc_id"] = "B"
    assert select(rows, 2, focus(q)) == rows[:2]


@pytest.mark.parametrize("day", ["3月18日至月底", "2月30日", "3月18日和3月17日", "昨天", "3月18日之后"])
def test_leave_incomplete_or_multiple_dates_alone(day):
    assert focus(day + "东厂早班开工时间") is None


def test_uncertain_year_ambiguous_record_and_different_book_are_not_substituted():
    q = "2025年3月18日东厂早班的开工时间"
    rows = _rows("2024年3月18日东厂早班开工时间7点", "3月18日东厂早班开工时间8点", q, q)
    rows[2]["ambiguous"] = True
    rows[3]["doc_id"] = "B"
    assert select(rows, 1, focus(q)) == rows[:1]


def test_first_search_can_restore_an_abbreviation_but_never_overwrite_followups():
    q = "4月9日东厂早班发货量是多少？"
    evidence = TutorEvidence(question=q)
    assert evidence.first_search("4月9日 早班") == q
    assert evidence.first_search("早班") == "早班"
    for lead in ("4月8日 早班", "东厂 工单", "西厂早班", "发货量"):
        evidence = TutorEvidence(question=q)
        assert evidence.first_search(lead) == lead
        assert evidence.first_search("早班") == "早班"
