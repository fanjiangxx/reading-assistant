"""切片 4 命令行验收：打印指定成本行同比是否对齐金标。

默认验原材料；也可指定行名：
  .\\.venv\\Scripts\\python.exe table_yoy_demo.py
  .\\.venv\\Scripts\\python.exe table_yoy_demo.py 人工工资
"""

from __future__ import annotations

import sys

from table_calc import find_cost_row, gold_yoy_for, supported_cost_rows, yoy_percent


def main() -> None:
    row_name = sys.argv[1] if len(sys.argv) > 1 else "原材料"
    allowed = supported_cost_rows()
    if row_name not in allowed:
        raise SystemExit(f"不支持的行名: {row_name}；可选: {', '.join(allowed)}")

    gold = gold_yoy_for(row_name)
    file_page, a2025, a2024 = find_cost_row(row_name)
    computed = yoy_percent(a2025, a2024)
    rounded = round(computed, 2)
    ok = rounded == gold

    print(f"行名: {row_name}")
    print(f"文件页码（pymupdf）: {file_page}")
    print(f"{row_name} 2025 金额: {a2025:,.0f}")
    print(f"{row_name} 2024 金额: {a2024:,.0f}")
    print(f"程序计算同比: {computed:.4f}%  → 四舍五入两位: {rounded}%")
    print(f"金标（验收）: {gold}%")
    print(f"是否对齐金标: {'是' if ok else '否'}")


if __name__ == "__main__":
    main()
