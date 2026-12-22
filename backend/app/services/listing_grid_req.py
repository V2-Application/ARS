"""
Listing Part 4e — per-grid stock deduction + REQ after excess.

Per grid G (every grid Part 4a joined; keys K = its ARS_GRID_BUILDER
hierarchy_columns minus WERKS/MAJ_CAT):

    exc_G       = SUM(ART_EXCESS) by (WERKS, MAJ_CAT, K)
    G_STK_TTL   = MAX(0, ROUND(G_STK_TTL - exc_G))
    G_REQ       = MAX(0, ROUND(G_MBQ - deducted G_STK_TTL))
    MJ only     : MJ_STK_TTL_ORIG, MJ_REQ_WITH_EXC, MJ_REQ_NO_EXC,
                  MJ_REQ = MIN(WITH_EXC, NO_EXC)

The grid list is dynamic — nothing here names a grid. A grid added in Grid
Builder gets its own excess table, SET pair and LEFT JOIN with no code change.

Two paths, same expressions (only the excess alias differs):

  legacy      — per grid, aggregate the whole listing then UPDATE the whole
                listing: 2 full passes per grid (18 on a 9-grid run).
  single pass — #lst_exc holds only rows with ART_EXCESS <> 0 (IS_NEW and MIX
                rows are always 0), one small aggregate per grid is built from
                it, then ONE UPDATE (chunked) writes every grid.

A row with no excess finds no aggregate row → exc NULL → ISNULL(exc, 0) = 0,
the same value the legacy group sum of zeros gave, so both paths produce
identical results. Business rule LST_GRID_REQ_SINGLE_PASS (default OFF until
the real-data A/B passes — FSD_LISTING_ALLOC_RUNTIME principle 3) picks
the path; any single-pass failure falls back to legacy for the grids not yet
written, so no grid is ever deducted twice.
"""
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from loguru import logger

# Grids per UPDATE statement in the single pass — bounds the join count of one
# statement. 9 grids today → 2 statements.
GRID_REQ_CHUNK = 6

_EXC_TABLE = "#lst_exc"
_BASE_KEYS = ("WERKS", "MAJ_CAT")


def grid_prefix(gname: str) -> str:
    """Grid name → column prefix: MJ_RNG_SEG → RNG_SEG, MJ → MJ."""
    prefix = str(gname).upper()
    if prefix.startswith("MJ_"):
        prefix = prefix[3:]
    return prefix


def grid_spec(gname: str, ghier: Sequence[str], listing_cols: Sequence[str]) -> Dict[str, Any]:
    """One grid's Part 4e spec. `keys` = hierarchy columns present on the
    listing, minus WERKS/MAJ_CAT (always in the base grain)."""
    prefix = grid_prefix(gname)
    listing_upper = {c.upper() for c in listing_cols}
    keys = [
        h.upper() for h in (ghier or [])
        if h.upper() in listing_upper and h.upper() not in _BASE_KEYS
    ]
    return {
        "grid":    gname,
        "prefix":  prefix,
        "mbq_col": f"{prefix}_MBQ",
        "stk_col": f"{prefix}_STK_TTL",
        "req_col": f"{prefix}_REQ",
        "keys":    keys,
        "is_mj":   prefix == "MJ",
    }


def _deducted_stk(spec: Dict[str, Any], alias: str) -> str:
    stk_col = spec["stk_col"]
    return (
        f"CASE WHEN ISNULL(L.[{stk_col}], 0) - ISNULL({alias}.exc, 0) > 0 "
        f"THEN ROUND(ISNULL(L.[{stk_col}], 0) - ISNULL({alias}.exc, 0), 0) "
        f"ELSE 0 END"
    )


def set_clauses(spec: Dict[str, Any], alias: str) -> List[str]:
    """SET assignments for one grid, reading excess from `alias`.exc.
    SQL Server evaluates every SET right-hand side against the row's
    pre-UPDATE values, so REQ repeats the deduction instead of reading the
    freshly written STK_TTL."""
    mbq_col, stk_col, req_col = spec["mbq_col"], spec["stk_col"], spec["req_col"]
    deducted_stk = _deducted_stk(spec, alias)
    if spec["is_mj"]:
        # WITH_EXC: req using raw stock (excess is part of available stock).
        with_exc_expr = (
            f"CASE WHEN ISNULL(L.[{mbq_col}], 0) - ISNULL(L.[{stk_col}], 0) > 0 "
            f"THEN ROUND(ISNULL(L.[{mbq_col}], 0) - ISNULL(L.[{stk_col}], 0), 0) "
            f"ELSE 0 END"
        )
        # NO_EXC: req using deducted stock (excess stripped out → higher req).
        no_exc_expr = (
            f"CASE WHEN ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}) > 0 "
            f"THEN ROUND(ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}), 0) "
            f"ELSE 0 END"
        )
        min_expr = (
            f"CASE WHEN ({with_exc_expr}) < ({no_exc_expr}) "
            f"THEN ({with_exc_expr}) ELSE ({no_exc_expr}) END"
        )
        return [
            f"L.[MJ_STK_TTL_ORIG] = ISNULL(L.[{stk_col}], 0)",
            f"L.[MJ_REQ_WITH_EXC] = {with_exc_expr}",
            f"L.[MJ_REQ_NO_EXC]   = {no_exc_expr}",
            f"L.[{stk_col}]       = {deducted_stk}",
            f"L.[{req_col}]       = CASE WHEN ({min_expr}) > 0 THEN ({min_expr}) ELSE 0 END",
        ]
    return [
        f"L.[{stk_col}] = {deducted_stk}",
        (
            f"L.[{req_col}] = CASE "
            f"WHEN ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}) > 0 "
            f"THEN ROUND(ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}), 0) "
            f"ELSE 0 END"
        ),
    ]


def _join_on(spec: Dict[str, Any], alias: str) -> str:
    return " AND ".join(
        f"L.[{c}] = {alias}.[{c}]" for c in list(_BASE_KEYS) + spec["keys"]
    )


def written_cols(spec: Dict[str, Any]) -> List[str]:
    cols = [spec["stk_col"], spec["req_col"]]
    if spec["is_mj"]:
        cols += ["MJ_STK_TTL_ORIG", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC"]
    return cols


def req_log_label(spec: Dict[str, Any]) -> str:
    grp_label = ",".join(list(_BASE_KEYS) + spec["keys"])
    if spec["is_mj"]:
        return f"{spec['req_col']}=MIN(WITH_EXC,NO_EXC) by {grp_label}"
    return f"{spec['req_col']}(by {grp_label})"


# ── Legacy path: one grid per statement ─────────────────────────────────────
def legacy_grid_statement(spec: Dict[str, Any], table: str) -> str:
    extra_sel = "".join(f", [{c}]" for c in spec["keys"])
    return f"""
        ;WITH ExcessByGrid AS (
            SELECT [WERKS], [MAJ_CAT]{extra_sel},
                   SUM(ISNULL([ART_EXCESS], 0)) AS exc
            FROM [{table}]
            WHERE [WERKS] IS NOT NULL
            GROUP BY [WERKS], [MAJ_CAT]{extra_sel}
        )
        UPDATE L SET
            {', '.join(set_clauses(spec, 'E'))}
        FROM [{table}] L
        LEFT JOIN ExcessByGrid E
          ON {_join_on(spec, 'E')}
    """


# ── Single pass ─────────────────────────────────────────────────────────────
def single_pass_blocker(specs: List[Dict[str, Any]]) -> Optional[str]:
    """Reason the grids cannot share one UPDATE, else None. Legacy runs grids
    one after another, so a column two grids write — or a key one grid
    groups by and another writes — would make the result order-dependent."""
    seen: Dict[str, str] = {}
    for s in specs:
        for c in written_cols(s):
            if c.upper() in seen:
                return f"{c} written by both {seen[c.upper()]} and {s['grid']}"
            seen[c.upper()] = s["grid"]
    for s in specs:
        for k in s["keys"]:
            if k.upper() in seen:
                return f"{s['grid']} groups by {k}, which {seen[k.upper()]} writes"
    return None


def _agg_table(i: int) -> str:
    return f"#lst_exc_{i}"


def temp_tables(specs: List[Dict[str, Any]]) -> List[str]:
    return [_EXC_TABLE] + [_agg_table(i) for i in range(len(specs))]


def _drop_if_exists(tbl: str) -> str:
    return f"IF OBJECT_ID('tempdb..{tbl}') IS NOT NULL DROP TABLE {tbl}"


def single_pass_prep_statements(specs: List[Dict[str, Any]], table: str) -> List[str]:
    """#lst_exc (excess rows only, union of every grid's keys) + one indexed
    aggregate per grid. SELECT INTO keeps each column's Rep_Data collation,
    so the joins below never hit the tempdb collation mismatch."""
    all_keys = sorted({k for s in specs for k in s["keys"]})
    key_sel = "".join(f", [{k}]" for k in all_keys)
    stmts = [
        _drop_if_exists(_EXC_TABLE),
        f"""
        SELECT [WERKS], [MAJ_CAT]{key_sel}, [ART_EXCESS]
        INTO {_EXC_TABLE}
        FROM [{table}]
        WHERE [WERKS] IS NOT NULL
          AND ISNULL([ART_EXCESS], 0) <> 0
        """,
    ]
    for i, s in enumerate(specs):
        agg = _agg_table(i)
        k = "".join(f", [{c}]" for c in s["keys"])
        stmts += [
            _drop_if_exists(agg),
            f"""
            SELECT [WERKS], [MAJ_CAT]{k},
                   SUM(ISNULL([ART_EXCESS], 0)) AS exc
            INTO {agg}
            FROM {_EXC_TABLE}
            GROUP BY [WERKS], [MAJ_CAT]{k}
            """,
            f"CREATE CLUSTERED INDEX CX_lst_exc ON {agg} ([WERKS], [MAJ_CAT]{k})",
        ]
    return stmts


def single_pass_update_statements(
    specs: List[Dict[str, Any]], table: str, chunk: int = GRID_REQ_CHUNK,
) -> List[Tuple[List[int], str]]:
    """[(grid indexes, UPDATE)] — one UPDATE per `chunk` grids, one LEFT JOIN
    per grid. Each grid joins only its own aggregate, at most one row per
    listing row (GROUP BY keys are unique)."""
    chunk = max(1, int(chunk or 1))
    out: List[Tuple[List[int], str]] = []
    for start in range(0, len(specs), chunk):
        idxs = list(range(start, min(start + chunk, len(specs))))
        sets: List[str] = []
        joins: List[str] = []
        for i in idxs:
            alias = f"E{i}"
            sets += set_clauses(specs[i], alias)
            joins.append(f"LEFT JOIN {_agg_table(i)} {alias} ON {_join_on(specs[i], alias)}")
        out.append((idxs, f"""
        UPDATE L SET
            {', '.join(sets)}
        FROM [{table}] L
        {' '.join(joins)}
        """))
    return out


# ── Runner ──────────────────────────────────────────────────────────────────
def apply_grid_excess_req(
    conn,
    run: Callable[[Any, str], Any],
    table: str,
    specs: List[Dict[str, Any]],
    single_pass: bool = True,
    chunk: int = GRID_REQ_CHUNK,
) -> Tuple[List[str], str]:
    """Run Part 4e for `specs`. Returns (req_log, mode). `run(conn, sql)`
    executes and commits one statement (listing.py's `_run`).

    Single pass first (when enabled and safe); on any failure the grids whose
    UPDATE did not commit run through the legacy statement, so a grid is
    deducted exactly once. Legacy keeps today's per-grid isolation: one
    failing grid logs a warning and the others still run."""
    done: Set[int] = set()
    mode = "legacy"
    if single_pass and specs:
        blocker = single_pass_blocker(specs)
        if blocker:
            logger.warning(f"Part 4e: single pass not possible ({blocker}) — legacy per-grid path")
        else:
            try:
                for sql in single_pass_prep_statements(specs, table):
                    run(conn, sql)
                for idxs, sql in single_pass_update_statements(specs, table, chunk):
                    run(conn, sql)
                    done.update(idxs)
                mode = "single-pass"
            except Exception as e:
                logger.warning(
                    f"Part 4e: single pass failed after {len(done)}/{len(specs)} grid(s) "
                    f"({str(e)[:200]}) — legacy per-grid path for the rest"
                )
                try:
                    conn.rollback()
                except Exception:
                    pass
                mode = "single-pass+legacy" if done else "legacy"
            finally:
                for tbl in temp_tables(specs):
                    try:
                        run(conn, _drop_if_exists(tbl))
                    except Exception:
                        pass

    for i, s in enumerate(specs):
        if i in done:
            continue
        try:
            run(conn, legacy_grid_statement(s, table))
            done.add(i)
        except Exception as e:
            label = f"{s['req_col']} (MJ MIN)" if s["is_mj"] else s["req_col"]
            logger.warning(f"Part 4e: {label} failed: {str(e)[:150]}")

    req_log = [req_log_label(s) for i, s in enumerate(specs) if i in done]
    return req_log, mode
