"""Office 结构样例评测。只读指定样例，--keep 另存本轮样例副本。"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval import scoring
from eval.answer_checks import numeric_match
from eval.isolated_index import (
    require_isolation,
    results_dir,
    run_isolated,
    separate_path,
)
from eval.selection import select_cases
from project_env import startup_environment

QUESTIONS = ROOT / "eval" / "office_struct_questions.json"
FIXTURES = ROOT / "eval" / "fixtures"


def _numeric_ok(gold: str, answer: str, *, unit=None, item=None) -> bool | None:
    return numeric_match(gold, answer, minimum=1e-9, unit=unit, item=item)


def _location_ok(case, answer, hits):
    if not hits:
        return None
    doc, page = scoring.location_pair({"doc_id": case["doc_id"], "page": case.get("source_page")})
    if not doc or not page:
        return None
    citations = scoring.resolve_citations(answer, hits)
    return bool(citations) and all(
        not cite["error"] and cite["doc_id"] == doc and cite["page"] == page
        for cite in citations
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="", help="逗号分隔题目 id")
    ap.add_argument("--keep", action="store_true", help="保留样例书")
    args = ap.parse_args()

    items = json.loads(separate_path(QUESTIONS).read_text(encoding="utf-8"))
    items = select_cases(items, args.ids)
    if not items:
        print("没有匹配的评测题目。")
        return 1
    return run_isolated(FIXTURES, _evaluate, items, args.keep)


def _evaluate(items: list[dict], keep: bool) -> int:
    require_isolation()
    import pipeline
    import store

    docs = sorted({q["doc_id"] for q in items})
    work = store._CACHE_FILE.parent.parent
    for name in docs:
        if not name or any(c in name for c in "/\\:") or Path(name).suffix.lower() not in {".docx", ".pptx"}:
            raise ValueError("无效的 Office 样例名。")
        src = store._DATA_DIR / name
        if not src.is_file():
            raise FileNotFoundError(f"缺少样例文件：{name}")
        if keep:
            with src.open("rb") as source, (work / name).open("xb") as dest:
                shutil.copyfileobj(source, dest)

    chunks = store.load_chunks()
    if set(docs) - {chunk["doc_id"] for chunk in chunks}:
        raise ValueError("部分样例未能入库。")
    out_path = results_dir() / f"office_struct_{work.name}.jsonl"
    passed = 0
    print(f"题目 {len(items)} 道，样例 {docs}")
    with out_path.open("x", encoding="utf-8") as fh:
        for q in items:
            location = numeric = None
            try:
                res = pipeline.run_once(q["question"], doc_id=q["doc_id"])
                answer = res.get("answer") or ""
                location = _location_ok(q, answer, res.get("hits"))
                numeric = _numeric_ok(q["gold_answer"], answer, unit=q.get("unit"), item=q)
                ok = numeric is True and location is True
                err = ""
            except Exception as exc:  # noqa: BLE001
                answer, ok, err = "", False, str(exc)
            verdict = "pass" if ok else "fail"
            if not err and location is True and numeric is None:
                verdict = "review"
            passed += 1 if ok else 0
            row = {
                "id": q["id"],
                "category": q["category"],
                "doc_id": q["doc_id"],
                "question": q["question"],
                "gold_answer": q["gold_answer"],
                "answer": answer,
                "ok": ok,
                "location_ok": location,
                "numeric_ok": numeric is True if not err else None,
                "verdict": verdict,
                "support_status": "unmeasured",
                "error": err,
            }
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{verdict.upper()} {q['id']} {q['question']} -> {answer[:60]}")

    print(f"\n合计 {passed}/{len(items)}；记录 {out_path}")

    return 0 if passed == len(items) else 1


if __name__ == "__main__":
    with startup_environment(__name__, override=True):
        raise SystemExit(main())
