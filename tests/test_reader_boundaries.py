"""Two signed readers using a single publisher, original pages and model transport."""

import runpy
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_published_decoder import edition
from test_service_chain import authenticated as authenticated
from test_service_chain import catalog as catalog
from test_service_chain import desk as desk
from test_service_chain import (
    directory,
    graph,
    headers,
    intent,
    question,
    read,
    session,
    submit,
)
from test_service_chain import media as media
from test_service_chain import offline as offline
from test_service_chain import shared_thread as shared_thread

import cache
import project_env
import session_store


@pytest.mark.parametrize("primary", [7, None])
def test_same_title_pages_cache_evidence_and_deletion(media, monkeypatch, primary):
    monkeypatch.setattr("publisher_app.legacy_owner", lambda: primary)
    api = media.api
    name = "observations.pdf"
    monkeypatch.setattr(cache, "get_json", lambda *_: pytest.fail("unscoped cache lookup"))
    versions, refs, pages = {}, {}, {}
    for uid in (7, 8):
        api.headers.update(headers(uid))
        assert directory(api) == {}
        assert read(api, "text", name).status_code == 404
        data, _, pages[uid], _ = edition(uid)
        submit(api, data, name)
        versions[uid] = directory(api)[name]
        refs[uid] = session(api, name)
    assert versions[7] != versions[8]
    for uid, other in ((7, 8), (8, 7)):
        api.headers.update(headers(uid))
        assert directory(api) == {name: versions[uid]}
        assert read(api, "page", name, versions[other], page=2).status_code == 409
        page = read(api, "page", name, versions[uid], page=2)
        assert page.content == pages[uid]
        assert "no-store" in page.headers["cache-control"]
        assert api.get("/sessions/messages", params=refs[other]).status_code == 404
        graph(api, refs[uid], question(api, refs[uid]))
        assert f"Edition {uid}" in media.outgoing[-1]
        assert f"Edition {other}" not in media.outgoing[-1]
        messages = api.get("/sessions/messages", params=refs[uid])
        assert "no-store" in messages.headers["cache-control"]
        assert f"Edition {other}" not in messages.text
    delete = dict(intent(), **{"X-Document-Version": versions[8]})
    assert api.delete("/library", params={"doc_id": name}, headers=delete).status_code == 200
    assert directory(api) == {}
    api.headers.update(headers(7))
    assert read(api, "page", name, versions[7], page=2).content == pages[7]


def test_legacy_history_only_in_original_personal_site(monkeypatch):
    monkeypatch.setenv("FINRAG_PERSONAL_SITE", "1")
    assert session_store.session_visible("old", 1)
    assert not session_store.session_visible("old", 2)
    assert not session_store.session_visible("s2-2-private", 1)
    monkeypatch.delenv("FINRAG_PERSONAL_SITE")
    assert not session_store.session_visible("old", 1)
    assert session_store.session_visible("s2-1-private", 1)


def test_mcp_only_reads_explicit_public_files(tmp_path, monkeypatch):
    server = SimpleNamespace(tool=lambda: lambda fn: fn)
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", SimpleNamespace(FastMCP=lambda *a, **kw: server))
    monkeypatch.setattr(project_env, "startup_environment", lambda *a, **kw: nullcontext())
    tools = runpy.run_path(str(Path(__file__).resolve().parents[1] / "mcp_server.py"))
    listing, search = tools["list_docs"], tools["search_filings"]
    monkeypatch.setitem(listing.__globals__, "_ROOT", tmp_path)
    folder = tmp_path / "data"
    folder.mkdir()
    for sub in ("uploads", "notes"):
        (folder / sub).mkdir()
        (folder / sub / "private.md").write_text("潮汐私有", encoding="utf-8")
    (folder / "public.txt").write_text("潮汐公开观测", encoding="utf-8")
    (folder / "other.txt").write_text("潮汐私有", encoding="utf-8")
    monkeypatch.delenv("FINRAG_MCP_PUBLIC_DOCS", raising=False)
    assert "public.txt" not in listing()
    assert "潮汐" not in search("潮汐")
    monkeypatch.setenv("FINRAG_MCP_PUBLIC_DOCS", "public.txt,uploads/private.md,notes/private.md")
    assert "public.txt" in listing()
    assert "private.md" not in listing()
    assert "公开观测" in search("潮汐")
    assert "私有" not in search("潮汐")
    assert "私有" not in search("潮汐", "other.txt")
    monkeypatch.delenv("FINRAG_MCP_PUBLIC_DOCS")
    assert "公开观测" not in search("潮汐")
