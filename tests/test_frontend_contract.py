"""Behavior and asset contracts for the native JavaScript modules."""

from __future__ import annotations

import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from pygments.lexers import JavascriptLexer
from pygments.token import Comment, Punctuation, Text

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
INDEX = STATIC / "index.html"
JS = STATIC / "js"
MODULES = sorted(JS.glob("*.js"))


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}
        self.assets = []
        self.feed(INDEX.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            assert attrs["id"] not in self.elements, f"重复 DOM id {attrs['id']}"
            self.elements[attrs["id"]] = (tag, attrs)
        for attribute in ("href", "src"):
            url = attrs.get(attribute)
            if url and url.startswith("/static/"):
                self.assets.append((tag, attrs, url))


def _tokens(module):
    return [
        (kind, value)
        for kind, value in JavascriptLexer().get_tokens((JS / module).read_text(encoding="utf-8"))
        if kind not in Comment and kind not in Text
    ]


def _function_tokens(module, name):
    tokens = _tokens(module)
    values = [value for _, value in tokens]
    for index in range(len(tokens) - 2):
        if values[index:index + 3] == ["function", name, "("]:
            break
    else:
        pytest.fail(f"{module} 缺少函数 {name}")
    start = values.index("{", index + 3)
    depth = 1
    for end in range(start + 1, len(tokens)):
        kind, value = tokens[end]
        if kind in Punctuation:
            depth += (value == "{") - (value == "}")
        if depth == 0:
            return values[start + 1:end]
    pytest.fail(f"{module} 中的 {name} 缺少函数体结束符")


def test_all_javascript_modules_pass_node_check():
    assert MODULES, "缺少前端模块"
    failures = []
    for module in MODULES:
        result = subprocess.run(
            ["node", "--input-type=module", "--check"],
            input=module.read_text(encoding="utf-8"),
            capture_output=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
        if result.returncode:
            failures.append(f"{module.name}\n{result.stderr}")
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("name", ["jumpEvidenceToLocate", "renderHits", "openEvidence"])
def test_evidence_does_not_move_reader(name):
    tokens = _function_tokens("evidence.js", name)
    assert {"applyLocateToMid", "paintMidPane"}.isdisjoint(tokens)
    if name == "jumpEvidenceToLocate":
        assert "syncToMidBtn" in tokens
        assert '"attention"' in tokens


def test_hash_input_opens_the_book_picker():
    query = _function_tokens("scope.js", "mentionQueryAtCursor")
    assert r"/#([^\s#]{0,30})$/" in query
    assert "selectionStart" in query
    assert "paintMentionPicker" in _function_tokens("scope.js", "update")
    assert "update" in _function_tokens("scope.js", "bindScopePicker")
    picker = _function_tokens("scope.js", "pickMention")
    assert "scopeBooks" in picker
    assert "push" in picker


def test_hidden_attribute_hides_sheet_backdrops():
    page = _Page()
    assert "hidden" in page.elements["page-sheet-backdrop"][1]
    assert "note-sheet-backdrop" not in page.elements
    assert page.elements["note-sheet"][1]["aria-hidden"] == "true"
    css = "\n".join(path.read_text(encoding="utf-8") for path in STATIC.rglob("*.css"))
    assert re.search(r"\[hidden\]\s*{\s*display:\s*none\s*!important", css)


def test_login_page_has_no_developer_notes():
    text = INDEX.read_text(encoding="utf-8")
    start = text.index('id="auth-form"')
    card = text[start:text.index("</form>", start)]
    for forbidden in ("FINRAG_", "HttpOnly", "demo123", "JWT"):
        assert forbidden not in card


def test_ask_input_is_multiline():
    assert _Page().elements["problem"][0] == "textarea"


def test_citation_label_uses_hit_order():
    tokens = _function_tokens("evidence.js", "citeChipLabel")
    assert "findIndex" in tokens
    assert ["idx", "+", "1"] in [tokens[i:i + 3] for i in range(len(tokens) - 2)]


def test_index_assets_exist_and_use_native_modules():
    assets = _Page().assets
    assert assets
    for _, _, url in assets:
        relative = urlsplit(url).path.removeprefix("/static/")
        assert (STATIC / relative).is_file(), url
    assert any(
        tag == "script" and attrs.get("type") == "module" and urlsplit(url).query
        and urlsplit(url).path == "/static/js/app.js"
        for tag, attrs, url in assets
    )
