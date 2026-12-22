"""
FA & CONS Stock & MSA back date (user 2026-11-30: "for back date select arch table of stock"; "default latest
date last date of data"): no date / the live table's newest date → the live table; an earlier date → the Get
Data archive <table>__ARCH (store as is, warehouse through the product-master join the view makes); a day the
archive lacks or a future day → refused before anything is written. SQL parts opt-in (ARS_TEST_MSSQL —
scratch/dev SQL Server, never prod).
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import facons_stock_service as S

DSN = os.getenv("ARS_TEST_MSSQL")
sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
NAMES = ["##bd_store", "##bd_store__ARCH", "##bd_msa", "##bd_msa__ARCH", "##bd_msa_vw", "##bd_mprod", "##bd_out_store", "##bd_out_msa"]


def test_next_day():
    assert S._next_day("2026-11-30") == "2026-12-01" and S._next_day("2026-12-31T00:00:00") == "2027-01-01"


@pytest.fixture
def eng(monkeypatch):
    pytest.importorskip("pyodbc")
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")

    def drop():
        for t in NAMES:
            keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]"))
    drop()
    q = lambda s: keep.execute(text(s))                               # noqa: E731
    # live store stock: one day, DATE as text like ET_STORE_STOCK; the archive keeps three days
    q("CREATE TABLE ##bd_store (MATNR NVARCHAR(30), WERKS NVARCHAR(10), SLOC NVARCHAR(20), PARTICULARS_VALUE FLOAT, [DATE] VARCHAR(20), RDC NVARCHAR(10))")
    q("CREATE TABLE ##bd_store__ARCH (_GD_SNAP_DATE DATE, MATNR NVARCHAR(30), WERKS NVARCHAR(10), SLOC NVARCHAR(20), PARTICULARS_VALUE FLOAT, [DATE] VARCHAR(20), RDC NVARCHAR(10))")
    q("INSERT INTO ##bd_store VALUES ('A1','S1','0001',10,'2026-11-29','DH24')")
    q("INSERT INTO ##bd_store__ARCH VALUES (NULL,'A1','S1','0001',7,'2026-11-27','DH24'), (NULL,'A1','S1','0001',8,'2026-11-28','DH24'), "
      "(NULL,'A1','S1','0001',10,'2026-11-29','DH24'), (NULL,'A1','S1','0002',3,'2026-11-28','DH24')")
    # warehouse: live table + its view stand-in; the archive has the raw table's columns (DATE as a date)
    q("CREATE TABLE ##bd_msa ([DATE] DATE, WERKS NVARCHAR(10), MATNR NVARCHAR(30), SLOC NVARCHAR(20), STK_Q FLOAT)")
    q("CREATE TABLE ##bd_msa__ARCH (_GD_SNAP_DATE DATE, [DATE] DATE, WERKS NVARCHAR(10), MATNR NVARCHAR(30), SLOC NVARCHAR(20), STK_Q FLOAT)")
    q("INSERT INTO ##bd_msa VALUES ('2026-11-29','DH24','1001','V01',50)")
    q("INSERT INTO ##bd_msa__ARCH VALUES (NULL,'2026-11-28','DH24','1001','V01',40), (NULL,'2026-11-29','DH24','1001','V01',50)")
    q("CREATE TABLE ##bd_mprod (ARTICLE_NUMBER BIGINT, REF_ART NVARCHAR(30), GEN_ART_NUMBER BIGINT, GEN_ART_DESC NVARCHAR(100), SEG NVARCHAR(10), "
      "DIV NVARCHAR(10), SUB_DIV NVARCHAR(30), MAJ_CAT NVARCHAR(40), CLR NVARCHAR(20), SZ NVARCHAR(20))")
    q("INSERT INTO ##bd_mprod VALUES (1001,'R1',900,'PAPER BAG','GM','CO','CONS','CO_BAG','NA','L')")
    q("UPDATE ##bd_store SET MATNR='1001'"); q("UPDATE ##bd_store__ARCH SET MATNR='1001'")
    q("SELECT s.[DATE], s.WERKS AS ST_CD, s.SLOC, s.STK_Q, m.ARTICLE_NUMBER, m.GEN_ART_NUMBER, m.GEN_ART_DESC, m.SEG, m.DIV, m.SUB_DIV, "
      "m.MAJ_CAT, m.CLR, m.SZ INTO ##bd_msa_vw FROM ##bd_msa s LEFT JOIN ##bd_mprod m ON TRY_CAST(s.MATNR AS BIGINT) = m.ARTICLE_NUMBER")
    cols = ("sequence_id INT, stream NVARCHAR(10), {loc} NVARCHAR(20), sloc NVARCHAR(20), seg NVARCHAR(10), div NVARCHAR(10), sub_div NVARCHAR(30), "
            "maj_cat NVARCHAR(40), article_number NVARCHAR(30), gen_art NVARCHAR(30), ref_art NVARCHAR(60), ref_auto INT, ref_art_desc NVARCHAR(200), "
            "clr NVARCHAR(20), sz NVARCHAR(20), {ttl} FLOAT")
    q(f"CREATE TABLE ##bd_out_store ({cols.format(loc='st_cd', ttl='store_stk_ttl')})")
    q(f"CREATE TABLE ##bd_out_msa ({cols.format(loc='rdc', ttl='dc_stk_ttl')})")
    monkeypatch.setattr(S, "MPROD", "##bd_mprod")
    store = dict(S.SLOC_SOURCES[0], stock="##bd_store", discover="##bd_store", target="##bd_out_store")
    msa = dict(S.SLOC_SOURCES[1], stock="##bd_msa_vw", discover="##bd_msa", target="##bd_out_msa")
    yield e, store, msa
    drop()
    keep.close()


@sql
def test_pick_source_live_archive_and_refusals(eng):
    e, store, msa = eng
    with e.connect() as c:
        src, d, arch = S._pick_source(c, store, None)
        assert (src["stock"], d, arch, src["source_table"]) == ("##bd_store", "2026-11-29", False, "##bd_store")
        assert S._pick_source(c, store, "2026-11-29")[2] is False                 # the newest date: the live table
        src, d, arch = S._pick_source(c, store, "2026-11-28")
        assert (src["stock"], d, arch, src["source_table"]) == ("##bd_store__ARCH", "2026-11-28", True, "##bd_store__ARCH")
        src, d, arch = S._pick_source(c, msa, "2026-11-28")
        assert arch and src["stock"].startswith("(SELECT") and src["source_table"] == "##bd_msa__ARCH"
        with pytest.raises(ValueError, match="has no rows for that day"):
            S._pick_source(c, msa, "2026-11-27")                                  # the warehouse archive lacks 27-Nov
        with pytest.raises(ValueError, match="newest stock in ##bd_store is 2026-11-29"):
            S._pick_source(c, store, "2026-12-01")
        assert S.archive_range(c) == {"archive_from": None, "archive_to": None}   # the real names are not here


@sql
def test_back_date_sums_only_that_day_from_the_archive(eng):
    e, store, msa = eng
    with e.begin() as c:
        src, d, _ = S._pick_source(c, store, "2026-11-28")
        n = S._sum_source(c, 7, "CONS", src, ["0001", "0002"], ("CO",), d)
        src_m, d_m, _ = S._pick_source(c, msa, "2026-11-28")
        n_m = S._sum_source(c, 7, "CONS", src_m, ["V01"], ("CO",), d_m)
    from sqlalchemy import text
    with e.connect() as c:
        rows = c.execute(text("SELECT st_cd, sloc, store_stk_ttl, ref_art, maj_cat FROM ##bd_out_store ORDER BY sloc")).fetchall()
        pool = c.execute(text("SELECT rdc, sloc, dc_stk_ttl, ref_art, maj_cat, gen_art FROM ##bd_out_msa")).fetchall()
    assert n == 2 and [tuple(r) for r in rows] == [("S1", "0001", 8.0, "R1", "CO_BAG"), ("S1", "0002", 3.0, "R1", "CO_BAG")]
    assert n_m == 1 and tuple(pool[0]) == ("DH24", "V01", 40.0, "R1", "CO_BAG", "900")
