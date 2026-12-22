"""
FA & CONS Store Master (user 2026-11-30): "I need a separate store master as like BDC schedule and
validate from master store as is … CONS only alloc if X days balance from OP date. X days variable and
configurable"; later "instead of act/in update 0/1 and not required separate for FA and CONS" and
"store code not accept len < or > 4".

  - store_ok: ACTIVE 1, in the store master with an RDC; CONS for a UPC store only from X days before its
    opening date (the store's own CONS days, else the setting); OLD stores not held back;
  - Allocation leaves out the stores the rule keeps out and says why (_left_out);
  - store codes are exactly 4 characters;
  - on SQL Server (opt-in, ARS_TEST_MSSQL — scratch/dev SQL Server, never prod): FULL OUTER JOIN with
    the store master (OK / EXTRA / MISSING, master fields as they are), save_rows (rights, history
    per field, all-or-nothing), the upload, the setting.
"""
from __future__ import annotations

import io
import os
import urllib.parse
from datetime import date, timedelta

import pandas as pd
import pytest

from app.services import facons_alloc_service as A
from app.services import facons_store_list_service as L

TODAY = date(2026, 11, 30)


def _row(**k):
    r = {"check": "OK", "rdc": "DH24", "status": "UPC", "is_active": 1, "op_dt": "2026-12-11", "cons_days": None}
    r.update(k)
    return r


def test_cons_only_within_x_days_before_opening():
    ok, why = L.store_ok(_row(), "CONS", TODAY, 10)              # opens in 11 days, X = 10
    assert not ok and why == "opens 11-Dec-2026 (11 days away) — CONS from 01-Dec-2026 (10 days before opening)"
    assert L.store_ok(_row(), "CONS", TODAY + timedelta(days=1), 10) == (True, None)     # 10 days away
    assert L.store_ok(_row(), "FA", TODAY, 10) == (True, None)                           # FA not held back
    assert L.store_ok(_row(cons_days=15), "CONS", TODAY, 10) == (True, None)             # the store's own X
    assert not L.store_ok(_row(cons_days=0), "CONS", TODAY, 10)[0]
    assert L.store_ok(_row(op_dt="2026-11-20"), "CONS", TODAY, 10) == (True, None)       # date passed, still UPC
    assert L.store_ok(_row(status="OLD", op_dt=None), "CONS", TODAY, 10) == (True, None)  # opened store


def test_active_master_and_rdc():
    assert L.store_ok(_row(is_active=0), "FA", TODAY, 10) == (False, "store is set 0 (inactive)")
    assert L.store_ok(_row(is_active=0, status="OLD"), "CONS", TODAY, 10) == (False, "store is set 0 (inactive)")
    assert L.store_ok(_row(check="EXTRA"), "FA", TODAY, 10) == (False, "not in the store master")
    assert L.store_ok(_row(check="MISSING"), "FA", TODAY, 10)[1] == "not added to the FA & CONS store master"
    assert L.store_ok(_row(rdc=None), "FA", TODAY, 10) == (False, "no RDC in the store master")
    assert L.store_ok(_row(op_dt=None), "CONS", TODAY, 10) == (False, "no opening date in the store master")


def test_allocation_left_out_with_why():
    def s(st, **k):
        r = _row(st_cd=st, st_nm=st, **k)
        r["fa_ok"], r["fa_why"] = L.store_ok(r, "FA", TODAY, 10)
        r["cons_ok"], r["cons_why"] = L.store_ok(r, "CONS", TODAY, 10)
        return r
    listed = [s("S1"), s("S2", status="OLD"), s("S3", is_active=0), s("S4", check="EXTRA", status="NOT IN MASTER", rdc=None),
              s("S5", rdc=None)]
    mbq = [{"stream": st_, "st_cd": c, "maj_cat": "M"} for c in ("S1", "S2", "S3", "S4", "S5") for st_ in ("FA", "CONS")]
    picked = A._scoped_stores("ALL", listed=listed)
    assert [p["st_cd"] for p in picked] == ["S1", "S2", "S3"]
    out = {(x["stream"], x["st_cd"]): x["code"] for x in A._left_out(listed, picked, mbq, ["FA", "CONS"], "ALL", None, None, set())}
    assert out == {("CONS", "S1"): "CONS_LATER", ("FA", "S3"): "INACTIVE", ("CONS", "S3"): "INACTIVE", ("FA", "S4"): "NOT_IN_MASTER",
                   ("CONS", "S4"): "NOT_IN_MASTER", ("FA", "S5"): "NO_RDC", ("CONS", "S5"): "NO_RDC"}
    # scope OLD: the UPC / not-in-master stores were chosen away — not reported
    picked_old = A._scoped_stores("OLD", listed=listed)
    assert A._left_out(listed, picked_old, mbq, ["FA", "CONS"], "OLD", None, None, set()) == []


def test_norm_row_checks():
    assert L._norm_row({"st_cd": " hp12 ", "is_active": "0", "cons_days": "15"}) == \
        {"st_cd": "HP12", "is_active": 0, "cons_days": 15}
    assert L._norm_row({"st_cd": "HP12", "is_active": 1.0})["is_active"] == 1
    assert L._norm_row({"st_cd": "HP12", "cons_days": ""})["cons_days"] is None
    for bad, msg in (({"is_active": "MAYBE"}, "1 or 0"), ({"cons_days": "1.5"}, "whole number"),
                     ({"cons_days": 400}, "0 to 365"), ({"st_cd": ""}, "required"),
                     ({"st_cd": "ST-CD-023"}, "exactly 4 characters"), ({"st_cd": "HP1"}, "exactly 4 characters")):
        with pytest.raises(ValueError, match=msg):
            L._norm_row({"st_cd": "HP12", **bad})


# ── SQL Server (opt-in) ───────────────────────────────────────────────────────
DSN = os.getenv("ARS_TEST_MSSQL")
sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
T = {"LIST": "##sm_list", "HIST": "##sm_hist", "MASTER": "##sm_master", "MBQ": "##sm_mbq"}


@pytest.fixture
def eng(monkeypatch):
    pytest.importorskip("pyodbc")
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")

    def drop():
        for t in T.values():
            keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    drop()
    for k, v in T.items():
        monkeypatch.setattr(L, k, v)
    monkeypatch.setattr(L, "data_engine", e)
    monkeypatch.setattr(L, "_ENSURED", False)
    monkeypatch.setattr(L, "cons_days_default", lambda conn=None: 10)
    # the store list as it is on prod before this change (st_cd + remark only)
    keep.execute(text(f"CREATE TABLE {T['LIST']} (id INT IDENTITY(1,1) PRIMARY KEY, st_cd NVARCHAR(20) NOT NULL UNIQUE, "
                      f"remarks NVARCHAR(500) NULL, created_by NVARCHAR(100) NULL, created_at DATETIME NOT NULL DEFAULT GETDATE(), "
                      f"updated_at DATETIME NOT NULL DEFAULT GETDATE())"))
    keep.execute(text(f"CREATE TABLE {T['HIST']} (id INT IDENTITY(1,1) PRIMARY KEY, st_cd NVARCHAR(20) NOT NULL, "
                      f"action NVARCHAR(12) NOT NULL, status_at NVARCHAR(10) NULL, in_master BIT NULL, remarks NVARCHAR(500) NULL, "
                      f"changed_by NVARCHAR(100) NULL, changed_at DATETIME NOT NULL DEFAULT GETDATE())"))
    keep.execute(text(f"CREATE TABLE {T['MASTER']} (ST_CD NVARCHAR(20), ST_NM NVARCHAR(60), RDC NVARCHAR(10), HUB NVARCHAR(10), "
                      f"ST_STATUS NVARCHAR(10), OP_DT DATETIME, LISTING INT, MANUAL_ST_PRIORITY INT)"))
    keep.execute(text(f"CREATE TABLE {T['MBQ']} (stream NVARCHAR(10), st_cd NVARCHAR(20), ref_art NVARCHAR(30), is_active BIT DEFAULT 1)"))
    today = keep.execute(text("SELECT CAST(SYSDATETIME() AS DATE)")).scalar()
    d = lambda n: today + timedelta(days=n)                         # noqa: E731
    keep.execute(text(f"INSERT INTO {T['MASTER']} VALUES ('HJ08','OLD ONE','DH24','H1','OLD',:a,1,NULL), "
                      f"('HN82','NEW ONE','DW01','H2','UPC',:b,1,NULL), ('HX54','NOT ADDED','DH24','H1','UPC',:c,0,NULL)"),
                 {"a": d(-4000), "b": d(11), "c": d(3)})
    keep.execute(text(f"INSERT INTO {T['LIST']} (st_cd, created_by) VALUES ('HJ08','old'), ('HN82','old'), ('ST-CD-023','old')"))
    keep.execute(text(f"INSERT INTO {T['MBQ']} (stream, st_cd, ref_art, is_active) VALUES ('CONS','HN82','R1',1), ('FA','HN82','R2',1), "
                      f"('FA','HN82','R3',0), ('CONS','ST-CD-023','R1',1)"))
    yield e, today
    drop()
    keep.close()


def _q(e, sql_, **p):
    from sqlalchemy import text
    with e.begin() as c:
        r = c.execute(text(sql_), p)
        return r.fetchall() if r.returns_rows else None


@sql
def test_full_join_like_the_bdc_schedule(eng):
    e, today = eng
    res = L.list_master()
    by = {r["st_cd"]: r for r in res["items"]}
    assert {k: v["check"] for k, v in by.items()} == {"HJ08": "OK", "HN82": "OK", "ST-CD-023": "EXTRA", "HX54": "MISSING"}
    # the old rows got the new column with 1 (they keep getting FA and CONS, as before)
    assert by["HJ08"]["is_active"] == 1 and by["HX54"]["is_active"] is None
    # the store master's fields as they are
    assert (by["HN82"]["st_nm"], by["HN82"]["rdc"], by["HN82"]["hub"], by["HN82"]["listing"]) == ("NEW ONE", "DW01", "H2", 1)
    assert by["HN82"]["days_to_open"] == 11 and by["HN82"]["cons_from"] == (today + timedelta(days=1)).isoformat()
    assert by["HN82"]["fa_ok"] and not by["HN82"]["cons_ok"] and by["HN82"]["mbq_cons"] == 1
    assert by["HN82"]["mbq_fa"] == 1                                   # the inactive MBQ row R3 is not counted
    assert by["HJ08"]["cons_ok"] and by["ST-CD-023"]["fa_why"] == "not in the store master"
    assert [r["st_cd"] for r in L.list_stores()] == ["HJ08", "HN82", "ST-CD-023"]          # priority: older first
    assert [r["priority"] for r in L.list_stores()] == [1, 2, 3]


@sql
def test_save_rows_rights_history_and_all_or_nothing(eng):
    e, today = eng
    asked = []

    def require(action, st):
        asked.append((action, st))
        if action == "CREATE" and st == "HX99":
            raise PermissionError("no Add store right")

    res = L.save_rows([{"st_cd": "HN82", "cons_days": 12, "is_active": 1}, {"st_cd": "HX54", "is_active": 0}],
                      user="planner", require=require)
    assert res == {"added": 1, "changed": 1, "fields": 1, "rows": 2}
    assert ("EDIT", "HN82") in asked and ("CREATE", "HX54") in asked
    by = {r["st_cd"]: r for r in L.list_master()["items"]}
    assert by["HN82"]["cons_days"] == 12 and by["HN82"]["cons_ok"]          # its own 12 days: 11 away → allowed
    assert by["HX54"]["check"] == "OK" and by["HX54"]["is_active"] == 0 and not by["HX54"]["fa_ok"]
    hist = L.list_history("HN82")
    assert hist[0]["action"] == "CHANGE" and hist[0]["field"] == "CONS days" and hist[0]["old_value"] is None \
        and hist[0]["new_value"] == "12" and hist[0]["source"] == "PAGE" and hist[0]["changed_by"] == "planner"
    # a refused row stops the whole save
    with pytest.raises(PermissionError):
        L.save_rows([{"st_cd": "HJ08", "is_active": 0}, {"st_cd": "HX99"}], user="planner", require=require)
    assert {r["st_cd"]: r for r in L.list_master()["items"]}["HJ08"]["is_active"] == 1
    with pytest.raises(ValueError, match="1 or 0"):
        L.save_rows([{"st_cd": "HJ08", "is_active": "STOP"}], user="planner")
    with pytest.raises(ValueError, match="exactly 4 characters"):
        L.save_rows([{"st_cd": "HJ0812"}], user="planner")
    # nothing changed → nothing written, no right asked
    asked.clear()
    assert L.save_rows([{"st_cd": "HJ08", "is_active": 1}], user="planner", require=require)["changed"] == 0
    assert asked == []


@sql
def test_upload_and_remove(eng):
    e, today = eng
    buf = io.BytesIO()
    pd.DataFrame([{"ST_CD": "HN82", "ACTIVE": 0, "CONS_DAYS": 20},
                  {"ST_CD": "HX54", "ACTIVE": "", "CONS_DAYS": ""}]).to_excel(buf, index=False)
    res = L.ingest_upload(buf.getvalue(), user="planner")
    assert (res["added"], res["changed"], res["existing"], res["missing_in_master"]) == (1, 1, 1, [])
    by = {r["st_cd"]: r for r in L.list_master()["items"]}
    assert (by["HN82"]["is_active"], by["HN82"]["cons_days"]) == (0, 20)
    assert by["HX54"]["is_active"] == 1 and by["HX54"]["cons_days"] is None
    for bad in ({"ST_CD": "HJ08", "ACTIVE": "MAYBE"}, {"ST_CD": "HJ080", "ACTIVE": 1}):
        f = io.BytesIO()
        pd.DataFrame([bad]).to_excel(f, index=False)
        with pytest.raises(ValueError, match="Nothing saved"):
            L.ingest_upload(f.getvalue(), user="planner")
    with pytest.raises(ValueError, match="exactly 4 characters"):
        L.add_store("ST-CD-070", user="planner")
    L.delete_store(by["HX54"]["id"], user="planner")
    assert {r["st_cd"]: r for r in L.list_master()["items"]}["HX54"]["check"] == "MISSING"
    assert L.list_history("HX54")[0]["action"] == "REMOVE"


@sql
def test_sources_counts(eng):
    src = L.sources(None)
    assert src["own"]["rows"] == 3 and src["own"]["active"] == 3
    assert (src["store_master"]["rows"], src["store_master"]["extra"], src["store_master"]["missing"]) == (3, 1, 1)
    assert src["setting"] == {"cons_days_before_open": 10}
