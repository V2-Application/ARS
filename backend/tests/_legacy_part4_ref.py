"""
Verbatim reference of Listing Parts 4a–4d as they were before FS-LAR-22/23
(main @ 64dae21, backend/app/api/v1/endpoints/listing.py:2325-2391 and
2395-2740), GENERATED from that source — do not edit by hand.

Only these substitutions were made, so the code can run against session
temp tables in tests:
  * the ARS_GRID_BUILDER opt-sale lookup  → parameter opt_grid_name
  * the MANUAL_DENSITY source table list  → parameter md_sources
  * the SEG source view list              → parameter seg_sources
  * _time_step / step_timings             → parameters (no-ops by default)
"""
import json  # noqa: F401
import time

from loguru import logger
from sqlalchemy import text


def legacy_part4a(conn, _run, LISTING_TABLE, grid_rows, listing_direct_cols, src_cols,
                  _table_exists, _get_columns, step_timings=None):
    step_timings = step_timings if step_timings is not None else []
    mapped_grids = []
    for grow in grid_rows:
        gname, gtable = grow[0], grow[1]
        try:
            ghier = json.loads(grow[2]) if isinstance(grow[2], str) else grow[2]
        except Exception:
            continue
        if not _table_exists(conn, gtable):
            continue

        gcols = _get_columns(conn, gtable)
        available = [c for c in src_cols if c in gcols]
        if not available:
            continue

        # Build join: hierarchy cols from listing directly (MP cols now
        # pre-populated onto listing in pre-resolve step, so always direct)
        join_parts = []
        can_join = True
        for hc in ghier:
            hcu = hc.upper()
            if hcu in listing_direct_cols:
                # Both sides are BIGINT → no TRY_CAST needed (preserves index seek)
                join_parts.append(f"L.[{hcu}] = G.[{hc}]")
            else:
                can_join = False
                break

        if not can_join:
            logger.info(f"Part 4: {gname} skipped — {ghier} not resolvable")
            continue

        join_sql = " AND ".join(join_parts)

        # Prefix: MJ_RNG_SEG→RNG_SEG, MJ_CLR→CLR, MJ→MJ
        prefix = gname.upper()
        if prefix.startswith("MJ_"):
            prefix = prefix[3:]

        col_map = {}
        for c in available:
            new_col = f"{prefix}_{c}"
            col_map[new_col] = c
            try:
                _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{new_col}] FLOAT NULL")
            except Exception:
                pass

        set_parts = ", ".join(f"L.[{nc}] = TRY_CAST(G.[{oc}] AS FLOAT)" for nc, oc in col_map.items())

        update_sql = f"""
            UPDATE L SET {set_parts}
            FROM [{LISTING_TABLE}] L
            INNER JOIN [{gtable}] G WITH (NOLOCK) ON {join_sql}
        """

        g_t0 = time.time()
        try:
            _run(conn, update_sql)
            dt = round(time.time() - g_t0, 1)
            mapped_grids.append(gname)
            logger.info(f"Part 4: {gname} → {list(col_map.keys())} [direct, join on {ghier}] — {dt}s")
            step_timings.append({"step": f"Part 4 [{gname}]", "seconds": dt})
        except Exception as e:
            dt = round(time.time() - g_t0, 1)
            logger.warning(f"Part 4: {gname} failed in {dt}s: {str(e)[:200]}")
            step_timings.append({"step": f"Part 4 [{gname}] FAILED", "seconds": dt})

    return mapped_grids


def legacy_part4bd(conn, _run, LISTING_TABLE, req, _table_exists, _get_columns,
                   opt_grid_name, md_sources, seg_sources, _time_step=lambda label, t0: t0, t0=0.0):
    # ── Part 4b: PER_OPT_SALE from the grid flagged use_for_opt_sale ──
    listing_cols = _get_columns(conn, LISTING_TABLE)
    has_dpn  = "ACS_D"  in listing_cols
    has_sald = "ALC_D" in listing_cols
    opt_grid_row = (opt_grid_name,) if opt_grid_name else None
    if opt_grid_row and has_dpn and has_sald:
        opt_prefix = opt_grid_row[0].upper()
        if opt_prefix.startswith("MJ_"):
            opt_prefix = opt_prefix[3:]
        opt_mbq  = f"{opt_prefix}_MBQ"
        opt_disp = f"{opt_prefix}_DISP_Q"
        if opt_mbq in listing_cols and opt_disp in listing_cols:
            if "PER_OPT_SALE" not in listing_cols:
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [PER_OPT_SALE] FLOAT NULL")
                except Exception:
                    pass
            _run(conn, f"""
                UPDATE [{LISTING_TABLE}] SET [PER_OPT_SALE] = ROUND(CASE
                    WHEN ISNULL([{opt_disp}],0) = 0 OR ISNULL([ALC_D],0) = 0 THEN 0
                    ELSE ((ISNULL([{opt_mbq}],0) - ISNULL([{opt_disp}],0))
                           / NULLIF([{opt_disp}],0) * ISNULL([ACS_D],0)) / NULLIF([ALC_D],0)
                END, 2)
            """)
            logger.info(f"Part 4b: PER_OPT_SALE from {opt_grid_row[0]}")

    t0 = _time_step("Part 4b (PER_OPT_SALE)", t0)

    # ── Part 4c: OPT_MBQ + OPT_REQ (moved here from Part 5 — needed for excess calc) ──
    listing_cols = _get_columns(conn, LISTING_TABLE)
    sale_col = None
    for c in listing_cols:
        if ("L-7" in c.upper() or "L_7" in c.upper()) and "SALE" in c.upper() and "7" in c:
            sale_col = c
            break
    if not sale_col:
        for c in listing_cols:
            if c.upper().startswith("L-7") or c.upper().startswith("L_7"):
                sale_col = c
                break

    for col in ["OPT_MBQ", "OPT_REQ", "EXCESS_STK"]:
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
        except Exception:
            pass

    # ── Part 4c pre: ACS_D override from MANUAL_DENSITY (article-level) ──
    # If MANUAL_DENSITY > 0 at OPT grain, override ACS_D for that OPT.
    # Try ARS_CALC_ST_ART first (rebuilt in full mode), then fall back
    # to Master_ALC_INPUT_ST_ART directly (works even in listing-only mode).
    # Also handles legacy column name MANUAL_MBQ (before migration).
    _dpn_override_done = False
    for _src_tbl in md_sources:
        if _dpn_override_done or not _table_exists(conn, _src_tbl):
            continue
        _src_cols = _get_columns(conn, _src_tbl)
        # Find the column: MANUAL_DENSITY (new) or MANUAL_MBQ (legacy)
        _md_col = "MANUAL_DENSITY" if "MANUAL_DENSITY" in _src_cols else (
                  "MANUAL_MBQ" if "MANUAL_MBQ" in _src_cols else None)
        if not _md_col:
            continue
        # Build join: WERKS=ST_CD + MAJ_CAT [+ GEN_ART_NUMBER] [+ CLR]
        _art_join = "L.[WERKS] = A.[ST_CD] AND L.[MAJ_CAT] = A.[MAJ_CAT]"
        # Article key: GEN_ART_NUMBER or 10_DIGIT or ART_NUMBER
        _art_key = next((c for c in ["GEN_ART_NUMBER", "10_DIGIT", "ART_NUMBER", "ARTICLE_NUMBER"] if c in _src_cols), None)
        if _art_key:
            if _art_key == "GEN_ART_NUMBER":
                _art_join += f" AND L.[GEN_ART_NUMBER] = A.[{_art_key}]"
            else:
                _art_join += f" AND L.[GEN_ART_NUMBER] = TRY_CAST(TRY_CAST(A.[{_art_key}] AS FLOAT) AS BIGINT)"
        if "CLR" in _src_cols:
            _art_join += " AND L.[CLR] = A.[CLR]"
        try:
            _run(conn, f"""
                UPDATE L SET L.[ACS_D] = TRY_CAST(A.[{_md_col}] AS FLOAT)
                FROM [{LISTING_TABLE}] L
                INNER JOIN [{_src_tbl}] A WITH (NOLOCK) ON {_art_join}
                WHERE ISNULL(TRY_CAST(A.[{_md_col}] AS FLOAT), 0) > 0
            """)
            _cnt = conn.execute(text(
                f"SELECT COUNT(*) FROM [{LISTING_TABLE}] L "
                f"INNER JOIN [{_src_tbl}] A WITH (NOLOCK) ON {_art_join} "
                f"WHERE ISNULL(TRY_CAST(A.[{_md_col}] AS FLOAT), 0) > 0"
            )).scalar() or 0
            logger.info(f"Part 4c: ACS_D overridden by {_src_tbl}.{_md_col} for {_cnt} rows")
            _dpn_override_done = True
        except Exception as e:
            logger.warning(f"Part 4c: {_src_tbl}.{_md_col} → ACS_D override failed: {str(e)[:150]}")

    listing_cols = _get_columns(conn, LISTING_TABLE)
    has_auto    = "AUTO_GEN_ART_SALE" in listing_cols
    has_age     = "AGE" in listing_cols
    has_per_opt = "PER_OPT_SALE" in listing_cols
    if sale_col and "ACS_D" in listing_cols:
        l7_daily   = f"(ISNULL(TRY_CAST([{sale_col}] AS FLOAT), 0) / 7.0)"
        auto_daily = "ISNULL([AUTO_GEN_ART_SALE], 0)" if has_auto else "0"
        per_opt    = "ISNULL([PER_OPT_SALE], 0)"    if has_per_opt else "0"

        def _sql_max(*exprs):
            values = ", ".join(f"({e})" for e in exprs)
            return f"(SELECT MAX(v) FROM (VALUES {values}) T(v))"

        default_rate = _sql_max(l7_daily, auto_daily) if has_auto else l7_daily
        new_rate = _sql_max(per_opt, l7_daily, auto_daily)

        # Use "new article" rate (includes PER_OPT_SALE) when:
        #   AGE < threshold  OR  AGE is NULL/blank/0 (unknown = treat as new)
        # Effective AGE = 0 (treat as new) when STK_TTL<=0 AND L-7 sale<=0
        # (no stock + no recent sale → fresh / about-to-dispatch OPT).
        if has_age:
            eff_age = (
                "CASE "
                f"WHEN ISNULL([STK_TTL], 0) <= 0 AND ISNULL(TRY_CAST([{sale_col}] AS FLOAT), 0) <= 0 THEN 0 "
                "ELSE ISNULL([AGE], 0) "
                "END"
            )
            rate_expr = (
                f"CASE WHEN ({eff_age}) < {int(req.age_threshold)} "
                f"THEN {new_rate} ELSE {default_rate} END"
            )
        else:
            rate_expr = new_rate
            eff_age = None  # used by MAX_DAILY_SALE branching below

        # OPT_MBQ = ACS_D + rate × ALC_D
        _run(conn, f"""
            UPDATE [{LISTING_TABLE}]
            SET [OPT_MBQ] = ROUND(ISNULL([ACS_D], 0) + ({rate_expr}) * ISNULL([ALC_D], 0), 0)
        """)
        # OPT_REQ = MAX(0, OPT_MBQ - STK_TTL)
        _run(conn, f"""
            UPDATE [{LISTING_TABLE}]
            SET [OPT_REQ] = CASE
                WHEN ISNULL([OPT_MBQ], 0) - ISNULL([STK_TTL], 0) > 0
                THEN ROUND(ISNULL([OPT_MBQ], 0) - ISNULL([STK_TTL], 0), 0)
                ELSE 0 END
        """)

        # OPT_MBQ_WH = ACS_D + rate × (ALC_D + HOLD_DAYS) — "With Hold"
        # OPT_REQ_WH = MAX(0, OPT_MBQ_WH - STK_TTL)
        for col in ["OPT_MBQ_WH", "OPT_REQ_WH"]:
            try:
                _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
            except Exception:
                pass
        # HOLD_DAYS applies ONLY to OPT_TYPE='TBL' (zero-stock + MSA available —
        # the dispatch warrants a one-shot warehouse buffer alongside the display
        # set, regardless of whether the article is new or an existing one that
        # depleted to zero).  For RL/TBC/MIX rows, OPT_MBQ_WH = OPT_MBQ (no hold).
        hold = int(req.hold_days or 0)
        _run(conn, f"""
            UPDATE [{LISTING_TABLE}]
            SET [OPT_MBQ_WH] = ROUND(ISNULL([ACS_D], 0) + ({rate_expr})
                * (ISNULL([ALC_D], 0) + CASE WHEN ISNULL([OPT_TYPE], '') = 'TBL' THEN {hold} ELSE 0 END), 0)
        """)

        # ── FS-05: hold-suppression source layer ────────────────────
        # suppress(row) = (skip_hold_upc AND ST_STATUS='UPC')
        #              OR (NOT apply_hold_seg_app AND SEG='APP')
        #              OR (NOT apply_hold_seg_gm  AND SEG='GM')
        # Suppressed rows never receive the TBL hold-days uplift:
        # OPT_MBQ_WH = OPT_MBQ, so the OPT_REQ_WH computed below mirrors
        # OPT_REQ automatically — the option is budgeted like RL/TBC
        # from the start (BR-10). NULL ST_STATUS/SEG never suppresses
        # (E-04). Runs between the OPT_MBQ_WH and OPT_REQ_WH updates by
        # design.
        _suppress_parts = []
        if req.skip_hold_upc:
            _suppress_parts.append(
                "UPPER(LTRIM(RTRIM(CAST(ISNULL([ST_STATUS],'') "
                "AS NVARCHAR(50))))) = 'UPC'")
        if not req.apply_hold_seg_app:
            _suppress_parts.append(
                "UPPER(LTRIM(RTRIM(CAST(ISNULL([SEG],'') "
                "AS NVARCHAR(50))))) = 'APP'")
        if not req.apply_hold_seg_gm:
            _suppress_parts.append(
                "UPPER(LTRIM(RTRIM(CAST(ISNULL([SEG],'') "
                "AS NVARCHAR(50))))) = 'GM'")
        if _suppress_parts:
            # SEG lookup at MAJ_CAT grain — vw_master_product first,
            # MSA source view as fallback. Deliberately NOT the MSA SEG
            # column (pre-filtered to APP/GM at MSA Step 4 and not
            # projected by Stage B) — FS-04(2).
            try:
                _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [SEG] NVARCHAR(50) NULL")
            except Exception:
                pass  # column may already exist
            _seg_src = next(
                (t for t in seg_sources
                 if _table_exists(conn, t)
                 and {"MAJ_CAT", "SEG"} <= {c.upper() for c in _get_columns(conn, t)}),
                None,
            )
            if _seg_src:
                _run(conn, f"""
                    UPDATE L SET L.[SEG] = S.[SEG]
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN (
                        SELECT [MAJ_CAT],
                               MAX(LTRIM(RTRIM(CAST([SEG] AS NVARCHAR(50))))) AS SEG
                        FROM [{_seg_src}] WITH (NOLOCK)
                        WHERE [MAJ_CAT] IS NOT NULL AND [SEG] IS NOT NULL
                        GROUP BY [MAJ_CAT]
                    ) S ON LTRIM(RTRIM(CAST(L.[MAJ_CAT] AS NVARCHAR(200))))
                         = LTRIM(RTRIM(CAST(S.[MAJ_CAT] AS NVARCHAR(200))))
                """)
                logger.info(f"Part 4c (FS-05): SEG merged from {_seg_src} (MAJ_CAT grain)")
            else:
                logger.warning(
                    "Part 4c (FS-05): no MAJ_CAT→SEG source found "
                    "(vw_master_product / VW_ET_MSA_STK_WITH_MASTER) — "
                    "SEG toggles cannot suppress")
            _supp_res = conn.execute(text(f"""
                UPDATE [{LISTING_TABLE}]
                SET [OPT_MBQ_WH] = [OPT_MBQ]
                WHERE ({' OR '.join(_suppress_parts)})
            """))
            conn.commit()
            # E-04: rows with NULL/blank attributes are never suppressed —
            # log the counts so a silent mismatch is visible per run.
            try:
                _null_status = conn.execute(text(
                    f"SELECT COUNT(*) FROM [{LISTING_TABLE}] "
                    f"WHERE LTRIM(RTRIM(CAST(ISNULL([ST_STATUS],'') AS NVARCHAR(50)))) = ''"
                )).scalar() or 0
                _null_seg = conn.execute(text(
                    f"SELECT COUNT(*) FROM [{LISTING_TABLE}] "
                    f"WHERE LTRIM(RTRIM(CAST(ISNULL([SEG],'') AS NVARCHAR(50)))) = ''"
                )).scalar() or 0
                logger.info(
                    f"Part 4c (FS-05): hold suppressed on "
                    f"{_supp_res.rowcount} rows "
                    f"(skip_hold_upc={req.skip_hold_upc}, "
                    f"apply_hold_seg_app={req.apply_hold_seg_app}, "
                    f"apply_hold_seg_gm={req.apply_hold_seg_gm}); "
                    f"E-04 unsuppressable: ST_STATUS blank={_null_status}, "
                    f"SEG blank={_null_seg}"
                )
            except Exception:
                pass

        _run(conn, f"""
            UPDATE [{LISTING_TABLE}]
            SET [OPT_REQ_WH] = CASE
                WHEN ISNULL([OPT_MBQ_WH], 0) - ISNULL([STK_TTL], 0) > 0
                THEN ROUND(ISNULL([OPT_MBQ_WH], 0) - ISNULL([STK_TTL], 0), 0)
                ELSE 0 END
        """)

        # ── FS-10 / BR-16: OPT_REQ_ROD — I_ROD-aware requirement ────
        # OPT_REQ / OPT_REQ_WH are single-round figures. I_ROD says how
        # many rounds the store is entitled to, and the engine's per-round
        # need already honours it at size grain
        # (rule_engine_per_opt.py:835-841). This column is the OPT-level
        # mirror of that same target at r = I_ROD, so the eligibility gate
        # admits exactly the options the waterfall can still ship to.
        #
        #   TBL   → OPT_MBQ_WH + (I_ROD − 1) × OPT_MBQ − STK_TTL
        #   other → I_ROD × OPT_MBQ − STK_TTL
        #
        # TBL counts the hold-days buffer ONCE (mirrors per_opt:837) —
        # I_ROD × OPT_MBQ_WH would multiply hold_days by the round count
        # and inflate every TBL option. NULLIF(I_ROD,0) treats a missing/
        # zero I_ROD as one round instead of a negative entitlement.
        # Safe here: OPT_MBQ/OPT_MBQ_WH are set just above, OPT_TYPE in
        # Part 3.6 and I_ROD in Part 3.5a.
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [OPT_REQ_ROD] FLOAT NULL")
        except Exception:
            pass
        _rod_target = (
            "CASE WHEN ISNULL([OPT_TYPE], '') = 'TBL' "
            "     THEN ISNULL([OPT_MBQ_WH], 0) "
            "          + (ISNULL(NULLIF([I_ROD], 0), 1) - 1) * ISNULL([OPT_MBQ], 0) "
            "     ELSE ISNULL(NULLIF([I_ROD], 0), 1) * ISNULL([OPT_MBQ], 0) "
            "END - ISNULL([STK_TTL], 0)"
        )
        _run(conn, f"""
            UPDATE [{LISTING_TABLE}]
            SET [OPT_REQ_ROD] = CASE
                WHEN ({_rod_target}) > 0 THEN ROUND(({_rod_target}), 0)
                ELSE 0 END
        """)
        # MAX_DAILY_SALE — same eff_age branching as the OPT_MBQ rate:
        #   eff_age < threshold → MAX(PER_OPT_SALE, L-7/7, AUTO_GEN_ART_SALE)
        #   else                → MAX(L-7/7, AUTO_GEN_ART_SALE)
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [MAX_DAILY_SALE] FLOAT NULL")
        except Exception:
            pass
        auto_expr = "ISNULL([AUTO_GEN_ART_SALE], 0)" if has_auto else "0"
        new_mds     = _sql_max(per_opt, l7_daily, auto_expr) if has_auto else _sql_max(per_opt, l7_daily)
        default_mds = _sql_max(l7_daily, auto_expr)          if has_auto else l7_daily
        if has_age and eff_age is not None:
            mds_expr = (
                f"CASE WHEN ({eff_age}) < {int(req.age_threshold)} "
                f"THEN {new_mds} ELSE {default_mds} END"
            )
        else:
            mds_expr = new_mds
        _run(conn, f"""
            UPDATE [{LISTING_TABLE}]
            SET [MAX_DAILY_SALE] = ROUND({mds_expr}, 3)
        """)

        logger.info(f"Part 4c: OPT_MBQ(ACS_D+ALC_D) + OPT_REQ + OPT_MBQ_WH(hold={hold}d) "
                    f"+ OPT_REQ_WH + OPT_REQ_ROD(I_ROD-aware) + MAX_DAILY_SALE")

    t0 = _time_step("Part 4c (OPT_MBQ + OPT_REQ + OPT_MBQ_WH + MAX_DAILY_SALE)", t0)

    # ── Part 4d: ART_EXCESS = MAX(0, STK_TTL - eff_mult × OPT_MBQ), skip MIX ──
    # eff_mult = MAX(I_ROD, excess_multiplier). An OPT already configured with N
    # replen rounds carries N × OPT_MBQ of planned stock — only stock above that
    # threshold is true "excess" available for redistribution.
    try:
        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [ART_EXCESS] FLOAT NULL")
    except Exception:
        pass
    eff_mult = (
        f"CASE WHEN ISNULL(TRY_CAST([I_ROD] AS FLOAT), 0) > {req.excess_multiplier} "
        f"THEN TRY_CAST([I_ROD] AS FLOAT) "
        f"ELSE {req.excess_multiplier} END"
    )
    _run(conn, f"""
        UPDATE [{LISTING_TABLE}]
        SET [ART_EXCESS] = CASE
            WHEN ISNULL([OPT_TYPE],'') = 'MIX' THEN 0
            WHEN ISNULL([STK_TTL],0) - ({eff_mult}) * ISNULL([OPT_MBQ],0) > 0
            THEN ROUND(ISNULL([STK_TTL],0) - ({eff_mult}) * ISNULL([OPT_MBQ],0), 0)
            ELSE 0 END
    """)
    # Also set overall EXCESS_STK (same formula, visible in output)
    _run(conn, f"""
        UPDATE [{LISTING_TABLE}]
        SET [EXCESS_STK] = [ART_EXCESS]
    """)
    art_excess_sum = conn.execute(text(f"SELECT SUM([ART_EXCESS]) FROM [{LISTING_TABLE}]")).scalar() or 0
    logger.info(f"Part 4d: ART_EXCESS calculated (total excess={art_excess_sum:.0f}, MIX rows skipped)")

    t0 = _time_step("Part 4d (ART_EXCESS + EXCESS_STK)", t0)
    return t0
