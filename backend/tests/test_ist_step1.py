"""Times in IST, step 1 (Get Data, SAP Data Pulls, connections): the code follows the
switch — UTC until ARS_TIME_IST_SWITCH says the part was switched, IST after
(docs/obsidian/Time Standard (IST).md)."""
from datetime import date, datetime, timedelta, timezone

import pytest

from app.core import ist_time as T
from app.services import get_data_notify as gdn
from app.services import get_data_sync_service as svc
from app.services import get_data_watch as gw
from app.services import sap_pull_service as sap

SWITCH = datetime(2026, 11, 18, 10, 0, 0)          # IST moment of the switch in these tests


# ── the switch state ─────────────────────────────────────────────────────────
def test_before_the_switch_everything_is_as_it_was():
    assert not T.switched(T.STEP1)
    assert T.db_now(T.STEP1) == "SYSUTCDATETIME()"
    assert T.stored_offset(T.STEP1) == timedelta(hours=5, minutes=30)
    assert T.stamp_iso(datetime(2026, 11, 17, 6, 5, 36), T.STEP1) == "2026-11-17T11:35:36+05:30"
    assert T.from_utc(datetime(2026, 11, 17, 6, 0), T.STEP1) == datetime(2026, 11, 17, 6, 0)


def test_after_the_switch_the_part_writes_and_sends_ist(switch_parts):
    switch_parts({T.STEP1: SWITCH})
    assert T.switched(T.STEP1) and T.switched_at(T.STEP1) == SWITCH
    assert T.db_now(T.STEP1) == "SYSDATETIME()"
    assert T.stored_offset(T.STEP1) == timedelta(0)
    assert T.stamp_iso(datetime(2026, 11, 17, 11, 35, 36), T.STEP1) == "2026-11-17T11:35:36+05:30"
    assert T.from_utc(datetime(2026, 11, 17, 6, 0), T.STEP1) == datetime(2026, 11, 17, 11, 30)
    aware = datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc)
    assert T.aware_to_stored(aware, T.STEP1) == datetime(2026, 11, 17, 11, 30)
    assert abs((T.py_now(T.STEP1) - T.now_ist()).total_seconds()) < 2


def test_an_unreadable_switch_table_keeps_the_last_answer(monkeypatch, switch_parts):
    switch_parts({T.STEP1: SWITCH})
    assert T.switched(T.STEP1)

    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(T, "_read_switches", boom)
    monkeypatch.setitem(T._switch_cache, "at", -1e9)
    assert T.switched(T.STEP1)                      # never flips back on an error


# ── load stamps: UTC before the switch moment, IST after ────────────────────
def test_load_stamps_are_read_by_when_they_were_written(switch_parts):
    old_utc = datetime(2026, 11, 18, 1, 30)         # written 07:00 IST, before the switch
    assert T.load_stamp_iso(old_utc) == "2026-11-18T07:00:00+05:30"
    switch_parts({T.STEP1: SWITCH})
    assert T.load_stamp_iso(old_utc) == "2026-11-18T07:00:00+05:30"          # still UTC
    new_ist = datetime(2026, 11, 19, 7, 0)                                   # next morning's load
    assert T.load_stamp_iso(new_ist) == "2026-11-19T07:00:00+05:30"          # IST as stored
    assert T.load_stamp_to_ist(old_utc) == datetime(2026, 11, 18, 7, 0)
    assert T.load_stamp_to_ist(new_ist) == new_ist


def test_table_viewer_zones_only_what_is_still_utc(switch_parts):
    cols = ["STARTED_AT", "COMPLETED_AT", "_PULLED_AT", "JOB_NAME"]
    assert set(T.cell_zoners("GD_RUN", cols)) == {"STARTED_AT", "COMPLETED_AT", "_PULLED_AT"}
    switch_parts({T.STEP1: SWITCH})
    z = T.cell_zoners("GD_RUN", cols)
    assert set(z) == {"_PULLED_AT"}                 # GD_RUN converted: sent as stored
    assert T.cell_zoners("SAP_PULL_DEF", ["NEXT_RUN_AT"]) == {}
    assert set(T.cell_zoners("ARS_RUN_PARAMS_AUDIT", ["RUN_TS"])) == {"RUN_TS"}   # step 3, still UTC
    assert T.cell_zoners("ET_MSA_STK__ARCH", ["_GD_LOADED_AT"]) == {}


# ── Get Data ────────────────────────────────────────────────────────────────
DAILY_7 = {"freq": "daily", "times": ["07:00"]}


def test_next_run_is_stored_on_the_part_clock(switch_parts):
    # 17 Nov 12:00 IST = 06:30 UTC → next 07:00 IST run is 18 Nov
    assert svc.next_run_utc("schedule", DAILY_7, datetime(2026, 11, 17, 6, 30)) == datetime(2026, 11, 18, 1, 30)
    switch_parts({T.STEP1: SWITCH})
    assert svc.next_run_utc("schedule", DAILY_7, datetime(2026, 11, 17, 12, 0)) == datetime(2026, 11, 18, 7, 0)


def test_run_history_dates_and_api_times(switch_parts):
    lo, hi = svc._ist_day_bounds("2026-11-17", "2026-11-17")
    assert (lo, hi) == (datetime(2026, 11, 16, 18, 30), datetime(2026, 11, 17, 18, 30))
    assert svc._iso(datetime(2026, 11, 17, 6, 5, 36)) == "2026-11-17T11:35:36+05:30"
    switch_parts({T.STEP1: SWITCH})
    lo, hi = svc._ist_day_bounds("2026-11-17", "2026-11-17")
    assert (lo, hi) == (datetime(2026, 11, 17), datetime(2026, 11, 18))
    assert svc._iso(datetime(2026, 11, 17, 11, 35, 36)) == "2026-11-17T11:35:36+05:30"
    assert svc._ist_label(datetime(2026, 11, 17, 11, 50)) == "17 Nov 11:50 IST"


def test_snowflake_zoned_values_land_in_ist_after_the_switch(switch_parts):
    conv = svc._converter({"kind": "datetime"})
    v = datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc)
    assert conv(v) == datetime(2026, 11, 17, 6, 0)
    switch_parts({T.STEP1: SWITCH})
    assert conv(v) == datetime(2026, 11, 17, 11, 30)
    assert conv(datetime(2026, 11, 17, 6, 0)) == datetime(2026, 11, 17, 6, 0)   # no zone: as given


def test_change_watch_reads_snowflake_times_on_the_stored_clock(switch_parts):
    tok = int(datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc).timestamp() * 1_000_000_000)
    assert gw.change_time(tok) == datetime(2026, 11, 17, 6, 0)
    assert gw.trigger_label("DB.SCH.STOCK", gw.change_time(tok)) == "change · STOCK 17 Nov 11:30"
    switch_parts({T.STEP1: SWITCH})
    assert gw.change_time(tok) == datetime(2026, 11, 17, 11, 30)
    assert gw.trigger_label("DB.SCH.STOCK", gw.change_time(tok)) == "change · STOCK 17 Nov 11:30"
    cfg = {"window_start": "06:00", "window_end": "22:00", "weekdays": list(range(7)), "quiet_min": 10,
           "min_gap_min": 0}
    now = datetime(2026, 11, 17, 23, 0)             # IST, outside the window
    go, st, msg, _ = gw.decide(cfg, token="2", change_at=datetime(2026, 11, 17, 22, 0), change_table="X",
                               synced_token="1", last_ok_start=None, last_run_start=None, running=False,
                               now=now, sf_now=now)
    assert (go, st) == (False, "waiting_window") and "opens Wed 06:00" in msg


def test_failure_mail_reads_both_clocks(switch_parts):
    assert gdn._ist(datetime(2026, 11, 17, 6, 5)) == "17 Nov 2026, 11:35 IST"
    assert gdn._ist("2026-11-17T06:05:00Z") == "17 Nov 2026, 11:35 IST"
    assert gdn._ist("2026-11-17T11:35:00+05:30") == "17 Nov 2026, 11:35 IST"
    switch_parts({T.STEP1: SWITCH})
    assert gdn._ist(datetime(2026, 11, 17, 11, 35)) == "17 Nov 2026, 11:35 IST"
    assert gdn._ist("2026-11-17T11:35:00+05:30") == "17 Nov 2026, 11:35 IST"
    assert gdn._ist_day(datetime(2026, 11, 17, 23, 50)) == "2026-11-17"


# ── SAP Data Pulls ──────────────────────────────────────────────────────────
class _Row(dict):
    pass


def test_sap_pull_rows_follow_the_switch(switch_parts):
    row = {"LAST_RUN_AT": datetime(2026, 11, 2, 0, 35, 48), "NEXT_RUN_AT": datetime(2026, 11, 18, 6, 0)}
    d = sap._row_to_dict(_Row(row))
    assert d["LAST_RUN_AT"] == "2026-11-02T06:05:48+05:30" and d["NEXT_RUN_AT"] == "2026-11-18T06:00:00+05:30"
    switch_parts({T.STEP1: SWITCH})
    row["LAST_RUN_AT"] = datetime(2026, 11, 2, 6, 5, 48)                    # converted by the switch
    d = sap._row_to_dict(_Row(row))
    assert d["LAST_RUN_AT"] == "2026-11-02T06:05:48+05:30" and d["NEXT_RUN_AT"] == "2026-11-18T06:00:00+05:30"


def test_step1_code_names_no_utc_clock():
    """Step-1 modules ask ist_time for the clock; none names SYSUTCDATETIME / utcnow itself."""
    import inspect
    import re
    from app.services import (bba_inventory_service, get_data_archive, get_data_failures, get_data_scheduler,
                              get_data_snowflake, sap_config_service, sap_scheduler_service,
                              snowflake_config_service, whatsapp_settings_service)
    pat = re.compile(r"SYSUTCDATETIME\(\)|GETUTCDATE|utcnow|timezone\.utc\)|isoformat\(\)\s*\+\s*\"Z\"")
    for m in (svc, gw, gdn, sap, bba_inventory_service, get_data_archive, get_data_failures, get_data_scheduler,
              get_data_snowflake, sap_config_service, sap_scheduler_service, snowflake_config_service,
              whatsapp_settings_service):
        hits = [ln for ln in inspect.getsource(m).splitlines() if pat.search(ln) and not ln.strip().startswith("#")]
        assert not hits, (m.__name__, hits[:3])


def test_bulk_loader_matches_the_classic_loader_on_zoned_times(switch_parts):
    pa = pytest.importorskip("pyarrow")
    from app.services import get_data_bulk as gdb
    ts = pa.array([datetime(2026, 11, 17, 6, 0, tzinfo=timezone.utc)], pa.timestamp("us", tz="UTC"))
    tbl = pa.table({"T": ts})
    spec = [{"kind": "datetime", "sf_name": "T", "sql_name": "T"}]

    def first(out):
        return str(out[0]).split(gdb.FIELD_SEP)[0]
    assert first(gdb._encode(tbl, spec, 1, "2026-11-17 06:00:00")).startswith("2026-11-17 06:00:00")
    switch_parts({T.STEP1: SWITCH})
    assert first(gdb._encode(tbl, spec, 1, "2026-11-17 11:30:00")).startswith("2026-11-17 11:30:00")
