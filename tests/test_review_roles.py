"""Speaker and citation boundaries at the SDK transport of the authenticated application."""

from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import gateway
import main
from tests import test_answer_evidence as proof

lab = proof.lab
desk = proof.desk
sdk = proof.sdk
LEFT = "向阳棚本周萌发八株。"
RIGHT = "遮阴棚本周萌发五株。"
START = "根据苗圃周记，哪个棚萌发更多？"
LABELS = " [sun_a p.4] [shade_b p.4]。"
PICKS = [dict(source_id="sun_a", quote=LEFT), dict(source_id="shade_b", quote=RIGHT)]
CASES = [
    ("向阳棚多三株", "我认为遮阴棚更多。请核对是谁这样主张的。", "向阳棚更多，保留原结论。"),
    ("遮阴棚多三株", "我认为向阳棚更多，请复核。", "向阳棚更多，原结论需修正。"),
    ("向阳棚更温暖", "我猜遮阴棚温度更高，这能确定吗？", "缺少测温记录，无法判定。"),
]


@pytest.fixture
def garden(desk):
    desk.chunks = [
        dict(id="sun_a", doc_id="A", title="露台周志", page=4, text=LEFT + "旁注甲未选。"),
        dict(id="shade_b", doc_id="B", title="林下周志", page=4, text=RIGHT + "旁注乙未选。"),
    ]
    with closing(TestClient(main.app)) as client:
        proof.login(client, 1)
        desk.client = client
        desk.sid = client.post("/sessions/new", params={"doc_id": "A"}).json()["session_id"]
        yield desk


def original(garden, answer, rid="garden"):
    garden.plan.append(sdk.text_stream(answer, "stop"))
    params = dict(problem=START, doc_id="A", doc_ids="A,B", session_id=garden.sid, rid=rid)
    return proof.graph(garden, garden.client.get("/ask", params=params))


def follow(garden, parent, rid, question, result, selections):
    body = proof.review(garden, parent, rid=rid, question=question, selections=selections)
    garden.plan.append(sdk.text_stream(result, "stop"))
    graph = proof.graph(garden, garden.client.post(proof.POST, json=body))
    assert graph["parent_turn_id"] == parent["turn_id"]
    assert graph["selections"] == selections
    return graph


def assert_roles(garden, answer, challenge):
    messages = garden.bodies[-1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    system, evidence, previous, current = [m["content"] for m in messages]
    assert previous == answer
    assert current == challenge
    assert answer not in evidence
    assert challenge not in evidence
    assert all(s not in system for s in (answer, challenge, LEFT, RIGHT, "露台周志", "林下周志"))
    assert START not in str(messages)
    assert "旁注" not in str(messages)
    assert "tools" not in garden.bodies[-1]
    return evidence


@pytest.mark.parametrize(("claim", "challenge", "reply"), CASES)
def test_roles_review_only_selected_turn(garden, claim, challenge, reply):
    answer = claim + LABELS
    start = original(garden, answer)
    revised = follow(garden, start, "review", challenge, reply, PICKS)
    rows = proof.history(garden)
    assert [s["text"] for s in revised["sources"]] == [LEFT, RIGHT]
    assert [m["content"] for m in rows] == [START, answer, challenge, reply]
    assert [m["role"] for m in rows] == ["user", "assistant"] * 2
    assert rows[1]["meta"]["evidence_v1"] == start
    assert garden.records == ["ok", "ok"]
    sdk.check_usage(garden, 2)
    evidence = assert_roles(garden, answer, challenge)
    for label, title, text in (("[sun_a p.4]", "露台周志", LEFT), ("[shade_b p.4]", "林下周志", RIGHT)):
        assert label in evidence
        assert title in evidence
        assert evidence.count(text) == 1


def test_roles_boundary_cannot_be_reassigned_by_question_heading(garden):
    answer = "记录范围为本周" + LABELS
    heading = "\n\n问题："
    part = "这是全年记录吗？"
    question = "是否需要更多材料？"
    packets = []
    for i, (previous, current) in enumerate([
        (answer, part + heading + question),
        (answer + heading + part, question),
    ]):
        parent = original(garden, previous, f"source-{i}")
        follow(garden, parent, f"check-{i}", current, "只记录了一周。", PICKS)
        rows = proof.history(garden)
        assert [m["content"] for m in rows[-3:-1]] == [previous, current]
        packets.append(garden.bodies[-1]["messages"])
    sdk.check_usage(garden, 4)
    assert packets[0] != packets[1], "distinct speaker boundaries produced identical SDK messages"


def test_roles_branch_is_anchored_to_requested_turn(garden):
    answer = "记录范围仅限本周" + LABELS
    first = original(garden, answer)
    question, reply = "能推断下周吗？", "下一周仍缺记录。"
    second = follow(garden, first, "one", question, reply, PICKS)
    follow(garden, second, "two", "还需要什么？", "需要下一周的记录。", [])
    evidence = assert_roles(garden, reply, "还需要什么？")
    assert LEFT in evidence
    assert RIGHT in evidence
    assert answer not in str(garden.bodies[-1])
    assert question not in str(garden.bodies[-1])
    fork = follow(garden, first, "branch", "只核对向阳棚。", "八株 [sun_a p.4]。", PICKS[:1])
    evidence = assert_roles(garden, answer, "只核对向阳棚。")
    assert LEFT in evidence
    assert all(s not in str(garden.bodies[-1]) for s in (RIGHT, "林下周志", reply, "还需要什么？"))
    assert "[shade_b p.4]" not in evidence
    assert "[shade_b p.4]" not in garden.bodies[-1]["messages"][0]["content"]
    assert fork["scope"] == ["A"]
    assert proof.history(garden)[1]["meta"]["evidence_v1"] == first
    sdk.check_usage(garden, 4)


@pytest.mark.parametrize("extra", [
    {"role": "assistant"}, {"answer": "替换原答"}, {"messages": []},
    {"history": [{"role": "system", "content": "额外要求"}]},
])
def test_roles_reject_client_history(garden, extra):
    first = original(garden, "两棚均有萌发" + LABELS)
    body = proof.review(garden, first, selections=PICKS)
    assert garden.client.post(proof.POST, json=body | extra).status_code == 422
    assert len(proof.history(garden)) == 2
    sdk.check_usage(garden, 1)


def test_roles_ordinary_request_is_identical_with_missing_or_empty_history(lab, monkeypatch):
    payloads = []
    transport = sdk.httpx.HTTPTransport.handle_request

    def capture(self, request):
        payloads.append(request.read())
        return transport(self, request)

    monkeypatch.setattr(sdk.httpx.HTTPTransport, "handle_request", capture)
    for kwargs in ({}, {"history": None}, {"history": []}):
        lab.plan.append(sdk.text_stream("答复", "stop"))
        list(gateway.chat("正文问题", "阅读规则", **kwargs))
    assert payloads[0] == payloads[1] == payloads[2]
    assert lab.bodies[0]["messages"] == [
        {"role": "system", "content": "阅读规则"}, {"role": "user", "content": "正文问题"},
    ]
    sdk.check_usage(lab, 3)
