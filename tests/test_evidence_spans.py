"""Claim boundaries in the original answer, before any display substitution."""

from types import SimpleNamespace

import pytest

from answer_evidence import ask_windows, build_evidence
from tests import test_answer_evidence as proof

desk = proof.desk
lab = proof.lab
A = "[A_001 p.3]"
B = "[B_001 p.3]"
NOTE = "本页为节选。最终以原公告为准。"
TITLE = "| 指标 | 甲 | 乙 |\n|:---|---:|---:|"
INCOME = f"| **营业收入** | 19,036,447,901.21 {A} | 4,657,815,685.81 {B} |"
CHANGE = f"| 同比 | 50.92%（调整后）{A} | 27.74% {B} |"
RAW = [
    dict(proof.A, text=NOTE + "19,036,447,901.21。仅属甲方原文。"),
    dict(proof.B, text=NOTE + "4,657,815,685.81。仅属乙方原文。"),
]


def parse(answer):
    lease = SimpleNamespace(scope="A", scopes=["A", "B"], answer=answer)
    return build_evidence(lease, ask_windows(RAW, {"retrieved": RAW}))


def check(answer, expected, graph=None):
    data = graph or parse(answer)
    assert data["version"] == 1
    sources = {s["id"]: s for s in data["sources"]}
    actual = []
    previous = 0
    for claim in data["claims"]:
        assert previous <= claim["start"] < claim["end"]
        assert answer[claim["start"]:claim["end"]] == claim["text"]
        previous = claim["end"]
        docs = []
        for ref in claim["refs"]:
            assert ref["support"] is None
            assert ref["label"] in claim["text"]
            source = sources[ref["source_id"]]
            assert source["cited"]
            docs.append(source["doc_id"])
            if "quote" in ref:
                assert ref["quote"] == source["text"][ref["start"]:ref["end"]]
                assert ref["quote"] in claim["text"]
        actual.append((claim["text"], "".join(docs)))
    assert actual == expected
    return data


@pytest.mark.parametrize("reverse", [False, True])
def test_table_is_a_sequence_of_raw_rows(reverse):
    rows = [(INCOME, "AB"), (CHANGE, "AB"), (f"| 说明 | 仅甲。修订；{A} | — |", "A"),
            (f"| 🧭 | — | 月度，非年度。{B} |", "B"), ("| 缺失 | — | 无数据 |", "")]
    if reverse:
        rows.reverse()
    body = TITLE + "\r\n" + "\r\n".join(row for row, _ in rows)
    graph = check(body, rows)
    income = next(c for c in graph["claims"] if c["text"] == INCOME)
    assert [ref["quote"] for ref in income["refs"]] == ["19,036,447,901.21", "4,657,815,685.81"]


def test_no_alignment_to_other_columns_or_invented_support():
    row = f"| **条件** | 仅属乙方原文 {A} | 仅属甲方原文 {B} |"
    claims = check(TITLE + "\n" + row, [(row, "AB")])["claims"]
    assert all("quote" not in ref for ref in claims[0]["refs"])


def test_compact_rows_pipes_code_and_formulas():
    rows = [
        (rf"甲\|乙 | $\lvert x\rvert;y$。 {B} | 甲 {A}", "BA"),
        (rf"短语 | `a\|b` {A} | \(\Pr(A\mid B)\) {B}", "AB"),
        (rf"公式 | $x;y$ {B} | \(\alpha;\beta\) {B}", "B"),
        (rf"示例 | `{B}` {A} | \{B}", "A"),
    ]
    check("组 | 条件 | 结果\n---|---|---\n" + "\n".join(row for row, _ in rows), rows)


@pytest.mark.parametrize(("opening", "closing"), [("「", "」"), ("“", "”"), ('"', '"'), ("«", "»")])
def test_nested_speech_and_trailing_marks(opening, closing):
    one = f"甲转述{opening}含『定义一；定义二。』{NOTE}{closing}{A}；"
    two = f"乙说明{opening}{NOTE}{closing}{B}。"
    end = "还需要核实。"
    check(one + two + end, [(one, "A"), (two, "B"), (end, "")])


def test_cites_after_period_are_not_punctuation_nodes():
    parts = [(f"数据相同。{A}、{B}；", "AB"), (f"调整后 {B}，", "B"), (f"另列{A}。", "A")]
    check("".join(text for text, _ in parts), parts)


def test_list_boundaries_literals_and_invalid_citations():
    parts = [
        (f"1. One item. {B};", "B"),
        (rf"2. 单位为 $x;y$，标记 ``{B}`` 仅为示例。{A}。", "A"),
        (r"3. 金额未知 [A_001 p.4]、[001 p.3]。", ""),
        ("4. 未举证的看法。", ""),
        (f"- 据上表。{B}", "B"),
    ]
    graph = check("\n".join(item for item, _ in parts), parts)
    assert graph["claims"][2]["unresolved"] == ["[A_001 p.4]", "[001 p.3]"]


@pytest.mark.parametrize("marker", ["```", "~~~"])
def test_fenced_code_and_escaped_labels_are_not_claims(marker):
    one = rf"示例 \{A} 与 `{A}`。"
    two = f"实际结论 {B}。"
    body = f"{one}\n{marker}text\n{TITLE}\n{INCOME}\n{marker}\n{two}"
    data = check(body, [(one, ""), (two, "B")])
    assert [s["cited"] for s in data["sources"]] == [False, True]


def test_only_a_real_claim_can_attach_a_source():
    body = f"结论无标记。\n。；\n{A}；\n\n下一段 {B}。"
    check(body, [("结论无标记。", ""), (f"下一段 {B}。", "B")])


@pytest.mark.parametrize("left", [f"甲说「范围不变。」{A}", f"甲 **范围不变。** {A}；", f"甲方。{A}，"])
def test_closed_markup_with_own_cite_stays_with_its_text(left):
    right = f"乙方说明范围变更。{B}。"
    check(left + right, [(left, "A"), (right, "B")])


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
def test_history_and_review_keep_row_offsets_and_ownership(desk, route):
    desk.chunks = [dict(hit, text="本期金额。" + hit["text"]) for hit in RAW]
    desk.chunks.extend(dict(id=f"other{i}", doc_id="B", page=i + 4, text="无关段落") for i in range(4))
    if route == "/tutor":
        desk.plan.append(proof.sdk.tool_stream())
    first = f"甲说明「{NOTE}」{A}；"
    second = f"乙说明「{NOTE}」{B}。"
    answer = TITLE + "\n" + INCOME + "\n" + CHANGE + "\n\n" + first + second
    data = proof.graph(desk, proof.first(desk, answer, route))
    assert proof.history(desk)[-1]["content"] == answer
    check(answer, [(INCOME, "AB"), (CHANGE, "AB"), (first, "A"), (second, "B")], data)
    picks = [dict(source_id="B_001", quote=NOTE)]
    follow = proof.review(desk, data, selections=picks)
    desk.plan.append(proof.sdk.text_stream(second, "stop"))
    reviewed = proof.graph(desk, desk.client.post(proof.POST, json=follow))
    check(second, [(second, "B")], reviewed)
    assert reviewed["parent_turn_id"] == data["turn_id"]
    assert reviewed["scope"] == ["B"]
    assert proof.history(desk)[1]["meta"]["evidence_v1"] == data
    proof.sdk.check_usage(desk, 3 if route == "/tutor" else 2)


def test_fullwidth_labels_keep_unicode_offsets_and_markdown_boundaries():
    tag = "［A_001 p.3］"
    quote = "仅属甲方原文"
    answer = f"🌙：**{quote}**。{tag}\n另一句。{B}"
    data = check(answer, [(answer.splitlines()[0], "A"), (answer.splitlines()[1], "B")])
    ref = data["claims"][0]["refs"][0]
    assert ref["label"] == tag
    assert ref["quote"] == quote
    for raw in (f"示例 `{tag}`", f"示例 [{tag}](book)", f"示例 ${tag}$",
                f"~~~\n{tag}\n~~~", f"来源：{tag}", "仅属甲方原文［A_001 p.4］"):
        assert not any(s["cited"] for s in parse(raw)["sources"]), raw
