"""Slot counter (option slot plan Phase 3) — the blueprint's worked walls.

HN42 × YBW_PYJAMA (1-Dec): plan 12, ACS_D 12, MIX factor 1.2, need 32.
HO20 × M_JEANS (1-Dec): plan 84, ACS_D 10, MIX factor 1.2 (12 pcs a MIX slot), need 181.
"""
from app.services.slot_counter import (Design, Settings, Wall, count_wall, displays, is_half,
                                       mix_slots, round_half_up)

S = Settings(display_pct=0.6, default_acs=18, mix_f=1.2)


def _hn42():
    d = [
        Design(0, "MIX", "MIX", stk=28),
        # step 2 — live
        Design(1131101238, "A_MIX", "RL", stk=55, i_rod=2, opt_status="WRL"),
        Design(1130153302, "BIS_BEG", "L", stk=15, opt_status="L"),
        Design(1130153259, "JET_BLK", "RL", stk=11, opt_status="WRL"),
        Design(1131100786, "MCH_BRWN", "L", stk=8, opt_status="L"),
        Design(1131100572, "CML", "L", stk=8, opt_status="L"),
        # step 3 — top-ups
        Design(1131096824, "ECRU", "TBC", stk=2, sent=10, seq=5, opt_status="RL"),
        Design(1131093200, "ASH_GRY", "TBC", stk=1, opt_status="MIX"),
        Design(1131093406, "ECRU", "TBC", stk=2, opt_status="MIX"),
        Design(1131096867, "NTRL_BEG", "TBC", stk=3, opt_status="MIX"),
        # step 4 — new designs
        Design(1131104032, "A_MIX", "TBL", sent=23, i_rod=2, seq=9, opt_status="NL"),
        Design(1131104033, "A_MIX", "TBL", opt_status="UNQ"),
        Design(1131104089, "A_MIX", "TBL", opt_status="UNQ"),
        Design(1131104092, "A_MIX", "TBL", opt_status="UNQ"),
        Design(1131101162, "NTRL_BEG", "TBL", opt_status="UNQ"),
        Design(1131103961, "NAV_BLU", "TBL", opt_status="UNQ"),
    ]
    return Wall("HN42", "YBW_PYJAMA", plan=12, acs=12, need=32), d


def test_rules():
    assert displays(23, 12, 2, S) == 2          # 12 + 11 (11 ≥ 7.2)
    assert displays(55, 12, 2, S) == 2          # capped at I_ROD
    assert displays(15, 12, 2, S) == 1          # 12 + 3 (3 < 7.2)
    assert displays(7.2, 12, 1, S) == 1
    assert displays(7, 12, 1, S) == 0
    assert displays(30, 12, None, S) == 1       # I_ROD blank = 1
    assert round_half_up(22.5) == 23 and round_half_up(1.94) == 2 and round_half_up(2.36) == 2
    assert mix_slots({"": 28}, 12, 1.2) == 2
    assert mix_slots({"P": 17, "V": 19, "E": 1}, 12, 1.2) == 2     # blueprint: 2 by segment
    assert mix_slots({"": 37}, 12, 1.2) == 3                       # 3 as one line
    assert not is_half(5, 12, S)
    assert is_half(5, 12, Settings(half_from=0.4)) and not is_half(4.7, 12, Settings(half_from=0.4))


def test_hn42_wall_step_by_step():
    wall, d = _hn42()
    r = count_wall(wall, d, S)
    w = r["wall"]
    assert w["MJ_SLOT_PLAN"] == 12
    assert w["MJ_SLOT_MIX1"] == 2
    assert w["MJ_SLOT_L"] == 6 and w["MJ_SLOT_ROOM1"] == 4
    assert w["MJ_SLOT_TBC"] == 1 and w["MJ_SLOT_MIX2"] == 0 and w["MJ_SLOT_ROOM2"] == 3
    assert w["MJ_SLOT_NL"] == 2 and w["MJ_SLOT_NOSLOT"] == 0
    assert w["MJ_SLOT_MIX"] == 2 and w["MJ_MIX_STK"] == 34
    assert w["MJ_SLOT_OPEN"] == 1 and w["MJ_SLOT_OPEN_WHY"] == "NEED_USED"
    assert w["MJ_SLOT_SENT"] == 33 and w["MJ_SLOT_OVER"] == 0
    by = {(x.gen_art, x.clr): x for x in d}
    assert (by[(1131096824, "ECRU")].first, by[(1131096824, "ECRU")].tag) == (9, "RL")
    t = by[(1131104032, "A_MIX")]
    assert (t.first, t.last, t.hooks, t.tag) == (10, 11, 2, "NL")
    assert by[(1131101238, "A_MIX")].hooks == 2 and by[(1131101238, "A_MIX")].tag == "WRL"
    assert by[(1131093406, "ECRU")].tag == "MIX"
    assert by[(1131104033, "A_MIX")].tag == "UNQ" and by[(1131104033, "A_MIX")].hooks == 0
    lines = r["lines"]
    assert [ln["SLOT_NO"] for ln in lines] == list(range(1, 13))
    tags = [ln["SLOT_TAG"] for ln in lines]
    assert tags[:2] == ["MIX", "MIX"] and tags[8:] == ["RL", "NL", "NL", "OPEN"]
    assert sorted(tags[2:8]) == ["L", "L", "L", "WRL", "WRL", "WRL"]     # slots 3–8, live designs
    assert lines[-1]["SLOT_NOTE"] == "NEED_USED"


def test_listing_time_count_stops_after_step_2():
    wall, d = _hn42()
    w = count_wall(wall, d, S, after_alloc=False)["wall"]
    assert (w["MJ_SLOT_MIX1"], w["MJ_SLOT_L"], w["MJ_SLOT_ROOM1"]) == (2, 6, 4)
    assert "MJ_SLOT_NL" not in w


def test_replay_gives_the_same_numbers():
    a = count_wall(*_hn42(), S)
    b = count_wall(*_hn42(), S)
    assert a["wall"] == b["wall"] and a["lines"] == b["lines"]


def test_hn42_by_segment_mix_slots():
    # MAJ + RNG: P 14 + 3 top-up pcs = 17, V 16 + 3 = 19, E 1 → 1 + 1 + 0 = 2 slots
    wall = Wall("HN42", "YBW_PYJAMA", plan=12, acs=12, need=32)
    d = [Design(0, "MIX", "MIX", stk=14, bag="P"), Design(0, "MIX", "MIX", stk=16, bag="V"),
         Design(0, "MIX", "MIX", stk=1, bag="E"),
         Design(1, "A", "TBC", stk=3, bag="P", opt_status="MIX"),
         Design(2, "B", "TBC", stk=3, bag="V", opt_status="MIX")]
    w = count_wall(wall, d, S)["wall"]
    assert w["MJ_SLOT_MIX1"] == 2 and w["MJ_SLOT_MIX"] == 2 and w["MJ_MIX_STK"] == 37


def _ho20(n_nl_free=9):
    """84 slots, ACS 10. MIX 270 → 23. 41 live (one I_ROD 2 with 17 pcs) = 42 slots.
    2 TBC reach display, 46 stay below with 102 pcs → MIX 372 → 31 (+8). 13 TBL reach display."""
    d = [Design(0, "MIX", "MIX", stk=270)]
    d.append(Design(1112133615, "A_MIX", "L", stk=17, i_rod=2, opt_status="L"))
    for i in range(40):
        d.append(Design(1112000000 + i, "LIVE", "L", stk=10, opt_status="L"))
    d.append(Design(1112100001, "OLV_GRN", "TBC", stk=1, sent=9, seq=1, opt_status="RL"))
    d.append(Design(1112100002, "DP_BLK", "TBC", stk=5, sent=2, seq=2, opt_status="RL"))
    for i, p in enumerate([2] * 36 + [3] * 10):     # 46 top-ups below display, 102 pcs
        d.append(Design(1112200000 + i, "TOPUP", "TBC", stk=p, opt_status="MIX"))
    sent = [7, 10, 10, 10, 10, 10, 10, 10, 10, 10, 9, 9, 10]
    irod = [1] * 10 + [2, 2, 2]
    for i, (q, ir) in enumerate(zip(sent, irod)):
        d.append(Design(1112300000 + i, "NEW", "TBL", sent=q, i_rod=ir, seq=100 + i, opt_status="NL"))
    return Wall("HO20", "M_JEANS", plan=84, acs=10, need=181), d


def test_ho20_wall_ends_with_four_no_slot():
    wall, d = _ho20()
    r = count_wall(wall, d, S)
    w = r["wall"]
    assert w["MJ_SLOT_MIX1"] == 23                       # 270 ÷ 12 = 22.5 → 23
    assert w["MJ_SLOT_L"] == 42 and w["MJ_SLOT_ROOM1"] == 19
    assert w["MJ_SLOT_TBC"] == 2
    assert w["MJ_MIX_STK"] == 372                        # 270 + 102 from the top-ups
    assert w["MJ_SLOT_MIX2"] == 8 and w["MJ_SLOT_ROOM2"] == 9    # 372 ÷ 12 = 31 → +8
    assert w["MJ_SLOT_NL"] == 9 and w["MJ_SLOT_NOSLOT"] == 4
    assert w["MJ_SLOT_OPEN"] == 0 and w["MJ_SLOT_OPEN_WHY"] is None
    tbl = [x for x in d if x.opt_type == "TBL"]
    assert [x.tag for x in tbl] == ["NL"] * 9 + ["NO_SLOT"] * 4
    assert [x.first for x in tbl[:9]] == list(range(76, 85))     # slots 76–84
    assert all(x.over == 1 for x in tbl[9:])
    no_slot_lines = [ln for ln in r["lines"] if ln["SLOT_TAG"] == "NO_SLOT"]
    assert len(no_slot_lines) == 4 and all(ln["SLOT_NO"] is None for ln in no_slot_lines)
    assert sum(x.sent for x in tbl[9:]) == 38                    # 4 designs, 38 pcs


def test_tbl_round_by_round():
    # 3 free slots, two I_ROD-2 designs each filling 2 displays: both get a first slot
    # before either gets a second → A 1st, B 1st, A 2nd; B's second display has no slot.
    wall = Wall("X", "Y", plan=3, acs=10, need=100)
    d = [Design(1, "A", "TBL", sent=20, i_rod=2, seq=1), Design(2, "B", "TBL", sent=20, i_rod=2, seq=2)]
    count_wall(wall, d, S)
    a, b = d
    assert (a.first, a.last, a.hooks, a.tag) == (1, 3, 2, "NL")
    assert (b.first, b.last, b.hooks, b.tag, b.over) == (2, 2, 1, "NL", 1)


def test_tbc_on_a_full_wall_is_rl_over_the_plan():
    wall = Wall("X", "Y", plan=1, acs=10, need=50)
    d = [Design(1, "LIVE", "L", stk=10, opt_status="L"),
         Design(2, "TOP", "TBC", stk=3, sent=7, seq=1, opt_status="RL")]
    w = count_wall(wall, d, S)["wall"]
    assert d[1].tag == "RL" and d[1].over == 1 and d[1].first == 2
    assert w["MJ_SLOT_OVER"] == 1 and w["MJ_SLOT_OPEN"] == 0


def test_tbl_shipped_below_display_goes_to_mix_at_the_end():
    wall = Wall("X", "Y", plan=5, acs=10, need=50)
    d = [Design(0, "MIX", "MIX", stk=10), Design(1, "N", "TBL", sent=5, seq=1, opt_status="MIX")]
    w = count_wall(wall, d, S)["wall"]
    assert w["MJ_SLOT_MIX1"] == 1 and w["MJ_SLOT_MIX3"] == 0     # 15 ÷ 12 = 1.25 → 1
    assert d[1].tag == "MIX" and d[1].step == "END"
    assert w["MJ_SLOT_OPEN"] == 4 and w["MJ_SLOT_OPEN_WHY"] == "NO_STOCK"


def test_open_reasons():
    def why(need, sent):
        d = [Design(1, "N", "TBL", sent=sent, seq=1)] if sent else []
        return count_wall(Wall("X", "Y", plan=5, acs=10, need=need), d, S)["wall"]["MJ_SLOT_OPEN_WHY"]
    assert why(0, 0) == "NO_NEED"
    assert why(30, 0) == "NOTHING_SENT"
    assert why(30, 10) == "NO_STOCK"
    assert why(10, 10) == "NEED_USED"


def test_half_slot_pairs_two_designs():
    s = Settings(half_from=0.4)
    wall = Wall("X", "Y", plan=4, acs=10, need=50)
    d = [Design(1, "A", "TBL", sent=5, seq=1), Design(2, "B", "TBL", sent=4, seq=2),
         Design(3, "C", "TBL", sent=5, seq=3), Design(4, "D", "TBL", sent=3, seq=4)]
    w = count_wall(wall, d, s)["wall"]
    assert [x.tag for x in d] == ["NL", "NL", "NL", "MIX"]      # D (30 %) stays MIX
    assert d[0].first == d[1].first == 1 and d[2].first == 2
    assert w["MJ_SLOT_HALF"] == 2 and w["MJ_SLOT_NL"] == 2          # slots, not designs
    # off by default: all four are below display → MIX
    d2 = [Design(1, "A", "TBL", sent=5, seq=1), Design(2, "B", "TBL", sent=4, seq=2)]
    count_wall(Wall("X", "Y", plan=4, acs=10, need=50), d2, S)
    assert [x.tag for x in d2] == ["MIX", "MIX"]


def test_live_rule_full_irod():
    s = Settings(live_rule="irod")
    wall = Wall("HF05", "M_BLAZER", plan=6, acs=5, need=0)
    d = [Design(i, "A_MIX", "L", stk=4, i_rod=2, opt_status="L") for i in range(4)]
    assert count_wall(wall, d, s)["wall"]["MJ_SLOT_L"] == 8
    d = [Design(i, "A_MIX", "L", stk=4, i_rod=2, opt_status="L") for i in range(4)]
    assert count_wall(wall, d, S)["wall"]["MJ_SLOT_L"] == 4


def test_grids_basis_blocks_on_a_full_grid_value():
    s = Settings(plan_basis="grids")
    wall = Wall("HN42", "YBW_PYJAMA", plan=12, acs=12, need=40,
                grid_plan={("CLR", "A_MIX"): 2, ("FAB", "NA"): 0}, counted_grids=("CLR", "FAB"))
    d = [Design(1131101238, "A_MIX", "RL", stk=55, i_rod=2, opt_status="WRL",
                grids={"CLR": "A_MIX", "FAB": "NA"}),
         Design(1131104032, "A_MIX", "TBL", sent=23, i_rod=2, seq=1, opt_status="NL",
                grids={"CLR": "A_MIX", "FAB": "NA"})]
    count_wall(wall, d, s)
    assert d[1].tag == "NO_SLOT" and d[1].block_grid == "CLR"
    # plan 0 counted as full blocks on FAB first
    s2 = Settings(plan_basis="grids", plan_zero="full")
    for x in d:
        x.tag = x.first = x.last = x.block_grid = None
        x.hooks = x.over = 0
    wall.grid_plan[("CLR", "A_MIX")] = 9
    count_wall(wall, d, s2)
    assert d[1].block_grid == "FAB"
