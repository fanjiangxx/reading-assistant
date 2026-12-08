"""回答出处校验：只允许本轮 hits 里出现过的 [id p.页]。

与前端 CITE_RE 对齐：/\\[([^\\]\\n]+?)\\s+p\\.(\\d+)\\]/
切片 5：程序核对，不只靠 prompt。
"""

from __future__ import annotations

import re
from typing import Any

# 与 static/index.html 的 CITE_RE 同形
CITE_RE = re.compile(r"\[([^\]\n]+?)\s+p\.(\d+)\]")

UNKNOWN_CITE_NOTE = (
    "\n\n【引用校验】回答中出现了本轮检索未提供的出处标签"
    "（{cites}），无法核实；请勿采信这些标签对应的断言。"
)


def _resolve_id(cid: str, allowed: set[str]) -> str:
    """模型常把长 chunk_id 缩成 epub_161；唯一后缀能对上就算同一处。"""
    if cid in allowed:
        return cid
    matches = [a for a in allowed if a.endswith("_" + cid) or a.endswith(cid)]
    return matches[0] if len(matches) == 1 else ""


def check_cites(answer: str, hits: list[dict] | None) -> dict[str, Any]:
    """解析回答中的出处，对照 hits。

    返回：ok、cite_count、unknown_cites（去重后的标签列表）。
    无命中且回答无出处 → ok=True；有假出处 → ok=False。
    """
    allowed = {
        str(h.get("id") or "").strip()
        for h in (hits or [])
        if str(h.get("id") or "").strip()
    }
    found: list[dict[str, str]] = []
    unknown: list[str] = []
    for m in CITE_RE.finditer(answer or ""):
        cid = m.group(1).strip()
        page = m.group(2)
        tag = f"[{cid} p.{page}]"
        resolved = _resolve_id(cid, allowed)
        found.append({"id": resolved or cid, "page": page, "tag": tag})
        if not resolved:
            unknown.append(tag)
    # 保序去重
    unknown = list(dict.fromkeys(unknown))
    return {
        "ok": len(unknown) == 0,
        "cite_count": len(found),
        "unknown_cites": unknown,
    }


def apply_cite_guard(
    answer: str, hits: list[dict] | None
) -> tuple[str, dict[str, Any]]:
    """若有未知出处，在答案末尾追加纠正说明（不静默吞）。"""
    report = check_cites(answer, hits)
    if report["ok"] or not report["unknown_cites"]:
        return answer or "", report
    note = UNKNOWN_CITE_NOTE.format(cites="、".join(report["unknown_cites"]))
    return (answer or "") + note, report


def strip_cite_note(answer: str) -> str:
    """把「【引用校验】…」这段从正文里拿掉；前端用单独的小提示展示。"""
    return re.sub(r"\n\n【引用校验】[\s\S]*$", "", answer or "")


if __name__ == "__main__":
    hits = [{"id": "doc_a_1", "page": 3, "text": "真证据"}]
    good = "根据书中说法 [doc_a_1 p.3] 成立。"
    bad = "瞎编 [fake_id p.99] 以及真的 [doc_a_1 p.3]。"
    r1 = check_cites(good, hits)
    r2 = check_cites(bad, hits)
    out, r3 = apply_cite_guard(bad, hits)
    assert r1["ok"] and r1["cite_count"] == 1
    assert not r2["ok"] and "fake_id" in r2["unknown_cites"][0]
    assert "【引用校验】" in out and not r3["ok"]
    # Tutor 与 /ask 共用同一函数：工具命中列表 = hits
    tutor_out, tutor_r = apply_cite_guard(
        "Tutor 瞎标 [no_such_chunk p.1]",
        [{"id": "from_search_book", "page": 2}],
    )
    assert "【引用校验】" in tutor_out and not tutor_r["ok"]
    print("cite_check self-check OK (ask + tutor same guard)")
