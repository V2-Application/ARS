"""
Upload Delete, set-based path (Business Rule UPLOAD_DELETE_SETBASED) on a REAL
SQL Server: same deleted / not found / error counts as the row-by-row path,
deletes in committed batches, and Stop keeps the batches already deleted.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_upload_delete_setbased_sqlserver.py -v

The target is a global temp table (##...) in tempdb; it disappears with the
test's connection.
"""
from __future__ import annotations

import os
import urllib.parse

import pandas as pd
import pytest

from app.services import upload_job_service as ujs

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

T = "##ars_del_tgt"
TYPES = {"ID": "INT", "CODE": "NVARCHAR(20)", "QTY": "INT"}


class FakeJob:
    def __init__(self):
        self.job_id, self.table_name = "t1", T
        self.deleted_rows = self.processed_rows = None


class FakeDb:
    def commit(self):
        pass


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN),
                      isolation_level="AUTOCOMMIT")
    keep = e.connect()     # owns the ## table for the test's lifetime
    keep.execute(text(f"IF OBJECT_ID('tempdb..{T}') IS NOT NULL DROP TABLE {T}"))
    keep.execute(text(f"CREATE TABLE {T} (ID INT, CODE NVARCHAR(20), QTY INT)"))
    keep.execute(text(f"""INSERT INTO {T} VALUES
        (1,'A',10),(1,'A',11),(2,'B',20),(3,'C',30),(4,'D',40),(5,'E',50),(6,'F',60)"""))
    monkeypatch.setattr(ujs, "get_data_engine", lambda: e)
    monkeypatch.setattr(ujs.UpsertEngine, "_get_table_columns", lambda self, t: TYPES)
    monkeypatch.setattr(ujs.UpsertEngine, "__init__", lambda self, db: None)
    yield keep
    keep.execute(text(f"IF OBJECT_ID('tempdb..{T}') IS NOT NULL DROP TABLE {T}"))
    keep.close()
    e.dispose()


def _left(keep):
    from sqlalchemy import text
    return sorted(tuple(r) for r in keep.execute(text(f"SELECT ID, CODE FROM {T}")).fetchall())


def _keys(*pairs):
    # _clean_dataframe has already turned every value into text by now
    return pd.DataFrame([{"ID": a, "CODE": b} for a, b in pairs])


def test_counts_match_row_by_row_rules(eng):
    df = _keys(("1", "A"), ("1", "A"), ("2.00", "B"), ("9", "Z"), ("x", "C"))
    res = ujs._run_delete_setbased(FakeDb(), FakeJob(), df, ["ID", "CODE"])
    # (1,A) deletes both table rows, counted once; the repeat is 'not found';
    # '2.00' reads as INT 2; (9,Z) missing; 'x' is not an INT → error
    assert (res["deleted"], res["not_found"], res["errors"]) == (2, 2, 1)
    assert res["error_details"][0].startswith("Row 5: key ID='x'")
    assert _left(eng) == [(3, "C"), (4, "D"), (5, "E"), (6, "F")]


def test_small_batches_give_same_result(eng, monkeypatch):
    monkeypatch.setattr(ujs, "DELETE_BATCH_ROWS", 2)
    df = _keys(("3", "C"), ("4", "D"), ("5", "E"), ("6", "F"), ("7", "G"))
    job = FakeJob()
    res = ujs._run_delete_setbased(FakeDb(), job, df, ["ID", "CODE"])
    assert (res["deleted"], res["not_found"], res["errors"]) == (4, 1, 0)
    assert job.processed_rows == 5
    assert _left(eng) == [(1, "A"), (1, "A"), (2, "B")]


def test_stop_keeps_batches_already_deleted(eng, monkeypatch):
    monkeypatch.setattr(ujs, "DELETE_BATCH_ROWS", 2)
    job = FakeJob()
    commits = []

    class StopAfterFirstBatch(FakeDb):
        def commit(self):
            commits.append(1)
            if job.processed_rows:                 # first batch committed
                ujs._cancel_requested[job.job_id] = True
    try:
        with pytest.raises(ujs.CancelledError, match="2 key"):
            ujs._run_delete_setbased(StopAfterFirstBatch(), job,
                                     _keys(("3", "C"), ("4", "D"), ("5", "E")), ["ID", "CODE"])
    finally:
        ujs._cancel_requested.pop(job.job_id, None)
    assert job.deleted_rows == 2
    assert _left(eng) == [(1, "A"), (1, "A"), (2, "B"), (5, "E"), (6, "F")]


def test_rule_off_keeps_row_by_row_path(monkeypatch):
    import app.services.business_rules as br
    monkeypatch.setattr(br, "rule_flag", lambda key, default=True: False)
    monkeypatch.setattr(ujs, "_run_delete_rowwise", lambda *a: "rowwise")
    monkeypatch.setattr(ujs, "_run_delete_setbased", lambda *a: "setbased")
    assert ujs._run_delete(None, None, None, None) == "rowwise"
    monkeypatch.setattr(br, "rule_flag", lambda key, default=True: key == "UPLOAD_DELETE_SETBASED")
    assert ujs._run_delete(None, None, None, None) == "setbased"
