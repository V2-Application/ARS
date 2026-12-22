"""
Size uplift (option slot plan Phase 4) on a REAL SQL Server: the allocation
write-back carries OPT_AVAIL_SHARE / UPLIFT_TARGET / UPLIFT_QTY as numbers, and
the per-category band table (ARS_SIZE_UPLIFT_BAND + _LOG) adds, replaces, keeps,
removes and logs rows.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 18 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_size_uplift_sqlserver.py -v

Everything lives in session temp tables (#...) on one connection â€” nothing persists.
"""
from __future__ import annotations

import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import rule_engine_pandas as rep  # noqa: E402
from app.services import size_uplift as SU  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


@pytest.fixture()
def eng():
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    yield e
    e.dispose()


def test_write_back_carries_the_uplift_columns(eng):
    with eng.connect() as c:
        c.execute(text("""
            CREATE TABLE #zt_alloc (
                WERKS NVARCHAR(20), RDC NVARCHAR(20), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER NVARCHAR(40),
                CLR NVARCHAR(200), VAR_ART NVARCHAR(40), SZ NVARCHAR(50), SHIP_QTY FLOAT, HOLD_QTY FLOAT,
                ALLOC_QTY FLOAT, FROM_HOLD_QTY FLOAT, ALLOC_STATUS NVARCHAR(40), SKIP_REASON NVARCHAR(MAX),
                ALLOC_REMARKS NVARCHAR(MAX), POOL_CONSUMED FLOAT, ALLOC_WAVE NVARCHAR(40), ALLOC_ROUND FLOAT,
                FNL_Q_REM FLOAT, OPT_AVAIL_SHARE FLOAT, UPLIFT_TARGET FLOAT, UPLIFT_QTY FLOAT)"""))
        c.execute(text("""
            INSERT INTO #zt_alloc (WERKS, RDC, MAJ_CAT, GEN_ART_NUMBER, CLR, VAR_ART, SZ, SHIP_QTY)
            VALUES ('HN10', 'DW01', 'YGW_PYJAMA', '1133102033', 'A_MIX', '1133102033001', '10-11Y', 5),
                   ('HN10', 'DW01', 'YGW_PYJAMA', '1133102033', 'A_MIX', '1133102033003', '14Y', 4)"""))
        c.commit()
    df = pd.DataFrame([
        {"WERKS": "HN10", "RDC": "DW01", "MAJ_CAT": "YGW_PYJAMA", "GEN_ART_NUMBER": "1133102033", "CLR": "A_MIX",
         "VAR_ART": "1133102033001", "SZ": "10-11Y", "SHIP_QTY": 7.0, "ALLOC_QTY": 7.0, "HOLD_QTY": 0.0, "POOL_CONSUMED": 7.0,
         "ALLOC_STATUS": "ALLOCATED", "SKIP_REASON": "", "ALLOC_WAVE": "TBL_R1", "ALLOC_ROUND": 1.0,
         "ALLOC_REMARKS": ";SIZE_UPLIFT(qty=2,share=41%,to=60%,total=12)", "FNL_Q_REM": 48.0,
         "OPT_AVAIL_SHARE": 0.41, "UPLIFT_TARGET": 12.0, "UPLIFT_QTY": 2.0, "OTHER": "x"},
        {"WERKS": "HN10", "RDC": "DW01", "MAJ_CAT": "YGW_PYJAMA", "GEN_ART_NUMBER": "1133102033", "CLR": "A_MIX",
         "VAR_ART": "1133102033003", "SZ": "14Y", "SHIP_QTY": 5.0, "ALLOC_QTY": 5.0, "HOLD_QTY": 0.0, "POOL_CONSUMED": 5.0,
         "ALLOC_STATUS": "ALLOCATED", "SKIP_REASON": "", "ALLOC_WAVE": "TBL_R1", "ALLOC_ROUND": 1.0,
         "ALLOC_REMARKS": ";SIZE_UPLIFT(qty=1,share=41%,to=60%,total=12)", "FNL_Q_REM": 49.0,
         "OPT_AVAIL_SHARE": 0.41, "UPLIFT_TARGET": 12.0, "UPLIFT_QTY": 1.0, "OTHER": "y"},
    ])
    rep._write_back_alloc(eng, "#zt_alloc", df)
    with eng.connect() as c:
        got = c.execute(text("SELECT SZ, SHIP_QTY, OPT_AVAIL_SHARE, UPLIFT_TARGET, UPLIFT_QTY, ALLOC_REMARKS "
                             "FROM #zt_alloc ORDER BY SZ")).fetchall()
        types = dict(c.execute(text(
            "SELECT name, TYPE_NAME(system_type_id) FROM tempdb.sys.columns "
            "WHERE object_id = OBJECT_ID('tempdb..#zt_alloc') AND name LIKE 'UPLIFT%'")).fetchall())
    assert [(g[0], g[1], g[2], g[3], g[4]) for g in got] == [("10-11Y", 7.0, 0.41, 12.0, 2.0),
                                                            ("14Y", 5.0, 0.41, 12.0, 1.0)]
    assert got[0][5].startswith(";SIZE_UPLIFT(qty=2") and set(types.values()) == {"float"}


# â”€â”€ per-category bands â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
@pytest.fixture()
def bands(eng, monkeypatch):
    with eng.connect() as c:
        c.execute(text("""CREATE TABLE #zt_band (MAJ_CAT NVARCHAR(100) NOT NULL, FROM_SHARE FLOAT NOT NULL,
                          LIFT_TO FLOAT NOT NULL, REMARKS NVARCHAR(500) NULL, UPDATED_BY NVARCHAR(100) NULL,
                          UPDATED_AT DATETIME NOT NULL DEFAULT SYSDATETIME(), PRIMARY KEY (MAJ_CAT, FROM_SHARE))"""))
        c.execute(text("""CREATE TABLE #zt_band_log (LOG_ID BIGINT IDENTITY(1,1) PRIMARY KEY,
                          MAJ_CAT NVARCHAR(100) NOT NULL, ACTION NVARCHAR(10) NOT NULL, OLD_BANDS NVARCHAR(400),
                          NEW_BANDS NVARCHAR(400), REMARKS NVARCHAR(500), CHANGED_BY NVARCHAR(100),
                          CHANGED_AT DATETIME NOT NULL DEFAULT SYSDATETIME())"""))
        c.commit()
        monkeypatch.setattr(SU, "TABLE", "#zt_band")
        monkeypatch.setattr(SU, "LOG_TABLE", "#zt_band_log")
        monkeypatch.setattr(SU, "ensure_tables", lambda conn: None)
        monkeypatch.setattr(SU, "_exists", lambda conn, t: bool(
            conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": f"tempdb..{t}"}).scalar()))
        yield c


def test_band_rows_add_replace_keep_remove(bands):
    c = bands
    assert SU.load_cat_bands(c) == {}
    r = SU.upsert_cat(c, "M_JEANS", "40-55, 55-75", "tester", "jeans run short in big sizes")
    assert r == {"action": "ADD", "old": None, "new": "0.4-0.55,0.55-0.75"}
    assert SU.load_cat_bands(c) == {"M_JEANS": [(0.4, 0.55), (0.55, 0.75)]}
    assert SU.upsert_cat(c, "M_JEANS", "0.4-0.55,0.55-0.75", "tester")["action"] == "SAME"
    r = SU.upsert_cat(c, "M_JEANS", "0.5-0.8", "tester")
    assert r["action"] == "EDIT" and r["old"] == "0.4-0.55,0.55-0.75"
    rows = SU.cat_rows(c)
    assert rows[0]["MAJ_CAT"] == "M_JEANS" and rows[0]["BANDS"] == "0.5-0.8" and rows[0]["BAND_ROWS"] == 1
    with pytest.raises(ValueError):
        SU.upsert_cat(c, "M_JEANS", "0.8-0.5", "tester")
    assert SU.delete_cat(c, "M_JEANS", "tester") == "0.5-0.8"
    assert SU.delete_cat(c, "M_JEANS", "tester") is None
    assert SU.load_cat_bands(c) == {}
    log = SU.log_rows(c)
    assert [x["ACTION"] for x in log] == ["DELETE", "EDIT", "ADD"]
    assert log[0]["OLD_BANDS"] == "0.5-0.8" and log[0]["NEW_BANDS"] is None
    # times are IST: SQL Server clock (SYSDATETIME), within a minute of the session's clock
    gap = c.execute(text("SELECT MAX(ABS(DATEDIFF(SECOND, CHANGED_AT, SYSDATETIME()))) FROM #zt_band_log")).scalar()
    assert gap < 60
