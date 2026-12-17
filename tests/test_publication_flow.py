"""Replay the original library controls on the versioned publication protocol."""

from pathlib import Path
from uuid import UUID

import pytest

from tests import test_frontend_library_operations as old
from tests.test_frontend_stop import run_browser

SCENARIOS = Path(__file__).with_name("desk_publication_flow.js")


def harness():
    source, separator, _ = old.PROBE.read_text("utf8").partition("const report={};")
    assert separator
    hooks = {
        "async function desk(storage=false)": "async function desk(storage=false,initial=collection([b,a]))",
        "lists.push(reply(200,books(b,a)))": "lists.push(reply(200,initial))",
        "assert.equal(state.selectedBook,a);": "assert.equal(state.selectedBook,initial.books.at(-1)?.name||'');",
        "crypto:storage?{subtle:{digest:async()=>new Uint8Array([1,2,3])}}:undefined,":
            "crypto:{randomUUID:()=>crypto.randomUUID(),"
            "subtle:storage?{digest:async()=>new Uint8Array([1,2,3])}:undefined},",
        "function record(method,path,header){":
            "const wire=[];function record(method,path,headers){"
            'const header=headers.get("X-FinRAG-Account");'
            'wire.push([path,headers.get("Idempotency-Key"),headers.get("X-Document-Version")]);',
        'opts.headers.get("X-FinRAG-Account")': "opts.headers",
        'this.headers.get("X-FinRAG-Account")': "this.headers",
        "return {calls:calls.map": "return {wire:wire.slice(),calls:calls.map",
    }
    for original, instrumented in hooks.items():
        assert source.count(original) == 1
        source = source.replace(original, instrumented)
    return source


@pytest.fixture(scope="module")
def rows():
    return run_browser(harness() + SCENARIOS.read_text("utf8"))


test_no_external_actions = old.test_no_external_actions
test_continue_same_receipt = old.test_continue_same_receipt
test_immediate_receipt = old.test_immediate_receipt
test_never_accept_unverified_get = old.test_never_accept_unverified_get
test_terminal_no_retry = old.test_terminal_no_retry
test_retired_receipt = old.test_retired_receipt
test_poll_budget_and_manual_resume = old.test_poll_budget_and_manual_resume
test_retry_only_explicit_failure = old.test_retry_only_explicit_failure
test_parallel_and_new_selection = old.test_parallel_and_new_selection
test_stop_on_identity_loss = old.test_stop_on_identity_loss
test_late_account = old.test_late_account
test_delay_delete_not_optimistic = old.test_delay_delete_not_optimistic
test_confirmed_delete = old.test_confirmed_delete
test_delete_uncertain = old.test_delete_uncertain
test_ordinary_library_shape = old.test_ordinary_library_shape
test_no_unjustified_lookup = old.test_no_unjustified_lookup
test_selected_while_catalog_loading = old.test_selected_while_catalog_loading
test_single_delete_despite_rebuild_and_retry = old.test_single_delete_despite_rebuild_and_retry
test_no_repost_on_pending_read = old.test_no_repost_on_pending_read
test_conflicting_claim_is_not_terminal = old.test_conflicting_claim_is_not_terminal
test_independent_refresh_and_focus = old.test_independent_refresh_and_focus
test_no_blind_resubmit_and_no_account_persistence = old.test_no_blind_resubmit_and_no_account_persistence
test_single_poll_not_held_by_upload = old.test_single_poll_not_held_by_upload
test_confirmed_empty_library_resets_page_controls = old.test_confirmed_empty_library_resets_page_controls
test_no_rebinding_of_prior_confirm = old.test_no_rebinding_of_prior_confirm
test_committed_cannot_prompt_another_post = old.test_committed_cannot_prompt_another_post
test_rejected_refresh_never_replays_post = old.test_rejected_refresh_never_replays_post


@pytest.mark.parametrize("name", [
    "lost", "timeout", "empty", "junk", "noId", "blank", "weird", "pendingNoId", "fake", "fakeSync", "bad202",
])
def test_uncertain_submission(rows, name):
    row = rows[name]
    assert old.paths(row) == ["/upload"]
    assert row["status"] == "unknown"
    assert "未确认" in row["msg"]
    assert row["action"] == "查进度"
    assert not row["visits"]


def test_same_name_never_claims_lost_receipt(rows):
    assert old.paths(rows["earlyCheck"]) == ["/upload"]
    row = rows["checked"]
    assert old.paths(row) == ["/upload", "/upload/status"]
    assert old.lookups(row)[0][2:4] == [None, 2000]
    assert row["wire"][1][1] == row["wire"][2][1]
    row = rows["checkedShelf"]
    assert old.paths(row)[-1] == "/library"
    assert "上传.pdf" in row["shown"]
    assert row["status"] == "unknown"
    assert "未确认" in row["msg"]
    assert row["selected"] == "甲.pdf"
    assert not row["visits"]
    after = rows["found"]
    assert old.paths(after).count("/upload") == 1
    assert len(old.lookups(after)) == 2
    assert old.lookups(after)[1][3] >= 4000
    assert after["status"] == "done"
    assert after["selected"] == "上传.pdf"


@pytest.mark.parametrize("name", ["duplicate", "reused", "oldReceipt"])
def test_job_ownership_cannot_move_between_posts(rows, name):
    row = rows[name]
    assert row["status"] == "unknown"
    assert row["action"] == "查进度"
    assert "未确认" in row["msg"]
    assert len(old.lookups(row)) == (0 if name == "reused" else 1)
    assert old.paths(row).count("/upload") == 2
    keys = [key for path, key, _ in row["wire"] if path == "/upload"]
    assert keys[0] != keys[1]
    assert all(key == keys[0] for path, key, _ in row["wire"] if path.startswith("/upload/status"))


def test_cross_account_new_submission_is_independent(rows):
    row = rows["newOwner"]
    assert old.paths(row) == ["/upload", "/library", "/upload", "/library"]
    calls = row["calls"]
    assert calls[0][4] != calls[1][4] == calls[2][4] == calls[3][4]
    assert row["wire"][1][1] != row["wire"][3][1]
    assert row["queue"] == 1
    assert row["status"] == "done"
    assert row["selected"] == "上传.pdf"


def test_wire_ownership(rows):
    for label, row in rows.items():
        assert row["wire"][0] == ["/library?versions=1", None, None]
        keys = set()
        for call, (url, key, version) in zip(row["calls"], row["wire"][1:], strict=True):
            if call[0] == "POST":
                assert str(UUID(key)) == key, label
                assert UUID(key).version == 4, label
                assert key not in keys, label
                keys.add(key)
                if call[2] in ("甲.pdf", "乙.pdf"):
                    assert version in ("a" * 64, "b" * 64), label
                else:
                    assert version is None, label
            elif call[1] == "/library":
                assert url == "/library?versions=1"
                assert key is version is None
            else:
                assert key in keys, label
                assert version is None, label
                assert url == "/upload/status" + ("?job_id=" + call[2] if call[2] else "")
    assert len(old.lookups(rows["limit"])) == 30
    assert rows["confirmSecond"]["action"] == "确认替换"
    assert old.paths(rows["confirmSecond"]) == ["/upload"]
    assert rows["parallel"]["wire"][2][2] == "a" * 64
    assert rows["beforeRebuild"]["wire"][1][2] == rows["beforeRebuild"]["wire"][2][2] == "a" * 64


@pytest.mark.parametrize("status", ["superseded", "deleted"])
def test_history_needs_verification(rows, status):
    first = rows["first_" + status]
    assert old.paths(first) == ["/upload"]
    assert first["action"] == "查进度"
    assert first["status"] == "unknown"
    assert "未确认" in first["msg"]
    assert "已删除" not in first["msg"]
    assert "已被替换" not in first["msg"]
    final = rows["post_" + status]
    assert old.paths(final) == ["/upload", "/upload/status", "/library"]
    assert old.lookups(final)[0][2] == "j1"
    assert final["status"] == "past"
    assert final["wire"][1][1] == final["wire"][2][1]


@pytest.mark.parametrize("name", ["different", "wrongOp", "differentBook", "uncommitted", "current", "failed", "waiting"])
def test_history_rejects_contradictions(rows, name):
    row = rows["check_" + name]
    assert old.paths(row) == ["/upload", "/upload/status"]
    assert row["status"] == "unknown"
    assert row["action"] == "查进度"
    assert not row["visits"]
    assert row["selected"] == "甲.pdf"


def test_negative_controls(rows):
    assert old.paths(rows["boot"]) == ["/library"]
    assert rows["boot"]["status"] == "error"
    for name in ["noReceipt", "get_wrongOp"]:
        assert rows[name]["status"] == "unknown"
        assert rows[name]["action"] == "查进度"
    for name in ["del_noJob", "del_conflict"]:
        assert "已删除" not in rows[name]["toast"]
        assert rows[name]["selected"] == "甲.pdf"
        assert old.paths(rows[name]) == ["/library/delete"]
    for name in ["unsent", "conflict", "oddHistory"]:
        assert old.paths(rows[name]) == ["/upload"]
        assert "action" not in rows[name]
        assert rows[name]["selected"] == "甲.pdf"
    assert "未送出" in rows["unsent"]["msg"]
    assert "核对" in rows["conflict"]["msg"]


def test_conflict_does_not_authorize_a_lookup(rows):
    for name in ("falseOk", "notSent", "wrongDoc", "wrongOp", "noId", "current", "noProof",
                 "wrongTarget", "wrongVersion", "wrongOutcome"):
        row = rows["badPrior_" + name]
        assert old.paths(row) == ["/upload"]
        assert "action" not in row
        assert row["status"] != "done"
        assert not row["visits"]
        assert row["selected"] == "甲.pdf"


@pytest.mark.parametrize("name", ["checkWait", "laterBook", "laterAccount", "changedQuery"])
def test_manual_history_wait_and_ownership(rows, name):
    assert old.paths(rows["early_" + name]) == ["/upload"]
    row = rows[name]
    assert old.lookups(row)[0][2:4] == ["j1", 4000]
    assert len(old.lookups(row)) == 1
    if name in ("laterAccount", "changedQuery"):
        assert old.paths(row) == ["/upload", "/upload/status"]
        assert not row["queue"]
        assert not row["visits"]
        if name == "changedQuery":
            assert row["focus"] == "auth-submit"
            assert not row["selected"]
        else:
            assert row["draft"] == "保留草稿"
            assert row["selected"] == "乙.pdf"
    else:
        assert old.paths(row) == ["/upload", "/upload/status", "/library"]
        assert row["draft"] == "保留草稿"
        assert row["status"] == "past"
        assert row["selected"] == ("乙.pdf" if name == "laterBook" else "甲.pdf")
        assert row["visits"] == (["乙.pdf"] if name == "laterBook" else [])
