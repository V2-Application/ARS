"""
Listing Part 7 — the working table's calculated columns in the SELECT INTO.

FSD_LISTING_ALLOC_RUNTIME FS-LAR-25. Business rule LST_WORKING_CALC_IN_SELECT
(default INACTIVE → the pre-change code runs). listing_growth builds the MBQ
growth columns; this module adds what Part 7 then wrote with more passes:

    GH_MJ = 1, GH_<h> = hierarchy flag (1 when the MAJ_CAT is not in the
            hierarchy table)                         — ARS_GRID_HIERARCHY join
    H_MJ / H_<h> = (post-growth <h>_REQ > 0) × GH value
    SZ_APPLICABLE (info label, copied)
    PRI_CT% / SEC_CT% = Σ H / Σ GH × 100 over the Primary / Secondary grids
    ALLOC_FLAG = PRI_CT% >= 100

Before: SELECT INTO, growth passes, then ALTERs + one UPDATE for GH/H, one for
PRI/SEC_CT% (it had to read the GH/H values just written) and one for
ALLOC_FLAG. Now: CROSS APPLY layers give each value what it read before —
HH (GH/H from the hierarchy and the post-growth REQ), P (PRI/SEC from HH),
F (ALLOC_FLAG from P) — so everything lands in the one SELECT INTO. Columns
come out in the legacy ALTER order, typed as the ALTERs typed them, and the
legacy DEFAULT 0 constraints are added back afterwards (metadata only).
Grid-Builder-dynamic: hierarchy columns and grid groups are read at run time.
"""
import json
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

from app.services.listing_growth import growth_blocker, growth_columns

HIER_TABLE = "ARS_GRID_HIERARCHY"
HIER_INFO_ONLY_COLS = {"SZ_APPLICABLE"}
_SKIP_ART = {"GEN_ART_NUMBER", "ARTICLE_NUMBER", "GEN_ART", "VAR_ART"}


def grid_groups_from_rows(gb_rows: Iterable[Tuple[Any, Any, Any]]) -> Dict[str, str]:
    """{last hierarchy column UPPER: grid_group} + MJ — the Part 7 rule."""
    grid_groups: Dict[str, str] = {}
    gb_rows = list(gb_rows)
    try:
        for gn, hj, gg in gb_rows:
            try:
                h = json.loads(hj) if isinstance(hj, str) else hj
            except Exception:
                continue
            if not h or len(h) < 2:
                continue
            if any(x.upper() in _SKIP_ART for x in h):
                continue
            last = h[-1].upper()
            if last not in ("WERKS", "MAJ_CAT"):
                grid_groups[last] = gg
        grid_groups["MJ"] = next(
            (gg for gn, hj, gg in gb_rows if gn.upper() == "MJ"), "Primary"
        )
    except Exception:
        pass
    return grid_groups


def load_grid_groups(conn) -> Dict[str, str]:
    try:
        rows = conn.execute(text(
            "SELECT grid_name, hierarchy_columns, ISNULL(grid_group, 'None') "
            "FROM [ARS_GRID_BUILDER] WHERE UPPER(status)='ACTIVE' ORDER BY seq"
        )).fetchall()
    except Exception:
        return {}
    return grid_groups_from_rows(rows)


def hierarchy_columns(hier_cols: Sequence[str], grid_groups: Dict[str, str],
                      work_cols_upper: Iterable[str], req: Callable[[str], str],
                      h: str = "H") -> Dict[str, Any]:
    """GH/H/info items in the legacy ALTER order plus the PRI/SEC lists.
    `req(name)` renders the post-growth value of a REQ column."""
    work = {c.upper() for c in work_cols_upper}
    items: List[Tuple[str, str, str]] = []       # (column, sql type, expression)
    pri_gh, sec_gh, pri_h, sec_h = [], [], [], []

    def group(col_list_pri, col_list_sec, key, col):
        grp = grid_groups.get(key, "None")
        if grp == "Primary":
            col_list_pri.append(col)
        elif grp == "Secondary":
            col_list_sec.append(col)

    items.append(("GH_MJ", "INT", "1"))
    if grid_groups.get("MJ", "Primary") == "Primary":
        pri_gh.append("GH_MJ")
    elif grid_groups.get("MJ") == "Secondary":
        sec_gh.append("GH_MJ")
    for hc in hier_cols:
        if hc.upper() == "MAJ_CAT" or hc.upper() in HIER_INFO_ONLY_COLS:
            continue
        col = f"GH_{hc.upper()}"
        items.append((col, "INT",
                      f"CASE WHEN {h}.[MAJ_CAT] IS NULL THEN 1 "
                      f"ELSE ISNULL(TRY_CAST({h}.[{hc}] AS INT), 0) END"))
        group(pri_gh, sec_gh, hc.upper(), col)

    if "MJ_REQ" in work:
        items.append(("H_MJ", "INT", f"CASE WHEN ISNULL({req('MJ_REQ')}, 0) > 0 THEN 1 ELSE 0 END"))
    else:
        items.append(("H_MJ", "INT", "1"))
    if grid_groups.get("MJ", "Primary") == "Primary":
        pri_h.append("H_MJ")
    elif grid_groups.get("MJ") == "Secondary":
        sec_h.append("H_MJ")
    for hc in hier_cols:
        if hc.upper() == "MAJ_CAT" or hc.upper() in HIER_INFO_ONLY_COLS:
            continue
        col = f"H_{hc.upper()}"
        req_col = f"{hc.upper()}_REQ"
        hier_val = (f"CASE WHEN {h}.[MAJ_CAT] IS NULL THEN 1 "
                    f"ELSE ISNULL(TRY_CAST({h}.[{hc}] AS INT), 0) END")
        if req_col in work:
            expr = f"CASE WHEN ISNULL({req(req_col)}, 0) > 0 THEN 1 ELSE 0 END * ({hier_val})"
        else:
            expr = f"({hier_val})"
        items.append((col, "INT", expr))
        group(pri_h, sec_h, hc.upper(), col)

    hier_upper = {c.upper() for c in hier_cols}
    for info_col in HIER_INFO_ONLY_COLS:
        if info_col in hier_upper:
            items.append((info_col, "NVARCHAR(10)", f"{h}.[{info_col}]"))

    return {"items": items, "pri_gh": pri_gh, "sec_gh": sec_gh, "pri_h": pri_h, "sec_h": sec_h}


def _pct(h_list: List[str], gh_list: List[str], src: str) -> str:
    if h_list and gh_list:
        h_sum = " + ".join(f"ISNULL({src}.[{c}], 0)" for c in h_list)
        gh_sum = " + ".join(f"ISNULL({src}.[{c}], 0)" for c in gh_list)
        return (f"CASE WHEN ({gh_sum}) = 0 THEN 0 "
                f"ELSE ROUND(CAST(({h_sum}) AS FLOAT) / ({gh_sum}) * 100, 1) END")
    return "0"


DEFAULT_ZERO_TYPES = {"INT", "FLOAT"}


def working_select(listing_cols: Sequence[str], col_types: Optional[Dict[str, str]],
                   prefixes: Sequence[str], growth_pct: float,
                   hier_cols: Optional[Sequence[str]], grid_groups: Dict[str, str],
                   listing_table: str, final_table: str, elig_filter: bool,
                   hier_table: str = HIER_TABLE,
                   ) -> Tuple[Optional[str], Dict[str, Any], Optional[str]]:
    """(SELECT … INTO statement, info, blocker). hier_cols None → the
    hierarchy table is absent and Part 7 writes no GH/H/PRI/ALLOC_FLAG."""
    L = lambda c: f"L.[{c}]"                                    # noqa: E731
    replace, added, lifted = growth_columns(listing_cols, prefixes, growth_pct, L)
    blocker = growth_blocker(listing_cols, prefixes, added, replace, col_types)
    info: Dict[str, Any] = {"lifted": lifted, "hier": None, "defaults": []}
    if blocker:
        return None, info, blocker

    select = [f"{replace[c.upper()]} AS [{c}]" if c.upper() in replace else f"L.[{c}]"
              for c in listing_cols]
    select += [f"{expr} AS [{name}]" for name, expr in added]
    work_cols_upper = [c.upper() for c in listing_cols] + [n.upper() for n, _ in added]
    joins, applies = [], []

    if hier_cols is not None:
        req = lambda c: replace.get(c.upper(), f"L.[{c}]")       # noqa: E731
        hp = hierarchy_columns(hier_cols, grid_groups, work_cols_upper, req)
        new_names = [n for n, _, _ in hp["items"]] + ["PRI_CT%", "SEC_CT%", "ALLOC_FLAG"]
        for n in new_names:
            if n.upper() in set(work_cols_upper):
                return None, info, f"{n} already on the working table"
        if len({n.upper() for n in new_names}) != len(new_names):
            return None, info, "a hierarchy column name repeats"
        joins.append(f"LEFT JOIN [{hier_table}] H WITH (NOLOCK) ON L.[MAJ_CAT] = H.[MAJ_CAT]")
        applies.append("CROSS APPLY (SELECT " + ", ".join(
            f"CAST({expr} AS {typ}) AS [{n}]" for n, typ, expr in hp["items"]) + ") HH")
        applies.append(
            f"CROSS APPLY (SELECT CAST({_pct(hp['pri_h'], hp['pri_gh'], 'HH')} AS FLOAT) AS [PRI_CT%], "
            f"CAST({_pct(hp['sec_h'], hp['sec_gh'], 'HH')} AS FLOAT) AS [SEC_CT%]) P")
        applies.append("CROSS APPLY (SELECT CAST(CASE WHEN ISNULL(P.[PRI_CT%], 0) >= 100 "
                       "THEN 1 ELSE 0 END AS INT) AS [ALLOC_FLAG]) F")
        select += [f"HH.[{n}] AS [{n}]" for n, _, _ in hp["items"]]
        select += ["P.[PRI_CT%] AS [PRI_CT%]", "P.[SEC_CT%] AS [SEC_CT%]", "F.[ALLOC_FLAG] AS [ALLOC_FLAG]"]
        info["hier"] = hp
        info["defaults"] = [n for n, typ, _ in hp["items"] if typ in DEFAULT_ZERO_TYPES] \
            + ["PRI_CT%", "SEC_CT%", "ALLOC_FLAG"]

    where = "WHERE L.[ELIG_FLAG] = 1" if elig_filter else ""
    sql = f"""
        SELECT {', '.join(select)}
        INTO [{final_table}]
        FROM [{listing_table}] L
        {' '.join(joins)}
        {' '.join(applies)}
        {where}
    """
    return sql, info, None


def default_constraint_statements(final_table: str, cols: Sequence[str]) -> List[str]:
    """The DEFAULT 0 the legacy `ALTER … ADD col INT/FLOAT NULL DEFAULT 0` left
    on each column (SELECT INTO creates none). Metadata only."""
    return [f"ALTER TABLE [{final_table}] ADD DEFAULT 0 FOR [{c}]" for c in cols]


def apply_defaults(conn, run: Callable[[Any, str], Any], final_table: str, cols: Sequence[str]) -> None:
    for sql in default_constraint_statements(final_table, cols):
        try:
            run(conn, sql)
        except Exception as e:
            logger.warning(f"Part 7: {sql} failed: {str(e)[:150]}")
