"""合成反例覆盖评测 CLI、范围传递和分层判分。"""

import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from answer_contract import REFUSAL_SENTENCE
from eval import run_baseline as baseline
from eval import run_chunk_ablation as chunk
from eval import run_retrieval_ablation as retrieval

ITEM = {"id": "probe", "type": "numeric", "question": "甲组本期金额是多少？", "subject": "甲组", "period": "本期", "gold": "84万元", "doc_id": "A", "source_page": 7, }
YES = "甲组本期金额为84万元"
A = {"id": "a_x", "doc_id": "A", "page": 7, "text": YES}
B = {"id": "b_x", "doc_id": "B", "page": 7, "text": YES}
MULTI = dict(ITEM, doc_ids=["A", "B", "A"], gold_doc_id="A")
def mock_ranking(monkeypatch, hits):
    calls = []
    def backend(question, **kwargs):
        calls.append(kwargs)
        return hits
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=backend))
    return calls
def score(answer, hits=(A,), item=ITEM):
    return baseline.score_case(item, {"hit_ok": bool(hits), "hits": list(hits), "answer": answer})
def cli(monkeypatch, module, items, *args):
    payload, output = json.dumps(items, ensure_ascii=False).encode(), io.StringIO()
    monkeypatch.setattr(sys, "argv", ["eval", *args])
    monkeypatch.setattr(Path, "read_bytes", lambda path: payload)
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)
    monkeypatch.setattr(Path, "open", lambda *a, **kw: output)
    monkeypatch.setattr(output, "close", lambda: None)
    monkeypatch.setattr(Path, "write_text", lambda path, text, **kw: output.write(text))
    module.main()
    return output.getvalue(), hashlib.sha256(payload).hexdigest()
def test_wrong_book_same_page_in_retrieval_cli(monkeypatch):
    calls = []
    def backend(question, **kwargs):
        calls.append((question, kwargs))
        return [B, A]
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=backend))
    content, version = cli(monkeypatch, retrieval, [MULTI], "--k", "1")
    data = json.loads(content)
    row, = data["rows"]
    assert row["bm25"] is False
    assert row["dataset_version"] == version
    assert row["bm25_hits"] == [dict(B, doc_version="unknown")]
    assert data["summary"]["bm25"]["total"] == 1
    assert len(calls) == len(retrieval.MODES)
    for question, opts in calls:
        assert question == ITEM["question"]
        assert opts["doc_id"] == "A"
        assert opts["doc_ids"] == ["A", "B"]
        assert opts["k"] == 1
@pytest.mark.parametrize("text", ["甲组本期金额不是84万元", "乙组本期金额为84万元", "甲组上期金额为84万元"])
def test_false_claim_in_baseline_cli(monkeypatch, text):
    answer = text + " [a_x p.7]"
    calls = []
    def begin(question, **kwargs):
        calls.append((question, kwargs))
        return [A], iter([(True, "内部", ""), (True, "", answer)]), {"retrieve_query": "改写"}
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=begin))
    content, version = cli(monkeypatch, baseline, [MULTI])
    row = json.loads(content)
    assert row["strict_ok"] is False
    assert row["legacy_ok"] is True
    assert row["strict_answer_ok"] is False
    assert row["strict_reason"]
    assert row["citation_hit"] is True
    assert row["answer"] == answer
    assert row["dataset_version"] == version
    assert row["hits"][0]["doc_id"] == "A"
    assert row["doc_version"] == "unknown"
    assert row["raw_hit"] is None
    assert row["expanded_hit"] is True
    assert calls == [(ITEM["question"], {"doc_id": "A", "doc_ids": ["A", "B"]})]
@pytest.mark.parametrize(("answer", "expected"), [(YES, True), ("甲组本期金额为840,000.00元", True), ("甲组本期金额为0.0084亿元", True), ("未含税，甲组本期金额为84万元。", True),
    ("甲组本期金额不是75万元，而是84万元。", True), ("甲组本期金额不是84万元，而是75万元。", False), ("甲组本期金额为184万元", False), ("甲组本期金额为-84万元", False), ("甲组本期金额为84元", False), ("甲组本期金额并非84万元", False),])
def test_amount_claims(answer, expected):
    row = score(answer + " [a_x p.7]")
    assert row["strict_answer_ok"] is expected
    if answer.startswith("未含税"):
        assert row["basis_ok"] is None
        assert row["strict_status"] == "review"
    else:
        assert row["strict_ok"] is expected
@pytest.mark.parametrize("answer", ["84万元", "甲组本期金额可能为84万元", "甲组本期金额为84万元或85万元", "甲组本期金额为84万元。乙组上期金额为12万元。", "甲组本期金额为84",])
def test_ambiguous_claims_are_ungraded(answer):
    row = score(answer + " [a_x p.7]")
    assert row["strict_ok"] is None
    assert row["strict_reason"]
@pytest.mark.parametrize("field", ["subject", "period", "source_page", "doc_id"])
def test_incomplete_gold_is_not_scored(field):
    row = score(YES + " [a_x p.7]", item={k: v for k, v in ITEM.items() if k != field})
    assert row["strict_ok"] is None
    assert row["strict_reason"]
@pytest.mark.parametrize(("tag", "expected"), [("", False), ("[b_x p.7]", False), ("[a_x p.8]", False), ("[fake p.7]", False), ("[x p.7]", False), ("[a_x p.7] [fake p.7]", False), ("[a_x p. 7]", True),])
def test_only_resolved_citations_count(tag, expected):
    row = score(YES + tag, (A, B), MULTI)
    assert row["expanded_hit"] is True
    assert row["raw_hit"] is None
    assert row["citation_hit"] is expected
    assert row["strict_ok"] is expected
    if expected:
        assert row["citations"][0]["doc_id"] == "A"
def test_citation_is_bound_to_both_doc_and_page():
    other = dict(A, id="a_z", page=3)
    row = score(YES + "[a_z p.3]", (A, other))
    assert row["expanded_hit"] is True
    assert row["citation_hit"] is False
    assert score(YES + "[x p.7]")["strict_ok"] is True
    assert score(YES + "[a_x p.7]", (A, B))["strict_ok"] is False
    assert score(YES + "[a_x p.7]", (dict(A, doc_id=None),))["strict_ok"] is None
    assert score(YES + "[a_x p.7]", (A,), dict(ITEM, gold_doc_id="B"))["citation_hit"] is False
def test_refusal_and_denominators():
    refuse = {"id": "no", "type": "refuse", "doc_id": "A", "question": "未知？"}
    rows = [score(YES + " [a_x p.7]"), score(REFUSAL_SENTENCE, ()), score(YES, item=dict(ITEM, period=None)), score(REFUSAL_SENTENCE, (), refuse), score(YES, (), refuse), score(YES + " [a_x p.7]", item=dict(ITEM, period=None)), ]
    assert rows[1]["expanded_hit"] is False
    assert rows[1]["strict_ok"] is False
    assert rows[3]["refusal_ok"] is True
    assert rows[3]["citation_hit"] is None
    assert rows[4]["legacy_ok"] is True
    assert rows[4]["refusal_ok"] is False
    summary = baseline.summarize(rows)
    assert rows[2]["strict_ok"] is False
    assert rows[5]["strict_status"] == "missing"
    assert summary["strict_ok"] == {"passed": 1, "scored": 3, "unscored": 1}
    assert summary["refusal_ok"] == {"passed": 1, "scored": 2, "unscored": 0}
def test_no_scope_no_query_and_no_inferred_gold(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("不能从金标倒推范围或回落全库")
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=forbidden))
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=forbidden))
    missing = dict(ITEM, doc_id=None, gold_doc_id="A")
    assert baseline.run_case(missing)["strict_ok"] is None
    assert retrieval.run_case(missing, k=1)["vector"] is None
    assert score(YES + "[a_x p.7]", item=dict(MULTI, gold_doc_id=None))["citation_hit"] is None
def test_single_book_stream_and_near_miss(monkeypatch):
    calls = []
    def begin(question, **kwargs):
        calls.append(kwargs)
        return [], iter([(False, "", "")]), {"near_miss": [A]}
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=begin))
    row = baseline.run_case(ITEM)
    assert calls == [{"doc_id": "A", "doc_ids": ["A"]}]
    assert row["answer"] == REFUSAL_SENTENCE
    assert row["hits"] == []
    assert row["expanded_hit"] is False
    assert row["raw_hit"] is None
def test_chunk_config_filters_missing_fields_and_cuts_at_k(monkeypatch):
    calls = mock_ranking(monkeypatch, [B, A])
    monkeypatch.setattr(chunk, "_rebuild_indexes", lambda: 2)
    monkeypatch.setattr(chunk, "_apply_chunk_env", lambda *args: None)
    items = [MULTI, dict(ITEM, doc_id=None), dict(ITEM, source_page=None)]
    result = chunk.run_one_config(**chunk.DEFAULT_CONFIGS[0], items=items, k=1)
    assert (result["hit"], result["total"]) == (0, 1)
    assert [row["hit"] for row in result["rows"]] == [False, None, None]
    assert result["rows"][0]["hits"] == [dict(B, doc_version="unknown")]
    assert all(opts["doc_ids"] == ["A", "B"] for opts in calls)
def test_scope_override_is_independent_of_gold_and_legacy_doc(monkeypatch):
    seen = mock_ranking(monkeypatch, [A])
    item = dict(ITEM, doc_id="Z", query_doc_id="B", query_doc_ids=["A", "B"], gold_doc_id="A")
    row = retrieval.run_case(item, k=1)
    assert row["rrf"] is True
    assert all(o["doc_ids"] == ["B", "A"] and o["doc_id"] == "B" for o in seen)
    assert row["scope_source"] == "query"
    assert row["gold_source"] == "gold_doc_id"
    assert score(YES + "[a_x p.7]")["gold_source"] == "legacy_single_doc"
    assert retrieval.run_case(dict(item, gold_doc_id="Z"), k=1)["rrf_hits"] is None
    assert len(seen) == len(retrieval.MODES)
def test_chunk_cli_with_no_scorable_rows_never_rebuilds(monkeypatch):
    monkeypatch.setattr(chunk, "_rebuild_indexes", lambda: pytest.fail("没有可测样本"))
    content, version = cli(monkeypatch, chunk, [dict(ITEM, doc_id=None)])
    report = json.loads(content)
    for cfg in report["summary"]:
        assert cfg["total"] == 0
        assert cfg["unscored"] == 1
        assert cfg["recall_pct"] is None
        row, = report["rows_by_config"][cfg["label"]]
        assert row["dataset_version"] == version
        assert row["reason"] == "missing_scope"
def test_unmeasured_rank_is_not_a_retrieval_miss(monkeypatch):
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=lambda *a, **kw: []))
    rows = [retrieval.run_case(dict(ITEM, gold_doc_id="B"), k=1), retrieval.run_case(ITEM, k=1), ]
    assert rows[0]["vector"] is None
    assert rows[0]["vector_reason"] == "gold_out_of_scope"
    assert rows[1]["vector"] is False
    assert retrieval.recall(rows, "vector") == {"hit": 0, "total": 1, "unscored": 1, "recall_pct": 0.0}
@pytest.mark.parametrize(("answer", "reason"), [("乙组本期金额为84万元", "wrong_subject"), ("甲组上期金额为84万元", "wrong_period"), ("甲组2022年金额为84万元", "wrong_period"),])
def test_explicit_contradictions_are_in_denominator(answer, reason):
    row = score(answer + "[a_x p.7]")
    assert row["strict_ok"] is False
    assert row["strict_reason"] == reason
def test_legacy_diagnostics_do_not_count_as_citations():
    row = score(YES)
    assert row["legacy_cite_ok"] is True
    assert row["citation_hit"] is False
    assert row["strict_ok"] is False
    assert score(YES + "[a_x p.7]", (A, dict(B, id="a_x")), MULTI)["citation_hit"] is False
@pytest.mark.parametrize("answer", [YES + "。这一说法不可信。", "并不确定，" + YES, "不能这样说，" + YES, YES + "。这只是猜测。", "甲组本期金额为84万元，实际为86万元。",])
def test_complicated_context_requires_review(answer):
    assert score(answer + "[a_x p.7]")["strict_ok"] is None
def test_numeric_context_and_explicit_units():
    item = dict(ITEM, subject="Z9", period="2025年", gold="84", unit="万元", metric="收入")
    answer = "2025年Z9收入为840000元 [a_x p.7]"
    assert score(answer, item=item)["strict_ok"] is None
    evidence = dict(A, text="2025年Z9收入为84万元")
    assert score(answer, [evidence], item)["strict_ok"] is True
    assert score("2025年Z9收入为84% [a_x p.7]", item=item)["strict_ok"] is False
    assert score("2025年Z9成本为84万元 [a_x p.7]", item=item)["strict_ok"] is not True
    assert score("甲组本期金额为184万 [a_x p.7]", item=dict(ITEM, gold="84万"))["strict_ok"] is not True
def test_raw_rank_and_expanded_evidence_are_separate(monkeypatch):
    calls = []
    def backend(question, **kwargs):
        calls.append((question, kwargs))
        return [B]
    def generate(hits, problem, **kwargs):
        assert hits == [B, A]
        for part in [YES, " [a_x p.7]"]:
            delta = SimpleNamespace(reasoning_content="", content=part)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)])
    modules = {"retrieve": SimpleNamespace(retrieve=backend, near_miss_hits=None), "generate": SimpleNamespace(generate=generate), "table_calc": SimpleNamespace(cost_table_answer=None, is_cost_table_question=lambda *a, **kw: False),
        "query_rewrite": SimpleNamespace(rewrite_for_retrieve=lambda q, **kw: (q, "original")), "expand_hits": SimpleNamespace(expand_hits_same_page=lambda hits, *, chunks: list(hits), expand_hits_prev_page=lambda hits, query: [*hits, A], ), }
    for name, mod in modules.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "pipeline", raising=False)
    row = baseline.run_case(MULTI)
    assert calls == [(ITEM["question"], {"doc_id": "A", "doc_ids": ["A", "B"]})]
    assert row["strict_ok"] is True
    assert row["expanded_hit"] is True
    assert row["raw_hit"] is None
    assert retrieval.run_case(MULTI, k=1)["bm25"] is False
@pytest.mark.parametrize(("answer", "expected"), [("证据不足，无法回答这个问题。", True), ("无法根据给定证据确定。", True), (REFUSAL_SENTENCE, True), ("没有足够证据，但甲组金额为84万元。", False), ("根据给定证据，甲组金额为84万元。", False), ("", False),])
def test_refusal_must_be_an_actual_answer(answer, expected):
    item = dict(ITEM, type="refuse")
    assert score(answer, (), item)["refusal_ok"] is expected
    assert score(REFUSAL_SENTENCE, (B,), item)["refusal_ok"] is False
def test_explicit_primary_keeps_selected_extra_books(monkeypatch):
    calls = mock_ranking(monkeypatch, [B])
    item = dict(ITEM, query_doc_id="A", doc_ids=["A", "B"], gold_doc_id="B")
    row = retrieval.run_case(item, k=1)
    assert row["bm25"] is True
    assert all(c["doc_ids"] == ["A", "B"] for c in calls)
    assert score(YES + "[a_x p.7]", item=dict(ITEM, doc_ids=None))["strict_ok"] is True
@pytest.mark.parametrize("key", ["answer", "hits", "hit_ok"])
def test_missing_pipeline_output_is_not_a_negative_result(key):
    result = {"answer": YES + " [a_x p.7]", "hits": [A], "hit_ok": True}
    result.pop(key)
    row = baseline.score_case(ITEM, result)
    assert row["strict_ok"] is None
    assert row["strict_reason"]
def test_correct_text_retains_legacy_and_actual_evidence():
    row = score(YES + "[a_x p.7]", item=dict(ITEM, type="text", gold="甲组、本期"))
    assert row["legacy_ok"] is True
    assert row["citation_hit"] is True
    assert row["strict_ok"] is None
    assert row["strict_reason"] == "text_requires_review"
def test_blank_or_missing_citation_id_cannot_resolve_to_a_page():
    hit = {key: value for key, value in A.items() if key != "id"}
    row = score(YES + "[   p.7]", (hit,))
    assert row["citation_hit"] is not True
    assert row["strict_ok"] is not True
def test_retrieval_scope_breach_and_unknown_location(monkeypatch):
    def backend(question, **kwargs):
        return [A, B] if kwargs["mode"] == "vector" else [dict(A, doc_id="")]
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=backend))
    row = retrieval.run_case(ITEM, k=2)
    assert row["vector"] is False
    assert row["vector_reason"] == "out_of_scope"
    assert row["bm25"] is None
    assert row["bm25_reason"] == "missing_hit_location"
@pytest.mark.parametrize("module", [baseline, retrieval, chunk])
@pytest.mark.parametrize("bad", [{}, {"type": "other"}, {"type": []}, {"type": "numeric", "question": " "}, {"type": "text"}])
def test_batch_accounting(monkeypatch, module, bad):
    calls = []
    def backend(q, **kw):
        calls.append(q)
        return [A]
    def begin(q, **kw):
        return backend(q), iter([(True, "", YES + "[a_x p.7]")]), {}
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=begin))
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=backend))
    monkeypatch.setattr(chunk, "_rebuild_indexes", lambda: 1)
    middle = dict(id="mid", question="skip", doc_id="A", source_page=7) | bad
    items = [dict(ITEM, id="left"), middle, dict(ITEM, id="right")]
    content, _ = cli(monkeypatch, module, items, "--types", "numeric")
    if module == baseline:
        rows = list(map(json.loads, content.splitlines()))
        summary = baseline.summarize(rows)
    elif module == retrieval:
        rows = json.loads(content)["rows"]
        summary = json.loads(content)["summary"]["bm25"]
    else:
        data = json.loads(content)
        rows = next(iter(data["rows_by_config"].values()))
        summary = data["summary"][0]
    assert [r["id"] for r in rows] == ["left", "mid", "right"]
    assert rows[1]["input_reason"]
    assert "skip" not in calls
    totals = summary["settlement"]
    assert totals["input_total"] == 3
    assert totals["passed"] == 2
    assert totals["not_applicable" if bad.get("type") == "text" else "missing"] == 1
    assert sum(totals.values()) == 6
@pytest.mark.parametrize("item", [dict(ITEM, type=None), dict(ITEM, type="invalid"), dict(ITEM, question=" ")])
def test_invalid_input_never_rebuilds_or_queries(monkeypatch, item):
    def blocked(*args, **kwargs):
        pytest.fail("unexpected backend")
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=blocked))
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=blocked))
    monkeypatch.setattr(chunk, "_rebuild_indexes", blocked)
    assert chunk.run_one_config(**chunk.DEFAULT_CONFIGS[0], items=[item], k=2)["total"] == 0
    assert retrieval.run_case(item, k=2)["vector"] is None
    assert baseline.run_case(item)["strict_ok"] is None
def test_pure_scoring_of_existing_answer_needs_no_query_text():
    item = {key: value for key, value in ITEM.items() if key != "question"}
    assert score(YES + "[a_x p.7]", item=item)["strict_ok"] is True
    hit = dict(A, id="含运费_标签")
    assert score("依据摘要：" + YES + "[含运费_标签 p.7]", [hit], item)["strict_ok"] is True
    assert score(YES + "[含运费_标签 p.7]", [hit], item)["answer_basis"] == {}
TRACE = [{"id": "a_x", "doc_id": "A", "page": 7}]
@pytest.mark.parametrize(("trace", "location", "support"), [(None, None, None), ([], False, None), (TRACE, True, True),
    ([{"page": 7, "id": "a_x"}], None, None), ([None], None, None), ([dict(TRACE[0], page=8)], False, None), ([dict(TRACE[0], id="absent")], False, None),
    ([dict(TRACE[0], doc_id="B")], False, None), (TRACE + [None], None, None), ([None, dict(TRACE[0], page=5)], False, None), ])
def test_explicit_trace_overrides_tags(monkeypatch, trace, location, support):
    result = dict(answer=YES + "[a_x p.7]", hit_ok=True, hits=[A], citation_trace=trace)
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=lambda *a, **kw: ([A], iter([(True, "", result["answer"])]), {"citation_trace": trace})))
    raw, _ = cli(monkeypatch, baseline, [ITEM])
    for row in (baseline.score_case(ITEM, result), baseline.run_case(ITEM), json.loads(raw)):
        assert row["location_ok"] is location
        assert row["citation_hit"] is location
        assert row["support_ok"] is support
        assert row["strict_ok"] is location
        assert row["citation_trace"] == trace
        assert row["citation_reason"]
        assert baseline.score_case(ITEM, row)["strict_ok"] is location
def test_evidence_independent_of_missing_gold_and_tags(monkeypatch):
    item = dict(ITEM, gold=None, source_page=None)
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=lambda *a, **kw: ([A], iter([(True, "", YES)]), {"citation_trace": TRACE})))
    row = json.loads(cli(monkeypatch, baseline, [item])[0])
    assert row["strict_ok"] is None
    assert row["location_ok"] is True
    assert row["support_ok"] is True
    assert row["citations"][0]["hit_rank"] == 1
    blank = dict(item, subject=None, period=None, metric=None)
    assert score(YES + "[a_x p.7]", item=blank)["support_ok"] is True
def test_short_reference_cannot_guess_partial_identity():
    for other in (dict(A, id=None), {"doc_id": "A", "page": 7}, dict(A, id="x")):
        row = score(YES + "[x p.7]", [A, other])
        assert row["citation_hit"] is not True
        assert row["support_ok"] is not True
    assert score(YES + "[x p.7]", [dict(A, id="x"), {"doc_id": "A", "page": 7}])["location_ok"] is None
    bad = dict(answer=YES, hits=[A, None], hit_ok=True, citation_trace=[dict(TRACE[0], doc_id="B")])
    assert baseline.score_case(MULTI, bad)["location_ok"] is False
EX = {"n": ("本季","产量","16吨"), "i": ("雨季","产量","16吨"), "tx": ("本季","材质","黄铜"), "j": ("本季","货款","86元")}
@pytest.mark.parametrize(("sid","kind","answer","text","expected","correct"), [ ("a1","n","砾川厂本季产量为16吨","运营汇总：砾川厂本季产量为16吨",True,True), ("a2","n","砾川厂本季产量为16吨","砾川厂本季产量为16000千克",True,True),
    ("a3","i","砾川厂雨季产量为16吨","砾川厂雨季产量为16吨",True,True), ("a4","tx","砾川厂本季材质为黄铜","运营汇总\n砾川厂本季材质为黄铜",True,True), ("a5","n","砾川厂本季产量为16吨","铜谷厂本季产量为16吨",False,True), ("a6","n","砾川厂本季产量为16吨","砾川厂本季产量为16千克",False,True),
    ("a7","i","砾川厂雨季产量为27吨","砾川厂雨季产量为16吨",False,False), ("a8","tx","砾川厂本季材质为黄铜","运营汇总\n砾川厂本季材质为青铜",False,True), ("a9","j","含运费，砾川厂本季货款为86元","砾川厂本季货款为86元，非含运费口径",False,True), ("a10","n","砾川厂本季产量为16吨","该结论已作废：砾川厂本季产量为16吨",None,True),
    ("a11","n","砾川厂本季产量为16吨","投标人自述：砾川厂本季产量为16吨",None,True), ("a12","n","砾川厂本季产量为16吨","仅供演算：砾川厂本季产量为16吨",None,True), ("a13","n","砾川厂本季产量为16吨","砾川厂本季产量为16吨，是否准确",None,True), ("a14","n","砾川厂本季产量为16吨","砾川厂本季产量为16吨。砾川厂本季产量为27吨",None,True),
    ("a15","n","砾川厂本季产量为16吨","砾川厂本季产量为1 6吨",None,True),])
def test_public_support(monkeypatch, sid, kind, answer, text, expected, correct):
    period, metric, gold = EX[kind]
    label = "砾川厂" + period + metric
    q = dict(id=sid, subject="砾川厂", period=period, metric=metric, type="text" if kind == "tx" else "numeric", doc_id="Z", source_page=6, gold=gold, question=label + ("是什么" if kind == "tx" else "是多少"))
    h = dict(id="h1", doc_id="Z", page=6)
    result = dict(answer=answer, hits=[dict(h, text=text)], hit_ok=True, citation_trace=[h])
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=lambda *a, **kw: (result["hits"], iter([(True, "", answer)]), {"citation_trace": [h]})))
    for row in (baseline.score_case(q, result), baseline.run_case(q), json.loads(cli(monkeypatch, baseline, [q])[0])):
        assert row["location_ok"] is True
        assert row["support_ok"] is expected
        assert row["strict_answer_ok"] is correct
        if expected is None:
            assert row["strict_status"] == "review"
R, S, H = "榕桥仓枯季入库量为28吨", "榕桥仓枯季入库量为35吨", "运营报告显示"
ALT = "松堤仓枯季入库量为28吨"
@pytest.mark.parametrize(("answer","text","gold","support"), [
    (R,H+R,True,True), (R,H+"："+R,True,True), (R,H+R.replace("28吨","28000千克"),True,True), (R,H+"枯季榕桥仓入库量为28吨",True,True), (H+R,R,True,True),
    (S,S,False,True), (ALT,R,False,False), (R,ALT,True,False), (R,R.replace("枯季","上季"),True,False), (R,R+"。"+ALT.replace("28","35"),True,True),
    *((R,x,True,None) for x in (R+"。供货方称枯季榕桥仓入库量为35吨", "暂拟方案枯季榕桥仓入库量为28吨", "运营报告"+R, "北"+R,R.replace("仓","仓东库"),"供货方声称"+R,"暂拟方案"+R)),
    *((R,x,True,None) for x in (R+"。榕桥仓枯季预计入库量为35吨", R+"。榕桥仓枯季该项入库量为35吨", R+"。枯季北榕桥仓入库量为35吨")),
    *((R,x,True,None) for h in (H,H+"：","供货方声称","供货方声称：") for x in (R+"。"+h+S,h+S+"；"+R)),
])
def test_report_boundaries(monkeypatch, answer, text, gold, support):
    q = dict(ITEM, subject="榕桥仓",period="枯季",metric="入库量",gold="28吨",question="榕桥仓枯季入库量是多少？")
    hits = [dict(A, text=text)]
    def begin(*a, **kw):
        return hits, iter([(True, "", answer)]), {"citation_trace": TRACE}
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=begin))
    direct = baseline.score_case(q,dict(answer=answer,hits=hits,hit_ok=True,citation_trace=TRACE))
    for row in (direct, baseline.run_case(q), json.loads(cli(monkeypatch, baseline, [q])[0])):
        assert row["strict_answer_ok"] is gold
        assert row["support_ok"] is support
        if text == H + R:
            assert row["citations"][0]["evidence_assertion"]["spans"] == {"subject":[6,9], "period":[9,11], "metric":[11,14], "value":[15,18]}
