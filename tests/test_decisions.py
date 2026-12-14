"""选型台账必须可核查：每行都要有日期和行业来源。

把"记得去查行业做法"从愿望变成登记制——查不出来源，就写不进台账。
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
URL = re.compile(r"https?://\S+")


def _rows() -> list[list[str]]:
    doc = ROOT / "DECISIONS.md"
    assert doc.exists(), "缺少 DECISIONS.md（选型台账）"
    rows = []
    in_table = False
    for line in doc.read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("|"):
            if in_table:
                break
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not in_table:
            in_table = cells == ["日期", "纠结什么", "采用了", "行业来源", "为什么不选别的"]
            continue
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        rows.append(cells)
    return rows


def test_decisions_have_date_and_source() -> None:
    rows = _rows()
    assert rows, "台账里一条决策都没有"
    problems = []
    for cells in rows:
        try:
            valid_date = bool(DATE.fullmatch(cells[0])) and date.fromisoformat(cells[0]).isoformat() == cells[0]
        except ValueError:
            valid_date = False
        if not valid_date:
            problems.append(f"{cells[0]} → 无效的 ISO 日期")
        if len(cells) != 5:
            problems.append(f"{cells[0]} → 列数不足（日期/纠结/采用/来源/理由）")
            continue
        if not URL.search(cells[3]):
            problems.append(f"{cells[0]} 的「{cells[1]}」没有来源链接")
        if len(cells[2]) < 4:
            problems.append(f"{cells[0]} 的「{cells[1]}」没写采用了什么")
    assert not problems, "台账不合规：\n" + "\n".join(problems)