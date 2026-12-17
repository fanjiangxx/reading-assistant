"""E1 transaction receipts and SSE through the actual E2 controllers in Node."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests import test_late_session as late
from tests.session_medium import medium
from tests.test_frontend_stop import BROWSER, run_browser
from tests.test_session_transactions import SID, request

RESULTS = ("ok", "before", "after", "offline", "fail")
BAD = (
    "false-string",
    "true-string",
    "false",
    "absent",
    "empty",
    "broken",
    "network",
    "server",
    "number",
)
CASES = [
    *(f"{op}-{case}" for op in ("new", "delete") for case in BAD),
    *(f"ASGI-{case}" for case in RESULTS),
    *(
        f"session_error-{case}"
        for case in ("missing", "failed", "unavailable", "unconfirmed")
    ),
    "pending-A-B-A",
    "unchanged-other-on-refresh-failure",
    "active-delete-refresh-failure",
    "book-switch",
    "changed-account",
    "readback-stale",
    "unconfirmed-persistent",
    "capped-list",
    "active-then-fresh",
    "fresh-after-old-response",
    "memory",
    "wrong-round-proof",
    "late-stop",
    "clear",
    "ASGI-sse",
    "stop-storage",
    "read-late-after-delete",
    "stream-outage",
    "unconfirmed-new",
    "new-known-list-down",
    "background-refusal",
    "fresh-same-choice",
    "renamed",
    "read-missing",
    "stop-tag-only",
    "expired-then-create",
    "pending-cross-switch-failure",
    "missing-stale-list",
    "new-after-same-name",
    "stop-late-account",
    "pending-stale-lookup",
    "review-outage",
    "pending-create-book",
    "same-id-refresh",
    "ASGI-clear-new",
    "background-failed",
    "background-unconfirmed",
    "background-ok",
]


def deletion(m, key):
    sid = SID + "-" + key
    m.seed(sid, "D")
    m.lose = key if key in ("before", "after") else ""
    m.fail = "DELETE FROM session_meta" if key == "fail" else ""
    m.offline = key == "offline"
    result = request(m, "delete", sid, doc="D")
    m.fail = m.lose = ""
    m.offline = False
    detail = request(m, "read", sid, doc="D")
    gone = key in ("ok", "after")
    assert m.rows(sid) == ([] if gone else [("user", "初题")])
    assert bool(m.header(sid)) != gone
    assert detail.status_code == (404 if gone else 200)
    assert not m.sent
    return dict(
        sid=sid,
        http=result.status_code,
        reply=result.json(),
        read=detail.json(),
        code=detail.status_code,
        menu=request(m, "list", doc="D").json(),
    )


def clear_and_recreate(m):
    m.seed(SID, "D")
    cleared = request(m, "clear", doc="D").json()
    m.assert_removed(SID)
    empty = request(m, "list", doc="D").json()
    assert not empty["sessions"]
    created = request(m, "new", doc="D").json()
    sid = created["session_id"]
    assert sid != SID
    menu = request(m, "list", doc="D").json()
    history = request(m, "read", sid, doc="D").json()
    rename = request(m, "rename", sid, doc="D").json()
    renamed = request(m, "list", doc="D").json()
    assert m.header(sid) == ("D", "改题")
    assert not m.rows(sid)
    assert not m.sent
    assert request(m, "delete", sid, doc="D").json()["ok"] is True
    return dict(
        sid=SID,
        cleared=cleared,
        empty=empty,
        created=created,
        list=menu,
        history=history,
        rename=rename,
        renamed=renamed,
    )


@pytest.fixture(scope="module")
def report():
    with (
        pytest.MonkeyPatch.context() as mp,
        contextmanager(medium.__wrapped__)(mp) as m,
    ):
        cycle = clear_and_recreate(m)
        packets = {key: deletion(m, key) for key in RESULTS}
        late.install(m, mp)
        m.seed(SID, "D")
        m.lose = "after"
        result = late.ask(m, "/ask", doc="D", rid="run-1")
        assert not m.sent
        assert len(m.rows(SID)) == 2
        assert late.terminal(result) == "error"
        wire = dict(sid=SID, text=result.text)
    prefix = BROWSER.split("async function setup(")[0]
    matrix = Path(__file__).with_name("session_receipts.mjs").read_text("utf8")
    data = json.dumps(dict(wire=wire, packets=packets, cycle=cycle))
    results = run_browser(
        prefix + "const {wire,packets,cycle}=" + data + ";\n" + matrix
    )
    assert sorted(results) == sorted(CASES)
    return results


@pytest.mark.parametrize("name", CASES)
def test_session_receipt(report, name):
    assert report[name] is True, report[name]
