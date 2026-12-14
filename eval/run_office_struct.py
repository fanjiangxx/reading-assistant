"""复杂表格/图表样例评测：4 道题（2 表 + 2 图），验证结构补强是否真的被用上。

跑法（容器内）：
    python eval/run_office_struct.py
    python eval/run_office_struct.py --keep   # 保留样例书，便于网页里手动看
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from project_env import startup_environment

with startup_environment(__name__, override=True):
    import pipeline
    from reindex import remove_document, upsert_document
    from store import load_chunks

QUESTIONS = ROOT / "eval" / "office_struct_questions.json"
FIXTURES = ROOT / "eval" / "fixtures"
UPLOADS = ROOT / "data" / "uploads"
RUNS = ROOT / "eval" / "runs"
_CITE = re.compile(r"\[[^\]]*p\.\d+[^\]]*\]")
_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _ensure_doc(doc_id: str) -> None:
    if any(c.get("doc_id") == doc_id for c in load_chunks()):
        return
    src = FIXTURES / doc_id
    if not src.is_file():
        raise FileNotFoundError(f"缺少样例文件：{src}")
    UPLOADS.mkdir(parents=True, exist_ok=True)
    dst = UPLOADS / doc_id
    shutil.copyfile(src, dst)
    info = upsert_document(dst)
    print(f"已入库样例 {doc_id}：{info.get('added_chunks')} 块")


def _numeric_ok(gold: str, answer: str) -> bool:
    body = _CITE.sub("", answer or "")
    want = float(str(gold).replace(",", ""))
    for raw in _NUM.findall(body):
        try:
            got = float(raw.replace(",", ""))
        except ValueError:
            continue
        if abs(got - want) <= max(abs(want) * 0.01, 1e-9):
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="", help="逗号分隔题目 id")
    ap.add_argument("--keep", action="store_true", help="保留样例书")
    args = ap.parse_args()

    items = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if args.ids:
        wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [q for q in items if q["id"] in wanted]

    docs = sorted({q["doc_id"] for q in items})
    for doc in docs:
        _ensure_doc(doc)

    RUNS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_path = RUNS / f"office_struct_{stamp}.jsonl"
    passed = 0
    print(f"题目 {len(items)} 道，样例 {docs}")
    for q in items:
        try:
            res = pipeline.run_once(q["question"], doc_id=q["doc_id"])
            answer = res.get("answer") or ""
            ok = _numeric_ok(q["gold_answer"], answer) and bool(_CITE.search(answer))
            err = ""
        except Exception as exc:  # noqa: BLE001
            answer, ok, err = "", False, str(exc)
        passed += 1 if ok else 0
        row = {
            "id": q["id"],
            "category": q["category"],
            "doc_id": q["doc_id"],
            "question": q["question"],
            "gold_answer": q["gold_answer"],
            "answer": answer,
            "ok": ok,
            "error": err,
        }
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{'PASS' if ok else 'FAIL'} {q['id']} {q['question']} -> {answer[:60]}")

    print(f"\n合计 {passed}/{len(items)}；记录 {out_path}")

    if not args.keep:
        for doc in docs:
            try:
                remove_document(doc)
                print(f"已清理样例 {doc}")
            except Exception:  # noqa: BLE001
                print(f"清理失败（可手动删）：{doc}")
    return 0 if passed == len(items) else 1


if __name__ == "__main__":
    raise SystemExit(main())