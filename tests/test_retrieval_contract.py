"""Raw result width, lexical retention, re-ranking and evaluation are separate contracts."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_service_chain import authenticated as authenticated
from test_service_chain import catalog as catalog
from test_service_chain import desk as desk
from test_service_chain import directory, read, submit
from test_service_chain import media as media
from test_service_chain import offline as offline
from test_service_chain import shared_thread as shared_thread

import expand_hits
import pipeline
import rerank
import retrieve
from eval import run_retrieval_ablation as study

NAME = "tide.txt"
QUERY = "青岛港"
GOLD = dict(id="tide", type="text", question=QUERY, doc_id=NAME, source_page=3)
ROWS = [dict(id=f"row{i}", doc_id=NAME, page=i, text=f"码头{i}") for i in range(1, 4)]


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setenv("FINRAG_RERANK", "1")
    monkeypatch.setenv("FINRAG_LEXICAL_ANCHOR", "40")
    load = Mock(return_value=ROWS)
    monkeypatch.setattr(retrieve, "load_chunks", load)
    monkeypatch.setattr(expand_hits, "load_chunks", load)
    dense = Mock(return_value=[dict(h, distance=0.2) for h in ROWS])
    sparse = Mock(return_value=[dict(ROWS[2], bm25_score=41)])
    model = Mock()
    model.predict.side_effect = lambda pairs: [4 - int(t[-1]) for _, t in pairs]
    get_model = Mock(return_value=model)
    monkeypatch.setattr(rerank, "_get_model", get_model)
    index, lexical = Mock(), Mock()
    monkeypatch.setattr(retrieve, "ensure_indexed", index)
    monkeypatch.setattr(retrieve, "ensure_bm25", lexical)
    monkeypatch.setattr(retrieve, "search", dense)
    monkeypatch.setattr(retrieve, "search_bm25", sparse)
    return SimpleNamespace(load=load, index=index, lexical=lexical, dense=dense, sparse=sparse,
                           model=model, get_model=get_model)


def counters(b):
    counts = tuple(fn.call_count for fn in (b.index, b.dense, b.lexical, b.sparse, b.get_model, b.model.predict))
    print("CALLS", counts)
    return counts


@pytest.mark.parametrize(("mode", "switch", "calls"), [
    ("bm25", None, (0, 0, 1, 1, 0, 0)),
    ("vector", None, (1, 1, 0, 0, 0, 0)),
    ("rrf", False, (1, 1, 1, 1, 0, 0)),
    ("rrf", None, (1, 1, 1, 1, 1, 1)),
    ("rrf_rerank", False, (1, 1, 1, 1, 1, 1)),
])
def test_selected_backend_only(backend, mode, switch, calls):
    hits = retrieve.retrieve(QUERY, k=3, mode=mode, doc_id=NAME, rerank=switch)
    assert hits
    assert counters(backend) == calls
    for fn in (backend.dense, backend.sparse):
        if fn.called:
            assert fn.call_args.kwargs["doc_ids"] == [NAME]


def test_no_hit_does_not_escape_bm25(backend, monkeypatch):
    monkeypatch.setenv("FINRAG_RETRIEVE_MODE", "bm25")
    backend.sparse.return_value = []
    hits, stream, meta = pipeline.begin_ask(QUERY, doc_id=NAME)
    assert not hits
    assert list(stream) == [(False, "", "")]
    assert counters(backend) == (0, 0, 1, 1, 0, 0)
    assert not meta["near_miss"]


@pytest.mark.parametrize("k", [1, 2])
@pytest.mark.parametrize("at", [1, 2, 3])
@pytest.mark.parametrize("strength", [39, 40, 80])
def test_budget_is_applied_inside_retrieval(backend, k, at, strength):
    anchor = dict(ROWS[at - 1], bm25_score=strength)
    backend.sparse.return_value = [anchor, dict(anchor)]
    ranked = retrieve.retrieve(QUERY, k=k, mode="rrf", doc_id=NAME, rerank=True)
    expected = list(range(1, k + 1))
    if at not in expected and strength >= 40:
        expected[-1] = at
    print("RANK", k, at, strength, len(ranked), [h["id"] for h in ranked])
    assert len(ranked) == k
    assert len({h["id"] for h in ranked}) == k
    assert [h["page"] for h in ranked] == expected
    assert counters(backend) == (1, 1, 1, 1, 1, 1)
    inputs = backend.model.predict.call_args.args[0]
    assert sorted(t for _, t in inputs) == sorted(row["text"] for row in ROWS)


@pytest.mark.parametrize("mode", ["vector", "bm25", "rrf", "rrf_rerank"])
def test_duplicate_candidates_do_not_cost_a_slot(backend, mode):
    repeated = [ROWS[0], ROWS[0], ROWS[1]]
    backend.dense.return_value = repeated
    backend.sparse.return_value = repeated
    ranked = retrieve.retrieve(QUERY, k=2, doc_id=NAME, mode=mode)
    assert [h["id"] for h in ranked] == ["row1", "row2"]


@pytest.mark.parametrize("scores", [[1, 2], [1, 2, 3, 4], [2, 1, float("nan")],
                                   [float("inf"), 0, 2], [0, 2, -float("inf")], [1, 2, True]])
def test_invalid_scores_fail_before_any_selection(backend, scores):
    backend.model.predict.side_effect = None
    backend.model.predict.return_value = scores
    with pytest.raises(rerank.InvalidRerankScores):
        rerank.rerank_hits(QUERY, ROWS, top_n=1)
    row = study.run_case(GOLD, k=1)
    assert row["rrf_rerank"] is None
    assert row["rrf_rerank_reason"] == "invalid_rerank_scores"
    assert row["rrf_rerank_status"] == "missing"
    assert row["rrf"] is not None
    assert backend.model.predict.call_count == 2
    json.dumps(row, allow_nan=False)


def test_backend_failure_is_not_success(backend):
    backend.model.predict.side_effect = TimeoutError("private error")
    row = study.run_case(GOLD, k=2)
    assert row["rrf"] is not None
    assert row["rrf_rerank_reason"] == "backend_error"
    assert row["rrf_rerank"] is None
    assert "private error" not in json.dumps(row)
    assert backend.model.predict.call_count == 1


@pytest.mark.parametrize("enabled", ["0", "1"])
def test_ablation_is_not_the_environment(backend, monkeypatch, enabled):
    monkeypatch.setenv("FINRAG_RERANK", enabled)
    row = study.run_case(GOLD, k=1)
    assert counters(backend) == (3, 3, 3, 3, 1, 1)
    for mode in study.MODES:
        trace = row[mode + "_trace"]
        print("MODE", mode, row[mode], trace)
        assert trace["mode"] == mode
        assert trace["reranked"] is (mode == "rrf_rerank")
        assert trace["returned"] == 1
        assert len(trace["raw"]) == 1
    assert row["vector"] is False
    assert row["bm25"] is True
    assert row["rrf"] is True
    assert row["rrf_rerank"] is True
    assert row["rrf_rerank_trace"]["anchor_replaced"]
    assert row["rrf_rerank_trace"]["raw"][0]["bm25_score"] == 41
    assert "rrf_score" in row["rrf_trace"]["raw"][0]
    assert study.rank_summary([row], "rrf")["hit"] == 1


@pytest.mark.parametrize(("rows", "k", "reason"), [
    ([ROWS[2], ROWS[0]], 1, "invalid_ranking_size"),
    ([ROWS[2], ROWS[2]], 2, "invalid_ranking_duplicate"),
])
def test_overflow_and_duplicate_cannot_receive_credit(monkeypatch, rows, k, reason):
    actual = Mock(return_value=rows)
    monkeypatch.setattr(retrieve, "retrieve", actual)
    sample = study.run_case(GOLD, k=k)
    for mode in study.MODES:
        assert sample[mode] is not True
        assert sample[mode + "_reason"] == reason
        trace = sample[mode + "_trace"]
        assert trace["returned"] == 2
        assert [h["id"] for h in trace["raw"]] == [r["id"] for r in rows]
        assert study.rank_summary([sample], mode)["hit"] == 0
    assert [c.kwargs["rerank"] for c in actual.call_args_list] == [False, False, False, True]


@pytest.mark.parametrize("mode", ["vector", "bm25", "rrf", "rrf_rerank"])
def test_empty_intersection_stops_before_search(backend, mode):
    assert not retrieve.retrieve(QUERY, k=1, mode=mode, doc_ids=["other.txt"])
    assert counters(backend) == (0,) * 6


@pytest.mark.parametrize("mode", ["bm25", "rrf", "vector"])
def test_current_midpoint_changes_with_stable_ids(media, monkeypatch, mode):
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "120")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "12")
    monkeypatch.setenv("FINRAG_RETRIEVE_MODE", mode)
    api = media.api
    previous = None
    ids = []
    for i, key in enumerate(("amber", "coral"), 1):
        body = ("山坡记录。" * 50 + key + " " + "潮汐记录。" * 50).encode()
        submit(api, body, NAME, previous)
        version = directory(api)[NAME]
        assert version != previous
        assert key in read(api, "text", NAME, version).json()["text"]
        if previous:
            assert read(api, "text", NAME, previous).status_code == 409
        previous = version
        before = media.store.index.embed.embed_query.call_count
        got = api.get("/ask", params=dict(problem=key, doc_id=NAME))
        assert "data: ok" in got.text
        assert len(media.outgoing) == i
        assert media.store.index.embed.embed_query.call_count - before == int(mode != "bm25")
        assert ("amber" if i == 2 else "coral") not in media.outgoing[-1]
        assert key + " 潮汐" in media.outgoing[-1]
        records = api.get("/book", params={"doc_id": NAME}).json()["chunks"]
        assert any(key in c["text"] for c in records)
        ids.append([c["id"] for c in records])
    assert len(ids[0]) >= 3
    assert ids[0] == ids[1]
