"""Exercise both chat routers and the terminal and persisted evidence contracts offline."""

import json
import os
import subprocess
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
from answer_evidence import build_evidence
from routers.evidence import ReviewRequest, resolve_review
from tests import test_answer_evidence as proof

lab = proof.lab
desk = proof.desk
sdk = proof.sdk
A = "[A_001 p.3]"
B = "[B_001 p.3]"
LEFT = "甲方本期金额为12元。"
RIGHT = "乙方本期金额为21元。"
ANSWER = (
    f"🧭图4显示占比1.05%。{A}、{B}；乙补充「外层『第一段。第二段；』范围保持。」{B}。双书对照{B} {A}。\n"
    "## 核对记录\n|项目|甲|乙|\n|:--|--:|--:|\n"
    f"|记录|甲项独有信息。{A}|乙项独有信息。{B}|\n"
    f"|附注|甲条目{A}|无|\n|反列|乙项独有信息。{A}|甲项独有信息。{B}|\n"
    f"公式 $x;y$ 与代码 `{B}` {A}。\n无关 [C_001 p.3]、[A_001 p.4]、[001 p.3]。\n"
    f"长句{'依据' * 460}完结。{A}。"
)


def collect(desk, response, name):
    record = proof.graph(desk, response)
    msg = proof.history(desk)[-1]
    events = proof.events(response)
    sources = [json.loads(data) for event, data in events if event == "sources"][-1]
    assert events[-1] == ("done", "ok")
    assert events[-2][0] == "evidence"
    assert record == msg["meta"]["evidence_v1"]
    streamed = ""
    warning = None
    for event, data in events:
        if event in {"token", "replace"}:
            piece = data.replace("\ndata: ", "\n")
            streamed = piece if event == "replace" else streamed + piece
        if event == "cite_warning":
            warning = json.loads(data)
    raw = msg["content"]
    assert streamed == raw
    assert all(raw[c["start"]:c["end"]] == c["text"] for c in record["claims"])
    return [
        dict(name=f"{name} {status}", status=status, sid=desk.sid, turnId=record["turn_id"],
             raw=streamed if status == "ok" else raw, hits=hits, meta=meta,
             record=meta.get("evidence_v1", record), warning=warning if status == "ok" else None)
        for status, hits, meta in [("ok", sources, {}), ("history", msg["hits"], msg["meta"])]
    ]


def run_node(records):
    root = Path(__file__).resolve().parents[1]
    test = Path(__file__).with_name("test_evidence_model.mjs").relative_to(root).as_posix()
    env = {key: os.environ[key] for key in ("PATH", "SystemRoot") if key in os.environ}
    env["NODE_DISABLE_COMPILE_CACHE"] = "1"
    result = subprocess.run(
        ["node", test, "--records"], cwd=root, env=env, encoding="utf-8",
        input=json.dumps(records), capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(row["name"] in result.stdout for row in records)


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
def test_stream_and_history_projection(desk, route):
    desk.chunks = [
        dict(proof.A, text=LEFT + "甲项独有信息。"),
        dict(proof.B, text=RIGHT + "乙项独有信息。"),
        dict(id="C_001", doc_id="C", page=3, text="未选的第三本。"),
    ]
    desk.chunks.extend(dict(id=f"f{i}", doc_id="B", page=i + 6, text="无关段") for i in range(5))
    with closing(TestClient(main.app)) as client:
        proof.login(client, 1)
        desk.client = client
        desk.sid = client.post("/sessions/new", params={"doc_id": "A"}).json()["session_id"]
        if route == "/tutor":
            desk.plan.append(sdk.tool_stream())
        rows = collect(desk, proof.first(desk, ANSWER, route), route)
        assert rows[0]["raw"] == ANSWER
        graph = rows[0]["record"]
        order = ["".join(r["source_id"][0] for r in c["refs"]) for c in graph["claims"]]
        assert order == ["AB", "B", "BA", "", "AB", "A", "AB", "A", "", "A"]
        picks = [dict(source_id="B_001", quote=RIGHT), dict(source_id="A_001", quote=LEFT)]
        request = proof.review(desk, graph, selections=picks)
        desk.plan.append(sdk.text_stream(f"按原记录复核。{B}{A}。", "stop"))
        rows.extend(collect(desk, client.post(proof.POST, json=request), route + " review"))
        assert rows[-1]["record"]["parent_turn_id"] == graph["turn_id"]
        calls = 3 if route == "/tutor" else 2
        sdk.check_usage(desk, calls)
        probes = [case for row in rows[:2] for case in primary_cases(row)]
        probes.extend(case for row in rows[2:] for case in review_cases(row))
        rows.extend(probes)
        run_node(rows)
        sdk.check_usage(desk, calls)


def probe(row, name, expected):
    item = deepcopy(row)
    if item["status"] == "history":
        item["record"] = item["meta"]["evidence_v1"]
    item["name"] += " " + name
    item["expected"] = expected
    return item


def source_a(item):
    return next(s for s in item["record"]["sources"] if s["id"] == "A_001")


def primary_cases(row):
    order = [ref["source_id"] for c in row["record"]["claims"] for ref in c["refs"]]
    assert len(order) == 12
    assert order.count("B_001") == 5
    assert sum(len(c["unresolved"]) for c in row["record"]["claims"]) == 3
    yield probe(row, "ordinary leaves", order)
    for key, value in [("turn_id", "earlier"), ("chunk_version", "0" * 64)]:
        item = probe(row, "ordinary wrong " + key, ["B_001"] * 5)
        source_a(item)[key] = value
        yield item


def review_cases(row):
    both = ["B_001", "A_001"]
    only_b = ["B_001"]
    yield probe(row, "selection leaves", both)
    record = row["record"]
    for field, value in [
        ("chunk_version", "0" * 64),
        ("parent_source_id", "B_001"),
        ("turn_id", record["parent_turn_id"]),
        ("parent_turn_id", record["turn_id"]),
    ]:
        item = probe(row, "wrong " + field, only_b)
        source_a(item)[field] = value
        yield item
    item = probe(row, "absent chunk digest", only_b)
    del source_a(item)["chunk_version"]
    yield item
    for mode in ("changed", "duplicate", "omitted"):
        item = probe(row, mode + " choice", only_b)
        choices = item["record"]["selections"]
        choice = next(p for p in choices if p["source_id"] == "A_001")
        if mode == "changed":
            choice["quote"] += "不同"
        elif mode == "duplicate":
            choices.append(choice.copy())
        else:
            choices.remove(choice)
        yield item
    for target in ("hit", "ref"):
        item = probe(row, "wrong turn on " + target, only_b)
        if target == "hit":
            other = next(h for h in item["hits"] if h["id"] == "A_001")
        else:
            refs = item["record"]["claims"][0]["refs"]
            other = next(r for r in refs if r["source_id"] == "A_001")
        other["turn_id"] = record["parent_turn_id"]
        yield item
    item = probe(row, "ambiguous child", only_b)
    duplicate = dict(source_a(item), id="duplicate")
    item["record"]["sources"].append(duplicate)
    item["hits"].append({k: duplicate[k] for k in ("id", "doc_id", "page", "text")})
    yield item
    item = probe(row, "self parent", [])
    item["record"]["parent_turn_id"] = item["turnId"]
    yield item
    item = probe(row, "malformed choices", [])
    item["record"]["selections"] = {}
    yield item
    item = probe(row, "unrecorded choices", [])
    del item["record"]["selections"]
    yield item
    for value in [True, False, "yes", 1, {"verified": True}]:
        item = probe(row, f"support {type(value).__name__} {value!r}", both)
        refs = item["record"]["claims"][0]["refs"]
        next(r for r in refs if r["source_id"] == "A_001")["support"] = value
        yield item
    item = probe(row, "unordered choices", both)
    item["record"]["selections"].reverse()
    yield item
    item = probe(row, "unordered sources and hits", both)
    item["record"]["sources"].reverse()
    item["hits"].reverse()
    source_a(item).update(turn_id=row["turnId"], parent_turn_id=record["parent_turn_id"])
    yield item


def test_server_review_windows_and_repeated_parent(desk):
    original = proof.graph(desk, proof.first(desk))
    request = SimpleNamespace(headers={}, state=SimpleNamespace(user={"id": 1}))
    picks = [dict(source_id="A_001", quote=text) for text in ("本期金额为12元", "含其他费用")]
    rows = []
    for name, selections in [("whole", []), ("two excerpts", picks)]:
        body = ReviewRequest(**proof.review(desk, original, selections=selections))
        review = resolve_review(request, body)
        ids = [w["id"] for w in review.windows]
        assert len(ids) == len(set(ids)) >= 2
        windows = [w for w in review.windows if w["parent_source_id"] == "A_001"]
        assert len(windows) == (2 if selections else 1)
        assert all(w["boundary"] == "page_window" and w["chunk_version"] != w["version"]
                   for w in windows)
        if selections:
            assert windows[1]["id"] != windows[1]["chunk_id"]
        raw = "复核记录。" + "".join(f'[{w["id"]} p.{w["page"]}]' for w in review.windows)
        lease = SimpleNamespace(answer=raw, scope=original["doc_id"], scopes=original["scope"])
        record = build_evidence(lease, review.windows, parent=review.parent)
        assert record["selections"] == selections
        rows.append(dict(name=name, status="ok", sid=desk.sid, turnId=record["turn_id"],
                         raw=raw, hits=review.hits(), record=record, expected=ids))
    sdk.check_usage(desk, 1)
    run_node(rows)
    sdk.check_usage(desk, 1)
