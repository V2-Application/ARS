"""
Migration 044 (2026-11-30): the ALLOC_TYPE rule on ARS_PEND_ALC (CK_ARS_PEND_ALC_alloc_type, migration 018: NULL / FRESH /
GRT) is widened to take FA / CONS — the first FA & CONS approve on the live database failed on it. Proven here on a
copy with the real rule: before, the app refuses with a plain message (nothing written); after, FA / CONS go in,
FRESH / GRT / blank still do, anything else is still refused, and no existing row changes. SQL opt-in (ARS_TEST_MSSQL).
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import urllib.parse

import pytest

from app.services import pend_types as PT

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")
TBL = "##t044_pa"


def _migration():
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "044_pend_alc_type_fa_cons.py"
    spec = importlib.util.spec_from_file_location("m044", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    keep.execute(text(f"IF OBJECT_ID('tempdb..{TBL}') IS NOT NULL DROP TABLE {TBL}"))
    keep.execute(text(f"CREATE TABLE {TBL} (ID INT IDENTITY PRIMARY KEY, ALLOC_TYPE NVARCHAR(10) NULL, "
                      f"CONSTRAINT {PT.TYPE_RULE} CHECK ({PT.TYPE_RULE_OLD}))"))
    keep.execute(text(f"INSERT INTO {TBL} (ALLOC_TYPE) VALUES ('FRESH'), ('GRT'), (NULL)"))
    monkeypatch.setitem(PT._RULE_OK, "ok", False)
    yield e, keep
    keep.execute(text(f"IF OBJECT_ID('tempdb..{TBL}') IS NOT NULL DROP TABLE {TBL}"))
    keep.close()
    e.dispose()


def _ins(keep, v):
    from sqlalchemy import text
    keep.execute(text(f"INSERT INTO {TBL} (ALLOC_TYPE) VALUES (:v)"), {"v": v})


def test_old_rule_refuses_fa_cons_with_a_plain_message(eng):
    e, keep = eng
    with e.connect() as c:
        assert not PT.rule_allows_fa_cons(PT.type_rule(c))
        with pytest.raises(ValueError, match="migration 044"):
            PT.require_fa_cons_allowed(c)
    with pytest.raises(Exception, match=PT.TYPE_RULE):
        _ins(keep, "CONS")


def test_migration_widens_only_the_rule(eng, monkeypatch):
    from sqlalchemy import text
    e, keep = eng
    m = _migration()
    monkeypatch.setattr(m, "TABLE", TBL)
    before = keep.execute(text(f"SELECT ID, ALLOC_TYPE FROM {TBL} ORDER BY ID")).fetchall()
    with e.begin() as c:
        m.swap(c, PT.TYPE_RULE_NEW)
    with e.connect() as c:
        d = PT.type_rule(c)
        assert PT.rule_allows_fa_cons(d) and "'FRESH'" in d and "'GRT'" in d
        PT.require_fa_cons_allowed(c)                       # no error now
    assert keep.execute(text(f"SELECT ID, ALLOC_TYPE FROM {TBL} ORDER BY ID")).fetchall() == before   # no row touched
    for v in ("FA", "CONS", "FRESH", "GRT", None):
        _ins(keep, v)                                       # APP / GM values still go in, FA / CONS now too
    with pytest.raises(Exception, match=PT.TYPE_RULE):
        _ins(keep, "XYZ")                                   # anything else is still refused
    # undo is refused while FA / CONS rows exist (the script checks first); the swap itself restores the old rule
    keep.execute(text(f"DELETE FROM {TBL} WHERE ALLOC_TYPE IN ('FA', 'CONS')"))
    with e.begin() as c:
        m.swap(c, PT.TYPE_RULE_OLD)
    with e.connect() as c:
        assert not PT.rule_allows_fa_cons(PT.type_rule(c))
