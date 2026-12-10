"""引用校验：只认本轮 hits、唯一后缀可缩写、假引用要留痕。"""

from cite_check import apply_cite_guard, check_cites, strip_cite_note

HITS = [
    {"id": "a.pdf_001", "page": 3},
    {"id": "b.pdf_012", "page": 5},
]


def test_exact_cite_ok():
    report = check_cites("结论 [a.pdf_001 p.3] 成立。", HITS)
    assert report["ok"] is True
    assert report["cite_count"] == 1


def test_unknown_cite_is_flagged_and_noted():
    answer = "真的 [a.pdf_001 p.3]，假的 [ghost p.99]。"
    report = check_cites(answer, HITS)
    assert report["ok"] is False
    assert "[ghost p.99]" in report["unknown_cites"][0]
    guarded, _ = apply_cite_guard(answer, HITS)
    assert "【引用校验】" in guarded


def test_unique_suffix_alias_resolves():
    report = check_cites("见 [012 p.5]", HITS)
    assert report["ok"] is True


def test_ambiguous_suffix_is_not_guessed():
    hits = [{"id": "x_012", "page": 1}, {"id": "y_012", "page": 2}]
    report = check_cites("见 [012 p.1]", hits)
    assert report["ok"] is False


def test_strip_note_removes_only_tail_note():
    guarded, _ = apply_cite_guard("正文 [ghost p.1]", HITS)
    assert strip_cite_note(guarded).strip() == "正文 [ghost p.1]"


def test_page_mismatch_is_flagged():
    report = check_cites("真 id 假页码 [a.pdf_001 p.99]", HITS)
    assert report["ok"] is False
    assert report["page_mismatches"]
    assert not report["unknown_cites"]


def test_bare_tail_no_longer_matches():
    hits = [{"id": "x_123", "page": 1}]
    assert check_cites("见 [23 p.1]", hits)["ok"] is False


def test_space_after_p_is_tolerated():
    report = check_cites("见 [a.pdf_001 p. 3]", HITS)
    assert report["ok"] is True