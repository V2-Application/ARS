"""
FA & CONS API  (prefix /fa-cons)

Data foundation for Project-Store (FA) and Consumables (CONS) allocation:
  • per-stream, per-scope SLOC selection      → facons_stock_service
  • dedicated FA/CONS MSA + store-stock calc   → facons_stock_service
  • MBQ Master (3-col upload + live enrichment) → facons_mbq_service

Allocation engine, Gap Report and pend_alc wiring are deferred (see
frontend/public/docs/manual/fa_cons.md).
"""
import io
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, get_data_scope
from app.models.rbac import User
from app.services import facons_stock_service as stock_svc
from app.services import facons_mbq_service as mbq_svc
from app.services import facons_store_list_service as store_svc
from app.services import facons_alloc_service as alloc_svc

router = APIRouter(prefix="/fa-cons", tags=["FA & CONS"])

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Page ids — actions declared in app/security/access_pages/fa_cons.py
SLOC = "PAGE_FA_SLOC_SETTINGS"
STOCK = "PAGE_FA_STOCK"
MBQ = "PAGE_FA_MBQ_MASTER"
STORES = "PAGE_FA_STORE_LIST"
ALLOC = "PAGE_FA_ALLOCATION"


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


# ── Data scope (Settings › Row-Level Security) ───────────────────────────────
# Reads below return only the user's stores / MAJ_CATs (filtered after the service
# read; the services and the engine runs — stock calc, allocation, gap pool draw-down —
# stay company-wide). Admins / users without rules get everything (scope.unlimited).
def _ref_majcat() -> Dict[str, str]:
    """ref_art → MAJ_CAT from the MBQ master, for rows that carry no MAJ_CAT
    (MBQ change history, pending lines, pending ops log)."""
    with get_data_engine().connect() as c:
        return {str(r[0]).strip(): r[1] for r in c.execute(text(
            f"SELECT ref_art, MAX(maj_cat) FROM {mbq_svc.MBQ} WHERE maj_cat IS NOT NULL GROUP BY ref_art"))}


def _in_scope(rows: List[dict], scope, store_key: Optional[str] = "st_cd",
              product_key: Optional[str] = "maj_cat") -> List[dict]:
    """The rows inside the user's data scope. A row with no store / MAJ_CAT is outside a
    limited dimension (never shown by accident); rows without a `product_key` column take
    their MAJ_CAT from the MBQ master by ref_art."""
    if scope.unlimited or not rows:
        return rows
    by_ref = (_ref_majcat() if product_key and scope.majcats is not None and product_key not in rows[0]
              else None)

    def store(r):
        return (r.get(store_key) or "") if store_key and scope.stores is not None else None

    def product(r):
        if not product_key or scope.majcats is None:
            return None
        v = r.get(product_key) if by_ref is None else by_ref.get(str(r.get("ref_art") or "").strip())
        return v or ""
    return [r for r in rows if scope.allows(store(r), product(r))]


def _xlsx(rows: List[dict], sheet: str) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        pd.DataFrame(rows).to_excel(w, index=False, sheet_name=sheet)
    return buf.getvalue()


# ── Schemas ───────────────────────────────────────────────────────────────────
class SlocItem(BaseModel):
    source: str            # 'STORE' (ARS_STORE_SLOC_SETTINGS) | 'MSA' (ARS_MSA_SLOC_SETTINGS)
    sloc: str
    stream: str            # 'FA' | 'CONS'
    active: bool = False   # on/off for this stream in this table


class SlocBulk(BaseModel):
    items: List[SlocItem]


class MbqSaveReq(BaseModel):
    st_cd: str
    ref_art: str
    mbq_q: float
    clr: Optional[str] = ""
    priority: Optional[int] = None
    cover_days: Optional[int] = None
    reason: Optional[str] = None
    remarks: Optional[str] = None
    source_type: Optional[str] = None    # CENTRAL | LOCAL (ref-art property)
    # stream is auto-segregated from DIV (CO→CONS, FA→FA); not chosen by the user


class SourceTypeReq(BaseModel):
    ref_art: str
    value: str                           # CENTRAL | LOCAL
    stream: Optional[str] = None


# ══════════════════════════════════════════════════════════════════════════════
# SLOC selection
# ══════════════════════════════════════════════════════════════════════════════
@router.get("/sloc-settings", response_model=APIResponse)
def list_sloc(stream: str, scope: Optional[str] = None,
              current_user: User = Depends(get_current_user)):
    try:
        items = stock_svc.list_sloc_settings(stream, scope)
        return APIResponse(success=True, message=f"{len(items)} SLOC(s)",
                           data={"items": items})
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


@router.put("/sloc-settings", response_model=APIResponse)
def bulk_update_sloc(body: SlocBulk, current_user: User = Depends(RequireAccess(SLOC, "STATUS"))):
    try:
        n = stock_svc.bulk_update_sloc_settings(
            [i.model_dump() for i in body.items], user=_uname(current_user))
        return APIResponse(success=True, message=f"Saved {n} SLOC setting(s)", data={"saved": n})
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons sloc bulk update failed")
        raise HTTPException(500, detail=str(e))


@router.get("/sloc-settings/stock-totals", response_model=APIResponse)
def sloc_stock_totals(stream: str, date: Optional[str] = None, force: bool = False,
                      current_user: User = Depends(get_current_user)):
    """Live per-SLOC stock qty (all SLOCs, active or not) for the stream's division —
    so you can see which SLOCs carry stock before activating them. Cached (15 min);
    force=true rebuilds and re-discovers new SLOCs from the same scan."""
    try:
        res = stock_svc.sloc_stock_totals(stream, date=date, force=force)
        return APIResponse(success=True, message="SLOC stock totals", data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons sloc stock totals failed")
        raise HTTPException(500, detail=str(e))


# Additive discovery only (new SLOCs go in as Inactive; no setting changes) — Stock & MSA
# runs it on every page load and GET /sloc-settings/stock-totals does the same on a
# cache miss, so opening either page is enough.
@router.post("/sloc-settings/sync", response_model=APIResponse)
def sync_sloc(stream: str, force: bool = False,
              current_user: User = Depends(RequireAccess(SLOC, "VIEW", any_of=[(STOCK, "VIEW")]))):
    """force=true (SLOC Settings › Sync): look now; otherwise at most every 10 minutes per process."""
    try:
        res = stock_svc.sync_slocs(stream, user=_uname(current_user), force=force)
        return APIResponse(success=True,
                           message=f"Synced — added {res['added']} new SLOC(s) to the listing tables",
                           data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons sloc sync failed")
        raise HTTPException(500, detail=str(e))


# ══════════════════════════════════════════════════════════════════════════════
# Stock calc
# ══════════════════════════════════════════════════════════════════════════════
@router.post("/stock/calculate", response_model=APIResponse)
def stock_calculate(stream: str, date: Optional[str] = None, divs: Optional[str] = None,
                    current_user: User = Depends(RequireAccess(STOCK, "RUN"))):
    """divs = comma-separated product DIVs to consider (default = stream's own div).
    stream='ALL' runs both FA and CONS."""
    div_list = [d.strip() for d in divs.split(",") if d.strip()] if divs else None
    user = _uname(current_user)
    try:
        if (stream or "").strip().upper() == "ALL":
            runs = [stock_svc.calculate(s, date=date, divs=div_list, user=user) for s in ("FA", "CONS")]
            store = sum(r["store_rows"] for r in runs)
            msa = sum(r["msa_rows"] for r in runs)
            warns = [w for r in runs for w in r["warnings"]]
            arch = next((r for r in runs if r.get("from_archive")), None)
            return APIResponse(success=True,
                               message=f"Stock calc done for FA + CONS: {store} store row(s), {msa} DC-pool row(s)"
                                       + (f" — stock of {arch['store_date']} read from the archive" if arch else ""),
                               data={"runs": runs, "store_rows": store, "msa_rows": msa, "warnings": warns})
        res = stock_svc.calculate(stream, date=date, divs=div_list, user=user)
        return APIResponse(success=True,
                           message=(f"Stock calc done (seq {res['sequence_id']}): "
                                    f"{res['store_rows']} store row(s), {res['msa_rows']} DC-pool row(s)"),
                           data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons stock calc failed")
        raise HTTPException(500, detail=str(e))


@router.get("/stock/results", response_model=APIResponse)
def stock_results(stream: str, scope: str, sequence_id: Optional[int] = None,
                  limit: int = 500, grain: str = "ref",
                  current_user: User = Depends(get_current_user),
                  data_scope=Depends(get_data_scope)):
    """`scope` here is STORE / MSA (which stock); `data_scope` is the user's RLS scope:
    store rows by store + MAJ_CAT, DC-pool (MSA) rows by MAJ_CAT only (they have no store)."""
    try:
        res = stock_svc.get_results(stream, scope, sequence_id, limit, grain)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    if not data_scope.unlimited:
        items = _in_scope(res["items"], data_scope,
                          store_key="loc" if res.get("scope") == "STORE" else None)
        res.update(items=items, row_count=len(items),
                   total_qty=sum(float(x.get("stk_ttl") or 0) for x in items))
    return APIResponse(success=True, message="ok", data=res)


@router.get("/stock/sequences", response_model=APIResponse)
def stock_sequences(stream: Optional[str] = None, limit: int = 20,
                    current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok",
                       data={"items": stock_svc.get_sequences(stream, limit)})


@router.get("/stock/dates", response_model=APIResponse)
def stock_dates(current_user: User = Depends(get_current_user)):
    """The Stock & MSA date picker (user 2026-11-30: default = the latest date in the data; a back date
    reads the archive): the newest stock DATE of each live source, and the days the archive holds."""
    try:
        fr = stock_svc.stock_freshness()
        src = {s["key"]: s for s in fr["sources"]}
        store = (src.get("STORE") or {}).get("newest_date")
        msa = (src.get("MSA") or {}).get("newest_date")
        arch = stock_svc.archive_range()
        return APIResponse(success=True, message="ok", data={
            "latest": store or msa, "store_latest": store, "msa_latest": msa,
            "store_loaded_at": (src.get("STORE") or {}).get("loaded_at"), "msa_loaded_at": (src.get("MSA") or {}).get("loaded_at"),
            **arch})
    except Exception as e:
        logger.exception("facons stock dates failed")
        raise HTTPException(500, detail=str(e))


@router.get("/stock/freshness", response_model=APIResponse)
def stock_freshness(refresh: bool = False, current_user: User = Depends(get_current_user)):
    """Stock age notice (user 2026-11-27): per stream the run in use, its age, the sources'
    newest stock and last Get Data load, and whether a new Calculate is needed + why."""
    try:
        return APIResponse(success=True, message="ok", data=stock_svc.stock_freshness(force=refresh))
    except Exception as e:
        logger.exception("facons stock freshness failed")
        raise HTTPException(500, detail=str(e))


class RunReason(BaseModel):
    reason: Optional[str] = None


def _svc_call(fn, *a, **k):
    try:
        return fn(*a, **k)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("facons call failed")
        raise HTTPException(500, detail=str(e))


# ══════════════════════════════════════════════════════════════════════════════
# MBQ Master
# ══════════════════════════════════════════════════════════════════════════════
def _mbq_summary(items: List[dict], stream: Optional[str]) -> Dict[str, Any]:
    """mbq_svc.summary() computed over the rows the user may see."""
    by_stream: Dict[str, int] = {}
    for r in items:
        by_stream[str(r["stream"])] = by_stream.get(str(r["stream"]), 0) + 1
    return {"stream": (stream or "ALL").upper(), "rows": len(items),
            "stores": len({r["st_cd"] for r in items}), "ref_arts": len({r["ref_art"] for r in items}),
            "total_mbq": float(sum(r.get("mbq_q") or 0 for r in items)), "by_stream": by_stream}


@router.get("/mbq", response_model=APIResponse)
def list_mbq(stream: Optional[str] = None, current_user: User = Depends(get_current_user),
             data_scope=Depends(get_data_scope)):
    """stream omitted → all rows (each carries its auto-segregated FA/CONS stream).
    Rows and summary tiles cover the user's data scope."""
    try:
        items = mbq_svc.list_mbq(stream)
        if data_scope.unlimited:
            summ = mbq_svc.summary(stream)
        else:
            items = _in_scope(items, data_scope)
            summ = _mbq_summary(items, stream)
        return APIResponse(success=True, message=f"{len(items)} MBQ row(s)",
                           data={"items": items, "summary": summ})
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


@router.post("/mbq", response_model=APIResponse)
def save_mbq(body: MbqSaveReq, current_user: User = Depends(RequireAccess(MBQ, "EDIT"))):
    try:
        stream = mbq_svc.resolve_stream(body.ref_art)   # auto-segregate by DIV
        res = mbq_svc.save_mbq(
            stream, body.st_cd, body.ref_art, body.mbq_q,
            clr=body.clr or "", priority=body.priority, cover_days=body.cover_days,
            reason=body.reason, remarks=body.remarks, source="edit", user=_uname(current_user),
            source_type=body.source_type)
        return APIResponse(success=True, message=f"Saved {res['st_cd']}/{res['ref_art']} ({stream})", data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons mbq save failed")
        raise HTTPException(500, detail=str(e))


@router.post("/mbq/source-type", response_model=APIResponse)
def set_source_type(body: SourceTypeReq, current_user: User = Depends(RequireAccess(MBQ, "EDIT"))):
    """Set CENTRAL/LOCAL for a reference article across all its stores (ref-art property)."""
    try:
        res = mbq_svc.set_source_type(body.ref_art, body.value, stream=body.stream, user=_uname(current_user))
        return APIResponse(success=True,
                           message=f"{res['ref_art']} → {res['source_type']} ({res['rows_updated']} store row(s))",
                           data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


@router.delete("/mbq/{row_id}", response_model=APIResponse)
def delete_mbq(row_id: int, reason: Optional[str] = None,
               current_user: User = Depends(RequireAccess(MBQ, "DELETE"))):
    """Inactivate an MBQ row (user 2026-11-30 — never deleted): MBQ_Q 0, hidden from the page and from
    Allocation / Gap Report, history kept. `reason` is mandatory (recorded on the INACTIVE event)."""
    try:
        res = mbq_svc.inactivate_mbq(row_id, user=_uname(current_user), reason=reason)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    return APIResponse(success=True, message=f"{res['st_cd']} / {res['ref_art']} made inactive (MBQ_Q 0) — kept in the history",
                       data=res)


def _scoped_review(scope, limit: int, **kw) -> Dict[str, Any]:
    """mbq_svc.change_review() for a scoped user: the events of their stores / MAJ_CATs,
    with the summary counted over those events."""
    items = _in_scope(mbq_svc.change_review(limit=100000, **kw)["items"], scope)
    n = lambda a: sum(1 for r in items if r["action"] == a)  # noqa: E731
    summary = {"total": len(items), "created": n("CREATE"), "updated": n("UPDATE"),
               "deleted": n("DELETE"), "approved": n("APPROVE"),
               "inactivated": n("INACTIVE"), "reactivated": n("REACTIVATE"),
               "stores": len({r["st_cd"] for r in items}), "ref_arts": len({r["ref_art"] for r in items}),
               "net_delta": float(sum((r.get("new_mbq") or 0) - (r.get("old_mbq") or 0) for r in items)),
               "shown": min(len(items), int(limit)), "capped": len(items) >= int(limit)}
    return {"items": items[:int(limit)], "summary": summary}


@router.get("/mbq/change-review", response_model=APIResponse)
def mbq_change_review(date_from: Optional[str] = None, date_to: Optional[str] = None,
                      stream: Optional[str] = None, action: Optional[str] = None,
                      st_cd: Optional[str] = None, ref_art: Optional[str] = None,
                      changed_by: Optional[str] = None, session_id: Optional[int] = None,
                      limit: int = 2000, current_user: User = Depends(get_current_user),
                      data_scope=Depends(get_data_scope)):
    """Audit of MBQ changes for a date / date-range OR a specific upload session
    (+ filters). Read-only. Events and summary cover the user's data scope."""
    kw = dict(date_from=date_from, date_to=date_to, stream=stream, action=action, st_cd=st_cd,
              ref_art=ref_art, changed_by=changed_by, session_id=session_id)
    res = (mbq_svc.change_review(limit=limit, **kw) if data_scope.unlimited
           else _scoped_review(data_scope, limit, **kw))
    return APIResponse(success=True, message=f"{res['summary']['total']} change event(s)", data=res)


@router.get("/mbq/change-review/export")
def mbq_change_review_export(date_from: Optional[str] = None, date_to: Optional[str] = None,
                             stream: Optional[str] = None, action: Optional[str] = None,
                             st_cd: Optional[str] = None, ref_art: Optional[str] = None,
                             changed_by: Optional[str] = None, session_id: Optional[int] = None,
                             current_user: User = Depends(RequireAccess(MBQ, "EXPORT")),
                             data_scope=Depends(get_data_scope)):
    kw = dict(date_from=date_from, date_to=date_to, stream=stream, action=action, st_cd=st_cd,
              ref_art=ref_art, changed_by=changed_by, session_id=session_id)
    data = (mbq_svc.change_review_export(**kw) if data_scope.unlimited
            else _xlsx(_scoped_review(data_scope, 100000, **kw)["items"], "MBQ Change Review"))
    return StreamingResponse(iter([data]), media_type=_XLSX,
                             headers={"Content-Disposition": 'attachment; filename="mbq_change_review.xlsx"'})


@router.get("/mbq/sessions", response_model=APIResponse)
def mbq_sessions(date_from: Optional[str] = None, date_to: Optional[str] = None,
                 limit: int = 50, current_user: User = Depends(get_current_user)):
    """Recent MBQ upload batches (sessions) for session-wise change review."""
    items = mbq_svc.list_sessions(date_from=date_from, date_to=date_to, limit=limit)
    return APIResponse(success=True, message=f"{len(items)} session(s)", data={"items": items})


@router.get("/mbq/history", response_model=APIResponse)
def mbq_history(st_cd: Optional[str] = None, ref_art: Optional[str] = None,
                limit: int = 300, current_user: User = Depends(get_current_user),
                data_scope=Depends(get_data_scope)):
    items = _in_scope(mbq_svc.list_history(st_cd, ref_art, limit), data_scope)
    return APIResponse(success=True, message=f"{len(items)} event(s)", data={"items": items})


class MbqDecision(BaseModel):
    decision: str            # APPROVE | REJECT
    note: Optional[str] = None


@router.get("/mbq/requests", response_model=APIResponse)
def mbq_requests(current_user: User = Depends(RequireAccess(MBQ))):
    """MBQ uploads sent for approval (SN 200 / FC-06) — newest first."""
    return APIResponse(success=True, message="ok", data={"items": _svc_call(mbq_svc.list_requests)})


@router.post("/mbq/requests/{req_id}/decide", response_model=APIResponse)
def mbq_request_decide(req_id: int, body: MbqDecision,
                       current_user: User = Depends(RequireAccess(MBQ, "APPROVE"))):
    # allow_own: whoever has Approve uploads may decide their own request too (user 2026-12-01 "Approver's own: direct")
    res = _svc_call(mbq_svc.decide_request, req_id, body.decision, body.note, _uname(current_user),
                    _is_admin(current_user), True)
    msg = (f"MBQ request #{req_id} approved — {res['rows']} row(s) written" if res["status"] != "REJECTED"
           else f"MBQ request #{req_id} rejected")
    return APIResponse(success=True, message=msg, data=res)


@router.get("/mbq/requests/{req_id}/download")
def mbq_request_download(req_id: int, current_user: User = Depends(RequireAccess(MBQ, "EXPORT")),
                         data_scope=Depends(get_data_scope)):
    """Every checked row of an upload request (action, old / new MBQ, problem) as Excel —
    to review it before approving (meeting point 3)."""
    rows = _svc_call(mbq_svc.request_details, req_id)
    if not data_scope.unlimited:
        rows = _in_scope(rows, data_scope, product_key=None)
    return StreamingResponse(iter([_xlsx(rows or [{"note": "no rows"}], f"MBQ request {req_id}")]), media_type=_XLSX,
                             headers={"Content-Disposition": f'attachment; filename="facons_mbq_request_{req_id}.xlsx"'})


@router.post("/mbq/upload", response_model=APIResponse)
def upload_mbq(file: UploadFile = File(...), dry_run: bool = False,
                     reason: Optional[str] = None,
                     current_user: User = Depends(RequireAccess(MBQ, "UPLOAD"))):
    """MBQ upload — auto-segregated FA/CONS by DIV. dry_run=true previews the
    create/update/unchanged breakdown WITHOUT writing (for a confirm-before-commit
    step); dry_run=false commits. `reason` is a batch-level change justification
    stamped on every changed row's event (shown in MBQ Change Review).
    A plain def: FastAPI runs it on a worker thread, so reading the workbook and the
    row-by-row save don't hold the event loop (2026-11-11; it was async def).
    An ADMIN / SUPER_ADMIN's own upload is written at once (approver mechanism rule 5, 2026-11-30); anyone
    else's becomes an MBQ request that someone else approves (SN 200). `direct` in the answer says which."""
    if not (file.filename or "").lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, detail="Please upload an .xlsx/.xls file")
    # written at once: an ADMIN / SUPER_ADMIN (rule 5) or — user 2026-12-01 "Approver's own: direct" — anyone holding
    # MBQ Master › Approve uploads (rule 4; every Admin / Super Admin is told by bell + mail)
    from app.security.dependencies import has_access
    admin = _is_admin(current_user)
    try:
        approver = has_access(current_user, MBQ, "APPROVE")
    except AttributeError:                       # a user object without roles / rights (scripts, tests): not an approver
        approver = False
    direct = admin or approver
    why = "admin" if admin else "approver"
    try:
        content = file.file.read()
        res = mbq_svc.ingest_upload(content, user=_uname(current_user), dry_run=dry_run,
                                    reason=reason, filename=file.filename, _apply=direct and not dry_run,
                                    direct_why=why)
        res["direct"] = direct
        res["direct_why"] = why if direct else None
        verb = ("Preview" if dry_run else
                f"Written (admin upload, no approval needed) as MBQ session #{res.get('session_id')}" if direct and admin else
                f"Written (you hold Approve uploads — no second approval; admins are told) as MBQ session #{res.get('session_id')}" if direct else
                f"Sent for approval as MBQ request #{res.get('request_id')}")
        msg = (f"{verb}: {res['created']} new, {res['updated']} changed, {res['unchanged']} unchanged, "
               f"{res['skipped']} skipped ({res.get('fa', 0)} FA / {res.get('cons', 0)} CONS)"
               + (f", {res['duplicates']} duplicate key(s)" if res.get("duplicates") else "")
               + (f", {res['error_count']} error(s)" if res.get("error_count") else ""))
        return APIResponse(success=(res.get("error_count", 0) == 0), message=msg, data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons mbq upload failed")
        raise HTTPException(400, detail=str(e))


# ══════════════════════════════════════════════════════════════════════════════
# Allocation (Phase B.1 — ref-art level, session-wise, SEPARATE from core pend_alc)
# ══════════════════════════════════════════════════════════════════════════════
def _is_admin(user: User) -> bool:
    roles = getattr(user, "role_codes", None) or []
    return "ADMIN" in roles or "SUPER_ADMIN" in roles


class AllocRunReq(BaseModel):
    stream: str = "ALL"
    store_scope: str = "UPC"
    run_date: Optional[str] = None
    stores: Optional[List[str]] = None       # SN 202
    maj_cats: Optional[List[str]] = None     # SN 203
    rdcs: Optional[List[str]] = None         # SN 204
    allow_old_stock: bool = False            # FC-03: run although the stock check found problems


@router.post("/alloc/run", response_model=APIResponse)
def alloc_run(stream: str = "ALL", store_scope: str = "UPC", run_date: Optional[str] = None,
              body: Optional[AllocRunReq] = None,
              current_user: User = Depends(RequireAccess(ALLOC, "RUN"))):
    """Run a FA/CONS allocation for a stream (FA/CONS/ALL) + store scope (UPC/OLD/ALL),
    optionally narrowed to stores / MAJ_CATs / RDCs. CENTRAL refs only; need less store
    stock and open pending; whole packs; older-store-first pool draw-down. The stock
    check answers 409 (code STOCK_CHECK) when the stock in use is old or a pool is empty —
    send allow_old_stock=true to run anyway. The session starts as a DRAFT."""
    b = body or AllocRunReq(stream=stream, store_scope=store_scope, run_date=run_date)
    try:
        res = alloc_svc.allocate(stream=b.stream, store_scope=b.store_scope, run_date=b.run_date,
                                 user=_uname(current_user), stores=b.stores, maj_cats=b.maj_cats,
                                 rdcs=b.rdcs, allow_old_stock=b.allow_old_stock)
        return APIResponse(success=True,
                           message=f"Alloc session {alloc_svc.label(res['session_id'])} (draft): {res['ref_rows']} ref line(s), "
                                   f"{int(res['units'])} unit(s) across {res['stores']} store(s)"
                                   + (f"; {res['left_out_count']} store × stream left out by the Store Master "
                                      f"(see the session)" if res.get("left_out_count") else ""),
                           data=res)
    except alloc_svc.StockCheck as e:
        raise HTTPException(409, detail={"code": "STOCK_CHECK", "message": str(e), "checks": e.checks})
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons alloc run failed")
        raise HTTPException(500, detail=str(e))


@router.get("/alloc/options", response_model=APIResponse)
def alloc_options(stream: str = "ALL", store_scope: str = "ALL",
                  current_user: User = Depends(RequireAccess(ALLOC)), data_scope=Depends(get_data_scope)):
    """Stores / MAJ_CATs / RDCs a run can be narrowed to, the stock run in use per stream
    (with its problems) and the FA & CONS settings."""
    res = _svc_call(alloc_svc.options, stream, store_scope)
    if not data_scope.unlimited:
        res["stores"] = _in_scope(res["stores"], data_scope, product_key=None)
        res["maj_cats"] = [m for m in res["maj_cats"]
                           if data_scope.majcats is None or m["maj_cat"] in data_scope.majcats]
    return APIResponse(success=True, message="ok", data=res)


class SessionDecision(BaseModel):
    decision: str            # APPROVE | REJECT
    note: Optional[str] = None


@router.post("/alloc/sessions/{session_id}/submit", response_model=APIResponse)
def alloc_submit(session_id: int, current_user: User = Depends(RequireAccess(ALLOC, "RUN"))):
    res = _svc_call(alloc_svc.submit_session, session_id, _uname(current_user))
    return APIResponse(success=True, message=f"Session {alloc_svc.label(session_id)} sent for approval", data=res)


@router.post("/alloc/sessions/{session_id}/decide", response_model=APIResponse)
def alloc_decide(session_id: int, body: SessionDecision,
                 current_user: User = Depends(RequireAccess(ALLOC, "APPROVE"))):
    # allow_own: whoever has Approve session may approve their own session too (user 2026-12-01 "same approve
    # allocation if have access as like own mbq"); admins are told (bell + mail)
    res = _svc_call(alloc_svc.decide_session, session_id, body.decision, body.note, _uname(current_user),
                    _is_admin(current_user), True)
    msg = (f"Session {alloc_svc.label(session_id)} approved — {res.get('lines', 0)} line(s) moved to Pending"
           + (f" (Operations log #{res['op_id']})" if res.get("op_id") else "")
           + (" — your own session; admins are told" if res.get("own") and not _is_admin(current_user) else "")
           if res["status"] == "APPROVED" else f"Session {alloc_svc.label(session_id)} rejected")
    return APIResponse(success=True, message=msg, data=res)


@router.post("/alloc/sessions/{session_id}/cancel", response_model=APIResponse)
def alloc_cancel(session_id: int, body: RunReason, current_user: User = Depends(RequireAccess(ALLOC, "RUN"))):
    res = _svc_call(alloc_svc.cancel_session, session_id, body.reason, _uname(current_user))
    return APIResponse(success=True, message=f"Session {alloc_svc.label(session_id)} cancelled", data=res)


@router.get("/alloc/rdc-summary", response_model=APIResponse)
def alloc_rdc_summary(session_id: int, current_user: User = Depends(RequireAccess(ALLOC)),
                      data_scope=Depends(get_data_scope)):
    rows = _svc_call(alloc_svc.rdc_summary, session_id)
    if not data_scope.unlimited:
        rows = _in_scope(rows, data_scope, store_key=None)
    return APIResponse(success=True, message="ok", data={"items": rows})


@router.get("/settings", response_model=APIResponse)
def facons_settings(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data={"values": _svc_call(stock_svc.get_settings),
                                                         "defs": {k: {kk: (list(vv) if isinstance(vv, tuple) else vv)
                                                                      for kk, vv in d.items()}
                                                                  for k, d in stock_svc.SETTINGS.items()}})


@router.put("/settings", response_model=APIResponse)
def facons_settings_save(body: Dict[str, Any], current_user: User = Depends(RequireAccess(ALLOC, "SETTINGS"))):
    res = _svc_call(stock_svc.save_settings, body, _uname(current_user))
    return APIResponse(success=True, message="Settings saved", data={"values": res})


@router.get("/alloc/sessions", response_model=APIResponse)
def alloc_sessions(limit: int = 50, current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data={"items": alloc_svc.list_sessions(limit)})


@router.get("/alloc/sessions/{session_id}/left-out", response_model=APIResponse)
def alloc_left_out(session_id: int, current_user: User = Depends(RequireAccess(ALLOC))):
    """The stores a session's run left out (the list itself sends only the count)."""
    return APIResponse(success=True, message="ok", data=_svc_call(alloc_svc.left_out, session_id))


@router.get("/alloc/results", response_model=APIResponse)
def alloc_results(session_id: int, current_user: User = Depends(get_current_user),
                  data_scope=Depends(get_data_scope)):
    """A session's ref lines — those of the user's stores / MAJ_CATs. (The session list,
    /alloc/sessions, keeps its stored company-wide counts.)"""
    return APIResponse(success=True, message="ok",
                       data={"items": _in_scope(alloc_svc.get_ref_rows(session_id), data_scope)})


class AllocArtReq(BaseModel):
    session_id: int
    ref_id: int
    items: List[dict]


@router.get("/alloc/articles", response_model=APIResponse)
def alloc_articles(session_id: int, ref_id: int, current_user: User = Depends(get_current_user),
                   data_scope=Depends(get_data_scope)):
    """Member articles for a ref line — warehouse stock + current split — for the
    manual-override picker. A line outside the user's data scope reads as not found."""
    if not data_scope.unlimited:
        with get_data_engine().connect() as c:
            line = c.execute(text(f"SELECT st_cd, maj_cat FROM {alloc_svc.REF} WHERE id=:i AND session_id=:s"),
                             {"i": ref_id, "s": session_id}).mappings().all()
        if not _in_scope([dict(r) for r in line], data_scope):
            raise HTTPException(404, detail="ref line not found")
    try:
        return APIResponse(success=True, message="ok", data=alloc_svc.article_suggestions(session_id, ref_id))
    except ValueError as e:
        raise HTTPException(404, detail=str(e))


@router.post("/alloc/articles", response_model=APIResponse)
def alloc_save_articles(body: AllocArtReq, current_user: User = Depends(RequireAccess(ALLOC, "EDIT"))):
    """Save a manual article split (override) for one ref line."""
    try:
        res = alloc_svc.save_articles(body.session_id, body.ref_id, body.items, user=_uname(current_user))
        return APIResponse(success=True, message=f"Saved {res['articles']} article(s) = {int(res['total'])} unit(s)", data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


# FA & CONS › Pending Alloc and Gap Report pages were removed 2026-11-30 (user: "Pending Alloc, Gap Report page not
# required now ... pending alloc will manage in reconciliation page"): FA & CONS lines live in Pending Allocation
# (Reconciliation, DO entry, Adhoc Close, Generate BDC, Manual Entry, Operations log). Their /fa-cons/pend* and
# /fa-cons/gap endpoints went with them.


# ══════════════════════════════════════════════════════════════════════════════
# Store Master (was "UPC Store List") — like the BDC Schedule: own FA / CONS ACT-IN + CONS days,
# the store master's fields as they are, CHECK OK / EXTRA / MISSING (user 2026-11-30)
# ══════════════════════════════════════════════════════════════════════════════
class StoreAddReq(BaseModel):
    st_cd: str
    remarks: Optional[str] = None


class StoreRow(BaseModel):
    st_cd: str
    is_active: Optional[Any] = None          # 1 / 0 (one flag for FA and CONS, user 2026-11-30)
    cons_days: Optional[Any] = None
    remarks: Optional[str] = None


class StoreSaveReq(BaseModel):
    rows: List[StoreRow]
    # which fields each row sends; cons_days / remarks: null = clear
    fields: Optional[List[str]] = None


def _store_require(current_user: User):
    from app.security.dependencies import require_access

    def check(action: str, st_cd: str):
        what = {"CREATE": f"Adding store {st_cd}", "EDIT": f"Changing store {st_cd}"}.get(action, st_cd)
        require_access(current_user, STORES, action, what)
    return check


@router.get("/store-list", response_model=APIResponse)
def store_list(current_user: User = Depends(get_current_user), data_scope=Depends(get_data_scope)):
    """The Store Master: every store added here and every store of the store master (FULL OUTER
    JOIN), the user's stores only (priority stays the network-wide rank)."""
    res = store_svc.list_master()
    items = _in_scope(res["items"], data_scope, product_key=None)
    added = [r for r in items if r["in_list"]]
    summ = {"total": len(added), "upc": sum(1 for r in added if r["status"] == "UPC"),
            "old": sum(1 for r in added if r["status"] == "OLD"),
            "not_in_master": sum(1 for r in items if r["check"] == "EXTRA"),
            "not_added": sum(1 for r in items if r["check"] == "MISSING")}
    return APIResponse(success=True, message=f"{len(added)} store(s) added, {summ['not_added']} not added",
                       data={"items": items, "summary": summ,
                             "cons_days_before_open": res["cons_days_before_open"], "today": res["today"]})


@router.post("/store-list/save", response_model=APIResponse)
def store_save(body: StoreSaveReq, current_user: User = Depends(get_current_user),
               data_scope=Depends(get_data_scope)):
    """Save the page's changed rows: a store not added yet is added (Add store right), an added
    store's ACTIVE 1 / 0 and CONS days change (Edit active right); each change logged."""
    from app.security.dependencies import has_access
    if not (has_access(current_user, STORES, "CREATE") or has_access(current_user, STORES, "EDIT")):
        raise HTTPException(403, detail="Saving the Store Master needs 'Add store' or 'Edit active' (Settings › Roles).")
    fields = set(body.fields or ["is_active", "cons_days"])
    rows = [{"st_cd": r.st_cd, **{k: getattr(r, k) for k in ("is_active", "cons_days", "remarks")
                                  if k in fields}} for r in body.rows]
    if not data_scope.unlimited:
        bad = [r["st_cd"] for r in rows if not data_scope.allows(r["st_cd"].strip().upper(), None)]
        if bad:
            raise HTTPException(403, detail=f"Outside your data scope: {', '.join(bad[:10])}")
    try:
        res = store_svc.save_rows(rows, user=_uname(current_user), source="PAGE", require=_store_require(current_user))
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    return APIResponse(success=True, message=f"Saved: {res['added']} added, {res['changed']} changed", data=res)


@router.get("/store-list/sources", response_model=APIResponse)
def store_sources(current_user: User = Depends(RequireAccess(STORES))):
    """Where the Store Master's columns come from (like the BDC Schedule's panel)."""
    try:
        from app.database.session import system_engine
        try:
            with system_engine.connect() as sys_conn:
                data = store_svc.sources(sys_conn)
        except Exception as e:                       # system DB down → still the counts
            logger.warning(f"[facons store-list/sources] system database not read: {e}")
            data = store_svc.sources(None)
        return APIResponse(success=True, message="ok", data=data)
    except Exception as e:
        logger.exception("facons store sources failed")
        raise HTTPException(500, detail=str(e))


@router.get("/store-list/validation", response_model=APIResponse)
def store_list_validation(current_user: User = Depends(get_current_user),
                          data_scope=Depends(get_data_scope)):
    res = {k: _in_scope(v, data_scope, product_key=None) for k, v in store_svc.validation().items()}
    return APIResponse(success=True,
                       message=f"{len(res['missing_in_master'])} missing in master, {len(res['missing_in_list'])} missing in list",
                       data=res)


@router.post("/store-list", response_model=APIResponse)
def store_add(body: StoreAddReq, current_user: User = Depends(RequireAccess(STORES, "CREATE"))):
    try:
        res = store_svc.add_store(body.st_cd, remarks=body.remarks, user=_uname(current_user))
        return APIResponse(success=True, message=f"{res['st_cd']} {'added' if res['added'] else 'updated'}", data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


@router.delete("/store-list/{row_id}", response_model=APIResponse)
def store_delete(row_id: int, current_user: User = Depends(RequireAccess(STORES, "DELETE"))):
    store_svc.delete_store(row_id, user=_uname(current_user))
    return APIResponse(success=True, message=f"Removed store {row_id}", data=None)


@router.post("/store-list/add-missing", response_model=APIResponse)
def store_add_missing(source: str = "master_upc", status: str = "UPC",
                      current_user: User = Depends(RequireAccess(STORES, "CREATE"))):
    """Bulk-add missing stores: source=master_upc | master | mbq."""
    res = store_svc.add_missing(source=source, status=status, user=_uname(current_user))
    return APIResponse(success=True, message=f"Added {res['added']} store(s) from {res['source']}", data=res)


@router.post("/store-list/upload", response_model=APIResponse)
def store_upload(file: UploadFile = File(...), current_user: User = Depends(RequireAccess(STORES, "UPLOAD"))):
    # a plain def: runs on a worker thread, not the event loop (2026-11-11; it was async def)
    if not (file.filename or "").lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, detail="Please upload an .xlsx/.xls file")
    try:
        res = store_svc.ingest_upload(file.file.read(), user=_uname(current_user))
        msg = (f"Uploaded: {res['added']} new, {res['changed']} changed, {res['existing']} already added"
               + (f", {len(res['missing_in_master'])} not in the store master" if res['missing_in_master'] else ""))
        return APIResponse(success=True, message=msg, data=res)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    except Exception as e:
        logger.exception("facons store upload failed")
        raise HTTPException(400, detail=str(e))


@router.get("/store-list/history", response_model=APIResponse)
def store_history(st_cd: Optional[str] = None, limit: int = 300,
                  current_user: User = Depends(get_current_user),
                  data_scope=Depends(get_data_scope)):
    items = _in_scope(store_svc.list_history(st_cd, limit), data_scope, product_key=None)
    return APIResponse(success=True, message=f"{len(items)} event(s)", data={"items": items})


# access: open — blank template (headers + two ZZ sample rows, no data)
@router.get("/store-list/template")
def store_template(current_user: User = Depends(get_current_user)):
    return StreamingResponse(
        iter([store_svc.template_bytes()]), media_type=_XLSX,
        headers={"Content-Disposition": 'attachment; filename="facons_store_list_template.xlsx"'})


# access: open — blank template (headers + two ZZ sample rows, no data)
@router.get("/mbq/template")
def mbq_template(current_user: User = Depends(get_current_user)):
    return StreamingResponse(
        iter([mbq_svc.template_bytes()]), media_type=_XLSX,
        headers={"Content-Disposition": 'attachment; filename="facons_mbq_template.xlsx"'})


@router.get("/mbq/export")
def mbq_export(stream: Optional[str] = None, current_user: User = Depends(RequireAccess(MBQ, "EXPORT")),
               data_scope=Depends(get_data_scope)):
    try:
        data = (mbq_svc.export_bytes(stream) if data_scope.unlimited else
                _xlsx(_in_scope(mbq_svc.list_mbq(stream), data_scope),
                      f"{mbq_svc._norm_stream(stream)} MBQ" if stream else "FA CONS MBQ"))
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    fname = f"facons_mbq_{stream.lower()}.xlsx" if stream else "facons_mbq_all.xlsx"
    return StreamingResponse(
        iter([data]), media_type=_XLSX,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'})
