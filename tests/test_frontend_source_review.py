"""Real controller and request serialization with synthetic reader, history and fetch."""

import hashlib
import json
from pathlib import Path

import pytest

from tests.test_frontend_stop import run_browser

PROBE = Path(__file__).with_name("desk_source_review.mjs").read_text(encoding="utf-8")


def packet(text):
    return {"text": {"text": text}, "locate": {
        "doc_id": "合成.pdf", "chunk_id": "合成.pdf_002", "page": 3, "ok": True,
        "start": 524, "end": 1124, "char_count": len(text),
        "span_sha256": hashlib.sha256(text[524:1124].encode()).hexdigest(),
    }}


def replay(pair=None):
    if pair is None:
        points = [chr(0x5200 + i) for i in range(1201)]
        points[670:673] = "📙e\u0301"
        old = packet("\n\n\n\n" + "".join(points))
        points[700] = "改"
        pair = {"exact": old, "changed": packet("\n\n\n\n" + "".join(points))}
    return run_browser(PROBE + "\nawait run(" + json.dumps(pair) + ");")


@pytest.fixture(scope="module")
def rows():
    return replay()


@pytest.mark.parametrize("name", ["inside", "outside", "unchanged", "pendingUse"])
def test_reader_keeps_location_and_text(rows, name):
    r = rows[name]
    ok = name in {"outside", "unchanged"}
    assert r["text"]
    assert r["scroll"] == 579
    assert r["pending"] == "普通框选"
    assert r["mark"] == (r["digest"] if ok else "")
    assert r["meta"] == ("已同步原文" if ok else "原始字数")
    assert r["whole"] == r["sync"] == ok
    assert len(r["logs"]["lookups"]) == 2
    assert r["logs"]["manual"] == (name == "inside")
    assert not r["logs"]["posts"]
    assert not r["logs"]["runs"]
    if name == "pendingUse":
        assert r["picks"] == 1
        assert r["draft"] == "保留我的追问"
        assert r["focus"]
    else:
        assert r["draft"] == "普通草稿"


@pytest.mark.parametrize("name", ["valid", "twoA", "both", "onlyB", "all", "history", "unknown", "never", "remove"])
def test_follow_intent(rows, name):
    r = rows[name]
    logs = r["logs"]
    assert logs["runs"] == len(logs["posts"]) == r["expected"]
    assert logs["history"] == (name in {"valid", "onlyB", "history", "never", "remove"})
    assert r["draft"] == "保留我的追问"
    assert r["focus"]
    if name in {"twoA", "both"}:
        assert r["picks"] == 2
        assert "移除" in r["hint"]
        assert sum("失效" in label for label in r["labels"]) == (2 if name == "twoA" else 1)
    if logs["posts"]:
        path, body = logs["posts"][0]
        assert path == "/ask/evidence"
        assert body["turn_id"] == "t"
        assert body["sid"] == "s"
        assert body["question"] == r["draft"]
        assert body["rid"]
        expected = {"source_id": "a", "quote": "p"} if name == "valid" else {"source_id": "b", "quote": "b"}
        assert body["selections"] == ([] if name == "never" else [expected])


@pytest.mark.parametrize("name", ["replaced", "badDigest", "missing", "denied", "temporary"])
def test_recovery_requires_manual_submission(rows, name):
    r = rows[name]
    assert r["whole"]
    assert r["sync"]
    assert r["picks"] == 1
    assert r["logs"]["history"] == len(r["logs"]["posts"]) == r["logs"]["runs"] == 1
    assert r["logs"]["posts"][0][1]["selections"] == [{"source_id": "a", "quote": "p"}]
    assert r["draft"] == "保留我的追问"


@pytest.mark.parametrize("name", ["lateConflict", "lateMatch", "otherSync", "pending",
                                  "temporaryAlias", "sameIdOtherBook", "sameBlock", "child"])
def test_source_and_owner_identity(rows, name):
    r = rows[name]
    ok = name in {"lateConflict", "pending", "temporaryAlias", "sameIdOtherBook"}
    digest = {"otherSync": "abcd"}.get(name, "pqrs" if ok else "")
    assert r["mark"] == (hashlib.sha256(digest.encode()).hexdigest() if digest else "")
    assert r["meta"] == ("已同步原文" if digest else "原始字数")
    assert r["text"]
    assert r["pending"] == "普通框选"
    assert r["scroll"] == 579
    assert r["draft"] == "保留我的追问"
    assert r["picks"] == 1
    assert len(r["logs"]["posts"]) == r["logs"]["runs"] == int(ok)


@pytest.mark.parametrize("name", ["reseated", "reload", "switchChoice", "switchAccount", "switchBook",
                                  "switchTurn", "reverified", "lostWhileVerifying"])
def test_history_and_confirmation_gates(rows, name):
    r = rows[name]
    assert r["logs"]["history"] == 1
    assert r["logs"]["posts"] == []
    assert not r["logs"]["runs"]
    assert r["draft"] == ("" if name == "switchAccount" else "保留我的追问")


def test_window_breaks_survive_rejection(rows):
    r = rows["partsInvalid"]
    assert r["draft"] == "保留我的追问"
    assert r["picks"] == 2
    assert len(r["logs"]["posts"]) == r["logs"]["runs"] == r["logs"]["history"] == 1
    assert r["logs"]["posts"][0][1]["selections"] == [
        {"source_id": "a", "quote": "pq"}, {"source_id": "a", "quote": "rs"}
    ]
    assert all("失效" in label for label in r["labels"])


def test_sync_restores_original_metadata_after_two_sources(rows):
    r = rows["replaceSync"]
    assert r["text"]
    assert r["scroll"] == 579
    assert r["meta"] == "原始字数"
    assert not r["mark"]
    assert not r["logs"]["runs"]
    assert not r["logs"]["posts"]


@pytest.mark.parametrize("name", ["unwrapped", "restored", "detached", "syncGate"])
def test_live_range_and_marker_ownership(rows, name):
    r = rows[name]
    assert r["text"]
    assert r["pending"] == "普通框选"
    assert r["meta"] == ("已同步原文" if name == "restored" else "原始字数")
    assert bool(r["mark"]) == (name == "restored")
    if name in {"unwrapped", "restored"}:
        assert r["kept"]
    if name != "syncGate":
        assert r["scroll"] == 579
