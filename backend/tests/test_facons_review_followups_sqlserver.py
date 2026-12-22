"""
FA & CONS review follow-ups (2026-12-01):
 - Stock & MSA results are summed in SQL (one row per key × SLOC) instead of every stored article × SLOC row
   pivoted in Python — the page must show exactly what it showed before (old pivot kept here as the reference).
 - MBQ Master: the STORE STK hover's SLOC split is filled (it was always {}), the stock read keeps only the MBQ's
   own refs, and the history count only the rows the page shows.
SQL opt-in (ARS_TEST_MSSQL — scratch/dev SQL Server, never prod); every table is a ## copy.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import facons_mbq_service as M
from app.services import facons_stock_service as S

DSN = os.getenv("ARS_TEST_MSSQL")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
T = {"stock": "##rf_stock", "msa": "##rf_msa", "seq": "##rf_seq", "master": "##rf_master", "mbq": "##rf_mbq", "hist": "##rf_hist"}

COLS = ("sequence_id INT, stream NVARCHAR(10), {loc} NVARCHAR(20), maj_cat NVARCHAR(50), ref_art NVARCHAR(30), clr NVARCHAR(20), "
        "{ttl} FLOAT, ref_art_desc NVARCHAR(200), sloc NVARCHAR(50), sz NVARCHAR(20), seg NVARCHAR(20), div NVARCHAR(20), "
        "sub_div NVARCHAR(50), article_number NVARCHAR(30), gen_art NVARCHAR(30), ref_auto BIT")


@pytest.fixture
def eng(monkeypatch):
    pytest.importorskip("pyodbc")
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    q = lambda s: keep.execute(text(s))                                   # noqa: E731

    def drop():
        for t in T.values():
            q(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]")
    drop()
    q(f"CREATE TABLE {T['stock']} ({COLS.format(loc='st_cd', ttl='store_stk_ttl')})")
    q(f"CREATE TABLE {T['msa']} ({COLS.format(loc='rdc', ttl='dc_stk_ttl')})")
    q(f"CREATE TABLE {T['seq']} (sequence_id INT, stream NVARCHAR(10), in_use BIT, status NVARCHAR(20), store_date DATE, msa_date DATE, created_at DATETIME)")
    q(f"CREATE TABLE {T['master']} (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), RDC NVARCHAR(10), HUB NVARCHAR(10), ST_STATUS NVARCHAR(10), OP_DT DATE)")
    q(f"INSERT INTO {T['seq']} VALUES (1,'FA',0,'COMPLETED','2026-11-28','2026-11-28','2026-11-28 19:00'), "
      f"(2,'FA',1,'COMPLETED','2026-11-29','2026-11-29','2026-11-30 19:36'), (3,'CONS',1,'COMPLETED','2026-11-29','2026-11-29','2026-11-30 19:36')")
    q(f"INSERT INTO {T['master']} VALUES ('HA10','ITNGR','DW01','DH27','OLD','2017-02-04'), ('HB05','PTN','DW01','DK02','OLD','2012-04-29')")
    st = T["stock"]
    rows = [  # (seq, stream, st_cd, maj_cat, ref, clr, qty, desc, sloc, sz, seg, div, sub_div, article, gen, ref_auto)
        (2, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 10, 'TAG PIN', '0001', 'A', 'NT', 'FA', 'FA_X', 'A1', 'G1', 0),
        (2, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 5, 'TAG PIN', '0001', 'A', 'NT', 'FA', 'FA_X', 'A1', 'G1', 0),   # same key + SLOC: summed
        (2, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 7, 'TAG PIN', '0002', 'A', 'NT', 'FA', 'FA_X', 'A1', 'G1', 0),
        (2, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 3, 'TAG PIN', '0001', 'B', 'NT', 'FA', 'FA_X', 'A2', 'G1', 0),   # 2nd article of R1
        (2, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 2, 'TAG PIN', None, 'B', 'NT', 'FA', 'FA_X', 'A2', 'G1', 0),     # no SLOC: STK_TTL only
        (2, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 4, 'TAG PIN', '0002', 'A', 'NT', 'FA', 'FA_X', None, 'G1', 0),   # no article
        (2, 'FA', 'HB05', 'FA_TAG', 'R1', 'NA', 9, 'TAG PIN', '0001', 'A', 'NT', 'FA', 'FA_X', 'A1', 'G1', 0),
        (2, 'FA', 'HB05', 'FA_CAM', 'G~77', 'NA', 1, 'CAMERA', '0099', 'A', 'NT', 'FA', 'FA_Y', 'A9', '77', 1),
        (2, 'FA', 'HB05', 'CO_BAG', 'R7', 'NA', 50, 'BAG', '0001', 'A', 'NT', 'CO', 'CO_X', 'A7', 'G7', 0),     # wrong DIV for FA: left out
        (1, 'FA', 'HA10', 'FA_TAG', 'R1', 'NA', 100, 'TAG PIN', '0001', 'A', 'NT', 'FA', 'FA_X', 'A1', 'G1', 0),  # old run: not in use
        (3, 'CONS', 'HA10', 'CO_BAG', 'R7', 'NA', 30, 'BAG', '0001', 'A', 'GM', 'CO', 'CO_X', 'A7', 'G7', 0),
        (3, 'CONS', 'HA10', 'CO_BAG', 'R7', 'NA', 6, 'BAG', '0016', 'A', 'GM', 'CO', 'CO_X', 'A8', 'G7', 0),
    ]
    vals = ", ".join("(" + ", ".join("NULL" if v is None else (str(v) if isinstance(v, (int, float)) else f"'{v}'") for v in r) + ")" for r in rows)
    q(f"INSERT INTO {st} (sequence_id, stream, st_cd, maj_cat, ref_art, clr, store_stk_ttl, ref_art_desc, sloc, sz, seg, div, sub_div, "
      f"article_number, gen_art, ref_auto) VALUES {vals}")
    q(f"INSERT INTO {T['msa']} (sequence_id, stream, rdc, maj_cat, ref_art, clr, dc_stk_ttl, ref_art_desc, sloc, sz, seg, div, sub_div, "
      f"article_number, gen_art, ref_auto) VALUES (2,'FA','DW01','FA_TAG','R1','NA',400,'TAG PIN','V01','A','NT','FA','FA_X','A1','G1',0), "
      f"(2,'FA','DW01','FA_TAG','R1','NA',100,'TAG PIN','V02','B','NT','FA','FA_X','A2','G1',0), "
      f"(3,'CONS','DW01','CO_BAG','R7','NA',900,'BAG','V01','A','GM','CO','CO_X','A7','G7',0), "
      f"(3,'CONS','DW01','CO_BAG','R99','NA',5,'OTHER','V01','A','GM','CO','CO_X','A99','G99',0)")
    for k, v in (("STOCK_TBL", st), ("MSA_TBL", T["msa"]), ("SEQ_TBL", T["seq"]), ("MASTER", T["master"])):
        monkeypatch.setattr(S, k, v)
    monkeypatch.setattr(S, "data_engine", e)
    monkeypatch.setattr(S, "_ENSURED", True)
    yield e, keep, q
    drop()
    keep.close()


def _old_pivot(e, stream, scope, grain):
    """The pre-2026-12-01 get_results body (every long row read, pivoted in Python) — the reference."""
    from sqlalchemy import text
    tbl, loc, ttl = (S.STOCK_TBL, "st_cd", "store_stk_ttl") if scope == "STORE" else (S.MSA_TBL, "rdc", "dc_stk_ttl")
    divs = ", ".join(f"'{d}'" for d in S.STREAM_DIV[stream])
    with e.connect() as c:
        rows = c.execute(text(
            f"SELECT t.stream, t.{loc} AS loc, t.sloc, t.seg, t.div, t.sub_div, t.maj_cat, t.ref_art, t.ref_auto, t.ref_art_desc, "
            f"t.article_number, t.gen_art, t.clr, t.sz, t.{ttl} AS q, m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub "
            f"FROM {tbl} t LEFT JOIN {S.MASTER} m ON m.ST_CD = t.{loc} WHERE t.stream=:st AND (t.div IS NULL OR UPPER(t.div) IN ({divs})) "
            f"AND {S.in_use_filter('t.sequence_id')}"), {"st": stream}).mappings().all()
    items = {}
    for r in rows:
        key = (r["stream"], r["loc"], r["maj_cat"], r["ref_art"]) + ((r["article_number"], r["sz"]) if grain == "article" else ())
        it = items.setdefault(key, {"slocs": {}, "stk_ttl": 0.0, "_am": {}, "site_name": r["site_name"], "rdc": r["rdc"]})
        sl = str(r["sloc"] or "").strip()
        q = float(r["q"] or 0)
        if sl:
            it["slocs"][sl] = it["slocs"].get(sl, 0.0) + q
        it["stk_ttl"] += q
        if r["article_number"]:
            it["_am"][str(r["article_number"])] = it["_am"].get(str(r["article_number"]), 0.0) + q
    out = {}
    for k, it in items.items():
        am = it.pop("_am")
        it["articles"] = len(am)
        it["arts"] = sorted((a, round(v, 2)) for a, v in am.items()) if grain == "ref" else []
        out[k] = it
    return out


def _new(stream, scope, grain):
    res = S.get_results(stream, scope, grain=grain, limit=10_000)
    out = {}
    for it in res["items"]:
        key = (it["stream"], it["loc"], it["maj_cat"], it["ref_art"]) + ((it["article_number"], it["sz"]) if grain == "article" else ())
        out[key] = {"slocs": it["slocs"], "stk_ttl": it["stk_ttl"], "site_name": it["site_name"], "rdc": it["rdc"],
                    "articles": it["articles"], "arts": sorted((a["article_number"], a["qty"]) for a in it["arts"])}
    return out, res


@pytest.mark.parametrize("stream,scope,grain", [("FA", "STORE", "ref"), ("FA", "STORE", "article"), ("CONS", "STORE", "ref"),
                                                ("FA", "MSA", "ref"), ("CONS", "MSA", "article")])
def test_stock_results_summed_in_sql_match_the_old_pivot(eng, stream, scope, grain):
    e, _, _ = eng
    new, res = _new(stream, scope, grain)
    assert new == _old_pivot(e, stream, scope, grain)
    assert res["row_count"] == len(new) and res["total_qty"] == sum(v["stk_ttl"] for v in new.values())


def test_stock_results_example_figures(eng):
    new, res = _new("FA", "STORE", "ref")
    r1 = new[("FA", "HA10", "FA_TAG", "R1")]
    # 10 + 5 + 7 + 3 + 2 + 4 (run 2 only; run 1's 100 is not in use; the CO row is not FA)
    assert r1["stk_ttl"] == 31 and r1["slocs"] == {"0001": 18, "0002": 11}
    assert r1["articles"] == 2 and r1["arts"] == [("A1", 22.0), ("A2", 5.0)] and r1["site_name"] == "ITNGR"
    assert ("FA", "HB05", "CO_BAG", "R7") not in new and res["columns"] == ["0001", "0002", "0099"]


def test_mbq_stock_hover_split_and_history_count(eng, monkeypatch):
    e, keep, q = eng
    for t in (T["mbq"], T["hist"]):
        q(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]")
    q(f"CREATE TABLE {T['mbq']} (id INT IDENTITY(1,1), stream NVARCHAR(10), st_cd NVARCHAR(10), ref_art NVARCHAR(30), clr NVARCHAR(20), "
      f"opt_type NVARCHAR(20), mbq_q FLOAT, priority INT, cover_days INT, reason NVARCHAR(200), remarks NVARCHAR(200), source NVARCHAR(50), "
      f"source_type NVARCHAR(20), updated_at DATETIME, div NVARCHAR(20), sub_div NVARCHAR(50), maj_cat NVARCHAR(50), sz NVARCHAR(20), "
      f"ref_art_desc NVARCHAR(200), is_active BIT)")
    q(f"CREATE TABLE {T['hist']} (id INT IDENTITY(1,1), st_cd NVARCHAR(10), ref_art NVARCHAR(30))")
    q(f"INSERT INTO {T['mbq']} (stream, st_cd, ref_art, mbq_q, is_active) VALUES ('FA','HA10','R1',40,1), ('CONS','HA10','R7',30,1), "
      f"('CONS','HB05','R7',10,0)")
    q(f"INSERT INTO {T['hist']} (st_cd, ref_art) VALUES ('HA10','R1'), ('HA10','R1'), ('HA10','R7'), ('HB05','R7'), ('ZZ99','R5')")
    for k, v in (("MBQ", T["mbq"]), ("HIST", T["hist"]), ("MASTER", T["master"]), ("STOCK_TBL", T["stock"]), ("MSA_TBL", T["msa"])):
        monkeypatch.setattr(M, k, v)
    monkeypatch.setattr(M, "data_engine", e)
    monkeypatch.setattr(M, "_ENSURED", True)
    rows = {(r["stream"], r["st_cd"], r["ref_art"]): r for r in M.list_mbq()}
    assert set(rows) == {("FA", "HA10", "R1"), ("CONS", "HA10", "R7")}          # the inactive row is not shown
    fa = rows[("FA", "HA10", "R1")]
    assert fa["stock"] == 31 and fa["sloc"] == {"0001": 18, "0002": 11, "(no SLOC)": 2}   # the hover's split adds up to STORE STK
    assert list(fa["sloc"]) == ["0001", "0002", "(no SLOC)"]                     # biggest first
    assert fa["dc_stock"] == 500 and fa["balance"] == 9 and fa["fill_rate_pct"] == 77.5 and fa["hist_count"] == 2
    co = rows[("CONS", "HA10", "R7")]
    assert co["stock"] == 36 and co["sloc"] == {"0001": 30, "0016": 6} and co["dc_stock"] == 900 and co["hist_count"] == 1
    for r in rows.values():
        assert round(sum(r["sloc"].values()), 3) == r["stock"]
    for t in (T["mbq"], T["hist"]):
        q(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]")


def test_mbq_excess_and_zero_mbq(eng, monkeypatch):
    """User 2026-12-01: "add excess qty column based on mbq" — EXCESS = store stock above the MBQ; an MBQ of 0 means
    send nothing, so all of that store's stock is excess. A negative MBQ is refused."""
    e, keep, q = eng
    for t in (T["mbq"], T["hist"]):
        q(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]")
    q(f"CREATE TABLE {T['mbq']} (id INT IDENTITY(1,1), stream NVARCHAR(10), st_cd NVARCHAR(10), ref_art NVARCHAR(30), clr NVARCHAR(20) DEFAULT '', "
      f"opt_type NVARCHAR(20), mbq_q FLOAT, priority INT, cover_days INT, reason NVARCHAR(200), remarks NVARCHAR(200), source NVARCHAR(50), "
      f"source_type NVARCHAR(20), updated_at DATETIME, updated_by NVARCHAR(100), div NVARCHAR(20), sub_div NVARCHAR(50), maj_cat NVARCHAR(50), "
      f"sz NVARCHAR(20), ref_art_desc NVARCHAR(200), is_active BIT DEFAULT 1, inactive_at DATETIME, inactive_by NVARCHAR(100))")
    q(f"CREATE TABLE {T['hist']} (id INT IDENTITY(1,1), st_cd NVARCHAR(10), ref_art NVARCHAR(30))")
    q(f"INSERT INTO {T['mbq']} (stream, st_cd, ref_art, clr, mbq_q, is_active) VALUES ('FA','HA10','R1','',40,1), "
      f"('CONS','HA10','R7','',30,1), ('FA','HB05','R1','',0,1)")
    for k, v in (("MBQ", T["mbq"]), ("HIST", T["hist"]), ("MASTER", T["master"]), ("STOCK_TBL", T["stock"]), ("MSA_TBL", T["msa"])):
        monkeypatch.setattr(M, k, v)
    monkeypatch.setattr(M, "data_engine", e)
    monkeypatch.setattr(M, "_ENSURED", True)
    rows = {(r["stream"], r["st_cd"], r["ref_art"]): r for r in M.list_mbq()}
    assert rows[("FA", "HA10", "R1")]["excess"] == 0 and rows[("FA", "HA10", "R1")]["balance"] == 9      # 31 of 40: short, no excess
    assert rows[("CONS", "HA10", "R7")]["excess"] == 6 and rows[("CONS", "HA10", "R7")]["balance"] == 0  # 36 of 30: 6 above
    zero = rows[("FA", "HB05", "R1")]
    assert zero["mbq_q"] == 0 and zero["stock"] == 9 and zero["excess"] == 9 and zero["balance"] is None  # MBQ 0: all of it
    with pytest.raises(ValueError, match="cannot be below 0"):
        M.save_mbq("FA", "HA10", "R1", -5, remarks="x", attrs={})
    res = M.write_rows([{"stream": "FA", "st_cd": "HA10", "ref_art": "R1", "mbq_q": -1, "remarks": "x", "attrs": {}}], reason="t")
    assert res["errors"] and "cannot be below 0" in res["errors"][0]
    assert {(r["st_cd"], r["ref_art"]): r["mbq_q"] for r in M.list_mbq()}[("HA10", "R1")] == 40     # nothing written
    for t in (T["mbq"], T["hist"]):
        q(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]")
