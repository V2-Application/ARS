"""
FA & CONS Allocation sessions (2026-11-20, meeting points SN 201-215 + dossier FC ids):

  - pack rounding NEAREST / UP / DOWN, one rule for Allocation and the Gap Report (FC-04);
  - open FA/CONS pending per store × ref and per RDC × ref (FC-01);
  - submit refuses a session whose article split does not add up (FC-10);
  - the maker cannot approve their own session (an admin can); reject needs a note;
  - approval waits while the session has manual-add requests open (SN 214);
  - approval refuses a store × ref that went into Pending after the run (FC-01) and otherwise
    moves the lines to Pending and marks the session APPROVED.

The SQL parts are opt-in: set ARS_TEST_MSSQL (scratch/dev SQL Server, never prod).
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import facons_alloc_service as A
from app.services import facons_pend_service as P


@pytest.mark.parametrize("req,pack,rule,packs", [
    (6, 10, "NEAREST", 1), (4, 10, "NEAREST", 0), (5, 10, "NEAREST", 1), (14, 10, "NEAREST", 1), (15, 10, "NEAREST", 2),
    (1, 10, "UP", 1), (10, 10, "UP", 1), (11, 10, "UP", 2),
    (9, 10, "DOWN", 0), (19, 10, "DOWN", 1), (20, 10, "DOWN", 2), (0, 10, "UP", 0), (7, 1, "NEAREST", 7),
])
def test_need_packs(req, pack, rule, packs):
    assert A.need_packs(req, pack, rule) == packs


def test_round_packs_capped_by_pool():
    assert A._round_packs(26, 30, 10, "UP") == 30
    assert A._round_packs(26, 25, 10, "UP") == 20        # only 2 whole packs left
    assert A._round_packs(4, 100, 10, "NEAREST") == 0    # under half a pack — the old rule sent a pack
    assert A._round_packs(5, 9, 10, "UP") == 0           # less than a pack in the pool


DSN = os.getenv("ARS_TEST_MSSQL")
sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
T = {"SESS": "##fa_sess", "REF": "##fa_ref", "ART": "##fa_art", "PEND": "##fa_pend", "OPS": "##fa_ops", "MBQ": "##fa_mbq",
     "CENTRAL": "##fa_central",      # the central Pending Allocation ledger (step 2: approved FA & CONS lines live there)
     "OPLOG": "##fa_oplog"}          # Pending Allocation › Operations log (APPROVE_FACONS / MANUAL_FACONS, 2026-11-30)
OPLOG_DDL = """CREATE TABLE {t} (OP_ID BIGINT IDENTITY(1,1) PRIMARY KEY, OP_TYPE NVARCHAR(20) NOT NULL, OP_KEY NVARCHAR(100) NOT NULL,
    OP_DATE DATETIME NOT NULL DEFAULT GETDATE(), CREATED_BY NVARCHAR(100) NULL, SUMMARY NVARCHAR(500) NULL,
    ROWS_AFFECTED INT NOT NULL DEFAULT 0, QTY_TOTAL FLOAT NOT NULL DEFAULT 0, PAYLOAD NVARCHAR(MAX) NOT NULL,
    REVERTED_AT DATETIME NULL, REVERTED_BY NVARCHAR(100) NULL, REVERT_NOTE NVARCHAR(500) NULL)"""


@pytest.fixture
def eng(monkeypatch):
    pytest.importorskip("pyodbc")
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")

    def drop():
        for t in T.values():
            keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    drop()
    for mod in (A, P):
        monkeypatch.setattr(mod, "data_engine", e)
        for k, v in T.items():
            if hasattr(mod, k):
                monkeypatch.setattr(mod, k, v)
    monkeypatch.setattr(P, "PEND", T["PEND"])
    monkeypatch.setattr(P, "MBQ_TBL", T["MBQ"])
    from app.services import pend_alc_service as PA
    monkeypatch.setattr(PA, "OPERATIONS_TABLE", T["OPLOG"])
    monkeypatch.setattr(PA, "PEND_ALC_TABLE", T["CENTRAL"])
    monkeypatch.setattr(PA, "_TABLES_PREWARMED", True)
    from tests.test_facons_pend_sqlserver import CENTRAL_DDL
    keep.execute(text(CENTRAL_DDL.format(t=T["CENTRAL"])))
    keep.execute(text(OPLOG_DDL.format(t=T["OPLOG"])))
    P.ensure_tables()
    A.ensure_tables()
    yield e
    drop()
    keep.close()


def _q(e, sql_, **p):
    from sqlalchemy import text
    with e.begin() as c:
        r = c.execute(text(sql_), p)
        return r.fetchall() if r.returns_rows else None


def _session(e, user="maker", lines=(("V01", "R1", 10, (("A1", 6), ("A2", 4))),)):
    sid = _q(e, f"INSERT INTO {T['SESS']} (stream, store_scope, n_units, created_by, status) OUTPUT INSERTED.id "
                f"VALUES ('CONS','UPC',0,:u,'DRAFT')", u=user)[0][0]
    for st, ref, q, arts in lines:
        rid = _q(e, f"INSERT INTO {T['REF']} (session_id, stream, st_cd, rdc, ref_art, required, alloc_qty) OUTPUT INSERTED.id "
                    f"VALUES (:s,'CONS',:st,'DH24',:r,:q,:q)", s=sid, st=st, r=ref, q=q)[0][0]
        for art, aq in arts:
            _q(e, f"INSERT INTO {T['ART']} (session_id, ref_id, st_cd, ref_art, article_number, qty) VALUES (:s,:r,:st,:ref,:a,:q)",
               s=sid, r=rid, st=st, ref=ref, a=art, q=aq)
    return sid


@sql
def test_open_pending_maps(eng):
    # open FA / CONS lines of the central ledger (DO_QTY = delivered); a closed one and a clothing one do not count
    _q(eng, f"INSERT INTO {T['CENTRAL']} (SESSION_ID, ALLOC_TYPE, ST_CD, RDC, SRC_RDC, GEN_ART_NUMBER, ARTICLE_NUMBER, "
            f"ALLOC_QTY, DO_QTY, IS_CLOSED) VALUES "
            f"('FACONS-1','CONS','V01','DH24','DH24','R1','A1',10,4,0),('FACONS-1','CONS','V01','DH24','DH24','R1','A2',5,0,0),"
            f"('FACONS-1','CONS','V02','DH24','DH24','R1','A1',7,0,1),('FACONS-2','FA','V01','DW01','DW01','F1','X',3,0,0),"
            f"('2411','FRESH','V01','DH24','DH24','R1','A1',50,0,0)")
    with eng.connect() as c:
        st, rdc = A.open_pending(c, ["CONS"])
    assert st == {("CONS", "V01", "R1"): 11.0} and rdc == {("CONS", "DH24", "R1"): 11.0}


@sql
def test_submit_needs_a_full_split(eng):
    sid = _session(eng, lines=(("V01", "R1", 10, (("A1", 6),)),))
    with pytest.raises(ValueError, match="not fully split"):
        A.submit_session(sid, "maker")
    sid2 = _session(eng)
    assert A.submit_session(sid2, "maker")["status"] == "SUBMITTED"
    with pytest.raises(ValueError, match="only a draft"):
        A.submit_session(sid2, "maker")


@sql
def test_maker_cannot_approve_and_reject_needs_note(eng):
    sid = _session(eng)
    A.submit_session(sid, "maker")
    with pytest.raises(ValueError, match="someone else"):
        A.decide_session(sid, "APPROVE", None, "maker")
    with pytest.raises(ValueError, match="note"):
        A.decide_session(sid, "REJECT", "no", "boss")
    assert A.decide_session(sid, "REJECT", "fix V01 split", "boss")["status"] == "REJECTED"
    sid = _session(eng)                                  # rejected is closed (2026-11-30) — the maker runs again
    A.submit_session(sid, "maker")
    res = A.decide_session(sid, "APPROVE", None, "maker", is_admin=True)       # an admin may approve their own
    assert res["status"] == "APPROVED" and res["lines"] == 2 and res["units"] == 10
    rows = _q(eng, f"SELECT ARTICLE_NUMBER, ALLOC_QTY, IS_CLOSED, ALLOC_TYPE, GEN_ART_NUMBER FROM {T['CENTRAL']} "
                   f"WHERE SESSION_ID=:s ORDER BY ARTICLE_NUMBER", s=f"FACONS-{sid}")
    assert [tuple(r) for r in rows] == [("A1", 6.0, False, "CONS", "R1"), ("A2", 4.0, False, "CONS", "R1")]
    assert _q(eng, f"SELECT status FROM {T['SESS']} WHERE id=:s", s=sid)[0][0] == "APPROVED"


@sql
def test_approver_may_approve_own_session_and_admins_are_told(eng, monkeypatch):
    """User 2026-12-01 "same approve allocation if have access as like own mbq": the page passes allow_own for anyone
    with Approve session — the maker approves their own session, the note says so, admins get a bell notice + a mail."""
    import threading
    sent = []

    class Inline:
        def __init__(self, target=None, daemon=None):
            self.t = target

        def start(self):
            self.t()
    monkeypatch.setattr(threading, "Thread", Inline)
    from app.services import facons_mbq_service as MB, get_data_notify as gdn
    monkeypatch.setattr(MB, "_admin_emails", lambda: ["admin@x.in"])
    monkeypatch.setattr(gdn, "deliver", lambda to, subj, body, html: sent.append((to, subj)) or ("SENT", None))
    sid = _session(eng)
    A.submit_session(sid, "sachin")
    res = A.decide_session(sid, "APPROVE", "new month", "sachin", allow_own=True)
    assert res["status"] == "APPROVED" and res["own"] and res["lines"] == 2
    note = _q(eng, f"SELECT decision_note FROM {T['SESS']} WHERE id=:s", s=sid)[0][0]
    assert note == f"new month · own session — sachin {A.OWN_MARK}"
    assert sent == [(["admin@x.in"], f"ARS FA & CONS: FACONS-{sid} approved by its own maker sachin")]
    bell = A.own_approval_bell_items()
    assert [b["ID"] for b in bell] == [f"facons-alloc-own-{sid}"] and "sachin" in bell[0]["TITLE"]
    sid2 = _session(eng)                                 # someone else's approval is no notice
    A.submit_session(sid2, "maker")
    A.decide_session(sid2, "APPROVE", None, "boss", allow_own=True)
    assert [b["ID"] for b in A.own_approval_bell_items()] == [f"facons-alloc-own-{sid}"]


@sql
def test_rejected_session_is_closed(eng):
    # user 2026-11-30 "if rejected than why showing submit for approval": a rejected session is closed like a
    # cancelled one — no resubmit, no cancel, no split edit, no manual-add request on it; nothing goes to Pending
    sid = _session(eng)
    A.submit_session(sid, "maker")
    A.decide_session(sid, "REJECT", "stock is old", "boss")
    with pytest.raises(ValueError, match="was rejected, so it is closed and cannot be submitted"):
        A.submit_session(sid, "maker")
    with pytest.raises(ValueError, match="cannot be cancelled"):
        A.cancel_session(sid, "re-run needed", "maker")
    rid = _q(eng, f"SELECT MIN(id) FROM {T['REF']} WHERE session_id=:s", s=sid)[0][0]
    with pytest.raises(ValueError, match="cannot change its split"):
        A.save_articles(sid, rid, [{"article_number": "A1", "qty": 10}], "maker")
    assert _q(eng, f"SELECT status, decision_note FROM {T['SESS']} WHERE id=:s", s=sid)[0] == ("REJECTED", "stock is old")
    assert _q(eng, f"SELECT COUNT(*) FROM {T['ART']} WHERE session_id=:s", s=sid)[0][0] == 2      # split untouched
    assert _q(eng, f"SELECT COUNT(*) FROM {T['CENTRAL']}")[0][0] == 0


@sql
def test_old_manual_requests_no_longer_hold_approval(eng):
    # 2026-11-30: the FA & CONS Pending Alloc page (where requests were decided) was removed — a leftover request
    # must not block a session for ever
    sid = _session(eng)
    A.submit_session(sid, "maker")
    _q(eng, f"INSERT INTO {T['PEND']} (source, alloc_session_id, stream, st_cd, ref_art, article_number, qty, status) "
            f"VALUES ('manual',:s,'CONS','V09','R9','A9',2,'REQUESTED')", s=sid)
    assert A.decide_session(sid, "APPROVE", None, "boss")["status"] == "APPROVED"


@sql
def test_approval_refuses_what_went_to_pending_after_the_run(eng):
    sid = _session(eng)
    A.submit_session(sid, "maker")
    # another line for V01 / R1 went into Pending after this session ran (older lines were deducted by the run)
    _q(eng, f"INSERT INTO {T['CENTRAL']} (SESSION_ID, ALLOC_TYPE, ST_CD, RDC, SRC_RDC, GEN_ART_NUMBER, ARTICLE_NUMBER, "
            f"ALLOC_QTY, APPROVED_AT) VALUES ('FACONS-999','CONS','V01','DH24','DH24','R1','A1',5, DATEADD(MINUTE, 5, SYSDATETIME()))")
    with pytest.raises(ValueError, match="after it ran"):
        A.decide_session(sid, "APPROVE", None, "boss")
    assert _q(eng, f"SELECT status FROM {T['SESS']} WHERE id=:s", s=sid)[0][0] == "SUBMITTED"
    assert A.cancel_session(sid, "re-run needed", "maker")["status"] == "CANCELLED"


# -- Pending Allocation › Operations log (user 2026-11-30: "operation log also manage for each and every thing as like
#    normal process of app and gm") --------------------------------------------------------------------------------
def _op(e, op_id):
    return _q(e, f"SELECT OP_TYPE, OP_KEY, ROWS_AFFECTED, QTY_TOTAL, CREATED_BY, SUMMARY, REVERTED_AT FROM {T['OPLOG']} "
                 f"WHERE OP_ID=:i", i=op_id)[0]


@sql
def test_session_approve_is_an_operation_and_revert_puts_it_back(eng):
    from app.services import pend_alc_service as PA
    sid = _session(eng)
    A.submit_session(sid, "maker")
    res = A.decide_session(sid, "APPROVE", None, "boss")
    code = P.central_code(sid)
    t, key, rows, qty, by, summ, rev = _op(eng, res["op_id"])
    assert (t, key, rows, qty, by, rev) == ("APPROVE_FACONS", code, 2, 10.0, "boss", None)
    assert f"session {P.central_code(sid)}" in summ and "CONS 2 line(s) / 10 units" in summ and "1 store(s)" in summ
    with eng.connect() as c:
        assert PA.preview_revert(c, res["op_id"])["can_revert"]
    # a line in a BDC / delivered / closed blocks the revert (revert that first, like APP / GM)
    for col, word in (("BDC_QTY", "in a BDC"), ("DO_QTY", "delivered"), ("IS_CLOSED", "closed")):
        _q(eng, f"UPDATE TOP (1) {T['CENTRAL']} SET {col}=1 WHERE SESSION_ID=:c", c=code)
        with eng.connect() as c:
            pv = PA.preview_revert(c, res["op_id"])
            assert not pv["can_revert"] and any(word in b for b in pv["blockers"])
            assert not PA.revert_operation(c, res["op_id"], "boss")["success"]
        _q(eng, f"UPDATE {T['CENTRAL']} SET {col}=0 WHERE SESSION_ID=:c", c=code)
    with eng.connect() as c:
        out = PA.revert_operation(c, res["op_id"], reverted_by="boss", note="wrong stores")
    assert out["success"] and out["pend_alc_rows_deleted"] == 2 and out["facons_session_status"] == "SUBMITTED"
    assert _q(eng, f"SELECT COUNT(*) FROM {T['CENTRAL']} WHERE SESSION_ID=:c", c=code)[0][0] == 0
    st, note, dec = _q(eng, f"SELECT status, decision_note, decided_by FROM {T['SESS']} WHERE id=:s", s=sid)[0]
    assert st == "SUBMITTED" and dec is None and "approval reverted by boss" in note and "wrong stores" in note
    assert _op(eng, res["op_id"])[6] is not None                      # the op row is marked reverted
    assert _q(eng, f"SELECT COUNT(*) FROM {T['OPS']} WHERE action='REVERT_APPROVE' AND alloc_session_id=:s", s=sid)[0][0] == 1
    res2 = A.decide_session(sid, "APPROVE", None, "boss")              # approved again — a new operation
    assert res2["op_id"] != res["op_id"] and res2["lines"] == 2


@sql
def test_manual_add_approve_is_an_operation_and_revert_waits_again(eng):
    from app.services import pend_alc_service as PA
    _q(eng, f"IF OBJECT_ID('tempdb..{T['MBQ']}') IS NULL CREATE TABLE {T['MBQ']} (stream NVARCHAR(10), st_cd NVARCHAR(20), "
            f"ref_art NVARCHAR(30), maj_cat NVARCHAR(50))")
    _q(eng, f"INSERT INTO {T['MBQ']} VALUES ('CONS','V09','R9','CO_CARRY_BAG')")
    rid = _q(eng, f"INSERT INTO {T['PEND']} (source, stream, st_cd, rdc, ref_art, article_number, qty, status, reason, created_by) "
                  f"OUTPUT INSERTED.id VALUES ('manual','CONS','V09','DH24','R9','A9',3,'REQUESTED','store asked','maker')")[0][0]
    res = P.decide_requests([rid], "APPROVE", None, "boss")
    t, key, rows, qty, by, summ, rev = _op(eng, res["op_id"])
    assert (t, rows, qty, by) == ("MANUAL_FACONS", 1, 3.0, "boss") and str(rid) in key and f"#{rid}" in summ
    cid = _q(eng, f"SELECT central_id FROM {T['PEND']} WHERE id=:i", i=rid)[0][0]
    assert _q(eng, f"SELECT ALLOC_TYPE, ALLOC_QTY, SOURCE FROM {T['CENTRAL']} WHERE ID=:i", i=cid)[0] == ("CONS", 3.0, "FACONS_MANUAL")
    with eng.connect() as c:
        out = PA.revert_operation(c, res["op_id"], reverted_by="boss", note="typo")
    assert out["success"] and out["pend_alc_rows_deleted"] == 1 and out["requests_waiting_again"] == 1
    assert _q(eng, f"SELECT COUNT(*) FROM {T['CENTRAL']} WHERE ID=:i", i=cid)[0][0] == 0
    assert _q(eng, f"SELECT status, central_id FROM {T['PEND']} WHERE id=:i", i=rid)[0] == ("REQUESTED", None)


@sql
def test_a_failed_log_write_keeps_nothing(eng, monkeypatch):
    # the op row is in the same transaction as the lines: no log → no lines, session stays SUBMITTED
    from app.services import pend_alc_service as PA
    sid = _session(eng)
    A.submit_session(sid, "maker")
    monkeypatch.setattr(PA, "OPERATIONS_TABLE", "##no_such_oplog")
    with pytest.raises(Exception):
        A.decide_session(sid, "APPROVE", None, "boss")
    assert _q(eng, f"SELECT COUNT(*) FROM {T['CENTRAL']}")[0][0] == 0
    assert _q(eng, f"SELECT status FROM {T['SESS']} WHERE id=:s", s=sid)[0][0] == "SUBMITTED"


# -- parking mode (user 2026-11-30: "approve session manage also based on Multi-parked runs (parking mode)") ----------
@sql
def test_parking_mode_follows_alc_multi_parked(eng, monkeypatch):
    sid = _session(eng)                                       # an open CONS session (DRAFT)
    with eng.connect() as c:
        monkeypatch.setattr(A, "multi_parked", lambda: True)  # multi-parked: runs never wait
        A.check_parking(c, ["CONS"])
        assert A.parking(c, ["CONS"])["blocked"] is False
        monkeypatch.setattr(A, "multi_parked", lambda: False) # single-parked: the same stream waits
        with pytest.raises(ValueError, match=rf"single-parked .*FACONS-{sid} \(CONS, draft\)"):
            A.check_parking(c, ["CONS"])
        with pytest.raises(ValueError, match="still open"):
            A.check_parking(c, ["FA", "CONS"])                # a run of ALL meets it too
        A.check_parking(c, ["FA"])                            # FA keeps apart from an open CONS session
        p = A.parking(c, ["CONS"])
        assert p["blocked"] and p["rule"] == "ALC_MULTI_PARKED" and p["open"][0]["code"] == f"FACONS-{sid}"
    A.submit_session(sid, "maker")
    A.decide_session(sid, "REJECT", "not this week", "boss")  # closed → no longer holds a run
    with eng.connect() as c:
        A.check_parking(c, ["CONS"])


# -- migration 045: old FC-<n> lines → FACONS-<n> + the missing Operations log row --------------------------------
def _m045(monkeypatch):
    import importlib.util
    import pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "045_facons_session_prefix.py"
    spec = importlib.util.spec_from_file_location("m045", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    for k, v in (("PEND", T["CENTRAL"]), ("OPS", T["OPLOG"]), ("SESS", T["SESS"]), ("REQ", T["PEND"])):
        monkeypatch.setattr(m, k, v)
    return m


@sql
def test_migration_045_renames_old_codes_and_adds_the_log_row(eng, monkeypatch):
    from app.services import pend_alc_service as PA
    m = _m045(monkeypatch)
    sid = _session(eng)
    _q(eng, f"UPDATE {T['SESS']} SET status='APPROVED', decided_by='boss', approved_at='2026-11-30T20:03:14' WHERE id=:s", s=sid)
    _q(eng, f"INSERT INTO {T['CENTRAL']} (SESSION_ID, ALLOC_TYPE, SOURCE, ALLOC_MODE, ST_CD, RDC, SRC_RDC, GEN_ART_NUMBER, "
            f"ARTICLE_NUMBER, ALLOC_QTY) VALUES ('FC-{sid}','CONS','FACONS','FACONS','V01','DH24','DH24','R1','A1',6),"
            f"('FC-{sid}','CONS','FACONS','FACONS','V01','DH24','DH24','R1','A2',4),"
            f"('20261130_151659_510','FRESH','AUTO','AUTO','V01','DH24','DH24','G1','X1',9)")
    with eng.begin() as c:
        m.apply(c)
    rows = _q(eng, f"SELECT SESSION_ID, COUNT(*) FROM {T['CENTRAL']} GROUP BY SESSION_ID ORDER BY 1")
    assert [tuple(r) for r in rows] == [("20261130_151659_510", 1), (f"FACONS-{sid}", 2)]    # clothing untouched
    ops = _q(eng, f"SELECT OP_ID, OP_TYPE, OP_KEY, CREATED_BY, ROWS_AFFECTED, QTY_TOTAL, OP_DATE FROM {T['OPLOG']}")
    assert len(ops) == 1 and tuple(ops[0][1:6]) == ("APPROVE_FACONS", f"FACONS-{sid}", "boss", 2, 10.0)
    assert str(ops[0][6]).startswith("2026-11-30 20:03:14")
    with eng.begin() as c:
        m.apply(c)                                                     # run twice: nothing more
    assert _q(eng, f"SELECT COUNT(*) FROM {T['OPLOG']}")[0][0] == 1
    with eng.connect() as c:                                           # the added row reverts like a new one
        out = PA.revert_operation(c, int(ops[0][0]), reverted_by="boss")
    assert out["success"] and out["pend_alc_rows_deleted"] == 2
    assert _q(eng, f"SELECT status FROM {T['SESS']} WHERE id=:s", s=sid)[0][0] == "SUBMITTED"


# -- whole units (user 2026-11-30: "qty should be in round figure not decimal") -------------------------------------
def test_whole_split_takes_whole_units_only():
    arts = [{"art": "1233050031", "av": 250.6}, {"art": "1233050510", "av": 95000.0}]     # CONS: least stock first
    got = [(a["art"], q) for a, q in A.whole_split(370, arts)]
    assert got == [("1233050031", 250), ("1233050510", 120)]                            # was 250.6 + 119.4
    assert all(float(q).is_integer() for _, q in got)
    assert [(a["art"], q) for a, q in A.whole_split(5, [{"art": "X", "av": 0.7}, {"art": "Y", "av": 3.9}])] == [("Y", 3)]


@sql
def test_saving_a_split_with_decimals_is_refused(eng, monkeypatch):
    sid = _session(eng)
    rid = _q(eng, f"SELECT MIN(id) FROM {T['REF']} WHERE session_id=:s", s=sid)[0][0]
    monkeypatch.setattr(A, "_member_articles", lambda c, refs: {"R1": [{"article": "A1", "sz": None, "clr": None, "pack": 1},
                                                                       {"article": "A2", "sz": None, "clr": None, "pack": 1}]})
    with pytest.raises(ValueError, match="whole numbers: A1 = 6.5"):
        A.save_articles(sid, rid, [{"article_number": "A1", "qty": 6.5}, {"article_number": "A2", "qty": 3.5}], "maker")
    assert A.save_articles(sid, rid, [{"article_number": "A1", "qty": 7}, {"article_number": "A2", "qty": 3}], "maker")["total"] == 10


@sql
def test_migration_046_makes_pending_whole_and_keeps_the_total(eng, monkeypatch):
    import importlib.util
    import pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "046_facons_whole_qty.py"
    spec = importlib.util.spec_from_file_location("m046", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "PEND", T["CENTRAL"])
    monkeypatch.setattr(m, "ART", T["ART"])
    monkeypatch.setattr(A, "_active_msa_slocs", lambda c, s: ["S1"])
    monkeypatch.setattr(A, "_article_stock", lambda c, arts, s, sl: {("DH24", "B31"): 250.6, ("DH24", "B10"): 95000.0})
    sid = _session(eng, lines=(("U138", "R33", 370, (("B31", 250.6), ("B10", 119.4))),))
    code = f"FACONS-{sid}"
    _q(eng, f"INSERT INTO {T['CENTRAL']} (SESSION_ID, ALLOC_TYPE, SOURCE, ALLOC_MODE, ST_CD, RDC, SRC_RDC, GEN_ART_NUMBER, ARTICLE_NUMBER, "
            f"ALLOC_QTY) VALUES (:c,'CONS','FACONS','FACONS','U138','DH24','DH24','R33','B31',250.6),"
            f"(:c,'CONS','FACONS','FACONS','U138','DH24','DH24','R33','B10',119.4),"
            f"(:c,'CONS','FACONS','FACONS','U139','DH24','DH24','R33','B10',10.5),"      # actioned: left alone
            f"(:c,'CONS','FACONS','FACONS','U139','DH24','DH24','R33','B31',9.5)", c=code)
    _q(eng, f"UPDATE {T['CENTRAL']} SET BDC_QTY = 10.5 WHERE ST_CD='U139' AND ARTICLE_NUMBER='B10'")
    with eng.begin() as c:
        m.apply(c)
    got = {(r[0], r[1]): r[2] for r in _q(eng, f"SELECT ST_CD, ARTICLE_NUMBER, ALLOC_QTY FROM {T['CENTRAL']}")}
    assert got == {("U138", "B31"): 250.0, ("U138", "B10"): 120.0, ("U139", "B10"): 10.5, ("U139", "B31"): 9.5}
    art = {r[0]: r[1] for r in _q(eng, f"SELECT article_number, qty FROM {T['ART']} WHERE session_id=:s", s=sid)}
    assert art == {"B31": 250.0, "B10": 120.0}
