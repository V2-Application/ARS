"""
Get Data · Keep change history on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_get_data_history_sqlserver.py -v

An article master of yesterday (<TABLE>__OLD) is compared with today's. Session #temp tables only: every statement's
Get Data table names are pointed at #temp tables on their way to the server, so the module's own table setup
(ensure_tables) and its real SQL run as they are. The swap's own order is checked in test_get_data_view_guard.
"""
from __future__ import annotations

import io
import os
import re

import pytest

from sqlalchemy import create_engine, event, text
from sqlalchemy.pool import StaticPool

from app.services import get_data_archive as gda
from app.services import get_data_history as gdh
from app.services import get_data_schema as gsc
from app.services import get_data_sync_service as gss
from app.services.get_data_snowflake import GetDataError

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

T = "GDH_TEST_ART"
GD_TABLES = ("GD_CHANGE_LOG", "GD_FAIL_REVIEW_LOG", "GD_FAIL_REVIEW", "GD_SETTING", "GD_RUN", "GD_JOB",
             "GD_VIEW_VERSION", "GD_VIEW")
OLD = """(ART BIGINT NULL, MAJ_CAT NVARCHAR(40) NULL, SSN VARCHAR(10) NULL, MRP DECIMAL(18,2) NULL, WT FLOAT NULL,
         OPEN_DT DATE NULL, SEEN_AT DATETIME2(6) NULL, SIZE_NO INT NULL, OLD_ONE NVARCHAR(10) NULL,
         UPDATED_AT DATETIME2(0) NULL, _GD_RUN_ID BIGINT NULL, _GD_LOADED_AT DATETIME2(0) NULL)"""
NEW = """(ART BIGINT NULL, MAJ_CAT NVARCHAR(60) NULL, SSN NVARCHAR(10) NULL, MRP DECIMAL(18,3) NULL, WT FLOAT NULL,
         OPEN_DT DATE NULL, SEEN_AT DATETIME2(6) NULL, SIZE_NO NVARCHAR(10) NULL, NEW_ONE NVARCHAR(10) NULL,
         UPDATED_AT DATETIME2(0) NULL, _GD_RUN_ID BIGINT NULL, _GD_LOADED_AT DATETIME2(0) NULL)"""


_NAME = "|".join(sorted((T, f"{T}__ARCH", f"{T}__OLD", *GD_TABLES), key=len, reverse=True))
_OBJ = re.compile(rf"(OBJECT_ID|COL_LENGTH)\((N?)'dbo\.\[?({_NAME})\]?'")
_TAB = re.compile(rf"(?<![\w'#.\[])(?:dbo\.)?\[?\b({_NAME})\b\]?(?![\w'])")


def to_temp(sql: str) -> str:
    return _TAB.sub(r"[#\1]", _OBJ.sub(r"\1(\2'tempdb..#\3'", sql))


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)

    @event.listens_for(e, "before_cursor_execute", retval=True)
    def _redirect(conn, cursor, statement, parameters, context, executemany):
        assert "INTO dbo." not in to_temp(statement) and "TABLE dbo." not in to_temp(statement)
        # sys.columns etc. are asked with the name as a value
        fix = lambda v: f"tempdb..#{m.group(1)}" if isinstance(v, str) and (m := re.fullmatch(rf"dbo\.\[({_NAME})\]", v)) else v
        if isinstance(parameters, (list, tuple)) and not executemany:
            parameters = tuple(fix(v) for v in parameters)
        return to_temp(statement), parameters
    for m in (gda, gdh, gsc, gss):
        monkeypatch.setattr(m, "get_data_engine", lambda: e)
    was = gsc._ready
    gsc.ensure_tables(force=True)
    monkeypatch.setattr(gdh, "ensure_tables", lambda *a, **k: None)
    with e.begin() as c:
        c.execute(text("INSERT INTO GD_JOB (JOB_NAME, SOURCE_TYPE, SOURCE_OBJECT, TARGET_TABLE, LOAD_MODE, KEY_COLS, "
                       "TRIGGER_TYPE, HISTORY_ON) VALUES ('ART', 'SNOWFLAKE', 'A.B.C', :t, 'replace', '[\"ART\"]', 'manual', 1)"),
                  {"t": T})
    yield e
    gsc._ready = was
    e.dispose()


def job(e, **over):
    with e.connect() as c:
        j = dict(c.execute(text("SELECT TOP 1 * FROM GD_JOB")).mappings().fetchone())
    return {**j, **over}


def fill(e, table, cols, rows):
    with e.begin() as c:
        c.execute(text(f"IF OBJECT_ID('dbo.{table}') IS NOT NULL DROP TABLE dbo.[{table}]"))
        c.execute(text(f"CREATE TABLE dbo.[{table}] {cols}"))
        for r in rows:
            c.execute(text(f"INSERT INTO dbo.[{table}] ({', '.join(r)}) VALUES ({', '.join(':' + k for k in r)})"), r)


def run(e, old_rows, new_rows, run_id=1, j=None, old_ddl=OLD, new_ddl=NEW):
    """What the loader does right after the swap: yesterday's table is <TABLE>__OLD, today's is live."""
    fill(e, f"{T}__OLD", old_ddl, old_rows)
    fill(e, T, new_ddl, new_rows)
    return gdh.record_after_swap(j or job(e), run_id, f"{T}__OLD", T)


def log(e):
    with e.connect() as c:
        return [tuple(r) for r in c.execute(text("SELECT CHANGE_TYPE, KEY_VALUE, COLUMN_NAME, OLD_VALUE, NEW_VALUE "
                                                 "FROM GD_CHANGE_LOG ORDER BY KEY_VALUE, COLUMN_NAME, CHANGE_TYPE"))]


def art(n, maj="M_TEES_HS", **over):
    return {"ART": n, "MAJ_CAT": maj, "SSN": "S26", "MRP": 199, "WT": 0.1, "OPEN_DT": "2026-12-01",
            "SEEN_AT": "2026-12-01 10:00:00", "SIZE_NO": 40, "UPDATED_AT": "2026-12-15 07:00:00", "_GD_RUN_ID": 1, **over}


def test_changed_new_and_gone(eng):
    old = [art(1, "L_LEGGING"), art(2), art(3), art(4, None)]
    new = [art(1, "B-L_LEGGING", MRP=249, UPDATED_AT="2026-12-16 07:00:00", _GD_RUN_ID=2), art(2), art(4, "M_SHIRT"), art(5)]
    msg, warn = run(eng, old, new, j=job(eng, HISTORY_SKIP='["UPDATED_AT"]'))
    assert log(eng) == [
        ("CHANGED", "1", "MAJ_CAT", "L_LEGGING", "B-L_LEGGING"),
        ("CHANGED", "1", "MRP", "199.00", "249.000"),
        ("GONE", "3", None, None, None),
        ("CHANGED", "4", "MAJ_CAT", None, "M_SHIRT"),
        ("NEW", "5", None, None, None)]
    assert "3 values changed in 2 columns (MAJ_CAT 2, MRP 1), 1 new, 1 gone (kept 365 days" in msg
    assert "New column NEW_ONE: watched from the next load." in msg
    assert "not watched: OLD_ONE." in msg
    assert warn == []
    with eng.connect() as c:
        row = c.execute(text("SELECT TOP 1 JOB_ID, RUN_ID, CHANGED_AT, SYSDATETIME() FROM GD_CHANGE_LOG")).fetchone()
        assert (row[0], row[1]) == (job(eng)["JOB_ID"], 1) and abs((row[3] - row[2]).total_seconds()) < 60     # IST clock


def test_the_same_value_is_not_a_change(eng):
    old = [art(1, "M_TEES_HS", SSN="", MRP=199, WT=0.1 + 0.2, SIZE_NO=40), art(2, "m_tees_hs", SSN=None), art(3, "A ")]
    new = [art(1, "M_TEES_HS", SSN=None, MRP=199.0, WT=0.3, SIZE_NO="40"), art(2, "M_TEES_HS", SSN=""), art(3, "A")]
    msg, warn = run(eng, old, new)
    assert log(eng) == [] and msg.startswith("Change history: nothing changed") and warn == []


def test_every_kind_is_kept_readable(eng):
    old = [art(1, WT=1.5, OPEN_DT="2026-12-01", SEEN_AT="2026-12-01 10:00:00", SIZE_NO=40)]
    new = [art(1, WT=2, OPEN_DT="2026-12-05", SEEN_AT="2026-12-01 10:00:00.250000", SIZE_NO="42")]
    run(eng, old, new)
    got = {r[2]: r[3:] for r in log(eng)}
    assert got["OPEN_DT"] == ("2026-12-01", "2026-12-05")
    assert got["SEEN_AT"] == ("2026-12-01 10:00:00", "2026-12-01 10:00:00.250000")
    assert got["SIZE_NO"] == ("40", "42")                         # the column went from number to text
    assert [float(x) for x in got["WT"]] == [1.5, 2.0]


def test_repeated_and_empty_keys_are_left_out_and_said(eng):
    old = [art(1, "A"), art(1, "B"), art(2, "A"), art(None, "A")]
    new = [art(1, "C"), art(2, "B"), art(None, "B"), art(7), art(7)]
    msg, warn = run(eng, old, new)
    assert log(eng) == [("CHANGED", "2", "MAJ_CAT", "A", "B")]
    assert warn == ["change history left out 2 keys found more than once",
                    "change history left out 2 rows with an empty key"]


def test_two_key_columns(eng):
    old = [art(1, "A", SSN="S26"), art(1, "A", SSN="S25")]
    new = [art(1, "B", SSN="S26"), art(1, "A", SSN="S25")]
    run(eng, old, new, j=job(eng, KEY_COLS='["ART", "SSN"]'))
    assert log(eng) == [("CHANGED", "1 | S26", "MAJ_CAT", "A", "B")]


def test_too_many_changes_saves_the_small_columns(eng, monkeypatch):
    monkeypatch.setattr(gdh, "MAX_SAVED", 3)
    old = [art(i, "A") for i in range(1, 6)]
    new = [art(i, "B" if i == 1 else "A", MRP=500 + i) for i in range(1, 6)]
    msg, warn = run(eng, old, new)
    assert log(eng) == [("CHANGED", "1", "MAJ_CAT", "A", "B")]
    assert warn == ["too many changes to save one by one: MRP 5"]


def test_a_failed_compare_keeps_the_load(eng):
    _, warn = run(eng, [art(1)], [art(1, "X")], j=job(eng, KEY_COLS='["NOT_THERE"]'))
    assert "NOT_THERE is not in the table" in warn[0]
    with eng.connect() as c:
        assert c.execute(text(f"SELECT MAJ_CAT FROM dbo.[{T}]")).scalar() == "X"          # the new table is live
    assert log(eng) == []


def test_days_kept(eng):
    jid = job(eng)["JOB_ID"]                      # read first: the tests share one connection
    with eng.begin() as c:
        for d in (400, 366, 364, 0):
            c.execute(text("INSERT INTO GD_CHANGE_LOG (JOB_ID, RUN_ID, CHANGED_AT, CHANGE_TYPE, KEY_VALUE) "
                           "VALUES (:j, 1, DATEADD(DAY, :d, SYSDATETIME()), 'NEW', :k)"),
                      {"j": jid, "d": -d, "k": str(d)})
        c.execute(text("INSERT INTO GD_CHANGE_LOG (JOB_ID, RUN_ID, CHANGED_AT, CHANGE_TYPE, KEY_VALUE) "
                       "VALUES (999, 1, DATEADD(DAY, -900, SYSDATETIME()), 'NEW', 'other job')"))
    run(eng, [art(1)], [art(1)])
    assert sorted(r[1] for r in log(eng)) == ["0", "364", "other job"]
    with eng.begin() as c:
        gdh.drop_history(c, jid)
    assert [r[1] for r in log(eng)] == ["other job"]


def test_the_run_line_says_how_it_went(eng):
    with eng.begin() as c:
        rid = c.execute(text("INSERT INTO GD_RUN (JOB_ID, JOB_NAME, RUN_TYPE, STATUS) OUTPUT INSERTED.RUN_ID "
                             "VALUES (1, 'ART', 'MANUAL', 'running')")).scalar()
    run(eng, [art(1, "A")], [art(1, "B"), art(2)], run_id=rid)
    with eng.connect() as c:
        assert tuple(c.execute(text("SELECT HISTORY_ROWS, HISTORY_STATUS FROM GD_RUN WHERE RUN_ID = :r"), {"r": rid}).fetchone()) == (2, "done")


def test_the_key_is_checked_before_saving(eng):
    fill(eng, T, OLD, [art(1), art(1), art(2)])
    with pytest.raises(GetDataError, match="1 value repeat"):
        gdh.check_keys(T, ["ART"])
    gdh.check_keys(T, ["NOT_THERE"])              # the run says it
    gdh.check_keys("NO_SUCH_TABLE", ["ART"])
    assert gdh.table_columns(T)[:2] == ["ART", "MAJ_CAT"] and "_GD_RUN_ID" not in gdh.table_columns(T)


def test_a_job_is_saved_with_its_settings(eng, monkeypatch):
    fill(eng, T, OLD, [art(1), art(2)])
    with eng.begin() as c:
        c.execute(text("DELETE FROM GD_JOB"))
    monkeypatch.setattr(gss, "ensure_tables", lambda *a, **k: None)
    monkeypatch.setattr(gss, "target_status", lambda t, job_id=None: {"ok": True, "needs_confirm": False, "state": "own"})
    form = {"job_name": "ART", "source_object": "V2RETAIL.GOLD.ART", "target_table": T, "use_prefix": False,
            "key_cols": ["ART"], "trigger_type": "manual", "history_on": True, "history_days": 90, "history_skip": ["UPDATED_AT"]}
    j = gss.create_job(form, "tester")
    assert (j["HISTORY_ON"], j["HISTORY_DAYS"], j["HISTORY_SKIP"]) == (True, 90, ["UPDATED_AT"])
    older_page = {k: v for k, v in form.items() if not k.startswith("history")}
    j = gss.update_job(j["JOB_ID"], older_page, "tester")
    assert (j["HISTORY_ON"], j["HISTORY_DAYS"], j["HISTORY_SKIP"]) == (True, 90, ["UPDATED_AT"])
    j = gss.update_job(j["JOB_ID"], {**form, "history_on": False, "history_skip": []}, "tester")
    assert (j["HISTORY_ON"], j["HISTORY_SKIP"] or []) == (False, [])
    with eng.begin() as c:
        c.execute(text(f"INSERT INTO dbo.[{T}] (ART) VALUES (1)"))
    with pytest.raises(GetDataError, match="not one row each"):
        gss.update_job(j["JOB_ID"], form, "tester")


# ── the Changes tab ──────────────────────────────────────────────────────────
@pytest.fixture()
def two_days(eng):
    run(eng, [art(i, "A") for i in range(1, 5)], [art(1, "B"), art(2, "B"), art(3, "C", MRP=1), art(9)])
    with eng.begin() as c:
        c.execute(text("UPDATE GD_CHANGE_LOG SET CHANGED_AT = DATEADD(DAY, -3, CHANGED_AT)"))
    run(eng, [art(1, "B")], [art(1, "D")], run_id=2)
    return eng, job(eng)["JOB_ID"]


def test_rows_newest_first_with_counts(two_days):
    _, jid = two_days
    r = gdh.changes(jid)
    assert r["total"] == 7 and r["rows"][0]["new_value"] == "D" and r["rows"][0]["run_id"] == 2
    assert r["keys"] == ["ART"] and r["history_on"] and r["keep_days"] == 365
    assert dict(zip(r["values"]["type"]["values"], r["values"]["type"]["counts"])) == {"Changed": 5, "New": 1, "Gone": 1}
    assert dict(zip(r["values"]["run_id"]["values"], r["values"]["run_id"]["counts"])) == {"1": 6, "2": 1}


def test_filters_cascade(two_days):
    _, jid = two_days
    r = gdh.changes(jid, cols='{"column_name": {"sel": ["MAJ_CAT"]}}')
    assert r["total"] == 4
    v = r["values"]
    assert dict(zip(v["new_value"]["values"], v["new_value"]["counts"])) == {"B": 2, "C": 1, "D": 1}       # the others' rows
    assert dict(zip(v["column_name"]["values"], v["column_name"]["counts"])) == {"MAJ_CAT": 4, "MRP": 1, "": 2}   # not its own
    r = gdh.changes(jid, cols='{"column_name": {"sel": ["MAJ_CAT"]}, "run_id": {"min": 2}}', q="d")
    assert [x["key_value"] for x in r["rows"]] == ["1"]
    assert gdh.changes(jid, cols='{"column_name": {"sel": ["MAJ_CAT"], "mode": "out"}}')["total"] == 3      # blanks stay in
    assert gdh.changes(jid, cols='{"column_name": {"blank": "blank"}}')["total"] == 2


def test_one_key_shows_every_date(two_days):
    _, jid = two_days
    today = gdh.changes(jid)["date_to"]
    assert gdh.changes(jid, today, today)["total"] == 1
    r = gdh.changes(jid, today, today, key="1")
    assert [(x["old_value"], x["new_value"]) for x in r["rows"]] == [("B", "D"), ("A", "B")]


def test_sort(two_days):
    _, jid = two_days
    got = [x["new_value"] for x in gdh.changes(jid, sort_key="new_value", sort_dir="asc", values=False)["rows"]]
    assert got[:4] == ["1.000", "B", "B", "C"] and got[-2:] == [None, None]


def test_download(two_days, monkeypatch):
    from openpyxl import load_workbook
    _, jid = two_days
    name, data, media = gdh.export(jid, cols='{"column_name": {"sel": ["MAJ_CAT"]}}')
    rows = [tuple(r) for r in load_workbook(io.BytesIO(data)).active.iter_rows(values_only=True)]
    assert rows[0] == ("DATE", "ART", "COLUMN", "OLD VALUE", "NEW VALUE", "TYPE", "RUN")
    assert len(rows) == 5 and rows[1][1:6] == ("1", "MAJ_CAT", "B", "D", "Changed")
    assert name.startswith(f"{T}_changes_") and name.endswith(".xlsx")
    with pytest.raises(GetDataError, match="No changes"):
        gdh.export(jid, q="nothing like this")
    monkeypatch.setattr(gda, "XLSX_MAX", 2)
    assert gdh.export(jid)[0].endswith(".csv")


def test_archive_list_shows_the_job(two_days, monkeypatch):
    e, jid = two_days
    monkeypatch.setattr(gda, "ensure_tables", lambda *a, **k: None)
    it = gda.archive_jobs()[0]
    assert (it["job_id"], it["archive_on"], it["exists"], it["history_on"], it["changes"]) == (jid, False, False, True, 7)
    assert it["last_change"]
