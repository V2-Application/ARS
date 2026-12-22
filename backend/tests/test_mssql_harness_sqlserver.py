"""
The SQL Server test harness itself: a closed test connection must end its SQL session.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_mssql_harness_sqlserver.py -v

Why (2026-11-19): full-suite runs failed 3-10 tests at random in
test_swap_sz_report_sqlserver.py / test_sz_a_var_art_sqlserver.py with "There is
already an object named 'PK_ARS_SWAP_SZ_HISTORY' / 'PK_Master_ALC_INPUT_SZ_A_VAR_ART'
in the database (2714)". The services name their primary keys (CONSTRAINT PK_<table>)
and the tests rewrite the tables onto #temp tables; constraint names are global in
tempdb. pyodbc pools ODBC connections by default, so a closed connection kept its
session — and its #temp tables — alive in the driver manager's pool. When the
garbage collector closed a connection an earlier module never disposed, the pool
held two idle sessions and the next test got the other one. conftest.py turns that
pooling off; this file fails if it comes back.
"""
from __future__ import annotations

import os
import time
import uuid

import pytest

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


def test_odbc_pooling_is_off():
    assert pyodbc.pooling is False


def test_closed_connection_takes_its_temp_tables_and_constraint_names_with_it():
    name = f"PK_HARNESS_{uuid.uuid4().hex[:12]}"
    watcher = pyodbc.connect(DSN, autocommit=True)      # opened first, so it can't be the session that gets reused
    # Sessions closed by earlier tests are dropping their #temp tables right now; a tempdb catalog read can
    # lose a deadlock to that (1205). Read without shared locks and retry. (OBJECT_ID can't see another
    # session's #temp constraint, so the catalog it is.)
    watcher.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")

    def seen():
        for attempt in range(5):
            try:
                return watcher.execute("SELECT COUNT(*) FROM tempdb.sys.objects WHERE name = ?", name).fetchval()
            except pyodbc.Error as e:
                if "1205" not in str(e) or attempt == 4:
                    raise
                time.sleep(0.1)

    try:
        c = pyodbc.connect(DSN, autocommit=True)
        c.execute(f"CREATE TABLE #HARNESS (ID INT CONSTRAINT {name} PRIMARY KEY)")
        assert seen() == 1
        c.close()
        until = time.monotonic() + 5                    # the server ends the session as it reads the logout
        while seen() and time.monotonic() < until:
            time.sleep(0.05)
        assert seen() == 0, f"{name} still in tempdb after close(): the session was parked, not ended"
    finally:
        watcher.close()
