"""
History & Archive — per-table settings (Settings › History & Archive).

Each managed table has one row in ARS_HIST_POLICY:

  X  HOT_KEEP_SESSIONS   the history table keeps the newest X approved runs;
                         older runs move to <table>_ARCHIVE.
  Y  ARCHIVE_KEEP_DAYS   archived runs approved more than Y days ago are
                         deleted. 0 = no archive (runs past X are deleted),
                         blank = the archive keeps them for ever.

Four control tables (self-healed here, additive only):

  ARS_HIST_POLICY      one row per managed table (X, Y, on/off, mode, group)
  ARS_HIST_POLICY_LOG  who changed which setting, old → new
  ARS_HIST_SESSION     register: where each approved run sits per table
                       (HOT / ARCHIVE / OLD / PURGED / REVERTED)
  ARS_HIST_RUN_LOG     every nightly move, Run now and Preview, per table

"The newest X runs" is ONE list per TABLE_GROUP: the approve tables
(ARS_ALLOC_HISTORY, ARS_LISTING_WORKING_HISTORY, …) are group APPROVE_RUN,
so they agree on what a run is even when a table has no rows for one (RDC
split on a non-pool run). ARS_LISTING_SESSIONS can't be that list: it has no
approve date and its PARKED_STATUS is stale on many runs.

Modes:
  SPLIT       history table + <table>_ARCHIVE (after the one-time switch,
              scripts/042_history_archive.py).
  PURGE_ONLY  the table already is an archive keyed by a date
              (ET_STORE_STOCK_ARCHIVE_DATA): rows dated more than Y days ago
              are deleted; X is not used.

Every new row starts OFF. Nothing moves until the table is switched, its row
is on, and Business Rule HIST_ARCHIVE_ON is on.
"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from loguru import logger
from sqlalchemy import text

POLICY = "ARS_HIST_POLICY"
POLICY_LOG = "ARS_HIST_POLICY_LOG"
REGISTER = "ARS_HIST_SESSION"
RUN_LOG = "ARS_HIST_RUN_LOG"

MODES = ("SPLIT", "PURGE_ONLY")
LOCATIONS = ("HOT", "ARCHIVE", "OLD", "PURGED", "REVERTED")
APPROVE_GROUP = "APPROVE_RUN"

# Derived names a managed table must not end with (they belong to a switch).
DERIVED_SUFFIXES = ("_ARCHIVE", "_OLD", "_NEW", "_ALL")

# Fields the page may change on an existing row.
EDITABLE = ("HOT_KEEP_SESSIONS", "ARCHIVE_KEEP_DAYS", "IS_ON", "REMARKS", "TABLE_GROUP", "SORT_ORDER")

DEFAULT_POLICIES: List[Dict[str, Any]] = [
    # smallest first = the order to switch them in, one per night
    {"TABLE_NAME": "ARS_ALLOC_RDC_SPLIT_HISTORY", "TABLE_GROUP": APPROVE_GROUP, "MODE": "SPLIT",
     "HOT_KEEP_SESSIONS": 7, "ARCHIVE_KEEP_DAYS": 90, "SORT_ORDER": 10,
     "REMARKS": "Central RDC pool picklist per approved run (~0.05 GB a run). Switch this one first."},
    {"TABLE_NAME": "ARS_MSA_TOTAL_HISTORY", "TABLE_GROUP": APPROVE_GROUP, "MODE": "SPLIT",
     "HOT_KEEP_SESSIONS": 7, "ARCHIVE_KEEP_DAYS": 90, "SORT_ORDER": 20,
     "REMARKS": "MSA totals per approved run (~0.2 GB a run)."},
    {"TABLE_NAME": "ARS_ALLOC_HISTORY", "TABLE_GROUP": APPROVE_GROUP, "MODE": "SPLIT",
     "HOT_KEEP_SESSIONS": 7, "ARCHIVE_KEEP_DAYS": 90, "SORT_ORDER": 30,
     "REMARKS": "Approved allocation lines (~2 GB a run)."},
    {"TABLE_NAME": "ARS_LISTING_WORKING_HISTORY", "TABLE_GROUP": APPROVE_GROUP, "MODE": "SPLIT",
     "HOT_KEEP_SESSIONS": 3, "ARCHIVE_KEEP_DAYS": 30, "SORT_ORDER": 40,
     "REMARKS": "Biggest table (~16 GB a run, 322 GB on 12 Nov 2026)."},
    {"TABLE_NAME": "ARS_LISTING_HISTORY", "TABLE_GROUP": APPROVE_GROUP, "MODE": "SPLIT",
     "HOT_KEEP_SESSIONS": 3, "ARCHIVE_KEEP_DAYS": 30, "SORT_ORDER": 50,
     "REMARKS": "Filled only when audit mode (LST_AUDIT_ALL_TO_WORKING) is off; empty since 17 Oct 2026."},
    {"TABLE_NAME": "ET_STORE_STOCK_ARCHIVE_DATA", "TABLE_GROUP": "STORE_STOCK", "MODE": "PURGE_ONLY",
     "KEY_COL": "DATE", "DATE_COL": "DATE", "HOT_KEEP_SESSIONS": None, "ARCHIVE_KEEP_DAYS": 10,
     "SORT_ORDER": 60,
     "REMARKS": "Already an archive (75.6 GB on 12 Nov 2026): rows dated more than Y days ago are deleted. "
                "DATE is text (yyyy-mm-dd); a DATE that is not a date, or in the future, is never deleted."},
]


# ── names ───────────────────────────────────────────────────────────────────
def q(name: str) -> str:
    """Quoted table name: dbo.[X], or [#X] for a temp table (tests)."""
    return f"[{name}]" if name.startswith("#") else f"dbo.[{name}]"


def oid(name: str) -> str:
    """Argument for OBJECT_ID()."""
    return f"tempdb..{name}" if name.startswith("#") else f"dbo.{name}"


def exists(conn, name: str, kind: str = "U") -> bool:
    return bool(conn.execute(text("SELECT CASE WHEN OBJECT_ID(:n, :k) IS NULL THEN 0 ELSE 1 END"),
                             {"n": oid(name), "k": kind}).scalar())


def column_names(conn, table: str) -> List[str]:
    if table.startswith("#"):
        sql = ("SELECT c.name FROM tempdb.sys.columns c WHERE c.object_id = OBJECT_ID(:t) "
               "ORDER BY c.column_id")
    else:
        sql = "SELECT c.name FROM sys.columns c WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id"
    return [r[0] for r in conn.execute(text(sql), {"t": oid(table)}).fetchall()]


# ── control tables ──────────────────────────────────────────────────────────
_ready = False
_ready_lock = threading.Lock()


def _ddl() -> List[str]:
    return [
        f"""IF OBJECT_ID('{oid(POLICY)}', 'U') IS NULL
        CREATE TABLE {q(POLICY)} (
            POLICY_ID          INT IDENTITY(1,1) PRIMARY KEY,
            TABLE_NAME         NVARCHAR(128) NOT NULL UNIQUE,
            ARCHIVE_TABLE      NVARCHAR(128) NULL,
            TABLE_GROUP        NVARCHAR(50)  NULL,
            MODE               VARCHAR(12)   NOT NULL DEFAULT 'SPLIT',
            KEY_COL            NVARCHAR(128) NOT NULL DEFAULT 'SESSION_ID',
            DATE_COL           NVARCHAR(128) NOT NULL DEFAULT 'APPROVED_AT',
            HOT_KEEP_SESSIONS  INT NULL,
            ARCHIVE_KEEP_DAYS  INT NULL,
            IS_ON              BIT NOT NULL DEFAULT 0,
            SWITCHED_AT        DATETIME2(0) NULL,
            OLD_DROP_AFTER     DATE NULL,
            SORT_ORDER         INT NOT NULL DEFAULT 100,
            REMARKS            NVARCHAR(500) NULL,
            CREATED_BY         NVARCHAR(100) NULL,
            CREATED_AT         DATETIME2(0) NOT NULL DEFAULT SYSDATETIME(),
            UPDATED_BY         NVARCHAR(100) NULL,
            UPDATED_AT         DATETIME2(0) NULL,
            CHECK (MODE IN ('SPLIT', 'PURGE_ONLY')),
            CHECK (HOT_KEEP_SESSIONS IS NULL OR HOT_KEEP_SESSIONS >= 1),
            CHECK (ARCHIVE_KEEP_DAYS IS NULL OR ARCHIVE_KEEP_DAYS >= 0)
        )""",
        f"""IF OBJECT_ID('{oid(POLICY_LOG)}', 'U') IS NULL
        CREATE TABLE {q(POLICY_LOG)} (
            LOG_ID      BIGINT IDENTITY(1,1) PRIMARY KEY,
            TABLE_NAME  NVARCHAR(128) NOT NULL,
            FIELD_NAME  NVARCHAR(64)  NOT NULL,
            OLD_VALUE   NVARCHAR(500) NULL,
            NEW_VALUE   NVARCHAR(500) NULL,
            CHANGED_BY  NVARCHAR(100) NOT NULL,
            CHANGED_AT  DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME()
        )""",
        f"""IF OBJECT_ID('{oid(REGISTER)}', 'U') IS NULL
        CREATE TABLE {q(REGISTER)} (
            TABLE_NAME   NVARCHAR(128) NOT NULL,
            SESSION_KEY  NVARCHAR(64)  NOT NULL,
            APPROVED_AT  DATETIME2(0)  NOT NULL,
            APPROVED_BY  NVARCHAR(200) NULL,
            ROW_COUNT    BIGINT NULL,
            LOCATION     VARCHAR(10)   NOT NULL,
            MOVED_AT     DATETIME2(0)  NULL,
            PURGED_AT    DATETIME2(0)  NULL,
            UPDATED_AT   DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME(),
            PRIMARY KEY (TABLE_NAME, SESSION_KEY),
            CHECK (LOCATION IN ('HOT', 'ARCHIVE', 'OLD', 'PURGED', 'REVERTED'))
        )""",
    ] + ([] if REGISTER.startswith("#") else [
        f"""IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_ARS_HIST_SESSION_APPROVED'
                          AND object_id = OBJECT_ID('{oid(REGISTER)}'))
        CREATE INDEX IX_ARS_HIST_SESSION_APPROVED ON {q(REGISTER)} (APPROVED_AT DESC) INCLUDE (LOCATION)""",
    ]) + [
        f"""IF OBJECT_ID('{oid(RUN_LOG)}', 'U') IS NULL
        CREATE TABLE {q(RUN_LOG)} (
            LOG_ID           BIGINT IDENTITY(1,1) PRIMARY KEY,
            RUN_ID           NVARCHAR(36)  NOT NULL,
            RUN_TYPE         VARCHAR(10)   NOT NULL,
            STARTED_BY       NVARCHAR(100) NULL,
            TABLE_NAME       NVARCHAR(128) NOT NULL,
            STARTED_AT       DATETIME2(0)  NOT NULL DEFAULT SYSDATETIME(),
            ENDED_AT         DATETIME2(0)  NULL,
            STATUS           VARCHAR(12)   NOT NULL,
            SESSIONS_MOVED   INT    NOT NULL DEFAULT 0,
            ROWS_MOVED       BIGINT NOT NULL DEFAULT 0,
            SESSIONS_PURGED  INT    NOT NULL DEFAULT 0,
            ROWS_PURGED      BIGINT NOT NULL DEFAULT 0,
            HOT_GB_AFTER     DECIMAL(12,2) NULL,
            ARCHIVE_GB_AFTER DECIMAL(12,2) NULL,
            MESSAGE          NVARCHAR(2000) NULL,
            CHECK (RUN_TYPE IN ('NIGHTLY', 'RUN_NOW', 'PREVIEW')),
            CHECK (STATUS IN ('RUNNING', 'DONE', 'PARTIAL', 'WAITED', 'SKIPPED', 'FAILED'))
        )""",
    ]


def ensure_tables(conn) -> None:
    """Create the four control tables when missing and add the default
    policy rows that are not there yet (all OFF). Additive only."""
    global _ready
    if _ready and not POLICY.startswith("#"):
        return
    with _ready_lock:
        for stmt in _ddl():
            conn.execute(text(stmt))
        conn.commit()
        have = {r[0].upper() for r in conn.execute(text(f"SELECT TABLE_NAME FROM {q(POLICY)}")).fetchall()}
        for p in DEFAULT_POLICIES:
            if p["TABLE_NAME"].upper() in have:
                continue
            conn.execute(text(f"""
                INSERT INTO {q(POLICY)} (TABLE_NAME, ARCHIVE_TABLE, TABLE_GROUP, MODE, KEY_COL, DATE_COL,
                                         HOT_KEEP_SESSIONS, ARCHIVE_KEEP_DAYS, IS_ON, SORT_ORDER, REMARKS,
                                         CREATED_BY)
                VALUES (:t, :a, :g, :m, :k, :d, :x, :y, 0, :s, :r, 'system')
            """), {"t": p["TABLE_NAME"],
                   "a": (f"{p['TABLE_NAME']}_ARCHIVE" if p["MODE"] == "SPLIT" else None),
                   "g": p.get("TABLE_GROUP"), "m": p["MODE"],
                   "k": p.get("KEY_COL", "SESSION_ID"), "d": p.get("DATE_COL", "APPROVED_AT"),
                   "x": p.get("HOT_KEEP_SESSIONS"), "y": p.get("ARCHIVE_KEEP_DAYS"),
                   "s": p.get("SORT_ORDER", 100), "r": p.get("REMARKS")})
        conn.commit()
        _ready = True


# ── policies ────────────────────────────────────────────────────────────────
def _row(r) -> Dict[str, Any]:
    d = dict(r._mapping)
    for k in ("HOT_KEEP_SESSIONS", "ARCHIVE_KEEP_DAYS", "SORT_ORDER", "POLICY_ID"):
        if d.get(k) is not None:
            d[k] = int(d[k])
    d["IS_ON"] = bool(d.get("IS_ON"))
    if not d.get("ARCHIVE_TABLE") and d.get("MODE") == "SPLIT":
        d["ARCHIVE_TABLE"] = f"{d['TABLE_NAME']}_ARCHIVE"
    return d


def policies(conn, mode: Optional[str] = None) -> List[Dict[str, Any]]:
    ensure_tables(conn)
    rows = [_row(r) for r in conn.execute(text(
        f"SELECT * FROM {q(POLICY)} ORDER BY SORT_ORDER, TABLE_NAME")).fetchall()]
    return [p for p in rows if not mode or p["MODE"] == mode]


def policy(conn, table: str) -> Optional[Dict[str, Any]]:
    ensure_tables(conn)
    r = conn.execute(text(f"SELECT * FROM {q(POLICY)} WHERE TABLE_NAME = :t"), {"t": table}).fetchone()
    return _row(r) if r else None


def _norm_int(v, field: str, minimum: int) -> Optional[int]:
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        raise ValueError(f"{field}: '{v}' is not a whole number")
    if float(v) != n:
        raise ValueError(f"{field}: '{v}' is not a whole number")
    if n < minimum:
        raise ValueError(f"{field} must be {minimum} or more")
    return n


def validate_changes(current: Dict[str, Any], changes: Dict[str, Any]) -> Dict[str, Any]:
    """Clean the page's changes against the row; raises ValueError with a
    message the page can show. Returns {field: new value} for real changes."""
    out: Dict[str, Any] = {}
    for f, v in changes.items():
        if f not in EDITABLE:
            raise ValueError(f"{f} can't be changed here")
        if f == "HOT_KEEP_SESSIONS":
            v = _norm_int(v, "Keep runs (X)", 1)
            if v is None and current.get("MODE") == "SPLIT":
                raise ValueError("Keep runs (X) is needed for a history table (1 or more)")
            if current.get("MODE") == "PURGE_ONLY":
                v = None
        elif f == "ARCHIVE_KEEP_DAYS":
            v = _norm_int(v, "Archive days (Y)", 0)
            if v is None and current.get("MODE") == "PURGE_ONLY":
                raise ValueError("Keep days (Y) is needed for a date-keyed table (0 or more)")
        elif f == "IS_ON":
            v = bool(v)
        elif f == "SORT_ORDER":
            v = _norm_int(v, "Order", 0) or 0
        elif f in ("REMARKS", "TABLE_GROUP"):
            v = (str(v).strip() or None) if v is not None else None
            if f == "REMARKS" and v and len(v) > 500:
                raise ValueError("Remarks: 500 characters at most")
            if f == "TABLE_GROUP" and v and len(v) > 50:
                raise ValueError("Group: 50 characters at most")
        if v != current.get(f):
            out[f] = v
    return out


def _fmt(v) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, bool):
        return "on" if v else "off"
    return str(v)


def update_policy(conn, table: str, changes: Dict[str, Any], user: str) -> Dict[str, Any]:
    cur = policy(conn, table)
    if not cur:
        raise LookupError(f"{table} is not a managed table")
    clean = validate_changes(cur, changes)
    if not clean:
        return {"changed": {}, "policy": cur}
    sets = ", ".join(f"[{f}] = :{f}" for f in clean)
    conn.execute(text(f"UPDATE {q(POLICY)} SET {sets}, UPDATED_BY = :who, UPDATED_AT = SYSDATETIME() "
                      f"WHERE TABLE_NAME = :t"), {**clean, "who": user, "t": table})
    for f, v in clean.items():
        conn.execute(text(f"INSERT INTO {q(POLICY_LOG)} (TABLE_NAME, FIELD_NAME, OLD_VALUE, NEW_VALUE, CHANGED_BY) "
                          f"VALUES (:t, :f, :o, :n, :who)"),
                     {"t": table, "f": f, "o": _fmt(cur.get(f)), "n": _fmt(v), "who": user})
    conn.commit()
    logger.info(f"[hist-policy] {table}: {clean} by {user}")
    return {"changed": clean, "policy": policy(conn, table)}


def add_policy(conn, data: Dict[str, Any], user: str) -> Dict[str, Any]:
    """A table the page adds (starts OFF). The table and its key / date
    columns must exist; derived names (_ARCHIVE, _OLD, …) are refused."""
    ensure_tables(conn)
    table = str(data.get("TABLE_NAME") or "").strip()
    mode = str(data.get("MODE") or "SPLIT").strip().upper()
    if not table:
        raise ValueError("Table name is needed")
    if mode not in MODES:
        raise ValueError(f"Mode must be one of {', '.join(MODES)}")
    if any(table.upper().endswith(s) for s in DERIVED_SUFFIXES):
        raise ValueError(f"{table} looks like a table the switch makes ({', '.join(DERIVED_SUFFIXES)})")
    if policy(conn, table):
        raise ValueError(f"{table} is already managed")
    if not exists(conn, table):
        raise ValueError(f"{table} does not exist")
    key = str(data.get("KEY_COL") or ("SESSION_ID" if mode == "SPLIT" else "")).strip()
    dcol = str(data.get("DATE_COL") or ("APPROVED_AT" if mode == "SPLIT" else key)).strip()
    cols = {c.upper(): c for c in column_names(conn, table)}
    for label, c in (("Run column", key), ("Date column", dcol)):
        if not c or c.upper() not in cols:
            raise ValueError(f"{label} '{c}' is not a column of {table}")
    key, dcol = cols[key.upper()], cols[dcol.upper()]
    base = {"MODE": mode}
    x = validate_changes(base, {"HOT_KEEP_SESSIONS": data.get("HOT_KEEP_SESSIONS")}).get("HOT_KEEP_SESSIONS") \
        if mode == "SPLIT" else None
    y = validate_changes(base, {"ARCHIVE_KEEP_DAYS": data.get("ARCHIVE_KEEP_DAYS")}).get("ARCHIVE_KEEP_DAYS")
    group = (str(data.get("TABLE_GROUP") or "").strip() or None)
    remarks = (str(data.get("REMARKS") or "").strip() or None)
    conn.execute(text(f"""
        INSERT INTO {q(POLICY)} (TABLE_NAME, ARCHIVE_TABLE, TABLE_GROUP, MODE, KEY_COL, DATE_COL,
                                 HOT_KEEP_SESSIONS, ARCHIVE_KEEP_DAYS, IS_ON, SORT_ORDER, REMARKS,
                                 CREATED_BY, UPDATED_BY, UPDATED_AT)
        VALUES (:t, :a, :g, :m, :k, :d, :x, :y, 0, :s, :r, :who, :who, SYSDATETIME())
    """), {"t": table, "a": f"{table}_ARCHIVE" if mode == "SPLIT" else None, "g": group, "m": mode,
           "k": key, "d": dcol, "x": x, "y": y, "s": _norm_int(data.get("SORT_ORDER"), "Order", 0) or 100,
           "r": remarks, "who": user})
    conn.execute(text(f"INSERT INTO {q(POLICY_LOG)} (TABLE_NAME, FIELD_NAME, OLD_VALUE, NEW_VALUE, CHANGED_BY) "
                      f"VALUES (:t, 'ADDED', NULL, :n, :who)"),
                 {"t": table, "n": f"{mode}, key {key}, date {dcol}, X {x}, Y {y}", "who": user})
    conn.commit()
    return policy(conn, table)


def set_switch_state(conn, table: str, switched_at: Optional[datetime], old_drop_after: Optional[date],
                     user: str = "script") -> None:
    cur = policy(conn, table)
    if not cur:
        return
    conn.execute(text(f"UPDATE {q(POLICY)} SET SWITCHED_AT = :s, OLD_DROP_AFTER = :o, "
                      f"UPDATED_BY = :who, UPDATED_AT = SYSDATETIME() WHERE TABLE_NAME = :t"),
                 {"s": switched_at, "o": old_drop_after, "who": user, "t": table})
    for f, old, new in (("SWITCHED_AT", cur.get("SWITCHED_AT"), switched_at),
                        ("OLD_DROP_AFTER", cur.get("OLD_DROP_AFTER"), old_drop_after)):
        if _fmt(old) != _fmt(new):
            conn.execute(text(f"INSERT INTO {q(POLICY_LOG)} (TABLE_NAME, FIELD_NAME, OLD_VALUE, NEW_VALUE, "
                              f"CHANGED_BY) VALUES (:t, :f, :o, :n, :who)"),
                         {"t": table, "f": f, "o": _fmt(old), "n": _fmt(new), "who": user})
    conn.commit()


def policy_log(conn, table: Optional[str] = None, limit: int = 1000) -> List[Dict[str, Any]]:
    ensure_tables(conn)
    where = "WHERE TABLE_NAME = :t" if table else ""
    return [dict(r._mapping) for r in conn.execute(text(
        f"SELECT TOP ({int(limit)}) * FROM {q(POLICY_LOG)} {where} ORDER BY LOG_ID DESC"),
        {"t": table} if table else {}).fetchall()]


# ── session register ────────────────────────────────────────────────────────
def group_tables(conn, p: Dict[str, Any]) -> List[str]:
    """Tables that share p's run list: its TABLE_GROUP (SPLIT rows), or p alone."""
    if not p.get("TABLE_GROUP"):
        return [p["TABLE_NAME"]]
    return [x["TABLE_NAME"] for x in policies(conn, "SPLIT") if x.get("TABLE_GROUP") == p["TABLE_GROUP"]]


def upsert_sessions(conn, table: str, sessions: Iterable[Dict[str, Any]], location: str) -> int:
    """sessions: [{key, approved_at, approved_by?, rows?}] → register rows of
    `table` set to `location` (inserted when missing). Caller commits."""
    n = 0
    for s in sessions:
        params = {"t": table, "k": str(s["key"])[:64], "a": s["approved_at"],
                  "b": (str(s["approved_by"])[:200] if s.get("approved_by") else None),
                  "r": s.get("rows"), "l": location}
        # one batch, no reliance on rowcount (NOCOUNT can be left on a pooled connection)
        conn.execute(text(f"""
            IF EXISTS (SELECT 1 FROM {q(REGISTER)} WHERE TABLE_NAME = :t AND SESSION_KEY = :k)
                UPDATE {q(REGISTER)} SET APPROVED_AT = :a, APPROVED_BY = COALESCE(:b, APPROVED_BY),
                       ROW_COUNT = COALESCE(:r, ROW_COUNT), UPDATED_AT = SYSDATETIME(),
                       MOVED_AT = CASE WHEN LOCATION <> :l AND :l IN ('ARCHIVE', 'OLD', 'REVERTED')
                                       THEN SYSDATETIME() ELSE MOVED_AT END,
                       PURGED_AT = CASE WHEN :l = 'PURGED' AND LOCATION <> 'PURGED' THEN SYSDATETIME()
                                        WHEN :l = 'HOT' THEN NULL ELSE PURGED_AT END,
                       LOCATION = :l
                WHERE TABLE_NAME = :t AND SESSION_KEY = :k
            ELSE
                INSERT INTO {q(REGISTER)} (TABLE_NAME, SESSION_KEY, APPROVED_AT, APPROVED_BY, ROW_COUNT,
                                           LOCATION, MOVED_AT, PURGED_AT)
                VALUES (:t, :k, :a, :b, :r, :l,
                        CASE WHEN :l IN ('ARCHIVE', 'OLD', 'REVERTED') THEN SYSDATETIME() END,
                        CASE WHEN :l = 'PURGED' THEN SYSDATETIME() END)
        """), params)
        n += 1
    return n


def set_location(conn, table: str, keys: Iterable[str], location: str) -> None:
    """Register rows of `table` for `keys` → `location` (they must exist). Caller commits."""
    for k in keys:
        conn.execute(text(f"""
            UPDATE {q(REGISTER)} SET LOCATION = :l, UPDATED_AT = SYSDATETIME(),
                   MOVED_AT = CASE WHEN :l IN ('ARCHIVE', 'OLD', 'REVERTED') THEN SYSDATETIME() ELSE MOVED_AT END,
                   PURGED_AT = CASE WHEN :l = 'PURGED' THEN SYSDATETIME() ELSE PURGED_AT END
            WHERE TABLE_NAME = :t AND SESSION_KEY = :k
        """), {"t": table, "k": str(k)[:64], "l": location})


def table_sessions(conn, p: Dict[str, Any], table: Optional[str] = None) -> List[Dict[str, Any]]:
    """Sessions physically in `table` (default: the policy's history table),
    oldest first: [{key, approved_at, approved_by, rows}]."""
    t = table or p["TABLE_NAME"]
    if not exists(conn, t):
        return []
    key, dcol = p["KEY_COL"], p["DATE_COL"]
    by = "MAX([APPROVED_BY])" if "APPROVED_BY" in {c.upper() for c in column_names(conn, t)} else "NULL"
    rows = conn.execute(text(f"""
        SELECT [{key}], MAX([{dcol}]), {by}, COUNT_BIG(*) FROM {q(t)} WITH (NOLOCK)
        GROUP BY [{key}] ORDER BY MAX([{dcol}])
    """)).fetchall()
    return [{"key": r[0], "approved_at": r[1], "approved_by": r[2], "rows": int(r[3] or 0)}
            for r in rows if r[0] is not None and r[1] is not None]


def register_rows(conn, table: Optional[str] = None, location: Optional[str] = None,
                  limit: int = 5000) -> List[Dict[str, Any]]:
    ensure_tables(conn)
    where, params = [], {}
    if table:
        where.append("TABLE_NAME = :t"); params["t"] = table
    if location:
        where.append("LOCATION = :l"); params["l"] = location
    w = ("WHERE " + " AND ".join(where)) if where else ""
    return [dict(r._mapping) for r in conn.execute(text(
        f"SELECT TOP ({int(limit)}) * FROM {q(REGISTER)} {w} ORDER BY APPROVED_AT DESC, TABLE_NAME"),
        params).fetchall()]


def keep_list(conn, p: Dict[str, Any], keep: Optional[int] = None,
              extra: Optional[List[Dict[str, Any]]] = None) -> List[str]:
    """The newest `keep` (default X) approved runs of p's group, newest first.
    One list for the whole group, from the register (REVERTED left out);
    `extra` = sessions not registered yet (a table about to be switched)."""
    keep = int(keep or p.get("HOT_KEEP_SESSIONS") or 0)
    if keep < 1:
        return []
    tables = group_tables(conn, p)
    when: Dict[str, Any] = {}
    if tables:
        marks = ", ".join(f":t{i}" for i in range(len(tables)))
        for k, a in conn.execute(text(f"""
            SELECT SESSION_KEY, MAX(APPROVED_AT) FROM {q(REGISTER)}
            WHERE TABLE_NAME IN ({marks}) AND LOCATION <> 'REVERTED'
            GROUP BY SESSION_KEY
        """), {f"t{i}": t for i, t in enumerate(tables)}).fetchall():
            when[str(k)] = a
    for s in extra or []:
        k = str(s["key"])
        if k not in when or (s["approved_at"] and when[k] and s["approved_at"] > when[k]):
            when[k] = s["approved_at"]
    return newest(when, keep)


def newest(when: Dict[str, Any], keep: int) -> List[str]:
    """The `keep` keys with the latest dates, newest first (ties: key)."""
    ordered = sorted(when.items(), key=lambda kv: (_ts(kv[1]), kv[0]), reverse=True)
    return [k for k, _ in ordered[:max(int(keep), 0)]]


def _ts(v) -> float:
    if v is None:
        return 0.0
    if isinstance(v, datetime):
        return v.timestamp()
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day).timestamp()
    try:
        return datetime.fromisoformat(str(v)).timestamp()
    except ValueError:
        return 0.0


def register_approved(session_id: str) -> None:
    """After an approve: one HOT register row per APPROVE_RUN table with the
    run's rows there (0 when the table has none — the run still counts in
    the group's list). Best effort: never fails the approve."""
    try:
        from app.database.session import get_data_engine
        with get_data_engine().connect() as conn:
            ensure_tables(conn)
            found: Dict[str, Dict[str, Any]] = {}
            for p in policies(conn, "SPLIT"):
                if p.get("TABLE_GROUP") != APPROVE_GROUP or not exists(conn, p["TABLE_NAME"]):
                    continue
                t, key, dcol = p["TABLE_NAME"], p["KEY_COL"], p["DATE_COL"]
                by = ("MAX([APPROVED_BY])" if "APPROVED_BY" in {c.upper() for c in column_names(conn, t)}
                      else "NULL")
                r = conn.execute(text(f"SELECT MAX([{dcol}]), {by}, COUNT_BIG(*) FROM {q(t)} "
                                      f"WHERE [{key}] = :s"), {"s": session_id}).fetchone()
                found[t] = {"key": session_id, "approved_at": r[0], "approved_by": r[1], "rows": int(r[2] or 0)}
            if not found:
                return
            at = max((f["approved_at"] for f in found.values() if f["approved_at"]), default=None)
            who = next((f["approved_by"] for f in found.values() if f["approved_by"]), None)
            if at is None:
                at = conn.execute(text("SELECT SYSDATETIME()")).scalar()
            for t, f in found.items():
                upsert_sessions(conn, t, [{**f, "approved_at": f["approved_at"] or at,
                                           "approved_by": f["approved_by"] or who}], "HOT")
            conn.commit()
    except Exception as e:
        logger.warning(f"[hist-policy] register of approved run {session_id} skipped: {e}")


def mark_reverted(conn, session_id: str) -> None:
    """Inside the revert's transaction: the run's HOT register rows → REVERTED.
    Guarded so a missing register never breaks a revert."""
    conn.execute(text(f"""
        IF OBJECT_ID('{oid(REGISTER)}', 'U') IS NOT NULL AND OBJECT_ID('{oid(POLICY)}', 'U') IS NOT NULL
            UPDATE {q(REGISTER)} SET LOCATION = 'REVERTED', MOVED_AT = SYSDATETIME(), UPDATED_AT = SYSDATETIME()
            WHERE SESSION_KEY = :s AND LOCATION = 'HOT'
              AND TABLE_NAME IN (SELECT TABLE_NAME FROM {q(POLICY)} WHERE TABLE_GROUP = '{APPROVE_GROUP}')
    """), {"s": session_id})


# ── run log ─────────────────────────────────────────────────────────────────
def log_start(conn, run_id: str, run_type: str, table: str, user: Optional[str]) -> int:
    conn.execute(text(f"INSERT INTO {q(RUN_LOG)} (RUN_ID, RUN_TYPE, STARTED_BY, TABLE_NAME, STATUS) "
                      f"VALUES (:r, :ty, :u, :t, 'RUNNING')"),
                 {"r": run_id, "ty": run_type, "u": user, "t": table})
    lid = conn.execute(text(f"SELECT MAX(LOG_ID) FROM {q(RUN_LOG)} WHERE RUN_ID = :r AND TABLE_NAME = :t"),
                       {"r": run_id, "t": table}).scalar()
    conn.commit()
    return int(lid)


def log_end(conn, log_id: int, status: str, info: Dict[str, Any], message: Optional[str] = None) -> None:
    conn.execute(text(f"""
        UPDATE {q(RUN_LOG)} SET ENDED_AT = SYSDATETIME(), STATUS = :st,
               SESSIONS_MOVED = :sm, ROWS_MOVED = :rm, SESSIONS_PURGED = :sp, ROWS_PURGED = :rp,
               HOT_GB_AFTER = :hg, ARCHIVE_GB_AFTER = :ag, MESSAGE = :m
        WHERE LOG_ID = :id
    """), {"id": log_id, "st": status, "sm": int(info.get("sessions_moved") or 0),
           "rm": int(info.get("moved_rows") or 0), "sp": int(info.get("sessions_purged") or 0),
           "rp": int(info.get("purged_rows") or 0), "hg": info.get("hot_gb"), "ag": info.get("archive_gb"),
           "m": (message or "")[:2000] or None})
    conn.commit()


def run_log(conn, table: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    ensure_tables(conn)
    where = "WHERE TABLE_NAME = :t" if table else ""
    return [dict(r._mapping) for r in conn.execute(text(
        f"SELECT TOP ({int(limit)}) * FROM {q(RUN_LOG)} {where} ORDER BY LOG_ID DESC"),
        {"t": table} if table else {}).fetchall()]


# ── sizes ───────────────────────────────────────────────────────────────────
def table_size(conn, table: str) -> Dict[str, Any]:
    """Rows and reserved GB from metadata (no scan). None when missing."""
    if table.startswith("#") or not exists(conn, table):
        return {"rows": None, "gb": None, "kind": None}
    try:
        r = conn.execute(text("""
            SELECT SUM(CASE WHEN ps.index_id IN (0, 1) THEN ps.row_count ELSE 0 END),
                   SUM(ps.reserved_page_count) * 8.0 / 1024 / 1024
            FROM sys.dm_db_partition_stats ps WHERE ps.object_id = OBJECT_ID(:t)
        """), {"t": oid(table)}).fetchone()
        rows, gb = (int(r[0] or 0), round(float(r[1] or 0), 2))
    except Exception:            # no VIEW DATABASE STATE: rows only
        rows = conn.execute(text("SELECT SUM(rows) FROM sys.partitions WHERE object_id = OBJECT_ID(:t) "
                                 "AND index_id IN (0, 1)"), {"t": oid(table)}).scalar()
        rows, gb = int(rows or 0), None
    kind = conn.execute(text("""
        SELECT TOP 1 CASE WHEN type = 0 THEN 'HEAP' WHEN type = 5 THEN 'COLUMNSTORE' ELSE 'ROWSTORE' END
        FROM sys.indexes WHERE object_id = OBJECT_ID(:t) AND index_id IN (0, 1)
    """), {"t": oid(table)}).scalar()
    return {"rows": rows, "gb": gb, "kind": kind}


def cutoff_day(days: int, today: Optional[date] = None) -> date:
    """Rows/runs dated before this day are older than `days` days."""
    return (today or date.today()) - timedelta(days=int(days))


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def elapsed(t0: float) -> float:
    return round(time.time() - t0, 1)
