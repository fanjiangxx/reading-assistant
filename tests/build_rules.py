"""Offline contract checks for the supported release inputs, without running them."""

import ast
import builtins
import posixpath
import re
import shlex
import symtable
import sys
import tomllib
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

import yaml
from packaging.requirements import Requirement
from packaging.utils import (
    canonicalize_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        pairs = self.construct_pairs(node, deep=deep)
        result = {}
        for key, value in pairs:
            assert isinstance(key, (str, int)), "invalid mapping key"
            assert key not in result, f"duplicate key at line {node.start_mark.line + 1}"
            result[key] = value
        return result


def config(text):
    try:
        return yaml.load(text, Loader=UniqueLoader)
    except yaml.YAMLError as error:
        raise AssertionError("invalid YAML") from error


def imports(source):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert not node.level, "review new relative imports"
            yield node.module
            if node.module == "routers":
                yield from ("routers." + a.name for a in node.names)


def modules(root):
    # Retain publisher utilities and the legacy backup helper independently of HTTP routing.
    todo = ["main", "worker", "local_site", "legacy_transfer", "legacy_recovery", "file_guard"]
    for entry in todo:
        assert (root / (entry + ".py")).is_file(), entry
    lock = tomllib.loads((root / "uv.lock").read_text("utf8"))
    external = {canonicalize_name(p["name"]) for p in lock["package"]}
    aliases = {
        "PIL": "pillow",
        "bs4": "beautifulsoup4",
        "dotenv": "python-dotenv",
        "jwt": "pyjwt",
        "markdown_it": "markdown-it-py",
    }
    seen = set()
    while todo:
        module = todo.pop()
        path = module.replace(".", "/")
        file = path + ".py"
        if file in seen:
            continue
        if module == "routers":
            seen.add("routers/__init__.py")
            continue
        name = module.partition(".")[0]
        if not (root / file).is_file():
            assert name in sys.stdlib_module_names or canonicalize_name(
                aliases.get(name, name)
            ) in external, module
            continue
        seen.add(file)
        source = (root / file).read_text("utf8")
        if module.startswith("routers."):
            symbols = symtable.symtable(source, file, "exec").get_symbols()
            unbound = {
                s.get_name() for s in symbols
                if s.is_referenced() and not s.is_assigned() and not s.is_imported()
            } - vars(builtins).keys() - {"__file__"}
            assert not unbound, (file, "unbound", sorted(unbound))
        todo.extend(imports(source))
    return seen


class Entry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" and "src" in values:
            self.paths.add(values["src"])
        if tag == "link" and values.get("rel") == "stylesheet":
            self.paths.add(values["href"])


def resources(root, bundle):
    index = "static/index.html"
    page = Entry()
    page.feed((root / index).read_text("utf8"))
    page.close()
    paths = {index, "static/answer/manifest.json"}
    paths.update("static/answer/" + name for name in bundle["files"])
    todo = [(index, src) for src in page.paths]
    while todo:
        origin, url = todo.pop()
        ref = urlsplit(url)
        assert not ref.scheme
        assert not ref.netloc
        name = posixpath.normpath(posixpath.join(posixpath.dirname(origin), ref.path)).removeprefix("/")
        assert name.startswith("static/")
        assert "\\" not in name
        assert "%" not in name
        if name in paths:
            continue
        paths.add(name)
        assert name.endswith((".js", ".css"))
        # Source modules use relative quoted paths, including dynamic import and CSS url().
        text = (root / name).read_text("utf8")
        for _, link in re.findall(r"""(["'])(\.{1,2}/[\w./-]+\.(?:js|css))\1""", text):
            todo.append((name, link))
    return paths


def commands(script):
    for line in script.replace("\\\n", " ").splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|><")
        lexer.whitespace_split = True
        row = []
        for token in lexer:
            if token == "&&":
                assert row
                yield row
                row = []
            else:
                row.append(token)
        if row:
            yield row


def stages(docker):
    stage = None
    groups = {}
    for line in docker.replace("\\\n", " ").splitlines():
        instruction, _, arg = line.strip().partition(" ")
        if instruction.upper() == "FROM":
            image, op, stage = arg.split()
            assert op.upper() == "AS"
            assert stage not in groups
            groups[stage] = (image, [])
        if instruction.upper() == "RUN":
            assert stage in groups
            groups[stage][1].extend(commands(arg))
    assert set(groups) == {"deps", "cpu-test", "runtime"}
    assert groups["cpu-test"][0] == groups["runtime"][0] == "deps"
    return groups


def install_options(argv, profile, outputs):
    flags = set()
    files = {}
    args = iter(argv)
    for key in args:
        if key in ("--no-cache-dir", "--no-deps", "--only-binary=:all:"):
            flags.add(key)
        else:
            key = {"--constraint": "-c", "--requirement": "-r"}.get(key, key)
            assert key in ("-r", "-c", "--index-url")
            assert key not in files
            files[key] = next(args, None)
    assert profile in outputs
    assert files.get("-r") == outputs[profile]
    if profile == "cpu":
        assert {"--no-deps", "--only-binary=:all:"} <= flags
        assert files.get("--index-url") == "https://download.pytorch.org/whl/cpu"
        assert "-c" not in files
    else:
        assert "--no-deps" not in flags
        assert files.get("--index-url") == "https://pypi.org/simple"
        assert "constraints" in outputs
        assert files.get("-c") == outputs["constraints"]


def pipeline(rows, profiles, inherited=None):
    outputs = dict(inherited or {})
    pending = list(profiles)
    checked = False
    for row in rows:
        if row[:2] == ["python", "tools/locked_deps.py"]:
            assert len(row) == 5
            assert row[3] == ">"
            _, _, profile, _, path = row
            assert profile not in outputs
            assert path
            assert path not in outputs.values()
            outputs[profile] = path
        elif row[:4] == ["python", "-m", "pip", "install"]:
            assert pending
            assert not checked
            install_options(row[4:], pending.pop(0), outputs)
        elif row == ["python", "-m", "pip", "check"]:
            assert not pending
            checked = True
        else:
            assert row[0] in ("apt-get", "rm", "node") or row[:2] == ["python", "-c"], row[0]
    assert not pending
    assert checked
    return outputs


def installations(docker, ci):
    groups = stages(docker)
    command = groups["deps"][1][-1]
    assert command[:2] == ["python", "-c"]
    assert len(command) == 3
    probe = ast.parse(command[2]).body
    expected = ast.parse("assert torch.version.cuda is None").body[0]
    assert any(isinstance(node, ast.Import) and any(
        alias.name == "torch" and not alias.asname for alias in node.names
    ) for node in probe)
    assert any(ast.dump(node) == ast.dump(expected) for node in probe)
    outputs = pipeline(groups["deps"][1], ["cpu", "runtime"])
    pipeline(groups["cpu-test"][1], ["full"], outputs)
    assert not groups["runtime"][1]
    steps = config(ci)["jobs"]["checks"]["steps"]
    blocks = [list(commands(step["run"])) for step in steps if "run" in step]
    installers = [
        rows for rows in blocks if any("tools/locked_deps.py" in row or "pip" in row for row in rows)
    ]
    assert len(installers) == 1
    pipeline(installers[0], ["minimum"])
    assert any(["python", "tests/_ci_min_deps_check.py"] in rows for rows in blocks)


def roots(entries):
    return sorted((canonicalize_name(r.name), sorted(r.extras)) for r in map(Requirement, entries))


def edges(rows):
    return sorted((row["name"], sorted(row.get("extra", []))) for row in rows)


def lock_graph(project, packages, extras):
    index = {p["name"]: p for p in packages}
    root = index[project["name"]]
    assert roots(project["dependencies"]) == edges(root["dependencies"])
    assert root["optional-dependencies"].keys() == project["optional-dependencies"].keys()
    for group, items in project["optional-dependencies"].items():
        assert roots(items) == edges(root["optional-dependencies"][group])
    for package in packages:
        groups = [package.get("dependencies", []), *package.get("optional-dependencies", {}).values()]
        for group in groups:
            for row in group:
                assert row["name"] in index, row["name"]
    for name in extras:
        package = index[name]
        expected = (name, Version(package["version"]))
        artifacts = [*package.get("wheels", [])]
        if "sdist" in package:
            artifacts.append(package["sdist"])
        assert artifacts
        for file in artifacts:
            fname = unquote(posixpath.basename(urlsplit(file["url"]).path))
            identity = (
                parse_wheel_filename(fname)[:2]
                if fname.endswith(".whl")
                else parse_sdist_filename(fname)
            )
            assert identity == expected, (fname, expected)
