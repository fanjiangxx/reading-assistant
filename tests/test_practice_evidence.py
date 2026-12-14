"""Synthetic source units and the actual practice HTTP request/response boundary."""

import json

import pytest

from tests import test_practice as base
from tests import test_practice_model as wire

practice_env = base.practice_env
rig = base.rig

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
