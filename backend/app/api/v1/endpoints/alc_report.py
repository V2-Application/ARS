"""
Reports › ALC Report — the MR-ST-MJ ALC GAP REPORT workbook as a live page (app.services.alc_report;
the columns in app.services.alc_report_spec). Read-only.

    GET  /alc-report/status         build state, the run it shows, every sheet with its row count, the
                                    01-ST-ONE-LINER fill-rate counts and the Excel columns ARS has no source for
    GET  /alc-report/tab/{tab}      one sheet: its columns (spec) + rows (as columns, gzip). 02-ST-MJ comes a
                                    sub-division at a time (div=DIV|SUB_DIV); gap_col + gap_val = the rows with that gap
                                    (DASHBOARD counts); drill = a count's rows (Table Standard 7.7)
    POST /alc-report/rebuild        read the run again now (background, a few minutes)
    GET  /alc-report/export/xlsx    Excel of the summary sheets (up to 10,000 rows each), Excel look
    GET  /alc-report/export/csv     one sheet, every row, as CSV (tab=…) — the big sheets come only so
Access (app.security.access_registry): View = PAGE_ALC_REPORT; Rebuild = PAGE_ALC_REPORT.RUN; the tables'
CSV = PAGE_ALC_REPORT.EXPORT.
Data scope (Settings › Row-Level Security): rows follow the store scope (WERKS) and the product scope
(MAJ_CAT); the one-liner, CO-MJ, DIV-SUMMARY and DASHBOARD are added up from the rows in scope.
"""
from __future__ import annotations

import gzip
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_data_scope
from app.services import alc_report as ar
from app.services import alc_report_export as ax
from app.services import alc_report_spec as sp
from app.services.rls_scope import Scope

router = APIRouter(prefix="/alc-report", tags=["ALC Report"])

PAGE = "PAGE_ALC_REPORT"
VIEW = RequireAccess(PAGE)
RUN = RequireAccess(PAGE, "RUN")
EXPORT = RequireAccess(PAGE, "EXPORT")


def _gz(payload: Dict[str, Any], request: Request) -> Response:
    raw = json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")
    if "gzip" in (request.headers.get("accept-encoding") or "").lower():
        return Response(content=gzip.compress(raw, compresslevel=5), media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(content=raw, media_type="application/json")


def _allow(scope: Scope):
    st = None if scope.stores is None else (lambda s: scope.allows(store=str(s).strip().upper()))
    mc = None if scope.majcats is None else (lambda m: scope.allows(majcat=str(m).strip().upper()))
    return st, mc


def _sheets(scope: Scope):
    data, state = ar.current()
    if data is None:
        return None, state, None
    st, mc = _allow(scope)
    return data, state, ar.sheets(data, st, mc)


@router.get("/status", response_model=APIResponse)
def status(current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """Build state + what the page shows (no rows)."""
    data, state, sh = _sheets(scope)
    out: Dict[str, Any] = {"state": state, "missing": [{"sheet": a, "column": b, "why": c} for a, b, c in ar.MISSING]}
    if data is not None:
        out.update(run=data["run"], built_at=data["built_at"], build_secs=data.get("secs"), built_by=data.get("by"),
                   tabs=[{"key": t, "label": sp.spec(t, data["meta"], sh.get("ssn"), _rdcs(data))["label"],
                          "n": int(len(sh[t])) if t in sh and hasattr(sh[t], "__len__") else 0} for t in sp.TABS],
                   buckets=ar.fr_buckets(sh["st"]),
                   gaps=int(sh["dashboard"]["COUNT"].sum()) if not sh["dashboard"].empty else 0)
    msg = "building" if data is None else f"run {data['run']['session_id']}"
    return APIResponse(success=True, data=out, message=msg)


def _rdcs(data) -> list:
    g = data.get("gen_clr")
    return sorted(g["RDC"].dropna().astype(str).unique()) if g is not None and not g.empty else []


@router.get("/tab/{tab}")
def tab(tab: str, request: Request, div: Optional[str] = None, gap_col: Optional[str] = None,
        gap_val: Optional[str] = None, drill: Optional[str] = None, werks: Optional[str] = None,
        maj_cat: Optional[str] = None, comb: Optional[str] = None,
        current_user: User = Depends(VIEW), scope: Scope = Depends(get_data_scope)):
    """One sheet: spec + rows. 02-ST-MJ without a gap / drill comes one sub-division at a time."""
    if tab not in sp.TABS:
        raise HTTPException(status_code=404, detail=f"Unknown sheet {tab}")
    data, state, sh = _sheets(scope)
    if data is None:
        return _gz({"success": True, "message": "building", "data": {"state": state, "building": True}}, request)
    args = {"werks": (werks or "").strip().upper(), "maj_cat": (maj_cat or "").strip().upper(), "comb": comb or ""}
    try:
        shown_tab = ar.DRILLS[drill][0] if drill else tab
        spec = sp.spec(shown_tab, data["meta"], sh.get("ssn"), _rdcs(data))
        divs = ar.divisions(sh, shown_tab) if spec.get("scope") == "div" else []
        pick = div
        if spec.get("scope") == "div" and not (gap_col or drill) and not pick:
            pick = divs[0]["key"] if divs else None
        df = ar.rows(sh, shown_tab, None if (gap_col or drill) else pick, gap_col, gap_val, drill, args)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    payload = {"tab": shown_tab, "spec": spec, "rows": ar.columnar(df, sp.fields(spec), sp.packs(spec)), "divisions": divs, "div": pick,
               "filter": {"gap_col": gap_col, "gap_val": gap_val, "drill": drill, **{k: v for k, v in args.items() if v}},
               "run": data["run"], "built_at": data["built_at"], "state": state}
    return _gz({"success": True, "message": f"{len(df)} rows", "data": payload}, request)


@router.post("/rebuild", response_model=APIResponse)
def rebuild(current_user: User = Depends(RUN)):
    """Read the latest run again now, in the background."""
    res = ar.schedule_build("rebuild", getattr(current_user, "username", None))
    return APIResponse(success=True, data=res, message="Rebuild started" if res.get("started") else "A build is already running")


def _file(content: bytes, name: str, media: str, gz: bool = False) -> Response:
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if gz:
        headers["Content-Encoding"] = "gzip"
    return Response(content=content, media_type=media, headers=headers)


@router.get("/export/xlsx")
def export_xlsx(current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    """The summary sheets as Excel (sheets of up to 10,000 rows; the rest are CSV — user, 2026-11-19)."""
    data, state, sh = _sheets(scope)
    if data is None:
        raise HTTPException(status_code=409, detail="The report is still being read — try again in a few minutes")
    content, _big = ax.xlsx(sh, data, _rdcs(data))
    return _file(content, f"ALC_REPORT_{data['run']['session_id']}_SUMMARY.xlsx",
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/export/csv")
def export_csv(tab: str, current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    """One sheet, every row, as CSV (gzip on the wire, a plain .csv in the Downloads folder)."""
    if tab not in sp.TABS:
        raise HTTPException(status_code=404, detail=f"Unknown sheet {tab}")
    data, state, sh = _sheets(scope)
    if data is None:
        raise HTTPException(status_code=409, detail="The report is still being read — try again in a few minutes")
    spec = sp.spec(tab, data["meta"], sh.get("ssn"), _rdcs(data))
    df = sh[tab]
    return _file(ax.csv_gz(spec, df), f"ALC_REPORT_{data['run']['session_id']}_{spec['label']}.csv", "text/csv", gz=True)
