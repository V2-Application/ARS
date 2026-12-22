"""
R09 headroom = MJ_MBQ − MJ_STK_TTL for RL, TBC and TBL (2026-11-12).

Before: R09 = MJ_MBQ × <type>_mbq_cap_pct − MJ_STK_TTL, but listing Part 7 had
already written the grown MBQ into MJ_MBQ (378 × 110 % = 416), so the 110 %
cap grew it a second time (416 × 110 % = 457.6). User: "in mj_mbq already
implemented cap%" → no cap on top, same rule for every OPT_TYPE.

Pure tests here; the same expression on a real SQL Server (opt-in
ARS_TEST_MSSQL) — the expression on random rows vs this file's Python mirror,
and _stage_a_apply_rules end to end on a #temp working table.
"""
from __future__ import annotations

import os
import random
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import rule_engine_new as rne  # noqa: E402


def mirror(row):
    """Python mirror of r09_headroom_sql (NULL → 0)."""
    return (row.get("MJ_MBQ") or 0.0) - (row.get("MJ_STK_TTL") or 0.0)


def test_sql_text():
    assert rne.r09_headroom_sql() == "(ISNULL([MJ_MBQ], 0) - ISNULL([MJ_STK_TTL], 0))"
    assert rne.r09_headroom_sql("W.") == "(ISNULL(W.[MJ_MBQ], 0) - ISNULL(W.[MJ_STK_TTL], 0))"


def test_hj28():
    """HJ28 × CLN_TOILET CLEANER, run 20261112_041510_479: MJ_MBQ 416
    (378 × 110 % growth), MJ_STK_TTL 306 → 110 for every type (was 151.6)."""
    assert mirror({"MJ_MBQ": 416.0, "MJ_STK_TTL": 306.0}) == 110.0


# ── real SQL Server (opt-in) ─────────────────────────────────────────────
DSN = os.getenv("ARS_TEST_MSSQL")
sql_only = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


def _rows(n=400, seed=11):
    rnd = random.Random(seed)
    return [{
        "ROW_ID": i,
        "MJ_MBQ": None if rnd.random() < 0.05 else round(rnd.uniform(0, 600), 1),
        "MJ_STK_TTL": None if rnd.random() < 0.05 else round(rnd.uniform(0, 700), 1),
    } for i in range(n)]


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
    """rne._cols for a #temp table (INFORMATION_SCHEMA can't see its name)."""
    from sqlalchemy import text
    return [r[0] for r in conn.execute(text(
        "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID('tempdb..' + :t) "
        "ORDER BY column_id"), {"t": table}).fetchall()]


@sql_only
def test_sql_expression_matches_mirror(sa_conn):
    from sqlalchemy import text
    from app.utils.db_helpers import run_sql
    rows = _rows()
    run_sql(sa_conn, "IF OBJECT_ID('tempdb..#r09') IS NOT NULL DROP TABLE #r09")
    run_sql(sa_conn, "CREATE TABLE #r09 (ROW_ID INT, MJ_MBQ FLOAT NULL, MJ_STK_TTL FLOAT NULL)")
    sa_conn.execute(text("INSERT INTO #r09 VALUES (:ROW_ID, :MJ_MBQ, :MJ_STK_TTL)"), rows)
    got = dict(sa_conn.execute(text(f"SELECT ROW_ID, {rne.r09_headroom_sql('W.')} FROM #r09 W")).fetchall())
    for r in rows:
        assert got[r["ROW_ID"]] == pytest.approx(mirror(r)), r


@sql_only
@pytest.mark.parametrize("pri", [True, False])
def test_stage_a_end_to_end(sa_conn, monkeypatch, pri):
    """_stage_a_apply_rules on a #temp working table with caps 110 / 110 / 110:
    the verdict depends only on MJ_MBQ − MJ_STK_TTL vs 0.5 × ACS_D, whatever
    the OPT_TYPE, the cap sliders or the PRI checks."""
    from sqlalchemy import text
    from app.utils.db_helpers import run_sql
    monkeypatch.setattr(rne, "_cols", _temp_cols)
    run_sql(sa_conn, "IF OBJECT_ID('tempdb..#w') IS NOT NULL DROP TABLE #w")
    run_sql(sa_conn, """
        CREATE TABLE #w (ROW_ID INT, OPT_TYPE NVARCHAR(10), LISTING FLOAT, MSA_FNL_Q FLOAT,
            RL_HOLD_QTY FLOAT, OPT_REQ_WH FLOAT, OPT_REQ_ROD FLOAT, [PRI_CT%] FLOAT, ALLOC_FLAG INT,
            VAR_COUNT FLOAT, VAR_FNL_COUNT FLOAT, MJ_MBQ FLOAT, MJ_MBQ_ORIG FLOAT, MJ_STK_TTL FLOAT,
            ACS_D FLOAT, LISTED_FLAG INT NULL, LISTED_REASON NVARCHAR(500) NULL)""")
    cases = [  # ROW_ID, OPT_TYPE, MJ_MBQ, STK, ACS_D, expect R09 now  (old = MJ_MBQ × 1.1 − STK)
        (1, "TBC", 416, 306, 88, False),   # HJ28: 110 (old 151.6)
        (2, "TBC", 416, 380, 88, True),    # 36   (old 77.6 → listed)
        (3, "TBL", 416, 380, 88, True),    # 36   (old 77.6 → listed)
        (4, "RL",  416, 372, 88, False),   # 44 = 0.5 × 88 → not below
        (5, "RL",  416, 373, 88, True),    # 43
        (6, "TBL", 378, 300, 88, False),   # 78
        (7, "TBL", None, 10, None, True),  # MJ_MBQ NULL → −10 < 0.5
        (8, "TBC", 10, 9.6, None, True),   # ACS_D NULL → threshold 0.5: 0.4
        (9, "MIX", 0, 999, 88, False),     # R09 only for RL / TBC / TBL (MIX gets R02)
    ]
    for c in cases:
        sa_conn.execute(text(
            "INSERT INTO #w VALUES (:id, :ot, 1, 100, 0, 5, 5, 100, 1, 1, 1, :mbq, :mbq, :stk, :acs, NULL, NULL)"),
            {"id": c[0], "ot": c[1], "mbq": c[2], "stk": c[3], "acs": c[4]})
    rne._stage_a_apply_rules(sa_conn, "#w", 0.5, 0, 0.5,
                             pri_ct_check_rl=pri, pri_ct_check_tbc=pri,
                             rl_mbq_cap_pct=110, tbc_mbq_cap_pct=110, tbl_mbq_cap_pct=110)
    got = {r[0]: r[1] or "" for r in sa_conn.execute(
        text("SELECT ROW_ID, LISTED_REASON FROM #w")).fetchall()}
    for c in cases:
        assert ("R09_HEADROOM_TRIVIAL" in got[c[0]]) == c[5], (c, got[c[0]])
