"""Tutor 评测 runner：跑独立教学题集，分开看「答对 / 证据命中 / 工具调用」。

这不是 /ask 的 34 题：/ask 衡量单轮 RAG 事实题；Tutor 题集衡量
「会不会先检索、会不会打开原文、会不会按书内证据回答」。
题集在 tutor_questions.json，金标是人工核对的关键词 + 页码。

用法（推荐在容器里跑，容器内 Chroma/data 最完整）：

  docker compose cp eval/tutor_questions.json api:/app/eval/
  docker compose cp eval/run_tutor_eval.py api:/app/eval/
  docker compose exec -T api python eval/run_tutor_eval.py --limit 5

  docker compose exec -T api python eval/run_tutor_eval.py
  docker compose exec -T api python eval/run_tutor_eval.py --ids t003,t005
  docker compose exec -T api python eval/run_tutor_eval.py --category 精力管理

结果写 eval/runs/tutor_<时间戳>.jsonl 和同名前缀的 _summary.json。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from project_env import startup_environment

with startup_environment(__name__, override=False):
    from eval import tutor_evidence
    from eval.answer_checks import location_status
    from eval.date_checks import fact_review
    from eval.selection import select_cases
    from eval.tutor_calls import run_case
    from eval.tutor_evidence import audit_citations
    from eval.tutor_evidence import evidence_ok as evidence_ok
    from tutor_agent import run_tutor

_CITE_RE = re.compile(r"\[[^\]]+?\s+p\.\s*\d+\]")


def answer_ok(item: dict, answer: str) -> bool:
    """按题集约定判分：text 关键词全覆盖；refuse 必须明确拒答。

    `must_include_any` 是可选同义词组：每组至少命中一个，避免把
    「突破极限」和「越过/超出极限」误判成答错。
    """
    if item.get("type") == "refuse":
        return tutor_evidence.refused(answer)
    return tutor_evidence.keywords_ok(item, answer)


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        sys.stdout.buffer.write((text + "\n").encode(enc, errors="replace"))


def main() -> None:
    parser = argparse.ArgumentParser(description="FinRAG Tutor 评测")
    parser.add_argument("--ids", default="", help="逗号分隔题号；空=全部")
    parser.add_argument("--category", default="", help="只跑某个分类")
    parser.add_argument("--limit", type=int, default=0, help="最多跑几题")
    parser.add_argument(
        "--timeout-note",
        action="store_true",
        help="只打印题集，不调用模型（用于检查题集）",
    )
    args = parser.parse_args()

    qpath = Path(__file__).with_name("tutor_questions.json")
    raw = qpath.read_text(encoding="utf-8")
    items = json.loads(raw)
    if args.category:
        items = [x for x in items if x.get("category") == args.category]
    items = select_cases(items, args.ids, args.limit)
    if not items:
        _safe_print("未评测：题目为空、编号重复或选择不完整。")
        raise SystemExit(1)
    if args.timeout_note:
        for item in items:
            _safe_print(
                f"{item['id']}\t{item['category']}\t{item['type']}\t"
                f"{item['doc_id']}\t{item['question']}"
            )
        return

    runs_dir = Path(__file__).with_name("runs")
    runs_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_path = runs_dir / f"tutor_{stamp}.jsonl"
    summary_path = runs_dir / f"tutor_{stamp}_summary.json"

    total = 0
    answer_ok_n = 0
    evidence_ok_n = 0
    strict_ok_n = 0
    tool_ok_n = 0
    by_category: dict[str, list[int]] = {}

    with jsonl_path.open("w", encoding="utf-8") as out:
        for item in items:
            total += 1
            q = item["question"]
            _safe_print("=" * 72)
            _safe_print(f"{item['id']} [{item['category']}] {item['type']}")
            _safe_print(q)
            status, answer, hits, calls = run_case(run_tutor, q, doc_id=item.get("doc_id"))
            a_ok = status == "ok" and answer_ok(item, answer)
            declared = item.get("type") == "refuse" or item.get("must_include") or item.get("must_include_any")
            checked = status == "ok" and declared
            location = location_status(item, hits) if status == "ok" else "unmeasured"
            e_ok = location in {"exempt", "matched"}
            citation, cited = audit_citations(item, answer, hits, calls.windows) if status == "ok" else ("unmeasured", [])
            review = fact_review(item["question"], answer, cited)
            excerpt = tutor_evidence.excerpt_check(item, cited, calls.windows)
            strict = a_ok and e_ok and not any(review.values()) and excerpt != "missing" and citation in {"matched", "exempt", "unmeasured"}
            tool_ok = status == "ok" and "search_book" in (calls.tools or [])
            citations = _CITE_RE.findall(answer)
            pages = [h.get("page") for h in hits]

            if a_ok:
                answer_ok_n += 1
            if e_ok:
                evidence_ok_n += 1
            if strict:
                strict_ok_n += 1
            if tool_ok:
                tool_ok_n += 1
            bucket = by_category.setdefault(item["category"], [0, 0])
            bucket[1] += 1
            if strict:
                bucket[0] += 1

            _safe_print(
                f"answer_ok={a_ok} evidence_ok={e_ok} strict={strict} "
                f"tool_ok={tool_ok} status={status} {calls.summary()} citations={len(citations)}"
            )
            _safe_print(f"pages={pages}")
            _safe_print("--- answer ---")
            _safe_print(answer[:1200] if answer else "(空)")

            out.write(
                json.dumps(
                    {
                        "id": item["id"],
                        "category": item["category"],
                        "type": item["type"],
                        "doc_id": item.get("doc_id"),
                        "question": q,
                        "answer_ok": a_ok,
                        "answer_status": ("matched" if a_ok else "miss") if checked else "unmeasured",
                        "evidence_ok": e_ok,
                        "location_status": location,
                        "citation_status": citation,
                        "excerpt_keywords": excerpt,
                        **review,
                        "cited_windows": tutor_evidence.report_hits(cited, 1400),
                        "support_status": "unmeasured",
                        "strict_ok": strict,
                        "tool_ok": tool_ok,
                        "run_status": status,
                        **calls.fields(),
                        "pages": pages,
                        "gold_pages": item.get("gold_pages") or [],
                        "must_include": item.get("must_include") or [],
                        "must_include_any": item.get("must_include_any") or [],
                        "require_citation": bool(item.get("require_citation")),
                        "answer": answer,
                        "hits": tutor_evidence.report_hits(hits, 500),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            out.flush()

    summary = {
        "grading_version": "tutor-basic-6",
        "dataset_version": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "total": total,
        "answer_ok": answer_ok_n,
        "evidence_ok": evidence_ok_n,
        "strict_ok": strict_ok_n,
        "tool_ok": tool_ok_n,
        "by_category": {
            k: {"strict_ok": v[0], "total": v[1]}
            for k, v in sorted(by_category.items())
        },
        "jsonl": str(jsonl_path),
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    _safe_print("=" * 72)
    _safe_print(
        f"合计 {strict_ok_n}/{total}（answer {answer_ok_n}/{total}，"
        f"evidence {evidence_ok_n}/{total}，search_book {tool_ok_n}/{total}）"
    )
    for cat, (ok, n) in sorted(by_category.items()):
        _safe_print(f"  {cat}: {ok}/{n}")
    _safe_print(f"jsonl: {jsonl_path}")
    _safe_print(f"summary: {summary_path}")


if __name__ == "__main__":
    main()
