"""RRF：两路都命中的排最前，重复 id 只留一条，top_n 截断。"""

from rrf import rrf_fuse

DENSE = [
    {"id": "a", "page": 1, "text": "A"},
    {"id": "b", "page": 2, "text": "B"},
]
SPARSE = [
    {"id": "b", "page": 2, "text": "B sparse"},
    {"id": "c", "page": 3, "text": "C"},
]


def test_shared_hit_ranks_first_and_ids_are_unique():
    fused = rrf_fuse([DENSE, SPARSE], k=60, top_n=3)
    assert [h["id"] for h in fused] == ["b", "a", "c"]
    assert len({h["id"] for h in fused}) == 3


def test_top_n_truncates_and_keeps_score():
    fused = rrf_fuse([DENSE, SPARSE], k=60, top_n=1)
    assert len(fused) == 1
    assert fused[0]["id"] == "b"
    assert fused[0]["rrf_score"] > 0