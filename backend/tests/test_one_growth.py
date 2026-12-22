"""
One growth number (option slot plan Phase 1, business rule LST_ONE_GROWTH).

OFF (the default) must give exactly today's SQL: Part 3.5 ACS_D, the MIX-line
ACS_D, Part 4b PER_OPT_SALE and Grid Builder OPT_CNT. ON grows ACS_D by
DISP_GR_DGR, counts slots without GR and takes the growth out of the
per-option sale rate. The SQL values are checked on a real SQL Server in
test_one_growth_sqlserver.py.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import business_rules as br  # noqa: E402
from app.services import listing_opt_calc as oc  # noqa: E402
from app.services import one_growth as og  # noqa: E402

from tests.test_grid_lw_growth import FakeConn, gb  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
LISTING_PY = os.path.join(HERE, "..", "app", "api", "v1", "endpoints", "listing.py")


def _ws(s: str) -> str:
    return " ".join(s.split())


# main @ dd77ade, grid_builder.py _calculate_grid_columns OPT_CNT expression
LEGACY_OPT_CNT = """
                    CASE
                        WHEN ISNULL(TRY_CAST([CONT] AS FLOAT), 0) = 0 THEN 0
                        WHEN ISNULL(TRY_CAST([ACS_D] AS FLOAT), 0) = 0 THEN 0
                        ELSE ROUND(ISNULL(TRY_CAST([DISP_Q] AS FLOAT), 0)
                                 * CASE WHEN ISNULL(TRY_CAST([DISP_GR_DGR] AS FLOAT), 0) = 0 THEN 1
                                        ELSE TRY_CAST([DISP_GR_DGR] AS FLOAT) END
                                 * TRY_CAST([CONT] AS FLOAT)
                                 / TRY_CAST([ACS_D] AS FLOAT), 0)
                    END
"""
# main @ dd77ade, listing.py Part 4b (per-step path)
LEGACY_POS = """ROUND(CASE
                            WHEN ISNULL([MJ_DISP_Q],0) = 0 OR ISNULL([ALC_D],0) = 0 THEN 0
                            ELSE ((ISNULL([MJ_MBQ],0) - ISNULL([MJ_DISP_Q],0))
                                   / NULLIF([MJ_DISP_Q],0) * ISNULL([ACS_D],0)) / NULLIF([ALC_D],0)
                        END, 2)"""
CALC_COLS = ["ST_CD", "MAJ_CAT", "ACS_D", "ALC_D", "DISP_GR_DGR", "I_ROD"]


# ── the switch ────────────────────────────────────────────────────────────────
def test_rule_is_seeded_off_and_wired():
    row = next(r for r in br.SEED if r[1] == og.RULE_KEY)
    module, key, name, desc, conseq, vtype, dval, vmin, vmax, choices, wired, active = row
    assert (module, vtype, wired, active) == ("Listing & Alloc", "flag", 1, 0)
    assert "DISP_GR_DGR" in desc and "ACS_D_BASE" in desc
    assert og.RULE_KEY in br.ALGO and "84 slots of 12" in br.ALGO[og.RULE_KEY]


def test_is_on_follows_the_rule_and_fails_off(one_growth_rule, monkeypatch):
    assert og.is_on() is False                      # pinned OFF in conftest
    one_growth_rule["on"] = True
    assert og.is_on() is True

    def boom(key, default):
        raise RuntimeError("rules table unreachable")
    monkeypatch.setattr(og, "_rule_flag", boom)
    assert og.is_on() is False


def test_listing_reads_the_rule_once_per_run():
    src = open(LISTING_PY, encoding="utf-8").read()
    assert src.count("one_growth.is_on()") == 1
    i_read = src.index("_one_growth = one_growth.is_on()")
    assert i_read < src.index("# ── PART 3.5: Populate ACS_D")
    assert '("LISTING",    "one_growth",' in src          # saved with the run's settings


# ── listing Part 3.5 ──────────────────────────────────────────────────────────
def test_part35_off_is_todays_acs_d():
    sets = og.part35_acs_sets("ACS_D", CALC_COLS, False)
    assert sets[0] == "L.[ACS_D] = TRY_CAST(C.[ACS_D] AS FLOAT)"     # the old statement, as is
    assert sets[1:] == ["L.[ACS_D_BASE] = TRY_CAST(C.[ACS_D] AS FLOAT)", "L.[ACS_GR] = 1"]


def test_part35_on_grows_acs_d_and_keeps_the_original():
    sets = og.part35_acs_sets("ACS_D", CALC_COLS, True)
    assert sets[0].startswith("L.[ACS_D] = TRY_CAST(C.[ACS_D] AS FLOAT) * (CASE")
    assert "C.[DISP_GR_DGR]" in sets[0] and "<= 0 THEN 1" in sets[0]
    assert sets[1] == "L.[ACS_D_BASE] = TRY_CAST(C.[ACS_D] AS FLOAT)"
    assert sets[2].startswith("L.[ACS_GR] = (CASE")


def test_part35_on_without_gr_column_behaves_like_off():
    no_gr = [c for c in CALC_COLS if c != "DISP_GR_DGR"]
    assert og.part35_acs_sets("ACS_D", no_gr, True) == og.part35_acs_sets("ACS_D", no_gr, False)
    # legacy column name DPN still works
    assert og.part35_acs_sets("DPN", no_gr, False)[0] == "L.[ACS_D] = TRY_CAST(C.[DPN] AS FLOAT)"


# ── listing Part 3.7 (MIX lines) ──────────────────────────────────────────────
def test_mix_line_off_is_todays_expression():
    e = og.mix_acs_exprs("ACS_D", CALC_COLS, False)
    assert e["ACS_D"] == "MAX(TRY_CAST(C.[ACS_D] AS FLOAT))"       # old dpn_expr
    assert e["ACS_D_BASE"] == e["ACS_D"] and e["ACS_GR"] == "1"
    assert og.mix_acs_exprs(None, CALC_COLS, True) == {"ACS_D": "NULL", "ACS_D_BASE": "NULL", "ACS_GR": "1"}


def test_mix_line_on_takes_the_grown_value():
    e = og.mix_acs_exprs("ACS_D", CALC_COLS, True)
    assert e["ACS_D"].startswith("MAX(TRY_CAST(C.[ACS_D] AS FLOAT) * (CASE")
    assert e["ACS_D_BASE"] == "MAX(TRY_CAST(C.[ACS_D] AS FLOAT))"


# ── listing Part 4b (per-option sale rate) ────────────────────────────────────
def test_per_opt_sale_off_is_unchanged():
    assert _ws(oc.per_opt_sale_expr("MJ_MBQ", "MJ_DISP_Q")) == _ws(LEGACY_POS)
    assert _ws(oc.per_opt_sale_expr("MJ_MBQ", "MJ_DISP_Q", oc.plain, False)) == _ws(LEGACY_POS)


def test_per_opt_sale_on_counts_with_base_and_removes_growth():
    s = _ws(oc.per_opt_sale_expr("MJ_MBQ", "MJ_DISP_Q", oc.plain, True))
    assert "ISNULL([MJ_MBQ],0) - ISNULL([MJ_DISP_Q],0) * ISNULL([ACS_GR],1)" in s
    assert "ISNULL(ISNULL([ACS_D_BASE], [ACS_D]),0)" in s
    q = _ws(oc.per_opt_sale_expr("MJ_MBQ", "MJ_DISP_Q", oc.qualified(), True))
    assert "L.[ACS_D_BASE]" in q and "L.[ACS_GR]" in q


def _ctx(cols, one_growth):
    return oc.build_opt_ctx(
        cols, opt_grid="MJ", md_source=None, seg_src=None, acs_type="float",
        age_threshold=60, hold_days=0, excess_multiplier=2, skip_hold_upc=False,
        apply_hold_seg_app=False, apply_hold_seg_gm=False, one_growth=one_growth)


BASE_COLS = ["WERKS", "MAJ_CAT", "STK_TTL", "ACS_D", "ALC_D", "L-7 DAYS SALE-Q",
             "MJ_MBQ", "MJ_DISP_Q", "OPT_TYPE"]


def test_single_pass_context():
    off, _ = _ctx(BASE_COLS + ["ACS_D_BASE", "ACS_GR"], False)
    assert off["opt"] == {"grid": "MJ", "mbq": "MJ_MBQ", "disp": "MJ_DISP_Q"}   # as before
    on, _ = _ctx(BASE_COLS + ["ACS_D_BASE", "ACS_GR"], True)
    assert on["opt"]["growth"] is True
    no_cols, _ = _ctx(BASE_COLS, True)                       # columns missing → today's formula
    assert "growth" not in no_cols["opt"]
    assert "ACS_D_BASE" in oc.opt_calc_single_pass_sql(on, "T")
    assert "ACS_D_BASE" not in oc.opt_calc_single_pass_sql(off, "T")


# ── Grid Builder OPT_CNT ──────────────────────────────────────────────────────
def test_opt_cnt_sql_off_is_todays_and_on_drops_gr():
    assert _ws(og.opt_cnt_sql("ACS_D", False)) == _ws(LEGACY_OPT_CNT)
    on = _ws(og.opt_cnt_sql("ACS_D", True))
    assert "DISP_GR_DGR" not in on
    assert on == _ws(LEGACY_OPT_CNT).replace(
        " * CASE WHEN ISNULL(TRY_CAST([DISP_GR_DGR] AS FLOAT), 0) = 0 THEN 1"
        " ELSE TRY_CAST([DISP_GR_DGR] AS FLOAT) END", "")


GRID_COLS = ["WERKS", "MAJ_CAT", "SAL_PD", "ALC_D", "ACS_D", "DISP_Q", "DISP_GR_DGR",
             "BGT_SL_GR_DGR", "CONT"]


def _grid_writes(cols):
    conn = FakeConn({"ARS_GRID_MJ": cols})
    gb._calculate_grid_columns(conn, "ARS_GRID_MJ")
    mbq = [w for w in conn.writes if w.startswith("UPDATE [ARS_GRID_MJ] SET [MBQ]")]
    opt = [w for w in conn.writes if w.startswith("UPDATE [ARS_GRID_MJ] SET [OPT_CNT]")]
    return mbq, opt


def test_grid_builder_off(one_growth_rule):
    mbq, opt = _grid_writes(GRID_COLS)
    assert len(opt) == 1 and "DISP_GR_DGR" in opt[0]
    assert "DISP_GR_DGR" in mbq[0]


def test_grid_builder_on_counts_slots_without_gr(one_growth_rule):
    _, opt_off = _grid_writes(GRID_COLS)
    mbq_off, _ = _grid_writes(GRID_COLS)
    one_growth_rule["on"] = True
    mbq_on, opt_on = _grid_writes(GRID_COLS)
    assert len(opt_on) == 1 and "DISP_GR_DGR" not in opt_on[0]
    assert mbq_on == mbq_off                                   # MBQ keeps DISP_Q × GR
    # ON does not need the GR column for the slot count
    _, opt_no_gr = _grid_writes([c for c in GRID_COLS if c != "DISP_GR_DGR"])
    assert len(opt_no_gr) == 1
    one_growth_rule["on"] = False
    _, opt_no_gr_off = _grid_writes([c for c in GRID_COLS if c != "DISP_GR_DGR"])
    assert opt_no_gr_off == []                                 # today: skipped, missing GR


def test_listing_part37_keeps_growth_columns_out_of_the_mix_sums():
    src = open(LISTING_PY, encoding="utf-8").read()
    m = re.search(r"preserve_cols = \{(.*?)\}", src, re.S)
    assert '"ACS_D_BASE"' in m.group(1) and '"ACS_GR"' in m.group(1)
