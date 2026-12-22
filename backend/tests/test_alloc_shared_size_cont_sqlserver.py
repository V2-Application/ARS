"""
Stage B: a size held by 2+ variant articles of one OPT shares the size's CONT
(rule_engine_new._stage_b_split_shared_sizes) — on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_alloc_shared_size_cont_sqlserver.py -v

Everything lives in session temp tables (#...) — nothing persists.

Driver: batch 20261027_154002_835, MW_JKT_FS / 1111107064 ANT_GRY holds two SAP
colours (ANTR_MEL_GRY 006–010, MEL_GRY 021–025) under one CLR. CONT joins on SZ,
so each variant took the full size share: OPT_MBQ 8 → Σ SZ_MBQ 18 at HN60.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import rule_engine_new as rne  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

COLS = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ", "FNL_Q", "CONT", "OPT_MBQ", "OPT_MBQ_WH"]
# The MW_JKT_FS size curve of the driver (M .25, L .3125, XL .1875, 2XL .125, 3XL .125).
CURVE = {"M": 0.25, "L": 0.3125, "XL": 0.1875, "2XL": 0.125, "3XL": 0.125}


@pytest.fixture()
def conn():
    eng = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    with eng.connect() as c:
        c.execute(text("""
            CREATE TABLE #alloc (
                WERKS NVARCHAR(20), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER BIGINT, CLR NVARCHAR(200),
                VAR_ART NVARCHAR(40), SZ NVARCHAR(50), FNL_Q FLOAT, CONT FLOAT,
                OPT_MBQ FLOAT, OPT_MBQ_WH FLOAT, SZ_MBQ FLOAT, SZ_MBQ_WH FLOAT,
                SZ_STK FLOAT, SZ_REQ FLOAT, SZ_REQ_WH FLOAT)"""))
        c.execute(text("CREATE TABLE #gh (MAJ_CAT NVARCHAR(200), SZ_APPLICABLE NVARCHAR(5))"))
        c.commit()
        yield c
    eng.dispose()


def _load(c, rows, gh=()):
    c.execute(text("TRUNCATE TABLE #alloc"))
    c.execute(text("TRUNCATE TABLE #gh"))
    for r in rows:
        c.execute(text(f"INSERT INTO #alloc ({', '.join(COLS)}) VALUES ({', '.join(':' + k for k in COLS)})"),
                  {k: r.get(k) for k in COLS})
    for mc, flag in gh:
        c.execute(text("INSERT INTO #gh VALUES (:m, :f)"), {"m": mc, "f": flag})
    c.commit()


def _read(c):
    return {r.VAR_ART: r for r in c.execute(text(
        "SELECT WERKS, VAR_ART, SZ, CONT, SZ_MBQ, SZ_REQ FROM #alloc ORDER BY VAR_ART")).fetchall()}


def _option(werks="HN60", mc="MW_JKT_FS", ga=1111107064, clr="ANT_GRY", sets=((6, 447.0), (21, 544.0)), mbq=8.0):
    """One OPT whose sizes each come in len(sets) variant articles (suffix
    start, warehouse stock of that colour)."""
    rows = []
    for start, fnl in sets:
        for i, (sz, cont) in enumerate(CURVE.items()):
            rows.append({"WERKS": werks, "MAJ_CAT": mc, "GEN_ART_NUMBER": ga, "CLR": clr,
                         "VAR_ART": f"{ga}{start + i:03d}", "SZ": sz, "FNL_Q": fnl, "CONT": cont,
                         "OPT_MBQ": mbq, "OPT_MBQ_WH": mbq})
    return rows


def test_shared_size_split_by_warehouse_stock(conn):
    _load(conn, _option())
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    for i, (sz, cont) in enumerate(CURVE.items()):
        a, b = got[f"1111107064{6 + i:03d}"], got[f"1111107064{21 + i:03d}"]
        assert a.CONT == pytest.approx(cont * 447 / 991) and b.CONT == pytest.approx(cont * 544 / 991)
        assert a.CONT + b.CONT == pytest.approx(cont)          # the size keeps its share once
    assert sum(r.CONT for r in got.values()) == pytest.approx(1.0)


def test_targets_follow_the_split_share(conn):
    _load(conn, _option())
    rne._stage_b_fill_targets(conn, "#alloc", "ZZ_NO_VAR_GRID")
    before = sum(r.SZ_MBQ for r in _read(conn).values())
    _load(conn, _option())
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    rne._stage_b_fill_targets(conn, "#alloc", "ZZ_NO_VAR_GRID")
    got = _read(conn)
    after = sum(r.SZ_MBQ for r in got.values())
    assert before == 18                                            # 2+3+2+1+1 on each colour
    # ROUND(8 × share) per variant, at least 1 piece (the Stage B floor):
    # M 1+1, L 1+1, XL 1+1, 2XL 1+1, 3XL 1+1
    assert after == 10
    assert all(r.SZ_REQ == r.SZ_MBQ for r in got.values())         # no store stock in the fixture


def test_one_variant_per_size_is_unchanged(conn):
    rows = _option(sets=((1, 1172.0),), clr="JET_BLK")
    _load(conn, rows)
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    assert [got[r["VAR_ART"]].CONT for r in rows] == [r["CONT"] for r in rows]


def test_even_split_without_warehouse_stock(conn):
    _load(conn, _option(sets=((6, 0.0), (21, 0.0))))
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    assert got["1111107064006"].CONT == pytest.approx(0.125) and got["1111107064021"].CONT == pytest.approx(0.125)


def test_other_stores_and_options_keep_their_share(conn):
    rows = _option() + _option(werks="HO31", sets=((6, 447.0),)) + _option(ga=1111107065, sets=((6, 300.0),))
    _load(conn, rows)
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = conn.execute(text(
        "SELECT WERKS, GEN_ART_NUMBER, SUM(CONT) s FROM #alloc GROUP BY WERKS, GEN_ART_NUMBER")).fetchall()
    assert {(r.WERKS, r.GEN_ART_NUMBER): round(r.s, 9) for r in got} == {
        ("HN60", 1111107064): 1.0, ("HO31", 1111107064): 1.0, ("HN60", 1111107065): 1.0}


def test_size_not_applicable_groups_are_left_to_the_renormalize(conn):
    rows = _option(mc="LS_CLUTCHERS")
    _load(conn, rows, gh=[("LS_CLUTCHERS", "N")])
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    assert [got[r["VAR_ART"]].CONT for r in rows] == [r["CONT"] for r in rows]
    # 'Y' or missing from the hierarchy → split
    _load(conn, rows, gh=[("LS_CLUTCHERS", "Y")])
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh")
    assert sum(r.CONT for r in _read(conn).values()) == pytest.approx(1.0)
