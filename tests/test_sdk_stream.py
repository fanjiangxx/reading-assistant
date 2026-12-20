"""Exercise the installed SDK's SSE decoder, without a network or a model."""

import json
from contextlib import ExitStack
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from openai import APIConnectionError, APIError, OpenAI
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import ChoiceDelta

import expand_hits
import gateway
import pipeline
import stream_lifecycle as life
from answer_contract import REFUSAL_SENTENCE
from eval.run_prompt_injection import collect_answer
from model_transport import RequestModel
from routers import chat, security

HIT = {"id": "unit_a", "page": 3, "doc_id": "unit", "text": "合成证据"}
QUESTION = "合成问题"
PARTS = ["分", "段中文", " [unit_", "a p.3]"]
ANSWER = "".join(PARTS)


def frame(delta, finish=None):
    choice = dict(index=0, delta=delta, finish_reason=finish)
    return dict(id="test", object="chat.completion.chunk", created=1, model="unit", choices=[choice])


STOP = frame({}, "stop")
USAGE = dict(STOP, choices=[], usage=dict(prompt_tokens=7, completion_tokens=4, total_tokens=11))
ERROR = {"error": {"message": "synthetic-upstream-detail"}}


class Wire(httpx.SyncByteStream):
    def __init__(self, frames):
        self.frames = frames
        self.closes = 0
        self.read = 0

    def __iter__(self):
        for item in self.frames:
            self.read += 1
            if isinstance(item, Exception):
                raise item
            raw = json.dumps(item, ensure_ascii=False).encode()
            yield b"data: "
            for i in range(0, len(raw), 7):
                yield raw[i:i + 7]
            yield b"\n\n"
        yield b"data: [DONE]\n\n"
        pytest.fail("read beyond [DONE]")

    def close(self):
        self.closes += 1


@pytest.fixture
def sdk(monkeypatch):
    state = SimpleNamespace(frames=[], wires=[], calls=[], records=[], history=[])

    def send(request):
        assert json.loads(request.content)["stream"] is True
        stream = Wire(state.frames)
        state.wires.append(stream)
        return httpx.Response(200, stream=stream, headers={"Content-Type": "text/event-stream"})

    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://unit.invalid/v1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    monkeypatch.setenv("FINRAG_MODEL", "unit")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setattr(gateway, "_client", None)
    monkeypatch.setattr(gateway, "project_http", lambda: httpx.Client(
        transport=httpx.MockTransport(send), trust_env=False,
    ))
    monkeypatch.setattr(life.metrics, "record_llm_call", lambda **kw: state.calls.append(kw))
    monkeypatch.setattr(life.metrics, "record_request", lambda **kw: state.records.append(kw))
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [HIT])
    monkeypatch.setattr(expand_hits, "load_chunks", lambda: [HIT])
    monkeypatch.setattr(life, "get", lambda _: [])
    monkeypatch.setattr(life, "session_exists", lambda _: True)
    monkeypatch.setattr(life.rate_limit, "check", lambda _: (True, {}))

    def append(sid, role, text, doc, **kwargs):
        state.history.append((role, text, kwargs))

    monkeypatch.setattr(life, "append", append)
    with gateway._get_client() as client, ExitStack() as retained:
        plain = retained.enter_context(OpenAI(
            base_url="https://unit.invalid/v1", api_key="synthetic",
            http_client=gateway.project_http(), max_retries=0,
        ))
        state.connection = RequestModel("alias", plain)
        original = client.chat.completions.create

        def create(**kwargs):
            # Retain the SDK object so collection cannot hide an unclosed response.
            stream = original(**kwargs)
            retained.callback(stream.close)
            return stream

        monkeypatch.setattr(client.chat.completions, "create", create)
        yield state


def signed_in(request: Request):
    request.state.user = {"id": 7, "username": "reader"}


def ask_web():
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[security.require_user] = signed_in
    with TestClient(app) as client:
        response = client.get("/ask", params={"problem": QUESTION, "session_id": "s2-7-synthetic"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return response.text


def test_native_optional_field_absent(sdk):
    sdk.frames = [frame({"role": "assistant"}), frame({"content": "甲"}), STOP, USAGE]
    first, second, stop, usage = gateway.chat(QUESTION, "system")
    assert isinstance(first, ChatCompletionChunk)
    assert isinstance(first.choices[0].delta, ChoiceDelta)
    assert "reasoning_content" not in second.choices[0].delta.model_fields_set
    assert second.choices[0].delta.content == "甲"
    assert stop.choices[0].finish_reason == "stop"
    assert usage.choices == []


@pytest.mark.parametrize("extension", [{}, {"reasoning_content": None}, {"reasoning_content": "思考"}])
@pytest.mark.parametrize("custom", [False, True])
def test_stream_channels_and_usage(sdk, extension, custom):
    sdk.frames = [
        frame({"role": "assistant", "content": ""}), frame({"content": None}),
        frame({"refusal": "元数据"}), frame({"tool_calls": [{"index": 0, "id": "tool"}]}),
        frame(dict(extension, content=PARTS[0])), *(frame({"content": s}) for s in PARTS[1:]),
        STOP, USAGE,
    ]
    connection = sdk.connection if custom else None
    hits, stream, _ = pipeline.begin_ask(QUESTION, connection=connection)
    assert hits == [dict(HIT, expanded=False)]
    thoughts = [(True, "思考", "")] if extension.get("reasoning_content") else []
    assert list(stream) == [*thoughts, *((True, "", s) for s in PARTS)]
    assert sdk.wires[0].closes == 1
    call, = sdk.calls
    assert call["model"] == ("custom" if custom else "unit")
    assert call["usage"] == dict(input_tokens=7, output_tokens=4, total_tokens=11)
    assert 0 <= call["ttft_ms"] <= call["total_ms"]


@pytest.mark.parametrize("consumer", ["pipeline", "generate"])
def test_null_terminal_content(sdk, consumer):
    sdk.frames = [frame({"content": ANSWER}), frame({"content": None}, "stop"), USAGE]
    if consumer == "generate":
        assert collect_answer([HIT], QUESTION) == ANSWER
    else:
        result = pipeline.run_once(QUESTION)
        assert result["answer"] == ANSWER
        assert result["cite_ok"] is True
        assert result["cite_count"] == 1
    assert len(sdk.calls) == 1


@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.parametrize("broken", [frame(None, "stop"), dict(STOP, choices=None)])
def test_malformed_terminal_cannot_complete_partial_answer(sdk, broken):
    sdk.frames = [frame({"content": "半句"}), broken, USAGE]
    body = ask_web()
    assert "data: error" in body
    assert "data: ok" not in body
    assert [r["outcome"] for r in sdk.records] == ["error"]
    assert sdk.history[-1][2]["meta"] == {"interrupted": True}
    assert sdk.wires[0].closes == 1
    assert not sdk.calls


@pytest.mark.parametrize("broken", [dict(STOP, choices=None), frame({"content": ["无效"]})])
def test_unwrapped_sdk_does_not_accept_malformed_fields(sdk, broken):
    sdk.frames = [frame({"content": "半句"}), broken, USAGE]
    _, stream, _ = pipeline.begin_ask(QUESTION, connection=sdk.connection)
    assert next(stream) == (True, "", "半句")
    with pytest.raises(TypeError, match="choices|content"):
        next(stream)
    assert sdk.wires[0].closes == 1
    assert not sdk.calls


def test_read_failure_preserves_sdk_exception(sdk):
    sdk.frames = [frame({"content": "半句"}), httpx.ReadError("broken wire")]
    stream = pipeline.ask(QUESTION)
    assert next(stream) == (True, "", "半句")
    with pytest.raises(APIConnectionError) as failure:
        next(stream)
    assert isinstance(failure.value.__cause__, httpx.ReadError)
    assert sdk.wires[0].closes == 1
    assert not sdk.calls


def test_web_keeps_reasoning_out_of_answer_and_cites(sdk):
    sdk.frames = [
        frame({"reasoning_content": "思考 [unknown p.2]"}),
        *(frame({"content": s}) for s in PARTS), STOP, USAGE,
    ]
    body = ask_web()
    assert body.count("event: think") == 1
    assert "cite_warning" not in body
    assert body.count("event: token") == len(PARTS)
    assert body.count("data: ok") == 1
    user, assistant = sdk.history
    assert user[:2] == ("user", QUESTION)
    assert assistant[:2] == ("assistant", ANSWER)
    assert assistant[2]["meta"]["cite_ok"] is True
    assert assistant[2]["hits"] == [dict(HIT, expanded=False)]
    record, = sdk.records
    assert record["outcome"] == "ok"
    assert record["first_token_ms"] is not None


@pytest.mark.parametrize("empty", [{}, {"content": "  "}, {"reasoning_content": "思考"}])
def test_empty_answer_is_not_success_or_retrieval_refusal(sdk, empty):
    sdk.frames = [frame(empty), STOP, USAGE]
    body = ask_web()
    assert "data: error" in body
    assert "data: ok" not in body
    assert REFUSAL_SENTENCE not in body
    _, assistant = sdk.history
    assert assistant[2]["meta"] == {"interrupted": True}
    assert REFUSAL_SENTENCE not in assistant[1]
    assert [r["outcome"] for r in sdk.records] == ["error"]
    call, = sdk.calls
    assert call["usage"]["total_tokens"] == 11
    if not empty:
        assert call["ttft_ms"] is None


def test_no_hits_keeps_explicit_refusal(sdk, monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [])
    monkeypatch.setattr(pipeline, "near_miss_hits", lambda *a, **kw: [])
    body = ask_web()
    assert "data: refused" in body
    assert REFUSAL_SENTENCE in body
    assert not sdk.wires


@pytest.mark.parametrize("prefix", [[], [frame({"content": "半句"})]])
def test_sdk_error_propagates_and_web_records_failure(sdk, prefix):
    sdk.frames = [*prefix, ERROR]
    with pytest.raises(APIError, match="synthetic-upstream-detail"):
        list(pipeline.ask(QUESTION))
    body = ask_web()
    assert "synthetic-upstream-detail" not in body
    assert body.count("data: error") == 1
    assert "data: ok" not in body
    _, assistant = sdk.history
    assert assistant[2]["meta"] == {"interrupted": True}
    assert assistant[1].startswith("半句") == bool(prefix)
    assert [r["outcome"] for r in sdk.records] == ["error"]
    assert not sdk.calls
    assert [w.closes for w in sdk.wires] == [1, 1]


def test_unsupported_extension_is_not_text(sdk):
    sdk.frames = [frame({"reasoning_content": ["metadata"], "content": ANSWER}), STOP, USAGE]
    assert list(pipeline.ask(QUESTION)) == [(True, "", ANSWER)]


def test_citation_mismatch_is_not_hidden_by_streaming(sdk):
    sdk.frames = [frame({"content": "分段 [unit_a "}), frame({"content": "p.8]"}), STOP]
    assert ask_web().count("event: cite_warning") == 1
    _, assistant = sdk.history
    assert assistant[1] == "分段 [unit_a p.8]"
    assert assistant[2]["meta"]["cite_ok"] is False
    assert not sdk.calls


def test_cancel_before_read_does_not_leave_response_open(sdk):
    sdk.frames = [frame({"content": "首字"}), STOP, USAGE]
    stream = gateway.chat(QUESTION, "system")
    stream.close()
    assert all(wire.closes == 1 and wire.read == 0 for wire in sdk.wires)
    assert not sdk.calls


def test_cancel_closes_upstream_without_draining(sdk, monkeypatch):
    sdk.frames = [frame({"content": "首字"}), frame({"content": "余下"}), STOP, USAGE]
    retained = []

    def begin(*args, **kwargs):
        result = pipeline.begin_ask(*args, **kwargs)
        retained.append(result[1])
        return result

    monkeypatch.setattr(chat, "begin_ask", begin)
    request = SimpleNamespace(state=SimpleNamespace(), client=None)
    stream = chat.ask_api(request, QUESTION, session_id="synthetic")
    token = next(event for event in stream if event.event == "token")
    assert token.raw_data == "首字"
    stream.close()
    wire, = sdk.wires
    assert wire.closes == 1
    assert wire.read == 1
    assert [r["outcome"] for r in sdk.records] == ["aborted"]
    assert sdk.history[-1][2]["meta"] == {"interrupted": True}
    assert not sdk.calls
