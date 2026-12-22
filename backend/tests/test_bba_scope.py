"""
BIN2BIN ALC — store-list filter tests (pure: apply() over in-memory master rows,
no database).

    hub / listing filters        HUB_FILTER, LISTING_FILTER; blank LISTING = 0
    no priority                  STORE_SEQ = RDC → HUB → code; legacy tags / order / seed ignored
    active only                  IS_ACTIVE = 0 → CLOSED / INACTIVE

    run with:  python -m pytest tests/test_bba_scope.py -v
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import bba_scope_service as SC  # noqa: E402


def store(code, rdc="DH24", hub="DK02", listing=1, **kw):
    row = {"ST_CD": code, "ST_NM": code, "RDC": rdc, "HUB": hub, "ST_STATUS": "OLD", "LISTING": listing,
           "OP_DT": "2020-01-01", "ZONE": "NORTH", "REG": "R1", "STATE": "DELHI", "ST_TYP": "STORE",
           "ST_STAT": "ACT", "OLD_NEW": "OLD", "ST_CL_DT": None, "IS_ACTIVE": 1, "HAS_PLANT": 1}
    row.update(kw)
    return row


MASTER = [store("HZ01", rdc="DW01", hub="DB03"), store("HA01", hub="DP01"), store("HB01", hub="DK02"),
          store("HC01", hub="DK02", listing=None), store("HD01", hub="DK02", IS_ACTIVE=0, OLD_NEW="CLOSED")]


def by_code(out):
    return {r["ST_CD"]: r for r in out["rows"]}


def test_no_priority_store_seq_is_rdc_hub_code():
    out = SC.apply({}, MASTER)
    seq = sorted((r["STORE_SEQ"], r["ST_CD"]) for r in out["rows"] if r["INCLUDED"])
    assert [c for _, c in seq] == ["HB01", "HC01", "HA01", "HZ01"]      # DH24/DK02 ×2, DH24/DP01, DW01/DB03
    assert by_code(out)["HD01"]["EXCLUDE_REASON"] == "CLOSED"
    assert all(r["STORE_TAG"] is None for r in out["rows"])


def test_legacy_params_are_ignored():
    out = SC.apply({"tags": "HA01, PREMIUM", "order": "RANDOM", "seed": 7}, MASTER)
    assert "order" not in out["params"] and "tags" not in out["params"]
    assert out["summary"]["stores_in"] == 4
    with pytest.raises(ValueError):
        SC.apply({"priority": "x"}, MASTER)


def test_hub_filter():
    out = SC.apply({"hubs": ["dk02"]}, MASTER)
    rows = by_code(out)
    assert {c for c, r in rows.items() if r["INCLUDED"]} == {"HB01", "HC01"}
    assert rows["HA01"]["EXCLUDE_REASON"] == "HUB_FILTER" and rows["HZ01"]["EXCLUDE_REASON"] == "HUB_FILTER"
    assert rows["HB01"]["HUB"] == "DK02"


def test_listing_filter_blank_counts_as_zero():
    out = SC.apply({"listings": ["1"]}, MASTER)
    rows = by_code(out)
    assert rows["HC01"]["LISTING"] == 0 and rows["HC01"]["EXCLUDE_REASON"] == "LISTING_FILTER"
    assert rows["HB01"]["LISTING"] == 1 and rows["HB01"]["INCLUDED"]
    assert SC.clean_params({"listings": [1, "1.0", None]})["listings"] == ["1", "1", "0"]


def test_active_only_off_keeps_closed():
    out = SC.apply({"active_only": False}, MASTER)
    assert by_code(out)["HD01"]["INCLUDED"]
