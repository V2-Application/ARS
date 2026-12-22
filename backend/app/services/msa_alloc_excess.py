"""MSA vs Alloc Review — excess stock at stores and the GRT (return to RDC) list.

User 2026-11-26: "add excess stock at store and count of store also over 100% as
well as one of display+x days. x days variable and default 45 days. this excess
for find store and make return report so that can instruct to store for make GRT
to RDC for reallocate that stock to desired stores where short that maj_cat.
suggested report should be make 2 seprate one based on maj_cat or one based on
grid capping that is applied in listing. means capped grid and primary grid."

Two reports, the same rule:
    MJ    one row per store × MAJ_CAT
    GRID  one row per store × MAJ_CAT × grid value, for the Primary grids and the
          grids with a cap on in Grid Builder (whether the run checked the grid for
          the MAJ_CAT or not — ACTIVE says which)

Per row (the run's listing and allocation snapshots, as the review reads them —
msa_alloc_review.store_rows_sql):
    CL_STK  = OP_STK + SHIP            the store's stock once this run lands
    LIMIT   = MBQ@100% × cap           MJ: 100 % of plan. Grids as the listing caps
                                       them (rule_engine_new._apply_sec_grid_cap_pre_gate):
                                       Primary — Grid Builder sec_cap_pct, else the
                                       run's growth; capped — sec_cap_pct, else
                                       MAX(130, growth)
    SAL_D   = MAX(MBQ@100% − DISP_Q, 0) ÷ ALC_D    the plan's sale a day (MBQ@100%
                                       = display + ALC_D days of sale)
    LIMIT_X = DISP_Q + SAL_D × X       display + X days of sale (X default 45)
    EXC     = FLOOR(MAX(CL_STK − LIMIT, 0))     over 100 % (over the grid's cap)
    EXC_X   = FLOOR(MAX(CL_STK − LIMIT_X, 0))   over display + X days
    RET     = MIN(EXC_X — or EXC, the basis —, OP_STK)   to pack and send back
                                       now (stock still on its way is not counted)
Only trading MAJ_CATs (SEG APP / GM, as MSA): NT (store-use items such as
pamphlets, tags, carry bags) and MKT have no plan, so all their stock would read as
excess. A row with stock but no plan (MBQ@100% 0: the MAJ_CAT / value is not
planned at the store) is all excess — counted, and shown apart as NO PLAN.
Grid report: a grid with no plan for the MAJ_CAT at all is skipped, and so is
the (BLANK) value (articles without the attribute: no plan to compare with).
The short side of the same MAJ_CAT (value): stores with requirement left after the
run (REQ_REM > 0) and CAN_GO = Σ over RDC of MIN(Σ RET, Σ REQ_REM) — what the
returns could cover at stores of the same RDC.

Rows are stored once per batch × grid in EXCESS_TABLE — every row that is over
its display (over display + X for some X) and every short row — so X and the
basis change without a new read of the listing (~5–15 s a grid on HOPC866).
A rebuild of the review (new FINISHED_AT) reads them again.

How far over (user 2026-11-26, the hover of the store counts), per row over:
    BAND_EXC  stock after the run / LIMIT: 100-130 %, 130-150 %, 150-200 %,
              over 200 %, or NOPLAN (no plan at the store)
    BAND_X    days of sale above display, (CL_STK - DISP_Q) / SAL_D: X-2X,
              2X-4X, over 4X days, NOSALE (plan not above display: no sale a
              day) or NOPLAN
Grid by grid (grid_split, the hover of the excess figures): one MAJ_CAT (at one
store) - MJ, then every Primary and capped grid with a plan for it, checked by
the run or not, each with its values. A grid holds every value to its own
limit, so a store can be over in one value and short in another: a grid's
excess is not the MAJ_CAT's.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.services import msa_alloc_review as mar

EXCESS_TABLE = "ARS_RPT_MSA_ALLOC_EXCESS"
EXCB_TABLE = "ARS_RPT_MSA_ALLOC_EXCB"           # which (batch, grid) rows exist, for which build
X_DAYS = 45                                     # display + X days of sale (user default)
SEC_CAP_DEFAULT_PCT = 130.0                     # rule_engine_new.SEC_CAP_DEFAULT_PCT
REPORTS = ("mj", "grid")
BASES = ("x", "cap")                            # return basis: over display + X days / over the cap
SEGS = ("APP", "GM")                            # trading segments, as MSA (NT store-use items, MKT left out)
EXC_BANDS = ("P130", "P150", "P200", "PMORE", "NOPLAN")   # stock after the run / limit (see the module note)
X_BANDS = ("X2", "X4", "XMORE", "NOSALE", "NOPLAN")       # days of sale above display, in X
BAND_KEYS = (tuple(f"EB_{b}_{m}" for b in EXC_BANDS for m in ("N", "Q"))
             + tuple(f"XB_{b}_{m}" for b in X_BANDS for m in ("N", "Q")))

_DDL = [
    f"""IF OBJECT_ID('dbo.{EXCESS_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{EXCESS_TABLE} (
    BATCH_ID   NVARCHAR(100) NOT NULL,
    GRID       NVARCHAR(100) NOT NULL,
    MAJ_CAT    NVARCHAR(200) NOT NULL,
    GRID_VAL   NVARCHAR(200) NOT NULL,
    WERKS      NVARCHAR(20)  NOT NULL,
    RDC        NVARCHAR(20)  NULL,
    ALC_D      FLOAT NULL,
    DISP_Q     FLOAT NULL,
    MBQ_ORIG   FLOAT NULL,
    OP_STK     FLOAT NULL,
    SHIP_QTY   FLOAT NULL,
    REQ_REM    FLOAT NULL,
    INDEX IX_{EXCESS_TABLE}_B (BATCH_ID, GRID, MAJ_CAT)
)""",
    f"""IF OBJECT_ID('dbo.{EXCB_TABLE}', 'U') IS NULL
CREATE TABLE dbo.{EXCB_TABLE} (
    BATCH_ID   NVARCHAR(100) NOT NULL,
    GRID       NVARCHAR(100) NOT NULL,
    BUILT_FOR  NVARCHAR(40)  NULL,
    ROWS_N     INT NULL,
    SECONDS    FLOAT NULL,
    BUILT_AT   DATETIME2 NOT NULL DEFAULT SYSDATETIME()
)""",
]
_ready = False
_locks: Dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def ensure(conn) -> None:
    global _ready
    if _ready:
        return
    mar.ensure_tables(conn)
    for ddl in _DDL:
        conn.execute(text(ddl))
    conn.commit()
    _ready = True


def _lock(batch_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(batch_id, threading.Lock())


def trading_majcats(conn, batch_id: str) -> set:
    """The batch's MAJ_CATs of the trading segments (SEGS): the ones excess is counted for."""
    segs = ", ".join(f"N'{x}'" for x in SEGS)
    return {r[0] for r in conn.execute(text(
        f"SELECT MAJ_CAT FROM {mar.NAT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND GRID = N'{mar.MJ}' "
        f"GROUP BY MAJ_CAT HAVING MAX(SEG) IN ({segs})"), {"b": batch_id}).fetchall()}


def _lit(s: str) -> str:
    return str(s).replace("'", "''")


def report_grids(conn, src: "mar.Sources", growth: float) -> List[Dict[str, Any]]:
    """MJ (100 %), the Primary grids and the capped grids of this run, each with
    the cap % the listing uses for it (see the module note)."""
    growth = float(growth or 100)
    out = []
    for g in mar.usable_grids(conn, src):
        pct = g.get("sec_cap_pct")
        if g["grid"] == mar.MJ:
            out.append({**g, "kind": "MJ", "cap_pct": 100.0})
        elif str(g.get("group") or "").lower() == "primary":
            out.append({**g, "kind": "PRIMARY", "cap_pct": float(pct) if pct is not None else growth})
        elif g.get("sec_cap"):
            out.append({**g, "kind": "CAP", "cap_pct": float(pct) if pct is not None else max(SEC_CAP_DEFAULT_PCT, growth)})
    return out


def rows_sql(g: Dict[str, Any], src: "mar.Sources") -> str:
    """INSERT the grid's store rows that could be excess (over display) or are short."""
    ad = (f"SELECT L.WERKS, L.MAJ_CAT, MAX(CAST(L.ALC_D AS FLOAT)) AS ALC_D "
          f"FROM {mar._q(src.listing)} L WITH (NOLOCK) WHERE {src.where('L', 'listing')} "
          f"GROUP BY L.WERKS, L.MAJ_CAT")
    return f"""WITH {mar.store_rows_sql(g, src)},
    ad AS ({ad})
INSERT INTO {EXCESS_TABLE} (BATCH_ID, GRID, MAJ_CAT, GRID_VAL, WERKS, RDC, ALC_D, DISP_Q, MBQ_ORIG, OP_STK, SHIP_QTY, REQ_REM)
SELECT :bid, :grid, j.MAJ_CAT, ISNULL(j.GRID_VAL, N''), j.WERKS, j.RDC, ad.ALC_D, j.DISP_Q, j.MBQ_ORIG, j.OP_STK, j.SHIP_QTY, j.REQ_REM
FROM j LEFT JOIN ad ON ad.WERKS = j.WERKS AND ad.MAJ_CAT = j.MAJ_CAT
WHERE j.OP_STK + j.SHIP_QTY > CASE WHEN j.DISP_Q < j.MBQ_ORIG THEN j.DISP_Q ELSE j.MBQ_ORIG END
   OR j.REQ_REM > 0"""


def prepare(conn, batch_id: str, report: str) -> Dict[str, Any]:
    """The report's grids, with their rows in EXCESS_TABLE (read on first use)."""
    if report not in REPORTS:
        raise ValueError(f"report must be one of {REPORTS}")
    ensure(conn)
    build = mar.build_status(conn, batch_id)
    if not build or build.get("STATUS") != "DONE":
        raise RuntimeError("the review of this batch is not built")
    src = mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    growth = float(build.get("GROWTH_PCT") or 100)
    grids = [g for g in report_grids(conn, src, growth) if (g["kind"] == "MJ") == (report == "mj")]
    built_for = str(build.get("FINISHED_AT") or "")

    def have() -> set:
        return {r[0] for r in conn.execute(text(
            f"SELECT GRID FROM {EXCB_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b AND BUILT_FOR = :f"),
            {"b": batch_id, "f": built_for}).fetchall()}

    if any(g["grid"] not in have() for g in grids):
        with _lock(batch_id):
            done = have()
            for g in grids:
                if g["grid"] in done:
                    continue
                t0 = time.time()
                conn.execute(text(f"DELETE FROM {EXCESS_TABLE} WHERE BATCH_ID = :b AND GRID = :g"),
                             {"b": batch_id, "g": g["grid"]})
                conn.execute(text(f"DELETE FROM {EXCB_TABLE} WHERE BATCH_ID = :b AND GRID = :g"),
                             {"b": batch_id, "g": g["grid"]})
                conn.execute(text(rows_sql(g, src)), src.bind(grid=g["grid"]))
                n = conn.execute(text(f"SELECT COUNT(*) FROM {EXCESS_TABLE} WITH (NOLOCK) "
                                      f"WHERE BATCH_ID = :b AND GRID = :g"),
                                 {"b": batch_id, "g": g["grid"]}).scalar()
                conn.execute(text(f"INSERT INTO {EXCB_TABLE} (BATCH_ID, GRID, BUILT_FOR, ROWS_N, SECONDS) "
                                  f"VALUES (:b, :g, :f, :n, :s)"),
                             {"b": batch_id, "g": g["grid"], "f": built_for, "n": int(n or 0),
                              "s": round(time.time() - t0, 1)})
                conn.commit()
                logger.info(f"[msa-alloc] excess rows {batch_id} {g['grid']}: {n} in {time.time() - t0:.1f}s")
    if report == "grid":                      # the GH flags (ACTIVE) are worked out once per batch
        try:
            mc = conn.execute(text(f"SELECT TOP 1 MAJ_CAT FROM {mar.NAT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :b"),
                              {"b": batch_id}).scalar()
            if mc:
                mar.gh_flags(conn, batch_id, mc)
        except Exception as ex:               # without them every grid reads as not active
            logger.warning(f"[msa-alloc] GH flags of {batch_id}: {ex}")
    return {"grids": grids, "growth": growth, "src": src}


def _ctes(grids: List[Dict[str, Any]], basis: str, where: str = "", active_only: bool = True) -> str:
    """b → e → r: limits, excess and the return qty of every stored row. A grid
    counts for a MAJ_CAT only when it has a plan for it (Σ national MBQ@100% > 0:
    FIT has none on most GM MAJ_CATs) and — active_only — when the run checked
    the grid for the MAJ_CAT (GH flag; MJ always)."""
    if basis not in BASES:
        raise ValueError(f"basis must be one of {BASES}")
    names = ", ".join(f"N'{_lit(g['grid'])}'" for g in grids) or "N''"
    cap = ("CASE x.GRID " + " ".join(f"WHEN N'{_lit(g['grid'])}' THEN {g['cap_pct'] / 100:.6f}" for g in grids)
           + " ELSE 1.0 END") if grids else "1.0"
    exc = "e.EXC_X" if basis == "x" else "e.EXC"
    segs = ", ".join(f"N'{_lit(s)}'" for s in SEGS)
    act_join = (f"LEFT JOIN {mar.GH_TABLE} gha WITH (NOLOCK) ON gha.BATCH_ID = :bid "
                f"AND gha.MAJ_CAT = x.MAJ_CAT AND gha.GRID = x.GRID") if active_only else ""
    act = f" AND (x.GRID = N'{mar.MJ}' OR gha.GH = 1)" if active_only else ""
    return f"""
    pm AS (
        SELECT MAJ_CAT, MAX(SEG) AS SEG, MAX(DIV) AS DIV, MAX(SUB_DIV) AS SUB_DIV
        FROM {mar.NAT_TABLE} WITH (NOLOCK) WHERE BATCH_ID = :bid AND GRID = N'{mar.MJ}' GROUP BY MAJ_CAT
    ),
    gp AS (
        SELECT GRID, MAJ_CAT FROM {mar.NAT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :bid AND GRID IN ({names}) GROUP BY GRID, MAJ_CAT HAVING SUM(ISNULL(MBQ_ORIG, 0)) > 0
    ),
    b AS (
        SELECT pm.SEG, pm.DIV, pm.SUB_DIV,
               x.GRID, x.MAJ_CAT, x.GRID_VAL, x.WERKS, x.RDC, ISNULL(x.ALC_D, 0) AS ALC_D,
               ISNULL(x.DISP_Q, 0) AS DISP_Q, ISNULL(x.MBQ_ORIG, 0) AS MBQ_ORIG,
               ISNULL(x.OP_STK, 0) AS OP_STK, ISNULL(x.SHIP_QTY, 0) AS SHIP_QTY, ISNULL(x.REQ_REM, 0) AS REQ_REM,
               ISNULL(x.OP_STK, 0) + ISNULL(x.SHIP_QTY, 0) AS CL_STK,
               ISNULL(x.MBQ_ORIG, 0) * ({cap}) AS LIM,
               CASE WHEN ISNULL(x.ALC_D, 0) > 0 AND ISNULL(x.MBQ_ORIG, 0) > ISNULL(x.DISP_Q, 0)
                    THEN (x.MBQ_ORIG - ISNULL(x.DISP_Q, 0)) / x.ALC_D ELSE 0 END AS SAL_D
        FROM {EXCESS_TABLE} x WITH (NOLOCK)
        JOIN pm ON pm.MAJ_CAT = x.MAJ_CAT
        JOIN gp ON gp.GRID = x.GRID AND gp.MAJ_CAT = x.MAJ_CAT
        {act_join}
        WHERE x.BATCH_ID = :bid AND x.GRID IN ({names}) AND pm.SEG IN ({segs})
              AND (x.GRID = N'{mar.MJ}' OR x.GRID_VAL <> N'{mar.BLANK}'){act}{where}
    ),
    e AS (
        SELECT b.*, b.DISP_Q + b.SAL_D * :xd AS LIM_X,
               FLOOR(CASE WHEN b.CL_STK > b.LIM THEN b.CL_STK - b.LIM ELSE 0 END) AS EXC,
               FLOOR(CASE WHEN b.CL_STK > b.DISP_Q + b.SAL_D * :xd
                          THEN b.CL_STK - (b.DISP_Q + b.SAL_D * :xd) ELSE 0 END) AS EXC_X
        FROM b
    ),
    r AS (
        SELECT e.*, CASE WHEN e.OP_STK <= 0 THEN 0 WHEN {exc} < FLOOR(e.OP_STK) THEN {exc}
                         ELSE FLOOR(e.OP_STK) END AS RET,
               CASE WHEN e.EXC <= 0 THEN NULL WHEN e.MBQ_ORIG <= 0 THEN N'NOPLAN'
                    WHEN e.CL_STK <= e.LIM * 1.3 THEN N'P130' WHEN e.CL_STK <= e.LIM * 1.5 THEN N'P150'
                    WHEN e.CL_STK <= e.LIM * 2 THEN N'P200' ELSE N'PMORE' END AS BAND_EXC,
               CASE WHEN e.EXC_X <= 0 THEN NULL WHEN e.MBQ_ORIG <= 0 THEN N'NOPLAN' WHEN e.SAL_D <= 0 THEN N'NOSALE'
                    WHEN e.CL_STK - e.DISP_Q <= e.SAL_D * 2 * :xd THEN N'X2'
                    WHEN e.CL_STK - e.DISP_Q <= e.SAL_D * 4 * :xd THEN N'X4' ELSE N'XMORE' END AS BAND_X
        FROM e
    )"""


SUM_KEYS = ("STORES_EXC", "EXC", "STORES_EXC_X", "EXC_X", "STORES_RET", "RET", "STORES_NOPLAN", "NOPLAN_RET",
            "STORES_SHORT", "SHORT", "CAN_GO")


def _band_sums(t: str) -> str:
    out = []
    for b in EXC_BANDS:
        out += [f"SUM(CASE WHEN {t}.BAND_EXC = N'{b}' THEN 1 ELSE 0 END) AS EB_{b}_N",
                f"SUM(CASE WHEN {t}.BAND_EXC = N'{b}' THEN {t}.EXC ELSE 0 END) AS EB_{b}_Q"]
    for b in X_BANDS:
        out += [f"SUM(CASE WHEN {t}.BAND_X = N'{b}' THEN 1 ELSE 0 END) AS XB_{b}_N",
                f"SUM(CASE WHEN {t}.BAND_X = N'{b}' THEN {t}.EXC_X ELSE 0 END) AS XB_{b}_Q"]
    return ",\n                   ".join(out)


def _items_sql(grids: List[Dict[str, Any]], basis: str, where: str = "", active_only: bool = True) -> str:
    """One row per MAJ_CAT × grid × value (MJ: one per MAJ_CAT) with a figure: the
    SUM_KEYS (CAN_GO per RDC) and the band counts / qty (BAND_KEYS)."""
    bk = ", ".join(f"SUM(k.{c}) AS {c}" for c in BAND_KEYS)
    return f"""
        WITH {_ctes(grids, basis, where, active_only)},
        k AS (
            SELECT r.MAJ_CAT, r.GRID, r.GRID_VAL, r.RDC,
                   SUM(CASE WHEN r.EXC > 0 THEN 1 ELSE 0 END) AS STORES_EXC, SUM(r.EXC) AS EXC,
                   SUM(CASE WHEN r.EXC_X > 0 THEN 1 ELSE 0 END) AS STORES_EXC_X, SUM(r.EXC_X) AS EXC_X,
                   SUM(CASE WHEN r.RET > 0 THEN 1 ELSE 0 END) AS STORES_RET, SUM(r.RET) AS RET,
                   SUM(CASE WHEN r.RET > 0 AND r.MBQ_ORIG <= 0 THEN 1 ELSE 0 END) AS STORES_NOPLAN,
                   SUM(CASE WHEN r.MBQ_ORIG <= 0 THEN r.RET ELSE 0 END) AS NOPLAN_RET,
                   SUM(CASE WHEN r.REQ_REM > 0 THEN 1 ELSE 0 END) AS STORES_SHORT,
                   SUM(CASE WHEN r.REQ_REM > 0 THEN r.REQ_REM ELSE 0 END) AS SHORT,
                   {_band_sums('r')}
            FROM r GROUP BY r.MAJ_CAT, r.GRID, r.GRID_VAL, r.RDC
        ),
        s AS (
            SELECT k.MAJ_CAT, k.GRID, k.GRID_VAL,
                   SUM(k.STORES_EXC) AS STORES_EXC, SUM(k.EXC) AS EXC,
                   SUM(k.STORES_EXC_X) AS STORES_EXC_X, SUM(k.EXC_X) AS EXC_X,
                   SUM(k.STORES_RET) AS STORES_RET, SUM(k.RET) AS RET,
                   SUM(k.STORES_NOPLAN) AS STORES_NOPLAN, SUM(k.NOPLAN_RET) AS NOPLAN_RET,
                   SUM(k.STORES_SHORT) AS STORES_SHORT, SUM(k.SHORT) AS SHORT,
                   SUM(CASE WHEN k.RET < k.SHORT THEN k.RET ELSE k.SHORT END) AS CAN_GO,
                   {bk}
            FROM k GROUP BY k.MAJ_CAT, k.GRID, k.GRID_VAL
        )
        SELECT s.*, p.SEG, p.DIV, p.SUB_DIV, gh.GH AS ACTIVE
        FROM s
        LEFT JOIN pm p ON p.MAJ_CAT = s.MAJ_CAT
        LEFT JOIN {mar.GH_TABLE} gh WITH (NOLOCK)
               ON gh.BATCH_ID = :bid AND gh.MAJ_CAT = s.MAJ_CAT AND gh.GRID = s.GRID
        WHERE s.EXC > 0 OR s.EXC_X > 0 OR s.SHORT > 0"""


def _item(r, meta: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    d = dict(r)
    g = meta.get(d["GRID"], {})
    d["KIND"] = g.get("kind")
    d["CAP_PCT"] = g.get("cap_pct")
    d["ACTIVE"] = True if d["GRID"] == mar.MJ else (None if d["ACTIVE"] is None else bool(d["ACTIVE"]))
    for k in SUM_KEYS + BAND_KEYS:
        d[k] = float(d[k] or 0)
    return d


def summary(conn, batch_id: str, report: str = "mj", x_days: float = X_DAYS, basis: str = "x",
            active_only: bool = True) -> Dict[str, Any]:
    """One row per MAJ_CAT (mj) or MAJ_CAT × grid × value (grid): stores over the
    cap and over display + X days, their excess, the return qty, the short stores
    and their need, what the returns could cover in the same RDC, and how far
    over the stores are (BAND_KEYS)."""
    p = prepare(conn, batch_id, report)
    grids = p["grids"]
    meta = {g["grid"]: g for g in grids}
    rows = conn.execute(text(_items_sql(grids, basis, active_only=active_only)),
                        {"bid": batch_id, "xd": float(x_days)}).mappings().all()
    items = [_item(r, meta) for r in rows]
    items.sort(key=lambda d: (-d["RET"], -d["EXC_X"], str(d["MAJ_CAT"]), str(d["GRID"]), str(d["GRID_VAL"])))
    totals = {k: sum(i[k] for i in items) for k in SUM_KEYS}
    return {"items": items, "totals": totals, "x_days": float(x_days), "basis": basis, "report": report,
            "active_only": active_only, "segs": list(SEGS),
            "grids": [{k: g.get(k) for k in ("grid", "attr", "kind", "cap_pct", "group")} for g in grids]}


GRID_KEYS = ("STORES_EXC", "EXC", "STORES_EXC_X", "EXC_X", "STORES_RET", "RET", "STORES_SHORT", "SHORT",
             "VALUES_EXC", "VALUES_EXC_X", "VALUES_RET")
STORE_VAL_KEYS = ("DISP_Q", "MBQ_ORIG", "LIM", "SAL_D", "LIM_X", "OP_STK", "SHIP_QTY", "CL_STK",
                  "EXC", "EXC_X", "RET", "REQ_REM")


def grid_split(conn, batch_id: str, maj_cat: str, x_days: float = X_DAYS, basis: str = "x",
               werks: Optional[str] = None) -> Dict[str, Any]:
    """One MAJ_CAT (at one store: werks) grid by grid: MJ (100 %), then every
    Primary and capped grid — checked by the run for the MAJ_CAT or not (ACTIVE)
    — with its stores over the limit / over display + X (distinct stores), the
    excess, the GRT qty, the need left, and its values (rows). A grid with no
    plan for the MAJ_CAT comes back with PLANNED False and no figures."""
    grids = prepare(conn, batch_id, "mj")["grids"] + prepare(conn, batch_id, "grid")["grids"]
    meta = {g["grid"]: g for g in grids}
    where, bind = " AND x.MAJ_CAT = :mc", {"bid": batch_id, "xd": float(x_days), "mc": maj_cat}
    if werks is not None:
        where += " AND x.WERKS = :w"
        bind["w"] = werks
    names = ", ".join(f"N'{_lit(g['grid'])}'" for g in grids)
    planned: Dict[str, Dict[str, float]] = {}            # grid → value → national plan (MBQ@100%, all stores)
    for r in conn.execute(text(f"""
        SELECT GRID, GRID_VAL, SUM(MBQ_ORIG) FROM {mar.NAT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :bid AND MAJ_CAT = :mc AND GRID IN ({names}) AND ISNULL(MBQ_ORIG, 0) > 0
              AND (GRID = N'{mar.MJ}' OR GRID_VAL <> N'{mar.BLANK}')
        GROUP BY GRID, GRID_VAL"""), {"bid": batch_id, "mc": maj_cat}).fetchall():
        planned.setdefault(r[0], {})[r[1]] = float(r[2] or 0)
    tot = {r["GRID"]: r for r in conn.execute(text(f"""
        WITH {_ctes(grids, basis, where, False)}
        SELECT r.GRID,
               COUNT(DISTINCT CASE WHEN r.EXC > 0 THEN r.WERKS END) AS STORES_EXC, SUM(r.EXC) AS EXC,
               COUNT(DISTINCT CASE WHEN r.EXC_X > 0 THEN r.WERKS END) AS STORES_EXC_X, SUM(r.EXC_X) AS EXC_X,
               COUNT(DISTINCT CASE WHEN r.RET > 0 THEN r.WERKS END) AS STORES_RET, SUM(r.RET) AS RET,
               COUNT(DISTINCT CASE WHEN r.REQ_REM > 0 THEN r.WERKS END) AS STORES_SHORT,
               SUM(CASE WHEN r.REQ_REM > 0 THEN r.REQ_REM ELSE 0 END) AS SHORT,
               COUNT(DISTINCT CASE WHEN r.EXC > 0 THEN r.GRID_VAL END) AS VALUES_EXC,
               COUNT(DISTINCT CASE WHEN r.EXC_X > 0 THEN r.GRID_VAL END) AS VALUES_EXC_X,
               COUNT(DISTINCT CASE WHEN r.RET > 0 THEN r.GRID_VAL END) AS VALUES_RET
        FROM r GROUP BY r.GRID"""), bind).mappings().all()}
    if werks is None:
        vals = [_item(r, meta) for r in conn.execute(text(_items_sql(grids, basis, where, False)), bind).mappings().all()]
    else:
        vals = [{"GRID": r["GRID"], "GRID_VAL": r["GRID_VAL"],
                 **{k: float(r[k] or 0) for k in STORE_VAL_KEYS},
                 "BAND_EXC": r["BAND_EXC"], "BAND_X": r["BAND_X"]}
                for r in conn.execute(text(f"""
                    WITH {_ctes(grids, basis, where, False)}
                    SELECT r.* FROM r"""), bind).mappings().all()]
    gh = mar.gh_flags(conn, batch_id, maj_cat)
    out = []
    for g in grids:
        name = g["grid"]
        t = tot.get(name) or {}
        pv = planned.get(name, {})
        mbq = sum(pv.values())
        rows = sorted((v for v in vals if v["GRID"] == name),
                      key=lambda v: (-float(v.get("EXC") or 0), -float(v.get("EXC_X") or 0), str(v["GRID_VAL"])))
        for v in rows:                                        # the value's plan at all stores (0: planned nowhere)
            v["NAT_PLAN"] = mbq if name == mar.MJ else pv.get(v["GRID_VAL"], 0.0)
        n_vals = 1 if name == mar.MJ else len(set(pv) | {v["GRID_VAL"] for v in rows})
        out.append({"GRID": name, "ATTR": g.get("attr"), "KIND": g["kind"], "CAP_PCT": g["cap_pct"],
                    "ACTIVE": True if name == mar.MJ else gh.get(name), "PLANNED": bool(pv),
                    "VALUES_PLANNED": len(pv), "VALUES_N": n_vals, "PLAN_QTY": mbq,
                    **{k: float(t.get(k) or 0) for k in GRID_KEYS}, "rows": rows})
    return {"maj_cat": maj_cat, "werks": werks, "x_days": float(x_days), "basis": basis, "grids": out}


def store_rows(conn, batch_id: str, report: str, x_days: float = X_DAYS, basis: str = "x",
               maj_cat: Optional[str] = None, grid: Optional[str] = None, grid_val: Optional[str] = None,
               werks: Optional[str] = None, only: Optional[str] = None,
               active_only: bool = True) -> List[Dict[str, Any]]:
    """Store rows of the report with their limits, excess, return and need left.
    only: 'ret' (something to send back), 'exc' / 'exc_x' (over the cap / over
    display + X), 'short' (requirement left), else every stored row with a figure."""
    p = prepare(conn, batch_id, report)
    grids = [g for g in p["grids"] if not grid or g["grid"] == grid]
    meta = {g["grid"]: g for g in grids}
    where, bind = "", {"bid": batch_id, "xd": float(x_days)}
    if maj_cat is not None:
        where += " AND x.MAJ_CAT = :mc"
        bind["mc"] = maj_cat
    if grid_val is not None:
        where += " AND x.GRID_VAL = :gv"
        bind["gv"] = grid_val
    if werks is not None:
        where += " AND x.WERKS = :w"
        bind["w"] = werks
    cond = {"ret": "r.RET > 0", "exc": "r.EXC > 0", "exc_x": "r.EXC_X > 0", "short": "r.REQ_REM > 0"}.get(
        only or "", "r.EXC > 0 OR r.EXC_X > 0 OR r.REQ_REM > 0")
    rows = conn.execute(text(f"""
        WITH {_ctes(grids, basis, where, active_only)}
        SELECT r.* FROM r WHERE {cond}
        ORDER BY r.RET DESC, r.EXC_X DESC, r.REQ_REM DESC, r.WERKS"""), bind).mappings().all()
    out = []
    for r in rows:
        d = {k: (float(v) if isinstance(v, (int, float)) and k not in ("WERKS", "RDC", "MAJ_CAT", "GRID", "GRID_VAL") else v)
             for k, v in dict(r).items()}
        g = meta.get(d["GRID"], {})
        d["KIND"], d["CAP_PCT"] = g.get("kind"), g.get("cap_pct")
        out.append(d)
    return mar.enrich_stores(conn, out, batch_id)
