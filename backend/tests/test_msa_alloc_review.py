"""
MSA vs Alloc review — pure helpers (no database).

PARAMETER buckets, grid discovery and the SQL shape the build relies on.
The SQL itself runs against a real SQL Server in
test_msa_alloc_review_sqlserver.py.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import msa_alloc_review as mar  # noqa: E402
from app.services import business_rules as br  # noqa: E402


@pytest.mark.parametrize("msa,req,expected", [
    (0, 0, "NO REQ"),
    (0, 100, "ZERO STOCK"),
    (50, 0, "EXCESS STK"),
    (4.99, 100, "STK <5%"),
    (5, 100, "STK <=10%"),          # <5% is strict
    (10, 100, "STK <=10%"),
    (10.01, 100, "STK <=20%"),
    (20, 100, "STK <=20%"),
    (50, 100, "STK <=50%"),
    (100, 100, "STK <=100%"),
    (100.01, 100, "EXCESS STK"),
    (6665, 243465, "STK <5%"),      # MW_SWTR_FS, 22-Oct
    (243083, 31322, "EXCESS STK"),  # LS_FACE WIPES, 22-Oct
    (None, None, "NO REQ"),
])
def test_parameter_buckets(msa, req, expected):
    assert mar.parameter_of(msa, req) == expected


def test_parameter_sql_lists_every_bucket_in_order():
    sql = mar.parameter_sql("m", "r")
    labels = re.findall(r"THEN N'([^']+)'", sql)
    assert labels == ["NO REQ", "ZERO STOCK", "EXCESS STK", "STK <5%", "STK <=10%",
                      "STK <=20%", "STK <=50%", "STK <=100%"]
    assert "m < 0.05 * r" in sql and "m <= 0.1 * r" in sql


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_a, **_k):
        return _Rows(self.rows)


def test_list_grids_mj_first_and_single_attribute_only():
    conn = _Conn([
        ("MJ_FAB", '["WERKS", "MAJ_CAT", "FAB"]', 9),
        ("MJ", '["WERKS", "MAJ_CAT"]', 1),
        ("MJ_GEN_ART", '["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]', 12),
        ("MJ_MERGE_RNG_SEG", '["WERKS", "MAJ_CAT", "MERGE_RNG_SEG"]', 2),
    ])
    grids = mar.list_grids(conn)
    assert [g["grid"] for g in grids] == ["MJ", "FAB", "MERGE_RNG_SEG"]
    assert grids[0]["attr"] is None
    assert grids[2]["attr"] == "MERGE_RNG_SEG"


def test_list_grids_adds_mj_when_grid_builder_lacks_it():
    grids = mar.list_grids(_Conn([("MJ_CLR", '["WERKS", "MAJ_CAT", "CLR"]', 3)]))
    assert [g["grid"] for g in grids] == ["MJ", "CLR"]


def _src(parked=False):
    s = mar.Sources(batch_id="B1", listing=mar.LISTING_PARK if parked else mar.LISTING_HIST,
                    listing_status="PARKED" if parked else None,
                    alloc=mar.ALLOC_PARK if parked else mar.ALLOC_HIST,
                    alloc_status="PARKED" if parked else None,
                    msa=mar.MSA_HIST, rem_src="PARKED" if parked else "HISTORY", msa_src="HISTORY")
    return s


MJ = {"grid": "MJ", "attr": None}
FAB = {"grid": "FAB", "attr": "FAB"}


def test_mj_sql_never_groups_by_a_constant():
    for sql in (mar.national_sql(MJ, _src()), mar.store_select_sql(MJ, _src()),
                mar.options_sql(MJ, _src(), False)):
        for gb in re.findall(r"GROUP BY ([^\n]+)", sql):
            assert "N''" not in gb, gb


def test_parked_sources_filter_on_park_status():
    s = _src(parked=True)
    sql = mar.national_sql(FAB, s)
    assert "L.PARK_STATUS = :st_listing" in sql and "A.PARK_STATUS = :st_alloc" in sql
    assert s.bind() == {"bid": "B1", "st_listing": "PARKED", "st_alloc": "PARKED"}


def test_mj_stock_is_raw_stock_and_other_grids_sum_option_stock():
    assert "MAX(CAST(L.[MJ_STK_TTL_ORIG] AS FLOAT))" in mar.store_select_sql(MJ, _src())
    assert "SUM(CAST(ISNULL(L.[STK_TTL], 0) AS FLOAT))" in mar.store_select_sql(FAB, _src())


def test_msa_maps_through_listing_articles_except_clr():
    fab = mar.national_sql(FAB, _src())
    assert "amap AS" in fab and "TRY_CAST(M.GEN_ART_NUMBER AS BIGINT)" in fab
    assert mar.NOT_LISTED in fab
    clr = mar.national_sql({"grid": "CLR", "attr": "CLR"}, _src())
    assert "amap AS" not in clr and "M.[CLR]" in clr


def test_no_alloc_snapshot_still_compiles_to_an_empty_ship_set():
    s = _src()
    s.alloc = None
    sql = mar.store_select_sql(FAB, s)
    assert "WHERE 1 = 0" in sql and "ARS_ALLOC" not in sql


class _FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_a, **_k):
        rows = self.rows

        class _R:
            def fetchall(self):
                return rows
        return _R()


def test_store_names_fall_back_to_short_name_and_drop_na(monkeypatch):
    # vw_master_store: ST_CD, ST_FULL_NM, ST_NM, ZONE, STATE — newer stores carry 'NA'
    monkeypatch.setattr(mar, "_store_cache", {"at": 0.0, "map": {}})
    conn = _FakeConn([("HW25", "BERHAMPORE NEW-V2", "BERHAMPORE", "EAST", "WEST BENGAL"),
                      ("HB80", "NA", "DARBHANGA (LAHERIASARAI)", "NA", "NA")])
    rows = mar.enrich_stores(conn, [{"WERKS": "HW25"}, {"WERKS": "HB80"}, {"WERKS": "ZZ99"}])
    assert rows[0] == {"WERKS": "HW25", "ST_NAME": "BERHAMPORE NEW-V2", "ZONE": "EAST", "STATE": "WEST BENGAL"}
    assert rows[1] == {"WERKS": "HB80", "ST_NAME": "DARBHANGA (LAHERIASARAI)", "ZONE": None, "STATE": None}
    assert rows[2] == {"WERKS": "ZZ99", "ST_NAME": None, "ZONE": None, "STATE": None}


# ---------------------------------------------------------------------------
# When a review is built: on approve, from the page's Generate, never twice at once
# ---------------------------------------------------------------------------
import threading  # noqa: E402
import time  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from fastapi import HTTPException  # noqa: E402


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


class _Engine:
    def connect(self):
        return _Ctx()


class _NoDb:
    def connect(self):
        raise RuntimeError("no database in unit tests")


def _wait_idle(bid, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        with mar._build_lock:
            if bid not in mar._running:
                return True
        time.sleep(0.01)
    return False


@pytest.fixture
def builds(monkeypatch):
    """run_build blocks until released; records every call."""
    monkeypatch.setattr(mar, "_running", set())
    monkeypatch.setattr(mar, "_again", set())
    monkeypatch.setattr(mar, "_engine", lambda: _NoDb())
    gate, calls = threading.Event(), []

    def fake_run(bid, user=None):
        calls.append((bid, user))
        gate.wait(5)
    monkeypatch.setattr(mar, "run_build", fake_run)
    return SimpleNamespace(gate=gate, calls=calls)


def test_schedule_build_starts_once_while_running(builds):
    assert mar.schedule_build("B1", "u")["started"] is True
    again = mar.schedule_build("B1", "u")
    assert again["started"] is False and again["queued"] is False
    builds.gate.set()
    assert _wait_idle("B1")
    assert builds.calls == [("B1", "u")]


def test_schedule_build_again_follows_a_running_build_with_one_more(builds):
    # approve while the parked run's build is still going → one more build after it
    mar.schedule_build("B1", "u")
    assert mar.schedule_build("B1", "auto", again=True)["queued"] is True
    mar.schedule_build("B1", "auto", again=True)     # asked twice: still one more, not two
    builds.gate.set()
    assert _wait_idle("B1")
    assert len(builds.calls) == 2
    assert not mar._again


def test_refresh_build_only_rebuilds_a_batch_that_has_a_review(monkeypatch):
    monkeypatch.setattr(mar, "_engine", lambda: _Engine())
    started = []
    monkeypatch.setattr(mar, "schedule_build", lambda b, u=None, again=False: started.append((b, again)) or {})
    monkeypatch.setattr(mar, "build_status", lambda conn, b: None)
    assert mar.refresh_build("B1", "auto") is None and started == []
    monkeypatch.setattr(mar, "build_status", lambda conn, b: {"STATUS": "FAILED"})
    mar.refresh_build("B1", "auto")
    assert started == [("B1", True)]


@pytest.fixture
def ep(monkeypatch):
    from app.api.v1.endpoints import msa_alloc_review as ep
    monkeypatch.setattr(ep, "get_data_engine", lambda: _Engine())
    monkeypatch.setattr(mar, "ensure_tables", lambda conn: None)
    started = []
    monkeypatch.setattr(mar, "schedule_build",
                        lambda b, u=None, again=False: started.append((b, u)) or
                        {"batch_id": b, "status": "RUNNING", "started": True})
    ep.started = started
    return ep


def _call_build(ep, bid):
    return ep.start_build(ep.BuildBody(batch_id=bid), current_user=SimpleNamespace(username="santosh"))


def test_generate_refuses_a_batch_that_already_has_a_review(ep, monkeypatch):
    monkeypatch.setattr(mar, "build_status", lambda conn, b: {"STATUS": "DONE"})
    with pytest.raises(HTTPException) as e:
        _call_build(ep, "B1")
    assert e.value.status_code == 409 and ep.started == []


def test_generate_refuses_a_purged_snapshot(ep, monkeypatch):
    monkeypatch.setattr(mar, "build_status", lambda conn, b: None)
    monkeypatch.setattr(mar, "resolve_sources", lambda conn, b: SimpleNamespace(listing=None))
    with pytest.raises(HTTPException) as e:
        _call_build(ep, "B1")
    assert e.value.status_code == 400 and ep.started == []


@pytest.mark.parametrize("status", [None, {"STATUS": "FAILED"}])
def test_generate_builds_a_batch_without_a_review(ep, monkeypatch, status):
    monkeypatch.setattr(mar, "build_status", lambda conn, b: status)
    monkeypatch.setattr(mar, "resolve_sources",
                        lambda conn, b: SimpleNamespace(listing="ARS_LISTING_WORKING_PARKED"))
    res = _call_build(ep, " 20261027_154002_835 ")
    assert ep.started == [("20261027_154002_835", "santosh")]
    assert res.data["started"] is True


@pytest.mark.parametrize("result,builds_review", [
    ({"approved_rows": 10}, True),
    ({"already_approved": True}, False),       # a duplicate approve builds nothing
])
def test_approve_builds_the_review(monkeypatch, result, builds_review):
    from app.api.v1.endpoints import listing as lst
    from app.services import parked_history, report_scheduler_service
    monkeypatch.setattr(parked_history, "approve_parked", lambda sid, user: dict(result))
    monkeypatch.setattr(parked_history, "approve_refusal", lambda sid: None)   # R-08 check: may approve
    monkeypatch.setattr(report_scheduler_service, "emit_event", lambda *a, **k: None)
    started = []
    monkeypatch.setattr(mar, "schedule_build", lambda b, u=None, again=False: started.append((b, u, again)))
    # the approve also builds the ALC Report: not stubbed, every test run started the real one (two heavy report
    # procedures) on the database of .env
    from app.services import alc_report
    monkeypatch.setattr(alc_report, "schedule_build", lambda *a, **k: {"started": False})
    out = lst.approve_parked_run("20261027_154002_835", current_user=SimpleNamespace(username="u"))
    assert out["success"] is True
    assert started == ([("20261027_154002_835", "auto", True)] if builds_review else [])


# ---------------------------------------------------------------------------
# Whole pieces: largest remainder
# ---------------------------------------------------------------------------
def test_apportion_whole_pieces_by_largest_remainder():
    from app.services import msa_alloc_fit as fit
    assert fit.apportion(41, [893.0]) == [41]
    got = fit.apportion(10, [6.0, 3.0, 1.0])
    assert got == [6, 3, 1] and sum(got) == 10
    got = fit.apportion(5, [0.4, 0.4, 0.4, 0.4, 0.4, 0.4])      # ties: order decides, total kept
    assert sum(got) == 5 and max(got) == 1
    assert fit.apportion(3, [2.6, 1.3, 0.1]) == [2, 1, 0]
    assert fit.apportion(0, [1.0, 2.0]) == [0, 0] and fit.apportion(4, [0.0, 0.0]) == [0, 0]


# ── Prebuild after the build (Business Rule RPT_REVIEW_PREBUILD) ─────────────
def test_prebuild_off_does_nothing(monkeypatch):
    import app.services.business_rules as br
    from app.services import msa_alloc_review as m
    monkeypatch.setattr(br, "rule_flag", lambda key, default=True: False)
    assert m.prebuild_parts("B1") == {"skipped": True}


def test_prebuild_on_builds_why_sloc_then_fit_biggest_first(monkeypatch):
    import app.services.business_rules as br
    from app.services import msa_alloc_fit, msa_alloc_sloc, msa_alloc_why
    from app.services import msa_alloc_review as m
    monkeypatch.setattr(br, "rule_flag", lambda key, default=True: key == "RPT_REVIEW_PREBUILD")
    calls = []

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def rollback(self): pass

        def execute(self, *a, **k):
            class R:
                def fetchall(self_inner):
                    return [("MC_BIG",), ("MC_SMALL",)]
            return R()

    class Eng:
        def connect(self): return Conn()
    monkeypatch.setattr(m, "_engine", lambda: Eng())
    monkeypatch.setattr(msa_alloc_why, "why_rows", lambda c, b, g, mc: calls.append(("why", b)))
    monkeypatch.setattr(msa_alloc_sloc, "sloc_rows", lambda c, b, g, mc, w: calls.append(("sloc", b)))

    def fit(c, b, mc):
        if mc == "MC_SMALL":
            raise RuntimeError("boom")
        calls.append(("fit", mc))
    monkeypatch.setattr(msa_alloc_fit, "fit_all", fit)
    res = m.prebuild_parts("B1")
    assert calls == [("why", "B1"), ("sloc", "B1"), ("fit", "MC_BIG")]
    assert res["done"] == 3 and res["failed"] == 1


# ---------------------------------------------------------------------------
# One copy of the run (Business Rule RPT_REVIEW_SNAP, 2026-12-14)
# ---------------------------------------------------------------------------
def test_snap_names_are_safe_and_distinct():
    assert mar.snap_name("LISTING", "20261212_103000_507") == "ARS_RPT_MSA_ALLOC_SNAP_LISTING__20261212_103000_507"
    odd = [mar.snap_name("ALLOC", b) for b in ("a-b", "a.b", "a_b", "a b'; DROP TABLE x --")]
    assert len(set(odd)) == 4                                         # odd characters → own name (hash)
    assert all(re.fullmatch(r"ARS_RPT_MSA_ALLOC_SNAP_ALLOC__\w+", n) and len(n) <= 128 for n in odd)
    assert len(mar.snap_name("MSA", "X" * 300)) <= 128


def test_snap_rule_off_by_default_and_its_value_is_the_runs_kept(business_rule):
    assert mar.snap_keep() == 0                                       # no row / ships off → no copy
    business_rule("RPT_REVIEW_SNAP", 6, active=False)
    assert mar.snap_keep() == 0
    business_rule("RPT_REVIEW_SNAP", 4)
    assert mar.snap_keep() == 4
    seed = next(r for r in br.SEED if r[1] == "RPT_REVIEW_SNAP")
    assert (seed[5], seed[6], seed[10], seed[11]) == ("number", "6", 1, 0)   # wired, off by default


def test_sources_on_a_copy_read_every_row_of_the_copy():
    """A copy holds one run (and, for a parked run, only its PARKED rows): no PARK_STATUS filter."""
    s = mar.Sources(batch_id="B", listing=mar.snap_name("LISTING", "B"), alloc=mar.snap_name("ALLOC", "B"),
                    msa=mar.snap_name("MSA", "B"), rem_src="PARKED", alloc_src="PARKED", msa_src="PARKED")
    assert s.where("L", "listing") == "L.SESSION_ID = :bid"
    assert s.where("M", "msa") == "M.SESSION_ID = :bid"
    assert s.bind(mc="M_TEES") == {"bid": "B", "mc": "M_TEES"}
