"""
BIN2BIN ALC — whole-bin allocation endpoints (prefix /bin2bin).

Step 1  Prepare inputs        A store list · B bin inventory · C requirement · D validate & freeze
                              each with a preview (writes nothing) and a build
Step 2  Run                   gates · threshold sweep (writes nothing) · run (background job)
                              pause / resume / stop / cancel
Step 3  Sessions              list · one · aligned · unaligned · stores · categories · log · why · export · delete
Step 4  Approve & release     queue · re-check (read only) · approve → Pend ALC + bin locks · revert ·
                              discard · transfer list · locks (list, release, auto-release)

Builds and runs return an id at once; the page polls GET /bin2bin/build/{id} or
GET /bin2bin/run/{id}. Only one BIN2BIN job runs at a time.
Spec: docs/BIN2BIN_ALC_BLUEPRINT.md → frontend/public/docs/manual/bin2bin_alc.md.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response, StreamingResponse
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.audit.service import AuditService
from app.database.session import get_db
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import (RequireAccess, RequirePermissions, get_current_user, get_data_scope,
                                       require_access)
from app.services import bba_approve_service as ap_svc
from app.services import bba_inventory_service as inv_svc
from app.services import bba_overview_service as ov_svc
from app.services import bba_pack_service as pack_svc
from app.services import bba_req_service as req_svc
from app.services import bba_run_service as run_svc
from app.services import bba_schema, bba_settings
from app.services import bba_scope_service as scope_svc
from app.services import bba_sessions_service as ses_svc

router = APIRouter(prefix="/bin2bin", tags=["BIN2BIN ALC — Whole-bin Allocation"])

PREPARE = RequirePermissions(["PAGE_BBA_PREPARE"])
RUN = RequirePermissions(["PAGE_BBA_RUN"])
SESSIONS = RequirePermissions(["PAGE_BBA_SESSIONS"])
SETTINGS = RequirePermissions(["PAGE_BBA_SETTINGS"])
# Each write keeps the page code above AND needs its action on that page
# (Settings → Roles; app/security/access_pages/bin2bin_alc.py). A new action
# follows View, so on the first start every holder of the page code got it.
PREPARE_RUN = Depends(RequireAccess("PAGE_BBA_PREPARE", "RUN"))
RUN_RUN = Depends(RequireAccess("PAGE_BBA_RUN", "RUN"))
SESSIONS_DELETE = Depends(RequireAccess("PAGE_BBA_SESSIONS", "DELETE"))
SETTINGS_EDIT = Depends(RequireAccess("PAGE_BBA_SETTINGS", "EDIT"))
SESSIONS_EXPORT = RequireAccess("PAGE_BBA_SESSIONS", "EXPORT")
# approve / revert / discard write ARS_PEND_ALC (and move MSA + grid) or close a
# session; releasing a lock frees a bin for the next cycle — one action code,
# ACT_BBA_APPROVE, not auto-granted (SUPER_ADMIN passes), like ACT_1SZ_APPROVE.
APPROVE = RequireAccess("PAGE_BBA_APPROVE", "APPROVE")
# Data scope (Settings › Row-Level Security, `ds` below): the built store list and
# requirement, bin contents, session bins / log / stores / categories / why, exports, the
# transfer list and bin locks show the reader's stores / categories only. Builds, their
# previews and checks, runs, approvals and re-checks work on the whole company; bins
# themselves (inventory, unaligned bins) are warehouse stock with no store and stay whole;
# overview, pack and session headers are company figures.


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


def _fail(e: Exception, what: str):
    if isinstance(e, (ValueError, RuntimeError)):
        raise HTTPException(400, detail=str(e))
    logger.exception(f"[bba] {what} failed")
    raise HTTPException(500, detail=f"{what} failed: {e}")


# ── overview, tables, settings ──────────────────────────────────────────────
@router.get("/overview", response_model=APIResponse)
def overview(current_user: User = Depends(get_current_user)):
    """Current inputs, the pack, the running job, recent sessions, what needs attention. Read only."""
    try:
        return APIResponse(data=ov_svc.overview())
    except Exception as e:
        _fail(e, "Overview")


@router.post("/repair-tables", response_model=APIResponse, dependencies=[SETTINGS_EDIT])
def repair_tables(current_user: User = Depends(SETTINGS)):
    """Re-run 042_bba_module.sql, and create the shared view VW_MASTER_STORE if it is
    missing. Creates only what is missing; never drops or alters."""
    try:
        bba_schema.ensure_tables(force=True)
        counts = bba_schema.table_counts()
        missing = [t for t in bba_schema.ALL_TABLES if counts.get(t) == -1]
        return APIResponse(success=not missing,
                           message=f"All {len(bba_schema.ALL_TABLES)} tables present" if not missing else f"Still missing: {', '.join(missing)}",
                           data={"tables": counts})
    except Exception as e:
        _fail(e, "Repair tables")


class SettingsReq(BaseModel):
    values: Dict[str, Any] = {}


@router.get("/settings", response_model=APIResponse)
def get_settings(current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=bba_settings.describe())
    except Exception as e:
        _fail(e, "Settings")


@router.put("/settings", response_model=APIResponse, dependencies=[SETTINGS_EDIT])
def save_settings(req: SettingsReq, current_user: User = Depends(SETTINGS)):
    """Validate every value first; write nothing if any is bad."""
    try:
        return APIResponse(message="Settings saved", data=bba_settings.save(req.values, _uname(current_user)))
    except Exception as e:
        _fail(e, "Save settings")


@router.post("/settings/reset", response_model=APIResponse, dependencies=[SETTINGS_EDIT])
def reset_settings(current_user: User = Depends(SETTINGS)):
    try:
        return APIResponse(message="Back to defaults", data=bba_settings.reset(_uname(current_user)))
    except Exception as e:
        _fail(e, "Reset settings")


# ── builds (A, B, C, D) ─────────────────────────────────────────────────────
@router.get("/builds", response_model=APIResponse)
def list_builds(kind: Optional[str] = None, limit: int = 20, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=ov_svc.builds(kind, limit))
    except Exception as e:
        _fail(e, "Builds")


@router.get("/build/{build_id}", response_model=APIResponse)
def get_build(build_id: int, current_user: User = Depends(get_current_user)):
    """One build: status, progress, checks, summary — poll this while it runs."""
    try:
        return APIResponse(data=ov_svc.build(build_id))
    except Exception as e:
        _fail(e, "Build")


@router.post("/build/{build_id}/cancel", response_model=APIResponse, dependencies=[PREPARE_RUN])
def cancel_build(build_id: int, current_user: User = Depends(PREPARE)):
    ok = ov_svc.cancel_build(build_id)
    return APIResponse(success=ok, message="Cancel requested" if ok else "That build is not running here")


class ParamsReq(BaseModel):
    params: Dict[str, Any] = {}


# A — store list
@router.get("/scope/options", response_model=APIResponse)
def scope_options(current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=scope_svc.options())
    except Exception as e:
        _fail(e, "Store-list options")


# access: read — the store list these filters give; writes nothing
@router.post("/scope/preview", response_model=APIResponse)
def scope_preview(req: ParamsReq, current_user: User = Depends(get_current_user)):
    """The store list these filters give — writes nothing."""
    try:
        return APIResponse(data=scope_svc.preview(req.params))
    except Exception as e:
        _fail(e, "Store-list preview")


@router.post("/scope/build", response_model=APIResponse, dependencies=[PREPARE_RUN])
def scope_build(req: ParamsReq, current_user: User = Depends(PREPARE)):
    try:
        out = scope_svc.build(req.params, _uname(current_user))
        out.pop("rows", None)
        return APIResponse(success=out["status"] == "DONE", message=f"Store list #{out['build_id']} {out['status'].lower()}", data=out)
    except Exception as e:
        _fail(e, "Store-list build")


@router.get("/scope/{build_id}/stores", response_model=APIResponse)
def scope_stores(build_id: int, included: Optional[bool] = None, current_user: User = Depends(get_current_user),
                 ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ds.filter_rows(scope_svc.stores(build_id, included), "ST_CD", None))
    except Exception as e:
        _fail(e, "Store list")


# B — bin inventory
@router.get("/inventory/source", response_model=APIResponse)
def inventory_source(current_user: User = Depends(get_current_user)):
    """The LQUA table (rows, last pull, RDCs × storage types) and GRT ALC's Bin Master."""
    try:
        return APIResponse(data=inv_svc.source_status())
    except Exception as e:
        _fail(e, "Inventory source")


# access: read — the bins these choices give, in temp tables only; writes nothing
@router.post("/inventory/preview", response_model=APIResponse)
def inventory_preview(req: ParamsReq, current_user: User = Depends(get_current_user)):
    """The bins these choices give — temp tables only, writes nothing."""
    try:
        return APIResponse(data=inv_svc.preview(req.params))
    except Exception as e:
        _fail(e, "Inventory preview")


@router.post("/inventory/build", response_model=APIResponse, dependencies=[PREPARE_RUN])
def inventory_build(req: ParamsReq, current_user: User = Depends(PREPARE)):
    try:
        bid = inv_svc.start_build(req.params, _uname(current_user))
        return APIResponse(message=f"Inventory build {bid} started", data={"build_id": bid})
    except Exception as e:
        _fail(e, "Inventory build")


@router.get("/inventory/{build_id}/bins", response_model=APIResponse)
def inventory_bins(build_id: int, included: Optional[bool] = None, search: Optional[str] = None, top: int = 500,
                   current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=inv_svc.bins(build_id, included, search, min(top, 5000)))
    except Exception as e:
        _fail(e, "Bins")


@router.get("/inventory/{build_id}/bins/{bin_code}", response_model=APIResponse)
def inventory_bin(build_id: int, bin_code: str, current_user: User = Depends(get_current_user),
                  ds=Depends(get_data_scope)):
    """A bin's articles — cut to the category scope (a bin has no store)."""
    try:
        out = inv_svc.bin_contents(build_id, bin_code)
        out["rows"] = ds.filter_rows(out["rows"], None, "MAJ_CAT")
        return APIResponse(data=out)
    except Exception as e:
        _fail(e, "Bin contents")


# C — requirement
# access: read — the requirement for the current store list and inventory, temp tables only
@router.post("/req/preview", response_model=APIResponse)
def req_preview(req: ParamsReq, current_user: User = Depends(get_current_user)):
    """The requirement for the current store list and inventory — temp tables only."""
    try:
        return APIResponse(data=req_svc.preview(req.params))
    except Exception as e:
        _fail(e, "Requirement preview")


@router.post("/req/build", response_model=APIResponse, dependencies=[PREPARE_RUN])
def req_build(req: ParamsReq, current_user: User = Depends(PREPARE)):
    try:
        bid = req_svc.start_build(req.params, _uname(current_user))
        return APIResponse(message=f"Requirement build {bid} started", data={"build_id": bid})
    except Exception as e:
        _fail(e, "Requirement build")


@router.get("/req/{build_id}/rows", response_model=APIResponse)
def req_rows(build_id: int, level: str = "MJ", search: Optional[str] = None, top: int = 500,
             current_user: User = Depends(get_current_user), ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=req_svc.rows(build_id, level, search, min(top, 5000), scope_sql=ds.sql(store_col="ST_CD", product_col="MAJ_CAT")))
    except Exception as e:
        _fail(e, "Requirement rows")


# D — validate & freeze
@router.get("/pack/candidate", response_model=APIResponse)
def pack_candidate(current_user: User = Depends(get_current_user)):
    """What a freeze would take, with its checks — read only."""
    try:
        return APIResponse(data=pack_svc.candidate())
    except Exception as e:
        _fail(e, "Pack checks")


@router.post("/pack", response_model=APIResponse, dependencies=[PREPARE_RUN])
def pack_freeze(current_user: User = Depends(PREPARE)):
    try:
        out = pack_svc.freeze(_uname(current_user))
        return APIResponse(success=out["status"] == "DONE", message=f"Pack #{out['pack_id']} {'ready' if out['status'] == 'DONE' else 'blocked'}",
                           data=out)
    except Exception as e:
        _fail(e, "Freeze")


@router.get("/pack/current", response_model=APIResponse)
def pack_current(current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=pack_svc.current_pack())
    except Exception as e:
        _fail(e, "Current pack")


@router.get("/pack/{pack_id}", response_model=APIResponse)
def pack_get(pack_id: int, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=pack_svc.get(pack_id))
    except Exception as e:
        _fail(e, "Pack")


# ── run ─────────────────────────────────────────────────────────────────────
class RunReq(BaseModel):
    pack_id: Optional[int] = None
    warehouse_rule: Optional[str] = None      # SAME | HOME_FIRST | ANY — required, no default
    settings: Dict[str, Any] = {}
    dry_run: bool = False
    note: Optional[str] = None
    levels: Optional[List[float]] = None      # simulate only


@router.get("/run/gates", response_model=APIResponse)
def run_gates(pack_id: Optional[int] = None, rule: Optional[str] = None, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=run_svc.gates(pack_id, rule))
    except Exception as e:
        _fail(e, "Gates")


@router.post("/run/simulate", response_model=APIResponse)
def run_simulate(req: RunReq, current_user: User = Depends(RUN)):
    """Threshold sweep in memory — nothing is written."""
    try:
        pid = req.pack_id or (pack_svc.current_pack() or {}).get("BUILD_ID")
        if not pid:
            raise ValueError("No frozen pack yet")
        return APIResponse(data=run_svc.simulate(pid, req.settings, req.warehouse_rule, req.levels))
    except Exception as e:
        _fail(e, "Simulate")


@router.post("/run", response_model=APIResponse, dependencies=[RUN_RUN])
def run_start(req: RunReq, current_user: User = Depends(RUN)):
    try:
        sid = run_svc.start(req.pack_id, req.settings, req.warehouse_rule, req.dry_run, req.note, _uname(current_user))
        return APIResponse(message=f"Session {sid} started", data={"session_id": sid})
    except Exception as e:
        _fail(e, "Run")


@router.get("/run/{session_id}", response_model=APIResponse)
def run_get(session_id: int, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=run_svc.get_run(session_id))
    except Exception as e:
        _fail(e, "Session progress")


@router.post("/run/{session_id}/{action}", response_model=APIResponse, dependencies=[RUN_RUN])
def run_control(session_id: int, action: str, current_user: User = Depends(RUN)):
    """pause | resume | stop (keep what is aligned, partial) | cancel (nothing written)."""
    try:
        return APIResponse(message=f"{action.title()} requested", data=run_svc.control(session_id, action))
    except Exception as e:
        _fail(e, "Run control")


# ── sessions ────────────────────────────────────────────────────────────────
@router.get("/sessions", response_model=APIResponse)
def sessions(limit: int = 50, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=ses_svc.list_sessions(min(limit, 500)))
    except Exception as e:
        _fail(e, "Sessions")


@router.get("/sessions/{sid}", response_model=APIResponse)
def session(sid: int, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=ses_svc.get(sid))
    except Exception as e:
        _fail(e, "Session")


@router.get("/sessions/{sid}/aligned", response_model=APIResponse)
def session_aligned(sid: int, search: Optional[str] = None, store: Optional[str] = None, phase: Optional[str] = None,
                    cross_only: bool = False, top: int = 1000, current_user: User = Depends(get_current_user),
                    ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ses_svc.aligned_bins(sid, search, store, phase, cross_only, min(top, 10000),
                                                     scope_sql=ds.sql(store_col="ST_CD", product_col="MAJ_CAT")))
    except Exception as e:
        _fail(e, "Aligned bins")


@router.get("/sessions/{sid}/aligned/{bin_code}", response_model=APIResponse)
def session_bin_rows(sid: int, bin_code: str, current_user: User = Depends(get_current_user),
                     ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ses_svc.bin_rows(sid, bin_code, scope_sql=ds.sql(store_col="ST_CD", product_col="MAJ_CAT")))
    except Exception as e:
        _fail(e, "Bin rows")


@router.get("/sessions/{sid}/unaligned", response_model=APIResponse)
def session_unaligned(sid: int, reason: Optional[str] = None, search: Optional[str] = None, top: int = 1000,
                      current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(data=ses_svc.unaligned(sid, reason, search, min(top, 10000)))
    except Exception as e:
        _fail(e, "Unaligned bins")


@router.get("/sessions/{sid}/stores", response_model=APIResponse)
def session_stores(sid: int, current_user: User = Depends(get_current_user), ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ds.filter_rows(ses_svc.stores(sid), "ST_CD", None))
    except Exception as e:
        _fail(e, "Stores")


@router.get("/sessions/{sid}/categories", response_model=APIResponse)
def session_categories(sid: int, current_user: User = Depends(get_current_user), ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ds.filter_rows(ses_svc.categories(sid), None, "MAJ_CAT"))
    except Exception as e:
        _fail(e, "Categories")


@router.get("/sessions/{sid}/log", response_model=APIResponse)
def session_log(sid: int, bin: Optional[str] = None, store: Optional[str] = None, top: int = 1000,
                current_user: User = Depends(get_current_user), ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ses_svc.log(sid, bin, store, min(top, 10000), scope_sql=ds.sql(store_col="ST_CD")))
    except Exception as e:
        _fail(e, "Eligibility log")


@router.get("/sessions/{sid}/why", response_model=APIResponse)
def session_why(sid: int, bin: str, current_user: User = Depends(get_current_user), ds=Depends(get_data_scope)):
    """Why a bin went where it did — its articles, candidates and takers cut to the data scope;
    a store outside it is not named."""
    try:
        out = ses_svc.why_bin(sid, bin)
        if not ds.unlimited:
            out["contents"] = ds.filter_rows(out["contents"], None, "MAJ_CAT")
            out["takers"] = ds.filter_rows(out["takers"], None, "MAJ_CAT")
            for p in out["passes"]:
                p["candidates"] = ds.filter_rows(p["candidates"], "ST_CD", None)
            if out.get("sent") and not ds.allows(store=out["sent"].get("ST_CD")):
                out["sent"] = {**out["sent"], "ST_CD": None, "ST_NM": "a store outside your data scope"}
        return APIResponse(data=out)
    except Exception as e:
        _fail(e, "Why")


@router.get("/sessions/{sid}/export")
def session_export(sid: int, what: str = "aligned", current_user: User = Depends(SESSIONS_EXPORT),
                   ds=Depends(get_data_scope)):
    try:
        name, body = ses_svc.export_csv(sid, what, scope=ds)
    except Exception as e:
        _fail(e, "Export")
    return StreamingResponse(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.delete("/sessions/{sid}", response_model=APIResponse, dependencies=[SESSIONS_DELETE])
def session_delete(sid: int, confirm: str = "", current_user: User = Depends(SESSIONS)):
    if confirm != "DELETE":
        raise HTTPException(400, detail="Type DELETE to confirm")
    try:
        return APIResponse(message=f"Session {sid} deleted", data=ses_svc.delete(sid, _uname(current_user)))
    except Exception as e:
        _fail(e, "Delete session")


# ── approve & release (phase 4; bba_approve_service) ────────────────────────
class ApproveReq(BaseModel):
    exclude_bins: List[str] = []              # "approve without these bins"
    note: Optional[str] = None


class NoteReq(BaseModel):
    note: Optional[str] = None


class ReleaseReq(BaseModel):
    reason: str = ""


def _audit(db: Session, user: User, action: str, sid: Any, data: Dict[str, Any], rows: int = 1) -> None:
    """audit_log row (best effort — AuditService never blocks the operation)."""
    try:
        AuditService(db).log(table_name="ARS_BBA_SESSION", action_type=action, changed_by=_uname(user),
                             record_primary_key=str(sid), new_data=data, row_count=rows,
                             notes=f"BIN2BIN ALC {action.lower()}")
    except Exception:  # noqa: BLE001
        logger.warning(f"[bba] audit_log for {action} of {sid} failed")


@router.get("/approve/queue", response_model=APIResponse)
def approve_queue(current_user: User = Depends(get_current_user)):
    """Parked sessions waiting for approval; approved ones with their Pend ALC progress and locks. Read only."""
    try:
        return APIResponse(data=ap_svc.queue())
    except Exception as e:
        _fail(e, "Approval queue")


@router.get("/sessions/{sid}/recheck", response_model=APIResponse)
def session_recheck(sid: int, exclude: Optional[str] = None, current_user: User = Depends(get_current_user)):
    """AP_* checks against live data (LQUA, locks, MSA, grid), with `exclude` = bins to
    leave out (comma-separated), and the release preview. Read only."""
    try:
        return APIResponse(data=ap_svc.recheck(sid, exclude))
    except Exception as e:
        _fail(e, "Re-check session")


# access: read — the same re-check as the GET, with the bins to leave out in the body
@router.post("/sessions/{sid}/recheck", response_model=APIResponse)
def session_recheck_body(sid: int, req: ApproveReq, current_user: User = Depends(get_current_user)):
    """The same read-only re-check, with the bins to leave out in the body (a long list
    does not fit a URL)."""
    try:
        return APIResponse(data=ap_svc.recheck(sid, req.exclude_bins))
    except Exception as e:
        _fail(e, "Re-check session")


@router.post("/sessions/{sid}/approve", response_model=APIResponse)
def session_approve(sid: int, req: ApproveReq, current_user: User = Depends(APPROVE), db: Session = Depends(get_db)):
    """Re-check, then in ONE transaction: ARS_PEND_ALC rows (SESSION_ID 'BBA-<sid>', SOURCE /
    ALLOC_MODE 'BIN2BIN'), MSA + grid delta, operation APPROVE_BBA, bin locks, session APPROVED."""
    try:
        res = ap_svc.approve(sid, req.exclude_bins, _uname(current_user), req.note)
    except Exception as e:
        _fail(e, "Approve session")
    _audit(db, current_user, "APPROVE", sid, {k: res[k] for k in ("pend_session_id", "rows", "units", "bins_locked", "op_id",
                                                                  "excluded_bins", "alloc_type", "warn")}, res["rows"])
    return APIResponse(message=f"Session {sid} approved: {res['bins_locked']:,} bins locked, {res['rows']:,} pending rows, "
                               f"{res['units']:,.0f} units (operation #{res['op_id']})", data=res)


@router.post("/sessions/{sid}/revert", response_model=APIResponse)
def session_revert(sid: int, current_user: User = Depends(APPROVE), db: Session = Depends(get_db)):
    """Undo the approval through Pend ALC (refused once BDC / DO touched a row or a bin was
    dispatched): rows out, MSA + grid back, locks RELEASED, session PARKED again."""
    try:
        res = ap_svc.revert(sid, _uname(current_user))
    except Exception as e:
        _fail(e, "Revert approval")
    _audit(db, current_user, "REVERT", sid, {"op_id": res.get("op_id"), "pend_rows_deleted": res.get("pend_alc_rows_deleted"),
                                             "bba": res.get("bba")}, int(res.get("pend_alc_rows_deleted") or 0))
    return APIResponse(message=f"Approval of session {sid} reverted; it is parked again", data=res)


@router.post("/sessions/{sid}/discard", response_model=APIResponse)
def session_discard(sid: int, req: NoteReq = NoteReq(), current_user: User = Depends(APPROVE), db: Session = Depends(get_db)):
    """PARKED → DISCARDED; its rows stay for audit (nothing was posted or locked)."""
    try:
        res = ap_svc.discard(sid, _uname(current_user), req.note)
    except Exception as e:
        _fail(e, "Discard session")
    _audit(db, current_user, "DISCARD", sid, {"note": req.note})
    return APIResponse(message=f"Session {sid} discarded", data=res)


@router.get("/sessions/{sid}/transfer-list")
def session_transfer_list(sid: int, fmt: str = "json", top: int = 2000, current_user: User = Depends(get_current_user),
                          ds=Depends(get_data_scope)):
    """The warehouse's list: one line per bin in walking order (+ article lines in xlsx).
    fmt = json (first `top` bins) | csv (bins) | xlsx (Summary · Transfer list · Article lines).
    The csv / xlsx downloads need Export on 4 · Approve & Release."""
    if fmt in ("csv", "xlsx"):
        require_access(current_user, "PAGE_BBA_APPROVE", "EXPORT", "Downloading the transfer list")
    try:
        if fmt == "csv":
            name, body = ap_svc.transfer_csv(sid, ds)
            return StreamingResponse(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})
        if fmt == "xlsx":
            name, data = ap_svc.transfer_xlsx(sid, ds)
            return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})
        tl = ap_svc.transfer_list(sid, ds)
        tl["bins"] = tl["bins"][:max(1, min(top, 20000))]
        tl.pop("articles", None)
        return APIResponse(data=tl)
    except Exception as e:
        _fail(e, "Transfer list")


@router.get("/locks", response_model=APIResponse)
def bin_locks(status: Optional[str] = None, search: Optional[str] = None, session_id: Optional[int] = None, top: int = 1000,
              current_user: User = Depends(get_current_user), ds=Depends(get_data_scope)):
    try:
        return APIResponse(data=ap_svc.locks(status, search, session_id, min(top, 10000),
                                             scope_sql=ds.sql(store_col="l.ST_CD")))
    except Exception as e:
        _fail(e, "Bin locks")


@router.post("/locks/auto-release", response_model=APIResponse)
def bin_locks_auto_release(current_user: User = Depends(APPROVE)):
    """ACTIVE → DISPATCHED for locked bins the latest LQUA shows empty (data newer than the lock).
    Inventory builds run this too."""
    try:
        res = ap_svc.auto_release(_uname(current_user), take_slot=True)
        return APIResponse(message=f"{res['dispatched']:,} bin lock(s) marked dispatched" + (f" — {res['note']}" if res.get("note") else ""),
                           data=res)
    except Exception as e:
        _fail(e, "Auto-release")


@router.post("/locks/{lock_id}/release", response_model=APIResponse)
def bin_lock_release(lock_id: int, req: ReleaseReq, current_user: User = Depends(APPROVE), db: Session = Depends(get_db)):
    """ACTIVE → RELEASED by hand, with a reason. The session's Pend ALC rows are not touched."""
    try:
        res = ap_svc.release_lock(lock_id, req.reason, _uname(current_user))
    except Exception as e:
        _fail(e, "Release lock")
    try:
        AuditService(db).log(table_name="ARS_BBA_BIN_LOCK", action_type="RELEASE", changed_by=_uname(current_user),
                             record_primary_key=str(lock_id), new_data=res, notes="BIN2BIN ALC lock release")
    except Exception:  # noqa: BLE001
        logger.warning(f"[bba] audit_log for lock {lock_id} failed")
    return APIResponse(message=f"Lock on {res['bin']} released", data=res)


@router.get("/locks/{lock_id}/adhoc-close-file")
def bin_lock_adhoc_close_file(lock_id: int, current_user: User = Depends(get_current_user),
                              ds=Depends(get_data_scope)):
    """READ ONLY (2026-11-26): the bin's articles as a ready Pend ALC › Adhoc Close upload —
    SESSION_ID = 'BBA-<sid>', QTY = the bin's units — for a bin that is not going. Same
    EXPORT as the transfer list; closing them still needs Adhoc Close's own permission."""
    from app.services.pend_alc_service import adhoc_close_xlsx
    require_access(current_user, "PAGE_BBA_APPROVE", "EXPORT", "Downloading a bin's Adhoc Close file")
    try:
        res = ap_svc.lock_adhoc_rows(lock_id, scope_sql=ds.sql(store_col="l.ST_CD"))
    except Exception as e:
        _fail(e, "Adhoc Close file")
    lk = res["lock"]
    data = adhoc_close_xlsx(res["rows"], {"BIN": "bin", "PENDING_IN_SESSION": "pending"})
    name = f"AdhocClose_BIN2BIN_{lk['SESSION_ID']}_{lk['ST_CD']}_{str(lk['BIN']).replace('/', '-')[:40]}.xlsx"
    return Response(content=data,
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
