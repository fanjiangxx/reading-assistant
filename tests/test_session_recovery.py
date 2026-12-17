"""Session recovery through E1 receipts and the production E2 controller modules."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests import test_late_session as late
from tests.session_medium import medium
from tests.test_frontend_stop import BROWSER, run_browser
from tests.test_session_transactions import SID, request

CASES = (
    "after",
    "before",
    "success",
    "move",
    "selection",
    "other-book",
    "account",
    "double",
    "retry",
    "late-create",
    "late-detail",
    "cap",
    "absent",
    "missing",
    "same-name",
    "new",
    "recheck",
    "pending-delete",
    "pending-clear",
    "title-before",
    "title-after",
    "title-ok",
    "title-unreadable",
    "title-no-id",
    "title-other",
    "title-old-account",
    "title-late",
    "title-retry",
    "title-double",
    "missing-new",
    "title-lost",
    "title-return",
    "pending-return",
)


def packet(reply):
    return [reply.status_code, reply.json()]


def create_case(m, fault):
    assert request(m, "list", doc="D").json()["sessions"] == []
    m.lose = fault
    create = request(m, "new", doc="D")
    m.lose = ""
    menu = request(m, "list", doc="D")
    assert create.status_code == (503 if fault else 200)
    if fault:
        assert create.json()["status"] == "unconfirmed"
    rows = menu.json()["sessions"]
    assert len(rows) == (0 if fault == "before" else 1)
    assert not request(m, "list", doc="D", actor=8).json()["sessions"]
    assert not m.sent
    result = dict(create=packet(create), menu=packet(menu))
    if rows:
        sid = rows[0]["session_id"]
        detail = request(m, "read", sid, doc="D")
        assert detail.status_code == 200
        assert not detail.json()["messages"]
        assert not m.rows(sid)
        result.update(sid=sid, detail=packet(detail))
    return result


def rename_case(m, fault):
    m.seed(SID, "D")
    old = request(m, "list", doc="D")
    m.lose = fault
    reply = m.client.post(
        "/sessions/rename",
        json={"session_id": SID, "doc_id": "D", "title": "新题"},
        headers={"actor": "7"},
    )
    m.lose = ""
    assert reply.status_code == (503 if fault else 200)
    if fault:
        assert reply.json()["status"] == "unconfirmed"
    menu = request(m, "list", doc="D")
    detail = request(m, "read", SID, doc="D")
    title = "初题" if fault == "before" else "新题"
    assert m.header(SID) == ("D", title)
    assert menu.json()["sessions"][0]["title"] == title
    assert m.rows(SID) == [("user", "初题")]
    assert not m.sent
    return dict(
        old=packet(old), result=packet(reply), menu=packet(menu), detail=packet(detail)
    )


def run_recovered(m, mp):
    case = create_case(m, "after")
    late.install(m, mp)
    sid = case["sid"]
    result = late.ask(m, "/ask", sid=sid, doc="D", rid="run-1", text="手动续问")
    assert late.terminal(result) == "ok"
    assert len(m.sent) == 1
    assert len(m.rows(sid)) == 2
    assert m.rows(sid)[0] == ("user", "手动续问")
    case.update(
        stream=result.text,
        recent=packet(request(m, "read", sid, doc="D")),
        current=packet(request(m, "list", doc="D")),
    )
    return case


@pytest.fixture(scope="module")
def results():
    data = {"sid": SID, "create": {}, "rename": {}}
    for key, fault in (("ok", ""), ("before", "before"), ("after", "after")):
        for action, factory in (("create", create_case), ("rename", rename_case)):
            with (
                pytest.MonkeyPatch.context() as mp,
                contextmanager(medium.__wrapped__)(mp) as m,
            ):
                data[action][key] = factory(m, fault)
    with (
        pytest.MonkeyPatch.context() as mp,
        contextmanager(medium.__wrapped__)(mp) as m,
    ):
        data["recovered"] = run_recovered(m, mp)
    helper = (
        Path(__file__)
        .with_name("session_receipts.mjs")
        .read_text(encoding="utf8")
        .split("const invalid=")[0]
    )
    assert helper.count("return {row,drop:") == 1
    helper = helper.replace("return {row,drop:", "return {dom,row,drop:")
    cases = Path(__file__).with_name("session_recovery.mjs").read_text(encoding="utf8")
    result = run_browser(
        BROWSER.split("async function setup(")[0]
        + helper
        + "\nconst data="
        + json.dumps(data)
        + ";\n"
        + cases
    )
    assert sorted(result) == sorted(CASES)
    return result


@pytest.mark.parametrize("name", CASES)
def test_recovery(results, name):
    assert results[name] is True, results[name]
