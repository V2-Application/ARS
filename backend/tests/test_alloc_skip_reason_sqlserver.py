"""
Stage C finalise (alloc_skip_reason.finalise_status_sql) on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_alloc_skip_reason_sqlserver.py -v

Everything lives in a session temp table (#...) — nothing persists.

Driver: batch 20261024_111645_093 wrote SKIP_REASON NO_POOL_MSA ("warehouse
ran out") on 27,616 size rows whose pool still held stock. HD22 / MW_TEES_FS /
1111124834 DP_BLK / 3XL (TBL): OPT_MBQ 16 x CONT 0.0286 = 0.46, so the band's
size target rounded to 0 and the size never asked the pool, FNL_Q_REM stayed
427 — yet the finalise catch-all called it NO_POOL_MSA.
"""
from __future__ import annotations

import os
import random
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.alloc_skip_reason import finalise_status_sql  # noqa: E402
from app.services.rule_engine_per_opt import _run_band_per_opt  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

COLS = ["ROW_ID", "OPT_TYPE", "I_ROD", "OPT_MBQ", "CONT", "SZ_MBQ", "SZ_MBQ_WH",
        "SZ_STK", "FNL_Q_REM", "SHIP_QTY", "HOLD_QTY", "ALLOC_STATUS",
        "SKIP_REASON", "ALLOC_REMARKS"]


@pytest.fixture()
def conn():
    cn = pyodbc.connect(DSN, autocommit=True)
    yield cn
    cn.close()


def _finalise(conn, rows):
    """Load `rows` (dicts over COLS) into #alloc, run the finalise, read back."""
    cur = conn.cursor()
    cur.execute("IF OBJECT_ID('tempdb..#alloc') IS NOT NULL DROP TABLE #alloc")
    cur.execute("""
        CREATE TABLE #alloc (
            ROW_ID INT, OPT_TYPE NVARCHAR(10), I_ROD FLOAT, OPT_MBQ FLOAT,
            CONT FLOAT, SZ_MBQ FLOAT, SZ_MBQ_WH FLOAT, SZ_STK FLOAT,
            FNL_Q_REM FLOAT, SHIP_QTY FLOAT, HOLD_QTY FLOAT,
            ALLOC_STATUS NVARCHAR(50), SKIP_REASON NVARCHAR(200),
            ALLOC_REMARKS NVARCHAR(MAX))
    """)
    cur.fast_executemany = True
    cur.executemany(
        f"INSERT INTO #alloc ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})",
        [tuple(r.get(c) for c in COLS) for r in rows],
    )
    cur.execute(finalise_status_sql("#alloc"))
    got = cur.execute(
        "SELECT ROW_ID, ALLOC_STATUS, SKIP_REASON FROM #alloc ORDER BY ROW_ID"
    ).fetchall()
    return {r.ROW_ID: (r.ALLOC_STATUS, r.SKIP_REASON) for r in got}


def _row(row_id, **kw):
    base = {"ROW_ID": row_id, "OPT_TYPE": "RL", "I_ROD": 1.0, "OPT_MBQ": 16.0,
            "CONT": 0.25, "SZ_MBQ": 4.0, "SZ_MBQ_WH": 4.0, "SZ_STK": 0.0,
            "FNL_Q_REM": 100.0, "SHIP_QTY": 0.0, "HOLD_QTY": 0.0,
            "ALLOC_STATUS": "PARTIAL", "SKIP_REASON": "", "ALLOC_REMARKS": ""}
    base.update(kw)
    return base


def test_every_arm(conn):
    rows = [
        # 1. HD22 3XL as parked: SZ_MBQ 1, nothing shipped, stock left 427.
        #    The band now targets 1 piece here (never below SZ_MBQ), so a row
        #    like this can only be an engine gap.
        _row(1, OPT_TYPE="TBL", CONT=0.028615443970511436, SZ_MBQ=1.0,
             SZ_MBQ_WH=1.0, FNL_Q_REM=427.0),
        # 2. The pool really ran out: the band stamped POOL_EMPTY.
        _row(2, FNL_Q_REM=0.0,
             ALLOC_REMARKS=" POOL_EMPTY(FNL_Q=40,live_pool=0,consumed_prior=40);"),
        # 3. HB07 / T_SOFT BALLS: need 8 below half a pack of 20, pool 1,890.
        _row(3, I_ROD=2.0, OPT_MBQ=14.0, CONT=1.0, SZ_MBQ=14.0, SZ_MBQ_WH=14.0,
             SZ_STK=20.0, FNL_Q_REM=1890.0,
             ALLOC_REMARKS=" PAK_SZ_GATE(req=8,pak=20);"),
        # 4. A gate already wrote its reason — kept.
        _row(4, SKIP_REASON="MBQ_CAP_TBL", OPT_TYPE="TBL"),
        # 5. Store already holds the listing target.
        _row(5, SZ_STK=4.0),
        # 6. Shipped the full target / part of it.
        _row(6, SHIP_QTY=4.0),
        _row(7, SHIP_QTY=2.0),
        # 8. Stock left, band had a target, no remark: engine gap.
        _row(8),
        # 9. Nothing left at the size, no remark (OPT never reached the pool).
        _row(9, FNL_Q_REM=0.0),
        # 10. RL I_ROD 2, store holds 1: band target MAX(ROUND(2 x 0.46), 1)
        #     = 1 is covered, the listing's 2 x SZ_MBQ = 2 is not.
        _row(10, I_ROD=2.0, CONT=0.028615443970511436, SZ_MBQ=1.0, SZ_MBQ_WH=1.0,
             SZ_STK=1.0),
        # 11. Same share, pool also empty: demand side wins — it would not
        #     have shipped whatever the warehouse held.
        _row(11, I_ROD=2.0, CONT=0.028615443970511436, SZ_MBQ=1.0, SZ_MBQ_WH=1.0,
             SZ_STK=1.0, FNL_Q_REM=0.0,
             ALLOC_REMARKS=" POOL_EMPTY(FNL_Q=3,live_pool=0,consumed_prior=3);"),
        # 12. Small share at a store holding nothing: the SZ_MBQ floor gives
        #     it a target, so an empty pool is a real supply story.
        _row(12, CONT=0.02, SZ_MBQ=1.0, SZ_MBQ_WH=1.0, FNL_Q_REM=0.0,
             ALLOC_REMARKS=" POOL_EMPTY(FNL_Q=3,live_pool=0,consumed_prior=3);"),
        # 13. HB20 IB_T_B_SUIT_FS 1134121865 3-6M: stock 4, 0 % in the plan
        #     (neither the store's nor CO's) → not in plan, not "already stocked".
        _row(13, OPT_TYPE="TBL", CONT=0.0, SZ_MBQ=0.0, SZ_MBQ_WH=0.0, FNL_Q_REM=4.0),
        # 14. No CONT at all (NULL), store holds stock of it.
        _row(14, CONT=None, SZ_MBQ=0.0, SZ_MBQ_WH=0.0, SZ_STK=3.0),
        # 15. A gate's reason still wins over "not in plan".
        _row(15, OPT_TYPE="TBL", CONT=0.0, SZ_MBQ=0.0, SZ_MBQ_WH=0.0, SKIP_REASON="R07_SIZE_CONT_LIVE"),
    ]
    got = _finalise(conn, rows)
    assert got == {
        1: ("SKIPPED", "SZ_NOT_DRAWN"),
        2: ("SKIPPED", "NO_POOL_MSA"),
        3: ("SKIPPED", "PAK_SZ_GATE"),
        4: ("SKIPPED", "MBQ_CAP_TBL"),
        5: ("SKIPPED", "ALREADY_STOCKED"),
        6: ("ALLOCATED", ""),
        7: ("PARTIAL", ""),
        8: ("SKIPPED", "SZ_NOT_DRAWN"),
        9: ("SKIPPED", "NO_POOL_MSA"),
        10: ("SKIPPED", "SZ_SHARE_ROUNDED"),
        11: ("SKIPPED", "SZ_SHARE_ROUNDED"),
        12: ("SKIPPED", "NO_POOL_MSA"),
        13: ("SKIPPED", "SZ_NOT_IN_PLAN"),
        14: ("SKIPPED", "SZ_NOT_IN_PLAN"),
        15: ("SKIPPED", "R07_SIZE_CONT_LIVE"),
    }
    rmk = dict(conn.cursor().execute("SELECT ROW_ID, ALLOC_REMARKS FROM #alloc WHERE ROW_ID IN (13, 15)").fetchall())
    assert rmk[13].strip() == "SZ_NOT_IN_PLAN(size not in the store's size plan, 0%);"
    assert "SZ_NOT_IN_PLAN" not in (rmk[15] or "")


# ── parity: the band and the SQL mirror of its target agree ────────────────

def _stage_b_sz_mbq(mbq, cont):
    """rule_engine_new._stage_b_fill_targets: ROUND(MBQ x CONT), at least 1."""
    v = np.floor(mbq * cont + 0.5)
    return 1.0 if (cont > 0 and mbq > 0 and v == 0) else float(v)


def _random_opts(n=600, seed=7):
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        ot = rnd.choice(["RL", "TBC", "TBL"])
        mbq = float(rnd.randint(1, 30))
        mbq_wh = mbq + (float(rnd.randint(0, 6)) if ot == "TBL" else 0.0)
        cont = rnd.choice([0.0, 0.01, 0.0286, 0.03, 0.05, 0.08, 0.1, 0.125,
                           0.15, 0.2, 0.25, 0.333, 0.5, 1.0])
        rows.append({
            # One single-size OPT per store, so every OPT stands alone.
            "WERKS": f"S{i:04d}", "RDC": "DW01", "MAJ_CAT": "MW_TEES_FS",
            "GEN_ART_NUMBER": "1111124834", "CLR": "DP_BLK",
            "VAR_ART": f"V{i:04d}", "SZ": "3XL",
            "OPT_TYPE": ot, "IS_NEW": int(ot == "TBL"),
            "I_ROD": float(rnd.randint(1, 3)),
            "OPT_PRIORITY_RANK": 10.0, "ST_RANK": float(i),
            "OPT_MBQ": mbq, "CONT": cont,
            "SZ_MBQ": _stage_b_sz_mbq(mbq, cont),
            "SZ_MBQ_WH": _stage_b_sz_mbq(mbq_wh, cont),
            "SZ_STK": float(rnd.choice([0, 0, 0, 1, 2, 4])), "PAK_SZ": 1.0,
            "FNL_Q": 1000.0, "FNL_Q_REM": 1000.0, "POOL_CONSUMED": 0.0,
            "SHIP_QTY": 0.0, "HOLD_QTY": 0.0, "FROM_HOLD_QTY": 0.0,
            "ROUND_SHIP": 0.0, "ROUND_HOLD": 0.0, "ALLOC_QTY": 0.0,
            "ALLOC_STATUS": "PENDING", "SKIP_REASON": "", "ALLOC_REMARKS": "",
            "ALLOC_WAVE": "", "ALLOC_ROUND": 0.0,
        })
    return pd.DataFrame(rows)


def test_band_and_sql_mirror_agree_on_which_sizes_never_ask(conn):
    """With an ample pool, a size ends at SHIP = HOLD = 0 exactly when the
    finalise calls it SZ_NOT_IN_PLAN (CONT 0), ALREADY_STOCKED or
    SZ_SHARE_ROUNDED — no supply label, no engine-gap label anywhere."""
    df = _random_opts()
    pool = {("DW01", "MW_TEES_FS", "1111124834", "DP_BLK", r.VAR_ART, "3XL"): 1000.0
            for r in df.itertuples()}
    for ot in ("RL", "TBC", "TBL"):
        for r in (1, 2, 3):
            _run_band_per_opt(df, pool, ot, r, size_threshold=0.0, min_size_count=0)

    got = _finalise(conn, df.assign(ROW_ID=range(len(df)))[COLS].to_dict("records"))
    reasons = pd.Series({k: v[1] for k, v in got.items()})
    zero = (df["SHIP_QTY"] + df["HOLD_QTY"] == 0).to_numpy()

    demand = reasons.isin(["SZ_NOT_IN_PLAN", "ALREADY_STOCKED", "SZ_SHARE_ROUNDED"]).to_numpy()
    assert (reasons[df["CONT"].to_numpy() == 0] == "SZ_NOT_IN_PLAN").all()
    assert (zero == demand).all(), df.loc[zero != demand].to_string()
    assert not reasons.isin(["NO_POOL_MSA", "PAK_SZ_GATE", "SZ_NOT_DRAWN"]).any()
    # The fixture must exercise the rounded-away share, not only stocked rows.
    assert (reasons == "SZ_SHARE_ROUNDED").sum() > 0
