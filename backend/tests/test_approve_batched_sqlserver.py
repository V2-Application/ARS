"""
Batched approve / revert move (Business Rule ALC_APPROVE_BATCHED) on a REAL SQL
Server: rows move PARKED → HISTORY in committed batches, a stop after any batch
loses nothing and duplicates nothing, running it again finishes the move, and
the destination may carry CHECK constraints (as ARS_ALLOC_HISTORY does).

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_approve_batched_sqlserver.py -v

Tables are global temp tables (##...) in tempdb; they go with the connection.
"""
from __future__ import annotations

import datetime as dt
import os
import urllib.parse

import pytest

from app.services import parked_history as ph

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

P, H = "##ars_t_parked", "##ars_t_history"
AT = dt.datetime(2026, 10, 30, 23, 59, 58)


@pytest.fixture
def conn():
    from sqlalchemy import create_engine, text
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    with eng.connect() as c:
        for t in (P, H):
            c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
        c.execute(text(f"""CREATE TABLE {P} (WERKS NVARCHAR(10), QTY INT, ALLOC_TYPE NVARCHAR(10),
                           SESSION_ID NVARCHAR(50) NOT NULL, PARKED_AT DATETIME NOT NULL,
                           PARK_STATUS NVARCHAR(20) NOT NULL)"""))
        c.execute(text(f"""CREATE TABLE {H} (WERKS NVARCHAR(10), QTY INT, ALLOC_TYPE NVARCHAR(10),
                           SESSION_ID NVARCHAR(50) NOT NULL, PARKED_AT DATETIME NOT NULL,
                           PARK_STATUS NVARCHAR(20) NOT NULL, APPROVED_AT DATETIME NOT NULL,
                           APPROVED_BY NVARCHAR(200) NOT NULL,
                           CONSTRAINT CK_t_alloc_type CHECK (ALLOC_TYPE IN ('FRESH','GRT','')))"""))
        # session S1: 23 rows to move; session S2: 4 rows that must stay parked
        c.execute(text(f"""
            INSERT INTO {P} SELECT CONCAT('HB', n), n, 'FRESH', 'S1', '2026-10-30T20:00:00', 'PARKED'
            FROM (SELECT TOP 23 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) AS n FROM sys.all_objects) x"""))
        c.execute(text(f"""
            INSERT INTO {P} SELECT CONCAT('HX', n), n, 'GRT', 'S2', '2026-10-30T20:00:00', 'PARKED'
            FROM (SELECT TOP 4 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) AS n FROM sys.all_objects) x"""))
        c.commit()
        yield c
        for t in (P, H):
            c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
        c.commit()
    eng.dispose()


def _promote(conn, batch, on_batch=None):
    return ph._move_rows_batched(
        conn, P, H, ["WERKS", "QTY", "ALLOC_TYPE", "SESSION_ID", "PARKED_AT"],
        [("PARK_STATUS", "'PARKED'"), ("APPROVED_AT", ":at"), ("APPROVED_BY", ":who")],
        "[SESSION_ID] = :sid AND [PARK_STATUS] = 'PARKED'", {"sid": "S1"},
        {"at": AT, "who": "tester"}, batch=batch, on_batch=on_batch)


def _counts(conn, sid="S1"):
    from sqlalchemy import text
    p = conn.execute(text(f"SELECT COUNT(*) FROM {P} WHERE SESSION_ID = :s"), {"s": sid}).scalar()
    h = conn.execute(text(f"SELECT COUNT(*), COUNT(DISTINCT WERKS), ISNULL(SUM(QTY), 0) FROM {H} "
                          f"WHERE SESSION_ID = :s"), {"s": sid}).fetchone()
    return p, tuple(h)


def test_moves_session_in_batches_into_checked_table(conn):
    seen = []
    assert _promote(conn, 10, on_batch=seen.append) == 23
    assert seen == [10, 20, 23]
    assert _counts(conn) == (0, (23, 23, sum(range(1, 24))))
    assert _counts(conn, "S2") == (4, (0, 0, 0))           # other session untouched
    from sqlalchemy import text
    stamps = conn.execute(text(f"SELECT DISTINCT APPROVED_AT, APPROVED_BY, PARK_STATUS FROM {H}")).fetchall()
    assert [tuple(r) for r in stamps] == [(AT, "tester", "PARKED")]   # one stamp for every batch


def test_stop_after_a_batch_then_resume_loses_and_duplicates_nothing(conn):
    def crash(n):
        if n == 10:
            raise RuntimeError("server restarted")
    with pytest.raises(RuntimeError):
        _promote(conn, 10, on_batch=crash)
    assert _counts(conn)[0] == 13 and _counts(conn)[1][0] == 10      # batch 1 landed whole
    assert _promote(conn, 10) == 13                                   # run again: the rest
    assert _counts(conn) == (0, (23, 23, sum(range(1, 24))))


def test_failed_insert_rolls_back_its_batch(conn):
    from sqlalchemy import text
    conn.execute(text(f"UPDATE {P} SET ALLOC_TYPE = 'BAD' WHERE SESSION_ID = 'S1' AND QTY = 15"))
    conn.commit()
    with pytest.raises(Exception):
        _promote(conn, 10)            # batch 2 holds QTY 15 → CHECK fails
    p, h = _counts(conn)
    assert p + h[0] == 23 and h[0] == 10                              # batch 2 stayed parked


def test_demote_back_to_parked(conn):
    _promote(conn, 7)
    moved = ph._move_rows_batched(
        conn, H, P, ["WERKS", "QTY", "ALLOC_TYPE", "SESSION_ID", "PARKED_AT"],
        [("PARK_STATUS", "'PARKED'")], "[SESSION_ID] = :sid", {"sid": "S1"}, {}, batch=7)
    assert moved == 23
    assert _counts(conn) == (23, (0, 0, 0))


def test_alloc_moves_last():
    labels = [t["label"] for t in ph._batched_order()]
    assert labels[-1] == "alloc" and sorted(labels) == sorted(t["label"] for t in ph._SNAPSHOT_TARGETS)


def test_delete_in_batches_matches_one_delete(conn):
    from sqlalchemy import text
    n = ph._delete_in_batches(conn, P, "[SESSION_ID] = :s", {"s": "S1"}, batch=10)
    assert n == 23
    assert _counts(conn) == (0, (0, 0, 0)) and _counts(conn, "S2")[0] == 4
    conn.execute(text("SET NOCOUNT ON"))           # rowcount not reported: still finishes
    try:
        assert ph._delete_in_batches(conn, P, "[SESSION_ID] = :s", {"s": "S2"}, batch=3) >= 0
        assert _counts(conn, "S2")[0] == 0
    finally:
        conn.execute(text("SET NOCOUNT OFF"))
