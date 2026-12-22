"""
Reconciliation detail table (2026-11-25, user: "add display table feature in detail report") on a
REAL SQL Server — the rows behind the shared table in server mode (/pend-alc/reco-rows):

  - the page filters pick the rows (MODE / SOURCE blank = AUTO, as the summary tables group them);
  - column filters, the search and the sort run over every row before the row cap, the TOTAL
    and the count cover every row that passes;
  - each column's value list cascades (every OTHER column filter and the search, never its own);
  - the rows are read into a temp table that the next statements still see (a temp table made
    inside a parameterised call would be gone when the call ends);
  - /reco-export with the same column filters / search / sort holds exactly those rows;
  - bad column-filter JSON is refused.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod),
e.g. DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;
Trusted_Connection=yes;TrustServerCertificate=yes
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import urllib.parse

import pytest
from fastapi import HTTPException

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PA = "##ars_reco_rows_pa"
BH = "##ars_reco_rows_bh"

# (SESSION, RDC, SRC_RDC, ST_CD, MAJ_CAT, ARTICLE, ALLOC_MODE, SOURCE, ALLOC_TYPE, ALLOC, BDC, DO, IS_CLOSED)
ROWS = [
    ("S1", "DH24", "DW01", "V001", "MC1", "A1", "TBL", "AUTO", "FRESH", 10, 4, 0, 0),     # 1 BDC open
    ("S1", "DH24", "DW01", "V002", "MC1", "A2", "MANUAL", "MANUAL", "GRT", 5, 0, 0, 0),  # 2 never sent
    ("S2", "DW01", "DW01", "V001", "MC2", "A3", "", None, "FRESH", 7, 0, 2, 0),         # 3 blank mode / source = AUTO
    ("S2", "DH24", None, "V003", "MC2", "A4", "RL", "AUTO", None, 3, 0, 0, 0),          # 4 no type = LEGACY, SRC = RDC
    ("S3", "DW01", "DW01", "V001", "MC1", "A5", "TBL", "AUTO", "FRESH", 6, 6, 6, 1),    # 5 closed
]


class _AllScope:
    def sql(self, **k):
        return ""


@pytest.fixture
def E(monkeypatch):
    from sqlalchemy import create_engine, text
    import app.api.v1.endpoints.pend_alc as E
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (PA, BH):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""
        CREATE TABLE {PA} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL,
            CLR NVARCHAR(20) NULL, ALLOC_MODE NVARCHAR(10) NULL, SOURCE NVARCHAR(20) NULL, ALLOC_TYPE NVARCHAR(10) NULL,
            ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
            PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL,
            LAST_BDC_AT DATETIME NULL, DO_NUMBER NVARCHAR(100) NULL, DO_UPLOADED_AT DATETIME NULL,
            IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) NULL)"""))
    keep.execute(text(f"""
        CREATE TABLE {BH} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL,
            ST_CD NVARCHAR(20) NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL, ALLOCATION_NUMBER NVARCHAR(30) NULL,
            STATUS NVARCHAR(20) NULL, DO_RECEIVED FLOAT NULL, BDC_DATE DATETIME NULL)"""))
    for i, (s, rdc, src, st, mc, art, mode, source, typ, aq, bq, dq, closed) in enumerate(ROWS):
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, MAJ_CAT, ARTICLE_NUMBER, ALLOC_MODE,
                                SOURCE, ALLOC_TYPE, ALLOC_QTY, BDC_QTY, DO_QTY, APPROVED_AT, IS_CLOSED, LAST_BDC_AT)
                              VALUES (:s, :rdc, :src, :st, :mc, :art, :mode, :source, :typ, :aq, :bq, :dq,
                                      DATEADD(hour, :i, SYSDATETIME()), :c, CASE WHEN :bq > 0 THEN SYSDATETIME() END)"""),
                     dict(s=s, rdc=rdc, src=src, st=st, mc=mc, art=art, mode=mode, source=source, typ=typ,
                          aq=aq, bq=bq, dq=dq, i=-i, c=closed))
    keep.execute(text(f"""INSERT INTO {BH} (RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, ALLOCATION_NUMBER, STATUS, BDC_DATE)
                          VALUES ('DH24', 'DW01', 'V001', 'A1', 'AN1', 'OPEN', SYSDATETIME())"""))
    monkeypatch.setattr(E, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(E, "_RECO_BDC_JOIN", E._RECO_BDC_JOIN.replace(E.BDC_HISTORY_TABLE, BH))
    monkeypatch.setattr(E, "_engine", lambda: e)
    monkeypatch.setattr(E, "ensure_pend_alc_table", lambda c: None)
    monkeypatch.setattr(E, "ensure_bdc_history_table", lambda c: None)
    yield E
    for t in (PA, BH):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _rows(E, **kw):
    args = dict(date_from=None, date_to=None, src_rdc=None, maj_cat=None, alloc_mode=None, source=None,
                alloc_type=None, closed=False, session_id=None, f_bdc_status=None, f_aging_band=None,
                cols=None, q=None, sort_key="approved_at", sort_dir="desc", values=True, max_rows=5000,
                current_user=None, scope=_AllScope())
    args.update(kw)
    out = E.pend_alc_reco_rows(**args)
    assert out["success"]
    return out["data"]


def _vals(d, col):
    v = d["values"][col]
    return dict(zip(v["values"], v["counts"]))


def test_open_rows_totals_and_value_lists(E):
    d = _rows(E)
    assert d["rows_total"] == 4 and len(d["rows"]) == 4 and not d["truncated"]
    assert d["totals"]["alloc_qty"] == 25 and d["totals"]["pend_qty"] == 23 and d["totals"]["bdc_qty"] == 4
    assert _vals(d, "alloc_mode") == {"TBL": 1, "MANUAL": 1, "AUTO": 1, "RL": 1}
    assert _vals(d, "source") == {"AUTO": 3, "MANUAL": 1}
    assert _vals(d, "alloc_type") == {"FRESH": 2, "GRT": 1, "LEGACY": 1}
    assert _vals(d, "bdc_status") == {"OPEN": 1, "NEVER_SENT": 3}
    assert _vals(d, "src_rdc") == {"DW01": 3, "DH24": 1}
    r1 = next(r for r in d["rows"] if r["article_number"] == "A1")
    assert r1["bdc_alloc_no"] == "AN1" and r1["bdc_status"] == "OPEN" and r1["status"] == "OPEN"
    assert r1["is_closed"] is False and isinstance(r1["id"], int)


def test_page_filters_blank_mode_and_source_are_auto(E):
    assert _rows(E, source="AUTO")["rows_total"] == 3
    d = _rows(E, alloc_mode="AUTO")
    assert [r["article_number"] for r in d["rows"]] == ["A3"]
    assert _rows(E, closed=None)["rows_total"] == 5
    assert _rows(E, alloc_type="LEGACY")["rows_total"] == 1
    assert _rows(E, f_bdc_status="NEVER_SENT")["rows_total"] == 3


def test_column_filters_cascade_search_and_sort(E):
    d = _rows(E, cols=json.dumps({"alloc_mode": {"sel": ["MANUAL", "TBL"]}}))
    assert d["rows_total"] == 2
    # its own list ignores its own filter; the others count only the rows it leaves
    assert _vals(d, "alloc_mode") == {"TBL": 1, "MANUAL": 1, "AUTO": 1, "RL": 1}
    assert _vals(d, "maj_cat") == {"MC1": 2}
    d = _rows(E, q="MC2")
    assert sorted(r["article_number"] for r in d["rows"]) == ["A3", "A4"]
    d = _rows(E, cols=json.dumps({"pend_qty": {"min": "5", "minOp": ">"}}))
    assert [r["article_number"] for r in d["rows"]] == ["A1"]
    d = _rows(E, cols=json.dumps({"alloc_mode": {"sel": ["RL"], "mode": "out"}}), sort_key="pend_qty",
              sort_dir="desc", max_rows=2)
    assert d["rows_total"] == 3 and d["truncated"] and [r["pend_qty"] for r in d["rows"]] == [10, 5]
    assert d["totals"]["pend_qty"] == 20       # every row that passes, not only the 2 sent
    assert _rows(E, sort_key="nope; DROP TABLE x", values=False)["sort"]["key"] == "approved_at"


def test_export_holds_what_the_table_shows(E):
    cols = json.dumps({"src_rdc": {"sel": ["DW01"]}})
    d = _rows(E, cols=cols, q="MC1")
    resp = E.pend_alc_reco_export(
        date_from=None, date_to=None, rdc=None, src_rdc=None, maj_cat=None, alloc_mode=None, source=None,
        alloc_type=None, closed=False, session_id=None, f_rdc=None, f_src_rdc=None, f_st_cd=None,
        f_maj_cat=None, f_alloc_mode=None, f_source=None, f_bdc_status=None, f_aging_band=None,
        q_article=None, cols=cols, q="MC1", sort_key="pend_qty", sort_dir="asc", limit=1000,
        current_user=None, scope=_AllScope())

    async def body():
        return "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])
    got = list(csv.DictReader(io.StringIO(asyncio.run(body()).lstrip("﻿"))))
    assert sorted(r["ARTICLE_NUMBER"] for r in got) == sorted(r["article_number"] for r in d["rows"]) == ["A1", "A2"]
    assert [r["ARTICLE_NUMBER"] for r in got] == ["A2", "A1"]     # the table's sort (PEND asc)
    assert {r["BDC_STATUS"] for r in got} == {"OPEN", "NEVER_SENT"}


def test_bad_cols_refused(E):
    with pytest.raises(HTTPException) as ei:
        _rows(E, cols="[1, 2]")
    assert ei.value.status_code == 400


def test_bdc_unconfirmed_and_summary_follow_open_bdc_lines(E, monkeypatch):
    """User 2026-12-01: summary BDC said 5.28 L while the open BDCs were 5.24 L; cancelled lines still showed
    as BDC UNCONF. A row's stamp is in flight only while its key has an OPEN line; a part-DO before the stamp
    must not shrink it (stamp = PEND at that BDC, DO_QTY = every DO the row ever had)."""
    from sqlalchemy import text
    e = E._engine()
    with e.begin() as c:
        c.execute(text(f"ALTER TABLE {BH} ADD BDC_QTY FLOAT NULL"))
        c.execute(text(f"UPDATE {BH} SET BDC_QTY = 4, DO_RECEIVED = 0"))
        for st, art, aq, bq, dq in (("V009", "B1", 10, 6, 4),      # part-DO earlier, re-stamped 6 = its PEND
                                    ("V009", "B2", 5, 5, 0)):      # its line SAP cancelled → re-send
            c.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, MAJ_CAT, ARTICLE_NUMBER, ALLOC_MODE,
                                  SOURCE, ALLOC_TYPE, ALLOC_QTY, BDC_QTY, DO_QTY, APPROVED_AT, IS_CLOSED, LAST_BDC_AT)
                               VALUES ('S9', 'DH24', 'DW01', :st, 'MC9', :art, 'TBL', 'AUTO', 'FRESH', :aq, :bq, :dq,
                                       SYSDATETIME(), 0, SYSDATETIME())"""), dict(st=st, art=art, aq=aq, bq=bq, dq=dq))
        c.execute(text(f"""INSERT INTO {BH} (RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, ALLOCATION_NUMBER, STATUS, BDC_DATE, BDC_QTY, DO_RECEIVED)
                           VALUES ('DH24', 'DW01', 'V009', 'B1', 'AN9', 'OPEN', SYSDATETIME(), 6, 0),
                                  ('DH24', 'DW01', 'V009', 'B2', 'AN8', 'CANCELLED', SYSDATETIME(), 5, 0)"""))
    d = _rows(E, session_id="S9")
    got = {r["article_number"]: r["bdc_unconfirmed"] for r in d["rows"]}
    assert got == {"B1": 6, "B2": 0}                       # was 2 and 5 with BDC − DO
    assert d["totals"]["bdc_unconfirmed"] == 6
    assert _rows(E, sort_key="bdc_unconfirmed", sort_dir="desc", max_rows=1)["rows"][0]["article_number"] == "B1"

    monkeypatch.setattr(E, "BDC_HISTORY_TABLE", BH)
    s = E.pend_alc_reco_summary(alloc_type=None, current_user=None, scope=_AllScope())["data"]
    # open lines: A1 (4) + B1 (6) = 10 → BDC in the summary and the In flight tile; B2's stamp no longer counts
    assert sum(r["bdc_qty"] for r in s["by_mode"]) == 10
    assert s["by_status"]["pending_do_against_bdc"] == {"rows": 2, "qty": 10}
    assert s["by_status"]["resend_after_bdc"] == {"rows": 1, "qty": 5}
    by_sid = {}
    for r in E.pend_alc_sessions(current_user=None, scope=_AllScope())["data"]:    # one row per session × source
        by_sid[r["session_id"]] = by_sid.get(r["session_id"], 0) + r["bdc_qty"]
    assert by_sid["S9"] == 6 and by_sid["S1"] == 4      # B2's left-over stamp not counted
