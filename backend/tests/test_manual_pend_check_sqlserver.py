"""
Manual Entry stock + MAJ_CAT need check (2026-11-19) on a REAL SQL Server:
the reads (product master with a numeric ARTICLE_NUMBER, store master, typed
MSA FNL_Q, ARS_GRID_MJ MBQ / STK_TTL, the Listing growth % in AppSettings),
the app lock, and /manual-upload refusing a chunk that fails while writing the
master MAJ_CAT for one that passes.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_manual_pend_check_sqlserver.py -v

Everything lives in global temp tables (##...) that go with the test.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import manual_pend_check as mpc

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

T = {"GRID_MJ": "##mpc_grid_mj", "MSA_TOTAL": "##mpc_msa_total", "ST_MASTER": "##mpc_st_master",
     "PROD_VIEW": "##mpc_prod", "SETTINGS_TABLE": "##mpc_settings"}
LEASE = "##mpc_lease"


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in T.values():
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"CREATE TABLE {T['PROD_VIEW']} (ARTICLE_NUMBER BIGINT, MAJ_CAT NVARCHAR(50), "
                      f"GEN_ART_NUMBER BIGINT, CLR NVARCHAR(20))"))
    keep.execute(text(f"""INSERT INTO {T['PROD_VIEW']} VALUES
        (1110112278002, ' M_JEANS ', 1110112278, 'BLU'), (1110112278003, 'M_JEANS', 1110112278, 'RED'),
        (2220000000001, 'L_TOPS', 2220000000, 'BLK')"""))
    keep.execute(text(f"CREATE TABLE {T['ST_MASTER']} (ST_CD NVARCHAR(20), RDC NVARCHAR(20))"))
    keep.execute(text(f"INSERT INTO {T['ST_MASTER']} VALUES ('V001','DH24'), ('V002','DH24')"))
    keep.execute(text(f"""CREATE TABLE {T['MSA_TOTAL']} (RDC NVARCHAR(20), ARTICLE_NUMBER NVARCHAR(30),
        ALLOC_TYPE NVARCHAR(10), STK_QTY FLOAT, PEND_QTY FLOAT, HOLD_QTY FLOAT, FNL_Q FLOAT)"""))
    keep.execute(text(f"""INSERT INTO {T['MSA_TOTAL']} VALUES
        ('DH24','1110112278002','FRESH', 30, 15, 5, 10),
        ('DH24','1110112278002','GRT',    4,  0, 0,  4),
        ('DH24','1110112278003', NULL,   50,  0, 0, 50),
        ('DW01','1110112278002','FRESH', 99,  0, 0, 99)"""))
    keep.execute(text(f"""CREATE TABLE {T['GRID_MJ']} (WERKS NVARCHAR(20), MAJ_CAT NVARCHAR(50),
        MBQ FLOAT, STK_TTL FLOAT, PEND_ALC FLOAT)"""))
    keep.execute(text(f"""INSERT INTO {T['GRID_MJ']} VALUES
        ('V001','M_JEANS', 20, 12, 2), ('V002','M_JEANS', 20, 25, 0), ('V001','L_TOPS', 0, 0, 0)"""))
    keep.execute(text(f"CREATE TABLE {T['SETTINGS_TABLE']} (setting_key NVARCHAR(100), setting_value NVARCHAR(100))"))
    for k, v in T.items():
        monkeypatch.setattr(mpc, k, v)
    # the upload's one-at-a-time lease (2026-12-14) in a global temp table, never a table in tempdb
    from app.services import manual_upload_batches as mub
    monkeypatch.setattr(mub, "LEASE_TABLE", LEASE)
    keep.execute(text(f"IF OBJECT_ID('tempdb..{LEASE}') IS NOT NULL DROP TABLE {LEASE}"))
    yield e, keep
    for t in list(T.values()) + [LEASE]:
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _growth(keep, v):
    from sqlalchemy import text
    keep.execute(text(f"DELETE FROM {T['SETTINGS_TABLE']}"))
    if v is not None:
        keep.execute(text(f"INSERT INTO {T['SETTINGS_TABLE']} VALUES ('listing.mj_req_growth_pct', :v)"), {"v": v})


def _row(qty, art="1110112278002", st="V001", src="DH24", **kw):
    return {"src_rdc": src, "st_cd": st, "article_number": art, "alloc_qty": str(qty), **kw}


def test_reads_masters_typed_msa_grid_and_growth(eng):
    e, keep = eng
    _growth(keep, "150.0")
    with e.connect() as conn:
        res = mpc.check_manual_rows(conn, [_row(9), _row(5, alloc_type="GRT"),
                                           _row(1, art="1110112278003", st="V002"),
                                           _row(1, st="V999"), _row(1, art="999")])
    ln = res["lines"]
    assert res["growth_pct"] == 150 and res["msa_typed"] is True
    # 20 × 150 % = 30 − 12 = 18 need; FRESH free 10
    assert ln[0]["status"] == "OK" and ln[0]["maj_cat"] == "M_JEANS" and ln[0]["gen_art_number"] == "1110112278"
    assert (ln[0]["stock_before"], ln[0]["need"], ln[0]["mbq_grown"]) == (10, 18, 30)
    # GRT row (free 4, asked 5): stock not checked since 2026-11-23 — need left 18 − 9 = 9 → OK
    assert ln[1]["status"] == "OK" and ln[1]["stock_free"] == 4 and ln[1]["stock_after"] is None
    assert ln[1]["need_before"] == 9 and ln[1]["stock_checked"] is False
    assert ln[2]["status"] == "OK" and ln[2]["need"] == 5                          # V002: 30 − 25; untyped MSA row = FRESH
    assert ln[3]["errors"] == ["STORE_UNKNOWN"]
    assert ln[4]["errors"] == ["ART_UNKNOWN", "NO_STOCK"]


def test_growth_default_and_untyped_msa_row(eng):
    e, keep = eng
    _growth(keep, None)
    with e.connect() as conn:
        res = mpc.check_manual_rows(conn, [_row(8), _row(1, art="1110112278003")])   # 2nd M_JEANS article
        g = mpc.growth_pct(conn)
    assert g[0] == 100.0 and "never saved" in g[1]
    assert [x["status"] for x in res["lines"]] == ["OK", "ERROR"]                 # need 8, then 0 left
    assert res["lines"][1]["errors"] == ["NEED_SHORT"]


def test_grid_and_msa_not_ready(eng):
    e, keep = eng
    from sqlalchemy import text
    _growth(keep, "100")
    keep.execute(text(f"DELETE FROM {T['GRID_MJ']}"))
    with e.connect() as conn:
        assert mpc.check_manual_rows(conn, [_row(1)])["lines"][0]["errors"] == ["GRID_NOT_READY"]
    keep.execute(text(f"DROP TABLE {T['MSA_TOTAL']}"))
    with e.connect() as conn:
        assert "MSA_NOT_READY" in mpc.check_manual_rows(conn, [_row(1)])["lines"][0]["errors"]


def test_lock_is_exclusive_and_released(eng):
    e, _ = eng
    with e.connect() as a, e.connect() as b:
        assert mpc.take_lock(a) is True
        assert mpc.take_lock(b, timeout_ms=200) is False
        mpc.release_lock(a)
        assert mpc.take_lock(b, timeout_ms=200) is True
        mpc.release_lock(b)


def test_upload_refuses_failing_chunk_and_writes_master_maj_cat(eng, monkeypatch):
    from fastapi import HTTPException
    from app.api.v1.endpoints import pend_alc as ep
    from app.services import pend_alc_service as pas
    e, keep = eng
    _growth(keep, "100")
    written, logged = [], []
    monkeypatch.setattr(ep, "_engine", lambda: e)
    monkeypatch.setattr(ep, "write_manual_pend_alc",
                        lambda conn, rows, session_id=None, on_saved=None: written.append(rows) or
                        {"inserted": len(rows), "session_id": session_id or "S", "inserted_ids": [1],
                         "msa_adjusted": {}})
    monkeypatch.setattr(pas, "log_operation_upsert", lambda conn, **kw: logged.append(kw) or 1)
    user = type("U", (), {"username": "t"})()

    bad = ep.ManualUploadRequest(rows=[ep.ManualRow(src_rdc="DH24", st_cd="V001",
                                                    article_number="1110112278002", alloc_qty=9, row=4)],
                                 session_id="MANUAL-T")
    with pytest.raises(HTTPException) as ex:
        ep.pend_alc_manual_upload(bad, current_user=user)
    assert ex.value.status_code == 409 and ex.value.detail["error_rows"] == 1
    assert ex.value.detail["lines"][0]["row"] == 4 and ex.value.detail["lines"][0]["errors"] == ["NEED_SHORT"]
    assert written == [] and logged == []

    good = ep.ManualUploadRequest(rows=[ep.ManualRow(src_rdc="DH24", st_cd="V001", article_number="1110112278002",
                                                     alloc_qty=5, maj_cat="WRONG")],
                                  session_id="MANUAL-T", default_alloc_type="FRESH")
    out = ep.pend_alc_manual_upload(good, current_user=user)
    assert out["inserted_rows"] == 1
    assert written[0][0]["maj_cat"] == "M_JEANS" and written[0][0]["gen_art_number"] == "1110112278"
    assert written[0][0]["alloc_type"] == "FRESH" and logged[0]["op_type"] == "MANUAL"
    # the lock was released: another connection takes it at once
    with e.connect() as c:
        assert mpc.take_lock(c, timeout_ms=200) is True
        mpc.release_lock(c)


def test_check_endpoint_takes_loose_rows(eng, monkeypatch):
    from app.api.v1.endpoints import pend_alc as ep
    e, keep = eng
    _growth(keep, "100")
    monkeypatch.setattr(ep, "_engine", lambda: e)
    body = ep.ManualCheckRequest(rows=[ep.ManualCheckRow(row=2, src_rdc="DH24", st_cd="V001",
                                                         article_number=1110112278002, alloc_qty=3),
                                       ep.ManualCheckRow(row=3)],
                                 default_alloc_type="FRESH")
    out = ep.pend_alc_manual_check(body, current_user=None)
    assert out["success"] and out["ok_rows"] == 1 and out["error_rows"] == 1
    assert out["lines"][1]["row"] == 3 and "NO_SRC_RDC" in out["lines"][1]["errors"]


def test_suggested_qty_is_accepted_by_the_upload(eng, monkeypatch):
    # need 8 at 100 %: 9 is refused, the check suggests 8, and the upload takes 8 as it is
    from app.api.v1.endpoints import pend_alc as ep
    from app.services import pend_alc_service as pas
    e, keep = eng
    _growth(keep, "100")
    written = []
    monkeypatch.setattr(ep, "_engine", lambda: e)
    monkeypatch.setattr(ep, "write_manual_pend_alc",
                        lambda conn, rows, session_id=None, on_saved=None: written.append(rows) or
                        {"inserted": len(rows), "session_id": session_id or "S", "inserted_ids": [1],
                         "msa_adjusted": {}})
    monkeypatch.setattr(pas, "log_operation_upsert", lambda conn, **kw: 1)
    chk = ep.pend_alc_manual_check(ep.ManualCheckRequest(rows=[ep.ManualCheckRow(
        row=5, src_rdc="DH24", st_cd="V001", article_number="1110112278002", alloc_qty=9)]), current_user=None)
    assert chk["error_rows"] == 1 and chk["revise_rows"] == 1 and chk["suggested"] == [[5, 8]]
    assert chk["lines"][0]["result"] == "REVISE" and "capped by the MAJ_CAT need left" in chk["lines"][0]["suggest_text"]
    up = ep.ManualUploadRequest(rows=[ep.ManualRow(src_rdc="DH24", st_cd="V001", article_number="1110112278002",
                                                   alloc_qty=8, row=5)], session_id="MANUAL-T")
    out = ep.pend_alc_manual_upload(up, current_user=type("U", (), {"username": "t"})())
    assert out["inserted_rows"] == 1 and written[0][0]["alloc_qty"] == 8


def test_approve_saves_stock_need_rows_as_they_are_for_admin_or_right_only(eng, monkeypatch):
    # 2026-11-20: an admin or the page action APPROVE saves rows refused only by the stock /
    # MAJ_CAT need check as they are; a data error still refuses the batch; anyone else gets 403
    from fastapi import HTTPException
    from app.api.v1.endpoints import pend_alc as ep
    from app.security.access_registry import code_for
    from app.services import pend_alc_service as pas
    e, keep = eng
    _growth(keep, "100")
    written, logged = [], []
    monkeypatch.setattr(ep, "_engine", lambda: e)
    monkeypatch.setattr(ep, "write_manual_pend_alc",
                        lambda conn, rows, session_id=None, on_saved=None: written.append(rows) or
                        {"inserted": len(rows), "session_id": session_id or "S", "inserted_ids": [1],
                         "msa_adjusted": {}})
    monkeypatch.setattr(pas, "log_operation_upsert", lambda conn, **kw: logged.append(kw) or 1)
    U = lambda name, roles=(), perms=(): type("U", (), {"username": name, "role_codes": list(roles),
                                                        "permissions": set(perms)})()
    planner = U("planner", ["PLANNER"])
    approver = U("appr", ["PLANNER"], [code_for("PAGE_PEND_MANUAL_ENTRY", "APPROVE")])
    admin = U("boss", ["ADMIN"])

    rows = [ep.ManualRow(src_rdc="DH24", st_cd="V001", article_number="1110112278002", alloc_qty=9, row=4),
            ep.ManualRow(src_rdc="DH24", st_cd="V001", article_number="2220000000001", alloc_qty=5, row=5,
                         remarks="own note")]                      # L_TOPS: no MSA row, MBQ 0 at V001
    body = lambda rs: ep.ManualUploadRequest(rows=rs, session_id="MANUAL-A", approve=True, default_alloc_type="FRESH")

    with pytest.raises(HTTPException) as ex:                       # no right → 403, nothing read or written
        ep.pend_alc_manual_upload(body(rows), current_user=planner)
    assert ex.value.status_code == 403 and written == []

    bad = rows + [ep.ManualRow(src_rdc="DH24", st_cd="V999", article_number="1110112278002", alloc_qty=1, row=6)]
    with pytest.raises(HTTPException) as ex:                       # a data error is never approved
        ep.pend_alc_manual_upload(body(bad), current_user=admin)
    assert ex.value.status_code == 409 and [x["row"] for x in ex.value.detail["lines"]] == [6]
    assert "data error" in ex.value.detail["detail"] and written == []

    # a duplicate row (2026-11-23) is a data error too: both copies come back, nothing written
    dup = rows + [ep.ManualRow(src_rdc="dh24", st_cd="V001", article_number="1110112278002", alloc_qty=2, row=7)]
    with pytest.raises(HTTPException) as ex:
        ep.pend_alc_manual_upload(body(dup), current_user=admin)
    assert [x["row"] for x in ex.value.detail["lines"]] == [4, 7] and written == []
    assert all(x["errors"][0] == "DUPLICATE" for x in ex.value.detail["lines"])

    out = ep.pend_alc_manual_upload(body(rows), current_user=approver)
    assert out["inserted_rows"] == 2 and out["approved_rows"] == 2
    assert [r["remarks"] for r in written[0]] == ["APPROVED BY appr (NEED SHORT)",
                                                  "APPROVED BY appr (NO STOCK, NO MBQ): own note"]
    assert written[0][0]["maj_cat"] == "M_JEANS" and "approved without correction by appr" in logged[0]["summary"]

    # the check tells the page who may approve and every row that can be
    chk = lambda u: ep.pend_alc_manual_check(ep.ManualCheckRequest(rows=[ep.ManualCheckRow(
        row=r.row, src_rdc=r.src_rdc, st_cd=r.st_cd, article_number=r.article_number, alloc_qty=r.alloc_qty,
        alloc_type=r.alloc_type) for r in bad]), current_user=u)
    a, p = chk(admin), chk(planner)
    assert a["may_approve"] is True and p["may_approve"] is False
    assert a["approve_row_numbers"] == [4, 5] and a["fix_rows"] == 1
