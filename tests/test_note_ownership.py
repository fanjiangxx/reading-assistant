"""Use two signed test clients and the same note tools as the reading assistant."""

from concurrent.futures import ThreadPoolExecutor

import pytest

import notes_store as store
import tutor_agent
from tests.test_account_isolation import lab as lab


@pytest.fixture
def shelves(tmp_path, monkeypatch):
    monkeypatch.delenv("FINRAG_PERSONAL_SITE", raising=False)
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    monkeypatch.setattr(store, "_NOTES_DIR", tmp_path / "notes")
    return store.notes_dir()


def test_two_readers_and_tools_share_only_their_own_receipts(lab, shelves):
    def write(client, title, owner, other):
        payload = dict(owner_id=other, title=title, doc_id="unit", body="手写" + title)
        manual = client.post("/notes", json=payload).json()["note"]
        saved = []
        tools = {t.name: t for t in tutor_agent._make_tools("unit", [], saved, owner_id=owner)}
        assert "owner_id" not in tools["save_note"].args
        assert "owner_id" not in tools["list_notes"].args
        tools["save_note"].invoke({"title": title, "body": "助手" + title})
        return manual, saved[0], tools["list_notes"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(write, lab.a, "甲摘录", 91, 92)
        b = pool.submit(write, lab.b, "乙摘录", 92, 91)
        first, second = a.result(), b.result()

    for client, own, other in [(lab.a, first, second), (lab.b, second, first)]:
        receipts = {row["id"] for row in own[:2]}
        summary = own[2].invoke({})
        listing = client.get("/notes?limit=2").json()
        assert listing["complete"]
        assert listing["skipped"] == 0
        assert {n["id"] for n in listing["notes"]} == receipts
        assert all(key in summary for key in receipts)
        for row in own[:2]:
            assert client.get("/notes/" + row["id"]).json()["note"]["body"] == row["preview"]
        for row in other[:2]:
            assert row["id"] not in summary
            assert row["title"] not in summary
            missing = client.get("/notes/" + row["id"])
            assert missing.status_code == 404
            assert missing.json() == client.get("/notes/unknown").json()


def test_only_personal_site_inherits_unattributed_files(shelves, monkeypatch):
    old = store.save_note("旧笔记", "保留原件")
    original = shelves / (old["id"] + ".md")
    raw = original.read_bytes()
    assert store.list_notes(owner_id=1) == []
    with pytest.raises(KeyError):
        store.get_note(old["id"], owner_id=1)
    monkeypatch.setenv("FINRAG_PERSONAL_SITE", "1")
    assert store.get_note(old["id"], owner_id=1)["body"] == "保留原件"
    assert store.list_notes(owner_id=2) == []
    assert original.read_bytes() == raw


@pytest.mark.parametrize("invalid", [None, True, 0, -1, "1"])
def test_web_never_selects_local_storage_without_an_account(invalid):
    with pytest.raises(ValueError, match="读者编号"):
        store.web_note_owner(invalid)
