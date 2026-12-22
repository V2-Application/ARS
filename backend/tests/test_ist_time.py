"""app.core.ist_time — UTC-stored stamps go out as IST, IST stamps are never shifted."""
from datetime import date, datetime, timedelta, timezone

from app.core import ist_time as T


def test_sap_run_402_reads_1234_ist():
    # SAP_PULL_RUN 402: STARTED_AT stored by SYSUTCDATETIME() as 07:04:58.617.
    assert T.utc_iso(datetime(2026, 10, 17, 7, 4, 58, 617000)) == "2026-10-17T12:34:58.617000+05:30"


def test_utc_iso_accepts_strings_and_zoned_values():
    assert T.utc_iso("2026-10-17 07:04:58") == "2026-10-17T12:34:58+05:30"
    assert T.utc_iso("2026-10-17T07:04:58Z") == "2026-10-17T12:34:58+05:30"
    # Already zoned (Snowflake LAST_ALTERED carries -07:00): converted, not re-labelled.
    sf = datetime(2026, 10, 16, 12, 33, 10, tzinfo=timezone(timedelta(hours=-7)))
    assert T.utc_iso(sf) == "2026-10-17T01:03:10+05:30"


def test_utc_late_evening_rolls_to_next_ist_day():
    assert T.utc_iso(datetime(2026, 10, 16, 19, 35, 49)) == "2026-10-17T01:05:49+05:30"


def test_ist_iso_labels_without_shifting():
    assert T.ist_iso(datetime(2026, 10, 18, 6, 0)) == "2026-10-18T06:00:00+05:30"
    assert T.ist_iso(datetime(2026, 10, 17, 7, 4, 58, tzinfo=timezone.utc)) == "2026-10-17T12:34:58+05:30"


def test_pass_through_values():
    for v in (None, "", "n/a", 42, date(2026, 10, 17)):
        assert T.utc_iso(v) == v
        assert T.ist_iso(v) == v


def test_now_ist_is_utc_plus_0530():
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    diff = T.now_ist() - utc
    assert abs(diff - timedelta(hours=5, minutes=30)) < timedelta(seconds=5)


def test_zone_fields_helpers():
    row = {"STARTED_AT": datetime(2026, 10, 17, 7, 4, 58), "NAME": "x", "ALLOC_DATE": date(2026, 10, 17)}
    T.zone_utc_fields(row, ["STARTED_AT", "MISSING"])
    assert row == {"STARTED_AT": "2026-10-17T12:34:58+05:30", "NAME": "x", "ALLOC_DATE": date(2026, 10, 17)}
    raw = {"_pulled_at": datetime(2026, 10, 17, 1, 0), "LGPLA": "A1"}
    T.zone_utc_fields_ci(raw, T.UTC_AUDIT_COLUMNS)
    assert raw["_pulled_at"] == "2026-10-17T06:30:00+05:30"


def test_compute_next_run_uses_ist_clock(monkeypatch):
    from app.services import report_scheduler_service as rs

    fixed = datetime(2026, 10, 17, 5, 59)  # IST wall time
    monkeypatch.setattr(rs, "now_ist", lambda: fixed)
    assert rs.compute_next_run({"freq": "daily", "times": ["06:00"]}) == datetime(2026, 10, 17, 6, 0)
    fixed = datetime(2026, 10, 17, 6, 1)
    monkeypatch.setattr(rs, "now_ist", lambda: fixed)
    assert rs.compute_next_run({"freq": "daily", "times": ["06:00"]}) == datetime(2026, 10, 18, 6, 0)


def test_ist_to_utc_for_filters():
    # An audit filter "from 17 Oct 00:00 IST" must start at 16 Oct 18:30 UTC.
    assert T.ist_to_utc(datetime(2026, 10, 17)) == datetime(2026, 10, 16, 18, 30)
    assert T.ist_to_utc(datetime(2026, 10, 17, 7, 4, 58, tzinfo=timezone.utc)) == datetime(2026, 10, 17, 7, 4, 58)
    assert T.ist_to_utc(None) is None


def test_user_response_sends_ist():
    from app.schemas.auth import UserResponse

    u = UserResponse(id=1, username="a", mobile_no="1", full_name="x", is_active=True, is_locked=False,
                     last_login=datetime(2026, 10, 17, 8, 2, 21), created_at=datetime(2026, 1, 1))
    for out in (u.model_dump(mode="json"), u.model_dump()):  # endpoints use both
        assert out["last_login"] == "2026-10-17T13:32:21+05:30"
        assert out["created_at"] == "2026-01-01T05:30:00+05:30"


def test_utc_columns_for_table_viewer():
    cols = ["RUN_ID", "STARTED_AT", "completed_at", "NEXT_RUN_AT", "_PULLED_AT"]
    assert T.utc_columns("SAP_PULL_RUN", cols) == {"STARTED_AT", "completed_at", "_PULLED_AT"}
    assert T.utc_columns("dbo.[SAP_PULL_DEF]", ["NEXT_RUN_AT", "LAST_RUN_AT"]) == {"LAST_RUN_AT"}
    # an IST table: only the load-audit column is UTC
    assert T.utc_columns("ARS_PEND_ALC", ["APPROVED_AT", "_GD_LOADED_AT"]) == {"_GD_LOADED_AT"}
