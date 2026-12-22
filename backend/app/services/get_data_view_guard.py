"""
Get Data — view guard: a load never breaks a SQL view that reads its table.

Why: 20-Nov-2026 the Snowflake view behind GD_SF_STORE_PLANT_MASTER was pointed
at a new source (AKS_SILVER.SLV_MIS_STORE_MASTER) that has SN in place of ID and
no FEST_STATUS. The 07:00 full replace swapped in a table without them, and the
shared view VW_MASTER_STORE failed for every reader ("Could not use view …
because of binding errors"): store scope on every page, BIN2BIN store lists, the
ALC Report masters. The load itself said "success".

So, before a load changes a table's columns, every SQL view in this database that
reads the table is checked:

  full replace (and the full reload of an incremental job)
    1. columns  — each view's columns from the table (sys.dm_sql_referenced_entities)
                  must all be in the new stage table; else the run fails, the live
                  table is kept, and the message names the view and its missing
                  columns  (check_replace)
    2. bind test — inside the swap's transaction every view that worked before is
                  compiled again (SELECT TOP (0) *); one that no longer binds rolls
                  the swap back  (bind_test, called from _swap)
  incremental / append
    a column renamed on the job's Columns is not renamed in the table while a view
    still uses the old name  (check_renames)
  saving a Snowflake view (Get Data › Views)
    the Validate checks fail when the new SELECT drops a column that a view reads
    from the local table of a full-replace job loading that Snowflake view
    (views_at_risk)

A view that was already broken before the load is not checked — the load can't
make it worse, and may fix it. Stored procedures and functions are compiled when
they run, so they never block a load; they are named as a note in the run message.
If the dependency query itself fails, the guard steps aside (logged) rather than
stop every load.

Fix order when a source really drops a column: change the view first so it no
longer uses the column (the live table still has it, so that always works), then
run the job again.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine

LOCK_WAIT_MS = 5000          # a view check never holds the swap behind someone else's lock
_BLOCKING_TYPES = ("V",)     # views bind every reader; procs / functions only warn
_TYPE_LABEL = {"V": "view", "P": "procedure", "FN": "function", "IF": "function", "TF": "function"}


def _q(name: str) -> str:
    return "[" + str(name).replace("]", "]]") + "]"


def _obj(schema: str, name: str) -> str:
    return f"{_q(schema)}.{_q(name)}"


def dependents(conn, table: str) -> List[Dict[str, str]]:
    """SQL modules in this database that name dbo.<table> (views, procedures, functions)."""
    rows = conn.execute(text("""
        SELECT DISTINCT OBJECT_SCHEMA_NAME(d.referencing_id) AS sch, o.name, RTRIM(o.type) AS type
        FROM sys.sql_expression_dependencies d
        JOIN sys.objects o ON o.object_id = d.referencing_id
        WHERE d.referenced_entity_name = :t
          AND ISNULL(d.referenced_schema_name, 'dbo') = 'dbo'
          AND ISNULL(d.referenced_database_name, DB_NAME()) = DB_NAME()
          AND d.referenced_server_name IS NULL
          AND o.is_ms_shipped = 0
    """), {"t": table}).fetchall()
    return [{"schema": r[0], "name": r[1], "type": r[2]} for r in rows]


def columns_used(conn, schema: str, name: str, table: str) -> Optional[Set[str]]:
    """Upper-case column names <schema>.<name> reads from dbo.<table>; None when SQL
    Server can't say (the module doesn't bind now)."""
    try:
        rows = conn.execute(text("""
            SELECT DISTINCT referenced_minor_name
            FROM sys.dm_sql_referenced_entities(:o, 'OBJECT')
            WHERE referenced_entity_name = :t AND referenced_minor_name IS NOT NULL
              AND ISNULL(referenced_schema_name, 'dbo') = 'dbo'
        """), {"o": f"{schema}.{name}", "t": table}).fetchall()
    except Exception as e:
        logger.info(f"[get-data] view guard: columns of {schema}.{name} not readable ({_short(e)})")
        return None
    return {str(r[0]).upper() for r in rows}


def binds(conn, schema: str, name: str) -> Optional[str]:
    """None if the view compiles now, else SQL Server's message (or 'lock' on a lock wait)."""
    try:
        conn.execute(text(f"SELECT TOP (0) * FROM {_obj(schema, name)}")).fetchall()
        return None
    except Exception as e:
        msg = _short(e)
        return "lock" if "1222" in msg or "Lock request time out" in msg else msg


def _short(e: Exception) -> str:
    s = str(getattr(e, "orig", None) or e)
    return " ".join(s.split())[:400]


def table_columns(conn, table: str) -> Set[str]:
    rows = conn.execute(text("""
        SELECT c.name FROM sys.columns c WHERE c.object_id = OBJECT_ID(:t, 'U')
    """), {"t": f"dbo.{_q(table)}"}).fetchall()
    return {str(r[0]).upper() for r in rows}


def _with_lock_wait(conn):
    conn.execute(text(f"SET LOCK_TIMEOUT {LOCK_WAIT_MS}"))


def _reset_lock_wait(conn):
    try:                                  # pooled connection: don't hand the timeout on
        conn.execute(text("SET LOCK_TIMEOUT -1"))
    except Exception:
        pass


def missing_by_view(conn, table: str, new_cols: Iterable[str],
                    deps: Optional[List[Dict[str, str]]] = None
                    ) -> Tuple[List[Tuple[str, List[str]]], List[str], List[str]]:
    """(blockers, notes, views_ok) for replacing dbo.<table> by a table with `new_cols`.
    blockers = [(view, [missing cols])] for views that work now; notes = plain lines for
    procedures / functions / views that were already broken; views_ok = views to re-test."""
    have = {str(c).upper() for c in new_cols}
    blockers: List[Tuple[str, List[str]]] = []
    notes: List[str] = []
    views_ok: List[str] = []
    for d in deps if deps is not None else dependents(conn, table):
        full = f"{d['schema']}.{d['name']}"
        if d["type"] in _BLOCKING_TYPES:
            err = binds(conn, d["schema"], d["name"])
            if err == "lock":
                notes.append(f"view {full} not checked (a lock was held on its tables)")
                continue
            if err:
                notes.append(f"view {full} was already failing before this load")
                continue
            views_ok.append(full)
        used = columns_used(conn, d["schema"], d["name"], table)
        if not used:
            continue
        gone = sorted(used - have)
        if not gone:
            continue
        if d["type"] in _BLOCKING_TYPES:
            blockers.append((full, gone))
        else:
            notes.append(f"{_TYPE_LABEL.get(d['type'], 'module')} {full} uses {', '.join(gone)}, "
                         f"which {table} no longer has")
    return blockers, notes, views_ok


def blocked_message(target: str, blockers: List[Tuple[str, List[str]]], what: str) -> str:
    parts = "; ".join(f"{v} uses {', '.join(cols)}" for v, cols in blockers)
    return (f"Not loaded: {what} — {parts}. Swapping it in would break "
            f"{'that view' if len(blockers) == 1 else 'those views'} for every reader, so {target} "
            f"was left unchanged. Change the view so it no longer needs "
            f"{'this column' if sum(len(c) for _, c in blockers) == 1 else 'these columns'} "
            f"(or bring them back in the Snowflake source / the job's Columns), then run the job again.")


def check_replace(stage: str, target: str) -> Tuple[List[str], List[str], Optional[str]]:
    """Before a full replace: (views to bind-test in the swap, notes, error message or None)."""
    eng = get_data_engine()
    try:
        with eng.connect() as c:
            _with_lock_wait(c)
            try:
                deps = dependents(c, target)
                if not deps:
                    return [], [], None
                blockers, notes, views_ok = missing_by_view(c, target, table_columns(c, stage), deps)
            finally:
                _reset_lock_wait(c)
    except Exception as e:                      # the guard never stops a load by itself failing
        logger.warning(f"[get-data] view guard skipped for {target}: {_short(e)}")
        return [], [f"view check skipped ({_short(e)[:120]})"], None
    if blockers:
        return views_ok, notes, blocked_message(
            target, blockers, f"the new {target} lacks column(s) that view(s) read")
    return views_ok, notes, None


def bind_test(conn, views: List[str]) -> Optional[str]:
    """Inside the swap's transaction: the first view that no longer compiles, with SQL
    Server's message; None when all bind. A lock wait skips that view (logged)."""
    if not views:
        return None
    _with_lock_wait(conn)
    try:
        for full in views:
            sch, _, name = full.partition(".")
            err = binds(conn, sch, name)
            if err == "lock":
                logger.warning(f"[get-data] view guard: {full} not re-tested in the swap (lock wait)")
                continue
            if err:
                return f"{full}: {err}"
        return None
    finally:
        _reset_lock_wait(conn)


def check_renames(target: str, renames: List[Tuple[str, str]]) -> Optional[str]:
    """Incremental / append: an error message when a working view reads a column the
    job is about to rename in place ([(old, new)]); None when it is safe."""
    if not renames:
        return None
    try:
        with get_data_engine().connect() as c:
            _with_lock_wait(c)
            try:
                deps = [d for d in dependents(c, target) if d["type"] in _BLOCKING_TYPES]
                if not deps:
                    return None
                after = (table_columns(c, target) - {o.upper() for o, _ in renames}) | {n.upper() for _, n in renames}
                blockers, _, _ = missing_by_view(c, target, after, deps)
            finally:
                _reset_lock_wait(c)
    except Exception as e:
        logger.warning(f"[get-data] view guard (renames) skipped for {target}: {_short(e)}")
        return None
    if not blockers:
        return None
    names = ", ".join(f"{o} → {n}" for o, n in renames)
    return blocked_message(target, blockers, f"the job would rename {names} in {target}")


def views_at_risk(source_fq: str, source_cols: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Saving a Snowflake view: for each full-replace job that loads `source_fq`, the
    local views that read its table and would lose columns. [{job, target, view, missing}]"""
    from app.services.get_data_schema import JOB_TABLE
    from app.services.get_data_sync_service import _apply_column_map   # lazy: avoids an import cycle
    out: List[Dict[str, Any]] = []
    eng = get_data_engine()
    with eng.connect() as c:
        jobs = c.execute(text(f"""
            SELECT JOB_ID, JOB_NAME, TARGET_TABLE, LOAD_MODE, COLUMN_MAP, APPLIED_COLUMN_MAP
            FROM {JOB_TABLE} WHERE UPPER(SOURCE_OBJECT) = :s
        """), {"s": source_fq.upper()}).mappings().fetchall()
        if not jobs:
            return out
        _with_lock_wait(c)
        try:
            for j in jobs:
                if (j["LOAD_MODE"] or "replace") != "replace":
                    continue                    # incremental / append keep old columns
                cmap = _json(j["COLUMN_MAP"])
                if isinstance(cmap, dict):      # {source: local name | None (skipped)}
                    cmap = [{"source": s, "name": n or s, "load": n is not None} for s, n in cmap.items()]
                metas, rename, _ = _apply_column_map(
                    [dict(m) for m in source_cols], cmap or None, _json(j["APPLIED_COLUMN_MAP"]) or None)
                local = [rename.get(m["name"], m["name"]) for m in metas] + ["_GD_RUN_ID", "_GD_LOADED_AT"]
                blockers, _, _ = missing_by_view(c, j["TARGET_TABLE"], local,
                                                 [d for d in dependents(c, j["TARGET_TABLE"])
                                                  if d["type"] in _BLOCKING_TYPES])
                for v, cols in blockers:
                    out.append({"job": j["JOB_NAME"], "target": j["TARGET_TABLE"], "view": v,
                                "missing": cols})
        finally:
            _reset_lock_wait(c)
    return out


def _json(v: Any) -> Any:
    if v is None or isinstance(v, (dict, list)):
        return v
    import json
    try:
        return json.loads(v)
    except Exception:
        return None
