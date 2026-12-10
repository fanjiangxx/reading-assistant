"""切块缓存签名：环境变量必须改变签名，否则改 CHUNK_SIZE 会静默读旧块。"""

import json

import store


def test_env_signature_tracks_chunk_switch(monkeypatch):
    monkeypatch.delenv("FINRAG_CHUNK_SIZE", raising=False)
    before = store._env_signature()
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "400")
    after = store._env_signature()
    assert before != after


def test_env_signature_covers_parsers(monkeypatch):
    names = {name for name, _ in store._env_signature()}
    assert {
        "FINRAG_CHUNK_MODE",
        "FINRAG_CHUNK_SIZE",
        "FINRAG_CHUNK_OVERLAP",
        "FINRAG_OCR",
        "FINRAG_VLM_CAPTION",
        "FINRAG_PDF_TABLES",
        "FINRAG_OFFICE_STRUCT",
    } <= names


def test_sig_json_roundtrips_through_json():
    sig = (
        (("/data/a.pdf", 10, 20),),
        (("store.py", 30, 40),),
        (("FINRAG_CHUNK_SIZE", "600"),),
    )
    payload = json.loads(json.dumps(store._sig_json(sig)))
    assert payload == store._sig_json(sig)


def test_code_signature_covers_parsers():
    names = {name for name, _, _ in store._code_signature()}
    assert {"ingest_pdf.py", "ocr.py", "vlm_caption.py", "office_struct.py"} <= names