"""
Listing Part 7 — MBQ growth computed inside the SELECT INTO.

FSD_LISTING_ALLOC_RUNTIME FS-LAR-25 (growth part). Business rule
LST_WORKING_CALC_IN_SELECT (default INACTIVE → the pre-change code runs).

Per grid prefix p (MJ always + every active, non-pivot Grid Builder grid —
dynamic) whose p_MBQ is on the listing, with g = mj_req_growth_pct:

    p_MBQ_ORIG = p_MBQ                       p_REQ_ORIG = p_REQ
    p_MBQ_REV  = ROUND(p_MBQ_ORIG × g / 100, 0)
    p_REQ_REV  = MAX(0, ROUND(p_MBQ_REV − p_STK_TTL, 0))
                 MJ (when MJ_STK_TTL_ORIG exists): MIN(WITH_EXC, NO_EXC), refreshing
                 MJ_REQ_WITH_EXC (vs raw MJ_STK_TTL_ORIG) / MJ_REQ_NO_EXC (vs MJ_STK_TTL)
    g ≠ 100 →  p_MBQ = p_MBQ_REV, p_REQ = p_REQ_REV

Before: the working table was copied with SELECT INTO, then per prefix 4
ALTERs + up to 6 full UPDATEs (54 passes over 9.2M rows, ~1,300 s on
2026-10-18). Now the same values are column expressions of that SELECT INTO:
zero extra passes.

Parity: each prefix reads only its own columns plus MJ_STK_TTL_ORIG, none of
which growth writes, so evaluating every prefix from the source row equals the
legacy one-prefix-at-a-time order. Each value is CAST to FLOAT exactly where
the legacy path stored it in a FLOAT column, the promoted columns stay in
their place, and the new columns are appended in the legacy ALTER order — the
working table comes out with the same columns, order, types and values.
"""
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

GROWTH_SUFFIXES = ("_MBQ_ORIG", "_MBQ_REV", "_REQ_ORIG", "_REQ_REV")


def grid_prefixes_from_rows(rows: Iterable[Tuple[str, int]]) -> List[str]:
    """MJ first, then each active non-pivot grid's prefix (MJ_FAB → FAB),
    de-duplicated in Grid Builder order — the legacy discovery rule."""
    prefixes: List[str] = ["MJ"]
    for gn, po in rows:
        if int(po or 0) == 1:
            continue
        p = str(gn).upper()
        if p.startswith("MJ_"):
            p = p[3:]
        if p and p not in prefixes:
            prefixes.append(p)
    return prefixes


def discover_grid_prefixes(conn) -> List[str]:
    try:
        rows = conn.execute(text("""
            SELECT grid_name, ISNULL(pivot_only, 0) AS po
            FROM [ARS_GRID_BUILDER]
            WHERE UPPER(status) = 'ACTIVE'
        """)).fetchall()
    except Exception as _gx:
        logger.warning(f"grid prefix discovery for MBQ lift failed: {_gx}")
        rows = []
    return grid_prefixes_from_rows(rows)


def _f(expr: str) -> str:
    """A value the legacy path stored in a FLOAT NULL column."""
    return f"CAST({expr} AS FLOAT)"


def plain(name: str) -> str:
    """Unqualified [COL] reference (the SELECT INTO reads one table)."""
    return f"[{name}]"


def growth_columns(listing_cols: Sequence[str], prefixes: Sequence[str],
                   growth_pct: float, r: Callable[[str], str] = plain,
                   ) -> Tuple[Dict[str, str], List[Tuple[str, str]], List[str]]:
    """({existing column UPPER: replacement expression},
        [(new column, expression)] in legacy ALTER order,
        lifted prefixes) — for one growth_pct. `r` renders a source column
    reference (plain [COL], or L.[COL] once other tables are joined)."""
    cols_upper = {c.upper() for c in listing_cols}
    replace: Dict[str, str] = {}
    added: List[Tuple[str, str]] = []
    lifted: List[str] = []
    g = float(growth_pct)
    for p in prefixes:
        mbq, req, stk = f"{p}_MBQ", f"{p}_REQ", f"{p}_STK_TTL"
        if mbq.upper() not in cols_upper:
            continue
        has_req = req.upper() in cols_upper
        has_stk = stk.upper() in cols_upper

        mbq_orig = _f(r(mbq))
        mbq_rev = _f(f"ROUND(ISNULL({mbq_orig}, 0) * {g} / 100.0, 0)")
        req_rev = None
        if has_req and has_stk:
            if p == "MJ" and "MJ_STK_TTL_ORIG" in cols_upper:
                with_exc = (
                    f"CASE WHEN ISNULL({mbq_rev}, 0) - ISNULL({r('MJ_STK_TTL_ORIG')}, 0) > 0 "
                    f"THEN ROUND(ISNULL({mbq_rev}, 0) - ISNULL({r('MJ_STK_TTL_ORIG')}, 0), 0) "
                    f"ELSE 0 END"
                )
                no_exc = (
                    f"CASE WHEN ISNULL({mbq_rev}, 0) - ISNULL({r(stk)}, 0) > 0 "
                    f"THEN ROUND(ISNULL({mbq_rev}, 0) - ISNULL({r(stk)}, 0), 0) "
                    f"ELSE 0 END"
                )
                min_branch = f"CASE WHEN ({with_exc}) < ({no_exc}) THEN ({with_exc}) ELSE ({no_exc}) END"
                replace["MJ_REQ_WITH_EXC"] = _f(with_exc)
                replace["MJ_REQ_NO_EXC"] = _f(no_exc)
                req_rev = _f(f"CASE WHEN ({min_branch}) > 0 THEN ({min_branch}) ELSE 0 END")
            else:
                req_rev = _f(
                    f"CASE WHEN ISNULL({mbq_rev}, 0) - ISNULL({r(stk)}, 0) > 0 "
                    f"THEN ROUND(ISNULL({mbq_rev}, 0) - ISNULL({r(stk)}, 0), 0) "
                    f"ELSE 0 END"
                )
        req_rev_or_null = req_rev or "CAST(NULL AS FLOAT)"

        added.append((f"{p}_MBQ_ORIG", mbq_orig))
        added.append((f"{p}_MBQ_REV", mbq_rev))
        if has_req:
            added.append((f"{p}_REQ_ORIG", _f(r(req))))
            added.append((f"{p}_REQ_REV", req_rev_or_null))

        if g != 100.0:
            replace[mbq.upper()] = mbq_rev
            if has_req:
                replace[req.upper()] = req_rev_or_null
            lifted.append(p)
    return replace, added, lifted


def growth_blocker(listing_cols: Sequence[str], prefixes: Sequence[str],
                   added: List[Tuple[str, str]], replace: Dict[str, str],
                   col_types: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Reason the SELECT INTO cannot reproduce the legacy result, else None."""
    cols_upper = {c.upper() for c in listing_cols}
    if col_types is not None:
        for c in replace:
            t = (col_types.get(c) or "").lower()
            if t and t != "float":
                # legacy UPDATE keeps the column's type; a FLOAT expression would not
                return f"{c} is {t}, not float"
    for name, _ in added:
        if name.upper() in cols_upper:
            # legacy: ALTER fails silently and the snapshot fills only NULLs
            return f"{name} already on the listing"
    seen = set()
    for name, _ in added:
        if name.upper() in seen:
            return f"{name} generated twice"
        seen.add(name.upper())
    for c in ("MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC"):
        if c in replace and c not in cols_upper:
            return f"{c} missing (legacy UPDATE would fail)"
    return None


def growth_select_list(listing_cols: Sequence[str], prefixes: Sequence[str],
                       growth_pct: float, col_types: Optional[Dict[str, str]] = None,
                       ) -> Tuple[Optional[str], List[str], Optional[str]]:
    """(select list for SELECT … INTO, lifted prefixes, blocker).
    col_types = {COLUMN UPPER: data_type} of the listing (guards in-place
    replacement)."""
    replace, added, lifted = growth_columns(listing_cols, prefixes, growth_pct)
    blocker = growth_blocker(listing_cols, prefixes, added, replace, col_types)
    if blocker:
        return None, lifted, blocker
    parts = [
        f"{replace[c.upper()]} AS [{c}]" if c.upper() in replace else f"[{c}]"
        for c in listing_cols
    ]
    parts += [f"{expr} AS [{name}]" for name, expr in added]
    return ", ".join(parts), lifted, None


def column_types(conn, table: str) -> Dict[str, str]:
    return {r[0].upper(): r[1].lower() for r in conn.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"
    ), {"t": table}).fetchall()}
