"""Get Data · where a run's time went, and job categories (user, 2026-11-19).

run_times splits a run's DURATION_MS into Get Data (LOAD_MS), the archive step
(ARCHIVE_MS) and the wait for a free slot (WAIT_MS). Runs before 19-Nov-2026 kept
the archive seconds only in their message — read from there. clean_category keeps
one spelling per category. No database: the SQL is in test_gd_run_times_sqlserver.py.
"""
import pytest

from app.services import get_data_sync_service as svc
from app.services.get_data_snowflake import GetDataError

# GD_RUN #451 on HOPC866, 19-Nov-2026 (STORE_STOCK, archive on): 10m 41s in all, archive 283 s
MSG_451 = ("Loaded 38,902,700 row(s) into ET_STORE_STOCK (full replace) via bulk copy (Windows login X); "
           "verified: rows, 6 column counts, 2 column sums. Archived as 19 Nov 2026: 38,902,700 rows in "
           "ET_STORE_STOCK__ARCH (keeps 10 days; 283s). Took 10m 41s.")


def test_a_run_without_archive_or_wait_is_all_get_data():
    assert svc.run_times(115474) == {"TOTAL_MS": 115474, "LOAD_MS": 115474, "ARCHIVE_MS": None, "WAIT_MS": None}


def test_the_archive_step_and_the_wait_come_off_the_get_data_time():
    t = svc.run_times(641984, archive_ms=283400, wait_ms=30000, archive_status="done")
    assert t == {"TOTAL_MS": 641984, "LOAD_MS": 641984 - 283400 - 30000, "ARCHIVE_MS": 283400, "WAIT_MS": 30000}
    assert svc.run_times(1000, wait_ms=0)["WAIT_MS"] is None           # no wait = nothing to show


def test_older_runs_give_their_archive_seconds_from_the_message():
    t = svc.run_times(641984, archive_status="done", message=MSG_451)
    assert t["ARCHIVE_MS"] == 283000 and t["LOAD_MS"] == 358984        # 5m 58s of Get Data
    gone = MSG_451.replace("keeps 10 days;", "keeps 10 days, 1 older date removed;")
    assert svc.run_times(641984, archive_status="done", message=gone)["ARCHIVE_MS"] == 283000
    # a failed archive left no seconds behind: everything stays Get Data time
    assert svc.run_times(641984, archive_status="failed", message="Archive failed: x")["ARCHIVE_MS"] is None
    # the stored ARCHIVE_MS wins over the message
    assert svc.run_times(641984, archive_ms=280500, archive_status="done", message=MSG_451)["ARCHIVE_MS"] == 280500


def test_a_running_run_has_no_times_yet():
    assert set(svc.run_times(None).values()) == {None}


def test_the_run_message_says_where_the_time_went():
    assert svc._took(svc.run_times(115474)) == "Took 1m 55s."
    # rounded like the screens, so the parts add up: 5m 59s + 4m 43s = 10m 42s
    assert svc._took(svc.run_times(641984, 283400)) == "Took 10m 42s: Get Data 5m 59s, archive 4m 43s."
    assert svc._took(svc.run_times(90000, wait_ms=30000)) == "Took 1m 30s: waited 30s for a free slot, Get Data 1m 0s."


def test_the_job_list_carries_the_last_runs_split():
    row = {"JOB_ID": 41, "JOB_NAME": "STORE_STOCK", "CATEGORY": "Stock", "KEY_COLS": None,
           "LR_DURATION_MS": 641984, "LR_ARCHIVE_MS": None, "LR_WAIT_MS": None,
           "LR_ARCHIVE_STATUS": "done", "LR_MESSAGE": MSG_451}
    d = svc._job_row(row)
    assert not any(k.startswith("LR_") for k in d)
    assert (d["LAST_TOTAL_MS"], d["LAST_LOAD_MS"], d["LAST_ARCHIVE_MS"], d["LAST_WAIT_MS"]) == (641984, 358984, 283000, None)
    assert d["LAST_ARCHIVE_STATUS"] == "done" and d["CATEGORY"] == "Stock"


def test_run_history_rows_carry_the_split():
    d = svc._run_row({"RUN_ID": 451, "DURATION_MS": 641984, "ARCHIVE_MS": None, "WAIT_MS": None,
                      "ARCHIVE_STATUS": "done", "MESSAGE": MSG_451})
    assert (d["LOAD_MS"], d["ARCHIVE_MS"]) == (358984, 283000)
    running = svc._run_row({"RUN_ID": 452, "DURATION_MS": None, "ARCHIVE_MS": None, "WAIT_MS": None,
                            "ARCHIVE_STATUS": None, "MESSAGE": None, "STATUS": "running"})
    assert "LOAD_MS" not in running


class _Conn:
    """Stands in for a connection: the categories already in GD_JOB."""
    def __init__(self, existing):
        self.existing = existing

    def execute(self, _sql, params):
        hit = next((c for c in sorted(self.existing) if c.upper() == params["c"].upper()), None)
        return type("R", (), {"scalar": lambda _self: hit})()


def test_category_is_tidied_and_joins_an_existing_spelling():
    c = _Conn(["Masters", "Stock"])
    assert svc.clean_category("  stock ", c) == "Stock"
    assert svc.clean_category("Daily   feeds", c) == "Daily feeds"
    assert svc.clean_category("", c) is None and svc.clean_category(None, c) is None
    with pytest.raises(GetDataError, match="too long"):
        svc.clean_category("x" * 61, c)
