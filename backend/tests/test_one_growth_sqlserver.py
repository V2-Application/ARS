"""
One growth number (business rule LST_ONE_GROWTH) on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_one_growth_sqlserver.py -v

Session #temp tables only — nothing persists. Checks:
  * Part 3.5: OFF gives exactly the old statement's ACS_D (+ ACS_D_BASE = ACS_D,
    ACS_GR = 1); ON gives ACS_D × GR with blank / 0 GR = 1.
  * Part 3.7: the MIX line's ACS_D is the old MAX(ACS_D) when OFF and the
    grown value when ON.
  * Part 4b: PER_OPT_SALE ON equals OFF wherever GR = 1; with GR 1.2 the
    display growth is no longer counted as sale; per-step and single-pass
    expressions agree.
  * Grid Builder: OPT_CNT 101 → 84 for HO20 M_JEANS (840 pcs, 10 a slot,
    GR 1.2); MBQ the same in both modes; GR 1 rows unchanged.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import grid_builder as gb  # noqa: E402
from app.services import listing_opt_calc as oc  # noqa: E402
from app.services import one_growth as og  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

# (ST_CD, MAJ_CAT, ACS_D, ALC_D, DISP_GR_DGR) — store display master stand-in
CALC = [
    ("HO20", "M_JEANS", 10.0, 7.0, 1.2),     # the blueprint example
    ("HN42", "YBW_PYJAMA", 12.0, 14.0, None),  # blank GR → 1
    ("HA13", "M_K_SHIRT_HS", 18.0, 7.0, 0.0),  # 0 → 1
    ("HB01", "L_KURTI_HS", None, 7.0, 1.5),    # no ACS_D → stays NULL (default 18 later)
    ("HC07", "KB_SHORTS", 15.0, 10.0, 1.0),
    ("HD11", "L_TOP", 20.0, 7.0, -2.0),        # nonsense negative GR → 1
]
# listing rows: (WERKS, MAJ_CAT, GEN_ART_NUMBER, OPT_TYPE)
LST = [
    ("HO20", "M_JEANS", 1, "RL"), ("HO20", "M_JEANS", 2, "MIX"), ("HO20", "M_JEANS", 3, "MIX"),
    ("HN42", "YBW_PYJAMA", 4, "TBL"), ("HN42", "YBW_PYJAMA", 5, "MIX"),
    ("HA13", "M_K_SHIRT_HS", 6, "L"),
    ("HB01", "L_KURTI_HS", 7, "MIX"),
    ("HC07", "KB_SHORTS", 8, "TBC"),
    ("HD11", "L_TOP", 9, "RL"),
    ("HZ99", "M_JEANS", 10, "RL"),           # no master row → untouched
]
GROWN = {"HO20": (12.0, 10.0, 1.2), "HN42": (12.0, 12.0, 1.0), "HA13": (18.0, 18.0, 1.0),
         "HB01": (None, None, 1.5), "HC07": (15.0, 15.0, 1.0), "HD11": (20.0, 20.0, 1.0)}


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    yield c
    c.close()
    eng.dispose()


def _run(conn, sql, params=None):
    from app.utils.db_helpers import run_sql
    run_sql(conn, sql, params or {})


def _rows(conn, sql):
    from sqlalchemy import text
    return [tuple(r) for r in conn.execute(text(sql)).fetchall()]


def _calc(conn):
    _run(conn, "IF OBJECT_ID('tempdb..#calc') IS NOT NULL DROP TABLE #calc")
    _run(conn, """CREATE TABLE #calc ([ST_CD] NVARCHAR(20), [MAJ_CAT] NVARCHAR(100),
                  [ACS_D] NVARCHAR(20) NULL, [ALC_D] NVARCHAR(20) NULL, [DISP_GR_DGR] NVARCHAR(20) NULL)""")
    for st, mc, acs, alc, gr in CALC:   # text columns, as in the real master (TRY_CAST everywhere)
        _run(conn, "INSERT INTO #calc VALUES (:s, :m, :a, :l, :g)",
             {"s": st, "m": mc, "a": None if acs is None else str(acs),
              "l": None if alc is None else str(alc), "g": None if gr is None else str(gr)})


def _listing(conn, name):
    _run(conn, f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}")
    _run(conn, f"""CREATE TABLE {name} ([WERKS] NVARCHAR(20), [MAJ_CAT] NVARCHAR(100),
                   [GEN_ART_NUMBER] BIGINT, [OPT_TYPE] NVARCHAR(10), [STK_TTL] FLOAT,
                   [ACS_D] FLOAT NULL, [ALC_D] FLOAT NULL, [ACS_D_BASE] FLOAT NULL, [ACS_GR] FLOAT NULL)""")
    for w, m, g, t in LST:
        _run(conn, f"INSERT INTO {name} ([WERKS],[MAJ_CAT],[GEN_ART_NUMBER],[OPT_TYPE],[STK_TTL]) "
                   "VALUES (:w, :m, :g, :t, 3)", {"w": w, "m": m, "g": g, "t": t})


def _part35(conn, name, sets):
    _run(conn, f"""UPDATE L SET {', '.join(sets + ['L.[ALC_D] = TRY_CAST(C.[ALC_D] AS FLOAT)'])}
                   FROM [{name}] L INNER JOIN [#calc] C WITH (NOLOCK)
                     ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]""")
    return {r[0]: r[1:] for r in _rows(conn, f"SELECT [GEN_ART_NUMBER], [ACS_D], [ACS_D_BASE], [ACS_GR], [ALC_D] FROM {name}")}


def test_part35_off_equals_the_old_statement_and_on_grows(conn):
    _calc(conn)
    calc_cols = ["ST_CD", "MAJ_CAT", "ACS_D", "ALC_D", "DISP_GR_DGR"]
    _listing(conn, "#old"); _listing(conn, "#off"); _listing(conn, "#on")
    old = _part35(conn, "#old", ["L.[ACS_D] = TRY_CAST(C.[ACS_D] AS FLOAT)"])   # main @ dd77ade
    off = _part35(conn, "#off", og.part35_acs_sets("ACS_D", calc_cols, False))
    on = _part35(conn, "#on", og.part35_acs_sets("ACS_D", calc_cols, True))
    werks = {r[2]: r[0] for r in LST}
    for g in old:
        assert off[g][0] == old[g][0] and off[g][3] == old[g][3]          # ACS_D, ALC_D identical
        assert on[g][3] == old[g][3]                                      # ALC_D never grows
        if werks[g] in GROWN:
            assert off[g][1] == old[g][0] and off[g][2] == 1.0            # ACS_D_BASE, ACS_GR
        else:
            assert off[g][:3] == (None, None, None) == on[g][:3]          # no master row
    for g, (acs, base, gr, _alc) in on.items():
        exp = GROWN.get(werks[g])
        if exp:
            assert (None if acs is None else round(acs, 6), base, round(gr, 6)) == exp, werks[g]


def _mix(conn, name, exprs):
    _run(conn, "IF OBJECT_ID('tempdb..#mix_agg') IS NOT NULL DROP TABLE #mix_agg")
    _run(conn, f"""
        SELECT L.[WERKS], L.[MAJ_CAT],
               CAST({exprs['ACS_D']} AS FLOAT) AS [ACS_D],
               CAST({exprs['ACS_D_BASE']} AS FLOAT) AS [ACS_D_BASE],
               CAST({exprs['ACS_GR']} AS FLOAT) AS [ACS_GR],
               SUM(ISNULL(L.[STK_TTL], 0)) AS [STK_TTL]
        INTO #mix_agg
        FROM [{name}] L
        LEFT JOIN [#calc] C WITH (NOLOCK) ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]
        WHERE L.[OPT_TYPE] = 'MIX'
        GROUP BY L.[WERKS], L.[MAJ_CAT]""")
    return {r[0]: r[1:] for r in _rows(conn, "SELECT [WERKS], [ACS_D], [ACS_D_BASE], [ACS_GR], [STK_TTL] FROM #mix_agg")}


def test_mix_line_takes_the_same_acs_d_as_part35(conn):
    _calc(conn); _listing(conn, "#L")
    cc = ["ST_CD", "MAJ_CAT", "ACS_D", "ALC_D", "DISP_GR_DGR"]
    old = _mix(conn, "#L", {"ACS_D": "MAX(TRY_CAST(C.[ACS_D] AS FLOAT))", "ACS_D_BASE": "NULL", "ACS_GR": "NULL"})
    off = _mix(conn, "#L", og.mix_acs_exprs("ACS_D", cc, False))
    on = _mix(conn, "#L", og.mix_acs_exprs("ACS_D", cc, True))
    assert {w: v[0] for w, v in off.items()} == {w: v[0] for w, v in old.items()}
    assert all(v[2] == 1.0 for v in off.values())
    assert round(on["HO20"][0], 6) == 12.0 and on["HO20"][1:3] == (10.0, 1.2) and on["HO20"][3] == 6.0
    assert on["HN42"][:3] == (12.0, 12.0, 1.0)
    assert on["HB01"][0] is None and on["HB01"][2] == 1.5


def test_per_opt_sale(conn):
    # (id, MJ_MBQ, MJ_DISP_Q, ALC_D, ACS_D after Part 3.5 ON, ACS_D_BASE, ACS_GR)
    rows = [
        (1, 1043.0, 840.0, 7.0, 12.0, 10.0, 1.2),   # HO20: sale 35 pcs over 7 days + display 1,008
        (2, 400.0, 300.0, 14.0, 12.0, 12.0, 1.0),
        (3, 0.0, 0.0, 7.0, 18.0, 18.0, 1.0),        # no display → 0
        (4, 50.0, 40.0, 0.0, 20.0, 20.0, 1.0),      # ALC_D 0 → 0
        (5, 60.0, 50.0, 7.0, None, None, None),     # no master row
    ]
    _run(conn, "IF OBJECT_ID('tempdb..#P') IS NOT NULL DROP TABLE #P")
    _run(conn, """CREATE TABLE #P ([ID] INT, [MJ_MBQ] FLOAT, [MJ_DISP_Q] FLOAT, [ALC_D] FLOAT,
                  [ACS_D] FLOAT NULL, [ACS_D_BASE] FLOAT NULL, [ACS_GR] FLOAT NULL)""")
    for r in rows:
        _run(conn, "INSERT INTO #P VALUES (:a,:b,:c,:d,:e,:f,:g)", dict(zip("abcdefg", r)))
    # OFF reads the master ACS_D (= ACS_D_BASE); ON reads the grown one
    off = dict(_rows(conn, f"SELECT [ID], {oc.per_opt_sale_expr('MJ_MBQ', 'MJ_DISP_Q').replace('[ACS_D]', '[ACS_D_BASE]')} FROM #P"))
    step = dict(_rows(conn, f"""SELECT [ID], {og.per_opt_sale_growth_expr(
        "[MJ_MBQ]", "[MJ_DISP_Q]", "[ALC_D]", "ISNULL([ACS_D_BASE], [ACS_D])", "[ACS_GR]")} FROM #P"""))
    single = dict(_rows(conn, f"SELECT L.[ID], {oc.per_opt_sale_expr('MJ_MBQ', 'MJ_DISP_Q', oc.qualified(), True)} FROM #P L"))
    assert step == single
    assert off[1] == 0.35 and step[1] == 0.06          # 203/840×10/7 vs 35/840×10/7
    for i in (2, 3, 4):
        assert step[i] == off[i]                        # GR 1 → same as today
    # OPT_MBQ = ACS_D + rate × ALC_D: a new HO20 design (rate = PER_OPT_SALE)
    assert round(10 + off[1] * 7) == round(12 + step[1] * 7) == 12   # growth counted once
    # an older design on its own sale (1 a day): target +2, as on the blueprint
    assert round(12 + 1 * 7) - round(10 + 1 * 7) == 2


@pytest.fixture
def _temp_aware_col_exists(monkeypatch):
    from sqlalchemy import text

    def col_exists(c, table, col):
        return c.execute(text("SELECT COL_LENGTH(:t, :c)"),
                         {"t": f"tempdb..{table}", "c": col}).scalar() is not None
    monkeypatch.setattr(gb, "_col_exists_in", col_exists)


def _grid(conn):
    _run(conn, "IF OBJECT_ID('tempdb..#g') IS NOT NULL DROP TABLE #g")
    _run(conn, """CREATE TABLE #g ([WERKS] NVARCHAR(20), [MAJ_CAT] NVARCHAR(100),
                  [SAL_PD] NVARCHAR(20), [ALC_D] NVARCHAR(20), [ACS_D] NVARCHAR(20),
                  [DISP_Q] NVARCHAR(20), [DISP_GR_DGR] NVARCHAR(20) NULL,
                  [BGT_SL_GR_DGR] NVARCHAR(20) NULL, [CONT] NVARCHAR(20))""")
    for r in [("HO20", "M_JEANS", "5", "7", "10", "840", "1.2", "1", "1"),
              ("HN42", "YBW_PYJAMA", "2", "14", "12", "360", None, None, "0.5"),
              ("HC07", "KB_SHORTS", "1", "10", "15", "300", "1", "1", "1"),
              ("HA13", "M_K_SHIRT_HS", "1", "7", "0", "100", "1.5", "1", "1")]:   # ACS_D 0 → 0 slots
        _run(conn, "INSERT INTO #g VALUES (:a,:b,:c,:d,:e,:f,:g,:h,:i)", dict(zip("abcdefghi", r)))


def test_grid_builder_slot_count(conn, one_growth_rule, _temp_aware_col_exists):
    _grid(conn)
    assert gb._calculate_grid_columns(conn, "#g") == []
    off = {r[0]: r[1:] for r in _rows(conn, "SELECT [WERKS], [MBQ], [OPT_CNT] FROM #g")}
    one_growth_rule["on"] = True
    _grid(conn)
    assert gb._calculate_grid_columns(conn, "#g") == []
    on = {r[0]: r[1:] for r in _rows(conn, "SELECT [WERKS], [MBQ], [OPT_CNT] FROM #g")}
    assert off["HO20"] == (1043.0, 101.0) and on["HO20"] == (1043.0, 84.0)   # 84 slots of 12
    assert {w: v[0] for w, v in on.items()} == {w: v[0] for w, v in off.items()}   # MBQ unchanged
    assert on["HN42"] == off["HN42"] and on["HC07"] == off["HC07"]               # GR blank / 1
    assert on["HA13"][1] == off["HA13"][1] == 0.0
