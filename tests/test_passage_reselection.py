"""Exercise version-bound selection and rejection in the actual composer."""

from pathlib import Path

import pytest

from tests.test_frontend_stop import run_browser
from tests.test_passage_withdrawal import withdraw


def reselect():
    shared, marker, _ = withdraw().partition("async function absent(")
    assert marker
    return shared + Path(__file__).with_name("desk_reselection.js").read_text("utf8")


@pytest.fixture(scope="module")
def outcomes():
    return run_browser(reselect())


@pytest.mark.parametrize(
    ("group", "count"),
    [("orders", 4), ("editing", 6), ("version", 8), ("scope", 6), ("catalog", 4), ("authorization", 6)],
)
def test_reselection(outcomes, group, count):
    cases = [row for row in outcomes if row["area"] == group]
    assert len(cases) == count
    assert not {row["name"]: row["error"] for row in cases if row.get("error")}
