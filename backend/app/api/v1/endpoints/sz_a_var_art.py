"""
Master › Size A Articles — VAR_ARTs allocation treats as size 'A' (a single-size
option: CONT 100 % of OPT_MBQ), kept in Master_ALC_INPUT_SZ_A_VAR_ART with history.

    GET  /sz-a-var-art            kpis + one row per listed VAR_ART (master, MSA, option, state)
    POST /sz-a-var-art/check      look VAR_ARTs up before adding them
    POST /sz-a-var-art/save       add / set the period of (reactivate) / remove VAR_ARTs (remarks required) —
                                  a REQUEST for approval (Settings › Approvals, module Size A Articles; requests,
                                  decisions, who approves at /approvals/r/SIZE_A/…); written at once for an
                                  admin / the set's top-level approver / a No approval row
    GET  /sz-a-var-art/history    every logged add / remove
    GET  /sz-a-var-art/export     list + history as .xlsx
Access (app.security.access_registry, ticked per role in Settings → Roles):
View = PAGE_SZ_A_VAR_ART; Add / Edit (period, reactivate) / Delete / Upload / Approve / Export =
PAGE_SZ_A_VAR_ART.<ACTION>; ADMIN and SUPER_ADMIN have every action (the approver mechanism).
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_data_scope
from app.services.rls_scope import Scope
from app.services import sz_a_var_art as sza

router = APIRouter(prefix="/sz-a-var-art", tags=["Master — Size A Articles"])

PAGE = "PAGE_SZ_A_VAR_ART"
VIEW = RequireAccess(PAGE)
EXPORT = RequireAccess(PAGE, "EXPORT")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WHAT = {"ADD": "Added", "CHANGE": "Period changed", "REACTIVATE": "Reactivated", "REMOVE": "Removed",
        "END": "Ended at stock end"}
HOW = {"PAGE": "Page", "UPLOAD": "Upload", "MSA": "MSA run", "ALLOC": "Allocation run"}


class AddItem(BaseModel):
    var_art: str
    remarks: Optional[str] = None      # own values (upload columns); blank = the save's
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    till_stock_end: Optional[bool] = None


class Period(BaseModel):
    from_date: Optional[str] = None    # YYYY-MM-DD; blank = today
    to_date: Optional[str] = None      # blank = no date end
    till_stock_end: bool = False       # also ends when its warehouse stock runs out


class SaveReq(BaseModel):
    add: List[AddItem] = []
    update: List[str] = []             # listed VAR_ARTs that take `period` (ended ones are reactivated)
    remove: List[str] = []
    period: Optional[Period] = None
    update_existing: bool = False      # an added VAR_ART already listed takes its new period
    remarks: Optional[str] = None
    source: Optional[str] = None       # PAGE | UPLOAD


class CheckReq(BaseModel):
    var_arts: List[str]


def _scoped_rows(rows: List[Dict[str, Any]], scope: Scope) -> List[Dict[str, Any]]:
    # every row is a VAR_ART of one MAJ_CAT — only the product side of the scope applies;
    # a scoped user does not see VAR_ARTs the master cannot place in a MAJ_CAT
    if scope.majcats is None:
        return rows
    return [r for r in rows if r["MAJ_CAT"] and scope.allows(majcat=r["MAJ_CAT"])]


@router.get("", response_model=APIResponse)
def report(current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = sza.build_report(conn)
    data["rows"] = _scoped_rows(data["rows"], scope)
    data["kpis"] = sza.tally(data["rows"])
    k = data["kpis"]
    return APIResponse(success=True, data=data,
                       message=f"{k['rows']} VAR_ART(s) on the Size A list — {k['with_stock']} with MSA stock "
                               f"({k['fnl_q']:,} pcs)")


@router.post("/check", response_model=APIResponse)
def check(req: CheckReq, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    try:
        with get_data_engine().connect() as conn:
            data = sza.check(conn, req.var_arts)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    for r in data["rows"]:
        r["IN_SCOPE"] = bool(r["MAJ_CAT"]) and scope.allows(majcat=r["MAJ_CAT"])
    return APIResponse(success=True, data=data,
                       message=f"{len(data['rows'])} VAR_ART(s) checked, {len(data['invalid'])} not a number")


@router.post("/save", response_model=APIResponse)
def save(req: SaveReq, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """The save as a request for approval (Settings › Approvals › Size A Articles rows): each action is its own
    tick (Add / Edit / Delete / Upload), checked as before; written at once when no approval is needed."""
    from app.api.v1.endpoints.approvals import submit_request
    from app.services.approvals import registry
    payload = {"add": [a.model_dump() for a in req.add], "update": req.update, "remove": req.remove,
               "period": req.period.model_dump() if req.period else None, "update_existing": req.update_existing,
               "remarks": req.remarks or "", "source": req.source or "PAGE"}
    if not req.add and not req.update and not req.remove:
        raise HTTPException(status_code=400, detail="Nothing to save")
    return submit_request(registry.get("SIZE_A"), payload, current_user, scope)   # checks Add / Edit / Delete / Upload


@router.get("/history", response_model=APIResponse)
def history(var_art: Optional[str] = None, current_user: User = Depends(VIEW),
            scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = sza.history(conn, var_art)
    if scope.majcats is not None:
        items = [r for r in data["items"] if r["MAJ_CAT"] and scope.allows(majcat=r["MAJ_CAT"])]
        data = {**data, "items": items, "total": len(items), "saves": len({r["CHANGE_ID"] for r in items}),
                "users": sorted({r["CHANGED_BY_NAME"] or r["CHANGED_BY"] for r in items})}
    return APIResponse(success=True, data=data, message=f"{data['total']} change(s) in {data['saves']} save(s)")


@router.get("/export")
def export(current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = sza.build_report(conn)
        hist = sza.history(conn, limit=100000)
    rows = _scoped_rows(data["rows"], scope)
    items = [h for h in hist["items"] if scope.majcats is None or (h["MAJ_CAT"] and scope.allows(majcat=h["MAJ_CAT"]))]
    sheets = {
        "Size A list": pd.DataFrame([{
            "VAR_ART": r["VAR_ART"], "MAJ_CAT": r["MAJ_CAT"], "GEN_ART_NUMBER": r["GEN_ART_NUMBER"], "CLR": r["CLR"],
            "SZ": r["SZ"], "MSA_SZ": r["MSA_SZ"], "ARTICLE_DESC": r["ARTICLE_DESC"],
            "STATUS": sza.STATUSES.get(r["STATUS"], r["STATUS"]), "FROM_DATE": r["FROM_DATE"], "END": r["END"],
            "ENDED_AT (IST)": r["ENDED_AT"], "SUGGESTION": r.get("SUGGEST"), "STATE": sza.STATES[r["STATE"]],
            "PLAN_CO_CONT_%": None if r["PLAN_CO"] is None else round(r["PLAN_CO"] * 100, 2),
            "PLAN_AVG_STORE_CONT_%": None if r["PLAN_AVG"] is None else round(r["PLAN_AVG"] * 100, 2),
            "PLAN_STORES": r["PLAN_STORES"], "MSA_STK": r["STK"], "MSA_FNL_Q": r["FNL_Q"], "FNL_Q_BY_RDC": " · ".join(f"{x['RDC']} {x['FNL_Q']:,}" for x in r["RDC_LIST"]),
            "OPTION_VARIANTS": r["OPT_SIZES"], "OTHER_SIZES_KEEP_PLAN": r["OPT_OTHER_SIZES"],
            "SZ_APPLICABLE": r["SZ_APPLICABLE"], "SEG": r["SEG"], "DIV": r["DIV"], "SUB_DIV": r["SUB_DIV"],
            "MRP": r["MRP"], "REMARKS": r["REMARKS"], "ADDED_BY": r["ADDED_BY"], "ADDED_AT (IST)": r["ADDED_AT"],
        } for r in rows], columns=["VAR_ART", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "SZ", "MSA_SZ", "ARTICLE_DESC",
                                   "STATUS", "FROM_DATE", "END", "ENDED_AT (IST)", "SUGGESTION", "STATE",
                                   "PLAN_CO_CONT_%", "PLAN_AVG_STORE_CONT_%", "PLAN_STORES", "MSA_STK", "MSA_FNL_Q", "FNL_Q_BY_RDC", "OPTION_VARIANTS", "OTHER_SIZES_KEEP_PLAN",
                                   "SZ_APPLICABLE", "SEG", "DIV", "SUB_DIV", "MRP", "REMARKS", "ADDED_BY",
                                   "ADDED_AT (IST)"]),
        "Change history": pd.DataFrame([{
            "CHANGED_AT (IST)": h["CHANGED_AT"], "CHANGED_BY": h["CHANGED_BY_NAME"] or h["CHANGED_BY"],
            "USER": h["CHANGED_BY"], "VAR_ART": h["VAR_ART"],
            "WHAT": WHAT.get(h["ACTION"], h["ACTION"]), "HOW": HOW.get(h["SOURCE"], h["SOURCE"]),
            "FROM_DATE": h.get("FROM_DATE"), "TO_DATE": h.get("TO_DATE"),
            "TILL_STOCK_END": None if h.get("TILL_STOCK_END") is None else ("Y" if h["TILL_STOCK_END"] else "N"),
            "MAJ_CAT": h["MAJ_CAT"], "GEN_ART_NUMBER": h["GEN_ART_NUMBER"], "CLR": h["CLR"], "SZ": h["SZ"],
            "MSA_STK": h.get("MSA_STK"), "MSA_FNL_Q": h["MSA_FNL_Q"],
            "MSA_RUN": h["MSA_SEQ"], "REMARKS": h["REMARKS"], "SAVE": h["CHANGE_ID"],
        } for h in items], columns=["CHANGED_AT (IST)", "CHANGED_BY", "USER", "VAR_ART", "WHAT", "HOW", "FROM_DATE",
                                    "TO_DATE", "TILL_STOCK_END", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "SZ", "MSA_STK",
                                    "MSA_FNL_Q", "MSA_RUN", "REMARKS", "SAVE"]),
    }
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    buf.seek(0)
    fname = f"size_a_var_art_{datetime.now():%Y%m%d_%H%M}.xlsx"
    logger.info(f"[size-a-var-art] export {fname}: {len(rows)} VAR_ART, {len(items)} history rows")
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f"attachment; filename={fname}"})
