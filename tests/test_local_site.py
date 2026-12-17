"""Single-reader deployment and verified Office projections."""

from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pymupdf
import pytest
import yaml

import db
import local_site
from job_state import Pending
from page_coordinates import record
from published_book import Selection, checked, project
from source_identity import digest


def test_local_services_are_separate():
    config = yaml.safe_load((Path(__file__).parents[1] / "compose.zhiye.yml").read_text("utf-8"))
    services = config["services"]
    assert config["name"] == "zhiye"
    assert [k for k, service in services.items() if service.get("ports")] == ["api"]
    assert services["api"]["ports"][0].startswith("127.0.0.1:")
    assert services["api"]["depends_on"]["worker"]["condition"] == "service_healthy"
    assert "DEEPSEEK_API_KEY" not in services["worker"]["environment"]
    assert "books:/catalog" not in services["api"]["volumes"]
    for role in ("api", "worker"):
        assert services[role]["environment"]["DB_NAME"] == "zhiye_local"


def test_local_membership(monkeypatch):
    cur = Mock()
    monkeypatch.setattr(db, "cursor", lambda: nullcontext(cur))
    monkeypatch.setenv("FINRAG_DEMO_USER", "reader")
    cur.fetchone.return_value = ("reader",)
    assert not local_site.eligible(True, "books")
    assert not local_site.eligible(7, "unknown")
    cur.execute.assert_not_called()
    assert local_site.eligible(7, "books")
    cur.fetchone.return_value = ("other",)
    assert not local_site.eligible(7, "books")


def test_catalog_refuses_external_database(monkeypatch):
    monkeypatch.setenv("DB_NAME", "old_data")
    with pytest.raises(RuntimeError):
        local_site.prepare_catalog()


def test_published_table_follows_matching_page():
    source = BytesIO()
    labels = ["Ferry", "Time", "Count", "Dock", "South", "0730", "27", "S1"]
    rows = ["".join(f"<w:tc><w:t>{t}</w:t></w:tc>" for t in row) for row in (labels[:4], labels[4:])]
    with ZipFile(source, "w") as archive:
        archive.writestr("word/document.xml",
                         '<w:tbl xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         + "".join(f"<w:tr>{row}</w:tr>" for row in rows) + "</w:tbl>")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((54, 60), "Welcome")
        pdf.new_page().insert_text((54, 60), " ".join(labels))
        doc = SimpleNamespace(source=source.getvalue(), preview=pdf.tobytes())

    def read(page):
        selection = Selection(doc_id="log.docx", part="structure", page=page)
        return checked(selection, project(doc, selection, "a" * 64))["data"]

    assert read(1)["blocks"] == []
    assert "| South | 0730 | 27 | S1 |" in read(2)["blocks"][0]
    assert read(3) is None
    with pymupdf.open("pdf", stream=doc.preview) as pdf:
        text = pdf[1].get_text()
    chunk = dict(id="c", doc_id="log.docx", text=text, page=2)
    chunk["page_span"] = record(chunk, digest(text), 0, len(text))
    chunk["text"] += "\n" + read(2)["blocks"][0]
    doc.ocr = doc.captions = ()
    doc.chunks = (chunk,)
    choice = Selection(doc_id="log.docx", part="locate", chunk_id="c")
    loc = checked(choice, project(doc, choice, "a" * 64))["data"]
    assert loc["end"] - loc["start"] == len(text)
    chunk["text"] += "altered"
    with pytest.raises(Pending):
        project(doc, choice, "a" * 64)
    doc.preview = None
    with pytest.raises(Pending):
        read(2)
