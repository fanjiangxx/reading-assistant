# DECISIONS — 选型台账

一遇到"该用哪种做法"的纠结，就先查行业当前主流做法，再决定；结论写在这里。
**每行必须有来源链接和日期**，否则 `tests/test_decisions.py` 红。

两类排除了"查了也白查"的写法：
- 预览版 / 实验性 flag 不进主路径（AGENTS.md §4）。
- 只写"我觉得"、没有来源的，登记不上。

| 日期 | 纠结什么 | 采用了 | 行业来源 | 为什么不选别的 |
|---|---|---|---|---|
| 2026-12-11 | EPUB 正文顺序该以哪份元数据为准 | 按 `spine`（权威阅读顺序），`manifest` 只是文件清单 | <https://www.w3.org/TR/epub-33/#sec-spine-elem> | 文件名/目录（nav/NCX）都可能缺、可能无序、可能只覆盖部分章节 |
| 2026-12-11 | Agent 工具循环怎么设上限 | `ModelCallLimitMiddleware` / `ToolCallLimitMiddleware`，配 `exit_behavior` | <https://docs.langchain.com/oss/python/langchain/middleware/built-in#tool-call-limit> | 提示词劝模型少调（第 4 档，可被忽略）；直接调小 `recursion_limit`（到顶抛异常，用户看到报错） |
| 2026-12-11 | `create_agent` 默认能跑多少步 | 默认 9,999 步，等于没有上限，生产必须显式设 | <https://docs.langchain.com/oss/python/langchain/agents#fault-tolerance> | 依赖默认值 = 把成本交给意外 |