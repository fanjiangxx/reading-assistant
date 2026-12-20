import httpx
import pytest
from test_model_settings import ALICE, PATH, TEST, assert_safe, success
from test_model_settings import service as service


@pytest.mark.parametrize(("status", "reason"), [
    (400, "parameters"), (401, "authentication"), (402, "billing"), (403, "permission"),
    (404, "endpoint"), (429, "rate"), (503, "provider"), (504, "timeout"),
    (httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "network"),
])
def test_model_diagnosis_is_safe_and_consistent(service, caplog, status, reason):
    success(service.alice.put(PATH, json=ALICE), ALICE)

    def failed(_):
        text = "private-upstream " + ALICE["api_key"]
        if isinstance(status, int):
            return httpx.Response(status, json={"error": text}, headers={"X-Private": text})
        raise status(text)

    service.served = failed
    probe = service.alice.post(TEST, json={})
    assert probe.status_code == 502
    assert probe.headers["X-Model-Issue"] == reason
    detail = probe.json()["detail"]
    reply = service.alice.get("/ask", params={"problem": "新提问", "session_id": "s2-81-failure"})
    assert reply.text.count(detail) == 1
    assert "data: error" in reply.text
    assert detail in str(service.saved)
    assert "category=" + reason in caplog.text
    assert_safe(probe.text + str(probe.headers) + reply.text + caplog.text + str(service.saved))


def test_default_auth_failure_is_not_retried(service, monkeypatch):
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "0")
    service.served = lambda _: httpx.Response(401, text="private-upstream")
    reply = service.alice.get("/ask", params={"problem": "新提问", "session_id": "s2-81-auth"})
    assert reply.text.count("模型服务未通过认证") == 1
    assert len([body for _, body in service.requests if body.get("stream")]) == 1
    assert_safe(reply.text + str(service.saved))


def test_missing_config_is_not_a_network_error(service, monkeypatch):
    monkeypatch.delenv("FINRAG_MODEL")
    reply = service.alice.get("/ask", params={"problem": "新提问", "session_id": "s2-81-config"})
    assert reply.text.count("模型配置不完整") == 1
    assert not service.requests
