"""
MIX lines — listing Part 3.7 (option slot plan, Phase 2).

Every option of a store × MAJ_CAT that Part 3.6 tags MIX (leftover pieces, not
worth a slot of its own) is rolled into a MIX line: GEN_ART_NUMBER 0, CLR /
GEN_ART_DESC / OPT_TYPE 'MIX', the stock and sale columns summed, ACS_D / ALC_D
from ARS_CALC_ST_MAJ_CAT. MIX lines are never allocated (engine rule
R02_NOT_MIX), so the grain below never changes what ships.

The Listing page's MIX-LINE AGGREGATION picks the grain:

    st_maj_rng  MAJ + RNG  one MIX line per store × MAJ_CAT × RNG_SEG  (default)
    st_maj      MAJ only   one MIX line per store × MAJ_CAT             (the old lines)
    each        Each       no merge — every MIX option stays its own line

Until 2026-12-04 Part 3.7 made one line per store × MAJ_CAT for both MAJ + RNG
and MAJ only (RNG_SEG blank), whatever the page said. Rollback = pick MAJ only.

A MIX option's RNG_SEG is the product master's (vw_master_product, read from
#lst_mp when the run built it), trimmed, 'NA' when blank — the same value Part 4
pre-resolve writes on every other listing row. An article missing from the
master gives a MIX line with RNG_SEG NULL, as any other listing row missing
there. Per store × MAJ_CAT the MIX pieces are the same in every mode; only the
number of lines that carry them changes.

Example (HN42 YBW_PYJAMA, run 20261204_141559_757): one MIX line of 20 pieces
today; by segment P 4 + V 15 + E 1 = 20 pieces on 3 lines (13 MIX designs).
"""
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

MODES = ("st_maj_rng", "st_maj", "each")
DEFAULT_MODE = "st_maj_rng"
_ALIASES = {"aggregate": "st_maj", "mark": "each"}
LABELS = {"st_maj_rng": "MAJ + RNG", "st_maj": "MAJ only", "each": "Each"}

SEG_COL = "RNG_SEG"
SEG_TABLE = "#mix_seg"
MP_VIEW = "vw_master_product"
MP_TABLE = "#lst_mp"

# Today's Part 3.7 strings (MAJ only, and MAJ + RNG when the lookup fails).
_STORE_MAJ = {
    "select": "CAST(NULL AS NVARCHAR(100)) AS [RNG_SEG]",
    "join": "",
    "group_by": "L.[WERKS], L.[MAJ_CAT]",
    "label": "per (WERKS, MAJ_CAT) — max 1 MIX per store×MAJ_CAT",
}


def normalise_mode(value: Any) -> Tuple[str, bool]:
    """(mode, unknown). Legacy 'aggregate' → st_maj, 'mark' → each; blank →
    the default; anything else → the default with unknown=True."""
    m = str(value or DEFAULT_MODE).strip().lower()
    m = _ALIASES.get(m, m)
    if m not in MODES:
        return DEFAULT_MODE, True
    return m, False


def by_segment(mode: str) -> bool:
    return mode == "st_maj_rng"


def seg_value_sql(ref: str) -> str:
    """RNG_SEG as Part 4 pre-resolve writes it (mp_set_parts, text column)."""
    return f"ISNULL(LTRIM(RTRIM(CAST({ref} AS NVARCHAR(200)))), 'NA')"


def drop_sql(tbl: str = SEG_TABLE) -> str:
    return f"IF OBJECT_ID('tempdb..{tbl}') IS NOT NULL DROP TABLE {tbl}"


def seg_lookup_statements(listing_table: str, source: str, seg_col: str = SEG_COL) -> List[str]:
    """#mix_seg = one row per MIX article: ARTICLE_NUMBER, RNG_SEG.
    `source` = #lst_mp (already one row per article) or the view (several rows
    per article possible; the lowest segment is kept — on 4-Dec no article
    had two segments)."""
    src = f"{source} MP" if source.startswith("#") else f"[{source}] MP WITH (NOLOCK)"
    seg = seg_value_sql(f"MP.[{seg_col}]")
    return [
        drop_sql(),
        f"""
        SELECT X.[ARTICLE_NUMBER], X.[{SEG_COL}]
        INTO {SEG_TABLE}
        FROM (
            SELECT MP.[ARTICLE_NUMBER] AS [ARTICLE_NUMBER],
                   {seg} AS [{SEG_COL}],
                   ROW_NUMBER() OVER (PARTITION BY MP.[ARTICLE_NUMBER] ORDER BY {seg}) AS [_RN]
            FROM {src}
            WHERE MP.[ARTICLE_NUMBER] IN (
                SELECT DISTINCT [GEN_ART_NUMBER] FROM [{listing_table}]
                WHERE [OPT_TYPE] = 'MIX' AND [GEN_ART_NUMBER] IS NOT NULL)
        ) X
        WHERE X.[_RN] = 1
        """,
        f"CREATE UNIQUE CLUSTERED INDEX UX_mix_seg ON {SEG_TABLE} ([ARTICLE_NUMBER])",
    ]


def _view_seg_column(conn, view: str) -> Optional[str]:
    row = conn.execute(text(
        "SELECT TOP 1 COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = :t AND UPPER(COLUMN_NAME) = :c"
    ), {"t": view, "c": SEG_COL}).fetchone()
    return row[0] if row else None


def build_seg_lookup(conn, run: Callable[[Any, str], Any], listing_table: str,
                     mp_lookup: Optional[Dict[str, Any]], view: str = MP_VIEW) -> Optional[str]:
    """Build #mix_seg from #lst_mp when it holds RNG_SEG, else from the view.
    Returns the source used; None when neither works (the caller then makes
    the MAJ only lines and says so in the log)."""
    try:
        seg_col = _view_seg_column(conn, view)
    except Exception as e:
        logger.warning(f"Part 3.7: {view} columns unreadable ({str(e)[:150]})")
        seg_col = None
    if not seg_col:
        logger.warning(f"Part 3.7: {view} has no {SEG_COL} — MIX lines per store × MAJ_CAT")
        return None
    sources = []
    if mp_lookup and SEG_COL in {str(c).upper() for c in mp_lookup.get("cols", ())}:
        sources.append(MP_TABLE)
    sources.append(view)
    for src in sources:
        try:
            for sql in seg_lookup_statements(listing_table, src, seg_col):
                run(conn, sql)
            return src
        except Exception as e:
            logger.warning(f"Part 3.7: {SEG_COL} lookup from {src} failed ({str(e)[:150]})")
            try:
                conn.rollback()
            except Exception:
                pass
            drop_seg_lookup(conn, run)
    return None


def drop_seg_lookup(conn, run: Callable[[Any, str], Any]) -> None:
    try:
        run(conn, drop_sql())
    except Exception:
        pass


def staging_parts(seg_ready: bool) -> Dict[str, str]:
    """SELECT column, extra join, GROUP BY and log label of the MIX staging
    query. seg_ready=False → today's strings exactly."""
    if not seg_ready:
        return dict(_STORE_MAJ)
    return {
        "select": f"S.[{SEG_COL}] AS [{SEG_COL}]",
        "join": f"LEFT JOIN {SEG_TABLE} S ON S.[ARTICLE_NUMBER] = L.[GEN_ART_NUMBER]",
        "group_by": f"L.[WERKS], L.[MAJ_CAT], S.[{SEG_COL}]",
        "label": "per (WERKS, MAJ_CAT, RNG_SEG) — max 1 MIX per store×MAJ_CAT×range segment",
    }


def dupes_sql(listing_table: str, seg_ready: bool) -> str:
    """Lines breaking 'max 1 MIX line per group' (0 expected)."""
    keys = "[WERKS], [MAJ_CAT]" + (f", [{SEG_COL}]" if seg_ready else "")
    return (f"SELECT COUNT(*) FROM (SELECT {keys}, COUNT(*) AS cnt "
            f"FROM [{listing_table}] WHERE [OPT_TYPE] = 'MIX' "
            f"GROUP BY {keys} HAVING COUNT(*) > 1) X")


def staging_select_sql(listing_table: str, staging: str, acs_expr: str, alc_expr: str,
                       growth_select: str, parts: Dict[str, str], sum_select_clause: str,
                       calc_join: str) -> str:
    """Part 3.7 MIX staging query (SELECT … INTO staging). `parts` from
    staging_parts(); the rest as listing.py builds them (one_growth's ACS_D,
    the summed numeric columns, the ARS_CALC_ST_MAJ_CAT join)."""
    return f"""
                    SELECT
                        L.[WERKS], MAX(L.[RDC]) AS [RDC], L.[MAJ_CAT],
                        CAST(0 AS BIGINT) AS [GEN_ART_NUMBER],
                        CAST('MIX' AS NVARCHAR(100)) AS [CLR],
                        CAST('MIX' AS NVARCHAR(500)) AS [GEN_ART_DESC],
                        CAST(0 AS BIT) AS [IS_NEW],
                        CAST('MIX' AS NVARCHAR(10)) AS [OPT_TYPE],
                        CAST({acs_expr} AS FLOAT) AS [ACS_D],
                        CAST({alc_expr} AS FLOAT) AS [ALC_D],
                        {growth_select}{parts['select']}
                        {sum_select_clause}
                    INTO {staging}
                    FROM [{listing_table}] L
                    {calc_join}
                    {parts['join']}
                    WHERE L.[OPT_TYPE] = 'MIX'
                    GROUP BY {parts['group_by']}
                """
