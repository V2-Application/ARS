"""
Approvals — the settings tables (data DB, created on first use) and their editing.

  ARS_APPROVAL_SET         a set: CODE (A, B …), NAME, NOTE, ACTIVE
  ARS_APPROVAL_SET_LEVEL   its levels 1 … top: LEVEL, NAME
  ARS_APPROVAL_SET_MEMBER  who sits in which level, by MOBILE (one level per person in a set)
  ARS_APPROVAL_FLOW        module mapping rows: MODULE, SORT, SCOPE ('*' = every), WHEN_RULE,
                           THRESHOLD, SET_ID, ENGINE, FROM_LEVEL, ACTIVE
  ARS_APPROVAL_CHANGE      every edit of a set or a module's rows (who, when, before → after)

A module's rows are saved together (save_flows) so the order and the closing 'Any change'
row are checked as a whole. A set used by a row cannot be deleted or deactivated, nor lose a
level a row starts at. ready() creates the tables and, once per module, turns the module's
own older approval levels into sets + rows (migrate.py) so nothing changes for its users.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services.approvals import engines
from app.services.approvals.people import mobile_key

SET = "ARS_APPROVAL_SET"
LEVEL = "ARS_APPROVAL_SET_LEVEL"
MEMBER = "ARS_APPROVAL_SET_MEMBER"
FLOW = "ARS_APPROVAL_FLOW"
CHANGE = "ARS_APPROVAL_CHANGE"
TABLES = (SET, LEVEL, MEMBER, FLOW, CHANGE)
MAX_LEVELS = 9
ANY_CHANGE = ("*", "ALWAYS")
_READY: set = set()                  # modules whose tables + migration are done in this process


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = :t"), {"t": name}).first())


def _at(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d %H:%M") if v is not None else None


def ensure_tables(conn) -> None:
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{SET}', 'U') IS NULL
            CREATE TABLE dbo.{SET} (
                SET_ID      INT IDENTITY(1,1) CONSTRAINT PK_{SET} PRIMARY KEY,
                CODE        NVARCHAR(10)   NOT NULL,
                NAME        NVARCHAR(100)  NOT NULL,
                NOTE        NVARCHAR(400)  NULL,
                ACTIVE      BIT            NOT NULL CONSTRAINT DF_{SET}_ACTIVE DEFAULT 1,
                CREATED_BY  NVARCHAR(100)  NULL,
                CREATED_AT  DATETIME2      NOT NULL,
                UPDATED_BY  NVARCHAR(100)  NULL,
                UPDATED_AT  DATETIME2      NOT NULL)
        IF OBJECT_ID('dbo.{LEVEL}', 'U') IS NULL
            CREATE TABLE dbo.{LEVEL} (
                SET_ID  INT            NOT NULL,
                LEVEL   INT            NOT NULL,
                NAME    NVARCHAR(100)  NOT NULL,
                CONSTRAINT PK_{LEVEL} PRIMARY KEY (SET_ID, LEVEL))
        IF OBJECT_ID('dbo.{MEMBER}', 'U') IS NULL
            CREATE TABLE dbo.{MEMBER} (
                SET_ID  INT           NOT NULL,
                LEVEL   INT           NOT NULL,
                MOBILE  NVARCHAR(20)  NOT NULL,
                CONSTRAINT PK_{MEMBER} PRIMARY KEY (SET_ID, MOBILE))
        IF OBJECT_ID('dbo.{FLOW}', 'U') IS NULL
            CREATE TABLE dbo.{FLOW} (
                FLOW_ID     INT IDENTITY(1,1) CONSTRAINT PK_{FLOW} PRIMARY KEY,
                MODULE      NVARCHAR(40)   NOT NULL,
                SORT        INT            NOT NULL,
                SCOPE       NVARCHAR(64)   NOT NULL CONSTRAINT DF_{FLOW}_SCOPE DEFAULT '*',
                WHEN_RULE   NVARCHAR(24)   NOT NULL CONSTRAINT DF_{FLOW}_WHEN DEFAULT 'ALWAYS',
                THRESHOLD   FLOAT          NULL,
                SET_ID      INT            NULL,
                ENGINE      NVARCHAR(20)   NOT NULL,
                FROM_LEVEL  INT            NOT NULL CONSTRAINT DF_{FLOW}_FROM DEFAULT 1,
                ACTIVE      BIT            NOT NULL CONSTRAINT DF_{FLOW}_ACTIVE DEFAULT 1,
                UPDATED_BY  NVARCHAR(100)  NULL,
                UPDATED_AT  DATETIME2      NOT NULL)
        IF OBJECT_ID('dbo.{CHANGE}', 'U') IS NULL
            CREATE TABLE dbo.{CHANGE} (
                ID           BIGINT IDENTITY(1,1) CONSTRAINT PK_{CHANGE} PRIMARY KEY,
                WHAT         NVARCHAR(16)   NOT NULL,   -- SET / FLOW / MIGRATE
                REF          NVARCHAR(64)   NULL,       -- set code / module
                ACTION       NVARCHAR(16)   NOT NULL,   -- ADD / EDIT / DELETE / SAVE
                BY_USER      NVARCHAR(100)  NOT NULL,
                BY_NAME      NVARCHAR(200)  NULL,
                AT           DATETIME2      NOT NULL,
                NOTE         NVARCHAR(1000) NULL,
                BEFORE_JSON  NVARCHAR(MAX)  NULL,
                AFTER_JSON   NVARCHAR(MAX)  NULL)
    """))


def ready(conn, connector=None) -> None:
    """The tables, and — once per module — its older approval levels turned into sets + rows.
    Call inside a transaction (the migration takes an application lock)."""
    key = getattr(connector, "KEY", None)
    if key in _READY or (key is None and "*" in _READY):
        return
    ensure_tables(conn)
    if connector is not None:
        from app.services.approvals import migrate
        migrate.once(conn, connector)
    _READY.add(key or "*")


# ── reads ────────────────────────────────────────────────────────────────────
def load_sets(conn, ids: Optional[Iterable[int]] = None, active_only: bool = False) -> List[Dict[str, Any]]:
    """[{SET_ID, CODE, NAME, NOTE, ACTIVE, UPDATED_BY, UPDATED_AT, LEVELS: [{LEVEL, NAME, MOBILES}]}] by CODE."""
    if not _exists(conn, SET):
        return []
    ids = None if ids is None else {int(i) for i in ids if i is not None}
    if ids is not None and not ids:
        return []
    where = []
    if active_only:
        where.append("ACTIVE = 1")
    if ids is not None:
        where.append(f"SET_ID IN ({', '.join(str(i) for i in sorted(ids))})")
    rows = conn.execute(text(f"SELECT SET_ID, CODE, NAME, NOTE, ACTIVE, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT "
                             f"FROM [{SET}] {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY CODE, SET_ID")).mappings().all()
    if not rows:
        return []
    keep = ", ".join(str(r["SET_ID"]) for r in rows)
    levels: Dict[int, List[Dict[str, Any]]] = {}
    for s, lv, nm in conn.execute(text(f"SELECT SET_ID, LEVEL, NAME FROM [{LEVEL}] WHERE SET_ID IN ({keep}) ORDER BY SET_ID, LEVEL")).fetchall():
        levels.setdefault(int(s), []).append({"LEVEL": int(lv), "NAME": nm, "MOBILES": []})
    for s, lv, m in conn.execute(text(f"SELECT SET_ID, LEVEL, MOBILE FROM [{MEMBER}] WHERE SET_ID IN ({keep}) ORDER BY SET_ID, LEVEL, MOBILE")).fetchall():
        for x in levels.get(int(s), []):
            if x["LEVEL"] == int(lv):
                x["MOBILES"].append(m)
    return [{**{k: r[k] for k in ("SET_ID", "CODE", "NAME", "NOTE", "CREATED_BY", "UPDATED_BY")}, "ACTIVE": bool(r["ACTIVE"]),
             "CREATED_AT": _at(r["CREATED_AT"]), "UPDATED_AT": _at(r["UPDATED_AT"]), "LEVELS": levels.get(int(r["SET_ID"]), [])}
            for r in rows]


def get_set(conn, set_id) -> Optional[Dict[str, Any]]:
    if set_id is None:
        return None
    found = load_sets(conn, [int(set_id)])
    return found[0] if found else None


def load_flows(conn, module: Optional[str] = None, active_only: bool = False) -> List[Dict[str, Any]]:
    """Mapping rows in order: [{FLOW_ID, MODULE, SORT, SCOPE, WHEN_RULE, THRESHOLD, SET_ID, ENGINE, FROM_LEVEL, ACTIVE, …}]."""
    if not _exists(conn, FLOW):
        return []
    where, p = [], {}
    if module:
        where.append("MODULE = :m")
        p["m"] = module
    if active_only:
        where.append("ACTIVE = 1")
    rows = conn.execute(text(f"SELECT * FROM [{FLOW}] {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY MODULE, SORT, FLOW_ID"),
                        p).mappings().all()
    return [{**dict(r), "ACTIVE": bool(r["ACTIVE"]), "UPDATED_AT": _at(r["UPDATED_AT"]),
             "THRESHOLD": float(r["THRESHOLD"]) if r["THRESHOLD"] is not None else None} for r in rows]


def usage(conn) -> Dict[int, List[Dict[str, Any]]]:
    """{SET_ID: [{MODULE, SORT, ACTIVE}]} — which rows use each set."""
    out: Dict[int, List[Dict[str, Any]]] = {}
    for r in load_flows(conn):
        if r["SET_ID"] is not None:
            out.setdefault(int(r["SET_ID"]), []).append({"MODULE": r["MODULE"], "SORT": r["SORT"], "ACTIVE": r["ACTIVE"],
                                                         "FROM_LEVEL": r["FROM_LEVEL"]})
    return out


def changes(conn, limit: int = 500) -> List[Dict[str, Any]]:
    if not _exists(conn, CHANGE):
        return []
    rows = conn.execute(text(f"SELECT TOP (:n) * FROM [{CHANGE}] ORDER BY AT DESC, ID DESC"), {"n": int(limit)}).mappings().all()
    return [{**dict(r), "AT": _at(r["AT"])} for r in rows]


def log_change(conn, what: str, ref: Optional[str], action: str, user: str, name: Optional[str],
               note: Optional[str] = None, before: Any = None, after: Any = None) -> None:
    conn.execute(text(f"""INSERT INTO [{CHANGE}] (WHAT, REF, ACTION, BY_USER, BY_NAME, AT, NOTE, BEFORE_JSON, AFTER_JSON)
        VALUES (:w, :r, :a, :u, :n, :at, :note, :b, :af)"""),
                 {"w": what, "r": (ref or "")[:64] or None, "a": action, "u": user, "n": name, "at": now_ist(),
                  "note": (note or "")[:1000] or None,
                  "b": json.dumps(before, default=str) if before is not None else None,
                  "af": json.dumps(after, default=str) if after is not None else None})


# ── sets ─────────────────────────────────────────────────────────────────────
def _row_text(module_name: str, r: Dict[str, Any]) -> str:
    return f"{module_name} row {r['SORT']}"


def _clean_levels(levels) -> List[Dict[str, Any]]:
    out = []
    for i, lv in enumerate(levels or [], start=1):
        name = str((lv or {}).get("NAME") or "").strip()
        mobiles = (lv or {}).get("MOBILES") or []
        mobiles = mobiles if isinstance(mobiles, (list, tuple)) else str(mobiles).split(",")
        out.append({"LEVEL": i, "NAME": name[:100],
                    "MOBILES": list(dict.fromkeys(mobile_key(m) for m in mobiles if mobile_key(m)))})
    return out


def write_set(conn, data: Dict[str, Any], user: str, name: Optional[str] = None, note: Optional[str] = None,
              check: bool = True, people=None, module_names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Add (no SET_ID) or change a set in the caller's transaction; returns it with WARNINGS.
    check=False (the migration) skips the who-is-named checks but keeps the structure ones."""
    module_names = module_names or {}
    code = str(data.get("CODE") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,10}", code):
        raise ValueError("A set's code is 1–10 letters or digits (A, B, C …).")
    title = str(data.get("NAME") or "").strip()
    if not title:
        raise ValueError("Give the set a name (e.g. Category planning).")
    levels = _clean_levels(data.get("LEVELS"))
    if not levels:
        raise ValueError("A set needs at least one level.")
    if len(levels) > MAX_LEVELS:
        raise ValueError(f"A set has at most {MAX_LEVELS} levels.")
    active = bool(data.get("ACTIVE", True))
    for lv in levels:
        if not lv["NAME"]:
            raise ValueError(f"Give level {lv['LEVEL']} a name (e.g. Category planner).")
        if check and active and not lv["MOBILES"]:
            raise ValueError(f"Level {lv['LEVEL']} ({lv['NAME']}) names nobody — add at least one employee.")
    seen: Dict[str, int] = {}
    for lv in levels:
        for m in lv["MOBILES"]:
            if m in seen:
                raise ValueError(f"Mobile {m} is in level {seen[m]} and level {lv['LEVEL']} — a person sits in one level of a set.")
            seen[m] = lv["LEVEL"]
    warnings: List[str] = []
    if check and seen:
        found = (people or (lambda ms: {}))(list(seen))
        unknown = [m for m in seen if m not in found]
        if unknown:
            raise ValueError(f"No ARS user has the mobile number {', '.join(unknown[:5])}.")
        warnings += [f"{found[m]['NAME'] or found[m]['USERNAME']} ({m}) is not active — skipped until activated"
                     for m in seen if not found[m].get("ACTIVE", True)]
    set_id = int(data["SET_ID"]) if data.get("SET_ID") else None
    clash = conn.execute(text(f"SELECT SET_ID FROM [{SET}] WHERE CODE = :c" + (" AND SET_ID <> :i" if set_id else "")),
                         {"c": code, "i": set_id}).first()
    if clash:
        raise ValueError(f"Set {code} exists already — pick another code.")
    before = get_set(conn, set_id) if set_id else None
    if set_id and not before:
        raise ValueError(f"Set {set_id} not found.")
    used = [u for u in usage(conn).get(set_id or -1, [])]
    if before and not active and any(u["ACTIVE"] for u in used):
        rows = ", ".join(f"{module_names.get(u['MODULE'], u['MODULE'])} row {u['SORT']}" for u in used if u["ACTIVE"])
        raise ValueError(f"Set {code} is used by {rows} — change those rows before deactivating it.")
    too_high = [u for u in used if int(u["FROM_LEVEL"] or 1) > len(levels)]
    if too_high:
        u = too_high[0]
        raise ValueError(f"{module_names.get(u['MODULE'], u['MODULE'])} row {u['SORT']} starts at level {u['FROM_LEVEL']} "
                         f"and set {code} would have {len(levels)} level(s) — change the row first.")
    at = now_ist()
    p = {"c": code, "n": title[:100], "note": (str(data.get("NOTE") or "").strip()[:400] or None), "a": 1 if active else 0,
         "u": user, "at": at}
    if set_id:
        conn.execute(text(f"UPDATE [{SET}] SET CODE = :c, NAME = :n, NOTE = :note, ACTIVE = :a, UPDATED_BY = :u, UPDATED_AT = :at "
                          f"WHERE SET_ID = :i"), {**p, "i": set_id})
        conn.execute(text(f"DELETE FROM [{MEMBER}] WHERE SET_ID = :i"), {"i": set_id})
        conn.execute(text(f"DELETE FROM [{LEVEL}] WHERE SET_ID = :i"), {"i": set_id})
    else:
        set_id = int(conn.execute(text(f"""INSERT INTO [{SET}] (CODE, NAME, NOTE, ACTIVE, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT)
            OUTPUT INSERTED.SET_ID VALUES (:c, :n, :note, :a, :u, :at, :u, :at)"""), p).scalar())
    for lv in levels:
        conn.execute(text(f"INSERT INTO [{LEVEL}] (SET_ID, LEVEL, NAME) VALUES (:i, :l, :n)"),
                     {"i": set_id, "l": lv["LEVEL"], "n": lv["NAME"]})
        for m in lv["MOBILES"]:
            conn.execute(text(f"INSERT INTO [{MEMBER}] (SET_ID, LEVEL, MOBILE) VALUES (:i, :l, :m)"),
                         {"i": set_id, "l": lv["LEVEL"], "m": m})
    after = get_set(conn, set_id)
    log_change(conn, "SET", code, "EDIT" if before else "ADD", user, name, note, before, after)
    return {**after, "WARNINGS": warnings}


def delete_set(conn, set_id: int, user: str, name: Optional[str] = None,
               module_names: Optional[Dict[str, str]] = None) -> None:
    s = get_set(conn, set_id)
    if not s:
        raise ValueError(f"Set {set_id} not found.")
    used = usage(conn).get(int(set_id), [])
    if used:
        rows = ", ".join(f"{(module_names or {}).get(u['MODULE'], u['MODULE'])} row {u['SORT']}" for u in used)
        raise ValueError(f"Set {s['CODE']} is used by {rows} — change those rows first (or deactivate the set).")
    for t in (MEMBER, LEVEL, SET):
        conn.execute(text(f"DELETE FROM [{t}] WHERE SET_ID = :i"), {"i": int(set_id)})
    log_change(conn, "SET", s["CODE"], "DELETE", user, name, None, s, None)


# ── module mapping ───────────────────────────────────────────────────────────
def check_flows(conn, connector, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows cleaned and checked (raises ValueError with the first problem)."""
    sets = {s["SET_ID"]: s for s in load_sets(conn)}
    conds = {c["KEY"]: c for c in connector.conditions()}
    scopes = connector.scopes(conn)
    out = []
    for i, r in enumerate(rows or [], start=1):
        eng = str(r.get("ENGINE") or "").upper()
        if eng not in engines.ENGINES:
            raise ValueError(f"Row {i}: pick an engine ({', '.join(e.NAME for e in engines.ORDER)}).")
        when = str(r.get("WHEN_RULE") or "ALWAYS").upper()
        if when not in conds:
            raise ValueError(f"Row {i}: '{when}' is not a condition {connector.NAME} offers.")
        th = r.get("THRESHOLD")
        if conds[when].get("THRESHOLD"):
            if th in (None, "") or float(th) < 0:
                raise ValueError(f"Row {i}: give the {conds[when]['THRESHOLD']} for '{conds[when]['LABEL']}'.")
            th = float(th)
        else:
            th = None
        scope = str(r.get("SCOPE") or "*").strip().upper() or "*"
        if scope != "*" and scopes is not None and scope not in {str(s).upper() for s in scopes}:
            raise ValueError(f"Row {i}: {connector.SCOPE_LABEL} '{scope}' is not one {connector.NAME} has.")
        set_id, frm = r.get("SET_ID"), int(r.get("FROM_LEVEL") or 1)
        if eng == engines.NO_APPROVAL:
            set_id, frm = None, 1
        else:
            s = sets.get(int(set_id)) if set_id not in (None, "") else None
            if not s:
                raise ValueError(f"Row {i}: pick the approval set.")
            if not s["ACTIVE"]:
                raise ValueError(f"Row {i}: set {s['CODE']} is inactive.")
            if not 1 <= frm <= len(s["LEVELS"]):
                raise ValueError(f"Row {i}: set {s['CODE']} has levels 1–{len(s['LEVELS'])}; 'from level' {frm} is outside.")
            set_id = int(set_id)
        out.append({"SORT": i, "SCOPE": scope[:64], "WHEN_RULE": when, "THRESHOLD": th, "SET_ID": set_id, "ENGINE": eng,
                    "FROM_LEVEL": frm, "ACTIVE": bool(r.get("ACTIVE", True))})
    live = [r for r in out if r["ACTIVE"]]
    if live and (live[-1]["SCOPE"], live[-1]["WHEN_RULE"]) != ANY_CHANGE:
        raise ValueError(f"The last active row of {connector.NAME} must be '{connector.SCOPE_ANY}' + 'Any change' — "
                         f"so every change finds a row.")
    return out


def write_flows(conn, connector, rows: List[Dict[str, Any]], user: str, name: Optional[str] = None,
                note: Optional[str] = None, check: bool = True) -> List[Dict[str, Any]]:
    """Replace a module's rows (in the caller's transaction)."""
    clean = check_flows(conn, connector, rows) if check else rows
    before = load_flows(conn, connector.KEY)
    conn.execute(text(f"DELETE FROM [{FLOW}] WHERE MODULE = :m"), {"m": connector.KEY})
    at = now_ist()
    for r in clean:
        conn.execute(text(f"""INSERT INTO [{FLOW}] (MODULE, SORT, SCOPE, WHEN_RULE, THRESHOLD, SET_ID, ENGINE, FROM_LEVEL, ACTIVE,
            UPDATED_BY, UPDATED_AT) VALUES (:m, :s, :sc, :w, :th, :set, :e, :f, :a, :u, :at)"""),
                     {"m": connector.KEY, "s": r["SORT"], "sc": r["SCOPE"], "w": r["WHEN_RULE"], "th": r["THRESHOLD"],
                      "set": r["SET_ID"], "e": r["ENGINE"], "f": r["FROM_LEVEL"], "a": 1 if r["ACTIVE"] else 0,
                      "u": user, "at": at})
    after = load_flows(conn, connector.KEY)
    strip = lambda rs: [{k: x[k] for k in ("SORT", "SCOPE", "WHEN_RULE", "THRESHOLD", "SET_ID", "ENGINE", "FROM_LEVEL", "ACTIVE")} for x in rs]  # noqa: E731
    log_change(conn, "FLOW", connector.KEY, "SAVE", user, name, note, strip(before), strip(after))
    return after
