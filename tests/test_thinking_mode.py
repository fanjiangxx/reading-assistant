"""One browser preference across both APIs. Exercise the real SDK and graph on synthetic streams."""
import json
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from model_settings import Connection
from tests.test_output_limit import ANSWER, ask, history, text_stream, tool_stream
from tests.test_output_limit import lab as lab
from tests.test_sdk_stream import frame
from thinking_mode import current, resolve, stream_reader

BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL = "deepseek-v4.1-flash-1214"


def configure(lab, monkeypatch, enabled):
    for key in ("FINRAG_MODEL", "FINRAG_TUTOR_MODEL"):
        monkeypatch.setenv(key, MODEL)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", BASE)
    lab.client.headers["X-Zhiye-Thinking"] = "on" if enabled else "off"


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
@pytest.mark.parametrize("enabled", [True, False])
def test_two_modes(lab, monkeypatch, route, enabled):
    configure(lab, monkeypatch, enabled)
    final = text_stream(ANSWER, "stop")
    final.insert(1, frame({"reasoning_content": "核对金额"}))
    if route == "/tutor":
        lookup = tool_stream()
        lookup.insert(1, frame({"reasoning_content": "先读原文"}))
        lab.plan.append(lookup)
    lab.plan.append(final)
    events = ask(lab, route)
    assert events[-1] == ("done", "ok")
    assert len(lab.bodies) == (2 if route == "/tutor" else 1)
    for body in lab.bodies:
        assert body.get("enable_thinking") is enabled
        assert "thinking" not in body
        assert "reasoning_effort" not in body
    progress = [(name, json.loads(raw)) for name, raw in events if name in ("step", "reasoning_delta")]
    texts = [part for kind, part in progress if kind == "reasoning_delta"]
    expected = ["先读原文", "核对金额"] if route == "/tutor" else ["核对金额"]
    assert texts == (expected if enabled else [])
    if route == "/tutor" and enabled:
        assert [kind for kind, _ in progress] == ["reasoning_delta", "step", "step", "reasoning_delta"]
        assistant = next(m for m in lab.bodies[1]["messages"] if m["role"] == "assistant" and m.get("tool_calls"))
        assert assistant["reasoning_content"] == "先读原文"
    if route == "/tutor" and not enabled:
        assert "先读原文" not in str(lab.bodies[1])
    assert "核对金额" not in str(history(lab))
    assert "先读原文" not in str(history(lab))


def test_unrecognized_provider(lab):
    lab.client.headers["X-Zhiye-Thinking"] = "on"
    final = text_stream(ANSWER, "stop")
    final.insert(1, frame({"reasoning_content": "内部记录"}))
    lab.plan.append(final)
    events = ask(lab, "/ask")
    assert "内部记录" not in str(events)
    assert not {"thinking", "enable_thinking", "reasoning_effort"}.intersection(lab.bodies[0])


def test_capabilities_and_preference(monkeypatch):
    monkeypatch.setenv("FINRAG_TUTOR_MODEL", "other")
    key = SecretStr("fixture")
    assert Connection(BASE, MODEL, key).public()["thinking_scopes"] == ["ask"]
    assert Connection(BASE, MODEL, key, custom=True).public()["thinking_scopes"] == ["ask", "tutor"]
    assert "thinking_scopes" not in Connection(BASE, MODEL, SecretStr("")).public()
    assert "thinking_scopes" not in Connection(BASE, "other", key).public()
    override = SimpleNamespace(client=SimpleNamespace(base_url=BASE + "/"), name=MODEL)
    assert resolve(override, preference="on").options() == {"extra_body": {"enable_thinking": True}}
    assert not resolve(override, preference="on").public
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    monkeypatch.setenv("FINRAG_MODEL", "deepseek-v4-flash")
    assert resolve().options() == {"extra_body": {"thinking": {"type": "enabled"}}, "reasoning_effort": "high"}
    assert not resolve().public
    assert resolve().options(rewrite=True) == resolve(preference="off").options() == {
        "extra_body": {"thinking": {"type": "disabled"}}}
    assert not resolve(tutor=True).options()


def test_interleaved_streams_capture_once_and_release(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_BASE_URL", BASE)
    monkeypatch.setenv("FINRAG_MODEL", MODEL)
    request = SimpleNamespace(headers={"X-Zhiye-Thinking": "on"})
    first = stream_reader(request, None, "ask", (current() for _ in range(2)))
    request.headers["X-Zhiye-Thinking"] = "off"
    second = stream_reader(request, None, "ask", (current() for _ in range(2)))
    for _ in range(2):
        assert first().public
        assert not current().public
        assert not second().enabled
        assert current().enabled
