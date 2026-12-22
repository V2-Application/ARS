"""
Back-dated runs from the Get Data archive on a REAL SQL Server (session #temp tables only).

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never prod),
connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_arch_source_sqlserver.py -v

A live store-stock table (today) and its archive with two copies: the copy list (newest
first, rows, stock dates, IST copy time), the copy check (a missing date / a table with
no archive → 400), the stand-in for the live table (the copy's rows only, the live
table's columns, works in SELECT … INTO #temp — the date is a literal), and the MSA
view rebuilt over a copy reads that copy joined to the product master.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import arch_source as a  # noqa: E402
from app.services import get_data_archive as gda  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

TABLES = ("ET_STORE_STOCK", "ET_STORE_STOCK__ARCH", "ET_MSA_STK", "ET_MSA_STK__ARCH", "VW_MASTER_PRODUCT",
          "x_copy")
LIVE = [(1001, "S001", "V01", 9, "2026-12-10"), (1002, "S001", "V01", 1, "2026-12-10")]
ARCH = [  # snap, MATNR, WERKS, SLOC, qty, DATE
    ("2026-12-05", 1001, "S001", "V01", 5, "2026-12-04"),
    ("2026-12-05", 1001, "S002", "V02", 2, "2026-12-04"),
    ("2026-12-05", 1003, "S001", "V01", 4, "2026-12-04"),
    ("2026-12-06", 1001, "S001", "V01", 7, "2026-12-05"),
]
VIEW = """CREATE VIEW [dbo].[VW_ET_MSA_STK_WITH_MASTER]
AS
SELECT stk.DATE AS DATE, stk.WERKS AS ST_CD, stk.SLOC AS SLOC, stk.STK_Q AS STK_Q,
       mas.ARTICLE_NUMBER, mas.MAJ_CAT
FROM dbo.ET_MSA_STK AS stk
LEFT JOIN dbo.VW_MASTER_PRODUCT AS mas
    ON TRY_CAST(stk.MATNR AS BIGINT) = mas.ARTICLE_NUMBER;"""


@pytest.fixture()
def conn(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    hash_ref = lambda t: f"[#{t}]"                    # noqa: E731
    monkeypatch.setattr(gda, "ref", hash_ref)        # gda.columns() reads through it
    monkeypatch.setattr(a, "ref", hash_ref)
    a._cache.clear()
    with e.begin() as c:
        for t in TABLES:
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE [#{t}]"))
        c.execute(text("""CREATE TABLE [#ET_STORE_STOCK] (MATNR BIGINT NULL, WERKS VARCHAR(4) NULL,
            SLOC VARCHAR(10) NULL, PARTICULARS_VALUE DECIMAL(18,3) NULL, [DATE] VARCHAR(10) NULL,
            _GD_RUN_ID BIGINT NULL, _GD_LOADED_AT DATETIME2(0) NULL)"""))
        c.execute(text("""CREATE TABLE [#ET_STORE_STOCK__ARCH] (_GD_SNAP_DATE DATE NOT NULL,
            _GD_ARCHIVED_AT DATETIME2(0) NULL, MATNR BIGINT NULL, WERKS VARCHAR(4) NULL,
            SLOC VARCHAR(10) NULL, PARTICULARS_VALUE DECIMAL(18,3) NULL, [DATE] VARCHAR(10) NULL,
            _GD_RUN_ID BIGINT NULL, _GD_LOADED_AT DATETIME2(0) NULL, EXTRA_OLD_COL INT NULL)"""))
        for m, w, s, q, d in LIVE:
            c.execute(text("INSERT INTO [#ET_STORE_STOCK] (MATNR, WERKS, SLOC, PARTICULARS_VALUE, [DATE]) "
                           "VALUES (:m, :w, :s, :q, :d)"), {"m": m, "w": w, "s": s, "q": q, "d": d})
        for sn, m, w, s, q, d in ARCH:
            c.execute(text("INSERT INTO [#ET_STORE_STOCK__ARCH] (_GD_SNAP_DATE, _GD_ARCHIVED_AT, MATNR, WERKS, "
                           "SLOC, PARTICULARS_VALUE, [DATE]) VALUES (:sn, '2026-12-05 06:35:00', :m, :w, :s, :q, :d)"),
                      {"sn": sn, "m": m, "w": w, "s": s, "q": q, "d": d})
    with e.connect() as c:
        yield c
    e.dispose()


def test_copies_newest_first_with_rows_and_stock_dates(conn):
    items = a.copies(conn, "ET_STORE_STOCK", refresh=True)
    assert [(i["snap_date"], i["rows"], i["data_from"], i["data_to"]) for i in items] == [
        ("2026-12-06", 1, "2026-12-05", "2026-12-05"),
        ("2026-12-05", 3, "2026-12-04", "2026-12-04"),
    ]
    assert items[0]["archived_at"].endswith("+05:30")             # stored IST, sent as IST
    assert a.copies(conn, "ET_MSA_STK", refresh=True) == []        # no archive table → no copies


def test_copy_check(conn):
    got = a.check_copy(conn, "ET_STORE_STOCK", "2026-12-05")
    assert got["rows"] == 3 and got["data_to"] == "2026-12-04"
    with pytest.raises(HTTPException) as e:
        a.check_copy(conn, "ET_STORE_STOCK", "2026-12-01")
    assert e.value.status_code == 400 and "No archive copy" in e.value.detail
    with pytest.raises(HTTPException) as e:
        a.check_copy(conn, "ET_MSA_STK", "2026-12-05")
    assert e.value.status_code == 400 and "Keep archive" in e.value.detail


def test_stand_in_reads_only_that_copy_with_the_live_columns(conn):
    src = a.select_sql(conn, "ET_STORE_STOCK", "2026-12-05")
    assert "_GD_SNAP_DATE] = '2026-12-05'" in src and "EXTRA_OLD_COL" not in src
    rows = conn.execute(text(f"SELECT STK.WERKS, STK.SLOC, SUM(STK.PARTICULARS_VALUE) FROM {src} STK "
                             f"GROUP BY STK.WERKS, STK.SLOC ORDER BY 1, 2")).fetchall()
    assert [(r[0], r[1], float(r[2])) for r in rows] == [("S001", "V01", 9.0), ("S002", "V02", 2.0)]
    # the way the grid stages it: SELECT … INTO #temp (a parameter would not survive this)
    conn.execute(text(f"SELECT STK.* INTO [#x_copy] FROM {src} STK"))
    cols = [r[0] for r in conn.execute(text(
        "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID('tempdb..#x_copy') ORDER BY column_id"))]
    assert cols == ["MATNR", "WERKS", "SLOC", "PARTICULARS_VALUE", "DATE", "_GD_RUN_ID", "_GD_LOADED_AT"]
    assert conn.execute(text("SELECT COUNT(*) FROM [#x_copy]")).scalar() == 3
    # live stays live
    assert float(conn.execute(text("SELECT SUM(PARTICULARS_VALUE) FROM [#ET_STORE_STOCK]")).scalar()) == 10.0


def test_msa_view_over_a_copy(conn):
    conn.execute(text("""CREATE TABLE [#ET_MSA_STK] ([DATE] DATE NULL, WERKS VARCHAR(4) NULL,
        MATNR VARCHAR(18) NULL, SLOC VARCHAR(10) NULL, STK_Q DECIMAL(18,3) NULL)"""))
    conn.execute(text("""SELECT CAST('2026-12-06' AS DATE) AS _GD_SNAP_DATE, CAST(NULL AS DATETIME2(0)) AS _GD_ARCHIVED_AT,
        [DATE], WERKS, MATNR, SLOC, STK_Q INTO [#ET_MSA_STK__ARCH] FROM [#ET_MSA_STK]"""))
    conn.execute(text("""INSERT INTO [#ET_MSA_STK] VALUES ('2026-12-10', 'DW01', '1001', 'V01', 50)"""))
    conn.execute(text("""INSERT INTO [#ET_MSA_STK__ARCH] VALUES
        ('2026-12-05', NULL, '2026-12-04', 'DW01', '1001', 'V01', 30),
        ('2026-12-05', NULL, '2026-12-04', 'DH24', '1002', 'V02', 4),
        ('2026-12-06', NULL, '2026-12-05', 'DW01', '1001', 'V01', 31)"""))
    conn.execute(text("SELECT CAST(1001 AS BIGINT) AS ARTICLE_NUMBER, 'M_TEES' AS MAJ_CAT INTO [#VW_MASTER_PRODUCT]"))
    src = a.view_over_copy(VIEW, "ET_MSA_STK", a.select_sql(conn, "ET_MSA_STK", "2026-12-05"), "MSA_SRC")
    src = src.replace("dbo.VW_MASTER_PRODUCT", "[#VW_MASTER_PRODUCT]")
    rows = conn.execute(text(f"SELECT [DATE], ST_CD, SLOC, STK_Q, MAJ_CAT FROM {src} "
                             f"WHERE CAST([DATE] AS DATE) = '2026-12-04' ORDER BY ST_CD DESC")).fetchall()
    assert [(str(r[0]), r[1], r[2], float(r[3]), r[4]) for r in rows] == [
        ("2026-12-04", "DW01", "V01", 30.0, "M_TEES"),
        ("2026-12-04", "DH24", "V02", 4.0, None),                  # LEFT JOIN kept, as in the view
    ]
