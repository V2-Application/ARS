"""
DO upload → ARS_BDC_HISTORY: DO_RECEIVED and STATUS per BDC line (2026-12-15) on a REAL SQL Server.

User: "in ARS_BDC_HISTORY DO_RECEIVED not correct … last date BDC qty 2993 of HK10 and DO entry against that is
2985" — the table held 49. Guards the two causes and the rules agreed that day:

  1. A line the DO closes carries its DO qty (it was set CONFIRMED before the qty was written, so it stayed 0).
  2. DO is matched by BDC NO + SRC_RDC + store + article: another store's line is never credited, and a DO qty 0
     cancels its own store's line only.
  3. Full DO = CONFIRMED, short DO = CLOSED_PARTIAL, no DO = CANCELLED; DO_RECEIVED never above BDC_QTY.
  4. The store in the file wins; the BDC NO gives the store only when the file has none and one store has the
     article in that BDC.
  5. Reverting the DO puts qty, status and date back — uploads logged before the fix too.
  6. Every row of an article stays in one slice of the upload.
  7. A DO row without a store is taken once, oldest pending first over all stores — not once per store.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch instance (never prod). ## temp tables only.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import pend_alc_service as pas

DSN = os.getenv("ARS_TEST_MSSQL")
needs_sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
PA, BH = "##bdr_pa", "##bdr_bh"
A, B = "2627-DH24-052", "2627-DH24-057"


@pytest.fixture
def db(monkeypatch):
    pytest.importorskip("pyodbc")
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN), fast_executemany=True)
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (PA, BH):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""CREATE TABLE {PA} (ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
        RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL,
        ALLOC_TYPE NVARCHAR(10) NULL, ALLOC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
        PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL DEFAULT '2026-12-01',
        DO_NUMBER NVARCHAR(100) NULL, DO_UPLOADED_AT DATETIME NULL, LAST_DO_AT DATETIME NULL, IS_CLOSED BIT NOT NULL DEFAULT 0)"""))
    keep.execute(text(f"""CREATE TABLE {BH} (ID BIGINT IDENTITY(1,1) PRIMARY KEY, BDC_DATE DATETIME NOT NULL DEFAULT '2026-12-02',
        ALLOCATION_NUMBER NVARCHAR(50) NOT NULL, RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
        ARTICLE_NUMBER NVARCHAR(30) NOT NULL, BDC_QTY FLOAT NOT NULL, DO_RECEIVED FLOAT NOT NULL DEFAULT 0,
        STATUS NVARCHAR(20) NOT NULL DEFAULT 'OPEN', LAST_DO_AT DATETIME NULL)"""))
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(pas, "BDC_HISTORY_TABLE", BH)
    monkeypatch.setattr(pas, "ensure_pend_alc_table", lambda c: None)
    monkeypatch.setattr(pas, "ensure_bdc_history_table", lambda c: None)

    class Db:
        engine = e

        def pend(self, st, art, qty):
            keep.execute(text(f"INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, ALLOC_QTY) "
                              f"VALUES ('S1','DH24','DH24',:s,:a,:q)"), {"s": st, "a": art, "q": qty})

        def line(self, no, st, art, qty, pend=True, day="2026-12-02"):
            keep.execute(text(f"INSERT INTO {BH} (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY, BDC_DATE) "
                              f"VALUES (:n,'DH24','DH24',:s,:a,:q,:d)"), {"n": no, "s": st, "a": art, "q": qty, "d": day})
            if pend:
                self.pend(st, art, qty)

        def do(self, *rows):
            """rows = (bdc_no, store, article, qty); returns (apply result, history result)."""
            rows = [{"rdc": "DH24", "allocation_number": n, "st_cd": s, "article_number": a, "do_qty": q,
                     "do_number": "DO1", "alloc_type": None} for n, s, a, q in rows]
            with e.connect() as c:
                r = pas.apply_do_deductions(c, rows)
                return r, pas.update_bdc_history_with_do(c, rows, r["pend_updates"])

        def lines(self):
            return {(r[0], r[1], r[2]): (float(r[3]), r[4]) for r in keep.execute(text(
                f"SELECT ALLOCATION_NUMBER, ST_CD, ARTICLE_NUMBER, DO_RECEIVED, STATUS FROM {BH}"))}

        def pending(self):
            return {(r[0], r[1]): float(r[2]) for r in keep.execute(text(
                f"SELECT ST_CD, ARTICLE_NUMBER, SUM(DO_QTY) FROM {PA} GROUP BY ST_CD, ARTICLE_NUMBER"))}

        def dates(self):
            return [r[0] for r in keep.execute(text(f"SELECT LAST_DO_AT FROM {BH} ORDER BY ID"))]

        def sql(self, stmt, **kw):
            return keep.execute(text(stmt), kw)

    yield Db()
    for t in (PA, BH):
        keep.execute(text(f"DROP TABLE {t}"))
    keep.close()
    e.dispose()


@needs_sql
def test_full_do_is_written_on_the_line_it_closes(db):
    db.line(A, "HK10", "5001", 12)
    db.line(A, "HK10", "5002", 3)
    _, h = db.do((A, "HK10", "5001", 12), (A, "HK10", "5002", 3))
    assert db.lines() == {(A, "HK10", "5001"): (12, "CONFIRMED"), (A, "HK10", "5002"): (3, "CONFIRMED")}
    assert h["touched"] == 2 and h["auto_closed"] == 0 and all(db.dates())


@needs_sql
def test_short_do_and_do_above_bdc(db):
    db.line(A, "HK10", "5001", 12)
    db.line(A, "HK10", "5002", 3)
    r, _ = db.do((A, "HK10", "5001", 6), (A, "HK10", "5002", 5))
    assert db.lines() == {(A, "HK10", "5001"): (6, "CLOSED_PARTIAL"), (A, "HK10", "5002"): (3, "CONFIRMED")}
    assert r["overflow_total_qty"] == 2          # above the BDC qty = the upload's overflow, not on the line


@needs_sql
def test_another_stores_line_is_never_credited_or_cancelled(db):
    # one BDC NO covers every store; the file has HB30 = 0, HK10 = 4, and HK11 is not in it at all
    for st in ("HB30", "HK10", "HK11"):
        db.line(A, st, "5001", 4)
    db.do((A, "HB30", "5001", 0), (A, "HK10", "5001", 4))
    assert db.lines() == {(A, "HB30", "5001"): (0, "CANCELLED"), (A, "HK10", "5001"): (4, "CONFIRMED"),
                          (A, "HK11", "5001"): (0, "OPEN")}
    assert db.pending() == {("HB30", "5001"): 0, ("HK10", "5001"): 4, ("HK11", "5001"): 0}


@needs_sql
def test_zero_row_does_not_cancel_a_line_that_also_has_a_do_qty(db):
    db.line(A, "HK10", "5001", 4)
    db.line(A, "HK10", "5002", 4)
    db.do((A, "HK10", "5001", 0), (A, "HK10", "5001", 4), ("", "HK10", "5002", 0), (A, "HK10", "5002", 4))
    assert set(db.lines().values()) == {(4, "CONFIRMED")}


@needs_sql
def test_no_bdc_no_fills_the_oldest_line_first(db):
    db.line(A, "HK10", "5001", 4, day="2026-12-01")
    db.line(B, "HK10", "5001", 5, day="2026-12-02")
    db.do(("", "HK10", "5001", 6))
    assert db.lines() == {(A, "HK10", "5001"): (4, "CONFIRMED"), (B, "HK10", "5001"): (2, "CLOSED_PARTIAL")}


@needs_sql
def test_do_on_an_old_bdc_no_settles_the_open_line_when_pending_is_closed(db):
    # SAP sends the DO with the older BDC NO, the open line is in the newer BDC; pending is fully delivered,
    # so the open line must not wait for ever — and it carries the qty that came.
    db.line(B, "HK10", "5001", 5)
    _, h = db.do((A, "HK10", "5001", 5))
    assert db.lines() == {(B, "HK10", "5001"): (5, "CONFIRMED")} and h["auto_closed"] == 1
    # pending still open → the newer line stays open
    db.line(B, "HK10", "5002", 5)
    _, h = db.do((A, "HK10", "5002", 2))
    assert db.lines()[(B, "HK10", "5002")] == (0, "OPEN") and h["auto_closed"] == 0


@needs_sql
def test_line_left_open_with_nothing_to_credit_is_cancelled(db):
    # the DO went to line A, pending is closed, nothing is left for line B
    db.line(A, "HK10", "5001", 4)
    db.line(B, "HK10", "5001", 4, pend=False)
    db.do((A, "HK10", "5001", 4))
    assert db.lines() == {(A, "HK10", "5001"): (4, "CONFIRMED"), (B, "HK10", "5001"): (0, "CANCELLED")}


@needs_sql
def test_store_in_the_file_wins_over_the_bdc_store(db):
    db.line(A, "HK10", "5001", 4)
    db.pend("HK99", "5001", 4)                              # HK99 is not in the BDC
    db.do((A, "HK99", "5001", 4))
    assert db.pending() == {("HK10", "5001"): 0, ("HK99", "5001"): 4}
    assert db.lines() == {(A, "HK10", "5001"): (0, "OPEN")}


@needs_sql
def test_blank_store_takes_the_bdc_store_or_follows_the_pending(db):
    db.line(A, "HK10", "5001", 4)                           # one store in the BDC → that store
    db.pend("HK01", "5001", 9)
    for st in ("HK10", "HK11"):                             # two stores → the pending decides, line by line
        db.line(A, st, "5002", 4)
    db.do((A, "", "5001", 4), (A, "", "5002", 6))
    assert db.lines() == {(A, "HK10", "5001"): (4, "CONFIRMED"), (A, "HK10", "5002"): (4, "CONFIRMED"),
                          (A, "HK11", "5002"): (2, "CLOSED_PARTIAL")}
    assert db.pending() == {("HK10", "5001"): 4, ("HK01", "5001"): 0, ("HK10", "5002"): 4, ("HK11", "5002"): 2}


@needs_sql
def test_blank_store_zero_cancels_what_is_left_of_the_bdc(db):
    for st in ("HK10", "HK11"):
        db.line(A, st, "5001", 4)
    db.line(B, "HK12", "5001", 4)
    db.do((A, "HK10", "5001", 4), (A, "", "5001", 0))
    assert db.lines() == {(A, "HK10", "5001"): (4, "CONFIRMED"), (A, "HK11", "5001"): (0, "CANCELLED"),
                          (B, "HK12", "5001"): (0, "OPEN")}


@needs_sql
def test_only_zero_rows(db):
    db.line(A, "HK10", "5001", 4)
    r, h = db.do((A, "HK10", "5001", 0))
    assert r["pend_updates"] == [] and h["touched"] == 1
    assert db.lines() == {(A, "HK10", "5001"): (0, "CANCELLED")}


@needs_sql
def test_revert_puts_everything_back(db):
    db.line(A, "HK10", "5001", 12)
    db.line(A, "HK10", "5002", 3)
    db.line(A, "HK10", "5003", 1)
    r, h = db.do((A, "HK10", "5001", 6), (A, "HK10", "5002", 3), (A, "HK10", "5003", 0))
    with db.engine.connect() as c:
        pas._revert_do(c, {"pend_updates": r["pend_updates"], "history_updates": h["history_updates"]})
        c.commit()
    assert set(db.lines().values()) == {(0, "OPEN")} and db.dates() == [None] * 3
    assert set(db.pending().values()) == {0}


@needs_sql
def test_revert_of_an_upload_logged_before_the_fix(db):
    # its closed lines sit in auto_history_closes without a qty; the 2026-12-15 correction wrote DO_RECEIVED on them
    db.line(A, "HK10", "5001", 12)
    db.sql(f"UPDATE {BH} SET DO_RECEIVED = 12, STATUS = 'CONFIRMED', LAST_DO_AT = '2026-12-03'")
    with db.engine.connect() as c:
        pas._revert_do(c, {"auto_history_closes": [{"history_id": 1, "old_status": "OPEN", "prev_last_do_at": None}]})
        c.commit()
    assert db.lines() == {(A, "HK10", "5001"): (0, "OPEN")} and db.dates() == [None]


def test_every_row_of_an_article_is_in_one_slice():
    from app.api.v1.endpoints.pend_alc import _do_slices
    rows = [{"article_number": a, "n": i} for i, a in enumerate("abacbdaeec")]
    out = _do_slices(rows, 4)
    assert sorted(r["n"] for s in out for r in s) == list(range(10))
    where = {}
    for k, s in enumerate(out):
        for r in s:
            where.setdefault(r["article_number"], set()).add(k)
    assert all(len(v) == 1 for v in where.values())
    assert [r["n"] for s in out for r in s if r["article_number"] == "a"] == [0, 2, 6]
    assert max(len(s) for s in out) <= 4 and _do_slices([], 4) == []


# ── scripts/048_bdc_do_received.py: the old lines, corrected from the logged uploads ──────────────────────────
def _script():
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parents[1] / "scripts" / "048_bdc_do_received.py"
    spec = importlib.util.spec_from_file_location("fix048", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@needs_sql
def test_correction_script_writes_the_real_do_and_can_be_undone(db):
    import json
    m = _script()
    OPS, BAK = "##bdr_ops", "##bdr_bak"
    for t in (OPS, BAK):
        db.sql(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
    db.sql(f"CREATE TABLE {OPS} (OP_ID BIGINT PRIMARY KEY, OP_TYPE NVARCHAR(20), OP_DATE DATETIME, REVERTED_AT DATETIME NULL, PAYLOAD NVARCHAR(MAX))")
    m.HIST, m.PEND, m.OPS, m.BAK, m.STEP = BH, PA, OPS, BAK, 2
    # as the old code left them: (store, article, BDC qty, stored DO, stored status, real DO)
    lines = [("HK10", "5001", 12, 0, "CONFIRMED", 12), ("HK10", "5002", 12, 0, "CONFIRMED", 6),
             ("HK10", "5003", 4, 0, "CANCELLED", 4), ("HB30", "5003", 4, 4, "CONFIRMED", 0),
             ("HK10", "5004", 2, 0, "CANCELLED", 0), ("HK10", "5005", 5, 0, "CONFIRMED", 5)]
    for st, art, q, got, status, _ in lines:
        db.line(A, st, art, q)
        db.sql(f"UPDATE {BH} SET DO_RECEIVED = :g, STATUS = :s, LAST_DO_AT = CASE WHEN :s = 'CANCELLED' THEN NULL ELSE '2026-12-03' END "
               f"WHERE ST_CD = :st AND ARTICLE_NUMBER = :a", g=got, s=status, st=st, a=art)
    db.line(A, "HK10", "5006", 7)                                          # OPEN, not delivered yet
    db.line(A, "HK10", "5007", 7)                                          # closed by hand, in no upload
    db.sql(f"UPDATE {BH} SET STATUS = 'CANCELLED' WHERE ARTICLE_NUMBER = '5007'")
    ids = {(r[0], r[1]): r[2] for r in db.sql(f"SELECT ST_CD, ARTICLE_NUMBER, ID FROM {BH}")}
    pids = {(r[0], r[1]): r[2] for r in db.sql(f"SELECT ST_CD, ARTICLE_NUMBER, ID FROM {PA}")}

    def op(i, keys, pend, over=(), old=True, reverted=None):
        p = {"pend_updates": [{"pend_alc_id": pids[k], "qty_added": q} for k, q in pend],
             "history_updates": [{"history_id": ids[k]} for k in keys[1:]],
             "overflow_rows": [{"rdc": "DH24", "st_cd": k[0], "art": k[1], "overflow_qty": q} for k, q in over]}
        if old:
            p["auto_history_closes"] = [{"history_id": ids[k]} for k in keys[:1]]
        db.sql(f"INSERT INTO {OPS} VALUES (:i, 'DO', '2026-12-03 08:00', :r, :p)", i=i, r=reverted, p=json.dumps(p))
    keys = [(x[0], x[1]) for x in lines]
    # 5005: pending had 3 left (2 closed by hand), SAP sent 5 → 3 + 2 overflow = 5 received
    op(1, keys, [(k, 3 if k[1] == "5005" else x[5]) for k, x in zip(keys, lines) if x[5]], over=[(("HK10", "5005"), 2)])
    op(2, [("HK10", "5006")] * 2, [(("HK10", "5006"), 7)], reverted="2026-12-04")      # reverted: not counted
    db.line(B, "HK10", "5008", 5)                                          # settled by the new code: left alone
    db.sql(f"UPDATE {BH} SET STATUS = 'CLOSED_PARTIAL', DO_RECEIVED = 3, LAST_DO_AT = '2026-12-16' WHERE ARTICLE_NUMBER = '5008'")
    ids = {(r[0], r[1]): r[2] for r in db.sql(f"SELECT ST_CD, ARTICLE_NUMBER, ID FROM {BH}")}
    op(3, [("HK10", "5006"), ("HK10", "5008")], [], old=False)
    before = [tuple(r) for r in db.sql(f"SELECT ID, DO_RECEIVED, STATUS, LAST_DO_AT FROM {BH} ORDER BY ID")]

    raw = db.engine.raw_connection()
    raw.driver_connection.autocommit = True
    cur = raw.cursor()
    try:
        assert m.build(cur, since="2099-01-01") == 0                       # only BDCs from that day on
        assert m.build(cur) == 5                                           # 5004 was right already
        run, done = m.apply(cur)
        assert done == 5
        assert db.lines() == {
            (A, "HK10", "5001"): (12, "CONFIRMED"), (A, "HK10", "5002"): (6, "CLOSED_PARTIAL"),
            (A, "HK10", "5003"): (4, "CONFIRMED"), (A, "HB30", "5003"): (0, "CANCELLED"),
            (A, "HK10", "5004"): (0, "CANCELLED"), (A, "HK10", "5005"): (5, "CONFIRMED"),
            (A, "HK10", "5006"): (0, "OPEN"), (A, "HK10", "5007"): (0, "CANCELLED"),
            (B, "HK10", "5008"): (3, "CLOSED_PARTIAL")}
        at = {r[0]: r[1] for r in db.sql(f"SELECT ST_CD + ARTICLE_NUMBER, LAST_DO_AT FROM {BH}")}
        assert at["HB305003"] is None and str(at["HK105003"]) == "2026-12-03 08:00:00"      # its upload's time
        assert m.build(cur) == 0                                           # a second run finds nothing
        assert m.undo(cur, run) == 5
        assert [tuple(r) for r in db.sql(f"SELECT ID, DO_RECEIVED, STATUS, LAST_DO_AT FROM {BH} ORDER BY ID")] == before
        db.sql(f"UPDATE {BH} SET DO_RECEIVED = 7 WHERE ARTICLE_NUMBER = '5006'")            # old revert left a qty on an OPEN line
        assert m.build(cur) == 6
    finally:
        raw.driver_connection.autocommit = False
        raw.close()
        for t in (OPS, BAK):
            db.sql(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
