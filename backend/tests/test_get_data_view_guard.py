"""
Get Data view guard — a load never breaks a SQL view that reads its table.

20-Nov-2026: the store plant master was reloaded without ID / FEST_STATUS and
VW_MASTER_STORE failed for every reader ("binding errors"). These tests stub the
SQL Server catalog calls (dependents / columns_used / binds / table_columns), so
they run anywhere; the catalog SQL itself was checked read-only on HOPC866 and the
real view file is tested in test_vw_master_store_sqlserver.py.

Covered:
  - a full replace whose new table lacks a column a view reads is refused, the
    view and columns named, and nothing is swapped
  - extra columns are fine; a view that was already broken, a procedure, or a lock
    wait only add notes; no dependents → no check
  - the swap rolls back when its bind test finds a view that no longer compiles
  - an in-place rename of a column a view reads is refused
  - saving a Snowflake view: views_at_risk names the view for replace jobs only,
    and the job's Columns mapping (SN → ID) is taken into account
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import get_data_sync_service as gss  # noqa: E402
from app.services import get_data_view_guard as gvg  # noqa: E402
from app.services.get_data_snowflake import GetDataError  # noqa: E402

T = "GD_SF_STORE_PLANT_MASTER"
STG = f"{T}__STG"
VIEW = {"schema": "dbo", "name": "VW_MASTER_STORE", "type": "V"}
OLD_COLS = {"SN", "ZONE", "REG", "AREA", "ST_FULL_NM", "ST_CD", "ST_NM", "ST_PART", "FEST_STATUS", "ST_TYP",
            "ST_FIX", "AVG_AREA_PER_FIX", "AVG_PSF", "EXCESS_DAYS", "ST_STAT", "STATE", "ST_AREA", "ST_OP_DT",
            "ST_CL_DT", "NO_OF_FLR", "IN_TR_DAYS", "OLD_NEW", "ID", "_GD_RUN_ID", "_GD_LOADED_AT"}
NEW_COLS = (OLD_COLS - {"FEST_STATUS", "ID", "NO_OF_FLR"}) | {"RDC_CD", "RDC_NM", "ZONE_RETAIL", "ACT_ST_AREA",
                                                             "UPDATED_AT"}
# what the 20-Nov view read from the plant master
VIEW_USES = {"ST_FULL_NM", "ZONE", "REG", "AREA", "STATE", "ST_PART", "FEST_STATUS", "ST_TYP", "ST_STAT",
             "OLD_NEW", "ST_OP_DT", "ST_CL_DT", "ST_AREA", "ST_FIX", "AVG_PSF", "EXCESS_DAYS", "_GD_LOADED_AT",
             "ST_CD", "ID"}


class FakeConn:
    def __init__(self, log):
        self.log = log

    def execute(self, stmt, params=None):
        self.log.append(str(stmt))

        class R:
            def fetchall(self_inner):
                return []

            def scalar(self_inner):
                return None
        return R()


class FakeEngine:
    def __init__(self):
        self.log, self.committed, self.rolled_back = [], 0, 0

    @contextmanager
    def connect(self):
        yield FakeConn(self.log)

    @contextmanager
    def begin(self):
        try:
            yield FakeConn(self.log)
        except Exception:
            self.rolled_back += 1
            raise
        self.committed += 1


@pytest.fixture()
def cat(monkeypatch):
    """A stub catalog: deps per table, columns per (view, table), bind errors, table columns."""
    state = {"deps": {T: [dict(VIEW)]}, "uses": {("dbo.VW_MASTER_STORE", T): set(VIEW_USES)},
             "broken": {}, "cols": {T: set(OLD_COLS), STG: set(NEW_COLS)}}
    eng = FakeEngine()
    monkeypatch.setattr(gvg, "get_data_engine", lambda: eng)
    monkeypatch.setattr(gss, "get_data_engine", lambda: eng)
    monkeypatch.setattr(gss, "_drop", lambda t: eng.log.append(f"DROP {t}"))
    monkeypatch.setattr(gss, "_table_exists", lambda c, t: True)
    monkeypatch.setattr(gvg, "dependents", lambda c, t: [dict(d) for d in state["deps"].get(t, [])])
    monkeypatch.setattr(gvg, "columns_used",
                        lambda c, s, n, t: (None if f"{s}.{n}" in state["broken"]
                                            else set(state["uses"].get((f"{s}.{n}", t), set()))))
    monkeypatch.setattr(gvg, "binds", lambda c, s, n: state["broken"].get(f"{s}.{n}"))
    monkeypatch.setattr(gvg, "table_columns", lambda c, t: set(state["cols"].get(t, set())))
    state["engine"] = eng
    return state


# ── full replace ──────────────────────────────────────────────────────────────
def test_20_nov_reload_is_refused(cat):
    recheck, notes, blocked = gvg.check_replace(STG, T)
    assert blocked and "dbo.VW_MASTER_STORE uses FEST_STATUS, ID" in blocked
    assert f"{T} was left unchanged" in blocked and "these columns" in blocked
    assert recheck == ["dbo.VW_MASTER_STORE"] and notes == []


def test_new_view_definition_passes_the_new_layout(cat):
    """The fixed view reads only columns both layouts have, so the MIS layout loads."""
    cat["uses"][("dbo.VW_MASTER_STORE", T)] = VIEW_USES - {"FEST_STATUS", "ID"}
    recheck, notes, blocked = gvg.check_replace(STG, T)
    assert blocked is None and recheck == ["dbo.VW_MASTER_STORE"]


def test_already_broken_view_procedure_and_lock_only_note(cat):
    cat["deps"][T] = [dict(VIEW), {"schema": "dbo", "name": "VW_OLD", "type": "V"},
                      {"schema": "dbo", "name": "USP_X", "type": "P"}]
    cat["broken"]["dbo.VW_MASTER_STORE"] = "lock"
    cat["broken"]["dbo.VW_OLD"] = "Invalid column name 'GONE'. (207)"
    cat["uses"][("dbo.USP_X", T)] = {"FEST_STATUS", "ST_CD"}
    recheck, notes, blocked = gvg.check_replace(STG, T)
    assert blocked is None and recheck == []
    text_ = " | ".join(notes)
    assert "view dbo.VW_MASTER_STORE not checked (a lock was held" in text_
    assert "view dbo.VW_OLD was already failing before this load" in text_
    assert f"procedure dbo.USP_X uses FEST_STATUS, which {T} no longer has" in text_


def test_no_dependents_means_no_check(cat):
    cat["deps"][T] = []
    assert gvg.check_replace(STG, T) == ([], [], None)


def test_guard_steps_aside_when_catalog_query_fails(cat, monkeypatch):
    def boom(c, t):
        raise RuntimeError("permission denied on sys.sql_expression_dependencies")
    monkeypatch.setattr(gvg, "dependents", boom)
    recheck, notes, blocked = gvg.check_replace(STG, T)
    assert blocked is None and recheck == [] and notes and notes[0].startswith("view check skipped")


def test_swap_rolls_back_when_a_view_no_longer_binds(cat, monkeypatch):
    monkeypatch.setattr(gvg, "bind_test", lambda c, views: "dbo.VW_MASTER_STORE: Invalid column name 'ID'. (207)")
    eng = cat["engine"]
    with pytest.raises(GetDataError) as ei:
        gss._swap(STG, T, ["dbo.VW_MASTER_STORE"])
    assert "rolled back" in str(ei.value) and "VW_MASTER_STORE" in str(ei.value)
    assert eng.rolled_back == 1 and eng.committed == 0
    assert f"DROP {T}__OLD" not in eng.log                 # the old table is never dropped


def test_swap_commits_when_views_bind(cat, monkeypatch):
    seen = []
    monkeypatch.setattr(gvg, "bind_test", lambda c, views: seen.append(list(views)))
    eng = cat["engine"]
    gss._swap(STG, T, ["dbo.VW_MASTER_STORE"])
    assert seen == [["dbo.VW_MASTER_STORE"]] and eng.committed == 1 and f"DROP {T}__OLD" in eng.log


def test_before_drop_sees_the_old_table_after_the_commit(cat, monkeypatch):
    """Keep change history compares old and new: after the commit, before the old copy goes — which it always does."""
    monkeypatch.setattr(gvg, "bind_test", lambda c, views: None)
    eng = cat["engine"]
    seen = []

    def compare(old):
        seen.append((old, eng.committed, f"DROP {T}__OLD" in eng.log))
        return "history"
    assert gss._swap(STG, T, None, compare) == "history"
    assert seen == [(f"{T}__OLD", 1, False)] and f"DROP {T}__OLD" in eng.log

    eng.log.clear()

    def boom(old):
        raise RuntimeError("compare failed")
    with pytest.raises(RuntimeError):
        gss._swap(STG, T, None, boom)
    assert f"DROP {T}__OLD" in eng.log


def test_bind_test_reports_first_broken_view(cat):
    cat["broken"]["dbo.V2"] = "Could not use view or function 'V2' because of binding errors. (4413)"
    cat["broken"]["dbo.V3"] = "lock"
    assert gvg.bind_test(FakeConn([]), ["dbo.VW_MASTER_STORE", "dbo.V3", "dbo.V2"]).startswith("dbo.V2: ")
    assert gvg.bind_test(FakeConn([]), ["dbo.VW_MASTER_STORE", "dbo.V3"]) is None
    assert gvg.bind_test(FakeConn([]), []) is None


# ── incremental / append: in-place renames ────────────────────────────────────
def test_rename_of_a_view_column_is_refused(cat):
    msg = gvg.check_renames(T, [("FEST_STATUS", "FEST_RDC")])
    assert msg and "FEST_STATUS → FEST_RDC" in msg and "dbo.VW_MASTER_STORE uses FEST_STATUS" in msg
    assert gvg.check_renames(T, [("NO_OF_FLR", "FLOORS")]) is None      # the view doesn't read it
    assert gvg.check_renames(T, []) is None


def test_planned_renames_matches_rename_in_place_rules():
    have = {"FEST_STATUS": {"name": "FEST_STATUS"}, "ZONE": {"name": "ZONE"}}
    specs = [{"sf_name": "FEST_STATUS", "sql_name": "FEST_RDC"}, {"sf_name": "ZONE", "sql_name": "zone"},
             {"sf_name": "NEW", "sql_name": "NEW"}]
    assert gss._planned_renames(have, specs, None) == [("FEST_STATUS", "FEST_RDC")]
    assert gss._planned_renames(dict(have, FEST_RDC={"name": "FEST_RDC"}), specs, None) == []
    # applied map: the table has the local name from the last run
    have3 = {"STATUS_X": {"name": "STATUS_X"}}
    specs3 = [{"sf_name": "FEST_STATUS", "sql_name": "FEST_RDC"}]
    assert gss._planned_renames(have3, specs3, {"FEST_STATUS": "STATUS_X"}) == [("STATUS_X", "FEST_RDC")]


# ── saving a Snowflake view (Get Data › Views › Validate) ──────────────────────
class _JobRows:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def fetchall(self):
        return self.rows


def _jobs(monkeypatch, cat, rows):
    eng = cat["engine"]

    class JobConn(FakeConn):
        def execute(self, stmt, params=None):
            if "FROM GD_JOB" in str(stmt):
                assert params == {"s": "V2RETAIL.ARS_GETDATA.V_GD_STORE_PLANT_MASTER"}
                return _JobRows(rows)
            return super().execute(stmt, params)

    @contextmanager
    def connect():
        yield JobConn(eng.log)
    monkeypatch.setattr(eng, "connect", connect)


def _job(mode="replace", cmap=None, name="Store plant master"):
    return {"JOB_ID": 36, "JOB_NAME": name, "TARGET_TABLE": T, "LOAD_MODE": mode,
            "COLUMN_MAP": cmap, "APPLIED_COLUMN_MAP": None}


def test_views_at_risk_names_the_view_for_replace_jobs(cat, monkeypatch):
    _jobs(monkeypatch, cat, [_job(), _job(mode="append", name="Append copy")])
    new_cols = [{"name": n} for n in sorted(NEW_COLS - {"_GD_RUN_ID", "_GD_LOADED_AT"})]
    risk = gvg.views_at_risk("v2retail.ars_getdata.v_gd_store_plant_master", new_cols)
    assert risk == [{"job": "Store plant master", "target": T, "view": "dbo.VW_MASTER_STORE",
                     "missing": ["FEST_STATUS", "ID"]}]


def test_views_at_risk_follows_the_jobs_column_map(cat, monkeypatch):
    _jobs(monkeypatch, cat, [_job(cmap='[{"source": "SN", "name": "ID", "load": true}]')])
    new_cols = [{"name": n} for n in sorted(NEW_COLS - {"_GD_RUN_ID", "_GD_LOADED_AT"})]
    risk = gvg.views_at_risk("V2RETAIL.ARS_GETDATA.V_GD_STORE_PLANT_MASTER", new_cols)
    assert risk[0]["missing"] == ["FEST_STATUS"]               # SN → ID covers ID
    keep = new_cols + [{"name": "FEST_STATUS"}]
    assert gvg.views_at_risk("V2RETAIL.ARS_GETDATA.V_GD_STORE_PLANT_MASTER", keep) == []


def test_views_at_risk_without_jobs(cat, monkeypatch):
    _jobs(monkeypatch, cat, [])
    assert gvg.views_at_risk("V2RETAIL.ARS_GETDATA.V_GD_STORE_PLANT_MASTER", [{"name": "X"}]) == []


def test_validate_check_line(monkeypatch):
    from app.services import get_data_snowflake as gsf
    monkeypatch.setattr(gvg, "views_at_risk", lambda fq, cols: [
        {"job": "Store plant master", "target": T, "view": "dbo.VW_MASTER_STORE", "missing": ["FEST_STATUS", "ID"]}])
    [chk] = gsf._local_view_check("V_GD_STORE_PLANT_MASTER", [{"name": "SN"}])
    assert chk["ok"] is False and chk["key"] == "local_views"
    assert "dbo.VW_MASTER_STORE reads FEST_STATUS, ID from GD_SF_STORE_PLANT_MASTER (job Store plant master)" in chk["detail"]
    monkeypatch.setattr(gvg, "views_at_risk", lambda fq, cols: [])
    assert gsf._local_view_check("V_GD_STORE_PLANT_MASTER", [])[0]["ok"] is True

    def boom(fq, cols):
        raise RuntimeError("SQL Server down")
    monkeypatch.setattr(gvg, "views_at_risk", boom)
    assert gsf._local_view_check("V_GD_STORE_PLANT_MASTER", []) == []    # never blocks on its own failure
