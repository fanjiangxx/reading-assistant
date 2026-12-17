"""Drive the original composer and observe actual fetch calls with synthetic books."""

from pathlib import Path

import pytest

from tests.test_frontend_stop import run_browser
from tests.test_passage_owner import program


def withdraw():
    script = program()
    start = 'wire.push({route,method:opts.method'
    assert script.count(start) == 1
    setup = script.split("await attempt(sample?.id")[0]
    setup = setup.replace(start, 'wire.push({headers:Object.fromEntries(new Headers(opts.headers)),route,method:opts.method')
    returns = 'return new Promise(()=>{});'
    assert setup.count(returns) == 1
    setup = setup.replace(returns, 'return context.replyToAsk?.() ?? new Promise(()=>{});')
    setup = setup.replace('CustomEvent,TextEncoder,', 'CustomEvent,TextEncoder,TextDecoder,MessageEvent,')
    helpers = script[script.index("function hidden(d)"):].split("if(!sample){")[0]
    return setup + helpers + Path(__file__).with_name("desk_withdrawal.js").read_text("utf8")


@pytest.fixture(scope="module")
def observations():
    return run_browser(withdraw())


@pytest.mark.parametrize("area", ["withdrawal", "draft", "transport", "reject", "reflow"])
def test_composer(observations, area):
    cases = [row for row in observations if row["area"] == area]
    assert cases
    assert not {row["name"]: row["error"] for row in cases if row.get("error")}
