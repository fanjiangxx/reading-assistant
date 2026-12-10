"""表格窄路由：只对这本年报生效、规模题不抢答、抽表失败要能回退。"""

import table_calc
from table_calc import detect_cost_row, is_cost_table_question, parse_amount, yoy_percent

ANNUAL = "2025年美的财务报告.pdf"


def _fake_pdf(tmp_path, name=ANNUAL):
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.4\n% test fixture\n")
    return pdf


def test_route_works_for_the_annual_report(monkeypatch, tmp_path):
    monkeypatch.setattr(table_calc, "_PDF", _fake_pdf(tmp_path))
    assert is_cost_table_question("原材料成本金额是多少", doc_id=ANNUAL) is True
    assert is_cost_table_question("折旧同比增长多少", doc_id=ANNUAL) is True


def test_route_does_not_hijack_another_book(monkeypatch, tmp_path):
    monkeypatch.setattr(table_calc, "_PDF", _fake_pdf(tmp_path))
    assert is_cost_table_question("折旧金额是多少", doc_id="开题报告-韦超.docx") is False


def test_route_skips_scale_questions(monkeypatch, tmp_path):
    monkeypatch.setattr(table_calc, "_PDF", _fake_pdf(tmp_path))
    assert is_cost_table_question("合康新能规模超过多少MW", doc_id=ANNUAL) is False


def test_route_needs_amount_intent(monkeypatch, tmp_path):
    monkeypatch.setattr(table_calc, "_PDF", _fake_pdf(tmp_path))
    assert is_cost_table_question("折旧是什么意思", doc_id=ANNUAL) is False


def test_route_off_when_annual_report_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(table_calc, "_PDF", tmp_path / "missing.pdf")
    assert is_cost_table_question("原材料成本金额是多少", doc_id=ANNUAL) is False


def test_cost_row_detection():
    assert detect_cost_row("折旧同比增长多少") == "折旧"
    assert detect_cost_row("今天天气怎么样") is None


def test_yoy_and_amount_parsing():
    assert round(yoy_percent(112, 100), 2) == 12.0
    assert parse_amount("1,234,567") == 1234567.0
    assert parse_amount(None) is None