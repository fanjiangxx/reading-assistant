"""选型台账必须可核查：每行都要有日期和行业来源。

把"记得去查行业做法"从愿望变成登记制——查不出来源，就写不进台账。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
URL = re.compile(r"https?://\S+")


def _rows() -> list[list[str]]:
    doc = ROOT / "DECISIONS.md"
    assert doc.exists(), "缺少 DECISIONS.md（选型台账）"
    rows = []
    for line in doc.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells or not DATE.match(cells[0]):
            continue  # 表头与分隔行
        rows.append(cells)
    return rows


def test_decisions_have_date_and_source() -> None:
    rows = _rows()
    assert rows, "台账里一条决策都没有"
    problems = []
    for cells in rows:
        if len(cells) < 5:
            problems.append(f"{cells[0]} → 列数不足（日期/纠结/采用/来源/理由）")
            continue
        if not URL.search(cells[3]):
            problems.append(f"{cells[0]} 的「{cells[1]}」没有来源链接")
        if len(cells[2]) < 4:
            problems.append(f"{cells[0]} 的「{cells[1]}」没写采用了什么")
    assert not problems, "台账不合规：\n" + "\n".join(problems)