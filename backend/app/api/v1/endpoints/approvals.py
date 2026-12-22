"""
Settings › Approvals — approval sets (A, B, C …), each module's mapping rows, a test of who would
approve a change, every module's requests and the history of edits (services/approvals).

Access (page APPROVALS, view code ADMIN_APPROVALS): View = open the page, test, read the lists;
Edit = save sets and rows, delete an unused set, re-route a waiting request. ADMIN and
SUPER_ADMIN have both. The bell (GET /approvals/inbox) is every signed-in user's own items.
GET|POST /approvals/mail/decide = the review page an approver's mail link opens (no login: the signed
link names the module, the request and the person, who is checked again — approvals/mail.py).
/approvals/r/{module}/… = the requests of a module on the shared request store (approvals/requests.py —
Size A Articles): submit, route preview, lists, one request, decide, withdraw, resend, who approves,
what waits; access = the module page's own actions (View; its actions to submit; Approve to decide).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.database.session import get_data_engine, no_lock_wait
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, get_data_scope
from app.services.approvals import engines, flow, people as ap, registry, store
from app.services.rls_scope import Scope

def _remember_origin(request: Request) -> None:
    """The address users open ARS on — the link in the approval mails (when Settings › Email has no app_url).
    Not from the review page (opened from a mail reader)."""
    if "/approvals/mail/" in request.url.path:
        return
    from app.services.approvals import mail as amail
    amail.remember_origin(request.headers.get("origin") or request.headers.get("referer"))


router = APIRouter(prefix="/approvals", tags=["Approvals"], dependencies=[Depends(_remember_origin)])

PAGE = "APPROVALS"


def _admin_too(gate: RequireAccess):
    """A page gate that lets ADMIN in too (ADMIN and SUPER_ADMIN manage approvals)."""
    def check(current_user: User = Depends(get_current_user)) -> User:
        if ap.is_admin(current_user.role_codes):
            return current_user
        return gate(current_user)
    return check


VIEW = _admin_too(RequireAccess(PAGE))
EDIT = _admin_too(RequireAccess(PAGE, "EDIT"))


class LevelIn(BaseModel):
    NAME: str
    MOBILES: List[str] = []


class SetIn(BaseModel):
    SET_ID: Optional[int] = None
    CODE: str
    NAME: str
    NOTE: Optional[str] = None
    ACTIVE: bool = True
    LEVELS: List[LevelIn]


class RowIn(BaseModel):
    SCOPE: str = "*"
    WHEN_RULE: str = "ALWAYS"
    THRESHOLD: Optional[float] = None
    SET_ID: Optional[int] = None
    ENGINE: str
    FROM_LEVEL: int = 1
    ACTIVE: bool = True


class FlowsIn(BaseModel):
    rows: List[RowIn]
    note: Optional[str] = None


class TestIn(BaseModel):
    """A made-up change: the module, the maker, the scope (grid / column) and the facts its conditions read."""
    module: str
    maker_mobile: Optional[str] = ""
    SCOPE: Optional[str] = ""
    HAS_CO: bool = False             # CONT% Plan
    STORES: int = 1
    MOVE: float = 0
    CONTINUE: bool = False           # Grid Hierarchy
    MAJ_CATS: int = 1
    VAR_ARTS: int = 1                # Size A Articles
    STOCK: float = 0


def _name(u: User) -> str:
    return getattr(u, "full_name", None) or u.username


def _run(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _ready(conn) -> None:
    """Tables, and each module's older approval levels turned into sets + rows once."""
    for c in registry.connectors().values():
        store.ready(conn, c)


def _rights() -> Dict[str, str]:
    return {k: c.APPROVE_CODE for k, c in registry.connectors().items()}


# ── reads ────────────────────────────────────────────────────────────────────
@router.get("/modules", response_model=APIResponse)
def modules(current_user: User = Depends(VIEW)):
    """The modules on the engine: the conditions and scopes their rows offer."""
    out = []
    with get_data_engine().connect() as conn:
        for c in registry.connectors().values():
            scopes = c.scopes(conn) or []
            out.append({"KEY": c.KEY, "NAME": c.NAME, "LINK": c.LINK, "SCOPE_LABEL": c.SCOPE_LABEL, "SCOPE_ANY": c.SCOPE_ANY,
                        "ITEMS": c.ITEMS, "CONDITIONS": c.conditions(), "SCOPES": scopes,
                        "OFF_WITHOUT_ROWS": bool(getattr(c, "OFF_WITHOUT_ROWS", False)),
                        "SCOPE_TEXT": {v: c.scope_text(v) for v in scopes}})
    return APIResponse(success=True, data={"modules": out, "engines": engines.info()}, message=f"{len(out)} module(s)")


@router.get("/employees", response_model=APIResponse)
def employees(current_user: User = Depends(VIEW)):
    """Every user with a mobile number — to name in a level — and the modules each may approve."""
    data = ap.employees(_rights())
    return APIResponse(success=True, data=data, message=f"{len(data)} employees")


def _sets_view(conn) -> List[Dict[str, Any]]:
    sets = store.load_sets(conn)
    used = store.usage(conn)
    names = registry.names()
    staff = {p["MOBILE"]: p for p in ap.employees(_rights())}
    scope = ap.scopes({m for s in sets for lv in s["LEVELS"] for m in lv["MOBILES"]})
    for s in sets:
        rows = used.get(s["SET_ID"], [])
        mods = sorted({u["MODULE"] for u in rows if u["ACTIVE"]})
        s["USED_BY"] = [{"MODULE": u["MODULE"], "MODULE_NAME": names.get(u["MODULE"], u["MODULE"]), "SORT": u["SORT"],
                         "ACTIVE": u["ACTIVE"]} for u in rows]
        warn = []
        for lv in s["LEVELS"]:
            lv["PEOPLE"] = []
            for m in lv["MOBILES"]:
                p = staff.get(m)
                lv["PEOPLE"].append({"MOBILE": m, "NAME": (p or {}).get("NAME") or (p or {}).get("USERNAME"),
                                     "LABEL": ap.label(p, m) if p else f"unknown ({m})", "ACTIVE": bool(p and p["ACTIVE"]),
                                     "SCOPE": scope.get(m), "RIGHTS": (p or {}).get("RIGHTS", [])})
                if not p:
                    warn.append(f"No ARS user has mobile {m} (level {lv['LEVEL']}).")
                    continue
                if not p["ACTIVE"]:
                    warn.append(f"{ap.label(p)} is not active — skipped until activated.")
                for mod in mods:
                    if mod not in p["RIGHTS"]:
                        warn.append(f"{ap.label(p)} has no Approve right on {names.get(mod, mod)}, so they are skipped there "
                                    f"until Settings › Roles gives it.")
        s["WARNINGS"] = warn
    return sets


@router.get("/sets", response_model=APIResponse)
def sets(current_user: User = Depends(VIEW)):
    """Every approval set with its levels, people (name, mobile, data scope, rights), the rows using it and warnings."""
    eng = get_data_engine()
    with eng.begin() as conn:
        _ready(conn)
    with eng.connect() as conn:
        data = _sets_view(conn)
    return APIResponse(success=True, data=data, message=f"{len(data)} set(s)")


def _flows_view(conn, module: Optional[str] = None) -> List[Dict[str, Any]]:
    sets_ = {s["SET_ID"]: s for s in store.load_sets(conn)}
    out = []
    for r in store.load_flows(conn, module):
        try:
            c = registry.get(r["MODULE"])
        except ValueError:
            continue
        s = sets_.get(r["SET_ID"])
        out.append({**r, "MODULE_NAME": c.NAME, "WHEN_TEXT": c.when_text(r), "ENGINE_NAME": engines.ENGINES[r["ENGINE"]].NAME
                    if r["ENGINE"] in engines.ENGINES else r["ENGINE"],
                    "SET_CODE": s["CODE"] if s else None, "SET_NAME": s["NAME"] if s else None,
                    "SET_LEVELS": len(s["LEVELS"]) if s else None})
    return out


@router.get("/flows", response_model=APIResponse)
def flows(module: Optional[str] = None, current_user: User = Depends(VIEW)):
    """The mapping rows (one module, or all), in order, with their set and condition in words."""
    eng = get_data_engine()
    with eng.begin() as conn:
        _ready(conn)
    with eng.connect() as conn:
        data = _flows_view(conn, module.upper() if module else None)
    return APIResponse(success=True, data=data, message=f"{len(data)} row(s)")


@router.post("/test", response_model=APIResponse)
def test(req: TestIn, current_user: User = Depends(VIEW)):
    """Who would approve a made-up change of a module by this maker (data scope not judged)."""
    c = _run(registry.get, req.module)
    with get_data_engine().begin() as conn:
        data = flow.explain(conn, c, c.sample_facts(req.model_dump()), ap.mobile_key(req.maker_mobile or ""))
    return APIResponse(success=True, data=data, message=data.get("ERROR") or data.get("RULE") or "")


@router.get("/requests", response_model=APIResponse)
def requests(module: Optional[str] = None, status: Optional[str] = None, current_user: User = Depends(VIEW)):
    """Every module's submitted requests: set, engine, who it waits for, status."""
    out = []
    with get_data_engine().connect() as conn:
        for k, c in registry.connectors().items():
            if module and k != module.upper():
                continue
            out += c.requests(conn, status)
    out.sort(key=lambda r: r.get("UPDATED_AT") or "", reverse=True)
    return APIResponse(success=True, data=out, message=f"{len(out)} request(s)")


@router.get("/changes", response_model=APIResponse)
def changes(current_user: User = Depends(VIEW)):
    """Every edit of a set or a module's rows: who, when, before → after."""
    with get_data_engine().connect() as conn:
        data = store.changes(conn)
    return APIResponse(success=True, data=data, message=f"{len(data)} change(s)")


# Every open tab reads the bell once a minute and on each focus, and one read asks every module: a user's list is
# kept this long and given again (2026-12-15). fresh = look again (the bell is opened, a page changed something).
BELL_KEEP = 20.0
_bell: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_bell_lock = threading.Lock()


@router.get("/inbox", response_model=APIResponse)
def inbox(fresh: bool = False, current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """The header bell: every module's requests waiting for this user, and what happened to theirs (kept 20 s)."""
    who = current_user.username
    with _bell_lock:
        at, items = _bell.get(who, (0.0, []))
    if fresh is True or not at or time.monotonic() - at >= BELL_KEEP:
        items = _bell_items(current_user, scope)
        now = time.monotonic()
        with _bell_lock:
            for u in [u for u, (t, _) in _bell.items() if now - t >= BELL_KEEP]:
                del _bell[u]
            _bell[who] = (now, items)
    n = sum(1 for x in items if x.get("KIND") == "approve")
    return APIResponse(success=True, data=items, message=f"{n} waiting for your approval")


def _bell_items(current_user: User, scope: Scope) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    with get_data_engine().connect() as conn:
        conn = no_lock_wait(conn)                       # a notification list: never queue behind a writing run
        for c in registry.connectors().values():
            try:
                items += [{**x, "MODULE": c.KEY, "MODULE_NAME": c.NAME} for x in c.inbox(conn, current_user, scope)]
            except Exception as e:                      # one module's trouble never empties the bell
                from loguru import logger
                logger.warning(f"[approvals] inbox of {c.KEY} failed: {e}")
    # FA & CONS: stock older than day-1 → a notice that says whether a Calculate is needed (user 2026-11-27)
    from app.security.dependencies import has_access
    if has_access(current_user, "PAGE_FA_STOCK") or has_access(current_user, "PAGE_FA_ALLOCATION"):
        try:
            from app.services import facons_stock_service as fs
            items += fs.bell_items()
        except Exception as e:
            from loguru import logger
            logger.warning(f"[approvals] FA & CONS stock notice failed: {e}")
    # FA & CONS: an approver's own MBQ upload written without a second approval → every Admin / Super Admin hears of it
    # (approval rule 4, user 2026-12-01 "Approver's own: direct")
    if any(r in (getattr(current_user, "role_codes", None) or []) for r in ("ADMIN", "SUPER_ADMIN")):
        try:
            from app.services import facons_mbq_service as fm
            from app.services import facons_alloc_service as fa
            items += fm.direct_upload_bell_items()
            items += fa.own_approval_bell_items()        # a session approved by its own maker (same rule)
        except Exception as e:
            from loguru import logger
            logger.warning(f"[approvals] FA & CONS MBQ notice failed: {e}")
    return items


# ── edits ────────────────────────────────────────────────────────────────────
@router.post("/sets", response_model=APIResponse)
def save_set(req: SetIn, current_user: User = Depends(EDIT)):
    def go():
        c0 = next(iter(registry.connectors().values()))
        with get_data_engine().begin() as conn:
            _ready(conn)
            return store.write_set(conn, req.model_dump(), current_user.username, _name(current_user),
                                   people=c0.people, module_names=registry.names())
    data = _run(go)
    w = data.get("WARNINGS") or []
    return APIResponse(success=True, data=data, message=f"Set {data['CODE']} saved" + (f" — {'; '.join(w)}" if w else ""))


@router.delete("/sets/{set_id}", response_model=APIResponse)
def delete_set(set_id: int, current_user: User = Depends(EDIT)):
    def go():
        with get_data_engine().begin() as conn:
            store.delete_set(conn, set_id, current_user.username, _name(current_user), registry.names())
    _run(go)
    return APIResponse(success=True, data=None, message=f"Set {set_id} deleted")


@router.put("/flows/{module}", response_model=APIResponse)
def save_flows(module: str, req: FlowsIn, current_user: User = Depends(EDIT)):
    c = _run(registry.get, module)

    def go():
        with get_data_engine().begin() as conn:
            _ready(conn)
            store.write_flows(conn, c, [r.model_dump() for r in req.rows], current_user.username, _name(current_user), req.note)
            return _flows_view(conn, c.KEY)
    data = _run(go)
    return APIResponse(success=True, data=data, message=f"{c.NAME}: {len(data)} row(s) saved")


@router.post("/requests/{module}/{ref}/reroute", response_model=APIResponse)
def reroute(module: str, ref: str, current_user: User = Depends(EDIT)):
    """Send a waiting request to today's settings (its approvals start again; the new approvers are mailed)."""
    c = _run(registry.get, module)
    data = _run(c.reroute, get_data_engine(), current_user, _name(current_user), current_user.role_codes, ref)
    nl = (data or {}).get("NEXT_LEVEL") or {}
    return APIResponse(success=True, data=data, message=f"{c.NAME} {ref} re-routed — now waiting for "
                                                         + (engines.waiting(nl) if nl else (data or {}).get("WAITING_FOR") or "approval"))


# ── the review page of every module's approval mails (no login) ──────────────
def _page(title: str, body: str, status: int) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                                            "X-Frame-Options": "DENY"})


@router.get("/mail/decide", include_in_schema=False)
def mail_page(t: str = ""):
    """The review page a mail's link opens: the request (drawn by its module), Approve / Return / Reject."""
    from app.services.approvals import mail as amail
    return _page(*amail.page(get_data_engine(), t))


# access: open — no login from a mail; the signed link names the module, request and approver, who is checked again
@router.post("/mail/decide", include_in_schema=False)
def mail_decide(t: str = Form(""), action: str = Form(""), comment: str = Form("")):
    """A button of the review page: the decision as the link's person, checked again now by the module."""
    from app.services.approvals import mail as amail
    return _page(*amail.decide_page(get_data_engine(), t, action, comment))


# ── the requests of modules on the shared request store (approvals/requests.py) ──
# A module's own page shows these (Size A Articles first); access = the module's page actions:
# View to read / preview / withdraw / resend, its own actions to submit (connector.rights), Approve to decide.
class RPayload(BaseModel):
    payload: Dict[str, Any]


class RDecide(BaseModel):
    action: str
    comment: Optional[str] = ""


class RResend(BaseModel):
    reply: str


def _rmod(module: str):
    from app.services.approvals.connector import RequestConnector
    c = _run(registry.get, module)
    if not isinstance(c, RequestConnector):
        raise HTTPException(status_code=404, detail=f"{c.NAME} keeps its requests on its own page.")
    return c


def _rcan(user: User, c, action: str = "VIEW") -> bool:
    from app.security.dependencies import has_access
    return ap.is_admin(user.role_codes) or has_access(user, c.PAGE, action)


def _rgate(user: User, c, action: str = "VIEW", what: str = "") -> None:
    """The module page's action (ADMIN and SUPER_ADMIN have every action) — require_access otherwise."""
    from app.security.dependencies import require_access
    if not ap.is_admin(user.role_codes):
        require_access(user, c.PAGE, action, what)


def _rrun(fn, *a, **kw):
    from fastapi.responses import JSONResponse
    from app.services.approvals.requests import Refused
    try:
        return fn(*a, **kw)
    except Refused as e:
        return JSONResponse(status_code=400, content={"success": False, "detail": str(e), "errors": e.errors})
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _rok(data, message: str):
    from fastapi.responses import JSONResponse
    return data if isinstance(data, JSONResponse) else APIResponse(success=True, data=data, message=message)


def submit_message(c, out: Dict[str, Any]) -> str:
    if out.get("applied"):
        return f"REQ-{out['REQ_ID']} written — no approval needed ({out.get('DIRECT')}): {c.written_text(out['applied'])}"
    return f"REQ-{out['REQ_ID']} is waiting for approval — {out.get('WAITING_FOR') or 'the approvers'}"


def submit_request(c, payload: Dict[str, Any], user: User, scope: Scope):
    """Check the payload's rights, then submit it (the module's own save endpoint calls this too)."""
    from app.services.approvals import requests as rq
    for action in c.rights(payload):
        _rgate(user, c, action)
    out = _rrun(rq.submit, get_data_engine(), c, payload, user.username, _name(user),
                ap.mobile_key(getattr(user, "mobile_no", "") or ""), user.role_codes, scope, payload.get("source") or "PAGE")
    return _rok(out, submit_message(c, out) if isinstance(out, dict) else "")


@router.post("/r/{module}/submit", response_model=APIResponse)
def r_submit(module: str, req: RPayload, current_user: User = Depends(get_current_user),
             scope: Scope = Depends(get_data_scope)):
    """A module's save as a request (its own actions checked)."""
    c = _rmod(module)
    _rgate(current_user, c)
    return submit_request(c, req.payload, current_user, scope)


@router.post("/r/{module}/route", response_model=APIResponse)
def r_route(module: str, req: RPayload, current_user: User = Depends(get_current_user),
            scope: Scope = Depends(get_data_scope)):
    """Who would approve this payload (the save dialog shows it) — checked as a submit, nothing written."""
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c)
    try:
        prep = rq._prepare(get_data_engine(), c, req.payload, current_user.username, scope)
        rq.ready_tables(get_data_engine(), c)   # the read below rolls back — tables made in it would be gone
        with get_data_engine().connect() as conn:
            data = rq.route(conn, c, prep, current_user.username, ap.mobile_key(getattr(current_user, "mobile_no", "") or ""),
                            current_user.role_codes)
        busy = []
        with get_data_engine().connect() as conn:
            busy = rq._busy(conn, c, [x["KEY"] for x in prep["LINES"]])
        if busy:
            data = {"ERROR": "Already waiting for approval in another request: "
                             + "; ".join(f"{k} (REQ-{rid})" for k, rid in busy[:8])}
        else:
            data.pop("ENTRIES", None)
            data["TITLE"], data["LINES"] = prep.get("TITLE"), len(prep["LINES"])
    except rq.Refused as e:
        data = {"ERROR": str(e), "ERRORS": e.errors}
    except ValueError as e:
        data = {"ERROR": str(e)}
    return APIResponse(success=True, data=data, message=data.get("ERROR") or ("no approval needed" if data.get("DIRECT") else "approvers found"))


@router.get("/r/{module}/requests", response_model=APIResponse)
def r_requests(module: str, box: str = "mine", current_user: User = Depends(get_current_user)):
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c)
    with get_data_engine().connect() as conn:
        rows = rq.list_requests(conn, c, current_user.username, current_user.role_codes,
                                ap.mobile_key(getattr(current_user, "mobile_no", "") or ""), box,
                                has_right=_rcan(current_user, c, "APPROVE"))
    return APIResponse(success=True, data=rows, message=f"{len(rows)} request(s)")


@router.get("/r/{module}/requests/{req_id}", response_model=APIResponse)
def r_request(module: str, req_id: int, current_user: User = Depends(get_current_user),
              scope: Scope = Depends(get_data_scope)):
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c)
    with get_data_engine().connect() as conn:
        data = _rrun(rq.request_detail, conn, c, req_id, current_user.username, current_user.role_codes,
                     ap.mobile_key(getattr(current_user, "mobile_no", "") or ""), _rcan(current_user, c, "APPROVE"))
    if isinstance(data, dict) and not data.get("MINE") and scope.majcats is not None:
        keep = [x for x in data["lines"] if scope.allows(majcat=x["ITEM"])]
        if not keep:
            raise HTTPException(status_code=403, detail=f"REQ-{req_id}: nothing of it is in your data scope")
        data["lines_hidden"] = len(data["lines"]) - len(keep)
        data["lines"] = keep
    return _rok(data, f"REQ-{req_id}")


@router.post("/r/{module}/requests/{req_id}/decide", response_model=APIResponse)
def r_decide(module: str, req_id: int, req: RDecide, current_user: User = Depends(get_current_user)):
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c, "APPROVE", "Approve / return / reject")
    data = _rrun(rq.decide, get_data_engine(), c, current_user.username, _name(current_user), current_user.role_codes,
                 req_id, req.action, req.comment or "", ap.mobile_key(getattr(current_user, "mobile_no", "") or ""))
    if not isinstance(data, dict):
        return data
    a = data.get("applied")
    if a:
        msg = (f"approved and written — {', '.join(a.get('ITEMS') or [])}: {c.written_text(a)}"
               + (f"; {', '.join(a['LEFT'])} waits for its approver" if a.get("LEFT") else "; all written"))
    elif req.action.upper() == "APPROVE":
        msg = "approved — " + (f"it waits for {data['WAITING_FOR']}" if data.get("WAITING_FOR") else "the rest waits")
    else:
        msg = {"RETURN": "returned to the maker", "REJECT": "rejected"}.get(req.action.upper(), "")
    return APIResponse(success=True, data=data, message=f"REQ-{req_id} {msg}")


@router.post("/r/{module}/requests/{req_id}/withdraw", response_model=APIResponse)
def r_withdraw(module: str, req_id: int, current_user: User = Depends(get_current_user)):
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c)
    data = _rrun(rq.withdraw, get_data_engine(), c, current_user.username, _name(current_user), req_id,
                 ap.mobile_key(getattr(current_user, "mobile_no", "") or ""))
    return _rok(data, f"REQ-{req_id} withdrawn")


@router.post("/r/{module}/requests/{req_id}/resubmit", response_model=APIResponse)
def r_resubmit(module: str, req_id: int, req: RResend, current_user: User = Depends(get_current_user),
               scope: Scope = Depends(get_data_scope)):
    """The maker resends a returned request as it is (checked again; its rights as for a submit)."""
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c)
    with get_data_engine().connect() as conn:
        r = _run(rq._req, conn, req_id, c)
        payload = c.payload_of(rq._open(rq._lines(conn, req_id)), r)
    for action in c.rights(payload):
        _rgate(current_user, c, action)
    data = _rrun(rq.resubmit, get_data_engine(), c, req_id, current_user.username, _name(current_user),
                 ap.mobile_key(getattr(current_user, "mobile_no", "") or ""), current_user.role_codes, scope, req.reply)
    if not isinstance(data, dict):
        return data
    return APIResponse(success=True, data=data, message=submit_message(c, data) if data.get("applied")
                       else f"REQ-{req_id} resent (round {data.get('ROUND')}) — waiting for {data.get('WAITING_FOR') or 'approval'}")


@router.get("/r/{module}/levels", response_model=APIResponse)
def r_levels(module: str, current_user: User = Depends(get_current_user)):
    """Who approves the module's changes (read-only): its rows with their sets' levels and people."""
    from app.services.approvals import views
    c = _rmod(module)
    _rgate(current_user, c)
    eng = get_data_engine()
    with eng.begin() as conn:
        store.ready(conn, c)
    with eng.connect() as conn:
        data = views.module_rows(conn, c)
    return APIResponse(success=True, data=data, message=f"{len(data)} approval row(s)")


@router.get("/r/{module}/waiting", response_model=APIResponse)
def r_waiting(module: str, current_user: User = Depends(get_current_user)):
    """{KEY: REQ_ID} of what waits for approval — the module's page marks those rows."""
    from app.services.approvals import requests as rq
    c = _rmod(module)
    _rgate(current_user, c)
    with get_data_engine().connect() as conn:
        data = rq.waiting_keys(conn, c)
    return APIResponse(success=True, data=data, message=f"{len(data)} waiting")
