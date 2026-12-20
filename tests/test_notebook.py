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


def test_inline_sources_unicode_append_revise_restore(lab, shelves):
    a = lab.a
    label = "〔《甲》第 1 页〕"
    pointer = dict(at=2, label=label, doc="甲.pdf", page=1, chunk="a1", digest="c"*64, edition="b"*64)
    data = change(body="🚢 " + label, anchors=[pointer], doc_id="乙")
    created = a.post("/notes", json=data).json()["note"]
    url = "/notes/" + created["id"]
    def latest():
        return a.get("/notebook", params=dict(reader=91, note_id=created["id"])).json()["note"]

    assert latest()["anchors"] == [pointer]
    for book in ("甲.pdf", "乙"):
        assert a.get("/notebook", params=dict(reader=91, book=book)).json()["total"] == 1
    invalid = change("append", body="不匹配", anchors=[pointer], base=created["version"])
    assert a.post(url, json=invalid).status_code == 400
    extra = change("append", body="🚢 " + label, anchors=[pointer], base=created["version"])
    combined = a.post(url, json=extra).json()["note"]
    assert a.post(url, json=extra).json()["note"] == combined
    assert [p["at"] for p in latest()["anchors"]] == [2, 6+len(label)]
    edited = change("edit", base=combined["version"], body="序。" + latest()["body"])
    row = a.post(url, json=edited).json()["note"]
    row = latest()
    assert [p["at"] for p in row["anchors"]] == [4, 8+len(label)]
    edit = change("edit", base=row["version"], body=row["body"].replace("甲", "乙", 1))
    assert a.post(url, json=edit).status_code == 200
    new = latest()
    assert new["anchors"] == row["anchors"][1:]
    restored = change("restore", base=new["version"], target=created["version"])
    assert a.post(url, json=restored).status_code == 200
    assert latest()["anchors"] == [pointer]
