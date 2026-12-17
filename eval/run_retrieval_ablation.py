"""比较各检索路径原始前 k 条中的文档和页码，不使用扩窗或生成结果。"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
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
from rerank import InvalidRerankScores
from source_identity import key

MODES = ("vector", "bm25", "rrf", "rrf_rerank")


def _ranking(rows, k, trace):
    hits = document_hits(rows)
    trace["returned"] = len(rows)
    trace["raw"] = []
    for source, hit in zip(rows, hits, strict=True):
        entry = {field: hit.get(field) for field in ("id", "doc_id", "page")}
        if isinstance(source, dict):
            for field in ("bm25_score", "distance", "rrf_score", "rerank_score"):
                score = source.get(field)
                if isinstance(score, (float, int)) and math.isfinite(score):
                    entry[field] = score
        trace["raw"].append(entry)
    if len(rows) > k:
        return hits, "invalid_ranking_size"
    if len({key(h) for h in hits}) != len(hits):
        return hits, "invalid_ranking_duplicate"
    return hits, None


def ranked_result(case: dict, mode: str, k: int) -> dict:
    if k < 1:
        raise ValueError("k 必须为正整数")
    trace = {"requested_mode": mode, "requested_k": k}
    error = target_error(case)
    if error:
        return {"hit": None, "reason": error[1], "hits": None, "trace": trace}
    try:
        from retrieve import retrieve

        ranked = retrieve(
            case["question"], k=k, mode=mode, doc_id=case["doc_id"], doc_ids=case["doc_ids"],
            rerank=mode == "rrf_rerank", trace=trace,
        )
    except InvalidRerankScores:
        return {"hit": None, "reason": "invalid_rerank_scores", "hits": None, "trace": trace}
    except ProjectEnvError:
        raise
    except Exception:
        return {"hit": None, "reason": "backend_error", "hits": None, "trace": trace}
    if not isinstance(ranked, list):
        return {"hit": None, "reason": "invalid_ranking", "hits": None, "trace": trace}
    rows, violation = _ranking(ranked, k, trace)
    hits = rows[:k]
    hit, reason = evidence_hit(case, hits)
    if violation:
        trace["position_hit"] = hit
        hit, reason = (False if hit is not None else None), violation
    return {"hit": hit, "reason": reason, "hits": hits, "trace": trace}


def run_case(item: dict, *, k: int, dataset_version: str = "unknown", types=None) -> dict:
    row = case_metadata(item, dataset_version, types=types)
    for mode in MODES:
        result = ranked_result(row, mode, k)
        row[mode] = result["hit"]
        row[f"{mode}_reason"] = result["reason"]
        row[f"{mode}_hits"] = result["hits"]
        row[f"{mode}_trace"] = result["trace"]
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
