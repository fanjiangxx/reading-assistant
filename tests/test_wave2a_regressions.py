import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import book_view
import main
import stream_lifecycle
from routers import chat


@pytest.mark.parametrize("route", [chat.ask_api, chat.tutor_api])
def test_rate_limited_request_can_retry(route, monkeypatch):
    checks = []
    def deny(identity):
        checks.append(identity)
        return False, {"retry_after": 1}

    monkeypatch.setattr(stream_lifecycle.rate_limit, "check", deny)
    request = SimpleNamespace(state=SimpleNamespace(user={"id": 1}))
    rid = route.__name__
    for _ in range(2):
        assert [event.event for event in route(request, "??", rid=rid)] == [
            "rate_limited", "done"
        ]
        assert rid not in stream_lifecycle._RID_ACTIVE
    assert len(checks) == 2


@pytest.mark.parametrize("stop", [True, False])
def test_tutor_releases_request_on_interruption(stop, monkeypatch):
    monkeypatch.setattr(stream_lifecycle.rate_limit, "check", lambda _: (True, {}))
    monkeypatch.setattr(stream_lifecycle, "get", lambda _: [])
    monkeypatch.setattr(stream_lifecycle, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(stream_lifecycle, "session_exists", lambda _: True)
    monkeypatch.setattr(chat, "stream_tutor", lambda *args, **kwargs: iter([{"type": "step"}]))
    request = SimpleNamespace(state=SimpleNamespace(user={"id": 1}))
    rid = f"interruption-{stop}"
    stream = chat.tutor_api(request, "??", session_id=rid, rid=rid)
    assert next(stream).event == "phase"
    if stop:
        stream_lifecycle._STOPPED.add(rid)
        assert [event.event for event in stream] == ["done"]
    else:
        stream.close()
    assert rid not in stream_lifecycle._RID_ACTIVE


@pytest.mark.parametrize("path", ["/ask?problem=x", "/tutor?problem=x", "/library", "/stats"])
def test_protected_endpoints_require_auth(path, monkeypatch):
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: None)
    assert TestClient(main.app).get(path).status_code == 401


def test_version_omits_private_configuration(monkeypatch):
    monkeypatch.setattr(main.auth, "status", lambda: {"demo_user": "local", "secret_is_default": True, "enabled": True})
    monkeypatch.setattr(main, "db_status", dict)
    monkeypatch.setattr(main.cache, "status", dict)
    monkeypatch.setattr(stream_lifecycle.rate_limit, "status", dict)
    data = json.loads(main.version().body)
    assert {"project_root", "html_path"}.isdisjoint(data)
    assert data["auth"] == {"enabled": True}


def test_book_stream_uses_ingest_chunk_settings(monkeypatch):
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "120")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "20")
    monkeypatch.setattr(book_view, "_load_units", lambda _: [(1, "?" * 250)])
    assert len(book_view.build_book_stream("example.txt")["locations"]) == 3


def test_table_headers_supply_years_units_and_amounts(monkeypatch):
    import table_calc

    rows = [["项目", "2022年金额", "2021年金额"], ["折旧", "36", "30"]]
    table = SimpleNamespace(extract=lambda: rows, bbox=(0, 10, 100, 40))
    page = SimpleNamespace(find_tables=lambda: SimpleNamespace(tables=[table]),
                           get_text=lambda *a, **k: "单位：万元")
    from contextlib import nullcontext
    from pathlib import Path

    monkeypatch.setattr(table_calc.pymupdf, "open", lambda _: nullcontext([page]))
    monkeypatch.setattr(table_calc, "resolve_doc_path", lambda _: Path("example.pdf"))
    hits, answer = table_calc.cost_table_answer("折旧金额是多少", "example.pdf")
    for value in ("2022", "2021", "万元", "36", "30"):
        assert value in hits[0]["text"]
        assert value in answer


def test_request_lease_deduplicates_active_runs():
    with stream_lifecycle.RunLease("ask", "lease-probe", "", "", "") as first:
        assert first.acquired
        with stream_lifecycle.RunLease("tutor", "lease-probe", "", "", "") as second:
            assert not second.acquired
        assert "lease-probe" in stream_lifecycle._RID_ACTIVE
    assert "lease-probe" not in stream_lifecycle._RID_ACTIVE


def test_tutor_opens_an_authorized_passage(monkeypatch):
    import tutor_agent

    hits = [{"id": "sample-1", "doc_id": "sample.txt", "text": "可阅读的内容", "page": 1}]
    monkeypatch.setattr(tutor_agent, "load_chunks", lambda: hits)
    monkeypatch.setattr(tutor_agent, "book_locate", lambda *_: {"start": 0, "end": 6, "page": 1})
    monkeypatch.setattr(tutor_agent, "book_text", lambda _: {"text": hits[0]["text"]})
    bucket = []
    tool = next(tool for tool in tutor_agent._make_tools(None, bucket, [], ["sample.txt"])
                if tool.name == "open_passage")
    assert hits[0]["text"] in tool.invoke({"chunk_id": "sample-1"})
    assert bucket == hits


def test_table_resolves_a_document_within_data(monkeypatch, tmp_path):
    import table_calc

    document = tmp_path / "sample.pdf"
    document.touch()
    monkeypatch.setattr(table_calc, "_DATA_DIRS", (tmp_path,))
    assert table_calc.resolve_doc_path(document.name) == document.resolve()


def test_recursive_reader_offsets_match_ingested_pieces(monkeypatch):
    from ingest_pdf import split_pieces

    monkeypatch.setenv("FINRAG_CHUNK_MODE", "recursive")
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "60")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "12")
    text = " ".join(f"paragraph-{index:02d}" for index in range(28))
    monkeypatch.setattr(book_view, "_load_units", lambda _: [(1, text)])
    locations = book_view.build_book_stream("sample.txt")["locations"].values()
    assert [text[loc["start"]:loc["end"]] for loc in locations] == split_pieces(text)


@pytest.mark.parametrize("question", [None, "", "  "])
def test_detect_cost_row_handles_empty_questions(question):
    from table_calc import detect_cost_row

    assert detect_cost_row(question) is None


def test_passage_scope_policy_excludes_out_of_scope_metadata():
    from tutor_agent import _passage_hit

    listed = [{"id": "example", "doc_id": "reference-b"}]
    assert _passage_hit(listed, "example", ["reference-a"]) is None
    assert _passage_hit(listed, "example", ["reference-b"]) is listed[0]


def test_table_document_boundary_requires_a_file(monkeypatch, tmp_path):
    import table_calc

    (tmp_path / "catalog").mkdir()
    monkeypatch.setattr(table_calc, "_DATA_DIRS", (tmp_path,))
    assert table_calc.resolve_doc_path("catalog") is None
    assert table_calc.resolve_doc_path("") is None


def test_tutor_open_passage_rejects_out_of_scope_chunk(monkeypatch):
    import tutor_agent

    chunks = [
        {"id": "A_001", "doc_id": "A.epub", "page": 1, "text": "Book A content"},
        {"id": "SECRET_001", "doc_id": "SECRET.pdf", "page": 1, "text": "SECRET_BODY"},
    ]
    monkeypatch.setattr(tutor_agent, "load_chunks", lambda: chunks)

    def fail_read(*_args, **_kwargs):
        raise AssertionError("越权 chunk 不得触发原文读取")

    monkeypatch.setattr(tutor_agent, "book_locate", fail_read)
    monkeypatch.setattr(tutor_agent, "book_text", fail_read)
    bucket: list[dict] = []
    tool = next(
        t
        for t in tutor_agent._make_tools(
            doc_id="A.epub", bucket=bucket, saved=[], doc_ids=["A.epub"]
        )
        if t.name == "open_passage"
    )
    out = tool.invoke({"chunk_id": "SECRET_001"})
    assert "未找到切块" in out
    assert "SECRET_BODY" not in out
    assert "SECRET.pdf" not in out
    assert bucket == []


@pytest.mark.parametrize(
    "bad_doc_id",
    ["../main.py", "..\\main.py", "C:/Windows/win.ini", "sub/a.pdf", "..", "."],
)
def test_table_resolve_doc_path_rejects_traversal(monkeypatch, tmp_path, bad_doc_id):
    import table_calc

    (tmp_path / "main.py").write_text("x", encoding="utf-8")
    data_dir = tmp_path / "data"
    sub_dir = data_dir / "sub"
    sub_dir.mkdir(parents=True)
    (sub_dir / "a.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(table_calc, "_DATA_DIRS", (data_dir,))
    assert table_calc.resolve_doc_path(bad_doc_id) is None
