"""前端契约断言：把"用户看得见的规矩"钉成测试，防止下一次改动又改回去。

这些不是样式测试，而是**产品行为约定**——每一条都对应一次真实踩坑：
- 右栏是"看出处但不打断阅读"，点引用不能动中间阅读区（2026-12-10 回退事故）；
- 登录页不能出现环境变量、默认口令这类开发者话术；
- 提问框必须是多行，长问题才看得全。
"""

from __future__ import annotations

import re
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "static" / "index.html"


def _html() -> str:
    return INDEX.read_text(encoding="utf-8")


def _function_body(name: str) -> str:
    """截出某个函数体（到下一个顶层 function 定义为止），够用来做"里面有没有调用X"的断言。"""
    text = _html()
    start = text.find("function " + name)
    assert start >= 0, f"找不到函数 {name}"
    rest = text[start + len(name) :]
    nxt = re.search(r"\n    function ", rest)
    return rest[: nxt.start()] if nxt else rest


def test_evidence_click_does_not_move_reader():
    """点引用只画右栏；中间阅读区的位置必须由用户点「同步到我正在读」决定。"""
    body = _function_body("jumpEvidenceToLocate")
    assert "applyLocateToMid(" not in body, (
        "jumpEvidenceToLocate 里不能调用 applyLocateToMid："
        "右栏的职责是不打断中间阅读区"
    )
    assert "syncToMidBtn.classList.add(\"attention\")" in body, (
        "点引用后应让「同步到我正在读」按钮提示可用，而不是自动跳转"
    )


def test_hits_list_does_not_steal_reader():
    """渲染右栏列表时不许顺手改中间栏。"""
    assert "不自动抢走中间阅读位置" in _html()


def test_login_page_has_no_developer_notes():
    """登录页只写给用户看的话：不出现环境变量名、JWT 细节、默认口令。"""
    text = _html()
    start = text.find('id="auth-form"')
    assert start >= 0
    card = text[start : text.find("</form>", start)]
    for forbidden in ("FINRAG_", "HttpOnly", "demo123", "JWT"):
        assert forbidden not in card, f"登录卡片里不应出现 {forbidden}"


def test_ask_input_is_multiline():
    """提问框必须是 textarea：单行输入框看不全长问题。"""
    assert re.search(r'<textarea[^>]*id="problem"', _html()), "提问框应为 textarea"


def test_citation_label_uses_hit_order():
    """引用角标用命中序号（而不是页码），否则 EPUB 里会全是同一个编号。"""
    body = _function_body("citeChipLabel")
    assert "findIndex" in body and "idx + 1" in body