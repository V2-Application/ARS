"""Get Data › Keep change history (2026-12-16): the settings on the job form, the compare's plan and the run's words.
No database here; the compare itself runs on a real SQL Server in test_get_data_history_sqlserver.py."""
from __future__ import annotations

import json

import pytest

from app.services import get_data_history as gdh
from app.services import get_data_sync_service as gss
from app.services.get_data_snowflake import GetDataError


def col(name, type_="nvarchar", s=0, p=0, len_=100):
    return {"name": name, "type": type_, "len": len_, "p": p, "s": s}


# ── settings ─────────────────────────────────────────────────────────────────
def test_off_by_default_and_days_default_365():
    assert gdh.clean_settings({}, "replace", []) == {"hist_on": 0, "hist_days": 365, "hist_skip": None}


def test_on_needs_a_key_and_full_replace():
    with pytest.raises(GetDataError, match="key column"):
        gdh.clean_settings({"history_on": True}, "replace", [])
    for mode in ("incremental", "append"):
        with pytest.raises(GetDataError, match="Full replace only"):
            gdh.clean_settings({"history_on": True}, mode, ["ST_CD"])
    got = gdh.clean_settings({"history_on": True, "history_days": "90", "history_skip": ["SN", "sn", "UPDATED_AT"]},
                             "replace", ["ST_CD"])
    assert got == {"hist_on": 1, "hist_days": 90, "hist_skip": json.dumps(["SN", "UPDATED_AT"])}


@pytest.mark.parametrize("days", [0, -1, 3651, "x"])
def test_days_out_of_range(days):
    with pytest.raises(GetDataError, match="days must be"):
        gdh.clean_settings({"history_on": True, "history_days": days}, "replace", ["A"])


def test_a_left_out_name_must_be_a_column_name():
    with pytest.raises(GetDataError, match="not a column name"):
        gdh.clean_settings({"history_skip": ["A]; DROP TABLE X"]}, "replace", [])


def test_the_history_table_is_reserved():
    assert "GD_CHANGE_LOG" in gss.RESERVED_TABLES


def test_keys_go_by_their_local_names():
    job = {"KEY_COLS": ["ARTICLE_NUMBER", "ST"], "COLUMN_MAP": [{"source": "st", "name": "ST_CD", "load": True}]}
    assert gdh.local_keys(job) == ["ARTICLE_NUMBER", "ST_CD"]
    assert gdh.local_keys({"KEY_COLS": json.dumps(["A"]), "COLUMN_MAP": None}) == ["A"]


# ── an older page must not switch it off ─────────────────────────────────────
def _update(monkeypatch, cur, payload):
    seen = {}

    class Stop(Exception):
        pass

    def clean(p, job_id):
        seen.update(p)
        raise Stop
    monkeypatch.setattr(gss, "ensure_tables", lambda: None)
    monkeypatch.setattr(gss, "get_job", lambda job_id, raw=False: cur)
    monkeypatch.setattr(gss, "_clean_payload", clean)
    with pytest.raises(Stop):
        gss.update_job(1, payload, "tester")
    return seen


def test_update_keeps_the_settings_when_the_page_does_not_send_them(monkeypatch):
    cur = {"HISTORY_ON": True, "HISTORY_DAYS": 90, "HISTORY_SKIP": ["SN"]}
    got = _update(monkeypatch, cur, {"job_name": "X"})
    assert (got["history_on"], got["history_days"], got["history_skip"]) == (True, 90, ["SN"])
    got = _update(monkeypatch, cur, {"job_name": "X", "history_on": False, "history_days": 30, "history_skip": []})
    assert (got["history_on"], got["history_days"], got["history_skip"]) == (False, 30, [])


def test_the_key_is_checked_only_when_something_changed(monkeypatch):
    asked = []
    monkeypatch.setattr(gdh, "check_keys", lambda t, k: asked.append((t, k)))
    v = {"hist_on": 1, "keys": '["ST_CD"]', "tgt": "T", "cmap": None}
    gss._check_history_key(v)
    gss._check_history_key(v, {"HISTORY_ON": False, "TARGET_TABLE": "T", "KEY_COLS": ["ST_CD"]})
    gss._check_history_key(v, {"HISTORY_ON": True, "TARGET_TABLE": "T", "KEY_COLS": ["SN"]})
    assert asked == [("T", ["ST_CD"])] * 3
    gss._check_history_key(v, {"HISTORY_ON": True, "TARGET_TABLE": "T", "KEY_COLS": ["st_cd"]})      # as it was
    gss._check_history_key({**v, "hist_on": 0, "keys": None})                                        # off
    assert len(asked) == 3


# ── which columns are watched ────────────────────────────────────────────────
def test_every_column_but_the_key_the_left_out_and_the_load_stamps():
    old = [col("ART"), col("MAJ_CAT"), col("MRP", "decimal"), col("UPDATED_AT", "datetime2"), col("OLD_ONE"),
           col("_GD_RUN_ID", "bigint")]
    new = [col("ART"), col("maj_cat"), col("MRP", "decimal"), col("UPDATED_AT", "datetime2"), col("NEW_ONE"),
           col("_GD_RUN_ID", "bigint")]
    p = gdh.Plan("O", "N", old, new, ["art"], ["updated_at"])
    assert [b["name"] for _, b in p.cols] == ["maj_cat", "MRP"]
    assert p.added == ["NEW_ONE"] and p.dropped == ["OLD_ONE"] and p.lost_keys == []


def test_a_new_key_column_waits_for_the_next_load_and_a_missing_one_is_an_error():
    p = gdh.Plan("O", "N", [col("A")], [col("A"), col("K")], ["K"], [])
    assert p.lost_keys == ["K"]
    with pytest.raises(GetDataError, match="K is not in the table"):
        gdh.Plan("O", "N", [col("A"), col("K")], [col("A")], ["K"], [])


def test_comparing_by_kind():
    assert gdh.differs(col("A"), col("A", "varchar")) == "ISNULL(o.[A], '') <> ISNULL(n.[A], '')"
    assert gdh.differs(col("A", "int"), col("A", "bigint")).startswith("(o.[A] <> n.[A] OR")
    assert "ROUND(CAST(o.[A] AS FLOAT), 6)" in gdh.differs(col("A", "float"), col("A", "decimal"))
    assert "CONVERT(NVARCHAR(1000), n.[A])" in gdh.differs(col("A", "int"), col("A"))      # number → text


# ── very big loads ───────────────────────────────────────────────────────────
def test_the_smallest_columns_are_saved_first():
    assert gdh.choose([10, 0, 3, 500, 4], 20) == ([0, 2, 4], [3])
    assert gdh.choose([0, 0], 20) == ([], [])
    assert gdh.choose([30], 20) == ([], [0])


# ── the run's words ──────────────────────────────────────────────────────────
BASE = {"added": [], "dropped": [], "lost_keys": [], "changed": {}, "too_big": {}, "new": 0, "gone": 0, "saved": 0,
        "dups": 0, "empty": 0}


def test_message_counts_what_changed():
    msg, warn = gdh.describe({**BASE, "changed": {"MRP": 4, "MAJ_CAT": 1000}, "new": 85, "gone": 2}, 365, 6.2)
    assert msg == ("Change history: 1,004 values changed in 2 columns (MAJ_CAT 1,000, MRP 4), 85 new, 2 gone "
                   "(kept 365 days; 6s).")
    assert warn == []


def test_message_when_nothing_changed_or_the_columns_changed():
    assert gdh.describe(BASE, 1, 0)[0] == "Change history: nothing changed (kept 1 day; 0s)."
    msg, _ = gdh.describe({**BASE, "changed": {"A": 1}, "added": ["FABRIC"], "dropped": ["OLD_NEW"]}, 365, 1)
    assert "1 value changed in 1 column (A 1)" in msg
    assert "New column FABRIC: watched from the next load." in msg
    assert "No longer in the table, so not watched: OLD_NEW." in msg


def test_warnings_are_one_amber_line_on_the_pages():
    _, warn = gdh.describe({**BASE, "dups": 3, "empty": 1, "too_big": {"MRP": 9_000_000}}, 365, 1)
    assert warn == ["change history left out 3 keys found more than once",
                    "change history left out 1 row with an empty key",
                    "too many changes to save one by one: MRP 9,000,000"]
    # the pages read the warning with this pattern (gdUtils.runWarning): it must not stop half way
    import re
    line = f"1,000 rows. Warning: {'; '.join(warn)}."
    assert re.search(r"Warning: (.*?)\.(?=\s|$)", line).group(1) == "; ".join(warn)


def test_a_failed_history_never_raises(monkeypatch):
    seen = []
    monkeypatch.setattr(gdh, "_compare_once", lambda *a: (_ for _ in ()).throw(RuntimeError("no room on disk")))
    monkeypatch.setattr(gdh, "_record", lambda run_id, rows, status: seen.append((run_id, rows, status)))
    msg, warn = gdh.record_after_swap({"JOB_ID": 1, "HISTORY_DAYS": 30}, 7, "T__OLD", "T")
    assert msg == "" and len(warn) == 1 and "no room on disk" in warn[0] and "not recorded" in warn[0]
    assert seen == [(7, None, "failed")]


# ── the page's questions ─────────────────────────────────────────────────────
def test_dates_default_to_30_days_and_one_key_ignores_them():
    from datetime import date
    base, conds, search, params, d0, d1 = gdh._view(1, None, None, None, "", None, date(2026, 12, 16))
    assert (d0, d1) == (date(2026, 11, 17), date(2026, 12, 16)) and params["d1"] == date(2026, 12, 17)
    base, *_, params, d0, d1 = gdh._view(1, "2026-12-01", "2026-12-02", None, "", "HB05", date(2026, 12, 16))
    assert "KEY_VALUE = :key" in base and "CHANGED_AT" not in base and d0 is None and params["key"] == "HB05"
    with pytest.raises(GetDataError, match="after the last date"):
        gdh._view(1, "2026-12-02", "2026-12-01", None, "", None, date(2026, 12, 16))


def test_only_known_columns_reach_the_sql():
    assert gdh._filters('{"column_name": {"sel": ["MAJ_CAT"]}, "x; DROP": {"sel": ["1"]}}') == {
        "column_name": {"sel": ["MAJ_CAT"]}}
    assert gdh._filters(None) == {} and gdh._filters("[1]") == {}
    with pytest.raises(GetDataError):
        gdh._filters("{")
    assert gdh._order("x; DROP", "asc").startswith("r.CHANGED_AT DESC")
    assert gdh._order("new_value", "desc").startswith("CASE WHEN ISNULL(r.NEW_VALUE")
