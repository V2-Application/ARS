"""
FA & CONS MBQ: an upload / an approved request is written in ONE set-based pass (2026-11-30, user: approving 1,868
rows took ~100 s — save_mbq per row). write_rows must give what save_mbq row by row gave: the upsert, a blank remark
keeping the old one, CREATE / REACTIVATE / UPDATE events and none for an unchanged row, the row active again; a bad
row is left out and listed; a key given twice keeps the last. SQL opt-in (ARS_TEST_MSSQL — scratch/dev SQL Server,
never prod); every table is a ## copy.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse

import pytest

from app.services import facons_mbq_service as M

DSN = os.getenv("ARS_TEST_MSSQL")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
T = {"MBQ": "##mb_mbq", "HIST": "##mb_hist", "SESS": "##mb_sess", "MASTER": "##mb_master", "REQ": "##mb_req",
     "MPROD": "##mb_prod"}
ATTRS = {"div": "CO", "sub_div": "CO_RET PACK", "maj_cat": "CO_CARRY_BAG-PAPER", "sz": "A", "desc": "PAPER BAG"}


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
    for k, v in T.items():
        monkeypatch.setattr(M, k, v)
    monkeypatch.setattr(M, "data_engine", e)
    monkeypatch.setattr(M, "_ENSURED", False)
    monkeypatch.setattr(M, "_attach_persisted_stock", lambda conn, out: None)      # no stock tables here
    keep.execute(text(f"CREATE TABLE {T['MASTER']} (ST_CD NVARCHAR(20), ST_NM NVARCHAR(60), RDC NVARCHAR(10), HUB NVARCHAR(10), "
                      f"OP_DT DATETIME, ST_STATUS NVARCHAR(10))"))
    keep.execute(text(f"INSERT INTO {T['MASTER']} VALUES ('HA10','STORE','DH24','H1','2020-01-01','OLD')"))
    keep.execute(text(f"CREATE TABLE {T['MPROD']} (REF_ART NVARCHAR(30), GEN_ART_NUMBER NVARCHAR(30), DIV NVARCHAR(10), "
                      f"SUB_DIV NVARCHAR(50), MAJ_CAT NVARCHAR(50), SZ NVARCHAR(10), GEN_ART_DESC NVARCHAR(100))"))
    keep.execute(text(f"INSERT INTO {T['MPROD']} VALUES ('R1','5000000001','CO','CO_RET PACK','CO_BAGS','A','PAPER BAG')"))
    M.ensure_tables()
    yield e
    drop()
    keep.close()


def _q(e, s, **p):
    from sqlalchemy import text
    with e.connect() as c:
        return c.execute(text(s), p).fetchall()


def _seed():
    """HA10/R_UPD 100 'old note' (active), HA10/R_SAME 50 'keep' (active), HA10/R_OFF 80 → inactive."""
    for ra, q, rk in (("R_UPD", 100, "old note"), ("R_SAME", 50, "keep"), ("R_OFF", 80, "was on")):
        M.save_mbq("CONS", "HA10", ra, q, remarks=rk, attrs=ATTRS, user="seed")
    rid = next(r["id"] for r in M.list_mbq() if r["ref_art"] == "R_OFF")
    M.inactivate_mbq(rid, user="seed", reason="stopped for now")


def test_bulk_write_matches_save_mbq(eng):
    _seed()
    rows = [
        {"stream": "CONS", "st_cd": "ha10", "ref_art": "R_NEW", "mbq_q": 30, "remarks": "new ref", "attrs": ATTRS},
        {"stream": "CONS", "st_cd": "HA10", "ref_art": "R_UPD", "mbq_q": 120, "remarks": None, "attrs": ATTRS},
        {"stream": "CONS", "st_cd": "HA10", "ref_art": "R_SAME", "mbq_q": 50, "remarks": "", "attrs": ATTRS},
        {"stream": "CONS", "st_cd": "HA10", "ref_art": "R_OFF", "mbq_q": 60, "remarks": "back on", "attrs": ATTRS},
        {"stream": "CONS", "st_cd": "HA1", "ref_art": "R_BAD", "mbq_q": 5, "remarks": "x", "attrs": ATTRS},       # 3 chars
        {"stream": "CONS", "st_cd": "HA10", "ref_art": "R_DUP", "mbq_q": 7, "remarks": "first", "attrs": ATTRS},
        {"stream": "CONS", "st_cd": "HA10", "ref_art": "R_DUP", "mbq_q": 9, "remarks": "last", "attrs": ATTRS},  # last wins
    ]
    res = M.write_rows(rows, reason="Q4 refresh", source="upload", user="planner", session_id=7)
    assert (res["written"], res["created"], res["updated"], res["unchanged"]) == (5, 2, 2, 1)
    assert len(res["errors"]) == 1 and "exactly 4 characters" in res["errors"][0]
    got = {r[0]: r[1:] for r in _q(eng, f"SELECT ref_art, mbq_q, remarks, CAST(is_active AS INT), updated_by, reason, div "
                                         f"FROM {T['MBQ']}")}
    assert got["R_NEW"] == (30.0, "new ref", 1, "planner", "Q4 refresh", "CO")
    assert got["R_UPD"][:3] == (120.0, "old note", 1)            # blank remark keeps the old one
    assert got["R_SAME"][:3] == (50.0, "keep", 1)
    assert got["R_OFF"][:3] == (60.0, "back on", 1)              # inactive → active again
    assert got["R_DUP"][:2] == (9.0, "last")
    assert "R_BAD" not in got
    ev = {r[0]: r[1:] for r in _q(eng, f"SELECT ref_art, action, old_mbq, new_mbq, old_remarks, new_remarks, changed_by, "
                                        f"session_id FROM {T['HIST']} WHERE session_id = 7")}
    assert set(ev) == {"R_NEW", "R_UPD", "R_OFF", "R_DUP"}       # R_SAME unchanged → no event
    assert ev["R_NEW"][:3] == ("CREATE", None, 30.0)
    assert ev["R_UPD"] == ("UPDATE", 100.0, 120.0, "old note", "old note", "planner", 7)
    assert ev["R_OFF"][:3] == ("REACTIVATE", 0.0, 60.0)
    # a remark-only change is an UPDATE event too (as save_mbq)
    res = M.write_rows([{"stream": "CONS", "st_cd": "HA10", "ref_art": "R_SAME", "mbq_q": 50, "remarks": "new note"}],
                       reason="note", user="planner", session_id=8)
    assert (res["updated"], res["unchanged"]) == (1, 0)
    assert _q(eng, f"SELECT action, old_remarks, new_remarks FROM {T['HIST']} WHERE session_id = 8") == \
        [("UPDATE", "keep", "new note")]


def test_bulk_write_is_fast_for_two_thousand_rows(eng):
    rows = [{"stream": "CONS", "st_cd": f"H{i % 500:03d}", "ref_art": f"R{i // 500}", "mbq_q": i, "remarks": "load",
             "attrs": ATTRS} for i in range(2000)]
    t0 = time.perf_counter()
    res = M.write_rows(rows, reason="big load", user="planner", session_id=9)
    took = time.perf_counter() - t0
    assert res["written"] == 2000 and res["created"] == 2000 and not res["errors"]
    assert _q(eng, f"SELECT COUNT(*) FROM {T['HIST']} WHERE session_id = 9")[0][0] == 2000
    assert took < 15, f"2,000 rows took {took:.1f} s"


def test_approving_a_request_writes_it_in_one_pass(eng):
    from sqlalchemy import text
    _seed()
    rows = [{"stream": "CONS", "st_cd": "HA10", "ref_art": "R1", "mbq_q": 40, "remarks": "planned", "source_type": "LOCAL"},
            {"stream": "CONS", "st_cd": "HA10", "ref_art": "R_UPD", "mbq_q": 90, "remarks": "cut", "source_type": None}]
    with eng.begin() as c:
        M._ensure_req(c)
        rid = c.execute(text(f"INSERT INTO {T['REQ']} (filename, reason, counts, rows_json, created_by) OUTPUT INSERTED.id "
                             f"VALUES ('mbq.xlsx', 'new stores', :c, :r, 'maker')"),
                        {"c": json.dumps({"created": 1, "updated": 1}), "r": json.dumps(rows)}).scalar()
    with pytest.raises(ValueError, match="someone else"):
        M.decide_request(rid, "APPROVE", None, "maker")
    out = M.decide_request(rid, "APPROVE", "ok", "checker")
    assert out["status"] == "APPROVED" and out["rows"] == 2 and not out["errors"]
    got = {r[0]: r[1:] for r in _q(eng, f"SELECT ref_art, mbq_q, source_type, maj_cat, updated_by FROM {T['MBQ']}")}
    assert got["R1"] == (40.0, "LOCAL", "CO_BAGS", "maker")      # attrs from the product master, written as the uploader
    assert got["R_UPD"][0] == 90.0
    ev = _q(eng, f"SELECT ref_art, action, reason FROM {T['HIST']} WHERE session_id = :sid ORDER BY ref_art", sid=out["session_id"])
    assert {r[0]: r[1] for r in ev} == {"R1": "CREATE", "R_UPD": "UPDATE"}
    assert {r[2] for r in ev} == {"new stores (approved by checker)"}


def test_approver_may_approve_own_request_and_admins_hear_of_direct_uploads(eng, monkeypatch):
    """User 2026-12-01 "Approver's own: direct": whoever has Approve uploads may decide their own waiting request
    (allow_own, passed by the page for every approver); an approver's own upload is written at once and every Admin /
    Super Admin gets a bell notice + a mail (approval rule 4)."""
    import threading
    from sqlalchemy import text
    rows = [{"stream": "CONS", "st_cd": "HA10", "ref_art": "R1", "mbq_q": 0, "remarks": "meb remove", "source_type": None}]
    with eng.begin() as c:
        M._ensure_req(c)
        rid = c.execute(text(f"INSERT INTO {T['REQ']} (filename, reason, counts, rows_json, created_by) OUTPUT INSERTED.id "
                             f"VALUES ('mbq.xlsx', 'meb remove', :c, :r, 'sachin')"),
                        {"c": json.dumps({"updated": 1}), "r": json.dumps(rows)}).scalar()
    with pytest.raises(ValueError, match="someone else"):
        M.decide_request(rid, "APPROVE", None, "sachin")                       # the service default stays maker ≠ checker
    out = M.decide_request(rid, "APPROVE", None, "sachin", allow_own=True)
    assert out["status"] == "APPROVED" and out["rows"] == 1
    # an approver's direct upload session → a bell notice for admins (an admin's own upload is not one)
    sid = M.create_session(source="upload", filename="mbq.xlsx", reason=f"q3 refresh (no approval needed — sachin {M.DIRECT_MARK})",
                           counts={"created": 2, "updated": 5}, user="sachin")
    M.create_session(source="upload", filename="mbq.xlsx", reason="x (no approval needed — uploaded by admin boss)", user="boss")
    bell = M.direct_upload_bell_items()
    assert [b["ID"] for b in bell] == [f"facons-mbq-direct-{sid}"]
    assert "sachin" in bell[0]["TITLE"] and bell[0]["MESSAGE"].startswith("2 new, 5 changed") and bell[0]["LINK"] == "/fa-cons/mbq-master"
    # the mail to every admin (thread run inline here)
    sent = []

    class Inline:
        def __init__(self, target=None, daemon=None):
            self.t = target

        def start(self):
            self.t()
    monkeypatch.setattr(threading, "Thread", Inline)
    monkeypatch.setattr(M, "_admin_emails", lambda: ["admin1@x.in", "admin2@x.in"])
    from app.services import get_data_notify as gdn
    monkeypatch.setattr(gdn, "deliver", lambda to, subj, body, html: sent.append((to, subj, body)) or ("SENT", None))
    M.notify_admins_direct(sid, "sachin", {"created": 2, "updated": 5}, "q3 refresh", "mbq.xlsx")
    assert sent and sent[0][0] == ["admin1@x.in", "admin2@x.in"] and "sachin" in sent[0][1] and "2 new and 5 changed" in sent[0][2]
