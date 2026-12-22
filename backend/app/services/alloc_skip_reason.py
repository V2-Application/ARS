"""
alloc_skip_reason.py

Stage C finalise of the per-OPT engine: ALLOC_STATUS + SKIP_REASON on every
size row of the alloc table, written once after the waterfall by
rule_engine_pandas. Kept apart from the orchestrator so the statement can be
run against a #temp table in tests (tests/test_alloc_skip_reason_sqlserver.py).

SKIP_REASON for a size row left at SHIP = HOLD = 0 (first match wins):

  (pre-stamped)     any reason a gate already wrote is kept (MBQ_CAP_*,
                    SEC_CAP_*, R07_SIZE_RATIO_LIVE, R07_SIZE_CONT_LIVE,
                    TBL_MJ_REQ_GATE_FAIL, PAK_SZ_BELOW_HALF, ...)
  SZ_NOT_IN_PLAN    CONT 0: the size has no share in the plan the row uses
                    (store, else CO), so its target is 0; remark added
  ALREADY_STOCKED   the listing target over I_ROD rounds is covered by store
                    stock (I_ROD x SZ_MBQ; TBL SZ_MBQ_WH + (I_ROD-1) x SZ_MBQ)
  SZ_SHARE_ROUNDED  the band's own size target at r = I_ROD -- ROUND(I_ROD x
                    OPT_MBQ x CONT), never below SZ_MBQ -- is covered by store
                    stock: the size's share of the option rounded away, so the
                    band never asked the pool for it
  NO_POOL_MSA       the band found the size's pool empty (remark POOL_EMPTY)
  PAK_SZ_GATE       the size's need was below half a pack (remark PAK_SZ_GATE)
  SZ_NOT_DRAWN      stock was left (FNL_Q_REM > 0) and nothing above explains
                    it -- an engine gap; a correct run has none
  NO_POOL_MSA       nothing left at the size (FNL_Q_REM <= 0)

Until 2026-10-27 everything after ALREADY_STOCKED fell into one catch-all,
NO_POOL_MSA ("warehouse ran out"), although rule_engine_per_opt.FNL_Q_REM on
those rows showed stock left. Batch 20261024_111645_093: 27,616 of 100,027
NO_POOL_MSA size rows had stock left -- 25,459 were the rounded-away size
share (the band target then had no SZ_MBQ floor), 2,157 the pack gate.
"""
from __future__ import annotations


# The band's size target at r = I_ROD, minus store stock -- SQL mirror of
# rule_engine_per_opt._run_band_per_opt step 3 (`target_r`). The band asks the
# pool for a size only while this is above 0, in every OPT_TYPE (TBL gates its
# pool need on need_ship, which uses the same target). Keep the two in step:
# tests/test_alloc_skip_reason_sqlserver.py runs the band and this expression
# on the same rows.
BAND_TARGET_GAP_SQL = """(
    CASE WHEN FLOOR(ISNULL(I_ROD,1) * ISNULL(OPT_MBQ,0) * ISNULL(CONT,0) + 0.5)
              >= ISNULL(SZ_MBQ,0)
         THEN FLOOR(ISNULL(I_ROD,1) * ISNULL(OPT_MBQ,0) * ISNULL(CONT,0) + 0.5)
         ELSE ISNULL(SZ_MBQ,0) END
    - ISNULL(SZ_STK,0))"""

# Listing target over I_ROD rounds minus store stock (hold buffer counted once
# for TBL) -- the same figure the ALLOCATED/PARTIAL stamp below compares with.
LISTING_TARGET_GAP_SQL = """(
    CASE WHEN OPT_TYPE='TBL'
         THEN ISNULL(SZ_MBQ_WH,0) + (ISNULL(I_ROD,1)-1) * ISNULL(SZ_MBQ,0)
         ELSE ISNULL(I_ROD,1) * ISNULL(SZ_MBQ,0) END
    - ISNULL(SZ_STK,0))"""


def finalise_status_sql(alloc_table: str) -> str:
    """UPDATE that stamps ALLOC_STATUS and SKIP_REASON on `alloc_table`."""
    zero = "SHIP_QTY = 0 AND HOLD_QTY = 0"
    return f"""
        UPDATE [{alloc_table}] WITH (ROWLOCK, UPDLOCK) SET
            ALLOC_STATUS = CASE
                WHEN SHIP_QTY + HOLD_QTY > 0
                     AND SHIP_QTY + HOLD_QTY >= CASE
                         WHEN {LISTING_TARGET_GAP_SQL} > 0
                         THEN {LISTING_TARGET_GAP_SQL}
                         ELSE 0 END
                     THEN 'ALLOCATED'
                WHEN SHIP_QTY + HOLD_QTY > 0      THEN 'PARTIAL'
                ELSE 'SKIPPED' END,
            SKIP_REASON = CASE
                -- Preserve any pre-stamped reason from the waterfall or
                -- post-waterfall gates. Without this guard the arms below
                -- stomp the real cause and the audit trail loses why the row
                -- was zeroed. Mirrors rule_engine_new.py's finalise.
                WHEN ISNULL(SKIP_REASON,'') <> '' THEN SKIP_REASON
                -- The size has no share in the plan the row uses (store, else
                -- CO): its target is 0, so it never ships. Said as such rather
                -- than "already stocked" (user, 2026-11-04: HB20 IB_T_B_SUIT_FS
                -- 1134121865, stock only in 3-6M, which neither plan has).
                WHEN {zero} AND ISNULL(CONT, 0) <= 0 THEN 'SZ_NOT_IN_PLAN'
                -- Demand side first: a size that needed nothing did not ship
                -- whatever the pool held. FS-10: both tests use the I_ROD
                -- target, not the single-round SZ_REQ.
                WHEN {zero} AND {LISTING_TARGET_GAP_SQL} <= 0 THEN 'ALREADY_STOCKED'
                WHEN {zero} AND {BAND_TARGET_GAP_SQL} <= 0    THEN 'SZ_SHARE_ROUNDED'
                -- Supply side and the pack gate, from the band's own remarks
                -- (rule_engine_per_opt step 5j / 5c.5).
                WHEN {zero} AND ISNULL(ALLOC_REMARKS,'') LIKE '%POOL_EMPTY%'  THEN 'NO_POOL_MSA'
                WHEN {zero} AND ISNULL(ALLOC_REMARKS,'') LIKE '%PAK_SZ_GATE%' THEN 'PAK_SZ_GATE'
                -- FNL_Q_REM is the live pool after this OPT's draw (step
                -- 5f.1): stock left with no reason above is an engine gap,
                -- never "warehouse ran out".
                WHEN {zero} AND ISNULL(FNL_Q_REM,0) > 0 THEN 'SZ_NOT_DRAWN'
                WHEN {zero} THEN 'NO_POOL_MSA'
                ELSE SKIP_REASON END,
            ALLOC_REMARKS = CASE
                WHEN ISNULL(SKIP_REASON,'') = '' AND {zero} AND ISNULL(CONT, 0) <= 0
                THEN ISNULL(ALLOC_REMARKS,'') + ' SZ_NOT_IN_PLAN(size not in the store''s size plan, 0%);'
                ELSE ALLOC_REMARKS END
        OPTION (MAXDOP 1)
    """
