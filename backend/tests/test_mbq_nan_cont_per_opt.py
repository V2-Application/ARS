"""NaN CONT must not poison the per-OPT budget bookkeeping in `_run_band_per_opt`.

Session 20261014_164432_563 (HW34 / YBW_SWEATER_FS): a size with no row in the
cont ladder arrived with CONT=NULL. target_r → NaN → need_ship → NaN →
want_ship_pak → NaN → round_ship → NaN, so `round_ship.sum()` was NaN and the
5h2 guard `shipped > 0` was False — mj_req_rem_dict never decremented and the
next TBL OPT in the same WERKS read a stale remainder and over-shipped
(3,028 pcs across 594 store × MAJ_CAT cells).

The fix coerces a non-finite CONT / OPT_MBQ to 0 before the ship math, so a
data-gap size contributes 0 pcs, and makes the three decrements NaN-safe.

Pure pandas fixtures, no DB.
"""
import numpy as np
import pandas as pd

from app.services.rule_engine_per_opt import _run_band_per_opt


WERKS = "HW34"
RDC = "DH24"
MAJ_CAT = "YBW_SWEATER_FS"
CLR = "NAVY"


def _opt_rows(gen_art, sizes, opt_mbq, rank):
    """One TBL OPT. `sizes` = ((SZ, CONT), …); CONT may be NaN (the data gap)."""
    rows = []
    for i, (sz, cont) in enumerate(sizes):
        sz_mbq = np.floor(opt_mbq * cont + 0.5) if np.isfinite(cont) else 0.0
        rows.append({
            "WERKS": WERKS, "RDC": RDC, "MAJ_CAT": MAJ_CAT,
            "GEN_ART_NUMBER": gen_art, "CLR": CLR,
            "VAR_ART": f"{gen_art}{i:03d}", "SZ": sz,
            "OPT_TYPE": "TBL", "IS_NEW": 1, "I_ROD": 1.0,
            "OPT_PRIORITY_RANK": rank, "ST_RANK": 1.0,
            "OPT_MBQ": opt_mbq, "CONT": cont,
            "SZ_MBQ": sz_mbq, "SZ_MBQ_WH": sz_mbq,
            "SZ_STK": 0.0, "PAK_SZ": 1.0,
            "FNL_Q": 100.0, "POOL_CONSUMED": 0.0,
            "SHIP_QTY": 0.0, "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0,
            "ROUND_SHIP": 0.0, "ROUND_HOLD": 0.0,
            "ALLOC_QTY": 0.0, "ALLOC_STATUS": "PENDING", "SKIP_REASON": "",
            "ALLOC_REMARKS": "", "ALLOC_WAVE": "", "ALLOC_ROUND": 0.0,
        })
    return rows


def _pool(df):
    return {
        (RDC, MAJ_CAT, r.GEN_ART_NUMBER, CLR, r.VAR_ART, r.SZ): 100.0
        for r in df.itertuples()
    }


def _run(df, mj_req_rem, mbq_budget):
    # R07 off — the fixtures use 2-size OPTs; the gate under test is MJ_REQ.
    _run_band_per_opt(
        df, _pool(df), "TBL", 1,
        mbq_budget=mbq_budget, mj_req_rem_dict=mj_req_rem,
        size_threshold=0.0, min_size_count=0,
    )


def test_nan_cont_size_ships_zero_and_remainder_still_decrements():
    df = pd.DataFrame(_opt_rows("A1", (("L", 0.5), ("XL", np.nan)), 8.0, 1.0))
    mj_req_rem = {WERKS: 100.0}
    mbq_budget = {WERKS: 100.0}

    _run(df, mj_req_rem, mbq_budget)

    ship = dict(zip(df["SZ"], df["SHIP_QTY"]))
    assert ship["L"] == 4.0                 # ROUND(1 × 8 × 0.5)
    assert ship["XL"] == 0.0                # was NaN — data-gap size ships 0
    assert mj_req_rem[WERKS] == 96.0        # was 100 — decrement skipped
    assert np.isfinite(mbq_budget[WERKS])
    assert mbq_budget[WERKS] == 96.0


def test_next_tbl_opt_in_same_werks_sees_the_decremented_remainder():
    """The over-ship itself: OPT A ships 4 of a 6 remainder, so OPT B
    (intended 8) must fail the MJ_REQ gate against the 2 left. With the stale
    remainder of 6 it passed and shipped 8 — 12 pcs against a 6 pc cap."""
    df = pd.DataFrame(
        _opt_rows("A1", (("L", 0.5), ("XL", np.nan)), 8.0, 1.0)
        + _opt_rows("B2", (("L", 0.5), ("XL", 0.5)), 8.0, 2.0)
    )
    mj_req_rem = {WERKS: 6.0}

    _run(df, mj_req_rem, {WERKS: 100.0})

    shipped = df.groupby("GEN_ART_NUMBER")["SHIP_QTY"].sum()
    assert shipped["A1"] == 4.0
    assert shipped["B2"] == 0.0
    assert mj_req_rem[WERKS] == 2.0
    assert (df.loc[df["GEN_ART_NUMBER"] == "B2", "SKIP_REASON"]
            .str.contains("TBL_MJ_REQ_GATE_FAIL").all())
    assert np.isfinite(df["SHIP_QTY"]).all()


def test_nan_opt_mbq_is_treated_as_zero():
    """OPT_MBQ is not in the loader's numeric fillna list either."""
    df = pd.DataFrame(_opt_rows("A1", (("L", 0.5), ("XL", 0.5)), 8.0, 1.0))
    df.loc[df["SZ"] == "XL", "OPT_MBQ"] = np.nan
    mj_req_rem = {WERKS: 100.0}

    _run(df, mj_req_rem, {WERKS: 100.0})

    assert np.isfinite(df["SHIP_QTY"]).all()
    assert mj_req_rem[WERKS] == 100.0 - df["SHIP_QTY"].sum()
