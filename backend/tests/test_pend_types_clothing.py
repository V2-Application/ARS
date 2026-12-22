"""
Central pending, step 1 (user 2026-11-30: "pending allocation can manage this also in central just like apps and gm"):
an FA & CONS line on ARS_PEND_ALC carries ALLOC_TYPE FA / CONS; every clothing calculation reads only clothing
lines (NULL / '' / FRESH / GRT), so APP / GM numbers do not move when FA & CONS lines arrive (step 2).

The SQL part is opt-in (ARS_TEST_MSSQL — scratch SQL Server, never prod); the ledger is a ## copy.
"""
from __future__ import annotations

import os
import urllib.parse
from types import SimpleNamespace

import pytest

from app.services.pend_types import FA_CONS_TYPES, clothing_sql, is_fa_cons

DSN = os.getenv("ARS_TEST_MSSQL")


def test_clothing_predicate_and_types():
    assert FA_CONS_TYPES == ("FA", "CONS")
    assert clothing_sql() == "UPPER(ISNULL(ALLOC_TYPE, '')) NOT IN ('FA', 'CONS')"
    assert clothing_sql("P.ALLOC_TYPE") == "UPPER(ISNULL(P.ALLOC_TYPE, '')) NOT IN ('FA', 'CONS')"
    assert is_fa_cons("cons ") and is_fa_cons("FA")
    assert not any(is_fa_cons(v) for v in (None, "", "FRESH", "GRT", "fresh"))


def test_dashboard_where_always_keeps_to_clothing():
    from app.services.alloc_scope import _where_pend
    w = _where_pend({"from": "2026-11-01", "to": "2026-11-30"}, {})
    assert "UPPER(ISNULL(PA.ALLOC_TYPE, '')) NOT IN ('FA', 'CONS')" in w


def test_pending_vs_msa_fresh_leaves_out_fa_cons():
    from app.api.v1.endpoints.pend_alc import _NOT_GRT, _pend_vs_msa_gap_query
    assert _NOT_GRT == "UPPER(ISNULL(ALLOC_TYPE, '')) NOT IN ('GRT', 'FA', 'CONS')"
    assert _NOT_GRT in _pend_vs_msa_gap_query("ARTICLE_NUMBER", False, False, None)


def test_msa_filter_is_off_on_a_ledger_without_alloc_type():
    from app.services import msa_service as M
    no_col = SimpleNamespace(execute=lambda *a, **k: SimpleNamespace(scalar=lambda: 0))
    has_col = SimpleNamespace(execute=lambda *a, **k: SimpleNamespace(scalar=lambda: 1))
    assert M._pend_clothing_and(no_col) == ""
    assert M._pend_clothing_and(has_col) == f" AND {clothing_sql()}"


# ── SQL ──────────────────────────────────────────────────────────────────────
LINES = [  # session, type, rdc, store, article, gen, maj_cat, alloc, do
    ("2411", "FRESH", "DW01", "HA10", "1100245001", "1100245", "M_KURTA", 12, 0),
    ("2411", None,    "DW01", "HA11", "1100245002", "1100245", "M_KURTA", 5, 0),
    ("2412", "GRT",   "DW01", "HA12", "1100245003", "1100246", "M_KURTA", 7, 2),
    ("FACONS-1", "FA",    "DW01", "HA13", "1512036227", "1512036", "FA_RACK", 4, 0),
    ("FACONS-1", "CONS",  "DW01", "HA13", "1233050539", "1233050", "CO_CARRY_BAG-PAPER", 600, 0),
]


TMP = "##pt_pend_alc"


@pytest.fixture
def ledger():
    """The readers name ARS_PEND_ALC (and check its columns as 'dbo.ARS_PEND_ALC'); every statement and
    parameter is pointed at a ## copy instead, so nothing real is touched."""
    if not DSN:
        pytest.skip("ARS_TEST_MSSQL not set")
    pytest.importorskip("pyodbc")
    import re
    from sqlalchemy import create_engine, event, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    rx = re.compile(r"(?:dbo\.)?(?<![#\w])ARS_PEND_ALC(?!\w)")

    def _to_tmp(v):
        return rx.sub("tempdb.." + TMP, v) if isinstance(v, str) and "ARS_PEND_ALC" in v else v

    @event.listens_for(e, "before_cursor_execute", retval=True)
    def _rewrite(conn, cursor, statement, params, context, executemany):
        statement = rx.sub(lambda m: ("tempdb.." if m.group(0).startswith("dbo.") else "") + TMP, statement)
        if isinstance(params, (list, tuple)) and not executemany:
            params = type(params)(_to_tmp(v) for v in params)
        return statement, params

    c = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    c.execute(text(f"IF OBJECT_ID('tempdb..{TMP}') IS NOT NULL DROP TABLE {TMP}"))
    c.execute(text("""CREATE TABLE dbo.ARS_PEND_ALC (ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50),
        RDC VARCHAR(10), SRC_RDC NVARCHAR(10), ST_CD VARCHAR(10), ARTICLE_NUMBER NVARCHAR(30), GEN_ART_NUMBER NVARCHAR(30),
        CLR NVARCHAR(50), MAJ_CAT NVARCHAR(60), ALLOC_QTY FLOAT, DO_QTY FLOAT, IS_CLOSED BIT DEFAULT 0,
        ALLOC_TYPE NVARCHAR(10), APPROVED_AT DATETIME DEFAULT SYSDATETIME(), PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED)"""))
    for s, t, rdc, st, art, gen, mc, al, do in LINES:
        c.execute(text("INSERT INTO dbo.ARS_PEND_ALC (SESSION_ID, ALLOC_TYPE, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, "
                       "GEN_ART_NUMBER, CLR, MAJ_CAT, ALLOC_QTY, DO_QTY) VALUES (:s,:t,:r,:r,:st,:a,:g,'',:mc,:al,:do)"),
                  {"s": s, "t": t, "r": rdc, "st": st, "a": art, "g": gen, "mc": mc, "al": al, "do": do})
    try:
        yield c
    finally:
        c.execute(text(f"IF OBJECT_ID('tempdb..{TMP}') IS NOT NULL DROP TABLE {TMP}"))
        c.close()


def test_msa_reads_only_clothing_lines(ledger):
    from app.services.msa_service import MSAService
    svc = MSAService(ledger)
    plain = svc._load_ars_pending()
    assert sorted(plain["ARTICLE_NUMBER"].astype(str)) == ["1100245001", "1100245002", "1100245003"]
    assert float(plain["ARS_PEND"].sum()) == 12 + 5 + 5
    typed = svc._load_typed_pend("var")
    got = {(str(a), t): float(v) for a, t, v in typed[["ARTICLE_NUMBER", "ALLOC_TYPE", "TYPED_VAL"]].itertuples(index=False)}
    assert got == {("1100245001", "FRESH"): 12.0, ("1100245002", "FRESH"): 5.0, ("1100245003", "GRT"): 5.0}


def test_msa_vs_alloc_review_has_no_fa_cons_maj_cat(ledger):
    from app.services.msa_alloc_review import open_pending
    out = open_pending(ledger, "2411")
    assert set(out["by_mc"]) == {"M_KURTA"}
    assert float(out["by_mc"]["M_KURTA"]["PEND_ALL"]) == 22.0 and float(out["by_mc"]["M_KURTA"]["GRT_PEND"]) == 5.0


def test_dashboard_counts_only_clothing(ledger):
    from sqlalchemy import text
    from app.services.alloc_scope import _where_pend
    p: dict = {}
    w = _where_pend({"from": "2000-01-01", "to": "2100-01-01"}, p)
    n, qty = ledger.execute(text(f"SELECT COUNT(*), SUM(PA.PEND_QTY) FROM dbo.ARS_PEND_ALC PA {w}"), p).first()
    assert (n, float(qty)) == (3, 22.0)
