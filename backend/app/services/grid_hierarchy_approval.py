"""
Reports › Grid Hierarchy — every change goes through approval, with the approver mechanism agreed on
CONT% Plan (docs/obsidian/Approver Mechanism.md): the same rules, so approvals behave alike everywhere.

A REQUEST is one save of the page (Save dialog, "Set a column…") or one checked upload: its cells
(MAJ_CAT × column → new value, each with its From date and a To date or Continue) and the remarks.

    submit ─► PARKED ──each approval writes its MAJ_CATs──► … ──the last one──► APPLIED
                 │ return (comment) ─► RETURNED ─maker resends (reply)─► PARKED (same REQ, next ROUND)
                 │ reject (comment) ─► REJECTED (final)
                 └ maker withdraws (waiting or returned) ─► WITHDRAWN

WHO APPROVES comes from Settings › Approvals (the approval engine, services/approvals; this module's
connector is approvals/connectors/grid_hier.py): the first active Grid Hierarchy row whose column (one the
request changes, or every column) and condition (Any change / a change with no end date (Continue) / more
MAJ_CATs than N) hold picks an approval set (levels 1 … top, employees by mobile) and an engine:
  · Any one above (the approver mechanism): ONE approval from anyone at a level above the maker's own;
    Step by step: each level in turn; All approve: every level, any order; No approval: written at submit;
  · each approver approves the MAJ_CATs in their data scope (their part), and a MAJ_CAT is WRITTEN as soon
    as the engine needs nothing more for it (user, 2026-11-11: "if Ajay approves, write M_JEANS, don't wait
    till the last") — at the last step of Step by step, once every level holds it in All approve; the request
    is APPLIED when every MAJ_CAT is written (L_JEANS by one planner, M_JEANS by another);
  · eligible = named in the entry the request waits on (a snapshot at submit, tagged with set / engine /
    row — a settings change later does not move a parked request; an admin may re-route it), active, the
    Approve right, a data scope (RLS) holding a MAJ_CAT of it, not the maker; checked again at every
    decision, in the app and from the mail;
  · return / reject by any one eligible approver sends back the whole request (comment required);
  · the maker at the TOP level of the set (who can approve all of it), ADMIN / SUPER_ADMIN and a No approval
    row have the change written at submit (log NO_APPROVAL; the top-level approver's change is told to every
    admin by mail and bell). ADMIN / SUPER_ADMIN approve any request, every MAJ_CAT, at once.
No Grid Hierarchy row set up (or none matching) = submit refused, with what to do.

Each approval writes its part by grid_hierarchy_report.save_changes in the same transaction (MERGE_ follow,
history with REF REQ-n and APPROVED_BY = that approver, dated changes as usual; the lines get WRITTEN_AT /
WRITTEN_BY / CHANGE_ID): every cell of the part is compared with the value the maker saw — changed since =
out of date, nothing written (return it); a From date that passed while it waited starts the change that
day; a To date that passed makes it out of date. A written part stays written whatever happens to the rest
(return / reject / withdraw / resend only touch the lines not written yet). A cell can be in one open
request at a time (until it is written). A RETURNED request stays with its maker: resent as it is (with a reply;
a From date passed meanwhile becomes today; "take today's values" when cells changed in the table since) or
corrected on the matrix — the same REQ number, ROUND + 1, checked as a new submit, the approvers worked out
again, earlier approvals not counted and old mail links dead. Every step is logged (ARS_GRID_HIER_APPROVAL) and mailed
(grid_hierarchy_approval_mail, after the commit).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services import grid_hierarchy_report as ghr

PAGE = "PAGE_GRID_HIERARCHY_REPORT"
APPROVE_CODE = f"{PAGE}.APPROVE"
REQ = "ARS_GRID_HIER_REQUEST"
LINE = "ARS_GRID_HIER_REQUEST_LINE"
LOG = "ARS_GRID_HIER_APPROVAL"
NOTIFY = "ARS_GRID_HIER_NOTIFY"
MODULE = "GRID_HIER"                         # its key in Settings › Approvals
ADMIN_ROLES = {"SUPER_ADMIN", "ADMIN"}      # every action, every MAJ_CAT; their own changes need no approval
STATUS_TEXT = {"PARKED": "Waiting for approval", "APPLIED": "Approved and written", "RETURNED": "Returned to the maker — to resend or withdraw",
               "REJECTED": "Rejected", "WITHDRAWN": "Withdrawn"}
SRC_UPLOAD = ghr.SRC_UPLOAD


class OutOfDate(ValueError):
    """The request cannot be written as it is: cells changed since, or its To date passed."""

    def __init__(self, msg: str, cells: List[Dict[str, Any]]):
        super().__init__(msg)
        self.cells = cells


def ensure_tables(conn) -> None:
    """The approval tables, created on the first write."""
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{REQ}', 'U') IS NULL
            CREATE TABLE dbo.{REQ} (
                REQ_ID          INT IDENTITY(1,1) CONSTRAINT PK_{REQ} PRIMARY KEY,
                STATUS          NVARCHAR(16)   NOT NULL,   -- PARKED APPLIED RETURNED REJECTED WITHDRAWN
                REMARKS         NVARCHAR(1000) NULL,
                SOURCE          NVARCHAR(16)   NOT NULL,   -- REPORT | UPLOAD
                FILE_NAME       NVARCHAR(260)  NULL,
                CELLS           INT            NOT NULL,
                MAJ_CATS        INT            NOT NULL,
                COLUMNS         NVARCHAR(1000) NULL,       -- the columns it changes, comma separated
                HAS_CONTINUE    BIT            NOT NULL,   -- a cell with no end date
                VALID_FROM      DATE           NULL,       -- when every cell has the same dates
                VALID_TO        DATE           NULL,
                LEVELS          NVARCHAR(MAX)  NULL,       -- JSON at submit: the engine's entries (set, engine, row, approvers + parts)
                LEVEL_DONE      INT            NOT NULL CONSTRAINT DF_{REQ}_LDONE DEFAULT 0,   -- entries approved (Step by step)
                DIRECT          NVARCHAR(200)  NULL,       -- written without approval: made by an admin / the top-level approver
                CREATED_BY      NVARCHAR(100)  NOT NULL,
                CREATED_NAME    NVARCHAR(200)  NULL,
                CREATED_MOBILE  NVARCHAR(20)   NULL,
                CREATED_AT      DATETIME2(0)   NOT NULL,
                SUBMITTED_AT    DATETIME2(3)   NOT NULL,
                UPDATED_AT      DATETIME2(0)   NOT NULL,
                DECIDED_AT      DATETIME2(0)   NULL,
                DECIDED_BY      NVARCHAR(300)  NULL,       -- Name (mobile) of the approval / return / reject that closed it
                APPLIED_AT      DATETIME2(0)   NULL,
                CHANGE_ID       NVARCHAR(40)   NULL,       -- the save in ARS_GRID_HIERARCHY_HISTORY
                ROUND           INT            NOT NULL CONSTRAINT DF_{REQ}_ROUND DEFAULT 1)   -- +1 each resend
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{REQ}') AND name = 'ROUND')
            ALTER TABLE dbo.{REQ} ADD ROUND INT NOT NULL CONSTRAINT DF_{REQ}_ROUND DEFAULT 1
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{REQ}') AND name = 'LEVEL_DONE')
            ALTER TABLE dbo.{REQ} ADD LEVEL_DONE INT NOT NULL CONSTRAINT DF_{REQ}_LDONE DEFAULT 0
        IF OBJECT_ID('dbo.{LINE}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{LINE} (
                ID          BIGINT IDENTITY(1,1) CONSTRAINT PK_{LINE} PRIMARY KEY,
                REQ_ID      INT            NOT NULL,
                ROW_NO      INT            NULL,       -- upload file row
                MAJ_CAT     NVARCHAR(100)  NOT NULL,
                COLUMN_NAME NVARCHAR(128)  NOT NULL,
                OLD_VALUE   NVARCHAR(200)  NULL,       -- the value the maker saw (NULL = blank / no row)
                NEW_VALUE   NVARCHAR(200)  NOT NULL,
                VALID_FROM  DATE           NOT NULL,
                VALID_TO    DATE           NULL,
                NO_END      BIT            NOT NULL,
                REMARKS     NVARCHAR(1000) NULL)       -- an upload row's own
            CREATE INDEX IX_{LINE}_REQ ON dbo.{LINE} (REQ_ID)
            CREATE INDEX IX_{LINE}_CELL ON dbo.{LINE} (MAJ_CAT, COLUMN_NAME)
        END
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{LINE}') AND name = 'WRITTEN_AT')
            ALTER TABLE dbo.{LINE} ADD WRITTEN_AT DATETIME2(0) NULL,   -- its part was approved and written
                                       WRITTEN_BY NVARCHAR(300) NULL,  -- the approver, Name (mobile)
                                       CHANGE_ID NVARCHAR(40) NULL     -- the save in ARS_GRID_HIERARCHY_HISTORY
        IF OBJECT_ID('dbo.{LOG}', 'U') IS NULL
            CREATE TABLE dbo.{LOG} (
                ID        BIGINT IDENTITY(1,1) CONSTRAINT PK_{LOG} PRIMARY KEY,
                REQ_ID    INT            NOT NULL,
                LEVEL     INT            NULL,
                ACTION    NVARCHAR(16)   NOT NULL,  -- SUBMIT RESUBMIT NO_APPROVAL APPROVE RETURN REJECT WITHDRAW APPLY
                BY_USER   NVARCHAR(100)  NOT NULL,
                BY_NAME   NVARCHAR(200)  NULL,
                BY_MOBILE NVARCHAR(20)   NULL,
                AT        DATETIME2(3)   NOT NULL,
                PART      NVARCHAR(MAX)  NULL,      -- APPROVE: JSON list of the MAJ_CATs approved
                COMMENT   NVARCHAR(1000) NULL)
        IF OBJECT_ID('dbo.{NOTIFY}', 'U') IS NULL
            CREATE TABLE dbo.{NOTIFY} (
                ID        BIGINT IDENTITY(1,1) CONSTRAINT PK_{NOTIFY} PRIMARY KEY,
                REQ_ID    INT            NULL,
                EVENT     NVARCHAR(24)   NOT NULL,
                SUBJECT   NVARCHAR(400)  NULL,
                TO_LIST   NVARCHAR(MAX)  NULL,
                CC_LIST   NVARCHAR(MAX)  NULL,
                STATUS    NVARCHAR(16)   NOT NULL,   -- SENT FAILED NOT_SENT
                ERROR     NVARCHAR(400)  NULL,
                AT        DATETIME2(0)   NOT NULL)
    """))


def _exists(conn, name: str) -> bool:
    return ghr._exists(conn, name)


def _at(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d %H:%M:%S") if v is not None else None


def _d(v) -> Optional[str]:
    return v.isoformat() if v is not None else None


# ── people (the approvers are employees, named by mobile) ────────────────────
Person = Dict[str, Any]


def mobile_key(m) -> str:
    from app.services.cont_plan_people import mobile_key as mk
    return mk(m)


def label(p: Optional[Person], mobile: str = "") -> str:
    from app.services.cont_plan_people import label as lb
    return lb(p, mobile)


def is_admin(roles: Iterable[str]) -> bool:
    return bool(ADMIN_ROLES & {str(r).upper() for r in roles or ()})


def _person(u, db, engine) -> Person:
    """A user as CONT% Plan's people (MOBILE, USERNAME, NAME, EMAIL, ACTIVE, ROLES, SCOPE) with this page's
    Approve right as CAN_APPROVE."""
    from app.services.cont_plan_people import _person as cp_person
    p = cp_person(u, db, engine)
    p["CAN_APPROVE"] = is_admin(p["ROLES"]) or APPROVE_CODE in u.permissions
    return p


def people(mobiles: Iterable[str] = (), usernames: Iterable[str] = (), roles: Iterable[str] = ()) -> Dict[str, Person]:
    """{mobile: person} of the users with these mobiles / user names / role codes. Tests replace this."""
    from app.database import session as dbs
    from app.models.rbac import User
    mobiles = {mobile_key(m) for m in mobiles if mobile_key(m)}
    usernames = {str(u).strip().lower() for u in usernames if str(u or "").strip()}
    roles = {str(r).strip().upper() for r in roles if str(r or "").strip()}
    if not (mobiles or usernames or roles):
        return {}
    out: Dict[str, Person] = {}
    db = dbs.SystemSessionLocal()
    try:
        for u in db.query(User).all():                  # a few hundred users at most
            if (mobile_key(u.mobile_no) in mobiles or (u.username or "").strip().lower() in usernames
                    or (roles and roles & {r.upper() for r in u.role_codes})):
                p = _person(u, db, dbs.data_engine)
                out[p["MOBILE"] or p["USERNAME"]] = p
    finally:
        db.close()
    return out


def person_of(user: str, mobile: str = "") -> Optional[Person]:
    key = mobile_key(mobile)
    found = people([key] if key else [], [] if key else [user])
    return found.get(key) if key else next((p for p in found.values()
                                            if p["USERNAME"].lower() == str(user or "").strip().lower()), None)


def allows(scope, mc: str) -> bool:
    """A MAJ_CAT in the person's data scope (rows here are MAJ_CATs: only the product side counts)."""
    if scope is None or getattr(scope, "unlimited", False):
        return True
    return scope.allows(majcat=mc)


def part(p: Optional[Person], mcs: Iterable[str]) -> List[str]:
    """The MAJ_CATs of a request in the person's data scope — what they approve."""
    return [m for m in mcs if p and (is_admin(p.get("ROLES") or []) or allows(p.get("SCOPE"), m))]


def part_text(mcs: Iterable[str]) -> str:
    """M_JEANS · 1 MAJ_CAT, or L_JEANS, M_JEANS, W_JEANS (+4) · 7 MAJ_CATs."""
    mcs = list(mcs)
    head = ", ".join(mcs[:3]) + (f" (+{len(mcs) - 3})" if len(mcs) > 3 else "")
    return f"{head} · {len(mcs)} MAJ_CAT{'s' if len(mcs) != 1 else ''}"


def why_not(p: Optional[Person], mcs: Iterable[str], maker: str = "", maker_mobile: str = "",
            whole: bool = False) -> Optional[str]:
    """None when the person can approve their part of a request on these MAJ_CATs (whole = all of them
    in their scope); else why not, in plain words."""
    if not p:
        return "not a user of ARS"
    who = label(p)
    if not p["ACTIVE"]:
        return f"{who} is not active"
    if (maker and p["USERNAME"].lower() == str(maker).strip().lower()) or \
            (maker_mobile and p["MOBILE"] and p["MOBILE"] == mobile_key(maker_mobile)):
        return f"{who} made the request"
    if not p["CAN_APPROVE"]:
        return f"{who} has no 'Approve / return / reject' right on Grid Hierarchy (Settings → Roles)"
    mcs = list(mcs)
    out = [m for m in mcs if m not in part(p, mcs)]
    if out and (whole or len(out) == len(mcs)):
        return f"{who}'s data scope leaves out {out[0]}" + (f" and {len(out) - 1} more MAJ_CAT(s)" if len(out) > 1 else "")
    return None


# ── who approves: Settings › Approvals (services/approvals) ─────────────────
def _connector():
    from app.services.approvals.registry import get
    return get(MODULE)


def columns(conn) -> List[str]:
    """The columns a change can be made in — what a Grid Hierarchy row of Settings › Approvals may name."""
    if not _exists(conn, ghr.TABLE):
        return []
    ctx = ghr._context(conn)
    return [c for c in ctx["cols"] if ghr._allowed(c, ctx["kinds"][c]) is not None]


def stats_of(changes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the row conditions look at: MAJ_CATs, columns, cells, a change with no end date."""
    mcs: Dict[str, str] = {}
    for c in changes:
        mcs.setdefault(str(c.get("maj_cat") or "").strip().upper(), str(c.get("maj_cat") or "").strip())
    return {"MAJ_CATS": len(mcs), "MCS": list(mcs.values()), "CELLS": len(changes),
            "COLUMNS": sorted({str(c.get("column") or "").strip().upper() for c in changes}),
            "CONTINUE": any(ghr._yes(c.get("no_end")) for c in changes)}


def facts_of(st: Dict[str, Any]) -> Dict[str, Any]:
    """A change as Settings › Approvals' rows judge it: the columns it changes (a row's scope), Continue, MAJ_CATs."""
    return {"SCOPES": st["COLUMNS"], "CONTINUE": bool(st["CONTINUE"]), "MAJ_CATS": int(st["MAJ_CATS"]),
            "CELLS": int(st["CELLS"])}


def _with_parts(entries: List[Dict[str, Any]], mcs: List[str]) -> List[Dict[str, Any]]:
    """Each approver of the entries with PART_TEXT and MCS (the MAJ_CATs of their part); steps numbered."""
    found = people({a["MOBILE"] for e in entries for a in e.get("APPROVERS") or []})
    for i, e in enumerate(entries):
        for a in e.get("APPROVERS") or []:
            a["PART_TEXT"] = a.get("PART")
            a["MCS"] = part(found.get(a["MOBILE"]), mcs)
            a["ENTRY"] = i
    return entries


def route(conn, changes: List[Dict[str, Any]], user: str, mobile: str = "", roles: Iterable[str] = ()) -> Dict[str, Any]:
    """Who approves these changes now — Settings › Approvals (approvals/flow.py): the first Grid Hierarchy
    row whose column and condition hold picks an approval set and an engine. {DIRECT: who, NOTE?,
    TOP_APPROVER} for a change written at once (an admin, the set's top-level approver, a No approval row),
    else {ENTRIES: what the request waits on, in order}. Both carry STATS and, for the Save dialog, RULE,
    SET_TEXT, ENGINE_NAME; a waiting one WAITING, WHY and APPROVERS (LABEL, LEVEL, PART_TEXT, MCS, WHOLE).
    Refused (ValueError, in plain words): nothing set up or matching, nobody who can approve, a MAJ_CAT no
    approver's data scope holds, a top-level approver who cannot approve all of it."""
    from app.services.approvals import engines, flow
    st = stats_of(changes)
    c = _connector()
    rt = flow.route(conn, c, facts_of(st), st["MCS"], user, mobile, roles)
    row, s = rt.pop("ROW", None), rt.pop("SET", None)
    out: Dict[str, Any] = {"DIRECT": None, **rt, "STATS": st}
    if row:
        out["RULE"] = flow.row_text(c, row)
        out["ENGINE_NAME"] = engines.ENGINES[row["ENGINE"]].NAME if row["ENGINE"] in engines.ENGINES else row["ENGINE"]
    if s:
        out["SET_TEXT"] = f"{s['CODE']} · {s['NAME']}"
    if rt.get("DIRECT"):
        out["TOP_APPROVER"] = str(rt["DIRECT"]).startswith("the top-level approver")
        return out
    entries = _with_parts(rt["ENTRIES"], st["MCS"])
    out["WAITING"] = " → then ".join(engines.waiting(e) for e in entries)
    out["WHY"] = entries[0].get("WHY") or []
    out["APPROVERS"] = [a for e in entries for a in e.get("APPROVERS") or []]
    return out


def _entries(r: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What the request waits on, in order (the engine's entries, saved at submit). A request parked before
    the engine (one set of named approvers) reads as one Any one above entry."""
    lv = json.loads(r.get("LEVELS") or "[]")
    if isinstance(lv, dict):
        aps = [{**a, "MCS": a["PART"] if isinstance(a.get("PART"), list) else [], "PART": a.get("PART_TEXT"), "ENTRY": 0}
               for a in lv.get("APPROVERS") or []]
        return [{"POOL": True, "LEVEL": lv.get("MIN"), "TO_LEVEL": lv.get("TOP"), "NAME": "the named approvers",
                 "WHY": lv.get("WHY") or [], "MOBILES": [a["MOBILE"] for a in aps], "APPROVERS": aps}] if aps else []
    return lv


def _entry(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The entry a waiting request waits at now."""
    es, done = _entries(r), int(r.get("LEVEL_DONE") or 0)
    return es[done] if r["STATUS"] == "PARKED" and done < len(es) else None


def _me(entry: Optional[Dict[str, Any]], user: str, mobile: str = "") -> Optional[Dict[str, Any]]:
    mk = mobile_key(mobile)
    return next((a for a in (entry or {}).get("APPROVERS") or []
                 if (mk and a["MOBILE"] == mk) or a["USERNAME"].lower() == str(user or "").strip().lower()), None)


def _persons(approvals: List[Dict[str, Any]]) -> List[Tuple[Person, Optional[int]]]:
    """[(person, level logged)] of these approvals — what the engines judge."""
    if not approvals:
        return []
    found = people([x["BY_MOBILE"] for x in approvals if x.get("BY_MOBILE")],
                   [x["BY_USER"] for x in approvals if not x.get("BY_MOBILE")])
    out = []
    for x in approvals:
        p = found.get(mobile_key(x["BY_MOBILE"])) if x.get("BY_MOBILE") else next(
            (q for q in found.values() if q["USERNAME"].lower() == str(x["BY_USER"]).lower()), None)
        if p:
            out.append((p, x.get("LEVEL")))
    return out


def _left(entry: Dict[str, Any], done: List[Tuple[Person, Optional[int]]], mcs: List[str]) -> Dict[str, list]:
    """What the entry still waits for after these approvals: {ITEMS: MAJ_CATs, LEVELS: levels (All approve)}."""
    from app.services.approvals import engines
    return engines.left(entry, done, engines.Ctx(_connector(), mcs))


def _todo(entry: Dict[str, Any], done: List[Tuple[Person, Optional[int]]], mcs: List[str], mine: List[str],
          level: Optional[int]) -> List[str]:
    """The MAJ_CATs of the person's part their approval still counts for at this entry."""
    if entry.get("ALL"):                                # every level: what their own level does not hold yet
        from app.services.approvals.engines.base import Ctx, held_by
        held = held_by(done, Ctx(_connector(), mcs), level)
        return [m for m in mine if m not in held]
    left = set(_left(entry, done, mcs)["ITEMS"])
    return [m for m in mine if m in left]


def waiting_text(entry: Optional[Dict[str, Any]]) -> Optional[str]:
    from app.services.approvals import engines
    return engines.waiting(entry) if entry else None


# ── requests ─────────────────────────────────────────────────────────────────
def _req(conn, req_id: int, lock: bool = False) -> Dict[str, Any]:
    if not _exists(conn, REQ):
        raise ValueError(f"Request {req_id} not found.")
    r = conn.execute(text(f"SELECT * FROM [{REQ}] {'WITH (UPDLOCK, ROWLOCK)' if lock else ''} WHERE REQ_ID = :r"),
                     {"r": int(req_id)}).mappings().first()
    if not r:
        raise ValueError(f"Request {req_id} not found.")
    return dict(r)


def _log(conn, req_id: int, action: str, user: str, name: Optional[str], mobile: str = "", level: Optional[int] = None,
         comment: Optional[str] = None, part_mcs: Optional[List[str]] = None, at=None) -> None:
    conn.execute(text(f"""INSERT INTO [{LOG}] (REQ_ID, LEVEL, ACTION, BY_USER, BY_NAME, BY_MOBILE, AT, PART, COMMENT)
        VALUES (:r, :l, :a, :u, :n, :m, :at, :p, :c)"""),
                 {"r": req_id, "l": level, "a": action, "u": user, "n": name, "m": mobile_key(mobile) or None,
                  "at": at or now_ist(), "p": json.dumps(part_mcs) if part_mcs is not None else None,
                  "c": (comment or None) and str(comment)[:1000]})


def _has_written(conn) -> bool:
    """LINE has WRITTEN_AT (a table made before part writes gets it at the next write)."""
    return bool(conn.execute(text(f"SELECT COL_LENGTH('dbo.{LINE}', 'WRITTEN_AT')")).scalar())


def _lines(conn, req_id: int) -> List[Dict[str, Any]]:
    w = "WRITTEN_AT, WRITTEN_BY, CHANGE_ID" if _has_written(conn) else \
        "CAST(NULL AS DATETIME2) AS WRITTEN_AT, CAST(NULL AS NVARCHAR(300)) AS WRITTEN_BY, CAST(NULL AS NVARCHAR(40)) AS CHANGE_ID"
    return [dict(x) for x in conn.execute(text(f"""
        SELECT ID, ROW_NO, MAJ_CAT, COLUMN_NAME, OLD_VALUE, NEW_VALUE, VALID_FROM, VALID_TO, NO_END, REMARKS, {w}
        FROM [{LINE}] WHERE REQ_ID = :r ORDER BY MAJ_CAT, COLUMN_NAME, ID"""), {"r": req_id}).mappings().all()]


def _open(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The lines not written yet — what still waits for approval."""
    return [x for x in lines if not x.get("WRITTEN_AT")]


def _mcs(lines: List[Dict[str, Any]]) -> List[str]:
    out: Dict[str, str] = {}
    for x in lines:
        out.setdefault(str(x["MAJ_CAT"]).upper(), x["MAJ_CAT"])
    return list(out.values())


def _approvals(conn, r: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The approvals of this submission: [{BY_USER, BY_NAME, BY_MOBILE, LEVEL, AT, PART}]."""
    rows = conn.execute(text(f"""SELECT BY_USER, BY_NAME, BY_MOBILE, LEVEL, AT, PART FROM [{LOG}]
        WHERE REQ_ID = :r AND ACTION = 'APPROVE' AND AT >= :since ORDER BY AT, ID"""),
                        {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).mappings().all()
    return [{**dict(x), "PART": json.loads(x["PART"] or "[]"), "AT": _at(x["AT"])} for x in rows]


def _by_label(x: Dict[str, Any]) -> str:
    return f"{x.get('BY_NAME') or x['BY_USER']}" + (f" ({x['BY_MOBILE']})" if x.get("BY_MOBILE") else "")


def can_decide(r: Dict[str, Any], mcs: List[str], user: str, roles: Iterable[str], mobile: str,
               p: Optional[Person], action: str = "APPROVE", approvals: List[Dict[str, Any]] = (),
               done: Optional[List[Tuple[Person, Optional[int]]]] = None) -> Tuple[bool, str, List[str]]:
    """(can, why not, the MAJ_CATs they decide) for the entry the request waits at — mcs = what is not
    written yet. APPROVE: the MAJ_CATs of their scope this entry still needs from them (its engine says);
    RETURN / REJECT: their part (any one eligible approver sends the whole request back). ADMIN /
    SUPER_ADMIN: any request, every MAJ_CAT. done = [(person, level)] of approvals (default: from approvals).
    The page's Approve right is checked by the caller."""
    rid = r["REQ_ID"]
    if r["STATUS"] != "PARKED":
        closer = f" by {r['DECIDED_BY']}" if r.get("DECIDED_BY") else ""
        when = f" on {_at(r['DECIDED_AT'])}" if r.get("DECIDED_AT") and not isinstance(r["DECIDED_AT"], str) else \
            (f" on {r['DECIDED_AT']}" if r.get("DECIDED_AT") else "")
        return False, f"REQ-{rid} is {STATUS_TEXT.get(r['STATUS'], r['STATUS']).lower()}{closer}{when}.", []
    if str(r["CREATED_BY"]).lower() == str(user or "").strip().lower() or \
            (mobile and r.get("CREATED_MOBILE") and mobile_key(mobile) == r["CREATED_MOBILE"]):
        return False, "You made this request — someone else approves it.", []
    if is_admin(roles):
        return True, "", list(mcs)
    entry = _entry(r)
    if not entry:
        return False, f"REQ-{rid} is not waiting for an approval.", []
    me = _me(entry, user, mobile)
    if not me:
        es = _entries(r)
        at = next((i for i, e in enumerate(es) if _me(e, user, mobile)), None)
        now = int(r.get("LEVEL_DONE") or 0)
        if at is not None and at > now:
            return False, f"REQ-{rid} waits for {waiting_text(entry)} first — your level comes after it.", []
        if at is not None:
            return False, f"Your level approved REQ-{rid} already — it waits for {waiting_text(entry)}.", []
        return False, f"You are not an approver of REQ-{rid} — it waits for {waiting_text(entry)}.", []
    w = why_not(p, mcs, r["CREATED_BY"], r.get("CREATED_MOBILE") or "")
    if w:
        if p and p["ACTIVE"] and p["CAN_APPROVE"] and not part(p, mcs):
            return False, (f"Nothing of REQ-{rid} still waiting is in your data scope — {part_text(mcs)} waits for "
                           f"{waiting_text(entry)}."), []
        return False, f"You cannot decide REQ-{rid}: {w}.", []
    mine = part(p, mcs)
    if action != "APPROVE":
        return True, "", mine
    todo = _todo(entry, _persons(list(approvals)) if done is None else done, mcs, mine, me.get("LEVEL"))
    if not todo:
        by = [x for x in approvals if {m.upper() for m in x["PART"]} & {m.upper() for m in mine}]
        txt = ", ".join(f"{_by_label(x)} on {x['AT']}" for x in by[:2]) or "another approver"
        return False, f"Your part of REQ-{rid} is approved already — by {txt}; it waits for the others.", []
    return True, "", todo


def may_decide(conn, r: Dict[str, Any], user: str, roles: Iterable[str], mobile: str = "",
               action: str = "APPROVE") -> Tuple[bool, str, List[str]]:
    mcs = _mcs(_open(_lines(conn, r["REQ_ID"])))         # an approval writes its part: what waits is what is not written
    approvals = _approvals(conn, r) if r["STATUS"] == "PARKED" else []
    p = None if is_admin(roles) else person_of(user, mobile)
    return can_decide(r, mcs, user, roles, mobile, p, action, approvals)


def _busy(conn, changes: List[Dict[str, Any]], exclude_req: Optional[int] = None) -> List[Tuple[str, str, int]]:
    """Cells of these changes already waiting in another request: [(MAJ_CAT, COLUMN, REQ_ID)]."""
    if not _exists(conn, REQ):
        return []
    want = {(str(c.get("maj_cat") or "").strip().upper(), str(c.get("column") or "").strip().upper()) for c in changes}
    rows = conn.execute(text(f"""SELECT l.MAJ_CAT, l.COLUMN_NAME, l.REQ_ID FROM [{LINE}] l
        JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID WHERE r.STATUS = 'PARKED'
        {'AND l.WRITTEN_AT IS NULL' if _has_written(conn) else ''}""")).fetchall()
    return [(m, c, rid) for m, c, rid in rows if (str(m).upper(), str(c).upper()) in want and rid != exclude_req]


def _busy_error(busy: List[Tuple[str, str, int]]) -> None:
    raise ValueError("Already waiting for approval in another request: "
                     + "; ".join(f"{m} · {c} (REQ-{rid})" for m, c, rid in busy[:8])
                     + (f" (+{len(busy) - 8} more)" if len(busy) > 8 else "")
                     + " — wait for it, or its maker withdraws it.")


def _line_params(req_id: int, changes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"r": req_id, "row": c.get("row"), "mc": str(c["maj_cat"]).strip(), "col": str(c["column"]).strip(),
             "old": ghr._norm(c.get("old")), "new": str(c.get("value")).strip().upper(),
             "vf": ghr._date(c.get("valid_from")), "vt": None if ghr._yes(c.get("no_end")) else ghr._date(c.get("valid_to")),
             "ne": 1 if ghr._yes(c.get("no_end")) else 0, "rm": (c.get("remarks") or None) and str(c["remarks"])[:1000]}
            for c in changes]


_INSERT_LINES = ("INSERT INTO [{line}] (REQ_ID, ROW_NO, MAJ_CAT, COLUMN_NAME, OLD_VALUE, NEW_VALUE, VALID_FROM, VALID_TO, NO_END, "
                 "REMARKS) VALUES (:r, :row, :mc, :col, :old, :new, :vf, :vt, :ne, :rm)")


def _snapshot(rt: Dict[str, Any]) -> str:
    """The entries the request waits on, as worked out at this submission (a settings change later does not
    move it; an admin may re-route it)."""
    return json.dumps(rt.get("ENTRIES") or [])


def _direct_or_wait(conn, r: Dict[str, Any], rt: Dict[str, Any], user: str, name: Optional[str], mobile: str,
                    event: str = "SUBMIT", comment: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Write it at once for an admin / the set's top-level approver / a No approval row (log NO_APPROVAL),
    else it waits (event SUBMIT / RESUBMIT mails the approvers of its first entry)."""
    rid = r["REQ_ID"]
    if rt["DIRECT"]:
        why = rt.get("NOTE") or f"made by {rt['DIRECT']} — no approval needed"
        _log(conn, rid, "NO_APPROVAL", user, name, mobile, comment=why)
        applied = _apply(conn, r, rt.get("NOTE") or f"no approval needed — made by {rt['DIRECT']}", user, name, mobile)
        events = [{"EVENT": "APPLY", "REQ_ID": rid, "BY": name or user, "COMMENT": why, "INFO": applied, "DIRECT": rt["DIRECT"]}]
        if rt.get("TOP_APPROVER"):
            events.append({"EVENT": "TOP_DIRECT", "REQ_ID": rid, "BY": name or user, "COMMENT": why})
        return applied, events
    return None, [{"EVENT": event, "REQ_ID": rid, "BY": name or user, "COMMENT": comment}]


def waiting_cells(conn) -> Dict[str, Dict[str, int]]:
    """{MAJ_CAT: {COLUMN: REQ_ID}} of every cell waiting for approval — the matrix marks them."""
    if not _exists(conn, REQ):
        return {}
    out: Dict[str, Dict[str, int]] = {}
    for m, c, rid in conn.execute(text(f"""SELECT l.MAJ_CAT, l.COLUMN_NAME, l.REQ_ID FROM [{LINE}] l
            JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID WHERE r.STATUS = 'PARKED'
            {'AND l.WRITTEN_AT IS NULL' if _has_written(conn) else ''}""")).fetchall():
        out.setdefault(m, {})[c] = rid
    return out


def _same_dates(changes: List[Dict[str, Any]]) -> Tuple[Optional[date], Optional[date]]:
    fs = {ghr._date(c.get("valid_from")) for c in changes}
    ts = {None if ghr._yes(c.get("no_end")) else ghr._date(c.get("valid_to")) for c in changes}
    return (next(iter(fs)) if len(fs) == 1 else None), (next(iter(ts)) if len(ts) == 1 else None)


def submit(engine, changes: List[Dict[str, Any]], remarks: str, user: str, name: Optional[str], mobile: str = "",
           roles: Iterable[str] = (), source: str = "REPORT", ref: Optional[str] = None) -> Dict[str, Any]:
    """A save of the page / an upload as a request: checked exactly as a save (dates, values, dated-change
    overlaps, cells changed since the page was read — nothing written), then parked for approval, or written
    at once for an admin / the top-level approver."""
    from app.services import grid_hierarchy_approval_mail as mail
    if not mobile:                                      # the maker's mobile names them in the levels
        mobile = (person_of(user) or {}).get("MOBILE", "")
    source = SRC_UPLOAD if str(source or "").upper() == SRC_UPLOAD else ghr.SRC_PAGE
    check = ghr.save_changes(engine, changes, remarks, user, name, source=source, ref=ref, dry_run=True)
    if not (check.get("cells") or check.get("periods_pending") or check.get("periods_running")):
        raise ValueError("Nothing changes — these values are already saved.")
    rmk = str(remarks or "").strip()
    with engine.begin() as conn:
        ensure_tables(conn)
        busy = _busy(conn, changes)
        if busy:
            _busy_error(busy)
        rt = route(conn, changes, user, mobile, roles)
        st = rt["STATS"]
        vf, vt = _same_dates(changes)
        at = now_ist()
        req_id = int(conn.execute(text(f"""
            INSERT INTO [{REQ}] (STATUS, REMARKS, SOURCE, FILE_NAME, CELLS, MAJ_CATS, COLUMNS, HAS_CONTINUE, VALID_FROM,
                                 VALID_TO, LEVELS, DIRECT, CREATED_BY, CREATED_NAME, CREATED_MOBILE, CREATED_AT, SUBMITTED_AT, UPDATED_AT)
            OUTPUT INSERTED.REQ_ID
            VALUES ('PARKED', :rm, :src, :fn, :cells, :mcs, :cols, :cont, :vf, :vt, :lv, :direct, :u, :n, :m, :at0, :at, :at0)"""),
            {"rm": rmk[:1000] or None, "src": source, "fn": (ref or None) and ref[:260] if source == SRC_UPLOAD else None,
             "cells": st["CELLS"], "mcs": st["MAJ_CATS"], "cols": ",".join(st["COLUMNS"])[:1000], "cont": 1 if st["CONTINUE"] else 0,
             "vf": vf, "vt": vt, "lv": _snapshot(rt),
             "direct": rt["DIRECT"], "u": user, "n": name, "m": mobile_key(mobile) or None,
             "at0": at.replace(microsecond=0), "at": at}).scalar())
        conn.execute(text(_INSERT_LINES.format(line=LINE)), _line_params(req_id, changes))
        _log(conn, req_id, "SUBMIT", user, name, mobile, comment=rmk, at=at)
        applied, events = _direct_or_wait(conn, _req(conn, req_id), rt, user, name, mobile)
        out = request_detail(conn, req_id, user, roles, mobile)
    mail.emit(engine, events)
    if applied:
        out["applied"] = applied
    return out


def _as_is(conn, req_id: int, today: date, take_today: bool) -> List[Dict[str, Any]]:
    """A returned request's cells as changes to send again: a From date passed meanwhile becomes today;
    take_today = what the maker saw becomes today's value (a cell already at its new value drops out)."""
    lines = _open(_lines(conn, req_id))                 # a written part stays as it is
    over = [x for x in lines if x["VALID_TO"] and x["VALID_TO"] < today]
    if over:
        raise ValueError(f"The To date {ghr._dd(over[0]['VALID_TO'])} has passed — correct the dates (Edit on the matrix).")
    live = _live(conn, lines) if take_today else {}
    changes = []
    for x in lines:
        old = x["OLD_VALUE"]
        if take_today:
            old = live.get((str(x["MAJ_CAT"]).upper(), x["COLUMN_NAME"].upper()))
            if ghr._norm(old) == ghr._norm(x["NEW_VALUE"]):
                continue                                # the table holds the new value already
        changes.append({"maj_cat": x["MAJ_CAT"], "column": x["COLUMN_NAME"], "value": x["NEW_VALUE"], "old": old,
                        "valid_from": _d(max(x["VALID_FROM"], today)), "valid_to": _d(x["VALID_TO"]),
                        "no_end": bool(x["NO_END"]), "remarks": x["REMARKS"], "row": x["ROW_NO"]})
    if not changes:
        raise ValueError("Nothing is left to send — every cell already holds its new value. Withdraw it.")
    return changes


def _today_would_do(engine, req_id, user, name, mobile, roles, reply, rmk, source) -> bool:
    """Would "take today's values" make the as-is resend pass the checks?"""
    try:
        with engine.connect() as conn:
            ch = _as_is(conn, req_id, now_ist().date(), True)
        ghr.save_changes(engine, ch, rmk, user, name, source=source, ref=f"REQ-{req_id}", dry_run=True)
        return True
    except (ValueError, ghr.UploadErrors):
        return False


def resubmit(engine, req_id: int, user: str, name: Optional[str], mobile: str = "", roles: Iterable[str] = (),
             reply: str = "", changes: Optional[List[Dict[str, Any]]] = None, remarks: Optional[str] = None,
             take_today: bool = False) -> Dict[str, Any]:
    """Send a RETURNED request back for approval — the same REQ number, the next ROUND. As it is (changes None:
    its cells; a From date passed meanwhile becomes today; take_today = what the maker saw becomes today's value
    for cells changed in the table since — a cell already at its new value drops out) or corrected (changes =
    the whole new set, edited on the matrix). A reply to the approver is required. Checked as a new submit; the
    approvers are worked out again; earlier approvals do not count (a return sends back the whole request);
    old mail links stop working (the submission changed)."""
    from app.services import grid_hierarchy_approval_mail as mail
    reply = str(reply or "").strip()
    if len(reply) < 3:
        raise ValueError("Write a reply to the approver — what you changed, or why it is right as it is.")
    if not mobile:
        mobile = (person_of(user) or {}).get("MOBILE", "")
    today = now_ist().date()
    as_is = changes is None
    with engine.connect() as conn:
        r = _req(conn, req_id)
        if str(r["CREATED_BY"]).lower() != str(user).lower() or r["STATUS"] != "RETURNED":
            raise ValueError("Only the maker resends a request that was returned to them.")
        if changes is None:
            changes = _as_is(conn, req_id, today, take_today)
    rmk = str(remarks if remarks is not None else r.get("REMARKS") or "").strip()
    try:
        check = ghr.save_changes(engine, changes, rmk, user, name, source=r["SOURCE"], ref=f"REQ-{req_id}", dry_run=True)
    except ghr.UploadErrors as e:
        why = "; ".join(f"{x['where']}: {x['error']}" for x in e.errors[:4]) + (f" (+{len(e.errors) - 4} more)" if len(e.errors) > 4 else "")
        if as_is and not take_today and _today_would_do(engine, req_id, user, name, mobile, roles, reply, rmk, r["SOURCE"]):
            # cells changed in the table since (or already hold the new value): with today's values it goes
            raise OutOfDate(f"The table changed since REQ-{req_id} was made ({why}) — take today's values (cells already at "
                            f"their new value drop out), or correct it on the matrix.",
                            [{"MAJ_CAT": x["MAJ_CAT"], "COLUMN": x["COLUMN"], "WHY": x["error"]} for x in e.errors])
        raise ValueError(f"REQ-{req_id} cannot be resent{' as it is' if as_is else ''}: {why}"
                         + (" — correct it on the matrix." if as_is else ""))
    if not (check.get("cells") or check.get("periods_pending") or check.get("periods_running")):
        raise ValueError("Nothing changes — these values are already saved. Withdraw it.")
    with engine.begin() as conn:
        ensure_tables(conn)
        r = _req(conn, req_id, lock=True)
        if r["STATUS"] != "RETURNED":
            raise ValueError(f"REQ-{req_id} is {STATUS_TEXT.get(r['STATUS'], r['STATUS']).lower()} — it cannot be resent.")
        busy = _busy(conn, changes, exclude_req=req_id)
        if busy:
            _busy_error(busy)
        rt = route(conn, changes, user, mobile, roles)
        st = rt["STATS"]
        vf, vt = _same_dates(changes)
        at = now_ist()
        conn.execute(text(f"DELETE FROM [{LINE}] WHERE REQ_ID = :r AND WRITTEN_AT IS NULL"), {"r": req_id})   # written parts stay
        conn.execute(text(_INSERT_LINES.format(line=LINE)), _line_params(req_id, changes))
        tot = conn.execute(text(f"SELECT COUNT(*), COUNT(DISTINCT MAJ_CAT) FROM [{LINE}] WHERE REQ_ID = :r"), {"r": req_id}).fetchone()
        st = {**st, "CELLS": int(tot[0]), "MAJ_CATS": int(tot[1])}
        conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = 'PARKED', REMARKS = :rm, CELLS = :cells, MAJ_CATS = :mcs, COLUMNS = :cols,
            HAS_CONTINUE = :cont, VALID_FROM = :vf, VALID_TO = :vt, LEVELS = :lv, DIRECT = :direct, SUBMITTED_AT = :at,
            UPDATED_AT = :at0, DECIDED_AT = NULL, DECIDED_BY = NULL, ROUND = ROUND + 1, LEVEL_DONE = 0 WHERE REQ_ID = :r"""),
            {"rm": rmk[:1000] or None, "cells": st["CELLS"], "mcs": st["MAJ_CATS"], "cols": ",".join(st["COLUMNS"])[:1000],
             "cont": 1 if st["CONTINUE"] else 0, "vf": vf, "vt": vt, "lv": _snapshot(rt), "direct": rt["DIRECT"],
             "at": at, "at0": at.replace(microsecond=0), "r": req_id})
        _log(conn, req_id, "RESUBMIT", user, name, mobile, comment=reply, at=at)
        applied, events = _direct_or_wait(conn, _req(conn, req_id), rt, user, name, mobile, "RESUBMIT", reply)
        out = request_detail(conn, req_id, user, roles, mobile)
    mail.emit(engine, events)
    if applied:
        out["applied"] = applied
    return out


def _approved_by_text(approvals: List[Dict[str, Any]], admin_label: Optional[str] = None) -> str:
    whos = list(dict.fromkeys([_by_label(x) for x in approvals] + ([admin_label] if admin_label else [])))
    return ", ".join(whos)[:400]


def _written_text(out: Dict[str, Any]) -> str:
    bits = [f"{out['cells']} cell(s) written now" if out.get("cells") else None,
            f"{out['periods_pending']} start on their From date" if out.get("periods_pending") else None,
            f"{out['periods_running']} with a To date" if out.get("periods_running") else None]
    return ", ".join(b for b in bits if b) + (f" (+{out['followed']} MERGE follow)" if out.get("followed") else "")


def _apply(conn, r: Dict[str, Any], approved_by: str, user: str, name: Optional[str], mobile: str = "",
           mcs: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Write the lines not written yet — of these MAJ_CATs (an approver's part) or all of them — with
    grid_hierarchy_report.save_changes in this transaction, as the maker, with who approved it; the lines
    get WRITTEN_AT / WRITTEN_BY / CHANGE_ID and the request is APPLIED when none is left. A From date passed
    while it waited starts today; a To date passed, or a cell changed since the maker saw it = OutOfDate
    (nothing written — the caller's transaction rolls back). Returns the save's figures + MCS (written now),
    LEFT (MAJ_CATs still waiting)."""
    ensure_tables(conn)
    rid = r["REQ_ID"]
    today = now_ist().date()
    every = _open(_lines(conn, rid))
    want = {m.upper() for m in mcs} if mcs is not None else None
    lines = [x for x in every if want is None or str(x["MAJ_CAT"]).upper() in want]
    if not lines:
        raise ValueError(f"REQ-{rid}: nothing of it is left to write.")
    over = [x for x in lines if x["VALID_TO"] and x["VALID_TO"] < today]
    if over:
        raise OutOfDate(f"REQ-{rid} is out of date: the To date {ghr._dd(over[0]['VALID_TO'])} has passed while it waited "
                        f"({over[0]['MAJ_CAT']} · {over[0]['COLUMN_NAME']}) — return it to the maker.",
                        [{"MAJ_CAT": x["MAJ_CAT"], "COLUMN": x["COLUMN_NAME"], "WHY": "To date passed"} for x in over])
    changes = [{"maj_cat": x["MAJ_CAT"], "column": x["COLUMN_NAME"], "value": x["NEW_VALUE"], "old": x["OLD_VALUE"],
                "valid_from": _d(max(x["VALID_FROM"], today)), "valid_to": _d(x["VALID_TO"]), "no_end": bool(x["NO_END"]),
                "remarks": x["REMARKS"], "row": x["ROW_NO"]} for x in lines]
    ref = (f"REQ-{rid}" + (f" · {r['FILE_NAME']}" if r.get("FILE_NAME") else ""))[:260]
    try:
        out = ghr.save_changes(None, changes, r["REMARKS"] or "", r["CREATED_BY"], r.get("CREATED_NAME"),
                               source=r["SOURCE"], ref=ref, approved_by=approved_by, conn=conn)
    except ghr.ConflictError as e:
        c = e.conflicts[0]
        raise OutOfDate(f"REQ-{rid} is out of date: {len(e.conflicts)} cell(s) changed since it was made "
                        f"({c['MAJ_CAT']} · {c['COLUMN']} is {ghr._show(c['NOW'])} now, the maker saw "
                        f"{ghr._show(c['YOU_SAW'])}) — return it to the maker.",
                        [{"MAJ_CAT": x["MAJ_CAT"], "COLUMN": x["COLUMN"], "WHY": f"now {ghr._show(x['NOW'])}"} for x in e.conflicts])
    except ghr.UploadErrors as e:
        raise ValueError(f"REQ-{rid} cannot be written now: " + "; ".join(f"{x['where']}: {x['error']}" for x in e.errors[:5]))
    except ValueError as e:
        raise ValueError(f"REQ-{rid} cannot be written now: {e}")
    at = now_ist().replace(microsecond=0)
    ids = [x["ID"] for x in lines]
    for i in range(0, len(ids), 900):
        ph, params = ghr._in_list("i", ids[i:i + 900])
        conn.execute(text(f"UPDATE [{LINE}] SET WRITTEN_AT = :at, WRITTEN_BY = :by, CHANGE_ID = :cid WHERE ID IN ({ph})"),
                     {**params, "at": at, "by": approved_by[:300], "cid": out.get("change_id")})
    done_mcs = _mcs(lines)
    left = _mcs([x for x in every if x["ID"] not in set(ids)])
    if left:
        conn.execute(text(f"UPDATE [{REQ}] SET UPDATED_AT = :at, CHANGE_ID = :cid WHERE REQ_ID = :r"),
                     {"at": at, "cid": out.get("change_id"), "r": rid})
    else:
        conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = 'APPLIED', APPLIED_AT = :at, DECIDED_AT = :at, UPDATED_AT = :at,
            CHANGE_ID = :cid WHERE REQ_ID = :r"""), {"at": at, "cid": out.get("change_id"), "r": rid})
    _log(conn, rid, "APPLY", user, name, mobile,
         comment=(f"{', '.join(done_mcs)}: " if mcs is not None else "") + (_written_text(out) or "nothing changed")
         + (f" — waiting: {', '.join(left)}" if left else ""))
    return {**out, "MCS": done_mcs, "LEFT": left}


def withdraw(engine, user: str, name: Optional[str], req_id: int, mobile: str = "") -> Dict[str, Any]:
    from app.services import grid_hierarchy_approval_mail as mail
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        if str(r["CREATED_BY"]).lower() != str(user).lower() or r["STATUS"] not in ("PARKED", "RETURNED"):
            raise ValueError("Only the maker withdraws a request that waits for approval or was returned.")
        at = now_ist().replace(microsecond=0)
        me = f"{name or user}" + (f" ({mobile_key(mobile)})" if mobile_key(mobile) else "")
        conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = 'WITHDRAWN', DECIDED_AT = :at, DECIDED_BY = :by, UPDATED_AT = :at
            WHERE REQ_ID = :r"""), {"at": at, "by": me[:300], "r": req_id})
        _log(conn, req_id, "WITHDRAW", user, name, mobile)
        out = request_detail(conn, req_id, user)
    if r["STATUS"] == "PARKED":                         # the approvers were waiting on it
        mail.emit(engine, [{"EVENT": "WITHDRAW", "REQ_ID": req_id, "BY": name or user}])
    return out


def _apply_by(conn, r: Dict[str, Any], ready: List[str], approvals: List[Dict[str, Any]], me: str, mine: List[str],
              user: str, name: Optional[str], mobile: str) -> Dict[str, Any]:
    """Write these MAJ_CATs, each with the approvers whose parts held it (earlier levels + this approval) as
    APPROVED_BY — one write per group of the same approvers; the figures added up."""
    groups: Dict[Tuple[str, ...], List[str]] = {}
    mine_u = {m.upper() for m in mine}
    for m in ready:
        who = [_by_label(x) for x in approvals if m.upper() in {p.upper() for p in x["PART"]}]
        groups.setdefault(tuple(dict.fromkeys(who + ([me] if m.upper() in mine_u else []))) or (me,), []).append(m)
    out: Dict[str, Any] = {}
    for who, mcs in groups.items():
        one = _apply(conn, r, ", ".join(who)[:300], user, name, mobile, mcs=mcs)
        for k, v in one.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = out.get(k, 0) + v
            elif k == "MCS":
                out[k] = out.get(k, []) + list(v)
            else:
                out[k] = v                              # LEFT, change_id …: the last write's
    return out


def decide(engine, user: str, name: Optional[str], roles: Iterable[str], req_id: int, action: str,
           comment: str = "", mobile: str = "") -> Dict[str, Any]:
    """APPROVE the user's part at the entry the request waits at — the engine says what is still left; a
    MAJ_CAT nothing more is needed for is written at once (at the last entry), the request is APPLIED when
    nothing is left; at an earlier entry (Step by step) the request moves to the next level when the entry
    is done. RETURN / REJECT what is not written yet (comment required; a written part stays). An admin's
    approval writes every MAJ_CAT left at once."""
    from app.services import grid_hierarchy_approval_mail as mail
    action = str(action or "").upper()
    if action not in ("APPROVE", "RETURN", "REJECT"):
        raise ValueError("Action must be APPROVE, RETURN or REJECT.")
    comment = str(comment or "").strip()
    if action != "APPROVE" and not comment:
        raise ValueError("Say why in the comment — the maker reads it.")
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        mcs = _mcs(_open(_lines(conn, req_id)))         # what still waits (a written part is done)
        approvals = _approvals(conn, r) if r["STATUS"] == "PARKED" else []
        admin = is_admin(roles)
        p = None if admin else person_of(user, mobile)
        done = _persons(approvals)
        ok, why, mine = can_decide(r, mcs, user, roles, mobile, p, action, approvals, done)
        if not ok:
            raise PermissionError(why)
        entries, step = _entries(r), int(r.get("LEVEL_DONE") or 0)
        entry = _entry(r)
        me_ap = None if admin else _me(entry, user, mobile)
        lvl = me_ap.get("LEVEL") if me_ap else None
        mk = mobile_key(mobile)
        me = f"{name or user}" + (f" ({mk})" if mk else "")
        at = now_ist()
        base = {"REQ_ID": req_id, "BY": me, "BY_MOBILE": mk or None, "COMMENT": comment or None,
                "AT_LEVEL": (f"Level {lvl} — {me_ap['LEVEL_NAME']}" if me_ap and me_ap.get("LEVEL_NAME")
                             else "Admin" if admin else (f"Level {lvl}" if lvl else None))}
        applied, events = None, []
        if action in ("RETURN", "REJECT"):
            st = "RETURNED" if action == "RETURN" else "REJECTED"
            conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = :st, DECIDED_AT = :at, DECIDED_BY = :by, UPDATED_AT = :at
                WHERE REQ_ID = :r"""), {"st": st, "at": at.replace(microsecond=0), "by": me[:300], "r": req_id})
            _log(conn, req_id, action, user, name, mobile, lvl, comment, at=at)
            events.append({**base, "EVENT": action})
        else:
            note = (f"part: {part_text(mine)}" if len(mine) < len(mcs) else "") + (f" — {comment}" if comment else "")
            _log(conn, req_id, "APPROVE", user, name, mobile, lvl, note.strip(" —") or None, mine, at=at)
            last = admin or step >= len(entries) - 1
            left = {"ITEMS": [], "LEVELS": []} if admin else _left(entry, done + [(p, lvl)], mcs)
            ready = [m for m in mcs if m not in set(left["ITEMS"])]
            info = {"part": part_text(mine), "left": left["ITEMS"],
                    "levels": [f"level {x['LEVEL']} ({x['NAME']})" for x in left["LEVELS"]]}
            if last and ready:                          # nothing more is needed for these MAJ_CATs: written now
                applied = _apply_by(conn, r, ready, approvals, me, mine, user, name, mobile)
                if applied["LEFT"]:
                    events.append({**base, "EVENT": "APPROVE_PART", "INFO": {**applied, **info, "left": applied["LEFT"]}})
                else:
                    conn.execute(text(f"UPDATE [{REQ}] SET DECIDED_BY = :by, LEVEL_DONE = :d WHERE REQ_ID = :r"),
                                 {"by": me[:300], "d": len(entries), "r": req_id})
                    events.append({**base, "EVENT": "APPLY", "INFO": applied})
            elif not last and not left["ITEMS"] and not left["LEVELS"]:     # this level is done: the next one
                conn.execute(text(f"UPDATE [{REQ}] SET LEVEL_DONE = :d, UPDATED_AT = :at WHERE REQ_ID = :r"),
                             {"d": step + 1, "at": at.replace(microsecond=0), "r": req_id})
                nxt = entries[step + 1]
                events.append({**base, "EVENT": "NEXT_LEVEL", "INFO": {**info, "next": waiting_text(nxt),
                                                                     "step": step + 2, "steps": len(entries)}})
            else:                                       # other parts / levels of this entry still to approve
                conn.execute(text(f"UPDATE [{REQ}] SET UPDATED_AT = :at WHERE REQ_ID = :r"),
                             {"at": at.replace(microsecond=0), "r": req_id})
                events.append({**base, "EVENT": "APPROVE_PART", "INFO": info})
        out = request_detail(conn, req_id, user, roles, mobile)
    mail.emit(engine, events)
    if applied:
        out["applied"] = applied
    return out


# ── reads ────────────────────────────────────────────────────────────────────
def _route_text(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Set, engine and row of a request (from its first entry's tags)."""
    e = entries[0] if entries else {}
    return {"ENGINE_NAME": e.get("ENGINE_NAME") or ("Any one above (before sets)" if e else None),
            "SET_TEXT": f"{e['SET_CODE']} · {e.get('SET_NAME') or ''}" if e.get("SET_CODE") else None,
            "RULE": f"row {e['ROW']} ({e.get('RULE')})" if e.get("ROW") else None}


def _row_out(r: Dict[str, Any]) -> Dict[str, Any]:
    es = _entries(r)
    cur = _entry(r)
    return {"REQ_ID": r["REQ_ID"], "STATUS": r["STATUS"], "STATUS_TEXT": STATUS_TEXT.get(r["STATUS"], r["STATUS"]),
            "SOURCE": r["SOURCE"], "FILE_NAME": r.get("FILE_NAME"), "CELLS": r["CELLS"], "MAJ_CATS": r["MAJ_CATS"],
            "COLUMNS": r.get("COLUMNS"), "HAS_CONTINUE": bool(r["HAS_CONTINUE"]), "VALID_FROM": _d(r.get("VALID_FROM")),
            "VALID_TO": _d(r.get("VALID_TO")), "REMARKS": r.get("REMARKS"), "DIRECT": r.get("DIRECT"),
            "CREATED_BY": r["CREATED_BY"], "CREATED_NAME": r.get("CREATED_NAME"), "SUBMITTED_AT": _at(r["SUBMITTED_AT"]),
            "DECIDED_AT": _at(r.get("DECIDED_AT")), "DECIDED_BY": r.get("DECIDED_BY"), "APPLIED_AT": _at(r.get("APPLIED_AT")),
            "ROUND": int(r.get("ROUND") or 1), "MIN_LEVEL": es[0].get("LEVEL") if es else None,
            "TOP_LEVEL": (es[-1].get("TO_LEVEL") or es[-1].get("LEVEL")) if es else None, "WHY": es[0].get("WHY") or [] if es else [],
            "STEP": int(r.get("LEVEL_DONE") or 0) + 1 if cur and len(es) > 1 else None, "STEPS": len(es) if len(es) > 1 else None,
            "WAITING_FOR": waiting_text(cur), **_route_text(es),
            "APPROVERS": [{k: a.get(k) for k in ("LABEL", "LEVEL", "PART_TEXT", "WHOLE")} for a in (cur or (es[0] if es else {})).get("APPROVERS") or []]}


def list_requests(conn, user: str, roles: Iterable[str] = (), mobile: str = "", box: str = "mine",
                  has_right: bool = True, limit: int = 300) -> List[Dict[str, Any]]:
    """mine = the user's requests; approve = the ones waiting that the user can approve now (named, right,
    scope, part left); all = the latest of everyone."""
    if not _exists(conn, REQ):
        return []
    box = str(box or "mine").lower()
    where, params = ("WHERE CREATED_BY = :u", {"u": user}) if box == "mine" else \
        ("WHERE STATUS = 'PARKED'", {}) if box == "approve" else ("", {})
    rows = [dict(x) for x in conn.execute(text(f"SELECT TOP ({int(limit)}) * FROM [{REQ}] {where} ORDER BY REQ_ID DESC"),
                                          params).mappings().all()]
    out = []
    p = None
    if box == "approve":
        if not has_right:
            return []
        p = None if is_admin(roles) else person_of(user, mobile)
    for r in rows:
        row = _row_out(r)
        if r["STATUS"] in ("PARKED", "RETURNED"):
            lines = _lines(conn, r["REQ_ID"])
            mcs = _mcs(_open(lines))
            approvals = _approvals(conn, r)
            row["LEFT"] = mcs
            row["WRITTEN"] = _mcs([x for x in lines if x.get("WRITTEN_AT")])
            row["APPROVED_BY"] = [{"BY": _by_label(x), "PART": part_text(x["PART"]), "AT": x["AT"]} for x in approvals]
            if box == "approve":
                ok, _, todo = can_decide(r, mcs, user, roles, mobile, p, "APPROVE", approvals)
                if not ok:
                    continue
                row["YOUR_PART"] = part_text(todo)
        out.append(row)
    return out


def _live(conn, lines: List[Dict[str, Any]]) -> Dict[Tuple[str, str], Optional[str]]:
    """Today's value of each cell of the lines (columns checked against the table)."""
    if not lines or not _exists(conn, ghr.TABLE):
        return {}
    ctx = ghr._context(conn)
    cols = sorted({ctx["by_upper"][x["COLUMN_NAME"].upper()] for x in lines if x["COLUMN_NAME"].upper() in ctx["by_upper"]})
    mcs = sorted({x["MAJ_CAT"] for x in lines})
    out: Dict[Tuple[str, str], Optional[str]] = {}
    if not cols:
        return out
    for i in range(0, len(mcs), 500):
        ph, params = ghr._in_list("m", mcs[i:i + 500])
        for row in conn.execute(text(f"SELECT [MAJ_CAT], {', '.join(f'[{c}]' for c in cols)} FROM [{ghr.TABLE}] WITH (NOLOCK) "
                                     f"WHERE [MAJ_CAT] IN ({ph})"), params).mappings():
            for c in cols:
                out[(str(row["MAJ_CAT"]).upper(), c.upper())] = ghr._norm(row[c])
    return out


def request_detail(conn, req_id: int, user: Optional[str] = None, roles: Iterable[str] = (), mobile: str = "",
                   has_right: bool = True) -> Dict[str, Any]:
    """A request with its cells (the value the maker saw, today's value, the new one, when; out of date or
    not), the approvers and their parts (approved by whom), the log and the mails; for a user, whether they
    can decide it now and what."""
    r = _req(conn, req_id)
    lines = _lines(conn, req_id)
    live = _live(conn, lines)
    today = now_ist().date()
    cells = []
    for x in lines:
        now_v = live.get((str(x["MAJ_CAT"]).upper(), x["COLUMN_NAME"].upper()))
        waits = r["STATUS"] in ("PARKED", "RETURNED") and not x.get("WRITTEN_AT")
        stale = waits and x["VALID_FROM"] <= today and now_v != ghr._norm(x["OLD_VALUE"])
        cells.append({"MAJ_CAT": x["MAJ_CAT"], "COLUMN": x["COLUMN_NAME"], "OLD": x["OLD_VALUE"], "NOW": now_v,
                      "NEW": x["NEW_VALUE"], "VALID_FROM": _d(x["VALID_FROM"]), "VALID_TO": _d(x["VALID_TO"]),
                      "NO_END": bool(x["NO_END"]), "REMARKS": x["REMARKS"], "ROW": x["ROW_NO"],
                      "WRITTEN": bool(x.get("WRITTEN_AT")), "WRITTEN_AT": _at(x.get("WRITTEN_AT")), "WRITTEN_BY": x.get("WRITTEN_BY"),
                      "OUT_OF_DATE": bool(stale) or bool(waits and x["VALID_TO"] and x["VALID_TO"] < today)})
    mcs = _mcs(_open(lines))                                # what still waits
    approvals = _approvals(conn, r) if r["STATUS"] in ("PARKED", "APPLIED") else []
    approved = {m.upper() for m in _mcs(lines)} - {m.upper() for m in mcs}   # written
    es, step = _entries(r), int(r.get("LEVEL_DONE") or 0)
    appr = []
    for i, e in enumerate(es):
        for a in e.get("APPROVERS") or []:
            a_mcs = a.get("MCS") or []
            mine_by = [x for x in approvals if (str(x.get("BY_MOBILE") or "") == a["MOBILE"]
                                                 or str(x["BY_USER"]).lower() == str(a.get("USERNAME") or "").lower())]
            by = mine_by or [x for x in approvals if {m.upper() for m in x["PART"]} & {m.upper() for m in a_mcs}
                             and (len(es) == 1 or x.get("LEVEL") == a.get("LEVEL"))]
            appr.append({**{k: a.get(k) for k in ("MOBILE", "LABEL", "NAME", "LEVEL", "LEVEL_NAME", "PART_TEXT", "WHOLE")},
                         "ENTRY": i, "STEP": i + 1 if len(es) > 1 else None,
                         "WAITING": r["STATUS"] == "PARKED" and i == step, "DONE_STEP": i < step,
                         "PART_DONE": bool(a_mcs) and all(m.upper() in approved for m in a_mcs),
                         "BY": ", ".join(f"{_by_label(x)} on {x['AT']}" for x in by[:2]) or None})
    log = [{**dict(x), "AT": _at(x["AT"]), "PART": json.loads(x["PART"]) if x["PART"] else None}
           for x in conn.execute(text(f"SELECT ID, LEVEL, ACTION, BY_USER, BY_NAME, BY_MOBILE, AT, PART, COMMENT FROM [{LOG}] "
                                      f"WHERE REQ_ID = :r ORDER BY AT, ID"), {"r": req_id}).mappings().all()]
    mails = [{**dict(x), "AT": _at(x["AT"])} for x in conn.execute(text(
        f"SELECT ID, EVENT, SUBJECT, TO_LIST, CC_LIST, STATUS, ERROR, AT FROM [{NOTIFY}] WHERE REQ_ID = :r ORDER BY ID"),
        {"r": req_id}).mappings().all()] if _exists(conn, NOTIFY) else []
    ret = next((x for x in reversed(log) if x["ACTION"] == "RETURN"), None)
    out = {**_row_out(r), "cells": cells, "approvers": appr, "log": log, "mails": mails,
           "RETURNED_BY": (f"{ret['BY_NAME'] or ret['BY_USER']}" + (f" ({ret['BY_MOBILE']})" if ret["BY_MOBILE"] else "")) if ret else None,
           "RETURN_COMMENT": ret["COMMENT"] if ret else None, "RETURNED_AT": ret["AT"] if ret else None,
           "LEFT": mcs if r["STATUS"] in ("PARKED", "RETURNED") else [],
           "WRITTEN_MCS": [m for m in _mcs(lines) if m.upper() in approved],
           "APPROVED_BY": [{"BY": _by_label(x), "PART": part_text(x["PART"]), "AT": x["AT"]} for x in approvals],
           "OUT_OF_DATE": sum(1 for c in cells if c["OUT_OF_DATE"]), "MCS": mcs}
    if user is not None:
        out["MINE"] = str(r["CREATED_BY"]).lower() == str(user).lower()
        out["CAN_RESEND"] = out["MINE"] and r["STATUS"] == "RETURNED"
        if not has_right and not is_admin(roles):
            out["CAN_DECIDE"], out["WHY_NOT"], out["YOUR_PART"] = False, "No 'Approve / return / reject' right on Grid Hierarchy.", None
        else:
            p = None if is_admin(roles) else person_of(user, mobile)
            done = _persons(approvals)
            ok, why, todo = can_decide(r, mcs, user, roles, mobile, p, "APPROVE", approvals, done)
            ok_rr, _, _ = can_decide(r, mcs, user, roles, mobile, p, "RETURN", approvals, done)
            out["CAN_DECIDE"], out["CAN_RETURN"], out["WHY_NOT"] = ok, ok_rr, why or None
            out["YOUR_PART"], out["YOUR_PART_N"] = (part_text(todo), len(todo)) if ok else (None, 0)
    return out


UPDATE_TEXT = {"APPROVE": "approved by one approver — the rest waits", "RETURN": "returned", "REJECT": "rejected",
               "APPLY": "approved and written", "REROUTE": "re-routed to today's approval settings"}


def inbox(conn, user: str, roles: Iterable[str], mobile: str, waiting: List[Dict[str, Any]], days: int = 7,
          limit: int = 30) -> List[Dict[str, Any]]:
    """The header bell's Grid Hierarchy items: requests waiting for the user's approval; what happened to the
    user's own requests and to requests the user could approve (last days); for admins, changes a top-level
    approver wrote without approval. {ID, KIND approve | update, TITLE, MESSAGE, AT, LINK}."""
    items = []
    for r in waiting:
        items.append({"ID": f"gh-wait-{r['REQ_ID']}-r{r.get('ROUND') or 1}-{len(r.get('APPROVED_BY') or [])}", "KIND": "approve",
                      "REQ_ID": r["REQ_ID"],
                      "TITLE": f"Grid Hierarchy REQ-{r['REQ_ID']} is waiting for your approval"
                               + (f" (resent, round {r['ROUND']})" if (r.get("ROUND") or 1) > 1 else ""),
                      "MESSAGE": f"{r['CELLS']} cell(s) · your part {r.get('YOUR_PART') or ''} · by {r.get('CREATED_NAME') or r['CREATED_BY']}"
                                 + (f" — {r['REMARKS']}" if r.get("REMARKS") else ""),
                      "AT": r["SUBMITTED_AT"], "LINK": f"/reports/grid-hierarchy?tab=approve&req={r['REQ_ID']}"})
    if not _exists(conn, LOG):
        return items
    since = now_ist() - timedelta(days=days)
    mk = mobile_key(mobile)
    rows = conn.execute(text(f"""
        SELECT TOP (:n) l.ID, l.REQ_ID, l.ACTION, l.BY_USER, l.BY_NAME, l.BY_MOBILE, l.AT, l.COMMENT, r.CREATED_BY, r.LEVELS
        FROM [{LOG}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
        WHERE l.AT >= :since AND l.BY_USER <> :u AND l.ACTION IN ('APPROVE', 'RETURN', 'REJECT', 'APPLY', 'NO_APPROVAL', 'REROUTE')
        ORDER BY l.AT DESC, l.ID DESC"""), {"u": user, "since": since, "n": int(limit) * 4}).mappings().all()
    applied_by = {(x["REQ_ID"], str(x["BY_USER"]).lower()) for x in rows if x["ACTION"] == "APPLY"}
    for x in rows:
        if x["ACTION"] == "APPROVE" and (x["REQ_ID"], str(x["BY_USER"]).lower()) in applied_by:
            continue                                    # the approval that wrote it: told as "approved and written"
        mine = str(x["CREATED_BY"]).lower() == str(user).lower()
        was_approver = any((mk and a["MOBILE"] == mk) or a["USERNAME"].lower() == str(user).lower()
                           for e in _entries(x) for a in e.get("APPROVERS") or [])
        who = f"{x['BY_NAME'] or x['BY_USER']}" + (f" ({x['BY_MOBILE']})" if x["BY_MOBILE"] else "")
        if x["ACTION"] == "NO_APPROVAL":
            if "top-level approver" in str(x["COMMENT"] or "") and is_admin(roles):
                items.append({"ID": f"gh-top-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                              "TITLE": f"Grid Hierarchy REQ-{x['REQ_ID']} written without approval",
                              "MESSAGE": f"by {who}, the top-level approver", "AT": _at(x["AT"]),
                              "LINK": f"/reports/grid-hierarchy?tab=all&req={x['REQ_ID']}"})
            continue
        if x["ACTION"] == "APPLY" and str(x["BY_USER"]).lower() == str(x["CREATED_BY"]).lower():
            continue                                    # the maker's own direct write
        if mine or (was_approver and x["ACTION"] in ("APPLY", "RETURN", "REJECT")):
            part = x["ACTION"] == "APPLY" and "waiting:" in str(x["COMMENT"] or "")
            items.append({"ID": f"gh-log-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                          "TITLE": f"Grid Hierarchy REQ-{x['REQ_ID']} " + ("part approved and written" if part else UPDATE_TEXT[x["ACTION"]]),
                          "MESSAGE": f"by {who}" + (f" — {x['COMMENT']}" if x["COMMENT"] else ""), "AT": _at(x["AT"]),
                          "LINK": f"/reports/grid-hierarchy?tab={'mine' if mine else 'approve'}&req={x['REQ_ID']}"})
        if len(items) >= limit + len(waiting):
            break
    return items


# ── Settings › Approvals (services/approvals/connectors/grid_hier.py) ─────────
def approval_requests(conn, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    """Every request in the shape Settings › Approvals › Requests lists all modules in."""
    if not _exists(conn, REQ):
        return []
    where, p = "", {"n": int(limit)}
    if status:
        where, p["s"] = "WHERE STATUS = :s", str(status).upper()
    out = []
    for r in conn.execute(text(f"SELECT TOP (:n) * FROM [{REQ}] WITH (NOLOCK) {where} ORDER BY UPDATED_AT DESC, REQ_ID DESC"),
                          p).mappings().all():
        r = dict(r)
        es = _entries(r)
        rt = _route_text(es)
        eng = rt["ENGINE_NAME"] or (f"No approval needed — made by {r['DIRECT']}" if r.get("DIRECT") else None)
        out.append({"MODULE": MODULE, "MODULE_NAME": "Grid Hierarchy", "REF": r["REQ_ID"], "REF_TEXT": f"REQ-{r['REQ_ID']}",
                    "TITLE": f"{r['CELLS']} cell(s) on {r['MAJ_CATS']} MAJ_CAT(s) · {r.get('COLUMNS') or ''}"
                             + (" · Continue" if r.get("HAS_CONTINUE") else "") + (f" · round {r['ROUND']}" if (r.get("ROUND") or 1) > 1 else ""),
                    "MAKER": r.get("CREATED_NAME") or r["CREATED_BY"], "STATUS": r["STATUS"], "SET": rt["SET_TEXT"], "ENGINE": eng,
                    "ROW": es[0].get("ROW") if es else None, "WAITING_FOR": waiting_text(_entry(r)),
                    "SUBMITTED_AT": _at(r.get("SUBMITTED_AT")), "UPDATED_AT": _at(r.get("UPDATED_AT")),
                    "LINK": f"/reports/grid-hierarchy?tab={'approve' if r['STATUS'] == 'PARKED' else 'all'}&req={r['REQ_ID']}",
                    "CAN_REROUTE": r["STATUS"] == "PARKED"})
    return out


def reroute(engine, user: str, name: Optional[str], req_id: int, mobile: str = "") -> Dict[str, Any]:
    """An admin sends a waiting request to TODAY's approval settings (an approver left, a set changed): its
    route is worked out again for its maker on the cells not written yet, the approvals so far start again
    (SUBMITTED_AT now — earlier mail links stop working; a written part stays) and the new approvers are
    mailed. A change that today needs no approval is not written here: the maker withdraws and submits it."""
    from app.services import grid_hierarchy_approval_mail as mail
    with engine.begin() as conn:
        r = _req(conn, req_id, lock=True)
        if r["STATUS"] != "PARKED":
            raise ValueError(f"REQ-{req_id} is not waiting for approval.")
        lines = _open(_lines(conn, req_id))
        changes = [{"maj_cat": x["MAJ_CAT"], "column": x["COLUMN_NAME"], "no_end": bool(x["NO_END"])} for x in lines]
        maker = person_of(r["CREATED_BY"], r.get("CREATED_MOBILE") or "") or {}
        rt = route(conn, changes, r["CREATED_BY"], maker.get("MOBILE") or r.get("CREATED_MOBILE") or "", maker.get("ROLES") or [])
        if rt.get("DIRECT"):
            raise ValueError(f"Under today's settings REQ-{req_id} needs no approval ("
                             + (rt.get("NOTE") or f"made by {rt['DIRECT']}") + ") — ask the maker to withdraw it and submit it again.")
        at = now_ist()
        conn.execute(text(f"""UPDATE [{REQ}] SET LEVELS = :lv, LEVEL_DONE = 0, SUBMITTED_AT = :at, UPDATED_AT = :at0
            WHERE REQ_ID = :r"""), {"lv": _snapshot(rt), "at": at, "at0": at.replace(microsecond=0), "r": req_id})
        first = rt["ENTRIES"][0]
        _log(conn, req_id, "REROUTE", user, name, mobile, at=at,
             comment=f"sent to today's approval settings: set {first.get('SET_CODE')} · {first.get('ENGINE_NAME')} "
                     f"(row {first.get('ROW')}) — approvals start again")
        out = request_detail(conn, req_id)
    mail.emit(engine, [{"EVENT": "SUBMIT", "REQ_ID": req_id, "BY": name or user,
                        "COMMENT": "re-routed by an admin to today's approval settings"}])
    return out
