"""
Reports › MSA Option Status — every option with MSA stock, company level: stock and
sizes now, what a Listing & Alloc run did with it store by store and why requirement
was not dispatched (app.services.msa_option_status). Read-only.

    GET /msa-option-status                  option rows for a run (default the latest) + run / stock source
                                            (stock = the run's own MSA snapshot; live=true → the latest MSA)
    GET /msa-option-status/stores           one option, store by store
    GET /msa-option-status/sizes            one option, variant by variant (or one store's size rows)
Access (app.security.access_registry): View = PAGE_MSA_OPTION_STATUS; the tables'
CSV export follows PAGE_MSA_OPTION_STATUS.EXPORT on the page.

Data scope (Settings › Row-Level Security): option rows follow the product scope
(MAJ_CAT); the store drill follows the store scope. An option's company figures are
the total over every store — a store scope does not split them. The report is read
company-wide once per run and cached; ~15k options make ~19 MB of JSON, so the
answer goes gzip-compressed (the browser unpacks it).
"""
from __future__ import annotations

import gzip
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_data_scope
from app.services import msa_option_status as mos
from app.services.rls_scope import Scope

router = APIRouter(prefix="/msa-option-status", tags=["MSA Option Status"])

PAGE = "PAGE_MSA_OPTION_STATUS"
VIEW = RequireAccess(PAGE)


def _run(fn, *args, **kw):
    try:
        with get_data_engine().connect() as conn:
            return fn(conn, *args, **kw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _json(payload: Dict[str, Any], request: Request, cached: Optional[Dict[str, Any]] = None) -> Response:
    """The APIResponse as JSON, gzip-compressed when the browser takes it (the unscoped
    answer of one read is packed once and kept with it)."""
    if cached is not None and "_gz" in cached:
        body, packed = cached["_gz"], True
    else:
        raw = json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")
        body, packed = gzip.compress(raw, compresslevel=5), True
        if cached is not None:
            cached["_gz"] = body
    if "gzip" not in (request.headers.get("accept-encoding") or "").lower():
        body, packed = gzip.decompress(body), False
    headers = {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"} if packed else {}
    return Response(content=body, media_type="application/json", headers=headers)


@router.get("")
def report(request: Request, session_id: Optional[str] = None, refresh: bool = False, live: bool = False,
           current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Every option with MSA stock for a run — session_id, default the latest. Stock is the run's own
    MSA snapshot; live = the latest MSA instead."""
    data = _run(mos.report, session_id, refresh, live)
    stale = data.get("stale")
    if scope.majcats is None:
        msg = f"{len(data['rows'])} options (read {data['computed_at']})"
        base = mos.public(data)
        payload = {"success": True, "message": msg, "data": base}
        # the answer is the cached read itself (packed once); a stale answer is a copy of it
        return _json(payload, request, None if stale else data)
    rows = [r for r in data["rows"] if scope.allows(majcat=r.get("MAJ_CAT"))]
    payload = {"success": True, "message": f"{len(rows)} options in your scope (read {data['computed_at']})",
               "data": mos.public(data, rows)}
    return _json(payload, request)


def _mc_check(maj_cat: str, scope: Scope) -> None:
    if not scope.allows(majcat=str(maj_cat or "").strip().upper()):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")


def _store_allow(st_cd: Optional[str], scope: Scope):
    if st_cd and not scope.allows(store=st_cd.strip().upper()):
        raise HTTPException(status_code=403, detail=f"Store {st_cd} is outside your data scope")
    return None if scope.stores is None else (lambda s: scope.allows(store=s))


@router.get("/stores", response_model=APIResponse)
def stores(maj_cat: str, gen_art: str, clr: str, session_id: Optional[str] = None,
           current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """One option of the run, store by store (OPT_TYPE / OPT_STATUS, requirement, sent, why not)."""
    _mc_check(maj_cat, scope)
    data = _run(mos.stores, maj_cat, gen_art, clr, session_id, _store_allow(None, scope))
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} stores")


@router.get("/sizes", response_model=APIResponse)
def sizes(maj_cat: str, gen_art: str, clr: str, session_id: Optional[str] = None, st_cd: Optional[str] = None,
          live: bool = False, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """One option, variant by variant: stock now, the run's pool, requirement, sent, held and why —
    over the stores in your scope, or one store (st_cd) with its own size rows."""
    _mc_check(maj_cat, scope)
    data = _run(mos.sizes, maj_cat, gen_art, clr, session_id, st_cd, _store_allow(st_cd, scope), live)
    return APIResponse(success=True, data=data, message=f"{len(data['sizes'])} variants")
