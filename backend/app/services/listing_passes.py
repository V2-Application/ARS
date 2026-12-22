"""
Listing speed, Part F (2026-12-14) — fewer full passes over ARS_LISTING and a
clustered option key. Two business rules, both seeded INACTIVE: OFF runs the
SQL of today, statement for statement.

Parts 3.5 – 4 run on ARS_LISTING (LISTING_TABLE in listing.py), the table the
build widens column by column; ARS_LISTING_WORKING is made from it later, in
Part 7, by SELECT INTO.

LST_FEWER_PASSES — Parts 3.5 – 3.6 in ONE UPDATE.
    Before: ten UPDATEs, each a pass over the whole listing (13 M rows on prod
    before Part 3.7 drops the MIX rows): 3.5 ACS_D / ALC_D (+ ACS_D_BASE,
    ACS_GR), 3.5a LISTING / I_ROD / CLR_MIN / CLR_MAX from ARS_CALC_ST_MAJ_CAT,
    the ARS_CALC_ST_ART cascade, the A / A_MIX I_ROD floor, 3.5b
    AUTO_GEN_ART_SALE, 3.5c AGE, 3.54 RL_HOLD_QTY, 3.55 MSA_FNL_Q and
    VAR_COUNT / VAR_FNL_COUNT, 3.6 OPT_TYPE — plus four count scans (two for
    3.54, one for 3.6, Part 3.7's MIX count).
    Now: the same ALTERs in the same order (same column order), then ONE
    UPDATE … FROM listing L LEFT JOIN each source, whose CROSS APPLY layers
    keep the old order of evaluation:
      X1  every value a source writes:
          CASE WHEN <source matched> THEN <the old SET expression> ELSE L.<col> END
          — the old INNER JOIN UPDATE: a row with no match keeps its value
      X2  the ARS_CALC_ST_ART cascade (its ELSE reads X1, the 3.5a value)
      X3  the A / A_MIX I_ROD floor (reads X2)
      X4  OPT_TYPE: the old CASE over X1's ACS_D, MSA_FNL_Q and RL_HOLD_QTY
    then one read gives every count the old steps logged. Every value the old
    path stored in a FLOAT column and read back is CAST to FLOAT at that
    point (so every column the pass writes must be FLOAT — else refused).
    The UPDATE carries OPTION (HASH JOIN): without it the optimizer took
    nested loops over a spooled MSA / VAR aggregate (row by row; 284 s vs
    9.5 s on 500k rows, SQL Express). GEN_ART_DESC (3.6) stays its own step
    in listing.py, unchanged.
    Refused (→ the old steps): Cross RDC mode, where the MSA / VAR sub-query
    keeps one row per RDC with no RDC join, so the old UPDATE takes one of
    them arbitrarily — that pick cannot be reproduced. A planning or SQL
    failure → the old steps too; each old step overwrites what it writes, so
    running them after a partial new pass gives the same table.
    Same caveat as every UPDATE … FROM: when a source holds two rows for one
    key, an arbitrary one wins (old path: per statement; new: per row).

LST_LISTING_CX — Part 2.5 builds the option key (WERKS, MAJ_CAT,
    GEN_ART_NUMBER, CLR) as the CLUSTERED index of ARS_LISTING (until now a
    heap with a nonclustered copy of that key), then the same two
    nonclustered indexes; UPDATE STATISTICS runs once after Part 3.7, before
    Part 4 (the MIX DELETE + INSERT and ~20 new columns leave the
    statistics stale). Physical only — same rows, same values.

The pre-change Parts 3.5 – 3.55 and the 3.6 classification are kept below as
legacy_part35_to_355 / legacy_part36_classify, moved out of listing.py
unchanged: the OFF path and the fallback. Their SQL text lines keep the
columns they had in listing.py, so every statement is byte-identical.
"""
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.services import one_growth
from app.services.business_rules import rule_value
from app.utils.db_helpers import msa_col as _msa_col, msa_expr as _msa_expr

RULE_FEWER_PASSES = "LST_FEWER_PASSES"
RULE_LISTING_CX = "LST_LISTING_CX"

CALC_MAJ = "ARS_CALC_ST_MAJ_CAT"
CALC_ART = "ARS_CALC_ST_ART"
SALE_TABLE = "MASTER_GEN_ART_SALE"
AGE_TABLE = "MASTER_GEN_ART_AGE"
HOLD_TABLE = "ARS_NL_TBL_HOLD_TRACKING"
VAR_TABLE = "ARS_MSA_VAR_ART"

ENRICH_MAJ = ["LISTING", "I_ROD", "CLR_MIN", "CLR_MAX"]
ENRICH_ART = ["LISTING", "I_ROD", "FOCUS_W_CAP", "FOCUS_WO_CAP"]
PART35_COLS = ["ACS_D", "ALC_D", "AUTO_GEN_ART_SALE", "AGE", "ACS_D_BASE", "ACS_GR"]
OPT_TYPES = ("MIX", "L", "TBL", "TBC", "RL")


# ════════════════════════════════════════════════════════════════════════════
# Legacy — Parts 3.5 – 3.55 and the 3.6 classification as they ran inline in
# listing.py up to 2026-12-14 (moved, not changed). The OFF path and the
# fallback of LST_FEWER_PASSES.
# ════════════════════════════════════════════════════════════════════════════
def legacy_part35_to_355(conn, _run, LISTING_TABLE, req, _one_growth, _CENTRAL_POOL,
                         msa_rdc_col, msa_rdc_filter, mc_where,
                         _table_exists, _get_columns, _time_step, t0):
    """Parts 3.5, 3.5a, 3.5b, 3.5c, 3.54 and 3.55, one UPDATE per step.
    Returns t0 (after the last _time_step)."""
    # ── PART 3.5: Populate ACS_D + ALC_D from ARS_CALC_ST_MAJ_CAT ─────
    # Needed BEFORE MIX tagging (for the STK_TTL < 60% * ACS_D rule)
    # and for Part 4 PER_OPT_SALE / Part 5 OPT_MBQ.
    # One growth number (rule LST_ONE_GROWTH, read once above): when ON,
    # ACS_D = ACS_D × DISP_GR_DGR here, in the same UPDATE, and every later
    # reader of ACS_D follows. ACS_D_BASE (master value) and ACS_GR (GR
    # used; 1 when OFF) are written on every run so runs can be compared.
    for col in ["ACS_D", "ALC_D", "AUTO_GEN_ART_SALE", "AGE", "ACS_D_BASE", "ACS_GR"]:
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
        except Exception:
            pass
    if _table_exists(conn, "ARS_CALC_ST_MAJ_CAT"):
        calc_cols = _get_columns(conn, "ARS_CALC_ST_MAJ_CAT")
        upd_parts = []
        # Support both new (ACS_D) and legacy (DPN) column names in source table
        acs_src = "ACS_D" if "ACS_D" in calc_cols else ("DPN" if "DPN" in calc_cols else None)
        alc_src = "ALC_D" if "ALC_D" in calc_cols else ("SAL_D" if "SAL_D" in calc_cols else None)
        if acs_src:
            upd_parts.extend(one_growth.part35_acs_sets(acs_src, calc_cols, _one_growth))
        if alc_src:
            upd_parts.append(f"L.[ALC_D] = TRY_CAST(C.[{alc_src}] AS FLOAT)")
        if upd_parts:
            _run(conn, f"""
                    UPDATE L SET {', '.join(upd_parts)}
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [ARS_CALC_ST_MAJ_CAT] C WITH (NOLOCK)
                        ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]
                """)
            logger.info("Part 3.5: ACS_D, ALC_D from ARS_CALC_ST_MAJ_CAT"
                        + (" | one growth number ON: ACS_D = ACS_D × DISP_GR_DGR "
                           "(original in ACS_D_BASE)"
                           if _one_growth and one_growth.GR_COL in {c.upper() for c in calc_cols}
                           else (" | one growth number ON but ARS_CALC_ST_MAJ_CAT has no "
                                 "DISP_GR_DGR — ACS_D not grown" if _one_growth else "")))

    # Part 3.5a: Enrich LISTING, I_ROD, CLR_MIN, CLR_MAX, FOCUS_W_CAP, FOCUS_WO_CAP
    # Step 1: from ARS_CALC_ST_MAJ_CAT (store × MAJ_CAT grain)
    # Step 2: cascade from ARS_CALC_ST_ART (store × OPT grain — overrides where available)
    # Note: MANUAL_DENSITY is NOT enriched here — it is used for ACS_D override in Part 4c.
    enrich_cols_maj = ["LISTING", "I_ROD", "CLR_MIN", "CLR_MAX"]
    enrich_cols_art = ["LISTING", "I_ROD", "FOCUS_W_CAP", "FOCUS_WO_CAP"]
    all_enrich = sorted(set(enrich_cols_maj + enrich_cols_art))
    for col in all_enrich:
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
        except Exception:
            pass

    # Step 1: ST_MAJ_CAT base (LISTING, I_ROD, CLR_MIN, CLR_MAX)
    if _table_exists(conn, "ARS_CALC_ST_MAJ_CAT"):
        maj_cols = _get_columns(conn, "ARS_CALC_ST_MAJ_CAT")
        maj_upd = []
        for col in enrich_cols_maj:
            if col in maj_cols:
                maj_upd.append(f"L.[{col}] = TRY_CAST(C.[{col}] AS FLOAT)")
        if maj_upd:
            _run(conn, f"""
                    UPDATE L SET {', '.join(maj_upd)}
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [ARS_CALC_ST_MAJ_CAT] C WITH (NOLOCK)
                        ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]
                """)
            logger.info(f"Part 3.5a: {[c.split('.')[-1] for c in maj_upd]} from ARS_CALC_ST_MAJ_CAT")

    # Step 2: ST_ART cascade (LISTING, I_ROD, FOCUS_W_CAP, FOCUS_WO_CAP)
    # Article-level values override MAJ_CAT-level where ARS_CALC_ST_ART has data.
    if _table_exists(conn, "ARS_CALC_ST_ART"):
        art_cols = _get_columns(conn, "ARS_CALC_ST_ART")
        # Per-column CASE in SET avoids the OR-heavy WHERE that blocked index seeks
        # on the 4-col (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR) join at 6M+ rows.
        art_upd = []
        for col in enrich_cols_art:
            if col in art_cols:
                art_upd.append(
                    f"L.[{col}] = CASE "
                    f"WHEN A.[{col}] IS NOT NULL "
                    f"AND LTRIM(RTRIM(CAST(A.[{col}] AS NVARCHAR(50)))) NOT IN ('', '0') "
                    f"THEN TRY_CAST(A.[{col}] AS FLOAT) ELSE L.[{col}] END"
                )
        if art_upd:
            # Build join — ARS_CALC_ST_ART has ST_CD, MAJ_CAT, GEN_ART_NUMBER [, CLR]
            art_join = "L.[WERKS] = A.[ST_CD] AND L.[MAJ_CAT] = A.[MAJ_CAT]"
            if "GEN_ART_NUMBER" in art_cols:
                art_join += " AND L.[GEN_ART_NUMBER] = A.[GEN_ART_NUMBER]"
            if "CLR" in art_cols:
                art_join += " AND L.[CLR] = A.[CLR]"
            _run(conn, f"""
                    UPDATE L SET {', '.join(art_upd)}
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [ARS_CALC_ST_ART] A WITH (NOLOCK) ON {art_join}
                """)
            logger.info(f"Part 3.5a: {[c for c in enrich_cols_art if c in art_cols]} cascaded from ARS_CALC_ST_ART")

    # Part 3.5a override: CLR 'A' / 'A_MIX' → I_ROD floor (TRUE floor,
    # 2026-07-31: MAX semantics — a maintained I_ROD of 3/4 from
    # ARS_CALC_ST_ART / ST_MAJ_CAT is KEPT, only lower values are lifted.
    # Business rule LST_IROD_AMIX_FLOOR: active → floor value (default 2,
    # bounds 1..4); INACTIVE → no floor at all (maintained I_ROD used
    # as-is). The old unconditional SET silently downgraded maintained
    # values.
    _irod_floor = rule_value('LST_IROD_AMIX_FLOOR', None)
    if _irod_floor:
        _irod_floor = int(_irod_floor)
        _run(conn, f"""
                UPDATE [{LISTING_TABLE}]
                SET [I_ROD] = {_irod_floor}
                WHERE UPPER(LTRIM(RTRIM([CLR]))) IN ('A', 'A_MIX')
                  AND ISNULL(TRY_CAST([I_ROD] AS FLOAT), 0) < {_irod_floor}
            """)
        logger.info(f"Part 3.5a: I_ROD floored to {_irod_floor} (MAX semantics) for CLR in ('A','A_MIX')")
    else:
        logger.info("Part 3.5a: LST_IROD_AMIX_FLOOR inactive — no A/A_MIX I_ROD floor applied")
    t0 = _time_step("Part 3.5a (LISTING/I_ROD/CLR/FOCUS)", t0)

    # Part 3.5b: Populate AUTO_GEN_ART_SALE from MASTER_GEN_ART_SALE.SAL_PD
    # Option grain: (ST_CD, MAJ_CAT, GEN_ART_NUMBER, CLR). The master table
    # carries the full planned-sales universe (~21L rows) — much broader
    # than ARS_CALC_ST_ART, so we source AUTO_GEN_ART_SALE directly from it.
    # SAL_PD is precomputed in grid_calculations._step_master_sale_sal_pd.
    if _table_exists(conn, "MASTER_GEN_ART_SALE"):
        sale_cols = _get_columns(conn, "MASTER_GEN_ART_SALE")
        if "SAL_PD" in sale_cols:
            # Direct equality (no ISNULL) so SQL Server can use index seek.
            # CLR sentinel 'NA' matches what grid_builder already populates.
            _run(conn, f"""
                    UPDATE L SET L.[AUTO_GEN_ART_SALE] = TRY_CAST(S.[SAL_PD] AS FLOAT)
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [MASTER_GEN_ART_SALE] S WITH (NOLOCK)
                        ON  L.[WERKS]          = S.[ST_CD]
                        AND L.[MAJ_CAT]        = S.[MAJ_CAT]
                        AND L.[GEN_ART_NUMBER] = S.[GEN_ART_NUMBER]
                        AND L.[CLR]            = S.[CLR]
                """)
            logger.info("Part 3.5b: AUTO_GEN_ART_SALE from MASTER_GEN_ART_SALE.SAL_PD")
        else:
            logger.warning("Part 3.5b: MASTER_GEN_ART_SALE.SAL_PD not yet computed — run Contribution calc pipeline")
            logger.warning("Part 3.5b: MASTER_GEN_ART_SALE.SAL_PD not yet computed — run Contribution calc pipeline")

    # Part 3.5c: Populate AGE (option age in days) from MASTER_GEN_ART_AGE
    # An "option" = (ST_CD + MAJ_CAT + GEN_ART_NUMBER + CLR) — store-level grain.
    # This is the single authoritative source for option age.
    if _table_exists(conn, "MASTER_GEN_ART_AGE"):
        age_cols = _get_columns(conn, "MASTER_GEN_ART_AGE")
        required = {"ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "AGE"}
        missing = required - set(age_cols)
        if not missing:
            _run(conn, f"""
                    UPDATE L SET L.[AGE] = TRY_CAST(M.[AGE] AS FLOAT)
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [MASTER_GEN_ART_AGE] M WITH (NOLOCK)
                        ON  L.[WERKS]          = M.[ST_CD]
                        AND L.[MAJ_CAT]        = M.[MAJ_CAT]
                        AND L.[GEN_ART_NUMBER] = M.[GEN_ART_NUMBER]
                        AND L.[CLR]            = M.[CLR]
                """)
            logger.info("Part 3.5c: AGE from MASTER_GEN_ART_AGE (ST_CD+MAJ_CAT+GEN_ART_NUMBER+CLR)")
        else:
            logger.warning(f"Part 3.5c: MASTER_GEN_ART_AGE missing columns: {missing}")
    else:
        logger.warning("Part 3.5c: MASTER_GEN_ART_AGE table not found — AGE will remain NULL")
    t0 = _time_step("Part 3.5 (ACS_D/ALC_D/AUTO_GEN_ART_SALE/AGE)", t0)

    # ── PART 3.54: Populate RL_HOLD_QTY from ARS_NL_TBL_HOLD_TRACKING ────────
    # ARS_NL_TBL_HOLD_TRACKING records the warehouse hold reserved when an
    # option was first listed as TBL. Grain is (WERKS, VAR_ART, SZ); we roll
    # up open HOLD_REM to the listing's option grain
    # (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR) and write it as RL_HOLD_QTY.
    #
    # RL_HOLD_QTY is distinct from HOLD_QTY (the current-run allocation hold
    # written by Stage C). Must be populated BEFORE Part 3.6 OPT_TYPE
    # classification — the RL/TBC/TBL rules treat RL_HOLD_QTY > 0 as
    # equivalent to having warehouse supply for the option.
    #
    # Filter: IS_CLOSED = 0 only. Closed holds are assumed to already be
    # reflected in the latest STK_TTL upload; counting them again would
    # double-count physical inventory.
    try:
        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [RL_HOLD_QTY] FLOAT NULL DEFAULT 0")
    except Exception:
        pass  # column may already exist
    if _table_exists(conn, "ARS_NL_TBL_HOLD_TRACKING"):
        # FS-09: the RL_HOLD_QTY bake is pool-scoped — a hold created by
        # a run of the OTHER type is invisible here; legacy NULL/'' rows
        # match any run type. Column guard keeps pre-migration DBs
        # working (filter simply not applied there).
        _ht_has_type = "ALLOC_TYPE" in {
            c.upper() for c in _get_columns(conn, "ARS_NL_TBL_HOLD_TRACKING")
        }
        _ht_type_filter = (
            "\n                          AND   ([ALLOC_TYPE] = :pool_alloc_type "
            "OR ISNULL([ALLOC_TYPE],'') = '')"
            if _ht_has_type else ""
        )
        try:
            _run(conn, f"""
                    UPDATE L
                    SET    L.[RL_HOLD_QTY] = H.[HOLD_REM_OPT]
                    FROM   [{LISTING_TABLE}] L
                    INNER JOIN (
                        SELECT  [WERKS],
                                [MAJ_CAT],
                                [GEN_ART_NUMBER],
                                ISNULL([CLR],'') AS [CLR],
                                SUM([HOLD_REM])  AS [HOLD_REM_OPT]
                        FROM    [ARS_NL_TBL_HOLD_TRACKING]
                        WHERE   ISNULL([IS_CLOSED], 0) = 0
                          AND   ISNULL([HOLD_REM],  0) > 0{_ht_type_filter}
                        GROUP BY [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], ISNULL([CLR],'')
                    ) H
                      ON  L.[WERKS]                              = H.[WERKS]
                      AND L.[MAJ_CAT]                            = H.[MAJ_CAT]
                      AND TRY_CAST(L.[GEN_ART_NUMBER] AS BIGINT) = H.[GEN_ART_NUMBER]
                      AND ISNULL(L.[CLR],'')                     = H.[CLR]
                    WHERE  H.[HOLD_REM_OPT] > 0
                """, {"pool_alloc_type": req.alloc_type} if _ht_has_type else None)
            hq_cnt = conn.execute(text(
                f"SELECT COUNT(*) FROM [{LISTING_TABLE}] WHERE ISNULL([RL_HOLD_QTY],0) > 0"
            )).scalar() or 0
            hq_sum = conn.execute(text(
                f"SELECT ISNULL(SUM([RL_HOLD_QTY]),0) FROM [{LISTING_TABLE}]"
            )).scalar() or 0
            logger.info(
                f"Part 3.54: RL_HOLD_QTY from ARS_NL_TBL_HOLD_TRACKING — "
                f"{hq_cnt} rows populated, total qty {float(hq_sum):.0f}"
            )
        except Exception as e:
            logger.warning(f"Part 3.54: RL_HOLD_QTY from ARS_NL_TBL_HOLD_TRACKING failed: {str(e)[:150]}")
    else:
        logger.info("Part 3.54: ARS_NL_TBL_HOLD_TRACKING not found — RL_HOLD_QTY stays 0")
    t0 = _time_step("Part 3.54 (RL_HOLD_QTY from ARS_NL_TBL_HOLD_TRACKING)", t0)

    # ── PART 3.55: Populate MSA_FNL_Q early (needed by Part 3.6 for TBL/TBC tagging)
    # FS-02: MSA_FNL_Q is the TYPED pool at gen grain — per MSA row
    #   FNL_Q_EFF = max(min(Σ SLOC-cols(alloc_type) − PEND_T − HOLD_T, FNL_Q), 0)
    # summed per option. PEND_T/HOLD_T are LIVE typed aggregates at
    # (RDC, GEN_ART_NUMBER, CLR); legacy NULL/'' ledger rows deduct from
    # both pools. FNL_Q (total) remains the safety cap.
    try:
        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [MSA_FNL_Q] FLOAT NULL")
    except Exception:
        pass
    # Row-per-type MSA: MSA_FNL_Q reads the baked FNL_Q of the run's typed
    # MSA rows directly (WHERE ALLOC_TYPE = req.alloc_type). No column-sum
    # or live pend/hold math — the typed row already has the correct pool.
    _mtype_filter = ""
    _mtype_params = None
    if 'ALLOC_TYPE' in _get_columns(conn, req.msa_table):
        _mtype_filter = " AND ISNULL([ALLOC_TYPE],'FRESH') = :pool_alloc_type"
        _mtype_params = {"pool_alloc_type": req.alloc_type}
    if _table_exists(conn, req.msa_table):
        _pre_msa_cols = _get_columns(conn, req.msa_table)
        if "FNL_Q" in _pre_msa_cols:
            _has_msa_rdc = msa_rdc_col in _pre_msa_cols
            # FS-RDC-01 / correction M2 — all THREE fragments move together.
            #
            # Today's defect D-1: the sub-query groups per RDC but the join
            # back only adds the RDC predicate in 'own' mode. In 'all' mode
            # an option held at both warehouses therefore produces two
            # candidate rows and SQL Server's UPDATE..FROM picks ONE
            # ARBITRARILY — neither summed nor own-preferred.
            #
            # Dropping only the join does NOT fix it: the GROUP BY still
            # emits a row per RDC, so the fan-out (and the arbitrary pick)
            # survives. Clubbing means removing the RDC dimension from the
            # SELECT, the GROUP BY and the JOIN in one move, which turns
            # SUM(FNL_Q) into the true cross-warehouse total.
            #
            # The false branch reproduces today's strings byte-for-byte,
            # including the inner == "own" test, so Cross is untouched.
            _rdc_select = "" if _CENTRAL_POOL else (
                f", LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(50)))) AS MSA_RDC" if _has_msa_rdc else "")
            _rdc_group  = "" if _CENTRAL_POOL else (
                f", LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(50))))" if _has_msa_rdc else "")
            _rdc_join   = "" if _CENTRAL_POOL else (
                "AND L.[RDC] = M.[MSA_RDC]" if _has_msa_rdc and req.rdc_mode == "own" else "")
            try:
                _run(conn, f"""
                        UPDATE L SET L.[MSA_FNL_Q] = TRY_CAST(M.[FNL_Q] AS FLOAT)
                        FROM [{LISTING_TABLE}] L
                        INNER JOIN (
                            SELECT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')}
                                   {_rdc_select},
                                   SUM(TRY_CAST([FNL_Q] AS FLOAT)) AS FNL_Q
                            FROM [{req.msa_table}]
                            WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{msa_rdc_filter}{_mtype_filter}
                            GROUP BY {_msa_expr('MAJ_CAT')}, {_msa_expr('GEN_ART_NUMBER')}, {_msa_expr('CLR')}{_rdc_group}
                        ) M ON L.[MAJ_CAT] = M.[MAJ_CAT]
                            AND L.[GEN_ART_NUMBER] = M.[GEN_ART_NUMBER]
                            AND L.[CLR] = M.[CLR] {_rdc_join}
                    """, _mtype_params)
                logger.info(
                    f"Part 3.55: MSA_FNL_Q = {req.alloc_type} typed rows from {req.msa_table}"
                )
            except Exception as e:
                logger.warning(f"Part 3.55: MSA_FNL_Q pre-populate failed: {str(e)[:150]}")

    # Also populate VAR_COUNT + VAR_FNL_COUNT alongside MSA_FNL_Q
    for col in ["VAR_COUNT", "VAR_FNL_COUNT"]:
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
        except Exception:
            pass
    if _table_exists(conn, "ARS_MSA_VAR_ART"):
        var_cols = _get_columns(conn, "ARS_MSA_VAR_ART")
        if all(c in var_cols for c in ["MAJ_CAT", "GEN_ART_NUMBER", "CLR"]):
            has_fnl = "FNL_Q" in var_cols
            has_var_rdc = "RDC" in var_cols
            has_var_art = "ARTICLE_NUMBER" in var_cols
            # FS-RDC-01 / M2 — same three-fragment rule as MSA_FNL_Q above.
            # VAR_FNL_COUNT must be counted on the CLUBBED figure: a size
            # held at both warehouses is still one size, and this value
            # drives the R07 TBL size-coverage gate. Summing per-RDC counts
            # would double it and wrongly pass the gate.
            vrdc_select = "" if _CENTRAL_POOL else (
                f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50)))) AS MSA_RDC" if has_var_rdc else "")
            vrdc_group = "" if _CENTRAL_POOL else (
                f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50))))" if has_var_rdc else "")
            vrdc_join = "" if _CENTRAL_POOL else (
                "AND L.[RDC] = V.[MSA_RDC]" if has_var_rdc and req.rdc_mode == "own" else "")
            var_rdc_where = msa_rdc_filter.replace(f"[{msa_rdc_col}]", "[RDC]") if has_var_rdc else ""
            # Row-per-type MSA: VAR_FNL_COUNT counts sizes whose baked typed
            # FNL_Q is positive, filtered to the run's ALLOC_TYPE rows.
            _var_type_where = ""
            var_params = None
            if 'ALLOC_TYPE' in var_cols:
                _var_type_where = " AND ISNULL([ALLOC_TYPE],'FRESH') = :pool_alloc_type"
                var_params = {"pool_alloc_type": req.alloc_type}
            if has_fnl:
                fnl_expr = (", SUM(CASE WHEN TRY_CAST([FNL_Q] AS FLOAT) > 0 "
                            "THEN 1 ELSE 0 END) AS fnl_cnt")
            else:
                fnl_expr = ", 0 AS fnl_cnt"

            # FS-RDC-01 / M2 — the clubbed variant needs a DIFFERENT SHAPE,
            # not just RDC dropped from the GROUP BY.
            #
            # Per-RDC (today) the inner query has one row per size, so
            # COUNT(*) is the size count. Remove RDC from the grouping and
            # COUNT(*) suddenly counts ROWS ACROSS BOTH WAREHOUSES — a size
            # stocked at each is counted twice, VAR_COUNT doubles and the
            # R07 TBL size-coverage gate passes on a fiction.
            #
            # So clubbing aggregates twice: first sum FNL_Q per size across
            # warehouses, then count those sizes. VAR_FNL_COUNT is then the
            # number of sizes whose CLUBBED quantity is positive, which is
            # exactly what the gate is supposed to ask.
            _sz_key = ("SZ" if "SZ" in var_cols
                       else ("ARTICLE_NUMBER" if has_var_art else None))
            _club_var = _CENTRAL_POOL and _sz_key is not None
            if _CENTRAL_POOL and not _club_var:
                logger.warning(
                    "Part 3.55: ARS_MSA_MSA_VAR_ART has neither SZ nor "
                    "ARTICLE_NUMBER — cannot club VAR_COUNT safely; "
                    "falling back to the per-RDC shape."
                )
                vrdc_select = (f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50)))) AS MSA_RDC"
                               if has_var_rdc else "")
                vrdc_group = (f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50))))"
                              if has_var_rdc else "")

            if _club_var:
                _sz_expr = f"LTRIM(RTRIM(CAST([{_sz_key}] AS NVARCHAR(100))))"
                _inner_fnl = ("SUM(TRY_CAST([FNL_Q] AS FLOAT))" if has_fnl else "0")
                var_inner = f"""
                            SELECT Z.[MAJ_CAT], Z.[GEN_ART_NUMBER], Z.[CLR],
                                   COUNT(*) AS var_cnt,
                                   SUM(CASE WHEN Z.SZ_FNL > 0 THEN 1 ELSE 0 END) AS fnl_cnt
                            FROM (
                                SELECT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')},
                                       {_sz_expr} AS SZ_K,
                                       {_inner_fnl} AS SZ_FNL
                                FROM [ARS_MSA_VAR_ART]
                                WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{mc_where}{var_rdc_where}{_var_type_where}
                                GROUP BY {_msa_expr('MAJ_CAT')}, {_msa_expr('GEN_ART_NUMBER')}, {_msa_expr('CLR')}, {_sz_expr}
                            ) Z
                            GROUP BY Z.[MAJ_CAT], Z.[GEN_ART_NUMBER], Z.[CLR]"""
            else:
                var_inner = f"""
                            SELECT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')}
                                   {vrdc_select},
                                   COUNT(*) AS var_cnt{fnl_expr}
                            FROM [ARS_MSA_VAR_ART]
                            WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{mc_where}{var_rdc_where}{_var_type_where}
                            GROUP BY {_msa_expr('MAJ_CAT')}, {_msa_expr('GEN_ART_NUMBER')}, {_msa_expr('CLR')}{vrdc_group}"""
            try:
                _run(conn, f"""
                        UPDATE L SET L.[VAR_COUNT] = V.var_cnt, L.[VAR_FNL_COUNT] = V.fnl_cnt
                        FROM [{LISTING_TABLE}] L
                        INNER JOIN ({var_inner}
                        ) V ON L.[MAJ_CAT] = V.[MAJ_CAT]
                            AND L.[GEN_ART_NUMBER] = V.[GEN_ART_NUMBER]
                            AND L.[CLR] = V.[CLR] {vrdc_join}
                    """, var_params)
                logger.info(f"Part 3.55: VAR_COUNT + VAR_FNL_COUNT from ARS_MSA_VAR_ART"
                            f"{' (typed ' + req.alloc_type + ')' if _var_type_where else ''}")
            except Exception as e:
                logger.warning(f"Part 3.55: VAR_COUNT/FNL_COUNT failed: {str(e)[:150]}")
    t0 = _time_step("Part 3.55 (MSA_FNL_Q + VAR_COUNT)", t0)
    return t0


def legacy_part36_classify(conn, _run, LISTING_TABLE, req, total, _time_step, t0,
                           rl_count, mixl_count, tbl_count, toc_count, untagged):
    """Part 3.6 OPT_TYPE classification + its count read. Returns
    (rl_count, mixl_count, tbl_count, toc_count, untagged, t0)."""
    # OPT_TYPE classification — evaluated top-to-bottom, first match wins.
    # Order: MIX first (catch bad options early) → RL → TBC → TBL.
    #
    #   MIX (a): low stock + no MSA + no RL_HOLD_QTY (nothing to send)
    #   MIX (b): REMOVED 2026-07-30 — poor color fill no longer forces MIX here.
    #            size_threshold / min_size_count now only drive the downstream
    #            R07 size-coverage gate (skip poor-size TBL at alloc time).
    #   RL:  (adequate stock OR RL_HOLD_QTY > 0) AND MSA_FNL_Q > 0
    #        — RL requires fresh MSA supply to top up against; an open TBL
    #          hold alone is no longer enough to land in RL.
    #   TBC: low stock, MSA or NL hold available
    #   TBL: zero stock, MSA or NL hold available
    threshold = req.stock_threshold_pct         # STK vs ACS_D gate (MIX(a)/RL/TBC)
    size_threshold = req.size_threshold         # VAR-ratio gate (MIX(b))
    default_acs = float(req.default_acs_d or 18)
    def _classify_opt_type(label="OPT_TYPE"):
        _run(conn, f"""
                UPDATE [{LISTING_TABLE}]
                SET [OPT_TYPE] = CASE
                    -- Classification universe (g = threshold × ACS_D|default_acs).
                    -- MIX(b) poor-color-fill removed 2026-07-30. L added + TBL/RL
                    -- reworked 2026-07-30 so no (STK, MSA, HOLD) combo falls through
                    -- to the ELSE (which is now an unreachable safety net).
                    --
                    -- MIX (a): below-threshold stock, no MSA, no NL hold — nothing to send
                    WHEN ISNULL([STK_TTL], 0) < {threshold} * ISNULL(NULLIF([ACS_D], 0), {default_acs})
                     AND ISNULL([MSA_FNL_Q], 0)    = 0
                     AND ISNULL([RL_HOLD_QTY], 0)  = 0
                        THEN 'MIX'
                    -- L: adequate stock, no fresh MSA, no NL hold — store already covered,
                    --    nothing to replenish. Report-only: fails the ELIG stock-gate
                    --    (MSA=0 AND HOLD=0) so it never enters the alloc working table,
                    --    exactly like MIX. NOT processed by the RL/TBC/TBL waterfall.
                    WHEN ISNULL([STK_TTL], 0) >= {threshold} * ISNULL(NULLIF([ACS_D], 0), {default_acs})
                     AND ISNULL([MSA_FNL_Q], 0)   = 0
                     AND ISNULL([RL_HOLD_QTY], 0) = 0
                        THEN 'L'
                    -- RL: adequate stock with MSA or NL hold to work against, OR a
                    --     sold-out (STK<=0) option carrying only a prior-run NL hold
                    --     (no fresh MSA) — ships by releasing the held qty.
                    WHEN (ISNULL([STK_TTL], 0) >= {threshold} * ISNULL(NULLIF([ACS_D], 0), {default_acs})
                          AND (ISNULL([MSA_FNL_Q], 0) > 0 OR ISNULL([RL_HOLD_QTY], 0) > 0))
                      OR (ISNULL([STK_TTL], 0) <= 0
                          AND ISNULL([MSA_FNL_Q], 0)   = 0
                          AND ISNULL([RL_HOLD_QTY], 0) > 0)
                        THEN 'RL'
                    -- TBC: below-threshold (but positive) stock with MSA or NL hold
                    WHEN ISNULL([STK_TTL], 0) > 0
                     AND [STK_TTL] < {threshold} * ISNULL(NULLIF([ACS_D], 0), {default_acs})
                     AND (ISNULL([MSA_FNL_Q], 0) > 0 OR ISNULL([RL_HOLD_QTY], 0) > 0)
                        THEN 'TBC'
                    -- TBL: zero/negative stock with fresh MSA supply (hold-only sold-out
                    --      handled by the RL branch above)
                    WHEN ISNULL([STK_TTL], 0) <= 0
                     AND ISNULL([MSA_FNL_Q], 0) > 0
                        THEN 'TBL'
                    ELSE 'MIX'
                END
            """)

    try:
        _classify_opt_type("Part 3.6")
        # Per-type counts (split by IS_NEW for visibility)
        type_counts = {}
        for row in conn.execute(text(
            f"SELECT [OPT_TYPE], [IS_NEW], COUNT(*) FROM [{LISTING_TABLE}] "
            f"GROUP BY [OPT_TYPE], [IS_NEW]"
        )).fetchall():
            key = (row[0] or "(null)", int(row[1]) if row[1] is not None else 0)
            type_counts[key] = row[2]
        def _sum(t):
            return type_counts.get((t, 0), 0) + type_counts.get((t, 1), 0)
        mixl_count = _sum("MIX")
        tbl_count  = _sum("TBL")
        toc_count  = _sum("TBC")
        rl_count   = _sum("RL")
        l_count    = _sum("L")
        tagged_total = mixl_count + tbl_count + toc_count + rl_count + l_count
        untagged = total - tagged_total
        logger.info(
            f"Part 3.6: OPT_TYPE tagged — "
            f"MIX={mixl_count}, L={l_count}, TBL={tbl_count}, TBC={toc_count}, RL={rl_count}, "
            f"untagged={untagged} "
            f"[IS_NEW=1 breakdown: TBL={type_counts.get(('TBL',1),0)}, "
            f"MIX={type_counts.get(('MIX',1),0)}, "
            f"L={type_counts.get(('L',1),0)}, "
            f"TBC={type_counts.get(('TBC',1),0)}, "
            f"RL={type_counts.get(('RL',1),0)}]"
        )
    except Exception as e:
        tbl_count = 0
        toc_count = 0
        logger.warning(f"Part 3.6: OPT_TYPE tagging failed: {str(e)[:150]}")

    # VAR ratio override removed — MIX(b) now catches ALL rows (IS_NEW=0
    # and IS_NEW=1) with poor color availability. The RL rule in the CASE
    # statement naturally handles adequate-stock rows since MIX(b) fires
    # first and only catches poor-ratio rows.
    t0 = _time_step("Part 3.6 (OPT_TYPE classification)", t0)
    return rl_count, mixl_count, tbl_count, toc_count, untagged, t0


# ════════════════════════════════════════════════════════════════════════════
# LST_FEWER_PASSES — builders (the old expressions, composed)
# ════════════════════════════════════════════════════════════════════════════
def _f(expr: str) -> str:
    return f"CAST({expr} AS FLOAT)"


def _when(matched: str, expr: str, col: str) -> str:
    """The old INNER JOIN UPDATE as a value: matched → expr, else unchanged."""
    return _f(f"CASE WHEN {matched} THEN {expr} ELSE L.[{col}] END")


def _split_set(part: str) -> Tuple[str, str]:
    """'L.[COL] = <expr>' (one_growth.part35_acs_sets) → (COL, expr)."""
    m = re.match(r"^\s*L\.\[([^\]]+)\]\s*=\s*(.*)$", part, re.S)
    if not m:
        raise ValueError(f"unexpected SET part: {part[:80]}")
    return m.group(1), m.group(2).strip()


def enrich_alters(table: str) -> List[str]:
    """The ALTERs of Parts 3.5 – 3.55, in the old order (→ same column order)."""
    out = [f"ALTER TABLE [{table}] ADD [{c}] FLOAT NULL" for c in PART35_COLS]
    out += [f"ALTER TABLE [{table}] ADD [{c}] FLOAT NULL" for c in sorted(set(ENRICH_MAJ + ENRICH_ART))]
    out.append(f"ALTER TABLE [{table}] ADD [RL_HOLD_QTY] FLOAT NULL DEFAULT 0")
    out.append(f"ALTER TABLE [{table}] ADD [MSA_FNL_Q] FLOAT NULL")
    out += [f"ALTER TABLE [{table}] ADD [{c}] FLOAT NULL" for c in ("VAR_COUNT", "VAR_FNL_COUNT")]
    return out


def opt_type_case(threshold, default_acs, r: Callable[[str], str]) -> str:
    """Part 3.6 CASE (first match wins) with column references from r."""
    g = f"{threshold} * ISNULL(NULLIF({r('ACS_D')}, 0), {default_acs})"
    stk, msa, hold = r("STK_TTL"), r("MSA_FNL_Q"), r("RL_HOLD_QTY")
    return (
        "CASE\n"
        f"                WHEN ISNULL({stk}, 0) < {g}\n"
        f"                 AND ISNULL({msa}, 0)    = 0\n"
        f"                 AND ISNULL({hold}, 0)  = 0\n"
        "                    THEN 'MIX'\n"
        f"                WHEN ISNULL({stk}, 0) >= {g}\n"
        f"                 AND ISNULL({msa}, 0)   = 0\n"
        f"                 AND ISNULL({hold}, 0) = 0\n"
        "                    THEN 'L'\n"
        f"                WHEN (ISNULL({stk}, 0) >= {g}\n"
        f"                      AND (ISNULL({msa}, 0) > 0 OR ISNULL({hold}, 0) > 0))\n"
        f"                  OR (ISNULL({stk}, 0) <= 0\n"
        f"                      AND ISNULL({msa}, 0)   = 0\n"
        f"                      AND ISNULL({hold}, 0) > 0)\n"
        "                    THEN 'RL'\n"
        f"                WHEN ISNULL({stk}, 0) > 0\n"
        f"                 AND {stk} < {g}\n"
        f"                 AND (ISNULL({msa}, 0) > 0 OR ISNULL({hold}, 0) > 0)\n"
        "                    THEN 'TBC'\n"
        f"                WHEN ISNULL({stk}, 0) <= 0\n"
        f"                 AND ISNULL({msa}, 0) > 0\n"
        "                    THEN 'TBL'\n"
        "                ELSE 'MIX'\n"
        "            END"
    )


def plan_fewer_passes(conn, table: str, *, req, one_growth_on: bool, central_pool: bool,
                      msa_rdc_col: str, msa_rdc_filter: str, mc_where: str,
                      table_exists, get_columns) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Look up what Parts 3.5 – 3.6 look up today and decide every piece the
    same way. (plan, None), or (None, reason) when one pass would not give
    the old result."""
    joins: List[str] = []
    x1: Dict[str, str] = {}
    x2: Dict[str, str] = {}
    x3: Dict[str, str] = {}
    logs: List[Tuple[str, str]] = []
    params: Dict[str, Any] = {}
    steps: List[str] = []

    def put(layer: Dict[str, str], col: str, expr: str) -> None:
        if col in layer:
            raise ValueError(f"{col} written twice in one layer")
        layer[col] = expr

    # Part 3.5 + 3.5a step 1 — ARS_CALC_ST_MAJ_CAT (C), one join for both
    if table_exists(conn, CALC_MAJ):
        calc_cols = get_columns(conn, CALC_MAJ)
        acs_src = "ACS_D" if "ACS_D" in calc_cols else ("DPN" if "DPN" in calc_cols else None)
        alc_src = "ALC_D" if "ALC_D" in calc_cols else ("SAL_D" if "SAL_D" in calc_cols else None)
        upd_parts: List[str] = []
        if acs_src:
            upd_parts.extend(one_growth.part35_acs_sets(acs_src, calc_cols, one_growth_on))
        if alc_src:
            upd_parts.append(f"L.[ALC_D] = TRY_CAST(C.[{alc_src}] AS FLOAT)")
        maj_upd = [f"L.[{c}] = TRY_CAST(C.[{c}] AS FLOAT)" for c in ENRICH_MAJ if c in calc_cols]
        if upd_parts or maj_upd:
            joins.append(f"LEFT JOIN [{CALC_MAJ}] C WITH (NOLOCK)\n"
                         f"            ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]")
            for part in upd_parts + maj_upd:
                col, expr = _split_set(part)
                put(x1, col, _when("C.[ST_CD] IS NOT NULL", expr, col))
        if upd_parts:
            steps.append("3.5 ACS_D/ALC_D")
            logs.append(("info", "Part 3.5: ACS_D, ALC_D from ARS_CALC_ST_MAJ_CAT"
                         + (" | one growth number ON: ACS_D = ACS_D × DISP_GR_DGR (original in ACS_D_BASE)"
                            if one_growth_on and one_growth.GR_COL in {c.upper() for c in calc_cols}
                            else (" | one growth number ON but ARS_CALC_ST_MAJ_CAT has no "
                                  "DISP_GR_DGR — ACS_D not grown" if one_growth_on else ""))))
        if maj_upd:
            steps.append("3.5a ST_MAJ_CAT")
            logs.append(("info", f"Part 3.5a: {[c for c in ENRICH_MAJ if c in calc_cols]} from ARS_CALC_ST_MAJ_CAT"))

    # Part 3.5a step 2 — ARS_CALC_ST_ART cascade (A) over the step-1 values
    if table_exists(conn, CALC_ART):
        art_cols = get_columns(conn, CALC_ART)
        art_set = [c for c in ENRICH_ART if c in art_cols]
        if art_set:
            art_join = "L.[WERKS] = A.[ST_CD] AND L.[MAJ_CAT] = A.[MAJ_CAT]"
            if "GEN_ART_NUMBER" in art_cols:
                art_join += " AND L.[GEN_ART_NUMBER] = A.[GEN_ART_NUMBER]"
            if "CLR" in art_cols:
                art_join += " AND L.[CLR] = A.[CLR]"
            joins.append(f"LEFT JOIN [{CALC_ART}] A WITH (NOLOCK) ON {art_join}")
            for c in art_set:
                prev = f"X1.[{c}]" if c in x1 else f"L.[{c}]"
                put(x2, c, _f(
                    f"CASE WHEN A.[{c}] IS NOT NULL "
                    f"AND LTRIM(RTRIM(CAST(A.[{c}] AS NVARCHAR(50)))) NOT IN ('', '0') "
                    f"THEN TRY_CAST(A.[{c}] AS FLOAT) ELSE {prev} END"))
            steps.append("3.5a ST_ART")
            logs.append(("info", f"Part 3.5a: {art_set} cascaded from ARS_CALC_ST_ART"))

    # Part 3.5a floor — CLR 'A' / 'A_MIX' I_ROD floor (rule LST_IROD_AMIX_FLOOR)
    _irod_floor = rule_value('LST_IROD_AMIX_FLOOR', None)
    if _irod_floor:
        _irod_floor = int(_irod_floor)
        prev = (f"X2.[I_ROD]" if "I_ROD" in x2 else f"X1.[I_ROD]" if "I_ROD" in x1 else "L.[I_ROD]")
        put(x3, "I_ROD", _f(
            f"CASE WHEN UPPER(LTRIM(RTRIM(L.[CLR]))) IN ('A', 'A_MIX') "
            f"AND ISNULL(TRY_CAST({prev} AS FLOAT), 0) < {_irod_floor} "
            f"THEN {_irod_floor} ELSE {prev} END"))
        steps.append("3.5a I_ROD floor")
        logs.append(("info", f"Part 3.5a: I_ROD floored to {_irod_floor} (MAX semantics) for CLR in ('A','A_MIX')"))
    else:
        logs.append(("info", "Part 3.5a: LST_IROD_AMIX_FLOOR inactive — no A/A_MIX I_ROD floor applied"))

    # Part 3.5b — AUTO_GEN_ART_SALE from MASTER_GEN_ART_SALE.SAL_PD (GS)
    if table_exists(conn, SALE_TABLE):
        if "SAL_PD" in get_columns(conn, SALE_TABLE):
            joins.append(f"LEFT JOIN [{SALE_TABLE}] GS WITH (NOLOCK)\n"
                         f"            ON  L.[WERKS]          = GS.[ST_CD]\n"
                         f"            AND L.[MAJ_CAT]        = GS.[MAJ_CAT]\n"
                         f"            AND L.[GEN_ART_NUMBER] = GS.[GEN_ART_NUMBER]\n"
                         f"            AND L.[CLR]            = GS.[CLR]")
            put(x1, "AUTO_GEN_ART_SALE", _when("GS.[ST_CD] IS NOT NULL", "TRY_CAST(GS.[SAL_PD] AS FLOAT)",
                                               "AUTO_GEN_ART_SALE"))
            steps.append("3.5b AUTO_GEN_ART_SALE")
            logs.append(("info", "Part 3.5b: AUTO_GEN_ART_SALE from MASTER_GEN_ART_SALE.SAL_PD"))
        else:
            logs.append(("warning", "Part 3.5b: MASTER_GEN_ART_SALE.SAL_PD not yet computed — run Contribution calc pipeline"))

    # Part 3.5c — AGE from MASTER_GEN_ART_AGE (GA)
    if table_exists(conn, AGE_TABLE):
        age_cols = get_columns(conn, AGE_TABLE)
        missing = {"ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "AGE"} - set(age_cols)
        if not missing:
            joins.append(f"LEFT JOIN [{AGE_TABLE}] GA WITH (NOLOCK)\n"
                         f"            ON  L.[WERKS]          = GA.[ST_CD]\n"
                         f"            AND L.[MAJ_CAT]        = GA.[MAJ_CAT]\n"
                         f"            AND L.[GEN_ART_NUMBER] = GA.[GEN_ART_NUMBER]\n"
                         f"            AND L.[CLR]            = GA.[CLR]")
            put(x1, "AGE", _when("GA.[ST_CD] IS NOT NULL", "TRY_CAST(GA.[AGE] AS FLOAT)", "AGE"))
            steps.append("3.5c AGE")
            logs.append(("info", "Part 3.5c: AGE from MASTER_GEN_ART_AGE (ST_CD+MAJ_CAT+GEN_ART_NUMBER+CLR)"))
        else:
            logs.append(("warning", f"Part 3.5c: MASTER_GEN_ART_AGE missing columns: {missing}"))
    else:
        logs.append(("warning", "Part 3.5c: MASTER_GEN_ART_AGE table not found — AGE will remain NULL"))

    # Part 3.54 — RL_HOLD_QTY from the open holds (H), pool-scoped (FS-09)
    hold = False
    if table_exists(conn, HOLD_TABLE):
        _ht_has_type = "ALLOC_TYPE" in {c.upper() for c in get_columns(conn, HOLD_TABLE)}
        _ht_type_filter = (
            "\n                          AND   ([ALLOC_TYPE] = :pool_alloc_type "
            "OR ISNULL([ALLOC_TYPE],'') = '')"
            if _ht_has_type else ""
        )
        if _ht_has_type:
            params["pool_alloc_type"] = req.alloc_type
        joins.append(f"""LEFT JOIN (
                SELECT  [WERKS],
                        [MAJ_CAT],
                        [GEN_ART_NUMBER],
                        ISNULL([CLR],'') AS [CLR],
                        SUM([HOLD_REM])  AS [HOLD_REM_OPT]
                FROM    [{HOLD_TABLE}]
                WHERE   ISNULL([IS_CLOSED], 0) = 0
                  AND   ISNULL([HOLD_REM],  0) > 0{_ht_type_filter}
                GROUP BY [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], ISNULL([CLR],'')
            ) H
              ON  L.[WERKS]                              = H.[WERKS]
              AND L.[MAJ_CAT]                            = H.[MAJ_CAT]
              AND TRY_CAST(L.[GEN_ART_NUMBER] AS BIGINT) = H.[GEN_ART_NUMBER]
              AND ISNULL(L.[CLR],'')                     = H.[CLR]
              AND H.[HOLD_REM_OPT] > 0""")
        put(x1, "RL_HOLD_QTY", _when("H.[WERKS] IS NOT NULL", "H.[HOLD_REM_OPT]", "RL_HOLD_QTY"))
        steps.append("3.54 RL_HOLD_QTY")
        hold = True
    else:
        logs.append(("info", "Part 3.54: ARS_NL_TBL_HOLD_TRACKING not found — RL_HOLD_QTY stays 0"))

    # Part 3.55 — MSA_FNL_Q (M), typed pool rows
    _mtype_filter = ""
    if 'ALLOC_TYPE' in get_columns(conn, req.msa_table):
        _mtype_filter = " AND ISNULL([ALLOC_TYPE],'FRESH') = :pool_alloc_type"
    if table_exists(conn, req.msa_table):
        _pre_msa_cols = get_columns(conn, req.msa_table)
        if "FNL_Q" in _pre_msa_cols:
            _has_msa_rdc = msa_rdc_col in _pre_msa_cols
            _rdc_select = "" if central_pool else (
                f", LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(50)))) AS MSA_RDC" if _has_msa_rdc else "")
            _rdc_group = "" if central_pool else (
                f", LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(50))))" if _has_msa_rdc else "")
            _rdc_join = "" if central_pool else (
                "AND L.[RDC] = M.[MSA_RDC]" if _has_msa_rdc and req.rdc_mode == "own" else "")
            if _rdc_select and not _rdc_join:
                return None, ("RDC mode keeps one MSA row per RDC with no RDC join "
                              "(Cross) — the old UPDATE picks one of them arbitrarily")
            if _mtype_filter:
                params["pool_alloc_type"] = req.alloc_type
            joins.append(f"""LEFT JOIN (
                SELECT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')}
                       {_rdc_select},
                       SUM(TRY_CAST([FNL_Q] AS FLOAT)) AS FNL_Q
                FROM [{req.msa_table}]
                WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{msa_rdc_filter}{_mtype_filter}
                GROUP BY {_msa_expr('MAJ_CAT')}, {_msa_expr('GEN_ART_NUMBER')}, {_msa_expr('CLR')}{_rdc_group}
            ) M ON L.[MAJ_CAT] = M.[MAJ_CAT]
                AND L.[GEN_ART_NUMBER] = M.[GEN_ART_NUMBER]
                AND L.[CLR] = M.[CLR] {_rdc_join}""")
            put(x1, "MSA_FNL_Q", _when("M.[MAJ_CAT] IS NOT NULL", "TRY_CAST(M.[FNL_Q] AS FLOAT)", "MSA_FNL_Q"))
            steps.append("3.55 MSA_FNL_Q")
            logs.append(("info", f"Part 3.55: MSA_FNL_Q = {req.alloc_type} typed rows from {req.msa_table}"))

    # Part 3.55 — VAR_COUNT + VAR_FNL_COUNT (V), same RDC rule as MSA_FNL_Q
    if table_exists(conn, VAR_TABLE):
        var_cols = get_columns(conn, VAR_TABLE)
        if all(c in var_cols for c in ["MAJ_CAT", "GEN_ART_NUMBER", "CLR"]):
            has_fnl = "FNL_Q" in var_cols
            has_var_rdc = "RDC" in var_cols
            has_var_art = "ARTICLE_NUMBER" in var_cols
            vrdc_select = "" if central_pool else (
                f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50)))) AS MSA_RDC" if has_var_rdc else "")
            vrdc_group = "" if central_pool else (
                f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50))))" if has_var_rdc else "")
            vrdc_join = "" if central_pool else (
                "AND L.[RDC] = V.[MSA_RDC]" if has_var_rdc and req.rdc_mode == "own" else "")
            var_rdc_where = msa_rdc_filter.replace(f"[{msa_rdc_col}]", "[RDC]") if has_var_rdc else ""
            _var_type_where = ""
            if 'ALLOC_TYPE' in var_cols:
                _var_type_where = " AND ISNULL([ALLOC_TYPE],'FRESH') = :pool_alloc_type"
            if has_fnl:
                fnl_expr = (", SUM(CASE WHEN TRY_CAST([FNL_Q] AS FLOAT) > 0 "
                            "THEN 1 ELSE 0 END) AS fnl_cnt")
            else:
                fnl_expr = ", 0 AS fnl_cnt"
            _sz_key = ("SZ" if "SZ" in var_cols
                       else ("ARTICLE_NUMBER" if has_var_art else None))
            _club_var = central_pool and _sz_key is not None
            if central_pool and not _club_var:
                logs.append(("warning",
                             "Part 3.55: ARS_MSA_MSA_VAR_ART has neither SZ nor "
                             "ARTICLE_NUMBER — cannot club VAR_COUNT safely; "
                             "falling back to the per-RDC shape."))
                vrdc_select = (f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50)))) AS MSA_RDC"
                               if has_var_rdc else "")
                vrdc_group = (f", LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(50))))"
                              if has_var_rdc else "")
            if vrdc_select and not vrdc_join:
                return None, ("RDC mode keeps one ARS_MSA_VAR_ART row per RDC with no RDC "
                              "join — the old UPDATE picks one of them arbitrarily")
            if _club_var:
                _sz_expr = f"LTRIM(RTRIM(CAST([{_sz_key}] AS NVARCHAR(100))))"
                _inner_fnl = ("SUM(TRY_CAST([FNL_Q] AS FLOAT))" if has_fnl else "0")
                var_inner = f"""
                SELECT Z.[MAJ_CAT], Z.[GEN_ART_NUMBER], Z.[CLR],
                       COUNT(*) AS var_cnt,
                       SUM(CASE WHEN Z.SZ_FNL > 0 THEN 1 ELSE 0 END) AS fnl_cnt
                FROM (
                    SELECT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')},
                           {_sz_expr} AS SZ_K,
                           {_inner_fnl} AS SZ_FNL
                    FROM [{VAR_TABLE}]
                    WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{mc_where}{var_rdc_where}{_var_type_where}
                    GROUP BY {_msa_expr('MAJ_CAT')}, {_msa_expr('GEN_ART_NUMBER')}, {_msa_expr('CLR')}, {_sz_expr}
                ) Z
                GROUP BY Z.[MAJ_CAT], Z.[GEN_ART_NUMBER], Z.[CLR]"""
            else:
                var_inner = f"""
                SELECT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')}
                       {vrdc_select},
                       COUNT(*) AS var_cnt{fnl_expr}
                FROM [{VAR_TABLE}]
                WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{mc_where}{var_rdc_where}{_var_type_where}
                GROUP BY {_msa_expr('MAJ_CAT')}, {_msa_expr('GEN_ART_NUMBER')}, {_msa_expr('CLR')}{vrdc_group}"""
            if _var_type_where:
                params["pool_alloc_type"] = req.alloc_type
            joins.append(f"""LEFT JOIN ({var_inner}
            ) V ON L.[MAJ_CAT] = V.[MAJ_CAT]
                AND L.[GEN_ART_NUMBER] = V.[GEN_ART_NUMBER]
                AND L.[CLR] = V.[CLR] {vrdc_join}""")
            put(x1, "VAR_COUNT", _when("V.[MAJ_CAT] IS NOT NULL", "V.var_cnt", "VAR_COUNT"))
            put(x1, "VAR_FNL_COUNT", _when("V.[MAJ_CAT] IS NOT NULL", "V.fnl_cnt", "VAR_FNL_COUNT"))
            steps.append("3.55 VAR_COUNT")
            logs.append(("info", f"Part 3.55: VAR_COUNT + VAR_FNL_COUNT from ARS_MSA_VAR_ART"
                                 f"{' (typed ' + req.alloc_type + ')' if _var_type_where else ''}"))

    # Part 3.6 — OPT_TYPE over the values written above (X1), STK_TTL as is
    def r_class(c: str) -> str:
        return f"X1.[{c}]" if c in x1 else f"L.[{c}]"

    threshold = req.stock_threshold_pct
    default_acs = float(req.default_acs_d or 18)
    opt_type = opt_type_case(threshold, default_acs, r_class)
    steps.append("3.6 OPT_TYPE")

    final: Dict[str, str] = {}
    for layer, alias in ((x1, "X1"), (x2, "X2"), (x3, "X3")):
        for c in layer:
            final[c] = f"{alias}.[{c}]"
    final["OPT_TYPE"] = "X4.[OPT_TYPE]"
    return {"joins": joins, "x1": x1, "x2": x2, "x3": x3, "opt_type": opt_type,
            "final": final, "params": params, "logs": logs, "steps": steps,
            "hold": hold}, None


def fewer_passes_sql(plan: Dict[str, Any], table: str) -> str:
    """The one UPDATE of Parts 3.5 – 3.6 (no WHERE: OPT_TYPE is set on every
    row, as the old classification did)."""
    sets = ",\n            ".join(f"L.[{c}] = {ref}" for c, ref in plan["final"].items())
    applies = []
    for layer, alias in ((plan["x1"], "X1"), (plan["x2"], "X2"), (plan["x3"], "X3")):
        if layer:
            cols = ",\n                   ".join(f"{expr} AS [{c}]" for c, expr in layer.items())
            applies.append(f"CROSS APPLY (SELECT {cols}) {alias}")
    applies.append(f"CROSS APPLY (SELECT {plan['opt_type']} AS [OPT_TYPE]) X4")
    joins = "\n        ".join(plan["joins"])
    # HASH JOIN: every listing row is read once, the sources have no unique
    # key and the MSA / VAR aggregates join on expressions. Left to itself
    # the optimizer under-estimates them and picks nested loops over a table
    # spool (each listing row scans the whole aggregate) — 284 s instead of
    # 9.5 s on 500k rows (SQL Express, 2026-12-14). Physical only.
    hint = "        OPTION (HASH JOIN)\n" if plan["joins"] else ""
    return (f"\n        UPDATE L SET {sets}\n"
            f"        FROM [{table}] L\n"
            f"        {joins}\n"
            f"        " + "\n        ".join(applies) + "\n" + hint)


def fewer_passes_diag_sql(table: str) -> str:
    """One read for every count the old steps logged: rows per (OPT_TYPE,
    IS_NEW), RL_HOLD_QTY rows > 0 and the RL_HOLD_QTY total."""
    return (f"SELECT [OPT_TYPE], [IS_NEW], COUNT(*), "
            f"SUM(CASE WHEN ISNULL([RL_HOLD_QTY],0) > 0 THEN 1 ELSE 0 END), "
            f"SUM(ISNULL([RL_HOLD_QTY],0)) "
            f"FROM [{table}] GROUP BY [OPT_TYPE], [IS_NEW]")


def counts_from_diag(rows, total: int) -> Dict[str, Any]:
    """The counts the old Part 3.54 / 3.6 / 3.7 reads gave, from one read."""
    type_counts: Dict[Tuple[str, int], int] = {}
    hq_cnt, hq_sum, mix_rows = 0, 0.0, 0
    for row in rows:
        key = (row[0] or "(null)", int(row[1]) if row[1] is not None else 0)
        type_counts[key] = row[2]
        hq_cnt += int(row[3] or 0)
        hq_sum += float(row[4] or 0)
        if row[0] == "MIX":
            mix_rows += int(row[2] or 0)

    def _sum(t):
        return type_counts.get((t, 0), 0) + type_counts.get((t, 1), 0)

    out = {t: _sum(t) for t in OPT_TYPES}
    out["untagged"] = total - sum(out[t] for t in OPT_TYPES)
    out["type_counts"] = type_counts
    out["hold_rows"], out["hold_qty"] = hq_cnt, hq_sum
    out["mix_before"] = mix_rows          # Part 3.7's COUNT(*) WHERE OPT_TYPE = 'MIX'
    return out


def run_fewer_passes(conn, run: Callable[..., Any], table: str, *, req, one_growth_on: bool,
                     central_pool: bool, msa_rdc_col: str, msa_rdc_filter: str, mc_where: str,
                     table_exists, get_columns, column_types, total: int) -> Optional[Dict[str, Any]]:
    """Plan → the old ALTERs → ONE UPDATE → one read. Returns the counts, or
    None when one pass is refused or fails (the caller then runs
    legacy_part35_to_355 + legacy_part36_classify, which give the same table
    whether or not the one pass got written).

    column_types(conn, table) → {COLUMN: data_type}: every column the pass
    writes must be FLOAT after the ALTERs (they make it so unless the column
    came earlier, e.g. from a grid). The layers hand values on as FLOAT, the
    old steps re-read the stored value — equal only for a FLOAT column."""
    try:
        plan, block = plan_fewer_passes(
            conn, table, req=req, one_growth_on=one_growth_on, central_pool=central_pool,
            msa_rdc_col=msa_rdc_col, msa_rdc_filter=msa_rdc_filter, mc_where=mc_where,
            table_exists=table_exists, get_columns=get_columns)
    except Exception as e:
        plan, block = None, f"planning failed: {str(e)[:150]}"
    if block:
        logger.warning(f"Part 3.5–3.6: one pass not possible ({block}) — per-step updates")
        return None
    for sql in enrich_alters(table):
        try:
            run(conn, sql)
        except Exception:
            pass  # column exists
    try:
        types = column_types(conn, table)
        not_float = [c for c in plan["final"] if c != "OPT_TYPE" and types.get(c.upper()) != "float"]
    except Exception as e:
        not_float = [f"column types unreadable: {str(e)[:150]}"]
    if not_float:
        logger.warning(f"Part 3.5–3.6: one pass not possible (not FLOAT: {not_float}) — per-step updates")
        try:
            conn.rollback()
        except Exception:
            pass
        return None
    try:
        run(conn, fewer_passes_sql(plan, table), plan["params"] or None)
        rows = conn.execute(text(fewer_passes_diag_sql(table))).fetchall()
    except Exception as e:
        logger.warning(f"Part 3.5–3.6: one pass failed ({str(e)[:200]}) — per-step updates")
        try:
            conn.rollback()
        except Exception:
            pass
        return None
    out = counts_from_diag(rows, total)
    for level, msg in plan["logs"]:
        getattr(logger, level)(f"{msg} [one pass]")
    if plan["hold"]:
        logger.info(
            f"Part 3.54: RL_HOLD_QTY from ARS_NL_TBL_HOLD_TRACKING — "
            f"{out['hold_rows']} rows populated, total qty {float(out['hold_qty']):.0f} [one pass]")
    tc = out["type_counts"]
    logger.info(
        f"Part 3.6: OPT_TYPE tagged — "
        f"MIX={out['MIX']}, L={out['L']}, TBL={out['TBL']}, TBC={out['TBC']}, RL={out['RL']}, "
        f"untagged={out['untagged']} "
        f"[IS_NEW=1 breakdown: TBL={tc.get(('TBL', 1), 0)}, "
        f"MIX={tc.get(('MIX', 1), 0)}, "
        f"L={tc.get(('L', 1), 0)}, "
        f"TBC={tc.get(('TBC', 1), 0)}, "
        f"RL={tc.get(('RL', 1), 0)}] [one pass]")
    logger.info(f"Part 3.5–3.6: one UPDATE for {', '.join(plan['steps'])} (rule {RULE_FEWER_PASSES})")
    return out


# ════════════════════════════════════════════════════════════════════════════
# LST_LISTING_CX — clustered option key + statistics before Part 4
# ════════════════════════════════════════════════════════════════════════════
def cx_index_sql(table: str) -> str:
    return (f"CREATE CLUSTERED INDEX CX_{table}_OPTKEY ON [{table}]"
            f"([WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR])")


def nc_index_sql(table: str) -> List[str]:
    """Part 2.5's nonclustered indexes, as listing.py makes them today."""
    return [
        f"CREATE NONCLUSTERED INDEX IX_{table}_WERKS_MJ ON [{table}]([WERKS], [MAJ_CAT]) INCLUDE ([GEN_ART_NUMBER], [CLR], [STK_TTL])",
        f"CREATE NONCLUSTERED INDEX IX_{table}_GENART ON [{table}]([GEN_ART_NUMBER]) INCLUDE ([WERKS], [MAJ_CAT], [CLR])",
        f"CREATE NONCLUSTERED INDEX IX_{table}_OPTKEY ON [{table}]([WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR])",
    ]


def create_listing_indexes_cx(conn, run: Callable[..., Any], table: str) -> str:
    """Part 2.5 with LST_LISTING_CX: the option key as the CLUSTERED index
    first (the nonclustered ones are then built once, on the final row
    locator), then IX_WERKS_MJ and IX_GENART. IX_OPTKEY is left out (same key
    as the clustered index). A failed clustered build → the three
    nonclustered indexes of today. Returns 'clustered' or 'heap'."""
    mode = "clustered"
    try:
        run(conn, cx_index_sql(table))
    except Exception as e:
        logger.warning(f"Part 2.5: clustered option key on {table} failed ({str(e)[:200]}) "
                       f"— heap + nonclustered option key as before")
        try:
            conn.rollback()
        except Exception:
            pass
        mode = "heap"
    werks_mj, genart, optkey = nc_index_sql(table)
    for sql in ([werks_mj, genart] if mode == "clustered" else [werks_mj, genart, optkey]):
        try:
            run(conn, sql)
        except Exception:
            pass
    return mode


def stats_sql(table: str) -> str:
    return f"UPDATE STATISTICS [{table}]"


def refresh_stats(conn, run: Callable[..., Any], table: str) -> bool:
    """UPDATE STATISTICS before Part 4 (default sample). Never stops a run."""
    try:
        run(conn, stats_sql(table))
        return True
    except Exception as e:
        logger.warning(f"Part 3.8: UPDATE STATISTICS on {table} failed ({str(e)[:200]})")
        try:
            conn.rollback()
        except Exception:
            pass
        return False
