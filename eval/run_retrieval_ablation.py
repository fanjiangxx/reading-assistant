"""比较各检索路径原始前 k 条中的文档和页码，不使用扩窗或生成结果。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from eval.scoring import (
    case_metadata,
    counts,
    document_hits,
    evidence_hit,
    settlement,
    status,
    target_error,
)
from project_env import ProjectEnvError, check_project_env, config_errors

MODES = ("vector", "bm25", "rrf", "rrf_rerank")


def ranked_result(case: dict, mode: str, k: int) -> dict:
    if k < 1:
        raise ValueError("k 必须为正整数")
    error = target_error(case)
    if error:
        return {"hit": None, "reason": error[1], "hits": None}
    try:
        from retrieve import retrieve

        ranked = retrieve(
            case["question"], k=k, mode=mode, doc_id=case["doc_id"], doc_ids=case["doc_ids"]
        )
    except ProjectEnvError:
        raise
    except Exception:
        return {"hit": None, "reason": "backend_error", "hits": None}
    if not isinstance(ranked, list):
        return {"hit": None, "reason": "invalid_ranking", "hits": None}
    hits = document_hits(ranked[:k])
    hit, reason = evidence_hit(case, hits)
    return {"hit": hit, "reason": reason, "hits": hits}


def run_case(item: dict, *, k: int, dataset_version: str = "unknown", types=None) -> dict:
    row = case_metadata(item, dataset_version, types=types)
    for mode in MODES:
        result = ranked_result(row, mode, k)
        row[mode] = result["hit"]
        row[f"{mode}_reason"] = result["reason"]
        row[f"{mode}_hits"] = result["hits"]
        row[f"{mode}_status"] = status((result["hit"], result["reason"]))
    return row


def recall(rows: list[dict], key: str) -> dict:
    values = counts(rows, key)
    hits, total = values["passed"], values["scored"]
    return {
        "hit": hits, "total": total, "unscored": values["unscored"],
        "recall_pct": round(100 * hits / total, 1) if total else None,
    }


def rank_summary(rows: list[dict], key: str) -> dict:
    field = "status" if key == "hit" else f"{key}_status"
    return {**recall(rows, key), "settlement": settlement(row[field] for row in rows)}


def main() -> None:
    parser = argparse.ArgumentParser(description="检索消融，原始文档页 recall@k")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--types", default="numeric,text")
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("baseline_questions.json"))
    args = parser.parse_args()
    check_project_env()
    types = {t.strip() for t in args.types.split(",")}
    payload = args.dataset.read_bytes()
    version = hashlib.sha256(payload).hexdigest()
    rows = [
        dict(run_case(item, k=args.k, dataset_version=version, types=types), input_index=index)
        for index, item in enumerate(json.loads(payload), 1)
    ]
    summary = {mode: rank_summary(rows, mode) for mode in MODES}
    print(f"原始文档页 recall@{args.k}", json.dumps(summary))
    directory = Path(__file__).with_name("runs")
    directory.mkdir(exist_ok=True)
    out = {"k": args.k, "dataset_version": version, "summary": summary, "rows": rows}
    path = directory / f"retrieval_ablation_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写入 {path}")


if __name__ == "__main__":
    with config_errors(__name__):
        main()
