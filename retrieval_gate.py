"""库外问题门槛（纯函数，便于单测；retrieve 只负责调用）。

标定（2026-12-10，本库 2984 块）：
- 34 道正样本：dense 最近距离 max 0.82（中位 0.61）
- 6 道库外题：min 0.958–1.172；BM25 top 分 14.5–22.7

规则：dense 的距离已经不像（> FINRAG_OOS_DISTANCE）且 BM25 也不强
（< FINRAG_OOS_BM25）→ 判库外。留 BM25 强放行，避免精确编号/专名被误杀。
"""

from __future__ import annotations

import os


def oos_distance() -> float:
    raw = (os.environ.get("FINRAG_OOS_DISTANCE") or "0.95").strip()
    return float(raw)


def oos_bm25() -> float:
    raw = (os.environ.get("FINRAG_OOS_BM25") or "25").strip()
    return float(raw)


def looks_out_of_scope(dense: list[dict], sparse: list[dict]) -> bool:
    if not dense:
        return False
    best = min(float(h.get("distance") or 0.0) for h in dense)
    if best <= oos_distance():
        return False
    top_bm25 = max((float(h.get("bm25_score") or 0.0) for h in sparse), default=0.0)
    return top_bm25 < oos_bm25()