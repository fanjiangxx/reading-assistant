"""Join real HTTP receipts to the native note and workbench controllers in Node."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

import notes_store as store
from tests.test_notes_feedback import api as api
from tests.test_notes_feedback import directory as directory
from tests.test_notes_feedback import interrupt

CASES = (
    "legacy-good", "invalid-status", "read-io", "tabs-recover", "save-session", "save-broken",
    "no-flag", "tabs-legacy", "tabs-detail", "list-account", "detail-list", "save-late-load",
    "tab-over-modal", "stale-status", "save-exact", "save-to-tab",
    "empty", "all-bad", "mixed", "limit", "legacy", "broken-response",
    "retry", "bad-detail", "race", "close", "book", "account", "list-race",
    "double", "failed", "lost", "network", "invalid", "save-book", "save-account",
    "save-select", "save-close", "save-refresh", "tabs-partial", "tabs-io",
    "tabs-damage", "tabs-empty", "tabs-account", "selection", "wrong-id", "edit-race",
)


def packet(response):
    assert "DO-NOT-SHOW" not in response.text
    return response.status_code, response.json()


def post(client, text):
    return client.post("/notes", json={"body": text, "title": text, "doc_id": "原册"})


def collect(client, folder, patch):
    cases = {"empty": packet(client.get("/notes?limit=200"))}
    (folder / "hidden.md").write_bytes(b"DO-NOT-SHOW\xff")
    cases["all"] = packet(client.get("/notes"))
    cases["bad"] = packet(client.get("/notes/hidden"))
    assert cases["bad"][0] == 404
    for name in ("a", "b"):
        saved = packet(post(client, name))
        cases[name] = saved
        key = saved[1]["note"]["id"]
        cases["detail_" + name] = packet(client.get("/notes/" + key))
    cases["mixed"] = packet(client.get("/notes"))
    cases["limit"] = packet(client.get("/notes?limit=1"))
    assert len(cases["mixed"][1]["notes"]) == 2
    assert cases["limit"][1]["complete"] is False
    cases["invalid"] = packet(post(client, " "))
    for phase in ("collision", "after"):
        with patch.context() as scoped:
            writes = interrupt(folder, scoped, phase)
            cases[phase] = packet(post(client, "另记"))
            assert len(writes) == (8 if phase == "collision" else 1)
    assert len(store.list_notes()) == 3
    payload = {"body": "## 问题\n\n原题\n\n## 回答\n\n原稿", "title": "原题", "doc_id": "原册", "source": "user"}
    cases["payload"] = payload
    cases["exact"] = packet(client.post("/notes", json=payload))
    row = cases["exact"][1]["note"]
    cases["saved_list"] = packet(client.get("/notes?limit=200"))
    cases["saved_detail"] = packet(client.get("/notes/" + row["id"]))
    assert cases["saved_detail"][1]["note"]["body"] == payload["body"]
    assert len(cases["saved_list"][1]["notes"]) == 4
    with patch.context() as scoped:
        def unavailable():
            raise OSError("DO-NOT-SHOW")

        scoped.setattr(store, "notes_dir", unavailable)
        cases["io"] = packet(client.get("/notes"))
        cases["read_io"] = packet(client.get("/notes/" + key))
    assert cases["io"][0] == 503
    assert (folder / "hidden.md").read_bytes() == b"DO-NOT-SHOW\xff"
    return cases


@pytest.fixture(scope="module")
def node_results():
    with pytest.MonkeyPatch.context() as patch:
        base = Path(tempfile.gettempdir()).resolve(strict=True)
        work = Path(tempfile.mkdtemp(prefix="panel-", dir=base))
        assert work.resolve(strict=True).parent == base
        folder = directory.__wrapped__(work, patch)
        source = api.__wrapped__(folder, patch)
        try:
            data = collect(next(source), folder, patch)
        finally:
            source.close()
    script = Path(__file__).with_name("notes_panel.mjs").resolve(strict=True)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    result = subprocess.run(
        ["node", "--experimental-vm-modules", "--no-global-search-paths", "--input-type=module", "-"],
        input="const data=" + json.dumps(data) + ";\n" + script.read_text(encoding="utf8"),
        cwd=script.parents[1], capture_output=True, encoding="utf8", timeout=20,
        env={**env, "NODE_DISABLE_COMPILE_CACHE": "1"},
    )
    assert result.returncode == 0, result.stderr
    answers = json.loads(result.stdout)
    assert sorted(answers) == sorted(CASES)
    return answers


@pytest.mark.parametrize("case", CASES)
def test_panel(node_results, case):
    assert node_results[case] is True, node_results[case]
