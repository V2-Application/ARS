"""
SAL_PD NULL fix on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_grid_sal_pd_sqlserver.py -v

1. The ST overlay + SAL_PD steps run end to end on synthetic #temp tables
   shaped like ARS_CALC_ST_MAJ_CAT (CO base, no sale columns) and
   Master_ALC_INPUT_ST_MAJ_CAT, using the live rows that were NULL on
   2026-10-27 (HA10 / MW_TEES_FS, HB07 / HH_GRATER, HL15 / LS_K_TOOTH BRUSH …).
2. With no NULLs the shared formula equals the pre-change inline CASE
   (main @ f725209, grid_calculations.py:448-464) on a 1,200-row value grid.
Session temp tables only — nothing persists.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import grid_calculations as gc  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

# (MAJ_CAT, CM_SAL_Q, CM_REM_D, NM_SAL_Q, NM_REM_D, ALC_D, expected SAL_PD) — store HA10 unless noted
ROWS = [
    ("MW_TEES_FS",       181.67, 6, 0.0,    4, 10, 18.17),   # NM planned 0 → 181.67 / 10 (was NULL)
    ("MW_TEES_FS_DASH",  181.67, 6, None,   4, 10, 30.28),   # NM not planned ('-') → CM rate 181.67 / 6
    ("HH_GRATER",        8.41,   6, 0.0,    1, 7,  1.20),    # planned zero next month (HB07)
    ("LS_K_TOOTH BRUSH", 0.0,    6, 265.66, 3, 9,  29.52),   # no CM sale, NM planned (HL15)
    ("HH_EGG BEATER",    0.0,    6, 0.0,    4, 10, 0.0),     # both 0 → 0 (was NULL)
    ("IBW_B_SUIT",       233.14, 6, 292.44, 4, 10, 52.56),   # both planned — unchanged
    ("CM_NOT_PLANNED",   None,   6, 40.0,   4, 10, 10.0),    # CM not planned → NM rate 40 / 4
    ("NONE_PLANNED",     None,   6, None,   4, 10, 0.0),
    ("WINDOW_IN_CM",     50.0,   10, 0.0,   0, 7,  5.0),     # CM_REM_D ≥ ALC_D → CM rate
    ("WINDOW_IN_CM_NULL", None,  10, 30.0,  5, 7,  6.0),     # … CM not planned → NM rate
    ("NO_CM_DAYS",       12.0,   0, 8.0,    4, 10, 0.0),     # CM_REM_D 0 → 0, as before
]
CO_ONLY = ("CO_GAP_ROW", 10, 0.0)   # (MAJ_CAT, ALC_D, expected) — no ST row at all → 0

# The pre-change inline statement (main @ f725209, grid_calculations.py:448-464).
LEGACY_SQL = """ROUND(
                CASE
                    WHEN ISNULL([CM_REM_D],0)=0 THEN 0
                    WHEN [CM_REM_D] >= ISNULL([ALC_D],0) THEN
                        CAST([CM_SAL_Q] AS FLOAT) / [CM_REM_D]
                    WHEN ISNULL([ALC_D],0)=0 THEN 0
                    ELSE
                        CASE WHEN ISNULL([NM_REM_D],0)=0 THEN
                            CAST([CM_SAL_Q] AS FLOAT) / [CM_REM_D]
                        ELSE
                            (CAST([CM_SAL_Q] AS FLOAT)
                             + (CAST([NM_SAL_Q] AS FLOAT) / [NM_REM_D])
                               * ([ALC_D] - [CM_REM_D])
                            ) / [ALC_D]
                        END
                END
            , 2)"""


class _TempAware:
    """Passes everything through, but lets INFORMATION_SCHEMA lookups by a
    plain '#name' find the session temp table (tempdb lists it mangled)."""

    def __init__(self, conn):
        self._c = conn

    def execute(self, stmt, params=None):
        from sqlalchemy import text
        if params and str(params.get("t", "")).startswith("#"):
            real = self._c.execute(text(
                "SELECT name FROM tempdb.sys.objects WHERE object_id = OBJECT_ID(:n)"
            ), {"n": f"tempdb..{params['t']}"}).scalar()
            params = {**params, "t": real}
            stmt = text(str(stmt).replace("INFORMATION_SCHEMA.", "tempdb.INFORMATION_SCHEMA."))
        return self._c.execute(stmt, params or {})

    def commit(self):
        self._c.commit()


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    yield _TempAware(c)
    c.close()
    eng.dispose()


def _make_masters(conn):
    from app.utils.db_helpers import run_sql
    for t in ("#calc", "#st"):
        run_sql(conn, f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
    # CO base: no CM/NM columns (CO_MAJ_CAT has none); I_ROD 2 from CO.
    run_sql(conn, """CREATE TABLE #calc ([ST_CD] NVARCHAR(10), [MAJ_CAT] NVARCHAR(50), [I_ROD] INT NULL,
                     [ALC_D] FLOAT NULL, [SAL_PD] FLOAT NULL, [SALE_COVER_SRC] NVARCHAR(50) NULL)""")
    run_sql(conn, """CREATE TABLE #st ([ST_CD] NVARCHAR(10), [MAJ_CAT] NVARCHAR(50), [I_ROD] INT NULL,
                     [CM_SAL_Q] FLOAT NULL, [CM_REM_D] INT NULL, [NM_SAL_Q] FLOAT NULL, [NM_REM_D] INT NULL)""")
    for mj, cm, cmd, nm, nmd, alc, _ in ROWS:
        run_sql(conn, "INSERT INTO #calc ([ST_CD],[MAJ_CAT],[I_ROD],[ALC_D]) VALUES ('HA10', :m, 2, :a)",
                {"m": mj, "a": alc})
        run_sql(conn, """INSERT INTO #st ([ST_CD],[MAJ_CAT],[I_ROD],[CM_SAL_Q],[CM_REM_D],[NM_SAL_Q],[NM_REM_D])
                         VALUES ('HA10', :m, 0, :cm, :cmd, :nm, :nmd)""",
                {"m": mj, "cm": cm, "cmd": cmd, "nm": nm, "nmd": nmd})
    run_sql(conn, "INSERT INTO #calc ([ST_CD],[MAJ_CAT],[I_ROD],[ALC_D]) VALUES ('HA10', :m, 2, :a)",
            {"m": CO_ONLY[0], "a": CO_ONLY[1]})


def test_overlay_and_sal_pd_end_to_end(conn, monkeypatch):
    from sqlalchemy import text
    monkeypatch.setitem(gc.TABLES, "CALC", "#calc")
    monkeypatch.setitem(gc.TABLES, "ST_MAJ", "#st")
    _make_masters(conn)

    steps: list = []
    gc._step_overlay_st_values(conn, steps)
    gc._step_sal_pd(conn, steps)
    assert not [s for s in steps if s["status"] in ("error", "skip")], steps

    got = {r[0]: r[1:] for r in conn.execute(text(
        "SELECT [MAJ_CAT], [SAL_PD], [NM_SAL_Q], [CM_SAL_Q], [I_ROD] FROM #calc"))}
    for mj, cm, _, nm, _, _, want in ROWS:
        sal_pd, nm_calc, cm_calc, i_rod = got[mj]
        assert sal_pd == pytest.approx(want, abs=1e-9), mj
        assert nm_calc == nm and cm_calc == cm, f"{mj}: master 0 must stay 0, NULL stay NULL"
        assert i_rod == 2, f"{mj}: ST I_ROD 0 still inherits the CO value"
    assert got[CO_ONLY[0]][0] == CO_ONLY[2]


def test_no_nulls_equals_pre_change_formula(conn):
    from app.utils.db_helpers import run_sql
    from sqlalchemy import text
    run_sql(conn, "IF OBJECT_ID('tempdb..#grid') IS NOT NULL DROP TABLE #grid")
    run_sql(conn, """
        SELECT CAST(cm.v AS FLOAT) AS CM_SAL_Q, CAST(cmd.v AS INT) AS CM_REM_D,
               CAST(nm.v AS FLOAT) AS NM_SAL_Q, CAST(nmd.v AS INT) AS NM_REM_D,
               CAST(alc.v AS FLOAT) AS ALC_D
        INTO #grid
        FROM (VALUES (0), (0.43), (8.41), (181.67), (440.57)) cm(v)
        CROSS JOIN (VALUES (0), (1), (6), (10), (31)) cmd(v)
        CROSS JOIN (VALUES (0), (92.53), (265.66)) nm(v)
        CROSS JOIN (VALUES (0), (1), (3), (4)) nmd(v)
        CROSS JOIN (VALUES (0), (5), (7), (10)) alc(v)""")
    new = gc._sal_pd_sql("[CM_SAL_Q]", "[CM_REM_D]", "[NM_SAL_Q]", "[NM_REM_D]", "[ALC_D]")
    rows = conn.execute(text(f"SELECT COUNT(*), SUM(CASE WHEN {new} = {LEGACY_SQL} THEN 1 ELSE 0 END) FROM #grid")).fetchone()
    assert rows[0] == 1200
    assert rows[1] == 1200, f"{1200 - rows[1]} of 1200 rows differ from the pre-change formula"
