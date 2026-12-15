"""Count synthetic provider calls at SDK/HTTP boundaries without sending any data."""

import json
from types import SimpleNamespace as NS

import httpx
import pytest

import gateway
import ingest_pdf
import metrics
import model_settings
import model_transport
import practice_model
import query_rewrite
import vlm_caption as vlm
from answer_contract import OutputLimitError
from tests import test_answer_evidence as proof
from tests import test_practice as practice
from tests import test_practice_model as wire
from tests.test_pdf_read_cost import CAP, EMPTY, PDF
from tests.test_pdf_read_cost import pdf as pdf_fixture

lab = proof.lab
desk = proof.desk
pdf = pdf_fixture
practice_env = practice.practice_env
rig = practice.rig
record = metrics.record_llm_call
request_record = metrics.record_request
KNOWN = dict(prompt_tokens=7, completion_tokens=1024)
HISTORY = [{"role": "user", "content": "synthetic-private"}]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    metrics.reset()
    monkeypatch.setenv("FINRAG_MODEL", "demo")
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    monkeypatch.setenv("FINRAG_PRICE_INPUT_PER_M", "2")
    monkeypatch.setenv("FINRAG_PRICE_OUTPUT_PER_M", "4")
    yield
    metrics.reset()


class Stream:
    def __init__(self, items):
        self.items = iter(items)
        self.closed = False

    def __enter__(self):
        return self

    def __next__(self):
        item = next(self.items)
        if isinstance(item, Exception):
            raise item
        return item

    def __exit__(self, *a):
        self.closed = True


def chunk(content="", finish=None, usage=None):
    delta = NS(content=content)
    return NS(usage=usage, choices=[NS(finish_reason=finish, delta=delta)])


@pytest.fixture
def sdk(monkeypatch):
    sent = []
    plan = []

    def create(**kwargs):
        sent.append(kwargs["stream"])
        item = plan.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    client = NS(chat=NS(completions=NS(create=create)))
    monkeypatch.setattr(gateway, "_get_client", lambda: client)
    return NS(sent=sent, plan=plan, client=client)


def short(usage):
    return NS(choices=[NS(message=NS(content="synthetic-private"), finish_reason="stop")], usage=usage)


def assert_window(calls, reported, tokens):
    snapshot = metrics.snapshot()
    llm = snapshot["llm"]
    assert llm["calls"] == calls
    assert llm["usage_reported"] == reported
    assert llm["usage_missing"] == calls - reported
    assert llm["total_tokens"] == tokens
    assert "synthetic-private" not in json.dumps(snapshot)
    assert sum(llm["stages"].values()) == calls
    assert sum(llm["outcomes"].values()) == calls
    if reported != calls:
        assert llm["cost_usd"] is None
        assert llm["avg_cost_usd"] is None
    return snapshot


@pytest.mark.parametrize("history", [[], HISTORY])
def test_question_has_one_request_and_either_one_or_two_sdk_calls(sdk, history):
    if history:
        sdk.plan.append(short(NS(prompt_tokens=11, completion_tokens=2)))
    sdk.plan.append(Stream([chunk("reply"), chunk(finish="stop", usage=NS(**KNOWN))]))
    query_rewrite.rewrite_for_retrieve("follow", history)
    list(gateway.chat("question", "system"))
    metrics.record_request(endpoint="/ask", first_token_ms=1, total_ms=3)
    snap = metrics.snapshot()
    assert snap["requests"]["count"] == 1
    assert snap["llm"]["calls"] == len(sdk.sent)
    assert snap["llm"]["input_tokens"] == (18 if history else 7)
    assert snap["llm"]["output_tokens"] == (1026 if history else 1024)
    assert snap["llm"]["stages"].get("rewrite", 0) == int(bool(history))
    assert_window(len(sdk.sent), len(sdk.sent), 1044 if history else 1031)


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 12}, {"completion_tokens": -1}, {"x": 1}])
def test_unknown_usage_not_zero_cost_or_in_average(sdk, usage):
    sdk.plan.extend([short(NS(**KNOWN)), Stream([chunk("ok", "stop", usage)])])
    gateway.chat_once("ask", "rule")
    list(gateway.chat("ask", "rule", history=HISTORY))
    snap = assert_window(2, 1, 1031)
    assert snap["llm"]["avg_input_tokens"] == 7
    last = snap["recent_llm"][-1]
    assert last["usage_reported"] is False
    assert last["input_tokens"] is last["output_tokens"] is last["cost_usd"] is None


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("end", ["truncated", "aborted", "error"])
def test_stream_early_exit_counts_once_and_never_drains(sdk, known, end):
    tail = RuntimeError("synthetic-private") if end == "error" else chunk(finish="length")
    stream = Stream([chunk("first", usage=NS(**KNOWN) if known else None), tail])
    sdk.plan.append(stream)
    iterator = gateway.chat("private", "rules")
    next(iterator)
    if end == "aborted":
        iterator.close()
        assert next(stream) is tail
    else:
        with pytest.raises(RuntimeError if end == "error" else OutputLimitError):
            list(iterator)
    assert stream.closed
    assert assert_window(1, int(known), 1031 if known else 0)["llm"]["outcomes"] == {end: 1}


def test_not_started_is_zero_failed_create_or_rewrite_fallback_each_count(sdk):
    gateway.chat("q", "s").close()
    assert not sdk.sent
    assert metrics.snapshot()["llm"]["calls"] == 0
    sdk.plan.extend([TimeoutError(), TimeoutError()])
    assert query_rewrite.rewrite_for_retrieve("q", HISTORY)[1] == "concat"
    with pytest.raises(TimeoutError):
        list(gateway.chat("q", "s"))
    assert assert_window(2, 0, 0)["llm"]["outcomes"] == {"error": 2}


def test_usage_tail_and_custom_client_redacted_and_counted_once(sdk):
    sdk.plan.append(Stream([chunk("a", usage=NS(**KNOWN)), chunk(finish="stop", usage=NS(**KNOWN))]))
    connection = model_transport.RequestModel("synthetic-private", sdk.client)
    list(gateway.chat("q", "s", connection=connection))
    assert assert_window(1, 1, 1031)["recent_llm"][0]["model"] == "custom"


@pytest.mark.parametrize("value", [CAP, EMPTY, TimeoutError()])
def test_authorized_vision_only_once_even_after_cold_read(pdf, value):
    pdf.reply = value
    ingest_pdf.ingest_path(PDF, enhance=False)
    assert not pdf.calls
    ingest_pdf.ingest_path(PDF)
    ingest_pdf.ingest_path(PDF)
    assert len(pdf.calls) == 1
    reported = int(isinstance(value, str))
    snap = assert_window(1, reported, reported * 18)
    assert snap["llm"]["stages"] == {"vision": 1}
    assert not snap["requests"]["count"]


@pytest.mark.parametrize("mode", ["known", "absent", "failure", "invalid"])
def test_probe_records_only_actual_post(monkeypatch, mode):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    posts = []

    def send(_, req):
        posts.append(1)
        if mode == "failure":
            raise httpx.ReadTimeout("synthetic-private")
        body = wire.envelope("OK" if mode != "invalid" else "")
        if mode == "absent":
            body.pop("usage")
        return httpx.Response(200, json=body)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    with pytest.raises(model_transport.ModelUnavailable):
        model_transport.probe(model_settings.default_connection())
    assert not posts
    assert not metrics.snapshot()["llm"]["calls"]
    conn = model_settings.candidate(dict(base_url=wire.BEIJING, model="synthetic-private", api_key="fixture-only"))
    if mode in {"invalid", "failure"}:
        with pytest.raises(model_transport.ModelUnavailable):
            model_transport.probe(conn)
    else:
        model_transport.probe(conn)
    assert posts == [1]
    known = int(mode in {"known", "invalid"})
    assert assert_window(1, known, known * 997)["llm"]["stages"] == {"probe": 1}


def test_agent_finish_error_cancel_and_duplicate_callback():
    callback, = metrics.usage_callback(custom=True)
    for i in range(4):
        callback.on_llm_start({}, [], run_id=i)
    result = NS(llm_output=dict(token_usage=KNOWN, model_name="synthetic-private"))
    callback.on_llm_end(result, run_id=0)
    callback.on_llm_end(result, run_id=0)
    callback.on_llm_end(NS(), run_id=1)
    callback.on_llm_error(ValueError(), run_id=2)
    callback.on_llm_error(GeneratorExit(), run_id=3)
    llm = assert_window(4, 1, 1031)["llm"]
    assert llm["stages"] == {"tutor": 4}
    assert llm["outcomes"] == {"ok": 2, "error": 1, "aborted": 1}


@pytest.mark.parametrize("mode", ["known", "absent", "failure"])
def test_practice_counts_posts_not_local_checks_or_retry(rig, monkeypatch, mode):
    monkeypatch.setattr(metrics, "record_llm_call", record)
    monkeypatch.setattr(metrics, "record_request", request_record)
    response = wire.envelope(wire.TASK)
    if mode == "absent":
        response.pop("usage")
    if mode == "failure":
        response = httpx.ReadTimeout("synthetic-private")
    wire.install(rig, monkeypatch, [response, wire.envelope(wire.DIFF)])
    practice_model.generate(10, "question", {"text": " "})
    assert not rig.calls
    assert metrics.snapshot()["llm"]["calls"] == 0
    card = practice.ok(practice.post(rig))
    result = practice.ok(practice.move(rig, card, "submit", answer=wire.ANSWER))
    again = practice.ok(practice.move(rig, result, "retry"))
    practice.ok(practice.move(rig, again, "submit", answer=wire.ANSWER))
    count = 1 if mode == "failure" else 2
    assert len(rig.calls) == count
    known = count - int(mode != "known")
    snap = assert_window(count, known, 997 * known)
    assert snap["requests"]["count"] == count + 1
    assert snap["llm"]["stages"]["practice_question"] == 1


@pytest.mark.parametrize("known", [False, True])
def test_ask_follow_up_and_review_count_model_and_action_separately(desk, sdk, monkeypatch, known):
    monkeypatch.setattr(metrics, "record_llm_call", record)
    monkeypatch.setattr(metrics, "record_request", request_record)
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    use = NS(**KNOWN) if known else None
    sdk.plan.append(Stream([chunk(proof.ANSWER), chunk(finish="stop", usage=use)]))
    original = proof.graph(desk, proof.first(desk))
    assert sdk.sent == [True]
    assert assert_window(1, int(known), 1031 if known else 0)["requests"]["count"] == 1
    metrics.reset()
    sdk.plan.extend([
        short(NS(prompt_tokens=11, completion_tokens=2) if known else None),
        Stream([chunk(proof.ANSWER), chunk(finish="stop", usage=use)]),
    ])
    proof.graph(desk, proof.first(desk, rid="next"))
    assert sdk.sent == [True, False, True]
    snap = assert_window(2, 2 if known else 0, 1044 if known else 0)
    assert snap["requests"]["count"] == 1
    assert snap["llm"]["stages"] == {"generation": 1, "rewrite": 1}
    assert snap["llm"]["input_tokens"] == (18 if known else 0)
    assert snap["llm"]["output_tokens"] == (1026 if known else 0)
    metrics.reset()
    sdk.plan.append(Stream([chunk(proof.REVIEW), chunk(finish="stop", usage=use)]))
    proof.graph(desk, desk.client.post(proof.POST, json=proof.review(desk, original)))
    assert sdk.sent == [True, False, True, True]
    assert assert_window(1, int(known), 1031 if known else 0)["requests"]["count"] == 1


@pytest.mark.parametrize("value", ["", EMPTY, CAP, TimeoutError()])
@pytest.mark.parametrize("limit", [0, 1])
def test_vision_budget_counts_attempts_across_three_pages_and_reopening(pdf, monkeypatch, value, limit):
    pdf.reply = value
    clock = NS(now=1000)
    monkeypatch.setattr(vlm, "time", lambda: clock.now)
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", str(limit))
    for _ in range(2):
        for page in range(1, 4):
            vlm.page_caption(PDF, page, page_obj=pdf.page)
        clock.now += 3600
    assert len(pdf.calls) == limit
    if limit:
        assert pdf.options["max_retries"] == 0
    reported = limit if isinstance(value, str) else 0
    snap = assert_window(limit, reported, reported * 18)
    if limit:
        outcome = "ok" if isinstance(value, str) and value else "error"
        assert snap["llm"]["outcomes"] == {outcome: 1}


def test_failed_reservation_does_not_send_or_lose_pdf_body(pdf, monkeypatch):
    def fail(*a, **kw):
        raise OSError

    monkeypatch.setattr(vlm, "_save", fail)
    assert ingest_pdf.ingest_path(PDF)[0]["text"]
    assert not pdf.calls
    assert_window(0, 0, 0)


def test_partial_practice_usage_keeps_reported_half_without_inventing_total(rig, monkeypatch):
    monkeypatch.setattr(metrics, "record_llm_call", record)
    wire.install(rig, monkeypatch, [dict(choices=[], usage={"completion_tokens": 12})])
    assert practice.ok(practice.post(rig))["self_check_only"]
    event, = wire.calls(rig)
    assert event["usage"] == dict(input_tokens=None, output_tokens=12, total_tokens=None)
    assert len(rig.calls) == 1
    assert_window(1, 0, 0)


def test_real_tutor_tool_round_has_one_logical_call_per_model_run(desk, monkeypatch):
    monkeypatch.setattr(metrics, "record_llm_call", record)
    monkeypatch.setattr(metrics, "record_request", request_record)
    desk.chunks.append(dict(id="B_002", doc_id="B", page=4, text="其他章节"))
    desk.plan.append(proof.sdk.tool_stream())
    proof.graph(desk, proof.first(desk, "本期金额为12元 [A_001 p.3]。", route="/tutor"))
    assert len(desk.bodies) == 2
    snap = assert_window(2, 2, 2062)
    assert snap["llm"]["stages"] == {"tutor": 2}
    assert snap["requests"]["count"] == 1


def test_no_vision_connection_does_not_charge_an_attempt(pdf, monkeypatch):
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "1")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    ingest_pdf.ingest_path(PDF)
    assert not pdf.calls
    assert_window(0, 0, 0)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    ingest_pdf.ingest_path(PDF)
    assert len(pdf.calls) == 1
    assert_window(1, 1, 18)


def test_retrying_sdk_stub_is_one_logical_call(monkeypatch):
    attempts = []

    def client(**settings):
        assert settings["max_retries"] == 3

        def create(**kwargs):
            for _ in range(settings["max_retries"] + 1):
                attempts.append(1)
                if len(attempts) == 2:
                    return short(NS(**KNOWN))
            pytest.fail("unexpected retry budget")

        return NS(chat=NS(completions=NS(create=create)))

    monkeypatch.setattr(gateway, "_client", None)
    monkeypatch.setattr(gateway, "OpenAI", client)
    monkeypatch.setattr(gateway, "wrap_openai", lambda obj: obj)
    monkeypatch.setattr(gateway, "project_http", lambda: None)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://unit.invalid/v1")
    gateway.chat_once("q", "s")
    assert len(attempts) == 2
    assert assert_window(1, 1, 1031)["llm"]["unit"] == "logical_call"
