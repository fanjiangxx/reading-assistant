"""Exercise authenticated ASGI requests through the final HTTP transport, offline."""

import json
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import auth
import expand_hits
import gateway
import main
import pipeline
import stream_lifecycle as life
import tutor_agent

PATH = "/settings/model"
TEST = PATH + "/test"
ROUTES = [("GET", PATH), ("PUT", PATH), ("POST", TEST), ("DELETE", PATH)]
DEFAULT = dict(base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
               model="default-model", api_key="default-secret-123456")
ALICE = dict(base_url="https://api.openai.com/v1", model="custom-a", api_key="private-A-890123")
BOB = dict(base_url="https://api.deepseek.com", model="custom-b", api_key="private-B-456789")
SECRETS = [cfg["api_key"] for cfg in (DEFAULT, ALICE, BOB)]


def logged_in(uid):
    user = dict(id=uid, username=f"reader-{uid}")
    client = TestClient(main.app)
    client.cookies.set(auth.COOKIE_NAME, auth.create_access_token(user))
    return client


def generated(body, text="回答"):
    fields = dict(id="reply", created=1, model=body["model"],
                  usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3})
    if not body.get("stream"):
        choice = dict(index=0, message=dict(role="assistant", content=text), finish_reason="stop")
        return httpx.Response(200, json=dict(fields, object="chat.completion", choices=[choice]))
    frames = []
    pieces = [text] if isinstance(text, str) else text
    frames_in = [({"content": piece}, None) for piece in pieces]
    frames_in[0][0]["role"] = "assistant"
    for delta, finish in [*frames_in, ({}, "stop")]:
        choice = dict(index=0, delta=delta, finish_reason=finish)
        frame = dict(fields, object="chat.completion.chunk", choices=[choice])
        frames.append("data: " + json.dumps(frame) + "\n\n")
    frames.append("data: [DONE]\n\n")
    return httpx.Response(200, text="".join(frames), headers={"content-type": "text/event-stream"})


@pytest.fixture
def service(monkeypatch):
    state = SimpleNamespace(requests=[], served=generated, limits=[], saved=[], allowed=True)
    monkeypatch.setenv("FINRAG_JWT_SECRET", "unit-test-authentication-only" * 2)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", DEFAULT["base_url"])
    monkeypatch.setenv("DEEPSEEK_API_KEY", DEFAULT["api_key"])
    monkeypatch.setenv("FINRAG_MODEL", DEFAULT["model"])
    monkeypatch.setenv("FINRAG_TUTOR_MODEL", "default-tutor")
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setattr(auth, "_fetch_user", lambda where, uid: {"id": uid} if uid in (81, 82) else None)
    monkeypatch.setattr(gateway, "_client", None)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("unexpected network"))
    monkeypatch.setattr(life, "get", lambda _: [{"role": "user", "content": "上次提问"}])
    monkeypatch.setattr(life, "session_exists", lambda _: True)
    monkeypatch.setattr(life, "append", lambda *a, **kw: state.saved.append((a, kw)))
    hit = {"id": "part", "doc_id": "ref", "page": 1, "text": "书中证据"}
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [hit])
    monkeypatch.setattr(expand_hits, "load_chunks", lambda: [hit])
    monkeypatch.setattr(tutor_agent, "load_chunks", lambda: [hit])
    monkeypatch.setattr(tutor_agent, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor_agent, "ensure_bm25", lambda _: None)

    def check(identity):
        state.limits.append(identity)
        return state.allowed, {"retry_after": 3}

    def send(_transport, request):
        body = json.loads(request.read())
        state.requests.append((request, body))
        return state.served(body)

    monkeypatch.setattr(life.rate_limit, "check", check)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    state.alice, state.bob = logged_in(81), logged_in(82)
    yield state
    state.allowed = True
    for client in (state.alice, state.bob):
        client.delete(PATH)
        client.close()


def assert_safe(text):
    for secret in SECRETS:
        assert secret not in text
        assert secret[-6:] not in text
    assert "private-upstream" not in text


def success(response, config):
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert_safe(response.text + str(response.headers))
    data = response.json()
    assert data == dict(source="default" if config is DEFAULT else "custom",
                        base_url=config["base_url"], model=config["model"], has_key=True,
                        allowed_base_urls=data["allowed_base_urls"], persistence="session",
                        scopes=["ask", "tutor", "practice"])
    assert all(c["base_url"] in data["allowed_base_urls"] for c in (DEFAULT, ALICE, BOB))
    return data


def outgoing(pair, config):
    request, body = pair
    assert request.method == "POST"
    assert str(request.url) == config["base_url"] + "/chat/completions"
    assert request.headers["authorization"] == "Bearer " + config["api_key"]
    assert body["model"] == config["model"]
    assert_safe(str(request.url) + str(body))
    return body


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_requires_login_and_limits_by_user(service, method, path):
    response = TestClient(main.app).request(method, path, json=ALICE)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert isinstance(response.json()["detail"], str)
    assert not service.limits
    service.allowed = False
    denied = service.alice.request(method, path, json=ALICE if method == "PUT" else {})
    assert denied.status_code == 429
    assert isinstance(denied.json()["detail"], str)
    assert service.limits == ["user:81"]
    assert not service.requests


def test_save_refresh_current_test_reset_and_isolation(service):
    a, b = service.alice, service.bob
    default = success(a.get(PATH), DEFAULT)
    assert not service.requests
    assert success(a.post(TEST, json={}), DEFAULT) == default
    saved = success(a.put(PATH, json=ALICE), ALICE)
    assert success(logged_in(81).get(PATH), ALICE) == saved
    assert success(b.get(PATH), DEFAULT) == default
    success(b.put(PATH, json=BOB), BOB)
    assert success(a.post(TEST, json={}), ALICE) == saved
    assert success(a.delete(PATH), DEFAULT) == default
    assert success(a.get(PATH), DEFAULT) == default
    success(b.post(TEST, json={}), BOB)
    prompts = []
    for pair, config in zip(service.requests, (DEFAULT, ALICE, BOB, ALICE, BOB), strict=True):
        body = outgoing(pair, config)
        assert not body.get("stream")
        assert 0 < pair[0].extensions["timeout"]["read"] <= 15
        assert len(body["messages"]) == 1
        prompt = body["messages"][0]["content"]
        assert 0 < len(prompt) < 64
        assert "书中证据" not in prompt
        assert "上次提问" not in prompt
        prompts.append(prompt)
    assert len(set(prompts)) == 1


@pytest.mark.parametrize("bad", [
    {}, {"api_key": None}, {"api_key": " "}, {"api_key": "abc\nsecond"},
    {"model": ALICE["api_key"]}, {"model": ""}, {"model": ["invalid"]},
    {"base_url": "http://127.0.0.1"}, {"base_url": "https://localhost"},
    {"base_url": "https://api.openai.com@localhost/v1"},
    {"base_url": "https://api.openai.com.evil.invalid/v1"},
    {"base_url": ALICE["base_url"] + "?key=" + ALICE["api_key"]},
    {"base_url": ALICE["base_url"] + "/../v1"}, {"user_id": 82},
])
def test_reject_invalid_without_echo_or_probe(service, bad):
    response = service.alice.put(PATH, json={**ALICE, **bad} if bad else {})
    assert response.status_code in (400, 422)
    assert isinstance(response.json()["detail"], str)
    assert_safe(response.text)
    assert not service.requests


def test_reject_bad_body_cross_origin_and_draft_on_test(service):
    a = service.alice
    for response in (
        a.put(PATH, content=b'{"private-upstream":', headers={"content-type": "application/json"}),
        a.put(PATH, json=ALICE, headers={"Origin": "https://evil.invalid"}),
        a.delete(PATH, headers={"Sec-Fetch-Site": "cross-site"}),
        a.post(TEST, json=ALICE),
        a.post(TEST, content="{}"),
    ):
        assert response.status_code in (400, 403, 415, 422)
        assert isinstance(response.json()["detail"], str)
        assert_safe(response.text)
    assert not service.requests


def test_nonpublic_default_and_missing_key(service, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://private-upstream.invalid/" + DEFAULT["api_key"])
    response = service.alice.get(PATH)
    assert response.json()["base_url"] == ""
    assert_safe(response.text)
    assert service.alice.post(TEST, json={}).is_error
    monkeypatch.setenv("DEEPSEEK_BASE_URL", DEFAULT["base_url"])
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert service.alice.get(PATH).json()["has_key"] is False
    assert service.alice.post(TEST, json={}).is_error
    assert not service.requests


@pytest.mark.parametrize("failure", ["redirect", "error", "empty", "malformed", "timeout", "refusal"])
def test_rejected_probe_never_commits_or_forwards(service, caplog, failure):
    a = service.alice
    success(a.put(PATH, json=ALICE), ALICE)

    def fail(body):
        message = "private-upstream " + BOB["api_key"]
        if failure == "redirect":
            return httpx.Response(307, headers={"location": ALICE["base_url"]})
        if failure == "error":
            return httpx.Response(503, json={"error": message})
        if failure == "empty":
            return generated(body, "   ")
        if failure == "malformed":
            return httpx.Response(200, text=message)
        if failure == "refusal":
            choice = dict(message={"content": "无法响应", "refusal": "拒绝"}, finish_reason="error")
            return httpx.Response(200, json={"choices": [choice]})
        raise httpx.ReadTimeout(message)

    service.served = fail
    response = a.put(PATH, json=BOB)
    assert response.is_error
    assert isinstance(response.json()["detail"], str)
    assert_safe(response.text + caplog.text)
    success(a.get(PATH), ALICE)
    service.served = generated
    success(a.post(TEST, json={}), ALICE)
    for pair, config in zip(service.requests, (ALICE, BOB, ALICE), strict=True):
        outgoing(pair, config)


def test_concurrent_reset_cancels_stale_save(service):
    a = service.alice
    started, resume = Event(), Event()

    def blocked(body):
        started.set()
        assert resume.wait(5)
        return generated(body)

    service.served = blocked
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(a.put, PATH, json=ALICE)
        try:
            assert started.wait(4)
            success(logged_in(81).delete(PATH), DEFAULT)
        finally:
            resume.set()
        assert future.result().status_code == 409
    success(a.get(PATH), DEFAULT)


def test_session_expires_and_changed_host_requires_new_key(service, monkeypatch):
    import model_settings

    now = model_settings.monotonic()
    a = service.alice
    success(a.put(PATH, json=ALICE), ALICE)
    rejected = a.put(PATH, json=dict(BOB, api_key=ALICE["api_key"]))
    assert rejected.status_code in (400, 422)
    assert len(service.requests) == 1
    monkeypatch.setattr(model_settings, "monotonic", lambda: now + 86400)
    success(a.get(PATH), DEFAULT)


def test_in_flight_rewrite_and_answer_stay_bound_to_one_connection(service):
    a = service.alice
    success(a.put(PATH, json=ALICE), ALICE)
    service.requests.clear()
    started, resume = Event(), Event()

    def blocked(body):
        if "上次提问" in str(body) and not body.get("stream"):
            started.set()
            assert resume.wait(6)
        return generated(body)

    service.served = blocked
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(a.get, "/ask", params=dict(problem="追问", session_id="s2-81-thread"))
        try:
            assert started.wait(4)
            success(logged_in(81).put(PATH, json=BOB), BOB)
            success(service.bob.put(PATH, json=ALICE), ALICE)
            assert "data: ok" in logged_in(81).get("/ask?problem=second").text
        finally:
            resume.set()
        assert "data: ok" in future.result().text
    for pair, config in zip(service.requests, (ALICE, BOB, ALICE, BOB, ALICE), strict=True):
        outgoing(pair, config)


@pytest.mark.parametrize("path", ["/ask", "/tutor"])
def test_upstream_errors_stay_private(service, caplog, path):
    success(service.alice.put(PATH, json=ALICE), ALICE)
    message = "private-upstream " + ALICE["api_key"]
    service.served = lambda _: httpx.Response(401, json={"error": {"message": message}})
    response = service.alice.get(path, params={"problem": "新提问", "session_id": "s2-81-err"})
    assert "data: error" in response.text
    assert response.text.count("模型服务未通过认证") == 1
    assert "模型服务未通过认证" in str(service.saved)
    assert_safe(response.text + caplog.text + str(service.saved))


@pytest.mark.parametrize("path", ["/ask", "/tutor"])
@pytest.mark.parametrize("config", [ALICE, DEFAULT], ids=["custom", "default"])
def test_success_status_cannot_echo_credentials(service, caplog, path, config):
    if config is ALICE:
        success(service.alice.put(PATH, json=ALICE), ALICE)
    service.served = lambda body: generated(body, "private-upstream " + config["api_key"])
    response = service.alice.get(path, params={"problem": "新提问", "session_id": "s2-81-err"})
    assert "data: error" in response.text
    assert_safe(response.text + caplog.text + str(service.saved))
    for request, _ in service.requests:
        assert_safe(request.content.decode())


def test_invalid_generation_and_duplicate_input_cannot_replace(service):
    a = service.alice
    success(a.put(PATH, json=ALICE), ALICE)
    raw = json.dumps(BOB)[:-1] + ', "model": "duplicate"}'
    bad = a.put(PATH, content=raw, headers={"content-type": "application/json"})
    assert bad.status_code == 400
    assert len(service.requests) == 1
    service.served = lambda body: generated(body, BOB["api_key"])
    assert a.put(PATH, json=BOB).is_error
    success(a.get(PATH), ALICE)


def test_credential_split_across_stream_frames(service):
    success(service.alice.put(PATH, json=ALICE), ALICE)
    service.served = lambda body: generated(body, list(ALICE["api_key"]))
    result = service.alice.get("/ask?problem=check")
    assert "data: error" in result.text
    assert "data: p" not in result.text


def test_failed_switch_preserves_actual_inference(service):
    a = service.alice
    success(a.put(PATH, json=ALICE), ALICE)
    service.served = lambda _: httpx.Response(503)
    assert a.put(PATH, json=BOB).is_error
    service.served = generated
    assert "data: ok" in a.get("/ask?problem=after").text
    outgoing(service.requests[-1], ALICE)


@pytest.mark.parametrize("path", ["/ask", "/tutor"])
def test_shared_usage_does_not_expose_user_model(service, path):
    success(service.alice.put(PATH, json=ALICE), ALICE)
    assert "data: ok" in service.alice.get(path, params={"problem": "测试"}).text
    stats = service.bob.get("/stats").json()["recent_llm"]
    assert stats[-1]["model"] == "custom"
    assert ALICE["model"] not in str(stats)
    assert_safe(str(stats))


def test_real_ask_rewrite_tutor_and_default_after_reset(service):
    a, b = service.alice, service.bob
    success(a.put(PATH, json=ALICE), ALICE)
    success(b.put(PATH, json=BOB), BOB)
    service.requests.clear()
    for client, cfg in [(a, ALICE), (b, BOB), (a, DEFAULT)]:
        if cfg is DEFAULT:
            success(a.delete(PATH), DEFAULT)
        ask = client.get("/ask", params=dict(problem="新提问", session_id="s2-81-sid" if client is a else "s2-82-sid"))
        assert "data: 回答" in ask.text
        assert "data: ok" in ask.text
        rewrite, answer = (outgoing(pair, cfg) for pair in service.requests)
        assert "上次提问" in str(rewrite)
        assert not rewrite.get("stream")
        assert answer["stream"]
        assert "书中证据" in str(answer)
        if cfg is not DEFAULT:
            for item in (rewrite, answer):
                assert {"thinking", "stream_options", "reasoning_effort"}.isdisjoint(item)
        service.requests.clear()
        tutor = client.get("/tutor", params=dict(problem="教我"))
        assert "data: 回答" in tutor.text
        assert "data: ok" in tutor.text
        assert len(service.requests) == 1
        target = dict(cfg, model="default-tutor") if cfg is DEFAULT else cfg
        assert outgoing(service.requests.pop(), target)["tools"]
        assert_safe(ask.text + tutor.text + str(service.saved))
