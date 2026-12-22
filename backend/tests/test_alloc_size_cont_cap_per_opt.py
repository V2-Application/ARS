"""Size CONT% cap for new options (R07_SIZE_CONT_LIVE, 2026-11-04).

At its turn a TBL option is skipped when the sizes still in the warehouse cover
less than size_cont_threshold of its article's size CONT (OPT_CONT_BASE, built in
Stage B from the store's plan or CO). Both size checks judge an option once,
before its first piece.

Drivers, batch 20261102_161227_345:
  U118 MW_SWTR_FS 1111126183 A_MIX — 3 of 5 sizes in stock (count 60 % passes)
       but L and XL, 62.7 % of the store's sales, were gone: 35 % of the curve.
  HN10 YGW_PYJAMA 1133102033 A_MIX — only 2 of the article's 5 sizes reached the
       warehouse; the count check saw 2 of 2.
  HD26 IB_TEES_FS 1130155460 OFF_WHT — made in 2 of the store curve's 3 sizes:
       (61.8 + 14.5) ÷ 100 = 76 % (user, 2026-11-04: the whole curve is the base).

Pure pandas fixtures, no DB.
"""
import numpy as np
import pandas as pd

from app.services.rule_engine_per_opt import _run_band_per_opt

RDC = "DW01"


def _opt(sizes, base, werks="U118", mc="MW_SWTR_FS", ga="1111126183", clr="A_MIX",
         opt_type="TBL", opt_mbq=10.0, i_rod=1.0, n_base=None, not_in_wh="", cap_cols=True):
    """sizes: (SZ, CONT[, FULL_OPT[, VAR_ART suffix]]) rows of one option."""
    rows = []
    for i, s in enumerate(sizes):
        sz, cont = s[0], s[1]
        full = s[2] if len(s) > 2 else 0
        var = s[3] if len(s) > 3 else f"{i:03d}"
        sz_mbq = max(np.floor(opt_mbq * cont + 0.5), 1.0) if cont > 0 else 0.0
        r = {
            "WERKS": werks, "RDC": RDC, "MAJ_CAT": mc, "GEN_ART_NUMBER": ga, "CLR": clr,
            "VAR_ART": f"{ga}{var}", "SZ": sz,
            "OPT_TYPE": opt_type, "IS_NEW": int(opt_type == "TBL"), "I_ROD": i_rod,
            "OPT_PRIORITY_RANK": 10.0, "ST_RANK": 1.0,
            "OPT_MBQ": opt_mbq, "CONT": cont, "SZ_MBQ": sz_mbq, "SZ_MBQ_WH": sz_mbq,
            "SZ_STK": 0.0, "PAK_SZ": 1.0, "FNL_Q": 500.0, "POOL_CONSUMED": 0.0,
            "SHIP_QTY": 0.0, "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0,
            "ROUND_SHIP": 0.0, "ROUND_HOLD": 0.0, "ALLOC_QTY": 0.0,
            "ALLOC_STATUS": "PENDING", "SKIP_REASON": "", "ALLOC_REMARKS": "",
            "ALLOC_WAVE": "", "ALLOC_ROUND": 0.0,
        }
        if cap_cols:
            r.update({"FULL_OPT": full, "OPT_CONT_BASE": base,
                      "OPT_SZ_CNT": n_base if n_base is not None else len(sizes),
                      "OPT_SZ_NOT_IN_WH": not_in_wh})
        rows.append(r)
    return pd.DataFrame(rows)


def _pool(df, qty_by_size):
    return {(RDC, r.MAJ_CAT, r.GEN_ART_NUMBER, r.CLR, r.VAR_ART, r.SZ): float(qty_by_size.get(r.SZ, 0.0))
            for r in df.itertuples()}


def _run(df, pool, cap, r=1, ot="TBL", size_threshold=0.5):
    _run_band_per_opt(df, pool, ot, r, size_threshold=size_threshold, min_size_count=0,
                      size_cont_threshold=cap)


U118 = (("S", 0.0668), ("M", 0.1187), ("L", 0.2041), ("XL", 0.4232), ("2XL", 0.1564))
U118_STOCK = {"S": 301, "M": 95, "L": 0, "XL": 0, "2XL": 400}


def test_u118_skipped_although_the_count_check_passes():
    df = _opt(U118, base=1.0, n_base=6, not_in_wh="3XL")         # store curve has 3XL (3.1 %)
    pool = _pool(df, U118_STOCK)
    before = dict(pool)
    _run(df, pool, cap=0.5)
    assert set(df["SKIP_REASON"]) == {"R07_SIZE_CONT_LIVE"}
    assert set(df["ALLOC_STATUS"]) == {"SKIPPED"}
    assert df["SHIP_QTY"].sum() == 0 and df["HOLD_QTY"].sum() == 0
    assert pool == before                                     # stock left for the next store
    rmk = df["ALLOC_REMARKS"].iloc[0]
    assert "share=34%" in rmk and "thr=50%" in rmk and "sizes_now=3/6" in rmk
    assert "ran_out=L|XL" in rmk and "never_in_wh=3XL)" in rmk
    assert dict(zip(df["SZ"], df["FNL_Q_REM"])) == {k: float(v) for k, v in U118_STOCK.items()}


def test_cap_off_ships_as_today():
    df = _opt(U118, base=0.9692)
    _run(df, _pool(df, U118_STOCK), cap=0.0)
    assert (df["SKIP_REASON"] == "").all()
    assert dict(zip(df["SZ"], df["SHIP_QTY"]))["XL"] == 0 and df["SHIP_QTY"].sum() > 0


def test_cap_below_the_share_ships():
    df = _opt(U118, base=0.9692)
    _run(df, _pool(df, U118_STOCK), cap=0.35)
    assert (df["SKIP_REASON"] == "").all() and df["SHIP_QTY"].sum() > 0


def test_hn10_sizes_never_in_the_warehouse_count_as_missing():
    df = _opt((("10-11Y", 0.2096), ("14Y", 0.2042)), base=1.0, werks="HN10", mc="YGW_PYJAMA",
              ga="1133102033", n_base=5, not_in_wh="12-13Y,15Y,8-9Y")
    _run(df, _pool(df, {"10-11Y": 1717, "14Y": 1757}), cap=0.5)
    assert set(df["SKIP_REASON"]) == {"R07_SIZE_CONT_LIVE"}
    rmk = df["ALLOC_REMARKS"].iloc[0]
    assert "share=41%" in rmk and "sizes_now=2/5" in rmk and "never_in_wh=12-13Y|15Y|8-9Y" in rmk


def _hd26():
    return _opt((("12-18M", 0.6181), ("18-24M", 0.1447)), base=0.9999, werks="HD26", mc="IB_TEES_FS",
                ga="1130155460", clr="OFF_WHT", n_base=3, not_in_wh="6-12M")


def test_hd26_judged_on_the_whole_store_curve():
    df = _hd26()
    _run(df, _pool(df, {"12-18M": 600, "18-24M": 600}), cap=0.8)
    assert set(df["SKIP_REASON"]) == {"R07_SIZE_CONT_LIVE"}
    rmk = df["ALLOC_REMARKS"].iloc[0]
    assert "share=76%" in rmk and "sizes_now=2/3" in rmk and "never_in_wh=6-12M" in rmk
    df = _hd26()
    _run(df, _pool(df, {"12-18M": 600, "18-24M": 600}), cap=0.5)
    assert (df["SKIP_REASON"] == "").all() and df["SHIP_QTY"].sum() > 0


def test_a_size_held_by_two_variants_counts_once():
    # M is split 0.2 / 0.2 over two variants (Stage B shared-size split); only one
    # has stock, so M is in stock with its whole 0.4; L (0.6) is gone → 40 %.
    df = _opt((("M", 0.2, 0, "001"), ("M", 0.2, 0, "002"), ("L", 0.6, 0, "003")), base=1.0, n_base=2)
    pool = _pool(df, {})
    pool[(RDC, "MW_SWTR_FS", "1111126183", "A_MIX", "1111126183001", "M")] = 50.0
    _run(df, pool, cap=0.41, size_threshold=0.0)
    assert set(df["SKIP_REASON"]) == {"R07_SIZE_CONT_LIVE"}
    assert "share=40%" in df["ALLOC_REMARKS"].iloc[0] and "sizes_now=1/2" in df["ALLOC_REMARKS"].iloc[0]
    df2 = _opt((("M", 0.2, 0, "001"), ("M", 0.2, 0, "002"), ("L", 0.6, 0, "003")), base=1.0, n_base=2)
    _run(df2, pool, cap=0.4, size_threshold=0.0)
    assert (df2["SKIP_REASON"] == "").all()


def test_full_option_row_with_stock_passes():
    # size A beside real sizes that are gone: the A row is a complete option
    df = _opt((("A", 1.0, 1), ("S", 0.3), ("M", 0.7)), base=1.0, n_base=2)
    _run(df, _pool(df, {"A": 40}), cap=0.9, size_threshold=0.0)
    assert (df["SKIP_REASON"] == "").all()
    assert dict(zip(df["SZ"], df["SHIP_QTY"]))["A"] > 0


def test_no_base_is_not_judged():
    df = _opt(U118, base=np.nan)
    _run(df, _pool(df, U118_STOCK), cap=0.9)
    assert (df["SKIP_REASON"] == "").all() and df["SHIP_QTY"].sum() > 0


def test_table_without_the_base_columns_leaves_the_cap_off():
    df = _opt(U118, base=0.9692, cap_cols=False)
    _run(df, _pool(df, U118_STOCK), cap=0.9)
    assert (df["SKIP_REASON"] == "").all() and df["SHIP_QTY"].sum() > 0


def test_no_stock_at_all_is_left_to_pool_empty():
    df = _opt(U118, base=0.9692)
    _run(df, _pool(df, {}), cap=0.5, size_threshold=0.0)
    assert "R07_SIZE_CONT_LIVE" not in set(df["SKIP_REASON"])
    assert df["SHIP_QTY"].sum() == 0


def test_rl_options_are_not_judged():
    df = _opt(U118, base=0.9692, opt_type="RL")
    _run(df, _pool(df, U118_STOCK), cap=0.9, ot="RL")
    assert (df["SKIP_REASON"] == "").all() and df["SHIP_QTY"].sum() > 0


def test_both_size_checks_judge_an_option_once():
    # Round 1 ships every size; by round 2 only XL is left (1 of 5 sizes, 44 % of
    # the curve) — today's count check stamped "too few sizes" on an option it
    # had already sent stock to.
    df = _opt(U118, base=0.9692, i_rod=2.0)
    pool = _pool(df, {"S": 50, "M": 50, "L": 50, "XL": 50, "2XL": 50})
    _run(df, pool, cap=0.5, r=1)
    xl_r1 = dict(zip(df["SZ"], df["SHIP_QTY"]))["XL"]
    assert xl_r1 == 4 and (df["SKIP_REASON"] == "").all()
    for k in pool:
        if k[-1] != "XL":
            pool[k] = 0.0
    _run(df, pool, cap=0.5, r=2)
    assert "SKIPPED" not in set(df["ALLOC_STATUS"])
    assert (df["SKIP_REASON"] == "").all()
    assert dict(zip(df["SZ"], df["SHIP_QTY"]))["XL"] == 8      # XL topped up to 2 rounds
