"""Offline real upload, account and deletion controllers, with synthetic time and receipts."""

from pathlib import Path

import pytest

from tests.test_frontend_stop import run_browser

PROBE = Path(__file__).with_name("desk_library_operations.js")


@pytest.fixture(scope="module")
def rows():
    from tests.test_publication_flow import SCENARIOS, harness

    return run_browser(harness() + SCENARIOS.read_text("utf8"))


def paths(row):
    return [call[1] for call in row["calls"]]


def lookups(row):
    return [call for call in row["calls"] if call[1] == "/upload/status"]


def test_no_external_actions(rows):
    for name, row in rows.items():
        assert not row["errors"], name
        if name != "storage":
            assert not row["writes"], name
        for method, route, _, _, _ in row["calls"]:
            assert (method, route) in {
                ("POST", "/upload"), ("GET", "/upload/status"),
                ("GET", "/library"), ("POST", "/library/delete"),
            }, name


@pytest.mark.parametrize(("name", "minimum"), [("pending", [3000, 7000]), ("date", [6000]), ("queue", [1, 2, 3])])
def test_continue_same_receipt(rows, name, minimum):
    row = rows[name]
    assert paths(row) == ["/upload", *(["/upload/status"] * len(minimum)), "/library"]
    assert row["status"] == "done"
    for call, wait in zip(lookups(row), minimum, strict=True):
        assert call[2] == "j1"
        assert call[3] >= wait
    if name == "pending":
        assert lookups(row)[1][3] - lookups(row)[0][3] >= 4000


@pytest.mark.parametrize("name", ["ready", "sync", "refreshFail"])
def test_immediate_receipt(rows, name):
    row = rows[name]
    assert paths(row) == ["/upload", "/library"]
    assert row["status"] == "done"
    if name == "refreshFail":
        assert "刷新" in row["msg"]
        assert row["selected"] == "甲.pdf"
        assert row["shown"]


@pytest.mark.parametrize("name", [
    "lost", "timeout", "empty", "junk", "noId", "blank", "weird", "pendingNoId", "fake", "fakeSync", "bad202",
])
def test_uncertain_submission(rows, name):
    row = rows[name]
    assert paths(row) == ["/upload"]
    assert row["status"] != "done"
    assert "未确认" in row["msg"]
    assert row["action"] == "查进度"


def test_same_name_never_claims_lost_receipt(rows):
    row = rows["checked"]
    assert paths(row) == ["/upload", "/upload/status"]
    assert lookups(row)[0][2] is None
    assert row["wire"][1][1] == row["wire"][2][1]
    assert row["status"] != "done"
    assert "未确认" in row["msg"]
    assert row["selected"] == "甲.pdf"
    assert not row["visits"]


@pytest.mark.parametrize("name", [
    "wrong", "missing", "mismatch", "stale", "false", "string", "unsigned", "noChunks", "unknown",
    "wrongPending", "uncommitted", "broken", "notFound",
])
def test_never_accept_unverified_get(rows, name):
    row = rows["get_" + name]
    assert paths(row) == ["/upload", "/upload/status"]
    assert row["status"] != "done"
    assert row["action"] == "查进度"
    assert "未确认" in row["msg"]


@pytest.mark.parametrize("name", ["invalid", "tooLarge", "noAccess", "get_denied"])
def test_terminal_no_retry(rows, name):
    row = rows[name]
    assert "action" not in row
    assert row["status"] != "done"
    assert len(row["calls"]) == {"invalid": 0, "get_denied": 2}.get(name, 1)
    if name in ("noAccess", "get_denied"):
        assert "未确认" in row["msg"]
        assert "internal" not in row["msg"]


@pytest.mark.parametrize("name", ["deleted", "superseded", "post_deleted", "post_superseded"])
def test_retired_receipt(rows, name):
    row = rows[name]
    assert paths(row)[-1] == "/library"
    assert paths(row).count("/upload") == 1
    assert row["selected"] == "甲.pdf"
    assert not row["visits"]
    assert row["status"] != "done"
    assert "action" not in row
    assert ("删除" if "deleted" in name else "替换") in row["msg"]


def test_poll_budget_and_manual_resume(rows):
    first, after = rows["limit"], rows["manual"]
    assert 1 < len(lookups(first)) <= 60
    assert first["action"] == "查进度"
    assert len(lookups(after)) == len(lookups(first)) + 1
    assert all(c[2] == "j1" for c in lookups(after))
    assert paths(after).count("/upload") == 1
    assert after["status"] == "done"


def test_retry_only_explicit_failure(rows):
    assert rows["failed"]["action"] == "重新上传"
    row = rows["retry"]
    assert paths(row) == ["/upload", "/upload/status", "/upload", "/upload/status", "/library"]
    assert [c[2] for c in lookups(row)] == ["j1", "j2"]
    assert row["status"] == "done"


def test_parallel_and_new_selection(rows):
    assert rows["parallel"]["status"] == rows["both"]["status"] == "done"
    assert [c[2] for c in lookups(rows["both"])] == ["j1", "j2"]
    assert rows["switched"]["selected"] == "乙.pdf"
    assert rows["switched"]["visits"] == ["乙.pdf"]


@pytest.mark.parametrize("name", ["expired", "replaced", "get_swapped", "get_unauth", "del_swapped"])
def test_stop_on_identity_loss(rows, name):
    row = rows[name]
    assert not row["queue"]
    assert not row["selected"]
    assert not row["toast"]
    assert "/library" not in paths(row)
    if name in ("replaced", "get_swapped", "del_swapped"):
        assert row["focus"] == "auth-submit"


@pytest.mark.parametrize("name", ["late_pending", "late_get", "late_xhr", "late_list", "del_newUser"])
def test_late_account(rows, name):
    row = rows[name]
    assert row["selected"] == "乙.pdf"
    assert not row["queue"]
    assert not row["toast"]
    assert not row["visits"]
    assert not row["shown"]
    assert len(row["calls"]) == {"late_get": 2, "late_list": 3}.get(name, 1)


def test_delay_delete_not_optimistic(rows):
    row = rows["pre_removed"]
    assert paths(row) == ["/library/delete"]
    assert row["calls"][0][2] == "甲.pdf"
    assert row["selected"] == "甲.pdf"
    assert "甲.pdf" in row["shown"]
    assert not row["toast"]


@pytest.mark.parametrize("name", ["removed", "legacyDel", "rebuilt", "refreshLost", "switch"])
def test_confirmed_delete(rows, name):
    row = rows["del_" + name]
    assert paths(row) == ["/library/delete", "/library"]
    assert "已删除" in row["toast"]
    if name == "refreshLost":
        assert "刷新" in row["toast"]
        assert row["shown"]
    elif name == "rebuilt":
        assert "甲.pdf" in row["shown"]
        assert "同名" in row["toast"]
    else:
        assert row["selected"] == "乙.pdf"
        assert row["visits"] == ["乙.pdf"]


@pytest.mark.parametrize("name", ["ambiguous", "lost", "wrong", "bad", "gone", "rejected"])
def test_delete_uncertain(rows, name):
    row = rows["del_" + name]
    assert paths(row).count("/library/delete") == 1
    assert "已删除" not in row["toast"]
    assert row["toast"]
    assert row["selected"] == "甲.pdf"
    assert "甲.pdf" in row["shown"]
    assert not row["visits"]
    if name == "rejected":
        assert paths(row) == ["/library/delete"]


def test_ordinary_library_shape(rows):
    assert rows["boot"]["shown"] == ["甲.pdf", "乙.pdf"]
    assert rows["boot"]["selected"] == "甲.pdf"


@pytest.mark.parametrize("name", ["duplicate", "reused", "oldReceipt"])
def test_job_ownership_cannot_move_between_posts(rows, name):
    row = rows[name]
    assert row["status"] != "done"
    assert row["action"] == "查进度"
    assert len(lookups(row)) == (0 if name == "reused" else 1)
    assert paths(row).count("/upload") == 2


@pytest.mark.parametrize("name", ["mustWait", "early", "partialReady", "pendingBad", "tooLong"])
def test_no_unjustified_lookup(rows, name):
    row = rows[name]
    assert paths(row) == ["/upload"]
    assert row["status"] != "done"
    assert "未确认" in row["msg"]
    assert row["action"] != "重新上传"


def test_selected_while_catalog_loading(rows):
    for name in ("lateSelection", "olderList"):
        assert rows[name]["selected"] == "乙.pdf"
        assert rows[name]["visits"] == ["乙.pdf"]


def test_single_delete_despite_rebuild_and_retry(rows):
    row = rows["reupload"]
    assert paths(row) == ["/library/delete", "/upload", "/library", "/library"]
    assert "甲.pdf" in row["shown"]
    assert "同名" in row["toast"]
    assert paths(rows["recheck"]) == ["/library/delete", "/library", "/library"]
    assert "甲.pdf" in rows["recheck"]["shown"]


def test_no_repost_on_pending_read(rows):
    row = rows["pendingGet"]
    assert paths(row).count("/upload") == 1
    assert row["status"] == "done"
    assert [c[2] for c in lookups(row)] == ["j1", "j1"]


@pytest.mark.parametrize("name", ["contradiction", "shadow", "invalidRetry"])
def test_conflicting_claim_is_not_terminal(rows, name):
    row = rows[name]
    assert paths(row) == ["/upload", "/upload/status"]
    assert row["action"] == "查进度"
    assert "未确认" in row["msg"]


def test_independent_refresh_and_focus(rows):
    row = rows["invalidList"]
    assert row["status"] == "done"
    assert "刷新" in row["msg"]
    assert row["selected"] == "甲.pdf"
    assert row["shown"] == ["乙.pdf", "甲.pdf"]
    assert rows["checked"]["focus"] == "button"


def test_no_blind_resubmit_and_no_account_persistence(rows):
    assert paths(rows["legacyRetry"]) == ["/upload", "/upload/status", "/library"]
    assert rows["legacyRetry"]["status"] == "done"
    assert rows["storage"]["writes"]
    for key, name in rows["storage"]["writes"]:
        assert key.startswith("finrag_selected_book:")
        assert name in ("甲.pdf", "上传.pdf")


def test_single_poll_not_held_by_upload(rows):
    row = rows["concurrency"]
    assert paths(row) == ["/upload", "/upload"]
    assert [call[2] for call in rows["capacity"]["calls"]] == ["上传.pdf", "乙.pdf", "甲.pdf"]


def test_confirmed_empty_library_resets_page_controls(rows):
    row = rows["last"]
    assert not row["selected"]
    assert row["pages"] == 0
    assert row["disabled"]
    assert row["focus"] == "button"


def test_no_rebinding_of_prior_confirm(rows):
    row = rows["detach"]
    assert paths(row) == ["/library"]
    assert row["selected"] == "甲.pdf"
    assert "已删除" not in row["toast"]


def test_committed_cannot_prompt_another_post(rows):
    assert rows["committed"]["action"] == "查进度"
    assert "未确认" in rows["committed"]["msg"]
    assert rows["oddHistory"]["status"] != "done"
    assert "未确认" in rows["oddHistory"]["msg"]


def test_cross_account_new_submission_is_independent(rows):
    row = rows["newOwner"]
    assert paths(row) == ["/upload", "/library", "/upload", "/library"]
    assert row["calls"][0][4] != row["calls"][1][4] == row["calls"][2][4] == row["calls"][3][4]
    assert row["wire"][1][1] != row["wire"][3][1]
    assert row["queue"] == 1
    assert row["status"] == "done"


def test_rejected_refresh_never_replays_post(rows):
    row = rows["reviewAfterReady"]
    assert paths(row) == ["/upload", "/library", "/library"]
    assert row["status"] == "done"
    assert "刷新" not in row["msg"]
    assert "action" not in row
