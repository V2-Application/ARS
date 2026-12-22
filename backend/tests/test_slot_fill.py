"""Open-slot fill (option slot plan point 6) + decision 3.3 + point 5 (ACS_D as listing says).

Pure pandas / no DB. The walls are built the way slot_fill.load_walls returns them
(slot_counter_run._load_chunk's shape), so the pass counts slots exactly as the board does.
"""
import numpy as np
import pandas as pd
import pytest

from app.services import alloc_notes as AN
from app.services import one_growth as OG
from app.services import rule_engine_pandas as rep
from app.services import slot_counter as SC
from app.services import slot_counter_run as SCR
from app.services import slot_fill as SF

W, MC, RDC = "HU70", "M_TEES_HS", "DW01"
ON = SF.norm_settings(True)
MJ_GRIDS = {"MJ_REQ": {"req_rem": "MJ_REQ_REM", "gh_col": "GH_MJ", "h_rem": "H_MJ_REM", "extras": []}}
DCOLS = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE", "STK_TTL", "I_ROD", "RNG_SEG", "MERGE_RNG_SEG"]
GATE = "TBL_MJ_REQ_GATE_FAIL(opt_mbq=20,cap_rem=5)"


# ── fixtures ────────────────────────────────────────────────────────────
def _design(ga, ship=0.0, skip="", rank=10.0, mbq=20.0, sizes=(("S", 0.5), ("M", 0.5)), pak=1.0, sz_stk=0.0):
    """One TBL design, PAK 1. ship = pieces per size already sent (0 = stopped)."""
    rows = []
    for i, (sz, cont) in enumerate(sizes):
        rows.append({
            "WERKS": W, "RDC": RDC, "MAJ_CAT": MC, "GEN_ART_NUMBER": ga, "CLR": "A_MIX",
            "VAR_ART": f"{ga}{i:03d}", "SZ": sz, "OPT_TYPE": "TBL", "IS_NEW": 1, "I_ROD": 1.0,
            "OPT_PRIORITY_RANK": rank, "ST_RANK": 1.0, "OPT_MBQ": mbq, "CONT": cont,
            "SZ_MBQ": max(np.floor(mbq * cont + 0.5), 1.0), "SZ_MBQ_WH": max(np.floor(mbq * cont + 0.5), 1.0),
            "SZ_STK": sz_stk, "PAK_SZ": pak, "FNL_Q": 500.0, "POOL_CONSUMED": float(ship),
            "SHIP_QTY": float(ship), "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0, "ROUND_SHIP": 0.0,
            "ROUND_HOLD": 0.0, "ALLOC_STATUS": "ALLOCATED" if ship else "SKIPPED",
            "SKIP_REASON": "" if ship else skip, "ALLOC_REMARKS": "" if ship else skip,
            "ALLOC_WAVE": "TBL_R1" if ship else "", "ALLOC_ROUND": 1.0 if ship else 0.0,
            "FULL_OPT": 0, "OPT_CONT_BASE": 1.0, "FNL_Q_REM": 0.0,
        })
    return rows


def _frame(*designs):
    df = pd.DataFrame([r for d in designs for r in d])
    rep._add_pool_rdc(df, False)
    return df


def _pool(df, left=50.0, by=None):
    by = by or {}
    return {tuple(r[k] for k in rep.POOL_KEYS): float(by.get((r["GEN_ART_NUMBER"], r["SZ"]), left))
            for _, r in df.iterrows()}


def _work(df, acs=20.0, stk=0.0, **extra):
    w = df.drop_duplicates(["WERKS", "GEN_ART_NUMBER", "CLR"])[["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE"]]
    return w.assign(STK_TTL=stk, ACS_D=acs, **extra).reset_index(drop=True)


def _walls(df, plan=10.0, acs=20.0, need=100.0, old=6, seg=None, grids=None):
    """A wall: `old` L designs of one display each (20 pcs) + every TBL design of df."""
    seg = seg or {}
    wl = {(W, MC): (W, MC, plan, None, None, need, None, acs, acs, None)}
    rows = [(W, MC, f"90000{i}", "A_MIX", "L", acs, 1, "", seg.get(f"90000{i}", "BASIC")) for i in range(old)]
    for ga in df["GEN_ART_NUMBER"].drop_duplicates():
        rows.append((W, MC, ga, "A_MIX", "TBL", 0.0, 1, "", seg.get(ga, "BASIC")))
    return {"chunk": {"walls": wl, "dcols": DCOLS, "drows": rows, "grids": grids or {}}, "flags": {}, "bands": []}


def _hu70():
    """Plan 10: 6 old designs + 2 sent new designs = 8 slots; 2 open. Three more new
    designs were stopped by the category need (the gate)."""
    return _frame(_design("1001", ship=10.0, rank=1.0), _design("1002", ship=10.0, rank=2.0),
                  _design("1003", skip=GATE, rank=3.0), _design("1004", skip=GATE, rank=4.0),
                  _design("1005", skip=GATE, rank=5.0))


def _run(df, cfg=ON, walls=None, pool=None, need=None, work=None, **kw):
    kw.setdefault("size_threshold", 0.0)
    kw.setdefault("min_size_count", 0)
    return SF.run_pass(df, work if work is not None else _work(df), pool if pool is not None else _pool(df),
                       rep.POOL_KEYS, need if need is not None else {W: 0.0}, kw.pop("sec_cap_state", None), cfg,
                       walls if walls is not None else _walls(df), kw.pop("grids", None), **kw)


def _sent(df):
    return df.groupby("GEN_ART_NUMBER")["SHIP_QTY"].sum().to_dict()


# ── helpers ─────────────────────────────────────────────────────────────
def test_need_stop_reads_the_first_token():
    assert SF.need_stop("TBL_MJ_REQ_GATE_FAIL(opt_mbq=20)") == "TBL_MJ_REQ_GATE_FAIL"
    assert SF.need_stop(" MBQ_CAP_TBL;x") == "MBQ_CAP_TBL"
    assert SF.need_stop("SKIP_STORE_BROKEN") == "SKIP_STORE_BROKEN"
    assert SF.need_stop("SKIP_MJ_EXHAUSTED") == "SKIP_MJ_EXHAUSTED"
    for other in ("", None, "NO_POOL", "SIZE_RATIO_FAIL", "SEC_CAP_BREACH"):
        assert SF.need_stop(other) is None


def test_one_round_target_pack_and_pool():
    # ROUND(20 × 0.5) = 10, never below SZ_MBQ, less size stock
    assert SF.one_round(20, [0.5], [10], [0], [50], [1]) == [10.0]
    assert SF.one_round(20, [0.5], [12], [0], [50], [1]) == [12.0]        # SZ_MBQ floor
    assert SF.one_round(20, [0.5], [10], [4], [50], [1]) == [6.0]         # store's size stock
    assert SF.one_round(20, [0.5], [10], [0], [50], [4]) == [12.0]        # pack half up: 10 → 12
    assert SF.one_round(20, [0.5], [10], [0], [50], [6]) == [12.0]        # 10 → 12 (2 packs)
    assert SF.one_round(20, [0.5], [10], [0], [7], [4]) == [4.0]          # pool 7 → 1 whole pack
    assert SF.one_round(20, [0.5], [10], [0], [3], [4]) == [3.0]          # last sliver below a pack
    assert SF.one_round(20, [0.5], [10], [0], [0], [1]) == [0.0]
    assert SF.one_round(20, [0.5], [10], [11], [50], [1]) == [0.0]        # store already has it


def test_trim_to_gives_back_packs_from_the_biggest_size():
    assert SF.trim_to([20, 20], 30, [1, 1]) == [15, 15]
    assert SF.trim_to([12, 8], 16, [4, 4]) == [8, 8]
    assert SF.trim_to([10, 10], 30, [1, 1]) == [10, 10]


def test_settings_round_trip_and_clamp():
    cfg = SF.norm_settings(True, 9, False, {"display_pct": 0.5, "junk": 1}, "st_maj", {"X": "1.4"})
    assert cfg["max_x"] == 5.0 and cfg["grid_checks"] is False and cfg["slot"] == {"display_pct": 0.5}
    assert SF.norm_settings(True, 0)["max_x"] == 0.0 and SF.norm_settings(True, 0.4)["max_x"] == 1.0
    back = SF.settings_from_json(SF.settings_json(cfg))
    assert {k: back[k] for k in ("on", "max_x", "grid_checks", "slot", "mix_mode")} == \
        {k: cfg[k] for k in ("on", "max_x", "grid_checks", "slot", "mix_mode")}
    assert SF.slot_settings(cfg, "X").mix_f == 1.4 and SF.slot_settings(cfg, "Y").mix_f == SC.Settings().mix_f


# ── the pass ────────────────────────────────────────────────────────────
def test_two_open_slots_go_to_the_next_two_designs_in_rank():
    df = _hu70()
    pool = _pool(df)
    need = {W: 0.0}
    st = _run(df, pool=pool, need=need)
    assert st["walls_open"] == 1 and st["open_before"] == 2 and st["open_after"] == 0
    assert st["sent"] == 2 and st["pcs"] == 40 and st["wall_full"] == 1
    assert _sent(df) == {"1001": 20, "1002": 20, "1003": 20, "1004": 20, "1005": 0}
    filled = df["GEN_ART_NUMBER"].isin(["1003", "1004"])
    assert set(df.loc[filled, "ALLOC_WAVE"]) == {"SLOT_FILL"}
    assert set(df.loc[filled, "ALLOC_ROUND"]) == {2.0}                      # after every TBL round
    assert set(df.loc[filled, "SKIP_REASON"]) == {""}
    assert set(df.loc[filled, "ALLOC_STATUS"]) == {"ALLOCATED"}
    assert (df.loc[filled, "ROUND_SHIP"] == 10).all() and (df.loc[~filled, "ROUND_SHIP"] == 0).all()
    assert df.loc[filled, "ALLOC_REMARKS"].str.contains(
        r";SLOT_FILL\(qty=10,was=TBL_MJ_REQ_GATE_FAIL,open=[12],plan=10,total=20\)").all()
    assert (df.loc[filled, "POOL_CONSUMED"] == 10).all() and (df.loc[filled, "FNL_Q_REM"] == 40).all()
    # 1005 untouched: still the gate's skip, nothing sent
    left = df["GEN_ART_NUMBER"] == "1005"
    assert set(df.loc[left, "SKIP_REASON"]) == {GATE} and set(df.loc[left, "ALLOC_WAVE"]) == {""}
    assert need[W] == -40 and sum(pool.values()) == 10 * 50 - 40


def test_a_full_wall_gets_nothing():
    df = _hu70()
    snap = df.copy()
    st = _run(df, walls=_walls(df, plan=8.0))
    assert st["walls_open"] == 0 and st["sent"] == 0
    pd.testing.assert_frame_equal(df, snap)


def test_only_need_stops_are_filled():
    df = _frame(_design("1001", ship=10.0), _design("1003", skip="SIZE_RATIO_FAIL", rank=3.0),
                _design("1004", skip="", rank=4.0), _design("1005", skip="MBQ_CAP_TBL(x)", rank=5.0))
    _run(df)
    assert _sent(df) == {"1001": 20, "1003": 0, "1004": 0, "1005": 20}
    assert df.loc[df["GEN_ART_NUMBER"] == "1005", "ALLOC_REMARKS"].str.contains("was=MBQ_CAP_TBL").all()


def test_the_cap_gives_back_packs_and_below_display_is_not_sent():
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0, mbq=40.0))
    _run(df)                                                               # 40 > 1.5 × 20 → 30
    assert _sent(df)["1003"] == 30
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0, mbq=40.0))
    _run(df, cfg=SF.norm_settings(True, 0))                                # 0 = the full round
    assert _sent(df)["1003"] == 40
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0))
    st = _run(df, pool=_pool(df, by={("1003", "S"): 3, ("1003", "M"): 3}))  # 6 < 0.6 × 20
    assert st["below_display"] == 1 and _sent(df)["1003"] == 0
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0))
    st = _run(df, pool=_pool(df, left=0.0))
    assert st["no_pool"] == 1 and _sent(df)["1003"] == 0


def test_size_checks_stay():
    # 3 sizes, L has no warehouse stock: 2 of 3 live, 50 % of the curve; one round S 10 + M 10
    def mk():
        return _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0, mbq=40.0,
                                                          sizes=(("S", 0.25), ("M", 0.25), ("L", 0.5))))
    df = mk()
    st = _run(df, pool=_pool(df, by={("1003", "L"): 0}), size_threshold=0.7)
    assert st["size_ratio"] == 1 and _sent(df)["1003"] == 0
    df = mk()
    st = _run(df, pool=_pool(df, by={("1003", "L"): 0}), size_cont_threshold=0.6)
    assert st["size_cont"] == 1 and _sent(df)["1003"] == 0
    df = mk()
    st = _run(df, pool=_pool(df, by={("1003", "L"): 0}), size_threshold=0.6, size_cont_threshold=0.4)
    assert st["sent"] == 1 and _sent(df)["1003"] == 20


def test_grid_need_check_and_switch():
    grids = {**MJ_GRIDS, "RNG": {"req_rem": "RNG_REQ_REM", "gh_col": "GH_RNG", "h_rem": "H_RNG_REM", "extras": ["RNG_SEG"]}}
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0))
    w = _work(df, GH_RNG=1.0, H_RNG_REM=0.0, GH_MJ=1.0, H_MJ_REM=0.0)
    st = _run(df, work=w, grids=grids)
    assert st["grid_need"] == 1 and _sent(df)["1003"] == 0
    w2 = _work(df, GH_RNG=1.0, H_RNG_REM=1.0, GH_MJ=1.0, H_MJ_REM=0.0)    # MJ used up: ignored
    st = _run(df, work=w2, grids=grids)
    assert st["sent"] == 1 and _sent(df)["1003"] == 20
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0))
    st = _run(df, cfg=SF.norm_settings(True, 1.5, False), work=w, grids=grids)   # grid checks off
    assert st["sent"] == 1


def test_sec_cap_leaves_out_the_category_grid():
    seen = []

    def block(state, rows, werks, qty, mj_req_rem_dict=None):
        seen.append([g for g, _ in state["grids"]])
        return {"action": "block"}, []

    state = {"grids": [("MJ", {"extras": []}), ("RNG", {"extras": ["RNG_SEG"]})], "running": {"MJ": {}}}
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0))
    st = _run(df, sec_cap_state=state, sec_cap_eval=block)
    assert seen == [["RNG"]] and st["sec_cap"] == 1 and _sent(df)["1003"] == 0

    def ok(state_, rows, werks, qty, mj_req_rem_dict=None):
        return None, [("RNG", (werks, "BASIC"))]

    state = {"grids": [("MJ", {"extras": []}), ("RNG", {"extras": ["RNG_SEG"]})],
             "running": {"MJ": {(W, MC): 20.0}, "RNG": {(W, "BASIC"): 20.0}}}
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0))
    _run(df, sec_cap_state=state, sec_cap_eval=ok)
    assert state["running"]["RNG"][(W, "BASIC")] == 40 and state["running"]["MJ"][(W, MC)] == 40


def test_grids_basis_needs_a_slot_in_the_grid_value():
    # MERGE_RNG_SEG PREM has 1 slot (CONT 5 %, plan rounds to 0 → 1 by 3.3) and an old design in it
    slot = {"plan_basis": "grids"}
    cfg = SF.norm_settings(True, 1.5, True, slot)
    df = _frame(_design("1001", ship=10.0), _design("1003", skip=GATE, rank=3.0), _design("1004", skip=GATE, rank=4.0))
    grids = {(W, MC, "MERGE_RNG_SEG"): {"BASIC": (9.0, 0.95), "PREM": (0.0, 0.05)}}
    walls = _walls(df, seg={"900000": "PREM", "1003": "PREM"}, grids=grids)
    st = _run(df, cfg=cfg, walls=walls)
    assert st["no_slot"] == 1 and st["sent"] == 1
    assert _sent(df) == {"1001": 20, "1003": 0, "1004": 20}


def test_a_design_missing_from_the_wall_rows_still_counts():
    df = _hu70()
    walls = _walls(df)
    walls["chunk"]["drows"] = [r for r in walls["chunk"]["drows"] if r[2] not in ("1003", "1004", "1005")]
    st = _run(df, walls=walls)
    assert st["sent"] == 2 and _sent(df)["1003"] == 20


def test_off_and_no_walls_do_nothing():
    for cfg, walls in ((SF.norm_settings(False), None), (ON, {})):
        df = _hu70()
        snap = df.copy()
        st = SF.run_pass(df, _work(df), _pool(df), rep.POOL_KEYS, {W: 0.0}, None, cfg, walls,
                         size_threshold=0.0, min_size_count=0)
        assert st["sent"] == 0
        pd.testing.assert_frame_equal(df, snap)


# ── engine: the pass at the end of the MAJ_CAT waterfall ────────────────
def _engine_frames(need=25.0):
    rows = []
    for ga, rank in (("1133102033", 10.0), ("1133102044", 20.0), ("1133102055", 30.0)):
        rows += _design(ga, rank=rank)
    a = pd.DataFrame(rows)
    a["ALLOC_STATUS"], a["ALLOC_WAVE"], a["ALLOC_ROUND"], a["SKIP_REASON"], a["ALLOC_REMARKS"] = "PENDING", "", 0.0, "", ""
    a["FNL_Q"] = 50.0
    rep._add_pool_rdc(a, False)
    w = pd.DataFrame([{
        "WERKS": W, "MAJ_CAT": MC, "GEN_ART_NUMBER": ga, "CLR": "A_MIX", "OPT_TYPE": "TBL",
        "LISTED_FLAG": 1, "ALLOC_STATUS": "PENDING", "ALLOC_REMARKS": "", "MJ_REQ_REM": need,
        "ACS_D": 20.0, "STK_TTL": 0.0, "PRI_CT_REM": 100.0, "MSA_FNL_Q_REM": 500.0, "GH_MJ": 1.0,
        "H_MJ_REM": 1.0, "OPT_PRIORITY_RANK": r,
    } for ga, r in (("1133102033", 10.0), ("1133102044", 20.0), ("1133102055", 30.0))])
    return a, w


def _engine_walls(plan):
    wl = {(W, MC): (W, MC, float(plan), None, None, 25.0, None, 20.0, 20.0, None)}
    rows = [(W, MC, ga, "A_MIX", "TBL", 0.0, 1, "", "") for ga in ("1133102033", "1133102044", "1133102055")]
    return {"chunk": {"walls": wl, "dcols": DCOLS, "drows": rows, "grids": {}}, "flags": {}, "bands": []}


def _wf(slot_fill, plan=5):
    a, w = _engine_frames()
    return rep._run_majcat_waterfall(a, w, MJ_GRIDS, size_threshold=0.0, min_size_count=0,
                                     opt_types=["TBL"], tbl_hold_release_retry=False,
                                     slot_fill=slot_fill, slot_fill_walls=_engine_walls(plan) if slot_fill else None)


def test_engine_off_equals_no_setting():
    a0, w0 = _wf(None)
    a1, w1 = rep._run_majcat_waterfall(*_engine_frames(), MJ_GRIDS, size_threshold=0.0, min_size_count=0,
                                       opt_types=["TBL"], tbl_hold_release_retry=False)
    pd.testing.assert_frame_equal(a0, a1)
    pd.testing.assert_frame_equal(w0, w1)
    a2, w2 = rep._run_majcat_waterfall(*_engine_frames(), MJ_GRIDS, size_threshold=0.0, min_size_count=0,
                                       opt_types=["TBL"], tbl_hold_release_retry=False,
                                       slot_fill=SF.norm_settings(False), slot_fill_walls=_engine_walls(5))
    pd.testing.assert_frame_equal(a0, a2)
    pd.testing.assert_frame_equal(w0, w2)


def test_engine_on_only_adds_pieces_and_books_them():
    off, w_off = _wf(None)
    on, w_on = _wf(ON)
    k = ["GEN_ART_NUMBER", "SZ"]
    m = off.set_index(k)["SHIP_QTY"].to_frame("OFF").join(on.set_index(k)["SHIP_QTY"].to_frame("ON"))
    assert (m["ON"] >= m["OFF"]).all() and m["ON"].sum() - m["OFF"].sum() == 40
    # today: the 1st design takes the need, the other two stop at the gate
    assert set(off.loc[off["GEN_ART_NUMBER"] != "1133102033", "SKIP_REASON"]) == {"TBL_MJ_REQ_GATE_FAIL"}
    fill = on["ALLOC_WAVE"] == "SLOT_FILL"
    assert set(on.loc[fill, "GEN_ART_NUMBER"]) == {"1133102044", "1133102055"}
    assert (on.loc[~fill, ["SHIP_QTY", "ALLOC_ROUND", "ALLOC_WAVE"]].values ==
            off.loc[~fill, ["SHIP_QTY", "ALLOC_ROUND", "ALLOC_WAVE"]].values).all()
    assert set(on.loc[fill, "ALLOC_ROUND"]) == {off["ALLOC_ROUND"].max() + 1}
    # booked on the listing row like a band, under its own trace
    assert w_on["ALLOC_REMARKS"].str.contains(r"B\[TBL\.SLOT_FILL\.rk").sum() == 2
    assert not w_on["ALLOC_REMARKS"].str.contains(r"\.r98\.").any()


def test_engine_one_open_slot_fills_one_design():
    on, _ = _wf(ON, plan=2)
    assert set(on.loc[on["ALLOC_WAVE"] == "SLOT_FILL", "GEN_ART_NUMBER"]) == {"1133102044"}


# ── the board counts the fill's slots ───────────────────────────────────
def test_count_wall_counts_fill_slots():
    wall = SC.Wall(W, MC, plan=4, acs=20.0, need=20.0)
    ds = [SC.Design("1", "A", "TBL", sent=20, seq=1), SC.Design("2", "A", "TBL", sent=20, seq=2, fill=True)]
    out = SC.count_wall(wall, ds, SC.Settings())["wall"]
    assert out["MJ_SLOT_NL"] == 2 and out["MJ_SLOT_FILL"] == 1 and out["MJ_SLOT_OPEN"] == 2
    assert "slot fill" in (SC.count_wall(wall, [SC.Design("2", "A", "TBL", sent=20, seq=2, fill=True)],
                                         SC.Settings())["lines"][0]["SLOT_NOTE"] or "")


# ── notes ───────────────────────────────────────────────────────────────
def test_notes_read_the_fill():
    p = AN.parse_remark(" B[TBL.r1.rk3] ship=10 hold=0 msa=50->40; B[TBL.SLOT_FILL.rk7] ship=20 hold=0 msa=40->20;")
    assert [x.code for x in p] == ["B", "SLOT_FILL"] and p[1].args["qty"] == "20"
    r = {"SZ": "S", "SHIP_QTY": 10, "HOLD_QTY": 0, "ALLOC_STATUS": "ALLOCATED", "I_ROD": 1, "SZ_MBQ": 10,
         "SZ_STK": 0, "OPT_TYPE": "TBL",
         "ALLOC_REMARKS": f"{GATE};SLOT_FILL(qty=10,was=TBL_MJ_REQ_GATE_FAIL,open=2,plan=10,total=20)"}
    o = AN.classify_size(r)
    assert "open-slot fill (SLOT_FILL)" in o["ALLOC_NOTE"]
    assert "Open-slot fill" in o["ALLOC_STEPS"] and "2 of 10 display slots open" in o["ALLOC_STEPS"]


# ── request ─────────────────────────────────────────────────────────────
def test_request_defaults_off():
    from app.api.v1.endpoints.listing import GenerateRequest
    base = dict(alloc_type="FRESH", stock_consider_dt="2026-12-07", picking_dt="2026-12-07")
    g = GenerateRequest(**base)
    assert g.slot_fill is False and g.slot_fill_max_x == SF.DEFAULT_MAX_X and g.slot_fill_grid_checks is True
    assert GenerateRequest(**base, slot_fill_max_x=-1).slot_fill_max_x == 0
    assert GenerateRequest(**base, slot_fill_max_x=0.5).slot_fill_max_x == 1
    assert GenerateRequest(**base, slot_fill_max_x=9).slot_fill_max_x == 5


# ── 3.3: a grid value with CONT % > 0 is at least one option ────────────
@pytest.mark.parametrize("plan, cont, want", [
    (0.0, 0.04, 1.0), (0.48, 0.04, 1.0), (3.0, 0.2, 3.0), (0.0, 0.0, 0.0), (2.0, 0.0, 2.0),
    (None, 0.1, 1.0), (np.nan, np.nan, 0.0), ("x", "y", 0.0),
])
def test_grid_value_plan(plan, cont, want):
    assert SC.grid_value_plan(plan, cont) == want


def test_walls_apply_3_3_and_plan_zero_still_skips_no_share_values():
    chunk = {"walls": {(W, MC): (W, MC, 10.0, None, None, 50.0, None, 20.0, 20.0, None)},
             "dcols": DCOLS, "drows": [],
             "grids": {(W, MC, "MERGE_RNG_SEG"): {"BASIC": (9.0, 0.9), "PREM": (0.0, 0.04), "OLD": (0.0, 0.0)}}}
    s = SC.Settings(plan_basis="grids")
    wall = next(SCR._walls(chunk, s, {}, "maj", {}, [], False))[0]
    assert wall.grid_plan == {("MERGE_RNG_SEG", "BASIC"): 9.0, ("MERGE_RNG_SEG", "PREM"): 1.0,
                              ("MERGE_RNG_SEG", "OLD"): 0.0}
    b = SC._Board(wall, s)
    d = SC.Design("1", "A", "TBL", grids={"MERGE_RNG_SEG": "OLD"})
    assert b.grid_block(d) is None                                       # skip: no share → room
    assert SC._Board(wall, SC.Settings(plan_basis="grids", plan_zero="full")).grid_block(d) == "MERGE_RNG_SEG"
    p = SC.Design("2", "A", "TBL", grids={"MERGE_RNG_SEG": "PREM"})
    assert b.grid_block(p) is None
    b.take(p, "4 TBL", 1, "NL", 20)
    assert b.grid_block(SC.Design("3", "A", "TBL", grids={"MERGE_RNG_SEG": "PREM"})) == "MERGE_RNG_SEG"


# ── point 5: reports use ACS_D as the listing says ──────────────────────
def test_acs_sql_off_on_and_no_growth_column():
    assert OG.acs_sql("m.ACS_D", "m.DISP_GR_DGR", False) == "m.ACS_D"
    assert OG.acs_sql("m.ACS_D", None, True) == "m.ACS_D"
    on = OG.acs_sql("m.ACS_D", "m.DISP_GR_DGR", True)
    assert on.startswith("(TRY_CAST(m.ACS_D AS FLOAT) * ") and OG.gr_sql("m.DISP_GR_DGR") in on


def test_sz1_base_uses_the_listing_acs(monkeypatch):
    from app.services import sz1_base_service as B
    monkeypatch.setattr(OG, "is_on", lambda: False)
    off = B.req_sql("SELECT 1 AS X FROM grid")
    assert "CAST(m.ACS_D AS DECIMAL(18,2)) AS ACS_D" in off and "DISP_GR_DGR" not in off
    monkeypatch.setattr(OG, "is_on", lambda: True)
    on = B.req_sql("SELECT 1 AS X FROM grid")
    assert f"CAST({OG.acs_sql('m.ACS_D', 'm.DISP_GR_DGR', True)} AS DECIMAL(18,2)) AS ACS_D" in on
