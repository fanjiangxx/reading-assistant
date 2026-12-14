"""Synthetic source units and the actual practice HTTP request/response boundary."""

import json

import pytest

from tests import test_practice as base
from tests import test_practice_model as wire

practice_env = base.practice_env
rig = base.rig
mounted = base.mounted

HEAD = "夜航观察表\r\n地点 | 记录数 | 完成比例 | 等候时间\r\n---|---:|---:|---:"
FIRST = "北岸  |  1,285 |  87.5%  |  18"
SECOND = "远岛  |  3,504 |  64.3%  |  26"
TABLE = "\r\n".join((HEAD, FIRST, SECOND))
TASK = dict(question="远岛的观察记录有多少份？", hint="表里哪一列表示记录总量？", criterion="E2")
ANSWER = "远岛没有观察记录。"
FEEDBACK = dict(kind="conflict", quote="E2", claim=ANSWER)
PARA = "观测徽章由白瓷制成。连续值班后，组员可以领取徽章。"


def setup(rig, mp, text, replies, model="qwen3.7-plus", url=wire.BEIJING):
    wire.install(rig, mp, [wire.envelope(item) for item in replies], model, url)
    rig.chunks[0]["text"] = text
    rig.rows[rig.body["sid"]] = base.history(10, rig.chunks[:1])


def sent(request):
    return json.loads(request["messages"][-1]["content"])


def saved(rig):
    return json.loads(rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0])


@pytest.mark.parametrize(("model", "url"), [
    ("qwen3.7-plus", wire.BEIJING), ("qwen-plus", wire.BEIJING), ("other", wire.OTHER),
])
def test_server_number_selects_exact_row_then_locks_the_feedback(rig, monkeypatch, model, url):
    setup(rig, monkeypatch, TABLE, [TASK, FEEDBACK], model, url)
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    assert card["question"] == TASK["question"]
    assert "text" not in card["source"]
    assert "criterion" not in card
    assert "evidence" not in card
    assert SECOND not in str(card)
    target = saved(rig)["task"]
    assert target["criterion"] == SECOND
    left, right = target["criterion_span"]
    assert left == TABLE.index(SECOND)
    assert TABLE[left:right] == SECOND
    opened = base.ok(rig.client.get("/practice/" + card["id"]))
    result = base.ok(base.move(rig, opened, "submit", answer=ANSWER))
    assert result["feedback"]["quote"] == SECOND
    assert result["feedback"]["kind"] == "conflict"
    assert ANSWER in result["feedback"]["message"]
    assert len(rig.calls) == len(rig.usage) == 2
    question, feedback = rig.calls
    assert sent(question)["text"] == TABLE
    assert sent(question)["evidence"] == {"E1": FIRST, "E2": SECOND}
    assert sent(feedback)["evidence"] == {"E2": SECOND}
    assert sent(feedback)["criterion"] == SECOND
    if model == "qwen3.7-plus":
        for body, key in ((question, "criterion"), (feedback, "quote")):
            schema = body["response_format"]["json_schema"]["schema"]
            assert schema["properties"][key]["enum"] == list(sent(body)["evidence"])
    if url == wire.OTHER:
        assert "response_format" not in question
        assert "enable_thinking" not in feedback


@pytest.mark.parametrize("ref", ["E0", "E3", " E2", "E02", "e2", 2, True, "", "E1/E2", HEAD,
                                 SECOND.replace("  ", " "), SECOND.replace("3,504", "3504")])
def test_bad_selection_is_not_repaired_or_billed_twice(rig, monkeypatch, ref):
    setup(rig, monkeypatch, TABLE, [dict(TASK, criterion=ref)])
    card = base.ok(base.post(rig))
    assert card["self_check_only"]
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["feedback"]["kind"] == "self_check"
    assert result["source"]["text"] == TABLE
    assert len(rig.calls) == 1
    assert saved(rig)["calls"][0]["outcome"] == "unverified"


@pytest.mark.parametrize("ref", ["E1", "E9", "E02", FIRST, SECOND.replace("  ", " "), None])
def test_feedback_cannot_change_or_forge_the_selected_row(rig, monkeypatch, ref):
    setup(rig, monkeypatch, TABLE, [TASK, dict(FEEDBACK, quote=ref)])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["feedback"]["kind"] == "self_check"
    assert result["feedback"]["quote"] is None
    assert len(rig.calls) == 2
    assert saved(rig)["calls"][-1]["outcome"] == "unverified"


def test_sentence_selection_and_legacy_quote_mix_without_rewriting(rig, monkeypatch):
    task = dict(question="值班人员如何取得徽章？", hint="要满足什么条件？", criterion="E2")
    source = PARA.split("。")[1] + "。"
    answer = "值班前即可领取徽章。"
    setup(rig, monkeypatch, PARA, [task, dict(FEEDBACK, quote=source, claim=answer)])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    result = base.ok(base.move(rig, card, "submit", answer=answer))
    assert result["feedback"]["quote"] == source
    assert result["feedback"]["kind"] == "conflict"
    assert sent(rig.calls[0])["evidence"]["E2"] == source


def test_legacy_task_without_positions_keeps_its_own_row(rig, monkeypatch):
    setup(rig, monkeypatch, TABLE, [dict(TASK, criterion=SECOND), FEEDBACK])
    card = base.ok(base.post(rig))
    data = saved(rig)
    data["task"].pop("criterion_span", None)
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(data),))
    opened = base.ok(rig.client.get("/practice/" + card["id"]))
    assert saved(rig) == data
    result = base.ok(base.move(rig, opened, "submit", answer=ANSWER))
    assert result["feedback"]["quote"] == SECOND
    assert len(rig.calls) == 2


def test_inconsistent_stored_position_blocks_feedback_before_sending(rig, monkeypatch):
    setup(rig, monkeypatch, TABLE, [dict(TASK, criterion=SECOND), FEEDBACK])
    card = base.ok(base.post(rig))
    data = saved(rig)
    data["task"]["criterion_span"] = [0, len(SECOND)]
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(data),))
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["self_check_only"]
    assert result["feedback"]["kind"] == "self_check"
    assert len(rig.calls) == 1


def test_ambiguous_only_passage_produces_no_request(rig, monkeypatch):
    setup(rig, monkeypatch, PARA + PARA, [])
    card = base.ok(base.post(rig))
    assert card["self_check_only"]
    assert not rig.calls
    assert saved(rig)["calls"][0]["reason"] == "criterion"


def test_a_single_sentence_still_hides_the_answer(rig, monkeypatch):
    source = "领取工具时，须出示银杏借用证。"
    task = dict(question="领取工具时要带什么？", hint="如何申请银杏借用证？", criterion="E1")
    setup(rig, monkeypatch, source, [task])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    assert sent(rig.calls[0]) == {"text": source}
    opened = base.ok(base.move(rig, card, "hint"))
    assert "银杏借用证" not in str(opened)
    assert saved(rig)["task"]["criterion"] == source


@pytest.mark.parametrize("text", [
    "\n".join((HEAD, FIRST, FIRST)),
    "\n".join((HEAD, "甲" * 225 + " | 89 | 34% | 15")),
])
def test_invalid_data_rows_do_not_promote_the_header(rig, monkeypatch, text):
    setup(rig, monkeypatch, text, [])
    assert base.ok(base.post(rig))["self_check_only"]
    assert not rig.calls


def test_an_exact_but_ineligible_header_cannot_override_data_choices(rig, monkeypatch):
    setup(rig, monkeypatch, TABLE, [dict(TASK, criterion=HEAD.splitlines()[1])])
    assert base.ok(base.post(rig))["self_check_only"]
    assert saved(rig)["calls"][0]["reason"] == "criterion"


@pytest.mark.parametrize("separator", ["\t", "  ", "｜"])
def test_whitespace_and_unicode_layout_retain_the_actual_row(rig, monkeypatch, separator):
    text = TABLE.replace(" | ", separator).replace("\r\n", "\n")
    expected = text.splitlines()[-1]
    setup(rig, monkeypatch, text, [TASK, FEEDBACK])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    result = base.ok(base.move(rig, card, "submit", answer=ANSWER))
    assert result["feedback"]["quote"] == expected
    assert sent(rig.calls[0])["evidence"]["E2"] == expected
    assert len(rig.calls) == 2


@pytest.mark.parametrize(("choice", "expected"), [("E1", "self_check"), ("E2", "conflict")])
def test_named_station_matches_its_row_before_any_feedback(mounted, monkeypatch, choice, expected):
    north, south = "北站 | 17 | 23", "南站 | 51 | 68"
    text = "\n".join(("站名 | 上月客流 | 本月客流", north, south))
    task = dict(question="南站本月客流是多少？", hint="要留意什么条件？", criterion=choice)
    answer = "南站本月客流为九十人。"
    mounted.chunks[0]["text"] = text
    origin = base.ask_for_practice(mounted)
    origin["quote"] = text
    before = len(mounted.calls)
    setup(mounted, monkeypatch, text, [task, dict(FEEDBACK, quote=choice, claim=answer)])
    card = base.ok(base.post(mounted, origin))
    path = "/practice/" + card["id"]
    assert base.ok(mounted.client.get(path)) == card
    assert "text" not in card["source"]
    assert card["hint"] is None
    assert "criterion" not in card
    assert "criterion_span" not in card
    result = base.ok(base.move(mounted, card, "submit", answer=answer))
    assert base.ok(mounted.client.get(path)) == result
    assert result["source"]["text"] == text
    assert result["answer"] == answer
    assert result["feedback"]["kind"] == expected
    requests = mounted.calls[before:]
    assert sent(requests[0])["evidence"] == {"E1": north, "E2": south}
    data = saved(mounted)
    if expected == "self_check":
        assert card["self_check_only"]
        assert data["task"]["criterion"] is None
        assert "criterion_span" not in data["task"]
        assert data["calls"][0]["outcome"] == "unverified"
        assert data["calls"][0]["reason"] == "row_mismatch"
        assert not result["feedback"]["quote"]
        assert len(requests) == len(data["calls"]) == 1
    else:
        assert not card["self_check_only"]
        assert card["question"] == task["question"]
        assert data["task"]["criterion"] == south
        assert data["task"]["criterion_span"] == [text.index(south), len(text)]
        assert sent(requests[1])["evidence"] == {"E2": south}
        assert result["feedback"]["quote"] == south
        assert answer in result["feedback"]["message"]
        assert len(requests) == len(data["calls"]) == 2


@pytest.mark.parametrize("delimiter", [" | ", "\t", "｜", "  "])
@pytest.mark.parametrize("literal", [False, True])
def test_wrong_row_is_rejected_for_numbers_and_legacy_references(rig, monkeypatch, delimiter, literal):
    first = delimiter.join(("梨园西区", "42", "35"))
    second = delimiter.join(("梨园东区", "30", "16"))
    text = "\r\n".join((delimiter.join(("分区", "订单", "退款")), first, second))
    task = dict(TASK, question="梨园东区的退款是多少？", criterion=first if literal else "E1")
    setup(rig, monkeypatch, text, [task])
    card = base.ok(base.post(rig))
    assert card["self_check_only"]
    assert saved(rig)["calls"][0]["reason"] == "row_mismatch"
    assert len(rig.calls) == 1


@pytest.mark.parametrize(("text", "question", "ref"), [
    ("杏林 | 13 | 14", "梅岭的登记人数是多少？", "E1"),
    ("展厅 | 开放时段\n琥珀厅 | 每天清晨\n云杉厅 | 周末下午", "哪个展厅有开放安排？", "E2"),
    ("展厅 | 人数\n琥珀厅 | 13\n云杉厅 | 22", "哪个展厅需要登记？", "E3"),
    ("南湾 | 17 | 18\n南湾 | 13 | 12\n西郊 | 15 | 14", "南湾的登记人数是多少？", "E3"),
    ("松柏林 | 23 | 34\n松柏 | 35 | 45", "松柏林的人数是多少？", "E1"),
    ("松柏东 | 23 | 34\n松柏西 | 35 | 45", "松柏的入住人数是多少？", "E2"),
    ("海湾 | 23 | 34\n海湾新区 | 35 | 45", "海湾的客流情况如何？", "E2"),
    ("海湾 | 23 | 34\n海湾新区 | 35 | 45", "海湾新区的客流是多少？", "E2"),
    ("梅岭 | 13 | 14\n梅岭 | 15 | 16", "梅岭的登记人数是多少？", "E2"),
    ("梅岭 | 13 | 14\n杏林 | 15 | 16", "梅岭和杏林的登记人数怎样变化？", "E1"),
    ("梅岭 | 13 | 14\n杏林 | 15 | 16", "本月登记人数是多少？", "E1"),
    ("梅岭 | 13 | 14\n\n杏林 | 15 | 16", "杏林的登记人数是多少？", "E1"),
    ("梅岭有两种常见树木。\n杏林由志愿者维护。", "杏林由什么人维护？", "E1"),
])
def test_no_inference_from_partial_names_or_prose(rig, monkeypatch, text, question, ref):
    setup(rig, monkeypatch, text, [dict(TASK, question=question, criterion=ref)])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    assert card["question"] == question
    assert saved(rig)["task"]["criterion"] == text.splitlines()[int(ref[1:]) - 1]
    assert len(rig.calls) == 1


def test_saved_wrong_topic_without_offsets_stops_before_billing_again(rig, monkeypatch):
    setup(rig, monkeypatch, TABLE, [TASK, FEEDBACK])
    card = base.ok(base.post(rig))
    data = saved(rig)
    data["task"] = dict(TASK, criterion=FIRST)
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(data),))
    opened = base.ok(rig.client.get("/practice/" + card["id"]))
    assert saved(rig) == data
    assert opened["self_check_only"]
    result = base.ok(base.move(rig, opened, "submit", answer=ANSWER))
    assert result["feedback"]["kind"] == "self_check"
    assert result["source"]["text"] == TABLE
    assert len(rig.calls) == 1


@pytest.mark.parametrize("separator", ["", "--- | --- | ---\n"])
def test_shared_heading_does_not_identify_a_different_row(rig, monkeypatch, separator):
    text = f"区域 | 当月 | 累计\n{separator}累计 | 12 | 17\n河畔 | 30 | 65"
    task = dict(TASK, question="累计登记人数是多少？", criterion="E2")
    setup(rig, monkeypatch, text, [task])
    card = base.ok(base.post(rig))
    assert not card["self_check_only"]
    assert card["question"] == task["question"]
    assert saved(rig)["task"]["criterion"] == text.splitlines()[-1]
    assert len(rig.calls) == 1


def test_single_metric_can_identify_the_first_data_row(rig, monkeypatch):
    text = "展厅 | 人数\n琥珀厅 | 13\n云杉厅 | 22"
    task = dict(TASK, question="琥珀厅的参观人数是多少？", criterion="E3")
    setup(rig, monkeypatch, text, [task])
    assert base.ok(base.post(rig))["self_check_only"]
    assert saved(rig)["calls"][0]["reason"] == "row_mismatch"
    assert len(rig.calls) == 1


def test_explicit_text_row_disagreement_precedes_prompt_reframing(rig, monkeypatch):
    text = "展厅 | 开放时段\n琥珀厅 | 每天清晨\n云杉厅 | 周末下午"
    task = dict(TASK, question="云杉厅每天清晨如何开放？", criterion="E2")
    setup(rig, monkeypatch, text, [task])
    card = base.ok(base.post(rig))
    assert card["self_check_only"]
    assert saved(rig)["calls"][0]["reason"] == "row_mismatch"
    assert len(rig.calls) == 1
