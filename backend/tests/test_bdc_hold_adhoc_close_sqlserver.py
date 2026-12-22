"""
BDC Hold › Gap report → Adhoc Close (2026-12-16, user: "in this add adhoc closing option, where can direct
implement or can download ready template with all information so that can upload into adhoc close")
on a REAL SQL Server:

  - only rows that are HELD NOW get a line; a row in an open BDC, one not held any more and one without a
    store are left out and counted;
  - one line per SRC RDC + store + article + session, QTY blank = all its pending; another session of the
    same key is not touched unless asked for;
  - the check (dry run) writes nothing; closing needs remarks, saved before 'BDC HOLD: <what> (<rule>)';
  - it is the same Adhoc Close: logged as ADHOC_CLOSE and revertable;
  - the file reads back through the Adhoc Close upload as it is, and with a QTY typed in it.

Opt-in like tests/test_bdc_generate_sqlserver.py (same fixture, ARS_TEST_MSSQL).
"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services import bdc_hold_service as H
from app.services import pend_alc_service as pas
from tests.test_bdc_generate_sqlserver import DSN, _q, _rewrite_sql, eng  # noqa: F401  (fixture)

pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

USER = SimpleNamespace(username="t")
A3, A4 = "0001110003", "0001110004"
K3 = ["DH24", "V004", A3, "S1"]           # HELD_MC, store × MAJ_CAT
K4 = ["DW01", "V004", A4, "S1"]           # L_TOPS = KIDS, division
FREE = ["DW01", "V001", "0001110002", "S1"]   # no rule holds it


@pytest.fixture
def X(eng, monkeypatch):
    import app.api.v1.endpoints.pend_alc as E
    from sqlalchemy import text
    e, keep = eng

    def run(sql, **p):
        keep.execute(text(_rewrite_sql(sql)), p)
    run("ALTER TABLE ARS_PEND_ALC ADD REMARKS NVARCHAR(500) NULL, LAST_DO_AT DATETIME NULL, SOURCE NVARCHAR(20) NULL")
    run("ALTER TABLE ARS_PEND_ALC_OPERATIONS ADD REVERTED_BY NVARCHAR(100) NULL, REVERT_NOTE NVARCHAR(500) NULL")
    run("CREATE TABLE ARS_HOLD_ARTICLE_BDC (GEN_ART_NUMBER VARCHAR(255) NOT NULL, CLR VARCHAR(255) NOT NULL)")
    run("CREATE TABLE ARS_DIVISION_DELETE_BDC (STORE VARCHAR(255) NOT NULL, DIV VARCHAR(255) NULL)")
    run("CREATE TABLE ARS_MSA_GEN_ART (MAJ_CAT NVARCHAR(200), DIV NVARCHAR(50), GEN_ART_NUMBER NVARCHAR(40))")
    run("INSERT INTO ARS_MSA_GEN_ART VALUES ('M_JEANS','MENS','G1'), ('L_TOPS','KIDS','G2'), ('HELD_MC','HOME','G3')")
    run("INSERT INTO ARS_DIVISION_DELETE_BDC VALUES ('V004', 'KIDS')")
    # V004 art 3: a second row of session S1 (2 pcs) and one of another session (4 pcs)
    for sid, q in (("S1", 2), ("S2", 4)):
        run("""INSERT INTO ARS_PEND_ALC (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, ALLOC_TYPE, ALLOC_QTY)
               VALUES (:s, 'DH24', 'DH24', 'V004', :a, 'HELD_MC', 'FRESH', :q)""", s=sid, a=A3, q=q)
    monkeypatch.setattr(E, "_engine", lambda: e)
    monkeypatch.setattr(pas, "ensure_pend_alc_table", lambda c: None)
    monkeypatch.setattr(pas, "ensure_bdc_history_table", lambda c: None)
    monkeypatch.setattr(pas, "bootstrap_msa_pend_sync", lambda c: {})
    monkeypatch.setattr(pas, "bootstrap_grid_pend_sync", lambda c: {})
    return SimpleNamespace(E=E, e=e, keep=keep, run=run)


def _pend(X):
    return {(r[0], r[1], r[2], r[3], int(r[4])): (float(r[5]), int(r[6]), r[7] or "") for r in _q(X.keep,
            """SELECT SRC_RDC, ST_CD, ARTICLE_NUMBER, SESSION_ID, ID, PEND_QTY, CAST(IS_CLOSED AS INT), REMARKS
                 FROM ARS_PEND_ALC""")}


def _closed(X):
    return sorted((k[:4], v[0]) for k, v in _pend(X).items() if v[1])


def _close(X, keys, **kw):
    return X.E.pend_alc_bdc_hold_gap_adhoc_close(body=X.E.HoldGapCloseBody(keys=keys, **kw), current_user=USER)


def _file(X, keys):
    return X.E.pend_alc_bdc_hold_gap_adhoc_file(body=X.E.HoldGapRowsBody(keys=keys), current_user=USER)


def _open_bdc(X, src, st, art):
    X.run("""INSERT INTO ARS_BDC_HISTORY (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY)
             VALUES ('2627-DH24-007', :s, :s, :st, :a, 1)""", s=src, st=st, a=art)


def test_only_held_rows_get_a_line(X):
    with X.e.connect() as c:
        got = H.adhoc_lines(c, [K3, K4, FREE, K3])
        assert {tuple(ln[k] for k in ("src_rdc", "st_cd", "article_number", "session_id")): (ln["pend_qty"], ln["pend_rows"], ln["qty"])
                for ln in got["lines"]} == {tuple(K3): (9, 2, None), tuple(K4): (2, 1, None)}
        assert (got["asked"], got["rows"], got["units"], got["stores"]) == (3, 3, 11, 1)
        assert (got["left_gone"], got["left_in_bdc"], got["left_no_store"]) == (1, 0, 0)
        assert [(b["held_key"], b["rule"], b["rows"], b["units"], b["stores"]) for b in got["by_hold"]] == [
            ("HELD_MC", "store × MAJ_CAT", 2, 9, 1), ("KIDS", "division delete", 1, 2, 1)]
        why = {ln["article_number"]: ln["reason"] for ln in got["lines"]}
        assert why == {A3: "BDC HOLD: HELD_MC (store x MAJ_CAT)", A4: "BDC HOLD: KIDS (division delete)"}
        for bad in ([], None, [["DH24", "V004", A3]]):
            with pytest.raises(H.HoldError):
                H.adhoc_lines(c, bad)
    _open_bdc(X, "DH24", "V004", A3)
    with X.e.connect() as c:
        got = H.adhoc_lines(c, [K3, K4])
    assert [ln["article_number"] for ln in got["lines"]] == [A4] and got["left_in_bdc"] == 1


def test_a_row_without_a_store_is_left_out(X):
    X.run("INSERT INTO ARS_DIVISION_DELETE_BDC VALUES ('ALL', 'KIDS')")
    X.run("""INSERT INTO ARS_PEND_ALC (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, ALLOC_TYPE, ALLOC_QTY)
             VALUES ('S1', 'DW01', 'DW01', NULL, :a, 'L_TOPS', 'FRESH', 8)""", a=A4)
    before = _pend(X)
    out = _close(X, [["DW01", "", A4, "S1"]])
    assert out["lines_total"] == 0 and out["held"]["left_no_store"] == 1 and _pend(X) == before


def test_check_writes_nothing_and_close_needs_remarks(X):
    before = _pend(X)
    out = _close(X, [K3, K4, FREE])
    assert out["dry_run"] and out["pend_rows_closed"] == 3 and out["qty_cancelled"] == 11
    assert out["held"]["rows"] == 3 and "lines" not in out["held"]
    for kw in ({"dry_run": False}, {"dry_run": False, "reason": "  "}):
        with pytest.raises(HTTPException) as ei:
            _close(X, [K3], **kw)
        assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:                       # nothing of it is held
        _close(X, [FREE], dry_run=False, reason="x")
    assert ei.value.status_code == 400 and "not held any more" in ei.value.detail
    assert _pend(X) == before and not _q(X.keep, "SELECT OP_ID FROM ARS_PEND_ALC_OPERATIONS")


def test_close_then_revert(X):
    before = _pend(X)
    _open_bdc(X, "DW01", "V004", A4)                                 # sent since the page read it
    out = _close(X, [K3, K4, FREE], dry_run=False, reason="Season over")
    assert out["pend_rows_closed"] == 2 and out["qty_cancelled"] == 9 and out["held"]["left_in_bdc"] == 1
    assert _closed(X) == [(tuple(K3), 2), (tuple(K3), 7)]            # session S2 of the same key stays open
    assert {v[2] for v in _pend(X).values() if v[1]} == {"ADHOC: Season over - BDC HOLD: HELD_MC (store x MAJ_CAT)"}
    assert [r[0] for r in _q(X.keep, "SELECT STATUS FROM ARS_BDC_HISTORY")] == ["OPEN"]
    ops = _q(X.keep, "SELECT OP_ID, OP_TYPE, CREATED_BY, SUMMARY FROM ARS_PEND_ALC_OPERATIONS")
    assert len(ops) == 1 and ops[0][1] == "ADHOC_CLOSE" and ops[0][2] == "t" and "(BDC Hold gap report)" in ops[0][3]
    with X.e.connect() as c:
        assert K3[2] in {g["article_number"] for g in H.gap_lines(c)}   # S2's 4 pcs are still held
        res = pas.revert_operation(c, int(ops[0][0]), reverted_by="t")
    assert res["success"], res
    assert {k: v[:2] for k, v in _pend(X).items()} == {k: v[:2] for k, v in before.items()}


def test_file_goes_through_the_adhoc_close_upload(X):
    import pandas as pd
    _open_bdc(X, "DW01", "V004", A4)
    resp = _file(X, [K3, K4, ["DH24", "V004", A3, "S2"]])
    x = pd.read_excel(io.BytesIO(resp.body), sheet_name=None, dtype=str)
    assert list(x) == ["AdhocClose", "How to use"]
    up = x["AdhocClose"].fillna("")
    assert list(up.columns)[:6] == ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]
    assert {"PENDING", "MAJ_CAT", "GEN_ART", "CLR", "HELD_ON", "HELD_BY", "APPROVED_IST", "AGE_DAYS"} <= set(up.columns)
    assert up[["ARTICLE_NUMBER", "SESSION_ID", "QTY", "PENDING"]].values.tolist() == [[A3, "S1", "", "9"], [A3, "S2", "", "4"]]
    assert "1 in an open BDC" in x["How to use"]["NOTE"].iloc[-1]

    def upload(data, **kw):
        f = SimpleNamespace(filename="held.xlsx", file=io.BytesIO(data))
        return X.E.pend_alc_close_rows_file(file=f, current_user=USER, **kw)
    out = upload(resp.body, dry_run=True)
    assert out["pend_rows_closed"] == 3 and out["qty_cancelled"] == 13
    # a QTY typed for session S2: only those pieces go
    up.loc[up["SESSION_ID"] == "S2", "QTY"] = "1"
    buf = io.BytesIO()
    up.to_excel(buf, index=False)
    out = upload(buf.getvalue(), reason="Part only")
    assert out["qty_cancelled"] == 10 and out["pend_rows_closed"] == 2 and out["pend_rows_cut"] == 1
    with pytest.raises(HTTPException) as ei:                       # none left to put in a file
        _file(X, [K3])
    assert ei.value.status_code == 400
