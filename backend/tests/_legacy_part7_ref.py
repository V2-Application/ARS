"""
Verbatim reference of Listing Part 6 (ST_RANK onto ARS_LISTING), Part 6.6
(ELIG_FLAG / ELIG_REASON) and Part 7 (working table: copy, growth, GH/H,
PRI/SEC_CT%, ALLOC_FLAG) as they were before FS-LAR-25 — main @ 64dae21,
backend/app/api/v1/endpoints/listing.py:3054-3075, 3080-3179, 3181-3569 —
GENERATED from that source; do not edit by hand.

Only these substitutions were made, so the code runs on session temp tables:
  * app settings import         → a lambda returning {}
  * rule LST_AUDIT_ALL_TO_WORKING → parameter audit_mode
  * [ARS_GRID_BUILDER]          → [#gb] (a temp table with the same columns)
  * ARS_GRID_HIERARCHY          → parameter hier_table
  * de / _run / tables / req / _time_step → parameters
"""
import json  # noqa: F401
from typing import List  # noqa: F401

from loguru import logger
from sqlalchemy import text


def legacy_part6_st_rank(rc, _run, LISTING_TABLE, RANK_TABLE):
    # Populate ST_RANK on ARS_LISTING. ST_RANK is the per-MAJ_CAT
    # store rank computed above (REQ × FILL weighted score). It is
    # NOT used by _stage_a_assign_rank anymore (that's now partitioned
    # per (WERKS, OPT_TYPE), so a per-store rank inside it would be
    # constant). It IS still needed downstream:
    #   • _stage_a_materialize_listed selects [ST_RANK] from the
    #     working table — without this column the query 500s.
    #   • The allocation waterfall uses it as a tiebreaker so two
    #     options with the same OPT_PRIORITY_RANK ship in store-rank
    #     order across MAJ_CATs.
    try:
        rc.execute(text(f"ALTER TABLE [{LISTING_TABLE}] ADD [ST_RANK] INT NULL"))
        rc.commit()
    except Exception:
        pass  # column may already exist from a prior run
    _run(rc, f"""
        UPDATE L SET L.[ST_RANK] = R.[ST_RANK]
        FROM [{LISTING_TABLE}] L
        INNER JOIN [{RANK_TABLE}] R
            ON L.[WERKS] = R.[WERKS] AND L.[MAJ_CAT] = R.[MAJ_CAT]
    """)
    logger.info(f"ST_RANK populated into {LISTING_TABLE}")

def legacy_part6_6(de, _run, LISTING_TABLE, req, _get_columns, _time_step=lambda label, t0: t0, t0=0.0):
    # ── PART 6.6: Materialize eligibility into ELIG_FLAG / ELIG_REASON ─
    # Codifies the legacy Part 7 WHERE clause (listing flag, MSA stock,
    # store demand, display capacity, TBL size coverage) into two columns
    # on ARS_LISTING.  Part 7's filter then collapses to a single column,
    # and the row count for each rejection reason is trivially queryable:
    #     SELECT ELIG_REASON, COUNT(*) FROM ARS_LISTING GROUP BY ELIG_REASON
    #
    # ELIG_FLAG is the conjunctive AND of every applicable gate.  Reason
    # priority below (NOT_LISTED → NO_STOCK → NO_DEMAND → NO_DISPLAY →
    # TBL_SIZE_LT_60) only governs which label a failing row reports; it
    # does not change which rows are eligible.
    try:
        with de.connect() as ec:
            elig_cols_upper = {c.upper() for c in _get_columns(ec, LISTING_TABLE)}
            if "ELIG_FLAG" not in elig_cols_upper:
                ec.execute(text(f"ALTER TABLE [{LISTING_TABLE}] ADD [ELIG_FLAG] INT NOT NULL DEFAULT 0"))
                ec.commit()
            if "ELIG_REASON" not in elig_cols_upper:
                ec.execute(text(f"ALTER TABLE [{LISTING_TABLE}] ADD [ELIG_REASON] NVARCHAR(50) NULL"))
                ec.commit()
            elig_cols_upper = {c.upper() for c in _get_columns(ec, LISTING_TABLE)}

            _has_listing = "LISTING"      in elig_cols_upper
            _has_msa     = "MSA_FNL_Q"    in elig_cols_upper
            _has_hold    = "RL_HOLD_QTY"  in elig_cols_upper
            _has_req     = "OPT_REQ_WH"   in elig_cols_upper
            _has_req_rod = "OPT_REQ_ROD"  in elig_cols_upper
            _has_disp    = "MJ_DISP_Q"    in elig_cols_upper
            _has_opttype = "OPT_TYPE"     in elig_cols_upper
            _has_var     = "VAR_COUNT" in elig_cols_upper and "VAR_FNL_COUNT" in elig_cols_upper

            # "1=1" means "gate not applicable" — never fails, never names a reason.
            gate_listed  = "ISNULL(TRY_CAST([LISTING] AS INT), 1) = 1" if _has_listing else "1=1"
            if _has_msa and _has_hold:
                gate_stock = "(ISNULL([MSA_FNL_Q], 0) > 0 OR ISNULL([RL_HOLD_QTY], 0) > 0)"
            elif _has_msa:
                gate_stock = "ISNULL([MSA_FNL_Q], 0) > 0"
            else:
                gate_stock = "1=1"
            # FS-10 — demand gate source column. With use_irod_eligibility the
            # gate tests the full I_ROD entitlement (OPT_REQ_ROD) instead of a
            # single round (OPT_REQ_WH). Falls back to OPT_REQ_WH whenever the
            # column is absent, so replays against older listing tables keep
            # working. MUST stay in lock-step with R05 in rule_engine_new —
            # a disagreement makes Part 7 drop rows on ELIG_FLAG.
            _use_rod = bool(getattr(req, "use_irod_eligibility", False)) and _has_req_rod
            if _use_rod:
                gate_demand = "ISNULL([OPT_REQ_ROD], 0) >= 1"
            elif _has_req:
                gate_demand = "ISNULL([OPT_REQ_WH], 0) >= 1"
            else:
                gate_demand = "1=1"
            gate_display = "ISNULL(TRY_CAST([MJ_DISP_Q] AS FLOAT), 0) > 0" if _has_disp else "1=1"

            _t = float(req.stock_threshold_pct or 0.6)
            _min_sz = int(req.min_size_count or 0)
            if _has_var and _has_opttype:
                _min_sz_rescue = f" OR ISNULL([VAR_FNL_COUNT], 0) >= {_min_sz}" if _min_sz > 0 else ""
                gate_size = (
                    f"(ISNULL([OPT_TYPE], '') != 'TBL' "
                    f"OR ISNULL([VAR_COUNT], 0) = 0 "
                    f"OR CAST(ISNULL([VAR_FNL_COUNT], 0) AS FLOAT) / NULLIF([VAR_COUNT], 0) >= {_t}"
                    f"{_min_sz_rescue})"
                )
            else:
                gate_size = "1=1"

            _run(ec, f"""
                UPDATE [{LISTING_TABLE}] SET
                  [ELIG_REASON] = CASE
                    WHEN NOT ({gate_listed})  THEN 'NOT_LISTED'
                    WHEN NOT ({gate_stock})   THEN 'NO_STOCK'
                    WHEN NOT ({gate_demand})  THEN 'NO_DEMAND'
                    WHEN NOT ({gate_display}) THEN 'NO_DISPLAY'
                    WHEN NOT ({gate_size})    THEN 'TBL_SIZE_LT_60'
                    ELSE 'OK'
                  END,
                  [ELIG_FLAG] = CASE
                    WHEN ({gate_listed}) AND ({gate_stock}) AND ({gate_demand})
                     AND ({gate_display}) AND ({gate_size})
                    THEN 1 ELSE 0
                  END
            """)

            try:
                _run(ec, f"CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_ELIG ON [{LISTING_TABLE}]([ELIG_FLAG])")
            except Exception:
                pass

            _diag_rows = ec.execute(text(
                f"SELECT [ELIG_REASON], COUNT(*) FROM [{LISTING_TABLE}] GROUP BY [ELIG_REASON]"
            )).fetchall()
            logger.info(
                f"Part 6.6 eligibility breakdown "
                f"[demand gate = {'OPT_REQ_ROD (I_ROD-aware)' if _use_rod else 'OPT_REQ_WH (1 round)'}]: "
                f"{ {r[0]: r[1] for r in _diag_rows} }"
            )
    except Exception as e:
        logger.warning(f"Part 6.6 (eligibility) failed: {e}")
    t0 = _time_step("Part 6.6 (Eligibility flag)", t0)
    return t0


def legacy_part7(de, _run, LISTING_TABLE, FINAL_TABLE, req, audit_mode, _table_exists, _get_columns,
                 hier_table, _time_step=lambda label, t0: t0, t0=0.0):
    # ── Auto-create ARS_LISTING_WORKING (filtered copy) ───────────────
    working_rows = 0
    try:
        with de.connect() as wc:
            all_cols = _get_columns(wc, LISTING_TABLE)
            all_upper = {c.upper(): c for c in all_cols}
            selected = list(all_cols)
            if selected:
                col_list = ", ".join(f"[{c}]" for c in selected)
                _run(wc, f"IF OBJECT_ID('{FINAL_TABLE}','U') IS NOT NULL DROP TABLE [{FINAL_TABLE}]")

                # All eligibility gates (stock / demand / display / listing /
                # TBL size coverage) are materialized into ELIG_FLAG by Part 6.6
                # above.  When the toggle is OFF we filter here; when ON the
                # working table mirrors ARS_LISTING (audit mode) and downstream
                # readers anchor on ELIG_FLAG = 1 themselves.
                # Audit mode — business rule LST_AUDIT_ALL_TO_WORKING is the
                # source of truth (2026-07-31, migrated from Settings →
                # Application). Legacy app_settings.json value only serves as
                # the fallback default when the rules table is unreachable.
                _legacy_shift = False
                try:
                    _load_app_settings = lambda: {}  # test: no app_settings.json
                    _app_cfg = _load_app_settings()
                    _legacy_shift = bool(
                        (_app_cfg.get("application") or {}).get("shift_all_to_working", False)
                    )
                except Exception as _cfg_err:
                    logger.warning(f"shift_all_to_working lookup failed, defaulting OFF: {_cfg_err}")
                shift_all_to_working = bool(audit_mode)
                if shift_all_to_working or "ELIG_FLAG" not in all_upper:
                    where_sql = ""
                else:
                    where_sql = "WHERE [ELIG_FLAG] = 1"

                _run(wc, f"""
                    SELECT {col_list}
                    INTO [{FINAL_TABLE}]
                    FROM [{LISTING_TABLE}]
                    {where_sql}
                """)
                working_rows = wc.execute(text(f"SELECT COUNT(*) FROM [{FINAL_TABLE}]")).scalar()
                logger.info(
                    f"{FINAL_TABLE}: {working_rows} rows "
                    f"(shift_all_to_working={shift_all_to_working}, where='{where_sql}')"
                )
                # Index on ELIG_FLAG so downstream `WHERE ELIG_FLAG = 1` reads
                # stay cheap when audit mode triples the row count.
                try:
                    _run(wc, f"CREATE NONCLUSTERED INDEX IX_{FINAL_TABLE}_ELIG ON [{FINAL_TABLE}]([ELIG_FLAG])")
                except Exception:
                    pass

                # ── Allocation Gate: MBQ growth headroom (MJ + all sec-grids) ─
                # Lift the per-(WERKS, MAJ_CAT[, extras]) target by scaling
                # each grid's MBQ into a sibling {prefix}_MBQ_REV column.  The
                # ORIGINAL {prefix}_MBQ value is snapshotted to {prefix}_MBQ_ORIG
                # (first run wins) and the growth multiplier is ALWAYS applied
                # against ORIG — so re-runs are idempotent and never compound.
                # When growth ≠ 100, the lifted REV value is promoted into the
                # live {prefix}_MBQ and {prefix}_REQ columns so every engine
                # consumer (waterfall, sec-cap gate, MJ_REQ gate, store-broken
                # pre-band, post-waterfall recompute) sees the new ceiling
                # with zero code changes.  ORIG columns remain queryable for
                # audit and for the MBQ-cap formulas that anchor to original
                # (rl/tbc/tbl_mbq_cap_pct × MJ_MBQ_ORIG, Decision 4-B).
                #
                # Scope: MJ (always) + every active Grid Builder grid where
                # pivot_only = 0.  Pivot-only grids skip lookups & MBQ math,
                # so they have no _MBQ column to lift.
                growth_pct = float(req.mj_req_growth_pct or 100.0)

                # Discover the set of grid prefixes to lift. Always include MJ.
                grid_prefixes: List[str] = ["MJ"]
                try:
                    grid_rows_lift = wc.execute(text("""
                        SELECT grid_name, ISNULL(pivot_only, 0) AS po
                        FROM [#gb]
                        WHERE UPPER(status) = 'ACTIVE'
                    """)).fetchall()
                    for gn, po in grid_rows_lift:
                        if int(po or 0) == 1:
                            continue  # skip pivot-only grids
                        p = str(gn).upper()
                        if p.startswith("MJ_"):
                            p = p[3:]
                        if p and p not in grid_prefixes:
                            grid_prefixes.append(p)
                except Exception as _gx:
                    logger.warning(f"grid prefix discovery for MBQ lift failed: {_gx}")

                final_cols_upper = {c.upper() for c in _get_columns(wc, FINAL_TABLE)}
                lifted_log: List[str] = []
                for prefix in grid_prefixes:
                    mbq_col      = f"{prefix}_MBQ"
                    mbq_rev_col  = f"{prefix}_MBQ_REV"
                    mbq_orig_col = f"{prefix}_MBQ_ORIG"
                    req_col      = f"{prefix}_REQ"
                    req_rev_col  = f"{prefix}_REQ_REV"
                    req_orig_col = f"{prefix}_REQ_ORIG"
                    stk_col      = f"{prefix}_STK_TTL"

                    if mbq_col.upper() not in final_cols_upper:
                        continue  # grid's MBQ column not materialised on FINAL_TABLE

                    has_req = req_col.upper() in final_cols_upper
                    has_stk = stk_col.upper() in final_cols_upper

                    # Always create the audit/revised columns (idempotent).
                    for _rev_col in (mbq_orig_col, mbq_rev_col,
                                     req_orig_col if has_req else None,
                                     req_rev_col  if has_req else None):
                        if not _rev_col:
                            continue
                        try:
                            _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{_rev_col}] FLOAT NULL")
                        except Exception:
                            pass  # idempotent — column may already exist

                    # Snapshot original MBQ (one-time per session).
                    _run(wc, f"""
                        UPDATE [{FINAL_TABLE}]
                        SET [{mbq_orig_col}] = [{mbq_col}]
                        WHERE [{mbq_orig_col}] IS NULL
                    """)
                    if has_req:
                        _run(wc, f"""
                            UPDATE [{FINAL_TABLE}]
                            SET [{req_orig_col}] = [{req_col}]
                            WHERE [{req_orig_col}] IS NULL
                        """)

                    # Lift: REV = ORIG × growth_pct/100 (always reads ORIG, never REV → idempotent).
                    _run(wc, f"""
                        UPDATE [{FINAL_TABLE}]
                        SET [{mbq_rev_col}] = ROUND(ISNULL([{mbq_orig_col}], 0) * {growth_pct} / 100.0, 0)
                    """)
                    if has_req and has_stk:
                        # MJ uses the same MIN(WITH_EXC, NO_EXC) logic as Part 4e,
                        # but against the revised MBQ. WITH_EXC needs raw stock,
                        # which Part 4e snapshotted to MJ_STK_TTL_ORIG; STK_TTL
                        # carries deducted stock. MJ_REQ_WITH_EXC / MJ_REQ_NO_EXC
                        # are refreshed alongside so the audit columns reflect
                        # the post-growth view that drives MJ_REQ.
                        if prefix == "MJ" and "MJ_STK_TTL_ORIG" in final_cols_upper:
                            with_exc_branch = (
                                f"CASE WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([MJ_STK_TTL_ORIG], 0) > 0 "
                                f"THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([MJ_STK_TTL_ORIG], 0), 0) "
                                f"ELSE 0 END"
                            )
                            no_exc_branch = (
                                f"CASE WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0) > 0 "
                                f"THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0), 0) "
                                f"ELSE 0 END"
                            )
                            min_branch = (
                                f"CASE WHEN ({with_exc_branch}) < ({no_exc_branch}) "
                                f"THEN ({with_exc_branch}) ELSE ({no_exc_branch}) END"
                            )
                            _run(wc, f"""
                                UPDATE [{FINAL_TABLE}]
                                SET [MJ_REQ_WITH_EXC] = {with_exc_branch},
                                    [MJ_REQ_NO_EXC]   = {no_exc_branch},
                                    [{req_rev_col}]   = CASE WHEN ({min_branch}) > 0
                                                             THEN ({min_branch})
                                                             ELSE 0 END
                            """)
                        else:
                            _run(wc, f"""
                                UPDATE [{FINAL_TABLE}]
                                SET [{req_rev_col}] = CASE
                                    WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0) > 0
                                    THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0), 0)
                                    ELSE 0 END
                            """)

                    # Promote: lifted MBQ → live column, only when growth ≠ 100.
                    if growth_pct != 100.0:
                        _run(wc, f"UPDATE [{FINAL_TABLE}] SET [{mbq_col}] = [{mbq_rev_col}]")
                        if has_req:
                            _run(wc, f"UPDATE [{FINAL_TABLE}] SET [{req_col}] = [{req_rev_col}]")
                        lifted_log.append(prefix)

                if growth_pct != 100.0:
                    logger.info(
                        f"{FINAL_TABLE}: MBQ × {growth_pct}% (lifted from ORIG) — "
                        f"prefixes: {lifted_log or ['(none)']}; "
                        f"_MBQ_REV / _REQ_REV materialised; "
                        f"_MBQ_ORIG / _REQ_ORIG preserved for caps & audit"
                    )
                else:
                    logger.info(
                        f"{FINAL_TABLE}: growth=100% — MJ_MBQ_REV/MJ_REQ_REV "
                        f"populated for audit; MJ_REQ unchanged"
                    )

                # ── Add ARS_GRID_HIERARCHY columns to working table ────────
                # For each hierarchy column (RNG_SEG, MACRO_MVGR, etc.):
                #   Add new column H_{name} = (1 if {name}_REQ > 0 else 0) × hierarchy value
                # Existing REQ columns are NOT modified — H_ columns are added alongside.
                HIER_TABLE = hier_table
                # Info-only master-data cols sitting inside ARS_GRID_HIERARCHY
                # (Y/N labels, not 1/0 grid flags). Skipped by the GH_/H_
                # generators; copied verbatim into the working table so
                # downstream consumers can read the label without joining
                # the hierarchy table.
                _HIER_INFO_ONLY_COLS = {"SZ_APPLICABLE"}
                if _table_exists(wc, HIER_TABLE):
                    hier_cols = _get_columns(wc, HIER_TABLE)
                    work_cols_upper = {c.upper() for c in _get_columns(wc, FINAL_TABLE)}

                    add_cols = []
                    set_parts = []

                    # Load grid_group (Primary/Secondary) for each hierarchy column
                    # Map: last hierarchy col → grid_group from ARS_GRID_BUILDER
                    grid_groups = {}  # {HIER_COL_UPPER: grid_group}
                    _SKIP_ART = {"GEN_ART_NUMBER", "ARTICLE_NUMBER", "GEN_ART", "VAR_ART"}
                    try:
                        gb_rows = wc.execute(text(
                            "SELECT grid_name, hierarchy_columns, ISNULL(grid_group, 'None') "
                            "FROM [#gb] WHERE UPPER(status)='ACTIVE' ORDER BY seq"
                        )).fetchall()
                        for gn, hj, gg in gb_rows:
                            try:
                                h = json.loads(hj) if isinstance(hj, str) else hj
                            except Exception:
                                continue
                            if not h or len(h) < 2:
                                continue
                            # Skip article-level grids (same rule as hierarchy table)
                            if any(x.upper() in _SKIP_ART for x in h):
                                continue
                            last = h[-1].upper()
                            if last not in ("WERKS", "MAJ_CAT"):
                                grid_groups[last] = gg
                        # MJ grid → MAJ_CAT level
                        grid_groups["MJ"] = next(
                            (gg for gn, hj, gg in gb_rows if gn.upper() == "MJ"), "Primary"
                        )
                    except Exception:
                        pass
                    logger.info(f"Grid group mapping: {grid_groups}")

                    pri_gh = []   # GH_ col names for Primary grids
                    sec_gh = []   # GH_ col names for Secondary grids
                    pri_h = []    # H_ col names for Primary grids
                    sec_h = []    # H_ col names for Secondary grids

                    # ── Step 1: GH_MJ + all GH_ columns (raw hierarchy 0/1) ──
                    # GH_MJ = 1 if MAJ_CAT matched in hierarchy
                    gh_mj = "GH_MJ"
                    if gh_mj not in work_cols_upper:
                        try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{gh_mj}] INT NULL DEFAULT 0")
                        except Exception: pass
                    set_parts.append(f"W.[{gh_mj}] = 1")  # always 1 (MJ base grid)
                    add_cols.append(gh_mj)
                    if grid_groups.get("MJ", "Primary") == "Primary":
                        pri_gh.append(gh_mj)
                    elif grid_groups.get("MJ") == "Secondary":
                        sec_gh.append(gh_mj)

                    for hc in hier_cols:
                        if hc.upper() == "MAJ_CAT":
                            continue
                        if hc.upper() in _HIER_INFO_ONLY_COLS:
                            continue  # info label (Y/N), not a grid flag
                        col = f"GH_{hc.upper()}"
                        if col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{col}] INT NULL DEFAULT 0")
                            except Exception: pass
                        # If MAJ_CAT not in hierarchy → default GH to 1 (assume all grids apply)
                        set_parts.append(
                            f"W.[{col}] = CASE WHEN H.[MAJ_CAT] IS NULL THEN 1 "
                            f"ELSE ISNULL(TRY_CAST(H.[{hc}] AS INT), 0) END")
                        add_cols.append(col)
                        grp = grid_groups.get(hc.upper(), "None")
                        if grp == "Primary": pri_gh.append(col)
                        elif grp == "Secondary": sec_gh.append(col)

                    # ── Step 2: H_MJ + all H_ columns (REQ>0 × hierarchy) ──
                    h_mj = "H_MJ"
                    if h_mj not in work_cols_upper:
                        try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{h_mj}] INT NULL DEFAULT 0")
                        except Exception: pass
                    mj_req = "MJ_REQ"
                    if mj_req in work_cols_upper:
                        set_parts.append(f"W.[{h_mj}] = CASE WHEN ISNULL(W.[{mj_req}], 0) > 0 THEN 1 ELSE 0 END")
                    else:
                        set_parts.append(f"W.[{h_mj}] = 1")
                    add_cols.append(h_mj)
                    if grid_groups.get("MJ", "Primary") == "Primary": pri_h.append(h_mj)
                    elif grid_groups.get("MJ") == "Secondary": sec_h.append(h_mj)

                    for hc in hier_cols:
                        if hc.upper() == "MAJ_CAT":
                            continue
                        if hc.upper() in _HIER_INFO_ONLY_COLS:
                            continue  # info label (Y/N), not a grid flag
                        col = f"H_{hc.upper()}"
                        req_col = f"{hc.upper()}_REQ"
                        if col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{col}] INT NULL DEFAULT 0")
                            except Exception: pass
                        # If MAJ_CAT not in hierarchy → treat hierarchy as 1
                        hier_val = (f"CASE WHEN H.[MAJ_CAT] IS NULL THEN 1 "
                                    f"ELSE ISNULL(TRY_CAST(H.[{hc}] AS INT), 0) END")
                        if req_col in work_cols_upper:
                            set_parts.append(
                                f"W.[{col}] = CASE WHEN ISNULL(W.[{req_col}], 0) > 0 THEN 1 ELSE 0 END "
                                f"* ({hier_val})")
                        else:
                            set_parts.append(f"W.[{col}] = ({hier_val})")
                        add_cols.append(col)
                        grp = grid_groups.get(hc.upper(), "None")
                        if grp == "Primary": pri_h.append(col)
                        elif grp == "Secondary": sec_h.append(col)

                    # ── Copy info-only hierarchy cols (SZ_APPLICABLE etc.) ─
                    # Not flags — just copy the Y/N value verbatim into the
                    # working table for downstream consumers. NULL when the
                    # MAJ_CAT is missing from the hierarchy table.
                    hier_cols_upper = {c.upper() for c in hier_cols}
                    for info_col in _HIER_INFO_ONLY_COLS:
                        if info_col not in hier_cols_upper:
                            continue  # column not yet present in hierarchy
                        if info_col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{info_col}] NVARCHAR(10) NULL")
                            except Exception: pass
                        set_parts.append(f"W.[{info_col}] = H.[{info_col}]")
                        add_cols.append(info_col)

                    # ── UPDATE 1: Set all GH_ and H_ columns ──────────────
                    if set_parts:
                        try:
                            _run(wc, f"""
                                UPDATE W SET {', '.join(set_parts)}
                                FROM [{FINAL_TABLE}] W
                                LEFT JOIN [{HIER_TABLE}] H WITH (NOLOCK)
                                    ON W.[MAJ_CAT] = H.[MAJ_CAT]
                            """)
                            logger.info(f"{FINAL_TABLE}: set {len(add_cols)} GH/H cols: {add_cols}")
                        except Exception as he:
                            logger.warning(f"{FINAL_TABLE}: GH/H columns failed: {he}")

                    # ── UPDATE 2: PRI_CT% and SEC_CT% (SEPARATE UPDATE so it reads
                    #    the just-written H_/GH_ values, not pre-update zeros) ──
                    pct_sets = []
                    for pct_col, h_list, gh_list in [
                        ("PRI_CT%", pri_h, pri_gh),
                        ("SEC_CT%", sec_h, sec_gh),
                    ]:
                        if pct_col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{pct_col}] FLOAT NULL DEFAULT 0")
                            except Exception: pass
                        if h_list and gh_list:
                            h_sum = " + ".join(f"ISNULL([{c}], 0)" for c in h_list)
                            gh_sum = " + ".join(f"ISNULL([{c}], 0)" for c in gh_list)
                            pct_sets.append(
                                f"[{pct_col}] = CASE WHEN ({gh_sum}) = 0 THEN 0 "
                                f"ELSE ROUND(CAST(({h_sum}) AS FLOAT) / ({gh_sum}) * 100, 1) END")
                        else:
                            pct_sets.append(f"[{pct_col}] = 0")
                    if pct_sets:
                        try:
                            _run(wc, f"UPDATE [{FINAL_TABLE}] SET {', '.join(pct_sets)}")
                            logger.info(f"{FINAL_TABLE}: PRI_CT%/SEC_CT% calculated (pri_h={len(pri_h)}, sec_h={len(sec_h)})")
                        except Exception as pe:
                            logger.warning(f"{FINAL_TABLE}: PRI/SEC CT% failed: {pe}")

                    # ALLOC_FLAG: 1 if PRI_CT% = 100 (eligible for allocation), 0 = fallback
                    try:
                        _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [ALLOC_FLAG] INT NULL DEFAULT 0")
                    except Exception:
                        pass
                    try:
                        _run(wc, f"""
                            UPDATE [{FINAL_TABLE}]
                            SET [ALLOC_FLAG] = CASE WHEN ISNULL([PRI_CT%], 0) >= 100 THEN 1 ELSE 0 END
                        """)
                        logger.info(f"{FINAL_TABLE}: ALLOC_FLAG set (1=eligible, 0=fallback)")
                    except Exception as ae:
                        logger.warning(f"{FINAL_TABLE}: ALLOC_FLAG failed: {ae}")
                else:
                    logger.info(f"{FINAL_TABLE}: {HIER_TABLE} not found, skipping")

    except Exception as e:
        logger.warning(f"Auto-create {FINAL_TABLE} failed: {e}")
    t0 = _time_step(f"Part 7 (Working table + Hierarchy + ALLOC_FLAG → {working_rows} rows)", t0)
    return working_rows
