"""
The IST switch (app/services/ist_switch.py) on a REAL SQL Server — session #temp
tables only.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never
prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_ist_switch_sqlserver.py -v

GD_JOB / GD_RUN / SAP_PULL_DEF shaped like Rep_Data's (UTC defaults) plus one loaded
table with a _GD_LOADED_AT default: apply moves the step-1 columns +330 min (NULLs and
SAP's IST NEXT_RUN_AT untouched), puts SYSDATETIME() on every UTC default incl. the
load stamp's, records the switch and refuses a second one; a running load blocks it;
undo restores values and defaults.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import ist_switch as S  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

TABLES = ("GD_JOB", "GD_RUN", "SAP_PULL_DEF", "ET_MSA_STK", S.SWITCH_TABLE)


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    monkeypatch.setattr(S, "ref", lambda t: f"[#{t}]")
    monkeypatch.setattr(S, "_load_stamp_tables", lambda c: [("ET_MSA_STK", "_GD_LOADED_AT")])
    with e.begin() as c:
        for t in TABLES:
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE [#{t}]"))
        c.execute(text("""CREATE TABLE [#GD_JOB] (JOB_ID INT, JOB_NAME NVARCHAR(50), ENABLED BIT, TRIGGER_TYPE NVARCHAR(20),
            NEXT_RUN_AT DATETIME2(0) NULL, RETRY_AT DATETIME2(0) NULL, LOCK_HEARTBEAT DATETIME2(0) NULL,
            LAST_RUN_AT DATETIME2(0) NULL, NEXT_CHECK_AT DATETIME2(0) NULL, CHECKED_AT DATETIME2(0) NULL,
            CHANGE_AT DATETIME2(0) NULL,
            CREATED_AT DATETIME2(0) NOT NULL DEFAULT SYSUTCDATETIME(), UPDATED_AT DATETIME2(0) NOT NULL DEFAULT SYSUTCDATETIME())"""))
        c.execute(text("""CREATE TABLE [#GD_RUN] (RUN_ID INT, STATUS NVARCHAR(20),
            STARTED_AT DATETIME2(0) NOT NULL DEFAULT SYSUTCDATETIME(), HEARTBEAT_AT DATETIME2(0) NULL,
            COMPLETED_AT DATETIME2(0) NULL, STOP_REQUESTED_AT DATETIME2(0) NULL)"""))
        c.execute(text("""CREATE TABLE [#SAP_PULL_DEF] (NAME NVARCHAR(50), ENABLED BIT, TRIGGER_TYPE NVARCHAR(20),
            NEXT_RUN_AT DATETIME NULL, LAST_RUN_AT DATETIME NULL,
            CREATED_AT DATETIME NOT NULL DEFAULT SYSUTCDATETIME(), UPDATED_AT DATETIME NOT NULL DEFAULT SYSUTCDATETIME())"""))
        c.execute(text("""CREATE TABLE [#ET_MSA_STK] (X INT, _GD_LOADED_AT DATETIME2(0) NOT NULL DEFAULT SYSUTCDATETIME())"""))
        # GEN_ART_AGE run #438: finished 11:35:36 IST, stored 06:05:36 UTC; next run 07:00 IST = 01:30 UTC.
        # The next run is far in the future: a real date (it was 2026-11-19) passes, the job turns due
        # and blockers() refuses the switch.
        c.execute(text("""INSERT INTO [#GD_JOB] (JOB_ID, JOB_NAME, ENABLED, TRIGGER_TYPE, NEXT_RUN_AT, LAST_RUN_AT, CREATED_AT, UPDATED_AT)
            VALUES (42, 'GEN_ART_AGE', 1, 'schedule', '2099-11-19 01:30:00', '2026-11-17 06:05:36', '2026-11-12 04:00:00', '2026-11-17 06:03:21')"""))
        c.execute(text("""INSERT INTO [#GD_RUN] (RUN_ID, STATUS, STARTED_AT, HEARTBEAT_AT, COMPLETED_AT)
            VALUES (438, 'success', '2026-11-17 06:03:26', '2026-11-17 06:05:36', '2026-11-17 06:05:36')"""))
        c.execute(text("""INSERT INTO [#SAP_PULL_DEF] (NAME, ENABLED, TRIGGER_TYPE, NEXT_RUN_AT, LAST_RUN_AT, CREATED_AT, UPDATED_AT)
            VALUES ('LQUA', 0, 'schedule', '2026-11-19 06:00:00', '2026-11-02 00:35:48', '2026-07-27 05:53:50', '2026-11-02 09:52:45')"""))
        c.execute(text("INSERT INTO [#ET_MSA_STK] (X, _GD_LOADED_AT) VALUES (1, '2026-11-17 01:30:00')"))
    yield e
    e.dispose()


def one(e, sql):
    with e.connect() as c:
        return c.execute(text(sql)).fetchone()


def default_of(e, table, col):
    with e.connect() as c:
        return S._default(c, table, col)[1].lower()


def test_apply_converts_records_and_undo_restores(eng):
    with eng.connect() as c:
        p = S.plan(c, "STEP1")
        assert S.blockers(c, "STEP1") == []
    moved = {(x["table"], x["column"]): x["rows"] for x in p["columns"]}
    assert moved[("GD_JOB", "LAST_RUN_AT")] == 1 and moved[("GD_JOB", "RETRY_AT")] == 0
    assert ("SAP_PULL_DEF", "NEXT_RUN_AT") not in moved                  # always IST
    assert {(d["table"], d["column"]) for d in p["defaults"]} == {
        ("GD_JOB", "CREATED_AT"), ("GD_JOB", "UPDATED_AT"), ("GD_RUN", "STARTED_AT"),
        ("SAP_PULL_DEF", "CREATED_AT"), ("SAP_PULL_DEF", "UPDATED_AT"), ("ET_MSA_STK", "_GD_LOADED_AT")}

    with eng.begin() as c:
        S.apply(c, "STEP1", "test")
    assert one(eng, "SELECT LAST_RUN_AT, NEXT_RUN_AT, RETRY_AT FROM [#GD_JOB]") == (
        datetime(2026, 11, 17, 11, 35, 36), datetime(2099, 11, 19, 7, 0), None)
    assert one(eng, "SELECT STARTED_AT, COMPLETED_AT, STOP_REQUESTED_AT FROM [#GD_RUN]") == (
        datetime(2026, 11, 17, 11, 33, 26), datetime(2026, 11, 17, 11, 35, 36), None)
    assert one(eng, "SELECT NEXT_RUN_AT, LAST_RUN_AT FROM [#SAP_PULL_DEF]") == (
        datetime(2026, 11, 19, 6, 0), datetime(2026, 11, 2, 6, 5, 48))
    assert one(eng, "SELECT _GD_LOADED_AT FROM [#ET_MSA_STK]")[0] == datetime(2026, 11, 17, 1, 30)   # not moved
    for t, col in (("GD_RUN", "STARTED_AT"), ("SAP_PULL_DEF", "CREATED_AT"), ("ET_MSA_STK", "_GD_LOADED_AT")):
        assert "sysdatetime()" in default_of(eng, t, col) and "utc" not in default_of(eng, t, col)
    with eng.connect() as c:
        st = S.state(c, "STEP1")
    assert st["SWITCHED_BY"] == "test" and st["SWITCHED_AT"] is not None and st["UNDONE_AT"] is None
    with eng.begin() as c, pytest.raises(RuntimeError, match="was switched to IST"):
        S.apply(c, "STEP1", "test")

    with eng.begin() as c:
        S.undo(c, "STEP1", "test")
    assert one(eng, "SELECT LAST_RUN_AT, NEXT_RUN_AT FROM [#GD_JOB]") == (
        datetime(2026, 11, 17, 6, 5, 36), datetime(2099, 11, 19, 1, 30))
    assert one(eng, "SELECT LAST_RUN_AT FROM [#SAP_PULL_DEF]")[0] == datetime(2026, 11, 2, 0, 35, 48)
    for t, col in (("GD_RUN", "STARTED_AT"), ("SAP_PULL_DEF", "CREATED_AT"), ("ET_MSA_STK", "_GD_LOADED_AT")):
        assert "sysutcdatetime()" in default_of(eng, t, col)
    with eng.connect() as c:
        assert S.state(c, "STEP1")["UNDONE_AT"] is not None


def test_a_running_load_blocks_the_switch_even_with_force(eng):
    with eng.begin() as c:
        c.execute(text("INSERT INTO [#GD_RUN] (RUN_ID, STATUS) VALUES (439, 'running')"))
    with eng.begin() as c, pytest.raises(RuntimeError, match="1 Get Data run\\(s\\) are running"):
        S.apply(c, "STEP1", "test", force=True)
    assert one(eng, "SELECT LAST_RUN_AT FROM [#GD_JOB]")[0] == datetime(2026, 11, 17, 6, 5, 36)   # untouched


def test_a_schedule_due_soon_blocks_unless_forced(eng):
    with eng.begin() as c:
        c.execute(text("UPDATE [#GD_JOB] SET NEXT_RUN_AT = DATEADD(MINUTE, 2, SYSUTCDATETIME())"))
    with eng.begin() as c, pytest.raises(RuntimeError, match="due within 5 min: GEN_ART_AGE"):
        S.apply(c, "STEP1", "test")
    with eng.begin() as c:
        S.apply(c, "STEP1", "test", force=True)
    with eng.connect() as c:
        assert S.state(c, "STEP1")["SWITCHED_AT"] is not None
