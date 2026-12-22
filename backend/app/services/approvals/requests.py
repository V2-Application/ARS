"""
Approvals — the requests of every module that keeps them in the engine's own tables (Size A Articles
first; CONT% Plan and Grid Hierarchy keep their older request tables).

A REQUEST is one save of a module's page or upload: its LINES (one per thing it changes — KEY = what one
open request may hold at a time, e.g. a VAR_ART; ITEM = what a person's data scope approves, e.g. its
MAJ_CAT; DATA = the module's own JSON), its remarks, the route worked out at submit (the engine's
entries, each tagged with set / engine / row) and its log.

    submit ─► PARKED ──each approval writes what nothing more is needed for──► … ─► APPLIED
                 │ return (comment) ─► RETURNED ─maker resends (reply)─► PARKED (same REQ, ROUND + 1)
                 │ reject (comment) ─► REJECTED (final)
                 └ maker withdraws (waiting or returned) ─► WITHDRAWN

The approver mechanism holds (docs/obsidian/Approver Mechanism.md): admins, the set's top-level
approver and a No approval row write at submit; the maker never approves; each approver approves the
ITEMS of their data scope and an ITEM is written as soon as its engine needs nothing more for it (Any one
above: the approver's part at once; Step by step: at the last level; All approve: once every level holds
it); return / reject by any one eligible approver sends back what is not written; a written part stays.

The module says what a request means (approvals/connector.RequestConnector):
  prepare(conn, payload, user, scope) → {LINES, FACTS, TITLE, SUMMARY} — checked exactly as its save,
      nothing written (ValueError, or an `errors` list on the exception);
  write(conn, req, lines, approved_by) → the save's figures — its own write in this transaction, as the
      maker, with who approved it; ValueError = it cannot be written now (nothing written);
  payload_of(lines, req) → the payload that sends these lines again (resend, re-route).
Mails: approvals/request_mail.py, after the commit.
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services.approvals.people import is_admin, label, mobile_key

REQ = "ARS_APPROVAL_REQUEST"
LINE = "ARS_APPROVAL_REQUEST_LINE"
LOG = "ARS_APPROVAL_LOG"
NOTIFY = "ARS_APPROVAL_NOTIFY"
STATUS_TEXT = {"PARKED": "Waiting for approval", "APPLIED": "Approved and written",
               "RETURNED": "Returned to the maker — to resend or withdraw", "REJECTED": "Rejected", "WITHDRAWN": "Withdrawn"}
_READY: set = set()

Person = Dict[str, Any]


class Refused(ValueError):
    """A submit / resend the module's checks refuse — errors = [{where, error}] rows when it has them."""

    def __init__(self, msg: str, errors: Optional[List[Dict[str, Any]]] = None):
        super().__init__(msg)
        self.errors = errors or []


# ── tables ───────────────────────────────────────────────────────────────────
def ensure_tables(conn) -> None:
    if "ok" in _READY:
        return
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{REQ}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{REQ} (
                REQ_ID          INT IDENTITY(1,1) CONSTRAINT PK_{REQ} PRIMARY KEY,
                MODULE          NVARCHAR(40)   NOT NULL,   -- Settings › Approvals module key
                STATUS          NVARCHAR(16)   NOT NULL,   -- PARKED APPLIED RETURNED REJECTED WITHDRAWN
                TITLE           NVARCHAR(400)  NULL,       -- what it changes, in a few words
                REMARKS         NVARCHAR(1000) NULL,
                SOURCE          NVARCHAR(16)   NOT NULL,   -- PAGE | UPLOAD
                SUMMARY         NVARCHAR(MAX)  NULL,       -- JSON: the module's counts
                LINES           INT            NOT NULL,
                ITEMS           INT            NOT NULL,   -- distinct ITEMs (MAJ_CATs)
                LEVELS          NVARCHAR(MAX)  NULL,       -- JSON: the engine's entries at submit
                LEVEL_DONE      INT            NOT NULL CONSTRAINT DF_{REQ}_LDONE DEFAULT 0,
                DIRECT          NVARCHAR(200)  NULL,       -- written without approval: by whom / which rule
                CREATED_BY      NVARCHAR(100)  NOT NULL,
                CREATED_NAME    NVARCHAR(200)  NULL,
                CREATED_MOBILE  NVARCHAR(20)   NULL,
                CREATED_AT      DATETIME2(0)   NOT NULL,
                SUBMITTED_AT    DATETIME2(3)   NOT NULL,   -- a resend / re-route makes a new one (old mail links die)
                UPDATED_AT      DATETIME2(0)   NOT NULL,
                DECIDED_AT      DATETIME2(0)   NULL,
                DECIDED_BY      NVARCHAR(300)  NULL,
                APPLIED_AT      DATETIME2(0)   NULL,
                ROUND           INT            NOT NULL CONSTRAINT DF_{REQ}_ROUND DEFAULT 1)
            CREATE INDEX IX_{REQ}_MODULE ON dbo.{REQ} (MODULE, STATUS)
        END
        IF OBJECT_ID('dbo.{LINE}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{LINE} (
                ID          BIGINT IDENTITY(1,1) CONSTRAINT PK_{LINE} PRIMARY KEY,
                REQ_ID      INT            NOT NULL,
                LINE_KEY    NVARCHAR(200)  NOT NULL,   -- one open request per key (a VAR_ART …)
                ITEM        NVARCHAR(200)  NOT NULL,   -- what a data scope approves (a MAJ_CAT …)
                DATA        NVARCHAR(MAX)  NOT NULL,   -- the module's JSON
                WRITTEN_AT  DATETIME2(0)   NULL,
                WRITTEN_BY  NVARCHAR(400)  NULL,       -- the approvers whose parts held it
                RESULT      NVARCHAR(400)  NULL)       -- the module's save that wrote it
            CREATE INDEX IX_{LINE}_REQ ON dbo.{LINE} (REQ_ID)
            CREATE INDEX IX_{LINE}_KEY ON dbo.{LINE} (LINE_KEY)
        END
        IF OBJECT_ID('dbo.{LOG}', 'U') IS NULL
            CREATE TABLE dbo.{LOG} (
                ID        BIGINT IDENTITY(1,1) CONSTRAINT PK_{LOG} PRIMARY KEY,
                REQ_ID    INT            NOT NULL,
                LEVEL     INT            NULL,
                ACTION    NVARCHAR(16)   NOT NULL,  -- SUBMIT RESUBMIT NO_APPROVAL APPROVE RETURN REJECT WITHDRAW APPLY REROUTE
                BY_USER   NVARCHAR(100)  NOT NULL,
                BY_NAME   NVARCHAR(200)  NULL,
                BY_MOBILE NVARCHAR(20)   NULL,
                AT        DATETIME2(3)   NOT NULL,
                PART      NVARCHAR(MAX)  NULL,      -- APPROVE: JSON list of the ITEMs approved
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
    _READY.add("ok")


def ready_tables(engine, c) -> None:
    """The request tables and the Settings › Approvals tables (with the module's older levels moved over), made
    in their own commit before a request's transaction. A refused first submit rolls its transaction back, and
    tables made in it would be gone while _READY still says made — every later submit then failed with
    "Invalid object name 'ARS_APPROVAL_REQUEST'" until the backend restarted (a database without them yet)."""
    from app.services.approvals import store
    if "ok" in _READY and c.KEY in store._READY:
        return
    with engine.begin() as conn:
        ensure_tables(conn)
        store.ready(conn, c)


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT 1 FROM sys.tables WHERE name = :n"), {"n": name}).fetchone())


def _at(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d %H:%M:%S") if v is not None and hasattr(v, "strftime") else (str(v) if v else None)


def _req(conn, req_id: int, c=None, lock: bool = False) -> Dict[str, Any]:
    if not _exists(conn, REQ):
        raise ValueError(f"Request {req_id} not found.")
    r = conn.execute(text(f"SELECT * FROM [{REQ}] {'WITH (UPDLOCK, ROWLOCK)' if lock else ''} WHERE REQ_ID = :r"),
                     {"r": int(req_id)}).mappings().first()
    if not r or (c is not None and r["MODULE"] != c.KEY):
        raise ValueError(f"Request {req_id} not found" + (f" in {c.NAME}." if c is not None else "."))
    return dict(r)


def _log(conn, req_id: int, action: str, user: str, name: Optional[str], mobile: str = "", level: Optional[int] = None,
         comment: Optional[str] = None, part: Optional[List[str]] = None, at=None) -> None:
    conn.execute(text(f"""INSERT INTO [{LOG}] (REQ_ID, LEVEL, ACTION, BY_USER, BY_NAME, BY_MOBILE, AT, PART, COMMENT)
        VALUES (:r, :l, :a, :u, :n, :m, :at, :p, :c)"""),
                 {"r": req_id, "l": level, "a": action, "u": user, "n": name, "m": mobile_key(mobile) or None,
                  "at": at or now_ist(), "p": json.dumps(part) if part is not None else None,
                  "c": (comment or None) and str(comment)[:1000]})


def _lines(conn, req_id: int, data: bool = True) -> List[Dict[str, Any]]:
    """The request's lines; data=False skips DATA (DATA = {}) — lists and rights need only ITEM / WRITTEN_AT, and a
    Manual Entry line's DATA holds up to 20,000 rows."""
    if not data:
        return [{**dict(x), "DATA": {}} for x in conn.execute(text(
            f"SELECT ID, LINE_KEY, ITEM, WRITTEN_AT, WRITTEN_BY, RESULT FROM [{LINE}] WHERE REQ_ID = :r ORDER BY ITEM, ID"),
            {"r": req_id}).mappings().all()]
    return [{**dict(x), "DATA": json.loads(x["DATA"] or "{}")} for x in conn.execute(text(
        f"SELECT ID, LINE_KEY, ITEM, DATA, WRITTEN_AT, WRITTEN_BY, RESULT FROM [{LINE}] WHERE REQ_ID = :r ORDER BY ITEM, ID"),
        {"r": req_id}).mappings().all()]


def _open(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [x for x in lines if not x.get("WRITTEN_AT")]


def items_of(lines: List[Dict[str, Any]]) -> List[str]:
    out: Dict[str, str] = {}
    for x in lines:
        out.setdefault(str(x["ITEM"]).upper(), x["ITEM"])
    return list(out.values())


def _approvals(conn, r: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The approvals of this submission: [{BY_USER, BY_NAME, BY_MOBILE, LEVEL, AT, PART}]."""
    rows = conn.execute(text(f"""SELECT BY_USER, BY_NAME, BY_MOBILE, LEVEL, AT, PART FROM [{LOG}]
        WHERE REQ_ID = :r AND ACTION = 'APPROVE' AND AT >= :since ORDER BY AT, ID"""),
                        {"r": r["REQ_ID"], "since": r["SUBMITTED_AT"]}).mappings().all()
    return [{**dict(x), "PART": json.loads(x["PART"] or "[]"), "AT": _at(x["AT"])} for x in rows]


def _by_label(x: Dict[str, Any]) -> str:
    return f"{x.get('BY_NAME') or x['BY_USER']}" + (f" ({x['BY_MOBILE']})" if x.get("BY_MOBILE") else "")


def _persons(c, approvals: List[Dict[str, Any]]) -> List[Tuple[Person, Optional[int]]]:
    """[(person, level logged)] of these approvals — what the engines judge."""
    if not approvals:
        return []
    found = c.people_by(mobiles=[x["BY_MOBILE"] for x in approvals if x.get("BY_MOBILE")],
                        usernames=[x["BY_USER"] for x in approvals if not x.get("BY_MOBILE")])
    out = []
    for x in approvals:
        p = found.get(mobile_key(x["BY_MOBILE"])) if x.get("BY_MOBILE") else next(
            (q for q in found.values() if q["USERNAME"].lower() == str(x["BY_USER"]).lower()), None)
        if p:
            out.append((p, x.get("LEVEL")))
    return out


# ── the route ────────────────────────────────────────────────────────────────
def _entries(r: Dict[str, Any]) -> List[Dict[str, Any]]:
    return json.loads(r.get("LEVELS") or "[]")


def _entry(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    es, done = _entries(r), int(r.get("LEVEL_DONE") or 0)
    return es[done] if r["STATUS"] == "PARKED" and done < len(es) else None


def _me(entry: Optional[Dict[str, Any]], user: str, mobile: str = "") -> Optional[Dict[str, Any]]:
    mk = mobile_key(mobile)
    return next((a for a in (entry or {}).get("APPROVERS") or []
                 if (mk and a["MOBILE"] == mk) or a["USERNAME"].lower() == str(user or "").strip().lower()), None)


def waiting_text(entry: Optional[Dict[str, Any]]) -> Optional[str]:
    from app.services.approvals import engines
    return engines.waiting(entry) if entry else None


def _left(c, entry: Dict[str, Any], done: List[Tuple[Person, Optional[int]]], items: List[str]) -> Dict[str, list]:
    from app.services.approvals import engines
    return engines.left(entry, done, engines.Ctx(c, items))


def _todo(c, entry: Dict[str, Any], done: List[Tuple[Person, Optional[int]]], items: List[str], mine: List[str],
          level: Optional[int]) -> List[str]:
    """The ITEMs of the person's part their approval still counts for at this entry."""
    if entry.get("ALL"):
        from app.services.approvals.engines.base import Ctx, held_by
        held = held_by(done, Ctx(c, items), level)
        return [m for m in mine if m not in held]
    left = set(_left(c, entry, done, items)["ITEMS"])
    return [m for m in mine if m in left]


def route(conn, c, prep: Dict[str, Any], user: str, mobile: str = "", roles: Iterable[str] = ()) -> Dict[str, Any]:
    """Who approves a prepared change now (Settings › Approvals): {DIRECT, NOTE?, TOP_APPROVER} written at once,
    or {ENTRIES, WAITING, WHY, APPROVERS (LABEL, LEVEL, PART_TEXT, MCS, WHOLE, ENTRY)}; both with RULE / SET_TEXT /
    ENGINE_NAME. Refused (ValueError) in plain words."""
    from app.services.approvals import engines, flow
    items = items_of(prep["LINES"])
    rt = flow.route(conn, c, prep["FACTS"], items, user, mobile, roles)
    row, s = rt.pop("ROW", None), rt.pop("SET", None)
    out: Dict[str, Any] = {"DIRECT": None, **rt}
    if row:
        out["RULE"] = flow.row_text(c, row)
        out["ENGINE_NAME"] = engines.ENGINES[row["ENGINE"]].NAME if row["ENGINE"] in engines.ENGINES else row["ENGINE"]
    if s:
        out["SET_TEXT"] = f"{s['CODE']} · {s['NAME']}"
    if rt.get("DIRECT"):
        out["TOP_APPROVER"] = str(rt["DIRECT"]).startswith("the top-level approver")
        return out
    found = c.people({a["MOBILE"] for e in rt["ENTRIES"] for a in e.get("APPROVERS") or []})
    for i, e in enumerate(rt["ENTRIES"]):
        for a in e.get("APPROVERS") or []:
            a["PART_TEXT"], a["MCS"], a["ENTRY"] = a.get("PART"), c.part(found.get(a["MOBILE"]), items), i
    out["WAITING"] = " → then ".join(engines.waiting(e) for e in rt["ENTRIES"])
    out["WHY"] = rt["ENTRIES"][0].get("WHY") or []
    out["APPROVERS"] = [a for e in rt["ENTRIES"] for a in e.get("APPROVERS") or []]
    return out


# ── who may decide now ───────────────────────────────────────────────────────
def can_decide(c, r: Dict[str, Any], items: List[str], user: str, roles: Iterable[str], mobile: str,
               p: Optional[Person], action: str = "APPROVE", approvals: List[Dict[str, Any]] = (),
               done: Optional[List[Tuple[Person, Optional[int]]]] = None) -> Tuple[bool, str, List[str]]:
    """(can, why not, the ITEMs they decide) at the entry the request waits at — items = what is not written yet.
    The module's Approve right is checked by the caller."""
    rid = r["REQ_ID"]
    if r["STATUS"] != "PARKED":
        closer = f" by {r['DECIDED_BY']}" if r.get("DECIDED_BY") else ""
        when = f" on {_at(r['DECIDED_AT'])}" if r.get("DECIDED_AT") else ""
        return False, f"REQ-{rid} is {STATUS_TEXT.get(r['STATUS'], r['STATUS']).lower()}{closer}{when}.", []
    if str(r["CREATED_BY"]).lower() == str(user or "").strip().lower() or \
            (mobile and r.get("CREATED_MOBILE") and mobile_key(mobile) == r["CREATED_MOBILE"]):
        return False, "You made this request — someone else approves it.", []
    if is_admin(roles):
        return True, "", list(items)
    entry = _entry(r)
    if not entry:
        return False, f"REQ-{rid} is not waiting for an approval.", []
    me = _me(entry, user, mobile)
    if not me:
        es = _entries(r)
        at = next((i for i, e in enumerate(es) if _me(e, user, mobile)), None)
        if at is not None and at > int(r.get("LEVEL_DONE") or 0):
            return False, f"REQ-{rid} waits for {waiting_text(entry)} first — your level comes after it.", []
        if at is not None:
            return False, f"Your level approved REQ-{rid} already — it waits for {waiting_text(entry)}.", []
        return False, f"You are not an approver of REQ-{rid} — it waits for {waiting_text(entry)}.", []
    w = c.why_not(p, items, r["CREATED_BY"], r.get("CREATED_MOBILE") or "")
    if w:
        if p and p["ACTIVE"] and p["CAN_APPROVE"] and not c.part(p, items):
            return False, (f"Nothing of REQ-{rid} still waiting is in your data scope — {c.part_text(items)} waits for "
                           f"{waiting_text(entry)}."), []
        return False, f"You cannot decide REQ-{rid}: {w}.", []
    mine = c.part(p, items)
    if action != "APPROVE":
        return True, "", mine
    todo = _todo(c, entry, _persons(c, list(approvals)) if done is None else done, items, mine, me.get("LEVEL"))
    if not todo:
        by = [x for x in approvals if {m.upper() for m in x["PART"]} & {m.upper() for m in mine}]
        txt = ", ".join(f"{_by_label(x)} on {x['AT']}" for x in by[:2]) or "another approver"
        return False, f"Your part of REQ-{rid} is approved already — by {txt}; it waits for the others.", []
    return True, "", todo


def may_decide(conn, c, r: Dict[str, Any], user: str, roles: Iterable[str], mobile: str = "",
               action: str = "APPROVE") -> Tuple[bool, str, List[str]]:
    items = items_of(_open(_lines(conn, r["REQ_ID"], data=False)))
    approvals = _approvals(conn, r) if r["STATUS"] == "PARKED" else []
    p = None if is_admin(roles) else c.person(user, mobile)
    return can_decide(c, r, items, user, roles, mobile, p, action, approvals)


# ── submit / resend ──────────────────────────────────────────────────────────
def _busy(conn, c, keys: Iterable[str], exclude: Optional[int] = None) -> List[Tuple[str, int]]:
    """Keys already waiting (not written) in another open request of this module."""
    want = {str(k).upper() for k in keys}
    if not want or not _exists(conn, REQ):
        return []
    rows = conn.execute(text(f"""SELECT l.LINE_KEY, l.REQ_ID FROM [{LINE}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
        WHERE r.MODULE = :m AND r.STATUS = 'PARKED' AND l.WRITTEN_AT IS NULL"""), {"m": c.KEY}).fetchall()
    return [(k, rid) for k, rid in rows if str(k).upper() in want and rid != exclude]


def waiting_keys(conn, c) -> Dict[str, int]:
    """{KEY: REQ_ID} of every key waiting for approval — the module's page marks them."""
    if not _exists(conn, REQ):
        return {}
    return {k: rid for k, rid in conn.execute(text(f"""SELECT l.LINE_KEY, l.REQ_ID FROM [{LINE}] l
        JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID WHERE r.MODULE = :m AND r.STATUS = 'PARKED' AND l.WRITTEN_AT IS NULL"""),
        {"m": c.KEY}).fetchall()}


def _prepare(engine, c, payload: Dict[str, Any], user: str, scope) -> Dict[str, Any]:
    with engine.connect() as conn:
        prep = c.prepare(conn, payload, user, scope)
    if not prep["LINES"]:
        raise Refused("Nothing changes — these values are already saved.")
    return prep


def _put_lines(conn, req_id: int, prep: Dict[str, Any]) -> None:
    conn.execute(text(f"INSERT INTO [{LINE}] (REQ_ID, LINE_KEY, ITEM, DATA) VALUES (:r, :k, :i, :d)"),
                 [{"r": req_id, "k": str(x["KEY"])[:200], "i": str(x["ITEM"])[:200], "d": json.dumps(x["DATA"], default=str)}
                  for x in prep["LINES"]])


def _busy_error(busy: List[Tuple[str, int]], c) -> None:
    raise Refused("Already waiting for approval in another request: "
                  + "; ".join(f"{k} (REQ-{rid})" for k, rid in busy[:8]) + (f" (+{len(busy) - 8} more)" if len(busy) > 8 else "")
                  + " — wait for it, or its maker withdraws it.")


def _direct_or_wait(conn, c, r: Dict[str, Any], rt: Dict[str, Any], user: str, name: Optional[str], mobile: str,
                    event: str = "SUBMIT", comment: Optional[str] = None):
    rid = r["REQ_ID"]
    if rt["DIRECT"]:
        why = rt.get("NOTE") or f"made by {rt['DIRECT']} — no approval needed"
        _log(conn, rid, "NO_APPROVAL", user, name, mobile, comment=why)
        applied = _apply(conn, c, r, rt.get("NOTE") or f"no approval needed — made by {rt['DIRECT']}", user, name, mobile)
        events = [{"EVENT": "APPLY", "REQ_ID": rid, "BY": name or user, "COMMENT": why, "INFO": applied, "DIRECT": rt["DIRECT"]}]
        if rt.get("TOP_APPROVER"):
            events.append({"EVENT": "TOP_DIRECT", "REQ_ID": rid, "BY": name or user, "COMMENT": why})
        return applied, events
    return None, [{"EVENT": event, "REQ_ID": rid, "BY": name or user, "COMMENT": comment}]


def submit(engine, c, payload: Dict[str, Any], user: str, name: Optional[str], mobile: str = "",
           roles: Iterable[str] = (), scope=None, source: str = "PAGE") -> Dict[str, Any]:
    """A save of the module as a request: checked exactly as the save (nothing written), then parked for
    approval, or written at once for an admin / the set's top-level approver / a No approval row."""
    from app.services.approvals import request_mail as mail
    if not mobile:
        mobile = (c.person(user) or {}).get("MOBILE", "")
    prep = _prepare(engine, c, payload, user, scope)
    rmk = str(payload.get("remarks") or "").strip()
    src = "UPLOAD" if str(source or "").upper() == "UPLOAD" else "PAGE"
    ready_tables(engine, c)   # own commit: a refused first submit rolls back, and tables made in it would be gone
    with engine.begin() as conn:
        ensure_tables(conn)
        busy = _busy(conn, c, [x["KEY"] for x in prep["LINES"]])
        if busy:
            _busy_error(busy, c)
        rt = route(conn, c, prep, user, mobile, roles)
        at = now_ist()
        req_id = int(conn.execute(text(f"""
            INSERT INTO [{REQ}] (MODULE, STATUS, TITLE, REMARKS, SOURCE, SUMMARY, LINES, ITEMS, LEVELS, LEVEL_DONE, DIRECT,
                                 CREATED_BY, CREATED_NAME, CREATED_MOBILE, CREATED_AT, SUBMITTED_AT, UPDATED_AT)
            OUTPUT INSERTED.REQ_ID
            VALUES (:m, 'PARKED', :t, :rm, :src, :sm, :n, :ni, :lv, 0, :direct, :u, :nm, :mob, :at0, :at, :at0)"""),
            {"m": c.KEY, "t": str(prep.get("TITLE") or "")[:400], "rm": rmk[:1000] or None, "src": src,
             "sm": json.dumps(prep.get("SUMMARY") or {}, default=str), "n": len(prep["LINES"]),
             "ni": len(items_of(prep["LINES"])), "lv": json.dumps(rt.get("ENTRIES") or []), "direct": rt["DIRECT"],
             "u": user, "nm": name, "mob": mobile_key(mobile) or None, "at0": at.replace(microsecond=0), "at": at}).scalar())
        _put_lines(conn, req_id, prep)
        _log(conn, req_id, "SUBMIT", user, name, mobile, comment=rmk, at=at)
        applied, events = _direct_or_wait(conn, c, _req(conn, req_id), rt, user, name, mobile)
        out = request_detail(conn, c, req_id, user, roles, mobile)
    mail.emit(engine, c, events)
    if applied:
        out["applied"] = applied
    return out


def resubmit(engine, c, req_id: int, user: str, name: Optional[str], mobile: str = "", roles: Iterable[str] = (),
             scope=None, reply: str = "") -> Dict[str, Any]:
    """Send a RETURNED request back as it is (what is not written yet) — the same REQ number, the next
    ROUND; checked again as a new submit, the approvers worked out again, old mail links dead. A reply to
    the approver is required. To correct it, the maker withdraws it and makes a new one."""
    from app.services.approvals import request_mail as mail
    reply = str(reply or "").strip()
    if len(reply) < 3:
        raise Refused("Write a reply to the approver — what you checked, or why it is right as it is.")
    if not mobile:
        mobile = (c.person(user) or {}).get("MOBILE", "")
    with engine.connect() as conn:
        r = _req(conn, req_id, c)
        if str(r["CREATED_BY"]).lower() != str(user).lower() or r["STATUS"] != "RETURNED":
            raise Refused("Only the maker resends a request that was returned to them.")
        payload = c.payload_of(_open(_lines(conn, req_id)), r)
    prep = _prepare(engine, c, payload, user, scope)
    with engine.begin() as conn:
        r = _req(conn, req_id, c, lock=True)
        if r["STATUS"] != "RETURNED":
            raise Refused(f"REQ-{req_id} is {STATUS_TEXT.get(r['STATUS'], r['STATUS']).lower()} — it cannot be resent.")
        busy = _busy(conn, c, [x["KEY"] for x in prep["LINES"]], exclude=req_id)
        if busy:
            _busy_error(busy, c)
        rt = route(conn, c, prep, user, mobile, roles)
        at = now_ist()
        conn.execute(text(f"DELETE FROM [{LINE}] WHERE REQ_ID = :r AND WRITTEN_AT IS NULL"), {"r": req_id})
        _put_lines(conn, req_id, prep)
        n, ni = conn.execute(text(f"SELECT COUNT(*), COUNT(DISTINCT ITEM) FROM [{LINE}] WHERE REQ_ID = :r"), {"r": req_id}).fetchone()
        conn.execute(text(f"""UPDATE [{REQ}] SET STATUS = 'PARKED', TITLE = :t, SUMMARY = :sm, LINES = :n, ITEMS = :ni,
            LEVELS = :lv, LEVEL_DONE = 0, DIRECT = :direct, SUBMITTED_AT = :at, UPDATED_AT = :at0, DECIDED_AT = NULL,
            DECIDED_BY = NULL, ROUND = ROUND + 1 WHERE REQ_ID = :r"""),
            {"t": str(prep.get("TITLE") or "")[:400], "sm": json.dumps(prep.get("SUMMARY") or {}, default=str), "n": int(n),
             "ni": int(ni), "lv": json.dumps(rt.get("ENTRIES") or []), "direct": rt["DIRECT"], "at": at,
             "at0": at.replace(microsecond=0), "r": req_id})
        _log(conn, req_id, "RESUBMIT", user, name, mobile, comment=reply, at=at)
        applied, events = _direct_or_wait(conn, c, _req(conn, req_id), rt, user, name, mobile, "RESUBMIT", reply)
        out = request_detail(conn, c, req_id, user, roles, mobile)
    mail.emit(engine, c, events)
    if applied:
        out["applied"] = applied
    return out


# ── writing ──────────────────────────────────────────────────────────────────
def _apply(conn, c, r: Dict[str, Any], approved_by: str, user: str, name: Optional[str], mobile: str = "",
           items: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Write the lines not written yet — of these ITEMs or all — through the module (in this transaction);
    they get WRITTEN_AT / WRITTEN_BY / RESULT, the request is APPLIED when none is left. ValueError (from the
    module: out of date …) = nothing written, the caller's transaction rolls back."""
    rid = r["REQ_ID"]
    every = _open(_lines(conn, rid))
    want = {m.upper() for m in items} if items is not None else None
    lines = [x for x in every if want is None or str(x["ITEM"]).upper() in want]
    if not lines:
        raise ValueError(f"REQ-{rid}: nothing of it is left to write.")
    try:
        out = c.write(conn, r, lines, approved_by) or {}
    except ValueError as e:
        raise ValueError(f"REQ-{rid} cannot be written now: {e} — return it to the maker.")
    at = now_ist().replace(microsecond=0)
    ids = [x["ID"] for x in lines]
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        conn.execute(text(f"UPDATE [{LINE}] SET WRITTEN_AT = :at, WRITTEN_BY = :by, RESULT = :res "
                          f"WHERE ID IN ({', '.join(str(int(x)) for x in chunk)})"),
                     {"at": at, "by": approved_by[:400], "res": str(out.get("RESULT") or out.get("change_id") or "")[:400] or None})
    done_items = items_of(lines)
    left = items_of([x for x in every if x["ID"] not in set(ids)])
    if left:
        conn.execute(text(f"UPDATE [{REQ}] SET UPDATED_AT = :at WHERE REQ_ID = :r"), {"at": at, "r": rid})
    else:
        conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'APPLIED', APPLIED_AT = :at, DECIDED_AT = :at, UPDATED_AT = :at "
                          f"WHERE REQ_ID = :r"), {"at": at, "r": rid})
    _log(conn, rid, "APPLY", user, name, mobile,
         comment=(f"{', '.join(done_items)}: " if items is not None else "") + (c.written_text(out) or "written")
         + (f" — waiting: {', '.join(left)}" if left else ""))
    return {**out, "ITEMS": done_items, "LEFT": left, "LINES": len(lines)}


def _apply_by(conn, c, r, ready: List[str], approvals: List[Dict[str, Any]], me: str, mine: List[str],
              user: str, name: Optional[str], mobile: str) -> Dict[str, Any]:
    """Write these ITEMs, each with the approvers whose parts held it as WRITTEN_BY (one write per group)."""
    groups: Dict[Tuple[str, ...], List[str]] = {}
    mine_u = {m.upper() for m in mine}
    for m in ready:
        who = [_by_label(x) for x in approvals if m.upper() in {p.upper() for p in x["PART"]}]
        groups.setdefault(tuple(dict.fromkeys(who + ([me] if m.upper() in mine_u else []))) or (me,), []).append(m)
    out: Dict[str, Any] = {}
    for who, its in groups.items():
        one = _apply(conn, c, r, ", ".join(who)[:400], user, name, mobile, items=its)
        for k, v in one.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = out.get(k, 0) + v
            elif k == "ITEMS":
                out[k] = out.get(k, []) + list(v)
            else:
                out[k] = v
    return out


# ── decisions ────────────────────────────────────────────────────────────────
def decide(engine, c, user: str, name: Optional[str], roles: Iterable[str], req_id: int, action: str,
           comment: str = "", mobile: str = "") -> Dict[str, Any]:
    """APPROVE the user's part at the entry the request waits at (an ITEM nothing more is needed for is
    written at once, at the last entry; an earlier entry, once done, moves the request on); RETURN / REJECT
    what is not written yet (comment required). An admin's approval writes every ITEM left."""
    from app.services.approvals import request_mail as mail
    action = str(action or "").upper()
    if action not in ("APPROVE", "RETURN", "REJECT"):
        raise ValueError("Action must be APPROVE, RETURN or REJECT.")
    comment = str(comment or "").strip()
    if action != "APPROVE" and not comment:
        raise ValueError("Say why in the comment — the maker reads it.")
    with engine.begin() as conn:
        r = _req(conn, req_id, c, lock=True)
        items = items_of(_open(_lines(conn, req_id, data=False)))
        approvals = _approvals(conn, r) if r["STATUS"] == "PARKED" else []
        admin = is_admin(roles)
        p = None if admin else c.person(user, mobile)
        done = _persons(c, approvals)
        ok, why, mine = can_decide(c, r, items, user, roles, mobile, p, action, approvals, done)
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
            note = (f"part: {c.part_text(mine)}" if len(mine) < len(items) else "") + (f" — {comment}" if comment else "")
            _log(conn, req_id, "APPROVE", user, name, mobile, lvl, note.strip(" —") or None, mine, at=at)
            last = admin or step >= len(entries) - 1
            left = {"ITEMS": [], "LEVELS": []} if admin else _left(c, entry, done + [(p, lvl)], items)
            ready = [m for m in items if m not in set(left["ITEMS"])]
            info = {"part": c.part_text(mine), "left": left["ITEMS"],
                    "levels": [f"level {x['LEVEL']} ({x['NAME']})" for x in left["LEVELS"]]}
            if last and ready:
                applied = _apply_by(conn, c, r, ready, approvals, me, mine, user, name, mobile)
                if applied["LEFT"]:
                    events.append({**base, "EVENT": "APPROVE_PART", "INFO": {**applied, **info, "left": applied["LEFT"]}})
                else:
                    conn.execute(text(f"UPDATE [{REQ}] SET DECIDED_BY = :by, LEVEL_DONE = :d WHERE REQ_ID = :r"),
                                 {"by": me[:300], "d": len(entries), "r": req_id})
                    events.append({**base, "EVENT": "APPLY", "INFO": applied})
            elif not last and not left["ITEMS"] and not left["LEVELS"]:
                conn.execute(text(f"UPDATE [{REQ}] SET LEVEL_DONE = :d, UPDATED_AT = :at WHERE REQ_ID = :r"),
                             {"d": step + 1, "at": at.replace(microsecond=0), "r": req_id})
                events.append({**base, "EVENT": "NEXT_LEVEL", "INFO": {**info, "next": waiting_text(entries[step + 1])}})
            else:
                conn.execute(text(f"UPDATE [{REQ}] SET UPDATED_AT = :at WHERE REQ_ID = :r"),
                             {"at": at.replace(microsecond=0), "r": req_id})
                events.append({**base, "EVENT": "APPROVE_PART", "INFO": info})
        out = request_detail(conn, c, req_id, user, roles, mobile)
    mail.emit(engine, c, events)
    if applied:
        out["applied"] = applied
    return out


def withdraw(engine, c, user: str, name: Optional[str], req_id: int, mobile: str = "") -> Dict[str, Any]:
    from app.services.approvals import request_mail as mail
    with engine.begin() as conn:
        r = _req(conn, req_id, c, lock=True)
        if str(r["CREATED_BY"]).lower() != str(user).lower() or r["STATUS"] not in ("PARKED", "RETURNED"):
            raise ValueError("Only the maker withdraws a request that waits for approval or was returned.")
        at = now_ist().replace(microsecond=0)
        me = f"{name or user}" + (f" ({mobile_key(mobile)})" if mobile_key(mobile) else "")
        conn.execute(text(f"UPDATE [{REQ}] SET STATUS = 'WITHDRAWN', DECIDED_AT = :at, DECIDED_BY = :by, UPDATED_AT = :at "
                          f"WHERE REQ_ID = :r"), {"at": at, "by": me[:300], "r": req_id})
        _log(conn, req_id, "WITHDRAW", user, name, mobile)
        out = request_detail(conn, c, req_id, user)
    if r["STATUS"] == "PARKED":
        mail.emit(engine, c, [{"EVENT": "WITHDRAW", "REQ_ID": req_id, "BY": name or user}])
    return out


def reroute(engine, c, user: str, name: Optional[str], req_id: int, mobile: str = "") -> Dict[str, Any]:
    """An admin sends a waiting request to TODAY's approval settings: its route is worked out again for its
    maker on what is not written yet, approvals start again (old mail links stop), the new approvers are
    mailed. A change that today needs no approval is not written here — the maker withdraws and submits it."""
    from app.services.approvals import request_mail as mail
    with engine.begin() as conn:
        r = _req(conn, req_id, c, lock=True)
        if r["STATUS"] != "PARKED":
            raise ValueError(f"REQ-{req_id} is not waiting for approval.")
        lines = _open(_lines(conn, req_id))
        maker = c.person(r["CREATED_BY"], r.get("CREATED_MOBILE") or "") or {}
        prep = {"LINES": [{"KEY": x["LINE_KEY"], "ITEM": x["ITEM"], "DATA": x["DATA"]} for x in lines],
                "FACTS": c.facts_of([x["DATA"] for x in lines], [x["ITEM"] for x in lines])}
        rt = route(conn, c, prep, r["CREATED_BY"], maker.get("MOBILE") or r.get("CREATED_MOBILE") or "", maker.get("ROLES") or [])
        if rt.get("DIRECT"):
            raise ValueError(f"Under today's settings REQ-{req_id} needs no approval ("
                             + (rt.get("NOTE") or f"made by {rt['DIRECT']}") + ") — ask the maker to withdraw it and submit it again.")
        at = now_ist()
        conn.execute(text(f"UPDATE [{REQ}] SET LEVELS = :lv, LEVEL_DONE = 0, SUBMITTED_AT = :at, UPDATED_AT = :at0 WHERE REQ_ID = :r"),
                     {"lv": json.dumps(rt["ENTRIES"]), "at": at, "at0": at.replace(microsecond=0), "r": req_id})
        first = rt["ENTRIES"][0]
        _log(conn, req_id, "REROUTE", user, name, mobile, at=at,
             comment=f"sent to today's approval settings: set {first.get('SET_CODE')} · {first.get('ENGINE_NAME')} "
                     f"(row {first.get('ROW')}) — approvals start again")
        out = request_detail(conn, c, req_id)
    mail.emit(engine, c, [{"EVENT": "SUBMIT", "REQ_ID": req_id, "BY": name or user,
                           "COMMENT": "re-routed by an admin to today's approval settings"}])
    return out


# ── reads ────────────────────────────────────────────────────────────────────
def _route_text(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    e = entries[0] if entries else {}
    return {"ENGINE_NAME": e.get("ENGINE_NAME"),
            "SET_TEXT": f"{e['SET_CODE']} · {e.get('SET_NAME') or ''}" if e.get("SET_CODE") else None,
            "RULE": f"row {e['ROW']} ({e.get('RULE')})" if e.get("ROW") else None}


def _row_out(c, r: Dict[str, Any]) -> Dict[str, Any]:
    es, cur = _entries(r), _entry(r)
    return {"REQ_ID": r["REQ_ID"], "MODULE": r["MODULE"], "STATUS": r["STATUS"], "STATUS_TEXT": STATUS_TEXT.get(r["STATUS"], r["STATUS"]),
            "TITLE": r.get("TITLE"), "SOURCE": r["SOURCE"], "LINES": r["LINES"], "ITEMS": r["ITEMS"],
            "SUMMARY": json.loads(r.get("SUMMARY") or "{}"), "REMARKS": r.get("REMARKS"), "DIRECT": r.get("DIRECT"),
            "CREATED_BY": r["CREATED_BY"], "CREATED_NAME": r.get("CREATED_NAME"), "SUBMITTED_AT": _at(r["SUBMITTED_AT"]),
            "UPDATED_AT": _at(r.get("UPDATED_AT")), "DECIDED_AT": _at(r.get("DECIDED_AT")), "DECIDED_BY": r.get("DECIDED_BY"),
            "APPLIED_AT": _at(r.get("APPLIED_AT")), "ROUND": int(r.get("ROUND") or 1),
            "STEP": int(r.get("LEVEL_DONE") or 0) + 1 if cur and len(es) > 1 else None, "STEPS": len(es) if len(es) > 1 else None,
            "WHY": (es[0].get("WHY") or []) if es else [], "WAITING_FOR": waiting_text(cur), **_route_text(es),
            "APPROVERS": [{k: a.get(k) for k in ("LABEL", "LEVEL", "PART_TEXT", "WHOLE")}
                          for a in (cur or (es[0] if es else {})).get("APPROVERS") or []]}


def list_requests(conn, c, user: str, roles: Iterable[str] = (), mobile: str = "", box: str = "mine",
                  has_right: bool = True, limit: int = 300) -> List[Dict[str, Any]]:
    """mine = the user's requests; approve = waiting ones the user can approve now; all = the latest of everyone."""
    if not _exists(conn, REQ):
        return []
    box = str(box or "mine").lower()
    where, params = "WHERE MODULE = :m", {"m": c.KEY}
    if box == "mine":
        where, params["u"] = where + " AND CREATED_BY = :u", user
    elif box == "approve":
        if not has_right and not is_admin(roles):
            return []
        where += " AND STATUS = 'PARKED'"
    rows = [dict(x) for x in conn.execute(text(f"SELECT TOP ({int(limit)}) * FROM [{REQ}] {where} ORDER BY REQ_ID DESC"),
                                          params).mappings().all()]
    p = None if is_admin(roles) or box != "approve" else c.person(user, mobile)
    out = []
    for r in rows:
        row = _row_out(c, r)
        if r["STATUS"] in ("PARKED", "RETURNED"):
            lines = _lines(conn, r["REQ_ID"], data=False)
            items = items_of(_open(lines))
            approvals = _approvals(conn, r)
            row["LEFT"] = items
            row["WRITTEN"] = items_of([x for x in lines if x.get("WRITTEN_AT")])
            row["APPROVED_BY"] = [{"BY": _by_label(x), "PART": c.part_text(x["PART"]), "AT": x["AT"]} for x in approvals]
            if box == "approve":
                ok, _, todo = can_decide(c, r, items, user, roles, mobile, p, "APPROVE", approvals)
                if not ok:
                    continue
                row["YOUR_PART"] = c.part_text(todo)
        elif box == "approve":
            continue
        out.append(row)
    return out


def request_detail(conn, c, req_id: int, user: Optional[str] = None, roles: Iterable[str] = (), mobile: str = "",
                   has_right: bool = True) -> Dict[str, Any]:
    """A request with its lines (the module's view of each, written or waiting), the approvers and their parts,
    the log and the mails; for a user, whether they can decide it now and what."""
    r = _req(conn, req_id, c)
    lines = _lines(conn, req_id)
    waiting = r["STATUS"] in ("PARKED", "RETURNED")
    rows = [{**c.line_view(x["DATA"]), "ITEM": x["ITEM"], "KEY": x["LINE_KEY"], "WRITTEN": bool(x.get("WRITTEN_AT")),
             "WRITTEN_AT": _at(x.get("WRITTEN_AT")), "WRITTEN_BY": x.get("WRITTEN_BY")} for x in lines]
    items = items_of(_open(lines))
    approvals = _approvals(conn, r) if r["STATUS"] in ("PARKED", "APPLIED") else []
    written = {m.upper() for m in items_of(lines)} - {m.upper() for m in items}
    es, step = _entries(r), int(r.get("LEVEL_DONE") or 0)
    appr = []
    for i, e in enumerate(es):
        for a in e.get("APPROVERS") or []:
            a_items = a.get("MCS") or []
            mine_by = [x for x in approvals if (str(x.get("BY_MOBILE") or "") == a["MOBILE"]
                                                 or str(x["BY_USER"]).lower() == str(a.get("USERNAME") or "").lower())]
            appr.append({**{k: a.get(k) for k in ("MOBILE", "LABEL", "NAME", "LEVEL", "LEVEL_NAME", "PART_TEXT", "WHOLE")},
                         "ENTRY": i, "STEP": i + 1 if len(es) > 1 else None,
                         "WAITING": r["STATUS"] == "PARKED" and i == step, "DONE_STEP": i < step,
                         "PART_DONE": bool(a_items) and all(m.upper() in written for m in a_items),
                         "BY": ", ".join(f"{_by_label(x)} on {x['AT']}" for x in mine_by[:2]) or None})
    log = [{**dict(x), "AT": _at(x["AT"]), "PART": json.loads(x["PART"]) if x["PART"] else None}
           for x in conn.execute(text(f"SELECT ID, LEVEL, ACTION, BY_USER, BY_NAME, BY_MOBILE, AT, PART, COMMENT FROM [{LOG}] "
                                      f"WHERE REQ_ID = :r ORDER BY AT, ID"), {"r": req_id}).mappings().all()]
    mails = [{**dict(x), "AT": _at(x["AT"])} for x in conn.execute(text(
        f"SELECT ID, EVENT, SUBJECT, TO_LIST, CC_LIST, STATUS, ERROR, AT FROM [{NOTIFY}] WHERE REQ_ID = :r ORDER BY ID"),
        {"r": req_id}).mappings().all()] if _exists(conn, NOTIFY) else []
    ret = next((x for x in reversed(log) if x["ACTION"] == "RETURN"), None)
    out = {**_row_out(c, r), "lines": rows, "columns": c.line_columns(), "approvers": appr, "log": log, "mails": mails,
           "RETURNED_BY": (f"{ret['BY_NAME'] or ret['BY_USER']}" + (f" ({ret['BY_MOBILE']})" if ret["BY_MOBILE"] else "")) if ret else None,
           "RETURN_COMMENT": ret["COMMENT"] if ret else None, "RETURNED_AT": ret["AT"] if ret else None,
           "LEFT": items if waiting else [], "WRITTEN_ITEMS": [m for m in items_of(lines) if m.upper() in written],
           "APPROVED_BY": [{"BY": _by_label(x), "PART": c.part_text(x["PART"]), "AT": x["AT"]} for x in approvals],
           "MCS": items, "MODULE_NAME": c.NAME, "ITEM_NAME": c.ITEMS, "LINK": c.LINK}
    if user is not None:
        out["MINE"] = str(r["CREATED_BY"]).lower() == str(user).lower()
        out["CAN_RESEND"] = out["MINE"] and r["STATUS"] == "RETURNED"
        if not has_right and not is_admin(roles):
            out["CAN_DECIDE"], out["CAN_RETURN"], out["WHY_NOT"], out["YOUR_PART"] = \
                False, False, f"No 'Approve / return / reject' right on {c.NAME}.", None
        else:
            p = None if is_admin(roles) else c.person(user, mobile)
            done = _persons(c, approvals)
            ok, why, todo = can_decide(c, r, items, user, roles, mobile, p, "APPROVE", approvals, done)
            ok_rr, _, _ = can_decide(c, r, items, user, roles, mobile, p, "RETURN", approvals, done)
            out["CAN_DECIDE"], out["CAN_RETURN"], out["WHY_NOT"] = ok, ok_rr, why or None
            out["YOUR_PART"], out["YOUR_PART_N"] = (c.part_text(todo), len(todo)) if ok else (None, 0)
    return out


UPDATE_TEXT = {"APPROVE": "approved by one approver — the rest waits", "RETURN": "returned", "REJECT": "rejected",
               "APPLY": "approved and written", "REROUTE": "re-routed to today's approval settings"}


def inbox(conn, c, user: str, roles: Iterable[str], mobile: str, waiting: List[Dict[str, Any]], days: int = 7,
          limit: int = 30) -> List[Dict[str, Any]]:
    """The bell's items of this module: requests waiting for the user's approval; what happened to the user's own
    requests and to those the user approves (last days); for admins, changes a top-level approver wrote."""
    key = c.KEY.lower()
    items = []
    for r in waiting:
        items.append({"ID": f"{key}-wait-{r['REQ_ID']}-r{r.get('ROUND') or 1}-{len(r.get('APPROVED_BY') or [])}", "KIND": "approve",
                      "REQ_ID": r["REQ_ID"],
                      "TITLE": f"{c.NAME} REQ-{r['REQ_ID']} is waiting for your approval"
                               + (f" (resent, round {r['ROUND']})" if (r.get("ROUND") or 1) > 1 else ""),
                      "MESSAGE": f"{r.get('TITLE') or ''} · your part {r.get('YOUR_PART') or ''} · by {r.get('CREATED_NAME') or r['CREATED_BY']}"
                                 + (f" — {r['REMARKS']}" if r.get("REMARKS") else ""),
                      "AT": r["SUBMITTED_AT"], "LINK": f"{c.LINK}?tab=approve&req={r['REQ_ID']}"})
    if not _exists(conn, LOG):
        return items
    since = now_ist() - timedelta(days=days)
    mk = mobile_key(mobile)
    rows = conn.execute(text(f"""
        SELECT TOP (:n) l.ID, l.REQ_ID, l.ACTION, l.BY_USER, l.BY_NAME, l.BY_MOBILE, l.AT, l.COMMENT, r.CREATED_BY, r.LEVELS
        FROM [{LOG}] l JOIN [{REQ}] r ON r.REQ_ID = l.REQ_ID
        WHERE r.MODULE = :m AND l.AT >= :since AND l.BY_USER <> :u
          AND l.ACTION IN ('APPROVE', 'RETURN', 'REJECT', 'APPLY', 'NO_APPROVAL', 'REROUTE')
        ORDER BY l.AT DESC, l.ID DESC"""), {"m": c.KEY, "u": user, "since": since, "n": int(limit) * 4}).mappings().all()
    applied_by = {(x["REQ_ID"], str(x["BY_USER"]).lower()) for x in rows if x["ACTION"] == "APPLY"}
    for x in rows:
        if x["ACTION"] == "APPROVE" and (x["REQ_ID"], str(x["BY_USER"]).lower()) in applied_by:
            continue
        mine = str(x["CREATED_BY"]).lower() == str(user).lower()
        was_approver = any((mk and a["MOBILE"] == mk) or a["USERNAME"].lower() == str(user).lower()
                           for e in json.loads(x["LEVELS"] or "[]") for a in e.get("APPROVERS") or [])
        who = f"{x['BY_NAME'] or x['BY_USER']}" + (f" ({x['BY_MOBILE']})" if x["BY_MOBILE"] else "")
        if x["ACTION"] == "NO_APPROVAL":
            if "top-level approver" in str(x["COMMENT"] or "") and is_admin(roles):
                items.append({"ID": f"{key}-top-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                              "TITLE": f"{c.NAME} REQ-{x['REQ_ID']} written without approval",
                              "MESSAGE": f"by {who}, the top-level approver", "AT": _at(x["AT"]),
                              "LINK": f"{c.LINK}?tab=all&req={x['REQ_ID']}"})
            continue
        if x["ACTION"] == "APPLY" and str(x["BY_USER"]).lower() == str(x["CREATED_BY"]).lower():
            continue
        if mine or (was_approver and x["ACTION"] in ("APPLY", "RETURN", "REJECT")):
            part = x["ACTION"] == "APPLY" and "waiting:" in str(x["COMMENT"] or "")
            items.append({"ID": f"{key}-log-{x['ID']}", "KIND": "update", "REQ_ID": x["REQ_ID"],
                          "TITLE": f"{c.NAME} REQ-{x['REQ_ID']} " + ("part approved and written" if part else UPDATE_TEXT[x["ACTION"]]),
                          "MESSAGE": f"by {who}" + (f" — {x['COMMENT']}" if x["COMMENT"] else ""), "AT": _at(x["AT"]),
                          "LINK": f"{c.LINK}?tab={'mine' if mine else 'approve'}&req={x['REQ_ID']}"})
        if len(items) >= limit + len(waiting):
            break
    return items


def approval_requests(conn, c, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    """Every request of the module in the shape Settings › Approvals › Requests lists all modules in."""
    if not _exists(conn, REQ):
        return []
    where, p = "WHERE MODULE = :m", {"m": c.KEY, "n": int(limit)}
    if status:
        where, p["s"] = where + " AND STATUS = :s", str(status).upper()
    out = []
    for r in conn.execute(text(f"SELECT TOP (:n) * FROM [{REQ}] WITH (NOLOCK) {where} ORDER BY UPDATED_AT DESC, REQ_ID DESC"),
                          p).mappings().all():
        r = dict(r)
        es = _entries(r)
        rt = _route_text(es)
        out.append({"MODULE": c.KEY, "MODULE_NAME": c.NAME, "REF": r["REQ_ID"], "REF_TEXT": f"REQ-{r['REQ_ID']}",
                    "TITLE": (r.get("TITLE") or "") + (f" · round {r['ROUND']}" if (r.get("ROUND") or 1) > 1 else ""),
                    "MAKER": r.get("CREATED_NAME") or r["CREATED_BY"], "STATUS": r["STATUS"], "SET": rt["SET_TEXT"],
                    "ENGINE": rt["ENGINE_NAME"] or (f"No approval needed — made by {r['DIRECT']}" if r.get("DIRECT") else None),
                    "ROW": es[0].get("ROW") if es else None, "WAITING_FOR": waiting_text(_entry(r)),
                    "SUBMITTED_AT": _at(r.get("SUBMITTED_AT")), "UPDATED_AT": _at(r.get("UPDATED_AT")),
                    "LINK": f"{c.LINK}?tab={'approve' if r['STATUS'] == 'PARKED' else 'all'}&req={r['REQ_ID']}",
                    "CAN_REROUTE": r["STATUS"] == "PARKED"})
    return out


def person_label(p: Optional[Person]) -> str:
    return label(p)
