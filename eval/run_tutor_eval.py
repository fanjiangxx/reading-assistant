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
import json
import re
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dotenv import load_dotenv

load_dotenv(_ROOT / ".env", override=False)

from tutor_agent import run_tutor  # noqa: E402

_REFUSE_MARKERS = (
    "拒答",
    "无法回答",
    "不能回答",
    "无法从",
    "无法根据",
    "没有足够",
    "知识库中",
    "书库中",
    "书库里",
    "书中没有",
    "未找到",
    "不包含",
    "无法确认",
    "无法依据",
)
_CITE_RE = re.compile(r"\[[^\]]+?\s+p\.\d+\]")


def _norm(text: str) -> str:
    s = (text or "").replace("**", "").replace("`", "")
    s = s.replace(" ", "").replace("\u3000", "").replace("\n", "")
    return s


def answer_ok(item: dict, answer: str) -> bool:
    """按题集约定判分：text 关键词全覆盖；refuse 必须明确拒答。

    `must_include_any` 是可选同义词组：每组至少命中一个，避免把
    「突破极限」和「越过/超出极限」误判成答错。
    """
    if item.get("type") == "refuse":
        return any(m in answer for m in _REFUSE_MARKERS)
    a = _norm(answer)
    if not all(_norm(k) in a for k in item.get("must_include") or []):
        return False
    for group in item.get("must_include_any") or []:
        if not any(_norm(k) in a for k in group):
            return False
    return True


def evidence_ok(item: dict, hits: list[dict]) -> bool:
    """text 题要求命中金标页之一；refuse 题不看证据。"""
    if item.get("type") == "refuse":
        return True
    pages = {str(p) for p in item.get("gold_pages") or []}
    if not pages:
        return True
    return any(str(h.get("page")) in pages for h in hits)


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
    items = json.loads(qpath.read_text(encoding="utf-8"))
    want_ids = {x.strip() for x in args.ids.split(",") if x.strip()}
    if want_ids:
        items = [x for x in items if x.get("id") in want_ids]
    if args.category:
        items = [x for x in items if x.get("category") == args.category]
    if args.limit and args.limit > 0:
        items = items[: args.limit]

    if not items:
        _safe_print("没有匹配的题。")
        return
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
            try:
                run = run_tutor(q, doc_id=item.get("doc_id"))
                answer = run.answer or ""
                hits = run.hits or []
                steps = run.steps or []
            except Exception as exc:  # noqa: BLE001
                answer, hits, steps = "", [], []
                _safe_print(f"ERROR: {type(exc).__name__}: {exc}")

            a_ok = answer_ok(item, answer)
            e_ok = evidence_ok(item, hits)
            strict = a_ok and e_ok
            tools = [str(s.get("name") or "") for s in steps]
            tool_ok = "search_book" in tools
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
                f"tool_ok={tool_ok} tools={len(tools)} citations={len(citations)}"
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
                        "evidence_ok": e_ok,
                        "strict_ok": strict,
                        "tool_ok": tool_ok,
                        "tools": tools,
                        "pages": pages,
                        "gold_pages": item.get("gold_pages") or [],
                        "must_include": item.get("must_include") or [],
                        "answer": answer,
                        "hits": [
                            {
                                "id": h.get("id"),
                                "doc_id": h.get("doc_id"),
                                "page": h.get("page"),
                                "text": (h.get("text") or "")[:500],
                            }
                            for h in hits
                        ],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            out.flush()

    summary = {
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