"""
History archive — each history table keeps its newest X approved runs, its
archive keeps runs for Y days. X and Y are set per table on Settings ›
History & Archive (ARS_HIST_POLICY, see history_policy.py).

For each managed history table X (MODE SPLIT):

  X          hot: the newest HOT_KEEP_SESSIONS approved runs of its group.
             Clustered on (SESSION_ID[, MAJ_CAT]), page-compressed, NC on
             APPROVED_AT.
  X_ARCHIVE  older runs, clustered columnstore (5–10× smaller), kept
             ARCHIVE_KEEP_DAYS days (0 = no archive, blank = for ever).
  X_OLD      the table as it was before the switch, renamed — never copied.
             Read-only; dropped by hand (`drop-old`) once OLD_DROP_AFTER is
             reached.
  X_ALL      view: X UNION ALL X_ARCHIVE UNION ALL the part of X_OLD older
             than the copied runs (missing columns as NULL), for history
             browsing past the hot runs.

One-time switch per table, by hand in a quiet window (scripts/042_history_archive.py):
  prepare  X_NEW = empty copy of X (+ CHECK / DEFAULT constraints), clustered
           index, then ONE INSERT … WITH (TABLOCK) of the newest X runs
           (minimal logging into an empty table: needs SIMPLE or BULK_LOGGED
           recovery), then the APPROVED_AT index. X is not changed. Every
           run in X goes into the register (ARS_HIST_SESSION).
  switch   refused if an approve or revert happened since prepare (then
           prepare again); else in one short transaction rename X → X_OLD,
           X_NEW → X, create X_ARCHIVE; then the X_ALL view.
  undo     puts runs approved after the switch back into X_OLD, drops runs
           reverted after it, renames X → X_UNDONE_<date>, X_ARCHIVE →
           X_ARCHIVE_UNDONE_<date>, X_OLD → X, drops X_ALL. Nothing is lost.

MODE PURGE_ONLY (a table that already is an archive, keyed by a date):
rows dated more than ARCHIVE_KEEP_DAYS days ago are deleted. `compress`
turns such a heap into a clustered columnstore once.

Nightly mover (prod only; Business Rule HIST_ARCHIVE_ON and the table's own
on/off): runs beyond X move X → X_ARCHIVE in committed batches (resumable),
archive runs older than Y days are deleted in batches and the archive is
reorganised so the space comes back, X_ALL is rebuilt (columns drift).
Every run is written to ARS_HIST_RUN_LOG.
"""
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.services import history_policy as hp
from app.services.business_rules import rule_flag, rule_value

ARCHIVE_BATCH_ROWS = 200000      # ≥ 102,400: each batch lands as a compressed columnstore rowgroup
PURGE_BATCH_ROWS = 200000
PREVIEW_COUNT_MAX_ROWS = 50_000_000   # PURGE_ONLY preview counts rows only below this (or columnstore)

q, oid = hp.q, hp.oid


# ── tables and names ────────────────────────────────────────────────────────
def split_policies(conn) -> List[Dict[str, Any]]:
    return hp.policies(conn, "SPLIT")


def history_tables(conn=None) -> List[str]:
    """Managed history tables (MODE SPLIT)."""
    if conn is not None:
        return [p["TABLE_NAME"] for p in split_policies(conn)]
    from app.database.session import get_data_engine
    with get_data_engine().connect() as c:
        return [p["TABLE_NAME"] for p in split_policies(c)]


def names(x: str, p: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    arc = (p or {}).get("ARCHIVE_TABLE") or f"{x}_ARCHIVE"
    return {"hot": x, "new": f"{x}_NEW", "old": f"{x}_OLD", "archive": arc, "all": f"{x}_ALL"}


def _exists(conn, name: str, kind: str = "U") -> bool:
    return hp.exists(conn, name, kind)


def _policy(conn, x: str) -> Dict[str, Any]:
    p = hp.policy(conn, x)
    if not p:
        raise LookupError(f"{x} is not a managed table (Settings › History & Archive)")
    return p


def is_switched(conn, x: str, p: Optional[Dict[str, Any]] = None) -> bool:
    """Switched = hot table + archive, and the old table beside it (or the
    policy says it was switched — the old table may have been dropped)."""
    try:
        p = p or hp.policy(conn, x)
    except Exception:
        p = None
    n = names(x, p)
    if not (_exists(conn, n["hot"]) and _exists(conn, n["archive"])):
        return False
    return _exists(conn, n["old"]) or bool(p and p.get("SWITCHED_AT"))


def _columns(conn, table: str) -> List[Dict[str, Any]]:
    """[{name, type}] in column order; type is a full SQL type (MAX kept)."""
    sysdb = "tempdb.sys" if table.startswith("#") else "sys"
    rows = conn.execute(text(f"""
        SELECT c.name, t.name AS tname, c.max_length, c.precision, c.scale
        FROM {sysdb}.columns c JOIN {sysdb}.types t ON t.user_type_id = c.user_type_id
        WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id
    """), {"t": oid(table)}).fetchall()
    out = []
    for name, tname, max_len, prec, scale in rows:
        tn = tname.lower()
        if tn in ("nvarchar", "nchar"):
            typ = f"{tn.upper()}({'MAX' if max_len == -1 else max_len // 2})"
        elif tn in ("varchar", "char", "varbinary", "binary"):
            typ = f"{tn.upper()}({'MAX' if max_len == -1 else max_len})"
        elif tn in ("decimal", "numeric"):
            typ = f"{tn.upper()}({prec},{scale})"
        elif tn in ("datetime2", "time", "datetimeoffset"):
            typ = f"{tn.upper()}({scale})"
        else:
            typ = tn.upper()
        out.append({"name": name, "type": typ, "max_len": max_len})
    return out


def _key_columns(cols: List[Dict[str, Any]], key: str = "SESSION_ID") -> List[str]:
    """The run column, plus MAJ_CAT when it can be an index key (not MAX, ≤ 800 bytes)."""
    by = {c["name"].upper(): c for c in cols}
    keys = [by[key.upper()]["name"] if key.upper() in by else key]
    mc = by.get("MAJ_CAT")
    if mc and mc["max_len"] != -1 and mc["max_len"] <= 800 and mc["name"].upper() != key.upper():
        keys.append(mc["name"])
    return keys


def _ext_prop(conn, table: str, prop: str) -> Optional[str]:
    if table.startswith("#"):
        return None
    return conn.execute(text("""
        SELECT CAST(value AS NVARCHAR(4000)) FROM sys.extended_properties
        WHERE major_id = OBJECT_ID(:t) AND minor_id = 0 AND name = :p
    """), {"t": oid(table), "p": prop}).scalar()


def _set_ext_prop(conn, table: str, prop: str, value: str) -> None:
    if table.startswith("#"):
        return
    conn.execute(text("""
        IF EXISTS (SELECT 1 FROM sys.extended_properties
                   WHERE major_id = OBJECT_ID(:t) AND minor_id = 0 AND name = :p)
            EXEC sp_updateextendedproperty @name = :p, @value = :v,
                 @level0type = 'SCHEMA', @level0name = 'dbo', @level1type = 'TABLE', @level1name = :tn
        ELSE
            EXEC sp_addextendedproperty @name = :p, @value = :v,
                 @level0type = 'SCHEMA', @level0name = 'dbo', @level1type = 'TABLE', @level1name = :tn
    """), {"t": oid(table), "tn": table, "p": prop, "v": value})


def _sql_str(v: Any) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _iso_ms(v: Any) -> str:
    """A time as 'yyyy-mm-ddThh:mm:ss.mmm' — the one text form SQL Server
    reads the same under every DATEFORMAT / language, also for DATETIME."""
    if isinstance(v, datetime):
        return v.isoformat(timespec="milliseconds")
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day).isoformat(timespec="milliseconds")
    return str(v)


def _is_columnstore(conn, table: str) -> bool:
    sysdb = "tempdb.sys" if table.startswith("#") else "sys"
    return bool(conn.execute(text(f"SELECT TOP 1 1 FROM {sysdb}.indexes WHERE object_id = OBJECT_ID(:t) "
                                  f"AND type IN (5, 6)"), {"t": oid(table)}).scalar())


# ── status (script + page) ──────────────────────────────────────────────────
def status(conn) -> List[Dict[str, Any]]:
    """Per managed table: which pieces exist, sizes (metadata only), register
    counts and the last run."""
    pols = hp.policies(conn)
    reg = {}
    for t, loc, n, oldest, newest_ in conn.execute(text(f"""
        SELECT TABLE_NAME, LOCATION, COUNT(*), MIN(APPROVED_AT), MAX(APPROVED_AT)
        FROM {q(hp.REGISTER)} GROUP BY TABLE_NAME, LOCATION
    """)).fetchall():
        reg.setdefault(t.upper(), {})[loc] = {"runs": int(n), "oldest": oldest, "newest": newest_}
    last = {}
    for r in conn.execute(text(f"""
        SELECT l.* FROM {q(hp.RUN_LOG)} l
        JOIN (SELECT TABLE_NAME, MAX(LOG_ID) AS LOG_ID FROM {q(hp.RUN_LOG)}
              WHERE RUN_TYPE <> 'PREVIEW' GROUP BY TABLE_NAME) m ON m.LOG_ID = l.LOG_ID
    """)).fetchall():
        d = dict(r._mapping)
        last[d["TABLE_NAME"].upper()] = d
    out = []
    for p in pols:
        x = p["TABLE_NAME"]
        n = names(x, p)
        row = {**p, "exists": _exists(conn, x)}
        if p["MODE"] == "SPLIT":
            row["switched"] = is_switched(conn, x, p)
            row["sizes"] = {k: hp.table_size(conn, n[k]) for k in ("hot", "archive", "old", "new")}
            row["view"] = _exists(conn, n["all"], "V")
            row["hot_from"] = _ext_prop(conn, x, "ARS_HOT_FROM") if row["switched"] else None
        else:
            row["switched"] = None
            row["sizes"] = {"hot": hp.table_size(conn, x)}
        row["register"] = reg.get(x.upper(), {})
        row["last_run"] = last.get(x.upper())
        out.append(row)
    return out


def revert_window(conn) -> Optional[int]:
    """Runs an approve can still be reverted within: the smallest X among the
    switched approve tables (None = nothing switched, no limit from here)."""
    xs = [p["HOT_KEEP_SESSIONS"] for p in split_policies(conn)
          if p.get("TABLE_GROUP") == hp.APPROVE_GROUP and p.get("HOT_KEEP_SESSIONS")
          and is_switched(conn, p["TABLE_NAME"], p)]
    return min(xs) if xs else None


# ── One-time switch ─────────────────────────────────────────────────────────
def _copy_constraints_sql(conn, src: str, dst: str) -> List[str]:
    """CHECK and DEFAULT constraints of src re-created on dst (SELECT INTO
    copies neither). Names get a _H<random> suffix: constraint names are per
    schema, and an undone switch keeps its table (and names) around."""
    sfx = "_H" + uuid.uuid4().hex[:6]
    sysdb = "tempdb.sys" if src.startswith("#") else "sys"
    sql = []
    for name, definition in conn.execute(text(f"""
        SELECT name, definition FROM {sysdb}.check_constraints WHERE parent_object_id = OBJECT_ID(:t)
    """), {"t": oid(src)}).fetchall():
        sql.append(f"ALTER TABLE {q(dst)} WITH CHECK ADD CONSTRAINT [{name[:100]}{sfx}] CHECK {definition}")
    for name, definition, col in conn.execute(text(f"""
        SELECT d.name, d.definition, c.name FROM {sysdb}.default_constraints d
        JOIN {sysdb}.columns c ON c.object_id = d.parent_object_id AND c.column_id = d.parent_column_id
        WHERE d.parent_object_id = OBJECT_ID(:t)
    """), {"t": oid(src)}).fetchall():
        sql.append(f"ALTER TABLE {q(dst)} ADD CONSTRAINT [{name[:100]}{sfx}] DEFAULT {definition} FOR [{col}]")
    return sql


def prepare_plan(conn, x: str, keep: Optional[int] = None) -> Dict[str, Any]:
    """The statements `prepare` runs, the runs it keeps hot, and whether it may run.
    Reads every run of X (one GROUP BY over the table)."""
    problems: List[str] = []
    p = hp.policy(conn, x)
    if not p:
        return {"ok": False, "problems": [f"{x} is not a managed table"], "sql": []}
    if p["MODE"] != "SPLIT":
        return {"ok": False, "problems": [f"{x} is {p['MODE']}: nothing to switch (see `compress`)"], "sql": []}
    keep = int(keep or p.get("HOT_KEEP_SESSIONS") or 0)
    n = names(x, p)
    if keep < 1:
        problems.append("Keep runs (X) is not set")
    if not _exists(conn, x):
        problems.append(f"{x} does not exist")
    if _exists(conn, n["old"]):
        problems.append(f"{n['old']} exists: {x} is already switched")
    if _exists(conn, n["new"]):
        problems.append(f"{n['new']} exists from an earlier prepare: drop it first (prepare --restart)")
    if not x.startswith("#"):
        recovery = conn.execute(text(
            "SELECT recovery_model_desc FROM sys.databases WHERE database_id = DB_ID()")).scalar()
        if recovery not in ("SIMPLE", "BULK_LOGGED"):
            problems.append(f"recovery model {recovery}: the copy would be fully logged")
    if problems:
        return {"ok": False, "problems": problems, "sql": []}
    key, dcol = p["KEY_COL"], p["DATE_COL"]
    sessions = hp.table_sessions(conn, p)
    kept_all = hp.keep_list(conn, p, keep, extra=sessions)
    here = {str(s["key"]): s for s in sessions}
    kept = [k for k in kept_all if k in here]
    hot_from = min((here[k]["approved_at"] for k in kept), default=None)
    others = [s for s in sessions if str(s["key"]) not in kept]
    if hot_from is not None:
        clash = [str(s["key"]) for s in others if s["approved_at"] >= hot_from]
        if clash:
            problems.append(f"runs not kept but approved after the oldest kept run: {', '.join(clash[:5])}")
    if problems:
        return {"ok": False, "problems": problems, "sql": []}
    cols = _columns(conn, x)
    keys = _key_columns(cols, key)
    col_list = ", ".join(f"[{c['name']}]" for c in cols)
    sql = [f"SELECT TOP 0 * INTO {q(n['new'])} FROM {q(x)}"]
    sql += _copy_constraints_sql(conn, x, n["new"])
    sql.append(f"CREATE CLUSTERED INDEX [IX_{x.lstrip('#')}_session] ON {q(n['new'])} "
               f"({', '.join(f'[{k}]' for k in keys)}) WITH (DATA_COMPRESSION = PAGE)")
    if kept:
        sql.append(f"INSERT INTO {q(n['new'])} WITH (TABLOCK) ({col_list}) "
                   f"SELECT {col_list} FROM {q(x)} WHERE [{key}] IN ({', '.join(_sql_str(k) for k in kept)}) "
                   f"ORDER BY {', '.join(f'[{k}]' for k in keys)}")
    sql.append(f"CREATE NONCLUSTERED INDEX [IX_{x.lstrip('#')}_approved_at] ON {q(n['new'])} ([{dcol}] DESC) "
               f"WITH (DATA_COMPRESSION = PAGE)")
    y = p.get("ARCHIVE_KEEP_DAYS")
    newest_old = max((s["approved_at"] for s in others), default=None)
    if not others or y == 0:
        drop_after = date.today()
    elif y is None:
        drop_after = None
    else:
        d = newest_old.date() if isinstance(newest_old, datetime) else newest_old
        drop_after = d + timedelta(days=int(y) + 1)
    return {"ok": True, "problems": [], "sql": sql, "keys": keys, "keep": keep,
            "kept": kept, "kept_rows": sum(here[k]["rows"] for k in kept),
            "hot_from": _iso_ms(hot_from or datetime.now()),
            "runs_in_table": len(sessions), "old_drop_after": drop_after.isoformat() if drop_after else None,
            "sessions": sessions}


def prepare(engine, x: str, keep: Optional[int] = None, restart: bool = False) -> Dict[str, Any]:
    with engine.connect() as conn:
        n = names(x, hp.policy(conn, x))
        if restart and _exists(conn, n["new"]) and not _exists(conn, n["old"]):
            conn.execute(text(f"DROP TABLE {q(n['new'])}"))
            conn.commit()
        plan = prepare_plan(conn, x, keep)
        if not plan["ok"]:
            return plan
        t0 = time.time()
        for stmt in plan["sql"]:
            logger.info(f"[hist-archive] {x}: {stmt[:160]}")
            conn.execute(text(stmt))
            conn.commit()
        _set_ext_prop(conn, n["new"], "ARS_HOT_FROM", plan["hot_from"])
        _set_ext_prop(conn, n["new"], "ARS_PREPARED_AT", datetime.now().isoformat(timespec="seconds"))
        if plan["old_drop_after"]:
            _set_ext_prop(conn, n["new"], "ARS_OLD_DROP_AFTER", plan["old_drop_after"])
        # every run in the table is in the register as HOT until the switch
        hp.upsert_sessions(conn, x, plan["sessions"], "HOT")
        conn.commit()
        rows = conn.execute(text(f"SELECT COUNT_BIG(*) FROM {q(n['new'])}")).scalar()
    took = round(time.time() - t0, 1)
    logger.info(f"[hist-archive] {x}: prepared {rows} hot rows ({len(plan['kept'])} runs) in {took}s")
    out = {k: v for k, v in plan.items() if k != "sessions"}
    return {**out, "rows": int(rows or 0), "seconds": took}


def _changed_since(conn, since: str) -> int:
    """APPROVE ops created or reverted since `since` (ISO time)."""
    try:
        return int(conn.execute(text("""
            SELECT COUNT(*) FROM ARS_PEND_ALC_OPERATIONS
            WHERE OP_TYPE = 'APPROVE' AND (OP_DATE >= :s OR REVERTED_AT >= :s)
        """), {"s": since}).scalar() or 0)
    except Exception:
        return 0


def switch(engine, x: str, user: str = "script") -> Dict[str, Any]:
    with engine.connect() as conn:
        p = _policy(conn, x)
        n = names(x, p)
        if not _exists(conn, n["new"]) or _exists(conn, n["old"]):
            return {"ok": False, "problems": [f"run prepare first ({n['new']} missing or {x} already switched)"]}
        prepared_at = _ext_prop(conn, n["new"], "ARS_PREPARED_AT")
        changed = _changed_since(conn, prepared_at) if prepared_at else 1
        if changed:
            return {"ok": False, "problems": [
                f"{changed} approve(s) or revert(s) since prepare ({prepared_at}): prepare again (--restart)"]}
        drop_after = _ext_prop(conn, n["new"], "ARS_OLD_DROP_AFTER")
        try:
            conn.execute(text(f"SELECT TOP 0 1 FROM {q(x)} WITH (TABLOCKX, HOLDLOCK)"))
            conn.execute(text(f"EXEC sp_rename 'dbo.{x}', '{n['old']}'"))
            conn.execute(text(f"EXEC sp_rename 'dbo.{n['new']}', '{x}'"))
            conn.execute(text(f"IF OBJECT_ID('dbo.{n['archive']}', 'U') IS NULL "
                              f"SELECT TOP 0 * INTO dbo.[{n['archive']}] FROM dbo.[{x}]"))
            conn.execute(text(f"""
                IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID('dbo.{n['archive']}')
                               AND type = 5)
                    CREATE CLUSTERED COLUMNSTORE INDEX [CCI_{n['archive']}] ON dbo.[{n['archive']}]
            """))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        _set_ext_prop(conn, x, "ARS_SWITCHED_AT", datetime.now().isoformat(timespec="seconds"))
        conn.commit()
        rebuild_view(conn, x, p)
        conn.commit()
        # register: runs copied into the new hot table stay HOT, the rest sit in X_OLD
        hot_keys = {str(s["key"]) for s in hp.table_sessions(conn, p)}
        old_keys = [r["SESSION_KEY"] for r in hp.register_rows(conn, x, "HOT", limit=100000)
                    if str(r["SESSION_KEY"]) not in hot_keys]
        hp.set_location(conn, x, old_keys, "OLD")
        conn.commit()
        hp.set_switch_state(conn, x, datetime.now().replace(microsecond=0),
                            date.fromisoformat(drop_after) if drop_after else None, user)
    logger.info(f"[hist-archive] {x}: switched ({x} hot, {n['old']} old, {n['archive']}, {n['all']})")
    return {"ok": True, "old_runs": len(old_keys), "old_drop_after": drop_after}


def rebuild_view(conn, x: str, p: Optional[Dict[str, Any]] = None) -> None:
    """X_ALL over whichever of X / X_ARCHIVE / X_OLD exist; a column missing
    from one is NULL there (history columns drift between runs). From X_OLD
    only the runs older than the copied ones (ARS_HOT_FROM): the newer ones
    are in X (or moved on to the archive), or were reverted after the switch."""
    if x.startswith("#"):
        return
    p = p or hp.policy(conn, x)
    n = names(x, p)
    dcol = (p or {}).get("DATE_COL") or "APPROVED_AT"
    parts = [t for t in (n["hot"], n["archive"], n["old"]) if _exists(conn, t)]
    if not parts:
        return
    cols_of = {t: _columns(conn, t) for t in parts}
    cols_by = {t: {c["name"].upper() for c in cols} for t, cols in cols_of.items()}
    order: List[Dict[str, Any]] = []
    seen = set()
    for t in parts:
        for c in cols_of[t]:
            if c["name"].upper() not in seen:
                seen.add(c["name"].upper())
                order.append(c)
    hot_from = _ext_prop(conn, x, "ARS_HOT_FROM")
    selects = []
    for t in parts:
        have = cols_by[t]
        sel = ", ".join(f"[{c['name']}]" if c["name"].upper() in have
                        else f"CAST(NULL AS {c['type']}) AS [{c['name']}]" for c in order)
        where = (f" WHERE [{dcol}] < {_sql_str(hot_from)}"
                 if t == n["old"] and hot_from and dcol.upper() in have else "")
        selects.append(f"SELECT {sel} FROM dbo.[{t}]{where}")
    conn.execute(text(f"CREATE OR ALTER VIEW dbo.[{n['all']}] AS\n" + "\nUNION ALL\n".join(selects)))


def _add_missing_columns(conn, src: str, dst: str) -> List[str]:
    """ALTER TABLE dst ADD every column of src it lacks (NULL). Returns src's columns."""
    have = {c["name"].upper() for c in _columns(conn, dst)}
    cols = _columns(conn, src)
    for c in cols:
        if c["name"].upper() not in have:
            conn.execute(text(f"ALTER TABLE {q(dst)} ADD [{c['name']}] {c['type']} NULL"))
            conn.commit()
    return [c["name"] for c in cols]


def undo(engine, x: str, user: str = "script") -> Dict[str, Any]:
    with engine.connect() as conn:
        p = _policy(conn, x)
        n = names(x, p)
        key, dcol = p["KEY_COL"], p["DATE_COL"]
        if not _exists(conn, n["old"]):
            return {"ok": False, "problems": [f"{x} is not switched or its {n['old']} was dropped"]}
        hot_from = _ext_prop(conn, x, "ARS_HOT_FROM") or "1900-01-01"
        cols_hot = _add_missing_columns(conn, x, n["old"])
        has_archive = _exists(conn, n["archive"])
        cols_arc = _add_missing_columns(conn, n["archive"], n["old"]) if has_archive else []
        stamp = date.today().strftime("%Y%m%d")
        try:
            conn.execute(text(f"SELECT TOP 0 1 FROM {q(x)} WITH (TABLOCKX, HOLDLOCK)"))
            hl = ", ".join(f"[{c}]" for c in cols_hot)
            conn.execute(text(f"""
                INSERT INTO {q(n['old'])} ({hl}) SELECT {hl} FROM {q(x)} h
                WHERE NOT EXISTS (SELECT 1 FROM {q(n['old'])} o WHERE o.[{key}] = h.[{key}])
            """))
            if has_archive:
                al = ", ".join(f"[{c}]" for c in cols_arc)
                conn.execute(text(f"""
                    INSERT INTO {q(n['old'])} ({al}) SELECT {al} FROM {q(n['archive'])} a
                    WHERE NOT EXISTS (SELECT 1 FROM {q(n['old'])} o WHERE o.[{key}] = a.[{key}])
                """))
            # runs reverted after the switch: still in the old heap, gone from hot + archive
            conn.execute(text(f"""
                DELETE o FROM {q(n['old'])} o
                WHERE o.[{dcol}] >= {_sql_str(hot_from)}
                  AND NOT EXISTS (SELECT 1 FROM {q(x)} h WHERE h.[{key}] = o.[{key}])
                  {f"AND NOT EXISTS (SELECT 1 FROM {q(n['archive'])} a WHERE a.[{key}] = o.[{key}])"
                   if has_archive else ""}
            """))
            conn.execute(text(f"IF OBJECT_ID('dbo.{n['all']}', 'V') IS NOT NULL DROP VIEW dbo.[{n['all']}]"))
            conn.execute(text(f"EXEC sp_rename 'dbo.{x}', '{x}_UNDONE_{stamp}'"))
            if has_archive:
                conn.execute(text(f"EXEC sp_rename 'dbo.{n['archive']}', '{n['archive']}_UNDONE_{stamp}'"))
            conn.execute(text(f"EXEC sp_rename 'dbo.{n['old']}', '{x}'"))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        # every run left is back in the one table
        moved = [r["SESSION_KEY"] for r in hp.register_rows(conn, x, limit=100000)
                 if r["LOCATION"] in ("ARCHIVE", "OLD")]
        hp.set_location(conn, x, moved, "HOT")
        conn.commit()
        hp.set_switch_state(conn, x, None, None, user)
        if p.get("IS_ON"):
            hp.update_policy(conn, x, {"IS_ON": False}, user)
    logger.info(f"[hist-archive] {x}: switch undone ({x}_UNDONE_{stamp} kept)")
    return {"ok": True, "kept": f"{x}_UNDONE_{stamp}"}


def drop_old(engine, x: str, force: bool = False, user: str = "script") -> Dict[str, Any]:
    """Drop X_OLD once OLD_DROP_AFTER is reached (its runs past Y days, or
    all of them copied). Its runs leave the X_ALL view and become PURGED."""
    with engine.connect() as conn:
        p = _policy(conn, x)
        n = names(x, p)
        if not _exists(conn, n["old"]):
            return {"ok": False, "problems": [f"{n['old']} does not exist"]}
        if not is_switched(conn, x, p):
            return {"ok": False, "problems": [f"{x} is not switched"]}
        after = p.get("OLD_DROP_AFTER")
        if not force:
            if after is None:
                return {"ok": False, "problems": ["OLD_DROP_AFTER is not set (archive kept for ever): use --force"]}
            if (after if isinstance(after, date) else date.fromisoformat(str(after)[:10])) > date.today():
                return {"ok": False, "problems": [f"{n['old']} may be dropped from {after} (use --force to drop now)"]}
        size = hp.table_size(conn, n["old"])
        conn.execute(text(f"DROP TABLE {q(n['old'])}"))
        conn.commit()
        rebuild_view(conn, x, p)
        olds = [r["SESSION_KEY"] for r in hp.register_rows(conn, x, "OLD", limit=100000)]
        hp.set_location(conn, x, olds, "PURGED")
        conn.commit()
        hp.set_switch_state(conn, x, p.get("SWITCHED_AT"), None, user)
    logger.info(f"[hist-archive] {x}: {n['old']} dropped ({size})")
    return {"ok": True, "dropped": n["old"], "runs": len(olds), "size": size}


def compress_plan(conn, x: str) -> Dict[str, Any]:
    p = hp.policy(conn, x)
    problems = []
    if not p:
        problems.append(f"{x} is not a managed table")
    elif p["MODE"] != "PURGE_ONLY":
        problems.append(f"{x} is {p['MODE']}: history tables are switched (prepare / switch), not compressed")
    elif not _exists(conn, x):
        problems.append(f"{x} does not exist")
    else:
        kind = hp.table_size(conn, x)["kind"]
        if kind != "HEAP":
            problems.append(f"{x} is {kind}, not a heap")
    if problems:
        return {"ok": False, "problems": problems, "sql": []}
    return {"ok": True, "problems": [], "sql": [f"CREATE CLUSTERED COLUMNSTORE INDEX [CCI_{x}] ON {q(x)}"]}


def compress(engine, x: str) -> Dict[str, Any]:
    """PURGE_ONLY heap → clustered columnstore, in place (locks the table
    while it builds; run in a quiet window)."""
    with engine.connect() as conn:
        plan = compress_plan(conn, x)
        if not plan["ok"]:
            return plan
        before = hp.table_size(conn, x)
        t0 = time.time()
        for stmt in plan["sql"]:
            conn.execute(text(stmt))
            conn.commit()
        after = hp.table_size(conn, x)
    return {"ok": True, "before": before, "after": after, "seconds": round(time.time() - t0, 1)}


# ── Nightly mover ───────────────────────────────────────────────────────────
def _dt(v) -> Optional[datetime]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


def plan_table(conn, p: Dict[str, Any]) -> Dict[str, Any]:
    """What a move would do to one table, read-only.
    SPLIT: runs past X → archive (or deleted when Y = 0, or when already past
    Y days), archive runs past Y days → deleted. PURGE_ONLY: the cutoff day."""
    x = p["TABLE_NAME"]
    y = p.get("ARCHIVE_KEEP_DAYS")
    out: Dict[str, Any] = {"table": x, "mode": p["MODE"], "keep": p.get("HOT_KEEP_SESSIONS"),
                           "archive_days": y, "on": p.get("IS_ON")}
    if not _exists(conn, x):
        return {**out, "skip": "table does not exist"}
    if p["MODE"] == "PURGE_ONLY":
        if y is None:
            return {**out, "skip": "Keep days (Y) is not set"}
        cut = hp.cutoff_day(y)
        out["cutoff"] = cut.isoformat()
        size = hp.table_size(conn, x)
        small = size["rows"] is not None and size["rows"] <= PREVIEW_COUNT_MAX_ROWS
        if small or x.startswith("#") or _is_columnstore(conn, x):
            out["purge_rows"] = int(conn.execute(text(
                f"SELECT COUNT_BIG(*) FROM {q(x)} WITH (NOLOCK) WHERE TRY_CONVERT(date, [{p['DATE_COL']}]) < :c"),
                {"c": cut}).scalar() or 0)
        else:
            out["purge_rows"] = None
            out["note"] = (f"rows not counted: {size['rows']:,} rows in a heap — counting reads the whole table"
                           if size["rows"] is not None else "rows not counted")
        return out
    if not is_switched(conn, x, p):
        return {**out, **_switch_outlook(conn, p),
                "skip": "not switched yet (scripts/042_history_archive.py prepare / switch)"}
    n = names(x, p)
    key, dcol = p["KEY_COL"], p["DATE_COL"]
    hot = hp.table_sessions(conn, p)
    keep_all = hp.keep_list(conn, p, extra=hot)
    here = {str(s["key"]) for s in hot}
    keep = [k for k in keep_all if k in here]
    cut = hp.cutoff_day(y) if y else None
    to_archive, to_delete = [], []
    for s in hot:
        if str(s["key"]) in keep:
            continue
        d = _dt(s["approved_at"])
        if y == 0 or (cut and d and d.date() < cut):
            to_delete.append(s)
        else:
            to_archive.append(s)
    to_purge = []
    if cut:
        to_purge = [{"key": r[0], "approved_at": r[1], "rows": int(r[2] or 0)} for r in conn.execute(text(f"""
            SELECT [{key}], MAX([{dcol}]), COUNT_BIG(*) FROM {q(n['archive'])} WITH (NOLOCK)
            WHERE [{dcol}] < :c GROUP BY [{key}] ORDER BY MAX([{dcol}])
        """), {"c": cut}).fetchall()]
    return {**out, "keep_runs": keep, "hot": hot, "to_archive": to_archive, "to_delete": to_delete,
            "to_purge": to_purge, "cutoff": cut.isoformat() if cut else None}


def _switch_outlook(conn, p: Dict[str, Any]) -> Dict[str, Any]:
    """A table not switched yet: what the switch would do with today's X / Y,
    from the register (no scan of the table) — runs kept in history, runs
    left in <table>_OLD, the day that old table may be dropped."""
    regs = hp.register_rows(conn, p["TABLE_NAME"], "HOT", limit=100000)
    if not regs:
        return {}
    hot = sorted(({"key": r["SESSION_KEY"], "approved_at": r["APPROVED_AT"], "rows": r["ROW_COUNT"]} for r in regs),
                 key=lambda s: hp._ts(s["approved_at"]))
    keep_all = hp.keep_list(conn, p)
    keep = [k for k in keep_all if any(str(s["key"]) == k for s in hot)]
    to_old = [s for s in hot if str(s["key"]) not in keep]
    y = p.get("ARCHIVE_KEEP_DAYS")
    newest_old = max((_dt(s["approved_at"]) for s in to_old if s["approved_at"]), default=None)
    if not to_old or y == 0:
        drop_after = date.today()
    elif y is None or newest_old is None:
        drop_after = None
    else:
        drop_after = newest_old.date() + timedelta(days=int(y) + 1)
    return {"keep_runs": keep, "hot": hot, "to_old": to_old,
            "old_drop_after": drop_after.isoformat() if drop_after else None, "from_register": True}


def _run_split(conn, p: Dict[str, Any], plan: Dict[str, Any], deadline: Optional[float],
               info: Dict[str, Any]) -> str:
    from app.services.parked_history import _delete_in_batches, _move_rows_batched
    x = p["TABLE_NAME"]
    n = names(x, p)
    key, dcol = p["KEY_COL"], p["DATE_COL"]
    # the register follows what is physically in the hot table
    hp.upsert_sessions(conn, x, plan["hot"], "HOT")
    conn.commit()
    status_ = "DONE"
    for s in plan["to_delete"]:
        if deadline and time.time() > deadline:
            return "PARTIAL"
        info["purged_rows"] += _delete_in_batches(conn, q(x), f"[{key}] = :sid", {"sid": s["key"]},
                                                  batch=PURGE_BATCH_ROWS)
        hp.upsert_sessions(conn, x, [s], "PURGED")
        conn.commit()
        info["sessions_purged"] += 1
    cols = _add_missing_columns(conn, x, n["archive"]) if plan["to_archive"] else []
    for s in plan["to_archive"]:
        if deadline and time.time() > deadline:
            return "PARTIAL"
        info["moved_rows"] += _move_rows_batched(
            conn, x, n["archive"], cols, [], f"[{key}] = :sid", {"sid": s["key"]}, {},
            batch=ARCHIVE_BATCH_ROWS)
        hp.upsert_sessions(conn, x, [s], "ARCHIVE")
        conn.commit()
        info["sessions_moved"] += 1
    if plan.get("cutoff"):
        cut = date.fromisoformat(plan["cutoff"])
        purged = 0
        while True:
            if deadline and time.time() > deadline:
                status_ = "PARTIAL"
                break
            res = conn.execute(text(f"DELETE TOP ({PURGE_BATCH_ROWS}) FROM {q(n['archive'])} "
                                    f"WHERE [{dcol}] < :c"), {"c": cut})
            k = int(res.rowcount if res.rowcount is not None and res.rowcount >= 0 else 0)
            conn.commit()
            purged += k
            if k < PURGE_BATCH_ROWS:
                break
        info["purged_rows"] += purged
        if status_ == "DONE":
            hp.upsert_sessions(conn, x, plan["to_purge"], "PURGED")
            info["sessions_purged"] += len(plan["to_purge"])
            # archived runs the register knows of that are past Y days are gone too
            conn.execute(text(f"""
                UPDATE {q(hp.REGISTER)} SET LOCATION = 'PURGED', PURGED_AT = SYSDATETIME(),
                       UPDATED_AT = SYSDATETIME()
                WHERE TABLE_NAME = :t AND LOCATION = 'ARCHIVE' AND APPROVED_AT < :c
            """), {"t": x, "c": cut})
            conn.commit()
        if purged and _is_columnstore(conn, n["archive"]):
            # deleted rows keep their space in a columnstore until a reorganise
            conn.execute(text(f"ALTER INDEX ALL ON {q(n['archive'])} REORGANIZE"))
            conn.commit()
    rebuild_view(conn, x, p)
    conn.commit()
    return status_


def _run_purge_only(conn, p: Dict[str, Any], plan: Dict[str, Any], deadline: Optional[float],
                    info: Dict[str, Any]) -> str:
    x = p["TABLE_NAME"]
    cut = date.fromisoformat(plan["cutoff"])
    status_ = "DONE"
    while True:
        if deadline and time.time() > deadline:
            status_ = "PARTIAL"
            break
        # TABLOCK: a heap gives its emptied pages back only under a table lock
        res = conn.execute(text(f"DELETE TOP ({PURGE_BATCH_ROWS}) FROM {q(x)} WITH (TABLOCK) "
                                f"WHERE TRY_CONVERT(date, [{p['DATE_COL']}]) < :c"), {"c": cut})
        k = int(res.rowcount if res.rowcount is not None and res.rowcount >= 0 else 0)
        conn.commit()
        info["purged_rows"] += k
        if k < PURGE_BATCH_ROWS:
            break
    if info["purged_rows"] and _is_columnstore(conn, x):
        conn.execute(text(f"ALTER INDEX ALL ON {q(x)} REORGANIZE"))
        conn.commit()
    return status_


def _brief(plan: Dict[str, Any]) -> str:
    if plan.get("skip") and plan.get("from_register"):
        return (f"{plan['skip']}; the switch would keep {len(plan['keep_runs'])} run(s) in history and leave "
                f"{len(plan['to_old'])} in the old table (droppable from {plan['old_drop_after'] or 'never'})")
    if plan.get("skip"):
        return plan["skip"]
    if plan["mode"] == "PURGE_ONLY":
        rows = plan.get("purge_rows")
        return (f"rows dated before {plan['cutoff']}: "
                + (f"{rows:,}" if rows is not None else "not counted"))
    return (f"keep {len(plan['keep_runs'])} run(s); to archive {len(plan['to_archive'])}, "
            f"delete {len(plan['to_delete'])}, archive runs past Y days {len(plan['to_purge'])}")


def _plain(plan: Dict[str, Any]) -> Dict[str, Any]:
    """A plan the API can return (runs as {key, approved_at, rows})."""
    out = dict(plan)
    for k in ("hot", "to_archive", "to_delete", "to_purge", "to_old"):
        if k in out:
            out[k] = [{"key": s["key"], "approved_at": s["approved_at"], "rows": s.get("rows")} for s in out[k]]
    return out


def move_to_archive(engine, deadline: Optional[float] = None, dry_run: bool = False,
                    tables: Optional[List[str]] = None, run_type: str = "NIGHTLY",
                    user: Optional[str] = None, only_on: bool = True, progress=None) -> Dict[str, Any]:
    """Apply every managed table's X / Y (or, with dry_run, say what would
    happen). Only switched SPLIT tables move; only tables that are on, unless
    only_on is False (Preview). Stops starting new work after `deadline`
    (time.time()); the next run carries on. One mover at a time across
    servers (applock)."""
    run_id = str(uuid.uuid4())
    out: Dict[str, Any] = {"run_id": run_id, "run_type": "PREVIEW" if dry_run else run_type,
                           "dry_run": dry_run, "tables": {}}
    lock_conn = None
    if not dry_run:
        lock_conn = engine.connect()
        got = lock_conn.execute(text("""
            DECLARE @r INT;
            EXEC @r = sp_getapplock @Resource = 'ars_hist_archive', @LockMode = 'Exclusive',
                 @LockOwner = 'Session', @LockTimeout = 0;
            SELECT @r;
        """)).scalar()
        if got is not None and int(got) < 0:
            lock_conn.close()
            return {**out, "error": "The history archive is already running (this or another server)."}
    try:
        with engine.connect() as conn:
            pols = hp.policies(conn)
            if tables:
                want = {t.upper() for t in tables}
                pols = [p for p in pols if p["TABLE_NAME"].upper() in want]
            for p in pols:
                x = p["TABLE_NAME"]
                if progress:
                    progress(x)
                t0 = time.time()
                info = {"sessions_moved": 0, "moved_rows": 0, "sessions_purged": 0, "purged_rows": 0}
                log_id = hp.log_start(conn, run_id, out["run_type"], x, user)
                try:
                    plan = plan_table(conn, p)
                    entry = {**_plain(plan), **info}
                    out["tables"][x] = entry
                    if dry_run:
                        hp.log_end(conn, log_id, "DONE", {}, "preview: " + _brief(plan))
                        continue
                    if only_on and not p.get("IS_ON"):
                        entry["skip"] = "turned off"
                        hp.log_end(conn, log_id, "SKIPPED", {}, "turned off")
                        continue
                    if plan.get("skip"):
                        hp.log_end(conn, log_id, "SKIPPED", {}, plan["skip"])
                        continue
                    if deadline and time.time() > deadline:
                        entry["stopped"] = "time budget"
                        hp.log_end(conn, log_id, "PARTIAL", info, "time budget used up before this table")
                        continue
                    st = (_run_split if p["MODE"] == "SPLIT" else _run_purge_only)(conn, p, plan, deadline, info)
                    n = names(x, p)
                    info["hot_gb"] = hp.table_size(conn, x)["gb"]
                    info["archive_gb"] = hp.table_size(conn, n["archive"])["gb"] if p["MODE"] == "SPLIT" else None
                    entry.update(info, status=st)
                    if st == "PARTIAL":
                        entry["stopped"] = "time budget"
                    hp.log_end(conn, log_id, st, info,
                               f"{'stopped at the time budget; ' if st == 'PARTIAL' else ''}{_brief(plan)} "
                               f"({hp.elapsed(t0)} s)")
                    logger.info(f"[hist-archive] {x}: {st} moved {info['sessions_moved']} run(s) / "
                                f"{info['moved_rows']} rows, deleted {info['sessions_purged']} run(s) / "
                                f"{info['purged_rows']} rows")
                except Exception as e:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    logger.warning(f"[hist-archive] {x}: failed: {e}")
                    out["tables"].setdefault(x, {})["error"] = str(e)
                    hp.log_end(conn, log_id, "FAILED", info, str(e))
    finally:
        if lock_conn is not None:
            try:
                lock_conn.execute(text("EXEC sp_releaseapplock @Resource = 'ars_hist_archive', "
                                       "@LockOwner = 'Session'"))
            except Exception:
                pass
            lock_conn.close()
    return out


# ── Reads and revert ────────────────────────────────────────────────────────
def session_archived(conn, session_id: str) -> bool:
    """True when ANY switched approve table holds the run only in X_ARCHIVE /
    X_OLD (not in its hot table): revert can't put it back. Tables keep
    different numbers of runs, so one table being hot is not enough."""
    for p in split_policies(conn):
        if p.get("TABLE_GROUP") != hp.APPROVE_GROUP:
            continue
        x = p["TABLE_NAME"]
        if not is_switched(conn, x, p):
            continue
        n, key = names(x, p), p["KEY_COL"]
        if conn.execute(text(f"SELECT TOP 1 1 FROM {q(x)} WHERE [{key}] = :s"), {"s": session_id}).scalar():
            continue
        for t in (n["archive"], n["old"]):
            if _exists(conn, t) and conn.execute(
                    text(f"SELECT TOP 1 1 FROM {q(t)} WHERE [{key}] = :s"), {"s": session_id}).scalar():
                return True
    return False


def revert_blocked_message(conn, session_id: str) -> Optional[str]:
    if not session_archived(conn, session_id):
        return None
    w = revert_window(conn)
    return (f"Cannot revert this approve — session {session_id} has moved to the history archive"
            + (f" (history keeps the last {w} approved run(s))" if w else "") + ".")


def read_source(conn, x: str, session_id: Optional[str], date_from: Optional[str]) -> str:
    """Table or view a history list should read: the hot table, or X_ALL when
    the request reaches past the hot runs (a date before the oldest hot run,
    or a session not in hot history)."""
    try:
        p = hp.policy(conn, x)
    except Exception:
        return x
    if not p or p["MODE"] != "SPLIT" or not is_switched(conn, x, p):
        return x
    n = names(x, p)
    if not _exists(conn, n["all"], "V"):
        return x
    key, dcol = p["KEY_COL"], p["DATE_COL"]
    if date_from:
        oldest = conn.execute(text(f"SELECT MIN([{dcol}]) FROM {q(x)}")).scalar()
        if oldest is None or str(date_from)[:10] < str(oldest)[:10]:
            return n["all"]
    if session_id and not conn.execute(text(f"SELECT TOP 1 1 FROM {q(x)} WHERE [{key}] = :s"),
                                       {"s": session_id}).scalar():
        return n["all"]
    return x


# ── busy check, Run now, nightly scheduler ─────────────────────────────────
def busy(engine) -> Optional[str]:
    """Why the mover should wait (a listing run or an approve), else None."""
    from app.services.parked_history import has_running_session
    try:
        if has_running_session():
            return "a Listing & Alloc run is in progress"
        with engine.connect() as conn:
            if conn.execute(text(
                "SELECT TOP 1 1 FROM ARS_ASYNC_JOBS WHERE kind = 'approve' "
                "AND status IN ('pending', 'running') AND created_at > DATEADD(hour, -6, GETDATE())"
            )).scalar():
                return "an approve is in progress"
    except Exception:
        return None
    return None


def budget_seconds() -> int:
    return int(float(rule_value("HIST_ARCHIVE_BUDGET_MIN", 120) or 120) * 60)


_run_state: Dict[str, Any] = {"running": False}
_run_lock = threading.Lock()


def run_state() -> Dict[str, Any]:
    return dict(_run_state)


def start_run(tables: Optional[List[str]], user: str) -> Dict[str, Any]:
    """Run now (page): a background thread on this server, the same work as
    the nightly move for the chosen tables (those that are on)."""
    from app.database.session import get_data_engine
    engine = get_data_engine()
    why = busy(engine)
    if why:
        return {"started": False, "error": f"Not started: {why}. Try again when it ends."}
    if not _run_lock.acquire(blocking=False):
        return {"started": False, "error": "A run is already going on this server.", "state": run_state()}
    _run_state.clear()
    _run_state.update({"running": True, "started_by": user, "started_at": hp.now_iso(),
                       "tables": tables or "all", "table": None})

    def work():
        try:
            res = move_to_archive(engine, deadline=time.time() + budget_seconds(), tables=tables,
                                  run_type="RUN_NOW", user=user,
                                  progress=lambda t: _run_state.update(table=t))
            _run_state.update(result=res, error=res.get("error"))
        except Exception as e:
            logger.exception("[hist-archive] run now failed")
            _run_state.update(error=str(e))
        finally:
            _run_state.update(running=False, ended_at=hp.now_iso(), table=None)
            _run_lock.release()

    threading.Thread(target=work, name="HistoryArchiveRunNow", daemon=True).start()
    return {"started": True, "state": run_state()}


class HistoryArchiver:
    """Checks every 10 minutes; once a day at HIST_ARCHIVE_HOUR (IST, default
    05:00 — after the night's approve, before the first DO update) runs
    move_to_archive with HIST_ARCHIVE_BUDGET_MIN minutes, unless
    HIST_ARCHIVE_ON is off or a listing run / approve is in progress (then it
    tries again next check)."""

    def __init__(self, interval_seconds: int = 600) -> None:
        self._interval = interval_seconds
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.last_day: Optional[str] = None
        self.last: Dict[str, Any] = {}

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="HistoryArchiver", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def due(self, now_ist: datetime) -> bool:
        if not rule_flag("HIST_ARCHIVE_ON", default=False):
            return False
        hour = int(rule_value("HIST_ARCHIVE_HOUR", 5) or 5)
        return now_ist.hour == hour and self.last_day != now_ist.date().isoformat()

    def _loop(self) -> None:
        from app.core.ist_time import now_ist
        from app.database.session import get_data_engine
        while self._running:
            end = time.time() + self._interval
            while self._running and time.time() < end:
                time.sleep(2)
            if not self._running:
                break
            try:
                now = now_ist()
                if not self.due(now):
                    continue
                engine = get_data_engine()
                why = busy(engine)
                if why:
                    logger.info(f"[hist-archive] nightly move waits: {why}")
                    continue
                if not _run_lock.acquire(blocking=False):
                    logger.info("[hist-archive] nightly move waits: a Run now is going")
                    continue
                try:
                    self.last_day = now.date().isoformat()
                    self.last = move_to_archive(engine, deadline=time.time() + budget_seconds(),
                                                run_type="NIGHTLY", user="nightly")
                finally:
                    _run_lock.release()
            except Exception as e:
                logger.warning(f"[hist-archive] nightly move failed: {e}")


history_archiver = HistoryArchiver()
