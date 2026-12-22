"""Pending Allocation › BDC Check — a generated BDC against SAP ZSTODO5's upload rules (2026-11-30).

GET  /pend-alc/bdc-check/bdcs?days=14            open BDC NOs to pick from (no line DO'd, not hand-closed) + the last check of each
POST /pend-alc/bdc-check/run                     start a check (background) → run_id      (RUN; open BDCs only, see not_open)
GET  /pend-alc/bdc-check/runs                    past checks
GET  /pend-alc/bdc-check/runs/{id}               one check: state / progress, then the summary
GET  /pend-alc/bdc-check/runs/{id}/issues        every problem line + the fix lists
GET  /pend-alc/bdc-check/runs/{id}/excel         the report (SUMMARY, ISSUES, one sheet per team)  (EXPORT)

Read only: nothing is written to SAP, ARS_PEND_ALC or ARS_BDC_HISTORY — only the check's own two tables
(ARS_BDC_CHECK_RUN / ARS_BDC_CHECK_ISSUE). Rules and sources: app/services/bdc_check_service.py.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from app.database.session import get_data_engine
from app.models.rbac import User
from app.security.dependencies import RequireAccess
from app.services import bdc_check_service as BC

router = APIRouter(prefix="/pend-alc/bdc-check", tags=["Pending Allocation"])
PG = "PAGE_PEND_BDC_CHECK"


class RunBody(BaseModel):
    bdc_nos: List[str]
    with_sap: Optional[bool] = True


def _engine():
    """Where the BDC lines are (ARS_BDC_HISTORY) — read only."""
    return get_data_engine()


def _store():
    """Where the check's own tables are (ARS_BDC_CHECK_RUN / _ISSUE) — the same database in ARS."""
    return get_data_engine()


def _who(u: User) -> str:
    return getattr(u, "username", None) or str(getattr(u, "id", "") or "")


@router.get("/bdcs")
def bdc_check_bdcs(days: int = Query(14, ge=1, le=120),
                   current_user: User = Depends(RequireAccess(PG, "VIEW"))):
    with _engine().connect() as conn, _store().connect() as sconn:
        rows = BC.bdc_list(conn, days, store_conn=sconn)
        busy = BC.running(sconn)
    return {"success": True, "data": rows, "running": busy,
            "checks": [{"code": k, "level": v[0], "title": v[1], "sap_says": v[2], "fix_by": v[3]}
                       for k, v in BC.CHECKS.items()]}


@router.post("/run")
def bdc_check_run(body: RunBody, current_user: User = Depends(RequireAccess(PG, "RUN"))):
    try:
        run_id = BC.start(_engine(), body.bdc_nos, _who(current_user), with_sap=body.with_sap is not False,
                          store_eng=_store())
    except BC.BdcCheckError as e:
        raise HTTPException(409 if "already running" in str(e) else 400, str(e))
    return {"success": True, "run_id": run_id}


@router.get("/runs")
def bdc_check_runs(limit: int = Query(40, ge=1, le=200),
                   current_user: User = Depends(RequireAccess(PG, "VIEW"))):
    with _store().connect() as conn:
        return {"success": True, "data": BC.list_runs(conn, limit)}


@router.get("/runs/{run_id}")
def bdc_check_run_get(run_id: int, current_user: User = Depends(RequireAccess(PG, "VIEW"))):
    with _store().connect() as conn:
        r = BC.get_run(conn, run_id)
    if not r:
        raise HTTPException(404, f"No BDC check {run_id}")
    return {"success": True, "data": r}


@router.get("/runs/{run_id}/issues")
def bdc_check_issues(run_id: int, current_user: User = Depends(RequireAccess(PG, "VIEW"))):
    with _store().connect() as conn:
        r = BC.get_run(conn, run_id)
        if not r:
            raise HTTPException(404, f"No BDC check {run_id}")
        issues = BC.get_issues(conn, run_id) if r["state"] == "DONE" else []
    return {"success": True, "data": {"issues": issues, "fix": BC.fix_lists(issues)}}


@router.get("/runs/{run_id}/excel")
def bdc_check_excel(run_id: int, current_user: User = Depends(RequireAccess(PG, "EXPORT"))):
    with _store().connect() as conn:
        r = BC.get_run(conn, run_id)
        if not r:
            raise HTTPException(404, f"No BDC check {run_id}")
        if r["state"] != "DONE":
            raise HTTPException(409, f"BDC check {run_id} is {r['state'].lower()} — the report is ready when it is done")
        issues = BC.get_issues(conn, run_id)
    data = BC.excel(r, issues)
    name = f"BDC_CHECK_{run_id}_{'_'.join(r['bdc_nos'])[:120]}.xlsx"
    return Response(content=data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
