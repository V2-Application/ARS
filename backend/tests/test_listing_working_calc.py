"""
Listing Part 7 — GH/H, PRI/SEC_CT% and ALLOC_FLAG in the SELECT INTO
(listing_working_calc, FS-LAR-25). Offline tests (no DB): grid groups follow
the Part 7 rule, items come in the legacy ALTER order, every value reads what
it read before (post-growth REQ, the GH/H values, PRI_CT%), refusals.

    run with:  python -m pytest tests/test_listing_working_calc.py -v
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_working_calc as wc  # noqa: E402

GB = [
    ("MJ", '["WERKS", "MAJ_CAT"]', "Primary"),
    ("MJ_MERGE_RNG_SEG", '["WERKS", "MAJ_CAT", "MERGE_RNG_SEG"]', "Primary"),
    ("MJ_RNG_SEG", '["WERKS", "MAJ_CAT", "RNG_SEG"]', "Secondary"),
    ("MJ_FAB", '["WERKS", "MAJ_CAT", "FAB"]', "Secondary"),
    ("MJ_GEN_ART", '["WERKS", "MAJ_CAT", "GEN_ART_NUMBER"]', "None"),      # article grid: skipped
    ("MJ_SZ", '["WERKS", "MAJ_CAT", "SZ"]', "None"),
    ("BAD", "not json", "Primary"),
]
HIER = ["MAJ_CAT", "MERGE_RNG_SEG", "RNG_SEG", "FAB", "SZ", "SZ_APPLICABLE"]
LISTING = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ELIG_FLAG",
           "MJ_STK_TTL", "MJ_MBQ", "MJ_REQ", "MERGE_RNG_SEG_MBQ", "MERGE_RNG_SEG_STK_TTL", "MERGE_RNG_SEG_REQ",
           "RNG_SEG_MBQ", "RNG_SEG_REQ", "FAB_MBQ"]


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


def test_grid_groups_follow_the_part7_rule():
    g = wc.grid_groups_from_rows(GB)
    assert g == {"MERGE_RNG_SEG": "Primary", "RNG_SEG": "Secondary", "FAB": "Secondary",
                 "SZ": "None", "MJ": "Primary"}
    assert wc.grid_groups_from_rows([("X_FAB", '["WERKS", "MAJ_CAT", "FAB"]', "Secondary")])["MJ"] == "Primary"
    # a crash mid-loop keeps what was built (legacy try/except around the whole loop)
    assert wc.grid_groups_from_rows([("A", '["WERKS", "MAJ_CAT", "FAB"]', "Primary"),
                                     ("B", '["WERKS", 5]', "Primary")]) == {"FAB": "Primary"}


def test_items_follow_the_legacy_alter_order_and_lists():
    hp = wc.hierarchy_columns(HIER, wc.grid_groups_from_rows(GB), LISTING + ["MJ_REQ_REV"],
                              req=lambda c: f"R({c})")
    assert [n for n, _, _ in hp["items"]] == [
        "GH_MJ", "GH_MERGE_RNG_SEG", "GH_RNG_SEG", "GH_FAB", "GH_SZ",
        "H_MJ", "H_MERGE_RNG_SEG", "H_RNG_SEG", "H_FAB", "H_SZ", "SZ_APPLICABLE"]
    assert hp["pri_gh"] == ["GH_MJ", "GH_MERGE_RNG_SEG"] and hp["pri_h"] == ["H_MJ", "H_MERGE_RNG_SEG"]
    assert hp["sec_gh"] == ["GH_RNG_SEG", "GH_FAB"] and hp["sec_h"] == ["H_RNG_SEG", "H_FAB"]
    items = {n: e for n, _, e in hp["items"]}
    assert items["H_MJ"] == "CASE WHEN ISNULL(R(MJ_REQ), 0) > 0 THEN 1 ELSE 0 END"
    assert items["H_RNG_SEG"].startswith("CASE WHEN ISNULL(R(RNG_SEG_REQ), 0) > 0 THEN 1 ELSE 0 END * (")
    assert items["H_FAB"] == ("(CASE WHEN H.[MAJ_CAT] IS NULL THEN 1 "
                              "ELSE ISNULL(TRY_CAST(H.[FAB] AS INT), 0) END)")       # no FAB_REQ
    assert dict((n, t) for n, t, _ in hp["items"])["SZ_APPLICABLE"] == "NVARCHAR(10)"


def test_select_reads_post_growth_req_and_layers():
    sql, info, blk = wc.working_select(LISTING, None, ["MJ", "MERGE_RNG_SEG", "RNG_SEG", "FAB"], 110.0,
                                       HIER, wc.grid_groups_from_rows(GB), "ARS_LISTING", "ARS_LISTING_WORKING",
                                       elig_filter=True)
    assert blk is None
    s = norm(sql)
    hh = s.split("CROSS APPLY (SELECT ", 1)[1].split(") HH", 1)[0]
    # H_MJ reads the PROMOTED MJ_REQ (growth expression), not L.[MJ_REQ]
    assert "L.[MJ_REQ]" not in hh.split(" AS [GH_SZ]", 1)[1].split(" AS [H_MJ]", 1)[0]
    assert "ROUND(ISNULL(CAST(L.[MJ_MBQ] AS FLOAT), 0) * 110.0 / 100.0, 0)" in hh
    p = s.split(") HH CROSS APPLY (SELECT ", 1)[1].split(") P", 1)[0]
    assert "ISNULL(HH.[H_MJ], 0) + ISNULL(HH.[H_MERGE_RNG_SEG], 0)" in p
    assert "CASE WHEN ISNULL(P.[PRI_CT%], 0) >= 100 THEN 1 ELSE 0 END" in s
    assert "LEFT JOIN [ARS_GRID_HIERARCHY] H WITH (NOLOCK) ON L.[MAJ_CAT] = H.[MAJ_CAT]" in s
    assert s.endswith("WHERE L.[ELIG_FLAG] = 1")
    assert s.index("AS [FAB_MBQ_REV]") < s.index("AS [GH_MJ]") < s.index("AS [SZ_APPLICABLE]") \
        < s.index("AS [PRI_CT%]") < s.index("AS [SEC_CT%]") < s.index("AS [ALLOC_FLAG]")
    assert info["defaults"][:2] == ["GH_MJ", "GH_MERGE_RNG_SEG"] and "SZ_APPLICABLE" not in info["defaults"]
    assert info["defaults"][-3:] == ["PRI_CT%", "SEC_CT%", "ALLOC_FLAG"]


def test_no_hierarchy_table_means_growth_only():
    sql, info, blk = wc.working_select(LISTING, None, ["MJ"], 100.0, None, {}, "T", "W", elig_filter=False)
    assert blk is None and info["hier"] is None and info["defaults"] == []
    s = norm(sql)
    assert "JOIN" not in s and "CROSS APPLY" not in s and "WHERE" not in s and "GH_MJ" not in s


def test_secondary_lists_empty_gives_zero():
    groups = {"MJ": "Primary", "MERGE_RNG_SEG": "Primary"}
    sql, info, _ = wc.working_select(LISTING, None, ["MJ"], 100.0, ["MAJ_CAT", "MERGE_RNG_SEG"], groups,
                                     "T", "W", elig_filter=False)
    assert "CAST(0 AS FLOAT) AS [SEC_CT%]" in norm(sql)


def test_refusals():
    _, _, blk = wc.working_select(LISTING + ["GH_FAB"], None, ["MJ"], 100.0, HIER,
                                  wc.grid_groups_from_rows(GB), "T", "W", elig_filter=False)
    assert blk == "GH_FAB already on the working table"
    _, _, blk = wc.working_select(LISTING + ["MJ_MBQ_REV"], None, ["MJ"], 110.0, HIER, {}, "T", "W", False)
    assert blk == "MJ_MBQ_REV already on the listing"


def test_default_statements():
    assert wc.default_constraint_statements("W", ["GH_MJ", "PRI_CT%"]) == [
        "ALTER TABLE [W] ADD DEFAULT 0 FOR [GH_MJ]", "ALTER TABLE [W] ADD DEFAULT 0 FOR [PRI_CT%]"]
