"""模拟 CI 的最小依赖环境：把 torch / openai / langsmith 挡掉再跑指定测试。

用法（容器内）：
    python tests/_ci_min_deps_check.py tests/test_generate_prompt.py
"""

import sys

BLOCKED = {"openai", "langsmith", "torch", "sentence_transformers", "chromadb", "pymysql"}


class _Blocker:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError("blocked by _ci_min_deps_check: " + name)
        return None


sys.meta_path.insert(0, _Blocker())

import pytest  # noqa: E402

args = sys.argv[1:] or ["tests"]
raise SystemExit(pytest.main(["-q", *args]))