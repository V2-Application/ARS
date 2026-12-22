"""
One growth number (option slot plan, Phase 1) — business rule LST_ONE_GROWTH.

Each store × MAJ_CAT has one display growth number, DISP_GR_DGR ("GR",
ARS_CALC_ST_MAJ_CAT; blank / 0 = 1). Today GR grows only the display
pieces, so a GR of 1.2 turns 84 slots of 10 pieces into 101 slots of 10.

With the rule ON the same GR also grows the pieces each slot holds:

    display used     = DISP_Q × GR            (Grid Builder MBQ, unchanged)
    pieces per slot  = ACS_D × GR             (listing Part 3.5 / 3.7, set once)
    slots planned    = DISP_Q × CONT ÷ ACS_D  (Grid Builder OPT_CNT, no GR)

so the wall keeps 84 slots and each holds 12 pieces. Every later step reads
the listing's ACS_D and follows by itself (OPT_TYPE display check, OPT_MBQ,
OPT_MBQ_WH, allocation display rounds, OPT_STATUS). The per-option sale rate
(Part 4b) is the one reader that must not take the grown value: it counts
options with the original ACS_D and leaves the display growth out of the
grid MBQ, so growth is not counted twice (see ``per_opt_sale_growth_expr``).

Columns written on every run (both modes, same UPDATE, no extra pass):
    ACS_D_BASE  ACS_D from the master before growth
    ACS_GR      growth used (1 when the rule is OFF or GR is blank / 0)

OFF (the default) = exactly today's ACS_D, OPT_CNT and PER_OPT_SALE.
Rollback = switch the rule off (Settings › Business Rules); no deploy.
"""
from typing import Dict, List, Optional

RULE_KEY = "LST_ONE_GROWTH"
GR_COL = "DISP_GR_DGR"


def _rule_flag(key: str, default: bool) -> bool:
    # Indirection so tests pin the rule without touching ARS_BUSINESS_RULES
    # (tests/conftest.py: the rules loader would connect and seed rows).
    from app.services.business_rules import rule_flag
    return rule_flag(key, default)


def is_on() -> bool:
    """Rule state; missing row / unreachable table → OFF (today)."""
    try:
        return bool(_rule_flag(RULE_KEY, False))
    except Exception:
        return False


def gr_sql(ref: str) -> str:
    """GR as a float; blank, 0 or negative → 1 (no growth)."""
    return (f"(CASE WHEN ISNULL(TRY_CAST({ref} AS FLOAT), 0) <= 0 THEN 1 "
            f"ELSE TRY_CAST({ref} AS FLOAT) END)")


# ── Readers outside the listing (1SZ, BIN2BIN, Grid Hierarchy depth) ────────
def acs_sql(acs_ref: str, gr_ref: Optional[str], on: bool) -> str:
    """ACS_D as the listing uses it, for a report that reads a grid table
    (ARS_GRID_MJ / a grid's OUTPUT_TABLE carry ACS_D and DISP_GR_DGR):
    ON  → ACS_D × GR (blank / 0 / negative GR = 1), as listing Part 3.5;
    OFF → the column as it is (today). gr_ref None (no GR column) → as OFF.
    The MSA vs Alloc review needs nothing: it reads the run's listing rows,
    whose ACS_D is already the listing's."""
    if on and gr_ref:
        return f"(TRY_CAST({acs_ref} AS FLOAT) * {gr_sql(gr_ref)})"
    return acs_ref


# ── Listing Part 3.5 ─────────────────────────────────────────────────────────
def part35_acs_sets(acs_src: str, calc_cols, on: bool,
                    listing_alias: str = "L", calc_alias: str = "C") -> List[str]:
    """SET parts for the Part 3.5 UPDATE (… FROM listing L JOIN calc C).

    OFF: ACS_D exactly as today; ACS_D_BASE = the same value, ACS_GR = 1.
    ON : ACS_D = master ACS_D × GR; ACS_D_BASE = master ACS_D; ACS_GR = GR.
    ON without a DISP_GR_DGR column on the master behaves like OFF.
    """
    base = f"TRY_CAST({calc_alias}.[{acs_src}] AS FLOAT)"
    has_gr = GR_COL in {str(c).upper() for c in calc_cols}
    if on and has_gr:
        gr = gr_sql(f"{calc_alias}.[{GR_COL}]")
        return [f"{listing_alias}.[ACS_D] = {base} * {gr}",
                f"{listing_alias}.[ACS_D_BASE] = {base}",
                f"{listing_alias}.[ACS_GR] = {gr}"]
    return [f"{listing_alias}.[ACS_D] = {base}",
            f"{listing_alias}.[ACS_D_BASE] = {base}",
            f"{listing_alias}.[ACS_GR] = 1"]


# ── Listing Part 3.7 (MIX lines) ─────────────────────────────────────────────
def mix_acs_exprs(acs_src: Optional[str], calc_cols, on: bool,
                  calc_alias: str = "C") -> Dict[str, str]:
    """Aggregate expressions for the MIX-line staging SELECT (GROUP BY store ×
    MAJ_CAT, LEFT JOIN calc C). The ACS_D expression is today's
    ``MAX(TRY_CAST(C.[acs] AS FLOAT))`` when OFF."""
    if not acs_src:
        return {"ACS_D": "NULL", "ACS_D_BASE": "NULL", "ACS_GR": "1"}
    base = f"TRY_CAST({calc_alias}.[{acs_src}] AS FLOAT)"
    has_gr = GR_COL in {str(c).upper() for c in calc_cols}
    if on and has_gr:
        gr = gr_sql(f"{calc_alias}.[{GR_COL}]")
        return {"ACS_D": f"MAX({base} * {gr})",
                "ACS_D_BASE": f"MAX({base})",
                "ACS_GR": f"ISNULL(MAX({gr}), 1)"}
    return {"ACS_D": f"MAX({base})", "ACS_D_BASE": f"MAX({base})", "ACS_GR": "1"}


# ── Listing Part 4b (per-option sale rate) ───────────────────────────────────
def per_opt_sale_growth_expr(opt_mbq_ref: str, opt_disp_ref: str, alc_ref: str,
                             base_ref: str, gr_ref: str) -> str:
    """PER_OPT_SALE with the rule ON.

    Today:  ((MBQ − DISP) ÷ DISP × ACS_D) ÷ ALC_D, where the grid MBQ holds
            DISP × GR — with GR ≠ 1 the display growth leaks into the "sale".
    ON:     ((MBQ − DISP × GR) ÷ DISP × ACS_D_BASE) ÷ ALC_D — options counted
            with the original ACS_D and the display growth taken out, because
            ACS_D (grown) already carries it. Same value as today when GR = 1.
    Refs are SQL column references (already bracketed / qualified)."""
    return (f"ROUND(CASE\n"
            f"                        WHEN ISNULL({opt_disp_ref},0) = 0 OR ISNULL({alc_ref},0) = 0 THEN 0\n"
            f"                        ELSE ((ISNULL({opt_mbq_ref},0) - ISNULL({opt_disp_ref},0) * ISNULL({gr_ref},1))\n"
            f"                               / NULLIF({opt_disp_ref},0) * ISNULL({base_ref},0)) / NULLIF({alc_ref},0)\n"
            f"                    END, 2)")


# ── Grid Builder OPT_CNT ─────────────────────────────────────────────────────
def opt_cnt_sql(acs_col: str, on: bool) -> str:
    """Grid Builder OPT_CNT expression.
    OFF: ROUND(DISP_Q × GR × CONT ÷ ACS_D, 0)  (today)
    ON : ROUND(DISP_Q × CONT ÷ ACS_D, 0)       (slots planned, no GR)"""
    gr_part = ("" if on else
               f"\n                                 * CASE WHEN ISNULL(TRY_CAST([{GR_COL}] AS FLOAT), 0) = 0 THEN 1"
               f"\n                                        ELSE TRY_CAST([{GR_COL}] AS FLOAT) END")
    return (f"CASE\n"
            f"                        WHEN ISNULL(TRY_CAST([CONT] AS FLOAT), 0) = 0 THEN 0\n"
            f"                        WHEN ISNULL(TRY_CAST([{acs_col}] AS FLOAT), 0) = 0 THEN 0\n"
            f"                        ELSE ROUND(ISNULL(TRY_CAST([DISP_Q] AS FLOAT), 0)"
            f"{gr_part}\n"
            f"                                 * TRY_CAST([CONT] AS FLOAT)\n"
            f"                                 / TRY_CAST([{acs_col}] AS FLOAT), 0)\n"
            f"                    END")
