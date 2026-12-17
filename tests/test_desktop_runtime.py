"""Offline contract checks. Every filesystem lookup and child is synthetic."""

from pathlib import Path

import pytest

from tests.test_frontend_stop import run_browser


@pytest.fixture(scope="module")
def observations():
    return run_browser(Path(__file__).with_name("desk_chrome_contract.mjs").read_text("utf8"))


@pytest.mark.parametrize("group", ["discover", "navigation", "shutdown"])
def test_desktop_runtime(observations, group):
    cases = [row for row in observations if row["group"] == group]
    assert cases
    assert not {row["name"]: row["error"] for row in cases if row.get("error")}
