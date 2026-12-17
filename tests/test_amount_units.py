"""The shortcut accepts only a complete, unambiguous currency declaration."""

import pytest
from test_table_scope_contract import HEADER, A, ask, page
from test_table_scope_contract import route as route

QUESTION = "2024年折旧成本金额？"


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize(("caption", "columns"), [
    ("单位：千元每吨", HEADER),
    ("单位：千元（每吨）", HEADER),
    ("单位：千元 (每小时)", HEADER),
    ("单位：千元\n／日", HEADER),
    ("单位：万元·年", HEADER),
    ("单位：元/人", HEADER),
    ("单位：千元，另列单位：万元", HEADER),
    ("单位：千元\n单位：吨", HEADER),
    ("附表单位：千元", HEADER),
    ("单位：万元", ["万元每户", "2024年金额", "2023年金额"]),
    ("单位：万元", ["计量单位：箱", "2024年金额", "2023年金额"]),
    ("单位：千元", ["项目", "2024年金额（千元/吨）", "2023年金额（千元/吨）"]),
    ("单位：万元", ["项目", "2024年金额（千元）", "2023年金额（万元）"]),
])
def test_uncertain_unit_falls_back_once(route, mode, caption, columns):
    route.pages = [page(label=caption, columns=columns)]
    hits, answer, method = ask(mode, QUESTION)
    assert method == "plain"
    assert route.paths == [A]
    assert route.seen == [(QUESTION, [A])]
    assert route.packets == [(QUESTION, [A], None)]
    assert [hit["id"] for hit in hits] == ["row_0"]
    assert "72" not in answer


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize(("label", "amount"), [
    ("单位：千元\n", "千元"),
    ("金额单位: 人民币 万元", "人民币 万元"),
    ("单位：元", "元"),
    ("单位：百万元", "百万元"),
])
def test_only_money_needs_no_generation(route, mode, label, amount):
    route.pages = [page(label=label)]
    hits, answer, method = ask(mode, QUESTION)
    assert method == "table"
    assert route.paths == [A]
    assert f"72 {amount}" in answer
    assert hits[0]["page"] == 1
    assert not route.seen
    assert not route.packets
