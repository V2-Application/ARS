"""
FA & CONS stock age notice (user 2026-11-27: "in case of stock older than day-1 than notification
about run and also suggest is this required or not").

  - stock_advice: old = older than stock_max_age_days (day-1); a Calculate is needed only when the
    source now has a newer stock DATE or Get Data reloaded it after the run; otherwise "no need to
    run yet" and which Get Data job is behind / failed;
  - bell_items: one notice per OLD stream, ID changes with run / source date / verdict;
  - stock_freshness on SQL Server (opt-in, ARS_TEST_MSSQL — scratch/dev SQL Server, never prod):
    the run in use, the sources' newest DATE and last Get Data load (UTC → IST).
"""
from __future__ import annotations

import os
import urllib.parse
from datetime import date, datetime, timedelta

import pytest

from app.services import facons_stock_service as S

TODAY = date(2026, 11, 27)


def _src(key, newest, loaded="2026-11-27T07:22:48", job=None, status="success", nxt="2026-11-28T07:10:00"):
    return {"key": key, "label": "store stock" if key == "STORE" else "warehouse stock",
            "table": "ET_STORE_STOCK" if key == "STORE" else "ET_MSA_STK", "newest_date": newest,
            "loaded_at": loaded, "job": job or ("STORE_STOCK" if key == "STORE" else "MSA_STOCK"),
            "last_status": status, "last_run_at": loaded, "next_run_at": nxt}


def _run(stream, store_date, calc_at, seq=83):
    age = (TODAY - date.fromisoformat(store_date)).days if store_date else None
    return {"stream": stream, "sequence_id": seq, "store_date": store_date, "msa_date": store_date,
            "calculated_at": calc_at, "age_days": age}


def test_old_run_with_newer_source_needs_a_run():
    # live 27-Nov: CONS run #83 on 19-Nov stock; Get Data loaded 26-Nov stock this morning
    a = S.stock_advice(_run("CONS", "2026-11-19", "2026-11-20T09:51:39"),
                       [_src("STORE", "2026-11-26"), _src("MSA", "2026-11-26")], 1, TODAY)
    assert a["old"] and a["run_needed"]
    assert a["title"] == "CONS stock is 8 days old (stock date 19-Nov-2026) — older than day-1"
    assert a["why"] == ("The source now has stock for 26-Nov-2026 (store stock and warehouse stock); "
                        "this run uses 19-Nov-2026 — Calculate CONS to use it.")
    # only the store side moved on → that side alone
    b = S.stock_advice(_run("CONS", "2026-11-19", "2026-11-20T09:51:39"),
                       [_src("STORE", "2026-11-26"), _src("MSA", "2026-11-19", loaded="2026-11-20T07:01:00")], 1, TODAY)
    assert b["run_needed"] and b["why"].startswith("The source now has stock for 26-Nov-2026 (store stock); this run uses 19-Nov-2026")


def test_old_run_but_source_not_newer_says_no_need_and_names_the_job():
    # Get Data stuck: the source still holds the run's own date; STORE_STOCK last run failed
    a = S.stock_advice(_run("FA", "2026-11-24", "2026-11-25T10:00:00", seq=84),
                       [_src("STORE", "2026-11-24", loaded="2026-11-25T07:20:00", status="failed"),
                        _src("MSA", "2026-11-24", loaded="2026-11-25T07:01:00")], 1, TODAY)
    assert a["old"] and not a["run_needed"]
    assert "still has stock for 24-Nov-2026 only" in a["why"] and "same figures" in a["why"]
    assert "Newer stock has to come from Get Data first" in a["why"]
    assert "STORE_STOCK last loaded 25-Nov 07:20 (last run FAILED" in a["why"] and "MSA_STOCK" in a["why"]


def test_old_run_reloaded_with_the_same_date_is_not_a_reason_to_run():
    # Get Data ran every morning but the stock upstream is stuck on 24-Nov
    a = S.stock_advice(_run("FA", "2026-11-24", "2026-11-25T10:00:00", seq=84),
                       [_src("STORE", "2026-11-24"), _src("MSA", "2026-11-24", loaded="2026-11-27T07:01:00")], 1, TODAY)
    assert a["old"] and not a["run_needed"]
    assert "Get Data loaded it again (STORE_STOCK 27-Nov 07:22; MSA_STOCK 27-Nov 07:01)" in a["why"]
    assert "has not moved on" in a["why"]


def test_fresh_run_reloaded_after_calc_needs_a_run_but_is_not_old():
    # FA calculated 06:00 on day-1 stock; Get Data reloaded the same date at 07:22 → figures may differ
    a = S.stock_advice(_run("FA", "2026-11-26", "2026-11-27T06:00:00"),
                       [_src("STORE", "2026-11-26"), _src("MSA", "2026-11-26", loaded="2026-11-27T07:01:00")], 1, TODAY)
    assert not a["old"] and a["run_needed"]
    assert "Get Data reloaded the store stock (ET_STORE_STOCK) on 27-Nov 07:22" in a["why"]


def test_fresh_run_after_the_load_needs_nothing():
    # the user's screen 27-Nov: FA #84 calculated 10:39 on 26-Nov stock, after the 07:xx loads
    a = S.stock_advice(_run("FA", "2026-11-26", "2026-11-27T10:39:42", seq=84),
                       [_src("STORE", "2026-11-26"), _src("MSA", "2026-11-26", loaded="2026-11-27T07:01:07")], 1, TODAY)
    assert not a["old"] and not a["run_needed"]
    assert a["title"] == "FA stock is 1 day old (stock date 26-Nov-2026)"


def test_no_run_and_max_age_zero():
    a = S.stock_advice({"stream": "FA", "sequence_id": None, "age_days": None}, [_src("STORE", "2026-11-26")], 1, TODAY)
    assert a["old"] and a["run_needed"] and "no FA stock run yet" in a["why"]
    b = S.stock_advice(_run("FA", "2026-11-26", "2026-11-27T10:39:42"), [_src("STORE", "2026-11-26")], 0, TODAY)
    assert b["old"] and b["limit"] == "today" and b["title"].endswith("older than today")


def test_bell_items_only_old_streams(monkeypatch):
    items = [S.stock_advice(_run("FA", "2026-11-26", "2026-11-27T10:39:42", seq=84),
                            [_src("STORE", "2026-11-26"), _src("MSA", "2026-11-26")], 1, TODAY),
             S.stock_advice(_run("CONS", "2026-11-19", "2026-11-20T09:51:39"),
                            [_src("STORE", "2026-11-26"), _src("MSA", "2026-11-26")], 1, TODAY)]
    fr = {"items": items, "sources": [_src("STORE", "2026-11-26")], "checked_at": "2026-11-27T10:45:00"}
    monkeypatch.setattr(S, "stock_freshness", lambda force=False: fr)
    out = S.bell_items()
    assert [x["ID"] for x in out] == ["facons-stock-CONS-83-2026-11-26-1"]
    x = out[0]
    assert x["KIND"] == "notice" and x["RUN_NEEDED"] and x["LINK"] == "/fa-cons/stock?stream=CONS"
    assert x["MESSAGE"].startswith("Run needed — ") and x["AT"] == "2026-11-27 07:22"


# ── SQL Server (opt-in) ───────────────────────────────────────────────────────
DSN = os.getenv("ARS_TEST_MSSQL")
sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
T = {"SEQ_TBL": "##fs_seq", "STOCK_TBL": "##fs_stock", "MSA_TBL": "##fs_msa", "SETTING_TBL": "##fs_set",
     "GD_RUN_TBL": "##fs_gdrun", "GD_JOB_TBL": "##fs_gdjob"}
SRC = {"STORE": ("##fs_src_store", "##fs_src_store"), "MSA": ("##fs_src_msa", "##fs_src_msa_vw")}


@pytest.fixture
def eng(monkeypatch):
    pytest.importorskip("pyodbc")
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    names = list(T.values()) + [n for pair in SRC.values() for n in pair]

    def drop():
        for t in dict.fromkeys(names):
            keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    drop()
    ddl = {
        T["SEQ_TBL"]: "sequence_id INT, stream NVARCHAR(10), store_date DATE, msa_date DATE, created_at DATETIME2, in_use BIT",
        T["STOCK_TBL"]: "sequence_id INT", T["MSA_TBL"]: "sequence_id INT",
        T["SETTING_TBL"]: "k NVARCHAR(60), v NVARCHAR(200)",
        T["GD_RUN_TBL"]: "RUN_ID INT, JOB_NAME NVARCHAR(60), TARGET_TABLE NVARCHAR(128), STATUS NVARCHAR(20), "
                         "STARTED_AT DATETIME2, COMPLETED_AT DATETIME2",
        T["GD_JOB_TBL"]: "JOB_ID INT, JOB_NAME NVARCHAR(60), TARGET_TABLE NVARCHAR(128), NEXT_RUN_AT DATETIME2, ENABLED BIT",
        SRC["STORE"][0]: "[DATE] DATETIME2, QTY INT", SRC["MSA"][0]: "[DATE] DATETIME2, QTY INT",
        SRC["MSA"][1]: "[DATE] DATETIME2, QTY INT",
    }
    for t, cols in ddl.items():
        keep.execute(text(f"CREATE TABLE {t} ({cols})"))
    for k, v in T.items():
        monkeypatch.setattr(S, k, v)
    srcs = [dict(S.SLOC_SOURCES[0], discover=SRC["STORE"][0], stock=SRC["STORE"][1]),
            dict(S.SLOC_SOURCES[1], discover=SRC["MSA"][0], stock=SRC["MSA"][1])]
    monkeypatch.setattr(S, "SLOC_SOURCES", srcs)
    monkeypatch.setattr(S, "data_engine", e)
    monkeypatch.setattr(S, "ensure_once", lambda: None)
    import app.core.ist_time as ist
    monkeypatch.setattr(ist, "stored_offset", lambda part: timedelta(hours=5, minutes=30))   # GD times stored UTC
    S._fresh_cache["val"] = None
    S._src_date_cache.clear()
    yield e
    S._fresh_cache["val"] = None
    S._src_date_cache.clear()
    drop()
    keep.close()


def _q(e, sql_, **p):
    from sqlalchemy import text
    with e.begin() as c:
        r = c.execute(text(sql_), p)
        return r.fetchall() if r.returns_rows else None


def _seed(e, src_days_ago: int):
    today = _q(e, "SELECT CAST(SYSDATETIME() AS DATE)")[0][0]
    d = lambda n: today - timedelta(days=n)                           # noqa: E731
    # FA run on 3-day-old stock (old); CONS run on day-1 stock, calculated after today's load
    _q(e, f"INSERT INTO {T['SEQ_TBL']} VALUES (84,'FA',:a,:a,:ca,1), (83,'CONS',:b,:b,:cb,1), (82,'FA',:c,:c,:cc,0)",
       a=d(3), ca=datetime.combine(d(2), datetime.min.time()) + timedelta(hours=10),
       b=d(1), cb=datetime.combine(today, datetime.min.time()) + timedelta(hours=10),
       c=d(9), cc=datetime.combine(d(8), datetime.min.time()))
    _q(e, f"INSERT INTO {T['STOCK_TBL']} VALUES (84), (83)")
    _q(e, f"INSERT INTO {T['MSA_TBL']} VALUES (84), (83)")
    for t in (SRC["STORE"][0], SRC["MSA"][0], SRC["MSA"][1]):
        _q(e, f"INSERT INTO {t} VALUES (:d, 5), (:o, 7)", d=d(src_days_ago), o=d(src_days_ago + 2))
    # Get Data (UTC until the IST switch): STORE_STOCK loaded today 01:52 (= 07:22 IST), the run before
    # failed; MSA_STOCK loaded today 01:31 (= 07:01 IST)
    at = lambda day, h, m: datetime.combine(day, datetime.min.time()) + timedelta(hours=h, minutes=m)   # noqa: E731
    _q(e, f"INSERT INTO {T['GD_RUN_TBL']} VALUES (499,'STORE_STOCK',:t,'success',:s,:c), "
          f"(498,'STORE_STOCK',:t,'failed',:s0,NULL), (496,'MSA_STOCK',:m,'success',:ms,:mc)",
       t=SRC["STORE"][0], s=at(today, 1, 40), c=at(today, 1, 52), s0=at(d(1), 1, 40),
       m=SRC["MSA"][0], ms=at(today, 1, 30), mc=at(today, 1, 31))
    _q(e, f"INSERT INTO {T['GD_JOB_TBL']} VALUES (41,'STORE_STOCK',:t,:n,1), (38,'MSA_STOCK',:m,:n2,1)",
       t=SRC["STORE"][0], n=at(today + timedelta(days=1), 1, 40), m=SRC["MSA"][0], n2=at(today + timedelta(days=1), 1, 30))
    return today


@sql
def test_freshness_on_sql_server_newer_source(eng):
    today = _seed(eng, src_days_ago=1)
    fr = S.stock_freshness(force=True)
    by = {x["stream"]: x for x in fr["items"]}
    assert by["FA"]["sequence_id"] == 84 and by["FA"]["old"] and by["FA"]["run_needed"]
    assert by["CONS"]["sequence_id"] == 83 and not by["CONS"]["old"] and not by["CONS"]["run_needed"]
    store = fr["sources"][0]
    assert store["newest_date"] == (today - timedelta(days=1)).isoformat()
    assert store["job"] == "STORE_STOCK" and store["last_status"] == "success"
    assert store["loaded_at"].endswith("07:22:00")                      # 01:52 UTC + 5:30
    assert store["next_run_at"].endswith("07:10:00")
    assert fr["sources"][1]["job"] == "MSA_STOCK" and fr["sources"][1]["loaded_at"].endswith("07:01:00")
    assert [x["ID"].split("-")[2] for x in S.bell_items()] == ["FA"]


@sql
def test_source_without_get_data_job_reads_the_table_time(eng):
    _seed(eng, src_days_ago=1)
    _q(eng, f"DELETE FROM {T['GD_RUN_TBL']} WHERE JOB_NAME='MSA_STOCK'")
    _q(eng, f"DELETE FROM {T['GD_JOB_TBL']} WHERE JOB_NAME='MSA_STOCK'")
    made = _q(eng, "SELECT create_date FROM sys.tables WHERE name=:t", t=SRC["MSA"][0])[0][0]
    msa = S.stock_freshness(force=True)["sources"][1]
    assert msa["job"] is None and msa["last_status"] is None
    assert msa["loaded_at"][:19] == made.isoformat()[:19]


@sql
def test_freshness_on_sql_server_source_not_newer(eng):
    _seed(eng, src_days_ago=3)                                          # Get Data did not bring newer stock
    fr = S.stock_freshness(force=True)
    fa = {x["stream"]: x for x in fr["items"]}["FA"]
    assert fa["old"] and not fa["run_needed"]
    assert "Newer stock has to come from Get Data first" in fa["why"] and "STORE_STOCK last loaded" in fa["why"]
    assert S.bell_items()[0]["MESSAGE"].startswith("No need to run yet — ")
