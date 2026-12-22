"""
Reports › Slot Board — the slot counter's walls, slot lines and NO_SLOT list
(option slot plan Phase 3; app.services.slot_board). Read only.

    GET /slot-board/sources        runs with a slot count (current / parked / approved)
    GET /slot-board/totals         the current count summed (the Listing page's slot strip)
    GET /slot-board/walls          one row per store × MAJ_CAT wall, every step's figures
    GET /slot-board/lines          one wall's slot lines (slot 1 → last, NO_SLOT after)
    GET /slot-board/noslot         every NO_SLOT design of a run, store by store
    GET /slot-board/check          replay the current run's count (nothing written) and
                                   list the walls whose figures differ
Access (app.security.access_registry): View = PAGE_SLOT_BOARD; the tables' export
follows PAGE_SLOT_BOARD.EXPORT. Data scope: walls and NO_SLOT rows follow the store
and product scope (WERKS, MAJ_CAT).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_data_scope
from app.services import slot_board as sb
from app.services.rls_scope import Scope

router = APIRouter(prefix="/slot-board", tags=["Slot Board"])

PAGE = "PAGE_SLOT_BOARD"
VIEW = RequireAccess(PAGE)


def _run(fn, *args, **kw):
    try:
        with get_data_engine().connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
            return fn(conn, *args, **kw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _wall_check(werks: str, maj_cat: str, scope: Scope) -> None:
    if not scope.allows(store=werks, majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"{werks} {maj_cat} is outside your data scope")


@router.get("/sources", response_model=APIResponse)
def sources(current_user: User = Depends(VIEW)):
    data = _run(sb.sources)
    return APIResponse(success=True, data=data, message=f"{len(data)} runs with slots")


@router.get("/totals", response_model=APIResponse)
def totals(current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    data = _run(sb.totals, scope.sql("[WERKS]", "[MAJ_CAT]"))
    return APIResponse(success=True, data=data, message="no current slot count" if data is None else "ok")


@router.get("/walls", response_model=APIResponse)
def walls(session_id: Optional[str] = None, where: Optional[str] = None,
          current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    data = _run(sb.walls, session_id, where, scope.sql("[WERKS]", "[MAJ_CAT]"))
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} walls")


@router.get("/lines", response_model=APIResponse)
def lines(werks: str, maj_cat: str, session_id: Optional[str] = None, where: Optional[str] = None,
          current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    _wall_check(werks, maj_cat, scope)
    data = _run(sb.lines, werks, maj_cat, session_id, where)
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} slot lines")


@router.get("/noslot", response_model=APIResponse)
def noslot(session_id: Optional[str] = None, where: Optional[str] = None,
           current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    data = _run(sb.noslot, session_id, where, scope.sql("[WERKS]", "[MAJ_CAT]"))
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} NO_SLOT designs")


@router.get("/check", response_model=APIResponse)
def check(current_user: User = Depends(VIEW)):
    try:
        data = sb.check(get_data_engine())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    msg = (f"Same: {data['walls']} walls replayed, every step figure matches" if data["same"]
           else f"{len(data['differences'])} differences in {data['walls']} walls")
    return APIResponse(success=True, data=data, message=msg)
