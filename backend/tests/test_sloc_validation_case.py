"""Store Sloc Validation matches SLOC names the way SQL Server does: trimmed, case ignored.

18-Nov-2026: ARS_STORE_SLOC_SETTINGS had 'LAST 30-DAYS_Sale_Q' (saved in March, KPI SALE)
and ET_STORE_STOCK, now loaded from Snowflake, spells it 'LAST 30-DAYS_SALE_Q'. The page
compared the names exactly, so it listed the feed's spelling as New and the saved row as
"not in feed"; every Save updated the saved row (WHERE sloc=:sloc ignores case on Rep_Data)
but the page still showed New. No database is needed here — the DB reads are faked.
"""
from contextlib import contextmanager
from datetime import datetime

import pytest

from app.api.v1.endpoints import sloc_validation as sv
from app.services import sloc_category as slc

SAVED = [  # id, sloc, kpi, status, created_at, updated_at, category
    (17, "LAST 30-DAYS_Sale_Q", "SALE", "Inactive", datetime(2026, 3, 24), datetime(2026, 11, 18), None),
    (1, "HUB_INTRA", "STK", "Active", datetime(2026, 3, 24), datetime(2026, 3, 24), None),
    (2, "ADHOC", "STK", "Active", datetime(2026, 3, 24), datetime(2026, 3, 24), None),   # grid-only bucket
]
FEED = [{"sloc": "HUB_INTRA", "report_date": "2026-11-18"},
        {"sloc": "LAST 30-DAYS_SALE_Q", "report_date": "2026-11-18"},
        {"sloc": "DW01_NEW_Q", "report_date": "2026-11-18"}]


class _Rows:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows


class _Conn:
    def execute(self, *_a, **_k): return _Rows(SAVED)


class _Engine:
    @contextmanager
    def connect(self): yield _Conn()


@pytest.fixture()
def page(monkeypatch):
    monkeypatch.setattr(sv, "get_data_engine", lambda: _Engine())
    monkeypatch.setattr(sv, "_ensure_table", lambda _e: None)
    monkeypatch.setattr(sv, "_fetch_distinct_slocs", lambda _e: [dict(f) for f in FEED])
    monkeypatch.setattr(sv.cat, "has_column", lambda _c: True)
    monkeypatch.setattr(sv.cat, "load", lambda _c: slc._builtin_rows())
    monkeypatch.setattr(sv.cat, "usage", lambda _c, _cats=None: {})


def test_key_trims_and_ignores_case():
    assert sv._key(" last 30-days_Sale_Q ") == sv._key("LAST 30-DAYS_SALE_Q") == "LAST 30-DAYS_SALE_Q"


def test_saved_sloc_spelled_differently_by_the_feed_is_not_new(page):
    items = {r["sloc"]: r for r in sv.get_sloc_settings(current_user=None).data["items"]}
    assert set(items) == {"HUB_INTRA", "LAST 30-DAYS_SALE_Q", "DW01_NEW_Q", "ADHOC"}   # no second row
    last = items["LAST 30-DAYS_SALE_Q"]
    assert (last["is_new"], last["kpi"], last["status"], last["id"]) == (False, "SALE", "Inactive", 17)
    assert last["saved_as"] == "LAST 30-DAYS_Sale_Q" and not last.get("not_in_feed")
    assert items["HUB_INTRA"]["saved_as"] is None
    assert items["DW01_NEW_Q"]["is_new"] and items["DW01_NEW_Q"]["status"] == "New"     # really new
    assert items["ADHOC"]["not_in_feed"] is True                                          # really gone


def test_sync_counts_only_really_new_slocs(page):
    assert sv.sync_slocs(current_user=None).data == {"new_count": 1, "new_slocs": ["DW01_NEW_Q"]}


def test_row_access_sees_the_saved_row_whatever_the_case(monkeypatch):
    asked = []
    monkeypatch.setattr(sv, "require_access", lambda _u, _p, action, _why: asked.append(action))
    saved = {sv._key(r[1]): {"kpi": r[2], "status": r[3], "category": r[6]} for r in SAVED}
    sv._require_row_access(None, saved, [("LAST 30-DAYS_SALE_Q", "SALE", "Active", None)])
    assert asked == ["STATUS"]       # an existing SLOC switched on, not a new one set up (EDIT)


def test_save_stores_the_feed_spelling():
    assert "SET sloc=:sloc," in " ".join(sv._UPSERT.split())
