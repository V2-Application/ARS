"""
BIN2BIN ALC — Step 5 (approve & release) rules, pure: no database.

Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §9 (→ manual/bin2bin_alc.md §J).

    parse_bins / unknown_bins   the bins an approver leaves out
    classify_change             AP_BIN_CHANGED: pack vs latest LQUA, per bin
    walk_key / transfer_lines   the transfer list: one line per bin, walking order
    clean_reason / verdict      lock release reason; checks → ok / block / warn

The SQL around them is proved live, read-only, by scripts/bba_approve_dryrun.py.

    run with:  python -m pytest tests/test_bba_release.py -v
"""
from __future__ import annotations

import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import bba_release as R  # noqa: E402


# ── the bins left out ───────────────────────────────────────────────────────
def test_parse_bins_text_and_lists():
    assert R.parse_bins(" dh24-a2-0101-b1, DH24-A2-0101-B1\nDH24-A2-0102-C3 ;  ") == ["DH24-A2-0101-B1", "DH24-A2-0102-C3"]
    assert R.parse_bins(["dh24-x", "DH24-X", "", None, "DW01-Y"]) == ["DH24-X", "DW01-Y"]
    assert R.parse_bins(None) == [] and R.parse_bins("") == [] and R.parse_bins([]) == []


def test_parse_bins_keeps_order_and_strips_excel_noise():
    assert R.parse_bins(["B", "A", "B", "C"]) == ["B", "A", "C"]
    assert R.parse_bins(["1111090026.0"]) == ["1111090026"]


def test_unknown_bins():
    assert R.unknown_bins(["A", "B", "C"], {"A", "C"}) == ["B"]
    assert R.unknown_bins([], {"A"}) == []


# ── AP_BIN_CHANGED ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("pack, now, diff, motion, want", [
    (40, 40, 0, False, None),          # untouched
    (40, 0, 3, False, "EMPTY"),        # picked / emptied
    (40, -2, 3, True, "EMPTY"),        # nothing left beats an open movement
    (40, 40, 0, True, "IN_MOTION"),    # a putaway / pick open on the bin
    (40, 38, 1, True, "IN_MOTION"),    # movement is named before the quantity
    (40, 41, 1, False, "QTY"),
    (40, 40, 2, False, "CONTENT"),     # same total, the mix moved
    (40, 40.0004, 0, False, None),     # LQUA decimals round like the build's INT
    (40, 40.6, 1, False, "QTY"),
])
def test_classify_change(pack, now, diff, motion, want):
    assert R.classify_change(pack, now, diff, motion) == want


def test_classify_change_reasons_are_known():
    for args in ((1, 0, 0, False), (1, 1, 0, True), (1, 2, 1, False), (2, 2, 1, False)):
        assert R.classify_change(*args) in R.CHANGE_WORDS


# ── walking order ───────────────────────────────────────────────────────────
def test_walk_key_numbers_as_numbers():
    codes = ["A10-0101-A1", "A2-0102-B1", "A2-0101-B1", "A2-0101-A2", "B1-0001-A1", "A2-0101-A10", "A2-0101-A9"]
    assert sorted(codes, key=R.walk_key) == ["A2-0101-A2", "A2-0101-A9", "A2-0101-A10", "A2-0101-B1", "A2-0102-B1",
                                             "A10-0101-A1", "B1-0001-A1"]


def test_walk_key_real_lgpla_shapes():
    # SAP_LQUA E01 bins look like J4-1305-D5 (aisle-bay-level/position); separators and case do not matter
    assert R.walk_key("j4-1305-d5") == R.walk_key("J4 1305 D5") == R.walk_key("J4-1305-D5")
    assert R.walk_key("J4-1305-D5") < R.walk_key("J4-1305-D10") < R.walk_key("J4-1306-A1") < R.walk_key("K0-0101-A1")
    assert R.walk_key("") == () and R.walk_key(None) == ()


def _row(bin_, art, qty, rdc="DH24", st="HB05", cat="M_TEES", sz="M", excess=0, consumed=None, lgpla=None):
    return {"BIN": bin_, "BIN_RDC": rdc, "LGPLA": lgpla, "ST_CD": st, "ST_NM": st + " name", "ST_RDC": rdc, "CROSS_RDC": 0,
            "ART": art, "MAJ_CAT": cat, "SZ": sz, "GEN_ART_NUMBER": None, "CLR": None, "QTY": qty, "EXCESS": excess,
            "REQ_CONSUMED": qty - excess if consumed is None else consumed, "CONT_PERCENT": 80.0, "THRESHOLD_USED": 75.0}


def test_transfer_lines_one_line_per_bin_in_walking_order():
    rows = [_row("DH24-A10-0101-A1", "1", 5), _row("DH24-A2-0101-B1", "2", 7, cat="M_JEANS", sz="32", excess=2),
            _row("DH24-A2-0101-B1", "3", 3), _row("DW01-A1-0001-A1", "4", 4, rdc="DW01", st="DW05"),
            _row("DH24-A2-0101-A1", "5", 1, lgpla="A2-0101-A1")]
    bins, arts = R.transfer_lines(rows)
    assert [(b["BIN_RDC"], b["LGPLA"], b["WALK_SEQ"]) for b in bins] == [
        ("DH24", "A2-0101-A1", 1), ("DH24", "A2-0101-B1", 2), ("DH24", "A10-0101-A1", 3), ("DW01", "A1-0001-A1", 1)]
    b = bins[1]
    assert (b["UNITS"], b["ARTICLES"], b["CATEGORIES"], b["EXCESS"], b["REQ_CONSUMED"]) == (10, 2, 2, 2, 8)
    assert b["TOP_CATEGORIES"] == "M_JEANS, M_TEES"
    # article lines follow the same walk, each carrying its bin's WALK_SEQ
    assert [(a["BIN"], a["ART"]) for a in arts] == [("DH24-A2-0101-A1", "5"), ("DH24-A2-0101-B1", "2"), ("DH24-A2-0101-B1", "3"),
                                                     ("DH24-A10-0101-A1", "1"), ("DW01-A1-0001-A1", "4")]
    assert [a["WALK_SEQ"] for a in arts] == [1, 2, 2, 3, 1]


def test_transfer_lines_excluded_bins_and_locks():
    rows = [_row("DH24-A1-0001-A1", "1", 5), _row("DH24-A1-0002-A1", "2", 6), _row("DH24-A1-0003-A1", "3", 7)]
    bins, arts = R.transfer_lines(rows, excluded=["DH24-A1-0002-A1"], lock_status={"DH24-A1-0001-A1": "ACTIVE",
                                                                                    "DH24-A1-0003-A1": "DISPATCHED"})
    assert [b["BIN"] for b in bins] == ["DH24-A1-0001-A1", "DH24-A1-0003-A1"]
    assert [b["WALK_SEQ"] for b in bins] == [1, 2]                  # numbering skips nothing
    assert [b["LOCK_STATUS"] for b in bins] == ["ACTIVE", "DISPATCHED"]
    assert "DH24-A1-0002-A1" not in {a["BIN"] for a in arts}


def test_transfer_lines_conserve_units():
    """Every unit of every kept bin is on exactly one bin line and one article line (bins move whole)."""
    rnd = random.Random(7)
    rows = []
    for b in range(60):
        rdc = rnd.choice(["DH24", "DW01"])
        code = f"{rdc}-{rnd.choice('ABCJ')}{rnd.randint(0, 12)}-{rnd.randint(1, 3000):04d}-{rnd.choice('ABCD')}{rnd.randint(1, 9)}"
        for a in range(rnd.randint(1, 6)):
            rows.append(_row(code, f"{b}{a}", rnd.randint(1, 40), rdc=rdc))
    codes = sorted({r["BIN"] for r in rows})
    out = codes[::5]
    bins, arts = R.transfer_lines(rows, excluded=out)
    kept = [r for r in rows if r["BIN"] not in set(out)]
    assert len(bins) == len(codes) - len(out)
    assert sum(b["UNITS"] for b in bins) == sum(a["QTY"] for a in arts) == sum(r["QTY"] for r in kept)
    assert len(arts) == len(kept)
    for rdc in ("DH24", "DW01"):
        seq = [b["WALK_SEQ"] for b in bins if b["BIN_RDC"] == rdc]
        assert seq == list(range(1, len(seq) + 1))
        walk = [R.walk_key(b["LGPLA"]) for b in bins if b["BIN_RDC"] == rdc]
        assert walk == sorted(walk)


# ── lock release reason, verdict ────────────────────────────────────────────
def test_clean_reason():
    assert R.clean_reason("  bin   damaged \n in aisle ") == "bin damaged in aisle"
    assert len(R.clean_reason("x" * 500)) == 200
    for bad in ("", None, "  ok", "a"):
        if len(" ".join(str(bad or "").split())) < 3:
            with pytest.raises(ValueError):
                R.clean_reason(bad)


def test_verdict():
    checks = [{"code": "AP_AGE", "level": "warn", "title": "old"}, {"code": "AP_MSA_FREE", "level": "note", "title": "n"}]
    assert R.verdict(checks) == {"ok": True, "block": [], "warn": ["old"]}
    checks.append({"code": "AP_LOCKED", "level": "block", "title": "locked"})
    v = R.verdict(checks)
    assert not v["ok"] and v["block"] == ["locked"] and v["warn"] == ["old"]
    assert R.verdict([])["ok"]
