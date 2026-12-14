"""Closed-book and speaker attribution checks using synthetic passages and transport."""

import json

import pytest

from tests import test_practice as base

practice_env = base.practice_env
rig = base.rig

RULE = "交还测绘仪时，需送到银杏保管室。"
ASK = "交还测绘仪时要送到哪里？"
HINT = "想想交接地点有什么要求？"
WRONG = "测绘仪可以留在原地。"
RIGHT = "测绘仪交还时，应该送到银杏保管室。"
LEAD = "这一句是学徒给的建议。"
REPLY = "我不采纳，交接必须按原规定办理。"
LONG = LEAD + WRONG + REPLY + "补充说明交接程序。" * 25
GRID = "工具 | 领取处 | 归还处\n三脚架 | 秋水亭 | 竹苑仓\n折叠椅 | 春风厅 | 荷塘库"


def start(rig, *, question=ASK, hint=HINT, text=RULE):
    rig.chunks[0]["text"] = text
    rig.rows[rig.body["sid"]] = base.history(10, rig.chunks[:1])
    rig.plan = [dict(question=question, hint=hint, criterion=text.splitlines()[-1])]
    card = base.ok(base.post(rig))
    assert card["hint"] is None
    assert "text" not in card["source"]
    assert len(rig.calls) == 1
    return card


def with_hint(rig, card):
    opened = base.ok(base.move(rig, card, "hint"))
    assert opened == base.ok(rig.client.get("/practice/" + card["id"]))
    assert opened["assisted"]
    assert opened["hint"].endswith("？")
    assert "text" not in opened["source"]
    assert len(rig.calls) == 1
    return opened


def payload(rig):
    return json.loads(rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0])


@pytest.mark.parametrize(("field", "leak"), [
    ("hint", "如何找到银杏保管室？"),
    ("hint", "银杏 保管室有什么特点？"),
    ("question", "测绘仪交到银杏保管室有什么要求？"),
])
def test_direct_copy_never_shows_and_target_remains_answerable(rig, field, leak):
    card = start(rig, **{field: leak})
    shown = with_hint(rig, card)
    assert "测绘仪" in shown["question"]
    assert "银杏" not in str((card, shown))
    assert not shown["self_check_only"]
    material = payload(rig)["task"]
    assert leak not in str(material)
    rig.plan = [dict(kind="conflict", quote=RULE, claim=WRONG)]
    result = base.ok(base.move(rig, shown, "submit", answer=WRONG))
    assert result["feedback"]["kind"] == "conflict"
    assert result["feedback"]["quote"] == RULE
    request = json.loads(rig.calls[-1][1]["messages"][1]["content"])
    assert request["question"] == shown["question"]
    assert len(rig.calls) == 2


@pytest.mark.parametrize(("text", "question", "hint", "hidden"), [
    ("展馆初任馆长是林瑶。", "展馆初任馆长叫什么名字？", "如何联系林瑶？", "林瑶"),
    ("讲座安排：主讲张兰。", "张兰是如何安排讲座的？", HINT, "张兰"),
    ("本届展览的策划是楚凝老师。", "本届展览由哪位策划？", "如何联系楚凝？", "楚凝"),
    ("维修点设在云松馆，周日开放。", "维修点在什么位置？", "如何去云松馆？", "云松馆"),
    ("工具 | 借用点\n耳机 | 玉门路北仓", "耳机该去哪借用？", "为什么去玉门路？", "玉门路"),
    ("器材借出后，至多使用三天。", "器材能使用多长时间呢？", "为什么只借三天？", "三天"),
    ("器材借出后，须在48小时内归还。", "借出后如何在48小时内归还？", HINT, "48"),
    (GRID, "折叠椅的归还处在哪里？", "荷塘库要怎样走？", "荷塘库"),
    (GRID, "如何去春风厅领取折叠椅？", HINT, "春风厅"),
    ("代号 | 联络人\n联调组 | 苏宛", "联调组如何联络苏宛？", HINT, "苏宛"),
])
def test_names_durations_and_table_values_do_not_escape(rig, text, question, hint, hidden):
    card = start(rig, question=question, hint=hint, text=text)
    shown = with_hint(rig, card)
    for visible in (card["question"], shown["question"], shown["hint"]):
        assert hidden not in visible
    for view in (card, shown):
        assert "criterion" not in view
        assert "text" not in view["source"]


@pytest.mark.parametrize(("text", "question", "hint"), [
    (RULE, ASK, HINT),
    (GRID, "折叠椅的归还处在哪里？", "如何区分领取处和归还处？"),
    ("《暮色》中的灯塔，象征归途。", "《暮色》中的灯塔象征什么？", "如何理解灯塔的含义？"),
    ("边际成本是多生产一件增加的费用。", "边际成本表示什么？", "怎样从产量变化来想？"),
    ("《五月花》描写远航的旅途。", "《五月花》讲了什么？", "如何概括这本书的主线？"),
    ("《旅人》描写远方的海岸。", "《旅人》描写什么？", "想一想故事与哪些地方有关？"),
])
def test_topic_concept_title_and_column_headers_remain_usable(rig, text, question, hint):
    shown = with_hint(rig, start(rig, question=question, hint=hint, text=text))
    assert not shown["self_check_only"]
    assert shown["question"] == question
    assert shown["hint"] == hint


@pytest.mark.parametrize(("answer", "claim", "kind"), [
    (LONG, WRONG, "conflict"),
    ("补充说明交接程序。" * 26 + LEAD + WRONG + REPLY, WRONG, "conflict"),
    (RIGHT, "送到银杏保管室", "aligned"),
    (WRONG, WRONG, "conflict"),
])
def test_exact_target_keeps_the_speakers_entire_answer(rig, answer, claim, kind):
    card = start(rig)
    rig.plan = [dict(kind=kind, quote=RULE, claim=claim)]
    result = base.ok(base.move(rig, card, "submit", answer=answer))
    assert result == base.ok(rig.client.get("/practice/" + card["id"]))
    note = result["feedback"]
    assert note["kind"] == kind
    assert note["quote"] == RULE
    assert answer in note["message"]
    assert len(rig.calls) == 2


def test_old_unsafe_prompt_is_not_replayed_or_changed_on_disk(rig):
    card = start(rig)
    old = payload(rig)
    old["task"].update(question="测绘仪送到银杏保管室有哪些要求？", hint="如何找到银杏保管室？")
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(old),))
    fresh = base.ok(rig.client.get("/practice/" + card["id"]))
    assert payload(rig) == old
    assert "银杏" not in str((fresh, with_hint(rig, fresh)))


def test_old_slice_cannot_reappear_without_its_surrounding_sentences(rig):
    card = start(rig)
    rig.plan = [dict(kind="conflict", quote=RULE, claim=WRONG)]
    base.ok(base.move(rig, card, "submit", answer=LONG))
    old = payload(rig)
    old["feedback"]["span"] = [len(LEAD), len(LEAD) + len(WRONG)]
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(old),))
    fresh = base.ok(rig.client.get("/practice/" + card["id"]))
    assert payload(rig) == old
    assert LONG in fresh["feedback"]["message"]
    assert len(rig.calls) == 2
