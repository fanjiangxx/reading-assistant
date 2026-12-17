"""Reciprocal Rank Fusion：多路排序按排名倒数求和。"""

from __future__ import annotations

from source_identity import key


def rrf_fuse(
    rankings: list[list[dict]],
    *,
    k: int = 60,
    top_n: int = 5,
) -> list[dict]:
    """融合多路命中列表。

    公式：RRF(d) = Σ_r 1/(k + rank_r(d))，rank 从 1 起。
    每路只记同一书、页、块的首次排名，返回首次出现的元数据及 rrf_score。
    """
    if top_n <= 0:
        return []
    scores: dict[tuple, float] = {}
    meta: dict[tuple, dict] = {}
    for ranking in rankings:
        seen = set()
        for rank, hit in enumerate(ranking, start=1):
            loc = key(hit)
            if not hit.get("id") or loc in seen:
                continue
            seen.add(loc)
            scores[loc] = scores.get(loc, 0.0) + 1.0 / (k + rank)
            meta.setdefault(loc, hit)
    ordered = sorted(scores, key=scores.__getitem__, reverse=True)[:top_n]
    return [dict(meta[loc], rrf_score=scores[loc]) for loc in ordered]
