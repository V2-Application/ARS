"""One DATE value that is no date must not stop the pages (2026-12-15).

ET_STORE_STOCK.DATE is text. `MAX(CAST([DATE] AS DATE))` fails on the first bad value, and with it FA & CONS Stock & MSA
and the bell. Reads use TRY_CAST now, and Get Data says on the run how many rows have no valid date.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_store_stock_bad_dates_sqlserver.py -v

Global temp tables (##...) only, dropped at the end.
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text

from app.services import facons_stock_service as fs, get_data_sync_service as gds

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

T = "##gdd_stock"


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN))
    monkeypatch.setattr(gds, "get_data_engine", lambda: e)
    yield e
    with e.begin() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..{T}') IS NOT NULL DROP TABLE {T}"))
    e.dispose()


def _table(monkeypatch, e, dates, sql_type="VARCHAR(20)"):
    with e.begin() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..{T}') IS NOT NULL DROP TABLE {T}; "
                       f"CREATE TABLE {T} ([Date] {sql_type} NULL, STORE_CODE VARCHAR(10), QTY FLOAT)"))
        for d in dates:
            c.execute(text(f"INSERT INTO {T} VALUES (:d, 'HB05', 1)"), {"d": d})
    kind = sql_type.split("(")[0].lower()          # INFORMATION_SCHEMA does not list ## tables of tempdb from dbo.
    monkeypatch.setattr(gds, "_target_columns", lambda c, t: {"DATE": {"name": "Date", "type": kind},
                                                              "QTY": {"name": "QTY", "type": "float"}})


def test_the_newest_date_is_found_past_bad_values(eng, monkeypatch):
    _table(monkeypatch, eng, ["2026-12-13", "2026-12-14", "14.12.2026", "", None, "n/a"])
    with eng.connect() as c:
        with pytest.raises(Exception):
            c.execute(text(f"SELECT MAX(CAST([DATE] AS DATE)) FROM {T}")).scalar()      # what it did before
    with eng.connect() as c:
        assert fs._latest_date(c, T) == "2026-12-14"


def test_no_rows_or_only_bad_dates_give_no_date(eng, monkeypatch):
    _table(monkeypatch, eng, [])
    with eng.connect() as c:
        assert fs._latest_date(c, T) is None
    _table(monkeypatch, eng, ["n/a"])
    with eng.connect() as c:
        assert fs._latest_date(c, T) is None


def test_the_run_says_how_many_rows_have_no_date(eng, monkeypatch):
    _table(monkeypatch, eng, ["2026-12-14"] * 3 + ["14.12.2026"] * 2 + [" "])
    assert gds._bad_dates(T) == "3 of 6 row(s) have no valid date in Date ('14.12.2026', blank)"


def test_nothing_is_said_when_every_date_is_good_or_a_real_date(eng, monkeypatch):
    _table(monkeypatch, eng, ["2026-12-14", "20261213", "2026-12-14 00:00:00"])
    assert gds._bad_dates(T) == ""
    _table(monkeypatch, eng, ["2026-12-14", None], "DATE")
    assert gds._bad_dates(T) == ""


def test_an_error_never_fails_the_run(monkeypatch):
    def broken():
        raise RuntimeError("no connection")
    monkeypatch.setattr(gds, "get_data_engine", broken)
    assert gds._bad_dates(T) == ""
