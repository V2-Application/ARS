"""
[L-7 DAYS SALE-Q] *= LW_ACT_SL_GR_DGR on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_grid_lw_growth_sqlserver.py -v

_apply_lw_sale_growth is run on a synthetic article grid (the prod repro row
HU54 / CLN_TOILET CLEANER with LW 0.1, plus LW 1 / NULL / 0, a fractional
LW and NULL / 0 sale) and must give the expected values, and the same table
as the pre-change inline UPDATE (main @ af4c993, _calculate_grid_columns)
that the MAJ-grain grids ran. Session temp tables only — nothing persists.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import grid_builder as gb  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

SALE = "L-7 DAYS SALE-Q"
# (WERKS, MAJ_CAT, GEN_ART_NUMBER, L-7, LW, expected L-7 after growth)
ROWS = [
    ("HU54", "CLN_TOILET CLEANER", 1240061685, 184.0, 0.1, 18.4),   # prod repro: 18.4 / 7 = 2.63 a day
    ("HU54", "CLN_TOILET CLEANER", 1240061686, 50.0, 1.0, 50.0),
    ("HA13", "M_K_SHIRT_HS", 1100000001, 33.333, None, 33.33),       # NULL → 1
    ("HA13", "M_K_SHIRT_HS", 1100000002, 12.0, 0.0, 12.0),           # 0 → 1
    ("HA13", "M_K_SHIRT_HS", 1100000003, 7.0, 1.25, 8.75),
    ("HO52", "L_KURTI_HS", 1200000001, None, 2.0, 0.0),              # NULL sale → 0, as before
    ("HO52", "L_KURTI_HS", 1200000002, 0.0, 3.0, 0.0),
]

# The pre-change inline statement (main @ af4c993, grid_builder.py:1167-1171).
LEGACY_SQL = """
                UPDATE [{out_table}] SET [{_sale_q_col}] = ROUND(
                    ISNULL(TRY_CAST([{_sale_q_col}] AS FLOAT), 0)
                    * CASE WHEN ISNULL(TRY_CAST([LW_ACT_SL_GR_DGR] AS FLOAT), 0) = 0 THEN 1
                           ELSE TRY_CAST([LW_ACT_SL_GR_DGR] AS FLOAT) END, 2)
            """


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    yield c
    c.close()
    eng.dispose()


@pytest.fixture(autouse=True)
def _temp_aware_col_exists(monkeypatch):
    # INFORMATION_SCHEMA does not list #temp tables by their plain name.
    from sqlalchemy import text

    def col_exists(c, table, col):
        return c.execute(text("SELECT COL_LENGTH(:t, :c)"),
                         {"t": f"tempdb..{table}", "c": col}).scalar() is not None
    monkeypatch.setattr(gb, "_col_exists_in", col_exists)


def _make(conn, name, with_lw=True):
    from app.utils.db_helpers import run_sql
    run_sql(conn, f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}")
    run_sql(conn, f"""CREATE TABLE {name} ([WERKS] NVARCHAR(20), [MAJ_CAT] NVARCHAR(100),
                     [GEN_ART_NUMBER] BIGINT, [{SALE}] FLOAT NULL
                     {', [LW_ACT_SL_GR_DGR] FLOAT NULL' if with_lw else ''})""")
    for w, m, g, l7, lw, _ in ROWS:
        cols = f"[WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [{SALE}]" + (", [LW_ACT_SL_GR_DGR]" if with_lw else "")
        vals = ":w, :m, :g, :l7" + (", :lw" if with_lw else "")
        run_sql(conn, f"INSERT INTO {name} ({cols}) VALUES ({vals})",
                {"w": w, "m": m, "g": g, "l7": l7, "lw": lw})


def _sale(conn, name):
    from sqlalchemy import text
    return {r[0]: r[1] for r in conn.execute(text(
        f"SELECT [GEN_ART_NUMBER], [{SALE}] FROM {name}"))}


def test_growth_values(conn):
    _make(conn, "#g")
    assert gb._apply_lw_sale_growth(conn, "#g") == []
    got = _sale(conn, "#g")
    for _, _, g, _, _, want in ROWS:
        assert got[g] == pytest.approx(want, abs=1e-9), g
    assert round(got[1240061685] / 7, 2) == 2.63


def test_growth_equals_the_pre_change_inline_update(conn):
    from app.utils.db_helpers import run_sql
    from sqlalchemy import text
    _make(conn, "#g_new")
    _make(conn, "#g_old")
    gb._apply_lw_sale_growth(conn, "#g_new")
    run_sql(conn, LEGACY_SQL.format(out_table="#g_old", _sale_q_col=SALE))
    for a, b in (("#g_new", "#g_old"), ("#g_old", "#g_new")):
        diff = conn.execute(text(f"SELECT COUNT(*) FROM (SELECT * FROM {a} EXCEPT SELECT * FROM {b}) d")).scalar()
        assert diff == 0, f"{a} has {diff} rows not in {b}"


def test_no_lw_column_leaves_sale_untouched(conn):
    _make(conn, "#g_nolw", with_lw=False)
    before = _sale(conn, "#g_nolw")
    assert gb._apply_lw_sale_growth(conn, "#g_nolw") == []
    assert _sale(conn, "#g_nolw") == before
