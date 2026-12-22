"""
Close open BDC (Open BDC Report, 2026-11-27) on a REAL SQL Server — app.services.bdc_close_service:

  - a close turns the picked OPEN lines CANCELLED (CLOSED_PARTIAL when a DO came short), stamps
    CLOSED_AT / CLOSED_BY / CLOSE_NOTE / CLOSE_OP_ID and logs one BDC_CLOSE operation;
  - the pending is not touched, and the next Generate BDC sends it again (new BDC NO);
  - picks: BDC NOs, ticked lines, filters, the data scope; nothing picked → refused; remarks needed;
  - never while a Generate BDC holds its lock;
  - revert reopens the lines — refused while a newer BDC holds them; a BDC revert is refused while
    its lines are closed.

Opt-in like tests/test_bdc_generate_sqlserver.py (ARS_TEST_MSSQL); same ## tables.
"""
from __future__ import annotations

import json

import pytest

from app.services import bdc_close_service as C
from app.services import bdc_generate_service as B
from app.services import pend_alc_service as pas
from tests.test_bdc_generate_sqlserver import DSN, SUNDAY, _q, eng  # noqa: F401  (fixture)

pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


def _ops_cols(keep):
    from sqlalchemy import text
    from tests.test_bdc_generate_sqlserver import _rewrite_sql
    for col, typ in (("REVERTED_BY", "NVARCHAR(100)"), ("REVERT_NOTE", "NVARCHAR(500)")):
        keep.execute(text(_rewrite_sql(
            f"IF COL_LENGTH('dbo.ARS_PEND_ALC_OPERATIONS', '{col}') IS NULL "
            f"ALTER TABLE ARS_PEND_ALC_OPERATIONS ADD {col} {typ} NULL")))


def _hist(keep):
    return {(r[1], r[2], r[3]): {"id": int(r[0]), "status": r[4], "no": r[5]} for r in _q(keep,
            "SELECT ID, SRC_RDC, ST_CD, ARTICLE_NUMBER, STATUS, ALLOCATION_NUMBER FROM ARS_BDC_HISTORY "
            "WHERE STATUS = 'OPEN' OR ID IN (SELECT MAX(ID) FROM ARS_BDC_HISTORY GROUP BY SRC_RDC, ST_CD, ARTICLE_NUMBER)")}


def _check(e, scope_sql="", **kw):
    with e.connect() as c:
        return C.check(c, C.spec_of(**kw), scope_sql)


def test_close_whole_bdc_frees_the_lines_for_the_next_bdc(eng):
    e, keep = eng
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"], username="t")
    dh, dw = res["bdc_nos"]["DH24"], res["bdc_nos"]["DW01"]
    # DH24: V001 art1 (7) · DW01: V001 art2 (4), V004 art4 (2)
    chk = _check(e, allocation_numbers=[dh])
    assert chk["dry_run"] and chk["lines"] == 1 and chk["units"] == 7 and chk["stores"] == 1
    assert [b["allocation_number"] for b in chk["by_bdc"]] == [dh]
    # the key's FRESH pending (5 + 2) and its GRT pending (7, BIN2BIN) both go free — the lock is per key
    assert chk["keys_with_pending"] == 1 and chk["pending_rows"] == 3 and chk["pending_units"] == 14
    assert chk["pending_fresh_units"] == 7 and chk["pending_grt_units"] == 7
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY WHERE STATUS = 'OPEN'")[0][0] == 3   # dry run wrote nothing

    with pytest.raises(C.CloseError, match="Remarks"):
        C.close(e, C.spec_of(allocation_numbers=[dh]), "  ", "t")
    out = C.close(e, C.spec_of(allocation_numbers=[dh]), "SAP gave no DO for this BDC", "boss")
    assert out["closed_lines"] == 1 and out["cancelled_lines"] == 1 and out["units"] == 7
    h = _q(keep, "SELECT STATUS, CLOSED_BY, CLOSE_NOTE, CLOSE_OP_ID, CLOSED_AT FROM ARS_BDC_HISTORY "
                 "WHERE ALLOCATION_NUMBER = :n", n=dh)
    assert h[0][0] == "CANCELLED" and h[0][1] == "boss" and h[0][2] == "SAP gave no DO for this BDC"
    assert int(h[0][3]) == out["op_id"] and h[0][4] is not None
    op = _q(keep, "SELECT OP_TYPE, OP_KEY, ROWS_AFFECTED, QTY_TOTAL, PAYLOAD FROM ARS_PEND_ALC_OPERATIONS "
                  "WHERE OP_ID = :i", i=out["op_id"])[0]
    assert op[0] == "BDC_CLOSE" and op[1] == dh and op[2] == 1 and op[3] == 7
    assert json.loads(op[4])["closed"] == [[h_id, "CANCELLED"] for h_id in
                                            [r[0] for r in _q(keep, "SELECT ID FROM ARS_BDC_HISTORY WHERE ALLOCATION_NUMBER = :n", n=dh)]]
    # the pending is as it was
    assert _q(keep, "SELECT SUM(PEND_QTY), SUM(BDC_QTY), MAX(CAST(IS_CLOSED AS INT)) FROM ARS_PEND_ALC "
                    "WHERE ST_CD = 'V001' AND ARTICLE_NUMBER = '0001110001' AND ISNULL(ALLOC_TYPE,'') <> 'GRT'")[0] == (7.0, 7.0, 0)

    # the next BDC sends the closed line again (new BDC NO); DW01 lines are still open → not sent
    with e.connect() as c:
        pv = B.preview(c, "FRESH", ["V001", "V004"])["totals"]
    assert pv["lines"] == 1 and pv["units"] == 7 and pv["open_bdc_units"] == 6
    res2 = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"], username="t")
    assert res2["row_count"] == 1 and list(res2["bdc_nos"]) == ["DH24"] and res2["bdc_nos"]["DH24"] != dh
    # closing it again: nothing to close
    with pytest.raises(C.CloseError, match="Nothing to close"):
        C.close(e, C.spec_of(allocation_numbers=[dh]), "again", "t")


def test_close_by_lines_filters_scope_and_part_do(eng):
    e, keep = eng
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"], username="t")
    dw = res["bdc_nos"]["DW01"]
    hist = _hist(keep)
    v4 = hist[("DW01", "V004", "0001110004")]["id"]

    with pytest.raises(C.CloseError, match="Pick what to close"):
        _check(e)
    assert _check(e, ids=[v4])["lines"] == 1
    # filters alone pick: DW01 lines of V001
    chk = _check(e, src_rdc=["dw01"], st_cd=["v001"])
    assert chk["lines"] == 1 and chk["units"] == 4
    # BDC NO + data scope (only V004 visible) → only V004's line
    chk = _check(e, " AND h.ST_CD IN ('V004')", allocation_numbers=[dw])
    assert chk["lines"] == 1 and chk["units"] == 2
    # made today → none is open ≥ 1 day
    assert _check(e, allocation_numbers=[dw], min_days_open=1)["lines"] == 0
    with pytest.raises(C.CloseError):
        C.spec_of(date_from="2026-11-30", date_to="2026-11-01")

    # a line with a short DO closes CLOSED_PARTIAL; the ticked line + BDC NO picks are joined
    keep.execute(__import__("sqlalchemy").text(
        "UPDATE ##tb_bh SET DO_RECEIVED = 1 WHERE ID = :i"), {"i": hist[("DW01", "V001", "0001110002")]["id"]})
    out = C.close(e, C.spec_of(allocation_numbers=[dw], ids=[v4]), "short DO, rest not coming", "t")
    assert out["closed_lines"] == 2 and out["closed_partial_lines"] == 1 and out["cancelled_lines"] == 1
    assert out["units"] == 3 + 2
    st = {r[0]: r[1] for r in _q(keep, "SELECT ST_CD, STATUS FROM ARS_BDC_HISTORY WHERE ALLOCATION_NUMBER = :n", n=dw)}
    assert st == {"V001": "CLOSED_PARTIAL", "V004": "CANCELLED"}


def test_close_waits_for_a_generate_run(eng):
    from sqlalchemy import text
    e, keep = eng
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001"], username="t")
    holder = e.connect()
    holder.execute(text("EXEC sp_getapplock @Resource = :r, @LockMode = 'Exclusive', @LockOwner = 'Session'"),
                   {"r": B.LOCK_RESOURCE})
    holder.commit()
    try:
        assert _check(e, allocation_numbers=[res["bdc_nos"]["DH24"]])["lines"] == 1   # the check still works
        with pytest.raises(B.BdcBusy):
            C.close(e, C.spec_of(allocation_numbers=[res["bdc_nos"]["DH24"]]), "no DO", "t")
    finally:
        holder.execute(text("EXEC sp_releaseapplock @Resource = :r, @LockOwner = 'Session'"), {"r": B.LOCK_RESOURCE})
        holder.commit()
        holder.close()
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY WHERE STATUS = 'OPEN'")[0][0] == 2


def test_revert_close_and_the_guards(eng):
    e, keep = eng
    _ops_cols(keep)
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001"], username="t")
    dh = res["bdc_nos"]["DH24"]
    bdc_op = int(_q(keep, "SELECT OP_ID FROM ARS_PEND_ALC_OPERATIONS WHERE OP_KEY = :k", k=dh)[0][0])
    out = C.close(e, C.spec_of(allocation_numbers=[dh]), "no DO from SAP", "t")
    close_op = out["op_id"]

    with e.connect() as c:
        pv = pas.preview_revert(c, bdc_op)
    assert not pv["can_revert"] and "closed on the Open BDC Report" in " ".join(pv["blockers"])

    # sent again in a newer BDC → the close cannot be undone until that BDC is reverted
    res2 = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001"], username="t")
    new_no = res2["bdc_nos"]["DH24"]
    with e.connect() as c:
        pv = pas.preview_revert(c, close_op)
    assert not pv["can_revert"] and new_no in " ".join(pv["blockers"])

    new_op = int(_q(keep, "SELECT OP_ID FROM ARS_PEND_ALC_OPERATIONS WHERE OP_KEY = :k", k=new_no)[0][0])
    with e.connect() as c:
        assert pas.revert_operation(c, new_op, reverted_by="t")["success"]
    with e.connect() as c:
        r = pas.revert_operation(c, close_op, reverted_by="t", note="SAP made the DO after all")
    assert r["success"] and r["bdc_lines_reopened"] == 1
    h = _q(keep, "SELECT STATUS, CLOSED_BY, CLOSE_NOTE, CLOSE_OP_ID FROM ARS_BDC_HISTORY WHERE ALLOCATION_NUMBER = :n", n=dh)
    assert h == [("OPEN", None, None, None)]
    # the original BDC can be reverted again now
    with e.connect() as c:
        assert pas.preview_revert(c, bdc_op)["can_revert"]
    # undoing the same close twice is refused
    with e.connect() as c:
        assert not pas.revert_operation(c, close_op, reverted_by="t")["success"]
