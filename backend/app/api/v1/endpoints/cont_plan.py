"""
Reports › CONT% Plan — change the CONT% plans (Master_CONT_<grid>) through requests that
are parked, approved level by level and only then written (services/cont_plan.py).

Access (app.security.access_registry, page PAGE_CONT_PLAN): View; Edit = make changes and
park them (maker); Upload = the template and a filled file (dry run, then a draft); Approve =
approve / return / reject the requests the user is an approver of (Settings › Approvals
decides who: sets, engines, rows), end a running dated change; Export = CSV. Data scope: a maker changes, and an
approver decides, only plans of stores and MAJ_CATs in their scope — the national CO plan
only with no store limit.
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.database.session import get_data_engine, no_lock_wait
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, get_data_scope, has_access
from app.services import cont_plan as cp
from app.services import cont_plan_sf as cps
from app.services import cont_plan_mailact as mailact
from app.services import cont_plan_notify as notify
from app.services import cont_plan_people as cpp
from app.services.rls_scope import Scope


def _remember_origin(request: Request) -> None:
    """The address users open ARS on — the link in the CONT% Plan mails (when Settings › Email has no app_url).
    Not from the e-mail review page: it is opened from a mail reader (webmail would be remembered)."""
    if "/cont-plan/mail/" in request.url.path:
        return
    notify.remember_origin(request.headers.get("origin") or request.headers.get("referer"))


router = APIRouter(prefix="/cont-plan", tags=["CONT% Plan"], dependencies=[Depends(_remember_origin)])

PAGE = "PAGE_CONT_PLAN"


def _admin_too(gate: RequireAccess):
    """A page gate that lets ADMIN in too — on CONT% Plan, ADMIN has every action (like SUPER_ADMIN)."""
    def check(current_user: User = Depends(get_current_user)) -> User:
        if cpp.is_admin(current_user.role_codes):
            return current_user
        return gate(current_user)
    return check


VIEW = _admin_too(RequireAccess(PAGE))
EDIT = _admin_too(RequireAccess(PAGE, "EDIT"))
APPROVE = _admin_too(RequireAccess(PAGE, "APPROVE"))
UPLOAD = _admin_too(RequireAccess(PAGE, "UPLOAD"))
EDIT_OR_APPROVE = _admin_too(RequireAccess(PAGE, "EDIT", any_of=[(PAGE, "APPROVE")]))


def _has(user: User, action: str) -> bool:
    """has_access for this page — ADMIN and SUPER_ADMIN have every action."""
    return cpp.is_admin(user.role_codes) or has_access(user, PAGE, action)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD = 200 * 1024 * 1024


class PlanReq(BaseModel):
    grid: str
    maj_cat: str
    stores: List[str] = Field(..., min_length=1)
    values: Dict[str, float]                      # value → CONT %
    req_id: Optional[int] = None                  # a returned request to change (default: the draft)


class SubmitReq(BaseModel):
    remarks: str
    kind: str = "PERMANENT"                       # PERMANENT (at once, for good) / DATED (from–to)
    valid_from: Optional[str] = None              # DATED: YYYY-MM-DD, today or later
    valid_to: Optional[str] = None                # DATED: last day; none = the new plan stays


class DecideReq(BaseModel):
    action: str                                   # APPROVE / RETURN / REJECT
    comment: Optional[str] = ""


def _name(u: User) -> str:
    return getattr(u, "full_name", None) or u.username


def _mobile(u: User) -> str:
    return cpp.mobile_key(getattr(u, "mobile_no", "") or "")


def _run(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except cp.OutOfDate as e:
        return JSONResponse(status_code=409, content={"success": False, "detail": str(e), "plans": e.plans})
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _ok(data, message: str):
    return data if isinstance(data, JSONResponse) else APIResponse(success=True, data=data, message=message)


def _allows_plan(scope: Scope, st: str, mc: str) -> bool:
    """CO is every store's plan, so only a user with no store limit changes it."""
    if not scope.allows(majcat=mc):
        return False
    return scope.stores is None if cp._skey(st) == cp.CO else scope.allows(store=st)


def _check_request_scope(conn, req_id: int, scope: Scope, what: str) -> None:
    """Someone else's request: the user's data scope must hold plans of it (their part — the approval
    levels split a request by scope; the service works out which part is theirs)."""
    if scope.unlimited:
        return
    plans = conn.execute(cp.text(f"SELECT DISTINCT ST_CD, MAJ_CAT FROM [{cp.LINE}] WHERE REQ_ID = :r"), {"r": req_id}).fetchall()
    if plans and not any(_allows_plan(scope, s, m) for s, m in plans):
        s, m = plans[0]
        raise HTTPException(status_code=403, detail=f"{what}: no plan of it is in your data scope ({s} · {m} …)")


# ── reads ────────────────────────────────────────────────────────────────────
@router.get("/grids", response_model=APIResponse)
def grids(current_user: User = Depends(VIEW)):
    with get_data_engine().connect() as conn:
        data = cp.grids(conn)
    return APIResponse(success=True, data=data, message=f"{len(data)} plan tables")


@router.get("/majcats", response_model=APIResponse)
def majcats(grid: str, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _run(lambda: cp.majcats(conn, cp.grid(conn, grid)))
    data = [r for r in data if scope.allows(majcat=r["MAJ_CAT"])]
    return APIResponse(success=True, data=data, message=f"{len(data)} MAJ_CATs")


@router.get("/plans", response_model=APIResponse)
def plans(grid: str, maj_cat: str, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    with get_data_engine().connect() as conn:
        data = _run(lambda: cp.plans(conn, cp.grid(conn, grid), maj_cat, current_user.username))
    if scope.stores is not None:
        data = {**data, "rows": [r for r in data["rows"] if r["ST_CD"] == cp.CO or scope.allows(store=r["ST_CD"])]}
    data["can_edit_co"] = scope.stores is None
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} plans")


def _list(conn, current_user: User, scope: Scope, box: str) -> List[Dict[str, Any]]:
    rows = cp.list_requests(conn, current_user.username, current_user.role_codes, box, mobile=_mobile(current_user),
                            has_right=_has(current_user, "APPROVE"))
    if not scope.unlimited and box != "mine":
        keep = []
        for r in rows:
            try:
                _check_request_scope(conn, r["REQ_ID"], scope, "")
                keep.append(r)
            except HTTPException:
                pass
        rows = keep
    return rows


@router.get("/requests", response_model=APIResponse)
def requests(box: str = "mine", current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        rows = _list(conn, current_user, scope, box)
    return APIResponse(success=True, data=rows, message=f"{len(rows)} requests")


@router.get("/inbox", response_model=APIResponse)
def inbox(current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """The header bell: requests waiting for this user's approval (named at the level, the Approve right,
    the data scope), then what others did to the user's own requests in the last 7 days."""
    with get_data_engine().connect() as conn:
        conn = no_lock_wait(conn)
        data = cp.inbox(conn, current_user.username, _list(conn, current_user, scope, "approve"),
                        mobile=_mobile(current_user), admin=cpp.is_admin(current_user.role_codes))
    n = sum(1 for x in data if x["KIND"] == "approve")
    return APIResponse(success=True, data=data, message=f"{n} waiting for your approval")


# ── decide from the e-mail: no login — the signed link names the person (cont_plan_mailact) ──
def _page(title: str, body: str, status: int) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                                            "X-Frame-Options": "DENY"})


@router.get("/mail/decide", include_in_schema=False)
def mail_page(t: str = ""):
    """The review page a mail's link opens: the request, the comparison, Approve / Return / Reject."""
    return _page(*mailact.page(get_data_engine(), t))


# access: open — no login from a mail; the signed link names the approver, who is checked again (right, scope, level)
@router.post("/mail/decide", include_in_schema=False)
def mail_decide(t: str = Form(""), action: str = Form(""), comment: str = Form("")):
    """A button of the review page: the decision as the link's person, checked again now."""
    return _page(*mailact.decide_page(get_data_engine(), t, action, comment))


def _window(conn):
    """The request window's reads (GET request / plans / stale) do not wait for locks: a monthly-plan run writing and
    submitting its request (17 L lines) held locks on the line and log tables for minutes, and the window queued behind
    it (2026-12-14, live). It only shows; approve / apply read again under their locks."""
    return no_lock_wait(conn)


def _allow_of(scope: Scope):
    """The user's data scope as allow(ST_CD, MAJ_CAT) for the service (None = no limit): someone else's request
    shows only the plans in it (plans_hidden = how many not)."""
    return None if scope.unlimited else (lambda s, m: _allows_plan(scope, s, m))


@router.get("/requests/{req_id}", response_model=APIResponse)
def request(req_id: int, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """A request. More than cp.FULL_PLANS plans: one row per MAJ_CAT (PAGED) — the window asks a MAJ_CAT's plans
    (/plans) and the out-of-date check (/stale) on their own (REQ-29, 1.26 L plans, hung the window; 2026-12-14)."""
    with get_data_engine().connect() as conn:
        conn = _window(conn)
        data = _run(cp.request_detail, conn, req_id, current_user.username, current_user.role_codes,
                    mobile=_mobile(current_user), has_right=_has(current_user, "APPROVE"), allow=_allow_of(scope))
        if isinstance(data, dict) and not data.get("MINE"):
            _check_request_scope(conn, req_id, scope, "Request")
    return _ok(data, f"Request {req_id}: {data['STATUS']}" if isinstance(data, dict) else "")


@router.get("/requests/{req_id}/plans", response_model=APIResponse)
def request_plans(req_id: int, maj_cat: str, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """The plans of one MAJ_CAT of a request (a big request's window, when a MAJ_CAT is opened)."""
    with get_data_engine().connect() as conn:
        conn = _window(conn)
        data = _run(cp.request_plans, conn, req_id, maj_cat, current_user.username, allow=_allow_of(scope))
        if isinstance(data, dict) and not data.get("MINE"):
            _check_request_scope(conn, req_id, scope, "Request")
    return _ok(data, f"Request {req_id} · {maj_cat}: {len(data['plans'])} plan(s)" if isinstance(data, dict) else "")


@router.get("/requests/{req_id}/stale", response_model=APIResponse)
def request_stale(req_id: int, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Out of date: how many plans of an open request changed in the table since it was made — in all (the approval
    refuses the request while any is) and per MAJ_CAT of the user's scope. One read of the plan table."""
    with get_data_engine().connect() as conn:
        conn = _window(conn)
        data = _run(cp.stale_counts, conn, req_id, current_user.username, allow=_allow_of(scope))
        if isinstance(data, dict) and not data.get("MINE"):
            _check_request_scope(conn, req_id, scope, "Request")
    return _ok(data, f"Request {req_id}: {data['TOTAL']} plan(s) out of date" if isinstance(data, dict) else "")


@router.get("/history", response_model=APIResponse)
def history(grid: Optional[str] = None, maj_cat: Optional[str] = None, st_cd: Optional[str] = None,
            current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        rows = cp.history(conn, grid, maj_cat, st_cd)
    rows = [r for r in rows if scope.allows(majcat=r["MAJ_CAT"]) and (r["ST_CD"] == cp.CO or scope.allows(store=r["ST_CD"]))]
    return APIResponse(success=True, data=rows, message=f"{len(rows)} changes")


@router.get("/levels", response_model=APIResponse)
def levels(current_user: User = Depends(VIEW)):
    """Who approves CONT% Plan changes (read-only — edited in Settings › Approvals): the CONT% Plan
    mapping rows in order, each with its set's levels and people."""
    from app.services.approvals import registry, store, views
    c = registry.get("CONT_PLAN")
    eng = get_data_engine()
    with eng.begin() as conn:
        store.ready(conn, c)
    with eng.connect() as conn:
        data = views.module_rows(conn, c)
    return APIResponse(success=True, data=data, message=f"{len(data)} approval row(s)")


# ── maker ────────────────────────────────────────────────────────────────────
@router.post("/requests/plans", response_model=APIResponse)
def add_plans(req: PlanReq, current_user: User = Depends(EDIT), scope: Scope = Depends(get_data_scope)):
    out = [s for s in req.stores if not _allows_plan(scope, s, req.maj_cat)]
    if out:
        raise HTTPException(status_code=403, detail=f"Outside your data scope: {', '.join(out[:10])} · {req.maj_cat}")
    data = _run(cp.add_plans, get_data_engine(), current_user.username, _name(current_user), req.grid, req.maj_cat,
                req.stores, req.values, req.req_id)
    return _ok(data, f"{len(req.stores)} plan(s) in request {data['REQ_ID'] if isinstance(data, dict) else ''}")


@router.delete("/requests/{req_id}/plans", response_model=APIResponse)
def remove_plan(req_id: int, st_cd: str, maj_cat: str, current_user: User = Depends(EDIT)):
    data = _run(cp.remove_plan, get_data_engine(), current_user.username, req_id, st_cd, maj_cat)
    return _ok(data, f"{st_cd} · {maj_cat} taken out of request {req_id}")


@router.post("/requests/{req_id}/rebase", response_model=APIResponse)
def rebase(req_id: int, current_user: User = Depends(EDIT)):
    data = _run(cp.rebase, get_data_engine(), current_user.username, req_id)
    return _ok(data, f"Request {req_id} now starts from the live plans")


@router.post("/requests/{req_id}/submit", response_model=APIResponse)
def submit(req_id: int, req: SubmitReq, current_user: User = Depends(EDIT)):
    data = _run(cp.submit, get_data_engine(), current_user.username, _name(current_user), req_id, req.remarks,
                req.kind, req.valid_from, req.valid_to, _mobile(current_user), current_user.role_codes)
    if isinstance(data, JSONResponse):
        return data
    from app.services.approvals import engines
    nl = data.get("NEXT_LEVEL") or {}
    who = ", ".join(a["LABEL"] for a in nl.get("APPROVERS") or [])
    if data.get("applied"):                                 # an admin / the top approver / a No approval row
        a = data["applied"]
        how = (data.get("DIRECT_NOTE") or "").split(" — ")[0] if data.get("DIRECT_NOTE") else \
            f"no approval needed (made by {data.get('DIRECT') or 'an admin'})"
        return _ok(data, f"Request {req_id} applied — {how}: "
                         + (f"{a['values']} value(s) of {a['plans']} plan(s) written to {a['table']}" if "scheduled" not in a
                            else f"dated change from {a['from']} to {a['to'] or 'no end'}"))
    if engines.everyone_at_once(nl):                        # Any one above / All approve: everyone asked at once
        return _ok(data, f"Request {req_id} parked — waiting for {engines.waiting(nl)}")
    return _ok(data, f"Request {req_id} parked for approval" + (f" — level {nl['LEVEL']} ({nl['NAME']}): {who}" if nl else ""))


@router.post("/requests/{req_id}/withdraw", response_model=APIResponse)
def withdraw(req_id: int, current_user: User = Depends(EDIT)):
    data = _run(cp.withdraw, get_data_engine(), current_user.username, _name(current_user), req_id)
    return _ok(data, f"Request {req_id} withdrawn")


# ── approver ─────────────────────────────────────────────────────────────────
@router.post("/requests/{req_id}/decide", response_model=APIResponse)
def decide(req_id: int, req: DecideReq, current_user: User = Depends(APPROVE), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        _check_request_scope(conn, req_id, scope, "Approving")
    data = _run(cp.decide, get_data_engine(), current_user.username, _name(current_user), current_user.role_codes,
                req_id, req.action, req.comment or "", _mobile(current_user))
    if isinstance(data, JSONResponse):
        return data
    msg = {"APPROVE": "approved", "RETURN": "returned to the maker", "REJECT": "rejected"}.get(req.action.upper(), "")
    if req.action.upper() == "APPROVE" and data.get("STATUS") == "PARKED":     # what still waits after this approval
        left = [f"level {x['LEVEL']} ({x['NAME']})" for x in data.get("WAITING_LEVELS") or [] if not x["DONE"]]
        nl = data.get("NEXT_LEVEL") or {}
        msg = ("approved — still waiting for " + ", ".join(left) if left else
               f"approved your part — {data['PLANS_LEFT']} plan(s) still wait for the others" if data.get("PLANS_LEFT") else
               f"approved — now waiting for level {nl.get('LEVEL')} ({nl.get('NAME')})" if nl else msg)
    if data.get("applied"):
        a = data["applied"]
        msg = (f"approved and applied: {a['values']} value(s) of {a['plans']} plan(s) written to {a['table']}"
               if "scheduled" not in a else
               f"approved: dated change for {a['plans']} plan(s) from {a['from']} to {a['to'] or 'no end'}"
               + (f", started now ({a['values']} value(s) written)" if a.get("started") else ""))
    return APIResponse(success=True, data=data, message=f"Request {req_id} {msg}")


# ── dated changes ────────────────────────────────────────────────────────────
@router.get("/periods", response_model=APIResponse)
def periods(grid: Optional[str] = None, maj_cat: Optional[str] = None, status: Optional[str] = None,
            current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        rows = cp.period_list(conn, grid, maj_cat, None, status)
    rows = [r for r in rows if _allows_plan(scope, r["ST_CD"], r["MAJ_CAT"])]
    return APIResponse(success=True, data=rows, message=f"{len(rows)} dated changes")


@router.post("/periods/{period_id}/cancel", response_model=APIResponse)
def cancel_period(period_id: int, current_user: User = Depends(EDIT_OR_APPROVE), scope: Scope = Depends(get_data_scope)):
    """Cancel a dated change that has not started (its maker or an approver) or end a running one now (an approver)."""
    with get_data_engine().connect() as conn:
        p = next((x for x in cp.period_list(conn) if x["ID"] == period_id), None)
    if p and not _allows_plan(scope, p["ST_CD"], p["MAJ_CAT"]):
        raise HTTPException(status_code=403, detail=f"Plan {p['ST_CD']} · {p['MAJ_CAT']} is outside your data scope")
    data = _run(cp.cancel_period, get_data_engine(), current_user.username, _name(current_user), period_id,
                _has(current_user, "APPROVE"))
    return _ok(data, "Dated change cancelled" if isinstance(data, dict) and data.get("event") == "PERIOD_CANCELLED"
               else "Dated change ended")


# ── upload ───────────────────────────────────────────────────────────────────
SHEET_ROWS = 1_000_000           # Excel holds 1,048,576 rows a sheet: Plans 1, Plans 2 …
SHOW_ROWS = 1000                 # plans of a check shown on screen (problems first); all of them in its Excel
HOW = {
    "wide": "Wide: GRID, ST_CD, MAJ_CAT and one column per value, CONT in % (60 = 60%).",
    "long": "Long: GRID, ST_CD, MAJ_CAT, VALUE, CONT_PCT (60 = 60%).",
    "table": "Same as the table: the plan table's own columns, CONT as the table keeps it (0.6 = 60%). "
             "ST_NM / SUB_DIV you fill are written; blank keeps today's (a new row gets the store master's).",
}
ABOUT = [
    "Change only what you need. A blank cell keeps today's value; '-' or 0 sets the value to 0%; a number sets it.",
    "Want every value you leave blank to become 0%? Choose 'Blank cell = set to 0%' on the upload screen: "
    "each plan in the file is then exactly what its row says (a row with no number at all is left alone).",
    "Rows, stores and values not in the file stay as they are — an upload never deletes (as in Data Management).",
    "After the change each plan (store x MAJ_CAT, ST_CD = CO the national plan) must add up to 100% "
    "(a size curve per size set: free / letter / numeric / age). The upload can make it 100% for you.",
    "Store codes must be 4 letters (CO aside); other codes are skipped.",
    "A store not in the store master needs the tick 'Allow stores not in the store master'.",
    f"The plans that change go into a DRAFT request (at most {cp.MAX_PLANS:,}); nothing changes until it is "
    "submitted and approved. ST_NM, SUB_DIV and the upload time are filled by ARS.",
]
CHECK_TEXT = {"READY": "Ready", "FIXED": "Made 100%", "SAME": "No change", "SKIPPED": "Skipped", "ERROR": "Error"}


def _xlsx(df: pd.DataFrame, about: List[str], sheet: str = "Plans") -> io.BytesIO:
    """A frame as Excel, written row by row (openpyxl write-only): one sheet, or sheet 1, sheet 2 … of
    SHEET_ROWS rows each, and an About sheet."""
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    cols = [str(c) for c in df.columns]
    n = len(df)
    parts = max(1, -(-n // SHEET_ROWS))
    for i in range(parts):
        ws = wb.create_sheet(sheet if parts == 1 else f"{sheet} {i + 1}")
        ws.append(cols)
        for row in df.iloc[i * SHEET_ROWS:(i + 1) * SHEET_ROWS].itertuples(index=False, name=None):
            ws.append([None if (isinstance(x, float) and x != x) else x for x in row])
    ab = wb.create_sheet("About")
    ab.append(["How to fill"])
    for line in about + ([f"{n:,} rows: split into {parts} {sheet} sheets (Excel holds about a million rows a sheet); "
                          f"upload the file as it is — every {sheet} sheet is read."] if parts > 1 else []):
        ab.append([line])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@router.get("/template")
def template(grid: str, maj_cat: str = "", layout: str = "wide", current_user: User = Depends(UPLOAD),
             scope: Scope = Depends(get_data_scope)):
    """The plans of the MAJ_CATs asked (comma / line separated; * = every MAJ_CAT of the grid in the
    user's scope) as Excel to change and upload back: layout wide / long / table."""
    every = maj_cat.strip() == "*"
    mcs = [] if every else [m.strip().upper() for m in maj_cat.replace("\n", ",").split(",") if m.strip()]
    if not every and not mcs:
        raise HTTPException(status_code=400, detail="Pick one or more MAJ_CATs (or All).")
    out = [m for m in mcs if not scope.allows(majcat=m)]
    if out:
        raise HTTPException(status_code=403, detail=f"Outside your data scope: {', '.join(out[:10])}")
    layout = layout if layout in cp.LAYOUTS else "wide"
    with get_data_engine().connect() as conn:
        try:
            g = cp.grid(conn, grid)
            if every and scope.majcats is not None:     # All = every MAJ_CAT in the user's scope
                mcs, every = [r["MAJ_CAT"] for r in cp.majcats(conn, g) if scope.allows(majcat=r["MAJ_CAT"])], False
            df = cp.template(conn, g, None if every else mcs, layout)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if scope.stores is not None and len(df):
        st = df[cp._upper_cols(df)["ST_CD"]]
        df = df[[cp._skey(s) == cp.CO or scope.allows(store=s) for s in st]]
    about = [f"Grid {g['GRID']}, plan table {g['TABLE']}.", HOW[layout]] + ABOUT
    name = f"cont_plan_{g['GRID']}_{'ALL' if every else '_'.join(mcs[:3])}{'' if layout == 'wide' else '_' + layout}.xlsx"
    return StreamingResponse(_xlsx(df, about), media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _read_file(raw: bytes, name: str) -> pd.DataFrame:
    try:
        if name.lower().endswith((".xlsx", ".xlsm", ".xls")):
            return cp.sheets_frame(pd.read_excel(io.BytesIO(raw), sheet_name=None, dtype=object))
        return pd.read_csv(io.BytesIO(raw), dtype=object)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read {name}: {e}")


def _check(df, name: str, grid: str, fix: str, blank: str, allow_new: bool, allow_unlisted: bool, commit: bool,
           report: bool, current_user: User, scope: Scope, source: str = "UPLOAD", label: Optional[str] = None):
    """The check of a frame (an uploaded file, or a Get Data job's table) — and the draft on commit.
    label = what the draft's FILE_NAME says (the file name, or the job and its last run)."""
    with get_data_engine().connect() as conn:
        vcols = {x["GRID"]: x["VALUE_COL"] for x in cp.grids(conn)}
        parsed = cp.read_upload(df, vcols.values())
        gname, how = cp.pick_grid(grid, cp.file_grid(df, name, vcols))
        g = cp.grid(conn, gname)
        res = cp.check_upload(conn, g, parsed, fix, allow_new, lambda s, m: _allows_plan(scope, s, m),
                              current_user.username, allow_unlisted, blank)
    res.update(grid=g["GRID"], table=g["TABLE"], grid_from=how, file=label or name, source=source, blank=blank)
    ok, details = res.pop("ok"), res.pop("details")
    if commit and not report:
        res["request"] = cp.commit_upload(get_data_engine(), current_user.username, _name(current_user), g["GRID"],
                                          label or name, ok, details, source)
    return res


REPORT_COLS = ["ST_CD", "MAJ_CAT", "STATUS", "TOTAL_TODAY", "TOTAL", "MOVED", "MAX_MOVE", "CHANGES", "DIFF", "NOTE"]


def _answer(data, report: bool, what: str):
    """The check as the screen's answer (problems first, then the plans with no change) or, with
    report, every plan as Excel."""
    if isinstance(data, JSONResponse):
        return data
    if report:
        def build():
            df = pd.DataFrame([{**r, "STATUS": CHECK_TEXT[r["STATUS"]]} for r in data["rows"]], columns=REPORT_COLS)
            about = [f"Check of {what} against grid {data['grid']} ({data['table']}) — nothing was written.",
                     "CHANGES: value today → after the upload (none = the plan has no such row today).",
                     "DIFF: after − today in % points per value moved; MAX_MOVE the biggest of them; MOVED how many values move.",
                     "TOTAL_TODAY / TOTAL: the plan's total today and after the upload.",
                     "Blank cells: " + ("set to 0% (the file's row is the whole plan)" if data.get("blank") == "zero"
                                        else "keep today's value") + "."] + \
                    [f"{x['where']}: {x['error']}" for x in data["file_errors"][:200]]
            return _xlsx(df, about, "Check")
        buf = build()
        out = f"cont_plan_check_{data['grid']}.xlsx"
        return StreamingResponse(buf, media_type=XLSX,
                                 headers={"Content-Disposition": f'attachment; filename="{out}"'})
    rank = {"ERROR": 0, "SKIPPED": 1, "FIXED": 2, "READY": 3}
    shown = sorted((r for r in data["rows"] if r["STATUS"] != "SAME"), key=lambda r: rank[r["STATUS"]])
    same = [r for r in data["rows"] if r["STATUS"] == "SAME"]
    data["rows_total"] = len(data["rows"])
    data["rows"] = shown[:SHOW_ROWS] + same[:SHOW_ROWS]          # the No change tile lists its plans too
    data["rows_shown"] = min(len(shown), SHOW_ROWS)
    data["same_shown"] = min(len(same), SHOW_ROWS)
    data["file_errors_total"] = len(data["file_errors"])
    data["file_errors"] = data["file_errors"][:200]
    sm = data["summary"]
    msg = (f"{data['grid']}: {sm['PLANS']:,} plans: {sm['CHANGED']:,} change ({sm['FIXED']:,} made 100%), "
           f"{sm['SAME']:,} no change, {sm['SKIPPED']:,} skipped, {sm['ERROR']:,} with errors"
           + (f"; draft REQ-{data['request']['REQ_ID']} made" if data.get("request") else " (checked, nothing written)"))
    return APIResponse(success=True, data=data, message=msg)


@router.post("/upload")
def upload(file: UploadFile = File(...), grid: str = Form(""), fix: str = Form("none"),
           allow_new: bool = Form(False), allow_unlisted: bool = Form(False), commit: bool = Form(False),
           report: bool = Form(False), blank: str = Form("keep"), current_user: User = Depends(UPLOAD),
           scope: Scope = Depends(get_data_scope)):
    """Check a filled file (dry run, nothing written; every Plans sheet is read). commit = put the plans
    that change into a new draft request; report = the check of every plan as Excel. grid blank = the
    grid the file says (GRID column, the table layout's value column, a template's name); a grid given
    must match it. blank = keep (a blank cell keeps today's value) / zero (it sets 0%)."""
    raw = file.file.read()
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(status_code=400, detail=f"The file is over {MAX_UPLOAD // (1024 * 1024)} MB; split it by MAJ_CAT.")
    name = file.filename or "upload"

    def work():
        return _check(_read_file(raw, name), name, grid, fix, blank, allow_new, allow_unlisted, commit, report,
                      current_user, scope)
    data = _run(work)
    return _answer(data, report, name)


# ── a Get Data job's table (Snowflake) as the source ─────────────────────────
def _gd_job(job_id: int) -> Dict[str, Any]:
    from app.services import get_data_sync_service as gds
    j = gds.get_job(int(job_id))
    if not j:
        raise HTTPException(status_code=404, detail=f"Get Data job {job_id} not found.")
    return j


def _gd_label(j: Dict[str, Any]) -> str:
    """The draft's FILE_NAME for a job's table: the job, its table and the load it read."""
    at = str(j.get("LAST_RUN_AT") or "")[:16].replace("T", " ")
    return f"Get Data: {j['JOB_NAME']} ({j['TARGET_TABLE']}{', loaded ' + at + ' IST' if at else ''})"[:260]


@router.get("/gd-jobs")
def gd_jobs(current_user: User = Depends(UPLOAD)):
    """The Get Data jobs (Get Data › Sync Jobs, Snowflake → a Rep_Data table) with how their table reads
    as plans: PLANS (has ST_CD + MAJ_CAT), LAYOUT, GRID when its columns say it, the last load, and
    whether a run is going on now. Jobs whose table holds plans come first."""
    from app.services import get_data_sync_service as gds
    jobs = gds.list_jobs()
    with get_data_engine().connect() as conn:
        vcols = {x["GRID"]: x["VALUE_COL"] for x in cp.grids(conn)}
        cols = cp.gd_table_columns(conn, [j.get("TARGET_TABLE") for j in jobs])
    out = []
    for j in jobs:
        have = cols.get(str(j.get("TARGET_TABLE") or "").upper())
        shape = cp.gd_shape(have, vcols) if have else {"PLANS": False, "SURE": False, "LAYOUT": None, "GRID": None,
                                                      "GRID_COL": False, "VALUES": [],
                                                      "WHY": "its table is not in Rep_Data yet (never run)"}
        out.append({k: j.get(k) for k in ("JOB_ID", "JOB_NAME", "DESCRIPTION", "SOURCE_TYPE", "SOURCE_OBJECT",
                                          "TARGET_TABLE", "CATEGORY", "ENABLED", "TRIGGER_TYPE", "LAST_RUN_ID",
                                          "LAST_RUN_AT", "LAST_STATUS", "LAST_ROWS", "LAST_MESSAGE", "LOCK_RUN_ID",
                                          "RUN_STEP", "RUN_ROWS_LOADED")}
                   | {"COLUMNS": have or [], **shape, "VALUES": shape["VALUES"][:40], "VALUE_COUNT": len(shape["VALUES"])})
    out.sort(key=lambda r: (not r["SURE"], not r["PLANS"], str(r["JOB_NAME"] or "").upper()))
    n = sum(1 for r in out if r["SURE"])
    return APIResponse(success=True, data=out, message=f"{n} of {len(out)} Get Data jobs load a plan table")


@router.post("/upload-gd")
def upload_gd(job_id: int = Form(...), maj_cat: str = Form(""), grid: str = Form(""), fix: str = Form("none"),
              allow_new: bool = Form(False), allow_unlisted: bool = Form(False), commit: bool = Form(False),
              report: bool = Form(False), blank: str = Form("keep"), current_user: User = Depends(UPLOAD),
              scope: Scope = Depends(get_data_scope)):
    """Check a Get Data job's table (what the job last loaded from Snowflake) exactly like a filled file —
    same layouts, same rules; maj_cat = only these MAJ_CATs (comma / line separated; blank = all).
    commit = the plans that change as a new draft (SOURCE GET_DATA). A run going on now is refused:
    its table is being replaced — wait for it to finish."""
    mcs = [m.strip().upper() for m in str(maj_cat or "").replace("\n", ",").split(",") if m.strip()]

    def work():
        j = _gd_job(job_id)
        if j.get("LOCK_RUN_ID"):
            raise ValueError(f"'{j['JOB_NAME']}' is running now (run #{j['LOCK_RUN_ID']}) — check it when the run is done.")
        with get_data_engine().connect() as conn:       # a failed last run: the table still holds the last good load
            df = cp.gd_frame(conn, j["TARGET_TABLE"], mcs)
        return _check(df, j["TARGET_TABLE"], grid, fix, blank, allow_new, allow_unlisted, commit, report,
                      current_user, scope, "GET_DATA", _gd_label(j))
    data = _run(work)
    return _answer(data, report, f"Get Data job {job_id}")


# ── the monthly plans: Snowflake → Get Data jobs → here (services/cont_plan_sf.py) ──
class SfLinkReq(BaseModel):
    gd_job_id: Optional[int] = None               # the Get Data job (None = the one on the grid's V_GD_CONT_<X>)
    on_load: bool = True                          # update when each load of the job ends (its schedule is Get Data's)
    update_mode: str = "SUBMIT"                   # SUBMIT (for approval) / APPLY (no approval)
    fix: str = "none"
    allow_new: bool = True
    allow_unlisted: bool = False


class SfGridReq(BaseModel):
    grid: str                                     # a CONT% grid (its plan table Master_CONT_<grid> exists)
    sf_name: str                                  # X of the planners' V2RETAIL.AKS_SILVER.VW_MTF_CONT_<X>
    run: bool = True                              # load it once now


class SfSetupReq(BaseModel):
    run: Any = True                               # True = load each; 'changed' = each whose view or job was made (again)
    grids: Optional[List[str]] = None             # None = all seven


def _admin_only(u: User, what: str) -> None:
    if not cpp.is_admin(u.role_codes):
        raise HTTPException(status_code=403, detail=f"Only an admin {what}.")


def _mcs(maj_cat: str) -> List[str]:
    return [m.strip().upper() for m in str(maj_cat or "").replace("\n", ",").split(",") if m.strip()]


def _job_table(lk: Dict[str, Any]) -> str:
    """The Rep_Data table a link reads (its Get Data job's)."""
    if not lk.get("JOB"):
        raise ValueError(f"No Get Data job loads {lk['GRID']}'s monthly plan yet — an admin sets up the Get Data jobs "
                         f"in CONT% Plan › Monthly plans.")
    return lk["JOB"]["TARGET_TABLE"]


@router.get("/sf-links", response_model=APIResponse)
def sf_links(current_user: User = Depends(VIEW)):
    """The grid → Get Data job links with the job (its schedule is Get Data's) and last load, their settings and last
    run (CONT% Plan › Monthly plans); SETUP = the seven grids' views / jobs, MISSING = how many have no job yet, STALE =
    how many still need Set up jobs (their table is not yet the planners' rows of one month)."""
    with get_data_engine().connect() as conn:
        rows = cps.links(conn)
        have = {g["GRID"]: g["TABLE"] for g in cp.grids(conn)}
        last = {r["RUN_ID"]: r for r in cps.runs(conn, limit=500)}
    for r in rows:
        r["GRID_OK"] = r["GRID"] in have
        r["PLAN_TABLE"] = have.get(r["GRID"])
        r["MODE_TEXT"] = cps.MODE_TEXT.get(r["UPDATE_MODE"], r["UPDATE_MODE"])
        lr = last.get(r.get("LAST_RUN_ID"))
        r["LAST_RUN"] = {k: lr.get(k) for k in ("RUN_ID", "STATUS", "MONTH", "STARTED_AT", "ENDED_AT", "CHANGED", "ERRORS",
                                                "REQ_ID", "REQ_STATUS", "MESSAGE", "LOAD_ID")} if lr else None
        r["RUNNING"] = bool(r.get("RUN_LOCK"))
        for k in ("UPDATED_AT", "NEXT_TRY_AT", "RUN_LOCK_AT", "VIEW_AT", "MONTH_LOAD_AT"):
            r[k] = r[k].isoformat(sep=" ", timespec="seconds") if r.get(k) else None
        # the grid's own view + job not yet made / its table not yet the raw one-month rows (Set up jobs)
        info = r.get("TABLE_INFO") or {}
        r["NEEDS_SETUP"] = bool(r.get("SF_NAME") and (not r["JOB"] or (r["OWN_JOB"] and info.get("SHAPE") != "RAW")))
        r["NEW_LOAD"] = bool(r["JOB"] and r["JOB"]["LOAD_ID"] and int(r.get("LAST_LOAD_ID") or 0) < int(r["JOB"]["LOAD_ID"]))
        r.pop("RUN_LOCK", None)
        r.pop("LAST_STAMP", None)
    setup = [{"GRID": r["GRID"], "VIEW": cps.view_object(r["SF_NAME"]), "TABLE": cps.target_table(r["SF_NAME"]),
              "JOB_NAME": cps.job_name(r["GRID"]), "SOURCE": cps.source_view(r["SF_NAME"]),
              "WATCH": cps.watch_tables(r["SF_NAME"])} for r in rows if r.get("SF_NAME")]
    missing = sum(1 for r in rows if r.get("SF_NAME") and not r["JOB"])
    stale = sum(1 for r in rows if r["NEEDS_SETUP"])
    return APIResponse(success=True, data={"links": rows, "month": cps.month_of().isoformat(),
                                           "admin": cpp.is_admin(current_user.role_codes), "modes": cps.MODE_TEXT,
                                           "setup": setup, "missing": missing, "stale": stale,
                                           "default_schedule": cps.DEFAULT_SCHEDULE},
                       message=f"{len(rows)} monthly plan link(s)")


@router.put("/sf-links/{grid}", response_model=APIResponse)
def sf_link_save(grid: str, req: SfLinkReq, current_user: User = Depends(VIEW)):
    """Save a link (admins): its job, after each load on / off, for approval or straight in, the checks. The job's
    schedule is Get Data's."""
    _admin_only(current_user, "changes a monthly plan link")
    data = _run(cps.save_link, get_data_engine(), current_user.username, grid, req.gd_job_id, req.on_load,
                req.update_mode, req.fix, req.allow_new, req.allow_unlisted)
    if isinstance(data, JSONResponse):
        return data
    return _ok(data, f"{grid.upper()}: settings saved")


@router.get("/sf-sources", response_model=APIResponse)
def sf_sources(current_user: User = Depends(VIEW)):
    """What Add grid offers: the CONT% grids (listed or not) and the planners' VW_MTF_CONT_<X> views in Snowflake with
    the grid reading each."""
    with get_data_engine().connect() as conn:
        data = cps.sources(conn)
    return APIResponse(success=True, data=data, message=f"{len(data['VIEWS'])} monthly plan view(s) in Snowflake")


@router.post("/sf-links", response_model=APIResponse)
def sf_link_add(req: SfGridReq, current_user: User = Depends(VIEW)):
    """Add a grid to Monthly plans (admins): checked, linked (after each load on, for approval), its Get Data view +
    job made and loaded once."""
    _admin_only(current_user, "adds a grid to Monthly plans")
    data = _run(cps.add_grid, get_data_engine(), current_user.username, req.grid, req.sf_name, req.run)
    if isinstance(data, JSONResponse):
        return data
    st = data.get("SETUP") or {}
    if st.get("ERROR"):
        return APIResponse(success=False, data=data,
                           message=f"{data['GRID']} added, but its Get Data job is not ready: {st['ERROR']} — Set up jobs tries again")
    loaded = f", load #{st['RUN_ID']} started" if st.get("RUN_ID") else ""
    return _ok(data, f"{data['GRID']} added — reads VW_MTF_CONT_{data['SF_NAME']}; Get Data job #{st.get('JOB_ID') or '—'} "
                     f"{st.get('JOB_DONE') or ''}{loaded}")


@router.delete("/sf-links/{grid}", response_model=APIResponse)
def sf_link_remove(grid: str, job_off: bool = True, current_user: User = Depends(VIEW)):
    """Take a grid off Monthly plans (admins): the link deleted, its Get Data job switched off (job_off); the job, its
    table, the history, the plan table and requests already sent stay."""
    _admin_only(current_user, "removes a grid from Monthly plans")
    data = _run(cps.remove_grid, get_data_engine(), current_user.username, grid, job_off)
    if isinstance(data, JSONResponse):
        return data
    job = f"; Get Data job {data['JOB_NAME']} switched off (kept)" if data["JOB_OFF"] else ""
    return _ok(data, f"{data['GRID']} removed from Monthly plans{job}")


@router.post("/sf-setup", response_model=APIResponse)
def sf_setup(req: SfSetupReq, current_user: User = Depends(VIEW)):
    """Set up jobs (admins): the views V_GD_CONT_<X> in Snowflake (the planners' rows of the month running now, as
    they are) and the jobs CONT_PLAN_<GRID> in Get Data (Full replace; a new one On a schedule, daily 00:15, 11:00, 14:00,
    17:00 IST - an existing one keeps its trigger), each grid linked to its job; run True = start a load of each,
    'changed' = of each whose view or job was made (again)."""
    _admin_only(current_user, "sets up the Get Data jobs")
    run = "changed" if str(req.run).lower() == "changed" else bool(req.run)
    data = _run(cps.setup_jobs, get_data_engine(), current_user.username, run, req.grids)
    bad = [r["GRID"] for r in data if r["ERROR"]]
    made = sum(1 for r in data if r["JOB_DONE"] == "made")
    changed = sum(1 for r in data if not r["ERROR"] and r["JOB_DONE"] != "made"
                  and (r["VIEW_DONE"] != "kept" or r["JOB_DONE"].startswith("changed")))
    msg = (f"{made} job(s) made, {changed} brought up to date, {len(data) - made - changed - len(bad)} already so"
           + (f"; {sum(1 for r in data if r['RUN_ID'])} load(s) started" if run else "")
           + (f"; failed: {', '.join(bad)}" if bad else ""))
    return APIResponse(success=not bad, data=data, message=msg)


@router.post("/sf-links/{grid}/load", response_model=APIResponse)
def sf_load_now(grid: str, current_user: User = Depends(VIEW)):
    """Load now (admins): the grid's Get Data job, fresh from Snowflake — Get Data › Runs shows it; with 'after each
    load' on, the update runs on it."""
    _admin_only(current_user, "starts a Get Data load")
    data = _run(cps.load_now, get_data_engine(), grid, current_user.username)
    return _ok(data, f"{grid.upper()}: Get Data run #{data['GD_RUN_ID']} " + ("started" if data["STARTED"] else "is going on"))


@router.get("/sf-runs", response_model=APIResponse)
def sf_runs(grid: Optional[str] = None, limit: int = 200, current_user: User = Depends(VIEW)):
    with get_data_engine().connect() as conn:
        data = cps.runs(conn, grid, max(1, min(int(limit), 1000)))
    return APIResponse(success=True, data=data, message=f"{len(data)} run(s)")


@router.post("/sf-links/{grid}/run", response_model=APIResponse)
def sf_run_now(grid: str, month: str = "", current_user: User = Depends(VIEW)):
    """Update now: the link's run on the job's last load, in the background — the changed plans go for approval or
    straight to the plan table, as the link says."""
    _admin_only(current_user, "runs a monthly plan link")
    rid = _run(cps.run_now, get_data_engine(), grid, current_user.username, month or None)
    return _ok({"RUN_ID": rid}, f"{grid.upper()}: run #{rid} started")


@router.get("/sf-months", response_model=APIResponse)
def sf_months(grid: str, current_user: User = Depends(UPLOAD)):
    """The months the grid's Get Data table holds, and the load it holds."""
    with get_data_engine().connect() as conn:
        lk = _run(cps.link, conn, grid)
        table = _run(_job_table, lk)
        data = _run(cps.months, conn, table)
    return APIResponse(success=True, data={"months": data, "now": cps.month_of().isoformat(), "table": table,
                                           "job": lk["JOB"], "info": lk.get("TABLE_INFO")},
                       message=f"{len(data)} month(s) in {table}")


@router.get("/sf-links/{grid}/compare", response_model=APIResponse)
def sf_compare(grid: str, month: str = "", maj_cat: str = "", current_user: User = Depends(VIEW),
               scope: Scope = Depends(get_data_scope)):
    """The month of the grid's Get Data table against its plan table, checked as the link's run would - nothing is
    written. No maj_cat: per MAJ_CAT how many plans change; maj_cat: that MAJ_CAT in Wide, today % -> monthly plan %
    per store and value. Only the user's data scope is read."""
    if maj_cat and not scope.allows(majcat=cp._skey(maj_cat)):
        raise HTTPException(status_code=403, detail=f"{maj_cat.upper()} is outside your data scope.")

    def work():
        keep = None if scope.unlimited else (lambda s, mc: _allows_plan(scope, s, mc))
        with get_data_engine().connect() as conn:
            return cps.compare(conn, grid, month or None, maj_cat or None, current_user.username, keep,
                               lambda s, mc: _allows_plan(scope, s, mc))
    data = _run(work)
    if isinstance(data, JSONResponse):
        return data
    what = f"{data['MAJ_CAT']}: {len(data['ROWS'])} plan(s)" if maj_cat else f"{len(data['MAJ_CATS'])} MAJ_CAT(s)"
    return APIResponse(success=True, data=data, message=f"{grid.upper()} {data['MONTH'][:7]} - {what}")


@router.get("/sf-links/{grid}/download")
def sf_download(grid: str, month: str = "", maj_cat: str = "", layout: str = "wide",
                current_user: User = Depends(UPLOAD), scope: Scope = Depends(get_data_scope)):
    """The month of the grid's Get Data table converted to an Upload file, CONT in %: layout wide (GRID, ST_CD, MAJ_CAT,
    a column per value) or long (GRID, ST_CD, MAJ_CAT, VALUE, CONT_PCT); maj_cat = only these MAJ_CATs. Only the
    user's data scope."""
    mcs = _mcs(maj_cat)
    out = [m for m in mcs if not scope.allows(majcat=m)]
    if out:
        raise HTTPException(status_code=403, detail=f"Outside your data scope: {', '.join(out[:10])}")
    lay = "long" if str(layout).lower() == "long" else "wide"

    def work():
        keep = None if scope.unlimited else (lambda s, mc: _allows_plan(scope, s, mc))
        with get_data_engine().connect() as conn:
            df, info, lk = cps.wide_frame(conn, grid, month or None, mcs or None, keep, lay)
        m = cps.month_of(month or None)
        about = [f"Grid {lk['GRID']}: the monthly plan of {cps.month_text(m)} from {info['TABLE']} (Get Data job "
                 f"{lk['JOB']['JOB_NAME']}, load #{lk['JOB'].get('LOAD_ID')} of {lk['JOB'].get('LOADED_AT')} IST).",
                 "Each row is a whole plan (ST_CD x MAJ_CAT): a value with no number is not in the plan (0%).",
                 HOW[lay]] + ABOUT
        name = (f"monthly_plan_{lk['GRID']}_{m.strftime('%Y-%m')}{'_' + '_'.join(mcs[:3]) if mcs else ''}"
                f"{'_long' if lay == 'long' else ''}.xlsx")
        return _xlsx(df, about), name
    res = _run(work)
    if isinstance(res, JSONResponse):
        return res
    buf, name = res
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/upload-sf")
def upload_sf(grid: str = Form(...), month: str = Form(""), maj_cat: str = Form(""), fix: str = Form("none"),
              allow_new: bool = Form(True), allow_unlisted: bool = Form(False), commit: bool = Form(False),
              report: bool = Form(False), current_user: User = Depends(UPLOAD),
              scope: Scope = Depends(get_data_scope)):
    """Check one month of the grid's monthly plan (its Get Data job's table, one row per plan — the whole plan: a value
    it does not list becomes 0%) like a filled file; maj_cat = only these MAJ_CATs. Only the user's data scope is read.
    commit = the plans that change as the user's own draft (SOURCE SNOWFLAKE, up to a whole grid)."""
    mcs = _mcs(maj_cat)

    def work():
        m = cps.month_of(month or None)
        with get_data_engine().connect() as conn:
            lk = cps.link(conn, grid)
            table = _job_table(lk)
            g = cp.grid(conn, lk["GRID"])
            keep = None if scope.unlimited else (lambda s, mc: _allows_plan(scope, s, mc))
            res, info = cps.check(conn, g, table, m, mcs, fix, allow_new,
                                  lambda s, mc: _allows_plan(scope, s, mc), current_user.username, allow_unlisted, keep)
        job = lk["JOB"]
        info.update(JOB_ID=job["JOB_ID"], JOB_NAME=job["JOB_NAME"], LOAD_ID=job["LOAD_ID"], LOADED_AT=job["LOADED_AT"],
                    LOADING=job["RUNNING"])
        label = cps.label(table, m, info, job["LOAD_ID"], job["LOADED_AT"])
        res.update(grid=g["GRID"], table=g["TABLE"], grid_from="the grid's monthly plan link", file=label, source=cps.SOURCE,
                   blank="zero", sf=info)
        res["summary"]["MAX_PLANS"] = cps.MAX_SF_PLANS          # a monthly plan's request holds a whole grid
        ok, details = res.pop("ok"), res.pop("details")
        if commit and not report:
            res["request"] = cp.commit_upload(get_data_engine(), current_user.username, _name(current_user), g["GRID"], label,
                                              ok, details, cps.SOURCE, cps.MAX_SF_PLANS)
        return res
    data = _run(work)
    return _answer(data, report, f"Monthly plan {grid.upper()} {month or 'this month'}")
