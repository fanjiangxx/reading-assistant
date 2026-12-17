"""Keep the reviewed source, deployable bytes, and the two delivery surfaces in sync."""

import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from tests.replay_desk import static_files

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "static/answer"
SOURCES = {
    "evidence-model.js": "1944459429a02c9c0d473fc6721c5e9822549d7f4e7255be4ff9aba557f98dad",
    "test_evidence_model.py": "7e9922d79946f3a4df389dd71bc2fee89188e22a17e71dc049b6038c89f9087b",
    "test_evidence_model.mjs": "5e23e11157d17cc82e4c3f3b4135de553636524cba849636eb4770ea5d24a319",
    "answer-tree.js": "a67c33dbf2a4c1a58a4b7578101b4ff817f786e6979ae104b2ae9d468b4c03c8",
    "answer-render.js": "7bd90451a222c12c2ccf36034b90a3d9e219298ecf56e4bfc1ba6f22c4c2c1f8",
    "answer-entry.mjs": "144cf5ee564701595ade0751d29f1ee74d3ae3f892d2854fa32ad462c1bd4064",
    "test_answer_tree.mjs": "347ba74dfd182a83aea56e03ee1b4dfd41bcb3224981ea3bcebebbd1c0ae7faf",
    "test_answer_entry.mjs": "98543d3e0ee2895ebf204d629e2ba9d4d8016995f37d3b83dcdc319b3eb33abb",
    "package.json": "62f77192c5382b696b3b5d5612fa19bd155c979992e9b5401da5507f89104330",
    "build.mjs": "abdc4fbe0da4109e74026f9e617f297d2b31c3b68aff0fa56740d086ee0862bf",
    "package-lock.json": "225683ca1ecb1cd4d387cecbfc91bbb9f6572caef395d0532432e8554903181f",
    "test_answer_build.mjs": "fd233dbe39a55d9777b037906fb3fe4a8d40e4004f202b2123f9379cefd94ee1",
}
ASSETS = {
    "answer-NM6U7OPI.js": "1acc3aeab271c2130aa7eb71c94f60b584818eb470e5ed5bc869bb5b8f8c7843",
    "evidence-model.js": "1944459429a02c9c0d473fc6721c5e9822549d7f4e7255be4ff9aba557f98dad",
    "manifest.json": "901eeba23d7da90bca6b28737666883bfa28396563a04220052fe30d2c5aaa79",
    "NOTICES.txt": "f8675690f6bddd44a3cbb814eca37b97323539bf6f0feece228996a54a023072",
    "part-AYHZPDM5.js": "9dbaaa1b267ebd74b96fc498735a78d76804f1e96e532871291c937cf83694e7",
    "part-MBUL5SJA.js": "049408c617dccce6a7546afd21a31df29e6219b9cce385240f68676d280588c3",
}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def test_signed_source_and_delivery():
    assert {p.name for p in DIST.iterdir()} == ASSETS.keys()
    for folder, pins in [(DIST, ASSETS), (ROOT / "evidence_stage", SOURCES)]:
        for name, expected in pins.items():
            path = folder / name
            assert path.resolve() == path, name
            assert digest(path.read_bytes()) == expected, name
    manifest = json.loads((DIST / "manifest.json").read_bytes())
    assert manifest["lock"] == SOURCES["package-lock.json"]
    assert manifest["files"].keys() == ASSETS.keys() - {"manifest.json"}
    for name, item in manifest["files"].items():
        assert item == {"sha256": ASSETS[name], "bytes": (DIST / name).stat().st_size}
    wrapper = (ROOT / "static/js/answer.js").read_text(encoding="utf-8")
    assert f'import("../answer/{manifest["entry"]}")' in wrapper
    entry = (DIST / manifest["entry"]).read_text(encoding="utf-8")
    assert f'./{manifest["math"]}' in entry
    assert not re.search(r'import\s*\(\s*["\x27]https?:', entry)


def test_real_and_replay_static_routes():
    import main

    client = TestClient(main.app)
    replay = static_files()
    prefix = "/static/answer/"
    assert {k[len(prefix):] for k in replay if k.startswith(prefix)} == ASSETS.keys()
    for name, expected in ASSETS.items():
        url = prefix + name
        response = client.get(url)
        assert response.status_code == 200
        status, mime, body = replay[url]
        assert status == 200
        assert response.content == body
        assert digest(body) == expected
        if name.endswith(".js"):
            assert "javascript" in mime
            assert "javascript" in response.headers["content-type"]
        assert response.headers["cache-control"] == "no-cache"
        assert client.get(url, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    for path in ["package.json", "build.mjs", "junk.js", "answer-tree.js", "module.js.map",
                 "node_modules", "sub/manifest.json", "MANIFEST.JSON", "manifest.json/"]:
        assert prefix + path not in replay
        assert client.get(prefix + path).status_code == 404
