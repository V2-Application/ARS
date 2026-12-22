"""Get Data · Keep archive — names, settings, column widening, defaults, and a
copy that fails never failing the run."""
from datetime import date

import pytest

from app.services import get_data_archive as gda
from app.services import get_data_sync_service as svc
from app.services.get_data_snowflake import GetDataError


D1, D2 = date(2026, 11, 8), date(2026, 11, 9)


def col(name, typ, ln=None, p=None, s=None):
    return {"name": name, "type": typ, "len": ln, "p": p, "s": s}


# ── names & settings ─────────────────────────────────────────────────────────
def test_archive_table_name():
    assert gda.archive_table("GD_SF_MSA") == "GD_SF_MSA__ARCH"


def test_a_job_can_not_load_into_an_archive_name():
    with pytest.raises(GetDataError, match="__ARCH"):
        svc.sanitize_target("GD_SF_MSA__ARCH", False, None)


@pytest.mark.parametrize("p,want", [
    ({}, {"arch_on": 0, "arch_days": 30, "arch_col": None}),                       # old forms: off, 30 days
    ({"archive_on": True, "archive_days": "45", "archive_date_col": " DATE "},
     {"arch_on": 1, "arch_days": 45, "arch_col": "DATE"}),
    ({"archive_on": True, "archive_days": None, "archive_date_col": "[STK_DT]"},
     {"arch_on": 1, "arch_days": 30, "arch_col": "STK_DT"}),
])
def test_clean_settings(p, want):
    assert gda.clean_settings(p) == want


@pytest.mark.parametrize("p,msg", [
    ({"archive_days": 0}, "between 1 and 366"),
    ({"archive_days": 367}, "between 1 and 366"),
    ({"archive_days": "x"}, "whole number"),
    ({"archive_date_col": "DATE; DROP TABLE X"}, "not a column name"),
    ({"archive_date_col": "_GD_LOADED_AT"}, "load column"),
])
def test_clean_settings_refuses(p, msg):
    with pytest.raises(GetDataError, match=msg):
        gda.clean_settings(p)


# ── types ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("c,want", [
    (col("A", "varchar", 18), "VARCHAR(18)"),
    (col("A", "nvarchar", 80), "NVARCHAR(40)"),          # sys.columns.max_length is bytes
    (col("A", "nvarchar", -1), "NVARCHAR(MAX)"),
    (col("A", "decimal", 9, 18, 3), "DECIMAL(18,3)"),
    (col("A", "datetime2", 8, 27, 0), "DATETIME2(0)"),
    (col("A", "date", 3, 10, 0), "DATE"),
    (col("A", "bigint", 8, 19, 0), "BIGINT"),
])
def test_ddl(c, want):
    assert gda.ddl(c) == want


@pytest.mark.parametrize("arch,tgt,want", [
    (col("M", "varchar", 18), col("M", "varchar", 12), None),                  # narrower today: fits
    (col("M", "varchar", 18), col("M", "varchar", 40), "VARCHAR(40)"),
    (col("M", "varchar", 18), col("M", "nvarchar", 20), "NVARCHAR(18)"),       # unicode, keep width
    (col("M", "varchar", 18), col("M", "varchar", -1), "VARCHAR(MAX)"),
    (col("M", "nvarchar", 8000), col("M", "nvarchar", 20), None),              # 4000 chars holds it
    (col("M", "varchar", 6000), col("M", "nvarchar", 20), "NVARCHAR(MAX)"),   # > 4000 unicode chars
    (col("Q", "int", 4, 10, 0), col("Q", "bigint", 8, 19, 0), "BIGINT"),
    (col("Q", "bigint", 8, 19, 0), col("Q", "int", 4, 10, 0), None),
    (col("Q", "decimal", 9, 18, 3), col("Q", "decimal", 9, 18, 3), None),
    (col("Q", "decimal", 9, 18, 3), col("Q", "decimal", 9, 12, 5), "DECIMAL(20,5)"),
    (col("Q", "int", 4, 10, 0), col("Q", "decimal", 9, 18, 3), "DECIMAL(18,3)"),
    (col("Q", "decimal", 9, 18, 3), col("Q", "int", 4, 10, 0), None),
    (col("Q", "decimal", 9, 18, 3), col("Q", "float", 8, 53, 0), "FLOAT"),
    (col("Q", "float", 8, 53, 0), col("Q", "decimal", 9, 18, 3), None),
    (col("D", "date", 3, 10, 0), col("D", "datetime2", 8, 27, 0), "DATETIME2(0)"),
    (col("D", "datetime2", 8, 27, 0), col("D", "datetime2", 8, 27, 3), "DATETIME2(3)"),
    (col("D", "date", 3, 10, 0), col("D", "varchar", 10), "NVARCHAR(MAX)"),    # kinds differ: text
    (col("D", "varchar", -1), col("D", "date", 3, 10, 0), None),               # MAX text holds a date
])
def test_widen(arch, tgt, want):
    assert gda.widen(arch, tgt) == want


# ── defaults (keys, measures, grouping) ──────────────────────────────────────
MSA_COLS = [col("_GD_SNAP_DATE", "date"), col("_GD_ARCHIVED_AT", "datetime2", 8, 27, 0),
            col("DATE", "date"), col("WERKS", "varchar", 4), col("MATNR", "varchar", 18),
            col("SLOC", "varchar", 10), col("STK_Q", "decimal", 9, 18, 3),
            col("_GD_RUN_ID", "bigint", 8, 19, 0), col("_GD_LOADED_AT", "datetime2", 8, 27, 0)]


def test_defaults_for_msa_stock():
    d = gda.defaults(MSA_COLS, "DATE", [], {"WERKS": 2, "MATNR": 237958, "SLOC": 3})
    assert d == {"keys": ["WERKS", "MATNR", "SLOC"], "measures": ["STK_Q"], "group_by": ["WERKS", "SLOC"]}


def test_defaults_use_the_job_keys_and_keep_id_numbers_out_of_sums():
    cols = MSA_COLS + [col("ST_ID", "int", 4, 10, 0), col("PCS", "int", 4, 10, 0)]
    d = gda.defaults(cols, "DATE", ["werks", "MATNR"], {})
    assert d["keys"] == ["WERKS", "MATNR"]
    assert d["measures"] == ["STK_Q", "PCS"]        # ST_ID looks like a code, not a quantity


def test_pick_validates_names():
    assert gda._pick(MSA_COLS, "werks, sloc") == ["WERKS", "SLOC"]
    with pytest.raises(GetDataError, match="not a column"):
        gda._pick(MSA_COLS, "WERKS; DROP TABLE X")
    with pytest.raises(GetDataError, match="can't be summed"):
        gda._pick(MSA_COLS, ["MATNR"], ("int", "dec", "float"))
    with pytest.raises(GetDataError, match="not a column"):
        gda._pick(MSA_COLS, ["_GD_RUN_ID"])          # load columns aren't offered


def test_compare_sql_matches_null_keys_and_checks_other_columns():
    sql = gda._compare_sql("[#A]", MSA_COLS, ["WERKS", "MATNR", "SLOC"], ["STK_Q"], "DATE", D1, D2)
    assert "GROUP BY [WERKS], [MATNR], [SLOC]" in sql            # UNION + GROUP BY: NULL keys match
    assert "BINARY_CHECKSUM" not in sql                           # nothing else to compare for MSA
    sql2 = gda._compare_sql("[#A]", MSA_COLS + [col("BATCH", "varchar", 10)], ["WERKS"], ["STK_Q"], "DATE", D1, D2)
    assert "BINARY_CHECKSUM([MATNR], [SLOC], [BATCH])" in sql2    # DATE (the snapshot's own date) left out


# ── the run never fails because of its archive ──────────────────────────────
def test_archive_off_does_nothing():
    assert gda.archive_after_run({"ARCHIVE_ON": 0, "TARGET_TABLE": "X"}, 1) == ""


def test_archive_failure_is_a_note_on_a_good_run(monkeypatch):
    seen = {}

    def boom():
        raise RuntimeError("[Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Could not allocate space (1105) (SQLExecDirectW)")

    monkeypatch.setattr(gda, "get_data_engine", boom)
    monkeypatch.setattr(gda, "_record", lambda run_id, snap, rows, status, ms=None: seen.update(status=status, ms=ms))
    msg = gda.archive_after_run({"ARCHIVE_ON": 1, "TARGET_TABLE": "GD_SF_MSA", "ARCHIVE_DAYS": 30}, 7)
    assert msg.startswith("Archive failed: Could not allocate space")
    assert msg.endswith("the load itself is done.")
    assert seen["status"] == "failed" and isinstance(seen["ms"], int)     # a failed step's time is kept too


def test_compare_sql_writes_the_dates_in():
    sql = gda._compare_sql("[#A]", MSA_COLS, ["WERKS"], ["STK_Q"], "DATE", D1, D2)
    assert "IN ('2026-11-08', '2026-11-09')" in sql and ":a" not in sql


# ── a copy that is a deadlock victim is tried again (prod 13–16 Nov 2026) ───
JOB_ON = {"ARCHIVE_ON": 1, "TARGET_TABLE": "ET_MSA_STK", "ARCHIVE_DAYS": 10}
DEADLOCK = RuntimeError("('40001', '[40001] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Transaction "
                        "(Process ID 125) was deadlocked on lock | communication buffer resources with another "
                        "process and has been chosen as the deadlock victim. Rerun the transaction. (1205) (SQLExecDirectW)')")


def _patch_copy(monkeypatch, outcomes):
    calls, seen = [], {}

    def copy_once(job, target, arch):
        calls.append(arch)
        r = outcomes[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(gda, "_copy_once", copy_once)
    monkeypatch.setattr(gda, "purge", lambda arch, days: (0, None))
    monkeypatch.setattr(gda, "_record",
                        lambda run_id, snap, rows, status, ms=None: seen.update(status=status, rows=rows, ms=ms))
    monkeypatch.setattr(gda.time, "sleep", lambda s: None)
    return calls, seen


def test_deadlocked_copy_is_tried_again(monkeypatch):
    calls, seen = _patch_copy(monkeypatch, [DEADLOCK, (D2, None, [], 376467)])
    msg = gda.archive_after_run(JOB_ON, 422)
    assert len(calls) == 2 and (seen["status"], seen["rows"]) == ("done", 376467) and seen["ms"] >= 0
    assert msg.startswith("Archived as 09 Nov 2026: 376,467 rows in ET_MSA_STK__ARCH (keeps 10 days")
    assert "copied on try 2" in msg


def test_three_deadlocks_give_up_but_the_load_stands(monkeypatch):
    calls, seen = _patch_copy(monkeypatch, [DEADLOCK, DEADLOCK, DEADLOCK])
    msg = gda.archive_after_run(JOB_ON, 422)
    assert len(calls) == gda.COPY_ATTEMPTS == 3 and seen["status"] == "failed"
    assert msg.startswith("Archive failed: Transaction (Process ID 125) was deadlocked")


def test_other_errors_are_not_retried(monkeypatch):
    calls, seen = _patch_copy(monkeypatch, [RuntimeError("Could not allocate space (1105)")])
    msg = gda.archive_after_run(JOB_ON, 422)
    assert len(calls) == 1 and seen["status"] == "failed" and msg.startswith("Archive failed: Could not allocate")


def test_archive_writes_run_on_one_thread():
    import inspect
    src = inspect.getsource(gda._copy_once) + inspect.getsource(gda.purge)
    assert gda.ONE_THREAD == "OPTION (MAXDOP 1)"
    assert src.count("{ONE_THREAD}") == 3          # copy DELETE, copy INSERT, purge DELETE


# ── archive times are IST (user, 2026-11-17) ────────────────────────────────
def test_archive_writes_ist_times():
    import inspect
    src = inspect.getsource(gda._copy_once)
    assert gda.IST_NOW == "SYSDATETIME()"              # HOPC871's clock is IST
    assert "{IST_NOW}" in src and "SYSUTCDATETIME()" not in src
    assert gda.UTC_IN_TABLE == {"_GD_LOADED_AT"}
    # a load stamp is moved +5:30 only when written before Get Data's IST switch
    assert "CASE WHEN" in src and "< :ist_from THEN DATEADD(MINUTE, 330" in src and '"ist_from": ist_from' in src


def test_table_viewer_does_not_shift_archive_times():
    from app.core.ist_time import utc_columns
    cols = ["DATE", "_GD_LOADED_AT", "_GD_ARCHIVED_AT", "_GD_SNAP_DATE"]
    assert utc_columns("ET_MSA_STK__ARCH", cols) == set()             # stored in IST
    assert utc_columns("dbo.[ET_MSA_STK__ARCH]", cols) == set()
    assert utc_columns("ET_MSA_STK", cols) == {"_GD_LOADED_AT"}        # the local table stays UTC
    assert utc_columns("GD_RUN", ["STARTED_AT"]) == {"STARTED_AT"}
