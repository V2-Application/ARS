"""
Listing — product master (vw_master_product) read once per run.

FSD_LISTING_ALLOC_RUNTIME FS-LAR-20. Business rule LST_MP_ONCE (default
INACTIVE → the pre-change code runs unchanged).

Before: the view was joined to the whole listing three times —
  Part 3.6         GEN_ART_DESC on all 13.4M rows (4.4M MIX rows of which
                   Part 3.7 deletes minutes later)
  Part 4 pre-res.  the grid attribute columns (FAB, FIT, RNG_SEG, …) on 9.2M rows
  Part 4c          SEG per MAJ_CAT (only when a hold-suppression toggle is set)
The view's key ARTICLE_NUMBER = ISNULL(MAS.ARTICLE_NUMBER, 0) is an
expression, so every join builds the whole view.

After (rule ACTIVE):
  Part 3.6  #lst_mp  = one read of the view for the articles on the listing
                       (+ article 0 — Part 3.7's MIX lines), one row per
                       article, clustered on ARTICLE_NUMBER. GEN_ART_DESC is
                       NOT written here any more.
  Part 4    ONE UPDATE from #lst_mp writes the attribute columns AND
            GEN_ART_DESC (only where still NULL — MIX lines keep 'MIX').
            The 3.6 pass over 13.4M rows disappears.
  Part 4c   #lst_seg = the same per-MAJ_CAT MAX(SEG) aggregate, then the
            same join. Alone this saves nothing; it lets the combined 4c
            pass (FS-LAR-23) join a small table.

Column expressions are the pre-change strings (mp_set_parts); only the
source changes from the view to #lst_mp. Grid-Builder-dynamic: the attribute
columns come from the active grids' hierarchy_columns, as before. Any failure
falls back to the view path for that step.

Parity hazard (FS-LAR-20 H1): when the view holds several rows for one
ARTICLE_NUMBER, the old UPDATE … FROM took an arbitrary one; #lst_mp keeps
one deterministically (non-NULL description first) and logs the count.
Results are identical only when that count is 0.
"""
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set

from loguru import logger
from sqlalchemy import text

MP_VIEW = "vw_master_product"
MP_TABLE = "#lst_mp"
_MP_RAW = "#lst_mp_raw"
SEG_TABLE = "#lst_seg"
LISTING_DIRECT_COLS = {"WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"}
_NUM = {'bigint', 'int', 'smallint', 'tinyint', 'float', 'real', 'decimal',
        'numeric', 'money', 'smallmoney'}


def drop_if_exists(tbl: str) -> str:
    return f"IF OBJECT_ID('tempdb..{tbl}') IS NOT NULL DROP TABLE {tbl}"


# ── Which columns (same rules as Part 4 pre-resolve) ─────────────────────────
def view_column_maps(conn, view: str = MP_VIEW):
    """({UPPER: data_type}, {UPPER: actual name}) of the view."""
    rows = conn.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = :t"
    ), {"t": view}).fetchall()
    return ({r[0].upper(): r[1].lower() for r in rows},
            {r[0].upper(): r[0] for r in rows})


def active_grid_hierarchies(conn) -> List[List[str]]:
    """hierarchy_columns of every active, non-pivot grid — the same rows
    Part 4 reads (status ACTIVE, pivot_only = 0)."""
    import json
    rows = conn.execute(text("""
        SELECT hierarchy_columns
        FROM [ARS_GRID_BUILDER]
        WHERE UPPER(status) = 'ACTIVE'
          AND ISNULL(pivot_only, 0) = 0
        ORDER BY seq ASC
    """)).fetchall()
    out = []
    for r in rows:
        try:
            h = json.loads(r[0]) if isinstance(r[0], str) else r[0]
            out.append(list(h or []))
        except Exception:
            pass
    return out


def mp_needed_columns(hierarchies: Iterable[Sequence[str]], mp_cols_upper: Set[str]) -> Set[str]:
    """Hierarchy columns not on the listing directly but present on the view."""
    needed: Set[str] = set()
    for h in hierarchies:
        for hc in (h or []):
            hcu = str(hc).upper()
            if hcu not in LISTING_DIRECT_COLS and hcu in mp_cols_upper:
                needed.add(hcu)
    return needed


def mp_set_parts(mp_needed_cols: Iterable[str], mp_type_map: Dict[str, str],
                 mp_actual_map: Dict[str, str], keep_on_mix: Iterable[str] = ()) -> List[str]:
    """Part 4 pre-resolve SET list (alias L = listing, MP = source).

    keep_on_mix: columns Part 3.7 already wrote on the MIX lines (RNG_SEG when
    the lines are per range segment). A MIX line is article 0, which the
    master would only hold by accident (its key is ISNULL(ARTICLE_NUMBER, 0));
    those columns keep the line's value. Empty (the default) = the
    pre-change strings exactly."""
    keep = {str(c).upper() for c in keep_on_mix}
    parts = []
    for mc in sorted(mp_needed_cols):
        actual = mp_actual_map.get(mc, mc)
        if mp_type_map.get(mc, '') in _NUM:
            expr = f"ISNULL(TRY_CAST(MP.[{actual}] AS BIGINT), 0)"
        else:
            expr = f"ISNULL(LTRIM(RTRIM(CAST(MP.[{actual}] AS NVARCHAR(200)))), 'NA')"
        if mc.upper() in keep:
            expr = (f"CASE WHEN L.[OPT_TYPE] = 'MIX' AND L.[GEN_ART_NUMBER] = 0 "
                    f"THEN L.[{mc}] ELSE {expr} END")
        parts.append(f"L.[{mc}] = {expr}")
    return parts


# ── #lst_mp ─────────────────────────────────────────────────────────────────
def mp_build_statements(listing_table: str, cols_actual: Sequence[str],
                        desc_actual: Optional[str], view: str = MP_VIEW) -> List[str]:
    """One read of the view, restricted to the listing's articles + 0, one
    row per ARTICLE_NUMBER (non-NULL description first)."""
    sel = [f"MP.[{c}] AS [{c}]" for c in cols_actual]
    if desc_actual:
        sel.insert(0, f"MP.[{desc_actual}] AS [GEN_ART_DESC]")
    order = (
        [f"CASE WHEN MP.[{desc_actual}] IS NULL THEN 1 ELSE 0 END"] if desc_actual else []
    ) + [f"LTRIM(RTRIM(CAST(MP.[{c}] AS NVARCHAR(200))))" for c in cols_actual] or ["(SELECT NULL)"]
    sel_sql = "".join(f", {s}" for s in sel)
    keep = ", ".join(["[ARTICLE_NUMBER]"] + (["[GEN_ART_DESC]"] if desc_actual else [])
                     + [f"[{c}]" for c in cols_actual])
    return [
        drop_if_exists(_MP_RAW),
        drop_if_exists(MP_TABLE),
        f"""
        SELECT MP.[ARTICLE_NUMBER] AS [ARTICLE_NUMBER]{sel_sql},
               ROW_NUMBER() OVER (PARTITION BY MP.[ARTICLE_NUMBER]
                                  ORDER BY {', '.join(order)}) AS [_RN]
        INTO {_MP_RAW}
        FROM [{view}] MP WITH (NOLOCK)
        WHERE MP.[ARTICLE_NUMBER] IN (
            SELECT [GEN_ART_NUMBER] FROM [{listing_table}] WHERE [GEN_ART_NUMBER] IS NOT NULL
            UNION SELECT 0)
        """,
        f"SELECT {keep} INTO {MP_TABLE} FROM {_MP_RAW} WHERE [_RN] = 1",
        f"CREATE UNIQUE CLUSTERED INDEX UX_lst_mp ON {MP_TABLE} ([ARTICLE_NUMBER])",
    ]


def build_mp_lookup(conn, run: Callable[[Any, str], Any], listing_table: str,
                    mp_needed_cols: Set[str], mp_actual_map: Dict[str, str],
                    view: str = MP_VIEW) -> Optional[Dict[str, Any]]:
    """Build #lst_mp. None on any failure (caller keeps the view path)."""
    desc_actual = mp_actual_map.get("GEN_ART_DESC")
    cols_actual = [mp_actual_map.get(c, c) for c in sorted(mp_needed_cols)]
    try:
        for sql in mp_build_statements(listing_table, cols_actual, desc_actual, view):
            run(conn, sql)
        dups = conn.execute(text(f"SELECT COUNT(*) FROM {_MP_RAW} WHERE [_RN] = 2")).scalar() or 0
        n = conn.execute(text(f"SELECT COUNT(*) FROM {MP_TABLE}")).scalar() or 0
        run(conn, drop_if_exists(_MP_RAW))
    except Exception as e:
        logger.warning(f"[mp-once] #lst_mp build failed ({str(e)[:200]}) — view path kept")
        drop_mp_lookup(conn, run)
        return None
    if dups:
        logger.warning(
            f"[mp-once] {dups} article(s) have more than one {view} row — one kept "
            f"deterministically (the old path picked an arbitrary one)")
    return {
        "cols": set(mp_needed_cols),
        "has_desc": bool(desc_actual),
        "desc_done": False,
        "articles": int(n),
        "duplicates": int(dups),
    }


def lookup_covers(lookup: Optional[Dict[str, Any]], mp_needed_cols: Set[str]) -> bool:
    return bool(lookup) and set(mp_needed_cols) <= lookup["cols"]


_DESC_FROM_MP = (
    "L.[GEN_ART_DESC] = CASE WHEN L.[GEN_ART_DESC] IS NULL AND MP.[GEN_ART_DESC] IS NOT NULL "
    "THEN MP.[GEN_ART_DESC] ELSE L.[GEN_ART_DESC] END"
)


def mp_update_sql(listing_table: str, set_parts: List[str], with_desc: bool) -> str:
    """Part 4 pre-resolve from #lst_mp; also fills GEN_ART_DESC where still
    NULL (the Part 3.6 write, deferred past the 3.7 MIX delete)."""
    sets = list(set_parts) + ([_DESC_FROM_MP] if with_desc else [])
    return f"""
        UPDATE L SET {', '.join(sets)}
        FROM [{listing_table}] L
        INNER JOIN {MP_TABLE} MP
            ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
    """


def desc_fill_sql(listing_table: str, source: str = MP_TABLE) -> str:
    """GEN_ART_DESC only, where still NULL. `source` = #lst_mp, or the view
    (fallback) — both expose ARTICLE_NUMBER / GEN_ART_DESC."""
    src = f"{source} MP" if source.startswith("#") else f"[{source}] MP WITH (NOLOCK)"
    return f"""
        UPDATE L SET L.[GEN_ART_DESC] = MP.[GEN_ART_DESC]
        FROM [{listing_table}] L
        INNER JOIN {src}
            ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
        WHERE MP.[GEN_ART_DESC] IS NOT NULL
          AND L.[GEN_ART_DESC] IS NULL
    """


def legacy_preresolve_sql(listing_table: str, set_parts: List[str], view: str = MP_VIEW) -> str:
    """The pre-change Part 4 pre-resolve statement (view join)."""
    return f"""
                        UPDATE L SET {', '.join(set_parts)}
                        FROM [{listing_table}] L
                        INNER JOIN [{view}] MP WITH (NOLOCK)
                            ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
                    """


def preresolve(conn, run: Callable[[Any, str], Any], listing_table: str,
               set_parts: List[str], mp_needed_cols: Set[str],
               lookup: Optional[Dict[str, Any]], view: str = MP_VIEW) -> Optional[str]:
    """Part 4 pre-resolve. From #lst_mp (with the deferred GEN_ART_DESC)
    when the lookup covers every needed column, else — or on failure — the
    pre-change view join. Returns the source used, None if both failed."""
    if not set_parts:
        return None
    if lookup_covers(lookup, mp_needed_cols):
        try:
            run(conn, mp_update_sql(listing_table, set_parts, lookup["has_desc"]))
            lookup["desc_done"] = lookup["has_desc"]
            return MP_TABLE
        except Exception as e:
            logger.warning(f"Part 4 pre-resolve from {MP_TABLE} failed ({str(e)[:150]}) — view path")
            try:
                conn.rollback()
            except Exception:
                pass
    try:
        run(conn, legacy_preresolve_sql(listing_table, set_parts, view))
        return view
    except Exception as e:
        logger.warning(f"Part 4 pre-resolve failed: {str(e)[:150]}")
        return None


def finish_mp_lookup(conn, run: Callable[[Any, str], Any], listing_table: str,
                     lookup: Optional[Dict[str, Any]], view: str = MP_VIEW) -> Optional[str]:
    """After Part 4 pre-resolve: write the deferred GEN_ART_DESC if the
    combined pass did not (no attribute columns needed, or it failed) — from
    #lst_mp, else the view — then drop #lst_mp. Returns the desc source."""
    if lookup is None:
        return None
    used = None
    if lookup["has_desc"] and not lookup["desc_done"]:
        for src in (MP_TABLE, view):
            try:
                run(conn, desc_fill_sql(listing_table, src))
                lookup["desc_done"] = True
                used = src
                break
            except Exception as e:
                logger.warning(f"Part 4 pre-resolve: GEN_ART_DESC from {src} failed: {str(e)[:150]}")
                try:
                    conn.rollback()
                except Exception:
                    pass
    drop_mp_lookup(conn, run)
    return used


def drop_mp_lookup(conn, run: Callable[[Any, str], Any]) -> None:
    for t in (_MP_RAW, MP_TABLE):
        try:
            run(conn, drop_if_exists(t))
        except Exception:
            pass


# ── #lst_seg ────────────────────────────────────────────────────────────────
def seg_build_statements(seg_src: str) -> List[str]:
    """The Part 4c per-MAJ_CAT aggregate, unchanged, plus the trimmed key the
    join compares against."""
    return [
        drop_if_exists(SEG_TABLE),
        f"""
        SELECT [MAJ_CAT],
               MAX(LTRIM(RTRIM(CAST([SEG] AS NVARCHAR(50))))) AS SEG,
               LTRIM(RTRIM(CAST([MAJ_CAT] AS NVARCHAR(200)))) AS MAJ_CAT_KEY
        INTO {SEG_TABLE}
        FROM [{seg_src}] WITH (NOLOCK)
        WHERE [MAJ_CAT] IS NOT NULL AND [SEG] IS NOT NULL
        GROUP BY [MAJ_CAT]
        """,
        f"CREATE CLUSTERED INDEX CX_lst_seg ON {SEG_TABLE} (MAJ_CAT_KEY)",
    ]


def seg_update_sql(listing_table: str) -> str:
    return f"""
        UPDATE L SET L.[SEG] = S.[SEG]
        FROM [{listing_table}] L
        INNER JOIN {SEG_TABLE} S
            ON LTRIM(RTRIM(CAST(L.[MAJ_CAT] AS NVARCHAR(200)))) = S.MAJ_CAT_KEY
    """


def apply_seg_from_lookup(conn, run: Callable[[Any, str], Any],
                          listing_table: str, seg_src: str) -> bool:
    """Part 4c SEG via #lst_seg. False on failure (caller runs the old SQL)."""
    try:
        for sql in seg_build_statements(seg_src):
            run(conn, sql)
        run(conn, seg_update_sql(listing_table))
        return True
    except Exception as e:
        logger.warning(f"[mp-once] SEG via {SEG_TABLE} failed ({str(e)[:200]}) — old SEG join")
        try:
            conn.rollback()
        except Exception:
            pass
        return False
    finally:
        try:
            run(conn, drop_if_exists(SEG_TABLE))
        except Exception:
            pass
