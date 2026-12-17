"""Check the actual reader and queue across replacement and interrupted receipts."""

import pytest


@pytest.fixture(scope="module")
def rows():
    from tests.test_frontend_publication_keys import confirmed_refresh

    return confirmed_refresh()


def times(row, route="/upload/status"):
    return [c[3] for c in row["calls"] if c[1] == route]


@pytest.mark.parametrize(("name", "due"), [("wrong", 5000), ("partial", 6000), ("bad", 4000), ("date", 8000)])
def test_manual_wait(rows, name, due):
    idle = rows[name + "Idle"]
    assert idle["action"] == "查进度"
    assert "未确认" in idle["msg"]
    assert times(rows[name + "Early"]) == [2000]
    end = rows[name]
    assert times(end) == [2000, due]
    assert end["status"] == "done"
    assert {c[2] for c in end["calls"] if c[1] == "/upload/status"} == {"j1"}
    assert times(end, "/upload") == [0]
    assert end["focus"] == "li"


def test_clear_wait_on_logout(rows):
    row = rows["logout"]
    assert times(row) == [2000]
    assert not row["queue"]
    assert not row["selected"]


def test_total_limit(rows):
    assert times(rows["limit"]) == list(range(2000, 60001, 2000))
    assert times(rows["manual"]) == [*times(rows["limit"]), 63000]
    assert times(rows["manual"], "/upload") == [0]


@pytest.mark.parametrize("op", ["upload", "delete"])
@pytest.mark.parametrize("case", ["unsent", "unknown", "str", "contradictory", "lost"])
def test_delivery(rows, op, case):
    row = rows[op + case]
    message = row["msg" if op == "upload" else "toast"]
    assert [c[1] for c in row["calls"] if c[0] == "POST"] == [
        "/upload" if op == "upload" else "/library/delete"
    ]
    assert not times(row)
    assert not times(row, "/book/text")
    assert row["text"] == "旧正文"
    assert row["passage"] == "旧正文"
    if case == "unsent":
        assert ("上传" if op == "upload" else "删除") in message
        assert "未送出" in message
        assert "未确认" not in message
        assert len(row["calls"]) == 1
    else:
        assert "未确认" in message
        assert "未送出" not in message


@pytest.mark.parametrize("mode", ["sync", "async", "oldRead", "listFail", "draft", "second"])
def test_replace_current(rows, mode):
    row = rows[mode]
    assert row["body"] == row["text"] == row["cache"] == ("第三份" if mode == "second" else "新正文")
    assert row["selected"] == row["sid"] == "甲.pdf"
    assert row["scope"] == ["乙.pdf"]
    assert row["draft"] == ("改过的稿" if mode == "draft" else "待发问题")
    assert not row["passage"]
    assert not row["live"]
    assert not row["located"]
    assert not row["visits"]
    assert row["status"] == "done"
    assert len(times(row, "/book/text")) == (2 if mode in ("second", "oldRead") else 1)
    if mode != "oldRead":
        assert row["scroll"] == 741
    assert times(row) == ([2000, 4000] if mode == "async" else [])


def test_explicit_reload(rows):
    assert "旧正文" not in rows["failFirst"]["body"]
    for name in ("active", "fail"):
        row = rows[name]
        assert row["body"] == "再读正文"
        assert not row["visits"]
        assert row["draft"] == "待发问题"
        assert row["scope"] == ["乙.pdf"]
        assert len(times(row, "/book/text")) == 2


def test_identical_content(rows):
    row = rows["same"]
    assert row["text"] == row["passage"] == "旧正文"
    assert row["scroll"] == 741
    assert len(times(row, "/book/text")) == 1


@pytest.mark.parametrize("mode", ["switch", "moved"])
def test_later_selection_wins(rows, mode):
    row = rows[mode]
    assert row["text"] == "乙正文"
    assert row["draft"] == "新书稿"
    assert row["visits"] == ["乙.pdf"]
    assert row["selected"] == "乙.pdf"
    assert len(times(row, "/book/text")) == (1 if mode == "moved" else 2)


def test_owner(rows):
    row = rows["owner"]
    assert row["text"] == "另账号正文"
    assert row["draft"] == "另账号问题"
    assert not row.get("cache")
    assert not row["queue"]


def test_transport(rows):
    for name, row in rows.items():
        assert not row["errors"], name
        for method, route, *_ in row["calls"]:
            assert (method, route) in {
                ("POST", "/upload"), ("GET", "/upload/status"), ("GET", "/book/text"),
                ("GET", "/library"), ("POST", "/library/delete"),
            }, name
