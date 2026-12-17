"""Only proven annual cost questions and ordered model scores can use the fast paths."""

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_retrieval_contract import GOLD, QUERY, counters
from test_retrieval_contract import backend as backend
from test_table_scope_contract import QUESTION, A, B, ask, page
from test_table_scope_contract import route as route

import retrieve
import stream_lifecycle
from eval import run_retrieval_ablation as study
from routers import chat, security
from rrf import rrf_fuse
from source_identity import key


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize("question", [
    "2024年上半年折旧成本金额？", "折旧同比增长多少万元？", "折旧成本占比是多少？",
    "仓储与折旧的成本金额分别是多少？", "每台设备的折旧金额？", "折旧成本的金额是否超过三万？",
    "折旧同比增长额是多少？", "折旧的金额是多少，为什么？",
])
def test_keep_the_whole_question(route, mode, question):
    hits, _, method = ask(mode, question, doc_ids=[A])
    assert method == "plain"
    assert route.paths == []
    assert route.seen == [(question, [A])]
    assert route.packets == [(question, [A], None)]
    assert [h["text"] for h in hits] == ["scope0"]


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize(("current", "prior"), [
    ("2024年第三季度金额", "2023年第三季度金额"),
    ("2024年金额", "2023年累计用量"),
    ("2024年总数", "2023年总数"),
    ("2024年金额（美元）", "2023年金额（美元）"),
])
def test_no_inference_from_a_year_and_number(route, mode, current, prior):
    route.pages = [page(columns=["项目", current, prior])]
    _, _, method = ask(mode)
    assert method == "plain"
    assert route.paths == [A]
    assert route.seen == [(QUESTION, [A])]
    assert route.packets == [(QUESTION, [A], None)]


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize(("question", "expected"), [
    ("2023 年折旧的金额是多少？", "60 万元"),
    ("折旧成本同比增长率是多少？", "20.00%"),
])
def test_exact_intent(route, mode, question, expected):
    route.pages = [page(columns=["项目", "2024 年金额（万元）", "2023 年金额（万元）"])]
    hits, answer, method = ask(mode, question)
    assert method == "table"
    assert expected in answer
    assert [(h["doc_id"], h["page"]) for h in hits] == [(A, 1)]
    assert not route.seen
    assert not route.packets


@pytest.mark.parametrize(("doc", "page_no"), [(A, 2), (B, 1)])
@pytest.mark.parametrize("use_model", [True, False])
@pytest.mark.parametrize("k", [1, 2])
def test_shared_local_label_is_not_a_global_id(backend, doc, page_no, use_model, k):
    x = dict(id="intro", doc_id=A, page=1, text="甲1")
    y = dict(x, doc_id=doc, page=page_no, text="乙2")
    backend.load.return_value = [x, y]
    backend.dense.return_value = [x, x, y]
    backend.sparse.return_value = [dict(y, bm25_score=1)]
    hits = retrieve.retrieve(QUERY, doc_ids=[A, B], k=k, mode="rrf", rerank=use_model)
    assert len(hits) == k
    assert [key(h) for h in hits] == list(map(key, ([x, y] if use_model else [y, x])[:k]))
    if use_model:
        assert backend.model.predict.call_args.args[0] == [(QUERY, y["text"]), (QUERY, x["text"])]
    else:
        backend.model.predict.assert_not_called()


def test_fusion_counts_each_source_once_per_route():
    first = dict(doc_id=A, id="x", page=1, text="甲")
    second = dict(first, doc_id=B, text="乙")
    got = rrf_fuse([[first, first, second], [second]], k=10, top_n=2)
    assert [key(h) for h in got] == [key(second), key(first)]
    assert [h["rrf_score"] for h in got] == pytest.approx([1 / 13 + 1 / 11, 1 / 11])
    assert "rrf_score" not in first


@pytest.mark.parametrize("scores", [
    b"123", bytearray(b"123"), memoryview(b"123"), {1: 10, 2: 12, 3: 17},
    {1, 2, 3}, "123", np.array([[1], [2], [3]]), np.array([True, False, True]),
    np.array([1, 2, 3], dtype=complex), [1, 3, np.bool_(True)],
])
def test_unusable_scores_have_no_rank_or_credit(backend, scores):
    backend.model.predict.side_effect = None
    backend.model.predict.return_value = scores
    row = study.run_case(GOLD, k=1)
    assert counters(backend) == (3, 3, 3, 3, 1, 1)
    assert row["rrf"] is True
    assert row["rrf_rerank"] is None
    assert row["rrf_rerank_hits"] is None
    assert row["rrf_rerank_reason"] == "invalid_rerank_scores"
    assert row["rrf_rerank_status"] == "missing"
    assert row["rrf_rerank_trace"]["rerank_attempted"]
    assert not row["rrf_rerank_trace"]["reranked"]


@pytest.mark.parametrize("scores", [(1, 3, 2), [1, 3, 2], np.array([1, 3, 2], dtype=np.float32)])
def test_ordered_scores_keep_candidate_pairing(backend, scores):
    backend.model.predict.side_effect = None
    backend.model.predict.return_value = scores
    row = study.run_case(GOLD, k=3)
    assert counters(backend) == (3, 3, 3, 3, 1, 1)
    assert row["rrf_rerank_trace"]["reranked"]
    assert row["rrf_rerank"] is True
    assert [h["page"] for h in row["rrf_rerank_hits"]] == [1, 2, 3]


@pytest.mark.parametrize("question", [
    "2025年第三季度能源成本金额？", "2025年能源成本同比增长了多少千元？", "能源和运费的成本金额分别为多少？",
])
def test_unbound_adapter_recovers_original_scope(route, monkeypatch, question):
    monkeypatch.setenv("FINRAG_DB", "off")
    monkeypatch.setattr(stream_lifecycle.rate_limit, "check", lambda *_: (True, {}))
    route.pages = [page([["能源", "165", "150"], ["运费", "45", "30"]],
                        label="单位：千元", columns=["类别", "2025年金额", "2024年金额"])]
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[security.require_user] = lambda: None
    with TestClient(app) as api:
        response = api.get("/ask", params={"problem": question, "doc_id": A})
    assert response.status_code == 200
    assert "data: ok" in response.text
    assert "依据" in response.text
    assert route.seen == [(question, [A])]
    assert route.packets == [(question, [A], None)]
    assert not route.paths
