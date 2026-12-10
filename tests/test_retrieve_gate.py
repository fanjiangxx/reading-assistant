"""库外问题门槛：dense 很远 + BM25 不强 → 判无证据；正样本与强 BM25 要放行。"""

from retrieval_gate import looks_out_of_scope

FAR = [{"id": "c1", "distance": 1.17, "page": 1, "doc_id": "d", "text": "x"}]
NEAR = [{"id": "c1", "distance": 0.62, "page": 1, "doc_id": "d", "text": "x"}]
WEAK = [{"id": "c2", "bm25_score": 17.0}]
STRONG = [{"id": "c2", "bm25_score": 40.0}]


def test_out_of_scope_is_flagged():
    assert looks_out_of_scope(FAR, WEAK) is True


def test_in_scope_is_kept():
    assert looks_out_of_scope(NEAR, WEAK) is False


def test_strong_bm25_rescues_far_dense():
    assert looks_out_of_scope(FAR, STRONG) is False


def test_empty_dense_is_not_judged_here():
    assert looks_out_of_scope([], WEAK) is False