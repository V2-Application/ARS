"""
Get Data keeps a loaded table's extra indexes (2026-12-14, part B of the 2026-12-11 manual-upload speed fix).

`IX_ET_C_ARTICLE_DATA_ARTICLE_CD` was made by hand on prod; a full reload builds a new table and swaps it in, so the
index would be lost. `_extra_indexes` adds every EXTRA_INDEXES entry on the new (stage) table before the swap, and
puts a missing one back on the live table after an incremental / append load. It never fails the run.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_get_data_extra_index_sqlserver.py -v

Global temp tables (##...) only, dropped at the end.
"""
from __future__ import annotations

import os

import pytest

from sqlalchemy import create_engine, text

from app.services import get_data_sync_service as gds

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

STAGE, LIVE, BAD = "##gdx_stage", "##gdx_live", "##gdx_nocol"
IX = "IX_ET_C_ARTICLE_DATA_ARTICLE_CD"


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN))
    monkeypatch.setattr(gds, "get_data_engine", lambda: e)
    with e.begin() as c:
        for t in (STAGE, LIVE, BAD):
            c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
        for t in (STAGE, LIVE):
            c.execute(text(f"CREATE TABLE {t} (Article_Cd FLOAT NULL, ATTR NVARCHAR(20) NULL)"))
            c.execute(text(f"INSERT INTO {t} VALUES (1110112278002, 'X'), (1110112278003, 'Y')"))
        c.execute(text(f"CREATE TABLE {BAD} (OTHER_COL INT NULL)"))
    yield e
    with e.begin() as c:
        for t in (STAGE, LIVE, BAD):
            c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    e.dispose()


def _indexes(e, table):
    with e.connect() as c:
        return {r[0]: r[1] for r in c.execute(text(
            "SELECT i.name, COL_NAME(ic.object_id, ic.column_id) FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "WHERE i.object_id = OBJECT_ID(:t)"), {"t": f"tempdb..{table}"})}


def test_the_article_data_index_is_listed():
    assert gds.EXTRA_INDEXES["ET_C_ARTICLE_DATA"] == [(IX, ["ARTICLE_CD"])]


def test_stage_gets_the_index_once_whatever_the_column_case(eng):
    notes = gds._extra_indexes(STAGE, "et_c_article_data")
    assert notes == [f"index {IX} added"]
    assert _indexes(eng, STAGE) == {IX: "Article_Cd"}          # the table's own column spelling
    assert gds._extra_indexes(STAGE, "ET_C_ARTICLE_DATA") == []  # already there → nothing, no note


def test_live_table_gets_a_lost_index_back(eng):
    gds._extra_indexes(LIVE, "ET_C_ARTICLE_DATA")
    with eng.begin() as c:
        c.execute(text(f"DROP INDEX {IX} ON {LIVE}"))
    assert _indexes(eng, LIVE) == {}
    assert gds._extra_indexes(LIVE, "ET_C_ARTICLE_DATA") == [f"index {IX} added"]
    assert IX in _indexes(eng, LIVE)


def test_missing_column_or_other_table_never_fails(eng):
    assert gds._extra_indexes(BAD, "ET_C_ARTICLE_DATA") == [f"index {IX} not made (no column ARTICLE_CD)"]
    assert _indexes(eng, BAD) == {}
    assert gds._extra_indexes(STAGE, "GD_SF_SOMETHING_ELSE") == []
    assert _indexes(eng, STAGE) == {}
