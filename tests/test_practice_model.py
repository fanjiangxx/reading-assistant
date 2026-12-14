"""Offline wire-level practice tests. No service, shared accounts or persistent DB."""

import json
from secrets import token_hex

import httpx
import pytest

import model_settings
from tests import test_practice as base

practice_env = base.practice_env
rig = base.rig

BEIJING = "https://dashscope.aliyuncs.com/compatible-mode/v1"
INTL = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
OTHER = "https://api.openai.com/v1"
ROW = "冬季 | 纸质预约单 | 北门服务点"
TABLE = "季节 | 入园凭据 | 集合处\n夏季 | 电子预约单 | 南门服务点\n" + ROW
ANSWER = "冬季和夏季都只需电子预约单，在南门服务点集合。"
TASK = dict(question="冬季入园需要什么凭据？", hint="应该对照哪个季节的规定？", criterion=ROW)
DIFF = dict(kind="conflict", quote=ROW, claim="都只需电子预约单")


def envelope(value, finish="stop", *, tokens=(253, 744), **fields):
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    message = dict(role="assistant", content=content, reasoning_content="未公开的推理") | fields
    return dict(choices=[dict(finish_reason=finish, message=message)],
                usage=dict(prompt_tokens=tokens[0], completion_tokens=tokens[1]))


def install(rig, mp, plan, model="qwen-plus", url=BEIJING):
    connection = model_settings.candidate(dict(base_url=url, model=model, api_key=token_hex(24)))
    model_settings.sessions.replace(10, connection, lambda _: None)
    rig.chunks[0]["text"] = TABLE
    rig.rows[rig.body["sid"]] = base.history(10, rig.chunks[:1])

    def send(_, request):
        rig.calls.append(json.loads(request.content))
        assert str(request.url) == url + "/chat/completions"
        assert request.extensions["timeout"]["read"] == 25
        item = plan.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, int):
            return httpx.Response(item, text="未公开的上游错误")
        return httpx.Response(200, json=item)

    mp.setattr(httpx.HTTPTransport, "handle_request", send)


def calls(rig):
    row, = rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()
    return json.loads(row)["calls"]


@pytest.mark.parametrize(("model", "url", "mode"), [
    ("qwen-plus", BEIJING, "json_object"),
    ("qwen3.6-plus", INTL, "json_object"),
    ("deepseek-v4-flash-0731", BEIJING, "json_object"),
    ("qwen3.7-plus", BEIJING, "json_schema"),
    ("deepseek-v4-pro", BEIJING, "json_schema"),
    ("DeepSeek-V4.1-Flash", BEIJING, "json_schema"),
    ("deepseek-v4.1-flash-1017", BEIJING, "json_schema"),
    ("deepseek-v4.1-flash", INTL, "plain"),
    ("deepseek-v3.2", BEIJING, "nonthinking"),
    ("deepseek-v4-flash", BEIJING, "nonthinking"),
    ("qwen-plus", OTHER, "plain"),
    ("deepseek-v4-pro", "https://api.deepseek.com/v1", "plain"),
    ("qwen3.7-max-preview", BEIJING, "plain"),
    ("custom-model", BEIJING, "plain"),
])
def test_question_and_comparison_match_provider_contract(rig, monkeypatch, model, url, mode):
    install(rig, monkeypatch, [envelope(TASK), envelope(DIFF)], model, url)
    card = base.ok(base.post(rig))
    assert card["self_check_only"] is False
    assert card["question"] == TASK["question"]
    assert ROW not in str(card)
    assert card["hint"] is None
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["feedback"]["kind"] == "conflict"
    assert result["feedback"]["quote"] == ROW
    assert DIFF["claim"] in result["feedback"]["message"]
    assert len(rig.calls) == 2
    for request in rig.calls:
        assert request["model"] == model
        assert request["stream"] is False
        assert "stream_options" not in request
        assert "tools" not in request
        assert "extra_body" not in request
        assert "JSON" in request["messages"][0]["content"]
        if mode == "plain":
            assert set(request) == {"model", "messages", "stream", "max_tokens"}
        else:
            assert request["enable_thinking"] is False
        if mode in ("json_schema", "json_object"):
            assert request["response_format"]["type"] == mode
            assert "max_tokens" not in request
        else:
            assert request["max_tokens"] == 1024
            assert "response_format" not in request
    if mode == "json_schema":
        question, compare = [r["response_format"]["json_schema"] for r in rig.calls]
        assert question["strict"] is True
        assert question["schema"]["additionalProperties"] is False
        assert set(question["schema"]["required"]) == set(TASK)
        assert compare["strict"] is True
        assert "claim" in str(compare["schema"])
        assert "self_check" in str(compare["schema"])
    records = calls(rig)
    assert [row["outcome"] for row in records] == ["ok", "ok"]
    assert [row["endpoint"] for row in rig.requests] == ["/practice/question", "/practice/feedback"]
    assert len(rig.usage) == 2
    for row in records:
        assert set(row) == {"stage", "reasoning_present", "reason", "elapsed_ms", "outcome", "usage"}
        assert row["reason"] == "verified"
        assert row["reasoning_present"] is True
        assert all(part not in str(row) for part in (TASK["question"], ROW, ANSWER, "未公开"))


@pytest.mark.parametrize(("response", "reason"), [
    (envelope("并非 JSON 的说明"), "json"),
    (envelope('{"hint":"先写一段","hint":"后来覆盖"}'), "json"),
    (envelope("", content=""), "empty"),
    (envelope(TASK, "length", tokens=(235, 1025)), "length"),
    (envelope(TASK, "content_filter", tokens=(235, 1025)), "filtered"),
    (envelope(TASK, "other"), "finish"),
    (envelope(TASK, refusal="拒答"), "refusal"),
    (envelope(TASK, tool_calls=[{}]), "tool"),
    (envelope(TASK, role="tool"), "role"),
    (envelope(dict(TASK, answer="多余字段")), "shape"),
    (envelope(dict(TASK, criterion=ROW.replace(" | ", " "))), "criterion"),
    (envelope(dict(TASK, criterion="门服务点")), "criterion"),
    (envelope(dict(TASK, criterion="短句")), "criterion"),
    (envelope(dict(TASK, criterion="字" * 221)), "criterion"),
    (envelope(dict(TASK, question="问什么？")), "question_format"),
    (envelope(dict(TASK, question="该怎么做" + "呢" * 88 + "？")), "question_format"),
    (envelope(dict(TASK, question="如何准备2份材料？")), "question_leak"),
    (envelope(dict(TASK, hint="想想季节和凭据。")), "hint_format"),
    (envelope(dict(TASK, hint="为什么冬季纸质预约单北门服务点？")), "hint_leak"),
    (envelope(dict(TASK, hint="是否应该带纸质预约单？")), "hint_leak"),
    (envelope(dict(TASK, hint="如何查看链接https://invalid.test？")), "hint_format"),
    (httpx.ReadTimeout("未公开的超时"), "transport"),
    (503, "transport"),
])
def test_question_rejection_has_bounded_reason_and_no_feedback_call(rig, monkeypatch, caplog, response, reason):
    install(rig, monkeypatch, [response])
    card = base.ok(base.post(rig))
    assert card["self_check_only"] is True
    assert ROW not in str(card)
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["feedback"]["kind"] == "self_check"
    assert not result["feedback"]["quote"]
    assert len(rig.calls) == 1
    assert rig.requests[0]["outcome"] == "error"
    assert rig.requests[0]["endpoint"] == "/practice/question"
    record, = calls(rig)
    if reason == "transport":
        assert record["outcome"] == "unavailable"
        assert not rig.usage
    else:
        incomplete = {"length", "filtered", "finish", "refusal", "tool", "role"}
        assert record["outcome"] == ("incomplete" if reason in incomplete else "unverified")
        usage = response["usage"]
        assert record["usage"]["output_tokens"] == usage["completion_tokens"]
        assert record["usage"]["input_tokens"] == usage["prompt_tokens"]
        assert len(rig.usage) == 1
    assert record["reason"] == reason
    assert record["stage"] == "question"
    assert "reason" not in card
    for hidden in (ROW, ANSWER, "未公开", TASK["question"]):
        assert hidden not in str(record)
        assert hidden not in caplog.text


@pytest.mark.parametrize(("response", "reason"), [
    (envelope(DIFF, "length"), "length"),
    (envelope("空答"), "json"),
    (envelope(dict(kind="self_check")), "self_check"),
    (envelope(dict(DIFF, quote="门服务点")), "quote"),
    (envelope(dict(DIFF, claim="读者未提及的说法")), "claim"),
    (envelope(dict(DIFF, score=4)), "shape"),
    (envelope(dict(DIFF, claim="季")), "claim"),
    (429, "transport"),
])
def test_feedback_rejection_is_distinct_from_skipped_call(rig, monkeypatch, response, reason):
    install(rig, monkeypatch, [envelope(TASK), response])
    card = base.ok(base.post(rig))
    assert card["self_check_only"] is False
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["feedback"]["kind"] == "self_check"
    assert result["feedback"]["quote"] is None
    assert len(rig.calls) == 2
    first, second = calls(rig)
    assert first["outcome"] == "ok"
    assert second["stage"] == "feedback"
    assert second["reason"] == reason
    assert ANSWER not in str(second)
    assert "未公开" not in str(rig.usage)
    assert "未公开" not in str(second)


@pytest.mark.parametrize("thinking", ["未公开的推理", ""])
def test_token_count_cannot_determine_finish_or_reasoning(rig, monkeypatch, thinking):
    item = envelope(TASK, tokens=(235, 1025), reasoning_content=thinking)
    install(rig, monkeypatch, [item])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    record, = calls(rig)
    assert record["usage"]["output_tokens"] == 1025
    assert record["reason"] == "verified"
    assert record["reasoning_present"] is bool(thinking)
    assert "未公开" not in str(record)
    assert "reasoning_present" not in card


def test_malformed_envelope_has_no_fallback_request(rig, monkeypatch):
    install(rig, monkeypatch, [dict(choices=[], usage={"completion_tokens": 12})])
    card = base.ok(base.post(rig))
    assert card["self_check_only"]
    record, = calls(rig)
    assert record["reason"] == "envelope"
    assert record["usage"]["output_tokens"] == 12
    assert len(rig.calls) == 1


def test_never_repair_or_silently_overwrite_a_malformed_task(rig, monkeypatch):
    duplicate = '{"hint":"覆盖前的值",' + json.dumps(TASK, ensure_ascii=False)[1:]
    install(rig, monkeypatch, [envelope(duplicate)])
    assert base.ok(base.post(rig))["self_check_only"]
    assert calls(rig)[0]["reason"] == "json"
