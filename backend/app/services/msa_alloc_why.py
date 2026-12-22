"""
MSA vs Alloc review — why MSA was left while stores stayed short.

For a MAJ_CAT (× grid value) the run's own snapshots say why requirement that
had MSA behind it was not filled. Two stages, both kept in WHY_TABLE:

  LISTING  store × option rows with MSA (MSA_FNL_Q > 0) and a requirement
           (OPT_REQ_ROD, else OPT_REQ > 0) that never reached the allocator:
           not listed or not eligible. REASON = ELIG_REASON when the row is
           ineligible (NO_DISPLAY, TBL_SIZE_LT_60, ...), else the LISTED_REASON
           gate list (R06_PRI_100 + R09_HEADROOM_TRIVIAL, ...).
           REQ_QTY = Σ that requirement (one round).
  ALLOC    size rows of listed options the engine skipped or only part-filled
           (SZ_REQ > SHIP_QTY, status not ALLOCATED). REASON = the binding
           SKIP_REASON code (round traces like "B[TBL.r1.rk4] …; " and detail in
           brackets / parentheses stripped; a grid in [MJ_<grid>] is kept).
           REQ_QTY = Σ (SZ_REQ − SHIP_QTY).
  per reason: STORE_OPTS (store × option rows), STORES, OPTS (article × colour)
  and MSA_QTY = the MSA standing in those options: MSA_FNL_Q per option
  (LISTING) or FNL_Q per variant (ALLOC), counted ONCE — both carry the same
  pool figure on every store and RDC (MW_JKT_FS, 2026-10-24: Σ per option
  85,831 = the MSA snapshot; Σ per RDC × option doubles it). Not additive
  across reasons: one option can be blocked for different reasons in
  different stores.
  RDC      MJ only, where the MSA left sits: per RDC, MSA_ALL = run-time MSA
           at the RDC (MSA snapshot), MSA_QTY = MSA_ALL − Σ POOL_CONSUMED drawn
           from it (alloc SRC_RDC, else the store's RDC), REQ_QTY = Σ REQ_REM of
           the RDC's stores, STORES = stores short, STORE_OPTS = stores.
           Information, not a blocking reason — stores can draw on another
           RDC's stock.
  MJ_LISTING / MJ_ALLOC / MJ_NONE   MJ only — the MAJ_CAT's MJ requirement left
           (REQ_REM of its short stores) shared across the reasons that held
           back each store's options, in proportion to the requirement each
           reason held back at that store; a short store with no held-back
           option (nothing with MSA to send) → MJ_NONE / NO_OPTION_WITH_STOCK.
           REQ_QTY = MJ requirement attributed, STORES = short stores touched.
           Σ over a MAJ_CAT = its MJ_REQ_REM — the figures the page leads with.
REASON 'UNLISTED_NO_GATE' = not listed with no gate recorded (keeps it apart
from ELIG_REASON 'NOT_LISTED', the LISTING-flag gate).
REASON 'NO_POOL_MSA_UNSENT' = the review's split of the allocator's NO_POOL_MSA:
the size row never entered a round (ALLOC_ROUND 0), its pool still had stock
(FNL_Q_REM > 0) and it has no POOL_EMPTY remark — the warehouse had not run
out (the allocator writes NO_POOL_MSA on any size row left at 0). Needs those
three columns on the alloc snapshot; without them the code stays NO_POOL_MSA.

MJ is worked out for the whole batch in one pass (at build time, or on first
request for builds made before 2026-10-26); other grids per MAJ_CAT on first
request. WHY_DONE_TABLE marks what exists and with which WHY_VERSION — a set
made by an older version is worked out again on its next request. why_detail() adds the option and
store view of one MAJ_CAT (× value), read live (cached in memory).
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, defaultdict
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.services import msa_alloc_review as mar

WHY_TABLE = mar.WHY_TABLE
WHY_DONE_TABLE = mar.WHY_DONE_TABLE
ALL_MAJCATS = "*"
WHY_VERSION = 4   # 2: MSA once per option / variant; 3: MJ-based attribution (MJ_* stages);
#                  4: NO_POOL_MSA_UNSENT split out of NO_POOL_MSA

NO_OPTION = "NO_OPTION_WITH_STOCK"   # short store with no held-back option that had stock

WHY_COLS = ["MAJ_CAT", "GRID_VAL", "STAGE", "REASON", "STORE_OPTS", "STORES", "OPTS",
            "REQ_QTY", "MSA_QTY", "MSA_ALL"]

# SKIP_REASON → binding code. Alias A. Exposes rc.code.
SKIP_REASON_APPLY = """
    CROSS APPLY (SELECT LTRIM(RTRIM(ISNULL(A.SKIP_REASON, N''))) AS t) r0
    CROSS APPLY (SELECT CASE WHEN RIGHT(r0.t, 1) = N';' THEN LEFT(r0.t, LEN(r0.t) - 1) ELSE r0.t END AS t) r1
    CROSS APPLY (SELECT LTRIM(CASE WHEN r1.t LIKE N'B[[]%' AND CHARINDEX(N';', r1.t) > 0
                                   THEN RIGHT(r1.t, CHARINDEX(N';', REVERSE(r1.t)) - 1) ELSE r1.t END) AS t) r2
    CROSS APPLY (SELECT PATINDEX(N'%[(,; []%', r2.t + N' ') AS p) r3
    CROSS APPLY (SELECT ISNULL(NULLIF(LEFT(r2.t, r3.p - 1), N''), N'NO_REASON')
                        + CASE WHEN SUBSTRING(r2.t, r3.p, 1) = N'['
                               THEN N' ' + REPLACE(SUBSTRING(r2.t, r3.p + 1,
                                                   CHARINDEX(N']', r2.t + N']') - r3.p - 1), N'MJ_', N'')
                               ELSE N'' END AS code) rc"""

UNSENT = "NO_POOL_MSA_UNSENT"
_UNSENT_COLS = ("ALLOC_ROUND", "FNL_Q_REM", "ALLOC_REMARKS")


def skip_apply(acols: set) -> str:
    """SKIP_REASON_APPLY plus the split of NO_POOL_MSA rows that never entered a
    round with stock still in the pool (UNSENT). Alias A. Exposes rs.code."""
    if all(c in acols for c in _UNSENT_COLS):
        return SKIP_REASON_APPLY + f"""
    CROSS APPLY (SELECT CASE WHEN rc.code = N'NO_POOL_MSA' AND ISNULL(A.ALLOC_ROUND, 0) = 0
                              AND ISNULL(A.FNL_Q_REM, 0) > 0
                              AND ISNULL(A.ALLOC_REMARKS, N'') NOT LIKE N'%POOL[_]EMPTY%'
                             THEN N'{UNSENT}' ELSE rc.code END AS code) rs"""
    return SKIP_REASON_APPLY + "\n    CROSS APPLY (SELECT rc.code AS code) rs"


def _listing_bits(lcols: set):
    """(CROSS APPLY, reason expression, requirement expression, blocked filter)
    for the listing snapshot's columns — older snapshots lack some of them."""
    has = lcols.__contains__
    apply = ""
    if has("LISTED_REASON"):
        apply = """
    CROSS APPLY (SELECT LTRIM(RTRIM(ISNULL(L.LISTED_REASON, N''))) AS t) l0
    CROSS APPLY (SELECT CASE WHEN RIGHT(l0.t, 1) = N';' THEN LEFT(l0.t, LEN(l0.t) - 1) ELSE l0.t END AS t) lr"""
        listed = "ISNULL(NULLIF(REPLACE(lr.t, N';', N' + '), N''), N'UNLISTED_NO_GATE')"
    else:
        listed = "N'UNLISTED_NO_GATE'"
    if has("ELIG_FLAG") and has("ELIG_REASON"):
        reason = (f"CASE WHEN ISNULL(L.ELIG_FLAG, 1) = 0 "
                  f"AND ISNULL(NULLIF(LTRIM(RTRIM(L.ELIG_REASON)), N''), N'OK') <> N'OK' "
                  f"THEN UPPER(LTRIM(RTRIM(L.ELIG_REASON))) ELSE {listed} END")
        blocked = "NOT (ISNULL(L.LISTED_FLAG, 0) = 1 AND ISNULL(L.ELIG_FLAG, 1) = 1)"
    else:
        reason = listed
        blocked = "ISNULL(L.LISTED_FLAG, 0) = 0"
    if has("OPT_REQ_ROD"):
        req = "CAST(ISNULL(L.OPT_REQ_ROD, ISNULL(L.OPT_REQ, 0)) AS FLOAT)"
    else:
        req = "CAST(ISNULL(L.OPT_REQ, 0) AS FLOAT)"
    return apply, reason, req, blocked


def listing_why_sql(g: Dict[str, Any], src: "mar.Sources", lcols: set, maj_cat: bool,
                    insert: bool = False) -> str:
    lv = mar.val_expr(f"L.{mar._q(g['attr'])}" if g["attr"] else None)
    apply, reason, req, blocked = _listing_bits(lcols)
    mcf = " AND L.MAJ_CAT = :mc" if maj_cat else ""
    ins = (f"INSERT INTO {WHY_TABLE} (BATCH_ID, GRID, {', '.join(WHY_COLS)})\n"
           f"SELECT :bid, :grid, " if insert else "SELECT ")
    return f"""WITH l AS (
    SELECT L.MAJ_CAT, {lv} AS GRID_VAL, L.WERKS, L.RDC, L.GEN_ART_NUMBER, L.CLR,
           {reason} AS REASON, {req} AS REQ, CAST(ISNULL(L.MSA_FNL_Q, 0) AS FLOAT) AS MSA
    FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
    WHERE {src.where('L', 'listing')} AND L.MAJ_CAT IS NOT NULL{mcf}
      AND {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0
),
o AS (
    SELECT MAJ_CAT, GRID_VAL, REASON, GEN_ART_NUMBER, CLR, MAX(MSA) AS MSA
    FROM l GROUP BY MAJ_CAT, GRID_VAL, REASON, GEN_ART_NUMBER, CLR
),
m AS (SELECT MAJ_CAT, GRID_VAL, REASON, SUM(MSA) AS MSA_QTY FROM o GROUP BY MAJ_CAT, GRID_VAL, REASON),
k AS (
    SELECT MAJ_CAT, GRID_VAL, REASON, COUNT(*) AS STORE_OPTS, COUNT(DISTINCT WERKS) AS STORES,
           COUNT(DISTINCT CONCAT(GEN_ART_NUMBER, N'|', CLR)) AS OPTS, SUM(REQ) AS REQ_QTY
    FROM l GROUP BY MAJ_CAT, GRID_VAL, REASON
)
{ins}k.MAJ_CAT, k.GRID_VAL, N'LISTING', k.REASON, k.STORE_OPTS, k.STORES, k.OPTS, k.REQ_QTY,
       m.MSA_QTY, CAST(NULL AS FLOAT)
FROM k JOIN m ON m.MAJ_CAT = k.MAJ_CAT AND m.GRID_VAL = k.GRID_VAL AND m.REASON = k.REASON"""


def alloc_why_sql(g: Dict[str, Any], src: "mar.Sources", maj_cat: bool, insert: bool = False,
                  acols: frozenset = frozenset()) -> str:
    av = mar.val_expr(f"A.{mar._q(g['attr'])}" if g["attr"] else None)
    mcf = " AND A.MAJ_CAT = :mc" if maj_cat else ""
    ins = (f"INSERT INTO {WHY_TABLE} (BATCH_ID, GRID, {', '.join(WHY_COLS)})\n"
           f"SELECT :bid, :grid, " if insert else "SELECT ")
    return f"""WITH a AS (
    SELECT A.MAJ_CAT, {av} AS GRID_VAL, A.WERKS, A.RDC, A.GEN_ART_NUMBER, A.CLR, A.VAR_ART,
           rs.code AS REASON,
           CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT) AS REQ,
           CAST(ISNULL(A.FNL_Q, 0) AS FLOAT) AS MSA
    FROM {mar._q(src.alloc)} A WITH (NOLOCK){skip_apply(acols)}
    WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT IS NOT NULL{mcf}
      AND ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
),
o AS (
    SELECT MAJ_CAT, GRID_VAL, REASON, VAR_ART, MAX(MSA) AS MSA
    FROM a GROUP BY MAJ_CAT, GRID_VAL, REASON, VAR_ART
),
m AS (SELECT MAJ_CAT, GRID_VAL, REASON, SUM(MSA) AS MSA_QTY FROM o GROUP BY MAJ_CAT, GRID_VAL, REASON),
k AS (
    SELECT MAJ_CAT, GRID_VAL, REASON, COUNT(DISTINCT CONCAT(WERKS, N'|', GEN_ART_NUMBER, N'|', CLR)) AS STORE_OPTS,
           COUNT(DISTINCT WERKS) AS STORES, COUNT(DISTINCT CONCAT(GEN_ART_NUMBER, N'|', CLR)) AS OPTS,
           SUM(REQ) AS REQ_QTY
    FROM a GROUP BY MAJ_CAT, GRID_VAL, REASON
)
{ins}k.MAJ_CAT, k.GRID_VAL, N'ALLOC', k.REASON, k.STORE_OPTS, k.STORES, k.OPTS, k.REQ_QTY,
       m.MSA_QTY, CAST(NULL AS FLOAT)
FROM k JOIN m ON m.MAJ_CAT = k.MAJ_CAT AND m.GRID_VAL = k.GRID_VAL AND m.REASON = k.REASON"""


def mj_attr_sql(src: "mar.Sources", lcols: set, maj_cat: bool, insert: bool = False,
                acols: frozenset = frozenset()) -> str:
    """MJ requirement left of each short store shared across the reasons that
    held back its options (listing + allocation), in proportion to the
    requirement each reason held back there."""
    apply, reason, req, blocked = _listing_bits(lcols)
    mcf_l = " AND L.MAJ_CAT = :mc" if maj_cat else ""
    mcf_a = " AND A.MAJ_CAT = :mc" if maj_cat else ""
    mcf_s = " AND MAJ_CAT = :mc" if maj_cat else ""
    alloc = (f"""SELECT A.MAJ_CAT, A.WERKS, N'MJ_ALLOC' AS STAGE, rs.code AS REASON,
               SUM(CAST(A.SZ_REQ AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) AS REQ
        FROM {mar._q(src.alloc)} A WITH (NOLOCK){skip_apply(acols)}
        WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT IS NOT NULL{mcf_a}
          AND ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
        GROUP BY A.MAJ_CAT, A.WERKS, rs.code""" if src.alloc else
             "SELECT CAST(NULL AS NVARCHAR(200)) AS MAJ_CAT, CAST(NULL AS NVARCHAR(50)) AS WERKS, "
             "N'MJ_ALLOC' AS STAGE, N'' AS REASON, 0.0 AS REQ WHERE 1 = 0")
    ins = (f"INSERT INTO {WHY_TABLE} (BATCH_ID, GRID, {', '.join(WHY_COLS)})\n"
           f"SELECT :bid, :grid, " if insert else "SELECT ")
    return f"""WITH lb AS (
    SELECT L.MAJ_CAT, L.WERKS, N'MJ_LISTING' AS STAGE, {reason} AS REASON, SUM({req}) AS REQ
    FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
    WHERE {src.where('L', 'listing')} AND L.MAJ_CAT IS NOT NULL{mcf_l}
      AND {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0
    GROUP BY L.MAJ_CAT, L.WERKS, {reason}
),
ab AS ({alloc}),
b AS (SELECT MAJ_CAT, WERKS, STAGE, REASON, REQ FROM lb UNION ALL SELECT MAJ_CAT, WERKS, STAGE, REASON, REQ FROM ab),
bt AS (SELECT MAJ_CAT, WERKS, SUM(REQ) AS TOT FROM b GROUP BY MAJ_CAT, WERKS),
s AS (
    SELECT MAJ_CAT, WERKS, REQ_REM FROM {mar.STORE_TABLE} WITH (NOLOCK)
    WHERE BATCH_ID = :bid AND GRID = N'{mar.MJ}' AND REQ_REM > 0{mcf_s}
),
x AS (
    SELECT s.MAJ_CAT, s.WERKS, b.STAGE, b.REASON, s.REQ_REM * b.REQ / bt.TOT AS ATTR
    FROM s
    JOIN bt ON bt.MAJ_CAT = s.MAJ_CAT AND bt.WERKS = s.WERKS AND bt.TOT > 0
    JOIN b  ON b.MAJ_CAT = s.MAJ_CAT AND b.WERKS = s.WERKS
    UNION ALL
    SELECT s.MAJ_CAT, s.WERKS, N'MJ_NONE', N'{NO_OPTION}', s.REQ_REM
    FROM s LEFT JOIN bt ON bt.MAJ_CAT = s.MAJ_CAT AND bt.WERKS = s.WERKS
    WHERE ISNULL(bt.TOT, 0) <= 0
)
{ins}MAJ_CAT, N'', STAGE, REASON, CAST(NULL AS INT), COUNT(DISTINCT WERKS), CAST(NULL AS INT),
       SUM(ATTR), CAST(NULL AS FLOAT), CAST(NULL AS FLOAT)
FROM x GROUP BY MAJ_CAT, STAGE, REASON"""


def rdc_why_sql(src: "mar.Sources", maj_cat: bool, insert: bool = False, src_rdc: bool = False) -> str:
    """MJ only. Store rows come from the build's STORE_TABLE. src_rdc: the
    alloc snapshot has SRC_RDC (the RDC the stock was drawn from)."""
    mcf_m = " AND M.MAJ_CAT = :mc" if maj_cat else ""
    mcf_a = " AND A.MAJ_CAT = :mc" if maj_cat else ""
    mcf_s = " AND MAJ_CAT = :mc" if maj_cat else ""
    rdc = "ISNULL(NULLIF(LTRIM(RTRIM(A.SRC_RDC)), N''), A.RDC)" if src_rdc else "A.RDC"
    pool = (f"""SELECT A.MAJ_CAT, {rdc} AS RDC, SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT)) AS USED
        FROM {mar._q(src.alloc)} A WITH (NOLOCK)
        WHERE {src.where('A', 'alloc')}{mcf_a} GROUP BY A.MAJ_CAT, {rdc}""" if src.alloc else
            "SELECT CAST(NULL AS NVARCHAR(200)) AS MAJ_CAT, CAST(NULL AS NVARCHAR(50)) AS RDC, "
            "0.0 AS USED WHERE 1 = 0")
    ins = (f"INSERT INTO {WHY_TABLE} (BATCH_ID, GRID, {', '.join(WHY_COLS)})\n"
           f"SELECT :bid, :grid, " if insert else "SELECT ")
    return f"""WITH m AS (
    SELECT M.MAJ_CAT, M.RDC, SUM(CAST(ISNULL(M.FNL_Q, 0) AS FLOAT)) AS MSA
    FROM {mar._q(src.msa)} M WITH (NOLOCK)
    WHERE {src.where('M', 'msa')} AND ISNULL(M.MAJ_CAT, N'') <> N''{mcf_m}
    GROUP BY M.MAJ_CAT, M.RDC
),
p AS ({pool}),
s AS (
    SELECT MAJ_CAT, RDC, COUNT(*) AS STORES, SUM(CASE WHEN REQ_REM > 0 THEN 1 ELSE 0 END) AS SHORT,
           SUM(REQ_REM) AS REQ_REM
    FROM {mar.STORE_TABLE} WITH (NOLOCK)
    WHERE BATCH_ID = :bid AND GRID = N'{mar.MJ}'{mcf_s}
    GROUP BY MAJ_CAT, RDC
),
x AS (
    SELECT COALESCE(m.MAJ_CAT, s.MAJ_CAT) AS MAJ_CAT, COALESCE(m.RDC, s.RDC) AS RDC,
           ISNULL(m.MSA, 0) AS MSA, s.STORES, s.SHORT, ISNULL(s.REQ_REM, 0) AS REQ_REM
    FROM m FULL OUTER JOIN s ON s.MAJ_CAT = m.MAJ_CAT AND s.RDC = m.RDC
)
{ins}x.MAJ_CAT, N'', N'RDC', ISNULL(x.RDC, N'(NO RDC)'), x.STORES, x.SHORT, CAST(NULL AS INT),
       x.REQ_REM, x.MSA - ISNULL(p.USED, 0), x.MSA
FROM x LEFT JOIN p ON p.MAJ_CAT = x.MAJ_CAT AND p.RDC = x.RDC"""


# ---------------------------------------------------------------------------
# Compute + read
# ---------------------------------------------------------------------------
_locks_guard = threading.Lock()
_locks: Dict[tuple, threading.Lock] = {}


def _lock_for(key: tuple) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _done(conn, batch_id: str, grid: str, scope: str) -> bool:
    """Made, and by the current WHY_VERSION."""
    return bool(conn.execute(text(f"""
        SELECT 1 FROM {WHY_DONE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g AND MAJ_CAT = :mc AND ISNULL(VERSION, 1) >= :v
    """), {"b": batch_id, "g": grid, "mc": scope, "v": WHY_VERSION}).first())


def compute(conn, batch_id: str, grid: str = mar.MJ, maj_cat: Optional[str] = None,
            src: Optional["mar.Sources"] = None) -> None:
    """Write the WHY rows of a batch (MJ, all MAJ_CATs) or of one MAJ_CAT × grid."""
    t0 = time.time()
    src = src or mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    g = next((x for x in mar.usable_grids(conn, src) if x["grid"] == grid), None)
    if not g:
        raise ValueError(f"grid {grid} is not available for this batch")
    scope = maj_cat or ALL_MAJCATS
    one = maj_cat is not None
    params = src.bind(grid=grid, **({"mc": maj_cat} if one else {}))
    mc_del = " AND MAJ_CAT = :mc" if one else ""
    conn.execute(text(f"DELETE FROM {WHY_TABLE} WHERE BATCH_ID = :bid AND GRID = :grid{mc_del}"), params)
    conn.execute(text(f"DELETE FROM {WHY_DONE_TABLE} WHERE BATCH_ID = :bid AND GRID = :grid{mc_del}"), params)
    conn.execute(text(listing_why_sql(g, src, mar._cols(conn, src.listing), one, insert=True)), params)
    acols = frozenset(mar._cols(conn, src.alloc)) if src.alloc else frozenset()
    if src.alloc:
        conn.execute(text(alloc_why_sql(g, src, one, insert=True, acols=acols)), params)
    if grid == mar.MJ:
        src_rdc = bool(src.alloc) and "SRC_RDC" in mar._cols(conn, src.alloc)
        conn.execute(text(rdc_why_sql(src, one, insert=True, src_rdc=src_rdc)), params)
        conn.execute(text(mj_attr_sql(src, mar._cols(conn, src.listing), one, insert=True, acols=acols)), params)
    conn.execute(text(f"INSERT INTO {WHY_DONE_TABLE} (BATCH_ID, GRID, MAJ_CAT, VERSION) "
                      f"VALUES (:bid, :grid, :scope, :ver)"), {**params, "scope": scope, "ver": WHY_VERSION})
    conn.commit()
    logger.info(f"[msa-alloc] why {batch_id} {grid} {scope}: {time.time() - t0:.1f}s")


def ensure(conn, batch_id: str, grid: str = mar.MJ, maj_cat: Optional[str] = None) -> None:
    """Compute once. MJ is batch-wide; another grid is per MAJ_CAT."""
    mar.ensure_tables(conn)
    scope = ALL_MAJCATS if grid == mar.MJ else maj_cat
    if not scope:
        raise ValueError("maj_cat is required for a grid other than MJ")
    if _done(conn, batch_id, grid, scope):
        return
    with _lock_for((batch_id, grid, scope)):
        if _done(conn, batch_id, grid, scope):   # another request finished it meanwhile
            return
        compute(conn, batch_id, grid, None if grid == mar.MJ else maj_cat)


def why_rows(conn, batch_id: str, grid: str = mar.MJ, maj_cat: Optional[str] = None) -> List[Dict[str, Any]]:
    ensure(conn, batch_id, grid, maj_cat)
    mcf = " AND MAJ_CAT = :mc" if maj_cat else ""
    rows = conn.execute(text(f"""
        SELECT {', '.join(WHY_COLS)} FROM {WHY_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g{mcf}
        ORDER BY MAJ_CAT, GRID_VAL, STAGE, REQ_QTY DESC
    """), {"b": batch_id, "g": grid, **({"mc": maj_cat} if maj_cat else {})}).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Detail: options and stores of one MAJ_CAT (× value)
# ---------------------------------------------------------------------------
_detail_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_DETAIL_CACHE_MAX = 40


def _add_reason(d: Dict[str, Any], stage: str, reason: str, req: float) -> None:
    key = f"{stage}|{reason}"
    r = d.setdefault(key, {"STAGE": stage, "REASON": reason, "N": 0, "REQ": 0.0})
    r["N"] += 1
    r["REQ"] += req


def _finish(reasons: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted(reasons.values(), key=lambda r: -r["REQ"])


def why_detail(conn, batch_id: str, maj_cat: str, grid: str = mar.MJ,
               grid_val: Optional[str] = None) -> Dict[str, Any]:
    key = (batch_id, grid, maj_cat, grid_val)
    if key in _detail_cache:
        _detail_cache.move_to_end(key)
        return _detail_cache[key]
    t0 = time.time()
    src = mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    g = next((x for x in mar.usable_grids(conn, src) if x["grid"] == grid), None)
    if not g:
        raise ValueError(f"grid {grid} is not available for this batch")
    with_val = grid != mar.MJ and grid_val is not None
    params = src.bind(mc=maj_cat, **({"gv": grid_val} if with_val else {}))

    opts: Dict[tuple, Dict[str, Any]] = {}
    stores: Dict[str, Dict[str, Any]] = {}
    pairs: Dict[tuple, float] = {}   # (store, option) → requirement held back

    def opt(ga, clr, desc=None):
        o = opts.setdefault((str(ga), clr), {
            "GEN_ART_NUMBER": ga, "CLR": clr, "GEN_ART_DESC": desc, "MSA": 0.0, "USED": 0.0,
            "SHIP": 0.0, "STORES_SHIPPED": set(), "STORES_BLOCKED": set(), "REQ_BLOCKED": 0.0,
            "_reasons": {}, "_msa_alloc": False})
        if desc and not o["GEN_ART_DESC"]:
            o["GEN_ART_DESC"] = desc
        return o

    def store(w):
        return stores.setdefault(w, {"WERKS": w, "OPTS_BLOCKED": set(), "REQ_BLOCKED": 0.0, "_reasons": {}})

    # Allocation: every row of the MAJ_CAT (× value) — MSA / used / shipped per
    # option, and the unmet size requirement with its reason.
    if src.alloc:
        av = mar.val_expr(f"A.{mar._q(g['attr'])}" if g["attr"] else None)
        vf = f" AND {av} = :gv" if with_val else ""
        base = f"FROM {mar._q(src.alloc)} A WITH (NOLOCK)"
        where = f"WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT = :mc{vf}"
        # MSA once per variant (the same pool figure on every row), then per option.
        for r in conn.execute(text(f"""
            SELECT v.GEN_ART_NUMBER, v.CLR, MAX(v.DESCR) AS GEN_ART_DESC, SUM(v.MSA) AS MSA,
                   SUM(v.USED) AS USED, SUM(v.SHIP) AS SHIP
            FROM (SELECT A.GEN_ART_NUMBER, A.CLR, A.VAR_ART, MAX(A.GEN_ART_DESC) AS DESCR,
                         MAX(CAST(ISNULL(A.FNL_Q, 0) AS FLOAT)) AS MSA,
                         SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT)) AS USED,
                         SUM(CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) AS SHIP
                  {base} {where}
                  GROUP BY A.GEN_ART_NUMBER, A.CLR, A.VAR_ART) v
            GROUP BY v.GEN_ART_NUMBER, v.CLR
        """), params).mappings():
            o = opt(r["GEN_ART_NUMBER"], r["CLR"], r["GEN_ART_DESC"])
            o["MSA"], o["USED"], o["SHIP"] = float(r["MSA"] or 0), float(r["USED"] or 0), float(r["SHIP"] or 0)
            o["_msa_alloc"] = True
        for r in conn.execute(text(f"""
            SELECT DISTINCT A.WERKS, A.GEN_ART_NUMBER, A.CLR
            {base} {where} AND ISNULL(A.SHIP_QTY, 0) > 0
        """), params).mappings():
            opt(r["GEN_ART_NUMBER"], r["CLR"])["STORES_SHIPPED"].add(r["WERKS"])
        # Unmet size requirement per store × option × reason.
        for r in conn.execute(text(f"""
            SELECT A.WERKS, A.GEN_ART_NUMBER, A.CLR, rs.code AS REASON,
                   SUM(CAST(A.SZ_REQ AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) AS UNMET
            {base}{skip_apply(mar._cols(conn, src.alloc))}
            {where} AND ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
            GROUP BY A.WERKS, A.GEN_ART_NUMBER, A.CLR, rs.code
        """), params).mappings():
            o = opt(r["GEN_ART_NUMBER"], r["CLR"])
            s = store(r["WERKS"])
            unmet = float(r["UNMET"] or 0)
            o["STORES_BLOCKED"].add(r["WERKS"])
            o["REQ_BLOCKED"] += unmet
            _add_reason(o["_reasons"], "ALLOC", r["REASON"], unmet)
            pk = (r["WERKS"], str(r["GEN_ART_NUMBER"]), r["CLR"])
            pairs[pk] = pairs.get(pk, 0.0) + unmet
            s["OPTS_BLOCKED"].add((str(r["GEN_ART_NUMBER"]), r["CLR"]))
            s["REQ_BLOCKED"] += unmet
            _add_reason(s["_reasons"], "ALLOC", r["REASON"], unmet)

    # Listing: store × option rows with MSA and requirement that never reached
    # the allocator (one scan of the run's listing — the slow part).
    lcols = mar._cols(conn, src.listing)
    apply, reason, req, blocked = _listing_bits(lcols)
    lv = mar.val_expr(f"L.{mar._q(g['attr'])}" if g["attr"] else None)
    vf = f" AND {lv} = :gv" if with_val else ""
    desc = "MAX(L.GEN_ART_DESC)" if "GEN_ART_DESC" in lcols else "CAST(NULL AS NVARCHAR(200))"
    for r in conn.execute(text(f"""
        SELECT L.WERKS, L.RDC, L.GEN_ART_NUMBER, L.CLR, {desc} AS GEN_ART_DESC,
               {reason} AS REASON, SUM({req}) AS REQ, MAX(CAST(ISNULL(L.MSA_FNL_Q, 0) AS FLOAT)) AS MSA
        FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
        WHERE {src.where('L', 'listing')} AND L.MAJ_CAT = :mc{vf}
          AND {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0
        GROUP BY L.WERKS, L.RDC, L.GEN_ART_NUMBER, L.CLR, {reason}
    """), params).mappings():
        o = opt(r["GEN_ART_NUMBER"], r["CLR"], r["GEN_ART_DESC"])
        s = store(r["WERKS"])
        q = float(r["REQ"] or 0)
        o["STORES_BLOCKED"].add(r["WERKS"])
        o["REQ_BLOCKED"] += q
        _add_reason(o["_reasons"], "LISTING", r["REASON"], q)
        pk = (r["WERKS"], str(r["GEN_ART_NUMBER"]), r["CLR"])
        pairs[pk] = pairs.get(pk, 0.0) + q
        if not o["_msa_alloc"]:   # option never reached the allocator: MSA from the listing, once
            o["_msa_listing"] = max(o.get("_msa_listing", 0.0), float(r["MSA"] or 0))
        s["OPTS_BLOCKED"].add((str(r["GEN_ART_NUMBER"]), r["CLR"]))
        s["REQ_BLOCKED"] += q
        _add_reason(s["_reasons"], "LISTING", r["REASON"], q)

    # Stores: the build's store rows (requirement left, shipped) + what blocked them.
    # MJ basis: each store's MJ requirement left (for a grid value, its MJ split)
    # is shared across its reasons (and options) by the requirement each held back.
    srows = mar.mj_split_stores(conn, batch_id, grid, mar.store_rows_for_majcat(conn, batch_id, grid, maj_cat),
                                maj_cat=maj_cat)
    if with_val:
        srows = [r for r in srows if r.get("GRID_VAL") == grid_val]
    srows = mar.enrich_stores(conn, srows)
    out_stores = []
    store_k: Dict[str, float] = {}   # store → MJ requirement left per unit held back
    for r in srows:
        s = stores.get(r["WERKS"], {"OPTS_BLOCKED": set(), "REQ_BLOCKED": 0.0, "_reasons": {}})
        reasons = _finish(s["_reasons"])
        mjr = max(float(r.get("MJ_REQ_REM") or 0), 0.0)
        if not (float(r.get("REQ_REM") or 0) > 0 or mjr > 0 or reasons):
            continue
        tot = sum(x["REQ"] for x in reasons)
        for x in reasons:
            x["MJ"] = mjr * x["REQ"] / tot if tot > 0 else 0.0
        if mjr > 0 and tot <= 0:
            reasons = [{"STAGE": "MJ_NONE", "REASON": NO_OPTION, "N": 0, "REQ": 0.0, "MJ": mjr}]
        elif tot > 0:
            store_k[r["WERKS"]] = mjr / tot
        out_stores.append({
            "WERKS": r["WERKS"], "ST_NAME": r.get("ST_NAME"), "RDC": r.get("RDC"),
            "REQ_OP": r.get("REQ_OP"), "SHIP_QTY": r.get("SHIP_QTY"), "REQ_REM": r.get("REQ_REM"),
            "MJ_REQ_REM": mjr,
            "OPTS_BLOCKED": len(s["OPTS_BLOCKED"]), "REQ_BLOCKED": s["REQ_BLOCKED"],
            "TOP_REASON": reasons[0]["REASON"] if reasons else None,
            "TOP_STAGE": reasons[0]["STAGE"] if reasons else None,
            "REASONS": reasons,
        })
    out_stores.sort(key=lambda s: (-float(s["MJ_REQ_REM"] or 0), -s["REQ_BLOCKED"]))
    opt_mj: Dict[tuple, float] = {}
    for (w, ga, clr), q in pairs.items():
        if w in store_k:
            opt_mj[(ga, clr)] = opt_mj.get((ga, clr), 0.0) + store_k[w] * q

    out_opts = []
    for o in opts.values():
        if not o["_msa_alloc"]:
            o["MSA"] = o.get("_msa_listing", 0.0)
        reasons = _finish(o["_reasons"])
        out_opts.append({
            "GEN_ART_NUMBER": o["GEN_ART_NUMBER"], "CLR": o["CLR"], "GEN_ART_DESC": o["GEN_ART_DESC"],
            "MSA": o["MSA"], "USED": o["USED"], "MSA_LEFT": max(o["MSA"] - o["USED"], 0.0), "SHIP": o["SHIP"],
            "STORES_SHIPPED": len(o["STORES_SHIPPED"]), "STORES_BLOCKED": len(o["STORES_BLOCKED"]),
            "REQ_BLOCKED": o["REQ_BLOCKED"], "IN_ALLOC": o["_msa_alloc"],
            "MJ_HELD": opt_mj.get((str(o["GEN_ART_NUMBER"]), o["CLR"]), 0.0),
            "TOP_REASON": reasons[0]["REASON"] if reasons else None,
            "TOP_STAGE": reasons[0]["STAGE"] if reasons else None,
            "REASONS": reasons,
        })
    out_opts.sort(key=lambda o: (-o["MSA_LEFT"], -o["REQ_BLOCKED"]))

    result = {"options": out_opts, "stores": out_stores, "seconds": round(time.time() - t0, 1)}
    _detail_cache[key] = result
    while len(_detail_cache) > _DETAIL_CACHE_MAX:
        _detail_cache.popitem(last=False)
    logger.info(f"[msa-alloc] why detail {batch_id} {grid} {maj_cat} {grid_val}: "
                f"{len(out_opts)} options, {len(out_stores)} stores in {result['seconds']}s")
    return result
