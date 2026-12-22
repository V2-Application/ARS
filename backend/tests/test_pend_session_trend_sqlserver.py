"""
Reconciliation › Session trend on a REAL SQL Server (user, 2026-11-30): per allocation
session, allocated, DO and adhoc close day by day and the pending left, until complete.

  - sessions = approved From–To plus every session with open rows (an old open one shows,
    its earlier movements in BEFORE); an old settled session does not show;
  - DO dates by LAST_DO_AT; an adhoc close by its ADHOC_CLOSE operation; a QTY cut by its own
    operation and counted in what was allocated; a reverted operation is skipped;
  - left at each day's end = allocated − DO − adhoc so far; None before the session's approval;
  - COMPLETE when no row is open, dated by its last movement; the data scope is honoured;
  - a bad From / To is refused.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never
prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_pend_session_trend_sqlserver.py -v
"""
from __future__ import annotations

import datetime as dt
import json
import os
import urllib.parse

import pytest

from app.services import pend_alc_service as pas
from app.services import pend_session_trend as pst

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PA = "##ars_st_pa"
OPS = "##ars_st_ops"

# (SESSION_ID, SOURCE, ST_CD, ALLOC_QTY, DO_QTY, APPROVED_AT, LAST_DO_AT, IS_CLOSED)
PEND = [
    ("S1", None, "V001", 10, 10, "2026-11-20 10:00", "2026-11-21 15:00", 1),   # id 1 — shipped 21st
    ("S1", None, "V001", 6, 0, "2026-11-20 10:00", None, 1),                   # id 2 — adhoc closed 22nd
    ("S1", None, "V001", 4, 0, "2026-11-20 10:00", None, 0),                   # id 3 — 5 approved, 1 cut 23rd
    ("S2", "MANUAL", "V002", 8, 8, "2026-11-22 09:00", "2026-11-23 11:00", 1),  # id 4 — shipped 23rd
    ("S2", "MANUAL", "V002", 2, 0, "2026-11-22 09:00", None, 1),               # id 5 — adhoc closed 24th
    ("S0", None, "V001", 5, 2, "2026-11-01 10:00", "2026-11-05 10:00", 0),     # id 6 — old, still open
    ("SX", None, "V001", 3, 3, "2026-11-02 10:00", "2026-11-03 10:00", 1),     # id 7 — old, settled
]
# (OP_DATE, pend_updates, REVERTED_AT)
OPS_ROWS = [
    ("2026-11-22 12:00", [{"pend_alc_id": 2, "qty": 6, "is_closed_now": True}], None),
    ("2026-11-23 12:00", [{"pend_alc_id": 3, "qty": 1, "alloc_cut": 1, "is_closed_now": False}], None),
    ("2026-11-24 12:00", [{"pend_alc_id": 5, "qty": 2}], None),          # old payload shape: closed
    ("2026-11-23 13:00", [{"pend_alc_id": 4, "qty": 8, "is_closed_now": True}], "2026-11-23 14:00"),
]
D0, D1, TODAY = dt.date(2026, 11, 20), dt.date(2026, 11, 24), dt.date(2026, 11, 24)


@pytest.fixture
def conn(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (PA, OPS):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""
        CREATE TABLE {PA} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
            SOURCE NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL, MAJ_CAT NVARCHAR(50) NULL,
            ALLOC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
            PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL,
            LAST_DO_AT DATETIME NULL, IS_CLOSED BIT NOT NULL DEFAULT 0)"""))
    keep.execute(text(f"""
        CREATE TABLE {OPS} (
            OP_ID BIGINT IDENTITY(1,1) PRIMARY KEY, OP_TYPE NVARCHAR(20) NOT NULL,
            OP_KEY NVARCHAR(100) NOT NULL, OP_DATE DATETIME NOT NULL, PAYLOAD NVARCHAR(MAX) NOT NULL,
            REVERTED_AT DATETIME NULL)"""))
    for sid, src, st, aq, dq, at, dat, closed in PEND:
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, SOURCE, ST_CD, ALLOC_QTY, DO_QTY,
                                APPROVED_AT, LAST_DO_AT, IS_CLOSED)
                              VALUES (:s, :src, :st, :aq, :dq, :at, :dat, :c)"""),
                     {"s": sid, "src": src, "st": st, "aq": aq, "dq": dq, "at": at, "dat": dat, "c": closed})
    for at, ups, rev in OPS_ROWS:
        keep.execute(text(f"""INSERT INTO {OPS} (OP_TYPE, OP_KEY, OP_DATE, PAYLOAD, REVERTED_AT)
                              VALUES ('ADHOC_CLOSE', 'k', :at, :p, :rev)"""),
                     {"at": at, "p": json.dumps({"pend_updates": ups}), "rev": rev})
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(pas, "OPERATIONS_TABLE", OPS)
    c = e.connect()
    yield c
    c.close()
    for t in (PA, OPS):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()


def _by_sid(out):
    return {r["session_id"]: r for r in out["rows"]}


def test_sessions_shown_and_order(conn):
    out = pst.session_trend(conn, D0, D1, today=TODAY)
    assert [r["session_id"] for r in out["rows"]] == ["S2", "S1", "S0"]   # newest first; SX settled long ago
    assert [d["d"] for d in out["days"]] == ["2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"]
    assert out["counts"] == {"sessions": 3, "open": 2, "complete": 1}


def test_open_session_day_by_day(conn):
    s1 = _by_sid(pst.session_trend(conn, D0, D1, today=TODAY))["S1"]
    assert (s1["alloc_qty"], s1["do_qty"], s1["adhoc_qty"], s1["pend_qty"]) == (21, 10, 7, 4)   # 5 approved on id 3, 1 cut
    assert s1["do"] == [0, 10, 0, 0, 0]
    assert s1["adhoc"] == [0, 0, 6, 1, 0]                      # close on the 22nd, cut on the 23rd
    assert s1["left"] == [21, 11, 5, 4, 4]
    assert (s1["status"], s1["open_rows"], s1["rows"], s1["open_pend_qty"]) == ("OPEN", 1, 3, 4)
    assert s1["done_pct"] == 81.0 and s1["days"] == 4 and s1["source"] == "AUTO"


def test_complete_session_and_reverted_op_skipped(conn):
    s2 = _by_sid(pst.session_trend(conn, D0, D1, today=TODAY))["S2"]
    assert s2["source"] == "MANUAL"
    assert (s2["alloc_qty"], s2["do_qty"], s2["adhoc_qty"], s2["pend_qty"]) == (10, 8, 2, 0)
    assert s2["do"] == [0, 0, 0, 8, 0]                        # the reverted close on id 4 counts nothing
    assert s2["adhoc"] == [0, 0, 0, 0, 2]
    assert s2["left"] == [None, None, 10, 2, 0]               # nothing before its approval
    assert (s2["status"], s2["complete_on"], s2["days"]) == ("COMPLETE", "2026-11-24", 2)


def test_old_open_session_has_before(conn):
    out = pst.session_trend(conn, D0, D1, today=TODAY)
    s0 = _by_sid(out)["S0"]
    assert out["has_before"] is True and out["has_after"] is False
    assert s0["before"] == [5, 2, 0]
    assert s0["left"] == [3, 3, 3, 3, 3] and s0["status"] == "OPEN"
    assert out["totals"]["alloc_qty"] == 36 and out["totals"]["pend_qty"] == 7


def test_after_column_when_to_is_past(conn):
    out = pst.session_trend(conn, D0, dt.date(2026, 11, 22), today=TODAY)
    s1 = _by_sid(out)["S1"]
    assert out["has_after"] is True and s1["after"] == [0, 0, 1]   # the cut on the 23rd
    assert "S2" in _by_sid(out)                                    # approved the 22nd


def test_scope_limits_rows(conn):
    out = pst.session_trend(conn, D0, D1, scope_sql=" AND P.ST_CD IN ('V001')", today=TODAY)
    assert set(_by_sid(out)) == {"S1", "S0"}


@pytest.mark.parametrize("d0,d1,msg", [
    (dt.date(2026, 11, 25), dt.date(2026, 11, 24), "after"),
    (dt.date(2026, 9, 1), dt.date(2026, 11, 24), "at most"),
    ("abc", dt.date(2026, 11, 24), "not a date"),
])
def test_bad_dates(conn, d0, d1, msg):
    with pytest.raises(pst.SessionTrendInputError, match=msg):
        pst.session_trend(conn, d0, d1, today=TODAY)
