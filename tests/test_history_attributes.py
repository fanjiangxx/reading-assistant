"""Exercise the same attribute storage used by the synthetic history page."""

from tests.test_frontend_history_page import PROBE
from tests.test_frontend_stop import run_browser


def test_detach_and_restore_image_source():
    element = PROBE[PROBE.index("class Element "):PROBE.index("function get(id)")]
    actual = run_browser(element + """
const img = new Element("img");
img.setAttribute("alt", "原页");
img.setAttribute("src", "blob:old");
const before = img.getAttribute("src");
const removed = img.removeAttribute("src") === undefined;
const empty = img.getAttribute("src") === null;
img.removeAttribute("src");
const absent = img.getAttribute("src") === null;
img.setAttribute("src", "blob:new");
console.log(JSON.stringify([before, removed, empty, absent, img.getAttribute("alt"),
                            img.getAttribute("src")]));
""")
    assert actual == ["blob:old", True, True, True, "原页", "blob:new"]
