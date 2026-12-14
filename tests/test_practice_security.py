"""Practice access, evidence, model failure and concurrency boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_practice import (
    DIFF,
    EARLY,
    LATE,
    OTHER,
    REPLY,
    TASK,
    TEXT,
    ask_for_practice,
    credentials,
    move,
    ok,
    post,
    sign_in,
)
from test_practice import mounted as mounted
from test_practice import practice_env as practice_env
from test_practice import rig as rig

import auth
import rate_limit


def test_authentication_identity_and_limiter_run_before_use(rig, monkeypatch):
    client = rig.client
    with TestClient(client.app) as anon:
        assert anon.get("/practice").status_code == 401
        assert anon.post("/practice", json=rig.body).status_code == 401
    mismatch = client.post("/practice", json=rig.body, headers={"X-FinRAG-Account": "old"})
    assert mismatch.status_code == 409
    assert mismatch.headers["X-FinRAG-Account-Changed"] == "1"
    assert client.post("/practice", json=rig.body, headers={"Origin": "https://other.invalid"}).status_code == 403
    monkeypatch.setattr(rate_limit, "check", lambda _: (False, {}))
    assert post(rig).status_code == client.get("/practice").status_code == 429
    assert not rig.calls


def test_shared_page_and_same_label_do_not_cross_accounts(rig):
    a = ok(post(rig))
    client = rig.client
    path = "/practice/" + a["id"]
    client.headers.update(credentials(20))
    assert post(rig).status_code == 404
    assert client.get(path).status_code == move(rig, a, "reveal").status_code == 404
    assert ok(client.get("/practice")) == {"active": None, "due": None}
    assert post(rig, sid="s2-20-one", quote=EARLY).status_code == 409
    assert len(rig.calls) == 1
    rig.plan = [dict(TASK, criterion=OTHER)]
    b = ok(post(rig, sid="s2-20-one"))
    assert b["id"] != a["id"]
    assert b["source"]["doc_id"] == "B"
    assert OTHER in str(rig.calls[1])
    assert TEXT not in str(rig.calls[1])
    assert rig.calls[1][0] == "api.deepseek.com"
    assert rig.calls[1][1]["model"] == "project-model"
    assert {"user:10", "user:20"} == set(rig.limits)


@pytest.mark.parametrize("problem", ["legacy", "stopped", "interrupted", "answer", "scope", "stale",
                                      "missing", "absent", "unprovided", "wrong_page", "ambiguous"])
def test_rejects_untrusted_origins_before_outbound(rig, problem):
    row = rig.rows[rig.body["sid"]][0]
    graph = row["meta"]["evidence_v1"]
    if problem == "legacy":
        row["meta"].clear()
    elif problem in {"stopped", "interrupted"}:
        row["meta"][problem] = True
    elif problem == "answer":
        row["content"] += "changed"
    elif problem == "scope":
        graph["scope"] = ["B"]
    elif problem == "stale":
        rig.chunks[0]["text"] = OTHER
    elif problem == "missing":
        rig.body["source_id"] = "other"
    elif problem == "absent":
        rig.body["turn_id"] = "other"
    elif problem == "unprovided":
        graph["sources"][0]["provided"] = False
    elif problem == "wrong_page":
        rig.chunks[0]["page"] = 3
    else:
        rig.body["quote"] = "重复"
    assert post(rig).status_code in (404, 409)
    assert not rig.calls


def test_revocation_blocks_old_card_and_answer(rig):
    card = ok(post(rig))
    path = "/practice/" + card["id"]
    rig.chunks[0]["text"] = OTHER
    assert rig.client.get(path).status_code == 409
    assert move(rig, card, "submit", answer=REPLY).status_code == 409
    rig.rows.clear()
    assert rig.client.get(path).status_code == 404
    assert len(rig.calls) == 1
    assert ok(move(rig, card, "abandon"))["status"] == "abandoned"


def test_invalid_payload_does_not_echo_private_input(rig):
    for invalid in ({"text": TEXT}, {"timezone": "../../bad"}, {"quote": " "}, {"event_id": ""}):
        r = post(rig, **invalid)
        assert r.status_code == 422
        assert TEXT not in r.text
    assert not rig.calls


@pytest.mark.parametrize("bad", [
    (TASK, "length"), httpx.ReadTimeout("private"), dict(TASK, criterion=OTHER),
    dict(TASK, question=EARLY + "对吗？"), dict(TASK, hint=LATE), dict(TASK, answer=EARLY),
])
def test_unsafe_or_failed_question_never_exposes_answer(rig, bad):
    rig.plan = [bad]
    card = ok(post(rig))
    assert card["question"]
    assert card["question"] != TASK["question"]
    assert card["self_check_only"] is True
    assert EARLY not in str(card)
    assert LATE not in str(card)
    assert "private" not in str(card)
    result = ok(move(rig, card, "submit", answer=REPLY))
    assert result["feedback"]["kind"] == "self_check"
    assert len(rig.calls) == 1


@pytest.mark.parametrize("bad", [
    (DIFF, "length"), httpx.ReadTimeout("private"), dict(DIFF, quote=OTHER),
    dict(DIFF, quote="重复"), dict(DIFF, claim="未说过"), dict(DIFF, score=42),
    dict(kind="self_check"), {}, None,
])
def test_no_verifiable_feedback_means_self_check(rig, bad):
    rig.plan = [TASK, bad]
    card = ok(post(rig))
    card = ok(move(rig, card, "submit", answer=REPLY))
    assert card["feedback"]["kind"] == "self_check"
    assert not card["feedback"]["quote"]
    assert card["source"]["text"] == TEXT
    assert card["rating"] is None
    assert "private" not in str(card)
    assert OTHER not in str(card)
    assert len(rig.calls) == 2
    assert rig.requests[-1]["outcome"] == "error"


def test_late_tool_request_does_not_expose_an_unfinished_question(rig, monkeypatch):
    import practice_model

    def tool(*_args):
        message = {"role": "assistant", "content": json.dumps(TASK), "tool_calls": [{"type": "function"}]}
        return {"choices": [{"message": message, "finish_reason": "stop"}]}

    monkeypatch.setattr(practice_model, "_completion", tool)
    assert ok(post(rig))["question"] != TASK["question"]


def test_repeat_click_and_old_version_never_double_send(rig):
    card = ok(post(rig))
    event = uuid4().hex
    latest = ok(move(rig, card, "submit", answer=REPLY, event_id=event))
    assert ok(move(rig, card, "submit", answer=REPLY, event_id=event)) == latest
    assert move(rig, card, "submit", answer=REPLY).status_code == 409
    assert move(rig, latest, "submit", answer=REPLY).status_code == 409
    assert len(rig.calls) == 2


def test_inflight_feedback_cannot_overwrite_abandonment(rig):
    card = ok(post(rig))
    started, release = Event(), Event()

    def pending():
        started.set()
        release.wait(5)
        return DIFF

    rig.plan = [pending]
    with ThreadPoolExecutor(1) as pool:
        inflight = pool.submit(move, rig, card, "submit", answer=REPLY)
        try:
            assert started.wait(3)
            assert move(rig, card, "submit", answer=REPLY).status_code == 409
            assert ok(move(rig, card, "abandon"))["status"] == "abandoned"
        finally:
            release.set()
        assert inflight.result().status_code == 409
    assert len(rig.calls) == 2
    assert REPLY not in json.dumps(ok(rig.client.get("/practice/" + card["id"])), ensure_ascii=False)


def test_offline_database_never_silently_discards_progress(rig, monkeypatch):
    import practice_store

    @contextmanager
    def offline():
        yield None

    monkeypatch.setattr(practice_store, "cursor", offline)
    assert post(rig).status_code == 503
    assert not rig.calls


def test_creation_replay_cannot_pair_old_feedback_with_replaced_source(rig):
    from test_practice import history

    card = ok(post(rig))
    ok(move(rig, card, "submit", answer=REPLY))
    rig.chunks[0]["text"] = OTHER
    rig.rows[rig.body["sid"]] = history(10, [rig.chunks[0]])
    assert post(rig).status_code == 409
    assert len(rig.calls) == 2


def test_declared_scope_must_be_a_list_of_document_ids(rig):
    rig.rows[rig.body["sid"]][0]["meta"]["evidence_v1"]["scope"] = "AA"
    assert post(rig).status_code == 409
    assert not rig.calls


def test_recovered_lease_allows_new_draft_after_interrupted_feedback(rig):
    from datetime import timedelta

    card = ok(post(rig))

    def replace_during_feedback():
        rig.chunks[0]["text"] = OTHER
        return DIFF

    rig.plan = [replace_during_feedback]
    assert move(rig, card, "submit", answer=REPLY).status_code == 409
    rig.chunks[0]["text"] = TEXT
    rig.clock += timedelta(minutes=2)
    draft = ok(move(rig, card, "draft", draft="重新编辑"))
    assert draft["draft"] == "重新编辑"


def test_cookie_auth_requires_confirmed_account_and_honors_sign_out(rig):
    with TestClient(rig.client.app) as client:
        creds = credentials(10)
        client.cookies.set(auth.COOKIE_NAME, creds["Authorization"].split()[1])
        assert client.get("/practice").status_code == 403
        client.headers["X-FinRAG-Account"] = creds["X-FinRAG-Account"]
        card = ok(client.post("/practice", json=rig.body))
        client.cookies.clear()
        client.cookies.set(auth.COOKIE_NAME, credentials(20)["Authorization"].split()[1])
        stale = client.get("/practice/" + card["id"])
        assert stale.status_code == 409
        assert stale.headers["X-FinRAG-Account-Changed"] == "1"
        client.cookies.clear()
        assert client.get("/practice/" + card["id"]).status_code == 401
    assert len(rig.calls) == 1


def test_reopen_rehydrates_draft_and_only_the_earliest_due_is_shown(rig):
    from datetime import timedelta

    import practice_store
    from routers import practice

    first = ok(post(rig))
    rig.plan = [DIFF, TASK, DIFF]
    a = ok(move(rig, first, "submit", answer=REPLY))
    ok(move(rig, a, "rate", rating="Hard"))
    rig.clock += timedelta(hours=1)
    b = ok(post(rig, quote=EARLY, event_id=uuid4().hex))
    b = ok(move(rig, b, "draft", draft="未交卷"))
    practice_store.ensure_table.cache_clear()
    reopened = type(rig.client.app)()
    reopened.include_router(practice.router)
    with TestClient(reopened, headers=credentials(10)) as client:
        assert ok(client.get("/practice/" + b["id"]))["draft"] == "未交卷"
    b = ok(move(rig, b, "submit", answer=REPLY))
    ok(move(rig, b, "rate", rating="Good"))
    rig.clock += timedelta(days=1)
    assert ok(rig.client.get("/practice"))["due"]["id"] == first["id"]


def test_omission_requires_an_exact_citation(rig):
    rig.plan = [TASK, dict(kind="omission", quote=LATE)]
    card = ok(post(rig))
    result = ok(move(rig, card, "submit", answer="短时重读更好。"))
    assert result["feedback"]["kind"] == "omission"
    assert result["self_check_only"] is False
    assert result["feedback"]["quote"] == LATE
    assert result["rating"] is None


def test_transport_does_not_expose_credential_or_model_reasoning(rig):
    key = rig.keys["api.openai.com"]
    rig.plan = [dict(TASK, hint=key)]
    result = post(rig)
    assert result.status_code == 200
    assert key not in result.text
    assert key not in str(rig.calls)
    assert key not in rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0]
    assert rig.requests[-1]["outcome"] == "error"


def test_mounted_login_ask_explain_retry_and_due_resume(mounted):
    from datetime import timedelta

    state = mounted
    client = state.client
    selection = ask_for_practice(state)
    card = ok(post(state, selection))
    assert card["status"] == "answering"
    assert card["source"]["turn_id"] == selection["turn_id"]
    assert "text" not in card["source"]
    assert ok(client.get("/settings/model"))["scopes"] == ["ask", "tutor", "practice"]
    card = ok(move(state, card, "submit", answer=REPLY))
    assert card["feedback"]["kind"] == "conflict"
    assert card["feedback"]["quote"] == card["source"]["text"] == EARLY
    card = ok(move(state, card, "retry"))
    assert "text" not in card["source"]
    card = ok(move(state, card, "submit", answer="刚读完重读更好"))
    assert card["feedback"]["kind"] == "self_check"
    card = ok(move(state, card, "rate", rating="Hard"))
    assert ok(client.get("/practice"))["due"] is None
    state.clock += timedelta(days=1)
    assert client.post("/auth/logout").status_code == 200
    sign_in(state, 10)
    due = ok(client.get("/practice"))["due"]
    assert due["id"] == card["id"]
    review = ok(move(state, due, "review"))
    saved = ok(move(state, review, "draft", draft="准备复习"))
    assert ok(client.get("/practice/" + due["id"])) == saved
    assert saved["answer"] is None
    assert "text" not in saved["source"]
    assert [body["stream"] for _, body in state.calls] == [True, False, False]
    for host, body in state.calls:
        assert host == "api.openai.com"
        assert body["model"] == "custom-model"
    assert LATE not in str(state.calls[1:])


def test_mounted_switch_expiry_and_changed_source(mounted):
    state = mounted
    selection = ask_for_practice(state)
    card = ok(post(state, selection))
    client = state.client
    path = "/practice/" + card["id"]
    assert client.post("/auth/logout").status_code == 200
    assert client.get(path).status_code == 401
    sign_in(state, 20)
    mismatch = client.post(path, headers={"X-FinRAG-Account": credentials(10)["X-FinRAG-Account"]},
                           json={"action": "submit", "answer": REPLY, "version": 1, "event_id": "old"})
    assert mismatch.status_code == 409
    assert mismatch.headers["X-FinRAG-Account-Changed"] == "1"
    assert client.get(path).status_code == 404
    assert post(state, selection).status_code == 404
    sign_in(state, 10)
    assert ok(client.get(path)) == card
    state.chunks[0]["text"] = OTHER
    assert move(state, card, "submit", answer=REPLY).status_code == 409
    assert len(state.calls) == 2


def test_mounted_expired_cookie_cannot_start_or_change_practice(mounted, monkeypatch):
    selection = ask_for_practice(mounted)
    card = ok(post(mounted, selection))
    monkeypatch.setattr(auth, "_token_minutes", lambda: -1)
    expired = credentials(10)["Authorization"].split()[1]
    mounted.client.cookies.clear()
    mounted.client.cookies.set(auth.COOKIE_NAME, expired)
    assert post(mounted, selection).status_code == 401
    assert move(mounted, card, "submit", answer=REPLY).status_code == 401
    assert len(mounted.calls) == 2


def test_mounted_incomplete_ask_cannot_grant_access(mounted):
    selection = ask_for_practice(mounted, complete=False)
    assert post(mounted, selection).status_code == 404
    assert ok(mounted.client.get("/practice")) == {"active": None, "due": None}
    assert len(mounted.calls) == 1


def test_mounted_interrupted_feedback_reopens_for_self_check(mounted):
    selection = ask_for_practice(mounted)
    mounted.plan = [TASK, (DIFF, "length")]
    card = ok(post(mounted, selection))
    result = ok(move(mounted, card, "submit", answer=REPLY))
    assert result["feedback"]["kind"] == "self_check"
    assert result["source"]["text"] == EARLY
    assert result["due_at"] is None
    assert ok(mounted.client.get("/practice/" + card["id"])) == result
    assert len(mounted.calls) == 3
