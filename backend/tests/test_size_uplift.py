"""Size uplift (option slot plan Phase 4, services/size_uplift.py).

One pass after allocation's TBL step: a design whose sizes cover 40-99 % of the
store's size plan (share = Σ CONT of its sizes ÷ OPT_CONT_BASE) is lifted to its
band's "lift to" share — 40→60, 60→80, 80→100 by default, never above share × 1.5 —
in the sizes it has, from warehouse pieces nobody else gets, within the category
need left, sec-cap and pack size. Off = never called.

Pure pandas fixtures, no DB.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import size_uplift as SU  # noqa: E402
from app.services import rule_engine_pandas as rep  # noqa: E402
from app.services import alloc_notes as AN  # noqa: E402

W, MC, RDC = "HN10", "YGW_PYJAMA", "DW01"
MJ_GRIDS = {"MJ_REQ": {"req_rem": "MJ_REQ_REM", "gh_col": "GH_MJ", "h_rem": "H_MJ_REM", "extras": []}}
ON = SU.norm_settings(True, "TBL")


# ── settings and bands ───────────────────────────────────────────────────
@pytest.mark.parametrize("share, lift, target", [
    (0.30, None, None), (0.399, None, None),
    (0.40, 0.60, 0.60), (0.45, 0.60, 0.60), (0.59, 0.60, 0.60),
    (0.60, 0.80, 0.80), (0.79, 0.80, 0.80),
    (0.80, 1.00, 1.00), (0.95, 1.00, 1.00), (1.00, None, None),
])
def test_bands_lift_to(share, lift, target):
    assert SU.band_target(share, SU.DEFAULT_BANDS) == lift
    got = SU.target_share(share, SU.DEFAULT_BANDS, 1.5)
    assert (got is None) if target is None else got == pytest.approx(target)


def test_max_factor_limits_the_lift():
    # 0.40 × 1.2 = 0.48 < 0.60
    assert SU.target_share(0.40, SU.DEFAULT_BANDS, 1.2) == pytest.approx(0.48)
    # factor 1.0 = no lift at all
    assert SU.target_share(0.45, SU.DEFAULT_BANDS, 1.0) is None


@pytest.mark.parametrize("txt", ["0.4-0.6,0.6-0.8,0.8-1", "40-60, 60-80, 80-100", "40%-60%;60-80;80-100",
                                 "[[0.4,0.6],[0.6,0.8],[0.8,1]]"])
def test_band_text_forms(txt):
    assert SU.parse_bands_text(txt) == SU.DEFAULT_BANDS
    assert SU.bands_text(SU.parse_bands_text(txt)) == SU.DEFAULT_BANDS_TEXT


def test_bad_band_rows_are_dropped():
    assert SU.parse_bands_text("0.6-0.4, x-y, 0.5-1.2, 0.3-0.5") == [(0.3, 0.5)]
    assert SU.parse_bands_text("") == []


def test_settings_normalised():
    s = SU.norm_settings(True, "tbl, rl ,XX", None, {"M_JEANS": "0.5-0.7", " ": "0.4-0.6"}, 9)
    assert s["types"] == ["RL", "TBL"] and s["bands"] == SU.DEFAULT_BANDS
    assert s["cat_bands"] == {"M_JEANS": [(0.5, 0.7)]}               # text rows, blank MAJ_CAT dropped
    assert s["max_factor"] == 3.0
    assert SU.norm_settings(True, "")["on"] is False            # no type ticked = off
    assert SU.norm_settings(False, "TBL")["on"] is False
    rt = SU.settings_from_json(SU.settings_json(SU.norm_settings(True, "TBC", [(0.5, 0.7)], {"X": [(0.3, 0.5)]})))
    assert rt == SU.norm_settings(True, "TBC", [(0.5, 0.7)], {"X": [(0.3, 0.5)]})


def test_cat_bands_accept_rows():
    s = SU.norm_settings(True, "TBL", None, {"M_JEANS": [[0.5, 0.7]]})
    assert s["cat_bands"] == {"M_JEANS": [(0.5, 0.7)]}


# ── spread ───────────────────────────────────────────────────────────────
def test_spread_by_cont():
    assert SU.spread(10, [0.2, 0.3, 0.5], [99, 99, 99], [1, 1, 1]) == [2, 3, 5]


def test_spread_hands_a_dry_size_part_to_the_others():
    take = SU.spread(10, [0.2, 0.3, 0.5], [99, 1, 99], [1, 1, 1])
    assert take[1] == 1 and sum(take) == 10


def test_spread_packs_never_above_extra():
    take = SU.spread(7, [0.3, 0.2, 0.5], [99, 99, 99], [3, 3, 3])
    assert all(t % 3 == 0 for t in take) and sum(take) <= 7


def test_spread_last_sliver_when_pool_is_short_of_a_pack():
    assert SU.spread(6, [1.0], [2], [6]) == [2]


# ── run_pass fixtures ────────────────────────────────────────────────────
def _design(sizes, ga="1133102033", ot="TBL", base=1.0, mbq=20.0, rnd=1.0, wave="TBL_R1", full=0,
            werks=W, st_rank=1.0, rank=10.0, sz_stk=0.0):
    """sizes: (SZ, CONT, SHIP_QTY) rows of one design, PAK 1."""
    rows = []
    for i, (sz, cont, ship) in enumerate(sizes):
        rows.append({
            "WERKS": werks, "RDC": RDC, "MAJ_CAT": MC, "GEN_ART_NUMBER": ga, "CLR": "A_MIX",
            "VAR_ART": f"{ga}{i:03d}", "SZ": sz, "OPT_TYPE": ot, "IS_NEW": int(ot == "TBL"), "I_ROD": 1.0,
            "OPT_PRIORITY_RANK": rank, "ST_RANK": st_rank, "OPT_MBQ": mbq, "CONT": cont,
            "SZ_MBQ": max(np.floor(mbq * cont + 0.5), 1.0), "SZ_MBQ_WH": max(np.floor(mbq * cont + 0.5), 1.0),
            "SZ_STK": sz_stk, "PAK_SZ": 1.0, "FNL_Q": 500.0, "POOL_CONSUMED": float(ship),
            "SHIP_QTY": float(ship), "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0, "ROUND_SHIP": 0.0,
            "ROUND_HOLD": 0.0, "ALLOC_STATUS": "ALLOCATED" if ship else "PENDING", "SKIP_REASON": "",
            "ALLOC_REMARKS": "", "ALLOC_WAVE": wave if ship else "", "ALLOC_ROUND": rnd if ship else 0.0,
            "FULL_OPT": full, "OPT_CONT_BASE": base, "FNL_Q_REM": 0.0,
        })
    return rows


def _frame(*designs):
    df = pd.DataFrame([r for d in designs for r in d])
    rep._add_pool_rdc(df, False)
    return df


def _pool(df, left):
    """left: {(GA, SZ): pieces still in the warehouse}."""
    return {tuple(r[k] for k in rep.POOL_KEYS): float(left.get((r["GEN_ART_NUMBER"], r["SZ"]), 0.0))
            for _, r in df.iterrows()}


def _work(df, stk=0.0, acs=20.0):
    w = df.drop_duplicates(["WERKS", "GEN_ART_NUMBER", "CLR"])[["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE"]]
    return w.assign(STK_TTL=stk, ACS_D=acs).reset_index(drop=True)


# HN10 YGW_PYJAMA: 2 of the 5 plan sizes (10-11Y 0.21, 14Y 0.20 = 41 %) — 9 sent of OPT_MBQ 20
PYJ = [("10-11Y", 0.21, 5.0), ("14Y", 0.20, 4.0)]


def test_a_41_percent_design_is_lifted_to_60_percent():
    df = _frame(_design(PYJ))
    pool = _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50})
    need = {W: 100.0}
    st = SU.run_pass(df, _work(df), pool, rep.POOL_KEYS, need, None, ON)
    # new total = CEIL(20 × 0.60 × 1) = 12; sent 9 → 3 more, by CONT (0.21 : 0.20)
    assert st["lifted"] == 1 and st["pcs"] == 3
    assert df["UPLIFT_QTY"].sum() == 3 and df["SHIP_QTY"].sum() == 12
    assert list(df["SHIP_QTY"]) == [7.0, 5.0] or list(df["SHIP_QTY"]) == [6.0, 6.0]
    assert set(df["OPT_AVAIL_SHARE"]) == {0.41} and set(df["UPLIFT_TARGET"]) == {12}
    assert need[W] == 97 and sum(pool.values()) == 97
    assert (df["POOL_CONSUMED"] == df["SHIP_QTY"]).all()
    assert df["ALLOC_REMARKS"].str.contains(r"SIZE_UPLIFT\(qty=\d+,share=41%,to=60%,total=12\)").any()
    assert set(df["ALLOC_WAVE"]) == {"TBL_R1"} and set(df["ALLOC_ROUND"]) == {1.0}   # ALLOC_SEQ kept
    assert (df["ROUND_SHIP"] == df["UPLIFT_QTY"]).all()


def test_the_whole_curve_counts_sizes_the_warehouse_never_had():
    # base 1.0 = the store's whole plan; a 0.8 design (4 of 5 sizes) → lifted to 1.00
    df = _frame(_design([("S", 0.2, 4), ("M", 0.2, 4), ("L", 0.2, 4), ("XL", 0.2, 4)]))
    pool = _pool(df, {(g, s): 9 for g, s in zip(df["GEN_ART_NUMBER"], df["SZ"])})
    SU.run_pass(df, _work(df), pool, rep.POOL_KEYS, {W: 99.0}, None, ON)
    assert df["SHIP_QTY"].sum() == 20 and df["UPLIFT_QTY"].sum() == 4


def test_no_piece_is_taken_from_anyone():
    df = _frame(_design(PYJ), _design([("10-11Y", 0.21, 0.0), ("14Y", 0.20, 0.0)], ga="1133102099"))
    before = df["SHIP_QTY"].copy()
    pool = _pool(df, {("1133102033", "10-11Y"): 1, ("1133102033", "14Y"): 0})
    SU.run_pass(df, _work(df), pool, rep.POOL_KEYS, {W: 100.0}, None, ON)
    assert (df["SHIP_QTY"] >= before).all()
    assert df["SHIP_QTY"].sum() == before.sum() + 1       # only the 1 piece left in the warehouse
    assert min(pool.values()) >= 0


@pytest.mark.parametrize("change, why", [
    ({"FULL_OPT": 1}, "full option (size A / NA)"),
    ({"OPT_CONT_BASE": np.nan}, "no size plan"),
    ({"OPT_TYPE": "RL"}, "type not ticked"),
])
def test_left_alone(change, why):
    df = _frame(_design(PYJ))
    for k, v in change.items():
        df[k] = v
    before = df["SHIP_QTY"].copy()
    SU.run_pass(df, _work(df), _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50}),
                rep.POOL_KEYS, {W: 100.0}, None, ON)
    assert (df["SHIP_QTY"] == before).all(), why
    assert df["UPLIFT_QTY"].sum() == 0


def test_a_design_that_got_nothing_is_not_lifted():
    df = _frame(_design([("10-11Y", 0.21, 0.0), ("14Y", 0.20, 0.0)]))
    st = SU.run_pass(df, _work(df), _pool(df, {("1133102033", "10-11Y"): 50}), rep.POOL_KEYS, {W: 100.0}, None, ON)
    assert st["designs"] == 0 and df["SHIP_QTY"].sum() == 0


def test_below_the_first_band_and_full_curve_get_nothing():
    low = _frame(_design([("10-11Y", 0.35, 5.0)]))
    SU.run_pass(low, _work(low), _pool(low, {("1133102033", "10-11Y"): 50}), rep.POOL_KEYS, {W: 100.0}, None, ON)
    assert low["UPLIFT_QTY"].sum() == 0 and set(low["OPT_AVAIL_SHARE"]) == {0.35}
    full = _frame(_design([("S", 0.5, 10.0), ("M", 0.5, 10.0)]))
    SU.run_pass(full, _work(full), _pool(full, {("1133102033", "S"): 50}), rep.POOL_KEYS, {W: 100.0}, None, ON)
    assert full["UPLIFT_QTY"].sum() == 0


def test_category_need_left_limits_it():
    df = _frame(_design(PYJ))
    pool = _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50})
    SU.run_pass(df, _work(df), pool, rep.POOL_KEYS, {W: 2.0}, None, ON)
    assert df["UPLIFT_QTY"].sum() == 2
    df = _frame(_design(PYJ))
    st = SU.run_pass(df, _work(df), dict(pool), rep.POOL_KEYS, {W: 0.0}, None, ON)
    assert st["need_used"] == 1 and df["UPLIFT_QTY"].sum() == 0
    df = _frame(_design(PYJ))                                     # no need figure for the store
    SU.run_pass(df, _work(df), dict(pool), rep.POOL_KEYS, {}, None, ON)
    assert df["UPLIFT_QTY"].sum() == 0


def test_store_stock_counts_for_rl():
    rl = SU.norm_settings(True, "RL")
    df = _frame(_design(PYJ, ot="RL"))
    pool = _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50})
    # 12 target − (store 2 + sent 9) = 1
    SU.run_pass(df, _work(df, stk=2.0), pool, rep.POOL_KEYS, {W: 100.0}, None, rl)
    assert df["UPLIFT_QTY"].sum() == 1


def test_below_display_designs_go_first():
    # two designs at the same store share one size's last 2 pieces; B (rank 20) is below display
    a = _design([("10-11Y", 0.21, 9.0), ("14Y", 0.20, 4.0)], ga="1133102033", rank=10.0)
    b = _design([("10-11Y", 0.21, 5.0), ("14Y", 0.20, 4.0)], ga="1133102044", rank=20.0)
    df = _frame(a, b)
    pool = _pool(df, {("1133102033", "14Y"): 0, ("1133102044", "14Y"): 2})
    w = _work(df, acs=20.0)
    SU.run_pass(df, w, pool, rep.POOL_KEYS, {W: 100.0}, None, ON)
    # A: 13 sent ≥ 0.6 × 20 = 12 → at display; B: 9 < 12 → below, takes the 2 pieces first
    got = df.groupby("GEN_ART_NUMBER")["UPLIFT_QTY"].sum().to_dict()
    assert got["1133102044"] == 2 and got["1133102033"] == 0


def test_sec_cap_breach_means_no_uplift():
    calls = []

    def block(state, rows, werks, qty, mj_req_rem_dict=None):
        calls.append(qty)
        return {"action": "block"}, []

    df = _frame(_design(PYJ))
    st = SU.run_pass(df, _work(df), _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50}),
                     rep.POOL_KEYS, {W: 100.0}, {"running": {}}, ON, sec_cap_eval=block)
    assert calls == [3] and st["sec_cap"] == 1 and df["UPLIFT_QTY"].sum() == 0


def test_sec_cap_running_moves_on_admit():
    state = {"running": {"MJ": {(W, MC): 9.0}}}

    def ok(state_, rows, werks, qty, mj_req_rem_dict=None):
        return None, [("MJ", (W, MC))]

    df = _frame(_design(PYJ))
    SU.run_pass(df, _work(df), _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50}),
                rep.POOL_KEYS, {W: 100.0}, state, ON, sec_cap_eval=ok)
    assert state["running"]["MJ"][(W, MC)] == 12.0


def test_category_bands_win():
    cfg = SU.norm_settings(True, "TBL", None, {MC: [(0.4, 0.5)]})
    df = _frame(_design(PYJ))
    SU.run_pass(df, _work(df), _pool(df, {("1133102033", "10-11Y"): 50, ("1133102033", "14Y"): 50}),
                rep.POOL_KEYS, {W: 100.0}, None, cfg)
    assert set(df["UPLIFT_TARGET"]) == {10} and df["UPLIFT_QTY"].sum() == 1


def test_off_does_nothing():
    df = _frame(_design(PYJ))
    snap = df.copy()
    st = SU.run_pass(df, _work(df), _pool(df, {("1133102033", "10-11Y"): 50}), rep.POOL_KEYS, {W: 100.0}, None,
                     SU.norm_settings(False, "TBL"))
    assert st["pcs"] == 0
    pd.testing.assert_frame_equal(df, snap)


# ── engine: the pass inside the MAJ_CAT waterfall ───────────────────────
def _engine_frames():
    rows = (_design([("10-11Y", 0.21, 0.0), ("14Y", 0.20, 0.0)], ga="1133102033")
            + _design([("10-11Y", 0.21, 0.0), ("14Y", 0.20, 0.0), ("15Y", 0.22, 0.0)], ga="1133102044",
                      rank=20.0))
    a = pd.DataFrame(rows)
    a["ALLOC_STATUS"], a["ALLOC_WAVE"], a["ALLOC_ROUND"] = "PENDING", "", 0.0
    a["FNL_Q"] = 30.0
    rep._add_pool_rdc(a, False)
    w = pd.DataFrame([{
        "WERKS": W, "MAJ_CAT": MC, "GEN_ART_NUMBER": ga, "CLR": "A_MIX", "OPT_TYPE": "TBL",
        "LISTED_FLAG": 1, "ALLOC_STATUS": "PENDING", "ALLOC_REMARKS": "", "MJ_REQ_REM": 200.0,
        "ACS_D": 20.0, "STK_TTL": 0.0, "PRI_CT_REM": 100.0, "MSA_FNL_Q_REM": 500.0, "GH_MJ": 1.0,
        "H_MJ_REM": 1.0, "OPT_PRIORITY_RANK": r,
    } for ga, r in (("1133102033", 10.0), ("1133102044", 20.0))])
    return a, w


def _wf(size_uplift):
    a, w = _engine_frames()
    a2, w2 = rep._run_majcat_waterfall(a, w, MJ_GRIDS, size_threshold=0.0, min_size_count=0,
                                       opt_types=["TBL"], tbl_hold_release_retry=False,
                                       size_uplift=size_uplift)
    return a2, w2


def test_engine_off_equals_no_setting():
    a0, w0 = _wf(None)
    a1, w1 = _wf(SU.norm_settings(False, "TBL"))
    pd.testing.assert_frame_equal(a0, a1)
    pd.testing.assert_frame_equal(w0, w1)
    assert "UPLIFT_QTY" not in a0.columns


def test_engine_on_only_adds_pieces():
    off, w_off = _wf(None)
    on, w_on = _wf(ON)
    k = ["GEN_ART_NUMBER", "SZ"]
    m = off.set_index(k)["SHIP_QTY"].to_frame("OFF").join(on.set_index(k)["SHIP_QTY"].to_frame("ON"))
    assert (m["ON"] >= m["OFF"]).all()
    assert on["UPLIFT_QTY"].sum() == m["ON"].sum() - m["OFF"].sum() > 0
    # booked on the listing row like a band: MJ need and MSA left go down by the extra
    up = on["UPLIFT_QTY"].sum()
    assert w_off["MJ_REQ_REM"].iloc[0] - w_on["MJ_REQ_REM"].iloc[0] == pytest.approx(up)
    assert w_on["ALLOC_REMARKS"].str.contains(r"B\[TBL\.UPLIFT\.rk").any()
    assert not w_on["ALLOC_REMARKS"].str.contains(r"\.r99\.").any()
    assert (on["ALLOC_ROUND"] == off["ALLOC_ROUND"]).all()        # ALLOC_SEQ unchanged
    assert set(on["ALLOC_STATUS"]) <= {"ALLOCATED", "PARTIAL", "PENDING", "SKIPPED"}


# ── plain-language notes ────────────────────────────────────────────────
def test_notes_read_the_uplift():
    r = {"SZ": "14Y", "SHIP_QTY": 6, "HOLD_QTY": 0, "ALLOC_STATUS": "ALLOCATED", "I_ROD": 1, "SZ_MBQ": 4,
         "SZ_STK": 0, "OPT_TYPE": "TBL",
         "ALLOC_REMARKS": "B[TBL.r1.rk3] ship=4 hold=0 pool=10->6;SIZE_UPLIFT(qty=2,share=41%,to=60%,total=12)"}
    o = AN.classify_size(r)
    assert "2 of them from the size uplift (SIZE_UPLIFT)" in o["ALLOC_NOTE"]
    assert "Size uplift: 2 more pcs sent" in o["ALLOC_STEPS"] and "41%" in o["ALLOC_STEPS"]
    p = AN.parse_remark(" B[TBL.r1.rk3] ship=10 hold=0 msa=50->40; B[TBL.UPLIFT.rk3] ship=4 hold=0 msa=40->36;")
    assert [x.code for x in p] == ["B", "SIZE_UPLIFT"] and p[1].args["qty"] == "4"


# ── request ─────────────────────────────────────────────────────────────
def test_request_defaults_off():
    from app.api.v1.endpoints.listing import GenerateRequest
    base = dict(alloc_type="FRESH", stock_consider_dt="2026-12-04", picking_dt="2026-12-04")
    g = GenerateRequest(**base)
    assert g.size_uplift is False and g.size_uplift_types == "TBL"
    assert g.size_uplift_bands == SU.DEFAULT_BANDS_TEXT and g.size_uplift_max_factor == 1.5
    g = GenerateRequest(**base, size_uplift=True, size_uplift_types="tbl,RL,zz", size_uplift_bands="40-60,80-100",
                        size_uplift_max_factor=7)
    assert g.size_uplift_types == "RL,TBL" and g.size_uplift_bands == "0.4-0.6,0.8-1" and g.size_uplift_max_factor == 3
    with pytest.raises(Exception):
        GenerateRequest(**base, size_uplift_bands="nonsense")
