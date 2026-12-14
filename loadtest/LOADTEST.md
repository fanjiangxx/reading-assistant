# P3 · Locust 压测（读路径）

> 结论（2026-12-08，本机 Docker Compose）：**30 个并发浏览用户，约 403 req/s，P95 = 150ms，0 失败**。  
> 这是「登录态校验 + 书库 + 会话列表」的读路径，不是 `/ask` 的生成 QPS；LLM 在外部 API，不能混在一起算。

## 为什么只压读路径

页面打开时真正反复发的是：

- `GET /auth/me`：刷新页面先校验登录；
- `GET /library`：侧栏书库；
- `GET /sessions?doc_id=...`：换书/刷新拉会话列表。

`/ask`、`/tutor` 的耗时主要在大模型 API（以及 SSE 等首字），把它算进 QPS 会把「等 DeepSeek」误报成「FastAPI 慢」，所以不放进吞吐测试；需要时单独看首字/总耗时。压测也不写数据：不上传、不删书、不建会话，避免把测试数据留在书库。

## 工具选择

- **Locust 2.48.x**：Python 写场景，支持 headless + CSV，适合本地/CI；比 JMeter 轻，比手写线程池更接近真实用户节奏。官方：[quickstart](https://docs.locust.io/en/stable/quickstart.html) / [headless](https://docs.locust.io/en/stable/running-without-web-ui.html)。
- **DBUtils 3.2 的 `PooledDB`**：成熟的 DB-API 2 连接池，直接配 `pymysql`；不引入 SQLAlchemy 的 ORM/会话层。官方：[DBUtils User's Guide](https://webwareforpython.github.io/DBUtils/main.html)。

## 结果（同机、同镜像、同 30 并发 / 40 秒）

| 版本 | 请求数 | 吞吐 | P95 | 失败 |
|---|---:|---:|---:|---:|
| 基线：每请求新建 MySQL 连接，`/library` 无缓存 | 984 | 24.5 req/s | 1700ms | 0 |
| 只加 `/library` Redis 短缓存（15s） | 1117 | 28.5 req/s | 1400ms | 0 |
| **加 DBUtils 连接池 + 书库缓存（当前）** | **16037** | **403.0 req/s** | **150ms** | **0** |

基线跑法：`-u 30 -r 5 -t 40s`，`wait_time = constant(0)`（不模拟人类思考，测服务上限）。  
结果原始文件：`loadtest/results/baseline_no_cache_30u_stats.csv`、`warm_library_cache_30u_stats.csv`、`p3_final_30u_stats.csv`。

连接池没有把连接数打满：压测后 MySQL `Max_used_connections = 22`、`Threads_connected` 约 11–13（API 与 worker 各一个池，单池上限 `FINRAG_DB_POOL_MAX=20`），没有连接泄漏。

## 怎么复现

先装压测工具（只装本机 `.venv`，不进 API 镜像）：

```powershell
cd D:\obsidian\试用\ai应用开发\finrag_min_hand
uv pip install -r loadtest/requirements.txt
```

确认服务已起、已登录过（Locust 会自己登录）：

```powershell
docker compose up -d
```

一条命令跑 30 并发 / 40 秒：

```powershell
.\loadtest\run.ps1 -Users 30 -SpawnRate 5 -Seconds 40 -Tag my_run
```

等价的手写命令：

```powershell
.\.venv\Scripts\python.exe -m locust `
  -f loadtest/locustfile.py `
  --headless -u 30 -r 5 -t 40s `
  --host http://127.0.0.1:8001 `
  --csv loadtest/results/my_run `
  --only-summary --stop-timeout 10s
```

## 验收看什么

- Locust 汇总行的 `Aggregated`：`req/s` 和 `95%`；
- `loadtest/results/my_run_stats.csv`：每个接口的 P95；
- `loadtest/results/my_run_failures.csv`：应为空；
- `GET /version`：`redis.backend=redis`，`stats.lib_hit` 应随压测增长；
- `GET /library` 响应头：第二次请求 `X-Cache: HIT`，上传/删除后第一次为 `MISS`；
- 压测后 `docker compose ps` 仍是 api/worker/mysql/redis 四件套。

CI 门槛（`locustfile.py` 里）：失败率 >1% 或聚合 P95 > `FINRAG_LOAD_P95_MS`（默认 800ms）时进程返回非零。压测发现 P95 变差时先看 `_stats.csv` 里是哪个接口，不要只看总数。

## 这轮改了什么（为什么数字会跳）

### 1. `/library` 短缓存

`/library` 每次都要查 `documents` 并把全库切块计数一遍。现在结果放 Redis 15 秒（`FINRAG_LIBRARY_TTL`），`doc_store.record/delete` 会主动删 key；上传/删除后不会看到旧书单。命中/未命中可从 `/version` 的 `lib_hit/lib_miss` 和响应头 `X-Cache` 看。

### 2. MySQL 连接池

基线慢的根因不是 SQL，而是**每个请求都 `pymysql.connect()`**：压测实测一次连接+查询约 26ms，30 个用户同时进来，P95 被握手拖到 1.7 秒。改成 `DBUtils.PooledDB` 后连接复用，SQL 还是原来的 SQL；`ping=1` 在借出时检查坏连接，Redis/MySQL 降级路径保留。

## 边界（别把数字吹大）

- **单 API 容器、单 uvicorn 进程**；403 req/s 是这台机器、这个 compose 的上限，不是生产集群承诺。
- 只测读路径；没有测 `/ask`/`/tutor` 的 LLM 吞吐，也没有测 34 题准确率（准确率仍是 **30/34**）。
- `wait_time=0` 是压力上限，不是真实用户节奏；真实用户有阅读/思考间隔，QPS 会低很多。
- 60 并发时总吞吐反而降到约 257 req/s、P95 约 480ms，说明 30–40 并发后开始饱和；登录的 Argon2 校验也占 CPU。要更高并发，下一步是 uvicorn 多 worker / 独立网关，而不是继续调大连接池。
- 压测不覆盖上传/删除的并发写；P1 仍是单 worker。