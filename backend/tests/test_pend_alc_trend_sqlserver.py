"""
Pending Trend (2026-11-19) on a REAL SQL Server — the trend rebuilt from the ledger's own dates:

  - pending at the start of From, + allocated, − DO, − adhoc closed / cut = pending at the end;
  - a row settled before From and a row approved after To are left out;
  - an adhoc close is dated by its operation; a reverted adhoc close is ignored;
  - a QTY cut (row left open) counts on its own date; a DO after To still leaves it pending;
  - pending at the end by age, rows pending, oldest pending; levels, filters, week / month;
  - the rows view gives each row's life; bad input is refused;
  - the page levels (MAJ_CAT / option / VAR_ART) drill store-wise; the filter lists cascade;
  - every figure splits by how it was allocated (way); the rows view filters / searches / sorts
    over every row before the 5,000 cap, with cascading value lists and totals of all rows.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod),
e.g. DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;
Trusted_Connection=yes;TrustServerCertificate=yes
"""
from __future__ import annotations

import datetime as dt
import json
import os
import urllib.parse

import pytest

from app.services import pend_alc_trend as T

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PA = "##ars_trend_pa"
OPS = "##ars_trend_ops"
D = dt.date

# id: (SESSION, SRC_RDC, ST_CD, MAJ_CAT, GEN_ART, CLR, ARTICLE, ALLOC_QTY, DO_QTY,
#      APPROVED_AT, LAST_DO_AT, IS_CLOSED, ALLOC_TYPE)
LEDGER = [
    ("S1", "DH24", "V001", "MC1", "G1", "C1", "A1", 10, 10, "2026-11-01 10:00", "2026-11-03 12:00", 1, None),  # 1 settled before From
    ("S2", "DH24", "V001", "MC1", "G1", "C1", "A1", 8, 8, "2026-11-04 10:00", "2026-11-06 09:00", 1, None),    # 2 open at From, DO 06
    ("S3", "DH24", "V001", "MC1", "G1", "C2", "A2", 5, 0, "2026-11-05 11:00", None, 0, "FRESH"),               # 3 allocated 05
    ("S3", "DH24", "V002", "MC1", "G1", "C1", "A1", 6, 0, "2026-11-05 11:00", None, 1, None),                  # 4 adhoc closed 07
    ("S1", "DH24", "V002", "MC2", "G2", "C1", "A3", 4, 1, "2026-11-01 10:00", "2026-11-02 10:00", 1, None),    # 5 part DO, adhoc closed 06
    ("S4", "DW01", "V001", "MC2", "G2", "C1", "A3", 7, 0, "2026-11-08 15:00", None, 0, "GRT"),                 # 6 allocated 08 (GRT)
    ("S2", "DH24", "V003", "MC2", "G3", "C1", "A4", 6, 0, "2026-11-04 10:00", None, 0, None),                  # 7 cut 4 of 10 on 07
    ("S5", "DH24", "V001", "MC1", "G1", "C1", "A1", 9, 0, "2026-11-09 10:00", None, 0, None),                  # 8 after To
    ("S2", "DH24", "V004", "MC2", "G3", "C1", "A5", 5, 0, "2026-11-04 10:00", None, 0, None),                  # 9 adhoc close reverted
    ("S6", "DH24", "V001", "MC1", "G1", "C1", "A1", 3, 3, "2026-11-06 10:00", "2026-11-10 10:00", 1, None),    # 10 DO after To
]
OPS_ROWS = [  # OP_TYPE, OP_DATE, payload pend_updates, REVERTED_AT
    ("ADHOC_CLOSE", "2026-11-07 14:00", [{"pend_alc_id": 4, "was_closed": 0, "old_remarks": None}], None),
    ("ADHOC_CLOSE", "2026-11-06 10:00", [{"pend_alc_id": 5, "was_closed": 0, "old_remarks": None}], None),
    ("ADHOC_CLOSE", "2026-11-07 16:00", [{"pend_alc_id": 7, "was_closed": 0, "old_remarks": None, "old_alloc_qty": 10,
                                          "new_alloc_qty": 6, "is_closed_now": False, "alloc_cut": 4, "qty": 4}], None),
    ("ADHOC_CLOSE", "2026-11-06 11:00", [{"pend_alc_id": 9, "was_closed": 0, "old_remarks": None}], "2026-11-06 12:00"),
    ("DO", "2026-11-06 09:00", [{"pend_alc_id": 2, "qty_added": 8, "was_just_closed": True}], None),
]


@pytest.fixture
def conn(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (PA, OPS):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""
        CREATE TABLE {PA} (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL,
            CLR NVARCHAR(20) NULL, ALLOC_MODE NVARCHAR(10) NOT NULL DEFAULT 'AUTO',
            SOURCE NVARCHAR(20) NOT NULL DEFAULT 'AUTO', ALLOC_TYPE NVARCHAR(10) NULL,
            ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
            PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL,
            LAST_BDC_AT DATETIME NULL, DO_NUMBER NVARCHAR(100) NULL, DO_UPLOADED_AT DATETIME NULL,
            LAST_DO_AT DATETIME NULL, IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) NULL)"""))
    keep.execute(text(f"""
        CREATE TABLE {OPS} (
            OP_ID BIGINT IDENTITY(1,1) PRIMARY KEY, OP_TYPE NVARCHAR(20) NOT NULL, OP_KEY NVARCHAR(100) NOT NULL,
            OP_DATE DATETIME NOT NULL, PAYLOAD NVARCHAR(MAX) NOT NULL, REVERTED_AT DATETIME NULL)"""))
    for s, src, st, mc, ga, clr, art, aq, dq, at, dat, closed, typ in LEDGER:
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                ARTICLE_NUMBER, ALLOC_QTY, DO_QTY, APPROVED_AT, LAST_DO_AT, DO_UPLOADED_AT,
                                IS_CLOSED, ALLOC_TYPE)
                              VALUES (:s, 'DH24', :src, :st, :mc, :ga, :clr, :art, :aq, :dq, :at, :dat, :dat, :c, :t)"""),
                     dict(s=s, src=src, st=st, mc=mc, ga=ga, clr=clr, art=art, aq=aq, dq=dq, at=at, dat=dat,
                          c=closed, t=typ))
    for typ, at, upd, rev in OPS_ROWS:
        keep.execute(text(f"""INSERT INTO {OPS} (OP_TYPE, OP_KEY, OP_DATE, PAYLOAD, REVERTED_AT)
                              VALUES (:t, 'K', :at, :p, :rev)"""),
                     dict(t=typ, at=at, p=json.dumps({"reason": "x", "pend_updates": upd}), rev=rev))
    monkeypatch.setattr(T, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(T, "OPERATIONS_TABLE", OPS)
    c = e.connect()
    yield c
    c.close()
    for t in (PA, OPS):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _rows(out):
    return T.row_dicts(out)


def _by(out, *key):
    rows = _rows(out)
    for r in rows:
        if tuple(r.get(f"k{i + 1}") for i in range(len(key))) == key:
            return r
    raise AssertionError(f"no row {key} in {[(r.get('k1'), r.get('k2')) for r in rows]}")


def test_totals_and_daily_series(conn):
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY")
    t = out["totals"]
    assert (t["opening"], t["alloc"], t["do"], t["closed"], t["closing"]) == (26, 21, 8, 13, 26)
    assert t["rows_pend"] == 5 and t["keys"] == 2 and t["change"] == 0
    assert [b["label"] for b in out["buckets"]] == ["05-Nov", "06-Nov", "07-Nov", "08-Nov"]
    assert [(s["alloc"], s["do"], s["closed"], s["pend_end"]) for s in out["series"]] == [
        (11, 0, 0, 37), (3, 8, 3, 29), (0, 0, 10, 19), (7, 0, 0, 26)]


def test_per_key_trend_age_and_oldest(conn):
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY")
    mc1, mc2 = _by(out, "MC1"), _by(out, "MC2")
    assert (mc1["opening"], mc1["alloc"], mc1["do"], mc1["closed"], mc1["closing"]) == (8, 14, 8, 6, 8)
    assert mc1["t_pend"] == [19, 14, 8, 8]
    assert mc1["t_alloc"] == [11, 3, 0, 0] and mc1["t_do"] == [0, 8, 0, 0] and mc1["t_closed"] == [0, 0, 6, 0]
    assert (mc1["age_1"], mc1["age_3"], mc1["age_7"], mc1["age_8"], mc1["rows_pend"]) == (0, 8, 0, 0, 2)
    assert (mc2["opening"], mc2["alloc"], mc2["closed"], mc2["closing"]) == (18, 7, 7, 18)
    assert (mc2["age_1"], mc2["age_7"], mc2["rows_pend"]) == (7, 11, 3)
    assert mc2["oldest"].startswith("2026-11-04 10:00")
    # largest pending at the end first
    assert [r["k1"] for r in _rows(out)] == ["MC2", "MC1"]


def test_closing_matches_open_pending_over_all_history(conn):
    out = T.build_trend(conn, D(2026, 11, 1), D(2026, 11, 10), "MAJ_CAT", "DAY")
    t = out["totals"]
    # open rows today: 3 (5) + 6 (7) + 7 (6) + 8 (9) + 9 (5) — 10 shipped on 10-Nov
    assert t["opening"] == 0 and t["closing"] == 32 and t["rows_pend"] == 5
    assert t["alloc"] == 10 + 8 + 5 + 6 + 4 + 7 + 10 + 9 + 5 + 3   # approved qty, the cut row before its cut
    assert t["do"] == 10 + 8 + 1 + 3 and t["closed"] == 6 + 3 + 4


def test_levels_filters_and_buckets(conn):
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "ST_OPT", "DAY")
    assert out["key_cols"] == ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]
    r = _by(out, "V003", "MC2", "G3", "C1")
    assert (r["opening"], r["closed"], r["closing"]) == (10, 4, 6)
    grt = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY", {"alloc_type": "GRT"})
    assert (grt["totals"]["opening"], grt["totals"]["alloc"], grt["totals"]["closing"]) == (0, 7, 7)
    v2 = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "ST_VAR_ART", "DAY", {"st_cd": "V002"})
    t = v2["totals"]
    assert (t["opening"], t["alloc"], t["closed"], t["closing"], t["keys"]) == (3, 6, 9, 0, 2)
    src = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "VAR_ART", "DAY", {"src_rdc": "DW01"})
    assert src["totals"]["alloc"] == 7 and _by(src, "MC2", "G2", "C1", "A3")["closing"] == 7
    wk = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "WEEK")
    assert [b["label"] for b in wk["buckets"]] == ["05-Nov – 08-Nov"] and wk["buckets"][0]["b"] == "2026-11-02"
    assert _by(wk, "MC1")["t_pend"] == [8] and wk["series"][0]["pend_end"] == 26
    mo = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "MONTH")
    assert [b["label"] for b in mo["buckets"]] == ["Nov-26 (5–8)"] and mo["totals"]["closing"] == 26


def test_option_level_drills_store_wise(conn):
    assert T.MAIN_LEVELS == ("MAJ_CAT", "OPT", "VAR_ART")
    assert [T.NEXT_LEVEL[l] for l in T.MAIN_LEVELS] == ["ST_MAJ_CAT", "ST_OPT", "ST_VAR_ART"]
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "OPT", "DAY")
    assert out["key_cols"] == ["MAJ_CAT", "GEN_ART_NUMBER", "CLR"] and out["next_level"] == "ST_OPT"
    r = _by(out, "MC2", "G3", "C1")          # rows 7 (cut 4 on 07) + 9 (its close reverted)
    assert (r["opening"], r["closed"], r["closing"], r["rows_pend"]) == (15, 4, 11, 2)
    assert out["totals"]["closing"] == 26
    st = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "ST_OPT", "DAY",
                       {"maj_cat": "MC2", "gen_art": "G3", "clr": "C1"})
    assert {(r["k1"], r["closing"]) for r in _rows(st)} == {("V003", 6), ("V004", 5)}


def test_filter_values_cascade(conn):
    out = T.filter_values(conn, D(2026, 11, 5), D(2026, 11, 8), {})
    f = out["fields"]
    assert f["src_rdc"]["values"] == [["DH24", 7, 19], ["DW01", 1, 7]]
    assert f["st_cd"]["values"] == [["V001", 4, 15], ["V002", 2, 0], ["V003", 1, 6], ["V004", 1, 5]]
    assert f["alloc_type"]["values"] == [["FRESH", 7, 19], ["GRT", 1, 7]]
    assert f["source"]["values"] == [["AUTO", 8, 26]] and not f["st_cd"]["capped"]
    # a list counts the rows the OTHER filters leave, never its own
    dw = T.filter_values(conn, D(2026, 11, 5), D(2026, 11, 8), {"src_rdc": "DW01"})["fields"]
    assert dw["src_rdc"]["values"] == [["DH24", 7, 19], ["DW01", 1, 7]]
    assert dw["st_cd"]["values"] == [["V001", 1, 7]] and dw["maj_cat"]["values"] == [["MC2", 1, 7]]
    both = T.filter_values(conn, D(2026, 11, 5), D(2026, 11, 8), {"src_rdc": "DW01", "st_cd": "V001"})["fields"]
    assert both["src_rdc"]["values"] == [["DH24", 3, 8], ["DW01", 1, 7]]
    assert both["st_cd"]["values"] == [["V001", 1, 7]]
    # VAR_ART / GEN_ART are cut to the ones with the most pending at the end
    cut = T.filter_values(conn, D(2026, 11, 5), D(2026, 11, 8), {}, cap=2)["fields"]["article"]
    assert cut["values"] == [["A3", 2, 7], ["A4", 1, 6]] and cut["total"] == 5 and cut["capped"]


def test_max_keys_keeps_totals(conn):
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "ST_VAR_ART", "DAY", max_keys=2)
    assert out["truncated"] and out["table"]["n"] == 2 and out["keys_total"] > 2
    assert out["totals"]["closing"] == 26
    # by default every row is sent (user 2026-11-20: "NEED COMPLETE DATA")
    full = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "ST_VAR_ART", "DAY")
    assert not full["truncated"] and full["table"]["n"] == full["keys_total"] == out["keys_total"]


def test_rows_sent_column_wise(conn):
    _set_ways(conn)
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY")
    w = T.emit_rows(out, "PEND")
    assert w["n"] == 2 and w["keys"] == [["MC2", "MC1"]] and w["closing"] == [18, 8] and w["opening"] == [18, 8]
    assert w["trend"][4:8] == [19, 14, 8, 8]                 # MC1, the 2nd row: 4 values per row
    ways = out["ways"]
    # MC1 pends by three ways: the split per way adds up to its trend
    assert w["w1"][1] == -2
    split = {ways[x]: vals for x, vals in w["tw"]["1"]}
    assert split == {"AUTO TBL": [5, 5, 5, 5], "AUTO": [14, 6, 0, 0], "1SZ": [0, 3, 3, 3]}
    sz = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY", {"way": "1SZ"})
    one = T.emit_rows(sz, "ALLOC")
    assert one["n"] == 1 and one["trend"] == [0, 3, 0, 0] and sz["ways"][one["w1"][0]] == "1SZ" and one["tw"] == {}


def test_rows_view(conn):
    pend = T.trend_rows(conn, D(2026, 11, 5), D(2026, 11, 8), {}, which="PEND")
    assert pend["rows_total"] == 5 and pend["pend_end_total"] == 26
    assert {r["pend_alc_id"] for r in pend["rows"]} == {3, 6, 7, 9, 10}
    allr = {r["pend_alc_id"]: r for r in T.trend_rows(conn, D(2026, 11, 5), D(2026, 11, 8), {})["rows"]}
    assert set(allr) == {2, 3, 4, 5, 6, 7, 9, 10}
    assert allr[4]["status_code"] == "ADHOC_CLOSED" and allr[4]["status"] == "Adhoc closed"
    assert allr[4]["closed_at"].startswith("2026-11-07 14:00") and allr[4]["days"] == 2
    assert allr[2]["status_code"] == "SHIPPED" and allr[2]["closed_at"].startswith("2026-11-06 09:00")
    assert allr[7]["alloc_orig"] == 10 and allr[7]["cut"] == 4 and allr[7]["pend_end"] == 6
    assert allr[10]["status_code"] == "SHIPPED" and allr[10]["pend_end"] == 3     # shipped after To
    assert allr[10]["days"] == 2                                                 # to the end of To
    assert allr[9]["status_code"] == "OPEN" and allr[9]["pend_end"] == 5          # its adhoc close was reverted
    one = T.trend_rows(conn, D(2026, 11, 5), D(2026, 11, 8), {"st_cd": "V001", "article": "A1"})
    assert {r["pend_alc_id"] for r in one["rows"]} == {2, 10}


def _set_ways(conn):
    from sqlalchemy import text
    for i, src, mode in ((3, "AUTO", "TBL"), (7, "MANUAL", "MANUAL"), (10, "1SZ", "1SZ")):
        conn.execute(text(f"UPDATE {PA} SET SOURCE = :s, ALLOC_MODE = :m WHERE ID = :i"), dict(s=src, m=mode, i=i))


def test_split_by_way(conn):
    _set_ways(conn)
    out = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY")
    # known ways first in a fixed order, then the rest A–Z
    assert out["ways"] == ["AUTO TBL", "MANUAL", "1SZ", "AUTO", "AUTO GRT"]
    bw = out["totals"]["by_way"]
    assert (bw["AUTO GRT"]["alloc"], bw["AUTO GRT"]["closing"]) == (7, 7)
    assert (bw["MANUAL"]["opening"], bw["MANUAL"]["closed"], bw["MANUAL"]["closing"]) == (10, 4, 6)
    assert sum(w["closing"] for w in bw.values()) == out["totals"]["closing"] == 26
    mc1 = _by(out, "MC1")
    assert mc1["aw"] == {"AUTO TBL": 5, "AUTO": 6, "1SZ": 3}
    assert T.row_way_series(out, mc1["_i"], "ALLOC") == {"AUTO TBL": [5, 0, 0, 0], "AUTO": [6, 0, 0, 0], "1SZ": [0, 3, 0, 0]}
    pend = T.row_way_series(out, mc1["_i"], "PEND")
    assert pend == {"AUTO TBL": [5, 5, 5, 5], "AUTO": [14, 6, 0, 0], "1SZ": [0, 3, 3, 3]}
    assert [sum(v[i] for v in pend.values()) for i in range(4)] == mc1["t_pend"]
    assert out["series"][0]["ways"]["AUTO TBL"] == (5, 0, 0, 5)
    one = T.build_trend(conn, D(2026, 11, 5), D(2026, 11, 8), "MAJ_CAT", "DAY", {"way": "1sz"})
    assert (one["totals"]["alloc"], one["totals"]["closing"]) == (3, 3)
    vals = T.filter_values(conn, D(2026, 11, 5), D(2026, 11, 8), {})["fields"]["way"]["values"]
    assert [v[0] for v in vals] == ["1SZ", "AUTO", "AUTO GRT", "AUTO TBL", "MANUAL"]


def test_rows_filter_sort_over_every_row(conn):
    d0, d1 = D(2026, 11, 5), D(2026, 11, 8)
    ids = lambda out: [r["pend_alc_id"] for r in out["rows"]]   # noqa: E731
    mc2 = T.trend_rows(conn, d0, d1, {}, col_filters={"maj_cat": {"sel": ["MC2"]}})
    assert sorted(ids(mc2)) == [5, 6, 7, 9] and mc2["rows_total"] == 4 and mc2["totals"]["pend_end"] == 18
    # the sort runs before the cap: the 2 largest pending of all rows, not of the first 2
    top = T.trend_rows(conn, d0, d1, {}, max_rows=2, sort_key="pend_end", sort_dir="desc")
    assert ids(top) == [6, 7] and top["rows_total"] == 8 and top["truncated"]
    assert sorted(ids(T.trend_rows(conn, d0, d1, {}, col_filters={"pend_end": {"min": 5}}))) == [3, 6, 7, 9]
    assert sorted(ids(T.trend_rows(conn, d0, d1, {}, col_filters={"pend_end": {"min": 5, "minOp": ">"}}))) == [6, 7]
    assert ids(T.trend_rows(conn, d0, d1, {}, q="v004")) == [9]
    out = T.trend_rows(conn, d0, d1, {}, col_filters={"st_cd": {"sel": ["V001"], "mode": "out"}})
    assert sorted(ids(out)) == [4, 5, 7, 9]
    assert sorted(ids(T.trend_rows(conn, d0, d1, {}, col_filters={"status": {"sel": ["Adhoc closed"]}}))) == [4, 5]
    assert sorted(ids(T.trend_rows(conn, d0, d1, {}, col_filters={"session_id": {"q": "s3, s6"}}))) == [3, 4, 10]
    # value lists: each column over the rows the OTHER filters leave (second connection, alongside)
    c2 = conn.engine.connect()
    try:
        v = T.trend_rows(conn, d0, d1, {}, col_filters={"maj_cat": {"sel": ["MC2"]}}, with_values=True,
                         values_conn=c2)
    finally:
        c2.close()
    vals = v["values"]
    assert dict(zip(vals["st_cd"]["values"], vals["st_cd"]["counts"])) == {"V001": 1, "V002": 1, "V003": 1, "V004": 1}
    assert dict(zip(vals["maj_cat"]["values"], vals["maj_cat"]["counts"])) == {"MC1": 4, "MC2": 4}
    assert "7" in vals["pend_end"]["values"] and v["rows_total"] == 4 and v["totals"]["pend_end"] == 18
    with pytest.raises(T.TrendInputError):
        T.trend_rows(conn, d0, d1, {}, which="SOME")


@pytest.mark.parametrize("args, msg", [
    ((D(2026, 11, 9), D(2026, 11, 8), "MAJ_CAT", "DAY"), "is after To"),
    ((D(2026, 11, 5), D(2026, 11, 8), "STORE", "DAY"), "Level 'STORE'"),
    ((D(2026, 1, 1), D(2026, 11, 8), "MAJ_CAT", "DAY"), "pick Week or Month"),
    (("2026-13-01", D(2026, 11, 8), "MAJ_CAT", "DAY"), "is not a date"),
])
def test_bad_input(conn, args, msg):
    with pytest.raises(T.TrendInputError, match=msg):
        T.build_trend(conn, *args)


def test_filters_normalised():
    f = T.normalise_filters({"st_cd": "V002, V001,(blank)", "alloc_type": "grt,FRESH", "source": "1sz"})
    assert f["st_cd"] == ["", "V001", "V002"]
    assert f["alloc_type"] == ["FRESH", "GRT"] and f["source"] == ["1SZ"]
    with pytest.raises(T.TrendInputError, match="More than 1000 filter values"):
        T.normalise_filters({"article": ",".join(f"A{i}" for i in range(1001))})
