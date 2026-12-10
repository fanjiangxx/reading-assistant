# 演示清债验收（阶段 B）

> 演示前三块验收：Docker Compose、LangSmith、三条演示路径。前置为本机已装 Docker Desktop、自备 LangSmith key。  
> 正式问答分以仓库 README 的数字表为准（当前 **34/34**）；本页只验「能演示」。

勾选约定：本机过关后把 `[ ]` 改成 `[x]`，并在本页记下通过日期。

---

## B1 · Docker Compose 一问

**前置**

- 已装并打开 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（托盘图标在跑）
- 项目根有 `.env`，至少填了 `DEEPSEEK_API_KEY`
- `data/` 里有可读语料（年报 PDF 或样例 TXT/MD）

**步骤（PowerShell）**

```powershell
cd "D:\obsidian\试用\ai应用开发\finrag_min_hand"
docker compose up --build
```

另开浏览器：[http://127.0.0.1:8001/](http://127.0.0.1:8001/)  
侧栏选一本书（或默认全库）→ 问一句有据可查的（例：「美的集团的会计年度起止日期是如何规定的？」）→ 等流式答完。

**过关长什么样**

- 终端无持续报错退出；浏览器能打开页
- 有回答正文；命中栏或答案里能看到页码/出处

**没做好长什么样**

- `docker` 不是命令 / Desktop 没开
- 浏览器 `ERR_CONNECTION_REFUSED`：容器其实没起来。看终端是否反复 `ModuleNotFoundError` / `exited with code 1 (restarting)`——缺依赖时页面永远打不开，需修好 `Dockerfile` 后 `docker compose up --build` 重来
- 8001 连不上也可能是旧 `python main.py` 占端口：先停本机进程
- 一直转圈无答案：看 Compose 日志是否缺 API key、或首次拉 embedding 仍在下模型（可等数分钟）

**本刀不测**

- 容器内「导入书籍」：`docker-compose.yml` 把 `./data` 挂成 **只读**，上传会失败属预期；上传请用本机 `python main.py`

停服务：Compose 终端 `Ctrl+C`，或另开：

```powershell
docker compose down
```

- [x] B1 过关（2026-12-04 用户验收）

---



## B2 · LangSmith 回放一条

**建议用本机进程**（日志比 Compose 好看）：先 `docker compose down`，避免抢 8001。

`.env` **增加（去掉注释、填真 key）**

```text
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=你的key
LANGSMITH_PROJECT=finrag-tutor
```

（非美区账号按 LangSmith 文档再设 `LANGSMITH_ENDPOINT`。）

**步骤**

```powershell
cd "D:\obsidian\试用\ai应用开发\finrag_min_hand"
.\.venv\Scripts\python.exe main.py
```

1. 看启动日志应有类似 `LangSmith tracing on`
2. 浏览器打开 [http://127.0.0.1:8001/version](http://127.0.0.1:8001/version) → JSON 里 `langsmith_tracing` 为 `true`
3. 回首页，侧栏选书 → 勾 **Tutor 模式** → 问一题（例：《精力管理》相关，或年报一问）
4. 打开 [smith.langchain.com](https://smith.langchain.com) → 项目 `finrag-tutor` → 找到根 run 名 `tutor` → 能展开 `search_book` / `open_passage` 等工具步
5. （加分）不勾 Tutor 再问一句 → 应出现根 run 名 `ask`

**过关长什么样**：Smith 里能点开 `tutor` 工具树。  
**没做好**：`/version` 仍是 `false`（没读到 env / 没重启）；Smith 空（key 错、项目名不一致、或账号区域 endpoint 未设）。

关掉 tracing 不影响本地问：设 `LANGSMITH_TRACING=false` 或去掉 key 后重启即可。

- [x] B2 过关（2026-12-04 用户验收）

---



## B3 · 口述三路径（本机网页 + Cursor）

不必 Docker。`python main.py` 已在跑即可。

### B3a · Query Rewrite

1. 侧栏选书（建议年报）
2. 先问完整句（例：「美的集团 2025 年总营业收入是多少？」）
3. 同一会话追问：**那营收呢**
4. 看命中栏顶部是否出现 **检索改写**（应是完整独立问句，不是「上轮原文 + 那营收呢」粘贴）

- [x] B3a 过关（2026-12-04 用户验收）



### B3b · Tutor + 出处跳转

1. 勾 **Tutor 模式**
2. 问「情感精力有哪些方法」（需库里有《精力管理》一类书；没有则换该书里真实主题）
3. 答完后点答案/命中里的出处 → **右侧**全书应滚动并高亮（中间阅读位置不被抢走）

- [x] B3b 过关（2026-12-04 用户验收）



### B3c · Cursor MCP

用**人话**即可，不必手写工具名或要求「返回 page=」。例如：

- 「用 MCP 列出库里所有的书」
- 「《精力管理》里意志精力相关方法，把命中页码告诉我」

过关：能列出书（或检索片段）；工具结果/回答里能看到页码。`sample_note` 样例文件出现在列表里属正常；`data/notes` 笔记不应再被当成书。

（配置见仓库 `README.md`「MCP」节。以前验过可直接复勾。）

- [x] B3c 过关（2026-12-05 用户验收）

---



## 全部勾完

进度页「回补 B」可改成已过；面试口述仍用 [[面试口述-数字与演示]] 的 90 秒结构，现场路径按本页 B3。