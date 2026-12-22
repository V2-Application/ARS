"""
ARS_DBA, Auto Indexing Phase A (scripts/dba/auto_index/*.sql) on a REAL SQL Server, as far as tempdb allows.

The script files themselves are loaded; only their names are moved into tempdb (dbo.IDX_RUN -> ##<prefix>_IDX_RUN), and
the small usp_idx_src_... procedures, which read SQL Server's own views, are replaced by fakes. Checked here:

- the Recorder: differences between two runs, and every kind of reset (SQL Server restart, database restored, database
  closed and opened, one index dropped and made again), a failed run and the run after it, sizes once a day, hints and
  query texts stored once, the clean-up;
- the quiet check: each ARS job that is running, old "running" rows left by a crash, Get Data's UTC heartbeat before and
  after the IST switch, the window, the load, and a check that fails;
- the settings procedure and the start values;
- the night maintenance with a stand-in for Ola's IndexOptimize: order, carrying on the next night, what does not fit,
  paused rebuilds, Standard Edition without ONLINE / RESUMABLE, the exclude list, a failure, skipping; and CHECKDB.

NOT checked here (this login has no VIEW SERVER STATE, no CREATE DATABASE and no SQL Agent): the real reads, the
database, the jobs, Query Store and Ola's own procedures. They are checked on the server after the install.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod), DATABASE=tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_index_recorder_sqlserver.py -v

The tests of the script texts (first part) need no server and always run.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import uuid
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIR = os.path.join(ROOT, "scripts", "dba", "auto_index")
_spec = importlib.util.spec_from_file_location("ars_dba_install", os.path.join(DIR, "install.py"))
installer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(installer)

DSN = os.getenv("ARS_TEST_MSSQL")
needs_sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
OWN = ["001_create_db.sql", "010_tables.sql", "030_procs.sql", "035_maintenance_procs.sql", "040_agent_jobs.sql",
       "050_query_store.sql", "090_seed_settings_exclude.sql"]


def _read(name):
    with open(os.path.join(DIR, name), encoding="utf-8-sig") as f:
        return f.read()


def _code(name):
    """The script without its comments."""
    return re.sub(r"--.*", "", re.sub(r"/\*.*?\*/", "", _read(name), flags=re.S))


# ── The script texts (no server needed) ──────────────────────────────────────

def test_every_own_script_is_a_step_of_the_installer():
    names = {n for _, n, _ in installer.STEPS}
    assert set(OWN) <= names
    order = [s for s, _, _ in installer.STEPS]
    assert order.index("090") < order.index("040")      # settings before the first job run


@pytest.mark.parametrize("name", OWN)
def test_times_are_ist_and_text_is_english(name):
    text = _read(name)
    assert not re.search(r"SYSUTCDATETIME|GETUTCDATE|SYSDATETIMEOFFSET", text)
    assert text.isascii()


def test_rows_are_never_counted_with_allocation_units():
    for name in OWN:
        assert "allocation_units" not in _code(name), name


def test_no_backup_job_no_mail():
    jobs = _code("040_agent_jobs.sql")
    assert "BACKUP" not in jobs.upper() and "notify_email" not in jobs
    assert "126, 1, 0, 1, 40000" in jobs        # Monday to Saturday, once, 04:00:00
    assert "8, 1,   1, 0, 1, 40000" in jobs     # Sunday, once, 04:00:00


def test_plan_correction_can_run_alone():
    a = installer.script("050A", "050_query_store.sql")
    b = installer.script("050B", "050_query_store.sql")
    assert a.count("FORCE_LAST_GOOD_PLAN = ON") == 2 and "MAX_STORAGE_SIZE_MB" not in a
    assert b.count("MAX_STORAGE_SIZE_MB = 4096") == 2 and "AUTOMATIC_TUNING" not in b


def test_vendor_files_are_unchanged():
    """020 holds Ola Hallengren's files as they were downloaded (UTF-8 with a mark at the start, CRLF)."""
    text = _read("020_ola_maintenance_solution.sql").replace("\r\n", "\n")
    sums = dict(re.findall(r"^ {5}(\w+\.sql) +([0-9a-f]{64})$", text, flags=re.M))
    assert list(sums) == ["CommandLog.sql", "CommandExecute.sql", "IndexOptimize.sql", "DatabaseIntegrityCheck.sql"]
    for name, want in sums.items():
        body = re.search(rf"-- >>> {re.escape(name)}\n(.*)\n-- <<< {re.escape(name)}\n", text, flags=re.S)[1]
        assert hashlib.sha256(b"\xef\xbb\xbf" + body.replace("\n", "\r\n").encode()).hexdigest() == want, name
    assert "DatabaseBackup]" not in text and "sp_add_job" not in text


def test_go_splitting():
    sql = "/* only a comment */\nGO\nSELECT 1;\nGO -- next\n  go  \nPRINT 'GO on';\nGO\n-- end\n"
    assert installer.batches(sql) == ["SELECT 1;", "PRINT 'GO on';"]


def test_apply_needs_the_right_server_name(monkeypatch, capsys):
    class Cur:
        ran = []
        messages = []

        def execute(self, sql):
            self.ran.append(sql)
            return self

        def fetchone(self):
            return ("OTHERSERVER", "16.0", "Developer Edition")

    class Conn:
        def cursor(self):
            return Cur()
    monkeypatch.setattr(installer, "connect", lambda: ("OTHERSERVER", Conn()))
    assert installer.main(["--apply", "HOPC871", "--only", "030"]) == 2
    assert len(Cur.ran) == 1 and "Nothing was run" in capsys.readouterr().out
    assert installer.main(["--only", "030"]) == 0 and len(Cur.ran) == 1      # without --apply nothing is run


# ── On SQL Server ────────────────────────────────────────────────────────────

JOB_TABLES = {
    "ARS_LISTING_SESSIONS": "SESSION_ID nvarchar(50), STATUS nvarchar(20), STARTED_AT datetime",
    "GD_RUN": "RUN_ID bigint, STATUS nvarchar(20), STARTED_AT datetime2(0), HEARTBEAT_AT datetime2(0)",
    "ARS_ALLOC_MAJCAT_QUEUE": "BATCH_ID nvarchar(50), STATUS nvarchar(20), CREATED_AT datetime, PICKED_AT datetime",
    "ARS_ASYNC_JOBS": "job_id nvarchar(50), status nvarchar(20), created_at datetime, updated_at datetime",
    "ARS_REPORT_RUNS": "RUN_ID bigint, STATUS nvarchar(20), STARTED_AT datetime",
    "ARS_HIST_RUN_LOG": "LOG_ID bigint, STATUS varchar(12), STARTED_AT datetime2(0), ENDED_AT datetime2(0)",
    "ARS_GRID_BUILDER": "id int, last_run_status nvarchar(50), updated_at datetime",
    "ARS_RPT_MSA_ALLOC_BUILD": "BATCH_ID nvarchar(50), STATUS nvarchar(20), STARTED_AT datetime",
    "ARS_RPT_MSA_ALLOC_FIT": "BATCH_ID nvarchar(50), MAJ_CAT nvarchar(100), BUILT_AT datetime",
    "msa_storage_jobs": "id int, status varchar(20), created_at datetime, started_at datetime",
}


class Dba:
    """ARS_DBA inside tempdb, under its own prefix."""

    def __init__(self):
        import pyodbc
        self.p = "##dba" + uuid.uuid4().hex[:8]
        self.c = pyodbc.connect(DSN, autocommit=True, timeout=10)
        self.cur = self.c.cursor()
        self.cur.execute("SET QUOTED_IDENTIFIER OFF")     # as SQL Agent runs its steps
        for name in ("010_tables.sql", "030_procs.sql", "035_maintenance_procs.sql", "090_seed_settings_exclude.sql"):
            for b in installer.batches(_read(name)):
                self.run(b)
        for t, cols in JOB_TABLES.items():
            self.run(f"CREATE TABLE {self.p}_{t} ({cols})")
        self.fakes()
        for k, v in (("MONITORED_DBS", "master,tempdb"), ("ARS_DATA_DB", "tempdb"), ("ARS_APP_DB", "tempdb"), ("MAINT_RECHECK_SEC", "3600")):
            self.run(f"UPDATE dbo.IDX_SETTINGS SET SETTING_VALUE = N'{v}' WHERE SETTING_KEY = '{k}'")

    def name(self, sql):
        """The same SQL with ARS_DBA's names moved to tempdb."""
        sql = re.sub(r"(?m)^USE \[ARS_DBA\];", "", sql)
        sql = re.sub(r"\bdbo\.(IDX_\w+|usp_idx_\w+|CommandLog|IndexOptimize|DatabaseIntegrityCheck|FAKE_\w+)", rf"{self.p}_\1", sql)
        sql = re.sub(r"\bCONSTRAINT (\w+)", lambda m: f"CONSTRAINT {self.p[2:]}_{m[1]}", sql)
        sql = re.sub(r"N'(" + "|".join(JOB_TABLES) + ")'", rf"N'{self.p}_\1'", sql)
        return sql.replace(".dbo.ARS_TIME_IST_SWITCH", f".dbo.{self.p}_ARS_TIME_IST_SWITCH")

    def run(self, sql, *a):
        self.cur.execute(self.name(sql), *a)
        while self.cur.nextset():
            pass

    def rows(self, sql, *a):
        return [tuple(r) for r in self.cur.execute(self.name(sql), *a).fetchall()]

    def one(self, sql, *a):
        return self.rows(sql, *a)[0]

    def fakes(self):
        self.run("CREATE TABLE dbo.FAKE_DB (DB sysname, STARTED datetime2(3), CREATED datetime2(3), IO bigint)")
        self.run("CREATE TABLE dbo.FAKE_USAGE (DB sysname, O int, I int, T sysname, N sysname NULL, SEEKS bigint, SCANS bigint, LOOKUPS bigint, UPDATES bigint)")
        self.run("CREATE TABLE dbo.FAKE_MISSING (DB sysname, T sysname, EQ nvarchar(400), INEQ nvarchar(400), INCL nvarchar(400), SEEKS bigint, SCANS bigint)")
        self.run("CREATE TABLE dbo.FAKE_Q (DB sysname, AT datetime2(0), QID bigint, QH binary(8), PID bigint, N bigint)")
        self.run("CREATE TABLE dbo.FAKE_LOAD (CPU int, ACTIVE int, HEAVY nvarchar(60))")
        self.run("INSERT dbo.FAKE_LOAD VALUES (3, 0, NULL)")
        self.run("CREATE TABLE dbo.FAKE_IX (DB sysname, O int, I int, T sysname, N sysname, MB decimal(18,2), PAUSED bit, FRAG int)")
        self.run("CREATE TABLE dbo.FAKE_STATS (DB sysname, O int, T sysname, CHANGED bigint)")
        self.run("CREATE TABLE dbo.FAKE_CFG (ONLINE_OK bit, FAIL_ON nvarchar(400) NULL, BUSY_AFTER int NULL, PAUSE_ON nvarchar(400) NULL)")
        self.run("INSERT dbo.FAKE_CFG VALUES (1, NULL, NULL, NULL)")
        self.run("""CREATE TABLE dbo.FAKE_CALLS (ID int IDENTITY, PROC_NAME varchar(30), DBS nvarchar(300), IX nvarchar(600), HIGH nvarchar(100) NULL,
                    RESUMABLE char(1) NULL, LOW_WAIT int NULL, STATS nvarchar(10) NULL, PHYSICAL char(1) NULL, SECS int NULL, LOGGED char(1) NULL, EXECUTED char(1) NULL)""")
        self.run("""CREATE TABLE dbo.CommandLog (ID int IDENTITY PRIMARY KEY, DatabaseName sysname NULL, ObjectName sysname NULL, IndexName sysname NULL,
                    Command nvarchar(max), CommandType nvarchar(60), StartTime datetime2, EndTime datetime2 NULL, ErrorNumber int NULL, ErrorMessage nvarchar(max) NULL)""")
        self.run("CREATE OR ALTER PROCEDURE dbo.usp_idx_src_db @db sysname AS SELECT STARTED, CREATED, IO FROM dbo.FAKE_DB WHERE DB = @db")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_usage @db sysname AS
                    SELECT O, I, N'dbo', T, N, SEEKS, SCANS, LOOKUPS, UPDATES, CAST(NULL AS datetime2(0)) FROM dbo.FAKE_USAGE WHERE DB = @db""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_ops @db sysname AS
                    SELECT O, I, N'dbo', T, N, UPDATES, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 FROM dbo.FAKE_USAGE WHERE DB = @db""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_missing @db sysname AS
                    SELECT HASHBYTES('SHA2_256', CONCAT(@db, T, EQ, INEQ, INCL)), N'dbo', T, EQ, INEQ, INCL, SEEKS, SCANS, 10.5, 90.0 FROM dbo.FAKE_MISSING WHERE DB = @db""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_size @db sysname AS
                    SELECT O, I, N'dbo', T, N, N'HEAP', 100, 1.5, N'NONE' FROM dbo.FAKE_USAGE WHERE DB = @db""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_queries @db sysname, @since datetime2(0) AS
                    SELECT AT, QID, QH, PID, N, 1.5, 2.5, 10 FROM dbo.FAKE_Q WHERE DB = @db AND AT > @since""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_query_text @db sysname AS
                    SELECT QUERY_ID, CONCAT(N'SELECT ', QUERY_ID), N'ARS_pend_alc' FROM #need""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_load @dbs nvarchar(400), @cpu_pct int OUTPUT, @active int OUTPUT, @heavy nvarchar(400) OUTPUT AS
                    SELECT @cpu_pct = CPU, @active = ACTIVE, @heavy = HEAVY FROM dbo.FAKE_LOAD""")
        self.run("CREATE OR ALTER PROCEDURE dbo.usp_idx_src_edition @online bit OUTPUT AS SELECT @online = ONLINE_OK FROM dbo.FAKE_CFG")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_index_list @db sysname, @min_pages int AS
                    SELECT O, I, N'dbo', T, N, MB, PAUSED FROM dbo.FAKE_IX WHERE DB = @db""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_is_paused @db sysname, @object_id int, @index_id int, @paused bit OUTPUT AS
                    SELECT @paused = PAUSED FROM dbo.FAKE_IX WHERE DB = @db AND O = @object_id AND I = @index_id""")
        self.run("CREATE OR ALTER PROCEDURE dbo.usp_idx_src_stats_list @db sysname, @level int AS SELECT O, N'dbo', T, CHANGED FROM dbo.FAKE_STATS WHERE DB = @db")
        self.run("CREATE OR ALTER PROCEDURE dbo.usp_idx_src_check_list AS SELECT v FROM (VALUES (N'Rep_Data'), (N'Claude')) x(v)")
        # Stand-ins for Ola's procedures: the parameters used by our code, the same log table, an error like his
        self.run("""CREATE OR ALTER PROCEDURE dbo.IndexOptimize @Databases nvarchar(max), @Indexes nvarchar(max), @FragmentationLow nvarchar(max) = NULL,
                @FragmentationMedium nvarchar(max) = NULL, @FragmentationHigh nvarchar(max) = NULL, @FragmentationLevel1 int = 5, @FragmentationLevel2 int = 30,
                @MinNumberOfPages int = 1000, @MaxDOP int = NULL, @Resumable nvarchar(max) = N'N', @WaitAtLowPriorityMaxDuration int = NULL,
                @WaitAtLowPriorityAbortAfterWait nvarchar(max) = NULL, @UpdateStatistics nvarchar(max) = NULL, @StatisticsModificationLevel int = NULL,
                @TimeLimit int = NULL, @LockTimeout int = NULL, @LogToTable nvarchar(max) = N'N', @Execute nvarchar(max) = N'Y' AS
            SET NOCOUNT ON;
            INSERT dbo.FAKE_CALLS (PROC_NAME, DBS, IX, HIGH, RESUMABLE, LOW_WAIT, STATS, SECS, LOGGED, EXECUTED)
            VALUES ('IndexOptimize', @Databases, @Indexes, @FragmentationHigh, @Resumable, @WaitAtLowPriorityMaxDuration, @UpdateStatistics, @TimeLimit, @LogToTable, @Execute);
            IF @Execute = N'N' RETURN;
            DECLARE @frag int, @t sysname, @n sysname, @cfg nvarchar(400), @pause nvarchar(400);
            SELECT @frag = FRAG, @t = T, @n = N FROM dbo.FAKE_IX WHERE @Indexes = CONCAT(QUOTENAME(DB), N'.[dbo].', QUOTENAME(T), N'.', QUOTENAME(N));
            SELECT @cfg = FAIL_ON, @pause = PAUSE_ON FROM dbo.FAKE_CFG;
            IF @frag >= @FragmentationLevel1 OR @UpdateStatistics IS NOT NULL
                INSERT dbo.CommandLog (DatabaseName, ObjectName, IndexName, Command, CommandType, StartTime, EndTime, ErrorNumber)
                VALUES (@Databases, @t, @n, CASE WHEN @UpdateStatistics IS NOT NULL THEN N'UPDATE STATISTICS x' WHEN @frag >= @FragmentationLevel2 THEN N'ALTER INDEX x REBUILD' ELSE N'ALTER INDEX x REORGANIZE' END,
                        N'ALTER_INDEX', SYSDATETIME(), CASE WHEN @n = @cfg THEN NULL ELSE SYSDATETIME() END, CASE WHEN @n = @cfg THEN NULL ELSE 0 END);
            IF @n = @pause UPDATE dbo.FAKE_IX SET PAUSED = 1 WHERE N = @n;
            IF (SELECT COUNT(*) FROM dbo.FAKE_CALLS) = (SELECT BUSY_AFTER FROM dbo.FAKE_CFG)
                INSERT """ + self.p + """_ARS_LISTING_SESSIONS VALUES (N'S1', N'RUNNING', SYSDATETIME());
            IF @n = @cfg OR @n = @pause RAISERROR(N'Msg 1222, Lock request time out period exceeded.', 16, 1);""")
        self.run("""CREATE OR ALTER PROCEDURE dbo.DatabaseIntegrityCheck @Databases nvarchar(max), @CheckCommands nvarchar(max), @PhysicalOnly nvarchar(max), @NoInformationalMessages nvarchar(max), @MaxDOP int, @LogToTable nvarchar(max) AS
            SET NOCOUNT ON;
            INSERT dbo.FAKE_CALLS (PROC_NAME, DBS, PHYSICAL) VALUES ('DatabaseIntegrityCheck', @Databases, @PhysicalOnly);
            DECLARE @err int = CASE WHEN @Databases = (SELECT FAIL_ON FROM dbo.FAKE_CFG) THEN 8990 ELSE 0 END;
            INSERT dbo.CommandLog (DatabaseName, Command, CommandType, StartTime, EndTime, ErrorNumber)
            VALUES (@Databases, N'DBCC CHECKDB', N'DBCC_CHECKDB', SYSDATETIME(), SYSDATETIME(), @err);   -- a number, no text
            RETURN @err;""")

    def record(self):
        self.run("EXEC dbo.usp_idx_record")
        return self.one("SELECT MAX(SNAP_AT) FROM dbo.IDX_DB_STATE")[0]

    def quiet(self, at=None, window=0):
        self.cur.execute(self.name("EXEC dbo.usp_idx_is_quiet @check_window = ?, @now = ?"), window, at)
        while self.cur.description is None:
            self.cur.nextset()
        r = self.cur.fetchone()
        return r.IS_QUIET, r.REASON

    def close(self):
        # Sessions own ## objects: closing the connection drops them all (pooling is off, see conftest.py)
        self.c.close()


@pytest.fixture()
def d():
    x = Dba()
    yield x
    x.close()


START = datetime(2026, 12, 14, 9, 14, 11)


def _db(d, started=START, created=datetime(2026, 12, 14, 11, 22, 50), io=1000, db="master"):
    d.run("DELETE dbo.FAKE_DB WHERE DB = ?", db)
    d.run("INSERT dbo.FAKE_DB VALUES (?, ?, ?, ?)", db, started, created, io)


def _usage(d, *rows, db="master"):
    """rows = (index_id, name, seeks, scans, lookups, updates) of table ARS_pend_alc"""
    d.run("DELETE dbo.FAKE_USAGE WHERE DB = ?", db)
    for i, n, *v in rows:
        d.run("INSERT dbo.FAKE_USAGE VALUES (?, 100, ?, N'ARS_pend_alc', ?, ?, ?, ?, ?)", db, i, n, *v)


def _delta(d, snap, index_id=1):
    return d.one("SELECT SEEKS, SCANS, LOOKUPS, UPDATES, IS_RESET FROM dbo.IDX_USAGE_SNAPSHOT WHERE SNAP_AT = ? AND INDEX_ID = ?", snap, index_id)


@pytest.fixture()
def r(d):
    """Two databases, one index each, recorded once."""
    for db in ("master", "tempdb"):
        _db(d, db=db)
        _usage(d, (1, "PK", 100, 10, 5, 50), (2, "IX_A", 40, 0, 0, 50), db=db)
    d.first = d.record()
    return d


@needs_sql
def test_first_run_counts_from_the_restore_and_the_next_run_stores_differences(r):
    assert _delta(r, r.first) == (100, 10, 5, 50, True)
    why, frm = r.one("SELECT RESET_WHY, COUNTED_FROM FROM dbo.IDX_DB_STATE WHERE DB_NAME = N'master'")
    assert why == "First run" and frm == datetime(2026, 12, 14, 11, 22, 50)     # restored after SQL Server had started
    _db(r, io=2000)
    _usage(r, (1, "PK", 130, 10, 6, 75), (2, "IX_A", 40, 0, 0, 75), (3, "IX_NEW", 7, 0, 0, 1))
    snap = r.record()
    assert _delta(r, snap, 1) == (30, 0, 1, 25, False)
    assert _delta(r, snap, 2) == (0, 0, 0, 25, False)
    assert _delta(r, snap, 3) == (7, 0, 0, 1, False)                            # an index not seen before: all of it is new
    reset, frm = r.one("SELECT IS_RESET, COUNTED_FROM FROM dbo.IDX_DB_STATE WHERE DB_NAME = N'master' AND SNAP_AT = ?", snap)
    assert (reset, frm) == (False, r.first)
    assert r.one("SELECT CUM_SEEKS FROM dbo.IDX_USAGE_SNAPSHOT WHERE SNAP_AT = ? AND INDEX_ID = 1", snap) == (130,)
    assert r.one("SELECT INSERTS, IS_RESET FROM dbo.IDX_OPS_SNAPSHOT WHERE SNAP_AT = ? AND INDEX_ID = 1", snap) == (25, False)


@needs_sql
@pytest.mark.parametrize("change, why, frm", [
    (dict(started=datetime(2026, 12, 15, 3, 0, 5), io=5000), "SQL Server restarted", datetime(2026, 12, 15, 3, 0, 5)),
    (dict(io=10), "Database was closed and opened", None),
    (dict(created=datetime(2026, 12, 15, 2, 0, 0), io=5000), "Database restored or attached", None),
])
def test_after_a_reset_the_counter_itself_is_the_difference(r, change, why, frm):
    # PK is already above its old number again: "the counter went down" alone would miss that and store 20
    _db(r, **change)
    _usage(r, (1, "PK", 120, 12, 5, 60), (2, "IX_A", 3, 0, 0, 1))
    snap = r.record()
    assert _delta(r, snap, 1) == (120, 12, 5, 60, True)
    assert _delta(r, snap, 2) == (3, 0, 0, 1, True)
    got = r.one("SELECT IS_RESET, RESET_WHY, COUNTED_FROM FROM dbo.IDX_DB_STATE WHERE DB_NAME = N'master' AND SNAP_AT = ?", snap)
    assert got == (True, why, frm or r.first)
    # the other database of the same server was not touched
    other = r.one("SELECT IS_RESET FROM dbo.IDX_DB_STATE WHERE DB_NAME = N'tempdb' AND SNAP_AT = ?", snap)
    assert other == (False,)


@needs_sql
def test_one_index_made_again_resets_only_itself(r):
    _usage(r, (1, "PK", 110, 10, 5, 50), (2, "IX_A", 2, 0, 0, 1))
    snap = r.record()
    assert _delta(r, snap, 1) == (10, 0, 0, 0, False)
    assert _delta(r, snap, 2) == (2, 0, 0, 1, True)
    _usage(r, (1, "PK", 110, 10, 5, 50), (2, "IX_OTHER", 900, 0, 0, 9))         # another index under the same number
    assert _delta(r, r.record(), 2) == (900, 0, 0, 9, True)


@needs_sql
def test_a_failed_run_stores_nothing_half_and_the_next_one_covers_the_gap(r):
    import pyodbc
    _usage(r, (1, "PK", 150, 10, 5, 50))
    r.run("CREATE OR ALTER PROCEDURE dbo.usp_idx_src_ops @db sysname AS THROW 50099, N'Lock request time out', 1;")
    with pytest.raises(pyodbc.Error, match="Lock request time out"):
        r.run("EXEC dbo.usp_idx_record")
    assert r.one("SELECT MAX(SNAP_AT) FROM dbo.IDX_USAGE_SNAPSHOT") == (r.first,)
    status, err = r.one("SELECT TOP (1) STATUS, ERROR_TEXT FROM dbo.IDX_RUN ORDER BY RUN_ID DESC")
    assert status == "FAILED" and "master counters: Lock request time out" in err
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_ACTIVITY")[0] == 2                # the other parts still ran
    r.run("""CREATE OR ALTER PROCEDURE dbo.usp_idx_src_ops @db sysname AS
             SELECT O, I, N'dbo', T, N, UPDATES, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 FROM dbo.FAKE_USAGE WHERE DB = @db""")
    _usage(r, (1, "PK", 170, 10, 5, 50))
    assert _delta(r, r.record())[0] == 70                                        # 100 -> 170, over both hours


@needs_sql
def test_one_database_offline_does_not_stop_the_other(r):
    import pyodbc
    r.run("DELETE dbo.FAKE_DB WHERE DB = N'master'")
    with pytest.raises(pyodbc.Error, match="master is not online"):
        r.run("EXEC dbo.usp_idx_record")
    assert r.one("SELECT TOP (1) STATUS FROM dbo.IDX_RUN ORDER BY RUN_ID DESC") == ("PARTIAL",)
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_DB_STATE WHERE DB_NAME = N'tempdb'") == (2,)


@needs_sql
def test_sizes_once_a_day_and_times_are_ist(r):
    r.record()
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_SIZE_SNAPSHOT") == (4,)           # 2 databases x 2 indexes, not 8
    off = r.one("SELECT ABS(DATEDIFF(SECOND, MAX(SAMPLED_AT), SYSDATETIME())) FROM dbo.IDX_ACTIVITY")[0]
    assert off < 30


@needs_sql
def test_hints_columns_once_numbers_every_run(r):
    r.run("INSERT dbo.FAKE_MISSING VALUES (N'master', N'ARS_pend_alc', N'[WERKS]', NULL, N'[QTY]', 20, 1)")
    a = r.record()
    r.run("UPDATE dbo.FAKE_MISSING SET SEEKS = 35")
    r.run("INSERT dbo.FAKE_MISSING VALUES (N'master', N'ARS_pend_alc', N'[MAJ_CAT]', NULL, NULL, 4, 0)")
    b = r.record()
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_MISSING_HINT") == (2,)
    assert r.rows("SELECT SEEKS, SCANS FROM dbo.IDX_MISSING_SNAPSHOT WHERE SNAP_AT = ?", a) == [(20, 1)]
    assert sorted(r.rows("SELECT SEEKS, SCANS FROM dbo.IDX_MISSING_SNAPSHOT WHERE SNAP_AT = ?", b)) == [(4, 0), (15, 0)]
    seen = r.one("SELECT FIRST_SEEN_AT, LAST_SEEN_AT FROM dbo.IDX_MISSING_HINT WHERE EQUALITY_COLS = N'[WERKS]'")
    assert seen == (a, b)


@needs_sql
def test_query_hours_are_stored_once_and_a_reused_id_is_a_new_query(r):
    now = r.one("SELECT SYSDATETIME()")[0].replace(microsecond=0)
    r.run("INSERT dbo.FAKE_Q VALUES (N'master', ?, 7, 0x0A, 70, 100)", now - timedelta(hours=2))
    r.record()
    r.record()
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_QUERY_SNAPSHOT") == (1,)
    r.run("INSERT dbo.FAKE_Q VALUES (N'master', ?, 7, 0x0B, 71, 5)", now - timedelta(hours=1))
    r.record()
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_QUERY_SNAPSHOT") == (2,)
    assert r.rows("SELECT QUERY_ID, TABLES, SQL_TEXT FROM dbo.IDX_QUERY_TEXT") == [(7, "ARS_pend_alc", "SELECT 7")] * 2


@needs_sql
def test_old_rows_are_cleaned_up(r):
    r.run("INSERT dbo.IDX_ACTIVITY (SAMPLED_AT, IS_QUIET) VALUES (DATEADD(DAY, -91, SYSDATETIME()), 1), (DATEADD(DAY, -89, SYSDATETIME()), 1)")
    r.run("""INSERT dbo.IDX_USAGE_SNAPSHOT SELECT DATEADD(DAY, -91, SNAP_AT), DB_NAME, OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME, 1,1,1,1,1,1,1,1, NULL, 0
             FROM dbo.IDX_USAGE_SNAPSHOT""")
    r.run("INSERT dbo.CommandLog (Command, StartTime) VALUES (N'old', DATEADD(DAY, -91, SYSDATETIME())), (N'new', SYSDATETIME())")
    r.record()
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_USAGE_SNAPSHOT WHERE SNAP_AT < ?", r.first) == (0,)
    assert r.one("SELECT COUNT(*) FROM dbo.IDX_ACTIVITY") == (3,)
    assert r.rows("SELECT Command FROM dbo.CommandLog") == [("new",)]


# ── Is it quiet? ─────────────────────────────────────────────────────────────

BUSY = [
    ("ARS_LISTING_SESSIONS", "N'S', N'RUNNING', DATEADD(HOUR, -{h}, SYSDATETIME())", "Listing run", 13, 25),
    ("ARS_ALLOC_MAJCAT_QUEUE", "N'B', N'IN_PROGRESS', DATEADD(HOUR, -40, SYSDATETIME()), DATEADD(HOUR, -{h}, SYSDATETIME())", "Allocation queue", 4, 25),
    ("ARS_ALLOC_MAJCAT_QUEUE", "N'B', N'PENDING', DATEADD(HOUR, -{h}, SYSDATETIME()), NULL", "Allocation queue", 4, 25),
    ("ARS_ASYNC_JOBS", "N'j', N'running', DATEADD(HOUR, -{h}, SYSDATETIME()), NULL", "Background job", 1, 7),
    ("ARS_ASYNC_JOBS", "N'j', N'queued', DATEADD(HOUR, -9, SYSDATETIME()), DATEADD(HOUR, -{h}, SYSDATETIME())", "Background job", 1, 7),
    ("ARS_REPORT_RUNS", "1, N'running', DATEADD(HOUR, -{h}, SYSDATETIME())", "Report run", 3, 7),
    ("ARS_HIST_RUN_LOG", "1, 'RUNNING', DATEADD(HOUR, -{h}, SYSDATETIME()), NULL", "History mover", 1, 7),
    ("msa_storage_jobs", "1, 'running', DATEADD(MINUTE, -{h} * 60 - 330, SYSDATETIME()), NULL", "MSA calculation", 1, 8),   # UTC
    ("ARS_GRID_BUILDER", "1, N'Running', DATEADD(MINUTE, -{h}, SYSDATETIME())", "Grid Builder", 11, 31),                 # minutes
    ("ARS_GRID_BUILDER", "1, N'Interrupted', DATEADD(MINUTE, -{h}, SYSDATETIME())", "Grid Builder", 11, 31),             # minutes
    ("ARS_RPT_MSA_ALLOC_BUILD", "N'B', N'RUNNING', DATEADD(HOUR, -{h}, SYSDATETIME())", "MSA vs Alloc build", 1, 7),
    ("ARS_RPT_MSA_ALLOC_FIT", "N'B', N'M', DATEADD(MINUTE, -{h}, SYSDATETIME())", "MSA vs Alloc pre-build", 4, 11),      # minutes
]


@needs_sql
@pytest.mark.parametrize("table, values, label, live, stale", BUSY)
def test_a_running_job_is_busy_and_an_old_row_is_ignored(d, table, values, label, live, stale):
    assert d.quiet() == (True, "Quiet")
    d.run(f"INSERT {d.p}_{table} VALUES ({values.format(h=stale)})")
    assert d.quiet() == (True, "Quiet")
    d.run(f"INSERT {d.p}_{table} VALUES ({values.format(h=live)})")
    assert d.quiet() == (False, f"ARS is running: {label} (1)")


@needs_sql
def test_finished_jobs_are_quiet(d):
    d.run(f"INSERT {d.p}_ARS_LISTING_SESSIONS VALUES (N'S', N'SUCCESS', SYSDATETIME()), (N'S2', N'CANCELLED', SYSDATETIME())")
    d.run(f"INSERT {d.p}_ARS_ALLOC_MAJCAT_QUEUE VALUES (N'B', N'DONE', SYSDATETIME(), SYSDATETIME()), (N'B', N'FAILED', SYSDATETIME(), SYSDATETIME())")
    d.run(f"INSERT {d.p}_ARS_ASYNC_JOBS VALUES (N'j', N'completed', SYSDATETIME(), SYSDATETIME())")
    d.run(f"INSERT {d.p}_ARS_GRID_BUILDER VALUES (1, N'Success', SYSDATETIME())")
    d.run(f"INSERT {d.p}_ARS_RPT_MSA_ALLOC_BUILD VALUES (N'B', N'DONE', SYSDATETIME())")
    d.run(f"INSERT {d.p}_GD_RUN VALUES (1, N'success', DATEADD(MINUTE, -331, SYSDATETIME()), DATEADD(MINUTE, -331, SYSDATETIME()))")
    assert d.quiet() == (True, "Quiet")


@needs_sql
def test_get_data_heartbeat_is_utc_until_the_ist_switch(d):
    beat = f"UPDATE {d.p}_GD_RUN SET HEARTBEAT_AT = DATEADD(MINUTE, ?, SYSDATETIME())"
    d.run(f"INSERT {d.p}_GD_RUN VALUES (671, N'running', DATEADD(MINUTE, -400, SYSDATETIME()), NULL)")
    d.run(beat, -331)                                                # UTC, one minute ago
    assert d.quiet() == (False, "ARS is running: Get Data load (1)")
    d.run(beat, -346)                                                # UTC, 16 minutes ago: the load died
    assert d.quiet() == (True, "Quiet")
    d.run(f"CREATE TABLE {d.p}_ARS_TIME_IST_SWITCH (PART nvarchar(20), SWITCHED_AT datetime2(0), UNDONE_AT datetime2(0))")
    d.run(f"INSERT {d.p}_ARS_TIME_IST_SWITCH VALUES (N'STEP1', SYSDATETIME(), NULL)")
    d.run(beat, -1)                                                  # now stored in IST
    assert d.quiet() == (False, "ARS is running: Get Data load (1)")
    d.run(beat, -331)
    assert d.quiet() == (True, "Quiet")


@needs_sql
@pytest.mark.parametrize("load, why", [
    ((40, 0, None), "CPU is 40 % (limit 40 %)"),
    ((5, 5, None), "5 requests are running (limit 5)"),
    ((5, 0, "BACKUP DATABASE"), "BACKUP DATABASE is running"),
])
def test_load_is_busy(d, load, why):
    d.run("UPDATE dbo.FAKE_LOAD SET CPU = ?, ACTIVE = ?, HEAVY = ?", *load)
    assert d.quiet() == (False, why)


@needs_sql
@pytest.mark.parametrize("at, ok", [
    (datetime(2026, 12, 14, 4, 0), True),        # Monday
    (datetime(2026, 12, 19, 5, 29), True),       # Saturday
    (datetime(2026, 12, 14, 3, 59), False),
    (datetime(2026, 12, 14, 5, 30), False),
    (datetime(2026, 12, 20, 4, 30), False),      # Sunday is for CHECKDB
])
def test_window(d, at, ok):
    quiet, why = d.quiet(at, window=1)
    assert quiet is ok
    assert ok or "is outside the window (MON,TUE,WED,THU,FRI,SAT 04:00-05:30)" in why


@needs_sql
def test_a_check_that_fails_is_not_quiet(d):
    d.run(f"DROP TABLE {d.p}_ARS_REPORT_RUNS")
    assert d.quiet() == (True, "Quiet")                              # a table this server does not have is not checked
    d.run(f"CREATE TABLE {d.p}_ARS_REPORT_RUNS (RUN_ID int)")        # its columns changed: we no longer know
    quiet, why = d.quiet()
    assert quiet is False and why.startswith("could not check Report run: Invalid column name")


# ── Settings ─────────────────────────────────────────────────────────────────

@needs_sql
def test_start_values_can_run_again_and_keep_changes(d):
    get = "SELECT SETTING_VALUE FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = '{}'"
    assert d.one(get.format("APPLY_WINDOWS")) == ("04:00-05:30",)
    assert d.one(get.format("APPLY_DAYS")) == ("MON,TUE,WED,THU,FRI,SAT",)
    n = d.one("SELECT COUNT(*) FROM dbo.IDX_SETTINGS"), d.one("SELECT COUNT(*) FROM dbo.IDX_EXCLUDE WHERE DB_NAME <> N'tempdb'")
    d.run("EXEC dbo.usp_idx_set_setting 'MAINT_STOP_AT', N' 05:15 ', N'santosh'")
    for b in installer.batches(_read("090_seed_settings_exclude.sql"))[1:]:
        d.run(b)
    assert d.one("SELECT SETTING_VALUE, UPDATED_BY FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'MAINT_STOP_AT'") == ("05:15", "santosh")
    assert n == (d.one("SELECT COUNT(*) FROM dbo.IDX_SETTINGS"), d.one("SELECT COUNT(*) FROM dbo.IDX_EXCLUDE WHERE DB_NAME <> N'tempdb'"))


@needs_sql
@pytest.mark.parametrize("key, value, msg", [
    ("NO_SUCH", "1", "Unknown setting"),
    ("KEEP_DAYS", "3", "whole number from 7 to 730"),
    ("KEEP_DAYS", "ninety", "whole number from 7 to 730"),
    ("MAINT_STOP_AT", "5.30", "a time like 05:30"),
    ("MAINT_STOP_AT", "29:30", "a time like 05:30"),
    ("APPLY_WINDOWS", "05:30-04:00", "starting before it ends"),
    ("APPLY_DAYS", "MON,FUNDAY", "days like MON"),
    ("MODE", "AUTO", "one of: OFF, RECOMMEND, AUTO_SAFE"),
    ("MONITORED_DBS", "master,NoSuchDb", "no such database"),
    ("MODE", "  ", "needs a value"),
    ("MAINT_REORG_PCT", "40", "must be lower than MAINT_REBUILD_PCT"),
    ("MAINT_REBUILD_PCT", "10", "must be lower than MAINT_REBUILD_PCT"),
])
def test_wrong_values_are_refused(d, key, value, msg):
    import pyodbc
    before = d.rows("SELECT SETTING_KEY, SETTING_VALUE FROM dbo.IDX_SETTINGS ORDER BY 1")
    with pytest.raises(pyodbc.Error, match=re.escape(msg)):
        d.run("EXEC dbo.usp_idx_set_setting ?, ?, N'x'", key, value)
    assert before == d.rows("SELECT SETTING_KEY, SETTING_VALUE FROM dbo.IDX_SETTINGS ORDER BY 1")


@needs_sql
def test_good_values_are_tidied(d):
    d.run("EXEC dbo.usp_idx_set_setting 'APPLY_WINDOWS', N'04:00-05:30, 13:30-14:30', N'x'")
    d.run("EXEC dbo.usp_idx_set_setting 'APPLY_DAYS', N'mon, tue', N'x'")
    d.run("EXEC dbo.usp_idx_set_setting 'MAINT_REORG_PCT', N'39', N'x'")
    assert d.one("SELECT SETTING_VALUE FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'APPLY_WINDOWS'") == ("04:00-05:30,13:30-14:30",)
    assert d.quiet(datetime(2026, 12, 14, 13, 45), window=1)[0] is True
    assert d.quiet(datetime(2026, 12, 16, 13, 45), window=1)[0] is False        # a Wednesday


# ── Night maintenance ────────────────────────────────────────────────────────

def _ix(d, *rows):
    """rows = (index name, MB, fragmentation[, paused])"""
    for n, (name, mb, frag, *p) in enumerate(rows, 1):
        d.run("INSERT dbo.FAKE_IX VALUES (N'master', 100, ?, N'ARS_pend_alc', ?, ?, ?, ?)", n, name, mb, p[0] if p else 0, frag)


def _night(d, minutes=60):
    d.run("DELETE dbo.FAKE_CALLS")
    d.run("EXEC dbo.usp_idx_maint_index @minutes = ?", minutes)
    calls = [re.search(r"\[([^\]]+)\]$", ix)[1] for (ix,) in d.rows("SELECT IX FROM dbo.FAKE_CALLS WHERE STATS IS NULL ORDER BY ID")]
    return calls, d.one("SELECT TOP (1) STATUS, DETAIL, ERROR_TEXT FROM dbo.IDX_RUN ORDER BY RUN_ID DESC")


@needs_sql
def test_biggest_first_and_the_next_night_carries_on(d):
    _ix(d, ("SMALL", 10, 80), ("BIG", 15000, 90), ("MID", 5000, 20), ("FINE", 3000, 2))
    d.run("UPDATE dbo.FAKE_CFG SET BUSY_AFTER = 2")                  # a listing run starts after two indexes
    calls, (status, detail, _) = _night(d)
    assert calls == ["BIG", "MID"] and status == "DONE"
    assert "1 rebuilt, 1 reorganized, 0 not needed, 0 paused, 0 failed, 2 left for the next night (stopped, the server was no longer quiet" in detail
    assert "Statistics" not in detail
    d.run(f"DELETE {d.p}_ARS_LISTING_SESSIONS")
    d.run("UPDATE dbo.FAKE_CFG SET BUSY_AFTER = NULL")
    d.run("UPDATE dbo.IDX_MAINT_STATE SET LAST_TRIED_AT = DATEADD(DAY, -1, LAST_TRIED_AT)")
    calls, (_, detail, _) = _night(d)
    assert calls == ["FINE", "SMALL", "BIG", "MID"]                  # the ones that had no turn yet go first
    assert "0 left for the next night (all done)" in detail
    got = dict(d.rows("SELECT INDEX_NAME, LAST_RESULT FROM dbo.IDX_MAINT_STATE"))
    assert got == {"BIG": "REBUILT", "MID": "REORGANIZED", "FINE": "NOT_NEEDED", "SMALL": "REBUILT"}


@needs_sql
def test_what_does_not_fit_waits_and_keeps_its_place(d):
    # 60 minutes by hand: 45 for indexes. At 2,000 MB a minute an index of 80,000 MB needs 40.
    _ix(d, ("A_80GB", 80000, 90), ("B_120GB", 120000, 90), ("C_1GB", 1000, 90))
    d.run("UPDATE dbo.FAKE_CFG SET ONLINE_OK = 0")                   # cannot pause, so bigger than the window never starts
    calls, (_, detail, _) = _night(d)
    assert calls == ["A_80GB", "C_1GB"] and "1 left for the next night (the rest did not fit in the time left)" in detail
    d.run("UPDATE dbo.FAKE_CFG SET ONLINE_OK = 1")                   # can pause: it may start, but only as the first of the night
    calls, _ = _night(d)
    assert calls[0] == "B_120GB" and set(calls[1:]) == {"A_80GB", "C_1GB"}


@needs_sql
def test_a_paused_rebuild_is_first_the_next_night(d):
    _ix(d, ("A", 5000, 90), ("B", 4000, 90), ("C", 100, 90))
    d.run("UPDATE dbo.FAKE_CFG SET PAUSE_ON = N'B'")
    calls, (status, detail, _) = _night(d)
    assert calls == ["A", "B"] and status == "DONE" and "1 paused, 0 failed, 1 left" in detail
    assert d.one("SELECT LAST_RESULT FROM dbo.IDX_MAINT_STATE WHERE INDEX_NAME = N'B'") == ("PAUSED",)
    d.run("UPDATE dbo.FAKE_CFG SET PAUSE_ON = NULL")
    assert _night(d)[0][0] == "B"


@needs_sql
def test_standard_edition_never_gets_online_or_resumable(d):
    _ix(d, ("BIG", 5000, 90), ("SMALL", 500, 90))
    _night(d)
    assert d.rows("SELECT DISTINCT HIGH, RESUMABLE, LOW_WAIT FROM dbo.FAKE_CALLS") == [("INDEX_REBUILD_ONLINE,INDEX_REORGANIZE", "Y", 1)]
    d.run("UPDATE dbo.FAKE_CFG SET ONLINE_OK = 0")
    _night(d)
    assert d.rows("SELECT HIGH, RESUMABLE, LOW_WAIT FROM dbo.FAKE_CALLS ORDER BY ID") == [
        ("INDEX_REORGANIZE", "N", None), ("INDEX_REBUILD_OFFLINE,INDEX_REORGANIZE", "N", None)]


@needs_sql
def test_a_failed_index_is_noted_and_the_night_goes_on(d):
    _ix(d, ("A", 500, 90), ("B", 400, 90))
    d.run("UPDATE dbo.FAKE_CFG SET FAIL_ON = N'A'")
    calls, (status, detail, _) = _night(d)
    assert calls == ["A", "B"] and status == "PARTIAL" and "1 rebuilt" in detail and "1 failed" in detail
    res, err = d.one("SELECT LAST_RESULT, LAST_ERROR FROM dbo.IDX_MAINT_STATE WHERE INDEX_NAME = N'A'")
    assert res == "FAILED" and "Lock request time out" in err
    assert d.one("SELECT COUNT(*) FROM dbo.CommandLog WHERE EndTime IS NULL") == (0,)


@needs_sql
def test_excluded_tables_are_skipped_and_statistics_come_last(d):
    _ix(d, ("A", 500, 90))
    d.run("INSERT dbo.FAKE_IX VALUES (N'master', 200, 1, N'ZZ_TEST', N'PK_ZZ', 9000, 0, 99), (N'master', 201, 1, N'ARS_LISTING', N'IX_L', 9000, 0, 99)")
    d.run("INSERT dbo.FAKE_STATS VALUES (N'master', 100, N'ARS_pend_alc', 500), (N'master', 300, N'ET_STORE_STOCK', 9000), (N'master', 200, N'ZZ_TEST', 99999)")
    d.run("""INSERT dbo.IDX_EXCLUDE (DB_NAME, TABLE_PATTERN, KIND, SKIP_MAINT, REASON) VALUES
             (N'master', N'ZZ%', 'EXCLUDE', 1, N't'), (N'master', N'ARS[_]LISTING', 'EXCLUDE', 1, N't'), (N'master', N'%', 'EXCLUDE', 0, N't')""")
    calls, (status, detail, _) = _night(d)
    assert calls == ["A"] and "Statistics: 2 tables updated, 0 failed, 0 left (all done)" in detail
    assert d.rows("SELECT IX FROM dbo.FAKE_CALLS WHERE STATS = N'ALL' ORDER BY ID") == [("[master].[dbo].[ET_STORE_STOCK]",), ("[master].[dbo].[ARS_pend_alc]",)]


@needs_sql
def test_the_night_is_skipped_when_ars_is_running_or_it_is_too_late(d):
    _ix(d, ("A", 500, 90))
    d.run(f"INSERT {d.p}_ARS_LISTING_SESSIONS VALUES (N'S', N'RUNNING', SYSDATETIME())")
    calls, (status, detail, _) = _night(d)
    assert calls == [] and status == "SKIPPED" and detail == "The server was not quiet. ARS is running: Listing run (1)"
    d.run(f"DELETE {d.p}_ARS_LISTING_SESSIONS")
    d.run("UPDATE dbo.IDX_SETTINGS SET SETTING_VALUE = N'00:00' WHERE SETTING_KEY = 'MAINT_STOP_AT'")
    calls, (status, detail, _) = _night(d, None)
    assert calls == [] and status == "SKIPPED" and "Too late to start" in detail
    assert _night(d)[1][0] == "DONE"                                 # the lock was given back each time


@needs_sql
def test_a_trial_run_changes_nothing(d):
    _ix(d, ("A", 500, 90), ("B", 400, 90))
    d.run("INSERT dbo.FAKE_STATS VALUES (N'master', 100, N'ARS_pend_alc', 500)")
    d.run("EXEC dbo.usp_idx_maint_index @minutes = 60, @execute = 'N'")
    assert d.rows("SELECT DISTINCT LOGGED, EXECUTED FROM dbo.FAKE_CALLS") == [("N", "N")]
    assert d.one("SELECT COUNT(*) FROM dbo.IDX_MAINT_STATE") == (0,)             # the next night does not think they had their turn
    assert d.one("SELECT STATUS, DETAIL FROM dbo.IDX_RUN") == (
        "DONE", "Trial run, nothing was changed. Indexes: 2 looked at, 0 failed, 0 not reached (all done). Statistics: 1 tables looked at, 0 failed (all done)")


@needs_sql
def test_a_run_that_was_cut_off_is_closed_by_the_next(d):
    d.run("INSERT dbo.IDX_RUN (KIND, STATUS) VALUES ('INDEX', 'RUNNING')")
    _night(d)
    assert d.one("SELECT TOP (1) STATUS, ERROR_TEXT FROM dbo.IDX_RUN ORDER BY RUN_ID") == ("FAILED", "The run was cut off.")


@needs_sql
def test_checkdb(d):
    import pyodbc
    d.run("EXEC dbo.usp_idx_maint_checkdb @minutes = 60, @full = 0")
    assert d.rows("SELECT DBS, PHYSICAL FROM dbo.FAKE_CALLS ORDER BY ID") == [("[Rep_Data]", "Y"), ("[Claude]", "Y")]
    assert d.one("SELECT STATUS, DETAIL FROM dbo.IDX_RUN") == ("DONE", "CHECKDB (physical): Rep_Data OK, Claude OK")
    d.run("UPDATE dbo.FAKE_CFG SET FAIL_ON = N'[Rep_Data]'")
    with pytest.raises(pyodbc.Error, match="Rep_Data: CHECKDB ended with error 8990"):
        d.run("EXEC dbo.usp_idx_maint_checkdb @minutes = 60, @full = 1")
    got = d.one("SELECT TOP (1) STATUS, DETAIL FROM dbo.IDX_RUN ORDER BY RUN_ID DESC")
    assert got == ("PARTIAL", "CHECKDB (full): Rep_Data FAILED, Claude OK")      # the other database is still checked
    d.run("INSERT dbo.FAKE_CALLS (PROC_NAME) VALUES ('mark')")
    d.run("UPDATE dbo.FAKE_LOAD SET ACTIVE = 9")
    d.run("EXEC dbo.usp_idx_maint_checkdb @minutes = 60")
    assert d.one("SELECT TOP (1) STATUS FROM dbo.IDX_RUN ORDER BY RUN_ID DESC") == ("SKIPPED",)
    assert d.one("SELECT TOP (1) PROC_NAME FROM dbo.FAKE_CALLS ORDER BY ID DESC") == ("mark",)
