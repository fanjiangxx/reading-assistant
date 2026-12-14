# AGENT_RULES — 规则 ↔ 执行者

本文件只做一件事：**每条规则都必须能指出是谁在执行它**。
`tests/test_doc_contract.py::test_every_rule_has_enforcer` 会解析下面这张表：

- 「执行者」为空、写「无」、或指向不存在的文件/函数 → CI 红。
- 新增一条规则，必须在同一轮里给它一个执行者；给不出，就说明它只是愿望，不该写进来。

`AGENTS.md`（常驻）不重复这些条目，只指向本文件。

## 修复顺序（2026-12-11 定）

1. **改架构**（让错误写不出来）→ 2. **类型 / 自动测试**（写了就红）→ 3. **实证验收**（跑出来才算）→ 4. **文字规则** → 5. **肉眼检查**。

这就是 `/correct` 的 "fix each class at the highest level that works"：能上高层，就绝不停在低层。同一类问题第二次出现时，必须往上一层走，不许原地再打一个补丁。

| 编号 | 规则 | 执行者 | 违反时 |
|---|---|---|---|
| R1 | 产品代码不得出现具体书名、文件名、专有章节词 | `tests/test_no_book_hardcode.py` | CI 红 |
| R2 | 检索范围必须显式；默认只有当前书；全库必须由用户显式发起 | `tests/test_scope.py` | CI 红 |
| R3 | 前端原生模块通过 Node 语法校验。选书、证据定位、登录卡片、遮罩与静态资源引用通过契约测试 | `tests/test_frontend_contract.py` | CI 红 |
| R4 | 检索无果只许用固定拒答句 `无法从书中确认这个问题` | `tests/test_doc_contract.py::test_refusal_sentence_exact` | CI 红 |
| R5 | 用户可见提示里不得出现内部核对词（疑似 / 未采信 / 需并列说明） | `tests/test_generate_prompt.py` | CI 红 |
| R6 | 仓库文本面向用户：不得引用 vault 专属产物（`[[...]]`、面试口述、排障故事、待决清单、简历） | `tests/test_doc_contract.py::test_repo_docs_are_user_facing` | CI 红 |
| R7 | 仓库文本必须是合法 UTF-8 且无乱码（防编辑器/脚本按 GBK 回写） | `tests/test_doc_contract.py::test_no_mojibake` | CI 红 |
| R8 | 宿主机端口必须可覆盖，不许写死 | `tests/test_doc_contract.py::test_host_port_overridable` | CI 红 |
| R9 | 每个 skill 必须有 `name` 与 `description` 的 frontmatter | `tests/test_doc_contract.py::test_skills_have_frontmatter` | CI 红 |
| R10 | 本表自身不得出现空执行者（R1–R9 的元规则） | `tests/test_doc_contract.py::test_every_rule_has_enforcer` | CI 红 |
| R11 | 成本构成表只处理"文档存在 + 是 PDF + 问句点名支持行"，不许当通用表格引擎 | `tests/test_table_calc.py` | CI 红 |
| R12 | EPUB 正文顺序按 `spine`，不按 `manifest`；入库与阅读区必须同源 | `tests/test_epub_order.py` | CI 红 |
| R13 | 遇到"该用哪种做法"的纠结，先查行业主流做法，结论写进 `DECISIONS.md`（含来源与日期） | `tests/test_decisions.py` | CI 红 |
| R14 | Python 必须通过 Ruff 静态检查 | `.github/workflows/tests.yml` | CI 红 |
| R15 | main.py 与 index.html 各不超过 250 行，JS 模块不超过 600 行，其他文件与函数遵守体积基线 | `tests/test_harness_guards.py::test_product_size_budgets` | CI 红 |
| R16 | 产品代码不得新增无行为的空壳透传函数 | `tests/test_harness_guards.py::test_no_empty_product_wrappers` | CI 红 |
| R17 | 受保护 API 显式鉴权，路径、方法、版本响应及缓存契约均须稳定 | `tests/test_api_contract.py` | CI 红 |

## 无法机械化的（留在 AGENTS.md，靠判断）

策略与输出格式类：永不执行 git、三块交付、增量交付、素材清单、排障留档、需求插队三问、技术选型核查、教学口吻。这些没有"跳过会红"的机制，所以只保留最短的一句，不再展开理由。