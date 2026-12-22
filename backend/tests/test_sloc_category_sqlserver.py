"""
SLOC category list (ARS_SLOC_CATEGORY) on a REAL SQL Server: seed, add,
rename / move step, remove (refused while a SLOC uses it), and how saved
and Auto SLOCs resolve once a category is gone.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_sloc_category_sqlserver.py -v

Everything lives in session temp tables (#...) on one pinned connection: the
two table names are rewritten to #tables and the INFORMATION_SCHEMA checks
to tempdb lookups, so the module's own SQL runs unchanged otherwise.
"""
from __future__ import annotations

import os
import re
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import sloc_category as slc  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

TABLES = (slc.CAT_TABLE, slc.TABLE)


def _to_temp(sql: str) -> str:
    for t in TABLES:
        sql = re.sub(rf"(?<![#'\w]){t}\b", f"#{t}", sql)
        sql = sql.replace(f"INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{t}'",
                          f"tempdb.sys.objects WHERE object_id = OBJECT_ID('tempdb..#{t}')")
    sql = re.sub(r"INFORMATION_SCHEMA\.TABLES WHERE TABLE_NAME=\?",
                 "tempdb.sys.objects WHERE object_id = OBJECT_ID('tempdb..#' + ?)", sql)
    sql = re.sub(r"INFORMATION_SCHEMA\.COLUMNS WHERE TABLE_NAME=\? AND COLUMN_NAME='(\w+)'",
                 r"tempdb.sys.columns WHERE object_id = OBJECT_ID('tempdb..#' + ?) AND name = '\1'", sql)
    return sql


@pytest.fixture()
def conn():
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _rw(_c, _cur, statement, params, _ctx, _many):
        return _to_temp(statement), params

    with eng.connect() as c:
        from sqlalchemy import text
        c.execute(text(f"""CREATE TABLE {slc.TABLE} (
            id INT IDENTITY(1,1) PRIMARY KEY, sloc NVARCHAR(50) NOT NULL, kpi NVARCHAR(200) NULL,
            status NVARCHAR(20) NOT NULL DEFAULT 'Active', category NVARCHAR(30) NULL,
            created_at DATETIME NOT NULL DEFAULT GETDATE(), updated_at DATETIME NOT NULL DEFAULT GETDATE())"""))
        for s, cat in (("0001", None), ("HUB_PRD_Q", None), ("DH24_STO_QTY_Q", None), ("ADHOC", "STORE")):
            c.execute(text(f"INSERT INTO {slc.TABLE}(sloc,kpi,status,category) VALUES(:s,'STK','Active',:c)"),
                      {"s": s, "c": cat})
        yield c
    eng.dispose()


def _codes(c):
    return slc.codes_of(slc.load(c))


def test_built_ins_until_the_table_exists_then_seeded_once(conn):
    assert not slc.has_table(conn)
    assert _codes(conn)[:4] == ["PEND_ALC", "STO_DO", "RDC_PRD", "PTL"]      # no table → the built-ins
    slc.ensure_table(conn)
    slc.ensure_table(conn)                                                     # no second seed
    from sqlalchemy import text
    assert conn.execute(text(f"SELECT COUNT(*) FROM {slc.CAT_TABLE}")).scalar() == 9
    assert conn.execute(text(f"SELECT updated_by FROM {slc.CAT_TABLE} WHERE code='OTHER'")).scalar() == "seed"


def test_add_edit_remove(conn):
    slc.ensure_table(conn)
    k = slc.add(conn, "Hub DO", step=2, user="tester")
    assert k == {"code": "HUB_DO", "label": "Hub DO", "step": 2, "sort_order": 100}
    assert _codes(conn)[:3] == ["PEND_ALC", "STO_DO", "HUB_DO"]               # sits in step 2
    for bad in (dict(label="Hub DO"), dict(label="x", code="MBQ"), dict(label="x", code="Y", step=7)):
        with pytest.raises(ValueError):
            slc.add(conn, **bad)

    slc.edit(conn, "hub_do", "Hub DO (intra)", step=None, user="tester")
    k = next(x for x in slc.load(conn) if x["code"] == "HUB_DO")
    assert (k["label"], k["step"]) == ("Hub DO (intra)", None)
    with pytest.raises(LookupError):
        slc.edit(conn, "NOPE", "x")

    slc.remove(conn, "HUB_DO")                                                 # nobody uses it
    assert "HUB_DO" not in _codes(conn)
    with pytest.raises(LookupError):
        slc.remove(conn, "HUB_DO")


def test_remove_refused_while_used_saved_or_auto(conn):
    from sqlalchemy import text
    slc.ensure_table(conn)
    use = slc.usage(conn)
    assert use["STORE"] == [{"sloc": "0001", "source": "default"}, {"sloc": "ADHOC", "source": "saved"}]
    assert use["HUB_PRD"] == [{"sloc": "HUB_PRD_Q", "source": "default"}]
    with pytest.raises(ValueError, match="HUB_PRD_Q \\(auto\\)"):
        slc.remove(conn, "HUB_PRD")                                            # Auto SLOC lands on it
    with pytest.raises(ValueError, match="can't be removed"):
        slc.remove(conn, "OTHER")

    conn.execute(text(f"UPDATE {slc.TABLE} SET category='HUB_INT' WHERE sloc='HUB_PRD_Q'"))
    slc.remove(conn, "HUB_PRD")                                                # moved off → free
    slc.remove(conn, "TRANSIT")                                                # no 0099 row here
    codes = _codes(conn)
    assert "HUB_PRD" not in codes and "TRANSIT" not in codes
    # a new feed SLOC whose name rule pointed at a removed category gets OTHER
    assert slc.categories_for(conn, ["0099", "HUB_PRD_Q", "ADHOC"]) == {
        "0099": {"category": "OTHER", "source": "default"},
        "HUB_PRD_Q": {"category": "HUB_INT", "source": "saved"},
        "ADHOC": {"category": "STORE", "source": "saved"}}


def test_saved_code_not_on_the_list_falls_back_to_auto(conn):
    from sqlalchemy import text
    slc.ensure_table(conn)
    conn.execute(text(f"UPDATE {slc.TABLE} SET category='GONE' WHERE sloc='DH24_STO_QTY_Q'"))
    assert slc.categories_for(conn, ["DH24_STO_QTY_Q"])["DH24_STO_QTY_Q"] == {"category": "STO_DO", "source": "default"}


def test_upsert_matches_a_saved_sloc_whatever_the_case_and_takes_the_new_spelling(conn):
    """18-Nov-2026: saved 'LAST 30-DAYS_Sale_Q', the feed now sends 'LAST 30-DAYS_SALE_Q'."""
    from sqlalchemy import text
    from app.api.v1.endpoints.sloc_validation import _UPSERT, _upsert_params
    conn.execute(text(f"INSERT INTO {slc.TABLE}(sloc,kpi,status) VALUES('LAST 30-DAYS_Sale_Q','SALE','Inactive')"))
    conn.execute(text(_UPSERT), _upsert_params("LAST 30-DAYS_SALE_Q", "SALE", "Active", None))
    got = conn.execute(text(f"SELECT sloc, kpi, status FROM {slc.TABLE} WHERE sloc LIKE 'LAST%'")).fetchall()
    assert [tuple(r) for r in got] == [("LAST 30-DAYS_SALE_Q", "SALE", "Active")]   # one row, renamed


def test_upsert_stores_a_category_and_auto_as_null(conn):
    from sqlalchemy import text
    from app.api.v1.endpoints.sloc_validation import _UPSERT, _upsert_params
    conn.execute(text(_UPSERT), _upsert_params("0001", "STK", "Active", "STORE"))
    conn.execute(text(_UPSERT), _upsert_params("HUB_PRD_Q", "STK", "Active", ""))
    conn.execute(text(_UPSERT), _upsert_params("ADHOC", "STK", "Inactive", None))   # status only
    got = dict(conn.execute(text(f"SELECT sloc, category FROM {slc.TABLE}")).fetchall())
    assert got == {"0001": "STORE", "HUB_PRD_Q": None, "DH24_STO_QTY_Q": None, "ADHOC": "STORE"}
