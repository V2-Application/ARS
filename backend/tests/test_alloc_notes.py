"""
alloc_notes -- plain-language Result / Why / Note / Steps (pure functions).

Cases are real lines of the 11 Nov 2026 run (tests/alloc_notes_cases.py), the
same ones the "Alloc Status & Reason Codes" page decodes, plus small
hand-made rows for the reasons those five do not cover.
"""
from __future__ import annotations

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from app.services import alloc_notes as an  # noqa: E402
from alloc_notes_cases import CASES  # noqa: E402


def _run(key):
    c = CASES[key]
    return an.classify_option(c["article"], c["sizes"])


# ── The five lines on the page ───────────────────────────────────────────────
def test_girls_cap_user_example():
    """B[RL.r1.rk1] ship=2 hold=0 msa=2->0; SKIP_MSA_EXHAUSTED(rem=0.0); | ship=2;
    hold=0; sizes=1/1; seq=258 -- Stage D called it ALLOCATED; it got 2 of 4."""
    a, s = _run("HA10|1133101986|A_MIX")
    assert a["ALLOC_RESULT"] == an.RESULT_PART
    assert a["ALLOC_WHY"] == "Warehouse ran out"
    assert a["ALLOC_STATUS"] == "PARTIAL"
    assert a["ALLOC_REASON"] == "SHIPPED_PARTIAL"
    assert a["ALLOC_NOTE"] == ("Sent 2 of the 4 pcs the store needs: the warehouse had only 2 "
                               "of this article left.")
    steps = a["ALLOC_STEPS"].splitlines()
    assert steps[0].startswith("1. Round 1 (running article, 1st in the store's queue): sent 2 pcs; "
                               "wanted 4, only 2 left in the warehouse.")
    assert steps[1] == "2. After round 1: no more sent, because the warehouse had none of this article left."
    assert steps[-1] == "3. Total: 2 pcs sent; 1 of 1 size got stock."
    assert s[0]["ALLOC_RESULT"] == an.RESULT_PART and s[0]["ALLOC_WHY"] == "Warehouse ran out"


def test_tee_reason_only_on_a_size_line():
    a, s = _run("HD24|1111106638|COF_BRWN")
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_PART, "Warehouse ran out")
    assert a["ALLOC_NOTE"].startswith("Sent 2 of the 6 pcs the store needs. Size S not sent: "
                                      "no stock of size S was left in the warehouse (it had 1")
    assert "Sizes 2XL, 3XL: sent 2 pcs in all, everything they needed." in a["ALLOC_STEPS"]
    by = {x["SZ"]: o for x, o in zip(CASES["HD24|1111106638|COF_BRWN"]["sizes"], s)}
    assert by["S"]["ALLOC_RESULT"] == an.RESULT_NOT
    assert by["S"]["ALLOC_REASON"] == "BLOCKED_NO_POOL_MSA"
    assert by["2XL"]["ALLOC_RESULT"] == an.RESULT_FULL and by["2XL"]["ALLOC_REASON"] == "SHIPPED_FULL"


def test_purse_full_need_but_second_display_stopped():
    a, s = _run("HK12|1240064802|MNG_YLW")
    assert (a["ALLOC_RESULT"], a["ALLOC_STATUS"]) == (an.RESULT_FULL, "ALLOCATED")
    assert a["ALLOC_NOTE"] == ("Sent 8 pcs, all the store needs now. No more was sent: the store needs "
                               "only 3 more pcs of LS_W_PURSE; at least 4 (half a display of this "
                               "article) is needed.")
    assert s[0]["ALLOC_RESULT"] == an.RESULT_PART and s[0]["ALLOC_WHY"] == "No room to start a new article"


def test_slipper_size_rule_not_warehouse():
    """Stage D said BLOCKED_NO_POOL_MSA; the warehouse had 1,747."""
    a, s = _run("HU86|1251057968|WDY_BRWN")
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_NOT, "Too few sizes available")
    assert a["ALLOC_REASON"] == "BLOCKED_R07_SIZE_CONT_LIVE"
    assert a["ALLOC_NOTE"] == ("Not sent: only sizes 5, 6, 7 are in the warehouse, 38% of this store's "
                               "size range; at least 40% is needed. Sold out in this run: size 8. "
                               "Never in the warehouse: sizes 3, 4.")
    assert "1. Sizes 5, 6, 7, 8: not sent;" in a["ALLOC_STEPS"]          # one line, not four
    assert "The warehouse had 1,747 pcs of this article at the start of the run." in a["ALLOC_STEPS"]
    assert all(o["ALLOC_REASON"] == "BLOCKED_R07_SIZE_CONT_LIVE" for o in s)


def test_jacket_plan_stop_beats_warehouse():
    """Article stop SKIP_PRI_BROKEN (rank 8) wins over the sizes' POOL_EMPTY (10)."""
    a, _ = _run("HU65|1111107252|MLT_GRN")
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_PART, "No room in category or price range plan")
    assert "half a display (4 pcs)" in a["ALLOC_NOTE"]                    # ACS_D 8


# ── Reasons the five lines do not cover ─────────────────────────────────────
def _art(**kw):
    base = dict(WERKS="HJ28", MAJ_CAT="CLN_TOILET CLEANER", GEN_ART_NUMBER=1240061685, CLR="A_MIX",
                OPT_TYPE="TBC", OPT_REQ=47, OPT_MBQ=88, I_ROD=1, ACS_D=88, MSA_FNL_Q=58803,
                MSA_FNL_Q_REM=58803, ALLOC_QTY=0, HOLD_QTY=0, ALLOC_STATUS="NOT_ALLOCATED",
                ALLOC_REASON="BLOCKED_NO_POOL_MSA", ALLOC_REMARKS="")
    base.update(kw)
    return base


def _size(**kw):
    base = dict(SZ="A", OPT_TYPE="TBC", I_ROD=1, SZ_MBQ=88, SZ_STK=41, CONT=1.0, FNL_Q=100,
                FNL_Q_REM=100, PAK_SZ=1, SHIP_QTY=0, HOLD_QTY=0, ALLOC_STATUS="SKIPPED",
                SKIP_REASON="", ALLOC_REMARKS="")
    base.update(kw)
    return base


def test_store_broken_toilet_cleaner():
    """HJ28 12 Nov: MJ_REQ_REM 25 < 0.5 x ACS_D 88 = 44."""
    rem = ("SKIP_STORE_BROKEN(mj_rem=25.0); | ship=0; hold=0; sizes=0/0; seq=6 "
           "NO_POOL_MSA(OPT_REQ=47, MSA_FNL_Q=58803, MSA_FNL_Q_REM=58803)")
    a, _ = an.classify_option(_art(ALLOC_REMARKS=rem), [])
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_NOT, "Category almost full")
    assert a["ALLOC_REASON"] == "BLOCKED_SKIP_STORE_BROKEN"
    assert a["ALLOC_NOTE"] == ("Not sent: CLN_TOILET CLEANER at this store is almost full: only 25 pcs "
                               "of room left, and at least 44 (half a display) is needed before more is sent.")


# ── Run setting mj_need_basis = OPT_NEED (the MAJ_CAT checks on the article's need)
def test_store_broken_on_option_need():
    """OPT_NEED: SKIP_STORE_BROKEN(mj_rem=x,need=n) -- the bar is half of n, not half a display."""
    rem = ("SKIP_STORE_BROKEN(mj_rem=25.0,need=71); | ship=0; hold=0; sizes=0/0; seq=6 "
           "NO_POOL_MSA(OPT_REQ=47, MSA_FNL_Q=58803, MSA_FNL_Q_REM=58803)")
    a, _ = an.classify_option(_art(ALLOC_REMARKS=rem), [], need_basis="OPT_NEED")
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_NOT, "Category almost full")
    assert a["ALLOC_REASON"] == "BLOCKED_SKIP_STORE_BROKEN"
    assert a["ALLOC_NOTE"] == ("Not sent: CLN_TOILET CLEANER at this store is almost full: only 25 pcs "
                               "of room left, and at least 35.5 (half of the 71 pcs this article still "
                               "needs) is needed before more is sent.")
    assert "half a display" not in a["ALLOC_NOTE"] + a["ALLOC_STEPS"]


def _tbl_gate(args, **art_kw):
    rem = f" TBL_MJ_REQ_GATE_FAIL({args});"
    sz = _size(OPT_TYPE="TBL", SZ_STK=0, SKIP_REASON="TBL_MJ_REQ_GATE_FAIL", ALLOC_REMARKS=rem)
    a, s = an.classify_option(_art(OPT_TYPE="TBL", MAJ_CAT="KB_SHORTS", OPT_REQ=60, OPT_MBQ=60,
                                   ALLOC_REMARKS="| ship=0; hold=0; sizes=0/1; seq=9", **art_kw), [sz])
    return a, s[0]


def test_new_article_gate_on_display_and_on_option_need():
    _, s = _tbl_gate("opt_mbq=60,cap_rem=20,cap_pct=100,factor=0.5,threshold=30,allowance=20")
    assert (s["ALLOC_RESULT"], s["ALLOC_WHY"]) == (an.RESULT_NOT, "No room to start a new article")
    assert s["ALLOC_NOTE"] == ("Not sent: the store needs only 20 more pcs of KB_SHORTS; at least 30 "
                               "(half a display of this article) is needed.")
    # OPT_NEED: need= comes first and the threshold is factor x need.
    a, s = _tbl_gate("need=47,opt_mbq=60,cap_rem=20,cap_pct=100,factor=0.5,threshold=23,allowance=20")
    assert s["ALLOC_NOTE"] == ("Not sent: the store needs only 20 more pcs of KB_SHORTS; at least 23 "
                               "(half of the 47 pcs this article needs) is needed.")
    assert "half of the 47 pcs this article needs" in a["ALLOC_NOTE"]
    # A factor other than 0.5 is named as it is.
    _, s = _tbl_gate("opt_mbq=60,cap_rem=20,cap_pct=100,factor=0.6,threshold=36,allowance=20")
    assert "at least 36 (60% of a display of this article)" in s["ALLOC_NOTE"]


def test_plan_check_words_follow_the_run_setting():
    """SKIP_PRI_BROKEN has no basis in its remark: the run's setting decides the words."""
    p = an.parse_remark(" SKIP_PRI_BROKEN(pri=50.0);")[0]
    ctx = {"MAJ_CAT": "M_JEANS", "ACS_D": 10}
    assert an.piece_phrase(p, ctx) == ("only 50% of the store's M_JEANS plans (category, price range) "
                                       "have room for half a display (5 pcs); all of them must")
    assert an.piece_phrase(p, dict(ctx, _need_basis="OPT_NEED")) == (
        "only 50% of the store's M_JEANS plans have enough room (the category plan for half of what "
        "this article needs, the price-range plan for half a display (5 pcs)); all of them must")
    rem = "SKIP_PRI_BROKEN(pri=0.0); | ship=0; hold=0; sizes=0/0; seq=6"
    a, _ = an.classify_option(_art(MAJ_CAT="M_JEANS", ACS_D=10, ALLOC_REMARKS=rem), [], need_basis="OPT_NEED")
    assert a["ALLOC_NOTE"] == ("Not sent: none of the store's M_JEANS plans has enough room (the category "
                               "plan for half of what this article needs, the price-range plan for half a "
                               "display (5 pcs)).")
    a, _ = an.classify_option(_art(MAJ_CAT="M_JEANS", ACS_D=10, ALLOC_REMARKS=rem), [], need_basis="DISPLAY")
    assert a["ALLOC_NOTE"] == ("Not sent: none of the store's M_JEANS plans (category, price range) has "
                               "room for half a display (5 pcs).")


def test_need_basis_setting_and_factor_match_the_engine():
    from app.services import rule_engine_new as rne
    assert an.SKIP_FACTOR == rne.ACS_SKIP_FACTOR
    for v in ("OPT_NEED", "opt_need", " Opt ", "need", "option need"):
        assert an.need_basis_of(v) == rne.mj_need_basis_of(v) == "OPT_NEED"
    for v in (None, "", "DISPLAY", "display", "junk"):
        assert an.need_basis_of(v) == "DISPLAY"
        assert rne.mj_need_basis_of(v) == "DISPLAY"


def test_sec_cap_over_limit_keeps_stage_d_code():
    rem = ("SKIPPED by primary-cap | grid=MJ_MERGE_RNG_SEG | stock 30 + already_shipped_this_run 44 + "
           "this_OPT 26 = 100 would exceed ceiling 84 (= MBQ_ORIG 65 x 130%) by 16 | intended_ship=26 "
           "-> final_ship=0 | pool_untouched=true")
    sz = _size(SKIP_REASON="PRIMARY_CAP_PRE_MJ_MERGE_RNG_SEG(cap=130%,cont=41%)", ALLOC_REMARKS=rem)
    a, s = an.classify_option(_art(MAJ_CAT="LW_NIGHT_SUIT", ALLOC_REMARKS=rem,
                                   ALLOC_REASON="PRIMARY_CAP_PRE_MJ_MERGE_RNG_SEG(cap=130%,cont=41%)"), [sz])
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_NOT, "Plan limit reached")
    assert a["ALLOC_REASON"].startswith("PRIMARY_CAP_PRE_MJ_MERGE_RNG_SEG")
    assert a["ALLOC_NOTE"] == ("Not sent: LW_NIGHT_SUIT in this price range would reach 100 pcs at this "
                               "store (30 in store, 44 sent earlier in this run, 26 for this article), "
                               "above the limit of 84.")


def test_hard_block_no_plan():
    rem = ("SKIPPED by sec-cap hard-block | grid=MJ_FIT | reasons=SEC_CAP_MBQ_ZERO[MJ_FIT] | "
           "grain=(HN50,L_JEANS,BLN_FIT) | intended_ship=10 -> final_ship=0 | pool_untouched=true")
    o = an.classify_size(_size(SKIP_REASON="SEC_CAP_MBQ_ZERO[MJ_FIT]", ALLOC_REMARKS=rem, MAJ_CAT="L_JEANS"))
    assert (o["ALLOC_RESULT"], o["ALLOC_WHY"]) == (an.RESULT_NOT, "No plan for this store")
    assert o["ALLOC_NOTE"] == "Not sent: the store has no plan quantity for L_JEANS in fit BLN_FIT."


def test_half_pack_and_already_stocked():
    o = an.classify_size(_size(SKIP_REASON="PAK_SZ_GATE", ALLOC_REMARKS=" PAK_SZ_GATE(req=1,pak=12);"))
    assert o["ALLOC_NOTE"] == "Not sent: the need of 1 pc is less than half a pack of 12."
    o = an.classify_size(_size(SZ="7", SKIP_REASON="ALREADY_STOCKED", SZ_STK=1, SZ_MBQ=1))
    assert (o["ALLOC_RESULT"], o["ALLOC_WHY"]) == (an.RESULT_NONEED, "Store already has enough")
    assert o["ALLOC_NOTE"] == "Not needed: the store already has 1 pc of size 7, which covers what it needs."


def test_pack_rounded_down():
    o = an.classify_size(_size(OPT_TYPE="TBL", SHIP_QTY=12, SZ_MBQ=16, SZ_MBQ_WH=16, SZ_STK=0, PAK_SZ=12,
                               ALLOC_STATUS="PARTIAL", ALLOC_REMARKS=" B[TBL.r1.rk4] ship=12 hold=0; "
                               "PAK_SZ_SHIP(from=16,to=12,pak=12);"), single=True)
    assert (o["ALLOC_RESULT"], o["ALLOC_WHY"]) == (an.RESULT_PART, "Rounded to whole packs")
    assert "it goes in whole packs of 12, so 16 was rounded down to 12" in o["ALLOC_NOTE"]


def test_sizes_not_in_warehouse_when_every_size_sent():
    """OPT_REQ 10, the warehouse had two sizes and both got all they needed."""
    sizes = [_size(SZ=z, OPT_TYPE="RL", SHIP_QTY=1, SZ_MBQ=1, SZ_STK=0, ALLOC_STATUS="ALLOCATED",
                   ALLOC_REMARKS=" B[RL.r1.rk2] ship=1 hold=0;") for z in ("40", "44")]
    a, _ = an.classify_option(_art(OPT_TYPE="RL", OPT_REQ=10, ALLOC_QTY=2,
                                   ALLOC_REMARKS="B[RL.r1.rk2] ship=2 hold=0 msa=154->152; | ship=2; "
                                                 "hold=0; sizes=2/2; seq=195"), sizes)
    assert (a["ALLOC_RESULT"], a["ALLOC_WHY"]) == (an.RESULT_PART, "Some sizes not in warehouse")
    assert a["ALLOC_NOTE"] == "Sent 2 of the 10 pcs the store needs: the warehouse has none of its other sizes."


def test_not_needed_when_opt_req_zero():
    rem = "SKIP_PRI_BROKEN(pri=0.0); | ship=0; hold=0; sizes=0/0; seq=6 NO_REQ(OPT_REQ=0, OPT_MBQ=0/7)"
    a, _ = an.classify_option(_art(OPT_REQ=0, ALLOC_REMARKS=rem), [])
    assert a["ALLOC_RESULT"] == an.RESULT_NONEED
    assert a["ALLOC_REASON"] == "BLOCKED_NO_REQ"


def test_copied_remark_in_skip_reason_uses_last_stop():
    w, code = an.why_of_skip(" B[RL.r1.rk1] ship=7 hold=0 msa=13->6; SKIP_PRI_BROKEN(pri=50.0);")
    assert (w, code) == ("NO_ROOM_PLAN", "SKIP_PRI_BROKEN")
    assert an.why_of_skip("SEC_CAP_GRID_NULL[MJ_FIT],SEC_CAP_MBQ_ZERO[MJ_FIT]")[0] == "DETAIL_MISSING"
    assert an.why_of_skip("MBQ_CAP_OVERSHOOT(RL,need=8,cap=5,overshoot=3)")[0] is None


def test_listing_gates_in_words():
    why, note = an.listing_gate_texts("R05_REQ_POS;R06_PRI_100;R09_HEADROOM_TRIVIAL;", "NO_DEMAND", "M_JEANS")
    assert why == "Store does not need it"
    assert note == ("Not in this run: the store's stock already covers what it needs; the store's M_JEANS "
                    "plan (category or price range) has no room; M_JEANS at this store is already close "
                    "to target.")
    assert an.listing_gate_texts("", "NO_DISPLAY", "KB_SHORTS")[1] == \
        "Not in this run: the store has no display space set for KB_SHORTS."


def test_words_are_ascii_and_within_column_sizes():
    for key in CASES:
        a, s = _run(key)
        for o in [a] + s:
            for col, mx in (("ALLOC_NOTE", an.NOTE_MAX), ("ALLOC_STEPS", an.STEPS_MAX)):
                assert len(o[col]) <= mx
                o[col].encode("ascii")
            assert o["ALLOC_WHY"] in {v[1] for v in an.REASONS.values()}
            assert len(o["ALLOC_REASON"]) <= 80


@pytest.mark.parametrize("remark", [
    None, "", "garbage", "B[RL.r1.rk?] ship=0 hold=0;", "SKIPPED by sec-cap | grid=",
    "PAK_SZ_ROUND(from=9,to=8,pak=4,short=pool=0);", "GATE_ZEROED(was_ship=4, was_hold=0, reason=RL_MJ_REQ_GATE_FAIL)",
])
def test_odd_remarks_never_raise(remark):
    o = an.classify_size(_size(ALLOC_REMARKS=remark, SKIP_REASON=remark))
    assert o["ALLOC_NOTE"]
