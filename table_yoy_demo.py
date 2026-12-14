"""从指定 PDF 的成本表读取两年金额并计算同比。"""

import argparse
from pathlib import Path

from table_calc import find_cost_row, yoy_percent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf_path", type=Path)
    parser.add_argument("row", help="成本表中的项目名称")
    args = parser.parse_args()
    try:
        result = find_cost_row(args.row, args.pdf_path)
        current = max(result.amounts)
        previous = current - 1
        change = yoy_percent(result.amounts[current], result.amounts[previous])
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    print(f"文件页码 {result.page}：{args.row}（{result.unit}）")
    for year in (current, previous):
        print(f"{year}年：{result.amounts[year]:,g}")
    print(f"同比增长率：{change:.2f}%")


if __name__ == "__main__":
    main()
