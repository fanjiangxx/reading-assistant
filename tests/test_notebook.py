"""Notebook writes use two independent, authenticated account fixtures."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

import note_workspace as workspace
import notes_store as store
from tests.test_account_isolation import lab as lab
from tests.test_note_ownership import shelves as shelves


def change(action="create", **values):
    return {"action": action, "reader": 91, "op_id": uuid4().hex, **values}


def test_notebook_roundtrip_conflict_and_recovery(lab, shelves):
    a = lab.a
    payload = change(title="甲", body="## 正文\n\n第一段", doc_id="book",
                     tags=["青", "#青"], origins=[dict(doc="book", session="s", turn="x")])
    row = a.post("/notes", json=payload).json()["note"]
    url = "/notes/" + row["id"]
    assert a.post("/notes", json=payload).json()["note"] == row
    assert a.post("/notes", json={**payload, "body": "新"}).status_code == 409
    assert lab.b.post(url, json=change("trash", reader=92, base=row["version"])).status_code == 404
    assert lab.b.get("/notebook?reader=91").status_code == 409
    assert lab.b.get("/notebook?reader=92").json()["total"] == 0
    base = row["version"]
    data = change("append", body="尾注", base=base)
    nxt = a.post(url, json=data).json()["note"]
    assert a.post(url, json=data).json()["note"] == nxt
    assert a.post(url, json=change("edit", title="新", body="覆盖", base=base)).status_code == 409
    found = a.get("/notebook", params=dict(reader=91, book="book", tag="青", q="尾注 正文")).json()
    assert found["notes"] == [nxt]
    deleted = a.post(url, json=change("trash", base=nxt["version"])).json()["note"]
    assert a.get(url).status_code == 404
    assert a.get("/notes").json()["notes"] == []
    assert a.get("/notebook?reader=91&trash=true").json()["notes"] == [deleted]
    rev = a.post(url, json=change("recover", base=deleted["version"])).json()["note"]
    snapshot = a.get("/notebook", params=dict(reader=91, note_id=row["id"], history=True)).json()
    assert [h["version"] for h in snapshot["history"]] == [deleted["version"], nxt["version"], base]
    assert snapshot["note"]["body"].count("尾注") == 1
    restored = a.post(url, json=change("restore", base=rev["version"], target=base)).json()["note"]
    assert restored["version"] != base
    note = a.get(url).json()["note"]
    assert note["origins"][0]["turn"] == "x"
    assert note["body"] == payload["body"]


def test_v2_remains_readable_when_publish_fails(lab, shelves, monkeypatch):
    first = store.save_note("原稿", "正文", owner_id=91)
    nid = first["id"]
    path = shelves / "reader-91" / (nid + ".md")
    original = path.read_bytes()
    base = workspace.detail(91, nid, "", False)["note"]["version"]
    edit = change("edit", title="新版", body="新正文", base=base, pinned=True)
    url = "/notes/" + nid
    with monkeypatch.context() as m:
        def failed(*args):
            raise OSError
        m.setattr(workspace.os, "replace", failed)
        assert lab.a.post(url, json=edit).status_code == 503
    assert path.read_bytes() == original
    assert lab.a.post(url, json=edit).json()["note"]["pinned"]
    assert workspace.detail(91, nid, base, False)["note"]["body"] == "正文"
    assert store.get_note(nid, owner_id=91)["body"] == "新正文"


def test_concurrent_appends_paging_and_metadata(shelves):
    for i in range(54):
        store.save_note(f"T{i:02d}", "body", owner_id=91)
    row = workspace.browse(91, sort="title", offset=50)["notes"][0]
    assert row["title"] == "T50"

    def append(i):
        op = workspace.Mutation(**change("append", body=str(i), base=row["version"]))
        try:
            return workspace.commit(91, row["id"], op)
        except workspace.Conflict:
            return None
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(bool(v) for v in pool.map(append, range(4))) == 1
    assert workspace.browse(91)["total"] == 54
    with pytest.raises(KeyError):
        workspace.detail(91, "../other", "", False)
