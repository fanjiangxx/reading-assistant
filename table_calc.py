"""表格计算（切片 4）：从年报成本构成表抽金额；同比题再套公式。

仍是临时窄规则（不是通用表格引擎），当前支持行：
原材料 / 人工工资 / 折旧 / 能源。

问法：
1. 行名 + 同比/增长 → 用两年金额算同比
2. 行名 + 成本/金额/多少 → 直接给出表内 2025 年金额（单位千元）
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

_ROOT = Path(__file__).resolve().parent
_PDF = _ROOT / "data" / "2025年美的财务报告.pdf"

# 行名 → 表内同比金标（只做验收；程序必须用金额重算）
_ROW_GOLD_YOY: dict[str, float] = {
    "原材料": 12.53,
    "人工工资": 10.60,
    "折旧": 9.18,
    "能源": 8.42,
}
_SUPPORTED_ROWS: tuple[str, ...] = tuple(_ROW_GOLD_YOY.keys())
_YOY_MARKERS = ("同比", "增长")
_AMOUNT_MARKERS = ("成本", "金额", "多少")

# 兼容旧演示脚本
GOLD_YOY_PERCENT = _ROW_GOLD_YOY["原材料"]
ROW_NAME = "原材料"


def gold_yoy_for(row_name: str) -> float:
    """返回某成本行在表内印着的同比金标（验收用）。"""
    if row_name not in _ROW_GOLD_YOY:
        raise KeyError(row_name)
    return _ROW_GOLD_YOY[row_name]


def supported_cost_rows() -> tuple[str, ...]:
    return _SUPPORTED_ROWS


def yoy_percent(amount_2025: float, amount_2024: float) -> float:
    """同比增长率（%）：(今年 - 去年) / 去年 * 100。"""
    if amount_2024 == 0:
        raise ValueError("去年金额为 0，无法算同比")
    return (amount_2025 - amount_2024) / amount_2024 * 100


def parse_amount(cell: str | None) -> float | None:
    """把 '209,752,421' 这类单元格变成数字；空或非数字返回 None。"""
    if cell is None:
        return None
    text = str(cell).strip().replace(",", "").replace(" ", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def detect_cost_row(problem: str) -> str | None:
    """从问句里认出成本构成表的哪一行；认不出返回 None。"""
    text = (problem or "").strip()
    for name in _SUPPORTED_ROWS:
        if name in text:
            return name
    return None


def find_cost_row(
    row_name: str, pdf_path: Path | None = None
) -> tuple[int, float, float]:
    """在 PDF 里找到指定行名的两年金额。

    返回：(文件页码从 1 起, 2025金额, 2024金额)
    """
    if row_name not in _ROW_GOLD_YOY:
        raise ValueError(f"不支持的行名: {row_name}；可选: {', '.join(_SUPPORTED_ROWS)}")

    path = Path(pdf_path) if pdf_path else _PDF
    if not path.exists():
        raise FileNotFoundError(f"缺少年报 PDF: {path}")

    doc = pymupdf.open(path)
    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            tables = page.find_tables()
            if not tables:
                continue
            for table in tables.tables:
                for row in table.extract():
                    cells = ["" if c is None else str(c).strip() for c in row]
                    if row_name not in cells:
                        continue
                    name_at = cells.index(row_name)
                    amounts: list[float] = []
                    for cell in cells[name_at + 1 :]:
                        value = parse_amount(cell)
                        # 占比/同比是小于 1000 的小数；金额是很大的数
                        if value is not None and value > 1000:
                            amounts.append(value)
                        if len(amounts) == 2:
                            return page_index + 1, amounts[0], amounts[1]
        raise RuntimeError(f"PDF 里没有找到含「{row_name}」两年金额的表行: {path}")
    finally:
        doc.close()


def find_materials_row(pdf_path: Path | None = None) -> tuple[int, float, float]:
    """兼容旧名：等价于找「原材料」行。"""
    return find_cost_row("原材料", pdf_path=pdf_path)


def _wants_yoy(problem: str) -> bool:
    return any(mark in problem for mark in _YOY_MARKERS)


def _wants_amount(problem: str) -> bool:
    return any(mark in problem for mark in _AMOUNT_MARKERS)


def is_cost_table_question(problem: str, doc_id: str | None = None) -> bool:
    """临时路由：问句点名支持的成本行，且像在问同比或金额/成本。

    doc_id 必须为空（全库）或正好是这本年报：否则「开题报告里的折旧金额」
    会被劫持成美的年报的数字，答错还带着看似可信的出处。
    """
    text = (problem or "").strip()
    scope = (doc_id or "").strip()
    if scope and scope != _PDF.name:
        return False
    if not _PDF.is_file():
        return False
    if detect_cost_row(text) is None:
        return False
    # q010「合康新能…规模超过多少MW」含「能源」+「多少」，但不是成本表题；
    # 这类规模/产能题不能走成本表硬路由。
    if any(mark in text for mark in ("MW", "规模", "项目")):
        return False
    if _wants_yoy(text):
        return True
    return ("成本" in text or "金额" in text) and _wants_amount(text)


def is_materials_table_question(problem: str) -> bool:
    """兼容旧名：现为成本构成表路由（含原材料以外的行）。"""
    return is_cost_table_question(problem)


def is_materials_yoy_question(problem: str) -> bool:
    text = (problem or "").strip()
    row = detect_cost_row(text)
    return row is not None and _wants_yoy(text)


def _evidence_block(
    row_name: str, file_page: int, a2025: float, a2024: float, extra: str = ""
) -> str:
    body = (
        f"家用电器行业 · {row_name}（金额单位：千元）\n"
        f"2025年金额：{a2025:,.0f}\n"
        f"2024年金额：{a2024:,.0f}\n"
    )
    if extra:
        body += extra + "\n"
    body += f"（文件页码 {file_page}；阅读器页码可能不同）"
    return body


def cost_table_answer(problem: str) -> tuple[list[dict], str]:
    """按问句里的行名与意图返回 hits + 回答。同比优先；否则给 2025 金额。"""
    text = (problem or "").strip()
    row_name = detect_cost_row(text)
    if row_name is None:
        raise ValueError("问句里没有识别到支持的成本行名")

    file_page, a2025, a2024 = find_cost_row(row_name)
    slug = {"原材料": "materials", "人工工资": "labor", "折旧": "depr", "能源": "energy"}[
        row_name
    ]

    if _wants_yoy(text):
        computed = yoy_percent(a2025, a2024)
        rounded = round(computed, 2)
        extra = (
            f"计算：({a2025:,.0f} - {a2024:,.0f}) / {a2024:,.0f} × 100% "
            f"≈ {rounded}%"
        )
        hits = [
            {
                "id": f"table_calc_{slug}_yoy",
                "doc_id": _PDF.name,
                "page": file_page,
                "text": _evidence_block(row_name, file_page, a2025, a2024, extra),
                "distance": 0.0,
            }
        ]
        answer = (
            f"根据年报表格中{row_name}的两年金额计算，"
            f"同比增长率约为 {rounded}%"
            f"（本结果由程序按两年金额套公式得出，不是抄表内同比列）。"
        )
        return hits, answer

    hits = [
        {
            "id": f"table_calc_{slug}_amount",
            "doc_id": _PDF.name,
            "page": file_page,
            "text": _evidence_block(row_name, file_page, a2025, a2024),
            "distance": 0.0,
        }
    ]
    answer = (
        f"根据年报表格，家用电器行业{row_name} 2025 年金额为 "
        f"{a2025:,.0f} 千元"
        f"（表头单位是千元；同表 2024 年为 {a2024:,.0f} 千元。"
        f"本结果从表中抽出，不是模型估算）。"
    )
    return hits, answer


def materials_table_answer(problem: str) -> tuple[list[dict], str]:
    """兼容旧名。"""
    return cost_table_answer(problem)


def materials_yoy_answer() -> tuple[list[dict], str]:
    """兼容旧调用：原材料同比。"""
    return cost_table_answer("原材料同比增长率是多少")
