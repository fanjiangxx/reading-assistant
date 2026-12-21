"""回答出处校验：只允许本轮 hits 里出现过的 [id p.页]，且页码要对得上。

规则（2026-12-10 收紧）：
- id 必须精确相等，或命中 id 的 `_后缀`（模型常把长 id 缩成 `epub_161`）；
  不再接受 `endswith(cid)`，避免 `[23]` 命中 `..._123`。
- 页码必须等于该 chunk 的 page；`[id p.99]` 配 `p.1` 的证据算“页码不符”。
- 正则容忍 `p. 45` 这种空格写法；与前端 CITE_RE 保持一致。
"""

from __future__ import annotations

import re
from typing import Any

from source_identity import identity

# Match paired delimiters without rewriting the raw answer, identifier or page.
CITE_RE = re.compile(
    r"(?:\[(?=[^\[\]［］\r\n]*\])|［(?=[^\[\]［］\r\n]*］))"
    r"([^\[\]［］\r\n]+?)[ \t　]+p\.[ \t　]*(\d+)[\]］]"
)

UNKNOWN_CITE_NOTE = (
    "\n\n【引用校验】回答中有 {n} 处出处无法核实：{items}。"
    "请勿采信这些标签对应的断言。"
)


def citation_label(hit: dict) -> str:
    """One copyable spelling shared by ordinary evidence and tool results."""
    return f"[{hit['id']} p.{hit['page']}]"


def tool_label(hit: dict) -> str:
    if hit.get("ambiguous") or not hit.get("id") or not hit.get("page"):
        return ""
    tag = citation_label(hit)
    if any(c in str(hit["id"]) for c in "[]［］\r\n") or not CITE_RE.fullmatch(tag):
        return ""
    return f" {tag}"


def find_cite_hit(cid: str, hits: list[dict]) -> tuple[dict | None, str]:
    """按 id 找证据：先精确，再唯一 `_后缀`。返回 (hit, 失败原因)。"""
    exact = [hit for hit in hits if str(hit.get("id") or "").strip() == cid]
    candidates = exact or [
        h for h in hits if str(h.get("id") or "").endswith("_" + cid)
    ]
    if not candidates:
        return None, "unknown"
    if any(h.get("ambiguous") for h in candidates) or len({identity(h) for h in candidates}) != 1:
        return None, "ambiguous"
    return candidates[0], ""


def check_cites(answer: str, hits: list[dict] | None) -> dict[str, Any]:
    """解析回答中的出处，对照 hits 的 (id, page)。

    返回：ok、cite_count、unknown_cites、page_mismatches。
    无命中且回答无出处 → ok=True；假出处/页码不符 → ok=False。
    """
    pool = list(hits or [])
    found: list[dict[str, str]] = []
    unknown: list[str] = []
    mismatched: list[str] = []
    for m in CITE_RE.finditer(answer or ""):
        cid = m.group(1).strip()
        page = m.group(2)
        tag = f"[{cid} p.{page}]"
        hit, reason = find_cite_hit(cid, pool)
        if hit is None:
            unknown.append(tag)
            continue
        found.append({"id": str(hit.get("id") or ""), "page": page, "tag": tag})
        actual = str(hit.get("page") or "").strip()
        if actual and actual != page:
            mismatched.append(f"{tag}（实际 p.{actual}）")
    # 保序去重
    return {
        "ok": not unknown and not mismatched,
        "cite_count": len(found),
        "unknown_cites": list(dict.fromkeys(unknown)),
        "page_mismatches": list(dict.fromkeys(mismatched)),
    }


def apply_cite_guard(
    answer: str, hits: list[dict] | None
) -> tuple[str, dict[str, Any]]:
    """若有无法核实的出处，在答案末尾追加纠正说明（不静默吞）。"""
    report = check_cites(answer, hits)
    problems = list(report["unknown_cites"]) + list(report["page_mismatches"])
    if report["ok"] or not problems:
        return answer or "", report
    note = UNKNOWN_CITE_NOTE.format(n=len(problems), items="、".join(problems))
    return (answer or "") + note, report


def strip_cite_note(answer: str) -> str:
    """把「【引用校验】…」这段从正文里拿掉；前端用单独的小提示展示。"""
    return re.sub(r"\n\n【引用校验】[\s\S]*$", "", answer or "")


if __name__ == "__main__":
    hits = [{"id": "doc_a_1", "page": 3, "text": "真证据"}]
    good = "根据书中说法 [doc_a_1 p.3] 成立。"
    bad = "瞎编 [fake_id p.99] 以及真的 [doc_a_1 p.3]。"
    wrong_page = "真 id 假页码 [doc_a_1 p.99]。"
    r1 = check_cites(good, hits)
    r2 = check_cites(bad, hits)
    r3 = check_cites(wrong_page, hits)
    out, r4 = apply_cite_guard(bad, hits)
    assert r1["ok"]
    assert r1["cite_count"] == 1
    assert not r2["ok"]
    assert "fake_id" in r2["unknown_cites"][0]
    assert not r3["ok"]
    assert r3["page_mismatches"]
    assert "【引用校验】" in out
    assert not r4["ok"]
    print("cite_check self-check OK (ask + tutor same guard)")
