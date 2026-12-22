"""
Adhoc Close with SESSION and QTY on a REAL SQL Server:

  - SESSION_ID is required on every row (2026-11-26); only that session's rows
    are touched, and a session with nothing pending for the key while other
    sessions have some comes back NOT_IN_SESSION with those sessions;
  - QTY cancels only that many pieces, oldest pending first within the session;
    the row where the QTY runs out keeps the rest (ALLOC_QTY cut), rows fully
    used are closed (2026-11-19);
  - QTY above the pending: the extra is ignored, only the pending is cancelled;
  - an OPEN BDC line is cancelled only when nothing stays pending for its key
    in any session;
  - Fill sessions turns rows without a session into one row per session with
    pending (QTY shared oldest session first) and writes nothing;
  - the dry run writes nothing; revert gives the cut back; bad input is refused.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_adhoc_close_qty_sqlserver.py -v

The ledgers are global temp tables (##...) in tempdb; they go with the test's
connection.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import pend_alc_service as pas

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PA = "##ars_adhoc_pa"
BH = "##ars_adhoc_bh"

# (SESSION_ID, SRC_RDC, ST_CD, ARTICLE, ALLOC_QTY, DO_QTY, APPROVED_AT)
PEND = [
    ("S1", "DH24", "V001", "A1", 10, 0, "2026-11-01 10:00"),   # id 1 — oldest
    ("S2", "DH24", "V001", "A1", 8, 3, "2026-11-05 10:00"),    # id 2 — pend 5
    ("S3", "DH24", "V001", "A1", 4, 0, "2026-11-09 10:00"),    # id 3 — newest
    ("S1", "DH24", "V002", "A1", 6, 0, "2026-11-01 10:00"),    # id 4 — other store
    ("S1", "DW01", "V001", "A1", 7, 0, "2026-11-01 10:00"),    # id 5 — other warehouse
    ("S2", "DH24", "V001", "A2", 9, 0, "2026-11-05 10:00"),    # id 6 — other article
    ("S1", "DH24", "V001", "A1", 3, 0, "2026-11-01 12:00"),    # id 7 — S1's second row on the key
]


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (PA, BH):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""
        CREATE TABLE {PA} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, ALLOC_QTY FLOAT NOT NULL DEFAULT 0,
            BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
            PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL,
            LAST_BDC_AT DATETIME NULL, LAST_DO_AT DATETIME NULL,
            IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) NULL,
            SOURCE NVARCHAR(20) NULL)"""))
    keep.execute(text(f"""
        CREATE TABLE {BH} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, ALLOCATION_NUMBER NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, BDC_QTY FLOAT NOT NULL DEFAULT 0,
            STATUS NVARCHAR(20) NOT NULL DEFAULT 'OPEN')"""))
    for sid, src, st, art, aq, dq, at in PEND:
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER,
                                ALLOC_QTY, DO_QTY, APPROVED_AT)
                              VALUES (:s, 'DH24', :src, :st, :a, :aq, :dq, :at)"""),
                     {"s": sid, "src": src, "st": st, "a": art, "aq": aq, "dq": dq, "at": at})
    # one OPEN BDC line per (warehouse, store, article) that has pending
    for src, st, art in (("DH24", "V001", "A1"), ("DH24", "V002", "A1"), ("DW01", "V001", "A1"),
                         ("DH24", "V001", "A2")):
        keep.execute(text(f"""INSERT INTO {BH} (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY)
                              VALUES ('AL1', 'DH24', :src, :st, :a, 1)"""), {"src": src, "st": st, "a": art})
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(pas, "BDC_HISTORY_TABLE", BH)
    monkeypatch.setattr(pas, "_TABLES_PREWARMED", True)
    synced = []
    monkeypatch.setattr(pas, "bootstrap_msa_pend_sync", lambda c: synced.append("msa") or {})
    monkeypatch.setattr(pas, "bootstrap_grid_pend_sync", lambda c: synced.append("grid") or {})
    yield e, keep, synced
    for t in (PA, BH):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _pend(keep):
    from sqlalchemy import text
    return {int(r[0]): (float(r[1]), float(r[2]), int(r[3]), r[4]) for r in keep.execute(text(
        f"SELECT ID, ALLOC_QTY, PEND_QTY, CAST(IS_CLOSED AS INT), REMARKS FROM {PA}")).fetchall()}


def _bdc(keep):
    from sqlalchemy import text
    return {(r[0], r[1], r[2]): r[3] for r in keep.execute(text(
        f"SELECT SRC_RDC, ST_CD, ARTICLE_NUMBER, STATUS FROM {BH}")).fetchall()}


def _close(e, rows, **kw):
    with e.connect() as conn:
        return pas.apply_adhoc_close(conn, rows, created_by="t", **kw)


def _fill(e, rows):
    with e.connect() as conn:
        return pas.fill_adhoc_sessions(conn, rows)


def _row(st="V001", art="A1", src="DH24", session_id="S1", **kw):
    return {"src_rdc": src, "st_cd": st, "article_number": art, "session_id": session_id, **kw}


# ── close ──────────────────────────────────────────────────────────────────────
def test_qty_cancels_oldest_first_within_the_session(eng):
    e, keep, synced = eng
    # S1 on DH24/V001/A1: id1 10 (10:00), id7 3 (12:00) = 13 → cancel 12
    res = _close(e, [_row(qty=12, reason="no stock")])
    p = _pend(keep)
    assert p[1][:3] == (10, 10, 1)                 # oldest: whole 10 closed, ALLOC untouched
    assert p[7][:3] == (1, 1, 0)                   # next: 2 cut (ALLOC 3 → 1), still open
    assert p[2][:3] == (8, 5, 0) and p[3][:3] == (4, 4, 0)   # other sessions untouched
    assert p[1][3] == "ADHOC: no stock"
    assert p[7][3] == "ADHOC CUT 2 OF 3: no stock"
    assert (res["qty_cancelled"], res["extra_ignored"], res["rows_closed"], res["rows_cut"]) == (12, 0, 1, 1)
    ln = res["lines"][0]
    assert (ln["pending_now"], ln["cancel_qty"], ln["status"]) == (13, 12, "QTY_CANCELLED")
    # the key's pending in the other sessions, oldest first, left as it is
    assert ln["other_sessions"] == [{"session_id": "S2", "pending": 5.0}, {"session_id": "S3", "pending": 4.0}]
    assert ln["other_pending"] == 9
    assert res["sessions"] == ["S1"]
    assert _bdc(keep)[("DH24", "V001", "A1")] == "OPEN"
    assert synced == ["msa", "grid"]


def test_extra_qty_is_ignored_and_cancels_only_the_sessions_pending(eng):
    e, keep, _ = eng
    res = _close(e, [_row(qty=50)])
    p = _pend(keep)
    # both S1 rows of the key close; ALLOC_QTY untouched, so PEND_QTY never goes below 0
    assert [p[i][:3] for i in (1, 7)] == [(10, 10, 1), (3, 3, 1)]
    assert (res["qty_cancelled"], res["extra_ignored"], res["rows_closed"], res["rows_cut"]) == (13, 37, 2, 0)
    assert res["lines"][0]["status"] == "EXTRA_IGNORED"
    # other sessions / store / warehouse / article untouched
    assert [p[i][2] for i in (2, 3, 4, 5, 6)] == [0] * 5
    # S2 + S3 still pending on the key → its OPEN BDC stays
    assert _bdc(keep)[("DH24", "V001", "A1")] == "OPEN"


def test_qty_equal_to_a_rows_pending_closes_that_row(eng):
    e, keep, _ = eng
    res = _close(e, [_row(qty=10)])          # exactly S1's oldest row
    p = _pend(keep)
    assert p[1][:3] == (10, 10, 1) and p[7][:3] == (3, 3, 0)
    assert (res["rows_closed"], res["rows_cut"]) == (1, 0)


def test_session_closes_only_that_session(eng):
    e, keep, _ = eng
    res = _close(e, [_row(session_id="S2")])
    p = _pend(keep)
    assert [p[i][2] for i in (1, 2, 3, 7)] == [0, 1, 0, 0]  # only S2's row on the key
    assert p[6][2] == 0                                     # S2 on another article untouched
    assert (res["qty_cancelled"], res["rows_closed"]) == (5, 1)
    assert res["lines"][0]["status"] == "CLOSED_ALL"
    assert _bdc(keep)[("DH24", "V001", "A1")] == "OPEN"   # S1 and S3 still pending


def test_closing_every_session_of_the_key_cancels_its_bdc(eng):
    e, keep, _ = eng
    res = _close(e, [_row(session_id=s, reason="r") for s in ("S1", "S2", "S3")])
    p = _pend(keep)
    assert [p[i][:3] for i in (1, 2, 3, 7)] == [(10, 10, 1), (8, 5, 1), (4, 4, 1), (3, 3, 1)]
    assert {p[i][3] for i in (1, 2, 3, 7)} == {"ADHOC: r"}
    assert [ln["status"] for ln in res["lines"]] == ["CLOSED_ALL"] * 3
    assert res["sessions"] == ["S1", "S2", "S3"]
    b = _bdc(keep)
    assert b[("DH24", "V001", "A1")] == "CANCELLED"
    assert b[("DH24", "V002", "A1")] == "OPEN" and b[("DW01", "V001", "A1")] == "OPEN"


def test_blank_store_closes_every_store_of_the_session(eng):
    e, keep, _ = eng
    _close(e, [_row(st="", session_id="S1")])
    p = _pend(keep)
    assert (p[1][2], p[7][2], p[4][2]) == (1, 1, 1)          # S1 at V001 and V002 (DH24, A1)
    assert (p[2][2], p[3][2], p[5][2]) == (0, 0, 0)          # other sessions, other warehouse
    b = _bdc(keep)
    assert b[("DH24", "V002", "A1")] == "CANCELLED"         # V002 had only S1
    assert b[("DH24", "V001", "A1")] == "OPEN"              # V001 keeps S2 + S3


def test_a_session_with_nothing_pending_for_the_key_says_where_it_is(eng):
    e, keep, _ = eng
    before_p, before_b = _pend(keep), _bdc(keep)
    res = _close(e, [_row(st="V002", session_id="S3")])      # V002/A1 is pending only in S1
    ln = res["lines"][0]
    assert ln["status"] == "NOT_IN_SESSION"
    assert ln["other_sessions"] == [{"session_id": "S1", "pending": 6.0}] and ln["other_pending"] == 6
    assert res["lines_not_in_session"] == 1 and res["lines_nothing_pending"] == 0
    assert _pend(keep) == before_p and _bdc(keep) == before_b


def test_dry_run_writes_nothing_and_reports_the_plan(eng):
    e, keep, synced = eng
    before_p, before_b = _pend(keep), _bdc(keep)
    res = _close(e, [_row(qty=12), _row(st="V002", qty=100), _row(art="ZZ", qty=1),
                     _row(st="V002", session_id="S3")], dry_run=True)
    assert _pend(keep) == before_p and _bdc(keep) == before_b and synced == []
    assert res["dry_run"] and res["pend_updates"] == [] and res["history_updates"] == []
    st = [ln["status"] for ln in res["lines"]]
    assert st == ["QTY_CANCELLED", "EXTRA_IGNORED", "NOTHING_PENDING", "NOT_IN_SESSION"]
    assert (res["qty_cancelled"], res["extra_ignored"], res["rows_closed"], res["rows_cut"]) == (18, 94 + 1, 2, 1)
    assert res["touched_history"] == 1                       # V002 has nothing left → its BDC would go
    rows = [(r["row"], r["pend_alc_id"], r["session_id"], r["cancel"], r["result"]) for r in res["line_rows"]]
    assert rows == [(1, 1, "S1", 10, "CLOSED"), (1, 7, "S1", 2, "CUT"), (2, 4, "S1", 6, "CLOSED")]
    assert (res["lines_nothing_pending"], res["lines_not_in_session"]) == (1, 1)
    assert res["sessions"] == ["S1", "S3"]


def test_repeated_lines_add_up(eng):
    e, keep, _ = eng
    res = _close(e, [_row(qty=3), _row(qty=4)])
    assert len(res["lines"]) == 1 and res["lines"][0]["rows_merged"] == 2
    assert _pend(keep)[1][:3] == (3, 3, 0)                   # 7 cut off S1's oldest row


def test_revert_gives_the_cut_back(eng):
    e, keep, _ = eng
    before = _pend(keep)
    res = _close(e, [_row(qty=12)])
    with e.connect() as conn:
        out = pas._revert_adhoc_close(conn, {"pend_updates": res["pend_updates"],
                                             "history_updates": res["history_updates"]})
        conn.commit()
    assert _pend(keep) == before
    assert out["pend_alc_rows_reverted"] == 2


def test_revert_blocked_when_a_later_close_cut_the_row_again(eng):
    import datetime
    e, keep, _ = eng
    first = _close(e, [_row(session_id="S2", qty=2)])        # id 2: 5 → 3 pending
    _close(e, [_row(session_id="S2", qty=1)])                # cuts id 2 again (3 → 2 pending)
    op = {"op_date": datetime.datetime(2000, 1, 1),
          "payload": {"pend_updates": first["pend_updates"]}}
    with e.connect() as conn:
        errs = pas._check_adhoc_close_revert(conn, op)
    assert any("quantity changed" in x for x in errs)


@pytest.mark.parametrize("row, msg", [
    (_row(qty="0"), "more than 0"),
    (_row(qty="-2"), "more than 0"),
    (_row(qty="2.5"), "whole number"),
    (_row(qty="abc"), "not a number"),
    (_row(st="", qty="3"), "needs a store code"),
])
def test_bad_qty_is_refused(eng, row, msg):
    e, keep, _ = eng
    before = _pend(keep)
    with pytest.raises(pas.AdhocCloseInputError) as ex:
        _close(e, [row])
    assert msg in str(ex.value)
    assert _pend(keep) == before


def test_a_row_without_session_is_refused(eng):
    e, keep, _ = eng
    before, before_b = _pend(keep), _bdc(keep)
    with pytest.raises(pas.AdhocCloseInputError) as ex:
        _close(e, [_row(session_id="", qty=3), _row(st="V002", session_id=None), _row(session_id="S2")])
    msg = str(ex.value)
    assert "SESSION_ID is required" in msg and "missing on 2 row(s): 1, 2" in msg
    assert _pend(keep) == before and _bdc(keep) == before_b


def test_unknown_session_is_refused(eng):
    e, keep, _ = eng
    before = _pend(keep)
    with pytest.raises(pas.AdhocCloseInputError) as ex:
        _close(e, [_row(session_id="NOPE", qty=1)])
    assert "Session NOPE has no pending allocation rows" in str(ex.value)
    assert _pend(keep) == before


# ── Fill sessions ──────────────────────────────────────────────────────────────
def _filled(res):
    return [(r["st_cd"], r["session_id"], r["qty"], r["pending"]) for r in res["rows"]]


def test_fill_gives_one_row_per_session_oldest_first(eng):
    e, keep, _ = eng
    before = _pend(keep)
    res = _fill(e, [_row(session_id="", reason="hold")])
    # S1 = id1 10 + id7 3; S2 = 5; S3 = 4 — QTY blank stays blank (all of each session)
    assert _filled(res) == [("V001", "S1", None, 13), ("V001", "S2", None, 5), ("V001", "S3", None, 4)]
    assert all(r["reason"] == "hold" and r["src_rdc"] == "DH24" and r["article_number"] == "A1" for r in res["rows"])
    assert (res["rows_in"], res["rows_filled"], res["rows_kept"], res["nothing_pending"]) == (1, 1, 0, [])
    assert _pend(keep) == before                              # read only


def test_fill_shares_a_qty_oldest_session_first(eng):
    e, _, _ = eng
    assert _filled(_fill(e, [_row(session_id="", qty=16)])) == [("V001", "S1", 13, 13), ("V001", "S2", 3, 5)]
    res = _fill(e, [_row(session_id="", qty=30)])
    assert _filled(res) == [("V001", "S1", 13, 13), ("V001", "S2", 5, 5), ("V001", "S3", 4, 4)]
    assert res["extra_ignored"] == 8


def test_fill_keeps_rows_with_a_session_and_reports_nothing_pending(eng):
    e, _, _ = eng
    res = _fill(e, [_row(session_id="S2", qty=1), _row(art="ZZ", session_id="")])
    assert _filled(res) == [("V001", "S2", 1, 5)]
    assert res["rows_kept"] == 1 and len(res["nothing_pending"]) == 1
    assert res["nothing_pending"][0]["article_number"] == "ZZ" and res["nothing_pending"][0]["row"] == 2


def test_fill_blank_store_keeps_it_blank_per_session(eng):
    e, _, _ = eng
    res = _fill(e, [_row(st="", session_id="")])
    # DH24/A1 every store: S1 = 10 + 6 + 3, S2 = 5, S3 = 4
    assert _filled(res) == [("", "S1", None, 19), ("", "S2", None, 5), ("", "S3", None, 4)]


def test_filled_rows_close_what_a_blank_session_close_used_to(eng):
    e, keep, _ = eng
    filled = _fill(e, [_row(session_id="", qty=16)])["rows"]
    res = _close(e, filled)
    p = _pend(keep)
    # oldest first over every session: id1 10 + id7 3 closed, id2 cut 3 (ALLOC 8 → 5, 2 left)
    assert [p[i][:3] for i in (1, 7, 2, 3)] == [(10, 10, 1), (3, 3, 1), (5, 2, 0), (4, 4, 0)]
    assert (res["qty_cancelled"], res["rows_closed"], res["rows_cut"]) == (16, 2, 1)
    assert res["sessions"] == ["S1", "S2"]


def test_fill_refuses_bad_qty_like_the_close(eng):
    e, _, _ = eng
    with pytest.raises(pas.AdhocCloseInputError) as ex:
        _fill(e, [_row(session_id="", qty="2.5")])
    assert "whole number" in str(ex.value)
