"""Print pip inputs for the single-version project lock and the Linux CPU image."""

import argparse
import re
import tomllib
from pathlib import Path

# Direct imports and FastAPI form parsing that the project currently gets transitively.
COMMON = {
    "aiohttp",
    "httpx",
    "langsmith",
    "markdown-it-py",
    "pydantic",
    "python-multipart",
    "redis",
    "starlette",
    "uvicorn",
}
TEST = {"packaging", "pyyaml"}
CPU = "2.15.0+cpu"
OMIT_MODELS = {"sentence-transformers", "transformers", "pytesseract"}


def validate(project, lock):
    if lock["version"] != 1 or project["requires-python"] != lock["requires-python"]:
        raise ValueError("Unsupported project lock")
    packages = {p["name"]: p for p in lock["package"]}
    if len(packages) != len(lock["package"]):
        raise ValueError("Expected one locked version per distribution")
    root = packages.pop(project["name"])
    if root["source"] != {"virtual": "."} or root["version"] != project["version"]:
        raise ValueError("Unexpected project metadata")
    expected = {
        None: set(project["dependencies"]),
        "extra == 'dev'": set(project["optional-dependencies"]["dev"]),
    }
    for row in root["metadata"]["requires-dist"]:
        group = expected.get(row.get("marker"))
        extra = "[" + ",".join(row["extras"]) + "]" if row.get("extras") else ""
        requirement = row["name"] + extra + row["specifier"]
        if group is None or requirement not in group or row["name"] not in packages:
            raise ValueError("The project and lock disagree")
        group.remove(requirement)
    if any(expected.values()):
        raise ValueError("Unresolved project dependencies")
    for name, p in packages.items():
        if p["source"] != {"registry": "https://pypi.org/simple"}:
            raise ValueError("Review changed package source")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) or not re.fullmatch(
            r"[0-9][a-z0-9.]*", p["version"]
        ):
            raise ValueError("Review changed lock format")
    if not (COMMON | TEST | {"pillow", "torch"}) <= packages.keys():
        raise ValueError("Incomplete deployment lock")
    if packages["torch"]["version"] != CPU.partition("+")[0]:
        raise ValueError("Verify a new PyTorch CPU release before updating")
    return packages


def requirements(root, profile):
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    packages = validate(project, lock)
    if profile == "constraints":
        return [name + "==" + p["version"] for name, p in sorted(packages.items()) if name != "torch"]
    cpu = "torch==" + CPU
    if profile == "cpu":
        return [cpu]
    if profile not in ("minimum", "runtime", "full"):
        raise ValueError("Unknown install profile")
    deps = set(COMMON)
    for requirement in project["dependencies"]:
        name = re.match(r"[\w-]+", requirement)[0]
        if name == "mcp" and profile != "full":
            continue
        if profile == "minimum":
            if name in OMIT_MODELS:
                continue
            requirement = requirement.replace("fastapi[standard]", "fastapi")
        deps.add(requirement)
    if profile != "runtime":
        deps.update(TEST, project["optional-dependencies"]["dev"])
    if profile != "minimum":
        deps.update({"pillow", cpu})
    return sorted(deps)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["minimum", "runtime", "full", "cpu", "constraints"])
    print(*requirements(Path(__file__).parent.parent, parser.parse_args().profile), sep="\n")
