"""面向智能体的文档契约：把 AGENTS.md 里能机械化的规则变成测试。

对应 `AGENT_RULES.md` 的 R4、R6–R10。任何一条红，都说明"规则只写在文字里"。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".git",
    ".venv",
    "chroma_db",
    "data",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "runs",
    ".agents",
}

# 仓库是公开产物：不许出现只存在于 vault 的作者视角产物。
VAULT_ONLY = ["[[", "面试口述", "排障故事", "待决清单", "简历", "故事版"]

# 这些文件本身要写出被禁止的词，所以不参与自我扫描。
SELF_EXEMPT = {"AGENT_RULES.md"}

MOJIBAKE_MARKERS = ("\ufffd", "锛", "鐨", "銆", "鈥")


def _repo_text_files(suffix: str) -> list[Path]:
    files = []
    for directory, dirs, names in os.walk(ROOT):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS | {"tests"}]
        files.extend(Path(directory) / name for name in names if name.endswith(suffix))
    return sorted(files)


def test_repo_docs_are_user_facing() -> None:
    """R6：仓库文档不得引用 vault 专属产物。"""
    bad: list[str] = []
    for p in _repo_text_files(".md"):
        if p.name in SELF_EXEMPT:
            continue
        text = p.read_text(encoding="utf-8")
        for token in VAULT_ONLY:
            if token in text:
                bad.append(f"{p.relative_to(ROOT)} → {token}")
    assert not bad, "仓库文档里出现了 vault 专属内容：\n" + "\n".join(bad)


def _checkable_text(path: Path, raw: bytes) -> str:
    text = raw.decode("utf-8")
    # 渲染器用 U+FFFD 替换无效码点。仅认可清单入口中这一处完整的条件表达式。
    if path.parent == ROOT / "static" / "answer" and path.suffix == ".js" and "\ufffd" in text:
        manifest = json.loads((path.parent / "manifest.json").read_text(encoding="utf-8"))
        if path.name == manifest["entry"]:
            assert hashlib.sha256(raw).hexdigest() == manifest["files"][path.name]["sha256"]
            text = re.sub(r'(\w+)>1114111\?"\ufffd":String\.fromCodePoint\(\1\)', "", text, count=1)
    return text


def test_replacement_character_in_user_text_is_still_detected() -> None:
    path = ROOT / "static" / "js" / "example.js"
    sample = '标题\ufffd t>1114111?"\ufffd":String.fromCodePoint(t)'
    assert _checkable_text(path, sample.encode()).count("\ufffd") == 2


def test_no_mojibake() -> None:
    """R7：合法 UTF-8，且没有按 GBK 回写留下的乱码标记。"""
    bad: list[str] = []
    for suffix in (".md", ".py", ".yml", ".html", ".ps1", ".css", ".js"):
        for p in _repo_text_files(suffix):
            raw = p.read_bytes()
            try:
                text = _checkable_text(p, raw)
            except UnicodeDecodeError as exc:
                bad.append(f"{p.relative_to(ROOT)} → 不是合法 UTF-8（{exc.reason}）")
                continue
            for marker in MOJIBAKE_MARKERS:
                if marker in text:
                    bad.append(f"{p.relative_to(ROOT)} → 含乱码标记 {marker!r}")
                    break
    assert not bad, "文件编码被破坏：\n" + "\n".join(bad)


def test_host_port_overridable() -> None:
    """R8：只发布到宿主机回环，覆盖宿主端口不改变容器内服务地址。"""
    import runpy

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    rules = runpy.run_path(str(ROOT / "tests/build_rules.py"))
    services = rules["config"](compose)["services"]
    expected = {
        "api": ["127.0.0.1:${API_PORT:-8001}:8001"],
        "mysql": ["127.0.0.1:${MYSQL_PORT:-3308}:3306"],
        "redis": ["127.0.0.1:${REDIS_PORT:-6380}:6379"],
        "worker": [],
    }
    assert services.keys() == expected.keys()
    for name, bindings in expected.items():
        assert services[name].get("ports", []) == bindings, name
        assert "network_mode" not in services[name], name
    api = services["api"]["environment"]
    assert api["FINRAG_HOST"] == "0.0.0.0"
    assert api["FINRAG_PORT"] == "8001"
    for name in ("api", "worker"):
        env = services[name]["environment"]
        assert env["DB_HOST"] == "mysql", name
        assert env["DB_PORT"] == "3306", name
        assert env["REDIS_URL"] == "redis://redis:6379/0", name


def test_refusal_sentence_exact() -> None:
    from answer_contract import REFUSAL_SENTENCE
    from generate import build_prompt
    from pipeline import REFUSE_NO_HIT
    from tutor_agent import _SYSTEM

    assert REFUSAL_SENTENCE == "无法从书中确认这个问题"
    assert REFUSE_NO_HIT == REFUSAL_SENTENCE
    assert REFUSAL_SENTENCE in build_prompt([], "问题")[1]
    assert REFUSAL_SENTENCE in _SYSTEM


def test_skills_have_frontmatter() -> None:
    """R9：每个 skill 都要有 name + description，否则索引不到。"""
    skills = sorted((ROOT / ".agents" / "skills").glob("*/SKILL.md"))
    bad: list[str] = []
    for p in skills:
        text = p.read_text(encoding="utf-8")
        if not text.startswith("---"):
            bad.append(f"{p.relative_to(ROOT)} → 缺 frontmatter")
            continue
        head = text.split("---", 2)[1]
        for key in ("name:", "description:"):
            if key not in head:
                bad.append(f"{p.relative_to(ROOT)} → frontmatter 缺 {key}")
    assert not bad, "skill 元数据不完整：\n" + "\n".join(bad)


def test_every_rule_has_enforcer() -> None:
    """R10：`AGENT_RULES.md` 里每条规则的执行者必须真实存在。

    这是元规则：写在纸上的规则，必须指向一段会失败的东西。
    """
    doc = ROOT / "AGENT_RULES.md"
    assert doc.exists(), "缺少 AGENT_RULES.md（规则 ↔ 执行者对照表）"

    rows = [ln for ln in doc.read_text(encoding="utf-8").splitlines() if ln.startswith("| R") or re.match(r"^\|\s*R\d+", ln)]
    assert len(rows) >= 10, f"规则表只有 {len(rows)} 条，疑似被截断"

    problems: list[str] = []
    for row in rows:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        rule_id, enforcer = cells[0], cells[2].strip("`").strip()
        if not enforcer or enforcer in {"无", "-", "待定"}:
            problems.append(f"{rule_id} → 没有执行者")
            continue
        target, _, func = enforcer.partition("::")
        path = ROOT / target
        if not path.exists():
            problems.append(f"{rule_id} → 执行者文件不存在：{target}")
            continue
        if func and not re.search(rf"def {re.escape(func)}\b", path.read_text(encoding="utf-8")):
            problems.append(f"{rule_id} → {target} 里没有函数 {func}")
    assert not problems, "规则没有落到代码上：\n" + "\n".join(problems)
