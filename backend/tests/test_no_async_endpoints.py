"""No endpoint and no dependency of the app is `async def` (2026-12-15).

FastAPI runs an `async def` endpoint on the event loop: one slow database call in it stops every user, login
included (14-Dec-2026, 16:06 IST: a query on the loop, /health 4-19 s). A plain `def` runs on a worker thread.
The rule is simple on purpose: an endpoint or dependency is a plain `def`. The few that must stay on the loop are
named here, with why."""
from __future__ import annotations

import ast
import inspect
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# on the loop on purpose: no database, no file, no waiting
ALLOWED = {
    "main.root": "fixed answer",
    "main.health_check": "its answer time shows whether the loop is free",
    "main.health_deep": "its database check runs on threads of its own, so it answers when the others are all busy",
}
BLOCKING = re.compile(r"\b(?:db|session|conn|engine|cursor)\.(?:query|execute|commit|connect|begin)\b|get_data_engine\(|"
                      r"get_system_engine\(|SessionLocal\(|time\.sleep|pd\.read_|openpyxl|\bopen\(")


def _is_async(call) -> bool:
    return inspect.iscoroutinefunction(call) or inspect.isasyncgenfunction(call) or \
        inspect.iscoroutinefunction(getattr(call, "__call__", None))


def _walk(dependant):
    if dependant.call is not None:
        yield dependant.call
    for d in dependant.dependencies:
        yield from _walk(d)


def _routes(routes):
    """Every API route, also those FastAPI keeps inside an included router (0.14x: _IncludedRouter)."""
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from _routes(inner.routes)
        elif getattr(r, "dependant", None):
            yield r


def _name(call) -> str:
    f = call if inspect.isfunction(call) else type(call)
    return f"{f.__module__}.{f.__qualname__}"


def test_every_endpoint_and_dependency_is_a_plain_def():
    import main
    routes = list(_routes(main.app.routes))
    assert len(routes) > 800                                     # the whole app is looked at
    bad = {_name(c) for r in routes for c in _walk(r.dependant)
           if _is_async(c) and _name(c).split(".")[0] in ("app", "main") and _name(c) not in ALLOWED}
    assert not bad, ("these run on the event loop and stop every user while they wait; make them a plain `def` "
                     f"(read a file with file.file.read()): {sorted(bad)}")


def test_what_stays_on_the_loop_does_not_block_it():
    """Middleware, error handlers and the allowed routes: no database call, file or sleep in their own code."""
    bad = []
    for p in [ROOT / "main.py", *(ROOT / "app").rglob("*.py")]:
        src = p.read_text(encoding="utf-8")
        if "async def" not in src:
            continue
        for f in ast.walk(ast.parse(src)):
            if isinstance(f, ast.AsyncFunctionDef) and f.name != "lifespan":    # start-up: nobody is served yet
                hit = BLOCKING.search("\n".join(ast.get_source_segment(src, b) or "" for b in f.body))
                if hit:
                    bad.append(f"{p.relative_to(ROOT)}:{f.lineno} {f.name}: {hit.group(0)}")
    assert not bad, bad
