import hashlib
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from tools import prepare_model as model

FILES = {"config.json": hashlib.sha256(b"config").hexdigest(), "nested/data": hashlib.sha256(b"data").hexdigest()}


def test_publish_only_verified_snapshot_and_reuse_offline(tmp_path, monkeypatch):
    target = tmp_path / "模型 目录"
    remote = Mock(side_effect=[BytesIO(b"config"), BytesIO(b"data")])
    monkeypatch.setattr(model, "urlopen", remote)
    model.prepare(target, FILES)
    model.prepare(target, FILES)
    assert remote.call_count == 2
    assert (target / "nested/data").read_bytes() == b"data"
    (target / "config.json").write_bytes(b"user")
    with pytest.raises(ValueError, match="config.json"):
        model.prepare(target, FILES)
    assert (target / "config.json").read_bytes() == b"user"
    assert remote.call_count == 2


def test_offline_check_and_partial_download_never_publish(tmp_path, monkeypatch):
    target = tmp_path / "model"
    remote = Mock(side_effect=[BytesIO(b"config"), BytesIO(b"bad")])
    monkeypatch.setattr(model, "urlopen", remote)
    with pytest.raises(ValueError, match="config.json"):
        model.prepare(target, FILES, check=True)
    remote.assert_not_called()
    with pytest.raises(ValueError, match="nested/data"):
        model.prepare(target, FILES)
    assert not target.exists()


def test_failed_download_is_bounded_and_reports_filename(tmp_path, monkeypatch):
    remote = Mock(side_effect=HTTPError("url", 503, "unavailable", {}, None))
    monkeypatch.setattr(model, "urlopen", remote)
    monkeypatch.setattr(model.time, "sleep", Mock())
    with pytest.raises(ValueError, match=r"config.json.*HTTP 503"):
        model.prepare(tmp_path / "model", FILES)
    assert remote.call_count == 3
    assert not list(tmp_path.iterdir())
