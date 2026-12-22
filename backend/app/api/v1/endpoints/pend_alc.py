"""
pend_alc.py
Endpoints for managing ARS_PEND_ALC — the ARS-sourced pending allocation table.

Routes:
    GET  /pend-alc/summary          — totals + breakdown by MODE and SOURCE
    GET  /pend-alc/sessions         — sessions with open pending qty
    GET  /pend-alc/detail           — row-level data (paginated)
    GET  /pend-alc/do-history       — recent DO deduction events
    POST /pend-alc/do-update        — record DO qty from SAP (with optional DO_NUMBER)
    GET  /pend-alc/bdc-preview      — preview open rows to be included in next BDC
    POST /pend-alc/bdc-generate     — stamp BDC_QTY on open rows + return Excel
    POST /pend-alc/manual-upload    — insert manually allocated rows (SOURCE=MANUAL)
    GET  /pend-alc/reco             — full reco view with aging
    GET  /pend-alc/reco-summary     — aggregated tiles (by mode, SRC RDC, type, source, MAJ_CAT, aging)

MSA adjustment is automatic — fires after every PEND_ALC INSERT (manual upload
or approve_parked). NOT after DO updates (STK_QTY in MSA is daily snapshot;
patching FNL_Q after DO would over-state the pool).
"""
from __future__ import annotations

import datetime
import io
import json
from typing import Dict, List, Literal, Optional, Union

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, field_validator, model_validator
from sqlalchemy import text
from loguru import logger

from app.database.session import get_data_engine
from app.utils.step_timer import StepTimer
from app.security.dependencies import (RequireAccess, get_current_user, get_data_scope,
                                       has_access, require_access)
from app.models.rbac import User
from app.services.pend_alc_service import (
    AdhocCloseInputError,
    adhoc_close_xlsx,
    apply_adhoc_close,
    fill_adhoc_sessions,
    apply_pend_alc_delta,
    apply_do_deductions,
    backfill_bdc_operations,
    backfill_approve_qty,
    delete_schedule,
    ensure_bdc_history_table,
    ensure_pend_alc_table,
    ensure_schedule_audit_table,
    ensure_schedule_table,
    get_stores_for_date,
    insert_bdc_history,
    list_operations,
    list_schedule_audit,
    list_schedules,
    schedule_sources,
    log_operation,
    normalise_adhoc_close_rows,
    preview_revert,
    close_orphan_open_bdc_history,
    recover_bdc_history_from_active_ops,
    recover_orphan_bdc_stamps,
    revert_operation,
    stamp_bdc_qty,
    update_bdc_history_with_do,
    upsert_schedules,
    write_manual_pend_alc,
    src_rdc_sql,
    BDC_HISTORY_TABLE,
    OPERATIONS_TABLE,
    PEND_ALC_TABLE,
    SCHEDULE_AUDIT_TABLE,
    SCHEDULE_TABLE,
)

router = APIRouter(prefix="/pend-alc", tags=["Pending Allocation"])

# RDC vs SRC_RDC (2026-10-14). On ARS_PEND_ALC and ARS_BDC_HISTORY, RDC is
# the store's own warehouse and SRC_RDC the dispatch warehouse (BDC VENDOR,
# DO match key, MSA pool). Everything that matches pending to BDC history,
# groups a BDC file or filters "by warehouse" for dispatch uses these.
_P_SRC = src_rdc_sql("P")          # aliased P
_H_SRC = src_rdc_sql("H")          # aliased H
_T_SRC = src_rdc_sql()             # unaliased ARS_PEND_ALC


def _engine():
    return get_data_engine()


# Page ids — actions declared in app/security/access_pages/pend_alc.py
PG_MANUAL = "PAGE_PEND_MANUAL_ENTRY"
PG_ADHOC = "PAGE_PEND_ADHOC_CLOSE"
PG_DO = "PAGE_PEND_DO_ENTRY"
PG_RECO = "PAGE_PEND_RECO"
PG_HOLD = "PAGE_PEND_BDC_HOLD"       # BDC Hold (the three dispatch-control tables)
PG_BDC = "PAGE_PEND_BDC_GENERATE"     # Generate BDC (its RUN keeps Reconciliation's old code)
PG_OPEN_BDC = "PAGE_PEND_OPEN_BDC"
PG_SCHED = "PAGE_PEND_BDC_SCHEDULE"
PG_OPS = "PAGE_PEND_OPERATIONS"
# The async-job ZIP is the file Generate BDC just built — only Generate BDC (RUN)
# starts such a job, so whoever may run it may fetch it.
BDC_ZIP = RequireAccess(PG_BDC, "RUN")

# Data scope (Settings › Row-Level Security): every read below limits ARS_PEND_ALC /
# ARS_BDC_HISTORY rows to the user's stores (ST_CD) and MAJ_CATs. Both tables carry
# the two columns, so the " AND … IN (…)" fragment goes straight into the WHERE.
# Writes / engine runs (Generate BDC, DO, manual, close, revert) stay company-wide.


def _sc(scope, alias: str = "") -> str:
    """scope.sql() for ARS_PEND_ALC / ARS_BDC_HISTORY, optionally table-aliased."""
    a = f"{alias}." if alias else ""
    return scope.sql(store_col=f"{a}ST_CD", product_col=f"{a}MAJ_CAT")

_SCHED_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat")


def _require_schedule_actions(conn, rows, current_user: User) -> None:
    """403 unless the user holds what this save does on BDC Schedule, per store:
    CREATE for a store with no schedule row yet, EDIT for changed days / name,
    STATUS for a changed Active flag (diffed against the stored row, the same
    way upsert_schedules audits it). The page sends the stored name back
    unchanged (it shows the store master's name), so a name is not changed
    from the page; a blank stored name is never an edit."""
    if all(has_access(current_user, PG_SCHED, a) for a in ("CREATE", "EDIT", "STATUS")):
        return
    ensure_schedule_table(conn)
    cur = {str(r[0]).strip(): r for r in conn.execute(text(
        f"SELECT ST_CD, ST_NAME, MON, TUE, WED, THU, FRI, SAT, IS_ACTIVE FROM {SCHEDULE_TABLE}"
    )).fetchall()}
    for r in rows:
        st = (r.st_cd or "").strip()
        if not st:
            continue
        old = cur.get(st)
        if old is None:
            require_access(current_user, PG_SCHED, "CREATE", f"Adding a schedule for store {st}")
            continue
        days_now = [1 if bool(v) else 0 for v in old[2:8]]
        days_new = [1 if getattr(r, d) else 0 for d in _SCHED_DAYS]
        name_now = str(old[1] or "").strip()
        if days_now != days_new or (name_now and (r.st_name or "").strip() != name_now):
            require_access(current_user, PG_SCHED, "EDIT", f"Changing the schedule of store {st}")
        if (0 if r.is_active is False else 1) != (1 if old[8] else 0):
            require_access(current_user, PG_SCHED, "STATUS", f"Activating / deactivating store {st}")


# Operations whose preview/revert needs a permission beyond a login.
# APPROVE_1SZ (a 1SZ ALC session approved into the ledger) is reverted with the
# same authority that approved it — ACT_1SZ_APPROVE, as on
# POST /sz1/sessions/{id}/approve|revert; APPROVE_BBA (a BIN2BIN ALC session)
# likewise with ACT_BBA_APPROVE. Other op types: login only (unchanged).
def _page_code(page_id: str, action: str) -> str:
    from app.security.access_registry import code_for
    return code_for(page_id, action)


_OP_REVERT_PERMISSION = {"APPROVE_1SZ": "ACT_1SZ_APPROVE", "APPROVE_BBA": "ACT_BBA_APPROVE",
                         # FA & CONS (2026-11-30): the right that approves them — Allocation › Approve session
                         # (also for MANUAL_FACONS since the FA & CONS Pending Alloc page was removed the same day)
                         "APPROVE_FACONS": _page_code("PAGE_FA_ALLOCATION", "APPROVE"),
                         "MANUAL_FACONS": _page_code("PAGE_FA_ALLOCATION", "APPROVE")}
# (module, where else it can be reverted) for the 403 message; None = only here
_OP_REVERT_WHERE = {"APPROVE_1SZ": ("1SZ ALC", "1SZ ALC → Sessions"),
                    "APPROVE_BBA": ("BIN2BIN ALC", "BIN2BIN ALC → 4 · Approve & Release"),
                    "APPROVE_FACONS": ("FA & CONS", None),
                    "MANUAL_FACONS": ("FA & CONS manual-add", None)}


def _require_op_revert_permission(op_id: int, current_user: User) -> None:
    """403 if the operation's OP_TYPE needs a permission the user lacks.

    Same rule as security.dependencies.RequirePermissions (SUPER_ADMIN passes),
    applied imperatively because the required permission depends on the row.
    A missing operation is left to the downstream call (it returns 404/400).
    """
    if "SUPER_ADMIN" in set(getattr(current_user, "role_codes", None) or []):
        return
    with _engine().connect() as conn:
        row = conn.execute(
            text(f"SELECT OP_TYPE FROM dbo.{OPERATIONS_TABLE} WHERE OP_ID = :id"),
            {"id": op_id},
        ).fetchone()
    if not row:
        return
    op_type = str(row[0] or "").strip().upper()
    perm = _OP_REVERT_PERMISSION.get(op_type)
    if not perm:
        return
    if perm not in (getattr(current_user, "permissions", None) or set()):
        module, where = _OP_REVERT_WHERE.get(op_type, (op_type, "its module"))
        raise HTTPException(
            403,
            f"Operation #{op_id} is a {module} approval ({op_type}); reverting it "
            f"requires the {perm} permission (same as approving it). "
            f"Ask an administrator to grant it" + (f", or revert from {where}." if where else "."),
        )


def _norm_alloc_type_field(v):
    """Pydantic normalizer for row-level alloc_type: None/'' → None,
    'fresh'/' GRT '/'cons' → 'FRESH'/'GRT'/'CONS', anything else → ValueError (422).
    FA / CONS since central pending step 3 (2026-11-30): FA & CONS lines are in the ledger."""
    from app.services.pend_types import ALL_TYPES, TYPES_TEXT
    if v is None:
        return None
    s = str(v).strip().upper()
    if s == "":
        return None
    if s in ALL_TYPES:
        return s
    raise ValueError(f"alloc_type must be {TYPES_TEXT}")


def _alloc_type_pred(alloc_type: Optional[str], params: dict,
                     col: str = "P.ALLOC_TYPE") -> Optional[str]:
    """WHERE fragment for the optional alloc_type view filter.
    FRESH / GRT / FA / CONS match typed rows exactly; LEGACY matches NULL/'' rows.
    Returns None when no filter is requested; raises 400 on junk."""
    from app.services.pend_types import ALL_TYPES
    if not alloc_type:
        return None
    at = alloc_type.strip().upper()
    if at == "LEGACY":
        return f"ISNULL({col},'') = ''"
    if at in ALL_TYPES:
        params["f_at"] = at
        return f"ISNULL({col},'') = :f_at"
    raise HTTPException(400, "alloc_type filter must be FRESH, GRT, FA, CONS or LEGACY")


# The open-BDC lock and the three dispatch-control tables (which open pending a
# BDC may take) live with Generate BDC in app.services.bdc_generate_service; the
# old names stay here for every reader on this page (preview, gap, reco, tiles).
from app.services import bdc_generate_service as BDCG  # noqa: E402
from app.services import bdc_close_service as BDCLOSE  # noqa: E402
_NO_OPEN_BDC_PREDICATE = BDCG.NO_OPEN_BDC_PREDICATE
_MATCH_ARTICLE_HOLD = BDCG.MATCH_ARTICLE_HOLD
_MATCH_DIV_DELETE = BDCG.MATCH_DIV_DELETE
_MATCH_STORE_MAJCAT = BDCG.MATCH_STORE_MAJCAT
_DISPATCH_CONTROL = BDCG.DISPATCH_CONTROL
_existing_dispatch_controls = BDCG.existing_dispatch_controls


# ---------------------------------------------------------------------------
# GET /pend-alc/summary
# ---------------------------------------------------------------------------
@router.get("/summary")
def pend_alc_summary(
    alloc_type: Optional[str] = Query(
        None, description="FRESH | GRT | LEGACY (NULL/'' rows)"),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Totals + breakdown by ALLOC_MODE, SOURCE and ALLOC_TYPE (within the user's data scope)."""
    # Computed before the try so a bad filter surfaces as 400, not 500.
    params: dict = {}
    at_pred = _alloc_type_pred(alloc_type, params, col="ALLOC_TYPE")
    at_and  = (f" AND {at_pred}" if at_pred else "") + _sc(scope)
    at_where = f" WHERE 1=1{at_and}" if at_and else ""
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            row = conn.execute(text(f"""
                SELECT COUNT(*)                                         AS total_rows,
                       SUM(ALLOC_QTY)                                   AS total_alloc,
                       SUM(BDC_QTY)                                     AS total_bdc,
                       SUM(DO_QTY)                                      AS total_do,
                       SUM(PEND_QTY)                                    AS total_pend,
                       SUM(CASE WHEN IS_CLOSED=1 THEN 1 ELSE 0 END)     AS closed_rows,
                       SUM(CASE WHEN IS_CLOSED=0 THEN 1 ELSE 0 END)     AS open_rows,
                       -- DO received against BDC-sent qty, capped per row at
                       -- BDC_QTY (DO on lines never sent in BDC doesn't count)
                       SUM(CASE WHEN BDC_QTY > 0 THEN
                                CASE WHEN ISNULL(DO_QTY,0) < BDC_QTY
                                     THEN ISNULL(DO_QTY,0) ELSE BDC_QTY END
                                ELSE 0 END)                             AS do_on_bdc
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                {at_where}
            """), params).fetchone()

            by_mode = conn.execute(text(f"""
                SELECT ISNULL(ALLOC_MODE,'AUTO')     AS mode,
                       SUM(ALLOC_QTY) AS alloc_qty,
                       SUM(BDC_QTY)  AS bdc_qty,
                       SUM(DO_QTY)   AS do_qty,
                       SUM(PEND_QTY) AS pend_qty,
                       COUNT(*)      AS rows
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE IS_CLOSED = 0{at_and}
                GROUP BY ISNULL(ALLOC_MODE,'AUTO')
                ORDER BY SUM(PEND_QTY) DESC
            """), params).fetchall()

            by_source = conn.execute(text(f"""
                SELECT ISNULL(SOURCE,'AUTO')          AS source,
                       SUM(ALLOC_QTY) AS alloc_qty,
                       SUM(BDC_QTY)   AS bdc_qty,
                       SUM(DO_QTY)    AS do_qty,
                       SUM(PEND_QTY)  AS pend_qty,
                       COUNT(*)       AS rows
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE IS_CLOSED = 0{at_and}
                GROUP BY ISNULL(SOURCE,'AUTO')
                ORDER BY SUM(PEND_QTY) DESC
            """), params).fetchall()

            by_majcat = conn.execute(text(f"""
                SELECT MAJ_CAT,
                       SUM(ALLOC_QTY) AS alloc_qty,
                       SUM(BDC_QTY)   AS bdc_qty,
                       SUM(DO_QTY)    AS do_qty,
                       SUM(PEND_QTY)  AS pend_qty,
                       COUNT(*)       AS rows
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE IS_CLOSED = 0{at_and}
                GROUP BY MAJ_CAT
                ORDER BY SUM(PEND_QTY) DESC
            """), params).fetchall()

            by_alloc_type = conn.execute(text(f"""
                SELECT CASE WHEN ISNULL(ALLOC_TYPE,'') = '' THEN 'LEGACY'
                            ELSE ALLOC_TYPE END AS alloc_type,
                       SUM(ALLOC_QTY) AS alloc_qty,
                       SUM(BDC_QTY)   AS bdc_qty,
                       SUM(DO_QTY)    AS do_qty,
                       SUM(PEND_QTY)  AS pend_qty,
                       COUNT(*)       AS rows
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE IS_CLOSED = 0{at_and}
                GROUP BY CASE WHEN ISNULL(ALLOC_TYPE,'') = '' THEN 'LEGACY'
                              ELSE ALLOC_TYPE END
                ORDER BY SUM(PEND_QTY) DESC
            """), params).fetchall()

        return {
            "success": True,
            "data": {
                "totals": {
                    "total_rows":  int(row[0] or 0),
                    "total_alloc": float(row[1] or 0),
                    "total_bdc":   float(row[2] or 0),
                    "total_do":    float(row[3] or 0),
                    "total_pend":  float(row[4] or 0),
                    "closed_rows": int(row[5] or 0),
                    "open_rows":   int(row[6] or 0),
                    # None when nothing was sent in BDC (the UI hides the line)
                    "pct_bdc_covered": (
                        round(100 * float(row[7] or 0) / float(row[2]), 1)
                        if float(row[2] or 0) > 0 else None
                    ),
                },
                "by_mode": [
                    {"mode": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0), "rows": int(r[5] or 0)}
                    for r in by_mode
                ],
                "by_source": [
                    {"source": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0), "rows": int(r[5] or 0)}
                    for r in by_source
                ],
                "by_majcat": [
                    {"maj_cat": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0), "rows": int(r[5] or 0)}
                    for r in by_majcat
                ],
                "by_alloc_type": [
                    {"alloc_type": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0), "rows": int(r[5] or 0)}
                    for r in by_alloc_type
                ],
            },
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/sessions
# ---------------------------------------------------------------------------
@router.get("/sessions")
def pend_alc_sessions(current_user: User = Depends(get_current_user),
                      scope=Depends(get_data_scope)):
    """Sessions that still have open pending quantities, with mode breakdown.

    Adds `bdc_in_flight_qty` per session — qty currently in flight to SAP
    (open BDC, no DO yet) attributed by (RDC, ST_CD, ARTICLE) intersection
    with that session's PEND_ALC rows. When the same key sits in multiple
    sessions, the open BDC is split evenly across them; not a perfect
    accounting but the only deterministic answer without a FK from
    BDC_HISTORY → PEND_ALC, and stable for reconciliation.

    A session row is included in the fair-split for a key ONLY if its
    PEND_ALC row for that key has BDC_QTY > 0 (i.e., it actually
    participated in a BDC stamping). A freshly-approved session whose
    rows have never been stamped (BDC_QTY = 0 on every row for the
    matching key) should never appear in BDC IN FLIGHT — it is not in
    flight to SAP yet. This prevents bleed-through from older overlapping
    sessions onto a brand-new session that has nothing to do with that
    historical BDC."""
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            ensure_bdc_history_table(conn)
            rows = conn.execute(text(f"""
                ;WITH open_keys AS (
                    SELECT DISTINCT {_H_SRC} AS RDC, ISNULL(H.ST_CD,'') AS ST_CD, H.ARTICLE_NUMBER
                    FROM {BDC_HISTORY_TABLE} H WITH (NOLOCK)
                    WHERE H.STATUS = 'OPEN'
                ),
                base AS (
                    -- bdc_qty = in an OPEN BDC (sent, no DO yet), as the summary tables
                    -- (2026-12-01): a stamp left by a cancelled / DO'd line no longer counts
                    SELECT P.SESSION_ID,
                           ISNULL(P.SOURCE,'AUTO')            AS source,
                           MIN(P.APPROVED_AT)                 AS approved_at,
                           SUM(P.ALLOC_QTY)                   AS alloc_qty,
                           SUM(CASE WHEN ok.RDC IS NOT NULL THEN P.BDC_QTY ELSE 0 END) AS bdc_qty,
                           SUM(P.DO_QTY)                      AS do_qty,
                           SUM(P.PEND_QTY)                    AS pend_qty,
                           COUNT(*)                           AS article_count
                    FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                    LEFT JOIN open_keys ok
                      ON ok.RDC = {_P_SRC} AND ok.ST_CD = ISNULL(P.ST_CD,'')
                     AND ok.ARTICLE_NUMBER = P.ARTICLE_NUMBER
                    WHERE P.IS_CLOSED = 0{_sc(scope, "P")}
                    GROUP BY P.SESSION_ID, ISNULL(P.SOURCE,'AUTO')
                ),
                -- Only sessions whose PEND_ALC row for the key has been
                -- stamped (BDC_QTY > 0) participate in the in-flight
                -- attribution. A brand-new session that hasn't been part
                -- of any /bdc-generate run yet must not absorb open-BDC
                -- residual that belongs to an older overlapping session.
                stamped_keys AS (
                    SELECT P.SESSION_ID,
                           {_P_SRC} AS RDC, ISNULL(P.ST_CD,'') AS ST_CD, P.ARTICLE_NUMBER
                    FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                    WHERE P.IS_CLOSED = 0
                      AND ISNULL(P.BDC_QTY, 0) > 0{_sc(scope, "P")}
                    GROUP BY P.SESSION_ID, {_P_SRC}, ISNULL(P.ST_CD,''),
                             P.ARTICLE_NUMBER
                ),
                key_session_count AS (
                    -- How many *stamped* open sessions share each
                    -- (RDC, ST_CD, ARTICLE). Used to fairly split open
                    -- BDC across overlapping participating sessions.
                    SELECT RDC, ST_CD, ARTICLE_NUMBER,
                           COUNT(DISTINCT SESSION_ID) AS n
                    FROM stamped_keys
                    GROUP BY RDC, ST_CD, ARTICLE_NUMBER
                ),
                session_keys AS (
                    SELECT DISTINCT SESSION_ID, RDC, ST_CD, ARTICLE_NUMBER
                    FROM stamped_keys
                ),
                inflight AS (
                    SELECT sk.SESSION_ID,
                           SUM((H.BDC_QTY - H.DO_RECEIVED) * 1.0 / k.n) AS qty
                    FROM {BDC_HISTORY_TABLE} H WITH (NOLOCK)
                    JOIN session_keys sk
                      ON sk.RDC = {_H_SRC}
                     AND sk.ST_CD = ISNULL(H.ST_CD,'')
                     AND sk.ARTICLE_NUMBER = H.ARTICLE_NUMBER
                    JOIN key_session_count k
                      ON k.RDC = sk.RDC AND k.ST_CD = sk.ST_CD
                     AND k.ARTICLE_NUMBER = sk.ARTICLE_NUMBER
                    WHERE H.STATUS = 'OPEN' AND (H.BDC_QTY - H.DO_RECEIVED) > 0
                    GROUP BY sk.SESSION_ID
                )
                SELECT b.SESSION_ID, b.approved_at, b.source,
                       b.alloc_qty, b.bdc_qty, b.do_qty, b.pend_qty,
                       b.article_count,
                       ISNULL(i.qty, 0) AS bdc_in_flight_qty
                FROM base b
                LEFT JOIN inflight i ON i.SESSION_ID = b.SESSION_ID
                ORDER BY b.approved_at DESC
            """)).fetchall()
        return {
            "success": True,
            "data": [
                {
                    "session_id":        r[0],
                    "approved_at":       r[1].isoformat() if r[1] else None,
                    "source":            r[2],
                    "alloc_qty":         float(r[3] or 0),
                    "bdc_qty":           float(r[4] or 0),
                    "do_qty":            float(r[5] or 0),
                    "pend_qty":          float(r[6] or 0),
                    "article_count":     int(r[7] or 0),
                    "bdc_in_flight_qty": float(r[8] or 0),
                }
                for r in rows
            ],
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/detail
# ---------------------------------------------------------------------------
_DETAIL_SORTABLE = {
    "id":             "P.ID",
    "session_id":     "P.SESSION_ID",
    "rdc":            "P.RDC",
    "src_rdc":        _P_SRC,
    "st_cd":          "P.ST_CD",
    "article_number": "P.ARTICLE_NUMBER",
    "maj_cat":        "P.MAJ_CAT",
    "gen_art_number": "P.GEN_ART_NUMBER",
    "clr":            "P.CLR",
    "alloc_mode":     "P.ALLOC_MODE",
    "source":         "P.SOURCE",
    "alloc_qty":      "P.ALLOC_QTY",
    "bdc_qty":        "P.BDC_QTY",
    "do_qty":         "P.DO_QTY",
    "pend_qty":       "P.PEND_QTY",
    "approved_at":    "P.APPROVED_AT",
    "last_bdc_at":    "P.LAST_BDC_AT",
    "is_closed":      "P.IS_CLOSED",
    "alloc_type":     "P.ALLOC_TYPE",
    "bdc_alloc_no":   "B.ALLOCATION_NUMBER",
    "bdc_status":     "B.STATUS",
}


@router.get("/detail")
def pend_alc_detail(
    session_id:   Optional[str]  = Query(None),
    maj_cat:      Optional[str]  = Query(None),
    alloc_mode:   Optional[str]  = Query(None),
    source:       Optional[str]  = Query(None),
    alloc_type:   Optional[str]  = Query(
        None, description="FRESH | GRT | LEGACY (NULL/'' rows)"),
    closed:       Optional[bool] = Query(None),
    # Pagination
    page:         int            = Query(1,   ge=1),
    page_size:    int            = Query(100, ge=1, le=10000),
    # Sort
    sort_by:      Optional[str]  = Query(None),
    sort_dir:     str            = Query("desc", pattern="^(asc|desc)$"),
    # Per-column multi-value filters. `rdc` / `src_rdc` are the keys the
    # DataGrid column filters send (it posts each column under its own key);
    # f_rdc / f_src_rdc are the older names — both are accepted.
    f_rdc:        Optional[str] = Query(None),
    f_src_rdc:    Optional[str] = Query(None),
    rdc:          Optional[str] = Query(None, description="store RDC, CSV"),
    src_rdc:      Optional[str] = Query(None, description="dispatch RDC, CSV"),
    f_st_cd:      Optional[str] = Query(None),
    f_maj_cat:    Optional[str] = Query(None),
    f_alloc_mode: Optional[str] = Query(None),
    f_source:     Optional[str] = Query(None),
    f_bdc_status: Optional[str] = Query(None),
    q_article:    Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Row-level ARS_PEND_ALC data, paged + sortable + filterable, joined
    with the latest BDC history row per (SRC_RDC, ST_CD, ARTICLE).
    Limited to the user's data scope."""
    try:
        filters: List[str] = ["1=1"]
        params: dict = {}
        if session_id:
            filters.append("P.SESSION_ID = :sid"); params["sid"] = session_id
        if maj_cat:
            filters.append("P.MAJ_CAT = :mc");     params["mc"]  = maj_cat
        if alloc_mode:
            filters.append("P.ALLOC_MODE = :am");  params["am"]  = alloc_mode
        if source:
            filters.append("P.SOURCE = :src");     params["src"] = source
        if closed is not None:
            filters.append("P.IS_CLOSED = :cl");   params["cl"]  = 1 if closed else 0
        at_pred = _alloc_type_pred(alloc_type, params)
        if at_pred:
            filters.append(at_pred)

        def _multi(col, csv, prefix):
            vals = _parse_csv_filter(csv)
            if not vals: return
            phs = ",".join(f":{prefix}{i}" for i in range(len(vals)))
            filters.append(f"{col} IN ({phs})")
            for i, v in enumerate(vals):
                params[f"{prefix}{i}"] = v
        _multi("P.RDC",                 f_rdc or rdc,         "frdc")
        _multi(_P_SRC,                  f_src_rdc or src_rdc, "fsrcr")
        _multi("ISNULL(P.ST_CD,'')",    f_st_cd,      "fst")
        _multi("P.MAJ_CAT",             f_maj_cat,    "fmc")
        _multi("P.ALLOC_MODE",          f_alloc_mode, "fam")
        _multi("P.SOURCE",              f_source,     "fsrc")

        if q_article:
            filters.append("P.ARTICLE_NUMBER LIKE :qart")
            params["qart"] = f"%{q_article}%"

        bdc_status_vals = _parse_csv_filter(f_bdc_status)
        if bdc_status_vals:
            real_statuses = [v for v in bdc_status_vals if v != "NEVER_SENT"]
            include_never = "NEVER_SENT" in bdc_status_vals
            cond_parts = []
            if real_statuses:
                phs = ",".join(f":fbst{i}" for i in range(len(real_statuses)))
                cond_parts.append(f"B.STATUS IN ({phs})")
                for i, v in enumerate(real_statuses):
                    params[f"fbst{i}"] = v
            if include_never:
                cond_parts.append("B.STATUS IS NULL")
            filters.append("(" + " OR ".join(cond_parts) + ")")

        where = "WHERE " + " AND ".join(filters) + _sc(scope, "P")

        sort_col = _DETAIL_SORTABLE.get(sort_by or "", "P.APPROVED_AT")
        sort_sql = f"ORDER BY {sort_col} {'ASC' if sort_dir == 'asc' else 'DESC'}, P.ID"

        bdc_join = f"""
        OUTER APPLY (
            SELECT TOP 1 H.ALLOCATION_NUMBER, H.STATUS, H.DO_RECEIVED, H.BDC_DATE
            FROM {BDC_HISTORY_TABLE} H
            WHERE {_H_SRC} = {_P_SRC}
              AND ISNULL(H.ST_CD,'') = ISNULL(P.ST_CD,'')
              AND H.ARTICLE_NUMBER = P.ARTICLE_NUMBER
            ORDER BY H.BDC_DATE DESC, H.ID DESC
        ) B
        """

        offset = (page - 1) * page_size
        params["offset"] = offset
        params["psize"]  = page_size

        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            ensure_bdc_history_table(conn)

            total_rows = conn.execute(text(f"""
                SELECT COUNT(*)
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                {bdc_join}
                {where}
            """), params).scalar() or 0

            rows = conn.execute(text(f"""
                SELECT
                    P.ID, P.SESSION_ID, P.RDC, P.ST_CD, P.ARTICLE_NUMBER, P.MAJ_CAT,
                    P.GEN_ART_NUMBER, P.CLR, P.ALLOC_MODE, P.SOURCE,
                    P.ALLOC_QTY, P.BDC_QTY, P.DO_QTY, P.PEND_QTY,
                    P.APPROVED_AT, P.LAST_BDC_AT, P.DO_NUMBER, P.DO_UPLOADED_AT,
                    P.LAST_DO_AT, P.IS_CLOSED, P.REMARKS,
                    B.ALLOCATION_NUMBER, B.STATUS, B.DO_RECEIVED, B.BDC_DATE,
                    P.ALLOC_TYPE, {_P_SRC} AS SRC_RDC
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                {bdc_join}
                {where}
                {sort_sql}
                OFFSET :offset ROWS FETCH NEXT :psize ROWS ONLY
            """), params).fetchall()

        total_pages = max(1, (int(total_rows) + page_size - 1) // page_size)

        return {
            "success":     True,
            "count":       len(rows),
            "total_rows":  int(total_rows),
            "page":        page,
            "page_size":   page_size,
            "total_pages": total_pages,
            "data": [
                {
                    "id":             int(r[0]),
                    "session_id":     r[1],
                    "rdc":            r[2],
                    "st_cd":          r[3],
                    "article_number": r[4],
                    "maj_cat":        r[5],
                    "gen_art_number": r[6],
                    "clr":            r[7],
                    "alloc_mode":     r[8],
                    "source":         r[9],
                    "alloc_qty":      float(r[10] or 0),
                    "bdc_qty":        float(r[11] or 0),
                    "do_qty":         float(r[12] or 0),
                    "pend_qty":       float(r[13] or 0),
                    "approved_at":    r[14].isoformat() if r[14] else None,
                    "last_bdc_at":    r[15].isoformat() if r[15] else None,
                    "do_number":      r[16],
                    "do_uploaded_at": r[17].isoformat() if r[17] else None,
                    "last_do_at":     r[18].isoformat() if r[18] else None,
                    "is_closed":      bool(r[19]),
                    "remarks":        r[20],
                    "bdc_alloc_no":   r[21],
                    "bdc_status":     r[22] or ("NEVER_SENT" if not r[15] else None),
                    "do_received":    float(r[23] or 0) if r[23] is not None else None,
                    "bdc_date":       r[24].isoformat() if r[24] else None,
                    "alloc_type":     r[25] or None,
                    "src_rdc":        r[26],
                }
                for r in rows
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/do-history
# ---------------------------------------------------------------------------
@router.get("/do-history")
def pend_alc_do_history(
    limit: int = Query(100, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Recent DO deduction events (within the user's data scope)."""
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            rows = conn.execute(text(f"""
                SELECT TOP (:lim)
                    SESSION_ID, RDC, ARTICLE_NUMBER, MAJ_CAT, ALLOC_MODE, SOURCE,
                    ALLOC_QTY, BDC_QTY, DO_QTY, PEND_QTY,
                    IS_CLOSED, DO_NUMBER, DO_UPLOADED_AT, LAST_DO_AT,
                    {_T_SRC} AS SRC_RDC, ST_CD
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE LAST_DO_AT IS NOT NULL{_sc(scope)}
                ORDER BY LAST_DO_AT DESC
            """), {"lim": limit}).fetchall()
        return {
            "success": True,
            "data": [
                {
                    "session_id":     r[0],
                    "rdc":            r[1],
                    "article_number": r[2],
                    "maj_cat":        r[3],
                    "alloc_mode":     r[4],
                    "source":         r[5],
                    "alloc_qty":      float(r[6] or 0),
                    "bdc_qty":        float(r[7] or 0),
                    "do_qty":         float(r[8] or 0),
                    "pend_qty":       float(r[9] or 0),
                    "is_closed":      bool(r[10]),
                    "do_number":      r[11],
                    "do_uploaded_at": r[12].isoformat() if r[12] else None,
                    "last_do_at":     r[13].isoformat() if r[13] else None,
                    "src_rdc":        r[14],
                    "st_cd":          r[15],
                }
                for r in rows
            ],
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# POST /pend-alc/do-update
# ---------------------------------------------------------------------------
class DoUpdateRow(BaseModel):
    # The SAP DO's warehouse = the DISPATCH warehouse, matched against each
    # pending row's SRC_RDC. Sent as `src_rdc`; `rdc` is the older name.
    rdc:               Optional[str] = None
    src_rdc:           Optional[str] = None
    article_number:    str
    do_qty:            float
    # Optional — when provided, apply_do_deductions resolves the BDC's
    # ST_CD and pins the deduction to that destination store. When blank,
    # falls through to FIFO on (RDC, ST_CD, ART) or (RDC, ART). UI labels
    # this field "Allocation No. (OPTIONAL)".
    allocation_number: Optional[str] = None
    st_cd:             Optional[str] = None
    do_number:         Optional[str] = None
    # Optional typed scoping (Package 3) — when FRESH/GRT, the FIFO only
    # drains PEND rows whose folded ALLOC_TYPE matches (legacy NULL/'' pend
    # folds to FRESH). Blank = today's type-agnostic behaviour.
    alloc_type:        Optional[str] = None

    @field_validator("alloc_type", mode="before")
    @classmethod
    def _v_alloc_type(cls, v):
        return _norm_alloc_type_field(v)

    @model_validator(mode="after")
    def _v_dispatch_rdc(self):
        wh = (self.src_rdc or self.rdc or "").strip()
        if not wh:
            raise ValueError("src_rdc (dispatch warehouse) is required")
        self.src_rdc = self.rdc = wh
        return self


class DoUpdateRequest(BaseModel):
    rows: List[DoUpdateRow]
    # Multi-chunk upload coordination — mirror of manual-upload's pattern.
    # The frontend generates ONE session_id for the whole upload and sends
    # it with every chunk so all chunks roll up to a SINGLE operations_log
    # entry (revert covers the whole upload, not just chunk 1).
    # All three fields are optional; legacy single-shot clients still work.
    session_id:     Optional[str] = None
    is_first_chunk: bool          = True
    is_last_chunk:  bool          = True
    # FS-12 — DO session-wise deduction. NOTE: `session_id` above is the
    # upload/ops-log key; `target_session_id` is a PEND_ALC allocation
    # SESSION_ID and deliberately named differently. Required (400) when
    # deduction_method != FIFO — see _validate_deduction_method().
    deduction_method:  Literal["FIFO", "SESSION_FIRST", "SESSION_ONLY"] = "FIFO"
    target_session_id: Optional[str] = None


def _validate_deduction_method(body: "DoUpdateRequest") -> None:
    """FS-12: non-FIFO methods must name the PEND_ALC session to target."""
    if body.deduction_method != "FIFO" and not (body.target_session_id or "").strip():
        raise HTTPException(
            400,
            f"target_session_id is required when "
            f"deduction_method={body.deduction_method}",
        )


DO_PREVIEW_LINES = 200


@router.post("/do-preview")
def pend_alc_do_preview(
    body: DoUpdateRequest,
    current_user: User = Depends(RequireAccess(PG_DO, "CREATE")),
):
    """What this DO would do — nothing is saved (2026-12-14, DEV hand-off C.2 / C.3).

    Runs the real deduction (apply_do_deductions) and the BDC history update on ONE transaction and rolls it
    back, so the figures are exactly the upload's: DO qty with no pending line to deduct from (overflow lines),
    pending rows closed, open BDC lines confirmed / closed short / cancelled (DO qty 0). The page asks before
    Submit when there is overflow or many cancellations. The preview holds the same row locks as the upload
    while it runs (the upload's time), then lets go."""
    import time as _t
    from app.services.pend_alc_service import ensure_bdc_history_table, ensure_pend_alc_table
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    _validate_deduction_method(body)
    rows = [
        {"rdc": r.src_rdc, "article_number": r.article_number,
         "do_qty": r.do_qty, "do_number": r.do_number,
         "st_cd": r.st_cd, "allocation_number": r.allocation_number,
         "alloc_type": r.alloc_type}
        for r in body.rows
    ]
    t0 = _t.perf_counter()
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)             # their own commit, before anything changes
            ensure_bdc_history_table(conn)
            try:
                do = apply_do_deductions(conn, rows, deduction_method=body.deduction_method,
                                         target_session_id=body.target_session_id, commit=False)
                hist = update_bdc_history_with_do(conn, rows, do.get("pend_updates") or [], commit=False)
            finally:
                conn.rollback()                     # a preview: nothing stays
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] do-preview failed: {e}")
        raise HTTPException(500, str(e))
    ups = do.get("pend_updates") or []
    hups = hist.get("history_updates") or []
    by_status: Dict[str, int] = {}
    for h in hups:
        k = (h.get("new_status") or "OPEN").upper()
        by_status[k] = by_status.get(k, 0) + 1
    ovf = sorted(do.get("overflow_rows") or [], key=lambda o: -float(o.get("overflow_qty") or 0))
    return {
        "success":            True,
        "lines":              len(rows),
        "do_qty":             sum(float(r.get("do_qty") or 0) for r in rows),
        "applied_qty":        sum(float(u.get("qty_added") or 0) for u in ups),
        "pend_rows_touched":  int(do.get("touched") or 0),
        "pend_rows_closed":   sum(1 for u in ups if u.get("was_just_closed")),
        "overflow_lines":     len(ovf),
        "overflow_qty":       float(do.get("overflow_total_qty") or 0),
        "overflow":           ovf[:DO_PREVIEW_LINES],
        "bdc_confirmed":      by_status.get("CONFIRMED", 0),
        "bdc_closed_short":   by_status.get("CLOSED_PARTIAL", 0),
        "bdc_lines_by_status": by_status,       # CONFIRMED / CLOSED_PARTIAL / CANCELLED (no DO qty)
        "bdc_cancelled":      by_status.get("CANCELLED", 0),
        "seconds":            round(_t.perf_counter() - t0, 2),
    }


@router.post("/do-update")
def pend_alc_do_update(
    body: DoUpdateRequest,
    current_user: User = Depends(RequireAccess(PG_DO, "CREATE")),
):
    """Record DO quantities issued by SAP. Reduces PEND_QTY; closes rows
    fully covered.

    Does NOT touch MSA tables. STK_QTY in ARS_MSA_TOTAL is a daily snapshot
    refreshed by the next full MSA run; touching FNL_Q here would over-state
    the available pool because shipped stock has physically left the WH but
    STK_QTY hasn't been re-read yet. The next full MSA reconciles.

    If st_cd is provided, deduction is scoped to that destination store —
    critical when the same RDC ships the same article to multiple stores.
    If omitted, falls back to legacy behavior (deduct from any matching row).

    Multi-chunk uploads: the frontend slices large uploads into chunks and
    sends each chunk with the same session_id. Chunk 1 (is_first_chunk=True)
    creates the operations_log row; chunks 2..N append their pend_updates /
    history_updates into the same row's payload so revert can undo every
    chunk's effect from a single click."""
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    _validate_deduction_method(body)
    try:
        import uuid as _uuid
        from app.services.pend_alc_service import log_operation_upsert
        # session_id doubles as the OP_KEY for chunked uploads. Legacy
        # single-shot callers get a fresh UUID — same behavior as before.
        session_id = body.session_id or _uuid.uuid4().hex[:12]
        rows = [
            {"rdc": r.src_rdc, "article_number": r.article_number,
             "do_qty": r.do_qty, "do_number": r.do_number,
             "st_cd": r.st_cd,
             "allocation_number": r.allocation_number,
             "alloc_type": r.alloc_type}
            for r in body.rows
        ]
        with _engine().connect() as conn:
            do_result   = apply_do_deductions(
                conn, rows,
                deduction_method=body.deduction_method,
                target_session_id=body.target_session_id,
            )
            hist_result = update_bdc_history_with_do(conn, rows, do_result["pend_updates"])
            cancel_count = sum(
                1 for h in (hist_result.get("history_updates") or [])
                if (h.get("new_status") or "").upper() == "CANCELLED"
            )

            total_qty = sum(float(r.get("do_qty") or 0) for r in rows)
            overflow_rows = do_result.get("overflow_rows") or []
            overflow_total = float(do_result.get("overflow_total_qty") or 0)
            # Chunk 1 INSERTs the audit row; chunks 2..N MERGE pend_updates /
            # history_updates into the existing row so the entire upload
            # remains revertable as one unit.
            log_operation_upsert(
                conn,
                op_type="DO",
                op_key=session_id,
                payload={
                    "session_id":          session_id,
                    # FS-12 audit: how this upload's deduction was targeted.
                    "deduction_method":    body.deduction_method,
                    "target_session_id":   body.target_session_id,
                    "pend_updates":        do_result["pend_updates"],
                    "history_updates":     hist_result["history_updates"],
                    # D-2 fix: persist DO over-ship in the audit payload so
                    # ops can review what didn't land.
                    "overflow_rows":       overflow_rows,
                },
                summary=(
                    f"DO upload {session_id}: {len(rows)} input lines, "
                    f"{int(total_qty)} units, "
                    f"{do_result['touched']} pend_alc rows updated"
                    + (f", {cancel_count} BDC cancelled (DO_QTY=0)"
                       if cancel_count else "")
                    + (f", overflow={int(overflow_total)} units"
                       if overflow_total > 0 else "")
                ),
                rows_affected=do_result["touched"],
                qty_total=total_qty,
                created_by=getattr(current_user, "username", None),
                is_first=body.is_first_chunk,
                merge_payload_lists=["pend_updates", "history_updates",
                                     "overflow_rows"],
            )
        logger.info(
            f"[pend_alc] do-update by {getattr(current_user,'username','?')}: "
            f"{len(rows)} input → {do_result['touched']} pend_alc rows updated, "
            f"{hist_result['touched']} bdc_history rows updated, "
            f"{cancel_count} cancelled, "
            f"{hist_result.get('auto_closed') or 0} bdc_history auto-closed, "
            f"overflow_rows={len(overflow_rows)} ({overflow_total} units), "
            f"session_id={session_id}, "
            f"chunk(first={body.is_first_chunk}, last={body.is_last_chunk})"
        )
        return {
            "success":              True,
            "updated_rows":         do_result["touched"],
            "bdc_history_updated":  hist_result["touched"],
            "bdc_cancelled":        cancel_count,
            "session_id":           session_id,
            # Keep do_batch_id for backwards compatibility with any caller
            # that reads it (frontend currently ignores the value).
            "do_batch_id":          session_id,
            "overflow_rows":        overflow_rows,
            "overflow_total_qty":   overflow_total,
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/bdc-preview
# ---------------------------------------------------------------------------
@router.get("/bdc-preview")
def pend_alc_bdc_preview(
    rdc:     Optional[str] = Query(None),
    maj_cat: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Preview open PEND rows that would be included in the next BDC file
    (the user's data scope only — Generate BDC itself stays company-wide).
    Groups by SRC_RDC (the file's VENDOR) × ST_CD × ARTICLE × MAJ_CAT and
    returns PEND_QTY (what will be sent to SAP). `rdc` filters the dispatch
    warehouse."""
    try:
        filters, params = ["IS_CLOSED = 0", "PEND_QTY > 0",
                           _NO_OPEN_BDC_PREDICATE], {}
        if rdc:
            filters.append(f"{_T_SRC} = :rdc"); params["rdc"] = rdc
        if maj_cat:
            filters.append("MAJ_CAT = :mc"); params["mc"] = maj_cat
        where = "WHERE " + " AND ".join(filters) + _sc(scope)

        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            # Preview must mirror Generate BDC — apply the same dispatch-control
            # exclusions so held lines don't appear as "will be sent".
            _dispatch_and = "".join(
                f" AND NOT {m}" for _, _, m in _existing_dispatch_controls(conn)
            )
            rows = conn.execute(text(f"""
                SELECT {_T_SRC}                   AS SRC_RDC,
                       ISNULL(ST_CD,'')           AS ST_CD,
                       ARTICLE_NUMBER, MAJ_CAT,
                       ISNULL(GEN_ART_NUMBER,'') AS GEN_ART_NUMBER,
                       ISNULL(CLR,'')             AS CLR,
                       SUM(ALLOC_QTY)             AS alloc_qty,
                       SUM(BDC_QTY)               AS bdc_qty_prev,
                       SUM(DO_QTY)                AS do_qty,
                       SUM(PEND_QTY)              AS pend_qty,
                       MAX(LAST_BDC_AT)           AS last_bdc_at,
                       COUNT(DISTINCT SESSION_ID) AS session_count,
                       MAX(RDC)                   AS STORE_RDC
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                {where}{_dispatch_and}
                GROUP BY {_T_SRC}, ISNULL(ST_CD,''), ARTICLE_NUMBER, MAJ_CAT,
                         ISNULL(GEN_ART_NUMBER,''), ISNULL(CLR,'')
                ORDER BY 1, ST_CD, MAJ_CAT, ARTICLE_NUMBER
            """), params).fetchall()

        return {
            "success": True,
            "count": len(rows),
            "total_pend_qty": sum(float(r[9] or 0) for r in rows),
            "data": [
                {
                    "src_rdc":        r[0],
                    "rdc":            r[12],
                    "st_cd":          r[1],
                    "article_number": r[2],
                    "maj_cat":        r[3],
                    "gen_art_number": r[4],
                    "clr":            r[5],
                    "alloc_qty":      float(r[6] or 0),
                    "bdc_qty_prev":   float(r[7] or 0),
                    "do_qty":         float(r[8] or 0),
                    "pend_qty":       float(r[9] or 0),
                    "last_bdc_at":    r[10].isoformat() if r[10] else None,
                    "session_count":  int(r[11] or 0),
                }
                for r in rows
            ],
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/dispatch-gap — pending lines HELD from BDC by dispatch controls
# ---------------------------------------------------------------------------
def _dispatch_gap_query(conn, rdc: Optional[str], scope_sql: str = ""):
    """Open pending lines that Generate BDC will SKIP due to a control table.

    Tags each held (SRC_RDC, ST_CD, GEN_ART, CLR, MAJ_CAT) group with which
    rule(s) matched. Returns (detail, summary, total_held_qty). Held stock
    stays pending — this is the visibility for it. `rdc` filters the
    dispatch warehouse; `scope_sql` = the user's data scope (_sc()).
    """
    controls = _existing_dispatch_controls(conn)
    if not controls:
        return [], [], 0.0
    params: dict = {}
    base = ["IS_CLOSED = 0", "PEND_QTY > 0", _NO_OPEN_BDC_PREDICATE]
    if rdc:
        base.append(f"{_T_SRC} = :rdc"); params["rdc"] = rdc
    where = "WHERE " + " AND ".join(base) + scope_sql
    rules = [rule for _, rule, _ in controls]
    # Row-level flags in the CTE (no grouping → correlated EXISTS is legal),
    # then aggregate the flags with MAX per held group.
    cte_flags = ",\n                   ".join(
        f"CASE WHEN {m} THEN 1 ELSE 0 END AS f_{rule}" for _, rule, m in controls)
    out_flags = ",\n               ".join(f"MAX(f_{rule}) AS f_{rule}" for rule in rules)
    any_flag  = " OR ".join(f"f_{rule} = 1" for rule in rules)
    sql = f"""
        WITH tagged AS (
            SELECT {_T_SRC}                  AS SRC_RDC,
                   RDC                       AS STORE_RDC,
                   ISNULL(ST_CD,'')          AS ST_CD,
                   ISNULL(GEN_ART_NUMBER,'') AS GEN_ART_NUMBER,
                   ISNULL(CLR,'')            AS CLR,
                   MAJ_CAT, PEND_QTY,
                   {cte_flags}
            FROM {PEND_ALC_TABLE} WITH (NOLOCK)
            {where}
        )
        SELECT SRC_RDC, ST_CD, GEN_ART_NUMBER, CLR, MAJ_CAT,
               (SELECT TOP 1 DIV FROM ARS_MSA_GEN_ART g WITH (NOLOCK)
                  WHERE g.MAJ_CAT = tagged.MAJ_CAT) AS DIV,
               SUM(PEND_QTY) AS PEND_QTY,
               {out_flags},
               MAX(STORE_RDC) AS STORE_RDC
        FROM tagged
        WHERE {any_flag}
        GROUP BY SRC_RDC, ST_CD, GEN_ART_NUMBER, CLR, MAJ_CAT
        ORDER BY SRC_RDC, ST_CD, MAJ_CAT
    """
    rows = conn.execute(text(sql), params).fetchall()
    detail = []
    summ = {r: {"rule": r, "rows": 0, "pend_qty": 0.0} for r in rules}
    total = 0.0
    for row in rows:
        pq = float(row[6] or 0)
        flags = {rules[i]: int(row[7 + i] or 0) for i in range(len(rules))}
        blocked = [r for r in rules if flags[r]]
        detail.append({
            "src_rdc": row[0], "rdc": row[7 + len(rules)],
            "st_cd": row[1], "gen_art_number": row[2],
            "clr": row[3], "maj_cat": row[4], "div": row[5],
            "pend_qty": pq, "blocked_by": blocked,
        })
        total += pq
        for r in blocked:
            summ[r]["rows"] += 1
            summ[r]["pend_qty"] += pq
    return detail, list(summ.values()), total


@router.get("/dispatch-gap")
def pend_alc_dispatch_gap(
    rdc: Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Reconciliation Gap report — pending stock withheld from BDC by the
    three dispatch-control tables (article-hold / division-delete / store×
    maj_cat), with a per-rule summary. Within the user's data scope."""
    try:
        with _engine().connect() as conn:
            detail, summary, total = _dispatch_gap_query(conn, rdc, _sc(scope))
        return {"success": True, "count": len(detail),
                "total_held_qty": total, "summary": summary, "detail": detail}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.get("/dispatch-gap/export")
def pend_alc_dispatch_gap_export(
    rdc: Optional[str] = Query(None),
    current_user: User = Depends(RequireAccess(PG_RECO, "EXPORT")),
    scope=Depends(get_data_scope),
):
    """Excel export of the dispatch-control Gap report detail (user's data scope)."""
    try:
        with _engine().connect() as conn:
            detail, _, _ = _dispatch_gap_query(conn, rdc, _sc(scope))
        cols = ["SRC_RDC", "RDC", "STORE", "GEN_ART_NUMBER", "CLR", "MAJ_CAT",
                "DIV", "PEND_QTY", "BLOCKED_BY"]
        df = pd.DataFrame([{
            "SRC_RDC": d["src_rdc"], "RDC": d["rdc"],
            "STORE": d["st_cd"], "GEN_ART_NUMBER": d["gen_art_number"],
            "CLR": d["clr"], "MAJ_CAT": d["maj_cat"], "DIV": d["div"],
            "PEND_QTY": d["pend_qty"], "BLOCKED_BY": ", ".join(d["blocked_by"]),
        } for d in detail], columns=cols)
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as xw:
            df.to_excel(xw, index=False, sheet_name="Dispatch Gap")
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=dispatch_control_gap.xlsx"},
        )
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# Generate BDC (Pending Allocation › Generate BDC) — app.services.bdc_generate_service
# ---------------------------------------------------------------------------
class BdcGenerateBody(BaseModel):
    """What the Generate BDC page sends. `stores` = a list or pasted text."""
    stores:     Optional[Union[List[str], str]] = None
    alloc_type: Optional[str] = None          # FRESH (default) | GRT | FA | CONS
    bdc_date:   Optional[str] = None          # YYYY-MM-DD, any day (Sunday too)
    src_rdc:    Optional[Union[List[str], str]] = None   # dispatch warehouse(s); empty = all
    maj_cat:    Optional[Union[List[str], str]] = None   # MAJ_CAT(s); empty = all
    maj_cat_out: Optional[Union[List[str], str]] = None  # MAJ_CAT(s) left out of this BDC, every store


def _bdc_request(body: Optional[BdcGenerateBody], rdc, maj_cat, target_date,
                 st_cd_list, alloc_type) -> dict:
    """One Generate BDC request from the page's body or the old query params
    (body wins). Stores: the list given > the date's BDC schedule (Mon–Sat) >
    None (= every store with open pending of the type). A date with no
    scheduled stores and no list given is refused (400) — never 'all stores'."""
    b = body or BdcGenerateBody()
    try:
        atype = BDCG.norm_type(b.alloc_type or alloc_type or "FRESH")
        fdate = BDCG.file_date_of(b.bdc_date or target_date)
        stores = BDCG.parse_stores(b.stores if b.stores not in (None, "", []) else st_cd_list)
        srcs = BDCG.as_list(b.src_rdc or rdc)
        mcs = BDCG.as_list(b.maj_cat or maj_cat)
        mcs_out = BDCG.as_list(b.maj_cat_out)
    except BDCG.BdcError as e:
        raise HTTPException(400, str(e))
    fds = fdate.strftime("%Y-%m-%d")
    if not stores:
        if b.bdc_date or target_date:
            with _engine().connect() as _sc_conn:
                stores = get_stores_for_date(_sc_conn, fds)
            if not stores:
                raise HTTPException(
                    400, f"No stores are scheduled for {fdate.strftime('%A')} {fds}. "
                         f"Put the store list to make a BDC for this day.")
        else:
            stores = None
    return {"alloc_type": atype, "file_date": fds, "stores": stores,
            "src_rdc": srcs or None, "maj_cat": {"in": mcs, "out": mcs_out}}


@router.post("/bdc-generate/check")
def pend_alc_bdc_generate_check(
    body: BdcGenerateBody,
    current_user: User = Depends(RequireAccess(PG_BDC, "VIEW")),
):
    """Check a store list before Generate BDC (nothing is written):
    each store against VW_MASTER_STORE (LISTING = 1 → OK, else SKIP + reason) — for FA / CONS
    against the FA & CONS Store Master (ACTIVE 1 → OK) — and,
    for the OK stores, what the next BDC of the type takes (lines / units), what a
    dispatch control holds and what an open BDC already covers — per store and per
    SRC RDC; sep_* = the part of each that is a Separate BDC MAJ_CAT (its own BDC per SRC RDC).
    `busy` = another Generate BDC is running."""
    try:
        atype = BDCG.norm_type(body.alloc_type or "FRESH")
        stores = BDCG.parse_stores(body.stores)
        srcs = BDCG.as_list(body.src_rdc) or None
        mcs = {"in": BDCG.as_list(body.maj_cat), "out": BDCG.as_list(body.maj_cat_out)}
    except BDCG.BdcError as e:
        raise HTTPException(400, str(e))
    try:
        with _engine().connect() as conn:
            try:
                chk = BDCG.check_stores(conn, stores, atype)
            except BDCG.BdcError as e:
                raise HTTPException(409, str(e))
            ok = [s["st_cd"] for s in chk["ok"]]
            pv = BDCG.preview(conn, atype, ok, srcs, mcs)
            # picker choices: the listed stores on the list, or every store when the list is empty
            values = BDCG.filter_values(conn, atype, ok if stores else None, srcs, mcs)
            # why units are held back, per store (rule + the DIV / MAJ_CAT / article matched)
            held = BDCG.held_by_store(conn, atype, ok, srcs, mcs)
        zero = {k: 0.0 for k in BDCG.PREVIEW_SUMS}     # sep_* = the part in the separate BDC
        per_store: dict = {}
        per_src: dict = {}
        for r in pv["rows"]:
            d = per_store.setdefault(r["st_cd"], {**zero, "src_rdcs": []})
            g = per_src.setdefault(r["src_rdc"], {**zero, "src_rdc": r["src_rdc"], "stores": 0})
            for k in zero:
                d[k] += r[k]
                g[k] += r[k]
            if r["lines"]:
                d["src_rdcs"].append(r["src_rdc"])
                g["stores"] += 1
        rows = [{**s, **per_store.get(s["st_cd"], {**zero, "src_rdcs": []}),
                 "held_why": held.get(s["st_cd"], [])} for s in chk["stores"]]
        return {
            "success": True,
            "alloc_type": atype,
            "stores": rows,
            "totals": {**pv["totals"], "stores": len(rows), "ok": len(chk["ok"]),
                       "skipped": len(chk["skipped"]),
                       "stores_with_lines": sum(1 for r in rows if r["lines"])},
            "by_src": sorted(per_src.values(), key=lambda x: x["src_rdc"]),
            # store × SRC RDC, so the page can sum the files for the ticked stores only
            "pairs": pv["rows"],
            "values": values,
            "busy": BDCG.is_busy(_engine()),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[bdc-generate/check] {e}")
        raise HTTPException(500, str(e))


class BdcStoreLinesBody(BaseModel):
    st_cd:      str
    alloc_type: Optional[str] = None
    src_rdc:    Optional[Union[List[str], str]] = None
    maj_cat:    Optional[Union[List[str], str]] = None
    maj_cat_out: Optional[Union[List[str], str]] = None


@router.post("/bdc-generate/store-lines")
def pend_alc_bdc_generate_store_lines(
    body: BdcStoreLinesBody,
    current_user: User = Depends(RequireAccess(PG_BDC, "VIEW")),
):
    """One store's open pending lines for the BDC type and picks, as Generate BDC
    groups them, each with what the BDC does with it: SEND, HELD (rule + what
    matched) or IN OPEN BDC (its BDC NO). Reads only."""
    try:
        with _engine().connect() as conn:
            rows = BDCG.store_lines(conn, body.alloc_type or "FRESH", body.st_cd,
                                    BDCG.as_list(body.src_rdc) or None,
                                    {"in": BDCG.as_list(body.maj_cat), "out": BDCG.as_list(body.maj_cat_out)})
    except BDCG.BdcError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.exception(f"[bdc-generate/store-lines] {e}")
        raise HTTPException(500, str(e))
    counts: dict = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"success": True, "st_cd": body.st_cd.strip().upper(), "count": len(rows),
            "by_status": counts, "data": rows}


# ---------------------------------------------------------------------------
# BDC Hold (Pending Allocation › BDC Hold) — app.services.bdc_hold_service
# ---------------------------------------------------------------------------
from app.services import bdc_hold_service as HOLD  # noqa: E402


class BdcHoldAddBody(BaseModel):
    kind:     str                                     # STORE_MAJCAT | DIV_DELETE | ARTICLE_HOLD | SEPARATE_BDC
    stores:   Optional[Union[List[str], str]] = None  # codes or ALL (store-keyed tables)
    values:   Optional[Union[List[str], str]] = None  # MAJ_CAT(s) / division(s)
    articles: Optional[Union[List[List[str]], str]] = None   # GEN_ART / CLR pairs or text lines
    valid_from: Optional[str] = None                  # YYYY-MM-DD; blank = from today
    valid_to:   Optional[str] = None                  # YYYY-MM-DD; blank = permanent
    note:     Optional[str] = None


class BdcHoldKeysBody(BaseModel):
    kind: str
    keys: List[List[str]]                             # [[k1, k2], …]
    valid_from: Optional[str] = None                  # edit only
    valid_to:   Optional[str] = None
    note: Optional[str] = None


def _hold_call(fn):
    try:
        return fn()
    except HOLD.HoldError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[bdc-hold] {e}")
        raise HTTPException(500, str(e))


@router.get("/bdc-hold/summary")
def pend_alc_bdc_hold_summary(current_user: User = Depends(RequireAccess(PG_HOLD, "VIEW"))):
    """Rule counts per hold table + the open pending they hold (held now / in an open BDC)."""
    def run():
        with _engine().connect() as conn:
            return {"success": True, "data": HOLD.summary(conn)}
    return _hold_call(run)


@router.get("/bdc-hold/rules")
def pend_alc_bdc_hold_rules(kind: str = Query(...),
                            current_user: User = Depends(RequireAccess(PG_HOLD, "VIEW"))):
    """Every rule of one hold table with the open pending it matches."""
    def run():
        with _engine().connect() as conn:
            rows = HOLD.rules(conn, kind)
        return {"success": True, "count": len(rows), "data": rows}
    return _hold_call(run)


@router.get("/bdc-hold/values")
def pend_alc_bdc_hold_values(kind: str = Query(...),
                             current_user: User = Depends(RequireAccess(PG_HOLD, "VIEW"))):
    """Choices for the add form: every MAJ_CAT / division with the open pending it has now."""
    def run():
        with _engine().connect() as conn:
            rows = HOLD.values(conn, kind)
        return {"success": True, "count": len(rows), "data": rows}
    return _hold_call(run)


@router.get("/bdc-hold/gap")
def pend_alc_bdc_hold_gap(kind: Optional[str] = Query(None), k1: Optional[str] = Query(None),
                          k2: Optional[str] = Query(None),
                          include_open_bdc: bool = Query(True),
                          pending: bool = Query(False, description="kind + k1 + k2: the open pending such a rule "
                                                                   "would cover, rule or not (upload check)"),
                          current_user: User = Depends(RequireAccess(PG_HOLD, "VIEW"))):
    """Gap report: open pending (IS_CLOSED = 0) the ACTIVE hold rules match — all, one
    table or one rule — HELD NOW or already IN OPEN BDC."""
    def run():
        with _engine().connect() as conn:
            rows = HOLD.gap_lines(conn, kind, k1, k2, include_open_bdc, any_pending=pending)
        return {"success": True, "count": len(rows), "data": rows}
    return _hold_call(run)


# ---------------------------------------------------------------------------
# Gap report → Adhoc Close (user 2026-12-16: "in this add adhoc closing option, where can direct
# implement or can download ready template with all information so that can upload into adhoc close").
# The page sends the rows it ticked (or shows) as [src_rdc, st_cd, article, session]; the service reads
# the gap report again and keeps only what is HELD NOW. Both go through the same Adhoc Close.
# ---------------------------------------------------------------------------
class HoldGapRowsBody(BaseModel):
    keys: List[List[str]]              # [[src_rdc, st_cd, article_number, session_id], …]


class HoldGapCloseBody(HoldGapRowsBody):
    reason:  Optional[str] = None      # the remarks asked at the confirmation (needed to close)
    dry_run: bool = True


# the file's columns after the upload's own (the upload ignores them)
_HOLD_FILE_INFO = {"PENDING": "pend_qty", "MAJ_CAT": "maj_cat", "GEN_ART": "gen_art_number", "CLR": "clr",
                   "TYPE": "alloc_type", "HELD_ON": "held_key", "HELD_BY": "rule", "ALL_RULES": "rules",
                   "APPROVED_IST": "approved", "AGE_DAYS": "age_days", "MODE": "mode"}


def _held_left_out(got: Dict) -> str:
    """'3 in an open BDC, 1 not held any more' — the asked rows that get no line."""
    return ", ".join(f"{got[k]:,} {what}" for k, what in (
        ("left_in_bdc", "in an open BDC"), ("left_gone", "not held any more"),
        ("left_no_store", "without store or session")) if got[k])


@router.post("/bdc-hold/gap/adhoc-file")
def pend_alc_bdc_hold_gap_adhoc_file(body: HoldGapRowsBody,
                                     current_user: User = Depends(RequireAccess(PG_HOLD, "EXPORT"))):
    """The held rows given, as a ready Adhoc Close upload (Excel). Sheet AdhocClose = the upload's own
    columns (QTY blank = all pending, REASON = the hold), then what the gap report shows per row;
    sheet How to use. Read only."""
    from app.core.ist_time import now_ist

    def run():
        with _engine().connect() as conn:
            got = HOLD.adhoc_lines(conn, body.keys)
        if not got["lines"]:
            raise HTTPException(400, f"Nothing to close: none of these rows is held now ({_held_left_out(got)})")
        rows = [{**ln, "approved": (ln["approved_at"] or "")[:16].replace("T", " ")} for ln in got["lines"]]
        left = _held_left_out(got)
        how = [
            "1. Check the AdhocClose sheet. Delete the rows you want to keep.",
            "2. QTY blank = all pending of the row closes. To close only a part, type the pieces in QTY.",
            "3. Pending Allocation > Adhoc Close > Bulk upload: pick this file, Check file, then Submit file.",
            "4. You are asked to confirm and to type remarks; they are saved before each row's REASON.",
            "The columns after REASON are for your information; the upload does not read them.",
            "Rows already in an open BDC are not in this file.",
            "The hold stops the BDC, not the allocation: the next allocation can give the same store x MAJ_CAT again.",
            f"Made {now_ist():%d-%b-%Y %H:%M} IST: {got['rows']:,} pending rows, {got['units']:,.0f} pcs, "
            f"{got['stores']:,} stores" + (f"; left out: {left}" if left else "") + ".",
        ]
        data = adhoc_close_xlsx(rows, _HOLD_FILE_INFO,
                                {"How to use": ([{"t": t} for t in how], {"NOTE": "t"})})
        return Response(
            data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition":
                     f'attachment; filename="BDC_HOLD_ADHOC_CLOSE_{now_ist():%Y%m%d_%H%M}.xlsx"'})
    return _hold_call(run)


@router.post("/bdc-hold/gap/adhoc-close")
def pend_alc_bdc_hold_gap_adhoc_close(body: HoldGapCloseBody,
                                      current_user: User = Depends(RequireAccess(PG_ADHOC, "DELETE"))):
    """Adhoc-close the held rows given, straight from the gap report — all the pending of each, through
    the same Adhoc Close as its page (logged as ADHOC_CLOSE, revertable from the Operations Log).
    dry_run=true (the default) = what it would do, nothing written. Closing needs remarks, saved before
    each row's own reason. `held` = the rows per hold and what was left out."""
    remarks = (body.reason or "").strip()
    if not body.dry_run and not remarks:
        raise HTTPException(400, "Type remarks to adhoc close (they are saved on every row)")

    def run():
        with _engine().connect() as conn:
            got = HOLD.adhoc_lines(conn, body.keys)
        held = {k: v for k, v in got.items() if k != "lines"}
        if not got["lines"]:
            if not body.dry_run:
                raise HTTPException(400, f"Nothing closed: none of these rows is held now ({_held_left_out(got)})")
            return {"success": True, "dry_run": True, "op_key": None, "lines_total": 0, "pend_rows_closed": 0,
                    "qty_cancelled": 0, "history_rows_cancelled": 0, "held": held}
        rows = [{"rdc": ln["src_rdc"], "st_cd": ln["st_cd"], "article_number": ln["article_number"],
                 "session_id": ln["session_id"], "qty": None, "reason": _join_reason(remarks, ln["reason"])}
                for ln in got["lines"]]
        try:
            out = _run_adhoc_close(rows, remarks or "BDC Hold", getattr(current_user, "username", None),
                                   bool(body.dry_run), " (BDC Hold gap report)")
        except AdhocCloseInputError as e:
            raise _adhoc_input_400(e.errors)
        out["held"] = held
        return out
    return _hold_call(run)


@router.get("/bdc-hold/history")
def pend_alc_bdc_hold_history(current_user: User = Depends(RequireAccess(PG_HOLD, "VIEW"))):
    """Every add / period change / delete of a hold rule (ARS_BDC_HOLD_AUDIT), newest first."""
    def run():
        with _engine().connect() as conn:
            return {"success": True, "data": HOLD.history(conn)}
    return _hold_call(run)


@router.post("/bdc-hold/rules/add")
def pend_alc_bdc_hold_add(body: BdcHoldAddBody,
                          current_user: User = Depends(RequireAccess(PG_HOLD, "CREATE"))):
    """Add hold rules (one transaction, logged). STORE = ALL = every store."""
    def run():
        with _engine().connect() as conn:
            res = HOLD.add_rules(conn, body.kind, body.stores, body.values, body.articles,
                                 body.valid_from, body.valid_to,
                                 user=getattr(current_user, "username", None), note=body.note)
        return {"success": True, **res}
    return _hold_call(run)


@router.post("/bdc-hold/rules/edit")
def pend_alc_bdc_hold_edit(body: BdcHoldKeysBody,
                           current_user: User = Depends(RequireAccess(PG_HOLD, "EDIT"))):
    """Change the period (and note) of the ticked rules (one transaction, logged)."""
    def run():
        with _engine().connect() as conn:
            res = HOLD.edit_rules(conn, body.kind, body.keys, body.valid_from, body.valid_to,
                                  user=getattr(current_user, "username", None), note=body.note)
        return {"success": True, **res}
    return _hold_call(run)


@router.post("/bdc-hold/rules/delete")
def pend_alc_bdc_hold_delete(body: BdcHoldKeysBody,
                             current_user: User = Depends(RequireAccess(PG_HOLD, "DELETE"))):
    """Delete hold rules (one transaction, logged)."""
    def run():
        with _engine().connect() as conn:
            res = HOLD.delete_rules(conn, body.kind, body.keys,
                                    user=getattr(current_user, "username", None), note=body.note)
        return {"success": True, **res}
    return _hold_call(run)


class BdcHoldUploadRow(BaseModel):
    row:  Optional[int] = None                        # the file's row (header = row 1)
    k1:   Optional[Union[str, int, float]] = None     # STORE (or ALL) / GEN_ART_NUMBER
    k2:   Optional[Union[str, int, float]] = None     # MAJ_CAT / DIV / CLR
    valid_from: Optional[str] = None                  # the row's own dates (blank both = the window's)
    valid_to:   Optional[str] = None
    note: Optional[str] = None


class BdcHoldUploadBody(BaseModel):
    kind: str
    rows: List[BdcHoldUploadRow]
    valid_from: Optional[str] = None                  # period for rows with no dates (blank = permanent)
    valid_to:   Optional[str] = None
    note: Optional[str] = None                        # note for rows with no note
    update_existing: bool = False                     # rules already there take the row's period (needs EDIT)
    file_name: Optional[str] = None


def _upload_rows(body: BdcHoldUploadBody, current_user: User) -> list:
    if body.update_existing:
        require_access(current_user, PG_HOLD, "EDIT", "Giving rules already there the file's period")
    return [r.model_dump() for r in body.rows]


@router.post("/bdc-hold/upload/check")
def pend_alc_bdc_hold_upload_check(body: BdcHoldUploadBody,
                                   current_user: User = Depends(RequireAccess(PG_HOLD, "UPLOAD"))):
    """Dry run of a hold upload: each row ADD / UPDATE PERIOD / ALREADY THERE / NO CHANGE / ERROR
    with why and the open pending it covers now. Writes nothing."""
    def run():
        rows = _upload_rows(body, current_user)
        with _engine().connect() as conn:
            res = HOLD.check_upload(conn, body.kind, rows, body.valid_from, body.valid_to, body.update_existing)
        return {"success": True, **res}
    return _hold_call(run)


@router.post("/bdc-hold/upload/apply")
def pend_alc_bdc_hold_upload_apply(body: BdcHoldUploadBody,
                                   current_user: User = Depends(RequireAccess(PG_HOLD, "UPLOAD"))):
    """Save a hold upload (checked again, one transaction, logged as UPLOAD · <file>): ADD rows
    added, UPDATE PERIOD rows changed; errors / rules already there are skipped."""
    def run():
        rows = _upload_rows(body, current_user)
        with _engine().connect() as conn:
            res = HOLD.apply_upload(conn, body.kind, rows, body.valid_from, body.valid_to, body.update_existing,
                                    user=getattr(current_user, "username", None), note=body.note,
                                    file_name=body.file_name)
        return {"success": True, **res}
    return _hold_call(run)


@router.post("/bdc-generate")
def pend_alc_bdc_generate(
    rdc:         Optional[str]       = Query(None, description="dispatch warehouse (VENDOR)"),
    maj_cat:     Optional[str]       = Query(None),
    target_date: Optional[str]       = Query(None, description="BDC DATE, YYYY-MM-DD (any day)"),
    st_cd_list:  Optional[List[str]] = Query(None, description="the stores; else the date's schedule"),
    alloc_type:  Optional[str]       = Query(None, description="FRESH (default) | GRT | FA | CONS"),
    body: Optional[BdcGenerateBody] = None,
    current_user: User = Depends(RequireAccess(PG_BDC, "RUN")),
):
    """Synchronous Generate BDC (kept for API callers; the page uses
    /bdc-generate-async). Same run as the async one; returns the ZIP."""
    req = _bdc_request(body, rdc, maj_cat, target_date, st_cd_list, alloc_type)
    try:
        res = BDCG.generate(_engine(), username=getattr(current_user, "username", None), **req)
    except BDCG.BdcBusy as e:
        raise HTTPException(409, str(e))
    except BDCG.BdcError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.exception(f"[bdc-generate] {e}")
        raise HTTPException(500, str(e))
    zip_path = res["zip_path"]

    def _stream():
        with open(zip_path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        _stream(), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{res["zip_name"]}"'})


# ---------------------------------------------------------------------------
# Generic background-job registry — used by every long-running endpoint
# (BDC generate, DO upload, operation revert). Each job runs in a daemon
# thread so Cloudflare's 100s edge timeout never kills it; the UI polls
# /pend-alc/async-jobs/{job_id} and shows a completion modal when done.
#
# Job dict shape:
#   id, type ('bdc'|'do'|'revert'), status, progress, created_at,
#   started_at, finished_at, duration, error,
#   result (dict, type-specific),
#   zip_path (BDC only — path to the streamable ZIP)
# ---------------------------------------------------------------------------
import os as _os
import csv as _csv
import io as _io
import zipfile as _zipfile
import tempfile as _tempfile
import threading as _threading
import uuid as _uuid
from datetime import datetime as _dt

_jobs: dict = {}
_jobs_lock = _threading.Lock()

# ---------------------------------------------------------------------------
# FS-13 fix #1 — cross-worker job persistence. `_jobs` is a per-process dict;
# under gunicorn -w N a poll/download request can land on a worker that never
# saw the job and 404 even though the job is running (or has already committed
# its stamps). Every state change is written through to ARS_ASYNC_JOBS so ANY
# worker can answer /async-jobs/{id}; the dict stays as a warm cache.
#
# Deviation from the FS-13 DDL sketch (progress INT): `progress` is stored as
# NVARCHAR(200) because job progress is a human-readable string ("applied
# 125,000 / 213,050 rows") that both frontends render verbatim — an INT would
# lose the message on every cross-worker poll (the common case with 4 workers).
# ---------------------------------------------------------------------------
import json as _json

ASYNC_JOBS_TABLE = "ARS_ASYNC_JOBS"

_ASYNC_JOBS_DDL = f"""
IF OBJECT_ID('dbo.{ASYNC_JOBS_TABLE}','U') IS NULL
CREATE TABLE dbo.{ASYNC_JOBS_TABLE} (
    job_id      NVARCHAR(50)   NOT NULL,
    kind        NVARCHAR(20)   NULL,
    status      NVARCHAR(20)   NULL,
    progress    NVARCHAR(200)  NULL,
    error       NVARCHAR(1000) NULL,
    result_json NVARCHAR(MAX)  NULL,
    zip_path    NVARCHAR(500)  NULL,
    created_at  DATETIME       NOT NULL DEFAULT GETDATE(),
    updated_at  DATETIME       NULL,
    started_by  NVARCHAR(100)  NULL,
    CONSTRAINT PK_ARS_ASYNC_JOBS PRIMARY KEY (job_id)
)
IF COL_LENGTH('dbo.{ASYNC_JOBS_TABLE}', 'started_by') IS NULL
    ALTER TABLE dbo.{ASYNC_JOBS_TABLE} ADD started_by NVARCHAR(100) NULL
"""

_async_jobs_table_ready = False


def _ensure_async_jobs_table(conn) -> None:
    """Idempotent first-use DDL guard — same pattern as ensure_*_table()."""
    global _async_jobs_table_ready
    if _async_jobs_table_ready:
        return
    conn.execute(text(_ASYNC_JOBS_DDL))
    conn.commit()
    _async_jobs_table_ready = True


def _job_db_write(job_id: str) -> None:
    """Write-through of the in-memory job dict to ARS_ASYNC_JOBS (upsert).

    Best-effort: a DB hiccup must never kill the job thread — same-worker
    polls are still served from the dict."""
    with _jobs_lock:
        j = dict(_jobs.get(job_id) or {})
    if not j:
        return
    try:
        result = j.get("result")
        params = {
            "id":       job_id,
            "kind":     (str(j.get("type") or ""))[:20],
            "status":   (str(j.get("status") or ""))[:20],
            "progress": (str(j.get("progress") or ""))[:200],
            "error":    (str(j.get("error"))[:1000] if j.get("error") else None),
            "result":   (_json.dumps(result, default=str)
                         if result is not None else None),
            "zip":      j.get("zip_path"),
            # who started it — idle sign-out never signs a user out while
            # their job runs (session_policy.running_jobs)
            "by":       (str(j.get("started_by"))[:100] if j.get("started_by") else None),
        }
        with _engine().connect() as conn:
            _ensure_async_jobs_table(conn)
            conn.execute(text(f"""
                UPDATE {ASYNC_JOBS_TABLE}
                   SET kind = :kind, status = :status, progress = :progress,
                       error = :error, result_json = :result,
                       zip_path = :zip, updated_at = GETDATE(),
                       started_by = COALESCE(:by, started_by)
                 WHERE job_id = :id;
                IF @@ROWCOUNT = 0
                INSERT INTO {ASYNC_JOBS_TABLE}
                       (job_id, kind, status, progress, error, result_json,
                        zip_path, updated_at, started_by)
                VALUES (:id, :kind, :status, :progress, :error, :result,
                        :zip, GETDATE(), :by)
            """), params)
            conn.commit()
    except Exception as e:
        logger.warning(f"[async-jobs] DB write-through failed for {job_id}: {e}")


def _job_db_read(job_id: str) -> Optional[dict]:
    """Rebuild a poll-shaped job dict from ARS_ASYNC_JOBS.

    Cross-worker / post-restart path: returns None when the row doesn't
    exist (true 404) or the DB is unreachable (caller falls back to 404)."""
    try:
        with _engine().connect() as conn:
            _ensure_async_jobs_table(conn)
            r = conn.execute(text(f"""
                SELECT job_id, kind, status, progress, error, result_json,
                       zip_path, created_at, updated_at
                FROM {ASYNC_JOBS_TABLE} WITH (NOLOCK)
                WHERE job_id = :id
            """), {"id": job_id}).fetchone()
    except Exception as e:
        logger.warning(f"[async-jobs] DB read failed for {job_id}: {e}")
        return None
    if not r:
        return None
    result = None
    if r[5]:
        try:
            result = _json.loads(r[5])
        except Exception:
            result = None
    return {
        "id":          r[0],
        "type":        r[1],
        "status":      r[2],
        "progress":    r[3],
        "error":       r[4],
        "result":      result,
        "zip_path":    r[6],
        "created_at":  r[7].isoformat() if r[7] else None,
        "finished_at": r[8].isoformat() if r[8] else None,
    }


def _new_job(job_type: str, label: str = "", started_by: Optional[str] = None) -> str:
    job_id = _uuid.uuid4().hex[:12]
    with _jobs_lock:
        _jobs[job_id] = {
            "id":         job_id,
            "type":       job_type,
            "label":      label,
            "started_by": started_by,
            "status":     "pending",
            "progress":   "queued",
            "created_at": _dt.now().isoformat(),
            "started_at": None,
            "finished_at": None,
            "duration":   None,
            "error":      None,
            "result":     None,
            "zip_path":   None,
        }
    _job_db_write(job_id)
    return job_id


def _job_update(job_id: str, **kwargs):
    with _jobs_lock:
        j = _jobs.get(job_id)
        if j:
            j.update(kwargs)
    _job_db_write(job_id)


# Backwards-compat shim — older block referenced _bdc_job_update.
_bdc_job_update = _job_update


def _bdc_run_job(job_id: str, req: dict, username) -> None:
    """Worker: one Generate BDC run (bdc_generate_service.generate) → ZIP → complete.
    A refusal the user can act on (busy, no listed store, nothing to send) fails the
    job with that message; nothing is saved then."""
    _job_update(job_id, status="running", started_at=_dt.now().isoformat(), progress="starting")
    try:
        res = BDCG.generate(_engine(), username=username, job_id=job_id,
                            progress=lambda m: _job_update(job_id, progress=str(m)[:200]), **req)
        zip_path = res.pop("zip_path")
        res["download_url"] = f"/api/v1/pend-alc/async-jobs/{job_id}/download"
        _job_update(job_id, status="completed", progress="done",
                    finished_at=_dt.now().isoformat(), duration=res.get("duration"),
                    zip_path=zip_path, result=res)
    except BDCG.BdcError as e:
        _job_update(job_id, status="failed", error=str(e)[:1000],
                    finished_at=_dt.now().isoformat())
    except Exception as e:
        logger.exception(f"[bdc-generate-async] job {job_id} failed: {e}")
        _job_update(job_id, status="failed", error=str(e)[:1000],
                    finished_at=_dt.now().isoformat())


@router.post("/bdc-generate-async")
def pend_alc_bdc_generate_async(
    rdc:         Optional[str]       = Query(None),
    maj_cat:     Optional[str]       = Query(None),
    target_date: Optional[str]       = Query(None),
    st_cd_list:  Optional[List[str]] = Query(None),
    alloc_type:  Optional[str]       = Query(None),
    body: Optional[BdcGenerateBody] = None,
    current_user: User = Depends(RequireAccess(PG_BDC, "RUN")),
):
    """Generate BDC in the background. Returns {job_id} at once; poll
    /async-jobs/{job_id}, then GET /async-jobs/{job_id}/download (the ZIP: one CSV
    per SRC RDC). One run = one BDC type (FRESH / GRT). 409 while another Generate
    BDC runs (one at a time, every server)."""
    req = _bdc_request(body, rdc, maj_cat, target_date, st_cd_list, alloc_type)
    busy = BDCG.is_busy(_engine())
    if busy:
        raise HTTPException(409, busy)
    username = getattr(current_user, "username", None)
    n = len(req["stores"]) if req["stores"] is not None else 0
    label = f"{req['alloc_type']} BDC {req['file_date']}" + (f" — {n} stores" if n else "")
    job_id = _new_job("bdc", label=label, started_by=username)
    _threading.Thread(target=_bdc_run_job, args=(job_id, req, username), daemon=True).start()
    return {"success": True, "job_id": job_id}


# ---------------------------------------------------------------------------
# DO upload — async wrapper
# ---------------------------------------------------------------------------
# Server-side micro-batch size. Bigger = fewer SQL passes, smaller = more
# frequent progress updates. 25K balances ~1s of SQL work per slice (set-based
# UPDATE on both ARS_PEND_ALC and ARS_BDC_HISTORY) against UX responsiveness.
_DO_SLICE = 25_000


def _do_slices(rows: list, size: int) -> list:
    """Cut a DO upload into slices of about `size` rows with every row of an article in
    the SAME slice (2026-12-15). A BDC line is settled by the first DO qty it gets, so two
    DO rows of one line in two slices would lose the second qty. Rows of an article keep
    their order; a slice is larger than `size` only when one article is."""
    by_art: Dict[str, list] = {}
    for r in rows:
        by_art.setdefault(str(r.get("article_number") or "").strip(), []).append(r)
    out, cur = [], []
    for grp in by_art.values():
        if cur and len(cur) + len(grp) > size:
            out.append(cur)
            cur = []
        cur.extend(grp)
    if cur:
        out.append(cur)
    return out


def _do_run_job(job_id: str, rows: list, session_id: str, is_first: bool,
                username, deduction_method: str = "FIFO",
                target_session_id: Optional[str] = None):
    """Worker: apply DO deductions to ARS_PEND_ALC + history update +
    log_operation_upsert, slicing the input internally so progress can be
    reported mid-flight.

    The old design relied on the frontend to chunk a 200K-row upload into
    8-9 sequential POSTs; every chunk paid HTTP RTT + a polling window, and
    a single transient 502 on chunk N marked that chunk as failed even
    though the backend job had succeeded. Now the entire payload arrives in
    one POST, we slice in-process, and the user sees one resilient job with
    smooth progress.

    `is_first` is accepted for backward compatibility with older callers but
    is no longer relevant — a single job owns the whole upload, so the
    ops_log row is always written fresh.
    """
    import time as _t
    t0 = _t.perf_counter()
    total = len(rows)
    # Seconds per step summed over slices (deduction steps from
    # apply_do_deductions + history / ops_log here), shown in progress and
    # kept on the job result so a slow DO update names its slow step.
    steps = StepTimer()
    try:
        _job_update(job_id, status="running", started_at=_dt.now().isoformat(),
                    progress=f"applying 0 / {total:,} rows")
        from app.services.pend_alc_service import log_operation_upsert

        agg_touched      = 0
        agg_hist_touched = 0
        agg_pend_updates: list = []
        agg_hist_updates: list = []
        agg_auto_closed  = 0
        agg_overflow:     list = []  # D-2 fix: surface DO over-ship in async path

        with _engine().connect() as conn:
            # D-5 fix: log_operation_upsert per slice — apply_do_deductions /
            # update_bdc_history_with_do commit inside each slice, so if slice K
            # raises, slices 1..K-1 are already in the DB but had no ops_log
            # entry under the old code (one log_operation_upsert AFTER the
            # whole loop). That left the committed changes unrevertable. Now
            # slice 1 INSERTs the ops_log row and slices 2..N MERGE their
            # payload lists into it — same pattern as the sync /do-update.
            slices = _do_slices(rows, _DO_SLICE)
            slices_total = len(slices)
            applied = 0
            for slice_idx, sl in enumerate(slices):
                applied += len(sl)
                # FS-12: same deduction args on every slice — SESSION_FIRST /
                # SESSION_ONLY target the same PEND_ALC session throughout.
                do_result   = apply_do_deductions(
                    conn, sl,
                    deduction_method=deduction_method,
                    target_session_id=target_session_id,
                )
                steps.lap("deduct")
                hist_result = update_bdc_history_with_do(conn, sl, do_result["pend_updates"])
                steps.lap("bdc_history")
                agg_touched      += int(do_result.get("touched") or 0)
                agg_hist_touched += int(hist_result.get("touched") or 0)
                slice_pend_updates  = do_result.get("pend_updates") or []
                slice_hist_updates  = hist_result.get("history_updates") or []
                slice_overflow_rows = do_result.get("overflow_rows") or []
                agg_pend_updates.extend(slice_pend_updates)
                agg_hist_updates.extend(slice_hist_updates)
                agg_auto_closed  += int(hist_result.get("auto_closed") or 0)
                agg_overflow.extend(slice_overflow_rows)

                # Persist this slice's effect to ops_log BEFORE moving on, so a
                # crash on slice K+1 still leaves a revertable audit row for
                # slices 1..K. log_operation_upsert is best-effort: if the log
                # write itself fails we log CRITICAL and continue — the DB
                # changes already committed and skipping further slices on a
                # log-write hiccup would orphan more state.
                slice_qty = sum(float(r.get("do_qty") or 0) for r in sl)
                slice_cancel_count = sum(
                    1 for h in slice_hist_updates
                    if (h.get("new_status") or "").upper() == "CANCELLED"
                )
                try:
                    log_operation_upsert(
                        conn,
                        op_type="DO",
                        op_key=session_id,
                        payload={
                            "session_id":          session_id,
                            # FS-12 audit — scalar keys persist from slice 1
                            # (chunks 2..N only merge the list fields).
                            "deduction_method":    deduction_method,
                            "target_session_id":   target_session_id,
                            "pend_updates":        slice_pend_updates,
                            "history_updates":     slice_hist_updates,
                            "overflow_rows":       slice_overflow_rows,
                        },
                        summary=(
                            f"DO upload {session_id}: applied "
                            f"{applied}/{total} input lines"
                        ),
                        rows_affected=int(do_result.get("touched") or 0),
                        qty_total=slice_qty,
                        created_by=username,
                        is_first=(slice_idx == 0),
                        merge_payload_lists=["pend_updates", "history_updates",
                                             "overflow_rows"],
                    )
                except Exception as log_err:
                    logger.critical(
                        f"[do-update-async] {session_id}: ops_log upsert "
                        f"FAILED on slice {slice_idx + 1}/{slices_total} — "
                        f"DB changes are committed but this slice is NOT in "
                        f"ops_log. err={log_err}"
                    )
                steps.lap("ops_log")
                steps.add(do_result.get("timings"), prefix="deduct.")

                _job_update(
                    job_id,
                    progress=f"applied {applied:,} / {total:,} rows · slowest so far: {steps.slowest()}",
                )

            total_qty = sum(float(r.get("do_qty") or 0) for r in rows)
            # Cancellations (do_qty=0 input rows that flipped an OPEN BDC to
            # CANCELLED) surface in history_updates with new_status='CANCELLED'.
            # Count them separately so the user sees both numbers — DO
            # applications and cancellations are very different audit events.
            cancel_count = sum(
                1 for h in agg_hist_updates
                if (h.get("new_status") or "").upper() == "CANCELLED"
            )
            overflow_total = float(sum(o.get("overflow_qty") or 0 for o in agg_overflow))
            # Final summary refresh — no payload merge (slices already merged
            # their lists in). Just stamp the totals + final summary string.
            try:
                log_operation_upsert(
                    conn,
                    op_type="DO",
                    op_key=session_id,
                    payload={},  # ignored when merge_payload_lists is None and
                                 # is_first=False — only summary + totals refresh
                    summary=(
                        f"DO upload {session_id}: {total} input lines, "
                        f"{int(total_qty)} units, "
                        f"{agg_touched} pend_alc rows updated"
                        + (f", {cancel_count} BDC cancelled (DO_QTY=0)"
                           if cancel_count else "")
                        + (f", overflow={int(overflow_total)} units"
                           if overflow_total > 0 else "")
                    ),
                    # Don't double-count rows_affected / qty_total — the per-
                    # slice upserts already incremented them. Pass 0 deltas.
                    rows_affected=0,
                    qty_total=0,
                    created_by=username,
                    is_first=False,
                    merge_payload_lists=None,
                )
            except Exception as log_err:
                logger.warning(
                    f"[do-update-async] final summary refresh failed: {log_err}"
                )
            steps.lap("ops_log")
        logger.info(
            f"[do-update-async] {session_id}: input={total} "
            f"touched={agg_touched} hist={agg_hist_touched} "
            f"cancelled={cancel_count} "
            f"auto-closed={agg_auto_closed} "
            f"overflow_rows={len(agg_overflow)} ({overflow_total} units) "
            f"slices={slices_total} "
            f"total={_t.perf_counter()-t0:.2f}s steps={steps.as_dict()}"
        )
        _job_update(
            job_id,
            status="completed",
            progress=(
                f"done — {agg_touched:,} rows updated"
                + (f", {cancel_count:,} BDC cancelled" if cancel_count else "")
                + (f", {int(overflow_total):,} overflow" if overflow_total > 0 else "")
            ),
            finished_at=_dt.now().isoformat(),
            duration=round(_t.perf_counter() - t0, 2),
            result={
                "session_id":          session_id,
                "do_batch_id":         session_id,
                "updated_rows":        agg_touched,
                "bdc_history_updated": agg_hist_touched,
                "bdc_cancelled":       cancel_count,
                "input_lines":         total,
                "total_qty":           int(total_qty),
                "overflow_rows":       agg_overflow,
                "overflow_total_qty":  overflow_total,
                "timings":             steps.as_dict(),
            },
        )
    except Exception as e:
        logger.exception(f"[do-update-async] job {job_id} failed: {e} steps={steps.as_dict()}")
        _job_update(job_id, status="failed", error=str(e)[:1000],
                    finished_at=_dt.now().isoformat(),
                    result={"timings": steps.as_dict()})


@router.post("/do-update-async")
def pend_alc_do_update_async(
    body: DoUpdateRequest,
    current_user: User = Depends(RequireAccess(PG_DO, "CREATE")),
):
    """Async variant of /do-update. Same body, returns {job_id} immediately.
    Poll /async-jobs/{job_id}; result carries session_id + counts."""
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    _validate_deduction_method(body)
    import uuid as _uu
    session_id = body.session_id or _uu.uuid4().hex[:12]
    rows = [
        {"rdc": r.src_rdc, "article_number": r.article_number,
         "do_qty": r.do_qty, "do_number": r.do_number,
         "st_cd": r.st_cd, "allocation_number": r.allocation_number,
         "alloc_type": r.alloc_type}
        for r in body.rows
    ]
    label = f"DO upload {session_id} ({len(rows)} lines)"
    username = getattr(current_user, "username", None)
    job_id = _new_job("do", label=label, started_by=username)
    _threading.Thread(
        target=_do_run_job,
        args=(job_id, rows, session_id, bool(body.is_first_chunk), username,
              body.deduction_method, body.target_session_id),
        daemon=True,
    ).start()
    # Return session_id eagerly so multi-chunk callers can reuse it on
    # subsequent chunks without waiting for the first chunk's job to finish.
    return {"success": True, "job_id": job_id, "session_id": session_id}


# ---------------------------------------------------------------------------
# Revert operation — async wrapper
# ---------------------------------------------------------------------------
def _revert_run_job(job_id: str, op_id: int, note: Optional[str], username):
    import time as _t
    t0 = _t.perf_counter()
    try:
        _job_update(job_id, status="running", started_at=_dt.now().isoformat(),
                    progress=f"reverting op #{op_id}")
        with _engine().connect() as conn:
            res = revert_operation(conn, op_id, reverted_by=username, note=note)
        if not res.get("success"):
            _job_update(job_id, status="failed",
                        error=res.get("error") or "Revert failed",
                        finished_at=_dt.now().isoformat())
            return
        logger.info(
            f"[revert-async] op_id={op_id} by {username}: {res} "
            f"total={_t.perf_counter()-t0:.2f}s"
        )
        _job_update(
            job_id,
            status="completed",
            progress="done",
            finished_at=_dt.now().isoformat(),
            duration=round(_t.perf_counter() - t0, 2),
            result={"op_id": op_id, **{k: v for k, v in res.items() if k != "success"}},
        )
    except Exception as e:
        logger.exception(f"[revert-async] job {job_id} failed: {e}")
        _job_update(job_id, status="failed", error=str(e)[:1000],
                    finished_at=_dt.now().isoformat())


class _RevertAsyncBody(BaseModel):
    note: Optional[str] = None


@router.post("/operations/{op_id}/revert-async")
def pend_alc_operations_revert_async(
    op_id: int,
    body:    Optional[_RevertAsyncBody] = None,
    confirm: bool = Query(False),
    current_user: User = Depends(RequireAccess(PG_OPS, "DELETE")),
):
    """Async variant of /operations/{op_id}/revert. Returns {job_id} immediately."""
    if not confirm:
        raise HTTPException(400, "confirm=true is required to revert")
    _require_op_revert_permission(op_id, current_user)
    note = (body.note if body else None)
    label = f"Revert op #{op_id}"
    username = getattr(current_user, "username", None)
    job_id = _new_job("revert", label=label, started_by=username)
    _threading.Thread(
        target=_revert_run_job,
        args=(job_id, op_id, note, username),
        daemon=True,
    ).start()
    return {"success": True, "job_id": job_id}


# ---------------------------------------------------------------------------
# Generic poll + download endpoints used by every async job above.
# ---------------------------------------------------------------------------
@router.get("/async-jobs/{job_id}")
def pend_alc_async_job_status(job_id: str,
                              current_user: User = Depends(get_current_user)):
    with _jobs_lock:
        j = dict(_jobs.get(job_id) or {})
    if not j:
        # FS-13 fix #1: dict miss ≠ job missing — under gunicorn -w N this
        # worker may simply not own the job. Fall back to ARS_ASYNC_JOBS.
        j = _job_db_read(job_id)
        if not j:
            raise HTTPException(404, f"Job {job_id} not found")
    out = {k: v for k, v in j.items() if k != "zip_path"}
    return {"success": True, "data": out}


@router.get("/async-jobs/{job_id}/download")
def pend_alc_async_job_download(job_id: str,
                                current_user: User = Depends(BDC_ZIP)):
    """Stream the BDC ZIP (only valid for type='bdc' jobs once complete)."""
    with _jobs_lock:
        j = dict(_jobs.get(job_id) or {})
    if not j:
        # FS-13 fix #1: cross-worker download — the ZIP lives in the shared
        # temp dir, so any worker on this host can stream it from the
        # zip_path recorded in ARS_ASYNC_JOBS.
        j = _job_db_read(job_id)
    if not j:
        raise HTTPException(404, f"Job {job_id} not found")
    if j.get("status") != "completed":
        raise HTTPException(409, f"Job {job_id} status={j.get('status')}")
    zip_path = j.get("zip_path")
    res = j.get("result") or {}
    allocation_no = res.get("allocation_no") or "BDC"
    file_date     = res.get("file_date") or _dt.now().strftime("%Y-%m-%d")
    if not zip_path or not _os.path.exists(zip_path):
        raise HTTPException(
            410,
            "Download no longer available (the file was cleaned up). The "
            "BDC stamps and history WERE committed — if this generate should "
            "be undone, revert it from the Operations Log; the SAP file can "
            "be re-downloaded from the Open BDC Report.",
        )

    fname = res.get("zip_name") or f"ARS_BDC_{file_date.replace('-','')}_{allocation_no}.zip"

    def _stream():
        with open(zip_path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)  # 1 MiB
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        _stream(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# Back-compat — keep the old /bdc-jobs/* paths working in case any caller
# (or earlier UI build) is still polling them.  Both forward to the generic
# handlers above.
@router.get("/bdc-jobs/{job_id}")
def pend_alc_bdc_job_status_legacy(job_id: str,
                                   current_user: User = Depends(get_current_user)):
    return pend_alc_async_job_status(job_id, current_user)


@router.get("/bdc-jobs/{job_id}/download")
def pend_alc_bdc_job_download_legacy(job_id: str,
                                     current_user: User = Depends(BDC_ZIP)):
    return pend_alc_async_job_download(job_id, current_user)


# ---------------------------------------------------------------------------
# Store BDC schedule — Mon-Sat schedule per store
# ---------------------------------------------------------------------------
@router.get("/schedule")
def pend_alc_schedule_list(current_user: User = Depends(get_current_user),
                           scope=Depends(get_data_scope)):
    """List every store's BDC schedule (Mon-Sat flags + active flag) — the
    stores in the user's data scope."""
    try:
        with _engine().connect() as conn:
            data = list_schedules(conn)
        data = scope.filter_rows(data, store_key="st_cd", product_key=None)
        return {"success": True, "count": len(data), "data": data}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.get("/schedule/sources")
def pend_alc_schedule_sources(current_user: User = Depends(get_current_user)):
    """Where the BDC Schedule page's columns come from: the schedule table (this
    page), the store master (HUB / RDC / ST STATUS / LISTING …, filled by Data
    Management › Upload Data or Data Editor) — with counts and each one's last change."""
    try:
        from app.database.session import system_engine
        with _engine().connect() as conn:
            try:
                with system_engine.connect() as sys_conn:
                    data = schedule_sources(conn, sys_conn)
            except Exception as e:                       # system DB down → still the counts
                logger.warning(f"[schedule/sources] system database not read: {e}")
                data = schedule_sources(conn, None)
        return {"success": True, "data": data}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.get("/schedule/stores-for-date")
def pend_alc_schedule_stores_for_date(
    date: str = Query(..., description="YYYY-MM-DD"),
    current_user: User = Depends(get_current_user),
):
    """Return list of stores scheduled to receive a BDC on the given date.
    Sunday returns empty list (BDC not generated on Sundays).
    """
    try:
        with _engine().connect() as conn:
            stores = get_stores_for_date(conn, date)

        # Day-of-week label for the UI
        import datetime as _dt
        try:
            d = _dt.date.fromisoformat(date)
            weekday = d.strftime("%A")  # Monday, Tuesday, ...
        except Exception:
            weekday = ""
        return {
            "success": True,
            "date":    date,
            "weekday": weekday,
            "count":   len(stores),
            "stores":  stores,
        }
    except Exception as e:
        raise HTTPException(500, str(e))


class ScheduleRow(BaseModel):
    st_cd:     str
    st_name:   Optional[str] = None
    mon:       bool = False
    tue:       bool = False
    wed:       bool = False
    thu:       bool = False
    fri:       bool = False
    sat:       bool = False
    is_active: bool = True


class ScheduleUpsertRequest(BaseModel):
    rows:    List[ScheduleRow]
    source:  Optional[str] = "API"   # 'UI' / 'CSV_IMPORT' / 'API'
    note:    Optional[str] = None    # e.g. "CSV: BDC_Schedule_2026-05-07.csv"


@router.post("/schedule")
def pend_alc_schedule_upsert(
    body: ScheduleUpsertRequest,
    # any of Add / Edit / Active-Inactive gets in; _require_schedule_actions checks each row
    current_user: User = Depends(RequireAccess(
        PG_SCHED, "EDIT", any_of=[(PG_SCHED, "CREATE"), (PG_SCHED, "STATUS")])),
):
    """Bulk upsert one or more store schedules.

    Every changed field on every row is logged to ARS_STORE_BDC_SCHEDULE_AUDIT
    with a shared BATCH_ID for this call. The optional `source` and `note`
    are stored verbatim in the audit log."""
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    with _engine().connect() as conn:
        _require_schedule_actions(conn, body.rows, current_user)
    try:
        with _engine().connect() as conn:
            res = upsert_schedules(
                conn,
                [r.model_dump() for r in body.rows],
                updated_by=getattr(current_user, "username", None),
                source=(body.source or "API"),
                note=body.note,
            )
        logger.info(
            f"[schedule] upsert by {getattr(current_user,'username','?')} "
            f"source={body.source}: {res}"
        )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.delete("/schedule/{st_cd}")
def pend_alc_schedule_delete(
    st_cd:  str,
    source: Optional[str] = Query("UI"),
    note:   Optional[str] = Query(None),
    current_user: User = Depends(RequireAccess(PG_SCHED, "DELETE")),
):
    """Hard-delete a store's schedule row + write per-field audit rows so the
    deleted state can be reconstructed later."""
    try:
        with _engine().connect() as conn:
            res = delete_schedule(
                conn, st_cd,
                user=getattr(current_user, "username", None),
                source=(source or "UI"),
                note=note,
            )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


def _schedule_audit_scoped(conn, scope, *, st_cd=None, user=None, source=None, action=None,
                           field=None, batch_id=None, date_from=None, date_to=None,
                           page=1, page_size=100, sort_by="change_time", sort_dir="desc") -> dict:
    """list_schedule_audit() for a store-scoped user: same filters, sort, paging and
    response, with the user's stores in the WHERE so totals and pages stay right."""
    ensure_schedule_audit_table(conn)
    order_col = {"change_time": "CHANGE_TIME", "st_cd": "ST_CD", "user": "USER_NAME",
                 "source": "SOURCE", "action": "ACTION", "field": "FIELD",
                 "batch_id": "BATCH_ID"}.get(sort_by, "CHANGE_TIME")
    order_dir = "ASC" if sort_dir == "asc" else "DESC"
    where, params = ["1=1"], {}

    def _multi(col, csv, prefix):
        vals = _parse_csv_filter(csv)
        if vals:
            where.append(f"{col} IN ({','.join(f':{prefix}{i}' for i in range(len(vals)))})")
            params.update({f"{prefix}{i}": v for i, v in enumerate(vals)})
    if st_cd:
        where.append("ST_CD = :st"); params["st"] = st_cd
    if user:
        where.append("USER_NAME LIKE :u"); params["u"] = f"%{user}%"
    if batch_id:
        where.append("BATCH_ID = :b"); params["b"] = batch_id
    if date_from:
        where.append("CHANGE_TIME >= :df"); params["df"] = date_from
    if date_to:
        where.append("CHANGE_TIME < DATEADD(day,1,:dt)"); params["dt"] = date_to
    _multi("SOURCE", source, "fsrc")
    _multi("ACTION", action, "fact")
    _multi("FIELD", field, "ffld")
    where_sql = "WHERE " + " AND ".join(where) + scope.sql(store_col="ST_CD")
    params.update(offset=(page - 1) * page_size, psize=page_size)
    total = conn.execute(text(f"SELECT COUNT(*) FROM {SCHEDULE_AUDIT_TABLE} {where_sql}"),
                         params).scalar() or 0
    rows = conn.execute(text(f"""
        SELECT LOG_ID, CHANGE_TIME, ST_CD, ACTION, SOURCE, BATCH_ID,
               USER_NAME, FIELD, OLD_VALUE, NEW_VALUE, NOTE
        FROM {SCHEDULE_AUDIT_TABLE}
        {where_sql}
        ORDER BY {order_col} {order_dir}, LOG_ID DESC
        OFFSET :offset ROWS FETCH NEXT :psize ROWS ONLY
    """), params).fetchall()
    return {
        "total_rows": int(total), "page": page, "page_size": page_size,
        "total_pages": max(1, (int(total) + page_size - 1) // page_size),
        "data": [{"log_id": int(r[0]), "change_time": r[1].isoformat() if r[1] else None,
                  "st_cd": r[2], "action": r[3], "source": r[4], "batch_id": r[5],
                  "user": r[6], "field": r[7], "old_value": r[8], "new_value": r[9],
                  "note": r[10]} for r in rows],
    }


@router.get("/schedule/audit")
def pend_alc_schedule_audit(
    st_cd:     Optional[str] = Query(None),
    user:      Optional[str] = Query(None),
    source:    Optional[str] = Query(None, description="CSV: 'UI,CSV_IMPORT'"),
    action:    Optional[str] = Query(None, description="CSV"),
    field:     Optional[str] = Query(None, description="CSV"),
    batch_id:  Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to:   Optional[str] = Query(None),
    page:      int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=10000),
    sort_by:   str = Query("change_time"),
    sort_dir:  str = Query("desc", pattern="^(asc|desc)$"),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Paged audit log of every schedule field change (stores in the user's data scope)."""
    try:
        with _engine().connect() as conn:
            if scope.stores is not None:
                res = _schedule_audit_scoped(
                    conn, scope, st_cd=st_cd, user=user, source=source, action=action,
                    field=field, batch_id=batch_id, date_from=date_from, date_to=date_to,
                    page=page, page_size=page_size, sort_by=sort_by, sort_dir=sort_dir)
                return {"success": True, **res}
            res = list_schedule_audit(
                conn,
                st_cd=st_cd, user=user, source=source, action=action,
                field=field, batch_id=batch_id,
                date_from=date_from, date_to=date_to,
                page=page, page_size=page_size,
                sort_by=sort_by, sort_dir=sort_dir,
            )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/bdc-history
# ---------------------------------------------------------------------------
@router.get("/bdc-history")
def pend_alc_bdc_history(
    allocation_no: Optional[str] = Query(None, description="BDC NO(s), comma list"),
    rdc:           Optional[str] = Query(None, description="dispatch warehouse(s) SRC RDC, comma list"),
    st_cd:         Optional[str] = Query(None, description="store(s), comma list"),
    article:       Optional[str] = Query(None, description="article(s), comma list"),
    status:        Optional[str] = Query(None,
        description="Filter by STATUS: OPEN / CLOSED_PARTIAL / CONFIRMED / CANCELLED "
                    "(legacy PARTIAL still readable for pre-cutover rows)"),
    date_from:     Optional[str] = Query(None, description="BDC date from (YYYY-MM-DD)"),
    date_to:       Optional[str] = Query(None, description="BDC date to (YYYY-MM-DD)"),
    limit:         int = Query(2000, ge=1, le=20000),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Audit trail of every BDC ever generated, with how much SAP confirmed
    (rows in the user's data scope).

    Each row = one (SRC_RDC, ST_CD, ARTICLE) line in one BDC file.
    SRC_RDC      = dispatch warehouse (the file's VENDOR) — `rdc` filters it
    RDC          = the receiving store's own warehouse
    BDC_QTY      = qty asked for in that BDC
    DO_RECEIVED  = qty SAP returned via DO
    STATUS:
      OPEN            — no DO yet, blocks the same (SRC_RDC, ST_CD, ART) from re-BDC
      CLOSED_PARTIAL  — DO arrived short of BDC; row is terminal, residual
                        ALLOC_QTY - DO_QTY is free for the next BDC
      CONFIRMED       — DO fully covered BDC; terminal
      CANCELLED       — adhoc close via /pend-alc/close-rows, a zero-qty DO, or Close open BDC
                        (`CLOSED_BY` set, 2026-11-27); terminal
    (Legacy STATUS='PARTIAL' rows from before this rollout remain readable.)

    Multiple BDCs for the same store/article appear as separate rows so you can
    see retry attempts. `total` = every row the filters match (the list stops at `limit`).
    """
    try:
        filters = ["1=1"]
        params: dict = {"lim": limit}

        def _multi(col: str, val: Optional[str], name: str, upper: bool = False) -> None:
            vals = BDCG.as_list(val)
            if not vals:
                return
            keys = []
            for i, v in enumerate(vals[:1000]):
                params[f"{name}{i}"] = v.upper() if upper else v
                keys.append(f":{name}{i}")
            filters.append(f"{col} IN ({', '.join(keys)})")

        _multi("ALLOCATION_NUMBER", allocation_no, "al")
        _multi(_T_SRC, rdc, "rd", upper=True)                       # dispatch warehouse
        _multi("UPPER(ISNULL(ST_CD,''))", st_cd, "st", upper=True)
        _multi("ARTICLE_NUMBER", article, "ar")
        if status:
            filters.append("STATUS = :stat"); params["stat"] = status.upper()
        if date_from:
            filters.append("BDC_DATE >= :df"); params["df"] = date_from
        if date_to:
            filters.append("BDC_DATE < DATEADD(day, 1, CAST(:dt AS DATE))"); params["dt"] = date_to
        where = "WHERE " + " AND ".join(filters) + _sc(scope)

        with _engine().connect() as conn:
            tbl_exists = conn.execute(text(
                f"SELECT CASE WHEN OBJECT_ID('dbo.{BDC_HISTORY_TABLE}','U') "
                f"IS NULL THEN 0 ELSE 1 END"
            )).scalar()
            if not tbl_exists:
                return {"success": True, "count": 0, "total": 0, "data": []}
            has_type = BDCG._has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE")
            has_close = BDCLOSE.has_close_cols(conn)
            extra = (", ISNULL(ALLOC_TYPE,'') AS ALLOC_TYPE, FILE_DATE" if has_type else ", '' AS ALLOC_TYPE, NULL AS FILE_DATE")
            extra += (", CLOSED_AT, CLOSED_BY, CLOSE_NOTE, CLOSE_OP_ID" if has_close
                      else ", NULL AS CLOSED_AT, NULL AS CLOSED_BY, NULL AS CLOSE_NOTE, NULL AS CLOSE_OP_ID")
            total = int(conn.execute(text(
                f"SELECT COUNT(*) FROM {BDC_HISTORY_TABLE} WITH (NOLOCK) {where}"), params).scalar() or 0)
            rows = conn.execute(text(f"""
                SELECT TOP (:lim)
                    ID, BDC_DATE, ALLOCATION_NUMBER,
                    RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                    BDC_QTY, DO_RECEIVED,
                    (BDC_QTY - DO_RECEIVED) AS SHORT_QTY,
                    STATUS, LAST_DO_AT, CREATED_BY,
                    {_T_SRC} AS SRC_RDC,
                    DATEDIFF(DAY, BDC_DATE, SYSDATETIME()) AS DAYS_OPEN{extra}
                FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                {where}
                ORDER BY BDC_DATE DESC, ID DESC
            """), params).fetchall()

        return {
            "success": True,
            "count":   len(rows),
            "total":   total,
            "data": [
                {
                    "id":                int(r[0]),
                    "bdc_date":          r[1].isoformat() if r[1] else None,
                    "allocation_number": r[2],
                    "rdc":               r[3],
                    "st_cd":             r[4],
                    "article_number":    r[5],
                    "maj_cat":           r[6],
                    "bdc_qty":           float(r[7] or 0),
                    "do_received":       float(r[8] or 0),
                    "short_qty":         float(r[9] or 0),
                    "status":            r[10],
                    "last_do_at":        r[11].isoformat() if r[11] else None,
                    "created_by":        r[12],
                    "src_rdc":           r[13],
                    "days_open":         int(r[14]) if r[14] is not None else None,
                    "alloc_type":        r[15] or "FRESH",
                    "file_date":         r[16].isoformat()[:10] if r[16] else None,
                    "closed_at":         r[17].isoformat() if r[17] else None,
                    "closed_by":         r[18],
                    "close_note":        r[19],
                    "close_op_id":       int(r[20]) if r[20] is not None else None,
                }
                for r in rows
            ],
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/bdc-history-allocations
# One row per BDC NO for the Open BDC report's BDC NO table (re-download, tick to close).
# No row cap (a GROUP BY) so it never goes stale when the line table is capped at N rows.
# ---------------------------------------------------------------------------
@router.get("/bdc-history-allocations")
def pend_alc_bdc_history_allocations(
    status:    Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to:   Optional[str] = Query(None),
    rdc:       Optional[str] = Query(None, description="SRC RDC(s), comma list"),
    allocation_no: Optional[str] = Query(None, description="BDC NO(s), comma list"),
    st_cd:     Optional[str] = Query(None, description="store(s), comma list"),
    article:   Optional[str] = Query(None, description="article(s), comma list"),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """One row per distinct ALLOCATION_NUMBER (BDC NO) matching the filters: SRC RDC, type, lines,
    stores, BDC qty, DO received, short, OPEN lines / units in it, lines closed by hand (Close open
    BDC), status mix, dates, days open. Counts only the user's data scope."""
    try:
        filters = ["1=1"]
        params: dict = {}

        def _multi(col: str, val: Optional[str], name: str, upper: bool = False) -> None:
            vals = BDCG.as_list(val)
            if not vals:
                return
            keys = []
            for i, v in enumerate(vals[:1000]):
                params[f"{name}{i}"] = v.upper() if upper else v
                keys.append(f":{name}{i}")
            filters.append(f"{col} IN ({', '.join(keys)})")

        if status:
            filters.append("STATUS = :stat"); params["stat"] = status.upper()
        if date_from:
            filters.append("BDC_DATE >= :df"); params["df"] = date_from
        if date_to:
            filters.append("BDC_DATE < DATEADD(day, 1, CAST(:dt AS DATE))"); params["dt"] = date_to
        _multi(_T_SRC, rdc, "rd", upper=True)                       # dispatch warehouse
        _multi("ALLOCATION_NUMBER", allocation_no, "al")
        _multi("UPPER(ISNULL(ST_CD,''))", st_cd, "st", upper=True)
        _multi("ARTICLE_NUMBER", article, "ar")
        where = "WHERE " + " AND ".join(filters) + _sc(scope)

        with _engine().connect() as conn:
            ensure_bdc_history_table(conn)
            has_type = BDCG._has_col(conn, BDC_HISTORY_TABLE, "ALLOC_TYPE")
            has_close = BDCLOSE.has_close_cols(conn)
            typ = "MAX(ISNULL(ALLOC_TYPE,''))" if has_type else "''"
            fdt = "MAX(FILE_DATE)" if has_type else "NULL"
            hand = "SUM(CASE WHEN CLOSE_OP_ID IS NOT NULL THEN 1 ELSE 0 END)" if has_close else "0"
            rows = conn.execute(text(f"""
                SELECT ALLOCATION_NUMBER,
                       COUNT(*)                                AS lines,
                       SUM(BDC_QTY)                            AS bdc_qty,
                       SUM(DO_RECEIVED)                        AS do_qty,
                       SUM(BDC_QTY - DO_RECEIVED)              AS short_qty,
                       MIN(BDC_DATE)                           AS first_dt,
                       MAX(BDC_DATE)                           AS last_dt,
                       MIN(STATUS)                             AS min_status,
                       MAX(STATUS)                             AS max_status,
                       COUNT(DISTINCT STATUS)                  AS status_variants,
                       MAX({_T_SRC})                           AS src_rdc,
                       {typ}                                   AS alloc_type,
                       COUNT(DISTINCT ST_CD)                   AS stores,
                       SUM(CASE WHEN STATUS = 'OPEN' THEN 1 ELSE 0 END)                       AS open_lines,
                       SUM(CASE WHEN STATUS = 'OPEN' THEN BDC_QTY - DO_RECEIVED ELSE 0 END)   AS open_units,
                       {hand}                                  AS closed_by_hand,
                       {fdt}                                   AS file_date,
                       DATEDIFF(DAY, MIN(BDC_DATE), SYSDATETIME()) AS days_open
                FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                {where}
                GROUP BY ALLOCATION_NUMBER
                ORDER BY MAX(BDC_DATE) DESC, ALLOCATION_NUMBER
            """), params).fetchall()

        return {
            "success": True,
            "count":   len(rows),
            "data": [
                {
                    "allocation_number": r[0],
                    "lines":             int(r[1] or 0),
                    "bdc_qty":           float(r[2] or 0),
                    "do_qty":            float(r[3] or 0),
                    "short_qty":         float(r[4] or 0),
                    "first_date":        r[5].isoformat() if r[5] else None,
                    "last_date":         r[6].isoformat() if r[6] else None,
                    # 'MIXED' if multiple statuses share this allocation (rare —
                    # CONFIRMED + CLOSED_PARTIAL of the same alloc-no).
                    "status":            (r[7] if r[9] == 1 else "MIXED"),
                    "src_rdc":           r[10],
                    "alloc_type":        r[11] or "FRESH",
                    "stores":            int(r[12] or 0),
                    "open_lines":        int(r[13] or 0),
                    "open_units":        float(r[14] or 0),
                    "closed_by_hand":    int(r[15] or 0),
                    "file_date":         r[16].isoformat()[:10] if r[16] else None,
                    "days_open":         int(r[17]) if r[17] is not None else None,
                }
                for r in rows
            ],
        }
    except Exception as e:
        logger.exception(f"[pend_alc] bdc-history-allocations failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# POST /pend-alc/bdc-close — Close open BDC (Open BDC Report, 2026-11-27)
# Closes OPEN BDC lines SAP will not make a DO for, so the next Generate BDC sends their pending
# again with the other lines. Dry run by default; the close needs PAGE_PEND_OPEN_BDC.CLOSE + remarks.
# ---------------------------------------------------------------------------
class BdcCloseBody(BaseModel):
    allocation_numbers: Optional[Union[List[str], str]] = None   # BDC NOs: all their OPEN lines
    ids:        Optional[List[int]] = None                        # ticked lines (ARS_BDC_HISTORY.ID)
    src_rdc:    Optional[Union[List[str], str]] = None
    st_cd:      Optional[Union[List[str], str]] = None
    article:    Optional[Union[List[str], str]] = None
    maj_cat:    Optional[Union[List[str], str]] = None
    alloc_type: Optional[str] = None
    date_from:  Optional[str] = None
    date_to:    Optional[str] = None
    min_days_open: Optional[int] = None
    remarks:    Optional[str] = None
    dry_run:    bool = True


@router.post("/bdc-close")
def pend_alc_bdc_close(
    body: BdcCloseBody,
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Close OPEN BDC lines (→ CANCELLED, or CLOSED_PARTIAL when a DO came short) so the next
    Generate BDC sends their pending again. The pending itself is not touched. Picks: BDC NOs and /
    or ticked lines, narrowed by the filters and the user's data scope. `dry_run` (default) =
    what it would close, the BDC NOs, and the pending it frees. Revertable (Operations Log,
    OP_TYPE BDC_CLOSE)."""
    if not body.dry_run and not has_access(current_user, PG_OPEN_BDC, "CLOSE"):
        raise HTTPException(403, "You may not close open BDC lines (Open BDC Report › Close open BDC).")
    try:
        s = BDCLOSE.spec_of(body.allocation_numbers, body.ids, body.src_rdc, body.st_cd, body.article,
                            body.maj_cat, body.alloc_type, body.date_from, body.date_to, body.min_days_open)
        sc = _sc(scope, "h")
        if body.dry_run:
            with _engine().connect() as conn:
                out = BDCLOSE.check(conn, s, sc)
        else:
            out = BDCLOSE.close(_engine(), s, body.remarks, getattr(current_user, "username", None), sc)
        return {"success": True, **out}
    except (BDCLOSE.CloseError, BDCG.BdcError) as e:
        raise HTTPException(400, str(e))
    except BDCG.BdcBusy as e:
        raise HTTPException(409, str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] bdc-close failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/bdc-history-redownload  — re-download an old BDC's SAP file
#                                          from the BDC_HISTORY records.
# ---------------------------------------------------------------------------
@router.get("/bdc-history-redownload")
def pend_alc_bdc_history_redownload(
    allocation_number: str = Query(..., description="e.g. 2627-001 or 2627-DH24-001"),
    current_user: User = Depends(RequireAccess(PG_OPEN_BDC, "EXPORT")),
    scope=Depends(get_data_scope),
):
    """Re-download a previously generated BDC in the layout Generate BDC made it
    (bdc_generate_service.history_file): FRESH 9 columns, GRT the PTL format with
    BIN from ARS_BDC_HISTORY_BIN. BDC DATE (and FRESH Picking Date) = FILE_DATE,
    else BDC_DATE for BDCs made before 2026-11-23.

    Use when the original download was lost or the user needs a fresh copy
    of an already-generated BDC without re-stamping anything.
    """
    try:
        with _engine().connect() as conn:
            rows = conn.execute(text(f"""
                SELECT BDC_DATE, ALLOCATION_NUMBER,
                       {_T_SRC} AS SRC_RDC, ISNULL(ST_CD,'') AS ST_CD,
                       ARTICLE_NUMBER, BDC_QTY
                FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                WHERE ALLOCATION_NUMBER = :a
                ORDER BY 3, ST_CD, ARTICLE_NUMBER, ID
            """), {"a": allocation_number}).fetchall()

        if not rows:
            raise HTTPException(404,
                f"No BDC history found for allocation_number={allocation_number}")
        # The SAP file is all-or-nothing: a cut-down copy uploaded to SAP would drop
        # lines, and the full one would show stores / MAJ_CATs outside the user's scope.
        if not scope.unlimited:
            with _engine().connect() as conn:
                # CASE, not NOT(...): a NULL ST_CD / MAJ_CAT must count as outside
                outside = conn.execute(text(f"""
                    SELECT SUM(CASE WHEN 1=1{_sc(scope)} THEN 0 ELSE 1 END)
                    FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                    WHERE ALLOCATION_NUMBER = :a
                """), {"a": allocation_number}).scalar() or 0
            if outside:
                raise HTTPException(
                    403, f"BDC {allocation_number} has {outside} line(s) outside your data scope "
                         f"(Settings › Row-Level Security); ask a user who sees all stores and "
                         f"products to re-download the SAP file.")

        # Same layout as Generate BDC made it: FRESH 9 columns, GRT the PTL
        # format with BIN (ARS_BDC_HISTORY_BIN); BDC DATE = the file's date.
        with _engine().connect() as conn:
            atype, date_str, headers, out_rows = BDCG.history_file(conn, allocation_number)
        import io as _io
        import xlsxwriter
        buf = _io.BytesIO()
        wb = xlsxwriter.Workbook(buf, {"in_memory": True})
        ws = wb.add_worksheet("BDC")
        for col, h in enumerate(headers):
            ws.write(0, col, h)
        for i, r in enumerate(out_rows, start=1):
            for col, v in enumerate(r):
                ws.write(i, col, v)
        wb.close()
        buf.seek(0)

        fname = (f"ARS_BDC_{atype}_{date_str.replace('-','')}_"
                 f"{allocation_number}_redownload.xlsx")
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] bdc-history-redownload failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/bdc-history-export  — Excel of BDC_HISTORY rows with filters.
# Powers the Open BDC Report page (defaults to STATUS=OPEN — what's in
# flight to SAP and awaiting DO).
# ---------------------------------------------------------------------------
@router.get("/bdc-history-export")
def pend_alc_bdc_history_export(
    status:        Optional[str] = Query(None, description="OPEN / CLOSED_PARTIAL / CONFIRMED / CANCELLED"),
    allocation_no: Optional[str] = Query(None),
    rdc:           Optional[str] = Query(None),
    st_cd:         Optional[str] = Query(None),
    article:       Optional[str] = Query(None),
    date_from:     Optional[str] = Query(None, description="BDC_DATE >= ..."),
    date_to:       Optional[str] = Query(None, description="BDC_DATE <= ..."),
    current_user: User = Depends(RequireAccess(PG_OPEN_BDC, "EXPORT")),
    scope=Depends(get_data_scope),
):
    """Export ARS_BDC_HISTORY rows (with current DO_RECEIVED and SHORT_QTY)
    as an Excel file. Default Open BDC Report view: status=OPEN.

    Excel columns:
      ID, BDC_DATE, ALLOCATION_NUMBER, SRC_RDC (dispatch / VENDOR), RDC
      (store's own), ST_CD, ARTICLE_NUMBER, MAJ_CAT, BDC_QTY, DO_RECEIVED,
      SHORT_QTY, STATUS, LAST_DO_AT, CREATED_BY, DAYS_OPEN
    """
    try:
        filters = ["1=1"]
        params: dict = {}
        if status:
            filters.append("STATUS = :stat"); params["stat"] = status.upper()
        if allocation_no:
            filters.append("ALLOCATION_NUMBER = :a"); params["a"] = allocation_no
        if rdc:                                    # dispatch warehouse
            filters.append(f"{_T_SRC} = :rdc"); params["rdc"] = rdc
        if st_cd:
            filters.append("ISNULL(ST_CD,'') = :st"); params["st"] = st_cd
        if article:
            filters.append("ARTICLE_NUMBER = :art"); params["art"] = article
        if date_from:
            filters.append("BDC_DATE >= :df"); params["df"] = date_from
        if date_to:
            filters.append("BDC_DATE < DATEADD(day, 1, :dt)"); params["dt"] = date_to
        where = "WHERE " + " AND ".join(filters) + _sc(scope)

        with _engine().connect() as conn:
            ensure_bdc_history_table(conn)
            rows = conn.execute(text(f"""
                SELECT ID, BDC_DATE, ALLOCATION_NUMBER,
                       RDC, ISNULL(ST_CD,'') AS ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                       BDC_QTY, DO_RECEIVED,
                       (BDC_QTY - DO_RECEIVED) AS SHORT_QTY,
                       STATUS, LAST_DO_AT, CREATED_BY,
                       DATEDIFF(day, BDC_DATE, GETDATE()) AS DAYS_OPEN,
                       {_T_SRC} AS SRC_RDC
                FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                {where}
                ORDER BY BDC_DATE DESC, ID DESC
            """), params).fetchall()

        import csv as _csv
        buf = io.StringIO()
        w = _csv.writer(buf, lineterminator="\n")
        w.writerow([
            "ID", "BDC_DATE", "ALLOCATION_NUMBER", "SRC_RDC", "RDC", "ST_CD",
            "ARTICLE_NUMBER", "MAJ_CAT", "BDC_QTY", "DO_RECEIVED",
            "SHORT_QTY", "STATUS", "LAST_DO_AT", "CREATED_BY", "DAYS_OPEN",
        ])
        for r in rows:
            w.writerow([
                int(r[0]),
                r[1].strftime("%Y-%m-%d") if r[1] else "",
                r[2], r[14], r[3], r[4], r[5], r[6] or "",
                float(r[7] or 0), float(r[8] or 0), float(r[9] or 0),
                r[10] or "",
                r[11].strftime("%Y-%m-%d %H:%M") if r[11] else "",
                r[12] or "",
                int(r[13] or 0),
            ])

        tag = (status or "ALL").upper()
        fname = (f"BDC_HISTORY_{tag}_"
                 f"{datetime.date.today().strftime('%Y%m%d')}.csv")
        body = "﻿" + buf.getvalue()
        return StreamingResponse(
            iter([body]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    except Exception as e:
        logger.exception(f"[pend_alc] bdc-history-export failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# POST /pend-alc/bdc-recover-orphans  — clean up rows over-stamped by the
# pre-fix Generate BDC bug. An orphan = BDC_QTY>0 but no matching row in
# ARS_BDC_HISTORY for (RDC, ST_CD, ARTICLE).  Run with confirm=false first
# to preview, then confirm=true to apply.
# ---------------------------------------------------------------------------
@router.post("/bdc-recover-orphans")
def pend_alc_bdc_recover_orphans(
    confirm: bool = Query(False, description="false = preview only, true = apply"),
    current_user: User = Depends(RequireAccess(PG_OPS, "RUN")),
):
    """One-shot cleanup for the over-stamp bug.

    Resets BDC_QTY=0 and LAST_BDC_AT=NULL on rows that have BDC_QTY>0 but no
    corresponding entry in ARS_BDC_HISTORY (so they were stamped without
    actually being included in any BDC file).

    The Reconciliation status tiles will then correctly show those rows as
    "Awaiting BDC" again.
    """
    try:
        with _engine().connect() as conn:
            result = recover_orphan_bdc_stamps(conn, dry_run=not confirm)
        logger.info(
            f"[pend_alc] bdc-recover-orphans by {getattr(current_user,'username','?')}: "
            f"{result}"
        )
        return {"success": True, **result}
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# Operations log + revert (BDC / DO / MANUAL / APPROVE)
# ---------------------------------------------------------------------------
@router.get("/operations")
def pend_alc_operations_list(
    op_type:           Optional[str] = Query(None, description="BDC / DO / MANUAL / APPROVE"),
    include_reverted:  bool          = Query(True),
    limit:             int           = Query(200, ge=1, le=2000),
    current_user: User = Depends(get_current_user),
):
    """List recent BDC / DO / MANUAL / APPROVE operations for the audit + undo UI."""
    try:
        with _engine().connect() as conn:
            data = list_operations(conn, op_type=op_type,
                                   include_reverted=include_reverted, limit=limit)
        return {"success": True, "count": len(data), "data": data}
    except Exception as e:
        raise HTTPException(500, str(e))


# access: read — dry run, shows what a revert would undo (Revert itself needs Operations Log DELETE)
@router.post("/operations/{op_id}/preview-revert")
def pend_alc_operations_preview(
    op_id: int,
    current_user: User = Depends(get_current_user),
):
    """Dry-run: returns what would be reverted + any safety blockers."""
    _require_op_revert_permission(op_id, current_user)
    try:
        with _engine().connect() as conn:
            res = preview_revert(conn, op_id)
        if res.get("error"):
            raise HTTPException(404, res["error"])
        return {"success": True, **res}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


class RevertRequest(BaseModel):
    note: Optional[str] = None


@router.post("/operations/{op_id}/revert")
def pend_alc_operations_revert(
    op_id: int,
    body:  Optional[RevertRequest] = None,
    confirm: bool = Query(False, description="Must be true to apply"),
    current_user: User = Depends(RequireAccess(PG_OPS, "DELETE")),
):
    """Apply the reverse of an operation. Requires `confirm=true`."""
    if not confirm:
        raise HTTPException(400, "confirm=true is required to revert")
    _require_op_revert_permission(op_id, current_user)
    try:
        note = (body.note if body else None)
        with _engine().connect() as conn:
            res = revert_operation(
                conn, op_id,
                reverted_by=getattr(current_user, "username", None),
                note=note,
            )
        if not res.get("success"):
            raise HTTPException(400, res.get("error") or "Revert failed")
        logger.info(
            f"[pend_alc] revert op_id={op_id} by "
            f"{getattr(current_user,'username','?')}: {res}"
        )
        return res
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


@router.post("/operations/backfill-bdc")
def pend_alc_operations_backfill_bdc(
    confirm: bool = Query(False, description="false = preview, true = apply"),
    current_user: User = Depends(RequireAccess(PG_OPS, "RUN")),
):
    """One-shot: scan ARS_BDC_HISTORY and create operations log entries for
    BDCs that were generated BEFORE the operations-log feature shipped, so
    they become revertable from the UI.

    Run with confirm=false first to see the count, then confirm=true to apply.
    Idempotent — re-running only adds rows for allocation_numbers still missing.
    """
    try:
        with _engine().connect() as conn:
            res = backfill_bdc_operations(conn, dry_run=not confirm)
        logger.info(
            f"[pend_alc] backfill-bdc by {getattr(current_user,'username','?')}: {res}"
        )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.post("/operations/recover-bdc-history")
def pend_alc_operations_recover_bdc_history(
    confirm: bool = Query(False, description="false = preview, true = apply"),
    current_user: User = Depends(RequireAccess(PG_OPS, "RUN")),
):
    """One-shot: rebuild ARS_BDC_HISTORY rows for active BDC ops whose
    history was wiped by a colliding-allocation-number revert (legacy bug
    fixed by the prev-MAX(ID) readback in insert_bdc_history).

    Reads PEND_ALC.BDC_QTY for each (rdc, st_cd, article) in the op's
    stamped_rows and writes one BDC_HISTORY row per combo with that qty
    as the residual. Patches the op's payload history_ids so future
    reverts undo the correct rows. Restores _NO_OPEN_BDC_PREDICATE so the
    next /bdc-generate stops re-stamping in-flight units.

    Run with confirm=false first to see how many ops need rebuilding,
    then confirm=true to apply. Idempotent — only touches ops whose
    history_ids no longer exist in ARS_BDC_HISTORY.
    """
    try:
        with _engine().connect() as conn:
            res = recover_bdc_history_from_active_ops(conn, dry_run=not confirm)
        logger.info(
            f"[pend_alc] recover-bdc-history by "
            f"{getattr(current_user,'username','?')}: {res}"
        )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.post("/operations/close-orphan-bdc-history")
def pend_alc_operations_close_orphan_bdc_history(
    confirm: bool = Query(False, description="false = preview, true = apply"),
    current_user: User = Depends(RequireAccess(PG_OPS, "RUN")),
):
    """One-shot: close OPEN BDC_HISTORY rows whose underlying PEND_ALC
    state says the units already shipped (or the row was reverted).

    Symptom this fixes: "Pending DO (Open BDC)" tile shows far more
    units/rows than open PEND_ALC really has — because earlier DO uploads
    closed PEND_ALC.IS_CLOSED but never updated BDC_HISTORY.STATUS.

    Buckets (CONFIRMED / CLOSED_PARTIAL / CANCELLED) chosen per
    (RDC, ST_CD, ARTICLE) by comparing live PEND_ALC sums to the OPEN
    history. Run with confirm=false first to preview; confirm=true to
    apply. The apply step logs an ADHOC_CLOSE ops_log entry for audit.
    """
    try:
        with _engine().connect() as conn:
            res = close_orphan_open_bdc_history(conn, dry_run=not confirm)
        logger.info(
            f"[pend_alc] close-orphan-bdc-history by "
            f"{getattr(current_user,'username','?')}: {res}"
        )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


@router.post("/operations/backfill-approve-qty")
def pend_alc_operations_backfill_approve_qty(
    confirm: bool = Query(False, description="false = preview, true = apply"),
    current_user: User = Depends(RequireAccess(PG_OPS, "RUN")),
):
    """One-shot: rewrite QTY_TOTAL + SUMMARY on legacy APPROVE ops that
    were logged with qty_total=0 (the field was hardcoded before the fix).
    Reads SUM(ALLOC_QTY) from ARS_PEND_ALC by SESSION_ID for each affected op.

    Run with confirm=false first to see the count, then confirm=true to apply.
    Idempotent — re-running only updates rows still at QTY_TOTAL=0.
    """
    try:
        with _engine().connect() as conn:
            res = backfill_approve_qty(conn, dry_run=not confirm)
        logger.info(
            f"[pend_alc] backfill-approve-qty by "
            f"{getattr(current_user,'username','?')}: {res}"
        )
        return {"success": True, **res}
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# POST /pend-alc/manual-upload
# ---------------------------------------------------------------------------
class ManualRow(BaseModel):
    # The warehouse the qty is dispatched FROM → ARS_PEND_ALC.SRC_RDC. Sent
    # as `src_rdc`; `rdc` is the older name. The ledger's RDC is set to the
    # store's own warehouse from the store master (by st_cd).
    row:            Optional[int] = None    # the entry list / file row, for error lines only
    rdc:            Optional[str] = None
    src_rdc:        Optional[str] = None
    article_number: str
    alloc_qty:      float
    st_cd:          Optional[str] = None
    maj_cat:        Optional[str] = None
    gen_art_number: Optional[str] = None
    clr:            Optional[str] = None
    remarks:        Optional[str] = None
    # Typed pend (Package 3): FRESH/GRT stored on the row and deducted from
    # the matching typed MSA row; None/'' stored as NULL (legacy → folds
    # into FRESH in the MSA delta).
    alloc_type:     Optional[str] = None

    @field_validator("alloc_type", mode="before")
    @classmethod
    def _v_alloc_type(cls, v):
        return _norm_alloc_type_field(v)

    @model_validator(mode="after")
    def _v_dispatch_rdc(self):
        wh = (self.src_rdc or self.rdc or "").strip()
        if not wh:
            raise ValueError("src_rdc (dispatch warehouse) is required")
        self.src_rdc = self.rdc = wh
        return self


class ManualUploadRequest(BaseModel):
    rows: List[ManualRow]
    # Multi-chunk upload coordination. The frontend generates ONE session_id
    # for the whole upload and sends it with every chunk so all chunks land
    # under the same SESSION_ID and roll up to a SINGLE operations_log entry
    # — making the upload revertable as a single unit. All three fields are
    # optional for backwards compatibility (legacy clients still work).
    session_id:     Optional[str]  = None
    is_first_chunk: bool           = True
    is_last_chunk:  bool           = True
    # Applied to rows that don't carry their own alloc_type. None keeps
    # legacy behaviour (rows insert with ALLOC_TYPE NULL → fold FRESH).
    default_alloc_type: Optional[Literal["FRESH", "GRT", "FA", "CONS"]] = None
    # Approve without correction (2026-11-20): an admin or the page's APPROVE right saves rows that fail
    # only the stock / MAJ_CAT need check as they are. Rows with a data error are still refused.
    approve:        bool           = False
    # Batch record (2026-12-14, hand-off A-extra): the batch's number in this upload (1..batch_count). A batch
    # the session already saved is answered already_saved and written once only. allow_duplicate = the user
    # said "upload again anyway" to lines equal to an open manual line saved today in another session.
    batch_no:        Optional[int] = None
    batch_count:     Optional[int] = None
    allow_duplicate: bool          = False


def _may_approve(user) -> bool:
    """Admin (ADMIN / SUPER_ADMIN) or the Manual Entry page action APPROVE ("Approve without correction")."""
    from app.security.dependencies import has_access
    from app.services.approvals.people import is_admin
    return bool(user) and (is_admin(getattr(user, "role_codes", []) or []) or has_access(user, PG_MANUAL, "APPROVE"))


# ── Manual Entry approvals (2026-12-11, approvals connector MANUAL_PEND) ──────────────────────────────────
def _manual_conn():
    """The connector, with the request tables made (own commit, once — never inside a read that rolls back).
    Only where requests are read: approval off makes no table."""
    from app.services.approvals import registry
    from app.services.approvals import requests as rq
    c = registry.get("MANUAL_PEND")
    rq.ready_tables(_engine(), c)
    return c


def _manual_c():
    from app.services.approvals import registry
    return registry.get("MANUAL_PEND")


def _manual_approval_on(conn, c) -> bool:
    """Approval is on when Manual Entry has an active row in Settings › Approvals (none = saved at once, as before).
    Reads only: no Settings › Approvals table yet = no row = off."""
    from app.services.approvals import store
    if not store._exists(conn, store.FLOW):
        return False
    return bool(store.load_flows(conn, c.KEY, active_only=True))


def _manual_requests_exist(conn) -> bool:
    from app.services.approvals import requests as rq
    return rq._exists(conn, rq.REQ)


def _manual_needs_request(user) -> bool:
    """True = this user's rows must go as an approval request (approval on and not an admin) — /manual-upload
    then refuses. An error reading the settings refuses too (never saves around the approval)."""
    from app.services.approvals.people import is_admin
    if is_admin(getattr(user, "role_codes", []) or []):
        return False
    with _engine().connect() as conn:
        return _manual_approval_on(conn, _manual_c())


def _route_view(rt: Dict) -> Dict:
    keep = ("DIRECT", "NOTE", "TOP_APPROVER", "WAITING", "WHY", "RULE", "SET_TEXT", "ENGINE_NAME")
    out = {k: rt.get(k) for k in keep if rt.get(k) not in (None, [], "")}
    out["APPROVERS"] = [{k: a.get(k) for k in ("LABEL", "LEVEL", "LEVEL_NAME", "PART_TEXT", "WHOLE", "ENTRY")}
                        for a in rt.get("APPROVERS") or []]
    return out


def _manual_approval(user, res: Optional[Dict] = None) -> Dict:
    """How this user's rows are saved: {on, admin, direct_upload} and, for a check result, the route of the OK rows
    (`ok`) and of the OK rows + the rows over the check (`all`): DIRECT / WAITING + APPROVERS, or ERROR."""
    from app.services.approvals import people as ap
    from app.services.approvals import requests as rq
    roles = list(getattr(user, "role_codes", []) or [])
    try:
        c = _manual_c()
        with _engine().connect() as conn:
            on = _manual_approval_on(conn, c)
            admin = ap.is_admin(roles)
            out: Dict = {"on": on, "admin": admin, "direct_upload": admin or not on}
            if res is None or out["direct_upload"]:
                return out
            mobile = ap.mobile_key(getattr(user, "mobile_no", "") or "")
            for key, inc in (("ok", False), ("all", True)):
                if inc and not res.get("approve_rows"):
                    continue
                facts = c.facts_of_check(res, inc)
                items = facts.pop("ITEMS")
                if not facts["ROWS"]:
                    continue
                try:
                    rt = rq.route(conn, c, {"LINES": [{"ITEM": m} for m in items], "FACTS": facts},
                                  user.username, mobile, roles)
                    out[key] = {**_route_view(rt), "ROWS": facts["ROWS"], "QTY": facts["QTY"],
                                "OVER_ROWS": facts["OVER_ROWS"]}
                except ValueError as e:
                    out[key] = {"ERROR": str(e), "ROWS": facts["ROWS"]}
            return out
    except Exception as e:
        logger.exception(f"[pend_alc] manual approval state: {e}")
        return {"on": None, "error": f"Could not read the approval settings: {e}"}


class ManualCheckRow(BaseModel):
    """One entry-list / file row for Check — every field optional and loose, so a
    half-filled row comes back as an error line instead of failing the request."""
    row:            Optional[int] = None
    rdc:            Optional[str] = None
    src_rdc:        Optional[str] = None
    st_cd:          Optional[str] = None
    article_number: Optional[str] = None
    alloc_qty:      Optional[str] = None
    maj_cat:        Optional[str] = None
    gen_art_number: Optional[str] = None
    clr:            Optional[str] = None
    alloc_type:     Optional[str] = None
    remarks:        Optional[str] = None

    @field_validator("rdc", "src_rdc", "st_cd", "article_number", "alloc_qty", "maj_cat",
                     "gen_art_number", "clr", "alloc_type", "remarks", mode="before")
    @classmethod
    def _v_text(cls, v):
        return None if v is None else str(v)


class ManualCheckRequest(BaseModel):
    rows: List[ManualCheckRow]
    default_alloc_type: Optional[Literal["FRESH", "GRT", "FA", "CONS"]] = None


@router.post("/manual-check")
def pend_alc_manual_check(
    body: ManualCheckRequest,
    current_user: User = Depends(RequireAccess(PG_MANUAL, "CREATE")),
):
    """Check manual rows before Submit — writes nothing.

    Per row, in entry order: complete row, store + article in the masters, free
    stock at the SRC_RDC (MSA FNL_Q of the row's type) and the store's MAJ_CAT
    need left (ARS_GRID_MJ: ROUND(MBQ × Listing growth %) − STK_TTL). FA / CONS rows
    (step 3) are checked against FA & CONS instead: the store ACTIVE 1 on the FA & CONS
    Store Master, the article's DIV, its ref article planned in the FA & CONS MBQ. A row that
    passes uses up stock and need for the rows after it. Returns every row with
    OK / ERROR, the reasons in plain words and the figures behind them;
    `can_approve` per row (failed only the stock / need check) and `may_approve`
    = this user may save those rows as they are (admin or the APPROVE right).
    """
    from app.services import manual_pend_check as mpc
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    try:
        from app.services import manual_upload_batches as mub
        with _engine().connect() as conn:
            res = mpc.check_manual_rows(conn, [r.model_dump() for r in body.rows],
                                        default_alloc_type=body.default_alloc_type)
            # Same file sent twice? Lines equal to an open manual line saved today (2026-12-14, hand-off B.3).
            try:
                dups = mub.find_duplicates(conn, [
                    {"row": ln.get("row"), "st_cd": ln.get("st_cd"), "article_number": ln.get("article_number"),
                     "alloc_qty": ln.get("alloc_qty"),
                     "alloc_type": ln.get("alloc_type") or body.default_alloc_type}
                    for ln in res["lines"] if ln.get("status") == "OK" or ln.get("can_approve")], None)
            except Exception as e:
                logger.warning(f"[pend_alc] manual-check duplicate read skipped: {e}")
                dups = {"rows": 0, "sessions": [], "lines": [], "error": str(e)}
        return {"success": True, **mpc.for_reply(res), "may_approve": _may_approve(current_user),
                "approval": _manual_approval(current_user, res),
                "duplicates": dups, "big_store_lines": mub.big_store_lines()}
    except Exception as e:
        logger.exception(f"[pend_alc] manual-check failed: {e}")
        raise HTTPException(500, str(e))


@router.post("/manual-upload")
def pend_alc_manual_upload(
    body: ManualUploadRequest,
    current_user: User = Depends(RequireAccess(PG_MANUAL, "CREATE")),
):
    """Insert manually-allocated rows (SOURCE=MANUAL) into ARS_PEND_ALC.

    Apply +1 delta to ARS_MSA_TOTAL/GEN_ART/VAR_ART and every active
    ARS_GRID_MJ* table for the affected (SRC_RDC, ARTICLE_NUMBER) keys —
    PEND_QTY goes up, FNL_Q goes down, GRID.PEND_ALC goes up. Same
    treatment whether rows came from the manual entry table or a bulk
    CSV upload.

    Multi-chunk uploads: the frontend slices large uploads into chunks and
    sends each chunk with the same session_id. Chunk 1 (is_first_chunk=True)
    creates the operations_log row; later chunks UPDATE the same row,
    accumulating rows_affected and qty_total. Result: one log entry per
    upload, one revert click to undo the whole thing.

    Stock + MAJ_CAT need check (2026-11-19, manual_pend_check): every chunk is
    checked again here under one app lock before anything is written. If any
    row fails, the chunk is refused whole (409, nothing written) with the
    failing rows; the page submits only rows its Check passed, so this only
    trips when stock / need changed in between. MAJ_CAT / GEN_ART_NUMBER / CLR
    are written from the product master.

    approve=True (2026-11-20, admin or the page action APPROVE, else 403): rows
    that fail ONLY the stock / MAJ_CAT need check are saved as they are, their
    REMARKS starting "APPROVED BY <user> (<reasons>)"; a row with a data error
    still refuses the chunk.
    """
    from app.services import manual_pend_check as mpc
    from app.services import manual_upload_batches as mub
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    if _manual_needs_request(current_user):
        raise HTTPException(409, {"detail": "Manual Entry goes through approval now (Settings › Approvals) — press "
                                            "Check, then Send for approval. Nothing was saved.", "approval": True})
    if body.approve and not _may_approve(current_user):
        raise HTTPException(403, "Only an admin, or a user given 'Approve without correction' on Manual Entry, "
                                 "may save rows that fail the stock / MAJ_CAT need check")
    who = getattr(current_user, "username", None) or "?"
    try:
        rows = [r.model_dump() for r in body.rows]
        # Request-level default type fills rows that didn't carry their own.
        if body.default_alloc_type:
            for r in rows:
                if not r.get("alloc_type"):
                    r["alloc_type"] = body.default_alloc_type
        article_rdc_pairs = [                       # rdc = dispatch WH
            {"rdc": r["src_rdc"], "article_number": r["article_number"]}
            for r in rows
        ]
        from app.services.pend_alc_service import log_operation_upsert
        # One session for the whole upload; an old client that sends none gets one here (as write_manual_pend_alc did).
        from app.core.ist_time import now_ist
        sid = (body.session_id or "").strip() or f"MANUAL-{now_ist():%Y%m%d}-{_uuid.uuid4().hex[:6]}"
        with _engine().connect() as conn:
            if not mpc.take_lock(conn):
                raise HTTPException(409, "Another manual upload is being saved — try again in a minute")
            try:
                # One upload at a time (hand-off B.4): the lease is this session's from its first batch to its last.
                holder = mub.take_lease(conn, sid, who, body.batch_count)
                if holder:
                    raise HTTPException(status_code=409, detail={
                        "detail": (f"{holder['username'] or 'Another user'} is uploading a manual file "
                                   f"(session {holder['session_id']}, started {holder['taken_at']}) — this "
                                   f"batch was not sent. Send the remaining batches when it ends (at most "
                                   f"{mub.LEASE_SEC // 60} minutes after its last batch)."),
                        "busy": holder})
                # A batch this session already saved is never written twice (hand-off B.1 / B.2).
                op = mub.session_op(conn, sid)
                if body.batch_no is not None and body.batch_no in mub.saved_batches(op):
                    return {"success": True, "already_saved": True, "inserted_rows": 0, "approved_rows": 0,
                            "session_id": sid, "batch_no": body.batch_no, "msa_adjusted": None,
                            "adjusted": None}
                chk = mpc.check_manual_rows(conn, rows)
                bad = [ln for ln in chk["lines"] if ln["status"] != "OK"
                       and not (body.approve and ln["can_approve"])]
                if bad:
                    what = ("have a data error to correct (the stock / need check can be approved, the data "
                            "can't)" if body.approve else "fail the stock / MAJ_CAT need check")
                    raise HTTPException(status_code=409, detail={
                        "detail": (f"{len(bad)} of {chk['rows']} row(s) {what} — nothing saved from this "
                                   f"batch. Press Check to see why."),
                        "error_rows": len(bad),
                        "lines":      bad[:200],
                    })
                if not body.allow_duplicate:            # same file sent twice? (hand-off B.3)
                    dups = mub.find_duplicates(conn, [
                        {**r, "st_cd": ln["st_cd"], "article_number": ln["article_number"]}
                        for r, ln in zip(rows, chk["lines"])], sid)
                    if dups["rows"]:
                        raise HTTPException(status_code=409, detail={
                            "detail": (f"{dups['rows']} of {len(rows)} line(s) equal an open manual line saved "
                                       f"today (same store, article, qty, type; session "
                                       f"{', '.join(dups['sessions'][:3])}) — nothing saved from this batch. "
                                       f"Send it again with 'upload again anyway' if it is meant."),
                            "duplicate": dups})
                approved = 0
                for r, ln in zip(rows, chk["lines"]):
                    r["article_number"] = ln["article_number"]
                    r["st_cd"]          = ln["st_cd"]
                    r["maj_cat"]        = ln["maj_cat"] or r.get("maj_cat")
                    r["gen_art_number"] = ln["gen_art_number"] or r.get("gen_art_number")
                    r["clr"]            = ln["clr"] or r.get("clr")
                    if ln["status"] != "OK":            # approved as it is (body.approve)
                        approved += 1
                        own = str(r.get("remarks") or "").strip()
                        r["remarks"] = (f"APPROVED BY {who} ({mpc.approve_note(ln['errors'])})"
                                        + (f": {own}" if own else ""))[:500]
                # M-2 / M-3 fix: write_manual_pend_alc now applies the MSA+grid
                # delta per-chunk, scoped to the rows it just inserted. The old
                # "deferred delta on is_last_chunk" path here is removed — it
                # mis-fired in two ways: (a) if the client crashed before sending
                # is_last_chunk=True, MSA stayed stale; (b) if the client sent
                # is_last_chunk=True twice (retry), the delta was applied over the
                # whole session each time, double-counting. is_first_chunk /
                # is_last_chunk are still accepted for backward compatibility but
                # no longer gate any MSA write.
                # Log per-chunk: chunk 1 INSERTs the ops_log row, chunks 2..N
                # UPDATE it (accumulating rows_affected + qty_total). Since
                # 2026-12-14 (hand-off B.6) the log is written in the same commit
                # as the rows, BEFORE the MSA / Grid adjustment, and the server
                # decides first or not (the session's open row exists or not).
                total_alloc = sum(float(r.get("alloc_qty") or 0) for r in rows)
                first = op is None
                logged = []

                def _log(inserted_ids):
                    log_operation_upsert(
                        conn,
                        op_type="MANUAL",
                        op_key=sid,
                        payload={
                            "session_id":        sid,
                            "inserted_ids":      inserted_ids,
                            "article_rdc_pairs": article_rdc_pairs,
                            "batches":           [body.batch_no] if body.batch_no is not None else [],
                        },
                        summary=(f"Manual upload {sid}"
                                 + (f" — approved without correction by {who}" if body.approve else "")),
                        rows_affected=len(inserted_ids),
                        qty_total=total_alloc,
                        created_by=getattr(current_user, "username", None),
                        is_first=first,
                        merge_payload_lists=None if first else ["batches"],
                    )
                    logged.append(1)

                res = write_manual_pend_alc(conn, rows, session_id=sid, on_saved=_log)
                if not logged and res.get("inserted"):     # a writer without the hook: log after, as before
                    _log(res.get("inserted_ids") or [])
                msa_adjusted = res.get("msa_adjusted")
                adjusted = mub.adjust_entry(msa_adjusted) if res.get("inserted") else None
                if adjusted and not adjusted["ok"]:
                    mub.record_adjust(conn, res["session_id"], body.batch_no, adjusted)
            except BaseException:
                try:                                # never let the lease commit below save a half-done batch
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                if body.is_last_chunk:              # saved or refused, the upload's last batch lets the next one in
                    mub.release_lease(conn, sid)
                mpc.release_lock(conn)
        logger.info(
            f"[pend_alc] manual-upload by {getattr(current_user,'username','?')}: "
            f"{res['inserted']} rows inserted ({approved} approved without correction), "
            f"session_id={res['session_id']}, "
            f"chunk(first={body.is_first_chunk}, last={body.is_last_chunk}), "
            f"delta_applied={bool(adjusted and adjusted['ok'])}"
        )
        return {
            "success":       True,
            "inserted_rows": res["inserted"],
            "approved_rows": approved,
            "session_id":    res["session_id"],
            "batch_no":      body.batch_no,
            "msa_adjusted":  msa_adjusted,
            "adjusted":      adjusted,           # {ok, skipped, error} — "MSA/Grid adjusted: yes / no"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


# ── Manual upload batches (2026-12-14, DEV hand-off A-extra: B.1 / B.2 / B.4 / B.5) ───────────────────────────
@router.get("/manual-upload/{session_id}/state")
def pend_alc_manual_upload_state(session_id: str,
                                 current_user: User = Depends(RequireAccess(PG_MANUAL, "CREATE"))):
    """What the server holds for an upload session: batches saved, rows, qty, batches whose MSA / Grid adjustment
    skipped a table. The page reads it after an error to tell Saved from Not sent, and before Send the remaining
    batches."""
    from app.services import manual_upload_batches as mub
    try:
        with _engine().connect() as conn:
            return {"success": True, **mub.session_state(conn, session_id)}
    except Exception as e:
        logger.exception(f"[pend_alc] manual upload state {session_id}: {e}")
        raise HTTPException(500, str(e))


@router.post("/manual-upload/{session_id}/reapply")
def pend_alc_manual_upload_reapply(session_id: str,
                                   current_user: User = Depends(RequireAccess(PG_MANUAL, "CREATE"))):
    """Re-apply the MSA / Grid adjustment after a batch skipped a table: re-seeds MSA PEND_QTY / FNL_Q and every
    grid's PEND_ALC from the open pending lines (the re-sync a revert runs) — exact, safe to press twice."""
    from app.services import manual_pend_check as mpc
    from app.services import manual_upload_batches as mub
    try:
        with _engine().connect() as conn:
            if not mpc.take_lock(conn):
                raise HTTPException(409, "A manual upload is being saved — try again in a minute")
            try:
                out = mub.reapply(conn, session_id)
            finally:
                mpc.release_lock(conn)
        logger.info(f"[pend_alc] manual re-apply {session_id} by "
                    f"{getattr(current_user, 'username', '?')}: ok={out['ok']}")
        return {"success": True, **out}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] manual re-apply {session_id}: {e}")
        raise HTTPException(500, str(e))


@router.post("/manual-upload/{session_id}/done")
def pend_alc_manual_upload_done(session_id: str,
                                current_user: User = Depends(RequireAccess(PG_MANUAL, "CREATE"))):
    """The page has sent (or stopped sending) this upload's batches: let the next upload in."""
    from app.services import manual_upload_batches as mub
    try:
        with _engine().connect() as conn:
            return {"success": True, "released": mub.release_lease(conn, session_id)}
    except Exception as e:
        logger.warning(f"[pend_alc] manual upload done {session_id}: {e}")
        return {"success": False, "released": False}


# ---------------------------------------------------------------------------
# Manual Entry approval requests (2026-12-11) — the requests themselves (submit, approve, return, reject,
# withdraw, resend, lists, mails) are the shared ones: /approvals/r/MANUAL_PEND/…. These add what is Manual
# Entry's own: the page's state, the check of a waiting request against today's stock / need, its rows as Excel.
# ---------------------------------------------------------------------------
@router.get("/manual-approval/state")
def pend_alc_manual_approval_state(current_user: User = Depends(RequireAccess(PG_MANUAL, "VIEW"))):
    """{on, admin, direct_upload, may_approve, waiting_for_me, mine_open} — the page's tabs and buttons."""
    from app.services.approvals import people as ap
    from app.services.approvals import requests as rq
    out = _manual_approval(current_user)
    out["may_approve"] = _may_approve(current_user)
    try:
        c = _manual_c()
        mobile = ap.mobile_key(getattr(current_user, "mobile_no", "") or "")
        roles = list(getattr(current_user, "role_codes", []) or [])
        with _engine().connect() as conn:
            ok = _manual_requests_exist(conn)          # approval never used yet: nothing to count, nothing made
            waiting = rq.list_requests(conn, c, current_user.username, roles, mobile, "approve",
                                       has_right=out["may_approve"]) if ok and out["may_approve"] else []
            mine = rq.list_requests(conn, c, current_user.username, roles, mobile, "mine") if ok else []
        out["waiting_for_me"] = len(waiting)
        out["mine_open"] = sum(1 for r in mine if r["STATUS"] in ("PARKED", "RETURNED"))
        out["mine_any"] = len(mine)
    except Exception as e:
        logger.warning(f"[pend_alc] manual approval counts: {e}")
        out["waiting_for_me"] = out["mine_open"] = out["mine_any"] = 0
    return {"success": True, **out}


def _manual_request_rows(req_id: int, user, scope):
    """(request, rows) of a Manual Entry request the user may see: its maker, an approver (admin or the APPROVE
    right) — only the MAJ_CATs of the user's data scope unless they made it. rows = [(written_at, row list)]."""
    from app.services.approvals import requests as rq
    from app.services.approvals.connectors.manual_pend import R_ROW
    c = _manual_conn()
    with _engine().connect() as conn:
        try:
            r = rq._req(conn, req_id, c)
        except ValueError as e:
            raise HTTPException(404, str(e))
        lines = rq._lines(conn, req_id)
    mine = str(r["CREATED_BY"]).lower() == str(user.username).lower()
    if not (mine or _may_approve(user)):
        raise HTTPException(403, f"REQ-{req_id}: only its maker and the Manual Entry approvers see its rows")
    if not mine and getattr(scope, "majcats", None) is not None:
        lines = [x for x in lines if scope.allows(majcat=x["ITEM"])]
        if not lines:
            raise HTTPException(403, f"REQ-{req_id}: nothing of it is in your data scope")
    rows = sorted(((x.get("WRITTEN_AT"), x.get("WRITTEN_BY"), x["ITEM"], rw)
                   for x in lines for rw in (x["DATA"].get("R") or [])), key=lambda t: int(t[3][R_ROW] or 0))
    return c, r, rows


def _recheck(rows) -> Dict:
    """Today's check of the rows not written yet: {row: line} (stock / need may have moved since the send)."""
    from app.services import manual_pend_check as mpc
    from app.services.approvals.connectors.manual_pend import as_payload_row
    todo = [rw for at, _, _, rw in rows if not at]
    if not todo:
        return {}
    with _engine().connect() as conn:
        res = mpc.check_manual_rows(conn, [as_payload_row(rw) for rw in todo])
    return {ln["row"]: ln for ln in res["lines"]}


@router.get("/manual-approval/{req_id}/recheck")
def pend_alc_manual_approval_recheck(req_id: int, current_user: User = Depends(RequireAccess(PG_MANUAL, "VIEW")),
                                     scope=Depends(get_data_scope)):
    """The rows of a request not written yet, checked against today's stock / MAJ_CAT need — what an approval would
    write now: OK, over the check (written as approved as they are) or a data error (the approval is refused)."""
    from app.services.approvals.connectors.manual_pend import R_QTY, reasons_text
    _, r, rows = _manual_request_rows(req_id, current_user, scope)
    now = _recheck(rows)
    by_mc: Dict[str, Dict] = {}
    tot = {"ROWS": 0, "QTY": 0.0, "OK_ROWS": 0, "OK_QTY": 0.0, "OVER_ROWS": 0, "OVER_QTY": 0.0, "FIX_ROWS": 0,
           "FIX_QTY": 0.0, "WRITTEN_ROWS": 0}
    reasons: Dict[str, int] = {}
    for at, _, mc, rw in rows:
        if at:
            tot["WRITTEN_ROWS"] += 1
            continue
        ln = now.get(rw[0]) or {}
        q = float(rw[R_QTY] or 0)
        k = "OK" if ln.get("status") == "OK" else "OVER" if ln.get("can_approve") else "FIX"
        m = by_mc.setdefault(mc, {"MAJ_CAT": mc, "ROWS": 0, "QTY": 0.0, "OK_ROWS": 0, "OK_QTY": 0.0, "OVER_ROWS": 0,
                                  "OVER_QTY": 0.0, "FIX_ROWS": 0, "FIX_QTY": 0.0, "WHY": {}})
        for d in (tot, m):
            d["ROWS"] += 1
            d["QTY"] += q
            d[f"{k}_ROWS"] += 1
            d[f"{k}_QTY"] = d.get(f"{k}_QTY", 0.0) + q
        for e in ln.get("errors") or []:
            reasons[e] = reasons.get(e, 0) + 1
            m["WHY"][e] = m["WHY"].get(e, 0) + 1
    out_mc = [{**{k: v for k, v in m.items() if k != "WHY"}, "WHY": reasons_text(m["WHY"])} for m in by_mc.values()]
    return {"success": True, "req_id": req_id, "status": r["STATUS"], **tot, "WHY": reasons_text(reasons, 5),
            "by_maj_cat": sorted(out_mc, key=lambda x: (-x["OVER_ROWS"] - x["FIX_ROWS"], x["MAJ_CAT"]))}


@router.get("/manual-approval/{req_id}/rows.xlsx")
def pend_alc_manual_approval_rows(req_id: int, current_user: User = Depends(RequireAccess(PG_MANUAL, "VIEW")),
                                  scope=Depends(get_data_scope)):
    """Every row of a request (its maker, or an approver: their data scope) as Excel — the row as sent, the check
    at the send, and for rows not written yet the check against today's stock / need."""
    from openpyxl import Workbook
    from app.services.approvals.connectors.manual_pend import (R_ART, R_QTY, R_RMK, R_ROW, R_SRC, R_ST, R_TYPE,
                                                               R_WHY)
    from app.core.ist_time import now_ist
    _, r, rows = _manual_request_rows(req_id, current_user, scope)
    now = _recheck(rows)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(f"REQ-{req_id}")
    ws.append(["ROW", "SRC_RDC", "ST_CD", "Article_Number", "MAJ_CAT", "Alloc_Type", "Alloc_Qty", "Remarks",
               "CHECK_AT_SEND", "STATE", "CHECK_NOW", "WHY_NOW"])
    for at, by, mc, rw in rows:
        why = str(rw[R_WHY] or "")
        ln = now.get(rw[R_ROW]) or {}
        state = f"WRITTEN {str(at)[:16]} by {by}" if at else r["STATUS"]
        ck = "" if at else ("OK" if ln.get("status") == "OK" else "OVER THE CHECK (approvable)" if ln.get("can_approve")
                            else "DATA ERROR" if ln else "")
        ws.append([rw[R_ROW], rw[R_SRC], rw[R_ST], rw[R_ART], mc, rw[R_TYPE], rw[R_QTY], rw[R_RMK],
                   "OK" if not why else why.split("|", 1)[-1], state, ck, ln.get("error_text") or ""])
    buf = io.BytesIO()
    wb.save(buf)
    name = f"Manual_Entry_REQ-{req_id}_{now_ist().strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------------------
# POST /pend-alc/close-rows  — adhoc cancel
# ---------------------------------------------------------------------------
class CloseRow(BaseModel):
    # Dispatch warehouse (SRC_RDC) of the pending rows to close. `rdc` is the
    # older name for the same value.
    rdc:            Optional[str] = None
    src_rdc:        Optional[str] = None
    article_number: str
    st_cd:          Optional[str] = None
    reason:         Optional[str] = None
    # The approve session whose pending is cancelled — REQUIRED since
    # 2026-11-26 (Optional here only so a missing one comes back as the same
    # plain 400 as a file: normalise_adhoc_close_rows). QTY (2026-11-19):
    # only this many pieces (blank = all pending; more than pending = the
    # rest is ignored).
    session_id:     Optional[str] = None
    qty:            Optional[Union[float, str]] = None

    @model_validator(mode="after")
    def _v_dispatch_rdc(self):
        wh = (self.src_rdc or self.rdc or "").strip()
        if not wh:
            raise ValueError("src_rdc (dispatch warehouse) is required")
        self.src_rdc = self.rdc = wh
        return self


class CloseRowsRequest(BaseModel):
    rows:   List[CloseRow]
    reason: Optional[str] = None  # global reason if not set per-row
    # A-1 fix: blank ST_CD in the input means "close every store for this
    # (RDC, ARTICLE)" — silently nukes whole articles if a user uploads a
    # spreadsheet with the ST_CD column accidentally empty. Require explicit
    # confirmation; otherwise the API rejects with 400 + the offending keys.
    confirm_close_all_stores: Optional[bool] = False
    # Check only: work out what would close / be cut and return it, write nothing.
    dry_run: Optional[bool] = False


def _adhoc_input_400(errors: List[str]) -> HTTPException:
    head = "; ".join(errors[:10])
    more = f" (+{len(errors) - 10} more)" if len(errors) > 10 else ""
    return HTTPException(400, f"Adhoc close not applied — {head}{more}")


def _adhoc_wildcard_guard(rows: List[Dict], confirmed: bool, where: str) -> None:
    """A-1 fix: refuse blank-ST_CD wildcard unless the caller confirms. A blank
    ST_CD closes EVERY store for the (SRC_RDC, ARTICLE) — right for a
    deliberate sweep, a footgun for a column left empty by accident."""
    wildcard_rows = [
        {"rdc": r["rdc"], "article_number": r["article_number"]}
        for r in rows
        if not (r.get("st_cd") or "").strip()
    ]
    if wildcard_rows and not confirmed:
        raise HTTPException(
            status_code=400,
            detail={
                "detail": (
                    "Some rows have blank ST_CD (would close ALL stores for "
                    "the RDC+ARTICLE). Set confirm_close_all_stores=true if "
                    "intentional."
                ),
                "wildcard_rows":  wildcard_rows[:50],  # cap for response size
                "wildcard_count": len(wildcard_rows),
            },
        )
    if wildcard_rows:
        logger.warning(f"Adhoc close{where}: explicit wildcard for "
                       f"{len(wildcard_rows)} (rdc, article) keys")


_ADHOC_LINES_MAX = 2000   # per-line results sent back to the page


def _sessions_text(sessions: List[str], top: int = 3) -> str:
    """'session S1, S2, S3 (+4 more)' for the operations log summary."""
    if not sessions:
        return ""
    head = ", ".join(sessions[:top])
    more = f" (+{len(sessions) - top} more)" if len(sessions) > top else ""
    return f" from session{'s' if len(sessions) > 1 else ''} {head}{more}"


def _join_reason(remarks: Optional[str], row_reason: Optional[str]) -> str:
    """The remarks asked at the confirmation (for every row) + a row's own reason after them
    (2026-11-25: a row's REASON used to replace the remarks, so they were lost on those rows)."""
    a, b = (remarks or "").strip(), (row_reason or "").strip()
    if a and b and b.upper() != a.upper():
        return f"{a} - {b}"[:400]
    return (a or b)[:400]


def _run_adhoc_close(rows: List[Dict], summary_reason: str, username: Optional[str],
                     dry_run: bool, label: str) -> Dict:
    """Apply (or check) the close, log it, and shape the answer for the page."""
    op_key = None if dry_run else _uuid.uuid4().hex[:12]
    with _engine().connect() as conn:
        res = apply_adhoc_close(conn, rows, reason=summary_reason,
                                created_by=username, dry_run=dry_run)
        if not dry_run:
            log_operation(
                conn,
                op_type="ADHOC_CLOSE",
                op_key=op_key,
                payload={
                    "reason":          summary_reason,
                    "sessions":        res["sessions"],
                    "input_keys":      rows,
                    "lines":           res["lines"][:_ADHOC_LINES_MAX],
                    "pend_updates":    res["pend_updates"],
                    "history_updates": res["history_updates"],
                },
                summary=(
                    f"Adhoc close {op_key}{label}: {len(rows)} key(s)"
                    f"{_sessions_text(res['sessions'])}, "
                    f"{res['rows_closed']} pend rows closed"
                    + (f", {res['rows_cut']} cut" if res["rows_cut"] else "")
                    + f", {res['qty_cancelled']:g} pcs cancelled"
                    + (f" ({res['extra_ignored']:g} extra ignored)" if res["extra_ignored"] else "")
                    + f", {res['touched_history']} BDC history rows cancelled"
                    + (f" — {summary_reason}" if summary_reason else "")
                ),
                rows_affected=res["touched_pend"],
                qty_total=res["qty_cancelled"],
                created_by=username,
            )
    lines = res["lines"]
    return {
        "success":                True,
        "dry_run":                bool(dry_run),
        "op_key":                 op_key,
        "input_keys":             len(rows),
        "lines_total":            len(lines),
        "lines":                  lines[:_ADHOC_LINES_MAX],
        "line_rows":              res["line_rows"],    # the pending rows each line takes
        "pend_rows_touched":      res["touched_pend"],
        "pend_rows_closed":       res["rows_closed"],
        "pend_rows_cut":          res["rows_cut"],
        "qty_asked":              res["qty_asked"],
        "qty_cancelled":          res["qty_cancelled"],
        "extra_ignored":          res["extra_ignored"],
        "lines_nothing_pending":  res["lines_nothing_pending"],
        "lines_not_in_session":   res["lines_not_in_session"],
        "sessions":               res["sessions"],
        "history_rows_cancelled": res["touched_history"],
    }


@router.post("/close-rows")
def pend_alc_close_rows(
    body: CloseRowsRequest,
    current_user: User = Depends(RequireAccess(PG_ADHOC, "DELETE")),
):
    """Adhoc-close PEND_ALC rows + cancel their open BDC history.

    Use when a BDC line was generated but should not ship — typical case
    is the bot issuing a BDC for an article that has no MSA stock. Per row
    (SRC_RDC, ST_CD, ARTICLE), optionally narrowed by SESSION_ID (only that
    session's pending) and QTY (only that many pieces, oldest pending first;
    more than pending = the extra is ignored):
      - open PEND_ALC rows whose whole pending goes are closed (IS_CLOSED=1,
        REMARKS `ADHOC: <reason>`); the row where a QTY runs out keeps the
        rest, its ALLOC_QTY cut (REMARKS `ADHOC CUT <n> OF <pending>: …`)
      - still-OPEN BDC_HISTORY rows of a key with nothing left pending flip
        to STATUS='CANCELLED', releasing the in-flight predicate so a
        corrected re-BDC can flow; a key that keeps pending keeps its BDC.
    `dry_run=true` returns the same per-row result without writing.
    Operation is logged to ARS_PEND_ALC_OPERATIONS (OP_TYPE='ADHOC_CLOSE')
    so it's revertable from the same UI as BDC / DO reverts.
    """
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    rows = []
    for r in body.rows:
        per_row_reason = _join_reason(body.reason, r.reason)
        rows.append({
            "rdc":            r.src_rdc,
            "st_cd":          r.st_cd,
            "article_number": r.article_number,
            "session_id":     (r.session_id or "").strip() or None,
            "qty":            r.qty,
            "reason":         per_row_reason,
        })
    _, errors = normalise_adhoc_close_rows(rows)
    if errors:
        raise _adhoc_input_400(errors)
    if not body.dry_run:
        _adhoc_wildcard_guard(rows, bool(body.confirm_close_all_stores), "")

    # One log entry per call; use the global reason if every per-row reason
    # is blank, else first-non-blank as the audit summary.
    summary_reason = (
        (body.reason or "").strip()
        or next((r["reason"] for r in rows if r["reason"]), "")
    )
    username = getattr(current_user, "username", None)
    try:
        return _run_adhoc_close(rows, summary_reason, username, bool(body.dry_run), "")
    except AdhocCloseInputError as e:
        raise _adhoc_input_400(e.errors)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] close-rows failed: {e}")
        raise HTTPException(500, str(e))


def _first_col(cols, *names) -> Optional[str]:
    return next((n for n in names if n in cols), None)


def _adhoc_file_rows(file: UploadFile, reason: Optional[str]) -> List[Dict]:
    """The rows of an Adhoc Close CSV / Excel file (first sheet): SRC_RDC (or
    RDC), ARTICLE_NUMBER, ST_CD, SESSION_ID (or SESSION), QTY (or CLOSE_QTY /
    CANCEL_QTY), REASON; other columns are ignored. `row_no` = the file's row."""
    content = file.file.read()
    if not content:
        raise HTTPException(400, "File is empty")
    lower = (file.filename or "").lower()
    if lower.endswith(".csv"):
        df = pd.read_csv(io.BytesIO(content), dtype=str)
    elif lower.endswith((".xlsx", ".xls")):
        df = pd.read_excel(io.BytesIO(content), dtype=str)
    else:
        raise HTTPException(400, "Unsupported file — use CSV or Excel")
    if df.empty:
        raise HTTPException(400, "File contains no data rows")
    # Empty cells in mixed columns come back as NaN (a truthy float, str(NaN)=='nan')
    # which would silently poison the SQL match. Force every cell to a real string.
    df = df.fillna("")
    # Normalise column names (uppercase, strip, spaces → _)
    df.columns = [str(c).strip().upper().replace(" ", "_") for c in df.columns]
    wh_col = "SRC_RDC" if "SRC_RDC" in df.columns else "RDC"
    if wh_col not in df.columns or "ARTICLE_NUMBER" not in df.columns:
        raise HTTPException(400, "Missing required columns: SRC_RDC, ARTICLE_NUMBER")
    sid_col = _first_col(df.columns, "SESSION_ID", "SESSION")
    qty_col = _first_col(df.columns, "QTY", "CLOSE_QTY", "CANCEL_QTY")
    global_reason = (reason or "").strip()
    rows = []
    for idx, row in df.iterrows():
        rdc = str(row.get(wh_col) or "").strip()
        art = str(row.get("ARTICLE_NUMBER") or "").strip().split(".")[0]
        if not rdc or not art:
            continue
        st = str(row.get("ST_CD") or "").strip() if "ST_CD" in df.columns else ""
        per_row_reason = str(row.get("REASON") or "").strip() if "REASON" in df.columns else ""
        rows.append({
            "rdc":            rdc,
            "st_cd":          st or None,
            "article_number": art,
            "session_id":     (str(row.get(sid_col) or "").strip() or None) if sid_col else None,
            "qty":            (str(row.get(qty_col) or "").strip() or None) if qty_col else None,
            "reason":         _join_reason(global_reason, per_row_reason),
            "row_no":         int(idx) + 2,       # the file's row (header = row 1)
        })
    if not rows:
        raise HTTPException(400, "No valid rows after parsing")
    return rows


@router.post("/close-rows-file")
def pend_alc_close_rows_file(                    # a plain def: runs on a worker thread (2026-11-11; was async def)
    file: UploadFile = File(..., description="CSV/Excel with SRC_RDC (or RDC), ARTICLE_NUMBER, SESSION_ID, [ST_CD], [QTY], [REASON]"),
    reason: Optional[str] = None,
    confirm_close_all_stores: bool = False,
    dry_run: bool = False,
    current_user: User = Depends(RequireAccess(PG_ADHOC, "DELETE")),
):
    """Bulk adhoc-close from a CSV / Excel file.

    Required columns:  SRC_RDC (dispatch warehouse; `RDC` accepted as the
                       older name), ARTICLE_NUMBER, SESSION_ID (or SESSION) —
                       a value on every row since 2026-11-26
    Optional columns:  ST_CD, QTY (or CLOSE_QTY / CANCEL_QTY), REASON — same
                       meaning as /close-rows.
    Top-level `reason` query param applies to rows that don't carry their own.
    `dry_run=true` checks the file and writes nothing.

    A-1 guard: rows with blank ST_CD close EVERY store for (RDC, ARTICLE) of
    the row's session. Set `confirm_close_all_stores=true` to opt-in;
    otherwise the request is rejected with 400.
    """
    try:
        rows = _adhoc_file_rows(file, reason)
        _, errors = normalise_adhoc_close_rows(rows)
        if errors:
            raise _adhoc_input_400(errors)
        if not dry_run:
            _adhoc_wildcard_guard(rows, confirm_close_all_stores, f" (file {file.filename})")

        global_reason = (reason or "").strip()
        summary_reason = global_reason or next((r["reason"] for r in rows if r["reason"]), "")
        username = getattr(current_user, "username", None)
        try:
            return _run_adhoc_close(rows, summary_reason, username, dry_run,
                                    f" (file {file.filename})")
        except AdhocCloseInputError as e:
            raise _adhoc_input_400(e.errors)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] close-rows-file failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# Fill sessions (2026-11-26) — SESSION_ID is required on every adhoc close
# row; these turn rows without one into one row per session that has open
# pending for the key (a QTY shared out oldest session first). Read only.
# ---------------------------------------------------------------------------
_FILL_NOTE_COLS = {"PENDING_IN_SESSION": "pending", "SESSION_APPROVED_IST": "approved_at",
                   "SOURCE": "source", "FROM_ROW": "row"}
_FILL_NOTHING_COLS = {"FROM_ROW": "row", "SRC_RDC": "src_rdc", "ST_CD": "st_cd",
                      "ARTICLE_NUMBER": "article_number", "QTY": "qty", "REASON": "reason"}


class FillSessionsRequest(BaseModel):
    rows:   List[CloseRow]
    reason: Optional[str] = None


@router.post("/close-rows/fill-sessions")
def pend_alc_close_rows_fill_sessions(
    body: FillSessionsRequest,
    current_user: User = Depends(RequireAccess(PG_ADHOC, "DELETE")),
):
    """Typed rows → the same rows with SESSION_ID filled (one row per session
    with pending); rows that name a session are kept. Read only."""
    if not body.rows:
        raise HTTPException(400, "No rows provided")
    rows = [{"rdc": r.src_rdc, "st_cd": r.st_cd, "article_number": r.article_number,
             "session_id": (r.session_id or "").strip() or None, "qty": r.qty,
             "reason": _join_reason(body.reason, r.reason)} for r in body.rows]
    try:
        with _engine().connect() as conn:
            return {"success": True, **fill_adhoc_sessions(conn, rows)}
    except AdhocCloseInputError as e:
        raise _adhoc_input_400(e.errors)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] close-rows/fill-sessions failed: {e}")
        raise HTTPException(500, str(e))


@router.post("/close-rows-file/fill-sessions")
def pend_alc_close_rows_file_fill_sessions(        # plain def: worker thread
    file: UploadFile = File(..., description="An Adhoc Close CSV / Excel, SESSION_ID may be blank"),
    reason: Optional[str] = None,
    current_user: User = Depends(RequireAccess(PG_ADHOC, "DELETE")),
):
    """An Adhoc Close file → the same file as Excel with SESSION_ID filled:
    sheet AdhocClose = ready to upload (notes after REASON are ignored by the
    upload), sheet 'Nothing pending' = rows whose key has no open pending."""
    try:
        rows = _adhoc_file_rows(file, reason)
        with _engine().connect() as conn:
            res = fill_adhoc_sessions(conn, rows)
        data = adhoc_close_xlsx(
            res["rows"], _FILL_NOTE_COLS,
            {"Nothing pending": (res["nothing_pending"], _FILL_NOTHING_COLS)})
        stem = (file.filename or "adhoc_close").rsplit(".", 1)[0][:60]
        summary = {k: res[k] for k in ("rows_in", "rows_kept", "rows_filled", "extra_ignored")}
        summary.update(rows_out=len(res["rows"]), nothing_pending=len(res["nothing_pending"]))
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{stem}_sessions.xlsx"',
                     "X-Fill-Summary": json.dumps(summary),
                     "Access-Control-Expose-Headers": "X-Fill-Summary, Content-Disposition"})
    except AdhocCloseInputError as e:
        raise _adhoc_input_400(e.errors)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] close-rows-file/fill-sessions failed: {e}")
        raise HTTPException(500, str(e))



# ---------------------------------------------------------------------------
# GET /pend-alc/reco
# ---------------------------------------------------------------------------
# BDC UNCONF of a row = what is in an OPEN BDC line for it, no DO yet (user 2026-12-01: the summary
# said 5.28 L in BDC while the last BDCs were 5.24 L; "some of cancelled BDC … unconfirmed").
# Generate BDC stamps BDC_QTY = the row's PEND_QTY at that BDC (stamp_bdc_qty), while DO_QTY counts
# every DO the row ever had — so the old "BDC − DO" was wrong both ways: a line SAP cancelled (DO
# upload with 0), adhoc-closed or hand-closed kept its stamp and still showed as unconfirmed, and a
# row that had a part-DO before showed too little. A DO on an open line makes it CONFIRMED /
# CLOSED_PARTIAL at once, so an OPEN line has no DO yet and its row's stamp is exactly in flight.
# B = the row's latest BDC line (_RECO_BDC_JOIN).
_BDC_UNCONF_SQL = "(CASE WHEN B.STATUS = 'OPEN' AND P.BDC_QTY > 0 THEN P.BDC_QTY ELSE 0 END)"

# Sortable + filterable columns. Maps frontend column key → SQL column.
# Anything not in this map is rejected — keeps the query safe.
_RECO_SORTABLE = {
    "id":              "P.ID",
    "session_id":      "P.SESSION_ID",
    "rdc":             "P.RDC",
    "src_rdc":         _P_SRC,
    "st_cd":           "P.ST_CD",
    "article_number":  "P.ARTICLE_NUMBER",
    "maj_cat":         "P.MAJ_CAT",
    "gen_art_number":  "P.GEN_ART_NUMBER",
    "clr":             "P.CLR",
    "alloc_mode":      "P.ALLOC_MODE",
    "source":          "P.SOURCE",
    "alloc_qty":       "P.ALLOC_QTY",
    "bdc_qty":         "P.BDC_QTY",
    "do_qty":          "P.DO_QTY",
    "pend_qty":        "P.PEND_QTY",
    "bdc_unconfirmed": _BDC_UNCONF_SQL,
    "approved_at":     "P.APPROVED_AT",
    "last_bdc_at":     "P.LAST_BDC_AT",
    "do_number":       "P.DO_NUMBER",
    "is_closed":       "P.IS_CLOSED",
    "aging_days":      "DATEDIFF(day, P.APPROVED_AT, GETDATE())",
    "alloc_type":      "P.ALLOC_TYPE",
    "bdc_alloc_no":    "B.ALLOCATION_NUMBER",
    "bdc_status":      "B.STATUS",
    "do_received":     "B.DO_RECEIVED",
}


def _parse_csv_filter(s: Optional[str]) -> List[str]:
    if not s: return []
    return [v.strip() for v in s.split(",") if v.strip()]


# MODE / SOURCE as the Reconciliation summary tables group them (blank = AUTO), so a summary
# key clicked into the page filter finds exactly the rows its ROWS count says.
_P_MODE_K = "ISNULL(NULLIF(P.ALLOC_MODE, ''), 'AUTO')"
_P_SOURCE_K = "ISNULL(NULLIF(P.SOURCE, ''), 'AUTO')"
_AGING_BAND_SQL = """CASE WHEN DATEDIFF(day, P.APPROVED_AT, GETDATE()) <= 7  THEN '0-7d'
                          WHEN DATEDIFF(day, P.APPROVED_AT, GETDATE()) <= 30 THEN '8-30d'
                          WHEN DATEDIFF(day, P.APPROVED_AT, GETDATE()) <= 60 THEN '31-60d'
                          ELSE '60d+' END"""
# the latest BDC history row of each pending row (SRC_RDC, ST_CD, ARTICLE) as B
_RECO_BDC_JOIN = f"""
        OUTER APPLY (
            SELECT TOP 1 H.ALLOCATION_NUMBER, H.STATUS, H.DO_RECEIVED, H.BDC_DATE
            FROM {BDC_HISTORY_TABLE} H
            WHERE {_H_SRC} = {_P_SRC}
              AND ISNULL(H.ST_CD,'') = ISNULL(P.ST_CD,'')
              AND H.ARTICLE_NUMBER = P.ARTICLE_NUMBER
            ORDER BY H.BDC_DATE DESC, H.ID DESC
        ) B
        """


def _reco_conds(params: dict, *, date_from=None, date_to=None, maj_cat=None, alloc_mode=None,
                source=None, alloc_type=None, closed=None, session_id=None, rdc_csv=None,
                src_rdc_csv=None, f_st_cd=None, f_maj_cat=None, f_alloc_mode=None, f_source=None,
                q_article=None, f_aging_band=None, f_bdc_status=None) -> List[str]:
    """Reconciliation's page-level filters (filter bar, tiles, summary-table clicks) as SQL on
    P (ARS_PEND_ALC) and B (_RECO_BDC_JOIN) — one place for /reco, /reco-rows and /reco-export."""
    conds = ["1=1"]
    if date_from:
        conds.append("P.APPROVED_AT >= :df"); params["df"] = date_from
    if date_to:
        conds.append("P.APPROVED_AT < DATEADD(day,1,:dt)"); params["dt"] = date_to
    if maj_cat:
        conds.append("P.MAJ_CAT = :mc"); params["mc"] = maj_cat
    if alloc_mode:
        conds.append(f"{_P_MODE_K} = :am"); params["am"] = alloc_mode
    if source:
        conds.append(f"{_P_SOURCE_K} = :src"); params["src"] = source
    if closed is not None:
        conds.append("P.IS_CLOSED = :cl"); params["cl"] = 1 if closed else 0
    if session_id:
        conds.append("P.SESSION_ID = :sid"); params["sid"] = session_id
    at_pred = _alloc_type_pred(alloc_type, params)
    if at_pred:
        conds.append(at_pred)

    def _multi(col: str, csv: Optional[str], prefix: str):
        vals = _parse_csv_filter(csv)
        if not vals:
            return
        conds.append(f"{col} IN ({','.join(f':{prefix}{i}' for i in range(len(vals)))})")
        for i, v in enumerate(vals):
            params[f"{prefix}{i}"] = v
    _multi("P.RDC", rdc_csv, "frdc")
    _multi(_P_SRC, src_rdc_csv, "fsrcr")
    _multi("ISNULL(P.ST_CD,'')", f_st_cd, "fst")
    _multi("P.MAJ_CAT", f_maj_cat, "fmc")
    _multi(_P_MODE_K, f_alloc_mode, "fam")
    _multi(_P_SOURCE_K, f_source, "fsrc")
    if q_article:
        conds.append("P.ARTICLE_NUMBER LIKE :qart"); params["qart"] = f"%{q_article}%"
    aging_vals = _parse_csv_filter(f_aging_band)
    if aging_vals:
        for i, v in enumerate(aging_vals):
            params[f"fage{i}"] = v
        conds.append(f"({_AGING_BAND_SQL}) IN ({','.join(f':fage{i}' for i in range(len(aging_vals)))})")
    # BDC status (NEVER_SENT = no BDC history row)
    bst = _parse_csv_filter(f_bdc_status)
    if bst:
        real = [v for v in bst if v != "NEVER_SENT"]
        parts = []
        if real:
            parts.append(f"B.STATUS IN ({','.join(f':fbst{i}' for i in range(len(real)))})")
            for i, v in enumerate(real):
                params[f"fbst{i}"] = v
        if "NEVER_SENT" in bst:
            parts.append("B.STATUS IS NULL")
        conds.append("(" + " OR ".join(parts) + ")")
    return conds


# The detail table's rows (GhTable server mode, Table Standard 10.1): what each row shows, read once
# into #reco_rows; filters / search / sort / value lists then run on it (_RECO_ROW_COLS).
_RECO_ROW_SELECT = f"""
    CAST(P.ID AS BIGINT) AS id, P.SESSION_ID AS session_id, {_P_SRC} AS src_rdc, P.RDC AS rdc,
    ISNULL(P.ST_CD, '') AS st_cd, P.ARTICLE_NUMBER AS article_number, P.MAJ_CAT AS maj_cat,
    P.GEN_ART_NUMBER AS gen_art_number, P.CLR AS clr,
    {_P_MODE_K} AS alloc_mode,
    CASE WHEN ISNULL(P.ALLOC_TYPE, '') = '' THEN 'LEGACY' ELSE UPPER(P.ALLOC_TYPE) END AS alloc_type,
    {_P_SOURCE_K} AS source,
    P.ALLOC_QTY AS alloc_qty, P.BDC_QTY AS bdc_qty, P.DO_QTY AS do_qty, P.PEND_QTY AS pend_qty,
    {_BDC_UNCONF_SQL} AS bdc_unconfirmed,
    B.ALLOCATION_NUMBER AS bdc_alloc_no, ISNULL(B.STATUS, 'NEVER_SENT') AS bdc_status,
    B.DO_RECEIVED AS do_received, B.BDC_DATE AS bdc_date,
    DATEDIFF(day, P.APPROVED_AT, GETDATE()) AS aging_days, {_AGING_BAND_SQL} AS aging_band,
    P.DO_NUMBER AS do_number, P.APPROVED_AT AS approved_at, P.LAST_BDC_AT AS last_bdc_at,
    P.DO_UPLOADED_AT AS do_uploaded_at,
    CASE WHEN P.IS_CLOSED = 1 THEN 'CLOSED' ELSE 'OPEN' END AS status, P.REMARKS AS remarks"""
_RECO_ROW_COLS = {
    "src_rdc": ("r.src_rdc", "text"), "rdc": ("r.rdc", "text"), "st_cd": ("r.st_cd", "text"),
    "article_number": ("r.article_number", "text"), "maj_cat": ("r.maj_cat", "text"),
    "gen_art_number": ("r.gen_art_number", "text"), "clr": ("r.clr", "text"),
    "alloc_mode": ("r.alloc_mode", "text"), "alloc_type": ("r.alloc_type", "text"),
    "source": ("r.source", "text"),
    "alloc_qty": ("r.alloc_qty", "num"), "bdc_qty": ("r.bdc_qty", "num"),
    "bdc_unconfirmed": ("r.bdc_unconfirmed", "num"), "do_qty": ("r.do_qty", "num"),
    "pend_qty": ("r.pend_qty", "num"),
    "bdc_alloc_no": ("r.bdc_alloc_no", "text"), "bdc_status": ("r.bdc_status", "text"),
    "do_received": ("r.do_received", "num"), "aging_band": ("r.aging_band", "text"),
    "aging_days": ("r.aging_days", "num"), "do_number": ("r.do_number", "text"),
    "approved_at": ("r.approved_at", "date"), "status": ("r.status", "text"),
    "session_id": ("r.session_id", "text"), "remarks": ("r.remarks", "text"),
}
# columns whose filter lists values from the server (dates filter by sort; remarks are free text)
_RECO_LIST_COLS = tuple(k for k, (_, kind) in _RECO_ROW_COLS.items() if kind != "date" and k != "remarks")
_RECO_SUM_COLS = ("alloc_qty", "bdc_qty", "bdc_unconfirmed", "do_qty", "pend_qty", "do_received")
RECO_ROWS_MAX = 5000       # rows sent; filters, search, sort and totals cover every row
RECO_LIST_CAP = 1000       # values listed per column (most rows first); typing still searches all


def _reco_row_filters(cols: Optional[str], q: Optional[str], params: dict):
    """The table's column filters (JSON {column: GhTable filter}) and search as SQL on r."""
    from app.services.pend_alc_trend import _col_filter_sql, _search_sql
    try:
        col_filters = json.loads(cols) if cols else {}
        if not isinstance(col_filters, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "cols must be a JSON object of column filters")
    conds = {}
    for k, f in col_filters.items():
        c = _col_filter_sql(k, f, params, _RECO_ROW_COLS) if k in _RECO_ROW_COLS else None
        if c:
            conds[k] = c
    search = _search_sql(q or "", params, _RECO_ROW_COLS)
    return conds, search


def _reco_row_order(sort_key: Optional[str], sort_dir: Optional[str]) -> str:
    """ORDER BY for the rows (blanks last either way, then the row ID)."""
    k = sort_key if sort_key in _RECO_ROW_COLS else "approved_at"
    expr, kind = _RECO_ROW_COLS["aging_days" if k == "aging_band" else k]   # bands sort by their days
    d = "ASC" if str(sort_dir).lower() == "asc" else "DESC"
    blank = f"CASE WHEN ISNULL({expr}, N'') = N'' THEN 1 ELSE 0 END" if kind == "text" \
        else f"CASE WHEN {expr} IS NULL THEN 1 ELSE 0 END"
    return f"ORDER BY {blank}, {expr} {d}, r.id"


@router.get("/reco")
def pend_alc_reco(
    date_from:   Optional[str]  = Query(None),
    date_to:     Optional[str]  = Query(None),
    # rdc = the store's own warehouse, src_rdc = the dispatch warehouse;
    # both accept CSV ('DH24,DW01') because the DataGrid column filters send
    # them under these keys.
    rdc:         Optional[str]  = Query(None),
    src_rdc:     Optional[str]  = Query(None),
    maj_cat:     Optional[str]  = Query(None),
    alloc_mode:  Optional[str]  = Query(None),
    source:      Optional[str]  = Query(None),
    alloc_type:  Optional[str]  = Query(
        None, description="FRESH | GRT | LEGACY (NULL/'' rows)"),
    closed:      Optional[bool] = Query(None),
    session_id:  Optional[str]  = Query(None),
    # Pagination
    page:        int            = Query(1,   ge=1),
    page_size:   int            = Query(100, ge=1, le=10000),
    # Sort
    sort_by:     Optional[str]  = Query(None,
        description="Column key from _RECO_SORTABLE (e.g. 'pend_qty')"),
    sort_dir:    str            = Query("desc", pattern="^(asc|desc)$"),
    # Per-column multi-value filters (CSV: 'DH24,DW01')
    f_rdc:        Optional[str] = Query(None),
    f_src_rdc:    Optional[str] = Query(None),
    f_st_cd:      Optional[str] = Query(None),
    f_maj_cat:    Optional[str] = Query(None),
    f_alloc_mode: Optional[str] = Query(None),
    f_source:     Optional[str] = Query(None),
    f_bdc_status: Optional[str] = Query(None,
        description="OPEN, PARTIAL, CONFIRMED, NEVER_SENT (csv)"),
    f_aging_band: Optional[str] = Query(None),
    # Free-text contains-match
    q_article:    Optional[str] = Query(None),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Paged reco view with sort, per-column filter, and BDC history join,
    limited to the user's data scope.

    Each row is enriched with the latest open BDC's ALLOCATION_NUMBER, STATUS,
    and DO_RECEIVED. If no BDC exists for the (SRC_RDC, ST_CD, ARTICLE) those
    columns are null and BDC_STATUS reads 'NEVER_SENT'.
    """
    try:
        params: dict = {}
        filters = _reco_conds(
            params, date_from=date_from, date_to=date_to, maj_cat=maj_cat, alloc_mode=alloc_mode,
            source=source, alloc_type=alloc_type, closed=closed, session_id=session_id,
            rdc_csv=f_rdc or rdc, src_rdc_csv=f_src_rdc or src_rdc, f_st_cd=f_st_cd,
            f_maj_cat=f_maj_cat, f_alloc_mode=f_alloc_mode, f_source=f_source, q_article=q_article,
            f_aging_band=f_aging_band, f_bdc_status=f_bdc_status)
        where = "WHERE " + " AND ".join(filters) + _sc(scope, "P")

        # Sort — pick a safe column from the allow-list
        sort_col = _RECO_SORTABLE.get(sort_by or "", "P.APPROVED_AT")
        sort_sql = f"ORDER BY {sort_col} {'ASC' if sort_dir == 'asc' else 'DESC'}, P.ID"

        # The latest BDC history row per (RDC, ST_CD, ARTICLE)
        bdc_join = _RECO_BDC_JOIN

        # Pagination math
        offset = (page - 1) * page_size
        params["offset"] = offset
        params["psize"]  = page_size

        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            ensure_bdc_history_table(conn)

            # Count first (for total_pages)
            total_rows = conn.execute(text(f"""
                SELECT COUNT(*)
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                {bdc_join}
                {where}
            """), params).scalar() or 0

            rows = conn.execute(text(f"""
                SELECT
                    P.ID, P.SESSION_ID, P.RDC, P.ST_CD, P.ARTICLE_NUMBER, P.MAJ_CAT,
                    P.GEN_ART_NUMBER, P.CLR, P.ALLOC_MODE, P.SOURCE,
                    P.ALLOC_QTY, P.BDC_QTY, P.DO_QTY, P.PEND_QTY,
                    {_BDC_UNCONF_SQL} AS BDC_UNCONFIRMED,
                    P.APPROVED_AT, P.LAST_BDC_AT, P.DO_NUMBER, P.DO_UPLOADED_AT,
                    P.IS_CLOSED, P.REMARKS,
                    DATEDIFF(day, P.APPROVED_AT, GETDATE()) AS AGING_DAYS,
                    CASE
                        WHEN DATEDIFF(day, P.APPROVED_AT, GETDATE()) <= 7   THEN '0-7d'
                        WHEN DATEDIFF(day, P.APPROVED_AT, GETDATE()) <= 30  THEN '8-30d'
                        WHEN DATEDIFF(day, P.APPROVED_AT, GETDATE()) <= 60  THEN '31-60d'
                        ELSE '60d+'
                    END AS AGING_BAND,
                    B.ALLOCATION_NUMBER AS BDC_ALLOC_NO,
                    B.STATUS            AS BDC_STATUS,
                    B.DO_RECEIVED       AS BDC_DO_RECEIVED,
                    B.BDC_DATE          AS BDC_DATE,
                    P.ALLOC_TYPE        AS ALLOC_TYPE,
                    {_P_SRC}            AS SRC_RDC
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                {bdc_join}
                {where}
                {sort_sql}
                OFFSET :offset ROWS FETCH NEXT :psize ROWS ONLY
            """), params).fetchall()

        total_pages = max(1, (int(total_rows) + page_size - 1) // page_size)

        return {
            "success":     True,
            "count":       len(rows),
            "total_rows":  int(total_rows),
            "page":        page,
            "page_size":   page_size,
            "total_pages": total_pages,
            "data": [
                {
                    "id":              int(r[0]),
                    "session_id":      r[1],
                    "rdc":             r[2],
                    "st_cd":           r[3],
                    "article_number":  r[4],
                    "maj_cat":         r[5],
                    "gen_art_number":  r[6],
                    "clr":             r[7],
                    "alloc_mode":      r[8],
                    "source":          r[9],
                    "alloc_qty":       float(r[10] or 0),
                    "bdc_qty":         float(r[11] or 0),
                    "do_qty":          float(r[12] or 0),
                    "pend_qty":        float(r[13] or 0),
                    "bdc_unconfirmed": float(r[14] or 0),
                    "approved_at":     r[15].isoformat() if r[15] else None,
                    "last_bdc_at":     r[16].isoformat() if r[16] else None,
                    "do_number":       r[17],
                    "do_uploaded_at":  r[18].isoformat() if r[18] else None,
                    "is_closed":       bool(r[19]),
                    "remarks":         r[20],
                    "aging_days":      int(r[21] or 0),
                    "aging_band":      r[22],
                    "bdc_alloc_no":    r[23],
                    "bdc_status":      r[24] or ("NEVER_SENT" if not r[16] else None),
                    "do_received":     float(r[25] or 0) if r[25] is not None else None,
                    "bdc_date":        r[26].isoformat() if r[26] else None,
                    "alloc_type":      r[27] or None,
                    "src_rdc":         r[28],
                }
                for r in rows
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/reco-export — Excel of reco rows. Accepts the same filter
# params as /reco so the Reconciliation page tiles can hand off their scope
# straight to an export call.
# ---------------------------------------------------------------------------
@router.get("/reco-export")
def pend_alc_reco_export(
    date_from:    Optional[str]  = Query(None),
    date_to:      Optional[str]  = Query(None),
    rdc:          Optional[str]  = Query(None),      # store RDC, CSV
    src_rdc:      Optional[str]  = Query(None),      # dispatch RDC, CSV
    maj_cat:      Optional[str]  = Query(None),
    alloc_mode:   Optional[str]  = Query(None),
    source:       Optional[str]  = Query(None),
    alloc_type:   Optional[str]  = Query(
        None, description="FRESH | GRT | LEGACY (NULL/'' rows)"),
    closed:       Optional[bool] = Query(None),
    session_id:   Optional[str]  = Query(None),
    f_rdc:        Optional[str]  = Query(None),
    f_src_rdc:    Optional[str]  = Query(None),
    f_st_cd:      Optional[str]  = Query(None),
    f_maj_cat:    Optional[str]  = Query(None),
    f_alloc_mode: Optional[str]  = Query(None),
    f_source:     Optional[str]  = Query(None),
    f_bdc_status: Optional[str]  = Query(None),
    f_aging_band: Optional[str]  = Query(None),
    q_article:    Optional[str]  = Query(None),
    cols:         Optional[str]  = Query(None, description="the detail table's column filters (JSON), as /reco-rows"),
    q:            Optional[str]  = Query(None, description="the detail table's search, as /reco-rows"),
    sort_key:     Optional[str]  = Query(None, description="the detail table's sort column, as /reco-rows"),
    sort_dir:     str            = Query("desc"),
    limit:        int            = Query(200000, ge=1, le=1_000_000),
    current_user: User = Depends(RequireAccess(PG_RECO, "EXPORT")),
    scope=Depends(get_data_scope),
):
    """Export the same rows /reco would return (no pagination — single sheet).

    Filter params are byte-identical to /reco's, so the Reco page tiles can
    hand off their scope directly; cols / q / sort_key are the detail table's
    own column filters, search and sort (as /reco-rows), so the file holds
    what the table shows. Default cap is 200k rows; bump via `limit` if you
    really need more — rendering past that hurts Excel.
    """
    try:
        params: dict = {"lim": limit}
        filters = _reco_conds(
            params, date_from=date_from, date_to=date_to, maj_cat=maj_cat, alloc_mode=alloc_mode,
            source=source, alloc_type=alloc_type, closed=closed, session_id=session_id,
            rdc_csv=f_rdc or rdc, src_rdc_csv=f_src_rdc or src_rdc, f_st_cd=f_st_cd,
            f_maj_cat=f_maj_cat, f_alloc_mode=f_alloc_mode, f_source=f_source, q_article=q_article,
            f_aging_band=f_aging_band, f_bdc_status=f_bdc_status)
        where = "WHERE " + " AND ".join(filters) + _sc(scope, "P")
        cconds, search = _reco_row_filters(cols, q, params)
        where_r = " AND ".join([*cconds.values(), *([search] if search else [])]) or "1 = 1"
        order = _reco_row_order(sort_key, sort_dir) if sort_key else "ORDER BY r.approved_at DESC, r.id"

        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            rows = conn.execute(text(f"""
                SELECT TOP (:lim)
                    r.rdc, r.st_cd, r.article_number, r.maj_cat, r.gen_art_number, r.clr,
                    r.alloc_mode, r.source, r.alloc_qty, r.bdc_qty, r.do_qty, r.pend_qty,
                    r.bdc_unconfirmed, r.approved_at, r.last_bdc_at, r.do_number, r.do_uploaded_at,
                    CASE WHEN r.status = 'CLOSED' THEN 1 ELSE 0 END, r.remarks, r.aging_days,
                    r.bdc_alloc_no, r.bdc_status, r.do_received, r.bdc_date, r.alloc_type, r.src_rdc
                FROM (SELECT {_RECO_ROW_SELECT}
                        FROM {PEND_ALC_TABLE} P
                        {_RECO_BDC_JOIN}
                        {where}) r
                WHERE {where_r}
                {order}
            """), params).fetchall()

        # CSV instead of Excel: opens reliably in any tool, no openpyxl
        # dependency, and large exports (100k+ rows) stream much faster.
        # Excel was tripping the user with "file can't be opened" warnings
        # on some Windows installs — CSV side-steps that entirely.
        import csv as _csv
        buf = io.StringIO()
        w = _csv.writer(buf, lineterminator="\n")
        w.writerow([
            "SRC_RDC", "RDC", "ST_CD", "ARTICLE_NUMBER", "MAJ_CAT", "GEN_ART_NUMBER", "CLR",
            "ALLOC_MODE", "SOURCE",
            "ALLOC_QTY", "BDC_QTY", "DO_QTY", "PEND_QTY", "BDC_UNCONFIRMED",
            "APPROVED_AT", "LAST_BDC_AT", "DO_NUMBER", "DO_UPLOADED_AT",
            "IS_CLOSED", "REMARKS", "AGING_DAYS",
            "BDC_ALLOC_NO", "BDC_STATUS", "BDC_DO_RECEIVED", "BDC_DATE",
            "ALLOC_TYPE",
        ])
        for r in rows:
            w.writerow([
                r[25], r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7],
                float(r[8] or 0), float(r[9] or 0), float(r[10] or 0),
                float(r[11] or 0), float(r[12] or 0),
                r[13].strftime("%Y-%m-%d %H:%M") if r[13] else "",
                r[14].strftime("%Y-%m-%d %H:%M") if r[14] else "",
                r[15] or "",
                r[16].strftime("%Y-%m-%d %H:%M") if r[16] else "",
                int(r[17] or 0),
                (r[18] or "").replace("\n", " ").replace("\r", " "),
                int(r[19] or 0),
                r[20] or "",
                r[21] or "",
                float(r[22] or 0) if r[22] is not None else "",
                r[23].strftime("%Y-%m-%d") if r[23] else "",
                r[24] or "",
            ])

        # File-name tag captures the dominant filter so the user can tell
        # tile exports apart in their Downloads folder.
        tag_bits = []
        if f_bdc_status: tag_bits.append(f_bdc_status.replace(',', '_'))
        if f_aging_band: tag_bits.append(f_aging_band.replace(',', '_'))
        if closed is True:  tag_bits.append("CLOSED")
        elif closed is False: tag_bits.append("OPEN")
        tag = "_".join(tag_bits) or "ALL"
        fname = f"PEND_ALC_RECO_{tag}_{datetime.date.today().strftime('%Y%m%d')}.csv"
        # UTF-8 BOM so Excel auto-detects the encoding when opening the CSV
        # — without it special chars (₹, accented names) render as mojibake.
        body = "﻿" + buf.getvalue()
        return StreamingResponse(
            iter([body]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] reco-export failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/reco-rows — Reconciliation's detail table (GhTable server mode)
# ---------------------------------------------------------------------------
@router.get("/reco-rows")
def pend_alc_reco_rows(
    date_from:    Optional[str]  = Query(None),
    date_to:      Optional[str]  = Query(None),
    src_rdc:      Optional[str]  = Query(None, description="dispatch warehouse, CSV"),
    maj_cat:      Optional[str]  = Query(None),
    alloc_mode:   Optional[str]  = Query(None),
    source:       Optional[str]  = Query(None),
    alloc_type:   Optional[str]  = Query(None, description="FRESH | GRT | LEGACY (NULL/'' rows)"),
    closed:       Optional[bool] = Query(None),
    session_id:   Optional[str]  = Query(None),
    f_bdc_status: Optional[str]  = Query(None),
    f_aging_band: Optional[str]  = Query(None),
    cols:         Optional[str]  = Query(None, description="JSON {column: GhTable filter} - applied over every row"),
    q:            Optional[str]  = Query(None, description="the table's search box (comma = or), over every row"),
    sort_key:     str            = Query("approved_at"),
    sort_dir:     str            = Query("desc"),
    values:       bool           = Query(True, description="each column's value list (cascading) too"),
    max_rows:     int            = Query(RECO_ROWS_MAX, ge=1, le=20000),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """The detail rows of Reconciliation for the shared table in server mode (Table Standard 10.1):
    the page-level filters pick the rows (read once, with the latest BDC of each, into a temp
    table); the table's column filters, search and sort then run over every one of them and the
    first `max_rows` in that order are sent, with the count and totals of all of them and each
    column's value list with row counts (cascading: every OTHER column filter and the search)."""
    from app.services.pend_alc_trend import _as_text, _fmt_val, _num_of
    params: dict = {}
    conds = _reco_conds(
        params, date_from=date_from, date_to=date_to, maj_cat=maj_cat, alloc_mode=alloc_mode,
        source=source, alloc_type=alloc_type, closed=closed, session_id=session_id,
        src_rdc_csv=src_rdc, f_aging_band=f_aging_band, f_bdc_status=f_bdc_status)
    where = "WHERE " + " AND ".join(conds) + _sc(scope, "P")
    cconds, search = _reco_row_filters(cols, q, params)
    where_r = " AND ".join([*cconds.values(), *([search] if search else [])]) or "1 = 1"
    order = _reco_row_order(sort_key, sort_dir)
    drop = "IF OBJECT_ID('tempdb..#reco_rows') IS NOT NULL DROP TABLE #reco_rows"
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            ensure_bdc_history_table(conn)
            conn.execute(text(drop))
            try:
                # made empty first with no parameters: a temp table made inside a parameterised
                # call (sp_executesql) is gone when that call ends
                conn.execute(text(f"""
                    SELECT TOP 0 {_RECO_ROW_SELECT}
                      INTO #reco_rows
                      FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                      {_RECO_BDC_JOIN}"""))
                conn.execute(text(f"""
                    INSERT INTO #reco_rows
                    SELECT {_RECO_ROW_SELECT}
                      FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                      {_RECO_BDC_JOIN}
                      {where}"""), params)
                head = conn.execute(text(f"""
                    SELECT TOP ({int(max_rows)}) r.* FROM #reco_rows r WHERE {where_r} {order}"""),
                    params).mappings().fetchall()
                sums = ", ".join(f"SUM(r.{k}) AS {k}" for k in _RECO_SUM_COLS)
                tot = conn.execute(text(f"SELECT COUNT(*) AS n, {sums} FROM #reco_rows r WHERE {where_r}"),
                                   params).mappings().fetchone()
                got = []
                if values:
                    flags = {k: f"CASE WHEN {c} THEN 1 ELSE 0 END" for k, c in cconds.items()}
                    if search:
                        flags["__q"] = f"CASE WHEN {search} THEN 1 ELSE 0 END"
                    sel_flags = "".join(f", {e} AS f_{k}" for k, e in flags.items())

                    def ok(name):
                        others = [f"z.f_{o}" for o in flags if o != name]
                        return " * ".join(others) if others else "1"
                    vals = ", ".join(f"('{k}', {_as_text('z.' + k, _RECO_ROW_COLS[k][1])}, {ok(k)})"
                                     for k in _RECO_LIST_COLS)
                    got = conn.execute(text(f"""
                        SELECT fld, v, n, nv FROM (
                            SELECT x.fld, x.v, COUNT(*) AS n, COUNT(*) OVER (PARTITION BY x.fld) AS nv,
                                   ROW_NUMBER() OVER (PARTITION BY x.fld ORDER BY COUNT(*) DESC, x.v) AS rn
                              FROM (SELECT r.*{sel_flags} FROM #reco_rows r) z
                             CROSS APPLY (VALUES {vals}) x(fld, v, ok)
                             WHERE x.ok = 1
                             GROUP BY x.fld, x.v) y
                         WHERE y.rn <= :cap"""), {**params, "cap": RECO_LIST_CAP}).fetchall()
            finally:
                conn.execute(text(drop))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] reco-rows failed: {e}")
        raise HTTPException(500, str(e))

    values_out = None
    if values:
        values_out = {k: {"values": [], "counts": [], "total": 0, "capped": False} for k in _RECO_LIST_COLS}
        for fld, v, n, nv in got:
            kind = _RECO_ROW_COLS[fld][1]
            e = values_out[fld]
            e["values"].append(_fmt_val(_num_of(v), "num") if kind == "num" else _fmt_val(v, kind))
            e["counts"].append(int(n or 0))
            e["total"] = int(nv or 0)
        for e in values_out.values():
            e["capped"] = e["total"] > len(e["values"])

    def cell(k, v):
        if v is None:
            return None
        if isinstance(v, (datetime.datetime, datetime.date)):
            return v.isoformat()
        if k in _RECO_SUM_COLS:
            return _num(v)
        if k == "aging_days":
            return int(v)
        return v

    rows = []
    for r in head:
        d = {k: cell(k, v) for k, v in r.items()}
        d["id"] = int(r["id"])
        d["is_closed"] = r["status"] == "CLOSED"
        rows.append(d)
    n_total = int(tot["n"] or 0)
    return {"success": True, "data": {
        "rows": rows, "rows_total": n_total,
        "totals": {k: _num(tot[k] or 0) for k in _RECO_SUM_COLS},
        "values": values_out, "truncated": n_total > len(rows), "max_rows": int(max_rows),
        "sort": {"key": sort_key if sort_key in _RECO_ROW_COLS else "approved_at",
                 "dir": "asc" if str(sort_dir).lower() == "asc" else "desc"},
    }}


# ---------------------------------------------------------------------------
# GET /pend-alc/reco-summary
# ---------------------------------------------------------------------------
@router.get("/reco-summary")
def pend_alc_reco_summary(
    alloc_type: Optional[str] = Query(
        None, description="FRESH | GRT | LEGACY (NULL/'' rows)"),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Aggregated reco tiles: by mode, SRC RDC, type (FRESH / GRT), source
    (AUTO / 1SZ / MANUAL / BIN2BIN), MAJ_CAT, aging band and store RDC.

    `by_rdc` groups by the DISPATCH warehouse (SRC_RDC) — what each warehouse
    still has to ship; `by_store_rdc` groups by the receiving store's own.
    Every tile counts only the user's data scope."""
    # Computed before the try so a bad filter surfaces as 400, not 500.
    at_params: dict = {}
    at_pred = _alloc_type_pred(alloc_type, at_params)
    p_and   = (f" AND {at_pred}" if at_pred else "") + _sc(scope, "P")   # P-aliased
    b_and   = ((f" AND {at_pred.replace('P.ALLOC_TYPE', 'ALLOC_TYPE')}"
                if at_pred else "") + _sc(scope))                       # bare-table
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)

            # Open rows by MODE, SRC RDC (dispatch), TYPE, SOURCE and MAJ_CAT in
            # ONE pass (GROUPING SETS) — the summary tables on the page.
            #   TYPE   = ALLOC_TYPE; blank = LEGACY (as the page's Type filter and
            #            grid say — Generate BDC sends those in the FRESH file).
            #   SOURCE = PEND_ALC.SOURCE (AUTO / 1SZ / MANUAL / BIN2BIN).
            #   MAJ_CAT = as on the row ('' when blank) — was Overview's table.
            # pending_bdc_qty = qty awaiting the next Generate BDC (no
            # STATUS='OPEN' history row for this (SRC_RDC, ST_CD, ARTICLE)).
            # LEFT JOIN against a CTE of "keys with an OPEN BDC" rather than
            # NOT EXISTS inside SUM(CASE ...): the latter trips SQL Server
            # error 130 on some compat levels (crashed /reco-summary on prod).
            grouped = conn.execute(text(f"""
                ;WITH open_keys AS (
                    SELECT DISTINCT {src_rdc_sql('h')} AS RDC,
                           ISNULL(h.ST_CD,'') AS ST_CD,
                           h.ARTICLE_NUMBER
                    FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)
                    WHERE h.STATUS = 'OPEN'
                ), x AS (
                    SELECT ISNULL(NULLIF(P.ALLOC_MODE,''),'AUTO') AS k_mode,
                           {_P_SRC}                               AS k_src,
                           CASE WHEN ISNULL(P.ALLOC_TYPE,'') = '' THEN 'LEGACY'
                                ELSE UPPER(P.ALLOC_TYPE) END       AS k_type,
                           ISNULL(NULLIF(P.SOURCE,''),'AUTO')     AS k_source,
                           ISNULL(P.MAJ_CAT,'')                   AS k_majcat,
                           -- BDC = in an OPEN BDC (sent, no DO yet) — adds up to the open BDCs'
                           -- total; a stamp left by a cancelled / DO'd line no longer counts
                           -- (2026-12-01, see _BDC_UNCONF_SQL)
                           P.ALLOC_QTY,
                           CASE WHEN ok.RDC IS NOT NULL THEN P.BDC_QTY ELSE 0 END AS BDC_QTY,
                           P.DO_QTY, P.PEND_QTY,
                           CASE WHEN P.PEND_QTY > 0 AND ok.RDC IS NULL
                                THEN P.PEND_QTY ELSE 0 END        AS PEND_BDC
                    FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                    LEFT JOIN open_keys ok
                      ON  ok.RDC = {_P_SRC}
                     AND ok.ST_CD = ISNULL(P.ST_CD,'')
                     AND ok.ARTICLE_NUMBER = P.ARTICLE_NUMBER
                    WHERE P.IS_CLOSED = 0{p_and}
                )
                SELECT CASE WHEN GROUPING(k_mode) = 0   THEN 'mode'
                            WHEN GROUPING(k_src) = 0    THEN 'src'
                            WHEN GROUPING(k_type) = 0   THEN 'type'
                            WHEN GROUPING(k_majcat) = 0 THEN 'majcat'
                            ELSE 'source' END            AS grp,
                       CASE WHEN GROUPING(k_mode) = 0   THEN k_mode
                            WHEN GROUPING(k_src) = 0    THEN k_src
                            WHEN GROUPING(k_type) = 0   THEN k_type
                            WHEN GROUPING(k_majcat) = 0 THEN k_majcat
                            ELSE k_source END            AS k,
                       SUM(ALLOC_QTY), SUM(BDC_QTY), SUM(DO_QTY),
                       SUM(PEND_QTY), SUM(PEND_BDC), COUNT(*)
                FROM x
                GROUP BY GROUPING SETS ((k_mode), (k_src), (k_type), (k_source), (k_majcat))
            """), at_params).fetchall()
            by_grp: dict = {"mode": [], "src": [], "type": [], "source": [], "majcat": []}
            for r in grouped:
                by_grp[r[0]].append(r[1:])
            # Biggest pending first (as BY SRC RDC always was).
            for g in by_grp.values():
                g.sort(key=lambda r: -(float(r[4] or 0)))
            by_mode = by_grp["mode"]
            by_rdc = by_grp["src"]

            by_aging = conn.execute(text(f"""
                SELECT
                    CASE
                        WHEN DATEDIFF(day, APPROVED_AT, GETDATE()) <= 7   THEN '0-7d'
                        WHEN DATEDIFF(day, APPROVED_AT, GETDATE()) <= 30  THEN '8-30d'
                        WHEN DATEDIFF(day, APPROVED_AT, GETDATE()) <= 60  THEN '31-60d'
                        ELSE '60d+'
                    END                AS aging_band,
                    COUNT(*)           AS rows,
                    SUM(PEND_QTY)      AS pend_qty,
                    SUM(ALLOC_QTY)     AS alloc_qty
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE IS_CLOSED = 0{b_and}
                GROUP BY
                    CASE
                        WHEN DATEDIFF(day, APPROVED_AT, GETDATE()) <= 7   THEN '0-7d'
                        WHEN DATEDIFF(day, APPROVED_AT, GETDATE()) <= 30  THEN '8-30d'
                        WHEN DATEDIFF(day, APPROVED_AT, GETDATE()) <= 60  THEN '31-60d'
                        ELSE '60d+'
                    END
                ORDER BY MIN(DATEDIFF(day, APPROVED_AT, GETDATE()))
            """), at_params).fetchall()

            by_store_rdc = conn.execute(text(f"""
                SELECT P.RDC, SUM(P.ALLOC_QTY), SUM(P.PEND_QTY), COUNT(*)
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                WHERE P.IS_CLOSED = 0{p_and}
                GROUP BY P.RDC
                ORDER BY SUM(P.PEND_QTY) DESC
            """), at_params).fetchall()

            # Typed-pend breakdown (Package 3): LEGACY = ALLOC_TYPE NULL/''.
            by_alloc_type = conn.execute(text(f"""
                SELECT CASE WHEN ISNULL(ALLOC_TYPE,'') = '' THEN 'LEGACY'
                            ELSE ALLOC_TYPE END AS alloc_type,
                       SUM(ALLOC_QTY) AS alloc_qty,
                       SUM(BDC_QTY)   AS bdc_qty,
                       SUM(DO_QTY)    AS do_qty,
                       SUM(PEND_QTY)  AS pend_qty,
                       COUNT(*)       AS rows
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE IS_CLOSED = 0{b_and}
                GROUP BY CASE WHEN ISNULL(ALLOC_TYPE,'') = '' THEN 'LEGACY'
                              ELSE ALLOC_TYPE END
                ORDER BY SUM(PEND_QTY) DESC
            """), at_params).fetchall()

            # Legacy status buckets driven by PEND_ALC.BDC_QTY snapshot.
            # Kept for back-compat with the existing 4-tile UI.
            #   awaiting_bdc  = no BDC sent yet                (BDC_QTY = 0)
            #   awaiting_do   = BDC sent, SAP hasn't acked all (BDC_QTY > DO_QTY)
            #   partial       = some DO came, still short      (DO_QTY > 0 AND DO_QTY < ALLOC_QTY AND BDC_QTY=DO_QTY)
            #   closed        = fully covered                  (IS_CLOSED = 1)
            by_status = conn.execute(text(f"""
                SELECT
                    SUM(CASE WHEN IS_CLOSED=0 AND BDC_QTY = 0
                             THEN 1 ELSE 0 END)              AS awaiting_bdc_rows,
                    SUM(CASE WHEN IS_CLOSED=0 AND BDC_QTY = 0
                             THEN PEND_QTY ELSE 0 END)       AS awaiting_bdc_qty,

                    SUM(CASE WHEN IS_CLOSED=0 AND BDC_QTY > DO_QTY
                             THEN 1 ELSE 0 END)              AS awaiting_do_rows,
                    SUM(CASE WHEN IS_CLOSED=0 AND BDC_QTY > DO_QTY
                             THEN BDC_QTY - DO_QTY ELSE 0 END) AS awaiting_do_qty,

                    SUM(CASE WHEN IS_CLOSED=0 AND DO_QTY > 0
                                  AND DO_QTY < ALLOC_QTY AND BDC_QTY = DO_QTY
                             THEN 1 ELSE 0 END)              AS partial_rows,
                    SUM(CASE WHEN IS_CLOSED=0 AND DO_QTY > 0
                                  AND DO_QTY < ALLOC_QTY AND BDC_QTY = DO_QTY
                             THEN PEND_QTY ELSE 0 END)       AS partial_qty,

                    SUM(CASE WHEN IS_CLOSED=1 THEN 1 ELSE 0 END) AS closed_rows,
                    SUM(CASE WHEN IS_CLOSED=1 THEN ALLOC_QTY ELSE 0 END) AS closed_qty
                FROM {PEND_ALC_TABLE} WITH (NOLOCK)
                WHERE 1=1{b_and}
            """), at_params).fetchone()

            # Accurate lifecycle tiles driven by ARS_BDC_HISTORY status:
            #   pending_bdc_generate = (RDC, ST_CD, ARTICLE) keys with open
            #     PEND_QTY and NO STATUS='OPEN' history row → what the next
            #     /bdc-generate would pick up. Matches the
            #     _NO_OPEN_BDC_PREDICATE filter exactly.
            #   pending_do_against_bdc = sum of (BDC_QTY - DO_RECEIVED) on
            #     ARS_BDC_HISTORY where STATUS='OPEN' → qty in flight to SAP.
            pending_bdc_gen = conn.execute(text(f"""
                SELECT COUNT(*) AS rows, ISNULL(SUM(PEND_QTY),0) AS qty
                FROM (
                    SELECT SUM(P.PEND_QTY) AS PEND_QTY
                    FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                    WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0{p_and}
                      AND NOT EXISTS (
                          SELECT 1 FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)
                          WHERE {src_rdc_sql('h')} = {_P_SRC}
                            AND ISNULL(h.ST_CD,'') = ISNULL(P.ST_CD,'')
                            AND h.ARTICLE_NUMBER = P.ARTICLE_NUMBER
                            AND h.STATUS = 'OPEN'
                      )
                    GROUP BY {_P_SRC}, ISNULL(P.ST_CD,''), P.ARTICLE_NUMBER
                    HAVING SUM(P.PEND_QTY) > 0
                ) x
            """), at_params).fetchone()

            # Pending DO (Open BDC) is now anchored on PEND_ALC, not on
            # BDC_HISTORY. The previous version summed BDC_QTY-DO_RECEIVED
            # from STATUS='OPEN' history rows, which over-counted by 5-10×
            # whenever DO uploads closed PEND_ALC rows without matching
            # back to all of their open history (the orphan-history bug).
            # Reading from PEND_ALC's BDC_QTY/DO_QTY guarantees the
            # invariant: aging total = Pending BDC Generate + In flight.
            # 2026-12-01: the row's stamp (BDC_QTY = its PEND at that BDC) is what is in
            # flight while its key has an OPEN line — "BDC − DO" under-counted a row that had
            # a part-DO before (DO_QTY counts every DO the row ever had); live 1-Dec 5,24,721
            # vs the open BDCs' 5,24,855.
            pending_do_in_flight = conn.execute(text(f"""
                SELECT COUNT(*) AS rows,
                       ISNULL(SUM(P.BDC_QTY), 0) AS qty
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                WHERE P.IS_CLOSED = 0{p_and}
                  AND P.BDC_QTY > 0
                  AND EXISTS (
                      SELECT 1 FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)
                      WHERE {src_rdc_sql('h')} = {_P_SRC}
                        AND ISNULL(h.ST_CD,'') = ISNULL(P.ST_CD,'')
                        AND h.ARTICLE_NUMBER = P.ARTICLE_NUMBER
                        AND h.STATUS = 'OPEN'
                  )
            """), at_params).fetchone()

            # Part of "Approved, not in BDC" that WAS in a BDC: the row still carries a stamp but
            # no OPEN line is left for its key — SAP cancelled the line (DO upload with 0, often
            # no pick-bin stock), it was adhoc / hand closed, or its DO came short. Generate BDC
            # sends it again with the store's next BDC (2026-12-01; live 1-Dec 1,515 rows /
            # 3,232 u, none held by a BDC Hold rule).
            resend_after_bdc = conn.execute(text(f"""
                SELECT COUNT(*) AS rows, ISNULL(SUM(P.PEND_QTY), 0) AS qty
                FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0 AND P.BDC_QTY > 0{p_and}
                  AND NOT EXISTS (
                      SELECT 1 FROM {BDC_HISTORY_TABLE} h WITH (NOLOCK)
                      WHERE {src_rdc_sql('h')} = {_P_SRC}
                        AND ISNULL(h.ST_CD,'') = ISNULL(P.ST_CD,'')
                        AND h.ARTICLE_NUMBER = P.ARTICLE_NUMBER
                        AND h.STATUS = 'OPEN'
                  )
            """), at_params).fetchone()

            # Keep the old history-based view available too for diagnostics
            # (UI shows the new one; this lets us spot drift if it
            # reappears).
            _bdc_history_open_legacy = conn.execute(text(f"""
                SELECT COUNT(*) AS rows,
                       ISNULL(SUM(BDC_QTY - DO_RECEIVED),0) AS qty
                FROM {BDC_HISTORY_TABLE} WITH (NOLOCK)
                WHERE STATUS = 'OPEN' AND (BDC_QTY - DO_RECEIVED) > 0{_sc(scope)}
            """)).fetchone()

        return {
            "success": True,
            "data": {
                "by_mode": [
                    {"mode": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0),
                     "pending_bdc_qty": float(r[5] or 0),
                     "rows": int(r[6] or 0)}
                    for r in by_mode
                ],
                "by_aging": [
                    {"aging_band": r[0], "rows": int(r[1] or 0),
                     "pend_qty": float(r[2] or 0), "alloc_qty": float(r[3] or 0)}
                    for r in by_aging
                ],
                # Keyed `rdc` for the existing UI; the value is the
                # dispatch warehouse (SRC_RDC).
                "by_rdc": [
                    {"rdc": r[0], "src_rdc": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0),
                     "pending_bdc_qty": float(r[5] or 0),
                     "rows": int(r[6] or 0)}
                    for r in by_rdc
                ],
                "by_store_rdc": [
                    {"rdc": r[0], "alloc_qty": float(r[1] or 0),
                     "pend_qty": float(r[2] or 0), "rows": int(r[3] or 0)}
                    for r in by_store_rdc
                ],
                "by_alloc_type": [
                    {"alloc_type": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0), "rows": int(r[5] or 0)}
                    for r in by_alloc_type
                ],
                # TYPE = FRESH / GRT / LEGACY (blank); SOURCE = PEND_ALC.SOURCE.
                # Same figures as by_mode / by_rdc.
                "by_type": [
                    {"type": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0),
                     "pending_bdc_qty": float(r[5] or 0),
                     "rows": int(r[6] or 0)}
                    for r in by_grp["type"]
                ],
                "by_source": [
                    {"source": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0),
                     "pending_bdc_qty": float(r[5] or 0),
                     "rows": int(r[6] or 0)}
                    for r in by_grp["source"]
                ],
                "by_majcat": [
                    {"maj_cat": r[0], "alloc_qty": float(r[1] or 0),
                     "bdc_qty": float(r[2] or 0), "do_qty": float(r[3] or 0),
                     "pend_qty": float(r[4] or 0),
                     "pending_bdc_qty": float(r[5] or 0),
                     "rows": int(r[6] or 0)}
                    for r in by_grp["majcat"]
                ],
                "by_status": {
                    "awaiting_bdc": {
                        "rows": int(by_status[0] or 0),
                        "qty":  float(by_status[1] or 0),
                    },
                    "awaiting_do": {
                        "rows": int(by_status[2] or 0),
                        "qty":  float(by_status[3] or 0),
                    },
                    "partial": {
                        "rows": int(by_status[4] or 0),
                        "qty":  float(by_status[5] or 0),
                    },
                    "closed": {
                        "rows": int(by_status[6] or 0),
                        "qty":  float(by_status[7] or 0),
                    },
                    # New: derived from ARS_BDC_HISTORY (accurate vs. the
                    # legacy PEND_ALC.BDC_QTY-snapshot tiles above).
                    "pending_bdc_generate": {
                        "rows": int(pending_bdc_gen[0] or 0),
                        "qty":  float(pending_bdc_gen[1] or 0),
                    },
                    "pending_do_against_bdc": {
                        "rows": int(pending_do_in_flight[0] or 0),
                        "qty":  float(pending_do_in_flight[1] or 0),
                    },
                    # inside pending_bdc_generate: was in a BDC, its line is no longer open
                    "resend_after_bdc": {
                        "rows": int(resend_after_bdc[0] or 0),
                        "qty":  float(resend_after_bdc[1] or 0),
                    },
                    # Diagnostic only — the legacy BDC_HISTORY-based view
                    # of "Pending DO". If this drifts above
                    # pending_do_against_bdc, there are orphan OPEN
                    # history rows again — run
                    # POST /pend-alc/operations/close-orphan-bdc-history
                    # to clean them up.
                    "_bdc_history_open_legacy": {
                        "rows": int(_bdc_history_open_legacy[0] or 0),
                        "qty":  float(_bdc_history_open_legacy[1] or 0),
                    },
                },
            },
        }
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# GET /pend-alc/pend-vs-msa-gap          — open pending whose MSA pool is
#                                          missing or too small to cover it.
# GET /pend-alc/pend-vs-msa-gap-export   — same data, CSV download.
#
# Returns one row per (SRC_RDC, ARTICLE_NUMBER) — the MSA pool the pending
# is deducted from; the row key is still called RDC, as on ARS_MSA_TOTAL —
# where:
#   * the article has open PEND_QTY > 0 in ARS_PEND_ALC, AND
#   * either MSA_TOTAL has no row for that (RDC, ARTICLE) — "NO_MSA", or
#     STK_QTY - HOLD_QTY < PEND_QTY (un-clamped — FNL_Q is floored at 0 and
#     hides the shortfall) — "SHORT".
#
# gap = PEND_QTY - max(STK_QTY - HOLD_QTY, 0)
# ---------------------------------------------------------------------------
def _msa_total_article_col(conn) -> Optional[str]:
    """Probe ARS_MSA_TOTAL for the article column (varies by deployment).
    Returns None if ARS_MSA_TOTAL itself doesn't exist."""
    exists = conn.execute(text(
        "SELECT CASE WHEN OBJECT_ID('dbo.ARS_MSA_TOTAL','U') IS NULL "
        "            THEN 0 ELSE 1 END"
    )).scalar() or 0
    if not exists:
        return None
    for candidate in ("ARTICLE_NUMBER", "VAR_ART", "ARTICLE"):
        found = conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME='ARS_MSA_TOTAL' AND COLUMN_NAME=:c"
        ), {"c": candidate}).scalar() or 0
        if found:
            return candidate
    return "ARTICLE_NUMBER"


def _msa_total_has_col(conn, col: str) -> bool:
    found = conn.execute(text(
        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME='ARS_MSA_TOTAL' AND COLUMN_NAME=:c"
    ), {"c": col}).scalar() or 0
    return bool(found)


# FRESH pending (blank type included) — the gap report and its Adhoc Close lines. Not GRT and not an
# FA & CONS line (ALLOC_TYPE FA / CONS — its own pool, never in the clothing MSA; pend_types)
_NOT_GRT = "UPPER(ISNULL(ALLOC_TYPE, '')) NOT IN ('GRT', 'FA', 'CONS')"


def _pend_vs_msa_gap_query(art_col: Optional[str], rdc_filter: bool, maj_cat_filter: bool,
                           status_filter: Optional[str], has_hold: bool = True,
                           has_fnl: bool = True, has_msa_pend: bool = True,
                           scope_sql: str = "") -> str:
    """scope_sql (the user's data scope, _sc()) limits the PENDING side; the MSA pool
    it is compared with is warehouse stock (no store), so it stays whole.
    FRESH pending only (user, 2026-11-25: "pending vs msa should be only fresh type not
    consider grt"): MSA is the fresh stock pool; GRT ships from GRT stock. A row with no
    type counts as FRESH, as Generate BDC sends it in the FRESH file."""
    pend_filters = ["IS_CLOSED = 0", "PEND_QTY > 0", _NOT_GRT]
    if rdc_filter:     pend_filters.append(f"{_T_SRC} = :rdc")   # dispatch WH
    if maj_cat_filter: pend_filters.append("MAJ_CAT = :mc")
    pend_where = " AND ".join(pend_filters) + scope_sql

    if not art_col:
        # MSA_TOTAL missing — every open pending row is NO_MSA.
        msa_cte = (
            "msa AS (SELECT TOP 0 CAST(NULL AS NVARCHAR(20)) AS RDC, "
            "                       CAST(NULL AS NVARCHAR(30)) AS ART, "
            "                       CAST(0 AS FLOAT) AS STK_QTY, "
            "                       CAST(0 AS FLOAT) AS HOLD_QTY, "
            "                       CAST(0 AS FLOAT) AS MSA_PEND_QTY, "
            "                       CAST(0 AS FLOAT) AS FNL_Q "
            "        FROM ARS_PEND_ALC WHERE 1=0)"
        )
    else:
        hold_sel = ("SUM(TRY_CAST(HOLD_QTY AS FLOAT))" if has_hold else "CAST(0 AS FLOAT)")
        fnl_sel  = ("SUM(TRY_CAST(FNL_Q    AS FLOAT))" if has_fnl  else "CAST(0 AS FLOAT)")
        pend_sel = ("SUM(TRY_CAST(PEND_QTY AS FLOAT))" if has_msa_pend else "CAST(0 AS FLOAT)")
        msa_cte = (
            f"msa AS (SELECT RDC, [{art_col}] AS ART, "
            f"         SUM(TRY_CAST(STK_QTY  AS FLOAT)) AS STK_QTY, "
            f"         {hold_sel} AS HOLD_QTY, "
            f"         {pend_sel} AS MSA_PEND_QTY, "
            f"         {fnl_sel}  AS FNL_Q "
            f"        FROM ARS_MSA_TOTAL WITH (NOLOCK) "
            f"        GROUP BY RDC, [{art_col}])"
        )

    status_where = ""
    if status_filter == "NO_MSA":
        status_where = "AND m.STK_QTY IS NULL"
    elif status_filter == "SHORT":
        status_where = "AND m.STK_QTY IS NOT NULL"

    return f"""
        ;WITH pend_agg AS (
            SELECT {_T_SRC} AS RDC, ARTICLE_NUMBER,
                   MAX(MAJ_CAT)        AS MAJ_CAT,
                   MAX(GEN_ART_NUMBER) AS GEN_ART_NUMBER,
                   MAX(CLR)            AS CLR,
                   SUM(TRY_CAST(PEND_QTY AS FLOAT)) AS PEND_QTY,
                   COUNT(*)            AS PEND_ROWS
            FROM {PEND_ALC_TABLE} WITH (NOLOCK)
            WHERE {pend_where}
            GROUP BY {_T_SRC}, ARTICLE_NUMBER
        ), {msa_cte}
        SELECT p.RDC, p.ARTICLE_NUMBER, p.MAJ_CAT,
               p.GEN_ART_NUMBER, p.CLR,
               p.PEND_QTY,
               p.PEND_ROWS,
               ISNULL(m.STK_QTY, 0)      AS STK_QTY,
               ISNULL(m.HOLD_QTY, 0)     AS HOLD_QTY,
               ISNULL(m.MSA_PEND_QTY, 0) AS MSA_PEND_QTY,
               ISNULL(m.FNL_Q, 0)        AS FNL_Q,
               CASE
                   WHEN m.STK_QTY IS NULL                            THEN 0
                   WHEN ISNULL(m.STK_QTY,0)-ISNULL(m.HOLD_QTY,0) < 0 THEN 0
                   ELSE                ISNULL(m.STK_QTY,0)-ISNULL(m.HOLD_QTY,0)
               END AS AVAILABLE,
               p.PEND_QTY -
               CASE
                   WHEN m.STK_QTY IS NULL                            THEN 0
                   WHEN ISNULL(m.STK_QTY,0)-ISNULL(m.HOLD_QTY,0) < 0 THEN 0
                   ELSE                ISNULL(m.STK_QTY,0)-ISNULL(m.HOLD_QTY,0)
               END AS GAP,
               CASE WHEN m.STK_QTY IS NULL THEN 'NO_MSA' ELSE 'SHORT' END AS STATUS
        FROM pend_agg p
        LEFT JOIN msa m
               ON m.RDC = p.RDC AND m.ART = p.ARTICLE_NUMBER
        WHERE (m.STK_QTY IS NULL
            OR p.PEND_QTY > CASE WHEN ISNULL(m.STK_QTY,0)-ISNULL(m.HOLD_QTY,0) < 0
                                  THEN 0
                                  ELSE ISNULL(m.STK_QTY,0)-ISNULL(m.HOLD_QTY,0) END)
              {status_where}
    """


# ── Session trend (Reconciliation, user 2026-11-30) ─────────────────────────
from app.services import pend_session_trend as PST  # noqa: E402


@router.get("/session-trend")
def pend_alc_session_trend(
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD; default 13 days before To"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD; default today (IST)"),
    refresh: bool = Query(False, description="true = build again, skip the 5-minute cache"),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Per allocation session: allocated (as approved), DO and adhoc close in all and day by
    day From–To, the pending left at each day's end, and whether the session is complete.
    Sessions approved From–To plus every session that still has open rows. Counts only the
    user's data scope. See app/services/pend_session_trend.py."""
    from app.core.ist_time import now_ist
    today = now_ist().date()
    try:
        d1 = PST._as_date(date_to, "To") if date_to else today
        d0 = PST._as_date(date_from, "From") if date_from else d1 - datetime.timedelta(days=13)
    except PST.SessionTrendInputError as e:
        raise HTTPException(status_code=400, detail=str(e))
    sc = _sc(scope, "P")
    key = (d0, d1, sc, today)
    if not refresh:
        hit = PST.cache_get(key)
        if hit is not None:
            return {"success": True, "data": {**hit, "cached": True}}
    try:
        with _engine().connect() as conn:
            data = PST.session_trend(conn, d0, d1, scope_sql=sc, today=today)
    except PST.SessionTrendInputError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        logger.exception("session trend failed")
        raise HTTPException(status_code=500, detail=f"Session trend failed: {e}")
    PST.cache_put(key, data)
    return {"success": True, "data": {**data, "cached": False}}


@router.get("/pend-vs-msa-gap")
def pend_vs_msa_gap(
    rdc:        Optional[str] = Query(None),
    maj_cat:    Optional[str] = Query(None),
    status:     Optional[str] = Query(None, pattern="^(NO_MSA|SHORT)$"),
    page:       int           = Query(1,   ge=1),
    page_size:  int           = Query(200, ge=1, le=5000),
    sort_by:    str           = Query("gap", pattern="^(gap|pend_qty|rdc|article_number|maj_cat|available)$"),
    sort_dir:   str           = Query("desc", pattern="^(asc|desc)$"),
    current_user: User = Depends(get_current_user),
    scope=Depends(get_data_scope),
):
    """Paged report of open pending qty whose MSA stock can't cover it.

    A row appears when:
      * the (RDC, ARTICLE) has open PEND_QTY > 0 in ARS_PEND_ALC, AND
      * ARS_MSA_TOTAL either has no row for that key (status='NO_MSA') or
        STK_QTY - HOLD_QTY < PEND_QTY (status='SHORT').

    `gap` = PEND_QTY - max(STK_QTY - HOLD_QTY, 0).
    """
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            art_col = _msa_total_article_col(conn)
            has_hold     = art_col is not None and _msa_total_has_col(conn, "HOLD_QTY")
            has_fnl      = art_col is not None and _msa_total_has_col(conn, "FNL_Q")
            has_msa_pend = art_col is not None and _msa_total_has_col(conn, "PEND_QTY")

            params: dict = {}
            if rdc:     params["rdc"] = rdc
            if maj_cat: params["mc"]  = maj_cat

            base_sql = _pend_vs_msa_gap_query(
                art_col, rdc_filter=bool(rdc), maj_cat_filter=bool(maj_cat),
                status_filter=status,
                has_hold=has_hold, has_fnl=has_fnl, has_msa_pend=has_msa_pend,
                scope_sql=_sc(scope),
            )

            # T-SQL doesn't let us wrap a CTE-led query in a subquery, so we
            # materialise the gap set to a temp table once and run summary +
            # paged SELECTs against it.
            tmp = f"#gap_{_uuid.uuid4().hex[:8]}"
            # Inject INTO right before the final FROM by string-replace —
            # base_sql is fully under our control so this is safe.
            into_sql = base_sql.replace(
                "FROM pend_agg p\n        LEFT JOIN msa m",
                f"INTO {tmp}\n        FROM pend_agg p\n        LEFT JOIN msa m",
                1,
            )
            # A PARAMETERISED SELECT ... INTO #tmp runs under sp_prepexec and
            # its #temp table is dropped when that inner scope exits, so the
            # next statement fails with "Invalid object name '#gap_…'" — which
            # is why this report broke whenever an RDC / MAJ_CAT filter was
            # set. Inline the two filter values as escaped literals instead.
            for k, v in params.items():
                into_sql = into_sql.replace(f":{k}", "N'" + str(v).replace("'", "''") + "'")
            conn.execute(text(into_sql))

            summary_row = conn.execute(text(f"""
                SELECT
                    COUNT(*)                                                     AS rows_total,
                    ISNULL(SUM(GAP), 0)                                          AS gap_total,
                    ISNULL(SUM(PEND_QTY), 0)                                     AS pend_total,
                    ISNULL(SUM(CASE WHEN STATUS='NO_MSA' THEN 1 ELSE 0 END), 0)  AS rows_no_msa,
                    ISNULL(SUM(CASE WHEN STATUS='NO_MSA' THEN GAP ELSE 0 END),0) AS gap_no_msa,
                    ISNULL(SUM(CASE WHEN STATUS='SHORT'  THEN 1 ELSE 0 END), 0)  AS rows_short,
                    ISNULL(SUM(CASE WHEN STATUS='SHORT'  THEN GAP ELSE 0 END),0) AS gap_short
                FROM {tmp}
            """)).fetchone()

            sort_col = {
                "gap": "GAP", "pend_qty": "PEND_QTY", "rdc": "RDC",
                "article_number": "ARTICLE_NUMBER", "maj_cat": "MAJ_CAT",
                "available": "AVAILABLE",
            }[sort_by]
            order = "DESC" if sort_dir.lower() == "desc" else "ASC"
            offset = (page - 1) * page_size

            rows = conn.execute(text(f"""
                SELECT * FROM {tmp}
                ORDER BY {sort_col} {order}, RDC ASC, ARTICLE_NUMBER ASC
                OFFSET :off ROWS FETCH NEXT :ps ROWS ONLY
            """), {"off": offset, "ps": page_size}).mappings().all()

            try:
                conn.execute(text(f"DROP TABLE {tmp}"))
            except Exception:
                pass

        return {
            "success": True,
            "data": {
                "rows": [
                    {
                        "rdc":            r["RDC"],
                        "article_number": r["ARTICLE_NUMBER"],
                        "maj_cat":        r["MAJ_CAT"],
                        "gen_art_number": r["GEN_ART_NUMBER"],
                        "clr":            r["CLR"],
                        "pend_qty":       float(r["PEND_QTY"] or 0),
                        "pend_rows":      int(r["PEND_ROWS"] or 0),
                        "stk_qty":        float(r["STK_QTY"] or 0),
                        "hold_qty":       float(r["HOLD_QTY"] or 0),
                        "msa_pend_qty":   float(r["MSA_PEND_QTY"] or 0),
                        "fnl_q":          float(r["FNL_Q"] or 0),
                        "available":      float(r["AVAILABLE"] or 0),
                        "gap":            float(r["GAP"] or 0),
                        "status":         r["STATUS"],
                    }
                    for r in rows
                ],
                "page":      page,
                "page_size": page_size,
                "total":     int(summary_row[0] or 0),
                "summary": {
                    "rows_total":  int(summary_row[0] or 0),
                    "gap_total":   float(summary_row[1] or 0),
                    "pend_total":  float(summary_row[2] or 0),
                    "rows_no_msa": int(summary_row[3] or 0),
                    "gap_no_msa":  float(summary_row[4] or 0),
                    "rows_short":  int(summary_row[5] or 0),
                    "gap_short":   float(summary_row[6] or 0),
                    "msa_available": art_col is not None,
                },
            },
        }
    except Exception as e:
        logger.exception(f"[pend_alc] pend-vs-msa-gap failed: {e}")
        raise HTTPException(500, str(e))


@router.get("/pend-vs-msa-gap-export")
def pend_vs_msa_gap_export(
    rdc:     Optional[str] = Query(None),
    maj_cat: Optional[str] = Query(None),
    status:  Optional[str] = Query(None, pattern="^(NO_MSA|SHORT)$"),
    current_user: User = Depends(RequireAccess(PG_RECO, "EXPORT")),
    scope=Depends(get_data_scope),
):
    """CSV export of the full filtered gap report (no row cap)."""
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            art_col = _msa_total_article_col(conn)
            has_hold     = art_col is not None and _msa_total_has_col(conn, "HOLD_QTY")
            has_fnl      = art_col is not None and _msa_total_has_col(conn, "FNL_Q")
            has_msa_pend = art_col is not None and _msa_total_has_col(conn, "PEND_QTY")

            params: dict = {}
            if rdc:     params["rdc"] = rdc
            if maj_cat: params["mc"]  = maj_cat

            base_sql = _pend_vs_msa_gap_query(
                art_col, rdc_filter=bool(rdc), maj_cat_filter=bool(maj_cat),
                status_filter=status,
                has_hold=has_hold, has_fnl=has_fnl, has_msa_pend=has_msa_pend,
                scope_sql=_sc(scope),
            )
            tmp = f"#gap_exp_{_uuid.uuid4().hex[:8]}"
            into_sql = base_sql.replace(
                "FROM pend_agg p\n        LEFT JOIN msa m",
                f"INTO {tmp}\n        FROM pend_agg p\n        LEFT JOIN msa m",
                1,
            )
            # Same sp_prepexec #temp-scope fix as /pend-vs-msa-gap.
            for k, v in params.items():
                into_sql = into_sql.replace(f":{k}", "N'" + str(v).replace("'", "''") + "'")
            conn.execute(text(into_sql))
            rows = conn.execute(text(f"""
                SELECT * FROM {tmp}
                ORDER BY GAP DESC, RDC, ARTICLE_NUMBER
            """)).mappings().all()
            try:
                conn.execute(text(f"DROP TABLE {tmp}"))
            except Exception:
                pass

        buf = io.StringIO()
        buf.write("RDC,ARTICLE_NUMBER,MAJ_CAT,GEN_ART_NUMBER,CLR,STATUS,"
                  "PEND_QTY,PEND_ROWS,STK_QTY,HOLD_QTY,MSA_PEND_QTY,FNL_Q,"
                  "AVAILABLE,GAP\n")
        def _q(v):
            if v is None: return ""
            s = str(v)
            if any(c in s for c in (",", '"', "\n", "\r")):
                return '"' + s.replace('"', '""') + '"'
            return s
        for r in rows:
            buf.write(",".join([
                _q(r["RDC"]), _q(r["ARTICLE_NUMBER"]), _q(r["MAJ_CAT"]),
                _q(r["GEN_ART_NUMBER"]), _q(r["CLR"]), _q(r["STATUS"]),
                f"{float(r['PEND_QTY'] or 0):.0f}",
                str(int(r["PEND_ROWS"] or 0)),
                f"{float(r['STK_QTY'] or 0):.0f}",
                f"{float(r['HOLD_QTY'] or 0):.0f}",
                f"{float(r['MSA_PEND_QTY'] or 0):.0f}",
                f"{float(r['FNL_Q'] or 0):.0f}",
                f"{float(r['AVAILABLE'] or 0):.0f}",
                f"{float(r['GAP'] or 0):.0f}",
            ]) + "\n")

        fname = f"PEND_VS_MSA_GAP_{datetime.date.today().strftime('%Y%m%d')}.csv"
        body = "﻿" + buf.getvalue()
        return StreamingResponse(
            iter([body]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    except Exception as e:
        logger.exception(f"[pend_alc] pend-vs-msa-gap-export failed: {e}")
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------------------
# Pending vs MSA gap → Adhoc Close (user, 2026-11-25: "make a template/report for taking
# action means make adhoc close template either option for click on upload in adhock close.
# make sure ask confirmation and remarks over the same").
# The gap's FRESH pending rows as Adhoc Close lines, one per pending row (SRC_RDC, ST_CD,
# ARTICLE, SESSION_ID): NO MSA = the whole pending closes (QTY blank); SHORT = only the gap
# goes, taken from the article's pending rows oldest first (APPROVED_AT, ID — the same order
# Adhoc Close's own QTY uses), so what is left is what MSA can still cover.
# ---------------------------------------------------------------------------
ADHOC_CLOSE_COLS = ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]


def _gap_into_temp(conn, tmp: str, rdc: Optional[str], maj_cat: Optional[str],
                   status: Optional[str], scope_sql: str) -> None:
    """The gap set exactly as /pend-vs-msa-gap reads it, into #tmp (filter values inlined as
    escaped literals: a parameterised SELECT … INTO #tmp loses its temp table)."""
    art_col = _msa_total_article_col(conn)
    base_sql = _pend_vs_msa_gap_query(
        art_col, rdc_filter=bool(rdc), maj_cat_filter=bool(maj_cat), status_filter=status,
        has_hold=art_col is not None and _msa_total_has_col(conn, "HOLD_QTY"),
        has_fnl=art_col is not None and _msa_total_has_col(conn, "FNL_Q"),
        has_msa_pend=art_col is not None and _msa_total_has_col(conn, "PEND_QTY"),
        scope_sql=scope_sql)
    into_sql = base_sql.replace("FROM pend_agg p\n        LEFT JOIN msa m",
                                f"INTO {tmp}\n        FROM pend_agg p\n        LEFT JOIN msa m", 1)
    for k, v in (("rdc", rdc), ("mc", maj_cat)):
        if v:
            into_sql = into_sql.replace(f":{k}", "N'" + str(v).replace("'", "''") + "'")
    conn.execute(text(into_sql))


def _gap_why(r) -> str:
    """The line's own reason, plain ASCII (it lands in ARS_PEND_ALC.REMARKS)."""
    if r["STATUS"] == "NO_MSA":
        return f"PEND VS MSA: NO MSA STOCK AT {r['RDC']}"
    return (f"PEND VS MSA: MSA SHORT - FREE {float(r['AVAILABLE'] or 0):.0f} "
            f"FOR PENDING {float(r['KEY_PEND'] or 0):.0f}")


def _gap_adhoc_lines(conn, rdc: Optional[str], maj_cat: Optional[str], status: Optional[str],
                     scope) -> Dict:
    """{lines, keys, no_msa_keys, short_keys, gap_qty, skipped_no_store}: every pending row of the
    gap that should go, with how much (cut) and why."""
    tmp = f"#gap_adh_{_uuid.uuid4().hex[:8]}"
    _gap_into_temp(conn, tmp, rdc, maj_cat, status, _sc(scope))
    try:
        head = conn.execute(text(f"""
            SELECT COUNT(*), SUM(CASE WHEN STATUS = 'NO_MSA' THEN 1 ELSE 0 END), ISNULL(SUM(GAP), 0)
              FROM {tmp}""")).fetchone()
        got = conn.execute(text(f"""
            ;WITH r AS (
                SELECT P.ID, g.RDC, ISNULL(P.ST_CD, '') AS ST_CD, P.ARTICLE_NUMBER,
                       ISNULL(P.SESSION_ID, '') AS SESSION_ID, P.MAJ_CAT, P.APPROVED_AT,
                       P.PEND_QTY, g.STATUS, g.PEND_QTY AS KEY_PEND, g.AVAILABLE, g.GAP,
                       SUM(P.PEND_QTY) OVER (PARTITION BY g.RDC, g.ARTICLE_NUMBER
                                             ORDER BY P.APPROVED_AT, P.ID ROWS UNBOUNDED PRECEDING) AS RUN
                  FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
                  JOIN {tmp} g ON g.RDC = {_P_SRC} AND g.ARTICLE_NUMBER = P.ARTICLE_NUMBER
                 WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0
                   AND UPPER(ISNULL(P.ALLOC_TYPE, '')) NOT IN ('GRT', 'FA', 'CONS'){_sc(scope, "P")}
            )
            SELECT ID, RDC, ST_CD, ARTICLE_NUMBER, SESSION_ID, MAJ_CAT, APPROVED_AT, PEND_QTY,
                   STATUS, KEY_PEND, AVAILABLE, GAP,
                   CASE WHEN STATUS = 'NO_MSA' OR RUN <= GAP THEN PEND_QTY
                        ELSE GAP - (RUN - PEND_QTY) END AS CUT
              FROM r
             WHERE STATUS = 'NO_MSA' OR RUN - PEND_QTY < GAP
             ORDER BY RDC, ARTICLE_NUMBER, APPROVED_AT, ID""")).mappings().all()
    finally:
        conn.execute(text(f"IF OBJECT_ID('tempdb..{tmp}') IS NOT NULL DROP TABLE {tmp}"))
    lines, skipped = [], 0
    for r in got:
        cut = int(round(float(r["CUT"] or 0)))
        if not r["ST_CD"]:           # no store on the row: a blank ST_CD would close every store
            skipped += 1
            continue
        if cut <= 0:
            continue
        whole = r["STATUS"] == "NO_MSA"
        lines.append({
            "src_rdc": r["RDC"], "st_cd": r["ST_CD"], "article_number": r["ARTICLE_NUMBER"],
            "session_id": r["SESSION_ID"], "qty": None if whole else cut, "why": _gap_why(r),
            "maj_cat": r["MAJ_CAT"], "status": r["STATUS"], "approved_at": r["APPROVED_AT"],
            "pend_qty": float(r["PEND_QTY"] or 0), "cut": float(cut),
            "key_pend": float(r["KEY_PEND"] or 0), "available": float(r["AVAILABLE"] or 0),
            "gap": float(r["GAP"] or 0),
        })
    return {"lines": lines, "keys": int(head[0] or 0), "no_msa_keys": int(head[1] or 0),
            "short_keys": int(head[0] or 0) - int(head[1] or 0), "gap_qty": float(head[2] or 0),
            "skipped_no_store": skipped}


@router.get("/pend-vs-msa-gap-adhoc-file")
def pend_vs_msa_gap_adhoc_file(
    rdc:     Optional[str] = Query(None),
    maj_cat: Optional[str] = Query(None),
    status:  Optional[str] = Query(None, pattern="^(NO_MSA|SHORT)$"),
    current_user: User = Depends(RequireAccess(PG_RECO, "EXPORT")),
    scope=Depends(get_data_scope),
):
    """The gap as an Adhoc Close upload file (Pending Allocation › Adhoc Close › Bulk upload):
    sheet AdhocClose = the upload's own columns, one row per pending row to close / cut;
    Gap detail = why each line is there; How to use."""
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            got = _gap_adhoc_lines(conn, rdc, maj_cat, status, scope)
    except Exception as e:
        logger.exception(f"[pend_alc] pend-vs-msa-gap-adhoc-file failed: {e}")
        raise HTTPException(500, str(e))
    lines = got["lines"]
    up = pd.DataFrame([{"SRC_RDC": ln["src_rdc"], "ST_CD": ln["st_cd"], "ARTICLE_NUMBER": ln["article_number"],
                        "SESSION_ID": ln["session_id"], "QTY": "" if ln["qty"] is None else ln["qty"],
                        "REASON": ln["why"]} for ln in lines], columns=ADHOC_CLOSE_COLS)
    det = pd.DataFrame([{
        "SRC_RDC": ln["src_rdc"], "ST_CD": ln["st_cd"], "ARTICLE_NUMBER": ln["article_number"],
        "SESSION_ID": ln["session_id"], "MAJ_CAT": ln["maj_cat"],
        "STATUS": "NO MSA" if ln["status"] == "NO_MSA" else "MSA SHORT",
        "APPROVED_AT (IST)": ln["approved_at"].strftime("%Y-%m-%d %H:%M") if ln["approved_at"] else "",
        "ROW PENDING": ln["pend_qty"], "TO CLOSE": ln["cut"],
        "ARTICLE PENDING (FRESH)": ln["key_pend"], "MSA FREE (STK - HOLD)": ln["available"],
        "ARTICLE GAP": ln["gap"]} for ln in lines])
    how = pd.DataFrame({"HOW TO USE": [
        "1. Check the AdhocClose sheet. Delete rows you want to keep; change QTY to close less.",
        "2. Pending Allocation > Adhoc Close > Bulk upload: pick this file, Check file, then Submit file.",
        "3. You are asked to confirm and to type remarks; they are saved with every row's REASON.",
        "QTY blank = the row's whole pending closes (NO MSA stock for the article).",
        "QTY = only that many pieces go (MSA SHORT: the article's gap, oldest pending first).",
        "Only FRESH pending is in this file; GRT pending is left alone.",
        f"Filters: SRC RDC {rdc or 'all'} / MAJ_CAT {maj_cat or 'all'} / {status or 'NO MSA + SHORT'}.",
        f"{len(lines)} lines for {got['keys']} articles ({got['no_msa_keys']} no MSA, {got['short_keys']} short), "
        f"gap {got['gap_qty']:.0f} pcs" + (f"; {got['skipped_no_store']} pending rows with no store left out"
                                           if got["skipped_no_store"] else ""),
    ]})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        up.to_excel(w, index=False, sheet_name="AdhocClose")
        ws = w.sheets["AdhocClose"]
        for col, width in zip("ABCDEF", (9, 8, 18, 22, 7, 60)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = "A2"
        det.to_excel(w, index=False, sheet_name="Gap detail")
        w.sheets["Gap detail"].freeze_panes = "A2"
        how.to_excel(w, index=False, sheet_name="How to use")
        w.sheets["How to use"].column_dimensions["A"].width = 110
    from app.core.ist_time import now_ist
    tag = status or "ALL"
    fname = f"PEND_VS_MSA_ADHOC_CLOSE_{tag}_{now_ist():%Y%m%d_%H%M}.xlsx"
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


class GapCloseRequest(BaseModel):
    rdc:     Optional[str] = None
    maj_cat: Optional[str] = None
    status:  Optional[Literal["NO_MSA", "SHORT"]] = None
    reason:  Optional[str] = None      # the remarks asked at the confirmation (needed to close)
    dry_run: bool = True


@router.post("/pend-vs-msa-gap-close")
def pend_vs_msa_gap_close(
    body: GapCloseRequest,
    current_user: User = Depends(RequireAccess(PG_ADHOC, "DELETE")),
    scope=Depends(get_data_scope),
):
    """Adhoc-close the gap straight from Reconciliation — the same lines as the file, through
    the same Adhoc Close (logged as ADHOC_CLOSE, revertable from the Operations Log).
    dry_run=true (the default) = what it would do, nothing written; closing needs remarks,
    saved with each row's reason."""
    remarks = (body.reason or "").strip()
    if not body.dry_run and not remarks:
        raise HTTPException(400, "Type remarks to adhoc close (they are saved on every row)")
    try:
        with _engine().connect() as conn:
            ensure_pend_alc_table(conn)
            got = _gap_adhoc_lines(conn, body.rdc, body.maj_cat, body.status, scope)
    except Exception as e:
        logger.exception(f"[pend_alc] pend-vs-msa-gap-close lines failed: {e}")
        raise HTTPException(500, str(e))
    gap = {k: got[k] for k in ("keys", "no_msa_keys", "short_keys", "gap_qty", "skipped_no_store")}
    gap["lines"] = len(got["lines"])
    gap["filters"] = {"rdc": body.rdc or None, "maj_cat": body.maj_cat or None, "status": body.status or None}
    if not got["lines"]:
        if not body.dry_run:
            raise HTTPException(400, "Nothing to close: no FRESH pending above its MSA stock for these filters")
        return {"success": True, "dry_run": True, "op_key": None, "input_keys": 0, "lines_total": 0,
                "lines": [], "line_rows": [], "pend_rows_touched": 0, "pend_rows_closed": 0,
                "pend_rows_cut": 0, "qty_asked": 0, "qty_cancelled": 0, "extra_ignored": 0,
                "lines_nothing_pending": 0, "history_rows_cancelled": 0, "gap": gap}
    rows = [{"rdc": ln["src_rdc"], "st_cd": ln["st_cd"], "article_number": ln["article_number"],
             "session_id": ln["session_id"] or None, "qty": ln["qty"],
             "reason": _join_reason(remarks, ln["why"])} for ln in got["lines"]]
    username = getattr(current_user, "username", None)
    try:
        out = _run_adhoc_close(rows, remarks or "Pending vs MSA gap", username, bool(body.dry_run),
                               " (pending vs MSA gap)")
    except AdhocCloseInputError as e:
        raise _adhoc_input_400(e.errors)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] pend-vs-msa-gap-close failed: {e}")
        raise HTTPException(500, str(e))
    out["gap"] = gap
    return out


# ---------------------------------------------------------------------------
# GET /pend-alc/trend + /pend-alc/trend/rows — Pending Trend (user, 2026-11-19)
# How pending moved between two dates at a chosen level (MAJ_CAT, store × MAJ_CAT,
# store × option, VAR_ART, store × VAR_ART), rebuilt from the ledger's own dates
# (app/services/pend_alc_trend.py), and the ledger rows behind any figure. Read only;
# 15–35 s on the live ledger, so the page calls both as background calls. The same view
# again (another trend measure, back from a drill) comes from a 10-minute cache.
# ---------------------------------------------------------------------------
PG_TREND = "PAGE_PEND_TREND"


def _num(v: float):
    """A figure for the page: whole numbers as int, the rest rounded (smaller JSON)."""
    r = round(float(v or 0), 3)
    return int(r) if r == int(r) else r


def _trend_filter_args(src_rdc, st_cd, maj_cat, gen_art, clr, article, alloc_type, source, way=None) -> dict:
    return {"src_rdc": src_rdc, "st_cd": st_cd, "maj_cat": maj_cat, "gen_art": gen_art,
            "clr": clr, "article": article, "alloc_type": alloc_type, "source": source, "way": way}


@router.get("/trend")
def pend_alc_trend(
    date_from: str = Query(..., description="YYYY-MM-DD — pending at the start of this day is the opening"),
    date_to: str = Query(..., description="YYYY-MM-DD — pending at the end of this day is the closing"),
    level: str = Query("MAJ_CAT", description="MAJ_CAT | OPT | VAR_ART (all stores) · ST_MAJ_CAT | ST_OPT | ST_VAR_ART (store-wise)"),
    bucket: str = Query("DAY", description="DAY | WEEK | MONTH — one trend column each"),
    metric: str = Query("ALLOC", description="ALLOC | DO | CLOSED | PEND (pending at the end of each column)"),
    src_rdc: Optional[str] = Query(None, description="dispatch warehouse(s), CSV"),
    st_cd: Optional[str] = Query(None, description="store(s), CSV; (blank) = no store"),
    maj_cat: Optional[str] = Query(None, description="MAJ_CAT(s), CSV"),
    gen_art: Optional[str] = Query(None, description="GEN_ART_NUMBER(s), CSV"),
    clr: Optional[str] = Query(None, description="CLR(s), CSV"),
    article: Optional[str] = Query(None, description="ARTICLE_NUMBER(s), CSV"),
    alloc_type: Optional[str] = Query(None, description="FRESH / GRT, CSV"),
    source: Optional[str] = Query(None, description="AUTO / MANUAL / 1SZ, CSV"),
    way: Optional[str] = Query(None, description="how it was allocated, CSV: AUTO RL / AUTO TBC / AUTO TBL / MANUAL / MANUAL GRT / 1SZ"),
    refresh: bool = Query(False, description="true = read the ledger again, not the 10-minute cache"),
    current_user: User = Depends(RequireAccess(PG_TREND)),
    scope=Depends(get_data_scope),
):
    from app.services import pend_alc_trend as T
    metric = (metric or "ALLOC").upper()
    if metric not in T.METRICS:
        raise HTTPException(400, f"Trend measure '{metric}' must be one of {', '.join(T.METRICS)}")
    try:
        f = T.normalise_filters(_trend_filter_args(src_rdc, st_cd, maj_cat, gen_art, clr, article,
                                                   alloc_type, source, way))
        scope_sql = _sc(scope, "P")
        key = ("trend", date_from, date_to, (level or "").upper(), (bucket or "").upper(),
               repr(sorted(f.items())), scope_sql)
        out = None if refresh else T.cache_get(key)
        cached = out is not None
        if out is None:
            with _engine().connect() as conn:
                out = T.build_trend(conn, date_from, date_to, level, bucket, f, scope_sql)
            T.cache_put(key, out)
    except T.TrendInputError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[pend_alc] trend failed: {e}")
        raise HTTPException(500, str(e))
    ways = out.get("ways") or []
    wix = {w: i for i, w in enumerate(ways)}
    data = {k: v for k, v in out.items() if k not in ("table", "series")}
    data["series"] = [{**{k: (_num(v) if isinstance(v, float) else v) for k, v in sr.items() if k != "ways"},
                       "ways": [[wix[w], *[_num(x) for x in vals]] for w, vals in sr["ways"].items()]}
                      for sr in out["series"]]
    # every row (user 2026-11-20: "NEED COMPLETE DATA"), column-wise — see T.emit_rows
    data.update(rows=T.emit_rows(out, metric), metric=metric, cached=cached)
    # ~2 lakh rows: written straight to JSON (FastAPI's encoder would walk every figure)
    return Response(json.dumps({"success": True, "data": data}, separators=(",", ":"), default=str),
                    media_type="application/json")


@router.get("/trend/rows")
def pend_alc_trend_rows(
    date_from: str = Query(...),
    date_to: str = Query(...),
    which: str = Query("ALL", description="ALL = every row in the range; PEND = pending at the end of To"),
    src_rdc: Optional[str] = Query(None),
    st_cd: Optional[str] = Query(None),
    maj_cat: Optional[str] = Query(None),
    gen_art: Optional[str] = Query(None),
    clr: Optional[str] = Query(None),
    article: Optional[str] = Query(None),
    alloc_type: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    way: Optional[str] = Query(None),
    cols: Optional[str] = Query(None, description="JSON {column: GhTable filter} - applied over every row"),
    q: Optional[str] = Query(None, description="the table's search box (comma = or), over every row"),
    sort_key: str = Query("approved_at"),
    sort_dir: str = Query("asc"),
    values: bool = Query(False, description="true = each column's value list (cascading) too"),
    current_user: User = Depends(RequireAccess(PG_TREND)),
    scope=Depends(get_data_scope),
):
    """The ledger rows behind a trend figure, each with its whole life (approved, DO,
    adhoc cut / close, pending at the end of To). Column filters, search and sort run over every
    row; the first 5,000 in that order are sent, with the count and totals of all of them."""
    import json as _json
    from app.services import pend_alc_trend as T
    try:
        col_filters = _json.loads(cols) if cols else {}
        if not isinstance(col_filters, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "cols must be a JSON object of column filters")
    try:
        args = _trend_filter_args(src_rdc, st_cd, maj_cat, gen_art, clr, article, alloc_type, source, way)
        with _engine().connect() as conn:
            if values:
                with _engine().connect() as conn2:      # the value lists read alongside, not after
                    out = T.trend_rows(conn, date_from, date_to, args, _sc(scope, "P"), which,
                                       col_filters=col_filters, q=q or "", sort_key=sort_key,
                                       sort_dir=sort_dir, with_values=True, values_conn=conn2)
            else:
                out = T.trend_rows(conn, date_from, date_to, args, _sc(scope, "P"), which,
                                   col_filters=col_filters, q=q or "", sort_key=sort_key, sort_dir=sort_dir)
    except T.TrendInputError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.exception(f"[pend_alc] trend rows failed: {e}")
        raise HTTPException(500, str(e))
    out["rows"] = [{k: (_num(v) if isinstance(v, float) else v) for k, v in r.items()} for r in out["rows"]]
    out["totals"] = {k: _num(v) for k, v in out["totals"].items()}
    return {"success": True, "data": out}


@router.get("/trend/values")
def pend_alc_trend_values(
    date_from: str = Query(...),
    date_to: str = Query(...),
    src_rdc: Optional[str] = Query(None),
    st_cd: Optional[str] = Query(None),
    maj_cat: Optional[str] = Query(None),
    gen_art: Optional[str] = Query(None),
    clr: Optional[str] = Query(None),
    article: Optional[str] = Query(None),
    alloc_type: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    way: Optional[str] = Query(None),
    refresh: bool = Query(False),
    current_user: User = Depends(RequireAccess(PG_TREND)),
    scope=Depends(get_data_scope),
):
    """The Pending Trend filter lists: distinct SRC RDC / store / MAJ_CAT / GEN_ART / VAR_ART /
    way / type / source values of the range's ledger rows with their rows and pending at the end;
    each list cascades on the other filters. GEN_ART / VAR_ART: the 2,000 with the most pending."""
    from app.services import pend_alc_trend as T
    try:
        f = T.normalise_filters(_trend_filter_args(src_rdc, st_cd, maj_cat, gen_art, clr, article,
                                                   alloc_type, source, way))
        scope_sql = _sc(scope, "P")
        key = ("values", date_from, date_to, repr(sorted(f.items())), scope_sql)
        out = None if refresh else T.cache_get(key)
        if out is None:
            with _engine().connect() as conn:
                out = T.filter_values(conn, date_from, date_to, f, scope_sql)
            T.cache_put(key, out)
    except T.TrendInputError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.exception(f"[pend_alc] trend values failed: {e}")
        raise HTTPException(500, str(e))
    return {"success": True, "data": out}
