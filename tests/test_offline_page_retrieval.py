"""只对内存合成页验证词法排序和文档页结算。"""

import inspect
import json
from copy import deepcopy
from math import log, sqrt

import pytest

from eval import offline_page_retrieval as offline

MODES = ("bm25", "bigram", "rrf")
PAIR = "白桦"


def page(number, text, doc="U"):
    return {"doc_id": doc, "doc_version": "rev7", "page": number, "text": text}


def case(*numbers, query=PAIR, docs=("U",), doc="U"):
    return {"question": query, "doc_ids": list(docs),
            "gold_targets": [{"doc_id": doc, "page": n} for n in numbers]}


def tie_pages():
    return [page(i, PAIR if i <= 6 else f"独立词{i}") for i in range(16, 0, -1)]


def positions(hits):
    return [(h["doc_id"], h["page"]) for h in hits]


def test_rank_contract_order_and_cutoff():
    assert list(inspect.signature(offline.rank_pages).parameters) == ["pages", "query", "doc_ids"]
    records = tie_pages()
    originals = deepcopy(records)
    result = offline.rank_pages(records, PAIR, ["U"])
    assert records == originals
    assert result == offline.rank_pages(records[::-1], PAIR, ["U"])
    assert result["candidate_count"] == 16
    assert set(result["rankings"]) == set(MODES)
    for hits in result["rankings"].values():
        assert positions(hits) == [("U", i) for i in range(1, 6)]
        assert [h["rank"] for h in hits] == [1, 2, 3, 4, 5]
        assert all(h["score"] > 0 and h["doc_version"] == "rev7" for h in hits)
        assert len({h["id"] for h in hits}) == 5
        assert all("text" not in h for h in hits)


def test_scope_filtered_before_scoring_and_duplicate_elimination():
    pages = tie_pages()
    reference = offline.rank_pages(pages, PAIR, ["U"])
    outsider = [page(i, PAIR, "V") for i in range(1, 31)]
    assert offline.rank_pages(outsider + pages + [pages[-1]], PAIR, ["U", "U"]) == reference
    injected = [dict(p, id="masked", rank=1, label=True, invalid="unknown") for p in pages]
    assert offline.rank_pages(injected, PAIR, ["U"]) == reference


@pytest.mark.parametrize(("extra", "reason"), [
    (page(1, "冲突内容"), "conflicting_page"),
    (dict(page(2, PAIR), doc_version="rev8"), "mixed_versions"),
    (dict(page(2, PAIR), doc_version=[]), "invalid_version"),
    (page(True, PAIR), "invalid_page"),
    (page(0, PAIR), "invalid_page"),
    (page(2, "   "), "invalid_page"),
])
def test_no_implicit_concatenation_or_cross_version_merge(extra, reason):
    with pytest.raises(ValueError, match=reason):
        offline.rank_pages([*tie_pages(), extra], PAIR, ["U"])


def test_real_lexical_scores_and_fusion():
    pages = [page(1, "海蓝"), page(2, "蓝海")] + [page(i, "荒原") for i in range(3, 8)]
    ranks = offline.rank_pages(pages, "蓝海", ["U"])["rankings"]
    assert positions(ranks["bm25"]) == [("U", 1), ("U", 2)]
    assert ranks["bm25"][0]["score"] == pytest.approx(2 * log(5.5 / 2.5))
    assert positions(ranks["bigram"]) == [("U", 2)]
    assert ranks["bigram"][0]["score"] == pytest.approx(1)
    assert positions(ranks["rrf"]) == [("U", 2), ("U", 1)]
    assert ranks["rrf"][0]["score"] == pytest.approx(1 / 61 + 1 / 62)
    assert ranks["rrf"][1]["score"] == pytest.approx(1 / 61)


def test_nfkc_casefold_and_smoothed_cosine():
    pages = [page(1, "ＰＱＲ"), page(2, "pq"), page(3, "水银")]
    ranks = offline.rank_pages(pages, "Ｐq", ["U"])["rankings"]
    assert positions(ranks["bigram"]) == [("U", 2), ("U", 1)]
    common, rare = 1 + log(4 / 3), 1 + log(4 / 2)
    assert ranks["bigram"][1]["score"] == pytest.approx(common / sqrt(common**2 + rare**2))
    assert offline.rank_pages(pages, "p q", ["U"])["rankings"]["bigram"] == []


@pytest.mark.parametrize("text", ["藤萝", "!!!", "陌生文字"])
def test_no_nonpositive_padding(text):
    for pages in (tie_pages(), [page(1, "...")]):
        ranks = offline.rank_pages(pages, text, ["U"])["rankings"]
        assert all(not ranking for ranking in ranks.values())


def test_tiny_corpus_keeps_project_bm25_cutoff():
    ranks = offline.rank_pages([page(1, PAIR)], PAIR, ["U"])["rankings"]
    assert ranks["bm25"] == []
    assert positions(ranks["bigram"]) == [("U", 1)]
    assert positions(ranks["rrf"]) == [("U", 1)]


def test_blind_to_labels_and_no_hidden_content_in_output():
    pages = tie_pages()
    first = case(1)
    other = dict(case(6), answer="隐藏断言", type="numeric", extra="未公布内容")
    results = [offline.evaluate(pages, [sample]) for sample in (first, other)]
    a, b = results
    assert a["dataset_sha256"] != b["dataset_sha256"]
    assert a["corpus_sha256"] == b["corpus_sha256"]
    assert a["config_sha256"] == b["config_sha256"]
    for mode in MODES:
        assert a["rows"][0]["modes"][mode]["hits"] == b["rows"][0]["modes"][mode]["hits"]
    report = json.dumps(b, ensure_ascii=False, allow_nan=False)
    for forbidden in ("隐藏断言", "未公布内容", "独立词", PAIR):
        assert forbidden not in report
    assert b["config"]["k"] == 5
    assert b["config"]["rrf_k"] == 60
    assert b["config"]["family"] == "lexical"
    for name in ("vector", "rerank"):
        assert b["models"][name]["status"] == "unmeasured"
        assert b["models"][name]["reason"]


def test_doc_page_targets_remain_paired_and_scope_is_explicit():
    pages = [page(1, PAIR), page(2, "枯草"), page(1, "枯草", "V"), page(2, PAIR, "V")]
    pages += [page(i, "岩层") for i in range(3, 10)]
    both = ("V", "U")
    full = case(1, docs=both)
    full["gold_targets"].append({"doc_id": "V", "page": 2})
    items = [case(1, docs=both, doc="V"), case(2, docs=both, doc="V"), full, case(1, doc="V")]
    result = offline.evaluate(pages, items)
    wrong, right, covered, invalid = result["rows"]
    assert invalid["status"] == "missing"
    assert invalid["reason"] == "gold_out_of_scope"
    assert result["summary"]["overall"]["gold_out_of_scope"] == 1
    for mode in MODES:
        assert wrong["modes"][mode]["hit_at_5"] is False
        assert positions(right["modes"][mode]["hits"]) == [("U", 1), ("V", 2)]
        assert right["modes"][mode]["rr_at_5"] == 0.5
        assert covered["modes"][mode]["all_at_5"] is True
        assert invalid["modes"][mode]["out_of_scope"] == 0
        assert positions(invalid["modes"][mode]["hits"]) == [("U", 1)]
    assert result["summary"]["multi"]["target_count"] == 3
    assert result["summary"]["multi"]["candidates_le_5"] == 0


def test_denominators_and_no_evidence_breakdown():
    answered = [case(1), case(1, 6), case(3), case(6), case(1, query="藤萝")]
    unanswerable = [dict(question=q, doc_ids=["U"], type="refuse") for q in (PAIR, "藤萝")]
    bad = [case(), case(1, query=" "), case(1, docs=()), case(1, doc="Z"), None]
    result = offline.evaluate(tie_pages(), [*answered, *bad, *unanswerable])
    rows, totals = result["rows"], result["summary"]["overall"]
    assert [row["input_index"] for row in rows] == list(range(1, 13))
    assert all(row["status"] == "missing" and row["reason"] for row in rows[5:10])
    assert totals["input_total"] == 12
    assert (totals["target_count"], totals["missing_count"], totals["no_evidence_count"]) == (5, 5, 2)
    assert sum(result["summary"][s]["input_total"] for s in ("single", "multi", "unknown")) == 12
    for mode in MODES:
        values = [r["modes"][mode] for r in rows]
        assert [v["first_rank"] for v in values[:5]] == [1, 1, 3, None, None]
        assert [v["rr_at_5"] for v in values[:5]] == [1, 1, 1 / 3, 0, 0]
        assert values[1]["hit_at_5"] is True
        assert values[1]["all_at_5"] is False
        assert [v["returned"] for v in values[-2:]] == [5, 0]
        assert all(v["rr_at_5"] is None for v in values[5:])
        metrics = totals["modes"][mode]
        assert metrics["scored"] == 5
        assert metrics["hit_at_1"] == 2 / 5
        assert metrics["mrr_at_5"] == pytest.approx((2 + 1 / 3) / 5)
        assert metrics["hit_at_5"] == 3 / 5
        assert metrics["all_at_5"] == 2 / 5
        assert metrics["no_evidence_returns"] == 5
        assert metrics["out_of_scope"] == 0
    assert all(c == {"win": 0, "tie": 5, "loss": 0} for c in totals["comparisons"].values())


def test_reciprocal_rank_pairwise_and_small_candidate_counts():
    pages = [page(1, "海蓝"), page(2, "蓝海")] + [page(i, "山林") for i in range(3, 6)]
    result = offline.evaluate(pages, [case(n, query="蓝海") for n in (2, 1, 3)])
    rows, totals = result["rows"], result["summary"]["single"]
    assert totals["candidates_le_5"] == 3
    assert [r["comparisons"]["bigram_vs_bm25"] for r in rows] == ["win", "loss", "tie"]
    assert totals["comparisons"]["rrf_vs_bm25"] == {"win": 1, "loss": 1, "tie": 1}
    assert result["summary"]["multi"]["modes"]["bm25"]["mrr_at_5"] is None


@pytest.mark.parametrize("docs", [[], None, "U", [""], ["U", "absent"]])
def test_invalid_scope_never_falls_back(docs):
    with pytest.raises(ValueError, match="missing_scope|invalid_scope"):
        offline.rank_pages(tie_pages(), PAIR, docs)
    result = offline.evaluate(tie_pages(), [dict(case(1), doc_ids=docs)])
    assert result["rows"][0]["status"] == "missing"
    assert result["summary"]["overall"]["target_count"] == 0


def test_versions_and_errors_are_local_to_scope():
    pages = [page(1, PAIR), page(1, "另一页"), {"doc_id": "V", "page": 5, "text": PAIR}]
    items = [case(1), case(5, docs=["V"], doc="V")]
    bad, good = offline.evaluate(pages, items)["rows"]
    assert bad["reason"] == "conflicting_page"
    assert good["status"] == "target"
    assert good["candidate_count"] == 1
    assert good["modes"]["bigram"]["hits"][0]["doc_version"] == "unknown"
    assert good["modes"]["bigram"]["hits"][0]["content_sha256"]
    assert offline.evaluate([], [])["summary"]["overall"]["input_total"] == 0


def test_legacy_single_book_and_explicit_query_scope():
    pages = tie_pages() + [page(1, "冷杉", "V")]
    legacy = dict(question=PAIR, doc_id="U", source_page=1, doc_version="rev7")
    other = dict(legacy, query_doc_id="V", query_doc_ids=["U"], gold_doc_id="U")
    unknown = dict(other, gold_doc_id=None)
    rows = offline.evaluate(pages, [legacy, other, unknown])["rows"]
    assert [r["status"] for r in rows] == ["target", "target", "missing"]
    assert [r["candidate_count"] for r in rows] == [16, 17, 17]
    assert rows[2]["reason"] == "missing_gold_doc"
    assert rows[1]["modes"]["bm25"]["hits"] == rows[2]["modes"]["bm25"]["hits"]


def test_wrong_version_does_not_claim_location_success():
    previous = dict(question=PAIR, doc_id="U", source_page=1, doc_version="rev6")
    explicit = case(1)
    explicit["gold_targets"][0]["doc_version"] = "rev6"
    rows = offline.evaluate(tie_pages(), [previous, explicit, case(1)])["rows"]
    for row in rows[:2]:
        assert row["reason"] == "target_version_mismatch"
        assert row["modes"]["bigram"]["hit_at_1"] is None
        assert row["modes"]["bigram"]["hits"] == rows[2]["modes"]["bigram"]["hits"]


def test_only_explicit_negative_counts_and_incomplete_targets_are_unscored():
    missing = case(1)
    missing["gold_targets"].append({})
    questions = [dict(case(1), type="refuse"), missing, case(2, docs=["V"]), case(1)]
    report = offline.evaluate(tie_pages(), questions)
    assert [r["status"] for r in report["rows"]] == ["missing"] * 3 + ["target"]
    assert report["summary"]["overall"]["no_evidence_count"] == 0


def test_gold_stays_outside_retrieval_boundary(monkeypatch):
    captured = []
    real = offline.rank_pages
    def spy(pages, query, doc_ids):
        captured.append((query, doc_ids))
        assert all(set(p) <= {"doc_id", "doc_version", "page", "text"} for p in pages)
        return real(pages, query, doc_ids)
    monkeypatch.setattr(offline, "rank_pages", spy)
    pages = [dict(p, hidden="omit", answer="unused") for p in tie_pages()]
    report = offline.evaluate(pages, [case(1), case(4), dict(case(1), type="refuse")])
    assert captured == [(PAIR, ["U"])] * 3
    assert len(report["rows"]) == 3


def test_overflow_is_counted_without_promoting_sixth_place(monkeypatch):
    def injected(pages, query, doc_ids):
        bad = [page(1, PAIR, "V")] + [page(i, PAIR) for i in range(2, 6)] + [page(1, PAIR)]
        hits = [{k: v for k, v in p.items() if k != "text"} for p in bad]
        return dict(candidate_count=7, doc_versions={"U": "rev7"}, rankings={m: hits for m in MODES})
    monkeypatch.setattr(offline, "rank_pages", injected)
    result = offline.evaluate(tie_pages(), [case(1)])
    for metrics in result["summary"]["overall"]["modes"].values():
        assert metrics["out_of_scope"] == 1
        assert metrics["hit_at_5"] == 0
        assert metrics["mrr_at_5"] == 0


def test_unassigned_records_cannot_affect_a_visible_book():
    pages = tie_pages()
    mixed = [None, {"text": PAIR}, page(0, "", "elsewhere"), *pages]
    assert offline.rank_pages(mixed, PAIR, ["U"]) == offline.rank_pages(pages, PAIR, ["U"])
    report = offline.evaluate(mixed, [case(1), case(1, docs=["elsewhere"], doc="elsewhere")])
    assert report["unassigned_pages"] == 2
    assert report["rows"][0]["status"] == "target"
    assert report["rows"][1]["reason"] == "invalid_page"


@pytest.mark.parametrize(("top", "local", "actual", "reason"), [
    ("rev7", "rev7", "rev7", "scorable"),
    ("rev7", None, "rev7", "scorable"),
    ("rev6", None, "rev7", "target_version_mismatch"),
    ("rev6", "unknown", "rev7", "target_version_mismatch"),
    (None, "rev6", "rev7", "target_version_mismatch"),
    ("rev6", "rev7", "rev7", "conflicting_version_requirements"),
    ("rev7", "rev6", "rev7", "conflicting_version_requirements"),
    ("rev7", None, None, "target_version_unverified"),
    (None, "rev7", "unknown", "target_version_unverified"),
    ("unknown", "unknown", None, "scorable"),
    (None, None, "unknown", "scorable"),
    ([], None, "rev7", "invalid_version_requirement"),
    (None, " ", "rev7", "invalid_version_requirement"),
])
def test_combined_version_requirements(top, local, actual, reason):
    pages = [dict(p, doc_version=actual) for p in tie_pages()]
    item = dict(case(1), doc_version=top, answer="无关答案")
    if local is not None:
        item["gold_targets"][0]["doc_version"] = local
    row, control = offline.evaluate(pages, [item, case(1)])["rows"]
    assert row["reason"] == reason
    scored = reason == "scorable"
    assert row["status"] == ("target" if scored else "missing")
    for mode in MODES:
        assert row["modes"][mode]["hits"] == control["modes"][mode]["hits"]
        assert row["modes"][mode]["hit_at_1"] is (True if scored else None)


def test_versions_are_per_document_and_missing_rows_stay_in_order():
    pages = tie_pages() + [dict(page(2, PAIR, "V"), doc_version="violet")]
    u = dict(doc_id="U", page=1, doc_version="rev7")
    v = dict(doc_id="V", page=2, doc_version="violet")
    both = dict(question=PAIR, doc_ids=["V", "U"], gold_targets=[u, v])
    cases = [
        dict(both, gold_targets=[u, dict(v, doc_version="rev7")]),
        dict(both, doc_version="rev7"),
        dict(both, gold_targets=[v, u], doc_version="violet"),
        dict(both, doc_version="rev7", gold_targets=[v, dict(u, doc_version="rev6")], gold_doc_id="U"),
        dict(both, gold_targets=[v], doc_version="rev7"),
        dict(both, gold_targets=[v], doc_version="violet"),
        dict(both, gold_doc_id="U", doc_version="rev7"),
        dict(both, doc_version="unknown"),
        dict(question=PAIR, doc_ids=["V", "U"], type="refuse"),
        both,
    ]
    result = offline.evaluate(pages, cases)
    rows, totals = result["rows"], result["summary"]["multi"]
    assert [r["input_index"] for r in rows] == list(range(1, 11))
    assert [r["reason"] for r in rows[:5]] == [
        "target_version_mismatch", "ambiguous_version_scope", "ambiguous_version_scope",
        "conflicting_version_requirements", "conflicting_version_requirements",
    ]
    assert rows[-1]["status"] == "target"
    assert (totals["target_count"], totals["missing_count"], totals["no_evidence_count"]) == (4, 5, 1)
    assert totals["input_total"] == sum(totals["missing_reasons"].values()) + 4 + 1
    for mode in MODES:
        assert totals["modes"][mode]["scored"] == 4
        assert all(r["modes"][mode]["hits"] == rows[0]["modes"][mode]["hits"] for r in rows)
        assert all(r["modes"][mode]["rr_at_5"] is None for r in rows[:5])
    assert all(sum(pair.values()) == 4 for pair in totals["comparisons"].values())


def test_version_validation_uses_visible_pages_not_top_five():
    past_cutoff = dict(case(6), doc_version="rev7")
    absent = dict(case(90), doc_version="rev7")
    repeated = dict(case(1, 2), doc_version="rev7")
    repeated["gold_targets"][1]["doc_version"] = "rev6"
    rows = offline.evaluate(tie_pages(), [absent, past_cutoff, repeated, case(90)])["rows"]
    assert rows[0]["reason"] == "target_version_unverified"
    assert rows[2]["reason"] == "conflicting_version_requirements"
    for row in (rows[1], rows[3]):
        assert row["status"] == "target"
        assert all(m["rr_at_5"] == 0 for m in row["modes"].values())


def test_legacy_and_negative_requirements_cannot_assume_missing_version():
    legacy = dict(question=PAIR, doc_id="U", source_page=1, doc_version="rev7")
    negative = dict(question=PAIR, doc_id="U", type="refuse", doc_version="rev7")
    pages = [dict(doc_id="U", page=1, text=PAIR)]
    rows = offline.evaluate(pages, [legacy, negative, dict(legacy, doc_version=None)])["rows"]
    assert [r["reason"] for r in rows] == ["target_version_unverified", "target_version_unverified", "scorable"]


def test_single_target_in_multi_scope_is_the_only_version_owner():
    pages = tie_pages() + [dict(page(1, PAIR, "V"), doc_version="rev3")]
    single = case(1, docs=["U", "V"], doc="V")
    items = [dict(single, doc_version=v) for v in ("rev7", "rev3")]
    wrong, right = offline.evaluate(pages, items)["rows"]
    assert wrong["reason"] == "target_version_mismatch"
    assert right["status"] == "target"
    assert wrong["doc_versions"] == right["doc_versions"] == {"U": "rev7", "V": "rev3"}
