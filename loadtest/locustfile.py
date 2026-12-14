"""P3 压测：只打「浏览/鉴权/会话列表」读路径，不把外部 LLM 算进 QPS。

为什么这样分：
- `/ask`、`/tutor` 的耗时主要在大模型 API，不在本服务；混进来会把
  "等 DeepSeek" 误报成 "FastAPI 慢"。LLM 路径单独用 1 个用户做冒烟。
- 这里选的都是页面打开时真会发的请求：登录态校验、书库、会话列表。
- `wait_time = constant(0)`：不模拟人类思考，测的是服务上限；报告里要写明。

用法见 loadtest/LOADTEST.md。
"""

from __future__ import annotations

import os

from locust import HttpUser, constant, events, task
from locust.exception import StopUser


class BrowseUser(HttpUser):
    """一个已登录的读书页用户：只读，不产生业务写入。"""

    wait_time = constant(0)

    def on_start(self) -> None:
        self.username = os.getenv("FINRAG_LOAD_USER", "demo")
        self.password = os.getenv("FINRAG_LOAD_PASSWORD", "demo123")
        # 用书名筛会话列表；默认用一本小书，避免把大 PDF 的会话查询差异带进来。
        self.doc_id = os.getenv("FINRAG_LOAD_DOC", "sample_note.md")
        with self.client.post(
            "/auth/login",
            json={"username": self.username, "password": self.password},
            name="/auth/login",
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"login failed: HTTP {resp.status_code} {resp.text[:200]}")
                raise StopUser()
            resp.success()

    @task(5)
    def library(self) -> None:
        """侧栏书库：DB 元数据 + 切块计数；P3 的主要观察点。"""
        with self.client.get("/library", name="/library", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            if not resp.json().get("ok"):
                resp.failure("library ok=false")
                return
            resp.success()

    @task(3)
    def me(self) -> None:
        """每次刷新页面先校验登录态；JWT 解码 + 查 users 表。"""
        with self.client.get("/auth/me", name="/auth/me", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            resp.success()

    @task(2)
    def sessions(self) -> None:
        """换书/刷新时拉本书会话列表；走 MySQL。"""
        path = f"/sessions?doc_id={self.doc_id}"
        with self.client.get(path, name="/sessions", catch_response=True) as resp:
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            if not resp.json().get("ok"):
                resp.failure("sessions ok=false")
                return
            resp.success()


@events.quitting.add_listener
def _gate(environment, **_kwargs) -> None:
    """CI 门槛：失败率 >1% 或聚合 P95 > 阈值就返回非零。

    默认 800ms 是「本地 Docker 读路径」的门槛；换机器/换并发数时用
    `FINRAG_LOAD_P95_MS` 覆盖，别把别的机器的数字硬套过来。
    """
    try:
        limit_ms = max(50, int(os.getenv("FINRAG_LOAD_P95_MS", "800") or "800"))
    except ValueError:
        limit_ms = 800
    total = environment.stats.total
    p95 = total.get_response_time_percentile(0.95)
    if total.fail_ratio > 0.01:
        environment.process_exit_code = 1
    elif p95 > limit_ms:
        environment.process_exit_code = 1