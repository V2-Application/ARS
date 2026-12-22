"""
Reports › Grid Hierarchy — ARS_GRID_HIERARCHY per MAJ_CAT, edited with history.

    GET  /grid-hierarchy-report                  kpis, grids, columns, uses, matrix, checks
    POST /grid-hierarchy-report/save             submit changes (from a date, to a date or Continue; remarks) for approval —
                                                 written at once for an admin / the top-level approver
    POST /grid-hierarchy-report/route            who would approve these changes (the Save dialog shows it) —
                                                 Settings › Approvals: the Grid Hierarchy row, its set and engine
    GET  /grid-hierarchy-report/requests         requests: box mine | approve | all
    GET  /grid-hierarchy-report/requests/{id}    one request: cells, approvers and parts, log, mails
    POST /grid-hierarchy-report/requests/{id}/withdraw | /decide   maker withdraws / approver decides
    POST /grid-hierarchy-report/requests/{id}/resubmit  maker resends a returned request (as it is or corrected)
    GET  /grid-hierarchy-report/inbox            the header bell's items
    GET  /grid-hierarchy-report/levels           who approves: the Grid Hierarchy rows of Settings › Approvals (read-only)
    GET  /grid-hierarchy-report/by-grid          need vs MSA stock per MAJ_CAT × grid, with a reading
    GET  /grid-hierarchy-report/by-grid/values   one MAJ_CAT × grid, value by value
    GET  /grid-hierarchy-report/by-grid/depth    its values: last run's dispatched / could still go, options
    GET  /grid-hierarchy-report/by-grid/depth/stores          one value's stores (need, options, dispatched)
    GET  /grid-hierarchy-report/by-grid/depth/store-options   one store's MSA options of the value
    GET  /grid-hierarchy-report/by-grid/depth/option-sizes    one option at the store, size (VAR_ART) by size
    GET  /grid-hierarchy-report/history          every logged change + times changed per cell
    GET  /grid-hierarchy-report/periods          dated changes (pending / running / ended)
    POST /grid-hierarchy-report/periods/{id}     cancel a pending one / end a running one now
    GET  /grid-hierarchy-report/upload-template  the matrix as .xlsx to fill in
    POST /grid-hierarchy-report/upload           read a filled file → changes + problems (nothing saved)
    GET  /grid-hierarchy-report/export           matrix + history + periods as .xlsx
Access (app.security.access_registry, ticked per role in Settings → Roles):
View = PAGE_GRID_HIERARCHY_REPORT, Edit = ACT_GRID_HIER_EDIT = Continue (a change with
no end date), Add = a change with From and To dates, Delete (cancel a dated change), Upload
(file + template), Approve (approve / return / reject; end a running dated change early) and
Export = PAGE_GRID_HIERARCHY_REPORT.<ACTION>; ADMIN has every action, like SUPER_ADMIN (the approver
mechanism, grid_hierarchy_approval.py). Who approves is set in Settings › Approvals (approval sets, engines,
the Grid Hierarchy rows); the approvers' mail links open the shared review page /approvals/mail/decide.
Every change has a From date (today or later) and either a To date or Continue.
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger
from pydantic import BaseModel

from app.database.session import get_data_engine, no_lock_wait
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, get_data_scope, has_access
from app.services.rls_scope import Scope
from app.services import grid_hierarchy_approval as gha
from app.services import grid_hierarchy_depth as depth
from app.services import grid_hierarchy_need as need
from app.services import grid_hierarchy_report as ghr

def _remember_origin(request: Request) -> None:
    """The address users open ARS on — the link in the approval mails (when Settings › Email has no app_url).
    """
    from app.services.approvals import mail as amail
    amail.remember_origin(request.headers.get("origin") or request.headers.get("referer"))


router = APIRouter(prefix="/grid-hierarchy-report", tags=["Grid Hierarchy Report"], dependencies=[Depends(_remember_origin)])

PAGE = "PAGE_GRID_HIERARCHY_REPORT"


def _admin_too(gate: RequireAccess):
    """A page gate that lets ADMIN in too — ADMIN has every action here, like SUPER_ADMIN (approver mechanism)."""
    def check(current_user: User = Depends(get_current_user)) -> User:
        if gha.is_admin(current_user.role_codes):
            return current_user
        return gate(current_user)
    return check


VIEW = RequireAccess(PAGE)
# writes live grid config read by every listing run — not auto-granted
# (SUPER_ADMIN passes), like ACT_BBA_APPROVE
DELETE = _admin_too(RequireAccess(PAGE, "DELETE"))
UPLOAD = _admin_too(RequireAccess(PAGE, "UPLOAD"))
EXPORT = RequireAccess(PAGE, "EXPORT")
APPROVE = _admin_too(RequireAccess(PAGE, "APPROVE"))


def _has(user: User, action: str) -> bool:
    """has_access for this page — ADMIN and SUPER_ADMIN have every action."""
    return gha.is_admin(user.role_codes) or has_access(user, PAGE, action)


def _need(user: User, action: str, what: str) -> None:
    if not _has(user, action):
        from app.security.dependencies import _denied
        raise HTTPException(status_code=403, detail=_denied(PAGE, action, what))


def _mobile(u: User) -> str:
    return gha.mobile_key(getattr(u, "mobile_no", "") or "")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Change(BaseModel):
    maj_cat: str
    column: str
    value: Optional[str] = None
    old: Optional[str] = None
    valid_from: Optional[str] = None   # required (today or later) — checked by the service
    valid_to: Optional[str] = None
    no_end: bool = False               # Continue: no To date, the change stays
    remarks: Optional[str] = None
    row: Optional[int] = None          # upload file row, for messages


class SaveReq(BaseModel):
    changes: List[Change]
    remarks: Optional[str] = None
    source: str = "REPORT"             # REPORT | UPLOAD
    ref: Optional[str] = None          # upload file name


class EndReq(BaseModel):
    action: str                        # cancel | end
    remarks: str


class DecideReq(BaseModel):
    action: str                        # APPROVE / RETURN / REJECT
    comment: Optional[str] = ""


class ResendReq(BaseModel):
    reply: str                                    # to the approver: what changed, or why it is right as it is
    remarks: Optional[str] = None                 # corrected: the request's remarks (default: as before)
    changes: Optional[List[Change]] = None        # corrected on the matrix: the whole new set; none = as it is
    take_today: bool = False                      # as it is, with today's values for cells changed since


def _name(u: User) -> Optional[str]:
    return getattr(u, "full_name", None)


# ── data scope (Settings › Row-Level Security) ───────────────────────────────
# Every row here is a MAJ_CAT, so only the product side of the scope applies; the
# REQ / MSA figures on a row are totals over all stores (a store scope can't split
# them). Reads are filtered per request on new dicts — By grid's 5-minute cache and
# the report build stay company-wide and are never stored scoped.
def _mc_ok(scope: Scope):
    return lambda mc: scope.allows(majcat=mc)


def _scoped_report(data: Dict[str, Any], scope: Scope) -> Dict[str, Any]:
    if scope.majcats is None:
        return data
    ok = _mc_ok(scope)
    matrix = [r for r in data.get("matrix") or [] if ok(r.get("MAJ_CAT"))]
    checks = []
    for c in data.get("checks") or []:
        all_mcs = c.get("MAJ_CATS") or []
        mcs = [m for m in all_mcs if ok(m)]
        # COUNT is the MAJ_CAT count unless the check counts something else (left as is)
        checks.append({**c, "MAJ_CATS": mcs, "COUNT": len(mcs) if c.get("COUNT") == len(all_mcs) else c.get("COUNT")})
    in_table = [r for r in matrix if not r.get("NOT_IN_TABLE")]
    msa = [r for r in matrix if r.get("IN_MSA") == "Y"]
    kpis = {**(data.get("kpis") or {}),
            "rows": len(in_table), "msa_majcats": len(msa),
            "msa_covered": sum(1 for r in msa if not r.get("NOT_IN_TABLE")),
            "msa_missing": sum(1 for r in msa if r.get("NOT_IN_TABLE")),
            "not_in_msa": sum(1 for r in in_table if r.get("IN_MSA") != "Y"),
            "msa_with_stock": sum(1 for r in msa if (r.get("MSA_FNL_Q") or 0) > 0),
            "changes": sum(int(r.get("CHANGES") or 0) for r in matrix),
            "periods_open": sum(int(r.get("PERIODS") or 0) for r in matrix),
            "majcats_changed": sum(1 for r in matrix if r.get("CHANGES") or r.get("PERIODS")),
            "issues": sum(1 for c in checks if c.get("SEVERITY") in ("High", "Medium") and c.get("COUNT"))}
    return {**data, "matrix": matrix, "checks": checks, "kpis": kpis}


def _scoped_history(data: Dict[str, Any], scope: Scope) -> Dict[str, Any]:
    if scope.majcats is None:
        return data
    ok = _mc_ok(scope)
    items = [r for r in data.get("items") or [] if ok(r.get("MAJ_CAT"))]
    return {**data, "items": items, "total": len(items),
            "summary": [s for s in data.get("summary") or [] if ok(s.get("MAJ_CAT"))],
            "saves": len({r.get("CHANGE_ID") for r in items}),
            "users": sorted({r.get("CHANGED_BY_NAME") or r.get("CHANGED_BY") for r in items} - {None})}


def _scoped_periods(data: Dict[str, Any], scope: Scope) -> Dict[str, Any]:
    if scope.majcats is None:
        return data
    ok = _mc_ok(scope)
    items = [p for p in data.get("items") or [] if ok(p.get("MAJ_CAT"))]
    counts: Dict[str, int] = {}
    for p in items:
        counts[p["STATUS"]] = counts.get(p["STATUS"], 0) + 1
    return {**data, "items": items, "counts": counts}


@router.get("", response_model=APIResponse)
def report(current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _scoped_report(ghr.build_report(conn), scope)
        data["waiting"] = gha.waiting_cells(conn)          # cells in requests waiting for approval
    k = data["kpis"]
    return APIResponse(success=True, data=data,
                       message=f"{k.get('rows', 0)} MAJ_CATs, {k.get('columns', 0)} columns, "
                               f"{k.get('changes', 0)} logged changes")


def _check_rights(user: User, changes: List[Change], source: Optional[str]) -> None:
    # Continue (no end date) is Edit; a change with a To date is Add. A change with
    # neither is refused by the service (a To date or Continue is required).
    if any(c.no_end for c in changes):
        _need(user, "EDIT", "Continue (a change with no end date)")
    if any(c.valid_to for c in changes):
        _need(user, "CREATE", "A change with From and To dates")
    if (source or "").upper() == "UPLOAD":
        _need(user, "UPLOAD", "Saving an uploaded file")


def _scope_check(scope: Scope, mcs, what: str) -> None:
    out = [m for m in mcs if not scope.allows(majcat=m)]
    if out:
        raise HTTPException(status_code=403, detail=f"{what}: {', '.join(out[:5])} is outside your data scope")


@router.post("/save", response_model=APIResponse)
def save(req: SaveReq, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Submit the changes for approval (the approver mechanism); an admin's / the top-level approver's are
    written at once."""
    _check_rights(current_user, req.changes, req.source)
    _scope_check(scope, {c.maj_cat for c in req.changes}, "Changing")
    changes = [c.model_dump(exclude_none=False) for c in req.changes]
    for c in changes:                  # "old" absent = no conflict check; keep None as "was blank"
        c.setdefault("old", None)
    try:
        out = gha.submit(get_data_engine(), changes, req.remarks or "", current_user.username, _name(current_user),
                         _mobile(current_user), current_user.role_codes, source=req.source, ref=req.ref)
    except ghr.ConflictError as e:
        return JSONResponse(status_code=409, content={"success": False, "detail": str(e),
                                                      "conflicts": e.conflicts})
    except ghr.UploadErrors as e:
        return JSONResponse(status_code=400, content={"success": False, "detail": str(e),
                                                      "errors": e.errors})
    except gha.OutOfDate as e:
        return JSONResponse(status_code=409, content={"success": False, "detail": str(e), "cells": e.cells})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    a = out.get("applied")
    if a:
        parts = [f"{a['cells']} value(s) changed now" if a["cells"] else None,
                 f"{a['periods_pending']} dated change(s) waiting for their From date" if a["periods_pending"] else None,
                 f"{a['periods_running']} with a To date (old value comes back after it)" if a["periods_running"] else None]
        return APIResponse(success=True, data=out,
                           message=f"REQ-{out['REQ_ID']} saved — no approval needed ({out.get('DIRECT')}): "
                                   + "; ".join(p for p in parts if p)
                                   + (f" (+{a['followed']} MERGE follow)" if a["followed"] else ""))
    return APIResponse(success=True, data=out,
                       message=f"REQ-{out['REQ_ID']} is waiting for approval — {out.get('WAITING_FOR') or 'the approvers'}")


@router.post("/route", response_model=APIResponse)
def route(req: SaveReq, current_user: User = Depends(VIEW)):
    """Who would approve these changes (the Save dialog shows it before submitting): no approval needed, the
    approvers and their parts, or why it cannot be submitted."""
    changes = [c.model_dump(exclude_none=False) for c in req.changes]
    with get_data_engine().connect() as conn:
        try:
            data = gha.route(conn, changes, current_user.username, _mobile(current_user), current_user.role_codes)
        except ValueError as e:
            return APIResponse(success=True, data={"ERROR": str(e)}, message=str(e))
    data.pop("STATS", None)
    data.pop("ENTRIES", None)
    return APIResponse(success=True, data=data, message="no approval needed" if data.get("DIRECT") else "approvers found")


def _run(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except gha.OutOfDate as e:
        return JSONResponse(status_code=409, content={"success": False, "detail": str(e), "cells": e.cells})
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _ok(data, message: str):
    return data if isinstance(data, JSONResponse) else APIResponse(success=True, data=data, message=message)


@router.get("/requests", response_model=APIResponse)
def requests(box: str = "mine", current_user: User = Depends(VIEW)):
    with get_data_engine().connect() as conn:
        rows = gha.list_requests(conn, current_user.username, current_user.role_codes, _mobile(current_user), box,
                                 has_right=_has(current_user, "APPROVE"))
    return APIResponse(success=True, data=rows, message=f"{len(rows)} request(s)")


@router.get("/requests/{req_id}", response_model=APIResponse)
def request(req_id: int, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _run(gha.request_detail, conn, req_id, current_user.username, current_user.role_codes,
                    _mobile(current_user), _has(current_user, "APPROVE"))
    if isinstance(data, dict) and not data.get("MINE") and scope.majcats is not None:
        keep = [c for c in data["cells"] if scope.allows(majcat=c["MAJ_CAT"])]
        if not keep:
            raise HTTPException(status_code=403, detail=f"REQ-{req_id}: no MAJ_CAT of it is in your data scope")
        data["cells_hidden"] = len(data["cells"]) - len(keep)
        data["cells"] = keep
    return _ok(data, f"REQ-{req_id}: {data['STATUS_TEXT'] if isinstance(data, dict) else ''}")


@router.post("/requests/{req_id}/withdraw", response_model=APIResponse)
def withdraw(req_id: int, current_user: User = Depends(VIEW)):
    data = _run(gha.withdraw, get_data_engine(), current_user.username, _name(current_user), req_id, _mobile(current_user))
    return _ok(data, f"REQ-{req_id} withdrawn")


@router.post("/requests/{req_id}/resubmit", response_model=APIResponse)
def resubmit(req_id: int, req: ResendReq, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """The maker sends a returned request again — the same REQ number, a new round: as it is (with a reply) or
    corrected on the matrix. Checked as a new submit; the rights of what it holds are checked as for a save."""
    if req.changes is not None:
        _check_rights(current_user, req.changes, None)
        _scope_check(scope, {c.maj_cat for c in req.changes}, "Changing")
        changes = [c.model_dump(exclude_none=False) for c in req.changes]
        for c in changes:
            c.setdefault("old", None)
    else:
        with get_data_engine().connect() as conn:
            lines = gha._lines(conn, req_id) if gha._exists(conn, gha.REQ) else []
        _check_rights(current_user, [Change(maj_cat=x["MAJ_CAT"], column=x["COLUMN_NAME"], no_end=bool(x["NO_END"]),
                                            valid_to=x["VALID_TO"] and x["VALID_TO"].isoformat()) for x in lines], None)
        changes = None
    try:
        out = gha.resubmit(get_data_engine(), req_id, current_user.username, _name(current_user), _mobile(current_user),
                           current_user.role_codes, req.reply, changes, req.remarks, req.take_today)
    except ghr.UploadErrors as e:
        return JSONResponse(status_code=400, content={"success": False, "detail": str(e), "errors": e.errors})
    except gha.OutOfDate as e:
        return JSONResponse(status_code=409, content={"success": False, "detail": str(e), "cells": e.cells, "take_today": True})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if out.get("applied"):
        return APIResponse(success=True, data=out, message=f"REQ-{req_id} resent and written — no approval needed ({out.get('DIRECT')})")
    return APIResponse(success=True, data=out, message=f"REQ-{req_id} resent (round {out.get('ROUND')}) — waiting for "
                                                       f"{out.get('WAITING_FOR') or 'approval'}")


@router.post("/requests/{req_id}/decide", response_model=APIResponse)
def decide(req_id: int, req: DecideReq, current_user: User = Depends(APPROVE)):
    data = _run(gha.decide, get_data_engine(), current_user.username, _name(current_user), current_user.role_codes,
                req_id, req.action, req.comment or "", _mobile(current_user))
    if isinstance(data, JSONResponse):
        return data
    if data.get("applied"):
        a = data["applied"]
        msg = (f"approved and written — {', '.join(a.get('MCS') or [])}: {gha._written_text(a) or 'nothing changed'}"
               + (f"; {', '.join(a['LEFT'])} waits for its approver" if a.get("LEFT") else "; all written"))
    elif req.action.upper() == "APPROVE":
        msg = "approved — " + (f"it waits for {data['WAITING_FOR']}" if data.get("WAITING_FOR") else "the rest waits")
    else:
        msg = {"RETURN": "returned to the maker", "REJECT": "rejected"}.get(req.action.upper(), "")
    return APIResponse(success=True, data=data, message=f"REQ-{req_id} {msg}")


@router.get("/inbox", response_model=APIResponse)
def inbox(current_user: User = Depends(VIEW)):
    """The Grid Hierarchy part of the header bell (the bell itself reads GET /approvals/inbox, every module):
    requests waiting for this user's approval, then what happened to the user's own requests and to requests
    the user could approve (last 7 days); admins also see top-level approvers' changes written without approval."""
    with get_data_engine().connect() as conn:
        conn = no_lock_wait(conn)
        waiting = gha.list_requests(conn, current_user.username, current_user.role_codes, _mobile(current_user),
                                    "approve", has_right=_has(current_user, "APPROVE"))
        data = gha.inbox(conn, current_user.username, current_user.role_codes, _mobile(current_user), waiting)
    return APIResponse(success=True, data=data, message=f"{len(waiting)} waiting for your approval")


@router.get("/levels", response_model=APIResponse)
def levels(current_user: User = Depends(VIEW)):
    """Who approves Grid Hierarchy changes (read-only — edited in Settings › Approvals): the Grid Hierarchy
    rows in order, each with its condition, engine and its set's levels and people."""
    from app.services.approvals import registry, store, views
    c = registry.get(gha.MODULE)
    eng = get_data_engine()
    with eng.begin() as conn:
        store.ready(conn, c)
    with eng.connect() as conn:
        data = views.module_rows(conn, c)
    return APIResponse(success=True, data=data, message=f"{len(data)} approval row(s)")


@router.get("/by-grid", response_model=APIResponse)
def by_grid(refresh: bool = False, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = need.by_grid(conn, refresh)          # shared 5-minute read: filter a copy
    if scope.majcats is not None:
        rows = [r for r in data["rows"] if scope.allows(majcat=r.get("MAJ_CAT"))]
        counts: Dict[str, int] = {}
        for r in rows:
            if r.get("IN_MSA_STOCK"):
                counts[r["STATE"]] = counts.get(r["STATE"], 0) + 1
        data = {**data, "rows": rows, "counts": counts}
    return APIResponse(success=True, data=data,
                       message=f"{len(data['rows'])} MAJ_CAT × grid rows (read {data['computed_at']})")


@router.get("/by-grid/values", response_model=APIResponse)
def by_grid_values(maj_cat: str, grid: str, current_user: User = Depends(VIEW),
                   scope: Scope = Depends(get_data_scope)):
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    try:
        with get_data_engine().connect() as conn:
            data = need.grid_values(conn, maj_cat, grid)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, data=data, message=f"{len(data['values'])} value(s)")


def _depth_call(fn, *args):
    try:
        with get_data_engine().connect() as conn:
            return fn(conn, *args)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:                       # run snapshot purged / unreadable
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/by-grid/depth", response_model=APIResponse)
def by_grid_depth(maj_cat: str, grid: str, current_user: User = Depends(VIEW),
                  scope: Scope = Depends(get_data_scope)):
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    data = _depth_call(depth.depth, maj_cat, grid)
    run = data.get("run")
    return APIResponse(success=True, data=data,
                       message=f"Last run {run['BATCH_ID']}" if run else "No approved run has this MAJ_CAT")


@router.get("/by-grid/depth/stores", response_model=APIResponse)
def by_grid_depth_stores(maj_cat: str, grid: str, value: str, current_user: User = Depends(VIEW),
                         scope: Scope = Depends(get_data_scope)):
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    data = _depth_call(depth.depth_stores, maj_cat, grid, value)
    if scope.stores is not None:                    # store rows only; the value's totals stay company-wide
        data = {**data, "stores": [r for r in data["stores"] if scope.allows(store=r.get("WERKS"))]}
    return APIResponse(success=True, data=data, message=f"{len(data['stores'])} store(s)")


@router.get("/by-grid/depth/store-options", response_model=APIResponse)
def by_grid_depth_store_options(maj_cat: str, grid: str, value: str, werks: str,
                                current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    if not scope.allows(store=werks):
        raise HTTPException(status_code=403, detail=f"Store {werks} is outside your data scope")
    data = _depth_call(depth.depth_store_options, maj_cat, grid, value, werks)
    return APIResponse(success=True, data=data, message=f"{len(data['items'])} option(s)")


@router.get("/by-grid/depth/option-sizes", response_model=APIResponse)
def by_grid_depth_option_sizes(maj_cat: str, grid: str, value: str, werks: str, gen_art: str, clr: str,
                               current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    if not scope.allows(store=werks):
        raise HTTPException(status_code=403, detail=f"Store {werks} is outside your data scope")
    data = _depth_call(depth.depth_option_sizes, maj_cat, grid, value, werks, gen_art, clr)
    return APIResponse(success=True, data=data, message=f"{len(data['sizes'])} size(s)")


@router.get("/history", response_model=APIResponse)
def history(maj_cat: Optional[str] = None, current_user: User = Depends(VIEW),
            scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _scoped_history(ghr.history(conn, maj_cat), scope)
    return APIResponse(success=True, data=data, message=f"{data['total']} change(s) in {data['saves']} save(s)")


@router.get("/periods", response_model=APIResponse)
def periods(status: Optional[str] = None, maj_cat: Optional[str] = None,
            current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _scoped_periods(ghr.periods(conn, status, maj_cat), scope)
    data["job"] = ghr.grid_hierarchy_scheduler.last
    return APIResponse(success=True, data=data, message=f"{len(data['items'])} dated change(s)")


@router.post("/periods/{period_id}", response_model=APIResponse)
def end_period(period_id: int, req: EndReq, current_user: User = Depends(DELETE)):
    if req.action.lower() == "end":                # ending a running one early changes the value: approvers only
        _need(current_user, "APPROVE", "Ending a running dated change early")
    try:
        out = ghr.end_period(get_data_engine(), period_id, req.action.lower(), current_user.username,
                             _name(current_user), req.remarks)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIResponse(success=True, data=out, message=f"Period #{period_id}: {out['status'].lower()}")


@router.get("/upload-template")
def upload_template(all_rows: bool = False, current_user: User = Depends(UPLOAD)):
    with get_data_engine().connect() as conn:
        body = ghr.upload_template(conn, all_rows)
    fname = f"grid_hierarchy_upload_{datetime.now():%Y%m%d_%H%M}.xlsx"
    return StreamingResponse(io.BytesIO(body), media_type=XLSX,
                             headers={"Content-Disposition": f"attachment; filename={fname}"})


@router.post("/upload", response_model=APIResponse)
def upload(file: UploadFile = File(...), remarks: str = Form(""), current_user: User = Depends(UPLOAD)):
    body = file.file.read()
    if len(body) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File is larger than 20 MB.")
    try:
        data = ghr.parse_upload(get_data_engine(), body, file.filename or "upload", remarks,
                                current_user.username, _name(current_user),
                                can_continue=_has(current_user, "EDIT"),
                                can_to=_has(current_user, "CREATE"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"[grid-hier-report] upload preview {file.filename} by {current_user.username}: "
                f"{len(data['changes'])} change(s), {len(data['errors'])} problem(s)")
    return APIResponse(success=True, data=data,
                       message=f"{len(data['changes'])} change(s) ready, {len(data['errors'])} problem(s)")


@router.get("/export")
def export(current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _scoped_report(ghr.build_report(conn), scope)
        hist = _scoped_history(ghr.history(conn, limit=100000), scope)
        per = _scoped_periods(ghr.periods(conn), scope)
    how = {"REPORT": "Edited", "UPLOAD": "Uploaded", "MERGE_FOLLOW": "Followed parent",
           "PERIOD_START": "Period started", "PERIOD_END": "Back to old value"}
    sheets = {
        "MAJ_CAT matrix": pd.DataFrame(data["matrix"]).drop(columns=["NOT_IN_TABLE", "_H", "_P"], errors="ignore"),
        "Change history": pd.DataFrame([{
            "CHANGED_AT (IST)": h["CHANGED_AT"], "CHANGED_BY": h["CHANGED_BY_NAME"] or h["CHANGED_BY"],
            "USER": h["CHANGED_BY"], "MAJ_CAT": h["MAJ_CAT"], "COLUMN": h["COLUMN_NAME"],
            "FROM": h["OLD_VALUE"] if h["ACTION"] != "INSERT" else "(no row)", "TO": h["NEW_VALUE"],
            "HOW": how.get(h["SOURCE"], h["SOURCE"]), "PERIOD_FROM": h["PERIOD_FROM"], "PERIOD_TO": h["PERIOD_TO"],
            "FILE / REQUEST": h["REF"], "APPROVED BY": h.get("APPROVED_BY"), "REMARKS": h["REMARKS"], "SAVE": h["CHANGE_ID"],
        } for h in hist["items"]], columns=["CHANGED_AT (IST)", "CHANGED_BY", "USER", "MAJ_CAT", "COLUMN", "FROM",
                                            "TO", "HOW", "PERIOD_FROM", "PERIOD_TO", "FILE", "REMARKS", "SAVE"]),
        "Times changed": pd.DataFrame([{
            "MAJ_CAT": s["MAJ_CAT"], "COLUMN": s["COLUMN_NAME"], "TIMES": s["TIMES"],
            "FIRST_AT": s["FIRST_AT"], "FIRST_FROM": s["FIRST_FROM"], "LAST_AT": s["LAST_AT"],
            "LAST_BY": s["LAST_BY"], "LAST_FROM": s["LAST_FROM"], "LAST_TO": s["LAST_TO"],
            "LAST_REMARKS": s["LAST_REMARKS"], "CHANGED_BY": s["BY"],
        } for s in hist["summary"]], columns=["MAJ_CAT", "COLUMN", "TIMES", "FIRST_AT", "FIRST_FROM", "LAST_AT",
                                              "LAST_BY", "LAST_FROM", "LAST_TO", "LAST_REMARKS", "CHANGED_BY"]),
        "Dated changes": pd.DataFrame([{
            "#": p["ID"], "STATUS": p["STATUS"], "MAJ_CAT": p["MAJ_CAT"], "COLUMN": p["COLUMN_NAME"],
            "NEW_VALUE": p["NEW_VALUE"], "OLD_VALUE": p["OLD_VALUE"], "FROM": p["VALID_FROM"], "TO": p["VALID_TO"],
            "BY": p["CREATED_BY_NAME"] or p["CREATED_BY"], "CREATED_AT": p["CREATED_AT"], "REMARKS": p["REMARKS"],
            "STARTED_AT": p["STARTED_AT"], "ENDED_AT": p["ENDED_AT"], "ENDED_BY": p["ENDED_BY_NAME"] or p["ENDED_BY"],
            "END_REMARKS": p["END_REMARKS"], "NOTE": p["NOTE"], "FILE": p["REF"],
        } for p in per["items"]], columns=["#", "STATUS", "MAJ_CAT", "COLUMN", "NEW_VALUE", "OLD_VALUE", "FROM", "TO",
                                           "BY", "CREATED_AT", "REMARKS", "STARTED_AT", "ENDED_AT", "ENDED_BY",
                                           "END_REMARKS", "NOTE", "FILE"]),
    }
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    buf.seek(0)
    fname = f"grid_hierarchy_{datetime.now():%Y%m%d_%H%M}.xlsx"
    logger.info(f"[grid-hier-report] export {fname}: {len(data['matrix'])} MAJ_CATs, {hist['total']} changes")
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f"attachment; filename={fname}"})
