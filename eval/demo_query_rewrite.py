"""最小自检：两轮问句打印 original / rewritten（需 API key）。

从 finrag_min_hand 目录：
  python eval/demo_query_rewrite.py
  # 关闭改写对照：
  $env:FINRAG_QUERY_REWRITE="0"; python eval/demo_query_rewrite.py
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from project_env import startup_environment

with startup_environment(__name__, override=True):
    from query_rewrite import concat_fallback, rewrite_enabled, rewrite_for_retrieve


def main() -> None:
    prev = "美的集团2025年空调业务的利润是多少？"
    follow = "那营收呢？"
    history = [{"role": "user", "content": prev}]
    concat = concat_fallback(follow, history)
    query, method = rewrite_for_retrieve(follow, history=history)
    enabled = rewrite_enabled()
    print(f"rewrite_enabled={enabled}")
    print(f"original_follow={follow}")
    print(f"prev={prev}")
    print(f"concat_fallback={concat}")
    print(f"retrieve_query={query}")
    print(f"method={method}")
    fallback = {"", "".join(follow.split()), "".join(concat.split())}
    if enabled and method == "rewrite" and "".join(query.split()) not in fallback:
        print("OK: got independent rewrite (not raw concat)")
    elif not enabled and method == "concat" and query == concat:
        print("OK: rewrite off → concat")
    else:
        print("未验证独立改写，请检查开关和实际输出。")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
