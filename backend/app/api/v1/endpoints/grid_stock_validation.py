"""
Reports › Grid Stock Validation — RDC stock per grid value against the CONT% plan
and the stores' need (app.services.grid_stock_validation). Read-only.

    GET /grid-stock-validation            rows (MAJ_CAT × value) + summary for a grid, national or one RDC
    GET /grid-stock-validation/stores     one MAJ_CAT × value, store by store
    GET /grid-stock-validation/why        one MAJ_CAT × value: stores with need, sent in the last run and why not
    GET /grid-stock-validation/articles   one MAJ_CAT × value, its RDC stock by GEN_ART × colour
    GET /grid-stock-validation/checks     store × MAJ_CAT whose plan used adds up to more than 100%
    GET /grid-stock-validation/export     values + summary + plan check as .xlsx
Access (app.security.access_registry): View = PAGE_GRID_STOCK_VALIDATION,
Export = PAGE_GRID_STOCK_VALIDATION.EXPORT.

Data scope (Settings › Row-Level Security): MAJ_CAT rows follow the product scope;
store rows (store drill, plan check) follow the store scope. A row's need is the
total over its stores (national) or the RDC's stores — a store scope does not split
it. The 5-minute read stays company-wide and is filtered per request.
"""
from __future__ import annotations

import io
from datetime import datetime
from typing import Any, Dict, Optional

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from loguru import logger

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_data_scope
from app.services import grid_stock_validation as gsv
from app.services.rls_scope import Scope

router = APIRouter(prefix="/grid-stock-validation", tags=["Grid Stock Validation"])

PAGE = "PAGE_GRID_STOCK_VALIDATION"
VIEW = RequireAccess(PAGE)
EXPORT = RequireAccess(PAGE, "EXPORT")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _report(grid, rdc, on, scope: Scope, refresh: bool = False) -> Dict[str, Any]:
    """The company-wide read, cut to the user's MAJ_CATs, then the grid on / off side."""
    data = _run(gsv.report, grid, rdc, refresh)
    rows = data["rows"] if scope.majcats is None else [r for r in data["rows"] if scope.allows(majcat=r.get("MAJ_CAT"))]
    return gsv.finish(data, rows, on)


def _mc_check(maj_cat: str, scope: Scope) -> None:
    if not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")


def _run(fn, *args, **kw):
    try:
        with get_data_engine().connect() as conn:
            return fn(conn, *args, **kw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("", response_model=APIResponse)
def report(grid: Optional[str] = None, rdc: Optional[str] = None, on: Optional[str] = None, refresh: bool = False,
           current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """on = on / off: only MAJ_CATs with the grid on / off in Grid Hierarchy."""
    data = _report(grid, rdc, on, scope, refresh)
    if data.get("building"):   # Grid Builder is rebuilding the grid: the page shows it, no rows
        return APIResponse(success=True, data=data, message=data["building"]["MESSAGE"])
    return APIResponse(success=True, data=data,
                       message=f"{len(data['rows'])} MAJ_CAT × value rows (read {data['computed_at']})")


@router.get("/stores", response_model=APIResponse)
def stores(grid: str, maj_cat: str, value: str, rdc: Optional[str] = None,
           current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    _mc_check(maj_cat, scope)
    data = _run(gsv.stores, grid, maj_cat, value, rdc)
    if scope.stores is not None:
        rows = [r for r in data["rows"] if scope.allows(store=r.get("ST_CD"))]
        counts: Dict[str, int] = {}
        for r in rows:
            counts[r["STATUS"]] = counts.get(r["STATUS"], 0) + 1
        data = {**data, "rows": rows, "counts": counts}
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} stores")


@router.get("/why", response_model=APIResponse)
def why(grid: str, maj_cat: str, value: str, rdc: Optional[str] = None,
        current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Stores of a MAJ_CAT × value that need stock: what the last run sent and why the rest was not."""
    _mc_check(maj_cat, scope)
    data = _run(gsv.why, grid, maj_cat, value, rdc)
    if scope.stores is not None:
        rows = [r for r in data["rows"] if scope.allows(store=r.get("ST_CD"))]
        data = {**data, "rows": rows, "summary": gsv.why_summary(rows), "held": gsv.why_held(rows)}
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} stores with need")


def _store_allow(st_cd: Optional[str], scope: Scope):
    """The user's store scope as a filter; a store outside it → 403."""
    if st_cd and not scope.allows(store=st_cd.strip().upper()):
        raise HTTPException(status_code=403, detail=f"Store {st_cd} is outside your data scope")
    return None if scope.stores is None else (lambda s: scope.allows(store=s))


@router.get("/why/options", response_model=APIResponse)
def why_options(grid: str, maj_cat: str, value: str, rdc: Optional[str] = None, st_cd: Optional[str] = None,
                current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Option by option, why the last run did not send — one store, or the stores that need the value."""
    _mc_check(maj_cat, scope)
    data = _run(gsv.why_options, grid, maj_cat, value, rdc, st_cd, _store_allow(st_cd, scope))
    return APIResponse(success=True, data=data, message=f"{len(data['options'])} options")


@router.get("/why/sizes", response_model=APIResponse)
def why_sizes(grid: str, maj_cat: str, value: str, gen_art: str, clr: str, rdc: Optional[str] = None,
              st_cd: Optional[str] = None, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Size by size for one option: the run's allocator rows and the RDC stock now."""
    _mc_check(maj_cat, scope)
    data = _run(gsv.why_sizes, grid, maj_cat, value, gen_art, clr, rdc, st_cd, _store_allow(st_cd, scope))
    return APIResponse(success=True, data=data, message=f"{len(data['sizes'])} sizes")


@router.get("/articles", response_model=APIResponse)
def articles(grid: str, maj_cat: str, value: str, rdc: Optional[str] = None,
             current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    _mc_check(maj_cat, scope)
    data = _run(gsv.articles, grid, maj_cat, value, rdc)
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} GEN_ART × colour rows")


@router.get("/checks", response_model=APIResponse)
def checks(grid: Optional[str] = None, current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    data = _run(gsv.checks, grid)
    if not scope.unlimited:
        rows = [r for r in data["rows"] if scope.allows(store=r.get("ST_CD"), majcat=r.get("MAJ_CAT"))]
        data = {**data, "rows": rows, "majcats": len({r["MAJ_CAT"] for r in rows})}
    return APIResponse(success=True, data=data, message=f"{len(data['rows'])} store × MAJ_CAT above 100%")


# the page's reading order (hierarchy first, as in Excel); GRID ON and STOCK <RDC> go in after RDC STOCK
VALUE_COLS = [
    ("SEG", "SEG"), ("DIV", "DIV"), ("SUB_DIV", "SUB_DIV"), ("MAJ_CAT", "MAJ_CAT"), ("VALUE", "VALUE"),
    ("STATUS_TEXT", "STATUS"), ("GRID_FLAG", "GRID HIERARCHY FLAG"), ("RDC_STOCK", "RDC STOCK"),
    ("NEED", "NEED (100%)"), ("CAN_GO", "CAN GO"), ("NOT_NEEDED", "NOT NEEDED"),
    ("STORES", "STORES"), ("PLAN_OWN", "PLAN OWN ROW"), ("PLAN_CO", "PLAN CO ROW"), ("PLAN_NONE", "NO PLAN ROW"),
    ("CO_CONT", "CO CONT %"), ("AVG_CONT", "AVG CONT %"), ("PLANNED", "STORES CONT > 0"),
    ("MBQ", "MBQ (100%)"), ("STORE_STK", "STORE STOCK"), ("MBQ_STORES", "STORES MBQ > 0"), ("STORES_SHORT", "STORES SHORT"),
    ("SALE_7D", "SALE L-7"), ("SALE_STORES", "STORES SELLING"),
    ("UNPLANNED_SALE_STORES", "SELLING, NO PLAN"), ("UNPLANNED_SALE_7D", "SALE L-7, NO PLAN"),
    ("MJ_NEED", "MAJ_CAT NEED"), ("ACTION", "ACTION"),
]


@router.get("/export")
def export(grid: Optional[str] = None, rdc: Optional[str] = None, on: Optional[str] = None,
           current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    data = _report(grid, rdc, on, scope)
    if data.get("building"):
        raise HTTPException(status_code=409, detail=data["building"]["MESSAGE"])
    chk = _run(gsv.checks, grid)
    chk_rows = [r for r in chk["rows"] if scope.allows(store=r.get("ST_CD"), majcat=r.get("MAJ_CAT"))]
    g, rdcs = data["grid"], data["rdcs"]
    vals = []
    for r in data["rows"]:
        row = {label: r.get(k) for k, label in VALUE_COLS[:7]}
        row["GRID ON"] = "Y" if r["GRID_ON"] else "N"
        row["RDC STOCK"] = r.get("RDC_STOCK")
        row.update({f"STOCK {x}": r["MSA_BY"].get(x, 0) for x in rdcs})
        row.update({label: r.get(k) for k, label in VALUE_COLS[8:]})
        vals.append(row)
    s = data["summary"]
    summ = [{"STATUS": gsv.STATUS[k], "CELLS": v["CELLS"], "MAJ_CATS": v["MAJ_CATS"], "RDC STOCK": v["RDC_STOCK"],
             "CAN GO": v["CAN_GO"], "NOT NEEDED": v["NOT_NEEDED"], "NEED (100%)": v["NEED"]}
            for k, v in s["by_status"].items()]
    summ.append({"STATUS": "Total with RDC stock", "CELLS": s["CELLS"], "MAJ_CATS": s["MAJ_CATS"],
                 "RDC STOCK": s["RDC_STOCK"], "CAN GO": s["CAN_GO"], "NOT NEEDED": s["NOT_NEEDED"], "NEED (100%)": None})
    about = [{"ITEM": k, "VALUE": v} for k, v in [
        ("Grid", f"{g['GRID']} ({g['COLUMN']}) — {g['ROLE_TEXT']}"), ("Grid table", f"{g['TABLE']} built {g['BUILT_AT']}"),
        ("Plan (CONT%)", f"{g['PLAN_TABLE'] or 'none — 1 / N'}: store row, else CO, else none"),
        ("Scope", data["rdc"] or "National — every RDC against every store"),
        ("MAJ_CATs", {"on": "Grid on (Grid Hierarchy flag 1 or no row)", "off": "Grid off (flag 0)"}.get(data["on"], "All")),
        ("Read", data["computed_at"]),
        ("Need", "Σ over stores MAX(MBQ − store stock, 0); MBQ at 100% (before growth %), stock incl. pending allocation")]]
    sheets = {"Summary": pd.DataFrame(summ), "Values": pd.DataFrame(vals),
              "Plan above 100%": pd.DataFrame(chk_rows, columns=["ST_CD", "ST_NM", "RDC", "MAJ_CAT", "PLAN_TOTAL",
                                                                 "OWN_TOTAL", "CO_ADDED", "CO_VALUES"]),
              "About": pd.DataFrame(about)}
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    buf.seek(0)
    fname = f"grid_stock_{g['COLUMN']}_{data['rdc'] or 'national'}_{datetime.now():%Y%m%d_%H%M}.xlsx"
    logger.info(f"[grid-stock] export {fname}: {len(vals)} rows, {len(chk_rows)} plan > 100%")
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f"attachment; filename={fname}"})
