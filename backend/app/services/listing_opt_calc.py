"""
Listing Parts 4a–4d in two passes.

FSD_LISTING_ALLOC_RUNTIME FS-LAR-22 (rule LST_GRID_JOIN_SINGLE_PASS) and
FS-LAR-23 (rule LST_OPT_CALC_SINGLE_PASS). Both default INACTIVE → the
pre-change code runs unchanged.

4a  Before: per grid, ALTER its <prefix>_<STK_TTL|STR|CONT|MBQ|OPT_CNT|DISP_Q>
    columns and UPDATE the whole listing from the grid table (9 passes).
    Now: the same ALTERs, then ONE UPDATE with one LEFT JOIN per grid. A
    column is written only where its grid matched (CASE on the grid's first
    key, which is non-NULL exactly when the join matched) — today's INNER
    JOIN semantics, whatever the column held before.

4b–4d  Before: PER_OPT_SALE, the MANUAL_DENSITY override of ACS_D (+ COUNT),
    OPT_MBQ, OPT_REQ, OPT_MBQ_WH, SEG, hold suppression, OPT_REQ_WH,
    OPT_REQ_ROD, MAX_DAILY_SALE, ART_EXCESS, EXCESS_STK — ~11 full passes +
    3 diagnostic scans. Now: the same ALTERs, then ONE UPDATE whose CROSS
    APPLY layers reproduce the legacy evaluation order:
      X0  acs (ACS_D after the override), pos (PER_OPT_SALE — from the
          ORIGINAL ACS_D, as 4b ran before the override), seg (SEG after the
          #lst_seg join)
      X1  mbq, mbq_wh_raw          — from X0.acs / X0.pos
      X2  mbq_wh                   — suppression on X0.seg, as legacy's
                                     UPDATE … SET OPT_MBQ_WH = OPT_MBQ
      X3  req, req_wh, req_rod, mds, exc
    then one read for the log counts.

Every expression comes from the builders below; the legacy statements are
the builders called with plain [COL] references (tests prove the text is the
pre-change SQL), the single pass calls them with L.[COL] / X*.col
references. Each value that legacy stored in a FLOAT column and re-read is
CAST to FLOAT at the same point. Grid-Builder-dynamic: grids, the opt-sale
grid and every column list are read at run time, as before.
"""
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

from app.services.listing_grid_req import grid_prefix

SRC_COLS = ["STK_TTL", "STR", "CONT", "MBQ", "OPT_CNT", "DISP_Q"]
MD_SOURCES = ["ARS_CALC_ST_ART", "Master_ALC_INPUT_ST_ART"]
SEG_SOURCES = ("vw_master_product", "VW_ET_MSA_STK_WITH_MASTER")
SEG_TABLE = "#lst_seg"
GRID_JOIN_CHUNK = 10          # grids per UPDATE in the 4a single pass

Ref = Callable[[str], str]


def plain(name: str) -> str:
    """Legacy reference: unqualified [COL]."""
    return f"[{name}]"


def qualified(overrides: Optional[Dict[str, str]] = None) -> Ref:
    ov = {k.upper(): v for k, v in (overrides or {}).items()}
    return lambda name: ov.get(name.upper(), f"L.[{name}]")


def _f(expr: str) -> str:
    return f"CAST({expr} AS FLOAT)"


# ════════════════════════════════════════════════════════════════════════════
# 4a — grid columns
# ════════════════════════════════════════════════════════════════════════════
def grid_join_spec(gname: str, gtable: str, ghier: Sequence[str],
                   available: Sequence[str]) -> Dict[str, Any]:
    prefix = grid_prefix(gname)
    return {
        "grid": gname,
        "table": gtable,
        "hier": list(ghier),
        "keys": [(hc.upper(), hc) for hc in ghier],      # (listing col, grid col)
        "cols": [(f"{prefix}_{c}", c) for c in available],
    }


def legacy_grid_join_sql(spec: Dict[str, Any], table: str) -> str:
    """The pre-change Part 4a statement for one grid."""
    join_sql = " AND ".join(f"L.[{hcu}] = G.[{hc}]" for hcu, hc in spec["keys"])
    set_parts = ", ".join(f"L.[{nc}] = TRY_CAST(G.[{oc}] AS FLOAT)" for nc, oc in spec["cols"])
    return f"""
                UPDATE L SET {set_parts}
                FROM [{table}] L
                INNER JOIN [{spec['table']}] G WITH (NOLOCK) ON {join_sql}
            """


def grid_join_blocker(specs: List[Dict[str, Any]]) -> Optional[str]:
    written: Dict[str, str] = {}
    for s in specs:
        for nc, _ in s["cols"]:
            if nc.upper() in written:
                return f"{nc} written by both {written[nc.upper()]} and {s['grid']}"
            written[nc.upper()] = s["grid"]
    for s in specs:
        for hcu, _ in s["keys"]:
            if hcu in written:
                return f"{s['grid']} joins on {hcu}, which {written[hcu]} writes"
    return None


def grid_join_single_pass_sql(specs: List[Dict[str, Any]], table: str) -> str:
    sets, joins = [], []
    for i, s in enumerate(specs):
        g = f"G{i}"
        matched = f"{g}.[{s['keys'][0][1]}] IS NOT NULL"
        for nc, oc in s["cols"]:
            sets.append(f"L.[{nc}] = CASE WHEN {matched} THEN TRY_CAST({g}.[{oc}] AS FLOAT) ELSE L.[{nc}] END")
        on = " AND ".join(f"L.[{hcu}] = {g}.[{hc}]" for hcu, hc in s["keys"])
        joins.append(f"LEFT JOIN [{s['table']}] {g} WITH (NOLOCK) ON {on}")
    return f"""
        UPDATE L SET {', '.join(sets)}
        FROM [{table}] L
        {' '.join(joins)}
    """


def apply_grid_joins(conn, run: Callable[[Any, str], Any], table: str,
                     specs: List[Dict[str, Any]], single_pass: bool,
                     chunk: int = GRID_JOIN_CHUNK) -> Tuple[List[str], str, List[Tuple[str, float, bool]]]:
    """Run Part 4a for the specs (columns already ALTERed). Returns
    (mapped grid names in order, mode, [(label, seconds, ok)])."""
    import time
    timings: List[Tuple[str, float, bool]] = []
    if single_pass and specs:
        blocker = grid_join_blocker(specs)
        if blocker:
            logger.warning(f"Part 4a: single pass not possible ({blocker}) — per-grid updates")
        else:
            t0 = time.time()
            try:
                chunk = max(1, int(chunk or 1))
                for start in range(0, len(specs), chunk):
                    run(conn, grid_join_single_pass_sql(specs[start:start + chunk], table))
                timings.append((f"{len(specs)} grids, single pass", round(time.time() - t0, 1), True))
                return [s["grid"] for s in specs], "single-pass", timings
            except Exception as e:
                # An earlier chunk may have committed. Re-running every grid
                # per-grid is still exact: each writes the same grid value
                # again on the same matched rows.
                logger.warning(f"Part 4a: single pass failed ({str(e)[:200]}) — per-grid updates")
                try:
                    conn.rollback()
                except Exception:
                    pass
    mapped: List[str] = []
    for s in specs:
        t0 = time.time()
        try:
            run(conn, legacy_grid_join_sql(s, table))
            mapped.append(s["grid"])
            timings.append((s["grid"], round(time.time() - t0, 1), True))
        except Exception as e:
            logger.warning(f"Part 4: {s['grid']} failed in {round(time.time() - t0, 1)}s: {str(e)[:200]}")
            timings.append((s["grid"], round(time.time() - t0, 1), False))
    return mapped, "legacy", timings


# ════════════════════════════════════════════════════════════════════════════
# 4b–4d — option formulas (builders shared by both paths)
# ════════════════════════════════════════════════════════════════════════════
def find_sale_col(listing_cols: Sequence[str]) -> Optional[str]:
    """The L-7 sale column — same search as before."""
    for c in listing_cols:
        if ("L-7" in c.upper() or "L_7" in c.upper()) and "SALE" in c.upper() and "7" in c:
            return c
    for c in listing_cols:
        if c.upper().startswith("L-7") or c.upper().startswith("L_7"):
            return c
    return None


def _sql_max(*exprs: str) -> str:
    values = ", ".join(f"({e})" for e in exprs)
    return f"(SELECT MAX(v) FROM (VALUES {values}) T(v))"


def per_opt_sale_expr(opt_mbq: str, opt_disp: str, r: Ref = plain,
                      one_growth: bool = False) -> str:
    """Part 4b. Reads the ORIGINAL ACS_D (4b ran before the override).
    one_growth (rule LST_ONE_GROWTH ON): options counted with ACS_D_BASE and
    the display growth taken out of the grid MBQ — see one_growth.py."""
    if one_growth:
        from app.services.one_growth import per_opt_sale_growth_expr
        return per_opt_sale_growth_expr(r(opt_mbq), r(opt_disp), r('ALC_D'),
                                        f"ISNULL({r('ACS_D_BASE')}, {r('ACS_D')})", r('ACS_GR'))
    return (f"ROUND(CASE\n"
            f"                        WHEN ISNULL({r(opt_disp)},0) = 0 OR ISNULL({r('ALC_D')},0) = 0 THEN 0\n"
            f"                        ELSE ((ISNULL({r(opt_mbq)},0) - ISNULL({r(opt_disp)},0))\n"
            f"                               / NULLIF({r(opt_disp)},0) * ISNULL({r('ACS_D')},0)) / NULLIF({r('ALC_D')},0)\n"
            f"                    END, 2)")


def rate_terms(ctx: Dict[str, Any], r: Ref = plain) -> Dict[str, Optional[str]]:
    sale_col = ctx["sale_col"]
    l7_daily = f"(ISNULL(TRY_CAST({r(sale_col)} AS FLOAT), 0) / 7.0)"
    auto_daily = f"ISNULL({r('AUTO_GEN_ART_SALE')}, 0)" if ctx["has_auto"] else "0"
    per_opt = f"ISNULL({r('PER_OPT_SALE')}, 0)" if ctx["has_per_opt"] else "0"
    default_rate = _sql_max(l7_daily, auto_daily) if ctx["has_auto"] else l7_daily
    new_rate = _sql_max(per_opt, l7_daily, auto_daily)
    if ctx["has_age"]:
        eff_age = (
            "CASE "
            f"WHEN ISNULL({r('STK_TTL')}, 0) <= 0 AND ISNULL(TRY_CAST({r(sale_col)} AS FLOAT), 0) <= 0 THEN 0 "
            f"ELSE ISNULL({r('AGE')}, 0) "
            "END"
        )
        rate_expr = (
            f"CASE WHEN ({eff_age}) < {int(ctx['age_threshold'])} "
            f"THEN {new_rate} ELSE {default_rate} END"
        )
    else:
        eff_age = None
        rate_expr = new_rate
    auto_expr = f"ISNULL({r('AUTO_GEN_ART_SALE')}, 0)" if ctx["has_auto"] else "0"
    new_mds = _sql_max(per_opt, l7_daily, auto_expr) if ctx["has_auto"] else _sql_max(per_opt, l7_daily)
    default_mds = _sql_max(l7_daily, auto_expr) if ctx["has_auto"] else l7_daily
    if ctx["has_age"] and eff_age is not None:
        mds_expr = (
            f"CASE WHEN ({eff_age}) < {int(ctx['age_threshold'])} "
            f"THEN {new_mds} ELSE {default_mds} END"
        )
    else:
        mds_expr = new_mds
    return {"l7_daily": l7_daily, "eff_age": eff_age, "rate_expr": rate_expr, "mds_expr": mds_expr}


def opt_mbq_expr(ctx, r: Ref = plain) -> str:
    rate = rate_terms(ctx, r)["rate_expr"]
    return f"ROUND(ISNULL({r('ACS_D')}, 0) + ({rate}) * ISNULL({r('ALC_D')}, 0), 0)"


def opt_req_expr(r: Ref = plain) -> str:
    return (f"CASE\n"
            f"                    WHEN ISNULL({r('OPT_MBQ')}, 0) - ISNULL({r('STK_TTL')}, 0) > 0\n"
            f"                    THEN ROUND(ISNULL({r('OPT_MBQ')}, 0) - ISNULL({r('STK_TTL')}, 0), 0)\n"
            f"                    ELSE 0 END")


def opt_mbq_wh_expr(ctx, r: Ref = plain) -> str:
    rate = rate_terms(ctx, r)["rate_expr"]
    hold = int(ctx["hold_days"] or 0)
    return (f"ROUND(ISNULL({r('ACS_D')}, 0) + ({rate})\n"
            f"                    * (ISNULL({r('ALC_D')}, 0) + CASE WHEN ISNULL({r('OPT_TYPE')}, '') = 'TBL' "
            f"THEN {hold} ELSE 0 END), 0)")


def suppress_parts(ctx, r: Ref = plain) -> List[str]:
    parts = []
    if ctx["skip_hold_upc"]:
        parts.append(f"UPPER(LTRIM(RTRIM(CAST(ISNULL({r('ST_STATUS')},'') AS NVARCHAR(50))))) = 'UPC'")
    if not ctx["apply_hold_seg_app"]:
        parts.append(f"UPPER(LTRIM(RTRIM(CAST(ISNULL({r('SEG')},'') AS NVARCHAR(50))))) = 'APP'")
    if not ctx["apply_hold_seg_gm"]:
        parts.append(f"UPPER(LTRIM(RTRIM(CAST(ISNULL({r('SEG')},'') AS NVARCHAR(50))))) = 'GM'")
    return parts


def opt_req_wh_expr(r: Ref = plain) -> str:
    return (f"CASE\n"
            f"                    WHEN ISNULL({r('OPT_MBQ_WH')}, 0) - ISNULL({r('STK_TTL')}, 0) > 0\n"
            f"                    THEN ROUND(ISNULL({r('OPT_MBQ_WH')}, 0) - ISNULL({r('STK_TTL')}, 0), 0)\n"
            f"                    ELSE 0 END")


def opt_req_rod_expr(r: Ref = plain) -> str:
    target = (
        f"CASE WHEN ISNULL({r('OPT_TYPE')}, '') = 'TBL' "
        f"     THEN ISNULL({r('OPT_MBQ_WH')}, 0) "
        f"          + (ISNULL(NULLIF({r('I_ROD')}, 0), 1) - 1) * ISNULL({r('OPT_MBQ')}, 0) "
        f"     ELSE ISNULL(NULLIF({r('I_ROD')}, 0), 1) * ISNULL({r('OPT_MBQ')}, 0) "
        f"END - ISNULL({r('STK_TTL')}, 0)"
    )
    return (f"CASE\n"
            f"                    WHEN ({target}) > 0 THEN ROUND(({target}), 0)\n"
            f"                    ELSE 0 END")


def max_daily_sale_expr(ctx, r: Ref = plain) -> str:
    return f"ROUND({rate_terms(ctx, r)['mds_expr']}, 3)"


def art_excess_expr(ctx, r: Ref = plain) -> str:
    xm = ctx["excess_multiplier"]
    eff_mult = (
        f"CASE WHEN ISNULL(TRY_CAST({r('I_ROD')} AS FLOAT), 0) > {xm} "
        f"THEN TRY_CAST({r('I_ROD')} AS FLOAT) "
        f"ELSE {xm} END"
    )
    return (f"CASE\n"
            f"                WHEN ISNULL({r('OPT_TYPE')},'') = 'MIX' THEN 0\n"
            f"                WHEN ISNULL({r('STK_TTL')},0) - ({eff_mult}) * ISNULL({r('OPT_MBQ')},0) > 0\n"
            f"                THEN ROUND(ISNULL({r('STK_TTL')},0) - ({eff_mult}) * ISNULL({r('OPT_MBQ')},0), 0)\n"
            f"                ELSE 0 END")


def md_join_sql(md_cols: Sequence[str]) -> str:
    """Part 4c-pre join to the MANUAL_DENSITY source — same keys as before."""
    j = "L.[WERKS] = A.[ST_CD] AND L.[MAJ_CAT] = A.[MAJ_CAT]"
    art_key = next((c for c in ["GEN_ART_NUMBER", "10_DIGIT", "ART_NUMBER", "ARTICLE_NUMBER"] if c in md_cols), None)
    if art_key:
        if art_key == "GEN_ART_NUMBER":
            j += f" AND L.[GEN_ART_NUMBER] = A.[{art_key}]"
        else:
            j += f" AND L.[GEN_ART_NUMBER] = TRY_CAST(TRY_CAST(A.[{art_key}] AS FLOAT) AS BIGINT)"
    if "CLR" in md_cols:
        j += " AND L.[CLR] = A.[CLR]"
    return j


def md_count_sql(table: str, md: Dict[str, str]) -> str:
    return (f"SELECT COUNT(*) FROM [{table}] L "
            f"INNER JOIN [{md['table']}] A WITH (NOLOCK) ON {md['join']} "
            f"WHERE ISNULL(TRY_CAST(A.[{md['col']}] AS FLOAT), 0) > 0")


# ── planning ────────────────────────────────────────────────────────────────
def plan_opt_calc(conn, table: str, *, table_exists, get_columns,
                  age_threshold, hold_days, excess_multiplier,
                  skip_hold_upc, apply_hold_seg_app, apply_hold_seg_gm,
                  md_sources: Sequence[str] = MD_SOURCES,
                  seg_sources: Sequence[str] = SEG_SOURCES,
                  one_growth: bool = False,
                  ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Look up what 4b–4d look up today (opt-sale grid, MANUAL_DENSITY
    source, SEG source, ACS_D type), then build_opt_ctx."""
    cols = get_columns(conn, table)
    opt_grid = None
    if "ACS_D" in cols and "ALC_D" in cols:
        row = conn.execute(text("""
            SELECT TOP 1 grid_name FROM [ARS_GRID_BUILDER]
            WHERE ISNULL(use_for_opt_sale, 0) = 1 AND UPPER(status) = 'ACTIVE'
            ORDER BY seq ASC
        """)).fetchone()
        opt_grid = row[0] if row else None
    md_source = None
    for src in md_sources:
        if not table_exists(conn, src):
            continue
        src_cols = get_columns(conn, src)
        if "MANUAL_DENSITY" in src_cols or "MANUAL_MBQ" in src_cols:
            md_source = (src, src_cols)
            break
    types = {r[0].upper(): r[1].lower() for r in conn.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"
    ), {"t": table}).fetchall()}
    params = dict(age_threshold=age_threshold, hold_days=hold_days,
                  excess_multiplier=excess_multiplier, skip_hold_upc=skip_hold_upc,
                  apply_hold_seg_app=apply_hold_seg_app, apply_hold_seg_gm=apply_hold_seg_gm)
    seg_src = None
    if suppress_parts({**params}):
        seg_src = next(
            (t for t in seg_sources
             if table_exists(conn, t)
             and {"MAJ_CAT", "SEG"} <= {c.upper() for c in get_columns(conn, t)}),
            None,
        )
    return build_opt_ctx(cols, opt_grid=opt_grid, md_source=md_source, seg_src=seg_src,
                         acs_type=types.get("ACS_D"), one_growth=one_growth, **params)


def build_opt_ctx(cols: Sequence[str], *, opt_grid: Optional[str],
                  md_source: Optional[Tuple[str, Sequence[str]]], seg_src: Optional[str],
                  acs_type: Optional[str], age_threshold, hold_days, excess_multiplier,
                  skip_hold_upc, apply_hold_seg_app, apply_hold_seg_gm,
                  one_growth: bool = False,
                  ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Everything the single pass needs, decided the way 4b–4d decide it
    today. (None, reason) when the single pass would not reproduce it."""
    sale_col = find_sale_col(cols)
    if not sale_col or "ACS_D" not in cols:
        return None, "no L-7 sale column or no ACS_D (the 4c block is skipped today)"

    opt = None
    if opt_grid and "ACS_D" in cols and "ALC_D" in cols:
        p = grid_prefix(opt_grid)
        if f"{p}_MBQ" in cols and f"{p}_DISP_Q" in cols:
            opt = {"grid": opt_grid, "mbq": f"{p}_MBQ", "disp": f"{p}_DISP_Q"}
            # One growth number ON (rule LST_ONE_GROWTH) and its columns
            # present → PER_OPT_SALE from ACS_D_BASE, MBQ − DISP × GR.
            # OFF leaves the dict exactly as before.
            if one_growth and {"ACS_D_BASE", "ACS_GR"} <= {str(c).upper() for c in cols}:
                opt["growth"] = True

    md = None
    if md_source:
        src, src_cols = md_source
        md_col = "MANUAL_DENSITY" if "MANUAL_DENSITY" in src_cols else (
                 "MANUAL_MBQ" if "MANUAL_MBQ" in src_cols else None)
        if md_col:
            md = {"table": src, "col": md_col, "join": md_join_sql(src_cols)}
    if md and (acs_type or "float").lower() != "float":
        return None, f"ACS_D is {acs_type}, not float"

    ctx: Dict[str, Any] = {
        "sale_col": sale_col,
        "has_auto": "AUTO_GEN_ART_SALE" in cols,
        "has_age": "AGE" in cols,
        "has_per_opt": "PER_OPT_SALE" in cols or opt is not None,
        "age_threshold": age_threshold,
        "hold_days": hold_days,
        "excess_multiplier": excess_multiplier,
        "skip_hold_upc": bool(skip_hold_upc),
        "apply_hold_seg_app": bool(apply_hold_seg_app),
        "apply_hold_seg_gm": bool(apply_hold_seg_gm),
        "opt": opt,
        "md": md,
        "seg_src": None,
    }
    if suppress_parts(ctx):
        ctx["seg_src"] = seg_src
    return ctx, None


def opt_calc_alters(ctx: Dict[str, Any], cols: Sequence[str], table: str) -> List[str]:
    """The ALTERs 4b–4d run today, in the same order (→ same column order)."""
    out = []
    if ctx["opt"] and "PER_OPT_SALE" not in cols:
        out.append(f"ALTER TABLE [{table}] ADD [PER_OPT_SALE] FLOAT NULL")
    for c in ("OPT_MBQ", "OPT_REQ", "EXCESS_STK", "OPT_MBQ_WH", "OPT_REQ_WH"):
        out.append(f"ALTER TABLE [{table}] ADD [{c}] FLOAT NULL")
    if suppress_parts(ctx):
        out.append(f"ALTER TABLE [{table}] ADD [SEG] NVARCHAR(50) NULL")
    for c in ("OPT_REQ_ROD", "MAX_DAILY_SALE", "ART_EXCESS"):
        out.append(f"ALTER TABLE [{table}] ADD [{c}] FLOAT NULL")
    return out


# ── the single pass ─────────────────────────────────────────────────────────
def opt_calc_single_pass_sql(ctx: Dict[str, Any], table: str) -> str:
    r0 = qualified()                                      # source row
    sets, joins = [], []

    md, opt, seg = ctx["md"], ctx["opt"], bool(ctx["seg_src"])
    if md:
        acs = _f(f"CASE WHEN A.[ST_CD] IS NOT NULL THEN TRY_CAST(A.[{md['col']}] AS FLOAT) ELSE L.[ACS_D] END")
        joins.append(f"LEFT JOIN [{md['table']}] A WITH (NOLOCK) ON {md['join']} "
                     f"AND ISNULL(TRY_CAST(A.[{md['col']}] AS FLOAT), 0) > 0")
        sets.append("L.[ACS_D] = X0.acs")
    else:
        acs = "L.[ACS_D]"
    pos = _f(per_opt_sale_expr(opt["mbq"], opt["disp"], r0, opt.get("growth", False))) if opt else "L.[PER_OPT_SALE]" if ctx["has_per_opt"] else "CAST(NULL AS FLOAT)"
    if opt:
        sets.append("L.[PER_OPT_SALE] = X0.pos")
    if seg:
        joins.append(f"LEFT JOIN {SEG_TABLE} S ON LTRIM(RTRIM(CAST(L.[MAJ_CAT] AS NVARCHAR(200)))) = S.MAJ_CAT_KEY")
        seg_v = "CASE WHEN S.MAJ_CAT_KEY IS NOT NULL THEN S.[SEG] ELSE L.[SEG] END"
        sets.append("L.[SEG] = X0.seg")
    else:
        seg_v = "L.[SEG]" if suppress_parts(ctx) else "CAST(NULL AS NVARCHAR(50))"

    r1 = qualified({"ACS_D": "X0.acs", "PER_OPT_SALE": "X0.pos"})
    mbq = _f(opt_mbq_expr(ctx, r1))
    mbq_wh_raw = _f(opt_mbq_wh_expr(ctx, r1))
    sup = suppress_parts(ctx, qualified({"SEG": "X0.seg"}))
    mbq_wh = f"CASE WHEN ({' OR '.join(sup)}) THEN X1.mbq ELSE X1.mbq_wh_raw END" if sup else "X1.mbq_wh_raw"

    r3 = qualified({"ACS_D": "X0.acs", "PER_OPT_SALE": "X0.pos",
                    "OPT_MBQ": "X1.mbq", "OPT_MBQ_WH": "X2.mbq_wh"})
    sets += [
        "L.[OPT_MBQ] = X1.mbq",
        "L.[OPT_REQ] = X3.req",
        "L.[OPT_MBQ_WH] = X2.mbq_wh",
        "L.[OPT_REQ_WH] = X3.req_wh",
        "L.[OPT_REQ_ROD] = X3.req_rod",
        "L.[MAX_DAILY_SALE] = X3.mds",
        "L.[ART_EXCESS] = X3.exc",
        "L.[EXCESS_STK] = X3.exc",
    ]
    return f"""
        UPDATE L SET {', '.join(sets)}
        FROM [{table}] L
        {' '.join(joins)}
        CROSS APPLY (SELECT {acs} AS acs, {pos} AS pos, {seg_v} AS seg) X0
        CROSS APPLY (SELECT {mbq} AS mbq, {mbq_wh_raw} AS mbq_wh_raw) X1
        CROSS APPLY (SELECT {mbq_wh} AS mbq_wh) X2
        CROSS APPLY (SELECT {_f(opt_req_expr(r3))} AS req,
                            {_f(opt_req_wh_expr(r3))} AS req_wh,
                            {_f(opt_req_rod_expr(r3))} AS req_rod,
                            {_f(max_daily_sale_expr(ctx, r3))} AS mds,
                            {_f(art_excess_expr(ctx, r3))} AS exc) X3
    """


def opt_calc_diag_sql(ctx: Dict[str, Any], table: str) -> str:
    """One read for the log: total excess and, with suppression, the counts
    the old path logged (suppressed rows, blank ST_STATUS, blank SEG)."""
    cols = ["SUM([ART_EXCESS]) AS exc_sum"]
    sup = suppress_parts(ctx)
    if sup:
        cols += [
            f"SUM(CASE WHEN ({' OR '.join(sup)}) THEN 1 ELSE 0 END) AS suppressed",
            "SUM(CASE WHEN LTRIM(RTRIM(CAST(ISNULL([ST_STATUS],'') AS NVARCHAR(50)))) = '' THEN 1 ELSE 0 END) AS st_blank",
            "SUM(CASE WHEN LTRIM(RTRIM(CAST(ISNULL([SEG],'') AS NVARCHAR(50)))) = '' THEN 1 ELSE 0 END) AS seg_blank",
        ]
    return f"SELECT {', '.join(cols)} FROM [{table}]"


def run_opt_calc_single_pass(conn, run: Callable[[Any, str], Any], table: str,
                             ctx: Dict[str, Any]) -> Dict[str, Any]:
    """#lst_seg (when needed) → the single UPDATE → one diagnostic read.
    Raises on failure (the caller then runs the old 4b–4d code)."""
    from app.services.listing_mp_lookup import drop_if_exists, seg_build_statements
    try:
        if ctx["seg_src"]:
            for sql in seg_build_statements(ctx["seg_src"]):
                run(conn, sql)
        run(conn, opt_calc_single_pass_sql(ctx, table))
    finally:
        if ctx["seg_src"]:
            try:
                run(conn, drop_if_exists(SEG_TABLE))
            except Exception:
                pass
    out: Dict[str, Any] = {}
    row = conn.execute(text(opt_calc_diag_sql(ctx, table))).fetchone()
    out["exc_sum"] = float(row[0] or 0)
    if suppress_parts(ctx):
        out["suppressed"], out["st_blank"], out["seg_blank"] = int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)
    if ctx["md"]:
        out["md_rows"] = conn.execute(text(md_count_sql(table, ctx["md"]))).scalar() or 0
    return out
