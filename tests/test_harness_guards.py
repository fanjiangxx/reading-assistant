"""Size and forwarding-function budgets for tracked project code."""

import ast
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", ".agents", ".idea", ".references", "data", "chroma_db",
             "node_modules", "__pycache__", ".pytest_cache", "runs"}
NON_PRODUCT_DIRS = {"tests", "eval", "loadtest"}
FILE_LIMITS = {
    "eval/run_tutor_hard.py": 518,
    "ingest_pdf.py": 580,
    "main.py": 250,
    "session_store.py": 418,
    "static/index.html": 250,
    "tutor_agent.py": 540,
}
FUNCTION_LIMITS = {
    ("eval/embed_ab.py", "main"): 78,
    ("eval/run_baseline.py", "main"): 105,
    ("eval/run_chunk_ablation.py", "main"): 106,
    ("eval/run_retrieval_ablation.py", "main"): 82,
    ("eval/run_tutor_eval.py", "main"): 149,
    ("eval/run_tutor_hard.py", "_judge"): 92,
    ("eval/run_tutor_hard.py", "main"): 254,
    ("pdf_preview.py", "ensure_preview"): 77,
    ("tutor_agent.py", "_make_tools"): 121,
    ("tutor_agent.py", "stream_tutor"): 155,
}
FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _sources():
    for directory, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(set(dirs) - SKIP_DIRS)
        for filename in sorted(files):
            path = Path(directory) / filename
            if path.suffix in {".py", ".html", ".js", ".ps1", ".css"}:
                yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8-sig")


def _functions(node, prefix=""):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (*FUNCTION_NODES, ast.ClassDef)):
            name = f"{prefix}{child.name}"
            if isinstance(child, FUNCTION_NODES):
                yield name, child
            yield from _functions(child, f"{name}.")
        else:
            yield from _functions(child, prefix)


def test_product_size_budgets():
    problems = []
    for name, source in _sources():
        length = len(source.splitlines())
        limit = FILE_LIMITS.get(name, 600 if name.startswith("static/js/") and name.endswith(".js") else 400)
        if length > limit:
            problems.append(f"{name}: {length} > {limit}")
        if not name.endswith(".py"):
            continue
        for qualified, func in _functions(ast.parse(source)):
            length = func.end_lineno - func.lineno + 1
            limit = FUNCTION_LIMITS.get((name, qualified), 75)
            if length > limit:
                problems.append(f"{name}:{qualified}: {length} > {limit}")
    assert not problems, "\n".join(problems)


def _is_passthrough(func):
    registered_routes = {
        f"{owner}.{verb}"
        for owner in ("app", "router")
        for verb in ("get", "post", "put", "delete", "patch", "head", "options")
    }
    if any(isinstance(decorator, ast.Call) and ast.unparse(decorator.func) in registered_routes
           for decorator in func.decorator_list):
        return False
    body = func.body[1:] if ast.get_docstring(func) is not None else func.body
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return False
    call = body[0].value
    if isinstance(call, ast.Await):
        call = call.value
    if not isinstance(call, ast.Call):
        return False
    if isinstance(call.func, ast.Attribute) and not isinstance(call.func.value, ast.Name):
        return False
    positional = [arg.arg for arg in (*func.args.posonlyargs, *func.args.args)]
    keyword = {arg.arg for arg in func.args.kwonlyargs}
    if func.args.vararg:
        positional.append("*" + func.args.vararg.arg)
    forwarded = [ast.unparse(arg) for arg in call.args]
    if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
        receiver = call.func.value.id
        if receiver in {"self", "cls"} and positional[:1] == [receiver]:
            positional.pop(0)
    if func.args.kwarg:
        keyword.add("**" + func.args.kwarg.arg)
    passed_keywords = set()
    for arg in call.keywords:
        value = ast.unparse(arg.value)
        if arg.arg is not None and arg.arg != value:
            return False
        passed_keywords.add(arg.arg or "**" + value)
    remaining = positional[len(forwarded):]
    positional_only = {arg.arg for arg in func.args.posonlyargs}
    if not positional_only.isdisjoint(remaining) or any(name.startswith("*") for name in remaining):
        return False
    return forwarded == positional[:len(forwarded)] and keyword.union(remaining) == passed_keywords


def test_no_empty_product_wrappers():
    offenders = []
    for name, source in _sources():
        if not name.endswith(".py") or Path(name).parts[0] in NON_PRODUCT_DIRS:
            continue
        for qualified, func in _functions(ast.parse(source)):
            if _is_passthrough(func):
                offenders.append(f"{name}:{qualified}")
    assert not offenders, "\n".join(offenders)


def test_wrapper_guard_recognizes_default_arguments_and_router_registration():
    wrappers = ast.parse("""
def forward(value="default"):
    return handle(value)

def keyword_forward(value="default"):
    return handle(value=value)

@router.get("/sample")
def route(value="default"):
    return handle(value)
""").body
    assert _is_passthrough(wrappers[0])
    assert _is_passthrough(wrappers[1])
    assert not _is_passthrough(wrappers[2])
