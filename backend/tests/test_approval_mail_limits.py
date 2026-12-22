"""The approval mails and the bell under a big request (2026-12-15): one Excel per part, none over the cap, and the
bell's reads never wait for a writing run's locks. No database."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.approvals import mail as amail  # noqa: E402


def test_one_excel_per_part_and_none_over_the_cap():
    built, made = [], {}

    def build():
        built.append(1)
        return b"x"
    whole = [amail.excel_once(made, None, 5, "a.xlsx", build) for _ in range(3)]
    part = [amail.excel_once(made, p, 2, "b.xlsx", build) for p in (["MJ", "MK"], ["MK", "MJ"])]
    assert whole == [[("a.xlsx", b"x")]] * 3 and part == [[("b.xlsx", b"x")]] * 2 and len(built) == 2
    assert amail.excel_once({}, None, amail.XLSX_MAX_LINES + 1, "c.xlsx", build) == [] and len(built) == 2
    assert amail.rest_text(amail.XLSX_MAX_LINES, "line") == "every line is in the attached Excel"
    assert "too many for an Excel" in amail.rest_text(amail.XLSX_MAX_LINES + 1, "line")


class _Conn:
    def __init__(self, seen):
        self.seen = seen

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execution_options(self, **k):
        self.seen.append(k)
        return self


def test_bells_do_not_wait_for_locks(monkeypatch):
    from app.api.v1.endpoints import approvals, cont_plan, grid_hierarchy_report as gh
    from app.security import dependencies as deps
    seen = []
    engine = SimpleNamespace(connect=lambda: _Conn(seen))
    user = SimpleNamespace(username="u", role_codes=[], mobile_no="", full_name="U")
    for mod in (approvals, cont_plan, gh):
        monkeypatch.setattr(mod, "get_data_engine", lambda: engine)
    monkeypatch.setattr(deps, "has_access", lambda *a, **k: False)
    read = []
    mod = SimpleNamespace(KEY="X", NAME="X", inbox=lambda conn, u, s: read.append(list(seen)) or [])
    monkeypatch.setattr(approvals.registry, "connectors", lambda: {"X": mod})
    approvals.inbox(True, user, None)
    monkeypatch.setattr(cont_plan, "_list", lambda conn, *a: read.append(list(seen)) or [])
    monkeypatch.setattr(cont_plan.cp, "inbox", lambda *a, **k: [])
    cont_plan.inbox(user, None)
    monkeypatch.setattr(gh, "_has", lambda *a: False)
    monkeypatch.setattr(gh.gha, "list_requests", lambda *a, **k: read.append(list(seen)) or [])
    monkeypatch.setattr(gh.gha, "inbox", lambda *a: [])
    gh.inbox(user)
    level = {"isolation_level": "READ UNCOMMITTED"}
    assert seen == [level] * 3 and read == [[level] * n for n in (1, 2, 3)]      # set before the first read
