"""
Get Data · Keep archive on a REAL SQL Server (session #temp tables only).

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_get_data_archive_sqlserver.py -v

An MSA-stock-shaped table (DATE, WERKS, MATNR, SLOC, STK_Q + load columns) is
archived on three days with a 2-day keep: columnstore archive made, a re-run of
a date replaces its copy, a wider / new column in the local table is taken
into the archive, the oldest date is deleted; then dates, one date, two dates
compared (new / gone / changed, NULL keys matched) and both downloads.
"""
from __future__ import annotations

import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import get_data_archive as gda  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

JOB = {"JOB_ID": 38, "JOB_NAME": "MSA_STOCK", "TARGET_TABLE": "GD_SF_MSA", "KEY_COLS": None,
       "APPLIED_COLUMN_MAP": None, "ARCHIVE_ON": 1, "ARCHIVE_DAYS": 2, "ARCHIVE_DATE_COL": "DATE"}

DAY1 = [("2026-11-08", "DW01", "A1", "V01", 10), ("2026-11-08", "DW01", "A2", "V01", 5),
        ("2026-11-08", "DH24", "A1", "V02_GRT", 7), ("2026-11-08", "DH24", "A3", None, 1)]
DAY2 = [("2026-11-09", "DW01", "A1", "V01", 12),          # changed 10 → 12
        ("2026-11-09", "DH24", "A1", "V02_GRT", 7),       # same
        ("2026-11-09", "DH24", "A3", None, 1),            # same — NULL SLOC must still match
        ("2026-11-09", "DW01", "A4_LONG_MATERIAL_NUMBER_X", "V01", 3)]   # new, wider than VARCHAR(18)
#                                                           DW01 A2 V01 gone


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    monkeypatch.setattr(gda, "get_data_engine", lambda: e)
    monkeypatch.setattr(gda, "ref", lambda t: f"[#{t}]")
    monkeypatch.setattr(gda, "_job", lambda job_id: dict(JOB))
    monkeypatch.setattr(gda, "_record", lambda *a, **k: None)
    gda._meta_cache.clear()
    with e.begin() as c:
        for t in ("GD_SF_MSA", "GD_SF_MSA__ARCH"):
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE [#{t}]"))
        c.execute(text("""CREATE TABLE [#GD_SF_MSA] ([DATE] DATE NULL, WERKS VARCHAR(4) NULL,
            MATNR VARCHAR(18) NULL, SLOC VARCHAR(10) NULL, STK_Q DECIMAL(18,3) NULL,
            _GD_RUN_ID BIGINT NULL, _GD_LOADED_AT DATETIME2(0) NULL)"""))
    yield e
    e.dispose()


def load(e, rows, run_id):
    with e.begin() as c:
        c.execute(text("TRUNCATE TABLE [#GD_SF_MSA]"))
        for r in rows:
            c.execute(text("INSERT INTO [#GD_SF_MSA] ([DATE], WERKS, MATNR, SLOC, STK_Q, _GD_RUN_ID, _GD_LOADED_AT) "
                           "VALUES (:d, :w, :m, :s, :q, :r, SYSUTCDATETIME())"),
                      {"d": r[0], "w": r[1], "m": r[2], "s": r[3], "q": r[4], "r": run_id})


def dates(e):
    with e.connect() as c:
        return [(str(d), n) for d, n in c.execute(text(
            "SELECT _GD_SNAP_DATE, COUNT(*) FROM [#GD_SF_MSA__ARCH] GROUP BY _GD_SNAP_DATE ORDER BY 1")).fetchall()]


def test_archive_keep_replace_widen_purge_and_read(eng):
    load(eng, DAY1, 101)
    msg = gda.archive_after_run(JOB, 101)
    assert msg.startswith("Archived as 08 Nov 2026: 4 rows in GD_SF_MSA__ARCH (keeps 2 days"), msg
    with eng.connect() as c:
        assert c.execute(text("SELECT type_desc FROM tempdb.sys.indexes "
                              "WHERE object_id = OBJECT_ID('tempdb..#GD_SF_MSA__ARCH') AND index_id = 1")
                         ).scalar() == "CLUSTERED COLUMNSTORE"
        # times in IST: copied now (IST), and the load time moved +5:30 from the local table's UTC
        late, moved = c.execute(text(
            "SELECT MAX(DATEDIFF(SECOND, a._GD_ARCHIVED_AT, DATEADD(MINUTE, 330, SYSUTCDATETIME()))), "
            "MIN(DATEDIFF(MINUTE, s._GD_LOADED_AT, a._GD_LOADED_AT)) "
            "FROM [#GD_SF_MSA__ARCH] a CROSS JOIN (SELECT MAX(_GD_LOADED_AT) AS _GD_LOADED_AT FROM [#GD_SF_MSA]) s")).fetchone()
        assert -2 <= late <= 120 and moved == 330           # DATETIME2(0) rounds to the second

    # day 2: the local table now has a wider MATNR and a new column
    with eng.begin() as c:
        c.execute(text("ALTER TABLE [#GD_SF_MSA] ALTER COLUMN MATNR VARCHAR(40) NULL"))
        c.execute(text("ALTER TABLE [#GD_SF_MSA] ADD BATCH VARCHAR(10) NULL"))
    load(eng, DAY2, 102)
    msg = gda.archive_after_run(JOB, 102)
    assert "Archived as 09 Nov 2026: 4 rows" in msg and "Archive columns: MATNR → VARCHAR(40); added BATCH" in msg
    msg = gda.archive_after_run(JOB, 103)                 # re-run, same date → replaced, not doubled
    assert dates(eng) == [("2026-11-08", 4), ("2026-11-09", 4)]

    load(eng, [("2026-11-10", "DW01", "A1", "V01", 12)], 104)
    msg = gda.archive_after_run(JOB, 104)                 # keep 2 days: 08 Nov (<= 10 − 2) goes
    assert "1 older date removed" in msg
    assert dates(eng) == [("2026-11-09", 4), ("2026-11-10", 1)]

    # back to 08 / 09 Nov for the reads
    with eng.begin() as c:
        c.execute(text("DELETE FROM [#GD_SF_MSA__ARCH] WHERE _GD_SNAP_DATE = '2026-11-10'"))
    load(eng, DAY1, 101)
    gda.archive_after_run({**JOB, "ARCHIVE_DAYS": 30}, 101)
    assert dates(eng) == [("2026-11-08", 4), ("2026-11-09", 4)]

    m = gda.meta(38)
    assert m["dates"] == 2 and m["defaults"] == {"keys": ["WERKS", "MATNR", "SLOC", "BATCH"],
                                                 "measures": ["STK_Q"], "group_by": ["WERKS", "SLOC"]}

    d = gda.days(38)
    assert [(x["date"], x["rows"], x["STK_Q"], x["run_id"]) for x in d["items"]] == [
        ("2026-11-09", 4, 23, 102), ("2026-11-08", 4, 23, 101)]
    assert all(x["archived_at"].endswith("+05:30") for x in d["items"])      # IST, said as IST

    g = gda.day(38, "2026-11-09", "WERKS")
    assert g["mode"] == "groups" and [(x["WERKS"], x["_ROWS"], x["STK_Q"]) for x in g["items"]] == [
        ("DH24", 2, 8), ("DW01", 2, 15)]
    r = gda.day(38, "2026-11-09")
    assert r["mode"] == "rows" and r["total_rows"] == 4 and "_GD_SNAP_DATE" not in r["items"][0]

    cmp = gda.compare(38, "2026-11-08", "2026-11-09", "WERKS,MATNR,SLOC", "WERKS", "STK_Q")
    by = {s["_STATUS"]: s for s in cmp["summary"]}
    assert {k: v["keys"] for k, v in by.items()} == {"SAME": 2, "CHANGED": 1, "NEW": 1, "GONE": 1}
    assert by["CHANGED"]["STK_Q__A"] == 10 and by["CHANGED"]["STK_Q__B"] == 12
    assert cmp["differences"] == 3
    assert [(x["WERKS"], x["new"], x["gone"], x["changed"]) for x in cmp["groups"]] == [
        ("DH24", 0, 0, 0), ("DW01", 1, 1, 1)]
    assert [x["_STATUS"] for x in cmp["rows"]] == ["GONE", "NEW", "CHANGED"]   # biggest |Δ STK_Q| first: 5, 3, 2
    with eng.connect() as c:                               # the work table is gone afterwards
        assert c.execute(text("SELECT OBJECT_ID('tempdb..#gdcmp')")).scalar() is None

    name, data, media = gda.export_day(38, "2026-11-09")
    assert name == "GD_SF_MSA_20261109.xlsx" and data[:2] == b"PK"
    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(data)).active
    assert ws.max_row == 5 and [c.value for c in ws[1]][:5] == ["DATE", "WERKS", "MATNR", "SLOC", "STK_Q"]
    name, data, _ = gda.export_compare(38, "2026-11-08", "2026-11-09")
    ws = load_workbook(io.BytesIO(data)).active
    assert name == "GD_SF_MSA_20261108_vs_20261109.xlsx" and ws.max_row == 4    # header + 3 differences
