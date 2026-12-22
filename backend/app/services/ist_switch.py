"""
The one-time switch of a part's stored times from UTC to IST
(docs/obsidian/Time Standard (IST).md › section 3; run by
backend/scripts/043_times_ist_switch.py).

A part's code is already IST-ready: it asks app.core.ist_time which clock to use.
Switching it, in ONE transaction on Rep_Data:
  1. every column of ist_time.PART_COLUMNS[part] that exists → +330 minutes
     (rows written so far were UTC);
  2. those columns' defaults, and the default of every load stamp the part
     writes (_PULLED_AT / _GD_LOADED_AT on any table), → SYSDATETIME();
  3. ARS_TIME_IST_SWITCH gets the part with SWITCHED_AT = now (IST).
Every server reads that row within ist_time.SWITCH_CACHE_SEC and writes IST from
then on. Load stamps already in the big loaded tables are NOT moved: a value
before SWITCHED_AT is read as UTC (ist_time.load_stamp_iso), and the next full
reload restamps them in IST.

Refused while a load of the part is running or a schedule is due within
DUE_GUARD_MIN minutes (a server that has not seen the switch yet would stamp
UTC into converted rows). undo() reverses it: −330 minutes, defaults back to
the UTC clock, the row marked UNDONE_AT (load stamps written in between stay IST
and show 5:30 late until their next reload).
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.core import ist_time

SWITCH_TABLE = ist_time.SWITCH_TABLE
DUE_GUARD_MIN = 5
LOAD_STAMPS = tuple(ist_time.LOAD_STAMP_PART)


def q(name: str) -> str:
    return "[" + str(name).replace("]", "]]") + "]"


def ref(table: str) -> str:
    """How a table is named in SQL (tests point this at #temp tables)."""
    return f"dbo.{q(table)}"


def ensure_switch_table(c) -> None:
    c.execute(text(f"""
        IF OBJECT_ID('{ref(SWITCH_TABLE)}', 'U') IS NULL
        CREATE TABLE {ref(SWITCH_TABLE)} (
            PART         NVARCHAR(20)   NOT NULL PRIMARY KEY,
            SWITCHED_AT  DATETIME2(0)   NULL,      -- IST
            SWITCHED_BY  NVARCHAR(128)  NULL,
            UNDONE_AT    DATETIME2(0)   NULL,      -- IST
            UNDONE_BY    NVARCHAR(128)  NULL,
            DETAIL       NVARCHAR(MAX)  NULL       -- JSON: rows moved per column, defaults changed
        )"""))


def state(c, part: str) -> Optional[Dict[str, Any]]:
    if not c.execute(text(f"SELECT OBJECT_ID('{ref(SWITCH_TABLE)}', 'U')")).scalar():
        return None
    r = c.execute(text(f"SELECT PART, SWITCHED_AT, SWITCHED_BY, UNDONE_AT, UNDONE_BY FROM {ref(SWITCH_TABLE)} "
                       f"WHERE PART = :p"), {"p": part}).mappings().fetchone()
    return dict(r) if r else None


def _columns(c, table: str) -> Dict[str, str]:
    """{COLUMN_UPPER: real name} of a table (empty when it doesn't exist)."""
    rows = c.execute(text("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(:t)"),
                     {"t": ref(table)}).fetchall()
    return {r[0].upper(): r[0] for r in rows}


def _default(c, table: str, col: str) -> Optional[Tuple[str, str]]:
    r = c.execute(text("""
        SELECT dc.name, dc.definition FROM sys.default_constraints dc
        JOIN sys.columns cc ON cc.object_id = dc.parent_object_id AND cc.column_id = dc.parent_column_id
        WHERE dc.parent_object_id = OBJECT_ID(:t) AND cc.name = :c"""), {"t": ref(table), "c": col}).fetchone()
    return (r[0], r[1]) if r else None


def _load_stamp_tables(c) -> List[Tuple[str, str]]:
    """(table, column) of every load stamp in Rep_Data (any table, not archives)."""
    marks = ", ".join(f"'{s}'" for s in LOAD_STAMPS)
    rows = c.execute(text(f"""
        SELECT OBJECT_NAME(object_id), name FROM sys.columns
        WHERE name IN ({marks}) AND OBJECTPROPERTY(object_id, 'IsUserTable') = 1
        ORDER BY 1""")).fetchall()
    return [(t, col) for t, col in rows if not str(t).upper().endswith("__ARCH")]


def plan(c, part: str) -> Dict[str, Any]:
    """What a switch of this part would move and change — read only."""
    if part not in ist_time.PART_COLUMNS:
        raise ValueError(f"Unknown part {part}. Parts: {', '.join(ist_time.PART_COLUMNS)}")
    cols, defaults = [], []
    for table, wanted in ist_time.PART_COLUMNS[part].items():
        have = _columns(c, table)
        for w in wanted:
            real = have.get(w.upper())
            if not real:
                continue
            n, lo, hi = c.execute(text(f"SELECT COUNT_BIG({q(real)}), MIN({q(real)}), MAX({q(real)}) "
                                       f"FROM {ref(table)}")).fetchone()
            cols.append({"table": table, "column": real, "rows": int(n or 0), "min": lo, "max": hi})
            d = _default(c, table, real)
            if d and "utc" in d[1].lower():
                defaults.append({"table": table, "column": real, "name": d[0], "was": d[1]})
    for table, col in _load_stamp_tables(c):
        if ist_time.LOAD_STAMP_PART.get(col.upper()) != part:
            continue
        d = _default(c, table, col)
        if d and "utc" in d[1].lower():
            defaults.append({"table": table, "column": col, "name": d[0], "was": d[1], "load_stamp": True})
    return {"part": part, "state": state(c, part), "columns": cols, "defaults": defaults}


def blockers(c, part: str) -> List[str]:
    """Why the part can't be switched (or undone) right now."""
    out = []
    now = ist_time.db_now(part)          # the clock its schedule times are on before this step
    if part == ist_time.STEP1:
        if _columns(c, "GD_RUN"):
            n = c.execute(text(f"SELECT COUNT(*) FROM {ref('GD_RUN')} WHERE STATUS = 'running'")).scalar()
            if n:
                out.append(f"{n} Get Data run(s) are running — wait for them to finish")
        if _columns(c, "SAP_PULL_RUN"):
            n = c.execute(text(f"SELECT COUNT(*) FROM {ref('SAP_PULL_RUN')} WHERE STATUS = 'running'")).scalar()
            if n:
                out.append(f"{n} SAP pull(s) are running — wait for them to finish")
        if _columns(c, "GD_JOB"):
            due = c.execute(text(f"""
                SELECT JOB_NAME FROM {ref('GD_JOB')} WHERE ENABLED = 1 AND (
                    NEXT_RUN_AT <= DATEADD(MINUTE, {DUE_GUARD_MIN}, {now})
                    OR RETRY_AT <= DATEADD(MINUTE, {DUE_GUARD_MIN}, {now})
                    OR (TRIGGER_TYPE = 'on_change' AND NEXT_CHECK_AT <= DATEADD(MINUTE, {DUE_GUARD_MIN}, {now})))
            """)).fetchall()
            if due:
                out.append(f"Get Data job(s) due within {DUE_GUARD_MIN} min: {', '.join(r[0] for r in due[:5])}")
        if _columns(c, "SAP_PULL_DEF"):     # NEXT_RUN_AT there was always IST
            due = c.execute(text(f"""
                SELECT NAME FROM {ref('SAP_PULL_DEF')} WHERE ENABLED = 1 AND TRIGGER_TYPE = 'schedule'
                  AND NEXT_RUN_AT <= DATEADD(MINUTE, {DUE_GUARD_MIN}, {ist_time.IST_SQL})
            """)).fetchall()
            if due:
                out.append(f"SAP pull(s) due within {DUE_GUARD_MIN} min: {', '.join(r[0] for r in due[:5])}")
    return out


def _move(c, cols: List[Dict[str, Any]], minutes: int) -> None:
    for x in cols:
        c.execute(text(f"UPDATE {ref(x['table'])} SET {q(x['column'])} = DATEADD(MINUTE, {int(minutes)}, "
                       f"{q(x['column'])}) WHERE {q(x['column'])} IS NOT NULL"))


def _set_defaults(c, defaults: List[Dict[str, Any]], clock: str) -> None:
    for d in defaults:
        cur = _default(c, d["table"], d["column"])
        if cur:
            c.execute(text(f"ALTER TABLE {ref(d['table'])} DROP CONSTRAINT {q(cur[0])}"))
        c.execute(text(f"ALTER TABLE {ref(d['table'])} ADD CONSTRAINT {q(d['name'])} "
                       f"DEFAULT {clock} FOR {q(d['column'])}"))


def apply(c, part: str, user: str, force: bool = False) -> Dict[str, Any]:
    """Switch a part to IST. `c` is a connection inside a transaction (engine.begin())."""
    ensure_switch_table(c)
    st = state(c, part)
    if st and st.get("SWITCHED_AT") and not st.get("UNDONE_AT"):
        raise RuntimeError(f"{part} was switched to IST at {st['SWITCHED_AT']} by {st['SWITCHED_BY']} — nothing to do")
    why = blockers(c, part)
    running = [w for w in why if "running" in w]
    if running or (why and not force):
        raise RuntimeError("Not now: " + "; ".join(why))
    p = plan(c, part)
    _move(c, p["columns"], 330)
    _set_defaults(c, p["defaults"], ist_time.IST_SQL)
    detail = json.dumps({"moved": [{k: x[k] for k in ("table", "column", "rows")} for x in p["columns"]],
                         "defaults": [{k: d.get(k) for k in ("table", "column", "was")} for d in p["defaults"]]})
    c.execute(text(f"""
        MERGE {ref(SWITCH_TABLE)} AS t USING (SELECT CAST(:p AS NVARCHAR(20)) AS PART) AS s ON t.PART = s.PART
        WHEN MATCHED THEN UPDATE SET SWITCHED_AT = CAST({ist_time.IST_SQL} AS DATETIME2(0)), SWITCHED_BY = :u,
            UNDONE_AT = NULL, UNDONE_BY = NULL, DETAIL = :d
        WHEN NOT MATCHED THEN INSERT (PART, SWITCHED_AT, SWITCHED_BY, DETAIL)
            VALUES (:p, CAST({ist_time.IST_SQL} AS DATETIME2(0)), :u, :d);
    """), {"p": part, "u": user, "d": detail})
    return {**p, "state": state(c, part)}


def undo(c, part: str, user: str, force: bool = False) -> Dict[str, Any]:
    """Put a switched part back on UTC: every value −330 minutes, defaults back."""
    st = state(c, part)
    if not st or not st.get("SWITCHED_AT") or st.get("UNDONE_AT"):
        raise RuntimeError(f"{part} is not switched to IST — nothing to undo")
    why = blockers(c, part)
    running = [w for w in why if "running" in w]
    if running or (why and not force):
        raise RuntimeError("Not now: " + "; ".join(why))
    p = plan(c, part)
    _move(c, p["columns"], -330)
    # the defaults the switch changed (its DETAIL) go back to the UTC clock
    raw = c.execute(text(f"SELECT DETAIL FROM {ref(SWITCH_TABLE)} WHERE PART = :p"), {"p": part}).scalar()
    changed = (json.loads(raw) if raw else {}).get("defaults") or []
    back = []
    for d in changed:
        cur = _default(c, d["table"], d["column"]) if _columns(c, d["table"]) else None
        if cur:
            back.append({"table": d["table"], "column": d["column"], "name": cur[0]})
    _set_defaults(c, back, ist_time.UTC_SQL)
    c.execute(text(f"UPDATE {ref(SWITCH_TABLE)} SET UNDONE_AT = CAST({ist_time.IST_SQL} AS DATETIME2(0)), "
                   f"UNDONE_BY = :u WHERE PART = :p"), {"p": part, "u": user})
    return {**p, "state": state(c, part)}
