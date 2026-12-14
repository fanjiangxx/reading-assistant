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


STOP = "夜间班车在西站停靠12.5分钟，检票后才可上车。"
EXTRA = "站台旁的展览周六开放。"
RIDE = dict(question="乘坐夜间班车要怎样准备？", hint="要留心哪些乘车条件？", criterion=STOP)
WRONG = "夜间班车抵达后，可以直接上车。"


def travel(rig, model_reply, answer=WRONG, task=RIDE, source=STOP + EXTRA):
    rig.chunks[0]["text"] = source
    rig.rows[rig.body["sid"]] = base.history(10, rig.chunks[:1])
    rig.plan = [task, model_reply]
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    result = base.ok(base.move(rig, card, "submit", answer=answer))
    assert result == base.ok(rig.client.get("/practice/" + card["id"]))
    assert len(rig.calls) == len(calls(rig)) == 2
    assert result["answer"] == answer
    assert result["source"]["text"] == source
    return result["feedback"]


@pytest.mark.parametrize("kind", ["conflict", "aligned", "omission"])
@pytest.mark.parametrize("quote", [EXTRA, "检票后才可上车。"])
def test_same_passage_does_not_make_another_quote_the_target(rig, kind, quote):
    reply = dict(kind=kind, quote=quote)
    if kind != "omission":
        reply.update(claim=WRONG)
    note = travel(rig, reply)
    assert note["kind"] == "self_check"
    assert note["quote"] is None
    assert calls(rig)[-1]["outcome"] == "unverified"


@pytest.mark.parametrize(("answer", "locator"), [
    ("我不赞成可以直接上车的意见，应该先检票。", "可以直接上车"),
    ("有人说可以直接上车，我主张检票。", "可以直接上车"),
    ("可以直接上车这种说法站不住脚。", "可以直接上车"),
    ("“可以直接上车”，这是别人说的。", "可以直接上车"),
    ("可以直接上车？", "可以直接上车"),
    ("可以直接上车……", "可以直接上车"),
    ("可以直接上车。其实应先检票。", "直接上车"),
    ("全程停靠112.5分钟。", "12.5分钟"),
    ("全程停靠12.5分钟。", "5分钟"),
    ("夜间班车停靠12.5分钟。", "夜间班车停靠12"),
    ("可以直接上车，可以直接上车。", "可以直接上车"),
    ("周六的展览设在站台对面。", "周六的展览设在站台对面。"),
    ("我反对这样的观点，可以直接上车。", "可以直接上车"),
    ("我认为，‘可以直接上车’并不全面。", "可以直接上车"),
    ("西站检票后，先上车。可以不检票。", "先上车。可以不检票。"),
    ("夜间班车可以直接上车，这只是他人的说法。", "可以直接上车"),
    ("夜间班车抵达后，按别人的说法，可以直接上车。", "可以直接上车"),
    (EXTRA, EXTRA),
    ("班车抵达后" + "还要准备车票，" * 42 + "可以直接上车。", "可以直接上车"),
])
def test_fragment_cannot_speak_for_the_reader(rig, answer, locator):
    note = travel(rig, dict(kind="conflict", quote=STOP, claim=locator), answer)
    assert note["kind"] == "self_check"
    assert not note["quote"]
    assert calls(rig)[-1]["outcome"] == "unverified"


@pytest.mark.parametrize(("kind", "answer", "locator", "context"), [
    ("conflict", WRONG, "可以直接上车", WRONG),
    ("conflict", "西站停车1.5分钟。", "西站停车1.5分钟", "西站停车1.5分钟。"),
    ("aligned", "夜班车要先验票，再登车。", "夜班车要先验票，再登车。", "夜班车要先验票，再登车。"),
    ("aligned", "检票后，停靠12.5分钟；随后开车。", "检票后，停靠12.5分钟；随后开车", "检票后，停靠12.5分钟；随后开车。"),
    ("conflict", "还需注意班次。" * 40 + WRONG, WRONG, WRONG),
])
def test_comparison_quotes_the_complete_context_as_a_question(rig, kind, answer, locator, context):
    note = travel(rig, dict(kind=kind, quote=STOP, claim=locator), answer)
    assert note["kind"] == kind
    assert note["quote"] == STOP
    assert context in note["message"]
    assert note["message"].endswith("？")
    assert calls(rig)[-1]["outcome"] == "ok"


def test_target_cannot_clip_a_condition_at_creation(rig):
    rig.chunks[0]["text"] = STOP
    rig.rows[rig.body["sid"]] = base.history(10, rig.chunks[:1])
    rig.plan = [dict(RIDE, criterion="检票后才可上车。")]
    card = base.ok(base.post(rig))
    result = base.ok(base.move(rig, card, "submit", answer=WRONG))
    assert card["self_check_only"]
    assert result["source"]["text"] == STOP
    assert result["feedback"]["kind"] == "self_check"
    assert len(rig.calls) == 1


def test_legacy_verdict_is_not_replayed_or_rebilled(rig):
    card = base.ok(base.post(rig))
    sent = dict(answer=base.REPLY, event_id="submit-previous")
    fresh = base.ok(base.move(rig, card, "submit", **sent))
    assert fresh["feedback"]["kind"] == "conflict"
    data = json.loads(rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0])
    data["feedback"] = dict(kind="conflict", quote=base.EARLY, message="旧的肯定判断。")
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(data),))
    opened = base.ok(rig.client.get("/practice/" + card["id"]))
    assert opened == base.ok(base.move(rig, card, "submit", **sent))
    assert opened["feedback"]["kind"] == "self_check"
    assert "旧的" not in str(opened)
    assert opened["answer"] == base.REPLY
    assert opened["source"]["text"] == base.TEXT
    scheduled = base.ok(base.move(rig, opened, "rate", rating="Good"))
    assert scheduled["due_at"]
    assert len(rig.calls) == 2


def test_precise_time_preserves_punctuation_and_restores_sentence_end(rig):
    text = "夜间班车在西站于20:30发车。"
    criterion = text[:-1]
    task = dict(RIDE, criterion=criterion)
    answer = "夜间班车在西站于20:15发车。"
    note = travel(rig, dict(kind="conflict", quote=criterion, claim=answer), answer, task, text)
    assert note["kind"] == "conflict"
    assert note["quote"] == text
    assert answer in note["message"]


def test_short_selector_can_locate_a_whole_comparison(rig):
    answer = "夜间乘车要先检票再上车，车停一刻钟左右。"
    note = travel(rig, dict(kind="aligned", quote=STOP, claim="先检票再上车"), answer)
    assert note["kind"] == "aligned"
    assert answer in note["message"]
    assert note["quote"] == STOP


@pytest.mark.parametrize("kind", ["aligned", "conflict"])
def test_no_anchor_in_explanation_is_unverified(rig, kind):
    answer = "星系呈现旋涡状。"
    note = travel(rig, dict(kind=kind, quote=STOP, claim=answer), answer)
    assert note["kind"] == "self_check"


def test_incomplete_legacy_target_reopens_without_a_model_call(rig):
    card = base.ok(base.post(rig))
    data = json.loads(rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0])
    data["task"] = dict(base.TASK, criterion=base.EARLY.split("，")[1])
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(data),))
    opened = base.ok(rig.client.get("/practice/" + card["id"]))
    result = base.ok(base.move(rig, opened, "submit", answer=base.REPLY))
    assert opened["self_check_only"]
    assert result["feedback"]["kind"] == "self_check"
    assert result["source"]["text"] == base.TEXT
    assert len(rig.calls) == 1


@pytest.mark.parametrize(("kind", "expected"), [
    ("aligned", "self_check"), ("conflict", "self_check"), ("omission", "omission"),
])
def test_parallel_condition_bound_at_creation_only_supports_a_reminder(rig, kind, expected):
    reply = dict(kind=kind, quote=base.LATE)
    if kind != "omission":
        reply["claim"] = base.REPLY
    rig.plan = [base.TASK, reply]
    card = base.ok(base.post(rig))
    assert base.LATE not in str(card)
    data = json.loads(rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0])
    assert data["task"].get("companion") == base.LATE
    result = base.ok(base.move(rig, card, "submit", answer=base.REPLY))
    assert result["feedback"]["kind"] == expected
    assert len(rig.calls) == 2
