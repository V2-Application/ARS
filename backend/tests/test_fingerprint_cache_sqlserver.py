"""
table_fingerprint on a REAL SQL Server: the change marker moves on INSERT, on an
in-place UPDATE (same row count), on DELETE and on TRUNCATE + reload, and stays
put when nothing is written.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_fingerprint_cache_sqlserver.py -v

Uses one global temp table (##...) in tempdb: its name is exact in sys.objects,
and it disappears when the test's connection closes.
"""
from __future__ import annotations

import os
import time
import urllib.parse

import pytest

from app.services.fingerprint_cache import table_fingerprint

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

T = "##ars_fp_test"


@pytest.fixture
def conn():
    from sqlalchemy import create_engine, text
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN),
                        isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..{T}') IS NOT NULL DROP TABLE {T}"))
        c.execute(text(f"CREATE TABLE {T} (ID INT, QTY INT)"))
        c.execute(text(f"INSERT INTO {T} VALUES (1, 10), (2, 20)"))
        yield c
        c.execute(text(f"IF OBJECT_ID('tempdb..{T}') IS NOT NULL DROP TABLE {T}"))
    eng.dispose()


def _fp(conn):
    time.sleep(0.05)   # last_user_update is datetime (~3 ms)
    return table_fingerprint(conn, [T])


def _run(conn, sql):
    from sqlalchemy import text
    conn.execute(text(sql))


def test_marker_found_and_stable_without_writes(conn):
    a = _fp(conn)
    assert len(a) == 1 and a[0][3] == 2          # one table, 2 rows
    assert _fp(conn) == a


def test_insert_changes_marker(conn):
    a = _fp(conn)
    _run(conn, f"INSERT INTO {T} VALUES (3, 30)")
    assert _fp(conn) != a


def test_in_place_update_changes_marker(conn):
    a = _fp(conn)
    _run(conn, f"UPDATE {T} SET QTY = 11 WHERE ID = 1")
    b = _fp(conn)
    assert b != a and b[0][3] == a[0][3]         # same row count, update counter moved


def test_delete_changes_marker(conn):
    a = _fp(conn)
    _run(conn, f"DELETE FROM {T} WHERE ID = 2")
    assert _fp(conn) != a


def test_truncate_and_reload_same_rows_changes_marker(conn):
    a = _fp(conn)
    _run(conn, f"TRUNCATE TABLE {T}")
    _run(conn, f"INSERT INTO {T} VALUES (1, 10), (2, 20)")
    assert _fp(conn) != a


def test_read_does_not_change_marker(conn):
    a = _fp(conn)
    _run(conn, f"SELECT SUM(QTY) FROM {T}")
    assert _fp(conn) == a
