"""History & Archive settings: the checks that need no database."""
from datetime import date, datetime

import pytest

from app.services import history_archive as ha
from app.services import history_policy as hp

SPLIT = {"MODE": "SPLIT", "HOT_KEEP_SESSIONS": 3, "ARCHIVE_KEEP_DAYS": 30, "IS_ON": False,
         "REMARKS": None, "TABLE_GROUP": "APPROVE_RUN", "SORT_ORDER": 40}
DATED = {"MODE": "PURGE_ONLY", "HOT_KEEP_SESSIONS": None, "ARCHIVE_KEEP_DAYS": 10, "IS_ON": False}


def test_changes_are_cleaned_and_only_real_ones_kept():
    assert hp.validate_changes(SPLIT, {"HOT_KEEP_SESSIONS": "5", "ARCHIVE_KEEP_DAYS": "30"}) == {"HOT_KEEP_SESSIONS": 5}
    assert hp.validate_changes(SPLIT, {"ARCHIVE_KEEP_DAYS": ""}) == {"ARCHIVE_KEEP_DAYS": None}     # keep for ever
    assert hp.validate_changes(SPLIT, {"ARCHIVE_KEEP_DAYS": 0}) == {"ARCHIVE_KEEP_DAYS": 0}         # no archive
    assert hp.validate_changes(SPLIT, {"IS_ON": 1, "REMARKS": "  "}) == {"IS_ON": True}
    assert hp.validate_changes(DATED, {"HOT_KEEP_SESSIONS": 4}) == {}                               # X unused there


@pytest.mark.parametrize("changes", [
    {"HOT_KEEP_SESSIONS": 0}, {"HOT_KEEP_SESSIONS": ""}, {"HOT_KEEP_SESSIONS": "two"},
    {"HOT_KEEP_SESSIONS": 2.5}, {"ARCHIVE_KEEP_DAYS": -1}, {"MODE": "PURGE_ONLY"},
    {"KEY_COL": "X"}, {"REMARKS": "x" * 501},
])
def test_bad_changes_are_refused(changes):
    with pytest.raises(ValueError):
        hp.validate_changes(SPLIT, changes)


def test_dated_table_needs_y():
    with pytest.raises(ValueError):
        hp.validate_changes(DATED, {"ARCHIVE_KEEP_DAYS": ""})


def test_newest_runs_first_and_ties_stable():
    when = {"a": datetime(2026, 11, 1), "b": datetime(2026, 11, 3), "c": "2026-11-02T10:00:00", "d": None}
    assert hp.newest(when, 2) == ["b", "c"]
    assert hp.newest(when, 9) == ["b", "c", "a", "d"]
    assert hp.newest({"x": date(2026, 1, 1), "y": date(2026, 1, 1)}, 1) == ["y"]
    assert hp.newest(when, 0) == []


def test_cutoff_and_sql_time_text():
    assert hp.cutoff_day(10, date(2026, 11, 12)) == date(2026, 11, 2)
    # 'T' form: read the same under every DATEFORMAT, also for DATETIME
    assert ha._iso_ms(datetime(2026, 11, 5, 16, 5, 31, 733000)) == "2026-11-05T16:05:31.733"
    assert ha._iso_ms(date(2026, 11, 5)) == "2026-11-05T00:00:00.000"


def test_default_rows_start_off_and_are_valid():
    names = [p["TABLE_NAME"] for p in hp.DEFAULT_POLICIES]
    assert len(names) == len(set(names))
    for p in hp.DEFAULT_POLICIES:
        assert p["MODE"] in hp.MODES
        if p["MODE"] == "SPLIT":
            assert p["HOT_KEEP_SESSIONS"] >= 1 and p["TABLE_GROUP"] == hp.APPROVE_GROUP
        else:
            assert p["ARCHIVE_KEEP_DAYS"] is not None
    # smallest first: the order to switch them in
    assert names[0] == "ARS_ALLOC_RDC_SPLIT_HISTORY"


def test_names_follow_the_policy():
    assert ha.names("T")["archive"] == "T_ARCHIVE"
    assert ha.names("T", {"ARCHIVE_TABLE": "T_ARC2"})["archive"] == "T_ARC2"
    assert hp.q("ARS_X") == "dbo.[ARS_X]" and hp.q("##t") == "[##t]"
    assert hp.oid("ARS_X") == "dbo.ARS_X" and hp.oid("##t") == "tempdb..##t"
