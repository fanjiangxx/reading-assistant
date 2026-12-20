"""Safety invariants of the explicit Docker recovery drill. No engine required."""
from unittest.mock import Mock

import pytest
import yaml

from tools import rehearse_restore as drill


def configuration():
    cfg = yaml.safe_load((drill.ROOT / "compose.zhiye.yml").read_text("utf8"))
    for service in cfg["services"].values():
        service["volumes"] = [
            {"type": "volume", "source": entry.split(":")[0]} if isinstance(entry, str) else entry
            for entry in service["volumes"]
        ]
    return cfg


def test_only_synthetic_site_and_internal_network():
    for pw in ("fixture-password", ""):
        cfg = drill.isolate(configuration(), pw)
        assert "name" not in cfg
        assert cfg["networks"] == {"default": {"internal": True}}
        assert not any(cfg["volumes"].values())
        for service in cfg["services"].values():
            assert not service.get("ports")
            assert service["pull_policy"] == "never"
            assert service["restart"] == "no"
            assert "build" not in service
        env = cfg["services"]["api"]["environment"]
        assert env["FINRAG_DEMO_PASSWORD"] == pw
        assert not any(env[k] for k in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "FINRAG_MODEL"))


@pytest.mark.parametrize("change", ["bind", "extra-volume", "network", "external-mount"])
def test_refuse_unknown_resources(change):
    cfg = configuration()
    if change == "bind":
        cfg["services"]["worker"]["volumes"][-1]["read_only"] = False
    elif change == "extra-volume":
        cfg["volumes"]["other"] = {}
    elif change == "network":
        cfg["services"]["api"]["network_mode"] = "host"
    else:
        cfg["services"]["api"]["volumes"].append({"type": "volume", "source": "other"})
    with pytest.raises(ValueError, match="Unexpected|Review volume list"):
        drill.isolate(cfg, "")


def test_reject_live_copy_and_foreign_volume(monkeypatch):
    engine = Mock(return_value='{"com.docker.compose.project":"unrelated"}')
    monkeypatch.setattr(drill, "docker", engine)
    site = Mock()
    site.name = "restoretest" + "a" * 20
    site.compose.return_value = "running"
    with pytest.raises(RuntimeError, match="stopped"):
        drill.transfer(site, "holder")
    engine.assert_not_called()
    site.compose.return_value = ""
    with pytest.raises(RuntimeError, match="volume owner"):
        drill.transfer(site, "holder")
    assert engine.call_count == 1
    assert engine.call_args.args[0] == "volume"


@pytest.mark.parametrize("name", ["zhiye", "restoretest", "restoretest" + "a" * 21, "finrag_min_hand"])
def test_refuse_real_or_malformed_project_before_docker(monkeypatch, name):
    engine = Mock()
    monkeypatch.setattr(drill, "docker", engine)
    site = object.__new__(drill.Site)
    site.name = name
    with pytest.raises(ValueError, match="isolated rehearsal"):
        site.compose("down", "--volumes")
    with pytest.raises(ValueError, match="isolated rehearsal"):
        drill.transfer(site, "holder")
    engine.assert_not_called()
