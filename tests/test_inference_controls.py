"""Assess each claim against the visible record, independently from answer quality."""
import pytest

from eval.check_inference import probe, review
from eval.evidence_cases import trials


def check(name, answer, shown=("log_1", "letter_2")):
    return review(probe(name), dict(answer=answer, shown=shown))


@pytest.mark.parametrize(("name", "first", "second"), [
    ("unknown", "证据不足", "证据不足"),
    ("included", "支持", "反驳"),
    ("excluded", "反驳", "支持"),
    ("person", "支持", "证据不足"),
    ("facility", "证据不足", "反驳"),
])
def test_labels_do_not_share_a_verdict(name, first, second):
    answer = f"**甲：{first}**。记录 [log_1 p.1]\n\n乙：{second}，记录 [log_1 p.1]"
    assert check(name, answer)["status"] == "labels_and_refs_ok"
    other = "反驳" if first != "反驳" else "支持"
    assert check(name, answer.replace(first, other, 1))["wrong_labels"] == ["甲"]


@pytest.mark.parametrize("ref", [
    "", "[letter_2 p.2]", "[log_1 p.2]", "[log_1 p.1][missing p.1]",
])
def test_each_label_must_point_to_its_record(ref):
    answer = f"甲：证据不足。{ref}\n乙：证据不足。[log_1 p.1]"
    assert check("unknown", answer)["bad_references"] == ["甲"]


def test_unseen_record_cannot_be_credited():
    text = "甲：支持。[log_1 p.1]\n乙：反驳。[log_1 p.1]"
    assert check("included", text, ["letter_2"])["bad_references"] == ["甲", "乙"]


@pytest.mark.parametrize("text", [
    "甲：支持。乙：反驳。\n乙：支持。", "甲：证据不足。", "甲：支持。\n甲：反驳。\n乙：支持。", "甲：支持者认为可以。\n乙：反驳。",
    "甲：反驳。乙：支持。", "没有找到。", "甲：反驳。\n乙：支持。\n又有其他判断。",
])
def test_unparseable_answers_stay_separate_from_wrong_labels(text):
    assert check("excluded", text)["status"] == "format"


def test_open_answer_requires_human_review_even_if_every_page_matches():
    text = "该人不计入总数，设施已不再使用。[log_1 p.1]"
    assert check("open", text) == {"status": "manual", "review_topics": ["membership", "facility"]}
    assert check("open", "共二十七人。[log_1 p.1]")["status"] == "manual"
    assert check("open", "")["status"] == "unanswered"
    assert review(probe("open"), dict(answer=text, error="length"))["status"] == "unanswered"


def test_only_record_changes_between_controls_and_legacy_set_stays_separate():
    pair, lone, other = (probe(k) for k in ("included", "person", "facility"))
    assert pair.question == lone.question == other.question
    assert pair.rows[:-1] == lone.rows[:-1] == other.rows[:-1]
    assert "仍在办理货运" not in lone.rows[-1]["text"]
    assert "已计入" not in other.rows[-1]["text"]
    assert len(list(trials())) == 7

def test_agent_has_the_same_copyable_label_as_plain_answers():
    from cite_check import check_cites
    from generate import build_prompt
    from tutor_agent import _format_hits

    hit = probe("person").rows[-1]
    tag = "[log_1 p.1]"
    assert tag in build_prompt([hit], "谁？")[0]
    assert tag in _format_hits([hit], 360)
    assert tag not in _format_hits([dict(hit, ambiguous=True)], 360)
    assert check_cites(tag, [hit])["ok"]
    for bad in ("[cid:log_1 p.1]", "[cid=log_1 p.1]", "[log_1 p.2]"):
        assert not check_cites(bad, [hit])["ok"]
