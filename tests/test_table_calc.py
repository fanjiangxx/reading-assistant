"""表格窄路由：只对"当前这本书确实是带成本表的 PDF"生效，规模题不抢答，抽表失败要能回退。

2026-12-10 起路由不再绑定某个固定文件名：改为按 doc_id 解析磁盘路径，
所以这里的用例把文档放进临时目录，并让 `resolve_doc_path` 去那里找。
"""

import table_calc
from table_calc import (
    detect_cost_row,
    is_cost_table_question,
    parse_amount,
    yoy_percent,
)

ANNUAL = "某公司年度报告.pdf"


def _fake_pdf(tmp_path, name=ANNUAL):
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.4\n% test fixture\n")
    return pdf


def _bind_dir(monkeypatch, tmp_path):
    """把解析目录指到临时目录：不依赖仓库里是否存在某本书。"""
    monkeypatch.setattr(table_calc, "_DATA_DIRS", (tmp_path,))


def test_route_works_for_a_pdf_doc(monkeypatch, tmp_path):
    _fake_pdf(tmp_path)
    _bind_dir(monkeypatch, tmp_path)
    assert is_cost_table_question(f"原材料成本金额是多少 {ANNUAL}", doc_id=ANNUAL) is True
    assert is_cost_table_question(f"折旧同比增长多少 {ANNUAL}", doc_id=ANNUAL) is True


def test_route_does_not_hijack_another_book(monkeypatch, tmp_path):
    _fake_pdf(tmp_path)
    _bind_dir(monkeypatch, tmp_path)
    assert is_cost_table_question("折旧金额是多少", doc_id="开题报告-韦超.docx") is False


def test_route_requires_doc_id(monkeypatch, tmp_path):
    """没有 doc_id（全库）时不走硬路由：不知道在问哪份文档，就不该硬答。"""
    _fake_pdf(tmp_path)
    _bind_dir(monkeypatch, tmp_path)
    assert is_cost_table_question("原材料成本金额是多少") is False


def test_route_skips_scale_questions(monkeypatch, tmp_path):
    _fake_pdf(tmp_path)
    _bind_dir(monkeypatch, tmp_path)
    assert is_cost_table_question("合康新能规模超过多少MW", doc_id=ANNUAL) is False


def test_route_needs_amount_intent(monkeypatch, tmp_path):
    _fake_pdf(tmp_path)
    _bind_dir(monkeypatch, tmp_path)
    assert is_cost_table_question("折旧是什么意思", doc_id=ANNUAL) is False


def test_route_off_when_doc_missing(monkeypatch, tmp_path):
    _bind_dir(monkeypatch, tmp_path)
    assert is_cost_table_question("原材料成本金额是多少", doc_id="不存在.pdf") is False


def test_cost_row_detection():
    assert detect_cost_row("折旧同比增长多少") == "折旧"
    assert detect_cost_row("今天天气怎么样") is None


def test_yoy_and_amount_parsing():
    assert round(yoy_percent(112, 100), 2) == 12.0
    assert parse_amount("1,234,567") == 1234567.0
    assert parse_amount(None) is None