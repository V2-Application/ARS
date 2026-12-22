"""The header bell's list is kept 20 s per user (2026-12-15)."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import approvals  # noqa: E402

A, B = SimpleNamespace(username="a"), SimpleNamespace(username="b")


@pytest.fixture
def reads(monkeypatch):
    """Every real read of the modules, and a clock that can be moved."""
    out, clock = [], SimpleNamespace(now=1000.0)
    monkeypatch.setattr(approvals, "_bell", {})
    monkeypatch.setattr(approvals, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(approvals, "_bell_items", lambda user, scope: out.append(user.username) or [
        {"ID": f"{user.username}-{len(out)}", "KIND": "approve"}])
    return out, clock


def _ids(user, fresh=False):
    r = approvals.inbox(fresh, user, None)
    assert r.message == f"{len(r.data)} waiting for your approval"
    return [x["ID"] for x in r.data]


def test_the_second_tab_gets_the_kept_list(reads):
    out, clock = reads
    assert _ids(A) == ["a-1"]
    clock.now += 19
    assert _ids(A) == ["a-1"] and out == ["a"]
    clock.now += 1
    assert _ids(A) == ["a-2"]


def test_each_user_has_their_own_list(reads):
    out, _ = reads
    assert _ids(A) == ["a-1"] and _ids(B) == ["b-2"] and _ids(A) == ["a-1"]
    assert out == ["a", "b"]


def test_fresh_looks_again_and_is_kept_for_the_next(reads):
    out, _ = reads
    _ids(A)
    assert _ids(A, fresh=True) == ["a-2"] and _ids(A) == ["a-2"] and len(out) == 2


def test_old_lists_are_dropped(reads):
    _, clock = reads
    _ids(A)
    clock.now += 60
    _ids(B)
    assert set(approvals._bell) == {"b"}
