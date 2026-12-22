"""
Pending vs MSA gap → Adhoc Close (2026-11-25, user: "pending vs msa should be only fresh type not
consider grt. also make a template/report for taking action means make adhoc close template either
option for click on upload in adhock close. make sure ask confirmation and remarks over the same")
on a REAL SQL Server:

  - the gap compares FRESH pending only (no type = FRESH); GRT pending is left out and never closed;
  - NO MSA: every pending row of the article closes (QTY blank); SHORT: only the gap goes, from the
    article's pending rows oldest first, so what is left is what MSA can cover;
  - the Adhoc Close file has the upload's own columns on its first sheet;
  - the check (dry run) writes nothing; closing needs remarks, which land on every row before the
    line's own reason; an open BDC line is cancelled only where nothing stays pending;
  - after the close the gap report no longer shows those articles.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod),
e.g. DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;
Trusted_Connection=yes;TrustServerCertificate=yes
"""
from __future__ import annotations

import io
import os
import urllib.parse
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PA = "##ars_gapc_pa"
BH = "##ars_gapc_bh"
MSA = "##ars_gapc_msa"

# (SESSION, SRC_RDC, ST_CD, ARTICLE, MAJ_CAT, ALLOC_TYPE, ALLOC_QTY, APPROVED_AT)
PEND = [
    ("S1", "DH24", "V001", "A1", "MC1", "FRESH", 10, "2026-11-01 10:00"),   # 1 A1 oldest
    ("S2", "DH24", "V002", "A1", "MC1", "FRESH", 6, "2026-11-03 10:00"),    # 2
    ("S3", "DH24", "V003", "A1", "MC1", "FRESH", 4, "2026-11-05 10:00"),    # 3 A1 newest
    ("S9", "DH24", "V001", "A1", "MC1", "GRT", 50, "2026-10-01 10:00"),     # 4 GRT: not in the gap
    ("S1", "DH24", "V001", "A2", "MC2", "FRESH", 5, "2026-11-02 10:00"),    # 5 A2 no MSA
    ("S2", "DH24", "V004", "A2", "MC2", "FRESH", 3, "2026-11-04 10:00"),    # 6 A2 no MSA
    ("S9", "DH24", "V001", "A3", "MC2", "GRT", 9, "2026-11-04 10:00"),      # 7 GRT only, no MSA
    ("S1", "DW01", "V001", "A4", "MC1", "FRESH", 7, "2026-11-02 10:00"),    # 8 covered by MSA
    ("S1", "DH24", "V005", "A5", "MC3", None, 2, "2026-11-02 10:00"),       # 9 no type = FRESH, no MSA
]
# (RDC, ARTICLE, STK, HOLD) — A1 free 12 for FRESH pending 20 → gap 8
MSA_ROWS = [("DH24", "A1", 15, 3), ("DW01", "A4", 100, 0)]


class _Scope:
    def sql(self, **k):
        return ""


@pytest.fixture
def E(monkeypatch):
    from sqlalchemy import create_engine, text
    import app.api.v1.endpoints.pend_alc as E
    from app.services import pend_alc_service as pas
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (PA, BH, MSA):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""
        CREATE TABLE {PA} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL,
            CLR NVARCHAR(20) NULL, ALLOC_TYPE NVARCHAR(10) NULL,
            ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
            PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL,
            LAST_BDC_AT DATETIME NULL, LAST_DO_AT DATETIME NULL,
            IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) NULL)"""))
    keep.execute(text(f"""
        CREATE TABLE {BH} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, ALLOCATION_NUMBER NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, BDC_QTY FLOAT NOT NULL DEFAULT 0,
            STATUS NVARCHAR(20) NOT NULL DEFAULT 'OPEN')"""))
    keep.execute(text(f"""
        CREATE TABLE {MSA} (RDC NVARCHAR(20) NOT NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL,
                            STK_QTY FLOAT NULL, HOLD_QTY FLOAT NULL, PEND_QTY FLOAT NULL, FNL_Q FLOAT NULL)"""))
    for sid, src, st, art, mc, typ, aq, at in PEND:
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                                ALLOC_TYPE, ALLOC_QTY, APPROVED_AT)
                              VALUES (:s, :src, :src, :st, :a, :mc, :t, :aq, :at)"""),
                     dict(s=sid, src=src, st=st, a=art, mc=mc, t=typ, aq=aq, at=at))
    for rdc, art, stk, hold in MSA_ROWS:
        keep.execute(text(f"INSERT INTO {MSA} VALUES (:r, :a, :s, :h, 0, 0)"), dict(r=rdc, a=art, s=stk, h=hold))
    for st, art in (("V001", "A1"), ("V001", "A2")):
        keep.execute(text(f"""INSERT INTO {BH} (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY)
                              VALUES ('AL1', 'DH24', 'DH24', :st, :a, 1)"""), dict(st=st, a=art))
    real_q = E._pend_vs_msa_gap_query
    monkeypatch.setattr(E, "_pend_vs_msa_gap_query",
                        lambda *a, **k: real_q(*a, **k).replace("ARS_MSA_TOTAL", MSA))
    monkeypatch.setattr(E, "_msa_total_article_col", lambda c: "ARTICLE_NUMBER")
    monkeypatch.setattr(E, "_msa_total_has_col", lambda c, col: True)
    monkeypatch.setattr(E, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(E, "_engine", lambda: e)
    monkeypatch.setattr(E, "ensure_pend_alc_table", lambda c: None)
    ops = []
    monkeypatch.setattr(E, "log_operation", lambda conn, **k: ops.append(k))
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(pas, "BDC_HISTORY_TABLE", BH)
    monkeypatch.setattr(pas, "_TABLES_PREWARMED", True)
    monkeypatch.setattr(pas, "ensure_pend_alc_table", lambda c: None)
    monkeypatch.setattr(pas, "ensure_bdc_history_table", lambda c: None)
    monkeypatch.setattr(pas, "bootstrap_msa_pend_sync", lambda c: {})
    monkeypatch.setattr(pas, "bootstrap_grid_pend_sync", lambda c: {})
    yield SimpleNamespace(E=E, e=e, keep=keep, ops=ops)
    for t in (PA, BH, MSA):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _gap(X, **kw):
    args = dict(rdc=None, maj_cat=None, status=None, page=1, page_size=200, sort_by="gap",
                sort_dir="desc", current_user=None, scope=_Scope())
    args.update(kw)
    d = X.E.pend_vs_msa_gap(**args)["data"]
    return {r["article_number"]: r for r in d["rows"]}, d["summary"]


def _pend(X):
    from sqlalchemy import text
    return {int(r[0]): (float(r[1]), float(r[2]), int(r[3]), r[4] or "") for r in X.keep.execute(text(
        f"SELECT ID, ALLOC_QTY, PEND_QTY, CAST(IS_CLOSED AS INT), REMARKS FROM {PA}")).fetchall()}


def _close(X, **kw):
    body = X.E.GapCloseRequest(**kw)
    return X.E.pend_vs_msa_gap_close(body=body, current_user=SimpleNamespace(username="t"), scope=_Scope())


def test_gap_is_fresh_only(E):
    rows, summ = _gap(E)
    assert set(rows) == {"A1", "A2", "A5"}                 # A3 GRT only and A4 covered: not there
    assert rows["A1"]["status"] == "SHORT" and rows["A1"]["pend_qty"] == 20 and rows["A1"]["gap"] == 8
    assert rows["A2"]["status"] == "NO_MSA" and rows["A2"]["gap"] == 8
    assert rows["A5"]["status"] == "NO_MSA" and rows["A5"]["gap"] == 2   # no type counts as FRESH
    assert summ["gap_total"] == 18 and summ["rows_no_msa"] == 2 and summ["rows_short"] == 1


def test_lines_no_msa_whole_short_oldest_first(E):
    with E.e.connect() as c:
        got = E.E._gap_adhoc_lines(c, None, None, None, _Scope())
    lines = [(ln["article_number"], ln["st_cd"], ln["session_id"], ln["qty"]) for ln in got["lines"]]
    assert lines == [("A1", "V001", "S1", 8),                 # the gap from the oldest FRESH row
                     ("A2", "V001", "S1", None), ("A2", "V004", "S2", None),
                     ("A5", "V005", "S1", None)]
    assert got["keys"] == 3 and got["gap_qty"] == 18
    with E.e.connect() as c:
        only = E.E._gap_adhoc_lines(c, None, None, "SHORT", _Scope())
    assert [ln["article_number"] for ln in only["lines"]] == ["A1"]


def test_file_has_the_upload_columns(E):
    import pandas as pd
    resp = E.E.pend_vs_msa_gap_adhoc_file(rdc=None, maj_cat=None, status=None, current_user=None, scope=_Scope())
    x = pd.read_excel(io.BytesIO(resp.body), sheet_name=None, dtype=str)
    assert list(x) == ["AdhocClose", "Gap detail", "How to use"]
    up = x["AdhocClose"].fillna("")
    assert list(up.columns) == ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]
    assert up["QTY"].tolist() == ["8", "", "", ""]
    assert up["REASON"].iloc[0].startswith("PEND VS MSA: MSA SHORT")
    assert up["REASON"].iloc[1] == "PEND VS MSA: NO MSA STOCK AT DH24"


def test_check_writes_nothing_and_close_needs_remarks(E):
    before = _pend(E)
    out = _close(E, dry_run=True)
    assert out["dry_run"] and out["qty_cancelled"] == 18 and out["pend_rows_closed"] == 3 and out["pend_rows_cut"] == 1
    assert out["gap"]["lines"] == 4 and out["gap"]["keys"] == 3
    assert _pend(E) == before and not E.ops
    with pytest.raises(HTTPException) as ei:
        _close(E, dry_run=False, reason="  ")
    assert ei.value.status_code == 400 and _pend(E) == before


def test_close_with_remarks(E):
    from sqlalchemy import text
    out = _close(E, dry_run=False, reason="No stock at RDC")
    assert out["qty_cancelled"] == 18
    p = _pend(E)
    assert p[1][:3] == (2, 2, 0) and p[1][3].startswith("ADHOC CUT 8 OF 10: No stock at RDC - PEND VS MSA: MSA SHORT")
    assert p[2][:3] == (6, 6, 0) and p[3][:3] == (4, 4, 0)            # newer A1 rows kept
    assert p[4][:3] == (50, 50, 0) and p[4][3] == ""                  # GRT untouched
    assert p[7][2] == 0 and p[8][2] == 0                               # GRT-only A3, covered A4 untouched
    for i in (5, 6, 9):
        assert p[i][2] == 1 and p[i][3].startswith("ADHOC: No stock at RDC - PEND VS MSA: NO MSA STOCK")
    bdc = dict(((r[0], r[1]), r[2]) for r in E.keep.execute(text(f"SELECT ST_CD, ARTICLE_NUMBER, STATUS FROM {BH}")))
    assert bdc[("V001", "A2")] == "CANCELLED"                          # nothing left pending
    assert bdc[("V001", "A1")] == "OPEN"                                # GRT + 2 pcs still pending
    assert len(E.ops) == 1 and E.ops[0]["op_type"] == "ADHOC_CLOSE" and E.ops[0]["payload"]["reason"] == "No stock at RDC"
    rows, summ = _gap(E)
    assert rows == {} and summ["rows_total"] == 0                       # A1 now pending 12 = free 12


def test_join_reason():
    import app.api.v1.endpoints.pend_alc as E
    assert E._join_reason("No stock", "PEND VS MSA") == "No stock - PEND VS MSA"
    assert E._join_reason("", "row only") == "row only"
    assert E._join_reason("remark", "") == "remark"
    assert E._join_reason("Same", "same") == "Same"
