"""用合成输出和内存后端验证评测状态、证据与切块配置。"""
import io
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from answer_contract import REFUSAL_SENTENCE
from eval import run_baseline as qa
from eval import run_chunk_ablation as chunk
from eval import run_retrieval_ablation as rank
from eval.scoring import combine

FACT = dict(id="trial", type="numeric", question="青队上期金额？", doc_id="P", source_page=4, gold="36万元", subject="青队", period="上期")
REFUSE = dict(id="unknown", type="refuse", question="未披露的事项？", doc_id="P")
CLAIM = "青队上期金额为36万元"
A = dict(id="one", doc_id="P", page=4, text=CLAIM)
B = dict(id="two", doc_id="Q", page=9, text=CLAIM)
TAG, SECOND = "[one p.4]", "[two p.9]"
def score(answer, hits=(A,), item=FACT, **fields):
    return qa.score_case(item, dict(answer=answer, hits=list(hits), hit_ok=bool(hits)) | fields)
def pipeline(monkeypatch, hits, stream, **meta):
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=lambda *a, **kw: (hits, iter(stream), meta)))
@pytest.mark.parametrize("pieces", [[], [(True, "推理片段", "")], [(True, "", "   ")]])
def test_empty_generation_is_not_a_refusal(monkeypatch, pieces):
    pipeline(monkeypatch, [A], iter(pieces))
    row = qa.run_case(REFUSE)
    assert row["refusal_ok"] is False
    assert not row["answer"].strip()
    assert row["run_status"] == "empty_answer"
    assert row["refusal_reason"] == score(row["answer"], item=REFUSE)["refusal_reason"]
def test_only_explicit_no_hit_signal_yields_web_refusal(monkeypatch):
    pipeline(monkeypatch, [], iter([(False, "", "")]))
    row = qa.run_case(REFUSE)
    assert row["answer"] == REFUSAL_SENTENCE
    assert row["refusal_ok"] is True
    assert row["run_status"] == "no_evidence"
    pipeline(monkeypatch, [], iter(()))
    empty = qa.run_case(REFUSE)
    assert empty["refusal_ok"] is False
    assert empty["answer"] == ""
@pytest.mark.parametrize(("item", "partial"), [(FACT, ""), (FACT, CLAIM + TAG), (REFUSE, REFUSAL_SENTENCE)])
def test_stream_error_cannot_pass_or_stop_a_batch(monkeypatch, item, partial):
    def interrupted():
        if partial:
            yield True, "", partial
        raise RuntimeError("private_detail")
    pipeline(monkeypatch, [A], interrupted())
    row = qa.run_case(item)
    assert row["answer"] == partial
    assert row["run_status"] == "stream_error"
    assert "private_detail" not in json.dumps(row)
    key = "refusal_ok" if item == REFUSE else "strict_ok"
    assert row[key] is False
    assert qa.score_case(item, row)[key] is False
    assert row["legacy_ok"] is not True
def test_begin_failure_and_incomplete_result(monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("unavailable")
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=fail))
    assert qa.run_case(FACT)["run_status"] == "backend_error"
    row = qa.score_case(REFUSE, {"hits": [], "hit_ok": False})
    assert row["run_status"] == "missing_fields"
    assert row["refusal_ok"] is None
    assert qa.score_case(FACT, None)["strict_status"] == "missing"
@pytest.mark.parametrize(("text", "expected"), [("材料未披露相关信息，无法确认。", True), ("记录中没有相关数据，因此无法回答", True), ("不知道", True), ("无法确定", True), ("无法确定，但数额至少有36万元", False), ("材料未披露相关信息，青队仍在增长，无法确认", False),])
def test_refusal_semantics_match_stream(monkeypatch, text, expected):
    pipeline(monkeypatch, [A], iter([(True, "", text)]))
    assert qa.run_case(REFUSE)["refusal_ok"] is expected
    assert score(text, item=REFUSE)["refusal_ok"] is expected
@pytest.mark.parametrize("bad", [None, 42, "not a hit", [], {"id": [], "doc_id": {}, "page": "?"}])
def test_invalid_records_do_not_promote_other_ranks(monkeypatch, bad):
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=lambda *a, **kw: [bad, A]))
    row = rank.run_case(FACT, k=1)
    assert row["vector"] is None
    assert len(row["vector_hits"]) == 1
    assert row["vector_reason"]
    pipeline(monkeypatch, [bad, A], iter([(True, "", CLAIM + TAG)]))
    row = qa.run_case(FACT)
    assert row["strict_ok"] is None
    assert row["hits"][1]["id"] == "one"
    assert row["expanded_reason"]
    json.dumps(row)
def test_retrieval_failure_is_local_to_one_mode(monkeypatch):
    def retrieve(q, **kwargs):
        if kwargs["mode"] == "vector":
            raise RuntimeError
        return None if kwargs["mode"] == "rrf" else [A]
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=retrieve))
    row = rank.run_case(FACT, k=2)
    assert row["vector_reason"] == "backend_error"
    assert row["rrf"] is None
    assert row["bm25"] is True
@pytest.mark.parametrize(("item", "answer", "hits"), [(dict(FACT, type="text"), "需要复核的陈述", [A]), (dict(FACT, period=None), CLAIM, [A]),
    (dict(FACT, source_page=None), CLAIM, [A]), (FACT, "可能有波动[one p.5]", [A]), (FACT, CLAIM + "[one p.5]", [A, {}]), (dict(FACT, subject=None), "无法判读" + TAG, [A, B]), (dict(FACT, type="text"), "一般文字" + SECOND, [B]),
    (FACT, "青队上期金额为91万元" + TAG, [dict(A, doc_id=None)]),])
def test_known_failure_beats_ungraded_dimensions(item, answer, hits):
    row = score(answer, hits, item)
    assert row["strict_ok"] is False
    assert row["strict_status"] == "failed"
    assert qa.summarize([row])["strict_ok"]["scored"] == 1
def test_missing_and_semantic_review_are_distinct():
    missing, review = score(CLAIM + TAG, item=dict(FACT, period=None)), score("青队上期金额可能为36万元" + TAG)
    assert missing["strict_status"] == "missing"
    assert review["strict_status"] == "review"
    assert qa.summarize([missing, review])["strict_status"] == {"missing": 1, "review": 1}
@pytest.mark.parametrize(("text", "support"), [("青队上期金额为37万元", False), ("青队上期金额不是36万元", False), ("蓝队上期金额为36万元", False), ("讨论了后续安排", None), ("", None),
    ("上期青队金额为360,000元", True), ("青队上期比例为36万元", None), ("不得表述为" + CLAIM, None),])
def test_location_is_not_support(text, support):
    row = score(CLAIM + TAG, [dict(A, text=text)])
    assert row["citation_hit"] is True
    assert row["strict_ok"] is support
    assert row["support_ok"] is support
    assert row["citations"][0]["support_ok"] is support
@pytest.mark.parametrize(("second", "extra", "expected"), [("[two p.8]", B, False), (SECOND, dict(B, text="青队上期金额为12万元"), False), (SECOND, dict(B, text="另有附录"), None), ("[lost p.9]", B, False),])
def test_each_additional_citation_is_checked(second, extra, expected):
    row = score(CLAIM + TAG + second, [A, extra], dict(FACT, doc_ids=["P", "Q"], gold_doc_id="P"))
    assert row["strict_ok"] is expected
    assert row["gold_citation_hit"] is True
    assert row["extra_citations_ok"] is expected
    assert len(row["citations"]) == 2
def test_multi_target_pairs_are_not_flattened(monkeypatch):
    item = dict(FACT, doc_ids=["P", "Q"], gold_targets=[{"doc_id": "P", "page": 4}, {"doc_id": "Q", "page": 9}, ])
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=lambda *a, **k: [A, B]))
    assert rank.run_case(item, k=1)["rrf"] is False
    assert rank.run_case(item, k=2)["rrf"] is True
    assert score(CLAIM + TAG, [A, B], item)["citation_hit"] is False
    assert score(CLAIM + TAG + SECOND, [A, B], item)["strict_ok"] is True
    assert score(CLAIM + TAG + SECOND, [A, B], dict(item, doc_ids=["P"]))["strict_ok"] is False
    swap = [dict(A, doc_id="Q"), dict(B, doc_id="P")]
    assert score(CLAIM + TAG + SECOND, swap, item)["expanded_hit"] is False
@pytest.mark.parametrize(("gold", "answer", "expected"), [(f"{10**28}元", f"{10**28 + 1}元", False), (f"{10**28 + 1}元", f"{10**28 + 1}元", True),
    ("3.6万件", "36,000件", True), ("3.6万件", "36000台", False), ("2.5吨", "2500千克", True), ("4千人", "4000人", True), ("6.25%", "62.5‰", True), ("6.25%", "6.25个百分点", False), ("3.6万件", "36000", None), ("18", "18", None),])
def test_exact_values_and_dimensions(gold, answer, expected):
    item, text = dict(FACT, metric="指标", gold=gold), "青队上期指标为"
    row = score(text + answer + TAG, [dict(A, text=text + gold)], item)
    assert row["strict_answer_ok"] is expected
    assert row["strict_ok"] is expected
@pytest.mark.parametrize(("answer", "expected"), [("青队上期金额不是36万元，而是360000元", False), ("青队上期金额并非12万元，而是36万元", True), ("青队上期金额不是36万元，是36万元", False), ("青队上期金额为36万元，青队上期金额为52万元", None),])
def test_conflicting_and_corrected_amounts(answer, expected):
    assert score(answer + TAG)["strict_ok"] is expected
KEYS = ("FINRAG_CHUNK_MODE", "FINRAG_CHUNK_SIZE", "FINRAG_CHUNK_OVERLAP")
@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv(KEYS[0], "prior")
    monkeypatch.setenv(KEYS[1], "311")
    monkeypatch.delenv(KEYS[2], raising=False)
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=lambda *a, **kw: [A]))
    return tuple(os.getenv(key) for key in KEYS)
def test_parallel_configs_cannot_overlap(monkeypatch, config):
    first, competing, inside, observed = Event(), Event(), Event(), {}
    def rebuild():
        if os.getenv(KEYS[0]) == "fixed":
            first.set()
            assert competing.wait(3)
            inside.wait(0.2)
            observed["first"] = tuple(os.getenv(k) for k in KEYS)
        else:
            inside.set()
            observed["second"] = tuple(os.getenv(k) for k in KEYS)
        return 1
    def run(mode, size):
        if mode != "fixed":
            competing.set()
        return chunk.run_one_config(mode=mode, size=size, overlap=11, label=mode, items=[FACT], k=1)
    monkeypatch.setattr(chunk, "_rebuild_indexes", rebuild)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(run, "fixed", 321)
        assert first.wait(3)
        b = pool.submit(run, "recursive", 654)
        a.result(timeout=5)
        b.result(timeout=5)
    assert observed["first"] == ("fixed", "321", "11")
    assert observed["second"] == ("recursive", "654", "11")
    assert tuple(os.getenv(k) for k in KEYS) == config
@pytest.mark.parametrize("fail_at", [1, 3, "exit"])
def test_cli_restores_environment_even_when_rebuild_fails(monkeypatch, config, fail_at):
    from contextlib import contextmanager

    seen = []
    original = chunk._isolated_environment

    @contextmanager
    def interrupted_exit():
        with original():
            yield
        if fail_at == "exit" and len(seen) == 3:
            assert tuple(os.getenv(k) for k in KEYS) == config
            raise RuntimeError("simulated")

    monkeypatch.setattr(chunk, "_isolated_environment", interrupted_exit)
    def rebuild():
        seen.append(tuple(os.getenv(k) for k in KEYS))
        if len(seen) == fail_at:
            os.environ[KEYS[1]] = "modified"
            raise RuntimeError("simulated")
        return 1
    monkeypatch.setattr(chunk, "_rebuild_indexes", rebuild)
    monkeypatch.setattr(sys, "argv", ["eval"])
    monkeypatch.setattr(Path, "read_bytes", lambda p: json.dumps([FACT]).encode())
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: pytest.fail("unexpected output"))
    with pytest.raises(RuntimeError, match="simulated"):
        chunk.main()
    assert tuple(os.getenv(k) for k in KEYS) == config
    assert len(seen) == (3 if fail_at == "exit" else fail_at)
def test_completed_no_hit_signal_cannot_hide_a_late_error(monkeypatch):
    def interrupted():
        yield False, "", ""
        raise RuntimeError
    pipeline(monkeypatch, [], interrupted())
    row = qa.run_case(REFUSE)
    assert row["refusal_ok"] is False
    assert row["run_status"] == "stream_error"
    assert row["answer"] == ""
@pytest.mark.parametrize("answer", ["青队上期金额为8万元", "青队上期金额不是36万元", "青队上期金额可能为36万元",])
def test_matching_evidence_does_not_endorse_wrong_or_uncertain_answers(answer):
    row = score(answer + TAG)
    assert row["citation_hit"] is True
    assert row["support_ok"] is not True
    assert row["citations"][0]["support_ok"] is not True
@pytest.mark.parametrize(("answer", "expected"), [("仓储", True), ("仓储或运输", None), ("不是仓储", None),])
def test_literal_text_claim_and_manual_review(answer, expected):
    row = score(answer + TAG, [dict(A, text="仓储")], dict(FACT, type="text", gold="仓储"))
    assert row["support_ok"] is expected
    assert row["strict_ok"] is expected
def cli_rows(monkeypatch, items):
    output = io.StringIO()
    monkeypatch.setattr(sys, "argv", ["eval"])
    monkeypatch.setattr(Path, "read_bytes", lambda p: json.dumps(items).encode())
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)
    monkeypatch.setattr(Path, "open", lambda *a, **kw: output)
    monkeypatch.setattr(output, "close", lambda: None)
    qa.main()
    return [json.loads(line) for line in output.getvalue().splitlines()]
def test_cli_keeps_following_rows_after_invalid_output(monkeypatch):
    def begin(q, **kwargs):
        hits = [dict(A, id=object()), None] if q == "bad" else [A]
        return hits, iter([(True, "", CLAIM + TAG)]), {}
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=begin))
    first, second = cli_rows(monkeypatch, [dict(FACT, question="bad"), FACT])
    assert first["run_status"] == "invalid_hits"
    assert first["strict_ok"] is None
    assert second["strict_ok"] is True
def test_explicit_wrong_page_is_decisive_even_if_hit_page_is_missing():
    row = score("数字尚需核对[one p.6]", [dict(A, page=None)])
    assert row["strict_ok"] is False
def test_unknown_scope_never_passes_a_mixed_citation():
    row = score(CLAIM + TAG + SECOND, [A, dict(B, text="内容未定")], dict(FACT, doc_ids=["P", "Q"], gold_doc_id="P"))
    assert row["gold_citation_hit"] is True
    assert row["strict_status"] == "review"
def test_multiple_interpretations_are_not_collapsed():
    item = dict(FACT, metric="比例", gold="百分之三")
    assert score("青队上期比例为3%" + TAG, item=item)["strict_ok"] is None
    number, hit = dict(item, gold="百分之3"), dict(A, text="青队上期比例为百分之3")
    assert score("青队上期比例为3%" + TAG, [hit], number)["strict_ok"] is True
@pytest.mark.parametrize("absent", ["hit_ok", "hits"])
def test_known_wrong_value_survives_missing_result_fields(absent):
    result = {k: v for k, v in dict(hit_ok=True, hits=[A], answer="青队上期金额为26万元" + TAG).items() if k != absent}
    row = qa.score_case(FACT, result)
    assert row["strict_ok"] is False
    assert row["strict_reason"] == "wrong_value_or_unit"
def test_mutually_exclusive_qualifiers_need_review():
    row = score("不含税，" + CLAIM + "，含税" + TAG)
    assert row["strict_status"] == "review"
@pytest.mark.parametrize("text", ["信息不足，无法判断。", "无法从资料中确认。", "暂无法确定。"])
def test_other_scoped_refusals(text):
    assert score(text, item=REFUSE)["refusal_ok"] is True
def test_missing_type_does_not_trigger_generation(monkeypatch):
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=lambda *a, **k: pytest.fail("backend")))
    item = {key: value for key, value in FACT.items() if key != "type"}
    assert qa.run_case(item)["run_status"] == "missing_fields"
    assert score(CLAIM + TAG, item=item)["strict_status"] == "missing"
@pytest.mark.parametrize("flag", ["refusal", True, {"reason": "passed"}, ["ok"]])
def test_rank_metadata_is_untrusted(monkeypatch, flag):
    wrong = dict(A, page=8, invalid=flag, rank=-4)
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=lambda *a, **k: [wrong, A]))
    assert rank.run_case(FACT, k=1)["vector"] is False
    assert rank.run_case(FACT, k=2)["vector"] is True
    assert score(CLAIM + TAG, [dict(A, invalid=flag)])["strict_ok"] is True
    assert combine((None, "refusal"), (None, "not_applicable"))[0] is None
@pytest.mark.parametrize(("reply", "expected"), [("现有材料未说明季度开支，因此暂无法确定。", True), ("无法确认开支，报告里没有列明相关金额。", True), ("根据手头资料，无法判断年度结余。", True), ("资料未说明是否盈利，因此暂无法判断。", True), ("因为缺少证据，无法确定月度增幅。", True),
    ("供货量为9件。具体原因不清楚", False), ("年度亏损已达十万元，后续无法确认", False), ("材料显示总量为9台无法判断原因", False), ("资料缺失，无法得知", True), ("资料未给出相关依据，不能断定", True), ("结果不好说", None), ("青队已经盈利，但结余无法确定", False),
    ("青队上期金额为36万元，其他无法确定", False), ("本月产量37 kg，余量暂无法确定", False), ("关于亏损，报告未说明，因此无法判断", True), ("材料未披露净利润，暂时无法作答", True),])
def test_topic_does_not_reverse_refusal_intent(reply, expected):
    assert score(reply, item=REFUSE)["refusal_ok"] is expected
    if expected is False:
        assert score(reply, [None], REFUSE)["refusal_ok"] is False
        assert qa.score_case(REFUSE, {"answer": reply, "hits": None})["refusal_ok"] is False
@pytest.mark.parametrize(("left", "right", "expected"), [("含税", "含税", True), ("未含税", "含税", False), ("含税", "", None), ("", "不含运费", None), ("含运费", "不含运费", False), ("未含运费", "不含运费", True),])
def test_basis_is_independent_of_amount(left, right, expected):
    row = score(left + "，" + CLAIM + TAG, [dict(A, text=CLAIM + "，" + right)])
    assert row["strict_answer_ok"] is True
    assert row["basis_ok"] is expected
    assert row["strict_ok"] is expected
@pytest.mark.parametrize("value", ["3 6万元", "3[one p.4]6万元", "3\n6万元"])
def test_distinct_tokens_cannot_be_joined(value):
    assert score("青队上期金额为" + value + TAG)["strict_ok"] is not True
    assert score(CLAIM + TAG, [dict(A, text="青队上期金额为" + value)])["strict_ok"] is not True
@pytest.mark.parametrize(("gold", "amount", "expected"), [("36万元", "360000 元", True), ("1.5 kg", "1500 g", True),
    ("1.5 MW", "1500 kW", True), ("1 MW", "1 mW", False), ("23未知", "23未知", None), ("800 GWh", "800000 MWh", True),])
def test_unique_statement_with_context_and_units(gold, amount, expected):
    item, prefix = dict(FACT, metric="指标", gold=gold), "青队上期指标为"
    hit = dict(A, text="以下为统计记录。"+prefix+gold+"。其余内容见附表。")
    row = score("根据记录，" + prefix + amount + TAG, [hit], item)
    assert row["strict_ok"] is expected
@pytest.mark.parametrize("lead", ["附件二中的表格。", "摘录编号19。", "经营概况：", "本段为报表摘要。", "统计摘要\n", "归档编号 505："])
def test_evidence_intro_is_not_a_claim(lead):
    item, value = dict(FACT, metric="规模", gold="15吨"), "青队上期规模为15吨"
    assert score(value + TAG, [dict(A, text=lead + value)], item)["strict_ok"] is True
    assert score("统计汇总：" + value + TAG, [dict(A, text=lead + value)], item)["strict_ok"] is True
@pytest.mark.parametrize(("gold", "answer", "text", "correct", "supported"), [(None, "17万元", "170000 元", None, True), ("19万元", "17万元", "17万元", False, True),
    ("17万元", "17万元", "18万元", True, False), (None, "17万元", "19万元", None, False),
    ("17万元", "17万元", "金额17万元", True, None), ("2.5%", "25‰", "2.5%", True, True), ("0.7吨", "700千克", "0.7吨", True, True), ("2万元", "2万元", "2", True, None), ])
def test_independent_assertions(gold, answer, text, correct, supported):
    start, item = "森团本季指标为", dict(FACT, gold=gold, metric="指标", subject="森团", period="本季")
    row = score(start + answer + TAG, [dict(A, text="统计摘要：" + start + text)], item)
    assert row["strict_answer_ok"] is correct
    assert row["support_ok"] is supported
    assert row["citations"][0]["content_reason"]
    assert score(start + answer + TAG, [dict(A, text=start + answer)], dict(item, subject="森", metric="团指标"))["strict_ok"] is not True
    assert row["strict_ok"] is (False if False in (correct, supported) else correct and supported)
@pytest.mark.parametrize(("text", "supported"), [("报表摘要：" + CLAIM, True), ("公告明确否认：" + CLAIM, None), ("转述待核：" + CLAIM, None),
    ("蓝队上期金额为4万元。" + CLAIM, True), (CLAIM + "；青队上期金额为4万元", None), ("并非：" + CLAIM, None), ("下列描述已被推翻：" + CLAIM, None), (CLAIM + "，但青队上期金额为9万元", None), ("并非事实：" + CLAIM, None), ("青队上期金额为36万元。这一说法已被否认", None), ])
def test_local_qualification_and_conflict(text, supported):
    assert score(CLAIM + TAG, [dict(A, text=text)])["support_ok"] is supported
    assert score("不 含税，" + CLAIM + TAG, [dict(A, text="含税，" + CLAIM)])["strict_ok"] is False
    assert score("不 含税，" + CLAIM + TAG, [dict(A, text="不含税，" + CLAIM)])["strict_ok"] is True
@pytest.mark.parametrize(("gold", "supported"), [("靛青", True), ("靛青", False), (None, True), ("黄", True)])
def test_short_field(gold, supported):
    item = dict(FACT, type="text", metric="颜色", gold=gold)
    text = "青队上期颜色为" + ("靛青" if supported else "粉色")
    row = score("青队上期颜色为靛青" + TAG, [dict(A, text=text)], item)
    assert row["support_ok"] is supported
    assert row["strict_ok"] is (None if gold is None else supported and gold == "靛青")
    titled = score("青队上期颜色为靛青" + TAG, [dict(A, text="统计摘要：" + text)], item)
    assert titled["support_ok"] is supported
    assert score("靛青" + TAG, [dict(A, text="靛青")], item)["strict_ok"] is not True
@pytest.mark.parametrize(("reply", "expected"), [("本月库存是否达到51箱无法确认", True), ("无法确认本月库存是否达到51箱", True),
    ("本月库存是否达到51箱，尚无法确认", True), ("资料未记录理由却确认存量51箱，所以原因不清楚", False), ("资料没有给出理由：数量51箱，因此细节无法确定", False), ("资料未说明原因而库存已达51箱，原因无法判断", False), ("记录没有给出缘由但明确月产51箱，详情无法判断", False), ("资料未载原因仍确认数量为51箱无法核实原因", False), ])
def test_predicate_scope(reply, expected):
    assert score(reply, item=REFUSE)["refusal_ok"] is expected
    if expected is False:
        assert score(reply, [None], REFUSE)["refusal_ok"] is False
@pytest.mark.parametrize(("hits", "flag", "strict"), [([], False, False), (None, None, None), ([A], None, None)])
def test_answer_grade_is_separate_from_backend(hits, flag, strict):
    result = dict(answer=CLAIM + TAG, hits=hits, hit_ok=flag)
    row = qa.score_case(FACT, result)
    assert row["strict_answer_ok"] is True
    assert row["strict_ok"] is strict
    assert score(CLAIM + "[x p.4]", [dict(A, id="i_x")], dict(FACT, doc_id=None))["location_ok"] is None
@pytest.mark.parametrize(("text","question"), [("记录未披露缘由仅载货重为37吨，缘由无法确认",False), ("记录未披露缘由，货重为37吨，缘由无法确认",False), ("记录未披露缘由，仅载货重为37吨，缘由无法确认",False), ("无法判断货重为37吨是否属实",True), ("货重为37吨是否属实，无法判断",True),
    ("报告未说明原因只记载客流为90人，原因无法确定",False), ("客流达到90人是否属实，无法确定",True), ])
@pytest.mark.parametrize("hits", [[dict(id="h1",doc_id="Z",page=6,text="概览")], [None], None])
def test_refusal_clause_scope(text, question, hits):
    q = dict(id="y",doc_id="Z",type="refuse",question="货重变化的原因")
    row = qa.score_case(q, dict(answer=text, hits=hits, hit_ok=True, citation_trace=[]))
    expected = (True if hits and hits[0] else None) if question else False
    assert row["refusal_ok"] is expected
@pytest.mark.parametrize(("lead","tail","expected"), [("已被证伪：","",None), ("报表摘要：","，非含税口径",False), ("营业概览：","，含税",True), ("上期记录：蓝队旺季金额为5万元，不含税。","，含税",True), ("可能成立的假设：","，含税",None), ])
def test_local_basis_and_offsets(lead, tail, expected):
    fact = "青队旺季金额为36万元"
    row = score("含税，" + fact + TAG, [dict(A, text=lead + fact + tail)], dict(FACT, period="旺季"))
    assert row["support_ok"] is expected
    if expected is not None:
        detail = row["citations"][0]["evidence_assertion"]
        assert detail["span"] == [len(lead),len(lead)+len(fact)]
        assert detail["basis"]["税"] is expected
        assert row["answer_assertion"]["span"] == [3,3+len(fact)]
@pytest.mark.parametrize("who", ["但溪仓","上月湾仓","然而港"])
def test_entity_before_period(who):
    item = dict(FACT,subject=who,period="枯季",metric="入库量",gold="28吨")
    for head in (who+"枯季","枯季"+who):
        s = head+"入库量为28吨"
        assert score(s+TAG,[dict(A,text=s)],item)["strict_ok"] is True
    assert score("溪仓枯季入库量为28吨"+TAG,[dict(A,text="但溪仓枯季入库量为28吨")],dict(item,subject="溪仓"))["support_ok"] is None
