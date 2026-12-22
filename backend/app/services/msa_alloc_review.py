"""
msa_alloc_review.py — MSA vs Alloc review (Reports › MSA vs Alloc review).

After every allocation run the planner reviews, per grid (MJ plus every active
Grid Builder grid), what the run had to work with and what it did:

    DISP_Q, MBQ before growth (MBQ@100%) and after (MBQ@<growth>%), opening
    store stock (OP_STK), opening requirement (REQ_OP), what shipped / held,
    the MSA the run saw, what MSA is left, what requirement is left, how many
    stores are still short — and, at national level, a PARAMETER bucket.

Grain:
    national  one row per (MAJ_CAT, grid value)  — MJ's grid value is ''
    store     one row per (MAJ_CAT, grid value, WERKS)
    option    one row per (GEN_ART_NUMBER, CLR, OPT_TYPE) for one store × MAJ_CAT

Sources — the run's own snapshots, never the live tables (the live ones move on
after Approve; see usp_ars_alloc_batch_summary):
    ARS_LISTING_WORKING_HISTORY, else _PARKED (PARK_STATUS PARKED, then REJECTED)
    ARS_ALLOC_HISTORY,           else _PARKED
    ARS_MSA_TOTAL_HISTORY,       else _PARKED, else live ARS_MSA_TOTAL ('LIVE')
    BATCH_ID = the listing SESSION_ID (same run id).

Formulas (store grain, per grid prefix p, attribute column a):
    DISP_Q   = p_DISP_Q          MBQ_ORIG = p_MBQ_ORIG     MBQ    = p_MBQ
    REQ_ORIG = p_REQ_ORIG        REQ_OP   = p_REQ (after growth — what the
                                            allocator started from)
    OP_STK   = MJ_STK_TTL_ORIG for MJ; Σ option STK_TTL for other grids (raw
               stock — the stored p_STK_TTL has excess stock taken out)
    SHIP / HOLD / POOL_USED = Σ alloc rows of the store × MAJ_CAT × value
    REQ_REM  = MAX(REQ_OP − SHIP, 0) — the engine's own post-walk rule for
               MJ_REQ_REM, applied to every grid (only MJ and MERGE_RNG_SEG
               store a *_REQ_REM column)
National = Σ over stores, plus
    MSA_QTY  = Σ FNL_Q of the run's MSA, mapped to the grid value through the
               run's listing (article → value), so MSA and shipments use the
               same attribute values. MSA articles absent from the listing land
               in '(NOT LISTED)'.
    MSA_REM  = MSA_QTY − POOL_USED
    PARAMETER = MSA_REM ÷ MJ requirement left (MJ rows: REQ_REM; grid values:
                MJ_REQ_REM, the MJ split) — the position after the run, since
                2026-10-26 (was MSA_QTY ÷ REQ_OP): ZERO STOCK · STK <5% ·
                STK <=10% · STK <=20% · STK <=50% · STK <=100% · EXCESS STK
                (NO REQ when both are 0). Rows of older builds are re-bucketed
                on read (param_of_row).
    STOCK_LEFT_SHORT = 1 when REQ_REM > 0 and MSA_REM > 0.5 × REQ_REM
    Fill rate after the run, bottom-up (user 2026-11-26): per store
    FILL_QTY = MIN(MAX(OP_STK + SHIP, 0), MBQ) — stock above the MBQ is not
    counted (MBQ 100, stock 150 → 100) — and FILL_PCT = FILL_QTY ÷ MBQ; a
    MAJ_CAT (group, total) = Σ FILL_QTY ÷ Σ MBQ over its stores, so one
    store's surplus never fills another. FILL_LOW: a store below FILL_MIN
    (80 %); on MAJ_CAT rows the number of such stores (fill_by_majcat, with
    the stores per band <50 / <80 / <100 / full). No plan (MBQ 0): no fill.
    Added on read, not stored.

Storage (built once per batch; the listing snapshot is ~7.6M rows with only a
SESSION_ID index, so live drilling would rescan it on every click):
    ARS_RPT_MSA_ALLOC_NAT    national rows for every grid
    ARS_RPT_MSA_ALLOC_STORE  MJ store rows for the whole batch; other grids'
                             store rows are added per MAJ_CAT on first drill
    ARS_RPT_MSA_ALLOC_DRILL  which (batch, grid, MAJ_CAT) store sets exist
    ARS_RPT_MSA_ALLOC_BUILD  one row per batch: status, sources, timings
    ARS_RPT_MSA_ALLOC_WHY    why MSA was left while stores stayed short —
                             reasons per MAJ_CAT (msa_alloc_why.py)
    ARS_RPT_MSA_ALLOC_SLOC   opening store stock by SLOC (msa_alloc_sloc.py)
    ARS_RPT_MSA_ALLOC_FIT    could still go of a MAJ_CAT, every grid, and its
                             MSA options national (msa_alloc_fit.fit_all)
    ARS_RPT_MSA_ALLOC_STOPT  each store's options of a MAJ_CAT (allocator and
                             listing), written with the FIT row
    ARS_RPT_MSA_ALLOC_SNAP   (Business Rule RPT_REVIEW_SNAP, 2026-12-14) one row
                             per run copied once into ARS_RPT_MSA_ALLOC_SNAP_
                             LISTING / _ALLOC / _MSA__<batch>, clustered by
                             MAJ_CAT; resolve_sources hands every reader the copy
The build runs in a background thread when a run is approved (listing.py
approve_parked_run; it reads the HISTORY snapshot the approve has just
written). /listing/retry-failed refreshes a review that already exists. A batch
with no review (a parked run, a run approved before this, a failed build) is
generated from the page (POST /msa-alloc-review/build). The build also reads
live tables (queue status, vw_master_product, Grid Builder, the MSA live
fallback when the batch has no MSA snapshot), so a late generate takes those
as they are then.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.database.session import get_data_engine
from app.services.pend_types import clothing_sql

NAT_TABLE = "ARS_RPT_MSA_ALLOC_NAT"
STORE_TABLE = "ARS_RPT_MSA_ALLOC_STORE"
DRILL_TABLE = "ARS_RPT_MSA_ALLOC_DRILL"
BUILD_TABLE = "ARS_RPT_MSA_ALLOC_BUILD"
WHY_TABLE = "ARS_RPT_MSA_ALLOC_WHY"            # why MSA was left (msa_alloc_why.py)
WHY_DONE_TABLE = "ARS_RPT_MSA_ALLOC_WHY_DONE"  # which (batch, grid, MAJ_CAT) WHY sets exist
SLOC_TABLE = "ARS_RPT_MSA_ALLOC_SLOC"            # opening store stock by SLOC (msa_alloc_sloc.py)
SLOC_DONE_TABLE = "ARS_RPT_MSA_ALLOC_SLOC_DONE"
GH_TABLE = "ARS_RPT_MSA_ALLOC_GH"                # which grids the run applied per MAJ_CAT (GH_<grid>)
FIT_TABLE = "ARS_RPT_MSA_ALLOC_FIT"              # could still go of a MAJ_CAT, every grid (msa_alloc_fit.fit_all)
STOPT_TABLE = "ARS_RPT_MSA_ALLOC_STOPT"          # each store's options of a MAJ_CAT, saved with the FIT read
QUEUE_TABLE = "ARS_ALLOC_MAJCAT_QUEUE"
SESSIONS_TABLE = "ARS_LISTING_SESSIONS"

LISTING_HIST, LISTING_PARK = "ARS_LISTING_WORKING_HISTORY", "ARS_LISTING_WORKING_PARKED"
ALLOC_HIST, ALLOC_PARK = "ARS_ALLOC_HISTORY", "ARS_ALLOC_PARKED"
MSA_HIST, MSA_PARK, MSA_LIVE = "ARS_MSA_TOTAL_HISTORY", "ARS_MSA_TOTAL_PARKED", "ARS_MSA_TOTAL"

MJ = "MJ"
NOT_LISTED = "(NOT LISTED)"
BLANK = "(BLANK)"
RETENTION_DAYS = 30          # matches the history TTL; older builds are purged
STALE_RUNNING_SEC = 3 * 3600  # a RUNNING build older than this is presumed dead

# Upper bound (ratio MSA ÷ REQ_OP) → label. "<5%" is strict, the rest inclusive.
PARAM_BUCKETS = [
    ("STK <5%", 0.05, "<"),
    ("STK <=10%", 0.10, "<="),
    ("STK <=20%", 0.20, "<="),
    ("STK <=50%", 0.50, "<="),
    ("STK <=100%", 1.00, "<="),
]
PARAM_ORDER = ["ZERO STOCK"] + [b[0] for b in PARAM_BUCKETS] + ["EXCESS STK", "NO REQ"]
STOCK_LEFT_FACTOR = 0.5
FILL_MIN = 80          # a store filled below this % of its MBQ after the run is counted
# fill bands of a store (% of MBQ after the run): below 50, below FILL_MIN, below 100, full
FILL_BANDS = ("LT50", "LT80", "LT100", "FULL")


def store_fill(mbq, stk, ship) -> Dict[str, Any]:
    """One store's fill after the run: FILL_QTY = MIN(MAX(stock + shipped, 0), MBQ)
    (stock above the MBQ is not counted), FILL_PCT = FILL_QTY ÷ MBQ × 100,
    FILL_LOW = 1 below FILL_MIN, FILL_BAND. No plan (MBQ 0): FILL_PCT None."""
    mbq = float(mbq or 0)
    if mbq <= 0:
        return {"FILL_QTY": 0.0, "FILL_PCT": None, "FILL_LOW": 0, "FILL_BAND": None}
    q = min(max(float(stk or 0) + float(ship or 0), 0.0), mbq)
    band = ("LT50" if q < 0.5 * mbq else "LT80" if q < FILL_MIN / 100 * mbq
            else "LT100" if q < mbq else "FULL")
    return {"FILL_QTY": q, "FILL_PCT": round(q / mbq * 100, 2), "FILL_LOW": int(q < FILL_MIN / 100 * mbq),
            "FILL_BAND": band}


def fill_by_majcat(conn, batch_id: str) -> Dict[str, Dict[str, Any]]:
    """MAJ_CAT → fill after the run over its MJ store rows: MBQ (stores with a
    plan), FILL_QTY = Σ MIN(MAX(OP_STK + SHIP, 0), MBQ), PLANNED stores, and the
    stores per band (FILL_LT50 / FILL_LT80 / FILL_LT100 / FILL_FULL) — FILL_LOW =
    LT50 + LT80, the stores below FILL_MIN. Same rule as store_fill."""
    lo = FILL_MIN / 100
    rows = conn.execute(text(f"""
        WITH s AS (
            SELECT MAJ_CAT, ISNULL(MBQ, 0) AS MBQ,
                   CASE WHEN ISNULL(MBQ, 0) <= 0 THEN 0
                        WHEN ISNULL(OP_STK, 0) + ISNULL(SHIP_QTY, 0) >= MBQ THEN MBQ
                        WHEN ISNULL(OP_STK, 0) + ISNULL(SHIP_QTY, 0) <= 0 THEN 0
                        ELSE ISNULL(OP_STK, 0) + ISNULL(SHIP_QTY, 0) END AS Q
            FROM {STORE_TABLE} WITH (NOLOCK)
            WHERE BATCH_ID = :bid AND GRID = N'{MJ}'
        )
        SELECT MAJ_CAT, SUM(CASE WHEN MBQ > 0 THEN MBQ ELSE 0 END) AS MBQ, SUM(Q) AS FILL_QTY,
               SUM(CASE WHEN MBQ > 0 THEN 1 ELSE 0 END) AS PLANNED,
               SUM(CASE WHEN MBQ > 0 AND Q < 0.5 * MBQ THEN 1 ELSE 0 END) AS FILL_LT50,
               SUM(CASE WHEN MBQ > 0 AND Q >= 0.5 * MBQ AND Q < {lo} * MBQ THEN 1 ELSE 0 END) AS FILL_LT80,
               SUM(CASE WHEN MBQ > 0 AND Q >= {lo} * MBQ AND Q < MBQ THEN 1 ELSE 0 END) AS FILL_LT100,
               SUM(CASE WHEN MBQ > 0 AND Q >= MBQ THEN 1 ELSE 0 END) AS FILL_FULL
        FROM s GROUP BY MAJ_CAT"""), {"bid": batch_id}).mappings()
    out = {}
    for r in rows:
        d = {k: (float(r[k] or 0) if k in ("MBQ", "FILL_QTY") else int(r[k] or 0))
             for k in ("MBQ", "FILL_QTY", "PLANNED", "FILL_LT50", "FILL_LT80", "FILL_LT100", "FILL_FULL")}
        d["FILL_LOW"] = d["FILL_LT50"] + d["FILL_LT80"]
        out[r["MAJ_CAT"]] = d
    return out

# Metric columns shared by the national and store tables, in template order.
_STORE_METRICS = ["DISP_Q", "MBQ_ORIG", "MBQ", "OP_STK", "REQ_ORIG", "REQ_OP",
                  "SHIP_RL", "SHIP_TBC", "SHIP_TBL", "SHIP_QTY", "HOLD_QTY",
                  "POOL_USED", "REQ_REM", "OPTS_LISTED", "OPTS_SHIPPED"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _engine():
    return get_data_engine()


def _q(name: str) -> str:
    return f"[{name}]"


def _table_exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"dbo.{name}"}).scalar())


def _cols(conn, table: str) -> set:
    return {r[0].upper() for r in conn.execute(text(
        "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(:t)"), {"t": f"dbo.{table}"}).fetchall()}


def val_expr(col_sql: Optional[str]) -> str:
    """Grid value as stored in the report: trimmed, upper-cased text, blanks
    named. Upper-cased because the collation is case-insensitive: 'P' and 'p'
    (both on L_CIG_PANT × RNG_SEG, 2026-10-22) group together, and without a
    fixed case the label shown flips between builds."""
    if not col_sql:
        return "N''"
    return (f"ISNULL(NULLIF(UPPER(LTRIM(RTRIM(CAST({col_sql} AS NVARCHAR(200))))), N''), N'{BLANK}')")


def parameter_sql(msa: str, req: str) -> str:
    """PARAMETER bucket from MSA_QTY and REQ_OP expressions."""
    whens = "".join(
        f" WHEN {msa} {op} {bound} * {req} THEN N'{label}'" for label, bound, op in PARAM_BUCKETS
    )
    return (f"CASE WHEN {req} <= 0 AND {msa} <= 0 THEN N'NO REQ'"
            f" WHEN {msa} <= 0 THEN N'ZERO STOCK'"
            f" WHEN {req} <= 0 THEN N'EXCESS STK'"
            f"{whens} ELSE N'EXCESS STK' END")


def parameter_of(msa: float, req: float) -> str:
    """Python twin of parameter_sql — used by tests and the export."""
    msa, req = float(msa or 0), float(req or 0)
    if req <= 0 and msa <= 0:
        return "NO REQ"
    if msa <= 0:
        return "ZERO STOCK"
    if req <= 0:
        return "EXCESS STK"
    for label, bound, op in PARAM_BUCKETS:
        if (msa < bound * req) if op == "<" else (msa <= bound * req):
            return label
    return "EXCESS STK"


# ---------------------------------------------------------------------------
# Grids
# ---------------------------------------------------------------------------
def list_grids(conn) -> List[Dict[str, Any]]:
    """Active, non-pivot Grid Builder grids in Grid Builder order. MJ first.
    grid = column prefix (MJ_FAB → FAB); attr = the hierarchy column beyond
    WERKS/MAJ_CAT (None for MJ). group / sec_cap / sec_cap_pct: whether the
    allocator enforces the grid — Primary grids always, Secondary ones only
    with sec_cap_applicable (cap = sec_cap_pct % of MBQ_ORIG)."""
    bcols = _cols(conn, "ARS_GRID_BUILDER")
    flags = ", ".join(
        (f"{c}" if c.upper() in bcols else f"CAST(NULL AS NVARCHAR(50)) AS {c}")
        for c in ("grid_group", "sec_cap_applicable", "sec_cap_pct"))
    rows = conn.execute(text(f"""
        SELECT grid_name, hierarchy_columns, ISNULL(seq, 999) AS seq, {flags}
        FROM ARS_GRID_BUILDER WITH (NOLOCK)
        WHERE UPPER(status) = 'ACTIVE' AND ISNULL(pivot_only, 0) = 0
        ORDER BY ISNULL(seq, 999), id
    """)).fetchall()
    out: List[Dict[str, Any]] = []
    for row in rows:
        name, hier = row[0], row[1]
        group, sec_cap, sec_pct = (list(row[3:6]) + [None, None, None])[:3]
        gname = str(name).upper()
        prefix = gname[3:] if gname.startswith("MJ_") else gname
        try:
            cols = [c.upper() for c in (json.loads(hier) if isinstance(hier, str) else (hier or []))]
        except Exception:
            cols = []
        extra = [c for c in cols if c not in ("WERKS", "MAJ_CAT")]
        if prefix != MJ and len(extra) != 1:
            continue  # only single-attribute grids have a "grid value"
        out.append({"grid": prefix, "grid_name": gname,
                    "attr": None if prefix == MJ else extra[0],
                    "group": "Primary" if prefix == MJ else (str(group) if group else None),
                    "sec_cap": bool(sec_cap) if sec_cap is not None else None,
                    "sec_cap_pct": float(sec_pct) if sec_pct is not None else None})
    if not any(g["grid"] == MJ for g in out):
        out.insert(0, {"grid": MJ, "grid_name": MJ, "attr": None, "group": "Primary",
                       "sec_cap": None, "sec_cap_pct": None})
    out.sort(key=lambda g: 0 if g["grid"] == MJ else 1)
    return out


def grid_columns(g: Dict[str, Any]) -> Dict[str, str]:
    p = g["grid"]
    return {"DISP_Q": f"{p}_DISP_Q", "MBQ_ORIG": f"{p}_MBQ_ORIG", "MBQ": f"{p}_MBQ",
            "REQ_ORIG": f"{p}_REQ_ORIG", "REQ_OP": f"{p}_REQ"}


def usable_grids(conn, src: "Sources") -> List[Dict[str, Any]]:
    """Grids whose columns exist on this run's listing and alloc snapshots."""
    lcols, acols = _cols(conn, src.listing), _cols(conn, src.alloc) if src.alloc else set()
    out = []
    for g in list_grids(conn):
        need = list(grid_columns(g).values()) + ([g["attr"]] if g["attr"] else [])
        if all(c.upper() in lcols for c in need) and (not g["attr"] or g["attr"].upper() in acols):
            out.append(g)
    return out


# ---------------------------------------------------------------------------
# Sources — where this run's snapshots live
# ---------------------------------------------------------------------------
@dataclass
class Sources:
    batch_id: str
    listing: Optional[str] = None
    listing_status: Optional[str] = None
    alloc: Optional[str] = None
    alloc_status: Optional[str] = None
    alloc_src: Optional[str] = None
    msa: str = MSA_LIVE
    msa_status: Optional[str] = None
    rem_src: Optional[str] = None
    msa_src: str = "LIVE"
    params: Dict[str, Any] = field(default_factory=dict)

    def where(self, alias: str, which: str) -> str:
        status = {"listing": self.listing_status, "alloc": self.alloc_status,
                  "msa": self.msa_status}[which]
        if which == "msa" and self.msa == MSA_LIVE:
            return (f"{alias}.sequence_id = (SELECT MAX(sequence_id) FROM {MSA_LIVE} WITH (NOLOCK))")
        cond = f"{alias}.SESSION_ID = :bid"
        if status:
            cond += f" AND {alias}.PARK_STATUS = :st_{which}"
        return cond

    def bind(self, **extra) -> Dict[str, Any]:
        p = {"bid": self.batch_id}
        for which, st in (("listing", self.listing_status), ("alloc", self.alloc_status),
                          ("msa", self.msa_status)):
            if st:
                p[f"st_{which}"] = st
        p.update(extra)
        return p


def _locate(conn, hist: str, park: str, bid: str):
    """(table, park_status, label) — HISTORY first, then PARKED, then REJECTED."""
    if _table_exists(conn, hist) and conn.execute(text(
            f"SELECT TOP 1 1 FROM {hist} WITH (NOLOCK) WHERE SESSION_ID = :b"), {"b": bid}).first():
        return hist, None, "HISTORY"
    if _table_exists(conn, park):
        st = conn.execute(text(f"""
            SELECT TOP 1 PARK_STATUS FROM {park} WITH (NOLOCK)
            WHERE SESSION_ID = :b AND PARK_STATUS IN ('PARKED', 'REJECTED')
            ORDER BY CASE PARK_STATUS WHEN 'PARKED' THEN 0 ELSE 1 END
        """), {"b": bid}).scalar()
        if st:
            return park, st, st
    return None, None, None


def resolve_sources(conn, batch_id: str, snap: bool = True) -> Sources:
    """Where the run's rows are: HISTORY / PARKED / REJECTED snapshot of the
    listing, allocation and MSA. With snap (default) and a READY copy of the run
    made from those same snapshots (Business Rule RPT_REVIEW_SNAP), the copy
    tables are returned instead — same rows, same columns, rem_src / msa_src
    keep the snapshot's label."""
    s = Sources(batch_id=batch_id)
    s.listing, s.listing_status, s.rem_src = _locate(conn, LISTING_HIST, LISTING_PARK, batch_id)
    s.alloc, s.alloc_status, s.alloc_src = _locate(conn, ALLOC_HIST, ALLOC_PARK, batch_id)
    msa, msa_st, msa_lbl = _locate(conn, MSA_HIST, MSA_PARK, batch_id)
    if msa:
        s.msa, s.msa_status, s.msa_src = msa, msa_st, msa_lbl
    if snap and s.listing:
        _use_snap(conn, s)
    return s


# ---------------------------------------------------------------------------
# One copy of the run (2026-12-14, Business Rule RPT_REVIEW_SNAP). The history
# snapshots are heaps with only a SESSION_ID index (listing: ~1 billion rows /
# 865 GB), so every "SESSION_ID = :bid AND MAJ_CAT = :mc" read fetched every row
# of the run (~10 million) and threw the other MAJ_CATs away: 30-60 s per MAJ_CAT
# on first open, 3.7 h for the pre-build. The review build now copies the run's
# rows once (SELECT … WITH the SESSION_ID index) into one table per source and
# run, clustered by MAJ_CAT, page-compressed. Every column is copied, so each
# reader's column checks (_cols) see exactly what the snapshot has. The marker
# row (SNAP_TABLE) is READY only after a full copy; a rebuild drops the run's
# copy first (its rows may have changed: retry-failed, approve), and a reader
# whose snapshot label no longer matches the copy's (PARKED → HISTORY) reads
# the snapshot itself. Copies of the newest N runs are kept (N = the rule's
# value); the rule off = no copy, every reader reads the snapshots as before.
# ---------------------------------------------------------------------------
SNAP_TABLE = "ARS_RPT_MSA_ALLOC_SNAP"
SNAP_RULE = "RPT_REVIEW_SNAP"
SNAP_KEYS = {"LISTING": ("MAJ_CAT", "GEN_ART_NUMBER", "CLR", "WERKS"),
             "ALLOC": ("MAJ_CAT", "GEN_ART_NUMBER", "CLR", "WERKS"),
             "MSA": ("MAJ_CAT", "GEN_ART_NUMBER", "CLR", "RDC")}
SNAP_MIN_FREE_GB = 40           # no copy when the data drive would have less free than this


def snap_keep() -> int:
    """Runs whose copy is kept; 0 = the rule is off (no copy, no reads from copies)."""
    try:
        from app.services.business_rules import rule_value
        v = rule_value(SNAP_RULE, None)
        return max(int(float(v)), 0) if v is not None else 0
    except Exception as e:
        logger.warning(f"[msa-alloc] {SNAP_RULE} not read, copy off: {e}")
        return 0


def snap_name(kind: str, batch_id: str) -> str:
    bid = str(batch_id)
    safe = re.sub(r"[^A-Za-z0-9_]", "_", bid)[:60]
    if safe != bid:   # two batch ids that differ only in odd characters still get their own tables
        safe += "_" + hashlib.md5(bid.encode("utf-8")).hexdigest()[:6]
    return f"{SNAP_TABLE}_{kind}__{safe}"


def _use_snap(conn, s: Sources) -> None:
    """Point s at the run's READY copy when its labels still match the snapshots."""
    if not snap_keep() or not _table_exists(conn, SNAP_TABLE):
        return
    r = conn.execute(text(f"""
        SELECT LISTING_TBL, LISTING_SRC, ALLOC_TBL, ALLOC_SRC, MSA_TBL, MSA_SRC
        FROM {SNAP_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND STATUS = 'READY'
    """), {"b": s.batch_id}).mappings().first()
    if not r:
        return
    msa_lbl = s.msa_src if s.msa != MSA_LIVE else None
    if (r["LISTING_SRC"], r["ALLOC_SRC"], r["MSA_SRC"]) != (s.rem_src, s.alloc_src, msa_lbl):
        return
    tables = [t for t in (r["LISTING_TBL"], r["ALLOC_TBL"], r["MSA_TBL"]) if t]
    if not all(_table_exists(conn, t) for t in tables):
        return
    s.listing, s.listing_status = r["LISTING_TBL"], None
    if r["ALLOC_TBL"]:
        s.alloc, s.alloc_status = r["ALLOC_TBL"], None
    if r["MSA_TBL"]:
        s.msa, s.msa_status = r["MSA_TBL"], None


def _session_index(conn, table: str) -> Optional[str]:
    """The table's index led by SESSION_ID (the history heaps have one), for the copy's hint."""
    try:
        return conn.execute(text("""
            SELECT TOP 1 i.name FROM sys.indexes i
            JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
                                     AND ic.key_ordinal = 1
            JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
            WHERE i.object_id = OBJECT_ID(:t) AND c.name = 'SESSION_ID'
              AND i.is_disabled = 0 AND i.type IN (1, 2)
            ORDER BY i.type
        """), {"t": f"dbo.{table}"}).scalar()
    except Exception:
        return None


def _free_gb(conn) -> Optional[float]:
    """Free space on the drive of the database's data files (None: cannot tell)."""
    try:
        v = conn.execute(text("""
            SELECT MIN(vs.available_bytes) / 1073741824.0
            FROM sys.database_files f CROSS APPLY sys.dm_os_volume_stats(DB_ID(), f.file_id) vs
            WHERE f.type = 0
        """)).scalar()
        return float(v) if v is not None else None
    except Exception:
        conn.rollback()
        return None


def _drop_snap(conn, batch_id: str) -> None:
    """Remove the run's marker row and copy tables (marker first: new reads go to the snapshots)."""
    conn.execute(text(f"DELETE FROM {SNAP_TABLE} WHERE BATCH_ID = :b"), {"b": batch_id})
    conn.commit()
    for kind in SNAP_KEYS:
        t = snap_name(kind, batch_id)
        if _table_exists(conn, t):
            conn.execute(text(f"DROP TABLE {_q(t)}"))
    conn.commit()


def _copy_one(conn, kind: str, table: str, status: Optional[str], batch_id: str) -> int:
    """SELECT the run's rows of one snapshot into its copy table, clustered by
    MAJ_CAT, page-compressed: the empty table first, then one INSERT … TABLOCK."""
    new = snap_name(kind, batch_id)
    ix = _session_index(conn, table)
    hint = f"NOLOCK, INDEX({_q(ix)})" if ix else "NOLOCK"
    where = "SESSION_ID = :b" + (" AND PARK_STATUS = :st" if status else "")
    p = {"b": batch_id, **({"st": status} if status else {})}
    conn.execute(text(f"SELECT TOP 0 * INTO {_q(new)} FROM {_q(table)} WITH (NOLOCK)"))
    meta = conn.execute(text("""
        SELECT c.name, c.max_length, c.system_type_id, c.is_identity
        FROM sys.columns c WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id
    """), {"t": f"dbo.{new}"}).fetchall()
    by_name = {m[0].upper(): m for m in meta}
    # key columns that can be in an index: present, not (N)VARCHAR(MAX) / text / image / xml
    keys = [k for k in SNAP_KEYS[kind] if k in by_name and by_name[k][1] != -1
            and by_name[k][2] not in (34, 35, 99, 241)]
    if keys:
        cols = ", ".join(_q(by_name[k][0]) for k in keys)
        try:
            conn.execute(text(f"CREATE CLUSTERED INDEX CX_SNAP ON {_q(new)} ({cols}) "
                              f"WITH (DATA_COMPRESSION = PAGE)"))
        except Exception as e:   # an edition without compression: same index, not compressed
            logger.warning(f"[msa-alloc] {new}: page compression skipped ({e})")
            conn.execute(text(f"CREATE CLUSTERED INDEX CX_SNAP ON {_q(new)} ({cols})"))
    names = [m[0] for m in meta if m[2] != 189]     # a rowversion column fills itself
    col_list = ", ".join(_q(n) for n in names)
    ins = (f"INSERT INTO {_q(new)} WITH (TABLOCK) ({col_list}) "
           f"SELECT {col_list} FROM {_q(table)} WITH ({hint}) WHERE {where}")
    ident = any(m[3] for m in meta)
    if ident:
        conn.execute(text(f"SET IDENTITY_INSERT {_q(new)} ON"))
    conn.execute(text(ins), p)
    if ident:
        conn.execute(text(f"SET IDENTITY_INSERT {_q(new)} OFF"))
    n = conn.execute(text(f"SELECT COUNT_BIG(*) FROM {_q(new)}")).scalar()
    conn.commit()
    return int(n or 0)


def _purge_snaps(conn, keep: int, but: Optional[str] = None) -> None:
    """Keep the newest `keep` READY copies (0 = none); `but` (the run just copied)
    counts as one of them and is never dropped. A COPYING row older than a dead
    build's limit goes too."""
    rows = conn.execute(text(f"""
        SELECT BATCH_ID, STATUS, DATEDIFF(SECOND, COPIED_AT, SYSDATETIME()) FROM {SNAP_TABLE} WITH (NOLOCK)
        ORDER BY COPIED_AT DESC
    """)).fetchall()
    ready = [r[0] for r in rows if r[1] == "READY" and r[0] != but]
    old = ready[max(keep - (1 if but else 0), 0):]
    old += [r[0] for r in rows if r[1] != "READY" and r[0] != but and (r[2] or 0) > STALE_RUNNING_SEC]
    for bid in old:
        try:
            _drop_snap(conn, bid)
        except Exception as e:
            conn.rollback()
            logger.warning(f"[msa-alloc] copy of {bid} not dropped: {e}")
    if old:
        logger.info(f"[msa-alloc] dropped {len(old)} old run copies (keep {keep})")


def _copy_run(conn, src: Sources, keep: int) -> bool:
    """Copy the run's three snapshots; True when the copy is READY."""
    bid = src.batch_id
    if not keep:
        return False
    free = _free_gb(conn)
    if free is not None and free < SNAP_MIN_FREE_GB:
        logger.warning(f"[msa-alloc] copy of {bid} skipped: {free:.0f} GB free < {SNAP_MIN_FREE_GB} GB")
        return False
    t0 = time.time()
    live = src.msa == MSA_LIVE
    parts = [("LISTING", src.listing, src.listing_status, src.rem_src),
             ("ALLOC", src.alloc, src.alloc_status, src.alloc_src if src.alloc else None),
             ("MSA", None if live else src.msa, src.msa_status, None if live else src.msa_src)]
    try:
        conn.execute(text(f"""
            INSERT INTO {SNAP_TABLE} (BATCH_ID, STATUS, LISTING_TBL, LISTING_SRC, ALLOC_TBL, ALLOC_SRC,
                                      MSA_TBL, MSA_SRC)
            VALUES (:b, 'COPYING', :lt, :ls, :at, :als, :mt, :ms)
        """), {"b": bid, "lt": snap_name("LISTING", bid), "ls": parts[0][3],
               "at": snap_name("ALLOC", bid) if parts[1][1] else None, "als": parts[1][3],
               "mt": snap_name("MSA", bid) if parts[2][1] else None, "ms": parts[2][3]})
        conn.commit()
        rows = {kind: _copy_one(conn, kind, table, status, bid)
                for kind, table, status, _lbl in parts if table}
        conn.execute(text(f"""
            UPDATE {SNAP_TABLE} SET STATUS = 'READY', LISTING_ROWS = :lr, ALLOC_ROWS = :ar,
                   MSA_ROWS = :mr, SECONDS = :s, COPIED_AT = SYSDATETIME()
            WHERE BATCH_ID = :b
        """), {"b": bid, "lr": rows.get("LISTING"), "ar": rows.get("ALLOC"), "mr": rows.get("MSA"),
               "s": round(time.time() - t0, 1)})
        conn.commit()
    except Exception as e:
        logger.warning(f"[msa-alloc] copy of {bid} failed, the review reads the snapshots: {e}")
        try:
            conn.rollback()
            _drop_snap(conn, bid)
        except Exception:
            conn.rollback()
        return False
    logger.info(f"[msa-alloc] copied {bid} once in {time.time() - t0:.1f}s: {rows}")
    return True


def copy_snap(conn, src: Sources) -> Sources:
    """Copy the run once (see above) and return Sources on the copy; the rule off,
    too little disk or any failure → the run's own snapshots (as before). Old
    copies past the rule's N go afterwards (all of them with the rule off)."""
    bid = src.batch_id
    keep = snap_keep()
    if not _table_exists(conn, SNAP_TABLE):
        return src
    try:
        _drop_snap(conn, bid)              # always: the run's rows may have changed since
    except Exception as e:
        conn.rollback()
        logger.warning(f"[msa-alloc] old copy of {bid} not cleared, copy skipped: {e}")
        return src
    ok = _copy_run(conn, src, keep)
    try:
        _purge_snaps(conn, keep, but=bid if ok else None)
    except Exception as e:
        conn.rollback()
        logger.warning(f"[msa-alloc] old copies not purged: {e}")
    if not ok:
        return src
    out = resolve_sources(conn, bid)
    return out if out.listing != src.listing else src


def growth_pct(conn, batch_id: str) -> float:
    """mj_req_growth_pct the run used (100 when absent)."""
    try:
        v = conn.execute(text(f"""
            SELECT TRY_CAST(JSON_VALUE(REQUEST_JSON, '$.mj_req_growth_pct') AS FLOAT)
            FROM {SESSIONS_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :b
        """), {"b": batch_id}).scalar()
        return float(v) if v else 100.0
    except Exception:
        return 100.0


def need_basis(conn, batch_id: str) -> str:
    """mj_need_basis the run used: OPT_NEED or DISPLAY (absent = DISPLAY, the
    rule before the setting existed). The MAJ_CAT checks it changes (R09,
    store-broken, the PRI MAJ_CAT check, the TBL gate) compare MJ need left with
    half the option's own need on OPT_NEED, with half a display on DISPLAY."""
    from app.services.rule_engine_new import mj_need_basis_of
    try:
        v = conn.execute(text(f"""
            SELECT JSON_VALUE(REQUEST_JSON, '$.mj_need_basis')
            FROM {SESSIONS_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :b
        """), {"b": batch_id}).scalar()
    except Exception:
        v = None
    return mj_need_basis_of(v)


# ---------------------------------------------------------------------------
# SQL builders
# ---------------------------------------------------------------------------
def store_rows_sql(g: Dict[str, Any], src: Sources, maj_cat: bool = False,
                   werks: bool = False) -> str:
    """CTE body set `st`, `sh`, `j` for one grid at store grain.
    Optional filters bind :mc / :w. Ends with the `j` CTE (no SELECT)."""
    gc = grid_columns(g)
    lv = val_expr(f"L.{_q(g['attr'])}" if g["attr"] else None)
    av = val_expr(f"A.{_q(g['attr'])}" if g["attr"] else None)
    # MJ's grid value is a constant, which GROUP BY rejects — group by it only
    # when the grid has an attribute.
    gb_l, gb_a = (f", {lv}", f", {av}") if g["attr"] else ("", "")
    stock = ("MAX(CAST(L.[MJ_STK_TTL_ORIG] AS FLOAT))" if g["grid"] == MJ
             else "SUM(CAST(ISNULL(L.[STK_TTL], 0) AS FLOAT))")
    lf = src.where("L", "listing")
    af = src.where("A", "alloc") if src.alloc else ""
    if maj_cat:
        lf += " AND L.MAJ_CAT = :mc"
        af += " AND A.MAJ_CAT = :mc"
    if werks:
        lf += " AND L.WERKS = :w"
        af += " AND A.WERKS = :w"
    ship = "CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)"
    if src.alloc:
        sh_body = f"""
        SELECT A.WERKS, A.MAJ_CAT, {av} AS GRID_VAL,
               SUM(CASE WHEN A.OPT_TYPE = 'RL'  THEN {ship} ELSE 0 END) AS SHIP_RL,
               SUM(CASE WHEN A.OPT_TYPE = 'TBC' THEN {ship} ELSE 0 END) AS SHIP_TBC,
               SUM(CASE WHEN A.OPT_TYPE = 'TBL' THEN {ship} ELSE 0 END) AS SHIP_TBL,
               SUM({ship})                                         AS SHIP_QTY,
               SUM(CAST(ISNULL(A.HOLD_QTY, 0) AS FLOAT))           AS HOLD_QTY,
               SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT))      AS POOL_USED,
               COUNT(DISTINCT CASE WHEN A.SHIP_QTY > 0
                                   THEN CONCAT(A.GEN_ART_NUMBER, '|', A.CLR) END) AS OPTS_SHIPPED
        FROM {_q(src.alloc)} A WITH (NOLOCK)
        WHERE {af}
        GROUP BY A.WERKS, A.MAJ_CAT{gb_a}"""
    else:  # run parked no allocation rows — nothing shipped
        sh_body = """
        SELECT CAST(NULL AS NVARCHAR(50)) AS WERKS, CAST(NULL AS NVARCHAR(200)) AS MAJ_CAT,
               CAST(NULL AS NVARCHAR(200)) AS GRID_VAL, 0.0 AS SHIP_RL, 0.0 AS SHIP_TBC,
               0.0 AS SHIP_TBL, 0.0 AS SHIP_QTY, 0.0 AS HOLD_QTY, 0.0 AS POOL_USED,
               0 AS OPTS_SHIPPED
        WHERE 1 = 0"""
    return f"""
    st AS (
        SELECT L.WERKS, L.MAJ_CAT, {lv} AS GRID_VAL,
               MAX(L.RDC) AS RDC,
               MAX(CAST(L.{_q(gc['DISP_Q'])} AS FLOAT))   AS DISP_Q,
               MAX(CAST(L.{_q(gc['MBQ_ORIG'])} AS FLOAT)) AS MBQ_ORIG,
               MAX(CAST(L.{_q(gc['MBQ'])} AS FLOAT))      AS MBQ,
               {stock}                                     AS OP_STK,
               MAX(CAST(L.{_q(gc['REQ_ORIG'])} AS FLOAT)) AS REQ_ORIG,
               MAX(CAST(L.{_q(gc['REQ_OP'])} AS FLOAT))   AS REQ_OP,
               SUM(CASE WHEN L.LISTED_FLAG = 1 THEN 1 ELSE 0 END) AS OPTS_LISTED
        FROM {_q(src.listing)} L WITH (NOLOCK)
        WHERE {lf} AND L.MAJ_CAT IS NOT NULL
        GROUP BY L.WERKS, L.MAJ_CAT{gb_l}
    ),
    sh AS ({sh_body}
    ),
    j AS (
        SELECT st.WERKS, st.MAJ_CAT, st.GRID_VAL, st.RDC,
               ISNULL(st.DISP_Q, 0) AS DISP_Q, ISNULL(st.MBQ_ORIG, 0) AS MBQ_ORIG,
               ISNULL(st.MBQ, 0) AS MBQ, ISNULL(st.OP_STK, 0) AS OP_STK,
               ISNULL(st.REQ_ORIG, 0) AS REQ_ORIG, ISNULL(st.REQ_OP, 0) AS REQ_OP,
               ISNULL(sh.SHIP_RL, 0) AS SHIP_RL, ISNULL(sh.SHIP_TBC, 0) AS SHIP_TBC,
               ISNULL(sh.SHIP_TBL, 0) AS SHIP_TBL, ISNULL(sh.SHIP_QTY, 0) AS SHIP_QTY,
               ISNULL(sh.HOLD_QTY, 0) AS HOLD_QTY, ISNULL(sh.POOL_USED, 0) AS POOL_USED,
               CASE WHEN ISNULL(st.REQ_OP, 0) - ISNULL(sh.SHIP_QTY, 0) > 0
                    THEN ISNULL(st.REQ_OP, 0) - ISNULL(sh.SHIP_QTY, 0) ELSE 0 END AS REQ_REM,
               st.OPTS_LISTED, ISNULL(sh.OPTS_SHIPPED, 0) AS OPTS_SHIPPED
        FROM st
        LEFT JOIN sh ON sh.WERKS = st.WERKS AND sh.MAJ_CAT = st.MAJ_CAT AND sh.GRID_VAL = st.GRID_VAL
    )"""


def store_select_sql(g: Dict[str, Any], src: Sources, maj_cat: bool = False,
                     werks: bool = False, insert: bool = False) -> str:
    """Store rows of one grid. insert=True writes them to STORE_TABLE (binds
    :grid) — T-SQL wants the WITH before the INSERT, not inside it."""
    cols = ", ".join(["WERKS", "MAJ_CAT", "GRID_VAL", "RDC"] + _STORE_METRICS)
    head = f"WITH {store_rows_sql(g, src, maj_cat, werks)}\n"
    if insert:
        return (head + f"INSERT INTO {STORE_TABLE} (BATCH_ID, GRID, {cols})\n"
                       f"SELECT :bid, :grid, {cols} FROM j")
    return head + f"SELECT {cols} FROM j"


def art_map_sql(src: Sources, attrs: List[str], shape_only: bool = False) -> str:
    """Article → grid values, from this run's listing (one row per article).
    shape_only: no rows and no parameters — for SELECT … INTO."""
    sel = ",\n               ".join(
        f"MAX({val_expr('L.' + _q(a))}) AS {_q(a)}" for a in attrs)
    where = "1 = 0" if shape_only else f"{src.where('L', 'listing')} AND ISNULL(L.GEN_ART_NUMBER, 0) <> 0"
    return f"""
        SELECT L.GEN_ART_NUMBER,
               {sel}
        FROM {_q(src.listing)} L WITH (NOLOCK)
        WHERE {where}
        GROUP BY L.GEN_ART_NUMBER"""


ART_MAP = "#msa_alloc_art"


def create_art_map(conn, src: Sources, attrs: List[str]) -> None:
    """Fill ART_MAP (article → grid values) for this run.

    The table is made by SELECT … INTO from the listing itself so its columns
    keep the listing columns' collation. CREATE TABLE #x (… NVARCHAR) would
    take tempdb's instead — on HOPC866 tempdb is Latin1_General_CI_AS and
    Rep_Data SQL_Latin1_General_CP1_CI_AS, and the MSA ↔ listing join fails
    with error 468. Shape first (no parameters), rows second: a parameterised
    SELECT … INTO runs inside sp_executesql and its temp table dies with it.
    """
    conn.execute(text(f"IF OBJECT_ID('tempdb..{ART_MAP}') IS NOT NULL DROP TABLE {ART_MAP}"))
    conn.execute(text(f"SELECT * INTO {ART_MAP} FROM ({art_map_sql(src, attrs, shape_only=True)}) z"))
    conn.execute(text(f"CREATE CLUSTERED INDEX cx ON {ART_MAP} (GEN_ART_NUMBER)"))
    conn.execute(text(f"INSERT INTO {ART_MAP} (GEN_ART_NUMBER, {', '.join(_q(a) for a in attrs)}) "
                      f"{art_map_sql(src, attrs)}"), src.bind())


PROD_SQL = """
        SELECT MAJ_CAT, MAX(SEG) AS SEG, MAX(DIV) AS DIV, MAX(SUB_DIV) AS SUB_DIV
        FROM vw_master_product WITH (NOLOCK) GROUP BY MAJ_CAT"""


NAT_COLS = (["BATCH_ID", "GRID", "MAJ_CAT", "GRID_VAL", "SEG", "DIV", "SUB_DIV", "STATUS", "STORES"]
            + _STORE_METRICS
            + ["STORES_SHORT", "MSA_QTY", "MSA_REM", "PARAMETER", "STOCK_LEFT_SHORT",
               "MJ_REQ_REM", "MJ_STORES_SHORT"])


def _mj_split_ctes() -> str:
    """CTEs `nm` (MAJ_CAT, GRID_VAL, MJ_REQ_REM, MJ_STORES_SHORT) from the grid's
    store rows `j`: each short store's MJ requirement left (MJ store rows of
    this build) is shared across the grid's values in proportion to the
    store's own requirement left of each value — else its REQ_OP, else evenly.
    Σ over a MAJ_CAT's values = its MJ_REQ_REM, so every requirement figure of
    the review rests on MJ (a grid's own REQ_REM sums to a different total)."""
    return f"""
    mjs AS (
        SELECT WERKS, MAJ_CAT, REQ_REM AS MJ_REM FROM {STORE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :bid AND GRID = N'{MJ}' AND REQ_REM > 0
    ),
    jt AS (
        SELECT j.WERKS, j.MAJ_CAT, j.GRID_VAL, j.REQ_REM, j.REQ_OP,
               SUM(j.REQ_REM) OVER (PARTITION BY j.WERKS, j.MAJ_CAT) AS T_REM,
               SUM(j.REQ_OP) OVER (PARTITION BY j.WERKS, j.MAJ_CAT) AS T_OP,
               COUNT(*) OVER (PARTITION BY j.WERKS, j.MAJ_CAT) AS T_N
        FROM j
    ),
    jw AS (
        SELECT jt.MAJ_CAT, jt.GRID_VAL, mjs.MJ_REM,
               CASE WHEN jt.T_REM > 0 THEN jt.REQ_REM / jt.T_REM
                    WHEN jt.T_OP > 0 THEN jt.REQ_OP / jt.T_OP
                    ELSE 1.0 / jt.T_N END AS W
        FROM jt JOIN mjs ON mjs.WERKS = jt.WERKS AND mjs.MAJ_CAT = jt.MAJ_CAT
    ),
    nm AS (
        SELECT MAJ_CAT, GRID_VAL, SUM(MJ_REM * W) AS MJ_REQ_REM,
               SUM(CASE WHEN W > 0 THEN 1 ELSE 0 END) AS MJ_STORES_SHORT
        FROM jw GROUP BY MAJ_CAT, GRID_VAL
    )"""


def national_sql(g: Dict[str, Any], src: Sources, art_map: Optional[str] = None,
                 from_store_table: bool = False, prod: Optional[str] = None,
                 insert: bool = False) -> str:
    """SELECT of the national rows for one grid.

    art_map:          name of a prebuilt article → value table (#temp); None
                      inlines it as a CTE (read-only / validation use).
    from_store_table: aggregate already-persisted store rows (MJ build path)
                      instead of rescanning the listing snapshot.
    prod:             prebuilt MAJ_CAT → DIV/SUB_DIV table; None inlines it.
                      One DIV/SUB_DIV per MAJ_CAT (MAX), as in
                      usp_ars_alloc_batch_summary — a plain join fans out.
    """
    ctes: List[str] = []
    if from_store_table:
        ctes.append(f"""
    j AS (
        SELECT * FROM {STORE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :bid AND GRID = :grid
    )""")
    else:
        ctes.append(store_rows_sql(g, src))
    attr = g["attr"]
    if attr and attr.upper() != "CLR":
        if art_map is None:
            ctes.append(f"\n    amap AS ({art_map_sql(src, [attr])}\n    )")
            amap = "amap"
        else:
            amap = art_map
        msa_val = f"ISNULL(AM.{_q(attr)}, N'{NOT_LISTED}')"
        msa_join = (f"LEFT JOIN {amap} AM ON AM.GEN_ART_NUMBER = "
                    f"TRY_CAST(M.GEN_ART_NUMBER AS BIGINT)")
    elif attr:
        msa_val, msa_join = val_expr("M.[CLR]"), ""
    else:
        msa_val, msa_join = "N''", ""
    gb_m = f", {msa_val}" if attr else ""
    sums =",\n               ".join(f"SUM(j.{c}) AS {c}" for c in _STORE_METRICS if c != "REQ_REM")
    ctes.append(f"""
    n AS (
        SELECT j.MAJ_CAT, j.GRID_VAL, COUNT(*) AS STORES,
               {sums},
               SUM(j.REQ_REM) AS REQ_REM,
               SUM(CASE WHEN j.REQ_REM > 0 THEN 1 ELSE 0 END) AS STORES_SHORT
        FROM j GROUP BY j.MAJ_CAT, j.GRID_VAL
    ),
    m AS (
        SELECT M.MAJ_CAT, {msa_val} AS GRID_VAL, SUM(CAST(ISNULL(M.FNL_Q, 0) AS FLOAT)) AS MSA_QTY
        FROM {_q(src.msa)} M WITH (NOLOCK)
        {msa_join}
        WHERE {src.where('M', 'msa')} AND ISNULL(M.MAJ_CAT, N'') <> N''
        GROUP BY M.MAJ_CAT{gb_m}
    ),
    q AS (
        SELECT MAJ_CAT, MAX(STATUS) AS STATUS FROM {QUEUE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :bid GROUP BY MAJ_CAT
    ),
    prod AS ({PROD_SQL if prod is None else f"SELECT MAJ_CAT, SEG, DIV, SUB_DIV FROM {prod}"}
    ),
    x AS (
        SELECT COALESCE(n.MAJ_CAT, m.MAJ_CAT) AS MAJ_CAT,
               COALESCE(n.GRID_VAL, m.GRID_VAL) AS GRID_VAL,
               ISNULL(n.STORES, 0) AS STORES,
               {', '.join(f'ISNULL(n.{c}, 0) AS {c}' for c in _STORE_METRICS)},
               ISNULL(n.STORES_SHORT, 0) AS STORES_SHORT,
               ISNULL(m.MSA_QTY, 0) AS MSA_QTY
        FROM n FULL OUTER JOIN m ON m.MAJ_CAT = n.MAJ_CAT AND m.GRID_VAL = n.GRID_VAL
    )""")
    ctes.append(_mj_split_ctes())
    out_cols = ", ".join(f"x.{c}" for c in _STORE_METRICS)
    ins = f"INSERT INTO {NAT_TABLE} ({', '.join(NAT_COLS)})\n" if insert else ""
    return f"""WITH {','.join(ctes)}
{ins}SELECT :bid AS BATCH_ID, :grid AS GRID, x.MAJ_CAT, x.GRID_VAL,
       p.SEG, p.DIV, p.SUB_DIV, ISNULL(q.STATUS, N'NOT QUEUED') AS STATUS,
       x.STORES, {out_cols}, x.STORES_SHORT, x.MSA_QTY,
       x.MSA_QTY - x.POOL_USED AS MSA_REM,
       {parameter_sql('(x.MSA_QTY - x.POOL_USED)', 'ISNULL(nm.MJ_REQ_REM, x.REQ_REM)')} AS PARAMETER,
       CASE WHEN x.REQ_REM > 0 AND x.MSA_QTY - x.POOL_USED > {STOCK_LEFT_FACTOR} * x.REQ_REM
            THEN 1 ELSE 0 END AS STOCK_LEFT_SHORT,
       ISNULL(nm.MJ_REQ_REM, 0) AS MJ_REQ_REM, ISNULL(nm.MJ_STORES_SHORT, 0) AS MJ_STORES_SHORT
FROM x
LEFT JOIN prod p ON p.MAJ_CAT = x.MAJ_CAT
LEFT JOIN q      ON q.MAJ_CAT = x.MAJ_CAT
LEFT JOIN nm     ON nm.MAJ_CAT = x.MAJ_CAT AND nm.GRID_VAL = x.GRID_VAL"""


def options_sql(g: Dict[str, Any], src: Sources, with_val: bool) -> str:
    """Option rows of one store × MAJ_CAT (× grid value) from the alloc snapshot."""
    av = val_expr(f"A.{_q(g['attr'])}" if g["attr"] else None)
    gb_a = f", {av}" if g["attr"] else ""
    vf = f" AND {av} = :gv" if with_val and g["attr"] else ""
    return f"""
        SELECT A.GEN_ART_NUMBER, A.CLR, A.OPT_TYPE, {av} AS GRID_VAL,
               MAX(A.GEN_ART_DESC) AS GEN_ART_DESC,
               MAX(CAST(A.OPT_MBQ AS FLOAT)) AS OPT_MBQ,
               MAX(CAST(A.OPT_REQ AS FLOAT)) AS OPT_REQ,
               SUM(CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT)) AS SZ_REQ,
               SUM(CAST(ISNULL(A.FNL_Q, 0) AS FLOAT)) AS MSA_FNL_Q,
               SUM(CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) AS SHIP_QTY,
               SUM(CAST(ISNULL(A.HOLD_QTY, 0) AS FLOAT)) AS HOLD_QTY,
               COUNT(*) AS SIZES,
               SUM(CASE WHEN A.SHIP_QTY > 0 THEN 1 ELSE 0 END) AS SIZES_SHIPPED,
               COUNT(DISTINCT A.SZ) AS SZ_CNT,
               CASE WHEN SUM(CASE WHEN A.ALLOC_STATUS = 'ALLOCATED' THEN 1 ELSE 0 END) = COUNT(*)
                    THEN N'ALLOCATED'
                    WHEN SUM(CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) > 0 THEN N'PARTIAL'
                    ELSE MAX(A.ALLOC_STATUS) END AS ALLOC_STATUS,
               MAX(NULLIF(LTRIM(RTRIM(A.SKIP_REASON)), '')) AS SKIP_REASON
        FROM {_q(src.alloc)} A WITH (NOLOCK)
        WHERE {src.where('A', 'alloc')} AND A.WERKS = :w AND A.MAJ_CAT = :mc{vf}
        GROUP BY A.GEN_ART_NUMBER, A.CLR, A.OPT_TYPE{gb_a}
        ORDER BY SUM(CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) DESC,
                 SUM(CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT)) DESC"""


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
_METRIC_DDL = ",\n    ".join(f"{c} {'INT' if c.startswith('OPTS_') else 'FLOAT'} NULL"
                             for c in _STORE_METRICS)

_DDL = [
    f"""IF OBJECT_ID('dbo.{BUILD_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{BUILD_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL PRIMARY KEY,
    STATUS        NVARCHAR(20)  NOT NULL,
    STEP          NVARCHAR(200) NULL,
    REM_SRC       NVARCHAR(20)  NULL,
    MSA_SRC       NVARCHAR(20)  NULL,
    GROWTH_PCT    FLOAT         NULL,
    GRIDS         NVARCHAR(1000) NULL,
    ROWS_NAT      INT           NULL,
    ROWS_STORE    INT           NULL,
    STARTED_AT    DATETIME      NOT NULL DEFAULT GETDATE(),
    FINISHED_AT   DATETIME      NULL,
    DURATION_SEC  FLOAT         NULL,
    BUILT_BY      NVARCHAR(100) NULL,
    ERROR_MSG     NVARCHAR(2000) NULL
)""",
    f"""IF OBJECT_ID('dbo.{NAT_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{NAT_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    GRID_VAL      NVARCHAR(200) NOT NULL,
    SEG           NVARCHAR(100) NULL,
    DIV           NVARCHAR(100) NULL,
    SUB_DIV       NVARCHAR(100) NULL,
    STATUS        NVARCHAR(30)  NULL,
    STORES        INT           NULL,
    {_METRIC_DDL},
    STORES_SHORT  INT           NULL,
    MSA_QTY       FLOAT         NULL,
    MSA_REM       FLOAT         NULL,
    PARAMETER     NVARCHAR(30)  NULL,
    STOCK_LEFT_SHORT BIT        NULL,
    MJ_REQ_REM    FLOAT         NULL,
    MJ_STORES_SHORT INT         NULL,
    CONSTRAINT PK_{NAT_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, GRID, MAJ_CAT, GRID_VAL)
)""",
    f"""IF OBJECT_ID('dbo.{STORE_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{STORE_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    GRID_VAL      NVARCHAR(200) NOT NULL,
    WERKS         NVARCHAR(50)  NOT NULL,
    RDC           NVARCHAR(50)  NULL,
    {_METRIC_DDL},
    CONSTRAINT PK_{STORE_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, GRID, MAJ_CAT, GRID_VAL, WERKS)
)""",
    f"""IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_{STORE_TABLE}_werks'
                 AND object_id = OBJECT_ID('dbo.{STORE_TABLE}'))
CREATE INDEX IX_{STORE_TABLE}_werks ON dbo.{STORE_TABLE} (BATCH_ID, GRID, WERKS)""",
    f"""IF OBJECT_ID('dbo.{FIT_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{FIT_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    VERSION       INT           NOT NULL,
    BUILT_AT      DATETIME      NOT NULL DEFAULT GETDATE(),
    SECONDS       FLOAT         NULL,
    DATA          VARBINARY(MAX) NOT NULL,
    CONSTRAINT PK_{FIT_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, MAJ_CAT)
)""",
    f"""IF OBJECT_ID('dbo.{STOPT_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{STOPT_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    WERKS         NVARCHAR(50)  NOT NULL,
    VERSION       INT           NOT NULL,
    DATA          VARBINARY(MAX) NOT NULL,
    CONSTRAINT PK_{STOPT_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, MAJ_CAT, WERKS)
)""",
    f"""IF OBJECT_ID('dbo.{DRILL_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{DRILL_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    BUILT_AT      DATETIME      NOT NULL DEFAULT GETDATE(),
    CONSTRAINT PK_{DRILL_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, GRID, MAJ_CAT)
)""",
    f"""IF OBJECT_ID('dbo.{WHY_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{WHY_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    GRID_VAL      NVARCHAR(200) NOT NULL,
    STAGE         NVARCHAR(20)  NOT NULL,
    REASON        NVARCHAR(400) NOT NULL,
    STORE_OPTS    INT           NULL,
    STORES        INT           NULL,
    OPTS          INT           NULL,
    REQ_QTY       FLOAT         NULL,
    MSA_QTY       FLOAT         NULL,
    MSA_ALL       FLOAT         NULL
)""",
    f"""IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_{WHY_TABLE}'
                 AND object_id = OBJECT_ID('dbo.{WHY_TABLE}'))
CREATE CLUSTERED INDEX IX_{WHY_TABLE} ON dbo.{WHY_TABLE} (BATCH_ID, GRID, MAJ_CAT)""",
    f"""IF OBJECT_ID('dbo.{WHY_DONE_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{WHY_DONE_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    BUILT_AT      DATETIME      NOT NULL DEFAULT GETDATE(),
    CONSTRAINT PK_{WHY_DONE_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, GRID, MAJ_CAT)
)""",
    f"""IF OBJECT_ID('dbo.{SLOC_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{SLOC_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    SCOPE         NVARCHAR(220) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    GRID_VAL      NVARCHAR(200) NOT NULL,
    WERKS         NVARCHAR(50)  NOT NULL,
    SLOC          NVARCHAR(100) NOT NULL,
    QTY           FLOAT         NULL
)""",
    f"""IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_{SLOC_TABLE}'
                 AND object_id = OBJECT_ID('dbo.{SLOC_TABLE}'))
CREATE CLUSTERED INDEX IX_{SLOC_TABLE} ON dbo.{SLOC_TABLE} (BATCH_ID, GRID, SCOPE)""",
    f"""IF OBJECT_ID('dbo.{SLOC_DONE_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{SLOC_DONE_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    SCOPE         NVARCHAR(220) NOT NULL,
    BUILT_AT      DATETIME      NOT NULL DEFAULT GETDATE(),
    CONSTRAINT PK_{SLOC_DONE_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, GRID, SCOPE)
)""",
    f"""IF OBJECT_ID('dbo.{GH_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{GH_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL,
    MAJ_CAT       NVARCHAR(200) NOT NULL,
    GRID          NVARCHAR(100) NOT NULL,
    GH            INT           NULL,
    CONSTRAINT PK_{GH_TABLE} PRIMARY KEY CLUSTERED (BATCH_ID, MAJ_CAT, GRID)
)""",
    # Columns added after the first deployment (2026-10-23 builds lack them).
    f"""IF COL_LENGTH('dbo.{WHY_DONE_TABLE}', 'VERSION') IS NULL
ALTER TABLE dbo.{WHY_DONE_TABLE} ADD VERSION INT NULL""",
    f"""IF COL_LENGTH('dbo.{NAT_TABLE}', 'SEG') IS NULL
ALTER TABLE dbo.{NAT_TABLE} ADD SEG NVARCHAR(100) NULL""",
    f"""IF COL_LENGTH('dbo.{NAT_TABLE}', 'MJ_REQ_REM') IS NULL
ALTER TABLE dbo.{NAT_TABLE} ADD MJ_REQ_REM FLOAT NULL, MJ_STORES_SHORT INT NULL""",
    f"""IF OBJECT_ID('dbo.{SNAP_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{SNAP_TABLE} (
    BATCH_ID      NVARCHAR(100) NOT NULL PRIMARY KEY,
    STATUS        NVARCHAR(10)  NOT NULL,          -- COPYING / READY
    LISTING_TBL   NVARCHAR(200) NULL,
    LISTING_SRC   NVARCHAR(20)  NULL,              -- HISTORY / PARKED / REJECTED it was copied from
    LISTING_ROWS  BIGINT        NULL,
    ALLOC_TBL     NVARCHAR(200) NULL,
    ALLOC_SRC     NVARCHAR(20)  NULL,
    ALLOC_ROWS    BIGINT        NULL,
    MSA_TBL       NVARCHAR(200) NULL,
    MSA_SRC       NVARCHAR(20)  NULL,
    MSA_ROWS      BIGINT        NULL,
    SECONDS       FLOAT         NULL,
    COPIED_AT     DATETIME2(3)  NOT NULL DEFAULT SYSDATETIME()
)""",
]

_tables_ready = False


def ensure_tables(conn) -> None:
    global _tables_ready
    if _tables_ready:
        return
    for ddl in _DDL:
        conn.execute(text(ddl))
    conn.commit()
    _tables_ready = True


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
_build_lock = threading.Lock()
_running: set = set()
_again: set = set()   # running builds to repeat once they finish (schedule_build again=True)


def _set_build(conn, bid: str, **cols) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    conn.execute(text(f"UPDATE {BUILD_TABLE} SET {sets} WHERE BATCH_ID = :bid"),
                 {"bid": bid, **cols})
    conn.commit()


def build_status(conn, bid: str) -> Optional[Dict[str, Any]]:
    if not _table_exists(conn, BUILD_TABLE):
        return None
    r = conn.execute(text(f"SELECT * FROM {BUILD_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b"),
                     {"b": bid}).mappings().first()
    return dict(r) if r else None


def _purge_old(conn) -> None:
    """Builds older than RETENTION_DAYS go; with Business Rule RPT_REVIEW_KEEP
    active, also every build past the newest N (N = its value)."""
    old = [r[0] for r in conn.execute(text(f"""
        SELECT BATCH_ID FROM {BUILD_TABLE}
        WHERE STARTED_AT < DATEADD(DAY, -{RETENTION_DAYS}, GETDATE())
    """)).fetchall()]
    try:
        from app.services.business_rules import rule_value
        keep = rule_value("RPT_REVIEW_KEEP", None)
        if keep:
            old += [r[0] for r in conn.execute(text(f"""
                SELECT BATCH_ID FROM {BUILD_TABLE}
                ORDER BY STARTED_AT DESC OFFSET :k ROWS
            """), {"k": int(keep)}).fetchall() if r[0] not in old]
    except Exception as e:
        logger.warning(f"[msa-alloc] keep-last check skipped: {e}")
    for bid in old:
        for t in (NAT_TABLE, STORE_TABLE, DRILL_TABLE, WHY_TABLE, WHY_DONE_TABLE,
                  SLOC_TABLE, SLOC_DONE_TABLE, GH_TABLE, FIT_TABLE, STOPT_TABLE, BUILD_TABLE):
            conn.execute(text(f"DELETE FROM {t} WHERE BATCH_ID = :b"), {"b": bid})
        conn.commit()
        try:
            _drop_snap(conn, bid)       # the run's copy goes with its review
        except Exception as e:
            conn.rollback()
            logger.warning(f"[msa-alloc] copy of {bid} not dropped: {e}")
    if old:
        logger.info(f"[msa-alloc] purged {len(old)} builds older than {RETENTION_DAYS} days")


def run_build(batch_id: str, user: Optional[str] = None) -> Dict[str, Any]:
    """Build the national rows for every grid and MJ's store rows. Synchronous —
    call through schedule_build for the background thread."""
    t0 = time.time()
    with _engine().connect() as conn:
        ensure_tables(conn)
        conn.execute(text(f"DELETE FROM {BUILD_TABLE} WHERE BATCH_ID = :b"), {"b": batch_id})
        conn.execute(text(f"""
            INSERT INTO {BUILD_TABLE} (BATCH_ID, STATUS, STEP, BUILT_BY)
            VALUES (:b, 'RUNNING', 'resolving sources', :u)
        """), {"b": batch_id, "u": user or "system"})
        conn.commit()
        try:
            src = resolve_sources(conn, batch_id, snap=False)
            if not src.listing:
                raise RuntimeError("no listing snapshot for this batch (purged or never parked)")
            # One copy of the run (Business Rule RPT_REVIEW_SNAP): the build and every
            # review screen read it; off / failed → the snapshots, as before.
            _set_build(conn, batch_id, STEP="copying the run once")
            src = copy_snap(conn, src)
            grids = usable_grids(conn, src)
            gp = growth_pct(conn, batch_id)
            _set_build(conn, batch_id, REM_SRC=src.rem_src, MSA_SRC=src.msa_src, GROWTH_PCT=gp,
                       GRIDS=",".join(g["grid"] for g in grids), STEP="clearing old rows")
            for t in (NAT_TABLE, STORE_TABLE, DRILL_TABLE, WHY_TABLE, WHY_DONE_TABLE,
                      SLOC_TABLE, SLOC_DONE_TABLE, GH_TABLE, FIT_TABLE, STOPT_TABLE):
                conn.execute(text(f"DELETE FROM {t} WHERE BATCH_ID = :b"), {"b": batch_id})
            conn.commit()

            # MJ: store rows for the whole batch, national from them.
            mj = next(g for g in grids if g["grid"] == MJ)
            _set_build(conn, batch_id, STEP="MJ store rows")
            conn.execute(text(store_select_sql(mj, src, insert=True)), src.bind(grid=MJ))
            conn.commit()

            # One article → value map for every attribute grid (one listing scan).
            attrs = [g["attr"] for g in grids if g["attr"] and g["attr"].upper() != "CLR"]
            if attrs:
                _set_build(conn, batch_id, STEP="article map")
                create_art_map(conn, src, attrs)
            conn.execute(text("IF OBJECT_ID('tempdb..#msa_alloc_prod') IS NOT NULL "
                              "DROP TABLE #msa_alloc_prod"))
            conn.execute(text(f"SELECT * INTO #msa_alloc_prod FROM ({PROD_SQL}) z"))

            for g in grids:
                _set_build(conn, batch_id, STEP=f"{g['grid']} national rows")
                sql = national_sql(g, src, art_map=ART_MAP,
                                   from_store_table=(g["grid"] == MJ), prod="#msa_alloc_prod",
                                   insert=True)
                conn.execute(text(sql), src.bind(grid=g["grid"]))
                conn.commit()

            # Why MSA was left while stores stayed short (MJ, every MAJ_CAT). A
            # failure here leaves the review usable — the page works it out on
            # first request instead.
            _set_build(conn, batch_id, STEP="why MSA was left")
            try:
                from app.services import msa_alloc_why
                msa_alloc_why.compute(conn, batch_id, MJ, src=src)
            except Exception as e:
                conn.rollback()
                logger.warning(f"[msa-alloc] why-step of {batch_id} skipped: {e}")

            # Which grids the run applied to each MAJ_CAT (GH_<grid> flags).
            _set_build(conn, batch_id, STEP="grid applicability")
            try:
                compute_gh(conn, batch_id, src, grids)
            except Exception as e:
                conn.rollback()
                logger.warning(f"[msa-alloc] GH step of {batch_id} skipped: {e}")

            # Opening store stock by SLOC (MJ, every MAJ_CAT, national).
            _set_build(conn, batch_id, STEP="stock by SLOC")
            try:
                from app.services import msa_alloc_sloc
                msa_alloc_sloc.compute(conn, batch_id, MJ, src=src)
            except Exception as e:
                conn.rollback()
                logger.warning(f"[msa-alloc] SLOC step of {batch_id} skipped: {e}")

            _mark_mj_split(conn, batch_id)
            rows_nat = conn.execute(text(f"SELECT COUNT(*) FROM {NAT_TABLE} WHERE BATCH_ID = :b"),
                                    {"b": batch_id}).scalar()
            rows_store = conn.execute(text(f"SELECT COUNT(*) FROM {STORE_TABLE} WHERE BATCH_ID = :b"),
                                      {"b": batch_id}).scalar()
            dur = round(time.time() - t0, 1)
            _set_build(conn, batch_id, STATUS="DONE", STEP="done", ROWS_NAT=rows_nat,
                       ROWS_STORE=rows_store, DURATION_SEC=dur)
            conn.execute(text(f"UPDATE {BUILD_TABLE} SET FINISHED_AT = GETDATE() WHERE BATCH_ID = :b"),
                         {"b": batch_id})
            conn.commit()
            _purge_old(conn)
            logger.info(f"[msa-alloc] built {batch_id}: {rows_nat} national, {rows_store} store rows "
                        f"in {dur}s ({len(grids)} grids)")
            return {"batch_id": batch_id, "status": "DONE", "rows_nat": rows_nat,
                    "rows_store": rows_store, "duration_sec": dur}
        except Exception as e:
            logger.exception(f"[msa-alloc] build {batch_id} failed: {e}")
            try:
                conn.rollback()
                _set_build(conn, batch_id, STATUS="FAILED", ERROR_MSG=str(e)[:2000],
                           DURATION_SEC=round(time.time() - t0, 1))
            except Exception:
                pass
            return {"batch_id": batch_id, "status": "FAILED", "error": str(e)}


def schedule_build(batch_id: str, user: Optional[str] = None, again: bool = False) -> Dict[str, Any]:
    """Start a background build unless one is already running for the batch.
    again=True: a build already running in this process is followed by one more
    (an approve while a parked run's build is going, so the review ends on the
    approved snapshot)."""
    with _build_lock:
        if batch_id in _running:
            if again:
                _again.add(batch_id)
            return {"batch_id": batch_id, "status": "RUNNING", "started": False, "queued": again}
        try:
            with _engine().connect() as conn:
                ensure_tables(conn)
                st = build_status(conn, batch_id)
            if st and st.get("STATUS") == "RUNNING" and st.get("STARTED_AT") and \
                    (time.time() - st["STARTED_AT"].timestamp()) < STALE_RUNNING_SEC:
                return {"batch_id": batch_id, "status": "RUNNING", "started": False}
        except Exception as e:
            logger.warning(f"[msa-alloc] status check before build failed: {e}")
        _running.add(batch_id)

    def _work():
        done = False
        try:
            while True:
                res = run_build(batch_id, user)
                with _build_lock:   # check and release under one lock: no request lost in between
                    if batch_id not in _again:
                        _running.discard(batch_id)
                        done = True
                        break
                    _again.discard(batch_id)
            if (res or {}).get("status") == "DONE":
                prebuild_parts(batch_id)
        finally:
            if not done:
                with _build_lock:
                    _running.discard(batch_id)
                    _again.discard(batch_id)

    threading.Thread(target=_work, name=f"msa-alloc-{batch_id}", daemon=True).start()
    return {"batch_id": batch_id, "status": "RUNNING", "started": True}


# ---------------------------------------------------------------------------
# Pre-build control (2026-12-14). On 2026-12-12 the pre-build ran 10:40 → 21:26 next to the new listing and
# the listing's Part 4a went from 4 to 26 min (both read the same snapshot heaps). Now, before every part, the
# pre-build checks for a RUNNING listing and waits until it ends; and it can be stopped (page button /
# POST /msa-alloc-review/prebuild/stop) without restarting the backend. State lives in this process (prod
# runs one backend process); a restart ends a pre-build anyway.
# ---------------------------------------------------------------------------
PREBUILD_WAIT_SEC = 60          # re-check a running listing this often
LISTING_RUNNING_HOURS = 24      # a RUNNING listing row older than this is a dead run: do not wait for it
_pb_lock = threading.Lock()
_pb_state: Dict[str, Dict[str, Any]] = {}       # batch -> {STATUS, PART, DONE, TOTAL, ...}
_pb_stop: Dict[str, threading.Event] = {}       # batch -> set when a stop is asked


def listing_running(conn) -> Optional[str]:
    """SESSION_ID of a listing run that is RUNNING now (newest), else None. An error reads as 'none' — the
    pre-build must never hang on a check it cannot make."""
    try:
        return conn.execute(text(f"""
            SELECT TOP 1 SESSION_ID FROM ARS_LISTING_SESSIONS WITH (NOLOCK)
            WHERE STATUS = 'RUNNING' AND STARTED_AT > DATEADD(HOUR, -{int(LISTING_RUNNING_HOURS)}, SYSDATETIME())
            ORDER BY STARTED_AT DESC
        """)).scalar()
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.warning(f"[msa-alloc] prebuild: listing check failed, going on: {e}")
        return None


def _pb_set(batch_id: str, **kw) -> None:
    with _pb_lock:
        st = _pb_state.setdefault(batch_id, {"BATCH_ID": batch_id})
        st.update(kw)
        st["UPDATED_AT"] = now_ist().replace(microsecond=0).isoformat(sep=" ")


def prebuild_status() -> List[Dict[str, Any]]:
    """Pre-builds of this process, newest first (RUNNING / WAITING / STOPPING first)."""
    with _pb_lock:
        rows = [dict(v) for v in _pb_state.values()]
    rows.sort(key=lambda r: str(r.get("STARTED_AT") or ""), reverse=True)
    rows.sort(key=lambda r: 0 if r.get("STATUS") in _PB_ACTIVE else 1)        # stable: active first
    return rows


_PB_ACTIVE = ("RUNNING", "WAITING", "STOPPING")


def stop_prebuild(batch_id: Optional[str] = None, user: Optional[str] = None) -> List[str]:
    """Ask the running pre-build of `batch_id` (every running one when None) to stop before its next part.
    Returns the batches asked. A part already running (one MAJ_CAT, about a minute) finishes first."""
    asked = []
    with _pb_lock:
        for bid, st in _pb_state.items():
            if st.get("STATUS") in ("RUNNING", "WAITING") and (batch_id is None or bid == batch_id):
                ev = _pb_stop.get(bid)
                if ev is not None:
                    ev.set()
                st["STATUS"] = "STOPPING"
                st["STOP_BY"] = user or "system"
                asked.append(bid)
    if asked:
        logger.info(f"[msa-alloc] prebuild stop asked for {', '.join(asked)} by {user or 'system'}")
    return asked


def _pb_gate(conn, batch_id: str, stop: threading.Event) -> bool:
    """Before each part: False = stop asked. While a listing runs, wait (re-check every PREBUILD_WAIT_SEC;
    a stop wakes it at once)."""
    waited = False
    while not stop.is_set():
        sid = listing_running(conn)
        if not sid:
            if waited:
                logger.info(f"[msa-alloc] prebuild of {batch_id}: listing ended, going on")
                _pb_set(batch_id, STATUS="RUNNING", WAITING_FOR=None)
            return True
        if not waited:
            logger.info(f"[msa-alloc] prebuild of {batch_id}: listing {sid} is running — waiting")
            _pb_set(batch_id, STATUS="WAITING", WAITING_FOR=sid,
                    WAITING_SINCE=now_ist().replace(microsecond=0).isoformat(sep=" "))
            try:
                conn.commit()           # hold nothing while waiting
            except Exception:
                pass
            waited = True
        stop.wait(PREBUILD_WAIT_SEC)
    return False


def prebuild_parts(batch_id: str) -> Dict[str, Any]:
    """Business Rule RPT_REVIEW_PREBUILD: after a build is DONE, work out the
    parts otherwise built on a reviewer's first open — why MSA was left and
    stock by SLOC (MJ, every MAJ_CAT), then could-still-go per MAJ_CAT, biggest
    MSA first — one at a time, in this background thread. Nobody waits for
    the first open; a failed part is logged and built on open as before.
    Never next to a listing: before every part it waits while a listing runs. Stop: stop_prebuild()."""
    from app.services.business_rules import rule_flag
    if not rule_flag("RPT_REVIEW_PREBUILD", default=False):
        return {"skipped": True}
    from app.services import msa_alloc_fit, msa_alloc_sloc, msa_alloc_why
    stop = threading.Event()
    with _pb_lock:
        if _pb_state.get(batch_id, {}).get("STATUS") in _PB_ACTIVE:
            return {"skipped": True, "reason": "already running"}
        ended = sorted((v for v in _pb_state.values() if v.get("STATUS") not in _PB_ACTIVE),
                       key=lambda v: str(v.get("STARTED_AT") or ""))
        for v in ended[:max(0, len(ended) - 9)]:                     # keep the last 10 in the list
            _pb_state.pop(v["BATCH_ID"], None)
        _pb_stop[batch_id] = stop
        _pb_state[batch_id] = {"BATCH_ID": batch_id}
    _pb_set(batch_id, STATUS="RUNNING", PART="why / sloc", DONE=0, FAILED=0, TOTAL=None,
            STARTED_AT=now_ist().replace(microsecond=0).isoformat(sep=" "), WAITED_SEC=0)
    t0, done, failed, stopped, waited_sec = time.time(), 0, 0, False, 0.0

    def gate(conn) -> bool:
        nonlocal waited_sec
        w0 = time.time()
        ok = _pb_gate(conn, batch_id, stop)
        waited_sec += time.time() - w0
        return ok

    try:
        with _engine().connect() as conn:
            for name, fn in (("why", lambda: msa_alloc_why.why_rows(conn, batch_id, MJ, None)),
                             ("sloc", lambda: msa_alloc_sloc.sloc_rows(conn, batch_id, MJ, None, None))):
                if not gate(conn):
                    stopped = True
                    break
                _pb_set(batch_id, PART=name)
                try:
                    fn()
                    done += 1
                except Exception as e:
                    conn.rollback()
                    failed += 1
                    logger.warning(f"[msa-alloc] prebuild {name} of {batch_id} skipped: {e}")
                _pb_set(batch_id, DONE=done, FAILED=failed)
            mcs: List[str] = []
            if not stopped:
                try:
                    mcs = [r[0] for r in conn.execute(text(f"""
                        SELECT MAJ_CAT FROM {NAT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b
                        GROUP BY MAJ_CAT ORDER BY SUM(ISNULL(MSA_QTY, 0)) DESC
                    """), {"b": batch_id}).fetchall() if r[0]]
                except Exception as e:
                    conn.rollback()
                    logger.warning(f"[msa-alloc] prebuild MAJ_CAT list of {batch_id} failed: {e}")
                _pb_set(batch_id, TOTAL=done + failed + len(mcs))
            for mc in mcs:
                if not gate(conn):
                    stopped = True
                    break
                _pb_set(batch_id, PART=mc)
                try:
                    msa_alloc_fit.fit_all(conn, batch_id, mc)
                    done += 1
                except Exception as e:
                    conn.rollback()
                    failed += 1
                    logger.warning(f"[msa-alloc] prebuild could-still-go {batch_id}/{mc} skipped: {e}")
                _pb_set(batch_id, DONE=done, FAILED=failed)
    finally:
        took = round(time.time() - t0, 1)
        _pb_set(batch_id, STATUS="STOPPED" if stopped else "DONE", PART=None, WAITING_FOR=None,
                DONE=done, FAILED=failed, SECONDS=took, WAITED_SEC=round(waited_sec, 1),
                FINISHED_AT=now_ist().replace(microsecond=0).isoformat(sep=" "))
        with _pb_lock:
            if _pb_stop.get(batch_id) is stop:
                _pb_stop.pop(batch_id, None)
    logger.info(f"[msa-alloc] prebuilt {done} part(s) of {batch_id} in {took}s ({failed} skipped"
                f"{', waited ' + str(round(waited_sec)) + 's for a listing' if waited_sec >= 1 else ''}"
                f"{', STOPPED' if stopped else ''})")
    return {"done": done, "failed": failed, "seconds": took, "stopped": stopped,
            "waited_sec": round(waited_sec, 1)}


def refresh_build(batch_id: str, user: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Rebuild a batch that already has a review (done or failed); None when it
    has none — the approve or the page's Generate builds that one."""
    try:
        with _engine().connect() as conn:
            if not build_status(conn, batch_id):
                return None
    except Exception as e:
        logger.warning(f"[msa-alloc] status check before refresh failed: {e}")
        return None
    return schedule_build(batch_id, user, again=True)


# ---------------------------------------------------------------------------
# MJ split of builds made before it existed (2026-10-26): one background pass
# per batch over every grid's store rows, then MJ_REQ_REM / MJ_STORES_SHORT
# are filled on the national rows. Marked in WHY_DONE_TABLE (GRID 'MJ_SPLIT').
# ---------------------------------------------------------------------------
MJ_SPLIT = "MJ_SPLIT"
_split_lock = threading.Lock()
_split_running: set = set()


def _mark_mj_split(conn, batch_id: str) -> None:
    conn.execute(text(f"DELETE FROM {WHY_DONE_TABLE} WHERE BATCH_ID = :b AND GRID = :g"),
                 {"b": batch_id, "g": MJ_SPLIT})
    conn.execute(text(f"INSERT INTO {WHY_DONE_TABLE} (BATCH_ID, GRID, MAJ_CAT, VERSION) "
                      f"VALUES (:b, :g, N'*', 1)"), {"b": batch_id, "g": MJ_SPLIT})
    conn.commit()


def mj_split_ready(conn, batch_id: str) -> bool:
    return bool(conn.execute(text(f"""
        SELECT 1 FROM {WHY_DONE_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND GRID = :g
    """), {"b": batch_id, "g": MJ_SPLIT}).first())


def mj_split_update_sql(g: Dict[str, Any], src: Sources) -> str:
    return f"""WITH {store_rows_sql(g, src)},{_mj_split_ctes()}
UPDATE {NAT_TABLE}
SET MJ_REQ_REM = ISNULL(nm.MJ_REQ_REM, 0), MJ_STORES_SHORT = ISNULL(nm.MJ_STORES_SHORT, 0)
FROM {NAT_TABLE} LEFT JOIN nm ON nm.MAJ_CAT = {NAT_TABLE}.MAJ_CAT AND nm.GRID_VAL = {NAT_TABLE}.GRID_VAL
WHERE {NAT_TABLE}.BATCH_ID = :bid AND {NAT_TABLE}.GRID = :grid"""


def compute_mj_split(conn, batch_id: str) -> None:
    t0 = time.time()
    ensure_tables(conn)
    src = resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    built = {r[0] for r in conn.execute(text(
        f"SELECT DISTINCT GRID FROM {NAT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b"), {"b": batch_id}).fetchall()}
    conn.execute(text(f"""UPDATE {NAT_TABLE} SET MJ_REQ_REM = REQ_REM, MJ_STORES_SHORT = STORES_SHORT
                          WHERE BATCH_ID = :b AND GRID = N'{MJ}'"""), {"b": batch_id})
    conn.commit()
    for g in usable_grids(conn, src):
        if g["grid"] == MJ or g["grid"] not in built:
            continue
        conn.execute(text(mj_split_update_sql(g, src)), src.bind(grid=g["grid"]))
        conn.commit()
    _mark_mj_split(conn, batch_id)
    logger.info(f"[msa-alloc] MJ split of {batch_id}: {time.time() - t0:.1f}s")


def schedule_mj_split(batch_id: str) -> bool:
    """Start the one-off MJ split of an older build in the background; False
    when one is already running."""
    with _split_lock:
        if batch_id in _split_running:
            return False
        _split_running.add(batch_id)

    def _work():
        try:
            with _engine().connect() as conn:
                compute_mj_split(conn, batch_id)
        except Exception as e:
            logger.warning(f"[msa-alloc] MJ split of {batch_id} failed: {e}")
        finally:
            with _split_lock:
                _split_running.discard(batch_id)

    threading.Thread(target=_work, name=f"msa-alloc-split-{batch_id}", daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
def list_batches(conn, limit: int = 30) -> List[Dict[str, Any]]:
    """Recent allocation batches, newest first, with where their snapshot lives
    (HISTORY = approved, PARKED / REJECTED, NONE = purged) and the build state."""
    has_build = _table_exists(conn, BUILD_TABLE)
    bsel = ("bd.STATUS AS BUILD_STATUS, bd.STEP AS BUILD_STEP, bd.FINISHED_AT AS BUILT_AT, "
            "bd.DURATION_SEC AS BUILD_SEC" if has_build else
            "CAST(NULL AS NVARCHAR(20)) AS BUILD_STATUS, CAST(NULL AS NVARCHAR(200)) AS BUILD_STEP, "
            "CAST(NULL AS DATETIME) AS BUILT_AT, CAST(NULL AS FLOAT) AS BUILD_SEC")
    bjoin = (f"LEFT JOIN {BUILD_TABLE} bd WITH (NOLOCK) ON bd.BATCH_ID = b.BATCH_ID"
             if has_build else "")
    rows = conn.execute(text(f"""
        WITH b AS (
            SELECT TOP (:lim) BATCH_ID, MIN(CREATED_AT) AS CREATED_AT,
                   COUNT(*) AS MAJCATS, SUM(ISNULL(SHIP_QTY, 0)) AS SHIP_QTY,
                   SUM(CASE WHEN STATUS = 'DONE' THEN 1 ELSE 0 END) AS DONE
            FROM {QUEUE_TABLE} WITH (NOLOCK)
            GROUP BY BATCH_ID
            ORDER BY MAX(CREATED_AT) DESC
        )
        SELECT b.*, s.STATUS AS RUN_STATUS, s.USER_NAME,
               TRY_CAST(JSON_VALUE(s.REQUEST_JSON, '$.mj_req_growth_pct') AS FLOAT) AS GROWTH_PCT,
               CASE WHEN EXISTS (SELECT 1 FROM {LISTING_HIST} h WITH (NOLOCK)
                                 WHERE h.SESSION_ID = b.BATCH_ID) THEN 'HISTORY'
                    WHEN EXISTS (SELECT 1 FROM {LISTING_PARK} p WITH (NOLOCK)
                                 WHERE p.SESSION_ID = b.BATCH_ID AND p.PARK_STATUS = 'PARKED')
                         THEN 'PARKED'
                    WHEN EXISTS (SELECT 1 FROM {LISTING_PARK} p WITH (NOLOCK)
                                 WHERE p.SESSION_ID = b.BATCH_ID AND p.PARK_STATUS = 'REJECTED')
                         THEN 'REJECTED'
                    ELSE 'NONE' END AS SNAPSHOT,
               {bsel}
        FROM b
        LEFT JOIN {SESSIONS_TABLE} s WITH (NOLOCK) ON s.SESSION_ID = b.BATCH_ID
        {bjoin}
        ORDER BY b.CREATED_AT DESC
    """), {"lim": int(limit)}).mappings().all()
    return [dict(r) for r in rows]


_seg_cache: Dict[str, Any] = {"at": 0.0, "map": {}}


def _fill_seg(conn, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Builds made before SEG was stored (2026-10-23) have SEG NULL: take it
    from vw_master_product (MAX(SEG) per MAJ_CAT, the listing's own rule)."""
    if all(r.get("SEG") for r in rows):
        return rows
    if time.time() - _seg_cache["at"] > 600:
        _seg_cache["map"] = {r[0]: r[1] for r in conn.execute(text(
            "SELECT MAJ_CAT, MAX(SEG) FROM vw_master_product WITH (NOLOCK) GROUP BY MAJ_CAT")).fetchall()}
        _seg_cache["at"] = time.time()
    for r in rows:
        if not r.get("SEG"):
            r["SEG"] = _seg_cache["map"].get(r.get("MAJ_CAT"))
    return rows


_store_cache: Dict[str, Any] = {"at": 0.0, "map": {}}


ST_STATUSES = ("OLD", "NEW", "UPC")             # the store's own status (store master), as MSA Option Status
_st_status_cache: Dict[str, Dict[str, str]] = {}


def store_statuses(conn, batch_id: str) -> Dict[str, str]:
    """{store: OLD / NEW / UPC / OTHER} — the store's status at the run: its listing rows'
    ST_STATUS (store master, as msa_option_status.ss_bucket_expr), read once per batch."""
    if batch_id in _st_status_cache:
        return _st_status_cache[batch_id]
    out: Dict[str, str] = {}
    try:
        src = resolve_sources(conn, batch_id)
        if src.listing and "ST_STATUS" in _cols(conn, src.listing):
            for w, st in conn.execute(text(f"""
                    SELECT L.WERKS, MAX(UPPER(LTRIM(RTRIM(CAST(L.ST_STATUS AS NVARCHAR(50))))))
                    FROM {_q(src.listing)} L WITH (NOLOCK) WHERE {src.where('L', 'listing')}
                    GROUP BY L.WERKS"""), src.bind()).fetchall():
                out[str(w).strip()] = st if st in ST_STATUSES else "OTHER"
    except Exception as e:                          # the column only labels the rows
        logger.warning(f"[msa-alloc] store status of {batch_id}: {e}")
    if len(_st_status_cache) > 20:
        _st_status_cache.clear()
    _st_status_cache[batch_id] = out
    return out


def enrich_stores(conn, rows: List[Dict[str, Any]], batch_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Store name, zone and state from vw_master_store (one row per ST_CD).
    Newer stores carry the literal 'NA' in ST_FULL_NM / ZONE / STATE: the name
    falls back to ST_NM and 'NA' reads as empty. With batch_id also ST_STATUS:
    the store's status at the run, OLD / NEW / UPC (store_statuses)."""
    def val(v):
        v = (v or "").strip() if isinstance(v, str) else v
        return None if v in ("", "NA") else v

    if time.time() - _store_cache["at"] > 600:
        try:
            _store_cache["map"] = {
                r[0]: {"ST_NAME": val(r[1]) or val(r[2]), "ZONE": val(r[3]), "STATE": val(r[4])}
                for r in conn.execute(text(
                    "SELECT ST_CD, ST_FULL_NM, ST_NM, ZONE, STATE FROM vw_master_store WITH (NOLOCK)"
                )).fetchall()}
            _store_cache["at"] = time.time()
        except Exception as e:
            logger.warning(f"[msa-alloc] vw_master_store read failed: {e}")
    sts = store_statuses(conn, batch_id) if batch_id else None
    for r in rows:
        r.update(_store_cache["map"].get(r.get("WERKS"), {"ST_NAME": None, "ZONE": None, "STATE": None}))
        if sts is not None:
            r["ST_STATUS"] = sts.get(str(r.get("WERKS") or "").strip())
    return rows


def param_of_row(r: Dict[str, Any]) -> str:
    """PARAMETER of a built row on the current rule (MSA left ÷ MJ requirement
    left), so builds made under the old rule read the same way."""
    req = r.get("MJ_REQ_REM")
    if req is None:
        req = r.get("REQ_REM")
    return parameter_of(r.get("MSA_REM"), req)


def _reparam(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for r in rows:
        r["PARAMETER"] = param_of_row(r)
    return rows


def national_rows(conn, batch_id: str, grid: str, include_zero: bool = False) -> List[Dict[str, Any]]:
    """Built national rows of one grid. Without include_zero, only MAJ_CATs (×
    values) with a requirement or a shipment."""
    zero = "" if include_zero else " AND (REQ_OP > 0 OR SHIP_QTY > 0)"
    rows = conn.execute(text(f"""
        SELECT * FROM {NAT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g{zero}
        ORDER BY MSA_QTY DESC, MAJ_CAT, GRID_VAL
    """), {"b": batch_id, "g": grid}).mappings().all()
    return _reparam(_fill_seg(conn, [dict(r) for r in rows]))


def majcat_rows(conn, batch_id: str, maj_cat: str) -> List[Dict[str, Any]]:
    """Every grid's built national rows for one MAJ_CAT — the MAJ_CAT detail."""
    rows = conn.execute(text(f"""
        SELECT * FROM {NAT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND MAJ_CAT = :mc
        ORDER BY GRID, REQ_OP DESC, GRID_VAL
    """), {"b": batch_id, "mc": maj_cat}).mappings().all()
    return _reparam(_fill_seg(conn, [dict(r) for r in rows]))


GH_ALL = "*"   # marker row: the batch's GH flags were worked out


def compute_gh(conn, batch_id: str, src: Optional["Sources"] = None,
               grids: Optional[List[Dict[str, Any]]] = None) -> None:
    """GH_<grid> of the run per MAJ_CAT: 1 = the allocator applies the grid's
    caps / vetoes to the MAJ_CAT (rule_engine_per_opt gh_applies), 0 = it
    skips the grid. MAX over the MAJ_CAT's listing rows. One listing scan."""
    src = src or resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    grids = grids or usable_grids(conn, src)
    lcols = _cols(conn, src.listing)
    have = [(g["grid"], f"GH_{g['grid']}") for g in grids if f"GH_{g['grid']}".upper() in lcols]
    conn.execute(text(f"DELETE FROM {GH_TABLE} WHERE BATCH_ID = :b"), {"b": batch_id})
    rows = []
    if have:
        sel = ", ".join(f"MAX(TRY_CAST(L.{_q(c)} AS INT)) AS {_q(gname)}" for gname, c in have)
        for r in conn.execute(text(f"""
            SELECT L.MAJ_CAT, {sel} FROM {_q(src.listing)} L WITH (NOLOCK)
            WHERE {src.where('L', 'listing')} AND L.MAJ_CAT IS NOT NULL
            GROUP BY L.MAJ_CAT
        """), src.bind()).mappings():
            rows += [{"b": batch_id, "mc": r["MAJ_CAT"], "g": gname, "v": r[gname]} for gname, _ in have]
    rows.append({"b": batch_id, "mc": GH_ALL, "g": GH_ALL, "v": None})
    conn.execute(text(f"INSERT INTO {GH_TABLE} (BATCH_ID, MAJ_CAT, GRID, GH) VALUES (:b, :mc, :g, :v)"), rows)
    conn.commit()


_gh_lock = threading.Lock()


def gh_flags(conn, batch_id: str, maj_cat: str) -> Dict[str, Optional[bool]]:
    """{grid: True / False / None} for one MAJ_CAT; worked out for the whole
    batch on first request when the build predates it."""
    ensure_tables(conn)
    def made():
        return conn.execute(text(f"SELECT 1 FROM {GH_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND MAJ_CAT = :a"),
                            {"b": batch_id, "a": GH_ALL}).first()
    if not made():
        with _gh_lock:
            if not made():
                compute_gh(conn, batch_id)
    return {r[0]: (None if r[1] is None else bool(r[1])) for r in conn.execute(text(f"""
        SELECT GRID, GH FROM {GH_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND MAJ_CAT = :mc
    """), {"b": batch_id, "mc": maj_cat}).fetchall()}


def add_mj_split(rows: List[Dict[str, Any]], mj_rem: Dict[tuple, float], key) -> List[Dict[str, Any]]:
    """MJ_REQ_REM on grid store rows: the store's MJ requirement left
    (mj_rem[key(row)]) shared across its value rows by their requirement left,
    else REQ_OP, else evenly — the same rule as the national MJ split."""
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(key(r), []).append(r)
    for k, rs in groups.items():
        rem = float(mj_rem.get(k) or 0)
        t_rem = sum(max(float(r.get("REQ_REM") or 0), 0) for r in rs)
        t_op = sum(float(r.get("REQ_OP") or 0) for r in rs)
        for r in rs:
            w = (max(float(r.get("REQ_REM") or 0), 0) / t_rem if t_rem > 0
                 else float(r.get("REQ_OP") or 0) / t_op if t_op > 0 else 1.0 / len(rs))
            r["MJ_REQ_REM"] = rem * w if rem > 0 else 0.0
    return rows


def mj_split_stores(conn, batch_id: str, grid: str, rows: List[Dict[str, Any]],
                    maj_cat: Optional[str] = None, werks: Optional[str] = None) -> List[Dict[str, Any]]:
    """MJ_REQ_REM on the store rows of one MAJ_CAT (maj_cat) or of one store
    (werks): MJ rows carry their own REQ_REM; a grid's value rows the store's
    MJ requirement left split over its values (add_mj_split)."""
    if grid == MJ:
        return [dict(r, MJ_REQ_REM=r.get("REQ_REM")) for r in rows]
    if maj_cat is not None:
        mj = {(r["WERKS"],): r.get("REQ_REM") for r in store_rows_for_majcat(conn, batch_id, MJ, maj_cat)}
        return add_mj_split([dict(r) for r in rows], mj, lambda r: (r["WERKS"],))
    mj = {(r["MAJ_CAT"],): r.get("REQ_REM") for r in store_rows_for_werks(conn, batch_id, MJ, werks)}
    return add_mj_split([dict(r) for r in rows], mj, lambda r: (r["MAJ_CAT"],))


def store_list(conn, batch_id: str) -> List[Dict[str, Any]]:
    """Stores of a built batch (MJ store rows): the store picker and the Store
    level's one line per store (user 2026-12-09: "in store report add one liner
    report just like national … store wise and when we click on particular store
    than open maj_cat wise"). Per store, over its MAJ_CATs: Σ of every store
    metric (DISP_Q … OPTS_SHIPPED), MAJCATS = MAJ_CATs with a need or a
    shipment (the store view's rows), MAJCATS_SHORT = need left > 0, and the
    fill after the run as on the MAJ_CAT rows — FILL_QTY = Σ MIN(MAX(OP_STK +
    SHIP, 0), MBQ) over MAJ_CATs with a plan (MBQ > 0), FILL_LOW = those of its
    MAJ_CATs filled below FILL_MIN %."""
    sums = ", ".join(f"SUM(ISNULL({c}, 0)) AS {c}" for c in _STORE_METRICS)
    q = "(CASE WHEN ISNULL(OP_STK, 0) + ISNULL(SHIP_QTY, 0) < 0 THEN 0 WHEN ISNULL(OP_STK, 0) + ISNULL(SHIP_QTY, 0) > MBQ THEN MBQ ELSE ISNULL(OP_STK, 0) + ISNULL(SHIP_QTY, 0) END)"
    rows = conn.execute(text(f"""
        SELECT WERKS, MAX(RDC) AS RDC,
               {sums},
               SUM(CASE WHEN REQ_OP > 0 OR SHIP_QTY > 0 THEN 1 ELSE 0 END) AS MAJCATS,
               SUM(CASE WHEN REQ_REM > 0 THEN 1 ELSE 0 END) AS MAJCATS_SHORT,
               SUM(CASE WHEN MBQ > 0 THEN {q} ELSE 0 END) AS FILL_QTY,
               SUM(CASE WHEN MBQ > 0 AND {q} < :fm * MBQ THEN 1 ELSE 0 END) AS FILL_LOW
        FROM {STORE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g
        GROUP BY WERKS ORDER BY WERKS
    """), {"b": batch_id, "g": MJ, "fm": FILL_MIN / 100.0}).mappings().all()
    return [dict(r) for r in rows]


def plan_split(conn, batch_id: str) -> List[Dict[str, Any]]:
    """Stores of every MAJ_CAT (the build's MJ store rows) split by whether the
    MAJ_CAT is planned at the store (DISP_Q > 0) and by where the store stands
    after the run: a need (REQ_OP > 0), need left (REQ_REM > 0), shipped
    (SHIP_QTY > 0). Store count and sums of each split — the MAJ_CAT table's
    PLAN STORES and the hover behind its store counts."""
    rows = conn.execute(text(f"""
        SELECT MAJ_CAT, PLANNED, NEED, NEED_LEFT, SHIPPED, COUNT(*) AS STORES,
               SUM(DISP_Q) AS DISP_Q, SUM(MBQ) AS MBQ, SUM(OP_STK) AS OP_STK,
               SUM(REQ_OP) AS REQ_OP, SUM(SHIP_QTY) AS SHIP_QTY, SUM(REQ_REM) AS REQ_REM
        FROM (
            SELECT MAJ_CAT, DISP_Q, MBQ, OP_STK, REQ_OP, SHIP_QTY, REQ_REM,
                   CASE WHEN DISP_Q > 0 THEN 1 ELSE 0 END AS PLANNED,
                   CASE WHEN REQ_OP > 0 THEN 1 ELSE 0 END AS NEED,
                   CASE WHEN REQ_REM > 0 THEN 1 ELSE 0 END AS NEED_LEFT,
                   CASE WHEN SHIP_QTY > 0 THEN 1 ELSE 0 END AS SHIPPED
            FROM {STORE_TABLE} WITH (NOLOCK)
            WHERE BATCH_ID = :b AND GRID = :g
        ) s
        GROUP BY MAJ_CAT, PLANNED, NEED, NEED_LEFT, SHIPPED
    """), {"b": batch_id, "g": MJ}).mappings().all()
    return [dict(r) for r in rows]


GRT_STK_VIEW = "VW_ET_MSA_STK_WITH_MASTER"   # ET_MSA_STK + MAJ_CAT from the article master
# review column → ET_MSA_STK SLOC; V01 = the RDC's V01 stock (user 2026-11-27: "add one more column v01 from
# same table where is proc_grt and unproc_grt")
GRT_SLOCS = {"PROC_GRT": "V02_GRT", "UNPROC_GRT": "0032", "V01": "V01"}
PEND_TABLE = "ARS_PEND_ALC"


def grt_stock(conn) -> Dict[str, Dict[str, Any]]:
    """Warehouse GRT stock per MAJ_CAT, all RDCs, from the latest ET_MSA_STK
    load (live — as on its DATE, not as at a run): PROC_GRT = SLOC V02_GRT
    (processed, the GRT pool), UNPROC_GRT = SLOC 0032 (not processed yet),
    V01 = SLOC V01.
    MAJ_CAT from VW_ET_MSA_STK_WITH_MASTER. {} when the view is not there."""
    if not _table_exists(conn, GRT_STK_VIEW):
        return {}
    sums = ",\n               ".join(
        f"SUM(CASE WHEN V.SLOC = :{c} THEN TRY_CAST(V.STK_Q AS FLOAT) ELSE 0 END) AS {c}" for c in GRT_SLOCS)
    rows = conn.execute(text(f"""
        SELECT V.MAJ_CAT, MAX(CAST(V.[DATE] AS DATE)) AS STK_DATE,
               {sums}
        FROM {GRT_STK_VIEW} V WITH (NOLOCK)
        WHERE V.SLOC IN ({', '.join(':' + c for c in GRT_SLOCS)})
          AND V.[DATE] = (SELECT MAX([DATE]) FROM {GRT_STK_VIEW} WITH (NOLOCK))
        GROUP BY V.MAJ_CAT
    """), dict(GRT_SLOCS)).mappings().all()
    return {r["MAJ_CAT"]: dict(r) for r in rows}


def open_pending(conn, batch_id: str) -> Optional[Dict[str, Any]]:
    """Open pending list (ARS_PEND_ALC: not closed, ALLOC_QTY − DO_QTY > 0 —
    the rows MSA deducts) per MAJ_CAT: GRT_PEND = ALLOC_TYPE GRT, PEND_ALL =
    every type, PEND_RUN = this batch's own open rows (SESSION_ID). in_list =
    the batch has rows in the list at all (approved runs do; a parked one not
    yet). Live: as now, not as at the run. None when the table is not there."""
    if not _table_exists(conn, PEND_TABLE):
        return None
    q = "(ISNULL(TRY_CAST(P.ALLOC_QTY AS FLOAT), 0) - ISNULL(TRY_CAST(P.DO_QTY AS FLOAT), 0))"
    rows = conn.execute(text(f"""
        SELECT P.MAJ_CAT,
               SUM(CASE WHEN UPPER(LTRIM(RTRIM(ISNULL(P.ALLOC_TYPE, '')))) = 'GRT' THEN {q} ELSE 0 END) AS GRT_PEND,
               SUM({q}) AS PEND_ALL,
               SUM(CASE WHEN P.SESSION_ID = :b THEN {q} ELSE 0 END) AS PEND_RUN
        FROM {PEND_TABLE} P WITH (NOLOCK)
        WHERE ISNULL(P.IS_CLOSED, 0) = 0 AND {q} > 0 AND {clothing_sql('P.ALLOC_TYPE')}
        GROUP BY P.MAJ_CAT
    """), {"b": batch_id}).mappings().all()
    in_list = bool(conn.execute(text(f"SELECT TOP 1 1 FROM {PEND_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :b"),
                                {"b": batch_id}).first())
    return {"by_mc": {r["MAJ_CAT"]: dict(r) for r in rows}, "in_list": in_list}


def _rdc(v) -> str:
    return str(v or "").strip().upper() or BLANK


# ---------------------------------------------------------------------------
# Ageing of an option in MSA (user 2026-11-27: "add ageing in opt so that can easily understand ageing
# of art in msa"; then "for msa/rdc ageing consider vw_master_product … in master_product have data"):
# from the article master — vw_master_product F_GRC_DATE / L_GRC_DATE (first / last goods receipt of the
# article, MASTER_PRODUCT from Snowflake; the view writes them 'YYYY-MM-DD', '0' when there is none).
# An option (GEN_ART × CLR) takes the earliest first receipt and the latest last receipt of its articles:
#   AGE           = days from LAST_GRC to today (IST)   — how long since stock of the option last came in
#                   (user 2026-12-09: "change age(days) formula Today-last GRC"; was from FIRST_GRC);
#                   FIRST_GRC when the master has no last receipt
#   LAST_GRC_DAYS = days from LAST_GRC to today (= AGE when there is a last receipt)
# Company-wide (the master has no RDC), as of today, not as at the run. One MAJ_CAT read ≈ 0.5 s, kept
# AGE_TTL seconds (the key carries the day, so it moves on at midnight).
# ---------------------------------------------------------------------------
AGE_VIEW = "vw_master_product"
AGE_TTL = 1800
_age_cache: Dict[tuple, tuple] = {}


def _day(v):
    if v is None or str(v).strip() in ("", "0"):
        return None
    try:
        return v if hasattr(v, "year") and not hasattr(v, "hour") else datetime.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def option_ages(conn, maj_cat: str) -> Dict[str, Any]:
    """{"date": today (IST), "by": {(GEN_ART int, CLR upper): (FIRST_GRC, LAST_GRC)}} of the MAJ_CAT's
    articles in vw_master_product; by = {} when the view or its GRC columns are not there."""
    today = now_ist().date()
    key = (maj_cat, today)
    hit = _age_cache.get(key)
    if hit and time.time() - hit[0] < AGE_TTL:
        return hit[1]
    out: Dict[str, Any] = {"date": today, "by": {}}
    if {"F_GRC_DATE", "L_GRC_DATE"} <= _cols(conn, AGE_VIEW):
        rows = conn.execute(text(f"""
            SELECT P.GEN_ART_NUMBER, UPPER(LTRIM(RTRIM(ISNULL(P.CLR, '')))) AS CLR,
                   MIN(NULLIF(P.F_GRC_DATE, '0')) AS F, MAX(NULLIF(P.L_GRC_DATE, '0')) AS L
            FROM {AGE_VIEW} P WITH (NOLOCK)
            WHERE P.MAJ_CAT = :mc
            GROUP BY P.GEN_ART_NUMBER, UPPER(LTRIM(RTRIM(ISNULL(P.CLR, ''))))
        """), {"mc": maj_cat}).fetchall()
        for ga, clr, f, last in rows:
            try:
                g = int(float(ga))
            except (TypeError, ValueError):
                continue
            f, last = _day(f), _day(last)
            if f or last:
                out["by"][(g, clr or "")] = (f, last)
    if len(_age_cache) > 200:
        _age_cache.clear()
    _age_cache[key] = (time.time(), out)
    return out


def add_option_ages(rows: List[Dict[str, Any]], ages: Dict[str, Any]) -> None:
    """AGE (days since the LAST goods receipt — the first when there is no last), FIRST_GRC, LAST_GRC and
    LAST_GRC_DAYS on option rows (GEN_ART_NUMBER, CLR); None where the article master has no receipt date
    for the option."""
    by, today = ages.get("by") or {}, ages.get("date")
    for r in rows:
        try:
            g = int(float(r.get("GEN_ART_NUMBER")))
        except (TypeError, ValueError):
            g = None
        f, last = by.get((g, str(r.get("CLR") or "").strip().upper())) or (None, None)
        r["FIRST_GRC"] = str(f) if f else None
        r["LAST_GRC"] = str(last) if last else None
        r["AGE"] = (today - (last or f)).days if (last or f) and today else None
        r["LAST_GRC_DAYS"] = (today - last).days if last and today else None


def rdc_run_split(conn, batch_id: str) -> Dict[str, Dict[str, Dict[str, float]]]:
    """The run's MSA of every MAJ_CAT by RDC (user 2026-11-26: "add hover on msa_qty,
    msa_rem … rdc wise so that can review where is"): {MAJ_CAT: {RDC: {…}}}
      MSA_QTY    Σ FNL_Q of the run's MSA at the RDC
      POOL_USED  Σ POOL_CONSUMED drawn from the RDC (SRC_RDC, else the store's RDC)
      SHIP_QTY   Σ SHIP_QTY sent from it
      MSA_REM    MSA_QTY − POOL_USED
    Every RDC adds up to the MAJ_CAT row (MSA_QTY − POOL_USED = MSA_REM)."""
    src = resolve_sources(conn, batch_id)
    out: Dict[str, Dict[str, Dict[str, float]]] = {}

    def cell(mc, rdc) -> Dict[str, float]:
        return out.setdefault(str(mc or ""), {}).setdefault(_rdc(rdc), {"MSA_QTY": 0.0, "POOL_USED": 0.0, "SHIP_QTY": 0.0})

    for mc, rdc, q in conn.execute(text(f"""
            SELECT M.MAJ_CAT, M.RDC, SUM(CAST(ISNULL(M.FNL_Q, 0) AS FLOAT))
            FROM {_q(src.msa)} M WITH (NOLOCK) WHERE {src.where('M', 'msa')}
            GROUP BY M.MAJ_CAT, M.RDC"""), src.bind()).fetchall():
        cell(mc, rdc)["MSA_QTY"] += float(q or 0)
    if src.alloc:
        acols = _cols(conn, src.alloc)
        draw = "ISNULL(NULLIF(LTRIM(RTRIM(A.SRC_RDC)), N''), A.RDC)" if "SRC_RDC" in acols else "A.RDC"
        for mc, rdc, used, ship in conn.execute(text(f"""
                SELECT A.MAJ_CAT, {draw}, SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT)),
                       SUM(CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT))
                FROM {_q(src.alloc)} A WITH (NOLOCK) WHERE {src.where('A', 'alloc')}
                GROUP BY A.MAJ_CAT, {draw}"""), src.bind()).fetchall():
            c = cell(mc, rdc)
            c["POOL_USED"] += float(used or 0)
            c["SHIP_QTY"] += float(ship or 0)
    for by_rdc in out.values():
        for c in by_rdc.values():
            c["MSA_REM"] = c["MSA_QTY"] - c["POOL_USED"]
    return out


def rdc_live_split(conn, batch_id: str) -> Dict[str, Any]:
    """The live warehouse figures of every MAJ_CAT by RDC: PROC_GRT / UNPROC_GRT / V01
    (latest ET_MSA_STK, SLOC V02_GRT / 0032 / V01, its ST_CD) and GRT_PEND / PEND_ALL
    (open pending list at the RDC that reserves the stock: SRC_RDC, else RDC).
    {"by_mc": {MAJ_CAT: {RDC: {…}}}, "in_list": the run is in the pending list}."""
    by: Dict[str, Dict[str, Dict[str, float]]] = {}
    grt_date = None

    def cell(mc, rdc) -> Dict[str, float]:
        return by.setdefault(str(mc or ""), {}).setdefault(_rdc(rdc), {})

    if _table_exists(conn, GRT_STK_VIEW):
        grt_date = conn.execute(text(f"SELECT CAST(MAX([DATE]) AS DATE) FROM {GRT_STK_VIEW} WITH (NOLOCK)")).scalar()
        sums = ", ".join(f"SUM(CASE WHEN V.SLOC = :{c} THEN TRY_CAST(V.STK_Q AS FLOAT) ELSE 0 END)" for c in GRT_SLOCS)
        for row in conn.execute(text(f"""
                SELECT V.MAJ_CAT, V.ST_CD, {sums}
                FROM {GRT_STK_VIEW} V WITH (NOLOCK)
                WHERE V.SLOC IN ({', '.join(':' + c for c in GRT_SLOCS)})
                  AND V.[DATE] = (SELECT MAX([DATE]) FROM {GRT_STK_VIEW} WITH (NOLOCK))
                GROUP BY V.MAJ_CAT, V.ST_CD"""), dict(GRT_SLOCS)).fetchall():
            c = cell(row[0], row[1])
            for i, k in enumerate(GRT_SLOCS):
                c[k] = c.get(k, 0.0) + float(row[2 + i] or 0)
    in_list = None
    if _table_exists(conn, PEND_TABLE):
        pcols = _cols(conn, PEND_TABLE)
        res = "ISNULL(NULLIF(LTRIM(RTRIM(P.SRC_RDC)), N''), P.RDC)" if "SRC_RDC" in pcols else "P.RDC"
        q = "(ISNULL(TRY_CAST(P.ALLOC_QTY AS FLOAT), 0) - ISNULL(TRY_CAST(P.DO_QTY AS FLOAT), 0))"
        for mc, rdc, grt, alls in conn.execute(text(f"""
                SELECT P.MAJ_CAT, {res},
                       SUM(CASE WHEN UPPER(LTRIM(RTRIM(ISNULL(P.ALLOC_TYPE, '')))) = 'GRT' THEN {q} ELSE 0 END),
                       SUM({q})
                FROM {PEND_TABLE} P WITH (NOLOCK)
                WHERE ISNULL(P.IS_CLOSED, 0) = 0 AND {q} > 0 AND {clothing_sql('P.ALLOC_TYPE')}
                GROUP BY P.MAJ_CAT, {res}""")).fetchall():
            c = cell(mc, rdc)
            c["GRT_PEND"] = c.get("GRT_PEND", 0.0) + float(grt or 0)
            c["PEND_ALL"] = c.get("PEND_ALL", 0.0) + float(alls or 0)
        in_list = bool(conn.execute(text(f"SELECT TOP 1 1 FROM {PEND_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :b"),
                                    {"b": batch_id}).first())
    return {"by_mc": by, "in_list": in_list, "grt_date": str(grt_date) if grt_date else None}


# ---------------------------------------------------------------------------
# Shipped over 100 % of plan, bottom-up (2026-11-25, user: "over 100% should be
# bottom up"): measured on the run's allocation rows at the size (variant) — the
# grain the allocator ships — and added up: option, grid value, store, MAJ_CAT.
#   room = MAX(SZ_MBQ − SZ_STK, 0)   what the size could take before 100 % of
#                                     its size plan
#   over = MAX(SHIP − room, 0)        shipped above it
# Why (per size row): PACK = within one pack above the room (PAK_SZ > 1,
# over < PAK_SZ: the pack rounding), ROUNDS = shipped in a 2nd+ round
# (ALLOC_ROUND ≥ 2), else OTHER. So every grid's values add up to the MAJ_CAT.
# ---------------------------------------------------------------------------
OVER_CAUSES = ("PACK", "ROUNDS", "OTHER")


def over_cause(over: float, pak: float, rnd: float) -> str:
    if pak > 1 and over < pak:
        return "PACK"
    return "ROUNDS" if rnd >= 2 else "OTHER"


def over_size_sql(src: "Sources", acols: set, extra_where: str = "", attrs: Sequence[str] = ()) -> str:
    """The run's shipped size rows (store × variant): SHIP, SZ_MBQ, SZ_STK,
    PAK_SZ, ALLOC_ROUND, and each attribute's value ([a:<attr>], as the grids
    read it). Needs SZ_MBQ / SZ_STK on the allocation snapshot."""
    if not {"SZ_MBQ", "SZ_STK"} <= acols:
        raise RuntimeError("this run's allocation rows have no size plan (SZ_MBQ / SZ_STK)")
    num = lambda c, d=0: f"CAST(ISNULL(A.{_q(c)}, {d}) AS FLOAT)" if c in acols else f"CAST({d} AS FLOAT)"  # noqa: E731
    vkey = "A.VAR_ART" if "VAR_ART" in acols else "CONCAT(A.GEN_ART_NUMBER, N'|', A.CLR, N'|', A.SZ)"
    av = "".join(f", MAX({val_expr('A.' + _q(a))}) AS [a:{a}]" for a in attrs if a.upper() in acols)
    return f"""
        SELECT A.MAJ_CAT, A.WERKS, A.GEN_ART_NUMBER, A.CLR, {vkey} AS VAR_ART, MAX(A.SZ) AS SZ,
               SUM({num('SHIP_QTY')}) AS SHIP, MAX({num('SZ_MBQ')}) AS SZ_MBQ, MAX({num('SZ_STK')}) AS SZ_STK,
               MAX({num('PAK_SZ', 1)}) AS PAK, MAX({num('ALLOC_ROUND')}) AS RND{av}
        FROM {_q(src.alloc)} A WITH (NOLOCK)
        WHERE {src.where('A', 'alloc')} AND A.SHIP_QTY > 0{extra_where}
        GROUP BY A.MAJ_CAT, A.WERKS, A.GEN_ART_NUMBER, A.CLR, {vkey}"""


def over_sizes(conn, batch_id: str) -> List[Dict[str, Any]]:
    """Shipped over 100 % of plan per MAJ_CAT × store, bottom-up from the size
    rows (see above): SHIP, OVER_100, SIZES_OVER and OVER by why. One read of
    the run's allocation rows (~5 s on HOPC866 for a full run)."""
    src = resolve_sources(conn, batch_id)
    if not src.alloc:
        return []
    acols = _cols(conn, src.alloc)
    out: Dict[tuple, Dict[str, Any]] = {}
    for r in conn.execute(text(over_size_sql(src, acols)), src.bind()).mappings():
        ship = float(r["SHIP"] or 0)
        over = max(ship - max(float(r["SZ_MBQ"] or 0) - float(r["SZ_STK"] or 0), 0.0), 0.0)
        t = out.setdefault((r["MAJ_CAT"], r["WERKS"]), {"MAJ_CAT": r["MAJ_CAT"], "WERKS": r["WERKS"], "SHIP": 0.0,
                                                         "OVER_100": 0.0, "SIZES_OVER": 0,
                                                         **{f"OVER_{c}": 0.0 for c in OVER_CAUSES}})
        t["SHIP"] += ship
        if over > 0:
            t["OVER_100"] += over
            t["SIZES_OVER"] += 1
            t[f"OVER_{over_cause(over, float(r['PAK'] or 1), float(r['RND'] or 0))}"] += over
    return list(out.values())


def store_rows_for_majcat(conn, batch_id: str, grid: str, maj_cat: str) -> List[Dict[str, Any]]:
    """Store rows of one MAJ_CAT. MJ is prebuilt; other grids are computed and
    stored on first request, then read from the table."""
    ensure_tables(conn)
    if grid != MJ:
        have = conn.execute(text(f"""
            SELECT 1 FROM {DRILL_TABLE} WITH (NOLOCK)
            WHERE BATCH_ID = :b AND GRID = :g AND MAJ_CAT = :mc
        """), {"b": batch_id, "g": grid, "mc": maj_cat}).first()
        if not have:
            src = resolve_sources(conn, batch_id)
            if not src.listing:
                raise RuntimeError("no listing snapshot for this batch")
            g = next((x for x in usable_grids(conn, src) if x["grid"] == grid), None)
            if not g:
                raise ValueError(f"grid {grid} is not available for this batch")
            conn.execute(text(f"DELETE FROM {STORE_TABLE} WHERE BATCH_ID = :bid AND GRID = :grid "
                              f"AND MAJ_CAT = :mc"), {"bid": batch_id, "grid": grid, "mc": maj_cat})
            conn.execute(text(store_select_sql(g, src, maj_cat=True, insert=True)),
                         src.bind(grid=grid, mc=maj_cat))
            conn.execute(text(f"INSERT INTO {DRILL_TABLE} (BATCH_ID, GRID, MAJ_CAT) "
                              f"VALUES (:b, :g, :mc)"), {"b": batch_id, "g": grid, "mc": maj_cat})
            conn.commit()
    rows = conn.execute(text(f"""
        SELECT * FROM {STORE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g AND MAJ_CAT = :mc
        ORDER BY REQ_REM DESC, WERKS
    """), {"b": batch_id, "g": grid, "mc": maj_cat}).mappings().all()
    return [dict(r) for r in rows]


def store_rows_for_werks(conn, batch_id: str, grid: str, werks: str) -> List[Dict[str, Any]]:
    """Every MAJ_CAT (× grid value) of one store. MJ is prebuilt; other grids
    are computed live (one listing scan, not stored)."""
    ensure_tables(conn)
    if grid == MJ:
        rows = conn.execute(text(f"""
            SELECT * FROM {STORE_TABLE} WITH (NOLOCK)
            WHERE BATCH_ID = :b AND GRID = :g AND WERKS = :w
            ORDER BY REQ_REM DESC, MAJ_CAT
        """), {"b": batch_id, "g": grid, "w": werks}).mappings().all()
        return [dict(r) for r in rows]
    src = resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    g = next((x for x in usable_grids(conn, src) if x["grid"] == grid), None)
    if not g:
        raise ValueError(f"grid {grid} is not available for this batch")
    rows = conn.execute(text(store_select_sql(g, src, werks=True) +
                             " ORDER BY REQ_REM DESC, MAJ_CAT, GRID_VAL"),
                        src.bind(w=werks)).mappings().all()
    return [dict(r) for r in rows]


def option_rows(conn, batch_id: str, grid: str, werks: str, maj_cat: str,
                grid_val: Optional[str]) -> List[Dict[str, Any]]:
    src = resolve_sources(conn, batch_id)
    if not src.alloc:
        return []
    g = next((x for x in list_grids(conn) if x["grid"] == grid), {"grid": MJ, "attr": None})
    params = src.bind(w=werks, mc=maj_cat)
    with_val = bool(grid_val) and grid != MJ
    if with_val:
        params["gv"] = grid_val
    rows = conn.execute(text(options_sql(g, src, with_val)), params).mappings().all()
    return [dict(r) for r in rows]
