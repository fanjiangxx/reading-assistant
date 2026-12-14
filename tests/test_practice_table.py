"""Synthetic, offline, end-to-end checks for a single table comparison."""

import json

import pytest

from tests import test_practice as base
from tests.test_practice_evidence import saved, sent, setup

practice_env = base.practice_env
rig = base.rig

CASES = [
    ("花圃", "月桂园", "萌发率", "成活率", "83.5%", "61.2%", "株数", "513", " | "),
    ("线路", "榆树线", "平日班次", "假日班次", "48", "32", "车站数", "17", "\t"),
]
HEADER = "分区 | 夏季覆盖率 | 冬季覆盖率 | 面积"
ROW = "苔原区 | 72% | 40% | 900"
OTHER = "草甸区 | 53% | 20% | 400"
GRID = "\n".join((HEADER, OTHER, ROW))
QUESTION = "苔原区的夏季覆盖率是多少？"
HINT = "要回想哪一个季节？"
RIGHT = "苔原区的夏季覆盖率是72%。"
WRONG = "苔原区的夏季覆盖率是40%。"


def begin(rig, mp, *, text=GRID, question=QUESTION, hint=HINT, criterion="E2", quote=None, reply=None):
    task = dict(question=question, hint=hint, criterion=criterion)
    setup(rig, mp, text, [task, reply or dict(kind="self_check")])
    return base.ok(base.post(rig, **({"quote": quote} if quote else {})))


def submit(rig, card, answer):
    result = base.ok(base.move(rig, card, "submit", answer=answer))
    assert result == base.ok(rig.client.get("/practice/" + card["id"]))
    assert result["answer"] == answer
    return result


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind", ["conflict", "aligned"])
def test_column_pairs_follow_the_selection_in_both_orders(rig, monkeypatch, case, reverse, kind):
    key, subject, a, b, x, y, extra, noise, sep = case
    pairs = [(a, x), (extra, noise), (b, y)]
    if reverse:
        pairs.reverse()
    header = sep.join([key] + [label for label, _ in pairs])
    row = sep.join([subject] + [value for _, value in pairs])
    selection = "\r\n".join(("按地点统计", header, row))
    question = f"{subject}的{a}和{b}各是多少？"
    first, second = (x, y) if kind == "aligned" else (y, x)
    claim = f"这里的{a}是{first}，{b}是{second}。"
    answer = "我按题目的顺序讲。" + claim + "最后再核对单位。"
    card = begin(rig, monkeypatch, text="片段以外。\n" + selection + "\n附注。", quote=selection,
                 question=question, criterion="E1", reply=dict(kind=kind, quote="E1", claim=claim))
    assert not card["self_check_only"]
    visible = {k: v for k, v in card.items() if k != "id"}
    assert not any(v in str(visible) for v in (x, y, noise))
    result = submit(rig, card, answer)
    assert result["source"]["text"] == selection
    note = result["feedback"]
    assert note["kind"] == kind
    assert note["quote"] == row
    assert answer in note["message"]
    guidance = note["message"].replace(answer, "")
    assert subject in guidance
    assert f"“{a}”对应 {x}" in guidance
    assert f"“{b}”对应 {y}" in guidance
    assert noise not in guidance
    assert "再讲" in guidance
    assert all(word not in guidance for word in ("答错", "不对", "正确答案", "得分"))
    assert sent(rig.calls[-1])["evidence"] == {"E1": row}
    assert all(sent(call)["text"] == selection for call in rig.calls)
    assert len(rig.calls) == len(rig.usage) == 2
    retry = base.ok(base.move(rig, result, "retry"))
    assert not retry["feedback"]
    assert "text" not in retry["source"]
    assert submit(rig, retry, claim)["feedback"]["kind"] == "self_check"
    assert len(rig.calls) == 2


@pytest.mark.parametrize(("question", "hint"), [
    ("苔原区的夏季覆盖率是72%吗？", HINT),
    (QUESTION, "冬季覆盖率只有40%，夏季是多少？"),
    ("苔原区夏季覆盖率是多少。", "看72%这个数字。"),
    ("苔原区的夏季覆盖率和冬季覆盖率分别是72%和40%吗？", HINT),
])
def test_rewrite_only_after_binding_the_column_and_recheck_on_reopen(rig, monkeypatch, question, hint):
    card = begin(rig, monkeypatch, question=question, hint=hint,
                 reply=dict(kind="conflict", quote="E2", claim=WRONG))
    assert not card["self_check_only"]
    assert "苔原区" in card["question"]
    assert "夏季覆盖率" in card["question"]
    assert card["question"].endswith("？")
    shown = base.ok(base.move(rig, card, "hint"))
    assert shown["hint"].endswith("？")
    assert "text" not in shown["source"]
    data = saved(rig)
    assert data["calls"][0]["reason"] == "reframed"
    assert data["task"]["criterion"] == ROW
    assert data["task"]["criterion_span"] == [GRID.index(ROW), len(GRID)]
    visible = {k: v for k, v in shown.items() if k != "id"}
    assert all(v not in str(visible) for v in ("72", "40", "900", "E2"))
    assert len(rig.calls) == 1
    note = submit(rig, shown, WRONG)["feedback"]
    assert note["quote"] == ROW
    assert note["kind"] == "conflict"
    assert WRONG in note["message"]
    assert "“夏季覆盖率”对应 72%" in note["message"]
    assert "“冬季覆盖率”对应 40%" in note["message"]
    assert sent(rig.calls[1])["question"] == card["question"]
    assert len(rig.calls) == 2


@pytest.mark.parametrize(("text", "question", "ref"), [
    (GRID, "草甸区的夏季覆盖率是72%吗？", "E2"),
    (GRID, "两地的夏季覆盖率是72%吗？", "E2"),
    (GRID, "苔原区的夏季覆盖率是72%吗？", "E7"),
    (GRID, "苔原区的夏季覆盖率是72%吗？", "72%"),
    (GRID, "苔原区的夏季覆盖率是72%吗？", OTHER),
    (GRID, "苔原区的夏季覆盖率是72%吗？", "苔原区 | 72%"),
    (GRID, "苔原区哪些东西有72%？", "E2"),
    (GRID, "苔原区夏季覆盖率是多少？<script>", "E2"),
    ("苔原区的夏季覆盖率为72%。", "苔原区的夏季覆盖率是72%吗？", "E1"),
])
def test_no_repair_for_missing_or_conflicting_anchors(rig, monkeypatch, text, question, ref):
    card = begin(rig, monkeypatch, text=text, question=question, criterion=ref)
    assert card["self_check_only"]
    assert "72" not in card["question"]
    assert submit(rig, card, WRONG)["feedback"]["kind"] == "self_check"
    assert len(rig.calls) == 1


@pytest.mark.parametrize("selection", [
    OTHER + "\n" + ROW,
    "分区 | 夏季覆盖率 | 面积\n" + OTHER + "\n" + ROW,
    GRID.replace("冬季覆盖率", "夏季覆盖率"),
    GRID.replace("草甸区", "苔原区"),
    GRID.replace("冬季覆盖率", ""),
    GRID.replace("53% | 20%", "53%"),
    GRID.replace(" | 面积", " | 面积\n地区 | 比例 | 比例乙 | 亩数"),
])
@pytest.mark.parametrize("leak", [True, False])
def test_incomplete_or_ambiguous_tables_cannot_authorize_correction(rig, monkeypatch, selection, leak):
    outside = "资料说明。\n" + HEADER + "\n" + selection + "\n附录。"
    q = "苔原区的夏季覆盖率是72%吗？" if leak else QUESTION
    card = begin(rig, monkeypatch, text=outside, question=q, quote=selection,
                 reply=dict(kind="conflict", quote="E2", claim=WRONG))
    if leak:
        assert card["self_check_only"]
    result = submit(rig, card, WRONG)
    assert result["feedback"]["kind"] == "self_check"
    assert not result["feedback"]["quote"]
    assert result["source"]["text"] == selection
    assert len(rig.calls) == 1
    assert sent(rig.calls[0])["text"] == selection


@pytest.mark.parametrize(("answer", "claim", "kind"), [
    ("72%。", "72%。", "aligned"),
    ("40%。", "40%", "conflict"),
    (RIGHT, RIGHT, "conflict"),
    (WRONG, WRONG, "aligned"),
    ("草甸区的夏季覆盖率是53%。", "草甸区的夏季覆盖率是53%。", "conflict"),
    (WRONG, "40%", "conflict"),
])
def test_unverifiable_or_inverted_model_claim_is_not_a_verdict(rig, monkeypatch, answer, claim, kind):
    card = begin(rig, monkeypatch, reply=dict(kind=kind, quote="E2", claim=claim))
    note = submit(rig, card, answer)["feedback"]
    assert note["kind"] == "self_check"
    assert not note["quote"]
    assert len(rig.calls) <= 2


@pytest.mark.parametrize("source", ["78.5%", "23000", "−4.7％"])
def test_bare_number_is_never_a_target(rig, monkeypatch, source):
    card = begin(rig, monkeypatch, text=source, criterion="E1")
    assert card["self_check_only"]
    assert submit(rig, card, WRONG)["feedback"]["kind"] == "self_check"
    assert len(rig.calls) <= 1


def test_old_table_feedback_rechecks_its_source_without_modifying_storage(rig, monkeypatch):
    card = begin(rig, monkeypatch, reply=dict(kind="conflict", quote="E2", claim=WRONG))
    result = submit(rig, card, WRONG)
    assert result["feedback"]["quote"] == ROW
    data = saved(rig)
    data["task"]["criterion"] = OTHER
    data["task"].pop("criterion_span")
    rig.sql.execute("UPDATE practice_cards_v1 SET payload=?", (json.dumps(data),))
    restored = base.ok(rig.client.get("/practice/" + card["id"]))
    assert restored["feedback"]["kind"] == "self_check"
    assert not restored["feedback"]["quote"]
    assert saved(rig) == data
    assert len(rig.calls) == 2


def test_natural_language_keeps_its_own_evidence_and_no_table_advice(rig, monkeypatch):
    text = "野外录音时，先记下周边环境。"
    question = "野外录音时要先记录什么？"
    answer = "野外录音时应记下周遭情况。"
    card = begin(rig, monkeypatch, text=text, criterion="E1", question=question,
                 reply=dict(kind="aligned", quote="E1", claim=answer))
    note = submit(rig, card, answer)["feedback"]
    assert note["quote"] == text
    assert note["kind"] == "aligned"
    assert answer in note["message"]
    assert "列名" not in note["message"]
    assert len(rig.calls) == 2


@pytest.mark.parametrize(("answer", "claim"), [
    ("前面有人说面积为900。这里的夏季覆盖率是52%。", "这里的夏季覆盖率是52%。"),
    ("这里的夏季覆盖率是52%。另一个地点的数字为40%。", "这里的夏季覆盖率是52%。"),
])
def test_unrelated_numbers_outside_the_claim_are_not_compared(rig, monkeypatch, answer, claim):
    card = begin(rig, monkeypatch, reply=dict(kind="conflict", quote="E2", claim=claim))
    note = submit(rig, card, answer)["feedback"]
    assert note["kind"] == "conflict"
    assert answer in note["message"]
    advice = note["message"].replace(answer, "")
    assert "“夏季覆盖率”对应 72%" in advice
    assert "冬季覆盖率" not in advice
    assert "面积" not in advice


@pytest.mark.parametrize(("claim", "kind"), [
    ("比率大概是40%。", "aligned"),
    ("我记得有72%。", "conflict"),
    ("苔原区的冬季覆盖率是40%。", "aligned"),
    ("夏季覆盖率是72%，夏季覆盖率为40%。", "conflict"),
])
def test_no_unqualified_or_different_metric_for_a_named_column(rig, monkeypatch, claim, kind):
    card = begin(rig, monkeypatch, reply=dict(kind=kind, quote="E2", claim=claim))
    assert submit(rig, card, claim)["feedback"]["kind"] == "self_check"


def test_nested_headings_do_not_create_a_second_metric(rig, monkeypatch):
    source = "赛区 | 赛前人数 | 人数\n林场 | 80 | 42"
    claim = "林场赛前人数是九十人。"
    card = begin(rig, monkeypatch, text=source, criterion="E1", question="林场的赛前人数是多少？",
                 reply=dict(kind="conflict", quote="E1", claim=claim))
    note = submit(rig, card, claim)["feedback"]
    assert note["kind"] == "conflict"
    assert "“赛前人数”对应 80" in note["message"]
    assert "42" not in note["message"]


def test_same_value_on_another_column_does_not_prove_a_comparison(rig, monkeypatch):
    text = GRID.replace("40%", "72%")
    card = begin(rig, monkeypatch, text=text, reply=dict(kind="aligned", quote="E2", claim=RIGHT))
    note = submit(rig, card, RIGHT)["feedback"]
    assert note["kind"] == "aligned"
    assert "“夏季覆盖率”对应 72%" in note["message"]
    assert "冬季覆盖率" not in note["message"]


@pytest.mark.parametrize(("question", "hint"), [
    ("苔原区的夏季覆盖率是72%吗？", "草甸区的指标是什么？"),
    ("苔原区的夏季覆盖率是72%吗？", ""),
    ("苔原区的夏季覆盖率是72%吗？", "看表格？" * 100),
])
def test_unsafe_rewrite_does_not_admit_a_different_row_or_bad_shape(rig, monkeypatch, question, hint):
    card = begin(rig, monkeypatch, question=question, hint=hint)
    assert card["self_check_only"]
    assert len(rig.calls) == 1


def test_model_omission_also_keeps_the_full_explanation(rig, monkeypatch):
    claim = "我只记得这一带会随季节变化。"
    card = begin(rig, monkeypatch, reply=dict(kind="omission", quote="E2"))
    note = submit(rig, card, claim)["feedback"]
    assert note["kind"] == "omission"
    assert claim in note["message"]
    assert "“夏季覆盖率”对应 72%" in note["message"]
    assert note["quote"] == ROW


@pytest.mark.parametrize("value", ["72.0％", "0.72", "72"])
def test_decimal_scale_or_missing_unit_cannot_support_a_spurious_conflict(rig, monkeypatch, value):
    claim = f"我记得夏季覆盖率是{value}。"
    card = begin(rig, monkeypatch, reply=dict(kind="conflict", quote="E2", claim=claim))
    note = submit(rig, card, claim)["feedback"]
    assert note["kind"] == "self_check"
    assert not note["quote"]


@pytest.mark.parametrize("question", ["夏季覆盖率是多少？", "草甸区与苔原区的夏季覆盖率如何？"])
def test_clean_but_unresolved_subject_cannot_authorize_a_single_row(rig, monkeypatch, question):
    card = begin(rig, monkeypatch, question=question, reply=dict(kind="conflict", quote="E2", claim=WRONG))
    note = submit(rig, card, WRONG)["feedback"]
    assert note["kind"] == "self_check"
    assert len(rig.calls) == 1


def test_one_subject_allows_paraphrasing_and_equivalent_decimals(rig, monkeypatch):
    claim = "这里的夏季覆盖率是72.0％。"
    card = begin(rig, monkeypatch, text=HEADER + "\n" + ROW, question="此地夏季覆盖率是多少？",
                 criterion="E1", reply=dict(kind="aligned", quote="E1", claim=claim))
    note = submit(rig, card, claim)["feedback"]
    assert note["kind"] == "aligned"
    assert note["quote"] == ROW
    assert claim in note["message"]
    assert "“夏季覆盖率”对应 72%" in note["message"]


def test_one_rate_prompts_the_reader_to_identify_its_reference(rig, monkeypatch):
    row = "青瓷片 | 12% | 91% | 260"
    text = "样品 | 相对原件增重率 | 合格率 | 抽查件数\n" + row
    claim = "青瓷片的相对原件增重率是和上次称重相比。"
    card = begin(rig, monkeypatch, text=text, criterion="E1", question="青瓷片的相对原件增重率是多少？",
                 reply=dict(kind="conflict", quote="E1", claim=claim))
    note = submit(rig, card, claim)["feedback"]
    assert note["quote"] == row
    assert claim in note["message"]
    guidance = note["message"].replace(claim, "")
    assert "“相对原件增重率”对应 12%" in guidance
    assert "参照" in guidance
    assert "再讲" in guidance
    assert "91%" not in guidance
    assert "260" not in guidance
