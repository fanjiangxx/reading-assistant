"""Only a plain annual expense grid may answer before normal retrieval."""

import pytest
from test_amount_units import QUESTION
from test_table_scope_contract import DEFAULT, HEADER, A, ask, page
from test_table_scope_contract import route as route


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize("axis", ["项目", "成本项目", "类别"])
def test_cost_grid_is_local(route, mode, axis):
    route.pages = [page([["人工工资", "18", "15"], *DEFAULT], columns=[axis, *HEADER[1:]])]
    hits, answer, method = ask(mode, QUESTION)
    assert method == "table"
    assert "72 万元" in answer
    assert [h["doc_id"] for h in hits] == [A]
    assert route.paths == [A]
    assert not route.seen
    assert not route.packets


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize("axis", [
    "每吨成本", "人均成本", "成本项目（每吨）", "每小时成本", "每公顷支出", "折算基准", "",
])
def test_uncertain_axis(route, mode, axis):
    route.pages = [page(columns=[axis, *HEADER[1:]])]
    assert_fallback(route, mode)


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize(("head", "data"), [
    (["项目", "口径", *HEADER[1:]], [["折旧", "按人", "72", "60"]]),
    (["口径", "项目", *HEADER[1:]], [["每组", "折旧", "72", "60"]]),
    (HEADER, [["折旧", "72", "60", "按人"]]),
    (HEADER, [["折旧", "72", "见说明"]]),
    (HEADER, [["每组", "", ""], *DEFAULT]),
    (HEADER, [*DEFAULT, ["折算口径", "", ""]]),
    (HEADER, [["均值", "57", "54"], *DEFAULT]),
    (["项目", "2024年金额", "比率"], [["折旧", "72", "12%"]]),
])
def test_amounts_require_the_whole_header_and_grid(route, mode, head, data):
    route.pages = [page(data, columns=head)]
    assert_fallback(route, mode)


def assert_fallback(route, mode):
    hits, _, method = ask(mode, QUESTION)
    assert method == "plain"
    assert route.paths == [A]
    assert route.seen == [(QUESTION, [A])]
    assert route.packets == [(QUESTION, [A], None)]
    assert [h["id"] for h in hits] == ["row_0"]
