"""
Get Data run times + job categories on a REAL SQL Server (session #temp tables only).

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never
prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_gd_run_times_sqlserver.py -v

GD_JOB / GD_RUN shaped like Rep_Data's, with the rows of 19-Nov-2026: the job list
gives each job its last run's split (stored ARCHIVE_MS, or the seconds in an older
run's message); Run History filters by category and splits each run; the archive
step stores its time; a job is moved, a category renamed, merged and emptied.
"""
from __future__ import annotations

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import get_data_archive as gda  # noqa: E402
from app.services import get_data_sync_service as svc  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

ARCH_MSG = ("Loaded 38,902,700 row(s) into ET_STORE_STOCK (full replace). Archived as 19 Nov 2026: "
            "38,902,700 rows in ET_STORE_STOCK__ARCH (keeps 10 days; 283s). Took 10m 41s.")


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    monkeypatch.setattr(svc, "get_data_engine", lambda: e)
    monkeypatch.setattr(svc, "ensure_tables", lambda: None)
    monkeypatch.setattr(svc, "JOB_TABLE", "[#GD_JOB]")
    monkeypatch.setattr(svc, "RUN_TABLE", "[#GD_RUN]")
    monkeypatch.setattr(svc, "_JOB_FROM", svc._JOB_FROM.replace("GD_JOB", "[#GD_JOB]").replace("GD_RUN", "[#GD_RUN]"))
    monkeypatch.setattr(gda, "get_data_engine", lambda: e)
    monkeypatch.setattr(gda, "RUN_TABLE", "[#GD_RUN]")
    with e.begin() as c:
        for t in ("GD_JOB", "GD_RUN"):
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE [#{t}]"))
        c.execute(text("""CREATE TABLE [#GD_JOB] (JOB_ID INT, JOB_NAME NVARCHAR(200), DESCRIPTION NVARCHAR(400),
            SOURCE_TYPE NVARCHAR(20), SOURCE_OBJECT NVARCHAR(300), TARGET_TABLE NVARCHAR(128), LOAD_MODE NVARCHAR(20),
            LOADER_PREF NVARCHAR(20), ALLOW_EMPTY BIT, COLUMN_MAP NVARCHAR(MAX), APPLIED_COLUMN_MAP NVARCHAR(MAX),
            KEY_COLS NVARCHAR(MAX), WATERMARK_COL NVARCHAR(128), WATERMARK_VALUE NVARCHAR(100), TRIGGER_TYPE NVARCHAR(20),
            SCHEDULE_CONFIG NVARCHAR(MAX), RETRY_ON_FAIL BIT, RETRY_DELAY_MIN INT, ENABLED BIT, NEXT_RUN_AT DATETIME2(0),
            RETRY_AT DATETIME2(0), LOCK_RUN_ID BIGINT, LOCK_HEARTBEAT DATETIME2(0), LAST_RUN_ID BIGINT,
            LAST_RUN_AT DATETIME2(0), LAST_STATUS NVARCHAR(20), LAST_ROWS BIGINT, LAST_MESSAGE NVARCHAR(1000),
            CREATED_BY NVARCHAR(128), CREATED_AT DATETIME2(0), UPDATED_BY NVARCHAR(128), UPDATED_AT DATETIME2(0),
            WATCH_CONFIG NVARCHAR(MAX), NEXT_CHECK_AT DATETIME2(0), CHANGE_TOKEN NVARCHAR(100), CHANGE_AT DATETIME2(0),
            CHANGE_TABLE NVARCHAR(300), SYNCED_TOKEN NVARCHAR(100), CHECKED_AT DATETIME2(0), CHECK_STATE NVARCHAR(30),
            CHECK_MESSAGE NVARCHAR(500), USE_PREFIX BIT, TARGET_PREFIX NVARCHAR(30), TARGET_ADOPTED BIT,
            ARCHIVE_ON BIT, ARCHIVE_DAYS INT, ARCHIVE_DATE_COL NVARCHAR(128), CATEGORY NVARCHAR(60) NULL,
            HISTORY_ON BIT NOT NULL DEFAULT 0, HISTORY_DAYS INT NOT NULL DEFAULT 365, HISTORY_SKIP NVARCHAR(MAX) NULL)"""))
        c.execute(text("""CREATE TABLE [#GD_RUN] (RUN_ID BIGINT, JOB_ID INT, JOB_NAME NVARCHAR(200),
            SOURCE_TYPE NVARCHAR(20), SOURCE_OBJECT NVARCHAR(300), TARGET_TABLE NVARCHAR(128), LOAD_MODE NVARCHAR(20),
            RUN_TYPE NVARCHAR(10), TRIGGERED_BY NVARCHAR(128), ATTEMPT INT, FULL_RELOAD BIT, STATUS NVARCHAR(20),
            STEP NVARCHAR(200), SOURCE_ROWS BIGINT, ROWS_LOADED BIGINT, ROWS_INSERTED BIGINT, ROWS_UPDATED BIGINT,
            TARGET_ROWS_BEFORE BIGINT, TARGET_ROWS_AFTER BIGINT, WATERMARK_FROM NVARCHAR(100), WATERMARK_TO NVARCHAR(100),
            SF_QUERY_ID NVARCHAR(100), LOADER NVARCHAR(20), STARTED_AT DATETIME2(0), HEARTBEAT_AT DATETIME2(0),
            COMPLETED_AT DATETIME2(0), DURATION_MS BIGINT, MESSAGE NVARCHAR(4000), STOP_REQUESTED_AT DATETIME2(0),
            STOP_REQUESTED_BY NVARCHAR(128), MAIL_STATUS NVARCHAR(20), MAIL_NOTE NVARCHAR(500), ARCHIVE_DATE DATE,
            ARCHIVE_ROWS BIGINT, ARCHIVE_STATUS NVARCHAR(10), ARCHIVE_MS BIGINT NULL, WAIT_MS BIGINT NULL,
            HISTORY_ROWS BIGINT NULL, HISTORY_STATUS NVARCHAR(10) NULL)"""))
        # the five live jobs; STORE_STOCK / MSA_STOCK keep an archive
        for jid, name, last, cat in ((36, "Store plant master", 449, None), (38, "MSA_STOCK", 446, "Stock"),
                                     (40, "MASTER_PRODUCT", 447, "Masters"), (41, "STORE_STOCK", 451, "Stock"),
                                     (42, "GEN_ART_AGE", 452, None)):
            c.execute(text("INSERT INTO [#GD_JOB] (JOB_ID, JOB_NAME, LAST_RUN_ID, LAST_STATUS, ENABLED, CATEGORY, "
                           "LOCK_RUN_ID) VALUES (:id, :n, :lr, 'success', 1, :c, :lock)"),
                      {"id": jid, "n": name, "lr": last, "c": cat, "lock": 452 if jid == 42 else None})
        for rid, jid, name, st, dur, arch_ms, wait_ms, arch_st, msg in (
                (446, 38, "MSA_STOCK", "success", 18279, 4100, None, "done", "Archived … Took 18s."),
                (447, 40, "MASTER_PRODUCT", "success", 150483, None, 2500, None, "Took 2m 30s."),
                (449, 36, "Store plant master", "success", 2721, None, None, None, "Took 2s."),
                (451, 41, "STORE_STOCK", "success", 641984, None, None, "done", ARCH_MSG),     # before 19-Nov
                (452, 42, "GEN_ART_AGE", "running", None, None, None, None, None)):
            c.execute(text("INSERT INTO [#GD_RUN] (RUN_ID, JOB_ID, JOB_NAME, RUN_TYPE, STATUS, STARTED_AT, DURATION_MS, "
                           "ARCHIVE_MS, WAIT_MS, ARCHIVE_STATUS, MESSAGE) VALUES (:r, :j, :n, 'AUTO', :st, "
                           "'2026-11-19 05:00', :d, :a, :w, :ast, :m)"),
                      {"r": rid, "j": jid, "n": name, "st": st, "d": dur, "a": arch_ms, "w": wait_ms,
                       "ast": arch_st, "m": msg})
    yield e
    e.dispose()


def by_name(jobs):
    return {j["JOB_NAME"]: j for j in jobs}


def test_job_list_gives_each_job_its_last_runs_split(eng):
    j = by_name(svc.list_jobs())
    assert (j["STORE_STOCK"]["LAST_LOAD_MS"], j["STORE_STOCK"]["LAST_ARCHIVE_MS"]) == (358984, 283000)  # from the message
    assert (j["MSA_STOCK"]["LAST_LOAD_MS"], j["MSA_STOCK"]["LAST_ARCHIVE_MS"]) == (14179, 4100)         # stored
    assert (j["MASTER_PRODUCT"]["LAST_LOAD_MS"], j["MASTER_PRODUCT"]["LAST_WAIT_MS"]) == (147983, 2500)
    assert j["Store plant master"]["LAST_TOTAL_MS"] == 2721 and j["Store plant master"]["LAST_ARCHIVE_MS"] is None
    assert j["GEN_ART_AGE"]["LAST_TOTAL_MS"] is None                          # its last run is still running
    assert j["STORE_STOCK"]["CATEGORY"] == "Stock" and j["GEN_ART_AGE"]["CATEGORY"] is None
    one = svc.get_job(41)
    assert one["LAST_ARCHIVE_MS"] == 283000 and "LR_MESSAGE" not in one


def test_run_history_filters_by_category_and_splits_each_run(eng):
    stock = svc.list_runs(category="Stock")
    assert [r["RUN_ID"] for r in stock["items"]] == [451, 446] and stock["total"] == 2
    assert stock["items"][0]["CATEGORY"] == "Stock" and stock["items"][0]["LOAD_MS"] == 358984
    none = svc.list_runs(category=svc.NO_CATEGORY)
    assert [r["RUN_ID"] for r in none["items"]] == [452, 449]
    assert len(svc.list_runs()["items"]) == 5


def test_the_archive_step_stores_its_time(eng):
    gda._record(449, date(2026, 11, 19), 491, "done", 1234)
    with eng.connect() as c:
        assert c.execute(text("SELECT ARCHIVE_MS, ARCHIVE_STATUS FROM [#GD_RUN] WHERE RUN_ID = 449")).fetchone() == (1234, "done")


def test_move_rename_merge_and_empty_a_category(eng):
    assert svc.set_category(42, " stock ", "test")["CATEGORY"] == "Stock"       # joins the existing spelling
    assert svc.categories() == [{"category": "Masters", "jobs": 1}, {"category": "Stock", "jobs": 3},
                                {"category": None, "jobs": 1}]
    assert svc.rename_category("stock", "Stock feeds", "test") == {"from": "stock", "to": "Stock feeds", "jobs": 3}
    assert svc.rename_category("Stock feeds", "masters", "test")["to"] == "Masters"   # merged into Masters
    assert svc.categories()[0] == {"category": "Masters", "jobs": 4}
    assert svc.rename_category("Masters", "MASTERS", "test")["to"] == "MASTERS"       # only the spelling changes
    assert svc.rename_category("MASTERS", "", "test") == {"from": "MASTERS", "to": None, "jobs": 4}
    assert svc.categories() == [{"category": None, "jobs": 5}]
    with pytest.raises(KeyError):
        svc.set_category(999, "X", "test")
