"""
FA & CONS MBQ Master (user 2026-11-30: "instead of delete inactive and mbq_q convert into 0 and not show in this
page so that history maintained"; "store code not accept len < or > 4"): an MBQ row is never deleted — it is made
inactive (MBQ_Q 0, hidden, INACTIVE event with the old qty and the reason); saving / uploading it again makes it
active (REACTIVATE). SQL opt-in (ARS_TEST_MSSQL — scratch/dev SQL Server, never prod); every table is a ## copy.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import facons_mbq_service as M

DSN = os.getenv("ARS_TEST_MSSQL")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
T = {"MBQ": "##mi_mbq", "HIST": "##mi_hist", "SESS": "##mi_sess", "MASTER": "##mi_master"}
ATTRS = {"div": "CO", "sub_div": "CO_RET PACK", "maj_cat": "CO_CARRY_BAG-PAPER", "sz": "A", "desc": "PAPER BAG"}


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
        monkeypatch.setattr(M, k, v)
    monkeypatch.setattr(M, "data_engine", e)
    monkeypatch.setattr(M, "_ENSURED", False)
    monkeypatch.setattr(M, "_attach_persisted_stock", lambda conn, out: None)      # no stock tables here
    keep.execute(text(f"CREATE TABLE {T['MASTER']} (ST_CD NVARCHAR(20), ST_NM NVARCHAR(60), RDC NVARCHAR(10), HUB NVARCHAR(10), "
                      f"OP_DT DATETIME, ST_STATUS NVARCHAR(10))"))
    keep.execute(text(f"INSERT INTO {T['MASTER']} VALUES ('HA10','STORE','DH24','H1','2020-01-01','OLD')"))
    M.ensure_tables()
    yield e
    drop()
    keep.close()


def _q(e, s, **p):
    from sqlalchemy import text
    with e.connect() as c:
        return c.execute(text(s), p).fetchall()


def test_inactivate_keeps_the_row_and_its_history_then_reactivate(eng):
    M.save_mbq("CONS", "HA10", "1233050540", 800, remarks="initial", attrs=ATTRS, user="planner")
    M.save_mbq("CONS", "HA10", "1233050541", 50, remarks="initial", attrs=ATTRS, user="planner")
    rid = next(r["id"] for r in M.list_mbq() if r["ref_art"] == "1233050540")
    with pytest.raises(ValueError, match="mandatory"):
        M.inactivate_mbq(rid, user="planner", reason="  ")
    res = M.inactivate_mbq(rid, user="planner", reason="ref discontinued")
    assert res["old_mbq"] == 800
    # the row stays — inactive, MBQ_Q 0 — but leaves the page and the totals
    assert _q(eng, f"SELECT CAST(is_active AS INT), mbq_q, inactive_by FROM {T['MBQ']} WHERE id=:i", i=rid)[0] == (0, 0.0, "planner")
    assert [r["ref_art"] for r in M.list_mbq()] == ["1233050541"]
    s = M.summary()
    assert (s["rows"], s["total_mbq"], s["inactive"]) == (1, 50.0, 1)
    ev = M.list_history("HA10", "1233050540")[0]
    assert (ev["action"], ev["old_mbq"], ev["new_mbq"], ev["reason"]) == ("INACTIVE", 800.0, 0.0, "ref discontinued")
    assert M.change_review()["summary"]["inactivated"] == 1
    with pytest.raises(ValueError, match="already inactive"):
        M.inactivate_mbq(rid, user="planner", reason="again please")
    assert M.delete_mbq is not None and M.delete_mbq.__doc__.startswith("Kept for callers")   # the old name inactivates too
    # saved again → active, REACTIVATE 0 → 600
    M.save_mbq("CONS", "HA10", "1233050540", 600, attrs=ATTRS, user="planner")
    assert sorted(r["ref_art"] for r in M.list_mbq()) == ["1233050540", "1233050541"]
    ev = M.list_history("HA10", "1233050540")[0]
    assert (ev["action"], ev["old_mbq"], ev["new_mbq"]) == ("REACTIVATE", 0.0, 600.0)
    assert _q(eng, f"SELECT CAST(is_active AS INT), inactive_by FROM {T['MBQ']} WHERE id=:i", i=rid)[0] == (1, None)


def test_store_code_is_four_characters(eng):
    for bad in ("HA1", "HA100", "ST-CD-023"):
        with pytest.raises(ValueError, match="exactly 4 characters"):
            M.save_mbq("CONS", bad, "1233050540", 10, attrs=ATTRS, user="planner")
