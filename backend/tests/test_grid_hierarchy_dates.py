"""
Grid Hierarchy save — From is required, then a To date or Continue (no end date);
Continue needs Edit (ACT_GRID_HIER_EDIT), a To date needs Add (…REPORT.CREATE).
No database: _validate runs on a stub context, /save on a stubbed save_changes.
"""
from __future__ import annotations

import os
import sys
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import grid_hierarchy_report as ep  # noqa: E402
from app.services import grid_hierarchy_report as ghr  # noqa: E402

TODAY = date(2026, 11, 3)
CTX = {"by_upper": {"MAJ_CAT": "MAJ_CAT", "RNG_SEG": "RNG_SEG"}, "kinds": {"MAJ_CAT": "KEY", "RNG_SEG": "GRID"}}


def _check(**dates):
    ch = {"maj_cat": "HAND WASH", "column": "RNG_SEG", "value": "1", "old": "0", **dates}
    items, errors = ghr._validate(None, CTX, [ch], "testing", TODAY)
    return items, [e["error"] for e in errors]


@pytest.mark.parametrize("v,expected", [
    (None, False), ("", False), (" ", False), ("N", False), ("no", False), ("0", False), (0, False), (False, False),
    (float("nan"), False), ("Y", True), ("y", True), ("Yes", True), ("1", True), (1, True), (1.0, True), (True, True),
])
def test_continue_cell_reads_y_or_blank(v, expected):
    assert ghr._yes(v) is expected


def test_continue_cell_refuses_anything_else():
    with pytest.raises(ValueError, match="use Y or leave it blank"):
        ghr._yes("maybe")


def test_from_today_with_to_date_changes_now_and_ends():
    items, errors = _check(valid_from="2026-11-03", valid_to="2026-11-30")
    assert not errors
    assert items[0]["now"] and items[0]["from"] == TODAY and items[0]["to"] == date(2026, 11, 30)


def test_from_today_with_continue_changes_now_for_good():
    items, errors = _check(valid_from="2026-11-03", no_end=True)
    assert not errors
    assert items[0]["now"] and items[0]["to"] is None


def test_later_from_with_continue_waits_and_stays():
    items, errors = _check(valid_from="10-11-2026", no_end="Y")
    assert not errors
    assert not items[0]["now"] and items[0]["from"] == date(2026, 11, 10) and items[0]["to"] is None


@pytest.mark.parametrize("dates,msg", [
    ({"valid_to": "2026-11-30"}, "From date is required"),
    ({"no_end": True}, "From date is required"),
    ({"valid_from": "2026-11-02", "valid_to": "2026-11-30"}, "From date 02-11-2026 is already over"),
    ({"valid_from": "2026-11-03"}, "To date is required — or Continue (no end date)"),
    ({"valid_from": "2026-11-03", "no_end": False}, "To date is required"),
    ({"valid_from": "2026-11-03", "valid_to": "2026-11-30", "no_end": True}, "not both"),
    ({"valid_from": "2026-11-10", "valid_to": "2026-11-05"}, "is before From date"),
    ({"valid_from": "2026-11-03", "no_end": "maybe"}, "use Y or leave it blank"),
])
def test_dates_refused(dates, msg):
    items, errors = _check(**dates)
    assert not items
    assert len(errors) == 1 and msg in errors[0]


# ── /save: which right each change needs ─────────────────────────────────

def _user(*actions):
    from app.security.access_registry import code_for
    return SimpleNamespace(username="t", full_name="T", role_codes=["PLANNER"], mobile_no="9000000001",
                           permissions={code_for(ep.PAGE, a) for a in actions})


def _req(**dates):
    return ep.SaveReq(changes=[ep.Change(maj_cat="HAND WASH", column="RNG_SEG", value="1", old="0", **dates)],
                      remarks="testing")


@pytest.fixture
def saved(monkeypatch):
    # a save is submitted for approval (grid_hierarchy_approval.submit) — the rights are checked before it
    calls = []
    monkeypatch.setattr(ep, "get_data_engine", lambda: None)
    monkeypatch.setattr(ep.gha, "submit", lambda engine, changes, *a, **k: calls.append(changes) or {
        "REQ_ID": 1, "APPROVERS": [], "applied": None})
    return calls


def _save(req, user):
    from app.services.rls_scope import UNLIMITED
    return ep.save(req, user, UNLIMITED)


def test_continue_needs_edit(saved):
    with pytest.raises(HTTPException) as e:
        _save(_req(valid_from="2026-11-03", no_end=True), _user("VIEW", "CREATE"))
    assert e.value.status_code == 403 and not saved
    assert "needs the 'Continue (no end date)' permission" in e.value.detail     # the tick's own name
    _save(_req(valid_from="2026-11-03", no_end=True), _user("VIEW", "EDIT"))
    assert saved[0][0]["no_end"] is True


def test_to_date_needs_create(saved):
    with pytest.raises(HTTPException) as e:
        _save(_req(valid_from="2026-11-03", valid_to="2026-11-30"), _user("VIEW", "EDIT"))
    assert e.value.status_code == 403 and not saved
    _save(_req(valid_from="2026-11-03", valid_to="2026-11-30"), _user("VIEW", "CREATE"))
    assert saved[0][0]["valid_to"] == "2026-11-30"


def test_later_from_without_end_now_needs_continue(saved):
    # before: a later From alone was a dated change (Add); now no end date is Continue (Edit)
    with pytest.raises(HTTPException):
        _save(_req(valid_from="2026-11-10", no_end=True), _user("VIEW", "CREATE"))


def test_super_admin_passes_both(saved):
    sa = SimpleNamespace(username="sa", full_name="SA", role_codes=["SUPER_ADMIN"], permissions=set())
    _save(_req(valid_from="2026-11-03", no_end=True), sa)
    _save(_req(valid_from="2026-11-03", valid_to="2026-11-30"), sa)
    assert len(saved) == 2


# ── upload: CONTINUE column and the uploader's rights ────────────────────

class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        return SimpleNamespace(fetchall=lambda: [("HAND WASH", "0"), ("FW_M_SLIPPER", "0"), ("HF_CURTAIN", "0")])


def _upload(monkeypatch, csv, **rights):
    monkeypatch.setattr(ghr, "_exists", lambda conn, t: True)
    monkeypatch.setattr(ghr, "_context", lambda conn: {
        "cols": ["MAJ_CAT", "RNG_SEG"], "col_list": "MAJ_CAT, RNG_SEG", "merge_cols": {}, **CTX})
    monkeypatch.setattr(ghr, "now_ist", lambda: SimpleNamespace(date=lambda: TODAY))
    monkeypatch.setattr(ghr, "save_changes", lambda *a, **k: {})
    engine = SimpleNamespace(connect=_Conn)
    return ghr.parse_upload(engine, csv.encode(), "gh.csv", "", "t", "T", **rights)


CSV = ("MAJ_CAT,RNG_SEG,FROM_DATE,TO_DATE,CONTINUE,REMARKS\n"
       "HAND WASH,1,03-11-2026,30-11-2026,,trial\n"
       "FW_M_SLIPPER,1,10-11-2026,,Y,for good\n"
       "HF_CURTAIN,1,03-11-2026,,,forgot\n")


def test_upload_reads_continue_and_counts(monkeypatch):
    out = _upload(monkeypatch, CSV)
    got = {c["maj_cat"]: (c["valid_from"], c["valid_to"], c["no_end"]) for c in out["changes"]}
    assert got["HAND WASH"] == ("2026-11-03", "2026-11-30", False)
    assert got["FW_M_SLIPPER"] == ("2026-11-10", None, True)
    assert (out["now"], out["later"], out["with_to"], out["continue"]) == (2, 1, 1, 1)


def test_upload_lists_rows_the_role_cannot_save(monkeypatch):
    out = _upload(monkeypatch, CSV, can_continue=False)
    assert [c["maj_cat"] for c in out["changes"]] == ["HAND WASH", "HF_CURTAIN"]
    assert any(e["MAJ_CAT"] == "FW_M_SLIPPER" and "CONTINUE (no end date) is not in your role" in e["error"]
               for e in out["errors"])
    out = _upload(monkeypatch, CSV, can_to=False)
    assert [c["maj_cat"] for c in out["changes"]] == ["FW_M_SLIPPER", "HF_CURTAIN"]
