"""The band's size target never drops below the listing's SZ_MBQ.

Stage B gives every size with CONT > 0 at least 1 piece: SZ_MBQ = 1 where
ROUND(OPT_MBQ × CONT) is 0. The 2026-10-12 per-round target ROUND(r × OPT_MBQ ×
CONT) (rule_engine_per_opt step 3) lost that floor. Batch 20261024_111645_093,
HD22 / MW_TEES_FS / 1111124834 DP_BLK (TBL, I_ROD 1, OPT_MBQ 16): every size
shipped in round 1 except 3XL — 16 × 0.0286 = 0.46 rounded to a target of 0, so
the size never asked the pool although 427 pcs sat in it, and the finalise
labelled it NO_POOL_MSA. Batch-wide 25,459 size rows (15,398 TBL) were lost
this way.

Pure pandas fixtures, no DB.
"""
import numpy as np
import pandas as pd

from app.services.rule_engine_per_opt import _run_band_per_opt


RDC = "DW01"
MAJ_CAT = "MW_TEES_FS"
GEN_ART = "1111124834"
CLR = "DP_BLK"

# (SZ, CONT) as parked for HD22 and HB09.
HD22 = (("2XL", 0.09874232079962539), ("3XL", 0.028615443970511436),
        ("L", 0.24383041826059945), ("M", 0.3480428743588101),
        ("S", 0.11125564863942122), ("XL", 0.1695132939710324))
HB09 = (("2XL", 0.11378903176956173), ("3XL", 0.028200136962291362),
        ("L", 0.26557131917792315), ("M", 0.30677180663253834),
        ("S", 0.054551767985724836), ("XL", 0.2311159374719607))


def _sz_mbq(mbq, cont):
    """rule_engine_new._stage_b_fill_targets: ROUND(MBQ × CONT), at least 1."""
    if not np.isfinite(cont):
        return 0.0
    v = np.floor(mbq * cont + 0.5)
    return 1.0 if (cont > 0 and mbq > 0 and v == 0) else float(v)


def _opt(sizes, werks="HD22", opt_type="TBL", opt_mbq=16.0, i_rod=1.0, sz_stk=0.0):
    return pd.DataFrame([{
        "WERKS": werks, "RDC": RDC, "MAJ_CAT": MAJ_CAT,
        "GEN_ART_NUMBER": GEN_ART, "CLR": CLR,
        "VAR_ART": f"{GEN_ART}{i:03d}", "SZ": sz,
        "OPT_TYPE": opt_type, "IS_NEW": int(opt_type == "TBL"), "I_ROD": i_rod,
        "OPT_PRIORITY_RANK": 10.0, "ST_RANK": 1.0,
        "OPT_MBQ": opt_mbq, "CONT": cont,
        "SZ_MBQ": _sz_mbq(opt_mbq, cont), "SZ_MBQ_WH": _sz_mbq(opt_mbq, cont),
        "SZ_STK": sz_stk, "PAK_SZ": 1.0,
        "FNL_Q": 427.0, "POOL_CONSUMED": 0.0,
        "SHIP_QTY": 0.0, "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0,
        "ROUND_SHIP": 0.0, "ROUND_HOLD": 0.0,
        "ALLOC_QTY": 0.0, "ALLOC_STATUS": "PENDING", "SKIP_REASON": "",
        "ALLOC_REMARKS": "", "ALLOC_WAVE": "", "ALLOC_ROUND": 0.0,
    } for i, (sz, cont) in enumerate(sizes)])


def _pool(df, qty=427.0):
    return {(RDC, MAJ_CAT, GEN_ART, CLR, r.VAR_ART, r.SZ): qty for r in df.itertuples()}


def _ship(df):
    return dict(zip(df["SZ"], df["SHIP_QTY"]))


def _run(df, pool, ot, r):
    # R07 off — the gate under test is the size target, not size coverage.
    _run_band_per_opt(df, pool, ot, r, size_threshold=0.0, min_size_count=0)


def test_hd22_small_size_ships_its_one_piece():
    df = _opt(HD22)
    _run(df, _pool(df), "TBL", 1)

    assert _ship(df) == {"2XL": 2.0, "3XL": 1.0, "L": 4.0, "M": 6.0, "S": 2.0, "XL": 3.0}
    three_xl = df[df["SZ"] == "3XL"].iloc[0]
    assert three_xl["ALLOC_ROUND"] == 1.0
    assert three_xl["ALLOC_STATUS"] == "ALLOCATED"
    assert three_xl["FNL_Q_REM"] == 426.0


def test_hb09_only_the_floored_size_changes():
    """S (16 × 0.0546 = 0.87 → 1) rounds to 1 on its own; only 3XL needed the floor."""
    df = _opt(HB09, werks="HB09")
    _run(df, _pool(df), "TBL", 1)

    assert _ship(df) == {"2XL": 2.0, "3XL": 1.0, "L": 4.0, "M": 5.0, "S": 1.0, "XL": 4.0}


def test_floor_is_one_piece_over_all_rounds_not_one_per_round():
    """RL, I_ROD 2: round 2's fractional entitlement 2 × 0.46 = 0.92 → 1 is
    already met by round 1's floored piece — no second piece."""
    df = _opt((("3XL", 0.028615443970511436),), opt_type="RL", i_rod=2.0)
    pool = _pool(df)
    _run(df, pool, "RL", 1)
    assert _ship(df) == {"3XL": 1.0}
    _run(df, pool, "RL", 2)
    assert _ship(df) == {"3XL": 1.0}


def test_store_holding_the_floored_piece_gets_nothing():
    df = _opt((("3XL", 0.028615443970511436),), opt_type="RL", sz_stk=1.0)
    _run(df, _pool(df), "RL", 1)
    assert _ship(df) == {"3XL": 0.0}


def test_fractional_rounds_after_multiplying_still_hold():
    """2026-10-12 driver (HB22 / 1115094770 SFT_GRY 2XL): OPT_MBQ 12, CONT 0.12,
    store stock 2, I_ROD 3. Round 2 targets ROUND(2.88) = 3 and ships 1 — the
    floor (SZ_MBQ = 1) must not change that."""
    df = _opt((("2XL", 0.12),), opt_type="RL", opt_mbq=12.0, i_rod=3.0, sz_stk=2.0)
    pool = _pool(df)
    _run(df, pool, "RL", 1)
    assert _ship(df) == {"2XL": 0.0}
    _run(df, pool, "RL", 2)
    assert _ship(df) == {"2XL": 1.0}
    _run(df, pool, "RL", 3)
    assert _ship(df) == {"2XL": 2.0}


def test_no_share_no_floor():
    """CONT 0 or missing → SZ_MBQ 0 → the floor invents nothing."""
    df = _opt((("M", 0.5), ("3XL", 0.0), ("4XL", np.nan)), opt_type="RL")
    _run(df, _pool(df), "RL", 1)
    assert _ship(df) == {"M": 8.0, "3XL": 0.0, "4XL": 0.0}
