# Reading Assistant（读书助手）

面向本地文档的检索增强问答（RAG）演示项目：将 PDF / TXT / Markdown / EPUB 切块并写入向量库，提问时先检索相关段落再生成回答。Web 端支持流式输出、三栏阅读区，并在侧栏展示命中原文（含页码）；部分表格类问题走程序抽数与计算，而不是依赖模型心算。

当前示例语料为美的集团年报（PDF 需自备），并附带 TXT / MD 样例。也可在网页直接导入小说等书籍。固定评测集基线结果为 **18/34**（见 `eval/runs/`）。

## Features

- 多格式入库：`data/`（含 `data/uploads/`）下 PDF / TXT / MD / EPUB 共用同一套切块合同（`id` / `doc_id` / `page` / `text`）；EPUB 的 `page` 为章节序号
- 网页导入：顶栏「导入书籍」→ `POST /upload`，文件落到 `data/uploads/` 后重建向量库与 BM25；**本版不支持 MOBI/AZW3**（行程后续）
- 多源检索：稠密向量（Chroma）+ 稀疏 BM25；默认 **RRF** 融合（`FINRAG_RETRIEVE_MODE=rrf|vector|bm25`）
- Web 演示：FastAPI + SSE（`sources` → `token` → `done`）；中栏/右栏同款全书连续正文（`GET /book/text`），点命中经 `GET /book/locate` 只滚动右侧高亮；无命中统一拒答
- Tutor Agent（可选）：勾选「Tutor 模式」走 `GET /tutor`（Agentic RAG：`langchain.agents.create_agent` + `search_book` / `open_passage` / `save_note` / `list_notes` / `quiz_or_feynman`）；可用 `FINRAG_TUTOR_MODEL` 指定支持 tool-calling 的模型
- 费曼/小测（P5）：勾选「费曼/小测」自动开 Tutor，并带 `mode=feynman|quiz`；Agent 先调 `quiz_or_feynman` 拿书内要点再请你讲解或出简答题，批改带出处
- 主动笔记：`data/notes/*.md`（Obsidian 友好）；`GET/POST /notes`；网页「存成笔记」与侧栏列表；Tutor 也可落盘（工具写长期记忆；本版不用空挂 DB）
- 评测：`eval/run_baseline.py`（问答）；`eval/run_retrieval_ablation.py`（vector/bm25/rrf 金标页召回对比）
- 表格窄路径：对成本构成表若干行（原材料 / 人工工资 / 折旧 / 能源）的同比或金额问法，从 PDF 抽数后计算或直接回报

## Stack

Python 3.13+ · FastAPI · LangChain · Chroma · PyMuPDF · OpenAI-compatible LLM API（默认 DeepSeek）

## Requirements

- Python `>=3.13`（本机 venv 路径）或 **Docker Desktop**（Compose 路径）
- LLM API Key（DeepSeek 或兼容 OpenAI Chat Completions 的服务）
- 可选：将年报 PDF 放到 `data/2025年美的财务报告.pdf`（该路径已加入 `.gitignore`）

## Setup

```powershell
git clone https://github.com/fanjiangxx/reading-assistant.git
cd reading-assistant
```

推荐使用 [uv](https://github.com/astral-sh/uv)：

```powershell
uv sync
```

或使用 venv + pip：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

## Configuration

复制 `env.example` 为 `.env` 并填写密钥（`.env` 不会进入 Git）：

```text
DEEPSEEK_API_KEY=your_key
DEEPSEEK_BASE_URL=https://api.deepseek.com
FINRAG_MODEL=deepseek-flash
```

常用可选变量：

```text
FINRAG_MAX_DISTANCE=12
FINRAG_EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
HF_ENDPOINT=https://hf-mirror.com
FINRAG_REBUILD_INDEX=1
FINRAG_RETRIEVE_MODE=rrf
FINRAG_RRF_K=60
```

更换切块规则、embedding 模型，或怀疑索引过期时：设置 `FINRAG_REBUILD_INDEX=1` 后重新提问 / 跑评测，或删除项目下的 `chroma_db/` 后重建。

## Usage

### Web（本机）

```powershell
python main.py
```

打开 <http://127.0.0.1:8001/> 。首次提问会加载本地 embedding 模型并可能写入 `chroma_db/`。

顶栏可「导入书籍」（PDF / TXT / MD / EPUB）。上传成功后索引会重建，可立刻就新书提问。大文件在 `data/uploads/`（已 gitignore）。若选 MOBI/AZW3，页面会明确提示本版暂不支持。

同一浏览器会话支持追问（左侧保留多轮；服务端按 `session_id` 记最近约 3 轮）。点「新会话」清空上下文。进程重启后内存会话会丢，属预期。

### Docker Compose（推荐演示「能一键起」）

先装 [Docker Desktop](https://www.docker.com/products/docker-desktop/)，保证 `.env` 已填密钥，`data/` 里有年报 PDF（或至少有样例 TXT/MD）。

```powershell
docker compose up --build
```

浏览器打开 <http://127.0.0.1:8001/> ，问一题；右侧应出现原文页码。  
`chroma_db` 与 HuggingFace 模型缓存在 named volume 里，重建容器不丢索引/缓存。停服务：`Ctrl+C` 或另开终端 `docker compose down`。

首次构建会装 PyTorch / sentence-transformers，体积与耗时都偏大，属本地 embedding 演示的代价。

### CLI

```powershell
python cli_demo.py
```

### Evaluation

```powershell
python eval/run_baseline.py
python eval/run_baseline.py --types numeric
python eval/run_retrieval_ablation.py
```

问答报告：`eval/runs/<timestamp>.jsonl`。检索消融：`eval/runs/retrieval_ablation_*.json`。  
Failure analysis from eval/demos: [`eval/badcases.md`](eval/badcases.md).

### Table path smoke test

对点名上述成本行、且含「同比 / 增长」或「成本 / 金额 / 多少」的问句，`pipeline` 会走 `table_calc`：同比题用两年金额计算增长率；金额题返回表内 2025 年数值（单位：千元）。该路由为演示范围，不是通用表格引擎。

```powershell
python table_yoy_demo.py
python table_yoy_demo.py 人工工资
```

### Sample documents

`data/sample_note.txt` 与 `data/sample_note.md` 用于验证多格式管线。修改 `data/` 内文件后请重建索引。

## Project layout

| Path | Role |
|------|------|
| `ingest_pdf.py` | PDF / TXT / MD 切块 |
| `store.py` / `vector_store.py` | 切块加载与 Chroma 索引 |
| `retrieve.py` / `generate.py` / `gateway.py` | 检索、生成、LLM 网关 |
| `table_calc.py` | 表格抽取与同比计算 |
| `pipeline.py` | 问答编排（含表格路由） |
| `main.py` / `static/` | Web 入口与前端 |
| `eval/` | 题集、runner、历史跑次 |
| `Dockerfile` / `docker-compose.yml` | 最小容器启动（单 api 服务） |

## Limitations

当前版本不包含：文档上传 UI、重排序、通用表格解析、账号体系、业务数据库、以及生产级多副本/鉴权部署。混合检索（向量 + BM25 + RRF）已包含；Compose 仅为单机演示，不是云上生产方案。

## License

暂未指定开源许可证；默认保留所有权利。如需开源分发，可再补充 LICENSE。
