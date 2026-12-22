"""
tools/launcher/busy_check.py — START_SERVERS.cmd update refuses to restart while work is running (2026-12-14).

Exit 0 nothing running · 2 a listing run / background job / Get Data load running · 3 only long SQL from this server
· 1 the database could not be checked. Stale rows (a run whose backend died) are skipped by their time window.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_busy_check_sqlserver.py -v

The real tables are replaced by global temp tables (##...) of the same shape, dropped at the end.
"""
from __future__ import annotations

import importlib.util
import os

import pytest

from sqlalchemy import create_engine, text

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAMES = {"ARS_LISTING_SESSIONS": "##bc_ls", "ARS_ASYNC_JOBS": "##bc_jobs", "GD_RUN": "##bc_gd"}


def _load_busy_check():
    spec = importlib.util.spec_from_file_location("busy_check", os.path.join(ROOT, "tools", "launcher", "busy_check.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture()
def bc(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN))
    with e.begin() as c:
        for t in NAMES.values():
            c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
        c.execute(text(f"CREATE TABLE {NAMES['ARS_LISTING_SESSIONS']} (SESSION_ID NVARCHAR(50), USER_NAME NVARCHAR(200), "
                       f"STARTED_AT DATETIME, STATUS NVARCHAR(20))"))
        c.execute(text(f"CREATE TABLE {NAMES['ARS_ASYNC_JOBS']} (job_id NVARCHAR(50), kind NVARCHAR(20), "
                       f"status NVARCHAR(20), created_at DATETIME, started_by NVARCHAR(100))"))
        c.execute(text(f"CREATE TABLE {NAMES['GD_RUN']} (RUN_ID BIGINT, JOB_NAME NVARCHAR(200), STEP NVARCHAR(200), "
                       f"STATUS NVARCHAR(20), STARTED_AT DATETIME2(0), HEARTBEAT_AT DATETIME2(0))"))
    m = _load_busy_check()
    checks = []
    for label, sql, hard in m.CHECKS:
        for real, tmp in NAMES.items():
            sql = sql.replace(f"FROM {real} ", f"FROM {tmp} ")
        checks.append((label, sql, hard))
    monkeypatch.setattr(m, "CHECKS", checks)
    import app.database.session as sess
    monkeypatch.setattr(sess, "get_data_engine", lambda: e)
    yield m, e
    with e.begin() as c:
        for t in NAMES.values():
            c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    e.dispose()


GD_NOW = "SYSUTCDATETIME()"      # Get Data's clock before its IST switch (conftest: nothing switched)


def _sql(e, sql):
    with e.begin() as c:
        c.execute(text(sql))


def test_nothing_running_and_stale_rows_are_skipped(bc, capsys):
    m, e = bc
    _sql(e, f"INSERT INTO {NAMES['ARS_LISTING_SESSIONS']} VALUES ('20261212_102231_703','a',DATEADD(DAY,-2,SYSDATETIME()),'RUNNING')")
    _sql(e, f"INSERT INTO {NAMES['ARS_ASYNC_JOBS']} VALUES ('j1','do','running',DATEADD(HOUR,-7,SYSDATETIME()),'a'), "
            f"('j2','do','done',SYSDATETIME(),'a')")
    _sql(e, f"INSERT INTO {NAMES['GD_RUN']} VALUES (9,'MASTER','Merging','running',DATEADD(HOUR,-3,{GD_NOW}),"
            f"DATEADD(MINUTE,-40,{GD_NOW}))")
    assert m.main() == 0
    out = capsys.readouterr().out
    assert "[BUSY]" not in out and "[OK] No listing run" in out


def test_a_running_listing_blocks(bc, capsys):
    m, e = bc
    _sql(e, f"INSERT INTO {NAMES['ARS_LISTING_SESSIONS']} VALUES ('20261214_101500_001','santosh',SYSDATETIME(),'RUNNING')")
    assert m.main() == 2
    assert "[BUSY] Listing run: 20261214_101500_001 | santosh" in capsys.readouterr().out


def test_a_running_or_queued_background_job_blocks(bc, capsys):
    m, e = bc
    _sql(e, f"INSERT INTO {NAMES['ARS_ASYNC_JOBS']} VALUES ('61511c419a5a','do','queued',SYSDATETIME(),'superadmin')")
    assert m.main() == 2
    assert "61511c419a5a | do | superadmin" in capsys.readouterr().out


@pytest.mark.parametrize("switched", [False, True])
def test_a_live_get_data_load_blocks(bc, capsys, monkeypatch, _ist_switch_pinned, switched):
    """On Get Data's own clock, before and after its IST switch: compared with SYSDATETIME() only, a running load
    looked 5½ hours old and was never seen (found 2026-12-15)."""
    from app.core import ist_time
    m, e = bc
    if switched:
        monkeypatch.setattr(ist_time, "db_now", lambda part: "SYSDATETIME()")
    now = ist_time.db_now(ist_time.STEP1)
    assert now == ("SYSDATETIME()" if switched else GD_NOW)
    _sql(e, f"INSERT INTO {NAMES['GD_RUN']} VALUES (435,'PRODUCT MASTER','Merging changes','running',"
            f"DATEADD(MINUTE,-50,{now}),DATEADD(SECOND,-20,{now}))")
    assert m.main() == 2
    assert "[BUSY] Get Data load: 435 | PRODUCT MASTER" in capsys.readouterr().out


@pytest.mark.parametrize("wanted, runs, rc", [(True, True, 0), (True, False, 2), (False, True, 2)])
def test_pages_only_lets_a_load_go_on_only_when_the_jobs_process_has_it(bc, monkeypatch, wanted, runs, rc):
    """START_SERVERS.cmd pages. Switched on but not restarted yet: the load still runs in the backend itself."""
    import jobs_main
    from app.core import process_role
    m, e = bc
    monkeypatch.setattr(process_role, "wanted", lambda: wanted)
    monkeypatch.setattr(jobs_main, "running", lambda: runs)
    _sql(e, f"INSERT INTO {NAMES['GD_RUN']} VALUES (435,'PRODUCT MASTER','Merging changes','running',{GD_NOW},{GD_NOW})")
    assert m.main(True) == rc and m.main() == 2
    _sql(e, f"INSERT INTO {NAMES['ARS_LISTING_SESSIONS']} VALUES ('20261214_101500_001','santosh',SYSDATETIME(),'RUNNING')")
    assert m.main(True) == 2                                   # a listing run is in the backend: always in the way


def test_long_sql_alone_asks_and_a_missing_table_is_only_a_warning(bc, monkeypatch, capsys):
    m, e = bc
    monkeypatch.setattr(m, "CHECKS", [("Long SQL from this server (> 60 s)", "SELECT 57, 75, 'SSMS'", False),
                                      ("Gone table", "SELECT 1 FROM ##bc_does_not_exist", True)])
    assert m.main() == 3
    out = capsys.readouterr().out
    assert "[BUSY] Long SQL from this server (> 60 s): 57 | 75 | SSMS" in out
    assert "[WARN] Gone table: not checked" in out


def test_no_database_is_exit_1(bc, monkeypatch, capsys):
    m, _ = bc
    import app.database.session as sess
    bad = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN.replace("SQLEXPRESS", "NO_SUCH_INSTANCE_X"),
                                                                           timeout=2))
    monkeypatch.setattr(sess, "get_data_engine", lambda: bad)
    assert m.main() == 1
    assert "[WARN] Could not check the database" in capsys.readouterr().out
