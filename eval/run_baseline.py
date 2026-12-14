"""按网页的问答范围执行基线，分列旧规则、严格数值、扩窗证据、实际引用和拒答。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from answer_contract import REFUSAL_SENTENCE, OutputLimitError
from cite_check import check_cites, strip_cite_note
from eval import scoring as sc
from eval.refusal import refusal_intent
from project_env import ProjectEnvError, check_project_env, config_errors

_SOFT_PREFIXES = ("近", "约", "接近", "大约")
_REFUSE_MARKERS = ("拒", "无法回答", "不能回答", "无法得知", "无法确定", "无法确认", "无法得出",
    "不知道", "没有足够", "知识库中无", "知识库中没有", "未找到", "找不到", "不足以", "无法从给定", "无法从提供", "无法根据", "现有知识库", "给定证据",
)
_REFUSE_REGEXES = (re.compile(r"无法从.{0,24}证据"), re.compile(r"无法根据.{0,24}知识库"), re.compile(r"无法.{0,12}知识库.{0,16}回答"))
def _norm_text(s: str) -> str:
    return re.sub(r"""[,*_，\x60 \u3000“”"']""", "", s or "").replace("％", "%")
def _numbers(s: str) -> list[float]:
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
def numeric_match(gold: str, answer: str) -> bool:
    """仅保留旧数字命中口径供对照。"""
    g, a = _norm_text(gold), _norm_text(answer)
    prefix = next((p for p in _SOFT_PREFIXES if g.startswith(p)), "")
    g = g.removeprefix(prefix)
    if g and g in a:
        return True
    if "%" in g and "%" not in a and "百分之" not in answer:
        return False
    values = _numbers(g)
    if not values:
        return False
    differences = (abs(n - values[0]) for n in _numbers(a))
    return any(d < 0.01 or (prefix and d <= 1) for d in differences)
def _strip_list_prefix(part: str) -> str:
    s = re.sub(r"^[\(（]\d+[\)）]\s*", "", (part or "").strip())
    s = re.sub(r"^\d+[\.．、]\s*", "", s)
    return re.sub(r"^\d+\s*个\s*[:：]\s*", "", s).strip()
def text_match(gold: str, answer: str, groups: list[list[str]] | None = None) -> bool:
    a = _norm_text(answer)
    if groups:
        return all(any(_norm_text(x) in a for x in group if x) for group in groups)
    parts = [p for p in re.split(r"[、，,；;]", gold) if p.strip()]
    if len(parts) <= 1:
        return bool(_norm_text(gold)) and _norm_text(gold) in a
    return all(any(s and s in a for s in (_norm_text(p), _norm_text(_strip_list_prefix(p)))) for p in parts)
def refuse_match(hit_ok: bool, answer: str) -> bool:
    return not hit_ok or any(m in answer for m in _REFUSE_MARKERS) or any(rx.search(answer) for rx in _REFUSE_REGEXES)
def grade(item: dict, hit_ok: bool, answer: str) -> bool:
    t = item.get("type")
    if t == "numeric":
        return hit_ok and numeric_match(item["gold"], answer)
    if t == "text":
        return hit_ok and text_match(item["gold"], answer, item.get("must_include_any"))
    if t == "refuse":
        return refuse_match(hit_ok, answer)
    raise ValueError(f"未知 type: {t!r}（题 {item.get('id')}）")
def _safe_print(text: str) -> None:
    """Windows 控制台常是 GBK，PDF 切块里偶发特殊字符会 UnicodeEncodeError。"""
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.buffer.write((text + "\n").encode(enc, errors="replace"))

def _support(item, claim, text):
    source, reason = sc.extract_assertion(item, text, claim) if text.strip() else (None, "missing_evidence_text")
    content = sc.compare_assertions(claim, source, reason)
    basis, found = (claim or {}).get("basis", {}), (source or {}).get("basis", {})
    if not (basis or found):
        check = (None, "not_applicable")
    elif any(basis[k] != found[k] for k in basis.keys() & found.keys()):
        check = (False, "basis_mismatch")
    elif basis == found and content[0] is True:
        check = (True, "basis_matched")
    else:
        check = (None, "basis_unverified")
    return source, content, check
def citation_scores(item, case, answer, hits, claim=None, *, trace=...) -> dict:
    citations = sc.resolve_citations(answer or "", hits or [], trace)
    scope = sc.scope_error(case, hits)
    incomplete = hits is None or any(not h.get("id") for h in hits)
    targets = {sc.location_pair(t) for t in case["gold_targets"]}
    valid, extras, support, bases = [], [], [], []
    basis = (claim or {}).get("basis", {})
    matched = set()
    for cite in citations:
        location = sc.valid_location(cite, case, incomplete)
        valid.append(location)
        target = sc.location_pair(cite) in targets if location[0] else None
        if target:
            matched.add(sc.location_pair(cite))
        if location[0]:
            text = hits[cite["hit_rank"] - 1].get("text") or ""
            source, amount, basis_check = _support(item, claim, text)
            content = sc.combine(amount, basis_check)
            cite.update(evidence_assertion=source, evidence_basis=(source or {}).get("basis", {}))
        else:
            amount = content = (None, "missing_location")
            basis_check = (None, "not_applicable")
        bases.append(basis_check)
        if not target:
            extras.append(sc.combine(location, content))
        support.append(content)
        cite.update(valid=location[0], reason=location[1], is_target=target, content_reason=amount[1],
                    content_ok=amount[0], basis_ok=basis_check[0], basis_reason=basis_check[1],
                    support_ok=content[0], support_reason=content[1])
    if citations:
        located = sc.combine(*valid)
    elif trace is ...:
        located = (None, "missing_output") if answer is None else (False, "no_citation")
    else:
        located = (False, "no_citation") if isinstance(trace, list) else (None, "missing_trace")
    gold = sc.target_error(case)
    if gold is None:
        if not citations:
            gold = located
        elif targets <= matched:
            gold = (True, "matched")
        else:
            possible = all(any(
                c["valid"] is None and c["claimed_page"] in (page, None)
                and (c["claimed_doc_id"] or c["doc_id"] or doc) == doc for c in citations
            ) for doc, page in targets - matched)
            gold = (None, "missing_location") if possible else (False, "wrong_location")
    cited = sc.combine(located, gold, scope or (None, "not_applicable"))
    extra = sc.combine(*extras)
    supported = sc.combine(*support) if support else (None, located[1] if located[0] is None else "missing_citation")
    basis_result = sc.combine(*bases)
    if item.get("type") == "refuse":
        located = cited = gold = extra = supported = (None, "refusal")
    return {
        "citation_source": "tags" if trace is ... else "trace", "location_ok": located[0],
        "location_reason": located[1], **({} if trace is ... else {"citation_trace": trace}),
        "answer_assertion": claim, "answer_basis": basis, "basis_ok": basis_result[0], "basis_reason": basis_result[1],
        "citations": citations, "gold_citation_hit": gold[0], "gold_citation_reason": gold[1],
        "citation_hit": cited[0], "citation_reason": cited[1],
        "extra_citations_ok": extra[0], "extra_citations_reason": extra[1],
        "support_ok": supported[0], "support_reason": supported[1],
    }
def _run_status(case: dict, result: dict, hits: list | None, answer: str | None) -> str:
    if case["input_reason"]:
        return "missing_fields" if case["input_reason"] == "missing_type" else case["input_reason"]
    if not case["doc_ids"]:
        return "missing_scope"
    if result.get("finish_reason") == "length" or result.get("run_status") == "length":
        return "length"
    if result.get("run_status") in ("backend_error", "stream_error", "missing_fields", "invalid_stream"):
        return result["run_status"]
    if result.get("error"):
        return "backend_error"
    if answer is None or hits is None or not isinstance(result.get("hit_ok"), bool):
        return "missing_fields"
    if not answer.strip():
        return "empty_answer"
    if any(hit.get("invalid") for hit in hits):
        return "invalid_hits"
    if not result["hit_ok"] and not hits:
        return "no_evidence"
    return "refused" if refusal_intent(answer)[0] else "answered"
def _answer(item, state, body, scope, fact, reason) -> sc.Verdict:
    if state in {"stream_error", "backend_error", "invalid_stream", "empty_answer", "length"}:
        return False, state
    if not body.strip():
        return None, "missing_answer"
    if item["type"] == "refuse":
        intent = refusal_intent(body)
        if state in {"missing_fields", "missing_scope"}:
            intent = sc.combine(intent, (None, state))
        return sc.combine(intent, scope) if scope else intent
    if refusal_intent(body)[0]:
        return False, "no_answer"
    if item["type"] == "numeric":
        return sc.numeric_grade(item, fact, reason)
    if not item.get("gold"):
        return None, "missing_gold"
    if fact and fact["dimension"] == "text":
        same = fact["value"] == item["gold"]
        if not fact["metric"] and not item.get("metric") and same:
            return True, "verbatim"
        if fact["metric"] and all(fact[k] == (item.get(k) or "") for k in ("subject", "period", "metric")):
            return same, "field_matched" if same else "wrong_field_value"
    return None, "text_requires_review"
def score_case(item: dict, result: dict | None, *, dataset_version: str = "unknown") -> dict:
    case = sc.case_metadata(item, dataset_version, require_question=False)
    return _score(item, case, result)
def _score(item: dict, case: dict, result: dict | None) -> dict:
    item = {**(item if isinstance(item, dict) else {}), "type": case["type"]}
    result = result if isinstance(result, dict) else {}
    answer = result.get("answer") if isinstance(result.get("answer"), str) else None
    hits = sc.document_hits(result["hits"]) if isinstance(result.get("hits"), list) else None
    state = _run_status(case, result, hits, answer)
    hit_ok = result.get("hit_ok")
    body = strip_cite_note(answer or "")
    scope = sc.scope_error(case, hits)
    expanded = sc.evidence_hit(case, hits)
    issue = case["input_reason"]
    fact, reason = sc.extract_assertion(item, body)
    claim = (None, issue) if issue else _answer(item, state, body, scope, fact, reason)
    citation = citation_scores(item, case, body if answer is not None else None, hits, fact, trace=result.get("citation_trace", ...))
    measured = state in {"answered", "refused", "no_evidence", "invalid_hits"}
    legacy = None
    if measured and (case["type"] == "refuse" or isinstance(item.get("gold"), str)):
        try:
            legacy = grade(item, hit_ok, answer)
        except (TypeError, ValueError, AttributeError):
            legacy = None
    refusal: sc.Verdict = (None, "not_applicable")
    if case["type"] == "refuse":
        refusal = claim
        claim = strict = (None, "refusal")
    elif issue:
        strict = claim
    else:
        record = (None, state) if state in {"missing_fields", "missing_scope"} else (None, "not_applicable")
        if hit_ok is False:
            record = (False, "no_evidence")
        strict = sc.combine(
            claim, record, (citation["citation_hit"], citation["citation_reason"]),
            (citation["support_ok"], citation["support_reason"]),
        )
    fields = ("gold", "subject", "period", "unit", "metric", "must_include_any")
    report = check_cites(body, hits or [])
    return {
        **case, **{key: item.get(key) for key in fields}, **citation,
        "retrieve_query": result.get("retrieve_query"), "rewrite_method": result.get("rewrite_method"),
        "run_status": state, "answer": answer, "hit_ok": hit_ok, "hits": hits,
        "legacy_ok": legacy, "strict_answer_ok": claim[0], "answer_reason": claim[1],
        "strict_ok": strict[0], "strict_reason": strict[1], "strict_status": sc.status(strict),
        "refusal_ok": refusal[0], "refusal_reason": refusal[1], "refusal_status": sc.status(refusal),
        "raw_hit": None, "raw_reason": "unmeasured", "expanded_hit": expanded[0], "expanded_reason": expanded[1],
        "legacy_cite_ok": report["ok"] if measured else None, "cite_count": report["cite_count"],
        "unknown_cites": report["unknown_cites"], "page_mismatches": report["page_mismatches"],
    }
def _consume(case: dict) -> dict:
    if not case["doc_ids"] or case["input_reason"]:
        return {"run_status": "missing_fields"}
    try:
        from pipeline import begin_ask
        hits, stream, meta = begin_ask(case["question"], doc_id=case["doc_id"], doc_ids=case["doc_ids"])
    except ProjectEnvError:
        raise
    except Exception:
        return {"run_status": "backend_error"}
    result = {k: v for k, v in meta.items() if k in ("retrieve_query", "rewrite_method")
              and isinstance(v, str)} if isinstance(meta, dict) else {}
    pieces, hit_ok, no_hit_signal = [], bool(hits), False
    try:
        for ok, _, piece in stream:
            if no_hit_signal or not isinstance(ok, bool) or not isinstance(piece, str):
                result["run_status"] = "invalid_stream"
                break
            if not ok:
                hit_ok = False
                if hits == [] and not pieces and not piece:
                    no_hit_signal = True
                    continue
                result["run_status"] = "invalid_stream"
                break
            if piece:
                pieces.append(piece)
    except ProjectEnvError:
        raise
    except OutputLimitError:
        result["run_status"] = "length"
    except Exception:
        result["run_status"] = "stream_error"
    if no_hit_signal and not result.get("run_status") and not result.get("error"):
        pieces.append(REFUSAL_SENTENCE)
    if isinstance(meta, dict) and "citation_trace" in meta:
        result["citation_trace"] = meta["citation_trace"]
    return {**result, "hit_ok": hit_ok, "answer": "".join(pieces), "hits": hits}
def run_case(item: dict, *, dataset_version: str = "unknown", types=None, ids=None) -> dict:
    case = sc.case_metadata(item, dataset_version, types=types, ids=ids)
    return _score(item, case, _consume(case))
def summarize(rows: list[dict]) -> dict:
    facts = [row for row in rows if row["type"] != "refuse"]
    refusals = [row for row in rows if row["type"] == "refuse"]
    metrics = (
        "strict_answer_ok", "strict_ok", "expanded_hit", "citation_hit", "raw_hit",
        "support_ok", "location_ok", "basis_ok", "gold_citation_hit", "extra_citations_ok",
    )
    return {
        "settlement": sc.settlement(row["refusal_status"] if row["type"] == "refuse" else row["strict_status"] for row in rows),
        "run_status": dict(Counter(row["run_status"] for row in rows)),
        "strict_status": dict(Counter(row["strict_status"] for row in facts)),
        "refusal_status": dict(Counter(row["refusal_status"] for row in refusals)),
        "legacy_ok": sc.counts(rows, "legacy_ok"),
        "legacy_by_type": {kind: sc.counts([row for row in rows if row["type"] == kind], "legacy_ok")
            for kind in sorted({row["type"] for row in rows}, key=str) },
        "refusal_ok": sc.counts(refusals, "refusal_ok"),
        **{key: sc.counts(facts, key) for key in metrics},
    }
def main() -> None:
    parser = argparse.ArgumentParser(description="FinRAG 问答基线")
    parser.add_argument("--types", default="numeric,text,refuse")
    parser.add_argument("--ids", default="")
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("baseline_questions.json"))
    args = parser.parse_args()
    check_project_env()
    types, ids = set(map(str.strip, args.types.split(","))), {i.strip() for i in args.ids.split(",") if i.strip()}
    payload = args.dataset.read_bytes()
    version = hashlib.sha256(payload).hexdigest()
    directory = Path(__file__).with_name("runs")
    directory.mkdir(exist_ok=True)
    path = directory / f"{datetime.now():%Y%m%d_%H%M%S_%f}.jsonl"
    rows = []
    with path.open("w", encoding="utf-8") as out:
        for index, item in enumerate(json.loads(payload), 1):
            row = run_case(item, dataset_version=version, types=types, ids=ids)
            row["input_index"] = index
            rows.append(row)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            _safe_print(f"{row['id']} {row['question']}\n金标={row['gold']} "
                        f"目标={row['gold_targets']} 状态={row['run_status']}\n{row['answer']}")
            for hit in row["hits"] or []:
                _safe_print(f"[{hit.get('id')}] 文档={hit.get('doc_id')} 页={hit.get('page')} " f"{hit.get('text', '')}")
            _safe_print(f"旧规则={row['legacy_ok']} 严格={row['strict_ok']} "
                        f"依据={row['strict_reason']} 引用={row['citation_hit']} 拒答={row['refusal_ok']}")
    _safe_print(json.dumps(summarize(rows), ensure_ascii=False))
    _safe_print(f"jsonl: {path}")
if __name__ == "__main__":
    with config_errors(__name__):
        main()
