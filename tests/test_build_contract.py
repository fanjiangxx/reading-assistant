"""Offline release checks. No daemon, interpolation from the shell or model loading."""

import json
import re
import runpy
import tomllib
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).absolute().parents[1]
RULES = runpy.run_path(str(ROOT / "tests/build_rules.py"))
COMPOSE = "docker-compose.yml"
TARGET = "/cache/huggingface"
PORTS = {
    "api": ("API_PORT", 8001, 8001),
    "mysql": ("MYSQL_PORT", 3308, 3306),
    "redis": ("REDIS_PORT", 6380, 6379),
}


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "mode", ["swap", "worker", "missing", "fixed", "wrong-container", "network", "db", "redis"]
)
def test_port_guard_rejects_misconfiguration(mode):
    source = read(COMPOSE)
    api = "${API_PORT:-8001}:8001"
    mysql = "${MYSQL_PORT:-3308}:3306"
    corrupt = {
        "swap": source.replace(api, "TEMP_PAIR").replace(mysql, api).replace("TEMP_PAIR", mysql),
        "worker": source.replace("  worker:\n", "  nojob:\n")
        .replace("  api:\n", "  worker:\n")
        .replace("  nojob:\n", "  api:\n"),
        "missing": source.replace("  redis:\n    image:", "  missing:\n    image:"),
        "fixed": source.replace(api, "8001:8001"),
        "wrong-container": source.replace(mysql, mysql[:-4] + "3308"),
        "network": source.replace("  worker:\n", "  worker:\n    network_mode: host\n"),
        "db": source.replace('DB_PORT: "3306"', 'DB_PORT: "3308"'),
        "redis": source.replace("redis://redis:6379/0", "redis://localhost:6380/0"),
    }[mode]
    assert corrupt != source
    guard = runpy.run_path(str(ROOT / "tests/test_doc_contract.py"))["test_host_port_overridable"]
    with patch.object(Path, "read_text", return_value=corrupt), pytest.raises(AssertionError):
        guard()


@pytest.mark.parametrize(
    "values", [(), ("", "", ""), ("18001", "13308", "16380"), ("28001", "23308", "26380")]
)
def test_local_ports(values):
    services = RULES["config"](read(COMPOSE))["services"]
    env = dict(zip((p[0] for p in PORTS.values()), values, strict=True)) if values else {}
    for name, (key, default, internal) in PORTS.items():
        (binding,) = services[name]["ports"]
        local = env.get(key) or str(default)
        assert (
            binding.replace("${" + key + ":-" + str(default) + "}", local)
            == f"127.0.0.1:{local}:{internal}"
        )
    assert not services["worker"].get("ports")


def test_default_cache_is_portable():
    text = read(COMPOSE)
    assert "USERPROFILE" not in text
    root = RULES["config"](text)
    volumes = set()
    for name in ("api", "worker"):
        service = root["services"][name]
        assert service["environment"]["HF_HOME"] == TARGET
        (mount,) = [v for v in service["volumes"] if v.endswith(":" + TARGET)]
        source = mount.split(":")[0]
        assert source == f"{name}_models"
        assert mount == f"{source}:{TARGET}"
        assert source in root["volumes"]
        assert not root["volumes"][source]
        volumes.add(source)
        assert {k: v["condition"] for k, v in service["depends_on"].items()} == {
            "mysql": "service_healthy",
            "redis": "service_healthy",
        }
    assert len(volumes) == 2


@pytest.mark.parametrize("directory", ["", None, r"D:\Model Store\专用", "/srv/model cache"])
def test_bind_override_requires_a_directory(directory):
    override = RULES["config"](read("docker-compose.cache.yml"))["services"]
    assert set(override) == {"api", "worker"}
    for service in override.values():
        (mount,) = service["volumes"]
        assert mount["target"] == TARGET
        assert mount["type"] == "bind"
        assert mount["read_only"] is True
        assert mount["bind"] == {"create_host_path": False}
        assert re.fullmatch(r"\$\{FINRAG_HF_CACHE:\?[^}]+\}", mount["source"])

        def required(value, template=mount["source"]):
            if not value:
                raise ValueError("missing cache directory")
            return re.sub(r"\$\{FINRAG_HF_CACHE:\?[^}]+\}", lambda _: value, template)

        if directory:
            assert required(directory) == directory
        else:
            with pytest.raises(ValueError, match="missing cache"):
                required(directory)


def selected_files():
    rules = [line for line in read(".dockerignore").splitlines() if line and not line.startswith("#")]
    assert rules[0] == "**"
    paths = set()
    for rule in rules[1:]:
        assert re.fullmatch(r"!(?:[\w-]+/)*[\w-]+\.[\w-]+", rule), rule
        name = rule[1:]
        assert name not in paths
        assert (ROOT / name).is_file(), name
        paths.add(name)
    return paths


def test_context_is_explicit():
    paths = selected_files()
    metadata = {"pyproject.toml", "uv.lock", "tools/locked_deps.py"}
    assert {
        "main.py",
        "worker.py",
        "static/index.html",
        "static/app.css",
        "routers/__init__.py",
    } | metadata <= paths
    for p in paths - metadata:
        assert re.fullmatch(
            r"(?:(?:routers/)?\w+\.py|static/(?:js/|css/|answer/)?[\w-]+\.(?:js|css|html)|static/answer/(?:NOTICES\.txt|manifest\.json))",
            p,
        ), p
    bundle = json.loads(read("static/answer/manifest.json"))
    assert paths == metadata | RULES["modules"](ROOT) | RULES["resources"](ROOT, bundle)
    assert {"NOTICES.txt", bundle["entry"], bundle["math"]} <= bundle["files"].keys()
    for file, meta in bundle["files"].items():
        name = "static/answer/" + file
        assert name in paths
        data = (ROOT / name).read_bytes()
        assert len(data) == meta["bytes"]
        assert sha256(data).hexdigest() == meta["sha256"]


def test_runtime_is_separate():
    text = read("Dockerfile")
    assert "COPY . ." not in text
    assert "COPY pyproject.toml uv.lock" in text
    assert "AS cpu-test" in text
    runtime = text.split("AS runtime\n")[-1]
    assert set(re.findall("^COPY (.+)$", runtime, re.M)) == {
        "*.py ./",
        "routers/ ./routers/",
        "static/ ./static/",
    }
    assert "pytest" not in runtime
    assert "node" not in runtime
    assert 'CMD ["python", "main.py"]' in runtime
    assert "EXPOSE 8001" in runtime


def test_dependencies_come_from_one_source():
    docker = read("Dockerfile")
    ci = read(".github/workflows/tests.yml")
    RULES["installations"](docker, ci)
    for text, profile in [(docker, "runtime"), (ci, "minimum")]:
        assert "langchain" not in text
        assert "tools/locked_deps.py " + profile in text
        assert "tools/locked_deps.py constraints" in text
        assert "pip check" in text
    assert "tools/locked_deps.py cpu" in docker
    assert "https://download.pytorch.org/whl/cpu" in docker
    assert "torch.version.cuda" in docker
    assert "python tests/_ci_min_deps_check.py" in ci
    assert "tools/locked_deps.py full" in docker


def profile(name):
    helper = runpy.run_path(str(ROOT / "tools/locked_deps.py"))
    return [Requirement(r) for r in helper["requirements"](ROOT, name)]


def test_profiles_are_distinct():
    minimum, runtime, full = ({r.name for r in profile(n)} for n in ("minimum", "runtime", "full"))
    models = {"torch", "sentence-transformers", "transformers"}
    assert minimum.isdisjoint(models | {"mcp", "pytesseract"})
    assert models | {"pytesseract"} <= runtime
    assert runtime <= full
    assert {"pytest", "pyyaml", "packaging", "ruff", "pygments"} <= minimum & full
    assert {"pytest", "mcp", "ruff"}.isdisjoint(runtime)
    assert "mcp" in full
    required = {
        "markdown-it-py",
        "starlette",
        "redis",
        "httpx",
        "pydantic",
        "uvicorn",
        "langsmith",
        "aiohttp",
        "python-multipart",
    }
    assert required <= minimum & runtime
    exports = runpy.run_path(str(ROOT / "tools/locked_deps.py"))
    assert exports["COMMON"] == required
    assert exports["TEST"] == {"pyyaml", "packaging"}
    assert "pillow" in runtime


def test_requirements_agree_with_lock():
    project = tomllib.loads(read("pyproject.toml"))["project"]
    packages = tomllib.loads(read("uv.lock"))["package"]
    versions = {p["name"]: p["version"] for p in packages if p["name"] != project["name"]}
    helper = runpy.run_path(str(ROOT / "tools/locked_deps.py"))
    supplements = helper["COMMON"] | helper["TEST"] | {"pillow"}
    RULES["lock_graph"](project, packages, supplements)
    declared = project["dependencies"] + project["optional-dependencies"]["dev"]
    expected = {canonicalize_name(Requirement(item).name) for item in declared}
    assert {req.name for req in profile("full")} == expected | supplements | {"torch"}
    constraints = {r.name: str(r.specifier) for r in profile("constraints")}
    (cpu,) = profile("cpu")
    assert cpu.name == "torch"
    assert str(cpu.specifier) == "==" + versions["torch"] + "+cpu"
    assert constraints == {name: "==" + v for name, v in versions.items() if name != "torch"}
    full = {r.name: r for r in profile("full")}
    for raw in project["dependencies"] + project["optional-dependencies"]["dev"]:
        req = Requirement(raw)
        assert versions[canonicalize_name(req.name)] in req.specifier
        assert req == full[req.name]
    for name in ("runtime", "minimum", "full"):
        for req in profile(name):
            if req.name == "torch":
                assert req == cpu
            else:
                assert versions[req.name] in req.specifier


@pytest.mark.parametrize("bad", ["metadata", "range", "registry", "ambiguous", "cpu"])
def test_dependency_drift_blocks_export(bad):
    helper = runpy.run_path(str(ROOT / "tools/locked_deps.py"))
    project = tomllib.loads(read("pyproject.toml"))["project"]
    lock = tomllib.loads(read("uv.lock"))
    package = next(p for p in lock["package"] if p["name"] == "torch")
    if bad == "metadata":
        project["optional-dependencies"]["dev"].clear()
    elif bad == "range":
        project["dependencies"][0] += ",<5"
    elif bad == "registry":
        package["source"] = {"path": "local"}
    elif bad == "ambiguous":
        lock["package"].append(package)
    else:
        package["version"] = "0.0.1"
    with pytest.raises(ValueError, match=".+"):
        helper["validate"](project, lock)
