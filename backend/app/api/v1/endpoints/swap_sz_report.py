"""
Reports › Size Swap — MSA sizes with stock and no size plan, and the size swap
(Master_ALC_INPUT_SWAP_SZ) that moves that stock onto a plan size.

    GET  /swap-sz-report            kpis, sizes without plan, plan sizes, swap table
    POST /swap-sz-report/save       add / change / delete swaps (remarks required)
    GET  /swap-sz-report/history    every logged swap change
    GET  /swap-sz-report/export     the three tables as .xlsx
Access (app.security.access_registry, ticked per role in Settings → Roles):
View = PAGE_SWAP_SZ_REPORT, Edit and Export = PAGE_SWAP_SZ_REPORT.<ACTION>.
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger
from pydantic import BaseModel

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_data_scope
from app.services.rls_scope import Scope
from app.services import swap_sz_report as ssr

router = APIRouter(prefix="/swap-sz-report", tags=["Size Swap Report"])

PAGE = "PAGE_SWAP_SZ_REPORT"
VIEW = RequireAccess(PAGE)
# writes the swap VW_MASTER_PRODUCT applies for every MSA run — not auto-granted
EDIT = RequireAccess(PAGE, "EDIT")
EXPORT = RequireAccess(PAGE, "EXPORT")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Change(BaseModel):
    maj_cat: str
    size_inv: str
    size_pln: Optional[str] = None     # blank = delete the swap
    old: Optional[str] = None          # SIZE_PLN the user saw; None = no swap row
    source: Optional[str] = None       # NO_PLAN | SWAP (tab)


class SaveReq(BaseModel):
    changes: List[Change]
    remarks: Optional[str] = None


def _scoped(data: Dict[str, Any], scope: Scope) -> Dict[str, Any]:
    # every row is a MAJ_CAT × size, so only the product side of the scope applies
    if scope.majcats is None:
        return data
    ok = lambda mc: scope.allows(majcat=mc)      # noqa: E731
    rows = [r for r in data["rows"] if ok(r["MAJ_CAT"])]
    swaps = [r for r in data["swaps"] if ok(r["MAJ_CAT"])]
    kpis = {**data["kpis"], "rows": len(rows), "majcats": len({r["MAJ_CAT"] for r in rows}),
            "fnl_q": sum(r["FNL_Q"] for r in rows), "articles": sum(r["ARTICLES"] for r in rows),
            "states": {s: {"rows": sum(1 for r in rows if r["STATE"] == s),
                           "fnl_q": sum(r["FNL_Q"] for r in rows if r["STATE"] == s)} for s in ssr.STATES},
            "swaps": len(swaps), "swaps_unplanned": sum(1 for r in swaps if r["PLAN_OK"] == "N"),
            "swaps_unplanned_q": sum(r["MSA_FNL_Q"] for r in swaps if r["PLAN_OK"] == "N"),
            "swap_states": ssr.swap_tally(swaps),
            "changes": sum(r["CHANGES"] for r in swaps)}
    return {**data, "rows": rows, "swaps": swaps, "kpis": kpis,
            "plans": {mc: p for mc, p in data["plans"].items() if ok(mc)}}


@router.get("", response_model=APIResponse)
def report(refresh: bool = False, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _scoped(ssr.build_report(conn, refresh), scope)
    k = data["kpis"]
    return APIResponse(success=True, data=data,
                       message=f"{k['rows']} size(s) without plan in {k['majcats']} MAJ_CAT(s), "
                               f"{k['fnl_q']:,} pcs; {k['swaps']} swap rows")


@router.post("/save", response_model=APIResponse)
def save(req: SaveReq, current_user: User = Depends(EDIT), scope: Scope = Depends(get_data_scope)):
    outside = sorted({c.maj_cat for c in req.changes if not scope.allows(majcat=c.maj_cat)})
    if outside:
        raise HTTPException(status_code=403, detail=f"Outside your data scope: {', '.join(outside[:10])}")
    try:
        out = ssr.save_changes(get_data_engine(), [c.model_dump() for c in req.changes], req.remarks or "",
                               current_user.username, getattr(current_user, "full_name", None))
    except ssr.ConflictError as e:
        return JSONResponse(status_code=409, content={"success": False, "detail": str(e),
                                                      "conflicts": e.conflicts})
    except ssr.SaveErrors as e:
        return JSONResponse(status_code=400, content={"success": False, "detail": str(e), "errors": e.errors})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    c = out["counts"]
    parts = [f"{c['INSERT']} added" if c["INSERT"] else None, f"{c['UPDATE']} changed" if c["UPDATE"] else None,
             f"{c['DELETE']} deleted" if c["DELETE"] else None,
             f"{out['unchanged']} unchanged" if out["unchanged"] else None]
    return APIResponse(success=True, data=out,
                       message="Swaps saved: " + ", ".join(p for p in parts if p)
                               + f" — {out['msa_fnl_q']:,} pcs of MSA stock move at the next MSA run")


@router.get("/history", response_model=APIResponse)
def history(maj_cat: Optional[str] = None, current_user: User = Depends(VIEW),
            scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = ssr.history(conn, maj_cat)
    if scope.majcats is not None:
        items = [r for r in data["items"] if scope.allows(majcat=r["MAJ_CAT"])]
        data = {**data, "items": items, "total": len(items), "saves": len({r["CHANGE_ID"] for r in items}),
                "users": sorted({r["CHANGED_BY_NAME"] or r["CHANGED_BY"] for r in items})}
    return APIResponse(success=True, data=data, message=f"{data['total']} change(s) in {data['saves']} save(s)")


@router.get("/export")
def export(current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        data = _scoped(ssr.build_report(conn), scope)
        hist = ssr.history(conn, limit=100000)
    if scope.majcats is not None:
        hist["items"] = [r for r in hist["items"] if scope.allows(majcat=r["MAJ_CAT"])]
    act = {"INSERT": "Added", "UPDATE": "Changed", "DELETE": "Deleted"}
    sheets = {
        "Sizes without plan": pd.DataFrame([{
            "SEG": r["SEG"], "DIV": r["DIV"], "SUB_DIV": r["SUB_DIV"], "MAJ_CAT": r["MAJ_CAT"],
            "INV_SZ": r["INV_SZ"], "SWAP_NOW": r["SWAP_NOW"], "FNL_Q": r["FNL_Q"],
            "VAR_ART": r["ARTICLES"], "GEN_ARTS": r["GEN_ARTS"], "FNL_Q_BY_RDC": r["RDC_Q"],
            "PLAN_SIZES": r["PLAN_LIST"],
            "SUGGESTED": ("(delete swap)" if r["SUGGEST"] and r["INV_SZ"] and r["SUGGEST"].upper() == r["INV_SZ"].upper()
                          else r["SUGGEST"]), "WHY": r["SUGGEST_WHY"],
            "STATE": r["STATE_TEXT"], "SZ_APPLICABLE": r["SZ_APPLICABLE"], "TIMES_CHANGED": r["CHANGES"],
        } for r in data["rows"]]),
        "Size swap": pd.DataFrame([{
            "SEG": r["SEG"], "DIV": r["DIV"], "SUB_DIV": r["SUB_DIV"], "MAJ_CAT": r["MAJ_CAT"],
            "SIZE_INV": r["SIZE_INV"], "SIZE_PLN": r["SIZE_PLN"], "STATE": r["STATE_TEXT"],
            "SUGGESTED": ("(delete swap)" if r["STATE"] == "INV_PLANNED" else r["SUGGEST"]), "WHY": r["SUGGEST_WHY"],
            "PLAN_SIZE": r["PLAN_OK"], "INV_SIZE_IN_PLAN": r["INV_PLANNED"],
            "MSA_FNL_Q": r["MSA_FNL_Q"], "VAR_ART": r["MSA_ARTICLES"],
            "FNL_Q_BY_RDC": " · ".join(f"{x['RDC']} {x['FNL_Q']:,}" for x in r["RDC_LIST"]),
            "MSA_SIZE": r["MSA_SZ"], "SZ_APPLICABLE": r["SZ_APPLICABLE"], "UPLOAD_DATETIME": r["UPLOAD_DATETIME"],
            "TIMES_CHANGED": r["CHANGES"],
        } for r in data["swaps"]]),
        "Plan sizes": pd.DataFrame([{"MAJ_CAT": mc, **s} for mc, sizes in sorted(data["plans"].items())
                                    for s in sizes],
                                   columns=["MAJ_CAT", "SZ", "STORES", "CO_CONT", "AVG_CONT"]),
        "Change history": pd.DataFrame([{
            "CHANGED_AT (IST)": h["CHANGED_AT"], "CHANGED_BY": h["CHANGED_BY_NAME"] or h["CHANGED_BY"],
            "USER": h["CHANGED_BY"], "MAJ_CAT": h["MAJ_CAT"], "SIZE_INV": h["SIZE_INV"],
            "FROM": h["OLD_SIZE_PLN"] if h["ACTION"] != "INSERT" else "(no swap)",
            "TO": h["NEW_SIZE_PLN"] if h["ACTION"] != "DELETE" else "(deleted)",
            "WHAT": act.get(h["ACTION"], h["ACTION"]), "MSA_SIZE": h["MSA_SZ"], "MSA_FNL_Q": h["MSA_FNL_Q"],
            "MSA_RUN": h["MSA_SEQ"], "REMARKS": h["REMARKS"], "SAVE": h["CHANGE_ID"],
        } for h in hist["items"]], columns=["CHANGED_AT (IST)", "CHANGED_BY", "USER", "MAJ_CAT", "SIZE_INV", "FROM",
                                            "TO", "WHAT", "MSA_SIZE", "MSA_FNL_Q", "MSA_RUN", "REMARKS", "SAVE"]),
    }
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    buf.seek(0)
    fname = f"size_swap_{datetime.now():%Y%m%d_%H%M}.xlsx"
    logger.info(f"[swap-sz-report] export {fname}: {len(data['rows'])} sizes, {len(data['swaps'])} swaps")
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f"attachment; filename={fname}"})
