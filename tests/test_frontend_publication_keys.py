"""Exercise publication intents in the same offline DOM as same-book refresh."""

from pathlib import Path
from uuid import UUID

import pytest

from tests import test_frontend_document_refresh as refresh
from tests.test_frontend_stop import run_browser


def probe(*, confirmed=False):
    root = Path(__file__).parent
    source = (root / "desk_document_refresh.js").read_text("utf8").split("const report={}")[0]
    hooks = {
        "async function desk()": "async function desk(catalog,secure)",
        "document,fetch,location,": "crypto:secure?{randomUUID:()=>globalThis.crypto.randomUUID()}:undefined,document,fetch,location,",
        "function record(method,path,header)": "function record(method,path,headers)",
        "if(url.origin": 'const header=headers.get("X-FinRAG-Account");if(url.origin',
        "now,header]);": 'now,header,headers.get("Idempotency-Key"),headers.get("X-Document-Version"),url.search]);',
        'opts.headers.get("X-FinRAG-Account")': "opts.headers",
        'this.headers.get("X-FinRAG-Account")': "this.headers",
        "lists.push(reply(200,books(b,a)))": "lists.push(reply(200,catalog))",
        "assert.equal(state.selectedBook,a);": (
            "assert.equal(state.selectedBook,a);" if confirmed else "const boot=calls.slice();"
        ),
        'assert.equal(state.bookFullText,"旧正文");': (
            'assert.equal(state.bookFullText,"旧正文");const boot=calls.slice();'
            if confirmed else "if(!catalog.books.length)texts.length=0;"
        ),
        "return {text:state.bookFullText": "return {boot,text:state.bookFullText",
    }
    for before, after in hooks.items():
        assert source.count(before) == 1
        source = source.replace(before, after)
    return source + (root / "desk_publication_keys.js").read_text("utf8")


@pytest.fixture(scope="module")
def rows():
    return run_browser(probe())


def writes(row):
    return [c for c in row["calls"] if c[0] == "POST"]


def reads(row):
    return [c for c in row["calls"] if c[1] == "/upload/status"]


def note(row):
    return row.get("msg", "") + row["toast"]


def test_every_operation(rows):
    for key, row in rows.items():
        assert not row["errors"], key
        assert row["boot"][0][7] == "?versions=1"
        for method, route, _, _, _, intent, version, query in row["calls"]:
            if method == "POST":
                assert route in ("/upload", "/library/delete")
                assert str(UUID(intent, version=4)) == intent
                assert version == (None if key == "emptyNew" else "a" * 64)
                assert "job_id" not in query
            else:
                assert route in ("/library", "/upload/status", "/book/text")
                assert version is None
                if route == "/upload/status":
                    assert intent == writes(row)[0][5]
                else:
                    assert intent is None
        assert not row["writes"]


@pytest.mark.parametrize("name", [
    "legacy", "absent", "upper", "short", "string", "duplicate", "noCrypto", "emptyOld",
    "putchanged", "deletechanged", "putprompt", "deleteprompt", "cancel",
])
def test_no_unprotected_write(rows, name):
    assert not writes(rows[name])
    assert not reads(rows[name])


def test_empty_and_new_intents(rows):
    calls = writes(rows["emptyNew"])
    assert len(calls) == len({c[5] for c in calls}) == 3
    assert calls[0][2] == calls[2][2] != calls[1][2]


@pytest.mark.parametrize("op", ["put", "delete"])
@pytest.mark.parametrize("kind", ["lost", "unknown", "pending", "bad", "badFlag"])
def test_only_read_after_ambiguity(rows, op, kind):
    row = rows[op + kind]
    assert len(writes(row)) == len(reads(row)) == 1
    check, = reads(row)
    assert check[2] == ("j1" if kind == "pending" else None)
    assert check[3] >= {"lost": 0, "bad": 4000, "badFlag": 3000}.get(kind, 2000)
    if op == "put":
        assert row["status"] == "done"
        assert row["text"] == "新版"
    else:
        assert "已删除" in note(row)
        assert "同名" in note(row)
        assert row["selected"] == "甲.pdf"
        assert "甲.pdf" in row["shown"]
    assert row["draft"] == "待发问题"
    assert row["scope"] == ["乙.pdf"]


@pytest.mark.parametrize("op", ["put", "delete"])
@pytest.mark.parametrize("kind", ["unsent", "denied", "conflict", "expired", "swapped", "switch"])
def test_stop(rows, op, kind):
    row = rows[op + kind]
    assert len(writes(row)) == 1
    assert not reads(row)
    if kind == "unsent":
        assert "未送出" in note(row)
    if kind == "conflict":
        assert row["selected"] == "甲.pdf"
        assert "已删除" not in note(row)
    if kind in ("swapped", "expired"):
        assert not row["selected"]
        assert not row["queue"]
    if kind == "switch":
        assert not row["toast"]
        assert not row["queue"]
        assert row["draft"] == "无关草稿"


@pytest.mark.parametrize("op", ["put", "delete"])
@pytest.mark.parametrize("kind", [
    "wrongAction", "wrongDoc", "noTarget", "badCommit", "badCurrent", "wrongOutcome", "noId", "wrongId",
    "impossible", "wrongStatus",
])
def test_unproven(rows, op, kind):
    row = rows[op + kind]
    assert len(writes(row)) == len(reads(row)) == 1
    assert "未确认" in note(row)
    assert "已删除" not in note(row)
    assert row["text"] == "旧正文"
    assert row["draft"] == "待发问题"
    assert not [c for c in row["calls"] if c[1] == "/book/text"]


@pytest.mark.parametrize("op", ["put", "delete"])
def test_recheck(rows, op):
    wait, end = rows[op + "keyWait"], rows[op + "keyDone"]
    assert len(reads(wait)) == 1
    assert len(reads(end)) == 2
    first, second = reads(end)
    assert second[3] - first[3] >= 2000
    assert first[2] is second[2] is None
    assert len(writes(end)) == 1


def test_retired_upload(rows):
    row = rows["removed"]
    assert row["status"] == "past"
    assert "已删除" in note(row)
    assert row["selected"] in row["shown"]
    assert row["text"] == "旧正文"


def test_key_then_number(rows):
    row = rows["adopt"]
    assert [c[2] for c in reads(row)] == [None, "j1"]
    assert row["status"] == "done"
    assert len(writes(row)) == 1


@pytest.mark.parametrize(("name", "delay"), [("wrong", 3000), ("missing", 4000)])
def test_wait(rows, name, delay):
    first, second = reads(rows[name])
    assert first[2] == second[2] == "j1"
    assert second[3] - first[3] >= delay
    assert rows[name]["status"] == "done"


@pytest.mark.parametrize("name", ["sync", "rebuilt"])
def test_replacement(rows, name):
    row = rows[name]
    assert row["text"] == "新版"
    assert row["selected"] == "甲.pdf"
    assert row["draft"] == "待发问题"
    assert row["scope"] == ["乙.pdf"]
    assert row["scroll"] == 741
    assert not row["passage"]
    assert len(writes(row)) == 1
    assert not reads(row)


def test_original_budget(rows):
    assert [c[3] for c in reads(rows["end"])] == list(range(2000, 60001, 2000))
    row = rows["oneMore"]
    assert len(writes(row)) == 1
    assert len(reads(row)) == 31
    assert {c[2] for c in reads(row)} == {"j1"}
    assert row["status"] == "done"


def test_explicit_retry_changes_intent(rows):
    assert rows["retryPrompt"]["action"] == "重新上传"
    first, retry = writes(rows["retry"])
    assert first[5] != retry[5]
    assert reads(rows["retry"])[0][5] == first[5]
    assert first[6] == retry[6]
    assert "未送出" in note(rows["retry"])


def test_pending_lookup_is_not_owned_by_a_detached_button(rows):
    row = rows["redraw"]
    assert len(writes(row)) == len(reads(row)) == 1
    assert reads(row)[0][3] == 2000
    assert "同名" in note(row)


@pytest.mark.parametrize("op", ["put", "delete"])
@pytest.mark.parametrize("case", ["deniedRead", "pendingSwitch", "notDelivered", "malformed"])
def test_conflicting_or_late(rows, op, case):
    row = rows[op + case]
    assert len(writes(row)) == 1
    assert len(reads(row)) == (0 if case in ("pendingSwitch", "malformed") else 1)
    assert not [c for c in row["calls"] if c[1] in ("/library", "/book/text")]
    if case == "pendingSwitch":
        assert not row["queue"]
        assert not note(row)
    else:
        assert "未确认" in note(row)
        assert "未送出" not in note(row)


def test_unknown_key_cannot_adopt_someone_elses_number(rows):
    row = rows["poison"]
    assert [c[2] for c in reads(row)] == [None, None]
    assert row["status"] == "done"
    assert len(writes(row)) == 1


def test_failure_proven_only_by_original_key(rows):
    row = rows["recoveredFailure"]
    assert row["action"] == "重新上传"
    assert len(writes(row)) == len(reads(row)) == 1
    assert reads(row)[0][2] is None
    first, second = writes(rows["retryRecovered"])
    assert first[5] != second[5]
    assert first[6] == second[6]


def confirmed_refresh():
    driver = probe(confirmed=True).split("const report={}")[0]
    original = Path(__file__).with_name("desk_document_refresh.js").read_text("utf8")
    scenarios = original[original.index("const report={}"):]
    return run_browser(driver + """
const marked = v => ({...books(b,a),publication_protocol:1,
  books:books(b,a).books.map(t=>({...t,version:v.repeat(64)}))});
async function confirmedDesk(){
  const d=await desk(marked("a"),true);
  const choose=d.upload;
  d.upload=(name)=>{
    choose(name);
    const button=d.action(d.state.queue.length-1);
    assert.equal(button.textContent,"确认替换");
    button.click();
  };
  return d;
}
function confirmedJob(job) {
  const committed=job.status==="ready";
  return result({...job,operation:"put",outcome:job.status,committed,current:committed});
}
async function replay(desk,result,catalog) {
""" + scenarios + """
}
await replay(confirmedDesk,confirmedJob,()=>reply(200,marked("b")));
""")


paired = pytest.fixture(scope="module")(confirmed_refresh)


@pytest.mark.parametrize(("name", "due"), [("wrong", 5000), ("partial", 6000), ("bad", 4000), ("date", 8000)])
def test_versioned_wait(paired, name, due):
    refresh.test_manual_wait(paired, name, due)


@pytest.mark.parametrize("op", ["upload", "delete"])
@pytest.mark.parametrize("case", ["unsent", "unknown", "str", "contradictory", "lost"])
def test_versioned_delivery(paired, op, case):
    refresh.test_delivery(paired, op, case)


@pytest.mark.parametrize("mode", ["sync", "async", "oldRead", "listFail", "draft", "second"])
def test_versioned_reads(paired, mode):
    refresh.test_replace_current(paired, mode)
    if mode == "second":
        before, after = writes(paired[mode])
        assert before[5] != after[5]
        assert before[6] == "a" * 64
        assert after[6] == "b" * 64


@pytest.mark.parametrize("mode", ["switch", "moved"])
def test_versioned_switch(paired, mode):
    refresh.test_later_selection_wins(paired, mode)


@pytest.mark.parametrize("check", [
    refresh.test_explicit_reload, refresh.test_identical_content, refresh.test_owner,
    refresh.test_total_limit, refresh.test_clear_wait_on_logout, refresh.test_transport,
])
def test_versioned_controls(paired, check):
    check(paired)


def test_retired_receipt_does_not_clear_a_newer_selection(rows):
    row = rows["historical"]
    assert row["selected"] == "甲.pdf"
    assert row["selected"] in row["shown"]
    assert row["draft"] == "待发问题"
    assert row["scope"] == ["乙.pdf"]
    assert len(writes(row)) == len(reads(row)) == 1
    assert "未刷新" in row["toast"]
    assert row["text"] == "新版"
    assert row["scroll"] == 741
    assert sum(c[1] == "/book/text" for c in row["calls"]) == 1


@pytest.mark.parametrize("name", ["legacy", "absent", "upper", "short", "string", "duplicate", "noCrypto"])
def test_capability_check_leaves_reader_alone(rows, name):
    row = rows[name]
    assert row["text"] == row["passage"] == "旧正文"
    assert row["draft"] == "待发问题"
    assert row["scroll"] == 741
    assert all(c[1] == "/library" for c in row["calls"])


@pytest.mark.parametrize("name", ["deletelost", "deletekeyDone", "historical"])
def test_delete_notice_tracks_latest_receipt(rows, name):
    assert "未确认" not in rows[name]["toast"]
    assert "已删除" in rows[name]["toast"]
