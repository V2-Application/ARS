"""
msa_alloc_review.py — Reports › MSA vs Alloc review.

National (per grid) → store → option drill over one allocation batch, plus a
store-first view. Numbers come from the per-batch build in
app/services/msa_alloc_review.py (see its docstring for every formula).

    GET  /msa-alloc-review/batches       recent batches + snapshot + build state
    GET  /msa-alloc-review/grids         grids available for a batch
    GET  /msa-alloc-review/build-status  state of the build (automatic when a run is approved)
    POST /msa-alloc-review/build         generate a batch that has no review (or whose build failed)
    GET  /msa-alloc-review/prebuild      pre-builds of this backend (waits while a listing runs)
    POST /msa-alloc-review/prebuild/stop stop a running pre-build before its next part
    GET  /msa-alloc-review/national      national rows of one grid + totals + PARAMETER counts
                                         (MJ rows: PLAN_STORES = stores with DISP_Q > 0; live PROC_GRT /
                                         UNPROC_GRT from ET_MSA_STK, GRT_PEND / PEND_ALL from ARS_PEND_ALC)
    GET  /msa-alloc-review/grt-pend      live GRT stock (V02_GRT / 0032) + V01 stock + open pending (GRT / all) per MAJ_CAT
    GET  /msa-alloc-review/rdc-split     MSA at the run / used / left + GRT stock + pending, every MAJ_CAT by RDC
    GET  /msa-alloc-review/over-sizes    shipped over 100 % of plan, bottom-up from the size rows (MAJ_CATs / stores)
    GET  /msa-alloc-review/plan-stores   stores of each MAJ_CAT by plan (DISP_Q > 0) × status after the run
    GET  /msa-alloc-review/stores        store rows of one MAJ_CAT (× grid value)
    GET  /msa-alloc-review/store-list    stores of the batch (store picker)
    GET  /msa-alloc-review/store-view    every MAJ_CAT (× grid value) of one store
    GET  /msa-alloc-review/options       option rows of one store × MAJ_CAT
    GET  /msa-alloc-review/why           why MSA was left while stores stayed short — reasons
                                         (MJ: every MAJ_CAT; other grids: one MAJ_CAT's values)
    GET  /msa-alloc-review/why-detail    the options and stores behind those reasons, one MAJ_CAT (× value)
    GET  /msa-alloc-review/sloc          opening store stock by SLOC (national, per MAJ_CAT × store, per store)
    GET  /msa-alloc-review/size-fit      one grid: stock left the stores could still take (their size asks within
                                         their need left in the grid value), the rule that stopped it, the rest
    GET  /msa-alloc-review/size-fit/detail  one option (or one size of it) store by store
    GET  /msa-alloc-review/size-fit/value-stores  the stores of a grid value: plan, stock, need, could still go
    GET  /msa-alloc-review/size-fit/store-options one store of a grid value: its options and their sizes
    GET  /msa-alloc-review/size-fit/national      a MAJ_CAT's MSA options and sizes, every RDC
    GET  /msa-alloc-review/size-fit/store-msa-options  every MSA option (all RDCs) against one store
    GET  /msa-alloc-review/size-fit/store-option-sizes one option at one store, size by size (MSA + the store's size rows)
    GET  /msa-alloc-review/size-fit/store-grids   one store's need left in every grid of a MAJ_CAT
    GET  /msa-alloc-review/size-fit/store-fits    per store: MSA left that fits its short values (checked grids)
    GET  /msa-alloc-review/size-fit/over-plan     shipped above 100 % of plan, grid by grid (MAJ_CAT or one store)
    GET  /msa-alloc-review/export        the current level as .xlsx, template column order
"""
from __future__ import annotations

import io
import time
from typing import Any, Dict, List, Optional

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel

from app.database.session import get_data_engine
from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, get_data_scope
from app.services.rls_scope import UNLIMITED, Scope
from app.services import msa_alloc_review as mar
from app.services import msa_alloc_why as why
from app.services import msa_alloc_sloc as sloc
from app.services import msa_alloc_fit as fit

router = APIRouter(prefix="/msa-alloc-review", tags=["MSA vs Alloc Review"])

# Settings → Roles › Reports › MSA vs Alloc Review (app/security/access_pages/reports.py)
PAGE = "PAGE_MSA_ALLOC_REVIEW"
RUN = RequireAccess(PAGE, "RUN")
EXPORT = RequireAccess(PAGE, "EXPORT")

_SUM_COLS = ["STORES", "PLAN_STORES", "PROC_GRT", "UNPROC_GRT", "V01", "GRT_PEND", "PEND_ALL", "PEND_RUN",
             "DISP_Q", "MBQ_ORIG", "MBQ", "OP_STK", "REQ_ORIG", "REQ_OP",
             "SHIP_RL", "SHIP_TBC", "SHIP_TBL", "SHIP_QTY", "HOLD_QTY", "POOL_USED",
             "MSA_QTY", "MSA_REM", "REQ_REM", "STORES_SHORT", "OPTS_LISTED", "OPTS_SHIPPED"]


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(f) if f.is_integer() else round(f, 2)


def _clean(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in row.items():
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
        elif isinstance(v, (int, float)) or (v is not None and type(v).__name__ == "Decimal"):
            out[k] = _num(v)
        else:
            out[k] = v
    return out


def _ship_pct(ship, msa):
    msa = float(msa or 0)
    return round(float(ship or 0) / msa * 100, 2) if msa > 0 else None


def _store_status(r: Dict[str, Any]) -> str:
    if float(r.get("REQ_OP") or 0) <= 0:
        return "NO NEED"
    if float(r.get("REQ_REM") or 0) <= 0:
        return "MET"
    return "SHORT" if float(r.get("SHIP_QTY") or 0) > 0 else "NOTHING SHIPPED"


def _decorate_store(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for r in rows:
        r = _clean(r)
        r["CL_STK"] = _num((r.get("OP_STK") or 0) + (r.get("SHIP_QTY") or 0))
        r["STORE_STATUS"] = _store_status(r)
        r.update(mar.store_fill(r.get("MBQ"), r.get("OP_STK"), r.get("SHIP_QTY")))   # fill after the run, ≤ MBQ
        r.pop("BATCH_ID", None)
        out.append(r)
    return out


# ── data scope (Settings › Row-Level Security) ───────────────────────────────
# The review's stored reads are shared by every reviewer (ARS_RPT_* tables and the
# services' in-memory caches), so the scope is applied here, per request, on what was
# read — never inside a cached read. MAJ_CAT-level rows (national, why, size fit) are
# totals over all stores: a product scope drops MAJ_CATs, a store scope can't split them.
def _scope_check(scope: Scope, maj_cat: Optional[str] = None, werks: Optional[str] = None) -> None:
    if maj_cat and not scope.allows(majcat=maj_cat):
        raise HTTPException(status_code=403, detail=f"MAJ_CAT {maj_cat} is outside your data scope")
    if werks and not scope.allows(store=werks):
        raise HTTPException(status_code=403, detail=f"Store {werks} is outside your data scope")


def _by_store(scope: Scope, rows: List[Dict[str, Any]], product: Optional[str] = "MAJ_CAT") -> List[Dict[str, Any]]:
    return scope.filter_rows(rows, store_key="WERKS", product_key=product)


def _by_majcat(scope: Scope, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return scope.filter_rows(rows, store_key=None, product_key="MAJ_CAT")


def _batch_or_404(conn, batch_id: str) -> Dict[str, Any]:
    st = mar.build_status(conn, batch_id)
    return st or {"BATCH_ID": batch_id, "STATUS": "NOT_BUILT"}


# Planned / not planned × status after the run, per MAJ_CAT (mar.plan_split), kept
# per build: a rebuild (new FINISHED_AT) reads it again.
_plan_cache: Dict[str, Any] = {}


def _plan_split(conn, batch_id: str, build: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """MAJ_CAT → rows {PLANNED, STORE_STATUS, STORES, SHIP_STORES, DISP_Q, MBQ,
    OP_STK, REQ_OP, SHIP_QTY, REQ_REM}, one per (planned, status)."""
    key = f"{batch_id}|{build.get('FINISHED_AT')}"
    hit = _plan_cache.get(key)
    if hit is not None:
        return hit
    out: Dict[str, Dict[tuple, Dict[str, Any]]] = {}
    for r in mar.plan_split(conn, batch_id):
        status = _store_status({"REQ_OP": r["NEED"], "REQ_REM": r["NEED_LEFT"], "SHIP_QTY": r["SHIPPED"]})
        t = out.setdefault(r["MAJ_CAT"], {}).setdefault((bool(r["PLANNED"]), status), {
            "PLANNED": bool(r["PLANNED"]), "STORE_STATUS": status, "STORES": 0, "SHIP_STORES": 0,
            "DISP_Q": 0.0, "MBQ": 0.0, "OP_STK": 0.0, "REQ_OP": 0.0, "SHIP_QTY": 0.0, "REQ_REM": 0.0})
        t["STORES"] += int(r["STORES"])
        t["SHIP_STORES"] += int(r["STORES"]) if r["SHIPPED"] else 0
        for k in ("DISP_Q", "MBQ", "OP_STK", "REQ_OP", "SHIP_QTY", "REQ_REM"):
            t[k] += float(r[k] or 0)
    res = {mc: [_clean(v) for v in by.values()] for mc, by in out.items()}
    if len(_plan_cache) > 20:
        _plan_cache.clear()
    _plan_cache[key] = res
    return res


# Fill after the run per MAJ_CAT over its stores (mar.fill_by_majcat), kept per build.
_fill_cache: Dict[str, Any] = {}
_FILL_KEYS = ("FILL_QTY", "FILL_LOW", "FILL_LT50", "FILL_LT80", "FILL_LT100", "FILL_FULL")


def _fill_split(conn, batch_id: str, build: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    key = f"{batch_id}|{build.get('FINISHED_AT')}"
    hit = _fill_cache.get(key)
    if hit is None:
        hit = mar.fill_by_majcat(conn, batch_id)
        if len(_fill_cache) > 20:
            _fill_cache.clear()
        _fill_cache[key] = hit
    return hit


def _fill_pct(qty, mbq) -> Optional[float]:
    mbq = float(mbq or 0)
    return round(float(qty or 0) / mbq * 100, 2) if mbq > 0 else None


# Shipped over 100 % of plan, bottom-up from the size rows (mar.over_sizes),
# MAJ_CAT → store → figures; kept per build like the plan split.
_over_cache: Dict[str, Any] = {}
_OVER_SUMS = ("SHIP", "OVER_100", "SIZES_OVER") + tuple(f"OVER_{c}" for c in mar.OVER_CAUSES)


def _over_by_store(conn, batch_id: str, build: Dict[str, Any]) -> Dict[str, Dict[str, Dict[str, Any]]]:
    key = f"{batch_id}|{build.get('FINISHED_AT')}"
    hit = _over_cache.get(key)
    if hit is not None:
        return hit
    res: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for r in mar.over_sizes(conn, batch_id):
        res.setdefault(r["MAJ_CAT"], {})[r["WERKS"]] = _clean({k: r[k] for k in _OVER_SUMS})
    if len(_over_cache) > 20:
        _over_cache.clear()
    _over_cache[key] = res
    return res


def _over_of_majcat(stores: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    t = {k: _num(sum(float(s.get(k) or 0) for s in stores.values())) for k in _OVER_SUMS}
    t["OVER_STORES"] = sum(1 for s in stores.values() if float(s.get("OVER_100") or 0) > 0)
    return t


# ---------------------------------------------------------------------------
# Batches / grids / build
# ---------------------------------------------------------------------------
@router.get("/batches", response_model=APIResponse)
def list_batches(limit: int = Query(30, ge=1, le=200),
                 current_user: User = Depends(get_current_user)):
    """Recent allocation batches, newest first, with where their snapshot lives
    (HISTORY = approved, PARKED / REJECTED, NONE = purged) and the build state."""
    with get_data_engine().connect() as conn:
        rows = mar.list_batches(conn, limit)
    return APIResponse(data={"items": [_clean(r) for r in rows]})


@router.get("/grids", response_model=APIResponse)
def list_grids(batch_id: Optional[str] = None,
               current_user: User = Depends(get_current_user)):
    with get_data_engine().connect() as conn:
        if batch_id:
            src = mar.resolve_sources(conn, batch_id)
            grids = mar.usable_grids(conn, src) if src.listing else mar.list_grids(conn)
        else:
            grids = mar.list_grids(conn)
    return APIResponse(data={"items": grids})


class BuildBody(BaseModel):
    batch_id: str


@router.post("/build", response_model=APIResponse)
def start_build(body: BuildBody, current_user: User = Depends(RUN)):
    """Generate the review of a batch that has none, or whose build failed.
    Approved runs get theirs automatically (listing.py approve_parked_run);
    this covers parked runs and runs approved before that. A batch with a
    review is not rebuilt from here (409), nor one whose snapshot is purged
    (400). The build also reads live tables (queue status, vw_master_product,
    Grid Builder), so a late generate takes those as they are now."""
    bid = (body.batch_id or "").strip()
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        st = mar.build_status(conn, bid)
        if st and st.get("STATUS") == "DONE":
            raise HTTPException(409, "This batch already has a review")
        if not mar.resolve_sources(conn, bid).listing:
            raise HTTPException(400, "This batch's snapshot has been purged, so its review can't be generated")
    res = mar.schedule_build(bid, getattr(current_user, "username", None))
    msg = "Generating the review" if res.get("started") else "The review is already being generated"
    return APIResponse(message=msg, data=res)


@router.get("/build-status", response_model=APIResponse)
def get_build_status(batch_id: str, current_user: User = Depends(get_current_user)):
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        return APIResponse(data=_clean(_batch_or_404(conn, batch_id)))


@router.get("/prebuild", response_model=APIResponse)
def get_prebuild(current_user: User = Depends(get_current_user)):
    """Pre-builds (Business Rule RPT_REVIEW_PREBUILD) of this backend: RUNNING / WAITING (a listing is running,
    WAITING_FOR = its session) / STOPPING / STOPPED / DONE, part now, parts done of total."""
    return APIResponse(data={"items": mar.prebuild_status(), "wait_sec": mar.PREBUILD_WAIT_SEC})


class PrebuildStopBody(BaseModel):
    batch_id: Optional[str] = None


@router.post("/prebuild/stop", response_model=APIResponse)
def stop_prebuild(body: PrebuildStopBody, current_user: User = Depends(RUN)):
    """Stop a running pre-build (every running one without batch_id) before its next part — no backend restart.
    The parts not built are built on a reviewer's first open, as without the pre-build."""
    asked = mar.stop_prebuild((body.batch_id or "").strip() or None, getattr(current_user, "username", None))
    if not asked:
        raise HTTPException(404, "No pre-build is running")
    return APIResponse(message=f"Stopping the pre-build of {', '.join(asked)} before its next part",
                       data={"batches": asked})


# ---------------------------------------------------------------------------
# National
# ---------------------------------------------------------------------------
# Live warehouse figures on the MAJ_CAT rows: GRT stock (latest ET_MSA_STK) and
# the open pending list. Read once for every MAJ_CAT, kept a few minutes.
_live_cache: Dict[str, Any] = {}
_LIVE_TTL = 300


def _live(key: str, read):
    hit = _live_cache.get(key)
    if hit and time.time() - hit[0] < _LIVE_TTL:
        return hit[1]
    val = read()
    if len(_live_cache) > 20:
        _live_cache.clear()
    _live_cache[key] = (time.time(), val)
    return val


def _add_grt_pend(conn, batch_id: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """PROC_GRT / UNPROC_GRT / V01 (ET_MSA_STK stock, SLOC V02_GRT / 0032 / V01) and GRT_PEND / PEND_ALL
    (open pending list, GRT / every type) on the MAJ_CAT rows. PEND_ALL takes
    in the current run: its open rows when the run is in the pending list,
    else (a parked run) its SHIP. Returns what the figures are as of."""
    info: Dict[str, Any] = {}
    try:
        stk = _live("grt", lambda: mar.grt_stock(conn))
        info["grt_date"] = max((str(v["STK_DATE"]) for v in stk.values() if v.get("STK_DATE")), default=None)
    except Exception as ex:          # live extras only; the review stands without them
        logger.warning(f"[msa-alloc] GRT stock not available: {ex}")
        stk = None
    try:
        pend = _live(f"pend|{batch_id}", lambda: mar.open_pending(conn, batch_id))
        if pend is not None:
            info["run_in_pending"] = pend["in_list"]
    except Exception as ex:
        logger.warning(f"[msa-alloc] pending list not available: {ex}")
        pend = None
    for r in items:
        s = (stk or {}).get(r.get("MAJ_CAT")) or {}
        for c in mar.GRT_SLOCS:
            r[c] = _num(s.get(c) or 0) if stk is not None else None
        if pend is None:
            r["GRT_PEND"] = r["PEND_ALL"] = r["PEND_RUN"] = None
            continue
        p = pend["by_mc"].get(r.get("MAJ_CAT")) or {}
        run = float(p.get("PEND_RUN") or 0) if pend["in_list"] else float(r.get("SHIP_QTY") or 0)
        r["GRT_PEND"] = _num(p.get("GRT_PEND") or 0)
        r["PEND_RUN"] = _num(run)
        r["PEND_ALL"] = _num(float(p.get("PEND_ALL") or 0) + (0 if pend["in_list"] else run))
    return info


def _national(conn, batch_id: str, grid: str, div: Optional[str], sub_div: Optional[str],
              maj_cat: Optional[str], parameter: Optional[str], include_zero: bool,
              short_only: bool, stock_left_only: bool, scope: Scope = UNLIMITED,
              with_live: bool = False) -> Dict[str, Any]:
    mar.ensure_tables(conn)
    build = _batch_or_404(conn, batch_id)
    base = {"build": _clean(build), "items": [], "totals": {}, "buckets": [],
            "grid": grid}
    if build.get("STATUS") != "DONE":
        return base
    mc = (maj_cat or "").lower()
    rows = [r for r in _by_majcat(scope, mar.national_rows(conn, batch_id, grid, include_zero))
            if (not div or r.get("DIV") == div)
            and (not sub_div or r.get("SUB_DIV") == sub_div)
            and (not mc or mc in f"{r.get('MAJ_CAT')} {r.get('GRID_VAL')}".lower())
            and (not short_only or (r.get("STORES_SHORT") or 0) > 0)
            and (not stock_left_only or r.get("STOCK_LEFT_SHORT"))]
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r.get("PARAMETER")] = counts.get(r.get("PARAMETER"), 0) + 1
    # MAJ_CAT rows: stores where the MAJ_CAT is planned (DISP_Q > 0). OVER 100%
    # (bottom-up, a read of the run's allocation rows) comes on its own: GET /over-sizes.
    plan = _plan_split(conn, batch_id, build) if grid == mar.MJ else {}
    fill = _fill_split(conn, batch_id, build) if grid == mar.MJ else {}
    items = []
    for r in rows:
        if parameter and r.get("PARAMETER") != parameter:
            continue
        r = _clean(r)
        if grid == mar.MJ:
            r["PLAN_STORES"] = sum(p["STORES"] for p in plan.get(r.get("MAJ_CAT"), []) if p["PLANNED"])
            # fill after the run, bottom-up from the stores (each ≤ its MBQ); FILL_LOW = stores below FILL_MIN
            f = fill.get(r.get("MAJ_CAT"), {})
            r.update({k: f.get(k, 0) for k in _FILL_KEYS})
            r["FILL_PCT"] = _fill_pct(f.get("FILL_QTY"), f.get("MBQ"))
        r["SHIP_PCT"] = _ship_pct(r.get("SHIP_QTY"), r.get("MSA_QTY"))
        r.pop("BATCH_ID", None)
        items.append(r)
    if grid == mar.MJ and with_live:          # the page reads them apart (GET /grt-pend); the export here
        base["live"] = _add_grt_pend(conn, batch_id, items)
    totals = {c: _num(sum(float(i.get(c) or 0) for i in items)) for c in _SUM_COLS}
    totals["SHIP_PCT"] = _ship_pct(totals["SHIP_QTY"], totals["MSA_QTY"])
    totals["ROWS"] = len(items)
    totals["STOCK_LEFT_SHORT"] = sum(int(i.get("STOCK_LEFT_SHORT") or 0) for i in items)
    if grid == mar.MJ:
        for k in _FILL_KEYS:
            totals[k] = _num(sum(float(i.get(k) or 0) for i in items))
        totals["FILL_PCT"] = _fill_pct(totals["FILL_QTY"], sum(float(fill.get(i.get("MAJ_CAT"), {}).get("MBQ") or 0) for i in items))
    base.update(items=items, totals=totals,
                buckets=[{"parameter": k, "count": counts.get(k, 0)}
                         for k in mar.PARAM_ORDER if k in counts or k != "NO REQ"])
    return base


@router.get("/national", response_model=APIResponse)
def national(batch_id: str, grid: str = "MJ", div: Optional[str] = None,
             sub_div: Optional[str] = None, maj_cat: Optional[str] = None,
             parameter: Optional[str] = None, include_zero: bool = False,
             short_only: bool = False, stock_left_only: bool = False,
             current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        return APIResponse(data=_national(conn, batch_id, grid, div, sub_div, maj_cat,
                                          parameter, include_zero, short_only, stock_left_only, scope))


@router.get("/grt-pend", response_model=APIResponse)
def grt_pend(batch_id: str, current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Live warehouse figures of every MAJ_CAT of the batch (MJ rows), read after
    the table so it shows at once: PROC_GRT / UNPROC_GRT (latest ET_MSA_STK, SLOC
    V02_GRT / 0032) and GRT_PEND / PEND_ALL / PEND_RUN (open pending list)."""
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        rows = [{"MAJ_CAT": r["MAJ_CAT"], "SHIP_QTY": r.get("SHIP_QTY")}
                for r in _by_majcat(scope, mar.national_rows(conn, batch_id, mar.MJ, True))]
        live = _add_grt_pend(conn, batch_id, rows)
    for r in rows:
        r.pop("SHIP_QTY", None)
    return APIResponse(data={"items": rows, "live": live})


_rdc_cache: Dict[tuple, Any] = {}
RDC_KEYS = ("MSA_QTY", "POOL_USED", "MSA_REM", "SHIP_QTY", "PROC_GRT", "UNPROC_GRT", "V01", "GRT_PEND", "PEND_ALL")


@router.get("/rdc-split", response_model=APIResponse)
def rdc_split(batch_id: str, current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """MSA_QTY / MSA_REM (and MSA used, shipped) and PROC_GRT / UNPROC_GRT / GRT_PEND /
    PEND_ALL of every MAJ_CAT of the batch by RDC — the MAJ_CAT table's RDC hovers
    (user 2026-11-26). The run's MSA by RDC is kept per build, the live warehouse
    figures a few minutes. PEND_ALL takes in the run as the MAJ_CAT row does: a run
    not in the pending list yet (parked) adds its shipments at the RDC they came from."""
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        build = _batch_or_404(conn, batch_id)
        if build.get("STATUS") != "DONE":
            return APIResponse(data={"items": [], "live": False})
        mcs = {r["MAJ_CAT"] for r in _by_majcat(scope, mar.national_rows(conn, batch_id, mar.MJ, True))}
        key = (batch_id, str(build.get("FINISHED_AT")))
        run = _rdc_cache.get(key)
        if run is None:
            run = mar.rdc_run_split(conn, batch_id)
            if len(_rdc_cache) > 10:
                _rdc_cache.clear()
            _rdc_cache[key] = run
        try:
            live = _live(f"rdc|{batch_id}", lambda: mar.rdc_live_split(conn, batch_id))
        except Exception as ex:          # live extras only
            logger.warning(f"[msa-alloc] RDC live figures not available: {ex}")
            live = None
    by_live = (live or {}).get("by_mc", {})
    in_list = (live or {}).get("in_list")
    items = []
    for mc in sorted(mcs):
        for rdc in sorted(set(run.get(mc, {})) | set(by_live.get(mc, {}))):
            r, lv = run.get(mc, {}).get(rdc, {}), by_live.get(mc, {}).get(rdc, {})
            d = {"MAJ_CAT": mc, "RDC": rdc, **{k: _num(r.get(k) or 0) for k in ("MSA_QTY", "POOL_USED", "MSA_REM", "SHIP_QTY")}}
            if live is not None:
                d.update({k: _num(lv.get(k) or 0) for k in (*mar.GRT_SLOCS, "GRT_PEND")})
                d["PEND_ALL"] = _num(float(lv.get("PEND_ALL") or 0) + (0 if in_list or in_list is None else float(r.get("SHIP_QTY") or 0)))
            if any(d.get(k) for k in RDC_KEYS):
                items.append(d)
    return APIResponse(data={"items": items, "live": live is not None, "run_in_pending": in_list,
                             "grt_date": (live or {}).get("grt_date")})


@router.get("/over-sizes", response_model=APIResponse)
def over_sizes(batch_id: str, maj_cat: Optional[str] = None,
               current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Shipped over 100 % of plan, bottom-up from the run's size rows (room =
    MAX(SZ_MBQ − SZ_STK, 0), over = MAX(SHIP − room, 0), added up): every
    MAJ_CAT of the batch in the user's scope {MAJ_CAT, SHIP, OVER_100,
    OVER_STORES, SIZES_OVER, OVER_PACK / OVER_ROUNDS / OVER_OTHER}, or with
    maj_cat its stores. First read of a batch ~5 s, then kept per build."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        build = _batch_or_404(conn, batch_id)
        if build.get("STATUS") != "DONE":
            return APIResponse(data={"items": []})
        try:
            over = _over_by_store(conn, batch_id, build)
        except RuntimeError as ex:
            raise HTTPException(status_code=404, detail=str(ex))
    if maj_cat:
        items = [dict(v, WERKS=w) for w, v in over.get(maj_cat, {}).items()]
        return APIResponse(data={"items": _by_store(scope, items, None)})
    items = [dict(_over_of_majcat(st), MAJ_CAT=mc) for mc, st in over.items()]
    return APIResponse(data={"items": _by_majcat(scope, items)})


@router.get("/plan-stores", response_model=APIResponse)
def plan_stores(batch_id: str, maj_cat: Optional[str] = None,
                current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Stores of each MAJ_CAT by plan (DISP_Q > 0 or not) and status after the run
    (SHORT / NOTHING SHIPPED / MET / NO NEED): store count, stores shipped and
    sums. One MAJ_CAT, or every MAJ_CAT of the batch in the user's scope."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        build = _batch_or_404(conn, batch_id)
        plan = _plan_split(conn, batch_id, build) if build.get("STATUS") == "DONE" else {}
    items = [dict(p, MAJ_CAT=mc) for mc, ps in plan.items() if not maj_cat or mc == maj_cat for p in ps]
    return APIResponse(data={"items": _by_majcat(scope, items)})


@router.get("/majcat", response_model=APIResponse)
def majcat_detail(batch_id: str, maj_cat: str, current_user: User = Depends(get_current_user),
                  scope: Scope = Depends(get_data_scope)):
    """One MAJ_CAT across every grid: the MJ row plus each grid's value rows,
    grids in the order the build used (Grid Builder order)."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        build = _batch_or_404(conn, batch_id)
        rows = mar.majcat_rows(conn, batch_id, maj_cat) if build.get("STATUS") == "DONE" else []
    order = [g for g in str(build.get("GRIDS") or "").split(",") if g]
    by_grid: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        r = _clean(r)
        r["SHIP_PCT"] = _ship_pct(r.get("SHIP_QTY"), r.get("MSA_QTY"))
        r.pop("BATCH_ID", None)
        by_grid.setdefault(r["GRID"], []).append(r)
    order += [g for g in by_grid if g not in order]
    mj = (by_grid.get(mar.MJ) or [None])[0]
    try:
        with get_data_engine().connect() as conn:
            applies = mar.gh_flags(conn, batch_id, maj_cat) if rows else {}
    except Exception as ex:       # the flags only label the grid view
        logger.warning(f"[msa-alloc] GH flags of {batch_id} not available: {ex}")
        applies = {}
    # MJ requirement split per grid value: made by the build; an older build
    # gets it once, in the background (every grid's store rows, a few minutes).
    split_ready = True
    if rows:
        with get_data_engine().connect() as conn:
            split_ready = mar.mj_split_ready(conn, batch_id)
        if not split_ready:
            mar.schedule_mj_split(batch_id)
    return APIResponse(data={
        "maj_cat": maj_cat, "mj": mj, "applies": applies, "mj_split_ready": split_ready,
        "grids": [{"grid": g, "rows": by_grid.get(g, [])} for g in order if g != mar.MJ],
    })


# ---------------------------------------------------------------------------
# Why MSA was left while stores stayed short
# ---------------------------------------------------------------------------
@router.get("/why", response_model=APIResponse)
def why_reasons(batch_id: str, grid: str = "MJ", maj_cat: Optional[str] = None,
                current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Reason rows (LISTING / ALLOC / RDC stages). MJ returns every MAJ_CAT of
    the batch; another grid needs maj_cat and returns that MAJ_CAT's values.
    Worked out and stored on first request when the build predates it."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        build = _batch_or_404(conn, batch_id)
        if build.get("STATUS") != "DONE":
            return APIResponse(data={"items": []})
        try:
            rows = why.why_rows(conn, batch_id, grid, maj_cat if grid != mar.MJ else maj_cat or None)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data={"items": [_clean(r) for r in _by_majcat(scope, rows)]})


@router.get("/why-detail", response_model=APIResponse)
def why_detail(batch_id: str, maj_cat: str, grid: str = "MJ", grid_val: Optional[str] = None,
               current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        try:
            data = why.why_detail(conn, batch_id, maj_cat, grid, grid_val)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    if not scope.unlimited:       # a new dict: `data` is the service's shared cache entry
        data = {**data, "stores": _by_store(scope, data.get("stores") or [], None)}
    return APIResponse(data=data)


@router.get("/size-fit", response_model=APIResponse)
def size_fit(batch_id: str, maj_cat: str, grid: str = "MJ", current_user: User = Depends(get_current_user),
             scope: Scope = Depends(get_data_scope)):
    """Every grid's values of a MAJ_CAT (stock left, could still go in whole
    pieces — what the stores asked for in the same sizes, each store up to its
    need left in the value — the rules that stopped it, no store needs) and the
    MSA articles with this grid's could still go. One read of the run per
    MAJ_CAT (~20–40 s), kept in ARS_RPT_MSA_ALLOC_FIT: instant after that, for
    every reviewer."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.grid_view(conn, batch_id, maj_cat, grid)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data=data)


@router.get("/size-fit/detail", response_model=APIResponse)
def size_fit_detail(batch_id: str, maj_cat: str, gen_art: Optional[str] = None, clr: Optional[str] = None,
                    var_art: Optional[str] = None, rdc: Optional[str] = None, grid: str = "MJ",
                    current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """One option of a MAJ_CAT (or one size of it, var_art) store by store: what
    each store asked for in the size, what it got and the rule on the rest, and
    the stores the option never reached the allocator in. COULD_GO (within the
    store's need left in the option's value of `grid`) adds up to the article's
    could still go. Without gen_art: reads the MAJ_CAT's store rows into memory
    (~10–30 s once) so its options open at once."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.detail(conn, batch_id, maj_cat, gen_art, clr, var_art, rdc, grid)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    if not scope.unlimited and "rows" in data:     # store rows; the size totals stay all-store
        data = {**data, "rows": _by_store(scope, data["rows"], None)}
    return APIResponse(data=data)


@router.get("/size-fit/value-stores", response_model=APIResponse)
def size_fit_value_stores(batch_id: str, maj_cat: str, grid: str = "MJ", grid_val: Optional[str] = None,
                          current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Every store of a grid value — plan, stock, need at start, shipped, need
    left, what it could still take and the rule that stopped it — and the
    value's sizes holding the stock no store needs."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        try:
            res = fit.value_stores(conn, batch_id, maj_cat, grid, grid_val)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
        res = {**res, "stores": mar.enrich_stores(conn, _by_store(scope, res["stores"], None))}
    res["stores"] = [_clean(r) for r in res["stores"]]
    return APIResponse(data=res)


@router.get("/size-fit/store-options", response_model=APIResponse)
def size_fit_store_options(batch_id: str, maj_cat: str, werks: str, grid: str = "MJ",
                           grid_val: Optional[str] = None, current_user: User = Depends(get_current_user),
                           scope: Scope = Depends(get_data_scope)):
    """One store of a grid value: the options (GEN_ART × CLR) it could still
    take, with the rule that stopped each, and their sizes."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        try:
            res = fit.store_options(conn, batch_id, maj_cat, grid, grid_val, werks)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data=res)


@router.get("/size-fit/national", response_model=APIResponse)
def size_fit_national(batch_id: str, maj_cat: str, current_user: User = Depends(get_current_user),
                      scope: Scope = Depends(get_data_scope)):
    """The MAJ_CAT's MSA options and sizes over every RDC: MSA (by RDC), shipped,
    held, MSA left, the stores, still needed, could still go. Σ MSA left = the
    MAJ_CAT's MSA_REM. From the MAJ_CAT's one read (fit_all)."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.national_options(conn, batch_id, maj_cat)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
        data["age_date"] = _add_ages(conn, maj_cat, data.get("options") or [])
    return APIResponse(data=data)


def _add_ages(conn, maj_cat: str, rows: List[Dict[str, Any]]) -> Optional[str]:
    """Ageing of each option (AGE = days since its last goods receipt, FIRST_GRC / LAST_GRC from
    vw_master_product) on option rows; the day it is counted to (IST), or None. Extras only — the
    options stand without them."""
    try:
        ages = mar.option_ages(conn, maj_cat)
        mar.add_option_ages(rows, ages)
        return str(ages["date"]) if ages.get("date") else None
    except Exception as ex:
        logger.warning(f"[msa-alloc] option ageing not available for {maj_cat}: {ex}")
        return None


@router.get("/size-fit/store-msa-options", response_model=APIResponse)
def size_fit_store_msa_options(batch_id: str, maj_cat: str, werks: str, grid: str = "MJ",
                               grid_val: Optional[str] = None, current_user: User = Depends(get_current_user),
                               scope: Scope = Depends(get_data_scope)):
    """Every MSA option of the MAJ_CAT (of the grid value), all RDCs, at one store:
    what the allocator did with it there, else why the listing kept it out, else
    not on its listing. Σ MSA left = the MAJ_CAT's (value's) MSA_REM."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.store_msa_options(conn, batch_id, maj_cat, grid, grid_val, werks)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
        data["age_date"] = _add_ages(conn, maj_cat, data.get("items") or [])
    return APIResponse(data=data)


@router.get("/size-fit/store-option-sizes", response_model=APIResponse)
def size_fit_store_option_sizes(batch_id: str, maj_cat: str, werks: str, gen_art: str, clr: Optional[str] = None,
                                current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """One option at one store, size by size (user 2026-11-27: "store opt to var/size in that opt"): each
    size's MSA at the run / left (every RDC) and the store's size rows of the run — size MBQ, stock, need,
    shipped, held, still needed, could still go, the rule. From the option drill's read (fit.detail)."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.store_option_sizes(conn, batch_id, maj_cat, gen_art, clr, werks)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data=data)


@router.get("/size-fit/over-plan", response_model=APIResponse)
def size_fit_over_plan(batch_id: str, maj_cat: str, werks: Optional[str] = None,
                       current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """What the run shipped above 100 % of plan, grid by grid and value by value
    (the MAJ_CAT, or one store of it). From the MAJ_CAT's one read (fit_all)."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.over_plan(conn, batch_id, maj_cat, werks)
        except (RuntimeError, ValueError) as ex:
            raise HTTPException(status_code=404, detail=str(ex))
    return APIResponse(data=data)


@router.get("/size-fit/store-grids", response_model=APIResponse)
def size_fit_store_grids(batch_id: str, maj_cat: str, werks: str, current_user: User = Depends(get_current_user),
                         scope: Scope = Depends(get_data_scope)):
    """One store's MJ_REQ_REM grid by grid: per grid the values it is still short
    in (plan, stock, shipped, need left) and the options that would fill them
    (CEIL(need left ÷ ACS_D)). From the MAJ_CAT's one read (fit_all)."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.store_grids(conn, batch_id, maj_cat, werks)
        except (RuntimeError, ValueError) as ex:
            raise HTTPException(status_code=404, detail=str(ex))
    return APIResponse(data=data)


@router.get("/size-fit/store-fits", response_model=APIResponse)
def size_fit_store_fits(batch_id: str, maj_cat: str, current_user: User = Depends(get_current_user),
                        scope: Scope = Depends(get_data_scope)):
    """Per store of a MAJ_CAT: the MSA left that could still go to it under the
    grids the run checks, and those options left / passing the TBL size check."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        _batch_or_404(conn, batch_id)
        try:
            data = fit.store_fits(conn, batch_id, maj_cat)
        except (RuntimeError, ValueError) as ex:
            raise HTTPException(status_code=404, detail=str(ex))
    return APIResponse(data={**data, "items": _by_store(scope, data["items"], None)})


@router.get("/sloc", response_model=APIResponse)
def sloc_stock(batch_id: str, grid: str = "MJ", maj_cat: Optional[str] = None,
               werks: Optional[str] = None, current_user: User = Depends(get_current_user),
               scope: Scope = Depends(get_data_scope)):
    """Opening store stock by SLOC. MJ without maj_cat / werks: every MAJ_CAT,
    national. maj_cat: that MAJ_CAT (× grid value) per store. werks: that store,
    every MAJ_CAT (× grid value). Worked out and stored on first request."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        build = _batch_or_404(conn, batch_id)
        if build.get("STATUS") != "DONE":
            return APIResponse(data={"items": []})
        try:
            rows = sloc.sloc_rows(conn, batch_id, grid, maj_cat, werks)
        except (RuntimeError, ValueError) as ex:
            raise HTTPException(status_code=404, detail=str(ex))
    return APIResponse(data={"items": [_clean(r) for r in _by_store(scope, rows)]})


# ---------------------------------------------------------------------------
# Store / option drills
# ---------------------------------------------------------------------------
@router.get("/stores", response_model=APIResponse)
def stores(batch_id: str, maj_cat: str, grid: str = "MJ", grid_val: Optional[str] = None,
           werks: Optional[str] = None,
           current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Store rows of a MAJ_CAT (× grid value). werks: only that store — the store drill's grid tab
    (every value of the grid at the store; user 2026-11-27)."""
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        try:
            rows = mar.store_rows_for_majcat(conn, batch_id, grid, maj_cat)
            # MJ basis: every store's MJ requirement left, split over its values
            rows = mar.mj_split_stores(conn, batch_id, grid, rows, maj_cat=maj_cat)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
        if grid_val is not None and grid != mar.MJ:
            rows = [r for r in rows if r.get("GRID_VAL") == grid_val]
        if werks:
            rows = [r for r in rows if r.get("WERKS") == werks]
        rows = mar.enrich_stores(conn, _by_store(scope, rows, None), batch_id)
        items = _decorate_store(rows)
        if grid == mar.MJ:                        # the store's OVER 100%, bottom-up from its sizes
            try:
                over = _over_by_store(conn, batch_id, _batch_or_404(conn, batch_id)).get(maj_cat, {})
            except RuntimeError as ex:            # a run without a size plan: no OVER 100%
                logger.warning(f"[msa-alloc] over 100% of {batch_id}: {ex}")
                over = None
            if over is not None:
                for r in items:
                    o = over.get(r["WERKS"], {})
                    r.update({k: o.get(k, 0) for k in _OVER_SUMS if k != "SHIP"})
    return APIResponse(data={"items": items})


@router.get("/store-list", response_model=APIResponse)
def store_list(batch_id: str, current_user: User = Depends(get_current_user),
               scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        mar.ensure_tables(conn)
        rows = mar.enrich_stores(conn, _by_store(scope, mar.store_list(conn, batch_id), None), batch_id)
    items = []
    for r in rows:                       # one line per store: its MAJ_CATs added up (MJ basis)
        r = _clean(r)
        r["MJ_REQ_REM"] = r.get("REQ_REM")
        r["CL_STK"] = _num((r.get("OP_STK") or 0) + (r.get("SHIP_QTY") or 0))
        r["FILL_PCT"] = _fill_pct(r.get("FILL_QTY"), r.get("MBQ"))
        items.append(r)
    return APIResponse(data={"items": items})


@router.get("/store-view", response_model=APIResponse)
def store_view(batch_id: str, werks: str, grid: str = "MJ", over_plan: bool = False,
               current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """The store's MAJ_CATs (× grid values) with requirement or a shipment; over_plan
    (MJ) adds the trading (APP / GM) MAJ_CATs whose stock after the run is above
    100% of plan — the store's excess, OVER_PLAN_ONLY on the row."""
    _scope_check(scope, werks=werks)
    with get_data_engine().connect() as conn:
        try:
            rows = mar.store_rows_for_werks(conn, batch_id, grid, werks)
            rows = mar.mj_split_stores(conn, batch_id, grid, rows, werks=werks)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
        rows = mar.enrich_stores(conn, _by_majcat(scope, rows))
        trading = exc.trading_majcats(conn, batch_id) if over_plan and grid == mar.MJ else set()

    def used(r) -> bool:
        return float(r.get("REQ_OP") or 0) > 0 or float(r.get("SHIP_QTY") or 0) > 0

    def over(r) -> bool:                      # FLOOR(stock after the run − plan 100%) ≥ 1, as msa_alloc_excess
        cl = float(r.get("OP_STK") or 0) + float(r.get("SHIP_QTY") or 0)
        return r.get("MAJ_CAT") in trading and cl - float(r.get("MBQ_ORIG") or 0) >= 1
    out = []
    for r in rows:
        if used(r):
            out.append(r)
        elif trading and over(r):
            out.append({**r, "OVER_PLAN_ONLY": True})
    out = _decorate_store(out)
    for r in out:
        if r.get("OVER_PLAN_ONLY"):
            r["STORE_STATUS"] = "OVER PLAN"         # no need, nothing shipped, stock above 100% of plan
    return APIResponse(data={"items": out})


@router.get("/options", response_model=APIResponse)
def options(batch_id: str, werks: str, maj_cat: str, grid: str = "MJ",
            grid_val: Optional[str] = None, current_user: User = Depends(get_current_user),
            scope: Scope = Depends(get_data_scope)):
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        rows = mar.option_rows(conn, batch_id, grid, werks, maj_cat, grid_val)
    return APIResponse(data={"items": [_clean(r) for r in rows]})


# ---------------------------------------------------------------------------
# Export — template column order
# ---------------------------------------------------------------------------
def _national_frame(items: List[Dict[str, Any]], grid: str, growth: float, batch_id: str) -> pd.DataFrame:
    g = int(round(growth or 100))
    cols = [("BATCH_ID", None), ("SEG", "SEG"), ("DIV", "DIV"), ("SUB_DIV", "SUB_DIV"),
            ("STATUS", "STATUS"), ("MAJ_CAT", "MAJ_CAT")]
    if grid != mar.MJ:
        cols.append((grid, "GRID_VAL"))
    cols.append(("STORES", "STORES"))
    if grid == mar.MJ:
        cols.append(("PLAN_STORES", "PLAN_STORES"))
    cols += [("DISP_Q", "DISP_Q"), ("MBQ@100%", "MBQ_ORIG"),
             (f"MBQ@{g}%", "MBQ"), ("OP_STK", "OP_STK"), ("REQ@100%", "REQ_ORIG"),
             ("REQ_OP", "REQ_OP"), ("SHIP_QTY", "SHIP_QTY")]
    if grid == mar.MJ:
        cols += [("OVER_100%", "OVER_100"), ("OVER_100%_STORES", "OVER_STORES")]
    cols += [("HOLD_QTY", "HOLD_QTY"),
             ("MSA_QTY", "MSA_QTY"), ("MSA_REM", "MSA_REM")]
    if grid == mar.MJ:
        cols += [("PROC_GRT", "PROC_GRT"), ("UNPROC_GRT", "UNPROC_GRT"), ("V01", "V01"), ("GRT_PEND", "GRT_PEND"),
                 ("PEND_ALL", "PEND_ALL")]
    cols += [("SHIP_PCT", "SHIP_PCT"),
             ("MJ_REQ_REM", "REQ_REM" if grid == mar.MJ else "MJ_REQ_REM"),
             *([("FILL_%", "FILL_PCT"), (f"STORES_FILL_<{mar.FILL_MIN}%", "FILL_LOW")] if grid == mar.MJ else []),
             ("STORES_SHORT", "STORES_SHORT" if grid == mar.MJ else "MJ_STORES_SHORT"), ("PARAMETER", "PARAMETER"),
             ("STOCK_LEFT_SHORT", "STOCK_LEFT_SHORT")]
    return pd.DataFrame([{h: (batch_id if k is None else r.get(k)) for h, k in cols} for r in items])


def _store_frame(items: List[Dict[str, Any]], grid: str, growth: float, batch_id: str,
                 first: str) -> pd.DataFrame:
    g = int(round(growth or 100))
    cols = [("BATCH_ID", None), (first, first)]
    if first == "WERKS":
        cols += [("ST_NAME", "ST_NAME"), ("ST_STATUS", "ST_STATUS"), ("RDC", "RDC")]
    if grid != mar.MJ:
        cols.append((grid, "GRID_VAL"))
    cols += [("DISP_Q", "DISP_Q"), ("MBQ@100%", "MBQ_ORIG"), (f"MBQ@{g}%", "MBQ"),
             ("OP_STK", "OP_STK"), ("REQ@100%", "REQ_ORIG"), ("REQ_OP", "REQ_OP"),
             ("SHIP_RL", "SHIP_RL"), ("SHIP_TBC", "SHIP_TBC"), ("SHIP_TBL", "SHIP_TBL"),
             ("SHIP_QTY", "SHIP_QTY")]
    if grid == mar.MJ and first == "WERKS":
        cols.append(("OVER_100%", "OVER_100"))
    cols += [("HOLD_QTY", "HOLD_QTY"), ("CL_STK", "CL_STK"),
             ("FILL_%", "FILL_PCT"), (f"FILL_<{mar.FILL_MIN}%", "FILL_LOW"),
             ("MJ_REQ_REM", "MJ_REQ_REM"), ("OPTS_LISTED", "OPTS_LISTED"),
             ("OPTS_SHIPPED", "OPTS_SHIPPED"), ("STATUS", "STORE_STATUS")]
    return pd.DataFrame([{h: (batch_id if k is None else r.get(k)) for h, k in cols} for r in items])


@router.get("/export")
def export(batch_id: str, level: str = Query("national", pattern="^(national|stores|store-view)$"),
           grid: str = "MJ", maj_cat: Optional[str] = None, grid_val: Optional[str] = None,
           werks: Optional[str] = None, div: Optional[str] = None, sub_div: Optional[str] = None,
           parameter: Optional[str] = None, include_zero: bool = False,
           current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    with get_data_engine().connect() as conn:
        build = _batch_or_404(conn, batch_id)
        growth = float(build.get("GROWTH_PCT") or 100)
        if level == "national":
            data = _national(conn, batch_id, grid, div, sub_div, maj_cat, parameter,
                             include_zero, False, False, scope, with_live=True)
            if grid == mar.MJ and build.get("STATUS") == "DONE":
                try:
                    over = _over_by_store(conn, batch_id, build)
                except RuntimeError:
                    over = {}
                for i in data["items"]:
                    o = _over_of_majcat(over.get(i.get("MAJ_CAT"), {}))
                    i["OVER_100"], i["OVER_STORES"] = o["OVER_100"], o["OVER_STORES"]
            df = _national_frame(data["items"], grid, growth, batch_id)
            name = f"msa_vs_alloc_{batch_id}_{grid}_national"
        elif level == "stores":
            if not maj_cat:
                raise HTTPException(status_code=400, detail="maj_cat is required")
            _scope_check(scope, maj_cat)
            rows = mar.mj_split_stores(conn, batch_id, grid, mar.store_rows_for_majcat(conn, batch_id, grid, maj_cat),
                                       maj_cat=maj_cat)
            if grid_val is not None and grid != mar.MJ:
                rows = [r for r in rows if r.get("GRID_VAL") == grid_val]
            rows = _by_store(scope, rows, None)
            items = _decorate_store(mar.enrich_stores(conn, rows, batch_id))
            if grid == mar.MJ:
                try:
                    over = _over_by_store(conn, batch_id, build).get(maj_cat, {})
                except RuntimeError:
                    over = {}
                for r in items:
                    r["OVER_100"] = over.get(r["WERKS"], {}).get("OVER_100", 0)
            df = _store_frame(items, grid, growth, batch_id, "WERKS")
            name = f"msa_vs_alloc_{batch_id}_{grid}_{maj_cat}_stores"
        else:
            if not werks:
                raise HTTPException(status_code=400, detail="werks is required")
            _scope_check(scope, werks=werks)
            rows = mar.mj_split_stores(conn, batch_id, grid, mar.store_rows_for_werks(conn, batch_id, grid, werks),
                                       werks=werks)
            df = _store_frame(_decorate_store(_by_majcat(scope, rows)), grid, growth, batch_id, "MAJ_CAT")
            name = f"msa_vs_alloc_{batch_id}_{grid}_{werks}"
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, sheet_name=level.replace("-", "_")[:31], index=False)
    buf.seek(0)
    fname = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name) + ".xlsx"
    logger.info(f"[msa-alloc] export {fname}: {len(df)} rows")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )



# ---------------------------------------------------------------------------
# Excess stock at stores and the GRT (return to RDC) list — msa_alloc_excess
# (user 2026-11-26). Two reports: by MAJ_CAT (mj) and by the Primary + capped
# grids (grid); X days (display + X days of sale) and the return basis come
# with every call, the rows are read once per batch × grid.
# ---------------------------------------------------------------------------
from app.services import msa_alloc_excess as exc  # noqa: E402
from app.core.ist_time import now_ist  # noqa: E402

_exc_cache: Dict[tuple, Dict[str, Any]] = {}


def _excess_args(report: str, x_days: float, basis: str) -> None:
    if report not in exc.REPORTS:
        raise HTTPException(status_code=400, detail=f"report must be one of {exc.REPORTS}")
    if basis not in exc.BASES:
        raise HTTPException(status_code=400, detail=f"basis must be one of {exc.BASES}")
    if not (0 <= float(x_days) <= 365):
        raise HTTPException(status_code=400, detail="x_days must be 0-365")


def _excess_summary(conn, batch_id: str, report: str, x_days: float, basis: str, active_only: bool) -> Dict[str, Any]:
    build = _batch_or_404(conn, batch_id)
    key = (batch_id, str(build.get("FINISHED_AT")), report, float(x_days), basis, active_only)
    hit = _exc_cache.get(key)
    if hit is None:
        try:
            hit = exc.summary(conn, batch_id, report, x_days, basis, active_only)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
        if len(_exc_cache) > 40:
            _exc_cache.clear()
        _exc_cache[key] = hit
    return hit


@router.get("/excess", response_model=APIResponse)
def excess(batch_id: str, report: str = "mj", x_days: float = exc.X_DAYS, basis: str = "x", active_only: bool = True,
           current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Excess stock at stores per MAJ_CAT (report=mj) or per MAJ_CAT × grid value
    of the Primary and capped grids (report=grid): stores over the cap (MJ 100 %)
    and over display + X days, the excess, the return (GRT) qty on the basis, the
    short stores of the same MAJ_CAT (value) and what the returns could cover in
    the same RDC. First call of a batch reads the rows (~5–15 s a grid)."""
    _excess_args(report, x_days, basis)
    with get_data_engine().connect() as conn:
        s = _excess_summary(conn, batch_id, report, x_days, basis, active_only)
    items = _by_majcat(scope, s["items"])
    totals = {k: sum(i[k] for i in items) for k in exc.SUM_KEYS}
    return APIResponse(data={**{k: v for k, v in s.items() if k != "items"}, "items": items, "totals": totals})


@router.get("/excess/stores", response_model=APIResponse)
def excess_stores(batch_id: str, report: str = "mj", x_days: float = exc.X_DAYS, basis: str = "x", active_only: bool = True,
                  maj_cat: Optional[str] = None, grid: Optional[str] = None, grid_val: Optional[str] = None,
                  werks: Optional[str] = None, only: Optional[str] = None,
                  current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Store rows of one MAJ_CAT (× grid value) or one store: limits, excess,
    return qty and need left. only = ret | exc | exc_x | short."""
    _excess_args(report, x_days, basis)
    if not maj_cat and not werks:
        raise HTTPException(status_code=400, detail="maj_cat or werks is required")
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        try:
            rows = exc.store_rows(conn, batch_id, report, x_days, basis, maj_cat=maj_cat, grid=grid,
                                  grid_val=grid_val, werks=werks, only=only, active_only=active_only)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data={"items": [_clean(r) for r in _by_store(scope, rows)]})


# ---------------------------------------------------------------------------
# Options with MSA left after the run and how many pass the run's TBL size check
# (user 2026-11-26: "4/15") — msa_alloc_optrem, read once per batch.
# ---------------------------------------------------------------------------
from app.services import msa_alloc_optrem as optrem  # noqa: E402


@router.get("/opt-rem", response_model=APIResponse)
def opt_rem(batch_id: str, current_user: User = Depends(get_current_user), scope: Scope = Depends(get_data_scope)):
    """Per MAJ_CAT: options with MSA left (OPTS), those passing the run's TBL size
    check on the sizes left (OPTS_OK), the stock left in each and their stores by
    OPT_STATUS. First call of a batch reads the run (~15–40 s)."""
    with get_data_engine().connect() as conn:
        _batch_or_404(conn, batch_id)
        try:
            s = optrem.by_majcat(conn, batch_id)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data={"items": _by_majcat(scope, s["items"]), "check": s["check"]})


@router.get("/opt-rem/options", response_model=APIResponse)
def opt_rem_options(batch_id: str, maj_cat: str, current_user: User = Depends(get_current_user),
                    scope: Scope = Depends(get_data_scope)):
    """The options with MSA left of one MAJ_CAT: sizes left, the size check, stores
    by OPT_STATUS, the stores the stock left could cover."""
    _scope_check(scope, maj_cat)
    with get_data_engine().connect() as conn:
        try:
            s = optrem.options(conn, batch_id, maj_cat)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    return APIResponse(data={"items": [_clean(r) for r in s["items"]], "check": s["check"]})


_split_cache: Dict[tuple, Dict[str, Any]] = {}


@router.get("/excess/split", response_model=APIResponse)
def excess_split(batch_id: str, maj_cat: str, werks: Optional[str] = None, x_days: float = exc.X_DAYS,
                 basis: str = "x", current_user: User = Depends(get_current_user),
                 scope: Scope = Depends(get_data_scope)):
    """One MAJ_CAT (at one store) grid by grid: MJ, then every Primary and capped
    grid (checked by the run or not) with its excess, GRT qty and need left, and
    its values (exc.grid_split). The hover of the excess figures."""
    _excess_args("mj", x_days, basis)
    _scope_check(scope, maj_cat, werks)
    with get_data_engine().connect() as conn:
        build = _batch_or_404(conn, batch_id)
        key = (batch_id, str(build.get("FINISHED_AT")), maj_cat, werks, float(x_days), basis)
        hit = _split_cache.get(key)
        if hit is None:
            try:
                hit = exc.grid_split(conn, batch_id, maj_cat, x_days, basis, werks)
            except (RuntimeError, ValueError) as e:
                raise HTTPException(status_code=404, detail=str(e))
            if len(_split_cache) > 400:
                _split_cache.clear()
            _split_cache[key] = hit
    return APIResponse(data=hit)


def _grt_frames(rows: List[Dict[str, Any]], report: str, x_days: float, basis: str, batch_id: str,
                grids: List[Dict[str, Any]], active_only: bool = True) -> Dict[str, pd.DataFrame]:
    """The GRT workbook: what each store packs, store totals, where it goes (short
    stores of the same RDC), the short stores, and the rule."""
    xd = int(x_days) if float(x_days).is_integer() else x_days
    gcols = [] if report == "mj" else [("GRID", "GRID"), ("VALUE", "GRID_VAL"), ("GRID TYPE", "KIND"), ("CAP %", "CAP_PCT")]
    ret = sorted((r for r in rows if (r.get("RET") or 0) > 0),
                 key=lambda r: (str(r.get("RDC") or ""), str(r.get("WERKS")), str(r.get("MAJ_CAT")),
                                str(r.get("GRID")), str(r.get("GRID_VAL"))))
    lim_h = "PLAN 100%" if report == "mj" else "LIMIT (CAP)"
    cols = ([("RDC", "RDC"), ("STORE", "WERKS"), ("STORE NAME", "ST_NAME"), ("STORE STATUS", "ST_STATUS"), ("MAJ_CAT", "MAJ_CAT")] + gcols +
            [("STORE STOCK", "OP_STK"), ("IN TRANSIT (THIS RUN)", "SHIP_QTY"), ("STOCK AFTER RUN", "CL_STK"),
             ("DISPLAY", "DISP_Q"), ("PLAN 100%", "MBQ_ORIG")] + ([] if report == "mj" else [(lim_h, "LIM")]) +
            [("SALE / DAY", "SAL_D"), (f"DISPLAY + {xd} DAYS", "LIM_X"), (f"EXCESS OVER {lim_h}", "EXC"),
             (f"EXCESS OVER DISPLAY + {xd} DAYS", "EXC_X"), ("GRT QTY (PACK + SEND TO RDC)", "RET"),
             ("NO PLAN AT STORE", "NO_PLAN")])
    rnd = {"LIM", "SAL_D", "LIM_X"}
    for r in ret:
        r["NO_PLAN"] = "Y" if float(r.get("MBQ_ORIG") or 0) <= 0 else ""
    grt = pd.DataFrame([{h: (round(float(r.get(k) or 0), 1) if k in rnd else r.get(k)) for h, k in cols} for r in ret],
                       columns=[h for h, _ in cols])
    # store totals — per grid on the grid report (the same piece sits in every grid)
    tot_keys = ["RDC", "WERKS"] + ([] if report == "mj" else ["GRID"])
    agg: Dict[tuple, Dict[str, Any]] = {}
    for r in ret:
        k = tuple(r.get(x) for x in tot_keys)
        t = agg.setdefault(k, {"RDC": r.get("RDC"), "STORE": r.get("WERKS"), "STORE NAME": r.get("ST_NAME"),
                               **({} if report == "mj" else {"GRID": r.get("GRID")}), "LINES": 0, "GRT QTY": 0.0})
        t["LINES"] += 1
        t["GRT QTY"] += float(r.get("RET") or 0)
    stores = pd.DataFrame(sorted(agg.values(), key=lambda t: (str(t["RDC"]), -t["GRT QTY"])))
    # where it goes: per RDC × MAJ_CAT (× grid value), returns against the need left there
    key = ["RDC", "MAJ_CAT"] + ([] if report == "mj" else ["GRID", "GRID_VAL"])
    w: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        k = tuple(r.get(x) for x in key)
        t = w.setdefault(k, {"RDC": r.get("RDC"), "MAJ_CAT": r.get("MAJ_CAT"),
                             **({} if report == "mj" else {"GRID": r.get("GRID"), "VALUE": r.get("GRID_VAL")}),
                             "STORES GIVING": 0, "GRT QTY": 0.0, "STORES SHORT": 0, "NEED LEFT": 0.0})
        if (r.get("RET") or 0) > 0:
            t["STORES GIVING"] += 1
            t["GRT QTY"] += float(r["RET"])
        if (r.get("REQ_REM") or 0) > 0:
            t["STORES SHORT"] += 1
            t["NEED LEFT"] += float(r["REQ_REM"])
    for t in w.values():
        t["CAN GO TO SHORT STORES"] = min(t["GRT QTY"], t["NEED LEFT"])
    goes = pd.DataFrame(sorted((t for t in w.values() if t["GRT QTY"] > 0),
                               key=lambda t: (str(t["RDC"]), -t["CAN GO TO SHORT STORES"], -t["GRT QTY"])))
    scols = ([("RDC", "RDC"), ("STORE", "WERKS"), ("STORE NAME", "ST_NAME"), ("MAJ_CAT", "MAJ_CAT")] + gcols[:2] +
             [("STOCK AFTER RUN", "CL_STK"), ("PLAN 100%", "MBQ_ORIG"), ("NEED LEFT", "REQ_REM")])
    shorts = pd.DataFrame([{h: r.get(k) for h, k in scols} for r in sorted(
        (r for r in rows if (r.get("REQ_REM") or 0) > 0),
        key=lambda r: (str(r.get("RDC") or ""), str(r.get("MAJ_CAT")), -(r.get("REQ_REM") or 0)))],
        columns=[h for h, _ in scols])
    caps = "; ".join(f"{g['grid']} {str(g['kind']).lower()} {g['cap_pct']:.0f}%" for g in grids)
    over = f"display + {xd} days" if basis == "x" else lim_h.lower()
    rule = pd.DataFrame([
        ["Batch", batch_id], ["Generated (IST)", now_ist().strftime("%d-%b-%Y %H:%M")],
        ["Report", "By MAJ_CAT" if report == "mj" else ("By grid (Primary grids + grids with a cap on"
                                                         + (", where the run checked the grid for the MAJ_CAT)" if active_only else ", active or not)"))],
        ["Grids skipped", "A grid with no plan for the MAJ_CAT (no MBQ at any store) is not counted, nor the (BLANK) value (articles without the attribute)"],
        ["Grids and limits", caps],
        ["Segments", f"{', '.join(exc.SEGS)} only (store-use NT and MKT items left out)"],
        ["No plan at store", "Stock of a MAJ_CAT (value) with no plan at the store (plan 0): all of it is excess"],
        ["Stock after run", "Store stock at the run + what this run sends (in transit)"],
        [lim_h, "Plan at 100% x the grid's cap (MAJ_CAT: 100%)"],
        ["Sale / day", "(Plan 100% - display) / allocation days (ALC_D): the plan's own sale rate"],
        [f"Display + {xd} days", f"Display + sale / day x {xd}"],
        ["GRT qty", f"Excess over {over}, whole pieces, at most the stock at the store now (in-transit stock not counted)"],
        ["Where it goes", "Short stores of the same MAJ_CAT (value) at the same RDC: need left after this run"],
        ["Note", "Grid report: one piece sits in every grid, so add up GRT qty within one grid only"],
    ], columns=["ITEM", "RULE"])
    return {"GRT LIST": grt, "STORE TOTALS": stores, "WHERE IT GOES": goes, "SHORT STORES": shorts, "RULE": rule}


@router.get("/excess/export")
def excess_export(batch_id: str, report: str = "mj", x_days: float = exc.X_DAYS, basis: str = "x", active_only: bool = True,
                  current_user: User = Depends(EXPORT), scope: Scope = Depends(get_data_scope)):
    """The GRT workbook for the store team (see _grt_frames)."""
    _excess_args(report, x_days, basis)
    with get_data_engine().connect() as conn:
        try:
            p = exc.prepare(conn, batch_id, report)
            rows = exc.store_rows(conn, batch_id, report, x_days, basis, active_only=active_only)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(status_code=404, detail=str(e))
    frames = _grt_frames(_by_store(scope, rows), report, x_days, basis, batch_id, p["grids"], active_only)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for sheet, df in frames.items():
            df.to_excel(xw, sheet_name=sheet[:31], index=False)
    buf.seek(0)
    xd = int(x_days) if float(x_days).is_integer() else x_days
    name = f"grt_excess_{batch_id}_{'majcat' if report == 'mj' else 'grid'}_{'disp' + str(xd) + 'd' if basis == 'x' else 'cap'}"
    fname = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name) + ".xlsx"
    logger.info(f"[msa-alloc] GRT export {fname}: {len(frames['GRT LIST'])} lines")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )
