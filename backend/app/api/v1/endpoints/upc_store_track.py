"""
UPC Store Tracking API  (prefix /upc-store-track)

Store-opening lifecycle tracker — the dynamic replacement for the manual
"STORE OPENING DATES *.xlsx" workbook. Upload only ST_CD + proposed opening
date + share date; identity is joined from Master_ALC_INPUT_ST_MASTER and
metrics (MBQ / stock / SLOC-wise / fill-rate) from ARS_GRID_MJ summed per store.
Date & remark history is event-based. See services/upc_store_track_service.py.
"""
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from loguru import logger

from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, get_data_scope, require_access
from app.services.rls_scope import Scope
from app.models.rbac import User
from app.services import upc_store_track_service as svc
from app.services import upc_excess_service as xs

router = APIRouter(prefix="/upc-store-track", tags=["UPC Store Tracking"])

# Settings → Roles › Reports › UPC Store Tracking (app/security/access_pages/reports.py)
PAGE = "PAGE_UPC_TRACKING"
CREATE = RequireAccess(PAGE, "CREATE")
EDIT = RequireAccess(PAGE, "EDIT")
DELETE = RequireAccess(PAGE, "DELETE")
UPLOAD = RequireAccess(PAGE, "UPLOAD")
EXPORT = RequireAccess(PAGE, "EXPORT")


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


def _tracked(st_cd: str) -> bool:
    """POST (Add Store) and PUT (edit) both save whatever is sent, so each also needs
    the other action when it lands on the other kind of store."""
    try:
        with svc.data_engine.connect() as c:
            return svc._get_head(c, (st_cd or "").strip().upper()) is not None
    except Exception:          # tables not created yet
        return False


# ── data scope (Settings › Row-Level Security) ──────────────────────────────
# Every row here is a store, so the store side of the scope applies (the store's
# MBQ / stock figures stay summed over all its MAJ_CATs). Applied on what the
# service read, per request; the service reads stay company-wide.
def _stores_in(scope: Scope, rows: List[Dict[str, Any]], key: str = "st_cd") -> List[Dict[str, Any]]:
    return rows if scope.stores is None else [r for r in rows if scope.allows(store=r.get(key))]


def _check_store(scope: Scope, st_cd: Optional[str]) -> None:
    if st_cd and not scope.allows(store=st_cd):
        raise HTTPException(403, detail=f"Store {st_cd.upper()} is outside your data scope")


def _charts_for(stores: List[Dict[str, Any]], scope: Scope) -> Dict[str, Any]:
    """svc.charts() worked out from the user's stores only (same figures, same shape)."""
    from sqlalchemy import text
    with svc.data_engine.connect() as c:
        hist = c.execute(text(f"""
            SELECT CAST(COALESCE(share_dt, CAST(changed_at AS DATE)) AS DATE) AS d, st_cd
            FROM {svc.DHIST} WHERE changed=1 ORDER BY d""")).all()
    bydate: Dict[str, list] = {}
    for d, st in hist:
        if scope.allows(store=st):
            bydate.setdefault(svc._iso(d), []).append(st)
    buckets = {"delayed": 0, "0-7": 0, "8-30": 0, "30+": 0, "opened": 0, "no_date": 0}
    dist: Dict[int, int] = {}
    sc: Dict[str, int] = {}
    mc: Dict[str, int] = {}
    for s in stores:
        b = s.get("bal_days")
        buckets["opened" if s.get("actual_open_dt") else "no_date" if b is None else "delayed" if b < 0
                else "0-7" if b <= 7 else "8-30" if b <= 30 else "30+"] += 1
        k = s.get("date_given_count") or 0
        dist[k] = dist.get(k, 0) + 1
        st = s.get("status") or "ACTIVE"
        sc[st] = sc.get(st, 0) + 1
        mk = (s.get("latest_proposed_dt") or "")[:7]
        if mk:
            mc[mk] = mc.get(mk, 0) + 1
    slip = sorted([{"st_cd": s["st_cd"], "site_name": s.get("site_name"),
                    "first_proposed_dt": s.get("first_proposed_dt"), "latest_proposed_dt": s.get("latest_proposed_dt"),
                    "total_delay_days": s.get("total_delay_days")}
                   for s in stores if s.get("total_delay_days") is not None],
                  key=lambda x: (x["total_delay_days"] or 0), reverse=True)[:25]
    return {
        "total_stores": len(stores), "delayed_stores": buckets["delayed"], "opened_stores": buckets["opened"],
        "date_changes": [{"date": k, "changes": len(v), "stores": sorted(set(v))} for k, v in bydate.items()],
        "bal_buckets": [{"bucket": k, "count": v} for k, v in buckets.items()],
        "slippage": slip,
        "given_dist": [{"given_count": k, "stores": dist[k]} for k in sorted(dist)],
        "status_dist": [{"status": k, "count": sc[k]} for k in ("ACTIVE", "OPENED", "HOLD", "CANCELLED") if k in sc],
        "month_dist": [{"month": k, "count": mc[k]} for k in sorted(mc)],
    }


_PLAN_LISTS = ("stores", "mj", "pend", "sto", "prd", "ptl", "held", "held_cells")


def _plan_in_scope(plan: Dict[str, Any], scope: Scope) -> Dict[str, Any]:
    """The Excess Control plan cut to the user's stores, totals worked out again. Each
    store's plan is made on its own cells, so dropping other stores changes nothing else."""
    if scope.stores is None:
        return plan
    out = {**plan, **{k: _stores_in(scope, plan.get(k) or []) for k in _PLAN_LISTS}}
    stores, t = out["stores"], dict(plan.get("totals") or {})
    sums = {k for s in plan.get("stores") or [] for k, v in s.items()
            if isinstance(v, (int, float)) and k != "mj_excess"} & set(t)
    t.update({k: round(sum(float(s.get(k) or 0) for s in stores), 3) for k in sums})
    t.update({"stores": len(stores), "stores_with_excess": sum(1 for r in stores if (r.get("to_stop") or 0) > 0),
              "pend_keys": len(out["pend"]), "pend_bdc_keys": sum(1 for p in out["pend"] if p.get("bdc")),
              "sto_lines": len(out["sto"]), "prd_lines": len(out["prd"]), "ptl_lines": len(out["ptl"]),
              **{f"{k}_units": len({(x.get("st_cd"), x.get("maj_cat"), x.get("gen_art"), x.get("clr")) for x in out[k]})
                 for k in ("pend", "sto", "prd", "ptl")},
              "held_units": len(out["held"]), "held_cells": len(out["held_cells"])})
    by: Dict[str, float] = {}
    for c in out["held_cells"]:                    # the Held tile split by check = each cell's share
        by[c.get("check")] = by.get(c.get("check"), 0.0) + float(c.get("held_share") or 0)
    gross: Dict[str, float] = {}
    for h in out["held"]:
        gross[h.get("by")] = gross.get(h.get("by"), 0.0) + float(h.get("held") or 0)
    t["blocked_by"] = {k: round(v) for k, v in sorted(by.items(), key=lambda x: -x[1])}
    t["blocked_gross"] = {k: round(v) for k, v in sorted(gross.items(), key=lambda x: str(x[0]))}
    out["totals"] = t
    return out


# ── Schemas ───────────────────────────────────────────────────────────────────
class SaveReq(BaseModel):
    st_cd: str
    proposed_opening_dt: Optional[str] = None
    share_dt: Optional[str] = None
    remarks: Optional[str] = None
    layout_generated: Optional[bool] = None
    layout_rec_dt: Optional[str] = None
    display_generated: Optional[bool] = None
    first_disp_dt: Optional[str] = None
    actual_open_dt: Optional[str] = None
    status: Optional[str] = None
    status_priority: Optional[str] = None
    note: Optional[str] = None


class PrefsReq(BaseModel):
    hidden: Optional[List[str]] = None
    widths: Optional[Dict[str, int]] = None
    font: Optional[str] = None              # table text size S / M / L
    order: Optional[List[str]] = None       # column display order
    charts: Optional[bool] = None           # charts panel open
    tables: Optional[Dict[str, Any]] = None  # popup tables: {id: {hidden, widths, order}}


# ── Reads ───────────────────────────────────────────────────────────────────
def _segs(segments: Optional[str]):
    """Parse ?segments=APP,GM → tuple; None/blank → service default (APP+GM)."""
    if not segments:
        return svc.DEFAULT_SEG
    return tuple(s.strip().upper() for s in segments.split(",") if s.strip())


@router.get("", response_model=APIResponse)
@router.get("/", response_model=APIResponse)
def list_stores(segments: Optional[str] = None, current_user: User = Depends(get_current_user),
                scope: Scope = Depends(get_data_scope)):
    items = _stores_in(scope, svc.list_stores(_segs(segments)))
    return APIResponse(success=True, message=f"{len(items)} store(s)",
                       data={"items": items, "total": len(items),
                             "segments": list(svc._clean_segments(_segs(segments))),
                             "seg_options": list(svc.VALID_SEG)})


@router.get("/charts", response_model=APIResponse)
def charts(segments: Optional[str] = None, current_user: User = Depends(get_current_user),
           scope: Scope = Depends(get_data_scope)):
    if scope.stores is None:
        return APIResponse(success=True, message="ok", data=svc.charts(_segs(segments)))
    stores = _stores_in(scope, svc.list_stores(_segs(segments)))
    return APIResponse(success=True, message="ok", data=_charts_for(stores, scope))


@router.get("/compare", response_model=APIResponse)
def compare(current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    data = svc.compare_master()
    if scope.stores is not None:       # upc_master_total / tracked_total stay company-wide
        data = {**data, **{k: _stores_in(scope, data.get(k) or []) for k in ("missing", "not_upc", "stale")}}
        data.update(missing_count=len(data["missing"]), not_upc_count=len(data["not_upc"]),
                    stale_count=len(data["stale"]),
                    missing_due_60=sum(1 for x in data["missing"]
                                       if x.get("days_to_open") is not None and x["days_to_open"] <= 60))
    return APIResponse(success=True, message="ok", data=data)


@router.get("/export")
def export(segments: Optional[str] = None, current_user: User = Depends(EXPORT),
           scope: Scope = Depends(get_data_scope)):
    if scope.stores is None:
        data = svc.export_bytes(_segs(segments))
    else:                               # svc.export_bytes' sheet, from the user's stores
        import io
        import pandas as pd
        flat = [{**{k: v for k, v in s.items() if k != "sloc"},
                 **{f"SLOC_{k}": v for k, v in (s.get("sloc") or {}).items()}}
                for s in _stores_in(scope, svc.list_stores(_segs(segments)))]
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            pd.DataFrame(flat).to_excel(w, index=False, sheet_name="UPC Store Tracking")
        data = buf.getvalue()
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="upc_store_tracking.xlsx"'})


def _store_list(stores: Optional[str]) -> Optional[List[str]]:
    """?stores=HF02,U139 → list (the stores in the page's view); absent → None (every Active / Hold)."""
    if stores is None:
        return None
    return [s.strip().upper() for s in stores.split(",") if s.strip()][:1000]


def _allow(scope: Scope):
    """The user's data scope as allow(store, maj_cat) for svc.gap_report; None = no limit."""
    return None if scope.unlimited else (lambda st, mj: scope.allows(store=st, majcat=mj))


@router.get("/gap-report", response_model=APIResponse)
def gap_report(segments: Optional[str] = None, stores: Optional[str] = None,
               current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Short / Excess report: store × MAJ_CAT short and excess (selected segments) with what to
    do — send more, stop in the pipeline (up to), or excess already past the RDC. `stores` =
    comma list (the page's view); absent = every Active / Hold tracked store. Read-only."""
    data = svc.gap_report(_segs(segments), _store_list(stores), _allow(scope))
    return APIResponse(success=True, message=f"{data['row_count']} row(s)", data=data)


@router.get("/gap-report/xlsx")
def gap_report_xlsx(segments: Optional[str] = None, stores: Optional[str] = None,
                    current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    rep = svc.gap_report(_segs(segments), _store_list(stores), _allow(scope))
    name = f"UPC_Short_Excess_{rep['generated_at'][:10]}.xlsx"
    return StreamingResponse(
        iter([svc.gap_report_xlsx(rep)]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


# access: open — blank upload template (placeholder rows, no store data)
@router.get("/template")
def template(current_user: User = Depends(get_current_user)):
    data = svc.template_bytes()
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="upc_store_tracking_template.xlsx"'})


def _checks(checks: Optional[str]) -> Optional[List[str]]:
    """`checks` = comma list of grid names / OPTION; absent = the cap grids; NONE = no checks."""
    if checks is None:
        return None
    return [c.strip() for c in checks.split(",") if c.strip() and c.strip().upper() != "NONE"]


@router.get("/excess-plan", response_model=APIResponse)
def excess_plan(st_cd: Optional[str] = None, segments: Optional[str] = None, checks: Optional[str] = None,
                limit: int = 1000, cell_limit: str = "cap", cover: float = 0.5,
                current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Excess control: what to stop per store × MAJ_CAT — pending allocation,
    then DO/STO, PRD at the RDC and PTL. One store (`st_cd`) or all Active/Hold
    UPC stores. Read-only; suggestions only."""
    _check_store(scope, st_cd)
    plan = _plan_in_scope(xs.build_plan(st_cd or None, _segs(segments), _checks(checks), cell_limit, cover), scope)
    return APIResponse(success=True, message="ok", data=xs.trimmed(plan, max(1, min(limit, 5000))))


@router.get("/excess-plan/xlsx")
def excess_plan_xlsx(st_cd: Optional[str] = None, segments: Optional[str] = None, checks: Optional[str] = None,
                     cell_limit: str = "cap", cover: float = 0.5, current_user: User = Depends(EXPORT),
                     scope: Scope = Depends(get_data_scope)):
    _check_store(scope, st_cd)
    plan = _plan_in_scope(xs.build_plan(st_cd or None, _segs(segments), _checks(checks), cell_limit, cover), scope)
    name = f"UPC_Excess_Control_{plan['scope']}_{plan['generated_at'][:10]}.xlsx"
    return StreamingResponse(
        iter([xs.plan_xlsx(plan)]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/excess-plan/adhoc-close")
def excess_plan_adhoc_close(st_cd: Optional[str] = None, segments: Optional[str] = None,
                            checks: Optional[str] = None, cell_limit: str = "cap", cover: float = 0.5,
                            current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    """Step 1 as a ready Pending Allocation → Adhoc Close upload file, column for column as that
    page's template: SRC_RDC, ST_CD, ARTICLE_NUMBER, SESSION_ID, QTY, REASON."""
    _check_store(scope, st_cd)
    plan = _plan_in_scope(xs.build_plan(st_cd or None, _segs(segments), _checks(checks), cell_limit, cover), scope)
    name = f"AdhocClose_UPC_excess_{plan['scope']}_{plan['generated_at'][:10]}.xlsx"
    return StreamingResponse(
        iter([xs.adhoc_close_file(plan)]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


_STEP_FILE_NAME = {"sto": "DO_STO_cancel", "prd": "PRD_cancel", "ptl": "PTL_cancel", "held": "Held_by_checks"}


@router.get("/excess-plan/step-file")
def excess_plan_step_file(step: str, st_cd: Optional[str] = None, segments: Optional[str] = None,
                          checks: Optional[str] = None, cell_limit: str = "cap", cover: float = 0.5,
                          current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    """One action as its own file: `step` = sto (DO / STO to cancel), prd (PRD at RDC to cancel),
    ptl (PTL to cancel) — every size of each option taken — or held (the options the checks held
    back, with why)."""
    step = (step or "").strip().lower()
    if step not in _STEP_FILE_NAME:
        raise HTTPException(status_code=400, detail="step must be sto, prd, ptl or held")
    _check_store(scope, st_cd)
    plan = _plan_in_scope(xs.build_plan(st_cd or None, _segs(segments), _checks(checks), cell_limit, cover), scope)
    name = f"UPC_{_STEP_FILE_NAME[step]}_{plan['scope']}_{plan['generated_at'][:10]}.xlsx"
    return StreamingResponse(
        iter([xs.step_file(plan, step)]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/bulk-template")
def bulk_template(current_user: User = Depends(UPLOAD)):    # pre-filled with every tracked store: the Bulk Update sheet
    data = svc.bulk_template_bytes()
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="upc_bulk_update.xlsx"'})


@router.get("/prefs", response_model=APIResponse)
def get_prefs(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data=svc.get_prefs(_uname(current_user)))


# access: open — the user's own table layout (columns, widths, text size), saved per username
@router.put("/prefs", response_model=APIResponse)
def save_prefs(body: PrefsReq, current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="Saved",
                       data=svc.save_prefs(_uname(current_user), body.model_dump()))


@router.get("/{st_cd}", response_model=APIResponse)
def get_store(st_cd: str, current_user: User = Depends(get_current_user),
              scope: Scope = Depends(get_data_scope)):
    _check_store(scope, st_cd)
    try:
        return APIResponse(success=True, message="ok", data=svc.get_store(st_cd))
    except KeyError:
        raise HTTPException(404, detail=f"Store {st_cd} is not tracked")


@router.get("/{st_cd}/history", response_model=APIResponse)
def get_history(st_cd: str, current_user: User = Depends(get_current_user),
                scope: Scope = Depends(get_data_scope)):
    _check_store(scope, st_cd)
    return APIResponse(success=True, message="ok", data=svc.get_history(st_cd))


@router.get("/{st_cd}/mj", response_model=APIResponse)
def get_mj(st_cd: str, segments: Optional[str] = None, current_user: User = Depends(get_current_user),
           scope: Scope = Depends(get_data_scope)):
    """MAJ_CAT-wise short / excess / stock BU for one store (selected segments)."""
    _check_store(scope, st_cd)
    return APIResponse(success=True, message="ok", data=svc.mj_breakdown(st_cd, _segs(segments)))


# ── Writes ──────────────────────────────────────────────────────────────────
@router.post("", response_model=APIResponse)
@router.post("/", response_model=APIResponse)
def save_store(body: SaveReq, current_user: User = Depends(CREATE)):
    if _tracked(body.st_cd):
        require_access(current_user, PAGE, "EDIT", f"Saving over tracked store {body.st_cd.upper()}")
    try:
        res = svc.save_store(
            body.st_cd,
            proposed_opening_dt=body.proposed_opening_dt,
            share_dt=body.share_dt,
            remarks=body.remarks,
            source="manual",
            user=_uname(current_user),
            note=body.note,
            layout_generated=body.layout_generated,
            layout_rec_dt=body.layout_rec_dt,
            display_generated=body.display_generated,
            first_disp_dt=body.first_disp_dt,
            actual_open_dt=body.actual_open_dt,
            status=body.status,
            status_priority=body.status_priority,
        )
        return APIResponse(success=True, message=f"Saved {res['st_cd']}", data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("upc save failed")
        raise HTTPException(500, detail=str(e))


@router.put("/{st_cd}", response_model=APIResponse)
def update_store(st_cd: str, body: SaveReq, current_user: User = Depends(EDIT)):
    if not _tracked(st_cd):
        require_access(current_user, PAGE, "CREATE", f"Adding store {st_cd.upper()}")
    try:
        res = svc.save_store(
            st_cd,
            proposed_opening_dt=body.proposed_opening_dt,
            share_dt=body.share_dt,
            remarks=body.remarks,
            source="edit",
            user=_uname(current_user),
            note=body.note,
            layout_generated=body.layout_generated,
            layout_rec_dt=body.layout_rec_dt,
            display_generated=body.display_generated,
            first_disp_dt=body.first_disp_dt,
            actual_open_dt=body.actual_open_dt,
            status=body.status,
            status_priority=body.status_priority,
        )
        return APIResponse(success=True, message=f"Updated {res['st_cd']}", data=res)
    except Exception as e:
        logger.exception("upc update failed")
        raise HTTPException(500, detail=str(e))


@router.post("/upload", response_model=APIResponse)
def upload(file: UploadFile = File(...), current_user: User = Depends(UPLOAD)):
    if not (file.filename or "").lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, detail="Please upload an .xlsx/.xls file")
    try:
        content = file.file.read()
        res = svc.ingest_upload(content, user=_uname(current_user))
        msg = (f"{res['processed']} store(s): {res['created']} new, "
               f"{res['changed']} changed"
               + (f", {res['cancelled']} auto-cancelled ({res.get('absent_cancelled',0)} not in this upload)"
                  if res.get("cancelled") else "")
               + f", {res['skipped']} skipped"
               + (f", {res['error_count']} error(s)" if res.get("error_count") else ""))
        return APIResponse(success=(res.get("error_count", 0) == 0), message=msg, data=res)
    except Exception as e:
        logger.exception("upc upload failed")
        raise HTTPException(400, detail=str(e))


@router.post("/bulk-upload", response_model=APIResponse)
def bulk_upload(file: UploadFile = File(...), current_user: User = Depends(UPLOAD)):
    """Layout / display / remarks for many stores. Validate-first: any row error
    → nothing saved, errors returned."""
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(400, detail="Please upload the .xlsx bulk-update sheet")
    try:
        res = svc.ingest_bulk(file.file.read(), user=_uname(current_user))
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("upc bulk upload failed")
        raise HTTPException(400, detail=str(e))
    if not res["applied"]:
        msg = f"Nothing saved — {res['error_count']} row error(s). Fix them and upload again."
    else:
        msg = (f"{res['stores']} store(s) updated: {res['layout_updated']} layout, "
               f"{res['display_updated']} display, {res['remarks_changed']} remark(s)"
               f" · {res['unchanged']} unchanged")
    return APIResponse(success=res["applied"], message=msg, data=res)


@router.post("/reset", response_model=APIResponse)
def reset_all(current_user: User = Depends(get_current_user)):
    if "SUPER_ADMIN" not in set(getattr(current_user, "role_codes", []) or []):
        raise HTTPException(403, detail="Reset is restricted to superadmin")
    res = svc.reset_all()
    return APIResponse(success=True,
                       message=f"Cleared {res['total']} row(s) from UPC tracking (stores + all history)",
                       data=res)


@router.post("/compact-history", response_model=APIResponse)
def compact_history(current_user: User = Depends(EDIT)):     # tidy-up, no UI button
    res = svc.compact_history()
    return APIResponse(success=True,
                       message=(f"Cleaned {res['removed_rows']} redundant date row(s) + "
                                f"{res.get('removed_remarks',0)} blank remark(s) across {res['stores']} store(s)"),
                       data=res)


@router.delete("/{st_cd}", response_model=APIResponse)
def delete_store(st_cd: str, current_user: User = Depends(DELETE)):
    svc.delete_store(st_cd)
    return APIResponse(success=True, message=f"Removed {st_cd.upper()}", data=None)
