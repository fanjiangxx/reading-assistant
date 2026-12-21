# DECISIONS — 选型台账

一遇到"该用哪种做法"的纠结，就先查行业当前主流做法，再决定；结论写在这里。
**每行必须有来源链接和日期**，否则 `tests/test_decisions.py` 红。

两类排除了"查了也白查"的写法：
- 预览版 / 实验性 flag 不进主路径（AGENTS.md §4）。
- 只写"我觉得"、没有来源的，登记不上。

| 日期 | 纠结什么 | 采用了 | 行业来源 | 为什么不选别的 |
|---|---|---|---|---|
| 2026-12-20 | 如何让多篇摘记可重试、可恢复，并能用 Markdown 导出 | 沿用每个账号独立的 Markdown 目录。提交时校验基础版本、操作编号和内容，保留上一版再同目录替换。批量操作逐项确认，草稿留在当前浏览器标签页 | [条件写入](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/If-Match) · [文件替换](https://docs.python.org/3/library/os.html#os.replace) · [标签页存储](https://developer.mozilla.org/en-US/docs/Web/API/Window/sessionStorage) · [Obsidian 属性](https://help.obsidian.md/properties) | 版本约束通过请求体传递。单机锁保护应用内并发，回收站保留正文。单篇成功立即可读，部分失败可单独重试。跨设备草稿与多机并发不在此保证内 |
| 2026-12-20 | 表格显示、原文定位和回答摘记如何共用同一份资料 | 保留正文原有坐标。先从 Word 或有框线的 PDF 读取行列，唯一对齐后按字符区间生成 HTML 表格。选文和指定回答在独立草稿中确认 | [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/page.html#Page.find_tables) · [Word 合并单元格](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.verticalmerge?view=openxml-3.0.1) · [W3C 表格](https://www.w3.org/WAI/tutorials/tables/irregular/) · [Range](https://developer.mozilla.org/en-US/docs/Web/API/Range/getBoundingClientRect) · [dialog](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog) | 直接用检索文本替换正文会重复表格、移动引文。坐标不确定时保留原文，摘记前校验选中的书和回答，避免切换会话后写错 |
| 2026-12-20 | 思考偏好与多轮查阅如何共存 | 按服务地址和模型选择参数，每次发送固定偏好。百炼用 enable_thinking，DeepSeek 直连用 thinking.type。工具回合内传回必要字段，思考增量与工具进度、答案分流 | [百炼](https://help.aliyun.com/zh/model-studio/deep-thinking/) · [DeepSeek](https://api-docs.deepseek.com/guides/thinking_mode) · [ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai) | 兼容接口对扩展字段的处理有差异。仅展示应用默认连接明确支持的公开增量，历史只重放已确认的查阅动作，避免将临时内容混入答案与笔记 |
| 2026-12-20 | 输入框中的查证模式和资料选择 | 按钮独立维护按下状态，候选由输入框持有焦点，提交前核对会话和资料范围 | [W3C Button](https://www.w3.org/WAI/ARIA/apg/patterns/button/) · [W3C Combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/) · [MDN isComposing](https://developer.mozilla.org/en-US/docs/Web/API/KeyboardEvent/isComposing) | 区分输入法确认、候选确认与真正发送，减少误操作和不必要的模型调用 |
| 2026-12-20 | 多行输入的行内书名 | 原生文本框保留编辑和选区，按书名与偏移绘制高亮。替换优先使用浏览器撤销栈，回退到 setRangeText | [MDN execCommand](https://developer.mozilla.org/en-US/docs/Web/API/Document/execCommand) · [MDN setRangeText](https://developer.mozilla.org/en-US/docs/Web/API/HTMLTextAreaElement/setRangeText) | execCommand 已弃用，仅用于支持原生撤销的浏览器。回退路径保证能编辑，不保证不同内核的撤销栈一致。纯文本不自动扩大资料范围 |
| 2026-12-20 | 多书查询有书缺席时如何补充 | 深入查证在用户选定范围内补查缺失的书，至多两次单书查找，保持原片段预算 | [LangChain 检索架构](https://docs.langchain.com/oss/python/langchain/retrieval) | 候选覆盖与实际支持分别记录。条数限制与补查上限是本项目的取舍，防止扩大上下文开销 |
| 2026-12-20 | 来源列表能否证明每句结论 | 共同校验会话、文本版本、文档、页与片段。单列来源仅用于导航，明确的句内关联另行保存 | [文档引用定位](https://docs.anthropic.com/en/docs/build-with-claude/citations) · [W3C 窄屏重排](https://www.w3.org/WAI/WCAG22/Understanding/reflow.html) | 给文末书目强行配句会制造虚假归属，错误页码仅显示未核实状态 |
| 2026-12-20 | 如何证明空卷可恢复 | 用隔离的合成库完整停写并冷备六个卷，校验后恢复到同版本新卷，复查登录、页面、检索、历史和回退 | [Docker 卷备份与恢复](https://docs.docker.com/engine/storage/volumes/#back-up-restore-or-migrate-data-volumes) · [MySQL 8.4 冷备](https://dev.mysql.com/doc/refman/8.4/en/innodb-backup.html) · [Compose 内部网络](https://docs.docker.com/reference/compose-file/networks/#internal) | 只导出数据库会漏掉原件、向量索引和笔记。物理备份只按同版本演练，个人资料需另行安排安全存放 |
| 2026-12-20 | 本机重启后如何确认入口 | 启动 Docker Desktop，固定知页项目并等待健康，再核配置、实际映射和 Windows 监听。缺失时只重建一次 api | [Desktop 启动](https://docs.docker.com/reference/cli/docker/desktop/start/) · [Compose 启动与重建](https://docs.docker.com/reference/cli/docker/compose/up/) · [端口映射](https://docs.docker.com/reference/cli/docker/compose/port/) | 容器健康时宿主端口仍可能缺失。端口监听只证明入口存在，登录与资料读取需要单独验收 |
| 2026-12-20 | 个人书库如何修改登录信息 | 固定读者编号，复核当前密码，沿用 Argon2，原子更新登录信息和版本，后续请求复核版本 | [OWASP 认证指南](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html#change-password-feature) · [FastAPI 密码存储](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/) | 依赖可变登录名会让原书失去访问权限。仅删除本机 Cookie 无法撤销其他设备的旧登录。共享目录尚未支持多读者，限定单人使用 |
| 2026-12-20 | 模型连接失败怎样提示 | 按传输异常和 HTTP 状态分类，响应只返回固定提示，记录分类，不透传供应商原文 | [OpenAI Python 异常与重试](https://github.com/openai/openai-python#handling-errors) · [HTTPX 异常](https://www.python-httpx.org/exceptions/) | 把认证失败当断网会重复请求。429 不能单独证明欠费，模型错误和应用登录失效也要分开 |
| 2026-12-20 | 深入查证与外部工具如何演进 | 复用 create_agent 和已有 MCP 只读工具。出现跨进程续跑需求再试持久化流程 | [Agents](https://docs.langchain.com/oss/python/langchain/agents) · [持久化](https://docs.langchain.com/oss/python/langgraph/durable-execution) · [MCP](https://modelcontextprotocol.io/docs/learn/architecture) | 会话回放和执行恢复的保证不同，先验证中断时写入能否去重 |
| 2026-12-20 | 是否扩展关系检索与长任务 | 先量化跨段检索缺口和长期任务需求，保留独立对照实验 | [GraphRAG](https://microsoft.github.io/graphrag/index/overview/) · [Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview) | 暂无质量收益足以抵消额外索引、调用与维护成本的证据 |
| 2026-12-16 | 如何在本机验收独立书库并保留原站 | 新 Compose 项目，初始化身份后等数据库与书库就绪再启动 API，独立卷保存书和笔记 | [服务启动顺序](https://docs.docker.com/compose/how-tos/startup-order/) · [卷](https://docs.docker.com/reference/compose-file/volumes/) | 原站有在用数据，复用它会混淆版本和恢复范围。单个 HTTP 健康响应也无法覆盖导入流程。 |
| 2026-12-11 | EPUB 正文顺序该以哪份元数据为准 | 按 `spine`（权威阅读顺序），`manifest` 只是文件清单 | <https://www.w3.org/TR/epub-33/#sec-spine-elem> | 文件名/目录（nav/NCX）都可能缺、可能无序、可能只覆盖部分章节 |
| 2026-12-11 | Agent 工具循环怎么设上限 | `ModelCallLimitMiddleware` / `ToolCallLimitMiddleware`，配 `exit_behavior` | <https://docs.langchain.com/oss/python/langchain/middleware/built-in#tool-call-limit> | 提示词劝模型少调（第 4 档，可被忽略）；直接调小 `recursion_limit`（到顶抛异常，用户看到报错） |
| 2026-12-11 | `create_agent` 默认能跑多少步 | 默认 9,999 步，等于没有上限，生产必须显式设 | <https://docs.langchain.com/oss/python/langchain/agents#fault-tolerance> | 依赖默认值 = 把成本交给意外 |
| 2026-12-11 | 多轮循环该用哪种"预算原语" | 迭代次数为主 + token/墙钟为副；默认取历史轮数的 **P75** | <https://github.com/agentpatterns-ai/website/blob/main/loop-engineering/loop-budgeting.md> | 只数步数不看时间会拖；只看时间又管不住成本 |
| 2026-12-11 | 固定轮数上限会不会掉质量 | 会掉一点但很小：SWE-bench 实测降本 **>68%**、解决率 **+3.17%**；P75 是稳健取值 | <https://dlnext.acm.org/doi/10.1145/3744916.3773250> | 无上限 = 把成本交给意外；上限过低会砍掉正常长尾 |
| 2026-12-11 | 用什么在外部兜住跑飞的 Agent | Worker 之外加**外部 Watchdog**（进程外看门狗），而不是只在模型里加提示 | <https://github.com/deepseek-ai/dsh-superagent-prototype> | 自己监督自己最不可靠；模型内的中间件拦不住进程级卡死 |
| 2026-12-14 | 知页如何让读者质疑回答 | 设计采用同屏选段，保留阅读位置，允许带多份来源追问 | [NotebookLM 来源与练习](https://blog.google/innovation-and-ai/models-and-research/google-labs/notebooklm-app-quizzes-flashcards/) | 只跳到单页会打断跨书比较，选段范围交给读者决定 |
| 2026-12-14 | 引文关系说明什么 | 分开记录候选、实际提供和引用，逐字定位后另核语义支持 | [Wallat 等的引文忠实性研究](https://arxiv.org/abs/2412.18004) | 引用正确也无法证明模型生成时依赖了这段话 |
| 2026-12-14 | 读后如何练习 | 自愿闭卷解释一题，核对原句、纠错再试，隔日再提取 | [Roediger 与 Karpicke 的篇章回忆实验](https://pubmed.ncbi.nlm.nih.gov/16507066/) | 当场重读熟悉不代表延迟保持，具体间隔和迁移效果待测 |
| 2026-12-14 | 阅读设置放在哪里 | 在书内调整主题与间距，优先使用系统字体 | [Apple Books 阅读设置](https://support.apple.com/guide/iphone/read-books-iphc1af7c57/ios) | 减少离开正文的次数，避免首屏加载大字库 |
| 2026-12-20 | 网页和助手如何认领笔记 | 由服务端将已登录账号编号传到笔记工具，按编号分目录，列表与详情只读普通文件。仅个人站的原拥有者沿用旧目录 | [Python 路径与文件类型](https://docs.python.org/3.13/library/pathlib.html#pathlib.Path.stat) | 登录名可改，工具参数由模型生成。旧文件无账号字段，通用站不自动分配 |
| 2026-12-20 | 旧资料由谁继承 | 只让已核定的个人站原账号继承原目录和旧式会话。通用站用登录编号分开同名书，按读者限制目录、原件和检索，向用户返回原书名 | [MySQL 字符串比较](https://dev.mysql.com/doc/refman/8.4/en/string-comparison-functions.html) | 不根据登录名或同名书推断旧数据归属。注册与独立配额另行评估 |
| 2026-12-20 | 外部工具可以读哪些资料 | stdio 工具按本机明确指定的公开文件名单独检索，默认空集。预加载本地依赖后再启动标准输入输出 | [MCP 授权规范](https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization) | 工具没有网页读者身份，不能复用网页上传目录或私有检索缓存。公开文件检索失去混合召回，需要按任务评估 |
| 2026-12-20 | 笔记编辑后如何定位来源 | 连同 Markdown 保存逐处标签位置、文档、版本、页与片段标识。重新打开时核对片段摘要，匹配后按同版取页 | [W3C 文本选择器](https://www.w3.org/TR/annotation-model/#text-quote-selector) | 书名与页码不能唯一定位片段。位置随编辑变化，无法确认的标签仅保留文字 |
| 2026-12-20 | 批量整理多个回答 | 在原会话中选择，仅在预览时调整输出顺序，按会话保存草稿 | [上下文操作模式](https://developer.android.com/develop/ui/views/components/menus) | 勾选后移动列表会使用户丢失定位，长对话更难区分同题回答 |
| 2026-12-20 | 笔记与原文之间的返回路径 | 浏览器记录页面内令牌，原书和用户状态留在内存，返回时核对账号及出处 | [浏览器会话历史](https://developer.mozilla.org/en-US/docs/Web/API/History_API/Working_with_the_History_API) | 直接监听鼠标按键无法覆盖浏览器前进后退和键盘。正文不应写入地址或历史数据 |
| 2026-12-20 | 书和笔记共用阅读区 | 标签表示已打开的资料，分割树记录方向、比例和资料标识。预览与落点复用同一组尺寸计算，空间不足时保留布局并只显示活动页 | [Obsidian 标签分组](https://help.obsidian.md/tabs) · [WAI 分隔条](https://www.w3.org/WAI/ARIA/apg/patterns/windowsplitter/) | 阅读焦点和问答书独立。合并布局只改变显示，另行指定问答书才能更换默认范围 |
| 2026-12-20 | 并读时的出处与原件 | 以书籍标识和版本区分页码。先核对引用片段，读者选择跳转后再定位。关闭时中止请求并释放页图，异步返回时复核阅读目标 | [中止请求](https://developer.mozilla.org/en-US/docs/Web/API/AbortController/abort) · [释放对象 URL](https://developer.mozilla.org/en-US/docs/Web/API/URL/revokeObjectURL_static) | 问答范围不随阅读焦点变化。同名书换版时旧页码和旧定位不可复用 |
| 2026-12-21 | 选文与回答可追溯 | 问题保存当次选文、书名、版本与字符起点。服务端核对原段，回看时重新核实版本，连续跳转以最后一次点击为准 | [文本引用与位置](https://www.w3.org/TR/annotation-model/#text-quote-selector) | 历史记录缺少选文时不反推原句。依据有明确生效日时区分时间变更与同日冲突 |
| 2026-12-21 | 笔记与原件就地查看 | 复用带版本检查的笔记编辑器。换页时先解码新图再替换，连续模式只维护附近页图 | [右键菜单](https://developer.mozilla.org/en-US/docs/Web/API/Element/contextmenu_event) · [图像解码](https://developer.mozilla.org/en-US/docs/Web/API/HTMLImageElement/decode) | 仅在笔记条目接管右键。原件切换不改变问答范围，版本失效时移除旧图 |
