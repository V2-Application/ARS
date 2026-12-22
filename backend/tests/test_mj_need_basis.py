"""
MAJ_CAT need check on the option's need (run setting mj_need_basis, 2026-11-12).

User: "if option need <= 2x left maj_cat need left than allow else skip".
DISPLAY (default) keeps the rule so far — MAJ_CAT need left vs half the
option's display ACS_D (TBL gate: half its OPT_MBQ). OPT_NEED compares with
half the option's own need for its next shipment in:
  * listing R09            (r09_threshold_sql, OPT_REQ)
  * store-broken           (_pre_band_check, _revalidate_after_band 5b)
  * H_MJ_REM in PRI        (_revalidate_after_band 3; MERGE_RNG_SEG stays ACS_D)
  * TBL MJ_REQ gate        (rule_engine_per_opt 5b2)

Driver: HJ28 × CLN_TOILET CLEANER, run 20261112_041510_479 — MAJ_CAT need left
25, display 88; option 1240061685 needs 47 (25 ≥ 23.5 → send), 1240059333
needs 71 (25 < 35.5 → skip). Today both are SKIP_STORE_BROKEN (25 < 44).

Pure pandas tests; the Stage A SQL on a real SQL Server is opt-in
(ARS_TEST_MSSQL), like tests/test_r09_headroom.py.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import rule_engine_new as rne  # noqa: E402
from app.services import rule_engine_pandas as rep  # noqa: E402
from app.services.rule_engine_per_opt import _run_band_per_opt  # noqa: E402

W, MC, RDC = "HJ28", "CLN_TOILET CLEANER", "DW01"
MJ_GRIDS = {"MJ_REQ": {"req_rem": "MJ_REQ_REM", "gh_col": "GH_MJ", "h_rem": "H_MJ_REM", "extras": []}}


# ── setting value ────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw, want", [
    (None, "DISPLAY"), ("", "DISPLAY"), ("display", "DISPLAY"), ("junk", "DISPLAY"),
    ("OPT_NEED", "OPT_NEED"), ("opt_need", "OPT_NEED"), ("Option need", "OPT_NEED"), ("need", "OPT_NEED"),
])
def test_basis_normalised(raw, want):
    assert rne.mj_need_basis_of(raw) == want


def test_request_field_defaults_to_today():
    from app.api.v1.endpoints.listing import GenerateRequest
    base = dict(alloc_type="FRESH", stock_consider_dt="2026-11-12", picking_dt="2026-11-12")
    assert GenerateRequest(**base).mj_need_basis == "DISPLAY"
    assert GenerateRequest(**base, mj_need_basis="opt_need").mj_need_basis == "OPT_NEED"
    assert GenerateRequest(**base, mj_need_basis="whatever").mj_need_basis == "DISPLAY"


def test_r09_threshold_sql():
    assert rne.r09_threshold_sql() == "0.5 * ISNULL(NULLIF([ACS_D],0), 1)"
    assert rne.r09_threshold_sql("DISPLAY", "W.") == "0.5 * ISNULL(NULLIF(W.[ACS_D],0), 1)"
    assert rne.r09_threshold_sql("OPT_NEED") == \
        "0.5 * CASE WHEN ISNULL([OPT_REQ], 0) > 0 THEN [OPT_REQ] ELSE 0 END"


# ── fixtures ─────────────────────────────────────────────────────────────
def _alloc(opts):
    """opts: (GEN_ART, OPT_TYPE, OPT_MBQ, SZ_STK, SHIP_QTY, I_ROD) — one size, CONT 1,
    so the round-r need is r × OPT_MBQ − SZ_STK − SHIP_QTY."""
    rows = []
    for ga, ot, mbq, stk, ship, irod in opts:
        rows.append({
            "WERKS": W, "RDC": RDC, "MAJ_CAT": MC, "GEN_ART_NUMBER": ga, "CLR": "A_MIX",
            "VAR_ART": f"{ga}001", "SZ": "FS", "OPT_TYPE": ot, "IS_NEW": int(ot == "TBL"),
            "I_ROD": float(irod), "OPT_PRIORITY_RANK": 10.0, "ST_RANK": 1.0,
            "OPT_MBQ": float(mbq), "CONT": 1.0, "SZ_MBQ": float(mbq), "SZ_MBQ_WH": float(mbq),
            "SZ_STK": float(stk), "PAK_SZ": 1.0, "FNL_Q": 50000.0, "POOL_CONSUMED": float(ship),
            "SHIP_QTY": float(ship), "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0,
            "ROUND_SHIP": float(ship), "ROUND_HOLD": 0.0, "ALLOC_QTY": float(ship),
            "ALLOC_STATUS": "PENDING", "SKIP_REASON": "", "ALLOC_REMARKS": "",
            "ALLOC_WAVE": "", "ALLOC_ROUND": 0.0,
        })
    return pd.DataFrame(rows)


def _working(opts, mj_rem, acs_d):
    """opts: (GEN_ART, OPT_TYPE); one working row per option."""
    return pd.DataFrame([{
        "WERKS": W, "MAJ_CAT": MC, "GEN_ART_NUMBER": ga, "CLR": "A_MIX", "OPT_TYPE": ot,
        "LISTED_FLAG": 1, "ALLOC_STATUS": "PENDING", "ALLOC_REMARKS": "",
        "MJ_REQ_REM": float(mj_rem), "ACS_D": float(acs_d), "PRI_CT_REM": 100.0,
        "MSA_FNL_Q_REM": 50000.0, "GH_MJ": 1.0, "H_MJ_REM": 1.0, "OPT_PRIORITY_RANK": 10.0,
    } for ga, ot in opts])


# ── option need ──────────────────────────────────────────────────────────
def test_working_opt_need_rounds():
    a = _alloc([("A", "RL", 10, 0, 10, 2), ("B", "TBC", 70, 0, 0, 1)])
    w = _working([("A", "RL"), ("B", "TBC"), ("C", "TBL")], 30, 100)
    # A is the RL band's option: its next round is 2 → 2×10 − 0 − 10 shipped = 10.
    # B (TBC) has not started → round 1 → 70.  C has no size rows → 0.
    assert list(rep._working_opt_need(a, w, "RL", 2)) == [10.0, 70.0, 0.0]
    assert list(rep._working_opt_need(a, w, "TBC", 2)) == [0.0, 70.0 * 2, 0.0]


# ── store-broken before a type ───────────────────────────────────────────
def _hj28():
    a = _alloc([("1240061685", "TBC", 47, 0, 0, 1), ("1240059333", "TBC", 71, 0, 0, 1)])
    a["ROUND_SHIP"] = 0.0
    a["POOL_CONSUMED"] = 0.0
    w = _working([("1240061685", "TBC"), ("1240059333", "TBC")], mj_rem=25, acs_d=88)
    return a, w


def test_pre_band_display_skips_both_like_today():
    a, w = _hj28()
    rep._pre_band_check(a, w, "TBC", True, True)
    assert list(w["ALLOC_STATUS"]) == ["SKIPPED", "SKIPPED"]
    assert all(r.strip() == "SKIP_STORE_BROKEN(mj_rem=25.0);" for r in w["ALLOC_REMARKS"])
    assert set(a["ALLOC_STATUS"]) == {"SKIPPED"}


def test_pre_band_opt_need_sends_47_skips_71():
    a, w = _hj28()
    rep._pre_band_check(a, w, "TBC", True, True, mj_need_basis="OPT_NEED")
    assert list(w["ALLOC_STATUS"]) == ["PENDING", "SKIPPED"]
    assert w["ALLOC_REMARKS"].iloc[1].strip() == "SKIP_STORE_BROKEN(mj_rem=25.0,need=71);"
    assert list(a["ALLOC_STATUS"]) == ["PENDING", "SKIPPED"]


def test_pre_band_opt_need_also_stops_a_need_above_twice_the_left():
    """MAJ_CAT need left 50, display 88 (passes today: 50 ≥ 44), option needs
    120 → 50 < 60 → skipped before the band (the send-all step would have
    skipped it anyway: 50 < half of 120)."""
    a = _alloc([("X", "TBC", 120, 0, 0, 1)])
    a["ROUND_SHIP"] = 0.0
    w = _working([("X", "TBC")], mj_rem=50, acs_d=88)
    rep._pre_band_check(a, w, "TBC", True, True)
    assert w["ALLOC_STATUS"].iloc[0] == "PENDING"
    rep._pre_band_check(a, w, "TBC", True, True, mj_need_basis="OPT_NEED")
    assert w["ALLOC_STATUS"].iloc[0] == "SKIPPED"


# ── after a round: H_MJ_REM and store-broken on the next round's need ───
def _after_rl_round():
    # RL option A shipped 10 in round 1 (I_ROD 2); TBC option B waits (needs 70).
    a = _alloc([("A", "RL", 10, 0, 10, 2), ("B", "TBC", 70, 0, 0, 1)])
    a.loc[a["GEN_ART_NUMBER"] == "B", ["ROUND_SHIP", "POOL_CONSUMED", "ALLOC_QTY"]] = 0.0
    w = _working([("A", "RL"), ("B", "TBC")], mj_rem=40, acs_d=100)   # 40 − 10 shipped = 30 left
    return a, w


def test_revalidate_display():
    a, w = _after_rl_round()
    rep._revalidate_after_band(a, w, MJ_GRIDS, "RL", 1, True, True)
    assert list(w["MJ_REQ_REM"]) == [30.0, 30.0]
    assert list(w["H_MJ_REM"]) == [0.0, 0.0]                  # 30 < 50 for both
    assert w["ALLOC_STATUS"].iloc[0] == "SKIPPED"             # A's round 2 stopped
    assert "SKIP_PRI_BROKEN" in w["ALLOC_REMARKS"].iloc[0]


def test_revalidate_opt_need():
    a, w = _after_rl_round()
    rep._revalidate_after_band(a, w, MJ_GRIDS, "RL", 1, True, True, mj_need_basis="OPT_NEED")
    # A round 2 needs 10 → 30 ≥ 5 → still needs stock, goes on; B needs 70 → 30 < 35.
    assert list(w["H_MJ_REM"]) == [1.0, 0.0]
    assert list(w["PRI_CT_REM"]) == [100.0, 0.0]
    assert w["ALLOC_STATUS"].iloc[0] == "PENDING"


def test_revalidate_store_broken_remark_carries_need():
    a, w = _after_rl_round()
    a.loc[a["GEN_ART_NUMBER"] == "A", "OPT_MBQ"] = 80.0     # round 2: 160 − 0 − 10 = 150
    a.loc[a["GEN_ART_NUMBER"] == "A", "SZ_MBQ"] = 80.0
    # PRI off for RL so store-broken (5b) is the check that fires
    rep._revalidate_after_band(a, w, MJ_GRIDS, "RL", 1, False, True, mj_need_basis="OPT_NEED")
    assert w["ALLOC_STATUS"].iloc[0] == "SKIPPED"
    assert "SKIP_STORE_BROKEN(mj_rem=30.0,need=150);" in w["ALLOC_REMARKS"].iloc[0]


def test_revalidate_leaves_other_primary_grids_on_display():
    a, w = _after_rl_round()
    w["MRS_REQ_REM"], w["GH_MRS"], w["H_MRS_REM"], w["MERGE_RNG_SEG"] = 30.0, 1.0, 1.0, "X"
    a["MERGE_RNG_SEG"] = "X"
    grids = dict(MJ_GRIDS, MRS={"req_rem": "MRS_REQ_REM", "gh_col": "GH_MRS",
                                "h_rem": "H_MRS_REM", "extras": ["MERGE_RNG_SEG"]})
    rep._revalidate_after_band(a, w, grids, "RL", 1, True, True, mj_need_basis="OPT_NEED")
    assert list(w["H_MRS_REM"]) == [0.0, 0.0]                 # 20 < 0.5 × 100 display
    assert list(w["H_MJ_REM"]) == [1.0, 0.0]


# ── TBL gate ─────────────────────────────────────────────────────────────
def _tbl(mj_rem):
    a = _alloc([("T", "TBL", 60, 13, 0, 1)])                  # need this round = 60 − 13 = 47
    for c in ("ROUND_SHIP", "POOL_CONSUMED", "ALLOC_QTY"):
        a[c] = 0.0
    pool = {(RDC, MC, "T", "A_MIX", "T001", "FS"): 500.0}
    return a, pool, {W: float(mj_rem)}


def test_tbl_gate_display_needs_half_opt_mbq():
    a, pool, mj = _tbl(25)                                    # 25 < 0.5 × 60
    _run_band_per_opt(a, pool, "TBL", 1, size_threshold=0, min_size_count=0, mj_req_rem_dict=mj)
    assert a["SKIP_REASON"].iloc[0] == "TBL_MJ_REQ_GATE_FAIL"
    assert a["SHIP_QTY"].sum() == 0


def test_tbl_gate_opt_need_sends_the_whole_option():
    a, pool, mj = _tbl(25)                                    # 25 ≥ 0.5 × 47
    _run_band_per_opt(a, pool, "TBL", 1, size_threshold=0, min_size_count=0, mj_req_rem_dict=mj,
                      mj_need_basis="OPT_NEED")
    assert a["SHIP_QTY"].sum() == 47
    assert "MBQ_CAP_OVERSHOOT(TBL" in a["ALLOC_REMARKS"].iloc[0]
    assert mj[W] == pytest.approx(25 - 47)                    # next TBL option in HJ28 is skipped


def test_tbl_gate_opt_need_still_skips_above_twice():
    a, pool, mj = _tbl(23)                                    # 23 < 23.5
    _run_band_per_opt(a, pool, "TBL", 1, size_threshold=0, min_size_count=0, mj_req_rem_dict=mj,
                      mj_need_basis="OPT_NEED")
    assert a["SKIP_REASON"].iloc[0] == "TBL_MJ_REQ_GATE_FAIL"
    assert "need=47," in a["ALLOC_REMARKS"].iloc[0]


# ── listing R09 on a real SQL Server (opt-in) ───────────────────────────
DSN = os.getenv("ARS_TEST_MSSQL")
sql_only = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


@pytest.fixture(scope="module")
def sa_conn():
    from sqlalchemy import create_engine
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    try:
        with eng.connect() as c:
            yield c
    finally:
        eng.dispose()           # close the session now, not whenever the garbage collector gets to it


def _temp_cols(conn, table):
    from sqlalchemy import text
    return [r[0] for r in conn.execute(text(
        "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID('tempdb..' + :t) "
        "ORDER BY column_id"), {"t": table}).fetchall()]


@sql_only
@pytest.mark.parametrize("basis", ["DISPLAY", "OPT_NEED"])
def test_stage_a_r09_basis(sa_conn, monkeypatch, basis):
    from sqlalchemy import text
    from app.utils.db_helpers import run_sql
    monkeypatch.setattr(rne, "_cols", _temp_cols)
    run_sql(sa_conn, "IF OBJECT_ID('tempdb..#w2') IS NOT NULL DROP TABLE #w2")
    run_sql(sa_conn, """
        CREATE TABLE #w2 (ROW_ID INT, OPT_TYPE NVARCHAR(10), LISTING FLOAT, MSA_FNL_Q FLOAT,
            RL_HOLD_QTY FLOAT, OPT_REQ_WH FLOAT, OPT_REQ_ROD FLOAT, [PRI_CT%] FLOAT, ALLOC_FLAG INT,
            VAR_COUNT FLOAT, VAR_FNL_COUNT FLOAT, MJ_MBQ FLOAT, MJ_MBQ_ORIG FLOAT, MJ_STK_TTL FLOAT,
            ACS_D FLOAT, OPT_REQ FLOAT NULL, LISTED_FLAG INT NULL, LISTED_REASON NVARCHAR(500) NULL)""")
    cases = [  # ROW_ID, OPT_TYPE, MJ_MBQ, STK, ACS_D, OPT_REQ, R09 on DISPLAY, R09 on OPT_NEED
        (1, "TBC", 416, 306, 88, 47, False, False),   # headroom 110
        (2, "TBC", 416, 380, 88, 47, True, False),    # 36: < 44, ≥ 23.5
        (3, "TBL", 416, 380, 88, 72, True, False),    # 36 = 0.5 × 72 → not below
        (4, "RL",  416, 380, 88, 73, True, True),     # 36 < 36.5
        (5, "RL",  416, 340, 88, 200, False, True),   # 76 ≥ 44, < 100
        (6, "TBL", 416, 420, 88, None, True, True),   # −4 < 0 (no need: threshold 0)
        (7, "TBL", 416, 416, 88, 0, True, False),     # 0, need 0 → not below 0
    ]
    for c in cases:
        sa_conn.execute(text(
            "INSERT INTO #w2 VALUES (:id, :ot, 1, 100, 0, 5, 5, 100, 1, 1, 1, :mbq, :mbq, :stk, :acs, :req, NULL, NULL)"),
            {"id": c[0], "ot": c[1], "mbq": c[2], "stk": c[3], "acs": c[4], "req": c[5]})
    rne._stage_a_apply_rules(sa_conn, "#w2", 0.5, 0, 0.5, pri_ct_check_rl=True, pri_ct_check_tbc=True,
                             mj_need_basis=basis)
    got = {r[0]: r[1] or "" for r in sa_conn.execute(
        text("SELECT ROW_ID, LISTED_REASON FROM #w2")).fetchall()}
    for c in cases:
        want = c[6] if basis == "DISPLAY" else c[7]
        assert ("R09_HEADROOM_TRIVIAL" in got[c[0]]) == want, (basis, c, got[c[0]])
