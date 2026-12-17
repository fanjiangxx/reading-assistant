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
_YEAR = r"(?:19|20)\d{2}"
_CURRENCY = r"(?:人民币\s*)?(?:百|千|万|百万|亿)?元"
_UNIT = re.compile(rf"(?:金额\s*)?单位\s*[:：]\s*({_CURRENCY})")
_MONEY = re.compile(_CURRENCY)
_AMOUNT_COLUMN = re.compile(rf"(?P<year>{_YEAR})年金额(?:（{_CURRENCY}）|\({_CURRENCY}\))?")
_QUERY = re.compile(
    rf"(?:(?P<year>{_YEAR})年)?(?P<row>{'|'.join(map(re.escape, _SUPPORTED_ROWS))})的?"
    r"(?:(?P<amount>成本(?:金额)?|金额)(?:(?:是|为)?多少)?"
    r"|(?:成本)?同比(?:增长率(?:(?:是|为)?多少)?|增长多少))[?？]?"
)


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
    matches = [name for name in _SUPPORTED_ROWS if name in problem]
    return matches[0] if len(matches) == 1 else None


def _extract_amounts(rows, row_name, unit):
    headers, *items = rows
    if not headers or headers[0] not in {"项目", "类别", "成本项目"}:
        return {}
    years = []
    for cell in headers[1:]:
        heading = "".join(cell.split())
        match = _AMOUNT_COLUMN.fullmatch(heading)
        if not match or any(currency != unit for currency in _MONEY.findall(heading)):
            return {}
        year = int(match["year"])
        if year in years:
            return {}
        years.append(year)

    amounts = {}
    for row in items:
        if len(row) != len(headers) or row[0] not in _SUPPORTED_ROWS:
            return {}
        values = [parse_amount(cell) for cell in row[1:]]
        if None in values:
            return {}
        if row[0] == row_name:
            amounts = dict(zip(years, values, strict=True))
    return amounts


def find_cost_row(row_name: str, pdf_path: Path) -> CostRow:
    found = None
    with pymupdf.open(pdf_path) as document:
        for page_number, page in enumerate(document, 1):
            for table in page.find_tables().tables:
                rows = [[str(cell or "").strip() for cell in row] for row in table.extract()]
                for row in rows:
                    if row_name not in row:
                        continue
                    if found is not None or row.count(row_name) != 1:
                        raise ValueError("成本行不唯一")
                    left, top, right, _ = table.bbox
                    caption = page.get_text(clip=pymupdf.Rect(left, max(0, top - 50), right, top))
                    declaration = _UNIT.fullmatch(caption.strip())
                    amounts = _extract_amounts(rows, row_name, declaration[1]) if declaration else {}
                    if not amounts:
                        raise ValueError("无法确认成本行的金额、年份与单位")
                    found = CostRow(page_number, declaration[1], amounts)
    if found is None:
        raise ValueError("未找到成本行")
    return found


def _cost_query(problem: str, doc_id: str | None):
    text = (problem or "").strip()
    if doc_id and text.endswith(" " + doc_id):
        text = text.removesuffix(doc_id)
    return _QUERY.fullmatch("".join(text.split()))


def is_cost_table_question(problem: str, doc_id: str | None = None) -> bool:
    if not _cost_query(problem, doc_id):
        return False
    path = resolve_doc_path(doc_id)
    return path is not None and path.suffix.lower() == ".pdf"


def cost_table_answer(problem: str, doc_id: str) -> tuple[list[dict], str]:
    query = _cost_query(problem, doc_id)
    path = resolve_doc_path(doc_id)
    if query is None or path is None:
        raise ValueError("无法定位成本表")
    row_name = query["row"]
    requested = int(query["year"]) if query["year"] else None
    row = find_cost_row(row_name, path)
    years = sorted(row.amounts, reverse=True)
    if requested is not None and requested not in row.amounts:
        raise ValueError("成本表缺少指定年份")
    current = requested or years[0]
    values = "；".join(f"{year}年：{Decimal(str(row.amounts[year])).normalize():,f} {row.unit}" for year in years)
    evidence = f"{row_name}（文件页码 {row.page}）\n{values}"
    kind = "amount"
    if not query["amount"]:
        previous = current - 1
        if previous not in row.amounts or (not requested and len(years) != 2):
            raise ValueError("成本表缺少连续两年金额")
        computed = yoy_percent(row.amounts[current], row.amounts[previous])
        answer = f"{row_name}同比增长率约为 {computed:.2f}%（{values}）。"
        kind = "yoy"
    else:
        amount_values = "；".join(
            f"{year}年：{Decimal(str(row.amounts[year])).normalize():,f} {row.unit}"
            for year in ([requested] if requested else years)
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
