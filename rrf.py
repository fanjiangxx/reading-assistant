"""Reciprocal Rank Fusion：多路排序按排名倒数求和。"""

from __future__ import annotations


def rrf_fuse(
    rankings: list[list[dict]],
    *,
    k: int = 60,
    top_n: int = 5,
) -> list[dict]:
    """融合多路命中列表。

    公式：RRF(d) = Σ_r 1/(k + rank_r(d))，rank 从 1 起。
    输出带 rrf_score；保留该 id 在任一路里见过的元数据（优先用第一次出现的完整字段）。
    """
    scores: dict[str, float] = {}
    meta: dict[str, dict] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            cid = hit.get("id")
            if not cid:
                continue
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
            if cid not in meta:
                meta[cid] = dict(hit)
    ordered = sorted(scores.keys(), key=lambda i: scores[i], reverse=True)[:top_n]
    out: list[dict] = []
    for cid in ordered:
        row = dict(meta[cid])
        row["rrf_score"] = scores[cid]
        out.append(row)
    return out
