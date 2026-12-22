"""
BDC Schedule: where the page's columns come from (2026-11-19) on a REAL SQL Server.

  - list_schedules joins the schedule with the store master: OK / EXTRA / MISSING, the
    master's store name / RDC / HUB / ST_STATUS / LISTING / OP_DT; the schedule's own
    name comes back as stored (never filled from the master, so a Save never rewrites it);
    a master without LISTING / OP_DT still lists (blank);
  - schedule_sources counts both tables, schedule rows not in the master and master rows
    with no schedule, and reads the store master's last upload
    and last cell edit from audit_log — whose changed_at is UTC (Time Standard T-09) and is
    shown in IST.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_bdc_schedule_sources_sqlserver.py -v

The tables are global temp tables (##...) in tempdb; `dbo.##x` and `audit_log` are
rewritten to the ## names on the way to the server.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import pend_alc_service as pas

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

SCHED = "##ars_bdcs_sched"
SAUD = "##ars_bdcs_saud"
MASTER = "##ars_bdcs_master"
ALOG = "##ars_bdcs_auditlog"


def _engine():
    from sqlalchemy import create_engine, event
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))

    @event.listens_for(e, "before_cursor_execute", retval=True)
    def _rewrite(conn, cursor, statement, params, context, executemany):
        s = statement.replace("dbo.##", "##").replace("FROM audit_log", f"FROM {ALOG}")
        return s, params
    return e


def _setup(keep, full_master=True):
    from sqlalchemy import text
    for t in (SCHED, SAUD, MASTER, ALOG):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""CREATE TABLE {SCHED} (
        ST_CD NVARCHAR(20) NOT NULL PRIMARY KEY, ST_NAME NVARCHAR(100) NULL,
        MON BIT NOT NULL DEFAULT 0, TUE BIT NOT NULL DEFAULT 0, WED BIT NOT NULL DEFAULT 0,
        THU BIT NOT NULL DEFAULT 0, FRI BIT NOT NULL DEFAULT 0, SAT BIT NOT NULL DEFAULT 0,
        IS_ACTIVE BIT NOT NULL DEFAULT 1, UPDATED_AT DATETIME NOT NULL, UPDATED_BY NVARCHAR(100) NULL)"""))
    keep.execute(text(f"""CREATE TABLE {SAUD} (
        LOG_ID BIGINT IDENTITY(1,1) PRIMARY KEY, CHANGE_TIME DATETIME NOT NULL, ST_CD NVARCHAR(20) NOT NULL,
        ACTION NVARCHAR(10) NOT NULL, SOURCE NVARCHAR(20) NOT NULL, BATCH_ID NVARCHAR(50) NULL,
        USER_NAME NVARCHAR(100) NULL, FIELD NVARCHAR(50) NOT NULL, OLD_VALUE NVARCHAR(100) NULL,
        NEW_VALUE NVARCHAR(100) NULL, NOTE NVARCHAR(500) NULL)"""))
    extra = ", LISTING INT NULL, OP_DT DATE NULL" if full_master else ""
    keep.execute(text(f"""CREATE TABLE {MASTER} (
        ST_CD NVARCHAR(20) NOT NULL, ST_NM NVARCHAR(100) NULL, RDC NVARCHAR(20) NULL,
        HUB NVARCHAR(20) NULL, ST_STATUS NVARCHAR(10) NULL{extra})"""))
    keep.execute(text(f"""CREATE TABLE {ALOG} (
        id INT IDENTITY(1,1) PRIMARY KEY, table_name NVARCHAR(200), action_type NVARCHAR(50),
        record_primary_key NVARCHAR(200) NULL, changed_columns NVARCHAR(MAX) NULL,
        changed_by NVARCHAR(100) NULL, changed_at DATETIME2 NULL, row_count INT NULL, notes NVARCHAR(MAX) NULL)"""))

    # schedule: S1 M/W/F, S2 no day (name blank), X9 not in the master
    for st, nm, mon, wed, fri, at in (("S1", "ONE SCHED", 1, 1, 1, "2026-11-17 10:23:34"),
                                      ("S2", None, 0, 0, 0, "2026-11-16 09:00:00"),
                                      ("X9", "ORPHAN", 1, 0, 0, "2026-11-15 09:00:00")):
        keep.execute(text(f"""INSERT INTO {SCHED} (ST_CD, ST_NAME, MON, WED, FRI, UPDATED_AT, UPDATED_BY)
                              VALUES (:s, :n, :mo, :we, :fr, :at, 'maker')"""),
                     {"s": st, "n": nm, "mo": mon, "we": wed, "fr": fri, "at": at})
    keep.execute(text(f"""INSERT INTO {SAUD} (CHANGE_TIME, ST_CD, ACTION, SOURCE, USER_NAME, FIELD, NEW_VALUE)
                          VALUES ('2026-11-17 10:23:34', 'S1', 'UPDATE', 'CSV_IMPORT', 'maker', 'MON', '1'),
                                 ('2026-11-10 08:00:00', 'S2', 'INSERT', 'UI', 'maker', 'ST_NAME', 'TWO')"""))
    # master: S1 + S3 on hub plant H1; S2's HUB is the store code S1; S3 has no schedule
    rows = [("S1", "ONE", "DH24", "H1", "OLD", 1, "2020-01-01"),
            ("S2", "TWO", "DW01", "S1", "UPC", 0, "2026-12-01"),
            ("S3", "THREE", "DH24", "H1", "OLD", 1, None)]
    for st, nm, rdc, hub, ss, li, op in rows:
        if full_master:
            keep.execute(text(f"""INSERT INTO {MASTER} (ST_CD, ST_NM, RDC, HUB, ST_STATUS, LISTING, OP_DT)
                                  VALUES (:s, :n, :r, :h, :ss, :li, :op)"""),
                         {"s": st, "n": nm, "r": rdc, "h": hub, "ss": ss, "li": li, "op": op})
        else:
            keep.execute(text(f"""INSERT INTO {MASTER} (ST_CD, ST_NM, RDC, HUB, ST_STATUS)
                                  VALUES (:s, :n, :r, :h, :ss)"""),
                         {"s": st, "n": nm, "r": rdc, "h": hub, "ss": ss})
    # audit_log in UTC: upload 05:23:44 UTC = 10:53:44 IST; cell edit 03:10:37 UTC = 08:40:37 IST
    keep.execute(text(f"""INSERT INTO {ALOG} (table_name, action_type, changed_by, changed_at, row_count, notes)
                          VALUES (:t, 'BULK_UPLOAD', 'uploader', '2026-11-18 04:30:07', 1, 'Updated: 1'),
                                 (:t, 'BULK_UPLOAD', 'uploader', '2026-11-19 05:23:44', 18, 'Inserted: 0, Updated: 18, Unchanged: 508, Errors: 0'),
                                 ('OTHER_TABLE', 'BULK_UPLOAD', 'x', '2026-11-19 09:00:00', 5, 'not this one')"""),
                 {"t": MASTER})
    keep.execute(text(f"""INSERT INTO {ALOG} (table_name, action_type, changed_by, changed_at, changed_columns, record_primary_key)
                          VALUES (:t, 'UPDATE', 'editor', '2026-11-18 03:10:37', '["LISTING"]', 'ST_CD=S2')"""),
                 {"t": MASTER})


@pytest.fixture
def db(monkeypatch, request):
    full = getattr(request, "param", True)
    e = _engine()
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    _setup(keep, full_master=full)
    monkeypatch.setattr(pas, "SCHEDULE_TABLE", SCHED)
    monkeypatch.setattr(pas, "SCHEDULE_AUDIT_TABLE", SAUD)
    monkeypatch.setattr(pas, "STORE_MASTER_TABLE", MASTER)
    monkeypatch.setattr(pas, "ensure_schedule_table", lambda conn: None)
    yield e, keep
    keep.close()
    e.dispose()


def test_list_joins_master_and_keeps_the_schedule_name(db):
    e, keep = db
    rows = {r["st_cd"]: r for r in pas.list_schedules(keep)}
    assert {k: r["master_status"] for k, r in rows.items()} == {"S1": "OK", "S2": "OK", "S3": "MISSING", "X9": "EXTRA"}
    s1, s2, s3, x9 = rows["S1"], rows["S2"], rows["S3"], rows["X9"]
    assert (s1["hub"], s1["rdc"], s1["st_status"], s1["listing"], s1["op_dt"]) == ("H1", "DH24", "OLD", 1, "2020-01-01")
    assert s1["st_name"] == "ONE SCHED" and s1["master_name"] == "ONE"
    assert "hub_name" not in s1
    assert (s1["mon"], s1["tue"], s1["wed"], s1["fri"]) == (True, False, True, True)
    assert s2["hub"] == "S1" and s2["master_name"] == "TWO"
    assert s2["st_name"] is None                        # blank stays blank: the page shows the master's
    assert s2["listing"] == 0 and s2["st_status"] == "UPC"
    assert s3["updated_at"] is None and s3["mon"] is False and s3["op_dt"] is None
    assert x9["hub"] is None and x9["rdc"] is None and x9["master_name"] is None


@pytest.mark.parametrize("db", [False], indirect=True)
def test_list_without_listing_and_opening_date_columns(db):
    e, keep = db
    rows = {r["st_cd"]: r for r in pas.list_schedules(keep)}
    assert rows["S1"]["listing"] is None and rows["S1"]["op_dt"] is None
    assert rows["S2"]["master_name"] == "TWO" and rows["S3"]["master_status"] == "MISSING"


def test_sources_counts_and_last_changes_in_ist(db):
    e, keep = db
    with e.connect() as sys_conn:
        src = pas.schedule_sources(keep, sys_conn)
    s, m = src["schedule"], src["store_master"]
    assert (s["rows"], s["active"], s["audit_rows"]) == (3, 3, 2)
    assert s["last_change_at"].startswith("2026-11-17T10:23:34") and s["last_change_by"] == "maker"
    assert s["last_audit_source"] == "CSV_IMPORT"
    assert m["exists"] is True
    assert (m["rows"], m["hubs"], m["rdcs"], m["listed"]) == (3, 2, 2, 2)
    assert (m["extra"], m["missing"]) == (1, 1) and "hubs_that_are_stores" not in m
    up, ed = m["last_upload"], m["last_edit"]
    assert up["at"].startswith("2026-11-19T10:53:44")   # 05:23:44 UTC → IST, the newest of this table
    assert (up["by"], up["rows"]) == ("uploader", 18) and "Updated: 18" in up["note"]
    assert ed["at"].startswith("2026-11-18T08:40:37") and ed["by"] == "editor"
    assert ed["columns"] == '["LISTING"]' and ed["key"] == "ST_CD=S2"


def test_sources_without_the_system_database(db):
    e, keep = db
    src = pas.schedule_sources(keep, None)
    assert src["store_master"]["last_upload"] is None and src["store_master"]["last_edit"] is None
    assert src["store_master"]["rows"] == 3 and src["schedule"]["rows"] == 3


@pytest.mark.parametrize("db", [False], indirect=True)
def test_sources_master_without_listing_column(db):
    e, keep = db
    src = pas.schedule_sources(keep, None)
    assert src["store_master"]["listed"] is None and src["store_master"]["hubs"] == 2
