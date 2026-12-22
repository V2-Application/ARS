"""
Listing Part 7 — MBQ growth inside the SELECT INTO (listing_growth, FS-LAR-25).

Offline tests (no DB): prefix discovery stays Grid-Builder-dynamic, the
generated columns follow the legacy ALTER order, promotions replace columns in
place, and every case the SELECT INTO cannot reproduce is refused.

    run with:  python -m pytest tests/test_listing_growth.py -v
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_growth as lg  # noqa: E402

LISTING = [
    "WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ELIG_FLAG",
    "MJ_STK_TTL", "MJ_MBQ", "MJ_REQ", "MJ_STK_TTL_ORIG", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC",
    "FAB", "FAB_STK_TTL", "FAB_MBQ", "FAB_REQ",
    "FIT_MBQ", "FIT_REQ",                  # no FIT_STK_TTL → REQ_REV stays NULL
    "CLR_MBQ",                             # no CLR_REQ → only the MBQ pair
]
PREFIXES = ["MJ", "FAB", "FIT", "CLR", "PIVOTISH"]   # PIVOTISH has no _MBQ → skipped


def test_prefixes_mj_first_dynamic_deduped_pivot_skipped():
    rows = [("MJ_RNG_SEG", 0), ("MJ", 0), ("MJ_GEN_ART", 1), ("mj_fab", 0), ("MJ_FAB", None), ("CUSTOM", 0)]
    assert lg.grid_prefixes_from_rows(rows) == ["MJ", "RNG_SEG", "FAB", "CUSTOM"]
    assert lg.grid_prefixes_from_rows([]) == ["MJ"]


def test_added_columns_follow_the_legacy_alter_order():
    _, added, _ = lg.growth_columns(LISTING, PREFIXES, 110.0)
    assert [n for n, _ in added] == [
        "MJ_MBQ_ORIG", "MJ_MBQ_REV", "MJ_REQ_ORIG", "MJ_REQ_REV",
        "FAB_MBQ_ORIG", "FAB_MBQ_REV", "FAB_REQ_ORIG", "FAB_REQ_REV",
        "FIT_MBQ_ORIG", "FIT_MBQ_REV", "FIT_REQ_ORIG", "FIT_REQ_REV",
        "CLR_MBQ_ORIG", "CLR_MBQ_REV",
    ]
    exprs = dict(added)
    assert exprs["FIT_REQ_REV"] == "CAST(NULL AS FLOAT)"              # no stock column
    assert exprs["MJ_MBQ_REV"] == "CAST(ROUND(ISNULL(CAST([MJ_MBQ] AS FLOAT), 0) * 110.0 / 100.0, 0) AS FLOAT)"
    assert "[MJ_STK_TTL_ORIG]" in exprs["MJ_REQ_REV"]                 # MJ: MIN(WITH_EXC, NO_EXC)
    assert "[MJ_STK_TTL_ORIG]" not in exprs["FAB_REQ_REV"]


def test_promotion_only_when_growth_is_not_100():
    rep, _, lifted = lg.growth_columns(LISTING, PREFIXES, 110.0)
    assert lifted == ["MJ", "FAB", "FIT", "CLR"]
    assert set(rep) == {"MJ_MBQ", "MJ_REQ", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC",
                        "FAB_MBQ", "FAB_REQ", "FIT_MBQ", "FIT_REQ", "CLR_MBQ"}
    assert rep["FIT_REQ"] == "CAST(NULL AS FLOAT)"                    # legacy promotes the NULL REV
    rep100, added100, lifted100 = lg.growth_columns(LISTING, PREFIXES, 100.0)
    assert lifted100 == []
    # the MJ audit pair is refreshed whatever the growth (legacy runs it regardless)
    assert set(rep100) == {"MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC"}
    assert len(added100) == 14


def test_mj_without_raw_stock_snapshot_uses_plain_rev():
    cols = [c for c in LISTING if c != "MJ_STK_TTL_ORIG"]
    rep, added, _ = lg.growth_columns(cols, ["MJ"], 110.0)
    assert "MJ_REQ_WITH_EXC" not in rep
    assert "MJ_STK_TTL_ORIG" not in dict(added)["MJ_REQ_REV"]


def test_select_list_keeps_order_and_replaces_in_place():
    sel, lifted, blk = lg.growth_select_list(LISTING, PREFIXES, 110.0,
                                             {c: "float" for c in LISTING})
    assert blk is None and lifted == ["MJ", "FAB", "FIT", "CLR"]
    items = sel.split(", [")  # crude, but every original column starts a new item
    assert sel.startswith("[WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [ELIG_FLAG], [MJ_STK_TTL], CAST(")
    assert " AS [MJ_MBQ], " in sel and " AS [FAB_REQ], " in sel
    assert sel.index(" AS [MJ_MBQ]") < sel.index("[FAB]") < sel.index(" AS [CLR_MBQ]") < sel.index(" AS [MJ_MBQ_ORIG]")
    assert sel.endswith(" AS [CLR_MBQ_REV]")
    assert len(items) > 1


def test_growth_100_select_list_leaves_mbq_and_req_columns_untouched():
    sel, _, _ = lg.growth_select_list(LISTING, PREFIXES, 100.0)
    for c in ("MJ_MBQ", "MJ_REQ", "FAB_MBQ", "FAB_REQ", "FIT_REQ", "CLR_MBQ"):
        assert f"[{c}], " in sel or sel.endswith(f"[{c}]")


def test_blocker_existing_growth_column():
    _, _, blk = lg.growth_select_list(LISTING + ["FAB_MBQ_REV"], PREFIXES, 110.0)
    assert blk == "FAB_MBQ_REV already on the listing"


def test_blocker_non_float_column_would_change_type():
    types = {c: "float" for c in LISTING}
    types["FAB_MBQ"] = "decimal"
    _, _, blk = lg.growth_select_list(LISTING, PREFIXES, 110.0, types)
    assert blk == "FAB_MBQ is decimal, not float"
    # at 100 % FAB_MBQ is not replaced, so its type does not matter
    assert lg.growth_select_list(LISTING, PREFIXES, 100.0, types)[2] is None


def test_blocker_mj_audit_columns_missing():
    cols = [c for c in LISTING if c != "MJ_REQ_NO_EXC"]
    assert lg.growth_select_list(cols, PREFIXES, 110.0)[2] == \
        "MJ_REQ_NO_EXC missing (legacy UPDATE would fail)"


def test_new_grid_builder_grid_needs_no_code_change():
    cols = LISTING + ["MACRO_MVGR_STK_TTL", "MACRO_MVGR_MBQ", "MACRO_MVGR_REQ"]
    prefixes = lg.grid_prefixes_from_rows([("MJ_FAB", 0), ("MJ_MACRO_MVGR", 0)])
    sel, lifted, blk = lg.growth_select_list(cols, prefixes, 120.0)
    assert blk is None and "MACRO_MVGR" in lifted
    assert sel.endswith(" AS [MACRO_MVGR_REQ_REV]") and " AS [MACRO_MVGR_MBQ], " in sel
