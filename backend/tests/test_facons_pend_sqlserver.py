"""
FA & CONS Pending Alloc on a REAL SQL Server.

Since 2026-11-30 (central pending, step 2 — user: "pending allocation can manage this also in central just like
apps and gm" → "Yes, start step 2") an approved FA & CONS line lives in the CENTRAL Pending Allocation ledger
(ARS_PEND_ALC): SESSION_ID FACONS-<session> (FACONS-MANUAL-<day> for a manual add not tied to a session), ALLOC_TYPE =
the stream, GEN_ART_NUMBER = the ref article. Here:

  - a manual add is a REQUEST: store on the Store Master (ACTIVE 1) + in the store master, ref planned in MBQ,
    article of the ref (SN 207); approved by someone else → a central line (the request keeps its central_id);
  - the uploader previews and commits only a clean file;
  - an approved allocation session → central lines, once;
  - the list / tiles read the central FA & CONS lines (+ the waiting requests), never a clothing line;
  - the old FA & CONS-only actions (deliver, close, reopen, DO, BDC, uploads, edit) say where they moved.

Opt-in: set ARS_TEST_MSSQL (scratch/dev SQL Server, never prod).
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import facons_pend_service as P

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

T = {"PEND": "##fp_pend", "OPS": "##fp_ops", "SESS": "##fp_sess", "REF": "##fp_ref", "ART": "##fp_art",
     "MBQ_TBL": "##fp_mbq", "STORE_LIST": "##fp_list", "ST_MASTER": "##fp_master", "MPROD": "##fp_prod",
     "CENTRAL": "##fp_central"}

# the central ledger as pend_alc_service creates it (PEND_QTY persisted)
CENTRAL_DDL = """CREATE TABLE {t} (ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
    RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL,
    MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL, CLR NVARCHAR(20) NULL,
    ALLOC_MODE NVARCHAR(10) NOT NULL DEFAULT 'AUTO', SOURCE NVARCHAR(20) NOT NULL DEFAULT 'AUTO', ALLOC_TYPE NVARCHAR(10) NULL,
    ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
    PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL DEFAULT GETDATE(),
    LAST_BDC_AT DATETIME NULL, DO_NUMBER NVARCHAR(100) NULL, DO_UPLOADED_AT DATETIME NULL, LAST_DO_AT DATETIME NULL,
    IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) NULL)"""


def _q(e, sql_, **p):
    from sqlalchemy import text
    with e.begin() as c:
        r = c.execute(text(sql_), p)
        return r.fetchall() if r.returns_rows else None


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")

    def drop():
        for t in T.values():
            keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    drop()
    for k, v in T.items():
        monkeypatch.setattr(P, k, v)
    monkeypatch.setattr(P, "data_engine", e)
    keep.execute(text(CENTRAL_DDL.format(t=T["CENTRAL"])))
    # Pending Allocation › Operations log copy (APPROVE_FACONS / MANUAL_FACONS rows, 2026-11-30)
    from app.services import pend_alc_service as PA
    from tests.test_facons_alloc_approval_sqlserver import OPLOG_DDL
    keep.execute(text("IF OBJECT_ID('tempdb..##fp_oplog') IS NOT NULL DROP TABLE ##fp_oplog"))
    keep.execute(text(OPLOG_DDL.format(t="##fp_oplog")))
    monkeypatch.setattr(PA, "OPERATIONS_TABLE", "##fp_oplog")
    monkeypatch.setattr(PA, "_TABLES_PREWARMED", True)
    keep.execute(text(f"CREATE TABLE {T['SESS']} (id INT IDENTITY PRIMARY KEY, status NVARCHAR(20), created_at DATETIME DEFAULT SYSDATETIME())"))
    keep.execute(text(f"CREATE TABLE {T['REF']} (id INT IDENTITY PRIMARY KEY, session_id INT, st_cd NVARCHAR(20), ref_art NVARCHAR(30), rdc NVARCHAR(20), stream NVARCHAR(10), alloc_qty FLOAT, maj_cat NVARCHAR(80))"))
    keep.execute(text(f"CREATE TABLE {T['ART']} (id INT IDENTITY PRIMARY KEY, session_id INT, ref_id INT, st_cd NVARCHAR(20), ref_art NVARCHAR(30), article_number NVARCHAR(30), sz NVARCHAR(20), clr NVARCHAR(20), qty FLOAT)"))
    keep.execute(text(f"CREATE TABLE {T['MBQ_TBL']} (stream NVARCHAR(10), st_cd NVARCHAR(20), ref_art NVARCHAR(30), maj_cat NVARCHAR(80), is_active BIT DEFAULT 1)"))
    keep.execute(text(f"CREATE TABLE {T['STORE_LIST']} (st_cd NVARCHAR(20), is_active BIT DEFAULT 1)"))
    keep.execute(text(f"CREATE TABLE {T['ST_MASTER']} (ST_CD NVARCHAR(20), RDC NVARCHAR(20))"))
    keep.execute(text(f"CREATE TABLE {T['MPROD']} (REF_ART NVARCHAR(30), ARTICLE_NUMBER NVARCHAR(30), SZ NVARCHAR(20), CLR NVARCHAR(20))"))
    keep.execute(text(f"INSERT INTO {T['MBQ_TBL']} (stream, st_cd, ref_art, maj_cat) VALUES ('CONS','V01','R1','CO_BAG'),('CONS','V02','R1','CO_BAG')"))
    keep.execute(text(f"INSERT INTO {T['MBQ_TBL']} (stream, st_cd, ref_art, is_active) VALUES ('CONS','V01','R9',0)"))
    keep.execute(text(f"INSERT INTO {T['STORE_LIST']} (st_cd, is_active) VALUES ('V01',1),('V02',1),('V04',0),('V09',1)"))
    keep.execute(text(f"INSERT INTO {T['ST_MASTER']} VALUES ('V01','DH24'),('V02','DW01'),('V04','DH24')"))
    keep.execute(text(f"INSERT INTO {T['MPROD']} VALUES ('R1','A1','S','RED'),('R1','A2','M','RED'),('R2','B1',NULL,NULL)"))
    keep.execute(text(f"INSERT INTO {T['SESS']} (status) VALUES ('DRAFT'),('APPROVED')"))
    # a clothing line in the same ledger: never an FA & CONS line
    keep.execute(text(f"INSERT INTO {T['CENTRAL']} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, GEN_ART_NUMBER, ALLOC_QTY, "
                      f"ALLOC_TYPE) VALUES ('2411','DH24','DH24','V01','1100245001','1100245',12,'FRESH')"))
    P.ensure_tables()
    yield e
    drop()
    keep.close()


def test_manual_add_is_a_checked_request(eng):
    for bad, msg in ((dict(st_cd="V09"), "not in the store master"), (dict(st_cd="V03"), "not on the FA & CONS Store Master"),
                     (dict(st_cd="V04"), "set 0 \\(inactive\\)"),
                     (dict(ref_art="R9"), "has no MBQ"),          # its MBQ row is inactive
                     (dict(ref_art="R2", article_number="B1"), "has no MBQ"), (dict(article_number="B1"), "not an article of R1"),
                     (dict(qty=0), "more than 0"), (dict(session_id=2), "APPROVED")):
        args = dict(stream="CONS", st_cd="V01", ref_art="R1", qty=4, article_number="A1", reason="store asked", user="maker")
        args.update(bad)
        with pytest.raises(ValueError, match=msg):
            P.add_manual(**args)
    with pytest.raises(ValueError, match="Reason"):
        P.add_manual("CONS", "V01", "R1", 4, article_number="A1", reason="x", user="maker")
    r = P.add_manual("CONS", "V01", "R1", 4, article_number="A1", reason="store asked", user="maker", session_id=1)
    assert r["status"] == "REQUESTED"
    assert _q(eng, f"SELECT rdc, sz, clr, alloc_session_id FROM {T['PEND']} WHERE id=:i", i=r["id"])[0] == ("DH24", "S", "RED", 1)
    with pytest.raises(ValueError, match="someone else"):
        P.decide_requests([r["id"]], "APPROVE", None, "maker")
    assert P.decide_requests([r["id"]], "APPROVE", None, "boss")["status"] == "APPROVED"
    status, by, cid = _q(eng, f"SELECT status, decided_by, central_id FROM {T['PEND']} WHERE id=:i", i=r["id"])[0]
    assert (status, by) == ("APPROVED", "boss") and cid
    # the approved request is a central line: session FACONS-1 (tied to session 1), type CONS, ref in GEN_ART_NUMBER
    row = _q(eng, f"SELECT SESSION_ID, ALLOC_TYPE, SOURCE, ALLOC_MODE, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, GEN_ART_NUMBER, "
                  f"MAJ_CAT, CLR, ALLOC_QTY, PEND_QTY, REMARKS FROM {T['CENTRAL']} WHERE ID=:i", i=cid)[0]
    assert tuple(row[:13]) == ("FACONS-1", "CONS", "FACONS_MANUAL", "FACONS", "DH24", "DH24", "V01", "A1", "R1", "CO_BAG", "RED", 4.0, 4.0)
    assert row[13].startswith(f"MANUAL #{r['id']}: store asked")
    # a request not tied to a session → FACONS-MANUAL-<day>
    r2 = P.add_manual("CONS", "V02", "R1", 2, article_number="A2", reason="window display", user="maker")
    P.decide_requests([r2["id"]], "APPROVE", "ok", "boss")
    assert _q(eng, f"SELECT SESSION_ID FROM {T['CENTRAL']} WHERE SOURCE='FACONS_MANUAL' AND ST_CD='V02'")[0][0].startswith("FACONS-MANUAL-")
    # a rejected one needs a note and stays here only
    r3 = P.add_manual("CONS", "V01", "R1", 1, article_number="A2", reason="extra please", user="maker")
    with pytest.raises(ValueError, match="note"):
        P.decide_requests([r3["id"]], "REJECT", None, "boss")
    P.decide_requests([r3["id"]], "REJECT", "not needed now", "boss")
    assert _q(eng, f"SELECT COUNT(*) FROM {T['CENTRAL']} WHERE ALLOC_TYPE='CONS'")[0][0] == 2


def test_manual_upload_preview_then_commit(eng):
    rows = [{"STREAM": "CONS", "ST_CD": "V01", "REF_ART": "R1", "ARTICLE_NUMBER": "A2", "QTY": "3", "REASON": "display set"},
            {"STREAM": "CONS", "ST_CD": "V02", "REF_ART": "R1", "ARTICLE_NUMBER": "X9", "QTY": "2", "REASON": "display set"}]
    res = P.upload_manual(rows, commit=True, user="maker")
    assert res["errors"] == 1 and not res["committed"] and "not an article" in res["rows"][1]["errors"][0]
    rows[1]["ARTICLE_NUMBER"] = "A1"
    res = P.upload_manual(rows, commit=True, user="maker")
    assert res["committed"] and _q(eng, f"SELECT COUNT(*) FROM {T['PEND']} WHERE status='REQUESTED'")[0][0] == 2


def _session(e, lines=(("V01", "R1", (("A1", 6), ("A2", 4))), ("V02", "R1", (("A1", 3),)))):
    sid = _q(e, f"INSERT INTO {T['SESS']} (status) OUTPUT INSERTED.id VALUES ('APPROVED')")[0][0]
    for st, ref, arts in lines:
        rdc = "DH24" if st == "V01" else "DW01"
        rid = _q(e, f"INSERT INTO {T['REF']} (session_id, st_cd, ref_art, rdc, stream, alloc_qty, maj_cat) OUTPUT INSERTED.id "
                    f"VALUES (:s,:st,:r,:rdc,'CONS',:q,'CO_BAG')", s=sid, st=st, r=ref, rdc=rdc, q=sum(q for _, q in arts))[0][0]
        for art, q in arts:
            _q(e, f"INSERT INTO {T['ART']} (session_id, ref_id, st_cd, ref_art, article_number, clr, qty) "
                  f"VALUES (:s,:r,:st,:ref,:a,'RED',:q)", s=sid, r=rid, st=st, ref=ref, a=art, q=q)
    return sid


def test_approved_session_becomes_central_lines_once(eng):
    sid = _session(eng)
    res = P.approve_session(sid, user="boss")
    assert (res["session"], res["lines"], res["units"]) == (f"FACONS-{sid}", 3, 13.0)
    rows = _q(eng, f"SELECT ST_CD, RDC, SRC_RDC, ARTICLE_NUMBER, GEN_ART_NUMBER, ALLOC_TYPE, SOURCE, MAJ_CAT, ALLOC_QTY "
                   f"FROM {T['CENTRAL']} WHERE SESSION_ID=:c ORDER BY ST_CD, ARTICLE_NUMBER", c=f"FACONS-{sid}")
    assert [tuple(r) for r in rows] == [
        ("V01", "DH24", "DH24", "A1", "R1", "CONS", "FACONS", "CO_BAG", 6.0),
        ("V01", "DH24", "DH24", "A2", "R1", "CONS", "FACONS", "CO_BAG", 4.0),
        ("V02", "DW01", "DW01", "A1", "R1", "CONS", "FACONS", "CO_BAG", 3.0)]
    with pytest.raises(ValueError, match="already approved"):
        P.approve_session(sid, user="boss")
    assert _q(eng, f"SELECT action FROM {T['OPS']}")[0][0] == "APPROVE"


def test_list_and_tiles_read_the_central_fa_cons_lines(eng):
    sid = _session(eng)
    P.approve_session(sid, user="boss")
    # the central Pending Allocation shipped 4 of V01 / A1 (DO upload) and closed V02 (adhoc close)
    _q(eng, f"UPDATE {T['CENTRAL']} SET DO_QTY=4 WHERE SESSION_ID=:c AND ST_CD='V01' AND ARTICLE_NUMBER='A1'", c=f"FACONS-{sid}")
    _q(eng, f"UPDATE {T['CENTRAL']} SET IS_CLOSED=1 WHERE SESSION_ID=:c AND ST_CD='V02'", c=f"FACONS-{sid}")
    req = P.add_manual("CONS", "V01", "R1", 2, article_number="A2", reason="store asked", user="maker")
    rows = P.list_pend()
    assert [x["status"] for x in rows] == ["REQUESTED", "OPEN", "OPEN", "CLOSED"]
    assert all(x["stream"] == "CONS" for x in rows)                 # never the clothing line
    a1 = next(x for x in rows if x["central"] and x["st_cd"] == "V01" and x["article_number"] == "A1")
    assert (a1["session"], a1["alloc_session_id"], a1["ref_art"], a1["qty"], a1["delivered"], a1["balance"], a1["source"]) == \
        (f"FACONS-{sid}", sid, "R1", 6.0, 4.0, 2.0, "alloc")
    assert [x["id"] for x in P.list_pend(status="REQUESTED")] == [req["id"]]
    assert len(P.list_pend(status="CLOSED")) == 1 and len(P.list_pend(alloc_session_id=sid)) == 3
    assert P.list_pend(stream="FA") == []
    t = P.summary()
    assert (t["lines"], t["open"], t["closed"], t["requested"], t["promised"], t["delivered"], t["balance"]) == \
        (3, 2, 1, 1, 13.0, 4.0, 6.0)


@pytest.mark.parametrize("call, where", [
    (lambda: P.deliver(1, 1), "DO upload"),
    (lambda: P.close(1, reason="done here"), "Adhoc Close"),
    (lambda: P.close_bulk("store closed", session_id=1), "Adhoc Close"),
    (lambda: P.reopen(1, reason="wrongly closed"), "revert"),
    (lambda: P.request_do([1]), "Generate BDC"),
    (lambda: P.decide_do([1], "APPROVE", None, "boss"), "Generate BDC"),
    (lambda: P.bdc_rows(), "Generate BDC"),
    (lambda: P.adhoc_close_upload([], commit=False), "Adhoc Close"),
    (lambda: P.do_entry_upload([], commit=False), "DO upload"),
    (lambda: P.update_line(1, article_number="A2"), "change the line"),
])
def test_old_fa_cons_actions_point_to_pending_allocation(eng, call, where):
    with pytest.raises(ValueError, match=f"Pending Allocation now.*{where}"):
        call()
