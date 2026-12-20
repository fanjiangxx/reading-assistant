"""Offline checks for practice rendering rules; the interactive suite uses desk_chrome."""

import json
from pathlib import Path

import pytest

from tests.test_frontend_contract import _Page
from tests.test_frontend_stop import run_browser

SETUP = """
globalThis.document = {querySelector() { return null; }};
const {comparison, nextVisit} = await import("./static/js/practice-view.js");
"""


def test_reading_desk_has_independent_research_toggle_and_account_bound_practice():
    page = _Page()
    assert "feynman-mode" not in page.elements
    assert "tutor-mode" not in page.elements
    for name in ("deep-ask", "go"):
        tag, attrs = page.elements[name]
        assert tag == "button"
        assert attrs["type"] == ("submit" if name == "go" else "button")
    assert page.elements["deep-ask"][1]["aria-pressed"] == "false"
    static = Path(__file__).resolve().parents[1] / "static"
    app = (static / "js/app.js").read_text(encoding="utf-8")
    assert "practice.js" in app
    for asset in ("js/practice.js", "js/practice-view.js", "css/practice.css"):
        assert (static / asset).is_file()


@pytest.mark.parametrize(("quote", "verified"), [
    ("原文中的条件。", True), ("原文", False), ("原文外的条件。", False), ("", False), (None, False),
])
def test_feedback_requires_a_unique_original(quote, verified):
    check = SETUP + """
const card = {source:{text:"原文中的条件。原文另有说明。"},
    feedback:{kind:"conflict", message:"只核对时间", quote:QUOTE}};
const cases = [card,{...card,disputed:true},{...card,retry:true},{...card,self_check_only:true},
    {...card,feedback:{...card.feedback,kind:"self_check"}},{...card,source:{}}];
console.log(JSON.stringify(cases.map(item => comparison(item))));
"""
    first, *others = run_browser(check.replace("QUOTE", json.dumps(quote)))
    assert bool(first.get("quote")) is verified
    assert ("只核对时间" in first["message"]) is verified
    for item in others:
        assert not item.get("quote")
        assert "只核对时间" not in item["message"]


def test_return_time_uses_server_due_date_and_reader_timezone():
    values = run_browser(SETUP + """
const now = new Date("2026-12-31T15:50:00Z");
console.log(JSON.stringify(["2026-12-31T16:10:00+00:00","2027-01-06T01:15:00Z",null].map(
    due_at => nextVisit({due_at,timezone:"Asia/Shanghai"}, now))));
""")
    assert "明天" in values[0]
    assert "00:10" in values[0]
    assert "1月6日" in values[1]
    assert "09:15" in values[1]
    assert "明天" not in values[2]
