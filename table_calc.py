"""从当前文档的成本表中提取金额并计算同比。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pymupdf

_ROOT = Path(__file__).resolve().parent
_DATA_DIRS = (_ROOT / "data", _ROOT / "data" / "uploads")
_SUPPORTED_ROWS = {"原材料": "materials", "人工工资": "labor", "折旧": "depr", "能源": "energy"}
_YOY_MARKERS = ("同比", "增长")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_UNIT = re.compile(r"(?:金额\s*)?单位\s*[:：]\s*((?:人民币\s*)?(?:百|千|万|百万|亿)?元)")
_RATIO = re.compile(r"占比|比重|比例|增减|同比|增长|[%％]")


@dataclass(frozen=True)
class CostRow:
    page: int
    unit: str
    amounts: dict[int, float]


def resolve_doc_path(doc_id: str | None) -> Path | None:
    name = (doc_id or "").strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or ":" in name:
        return None
    for base in _DATA_DIRS:
        root = base.absolute()
        candidate = (root / name).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    return None


def yoy_percent(current: float, previous: float) -> float:
    if previous == 0:
        raise ValueError("去年金额为 0，无法算同比")
    return (current - previous) / previous * 100


def parse_amount(cell: str | None) -> float | None:
    try:
        value = float((cell or "").strip().replace(",", "").replace(" ", ""))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def detect_cost_row(problem: str | None) -> str | None:
    problem = (problem or "").strip()
    return next((name for name in _SUPPORTED_ROWS if name in problem), None)


def _extract_amounts(headers, row):
    amounts = {}
    for index, value in enumerate(row):
        labels = " ".join(header[index] for header in headers if index < len(header))
        years = set(_YEAR.findall(labels))
        if len(years) != 1 or _RATIO.search(labels):
            continue
        year = int(years.pop())
        amount = parse_amount(value)
        if amount is not None:
            if year in amounts:
                return {}
            amounts[year] = amount
    return amounts


def find_cost_row(row_name: str, pdf_path: Path) -> CostRow:
    with pymupdf.open(pdf_path) as document:
        for page_number, page in enumerate(document, 1):
            for table in page.find_tables().tables:
                rows = [[str(cell or "").strip() for cell in row] for row in table.extract()]
                for index, row in enumerate(rows):
                    if row_name not in row:
                        continue
                    headers = rows[:index]
                    amounts = _extract_amounts(headers, row)
                    if not amounts:
                        continue
                    left, top, right, _ = table.bbox
                    caption = page.get_text(clip=pymupdf.Rect(left, max(0, top - 50), right, top))
                    labels = " ".join(" ".join(header) for header in headers)
                    units = set(_UNIT.findall(labels + " " + caption))
                    if len(units) == 1:
                        return CostRow(page_number, units.pop(), amounts)
    raise ValueError(f"无法确认「{row_name}」的金额、年份与单位")


def is_cost_table_question(problem: str, doc_id: str | None = None) -> bool:
    path = resolve_doc_path(doc_id)
    return bool(
        path is not None
        and path.suffix.lower() == ".pdf"
        and detect_cost_row(problem)
        and (any(marker in problem for marker in _YOY_MARKERS) or "成本" in problem or "金额" in problem)
    )


def cost_table_answer(problem: str, doc_id: str) -> tuple[list[dict], str]:
    row_name = detect_cost_row(problem)
    path = resolve_doc_path(doc_id)
    if row_name is None or path is None:
        raise ValueError("无法定位成本表")
    row = find_cost_row(row_name, path)
    years = sorted(row.amounts, reverse=True)
    requested = {int(year) for year in _YEAR.findall(problem)}
    if not requested.issubset(row.amounts):
        raise ValueError("成本表缺少指定年份")
    current = max(requested) if requested else years[0]
    values = "；".join(f"{year}年：{Decimal(str(row.amounts[year])).normalize():,f} {row.unit}" for year in years)
    evidence = f"{row_name}（文件页码 {row.page}）\n{values}"
    kind = "amount"
    if any(marker in problem for marker in _YOY_MARKERS):
        previous = current - 1
        if previous not in row.amounts or requested - {current, previous}:
            raise ValueError("成本表缺少连续两年金额")
        computed = yoy_percent(row.amounts[current], row.amounts[previous])
        answer = f"{row_name}同比增长率约为 {computed:.2f}%（{values}）。"
        kind = "yoy"
    else:
        amount_values = "；".join(
            f"{year}年：{Decimal(str(row.amounts[year])).normalize():,f} {row.unit}"
            for year in (sorted(requested, reverse=True) if requested else years)
        )
        answer = f"根据成本表，{row_name}金额为 {amount_values}。"
    hits = [{
        "id": f"table_calc_{_SUPPORTED_ROWS[row_name]}_{kind}",
        "doc_id": doc_id,
        "page": row.page,
        "text": evidence,
        "distance": 0.0,
    }]
    return hits, answer
