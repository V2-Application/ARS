"""
Reports › Grid Stock Validation — RDC stock per grid value against the CONT% plan
and the stores' need, national or one RDC, down to the store and the article.

For one Active grid with a value column (default MJ_RNG_SEG: E / V / P / SP) and
every MAJ_CAT × value, read-only:

    RDC STOCK   Σ FNL_Q (> 0) of ARS_MSA_TOTAL, the article's value from
                vw_master_product (the source Grid Builder uses); MERGE_<X> = <X>
                through ARS_MERGE_RULES. Per RDC and in total.
    PLAN        Master_CONT_<column>, the table Grid Builder joins: the store's own
                row for the value, else the CO row (ST_CD = 'CO' = national), else
                none (CONT blank → MBQ 0). The grid row's CONT is that plan as Grid
                Builder used it. No plan table at all → Grid Builder splits 1 / N.
    NEED        Σ over stores of MAX(MBQ − STK_TTL, 0) in the grid's own table:
                MBQ at 100% (before the run's growth %), STK_TTL with PEND_ALC — the
                need left after the last approved allocation, the same basis as
                Grid Hierarchy's REQ_REM.
    CAN GO      MIN(RDC stock, need);  NOT NEEDED = MAX(RDC stock − need, 0)

Status of a MAJ_CAT × value:
    NO_PLAN         RDC stock, but no store has CONT% > 0 for the value
    MBQ_ZERO        CONT% planned, MBQ 0 in every store (display not kept)
    AT_MBQ          planned with MBQ, every store already holds it (need 0)
    MORE_THAN_NEED  RDC stock above the need
    OK              RDC stock within the need
    NO_STOCK        need but no RDC stock
    PLAN_NO_STOCK   CONT% planned, no RDC stock (not in MSA yet) and no need — also
                    a value planned in the plan table that has no grid row at all

National (default) = every RDC's stock against every store. One RDC = that RDC's
stock against the stores mapped to it (Master_ALC_INPUT_ST_MASTER.RDC).

GRID ON = the MAJ_CAT's flag for the grid's column in ARS_GRID_HIERARCHY (no row =
on, as Listing applies every grid then). With the grid off the plan does not limit
allocation — stock goes by the MAJ_CAT's need — so the action says so. Flags are
read fresh on every call (they are edited on Reports › Grid Hierarchy).

Size (MJ_SZ, plan Master_CONT_SZ): the size grid is pivot-only (store stock and
sale per size, no CONT / MBQ), so its rows are built here the way allocation reads
the curve (rule_engine_new._stage_b_fill_cont): the store's own curve; CO only when
the store has no own curve for the MAJ_CAT (an own curve without the size = no
plan). Rows = sizes planned for a store of the MJ grid, or with its stock / sale.
    SIZE MBQ    MJ MBQ × size CONT for a size with RDC stock (allocation sizes only
                the options in MSA), scaled down when the curve over those sizes adds
                up to more than 100% — a curve can hold two size sets (A = 100%
                beside 28…42 = 100%); rounded, at least 1 when planned (allocation's
                per-option rule). A planned size with no RDC stock has MBQ 0, so it
                shows as PLAN_NO_STOCK.
    GRID ON     SZ_APPLICABLE <> 'N' (allocation's switch): with N, sizes without
                CONT% get an even share of each option, so the curve limits nothing.

Sale = the grid's [L-7 DAYS SALE-Q] divided back by LW_ACT_SL_GR_DGR, which Grid
Builder multiplies into it (0 / blank LW = 1) — the real last-7-days sale.

A grid's figures come from one pass over its table and the MSA and are kept 5
minutes (a new build of the grid or the MJ grid reads again); the store and article
drills read one MAJ_CAT.

While Grid Builder rebuilds a grid it empties the table and drops MBQ / CONT until
the end, so the report does not read it: the grid keeps its tab, marked building,
and the page says so instead of failing. Building = last_run_status Running, or
Interrupted within BUILD_WINDOW_MIN — any backend starting on the same DB writes
Interrupted over every Running grid while the build goes on (CLR 30 Oct 10:49,
finished 10:53). The MJ grid building stops every grid (MAJ_CAT need comes from it).
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services import grid_hierarchy_need as need
from app.services import grid_hierarchy_report as ghr
from app.services import msa_alloc_review as mar
from app.services import msa_alloc_why as maw
from app.services.derived_masters import MERGE_COL_PREFIX

MSA_TABLE = "ARS_MSA_TOTAL"
MSA_SEQ_TABLE = "MSA_Calculation_Sequence"
MASTER_VIEW = "vw_master_product"
STORE_MASTER = "Master_ALC_INPUT_ST_MASTER"
MJ_TABLE = "ARS_GRID_MJ"
PLAN_PREFIX = "Master_CONT_"
SALE_COL = "L-7 DAYS SALE-Q"
LW_COL = "LW_ACT_SL_GR_DGR"
CO = "CO"
NO_RDC = "(NO RDC)"
DEFAULT_GRID = "MJ_RNG_SEG"
SIZE_COL = "SZ"
SIZE_FLAG = "SZ_APPLICABLE"
ROLE_TEXT = {**need.ROLE_TEXT, "Size": "Size curve: allocation splits each option's MBQ by size CONT"}
_PLAN_KEYS = {"ST_CD", "ST_NM", "MAJ_CAT", "SUB_DIV", "CONT", "UPLOAD_DATETIME", "DERIVED_AT"}
_TTL = 300
BUILD_WINDOW_MIN = 30   # one grid builds in 1–7 min; Running / Interrupted older than this is no live build
_cache: Dict[str, Tuple[float, tuple, Dict[str, Any]]] = {}   # GRID → (read at, _stamp, figures)
_lock = threading.Lock()

STATUS = {
    "NO_PLAN": "No CONT% plan",
    "MBQ_ZERO": "Plan, MBQ 0",
    "AT_MBQ": "Stores at MBQ",
    "MORE_THAN_NEED": "More than need",
    "OK": "OK",
    "NO_STOCK": "Need, no RDC stock",
    "PLAN_NO_STOCK": "Planned, no RDC stock",
}
STORE_STATUS = {
    "NO_PLAN_SELLING": "No plan, selling",
    "NO_PLAN": "No plan",
    "MBQ_ZERO": "Plan, MBQ 0",
    "NEEDS": "Needs",
    "AT_MBQ": "At MBQ",
}
PLAN_SRC = {"S": "STORE", "C": "CO", "N": "NONE", "A": "AUTO 1/N"}
_AGG = ("STORES", "OWN", "CO", "PLANNED", "CONT_SUM", "MBQ_ST", "MBQ", "STK", "NEED", "SHORT",
        "SALE", "SALE_ST", "UNPL_ST", "UNPL_SALE")


# ── pure rules (unit-tested) ───────────────────────────────────────────────
def status(msa: float, planned: int, mbq_stores: int, need_q: float) -> Optional[str]:
    """Status of a MAJ_CAT × value; None = no RDC stock, no need and no plan (not shown)."""
    if msa <= 0:
        if need_q > 0:
            return "NO_STOCK"
        return "PLAN_NO_STOCK" if planned > 0 else None
    if planned <= 0:
        return "NO_PLAN"
    if mbq_stores <= 0:
        return "MBQ_ZERO"
    if need_q <= 0:
        return "AT_MBQ"
    return "MORE_THAN_NEED" if msa > need_q else "OK"


def store_status(cont: Optional[float], mbq: float, stk: float, sale: float) -> str:
    if not cont or cont <= 0:
        return "NO_PLAN_SELLING" if sale > 0 else "NO_PLAN"
    if mbq <= 0:
        return "MBQ_ZERO"
    return "NEEDS" if mbq - stk > 0 else "AT_MBQ"


def _n(v: float) -> str:
    return f"{round(v):,}"


def action(st: str, r: Dict[str, Any], plan_table: Optional[str], column: str = "the grid", size: bool = False) -> str:
    """What to do about a MAJ_CAT × value, in plain words."""
    off = ""
    if r.get("GRID_ON") is False and size:
        off = (f"Sizes are not applied for {r['MAJ_CAT']} ({SIZE_FLAG} {r.get('GRID_FLAG')}): allocation gives sizes "
               f"without CONT% an even share of each option, so this curve does not limit what is sent. To ship by the "
               f"curve, set {SIZE_FLAG} Y and: ")
    elif r.get("GRID_ON") is False:
        off = (f"{column} is off for {r['MAJ_CAT']} in Grid Hierarchy (flag {r.get('GRID_FLAG')}): this plan does not "
               f"limit allocation, stock goes by the MAJ_CAT's need ({_n(r.get('MJ_NEED') or 0)}). To ship by the plan, "
               f"switch it on and: ")
    return off + _action(st, r, plan_table, size)


def _action(st: str, r: Dict[str, Any], plan_table: Optional[str], size: bool = False) -> str:
    v, plan = r["VALUE"], plan_table or "the CONT master"
    sellers, sold = r.get("UNPLANNED_SALE_STORES") or 0, r.get("UNPLANNED_SALE_7D") or 0
    seller_txt = f" {_n(sellers)} store(s) without a plan sold {_n(sold)} pcs of {v} in the last 7 days." if sellers else ""
    mj = "" if (r.get("MJ_NEED") or 0) > 0 else " The MAJ_CAT itself needs nothing now, so a plan alone will not send it."
    if st == "PLAN_NO_STOCK":
        co = f", CO {r['CO_CONT']}%" if r.get("CO_CONT") else ""
        return (f"CONT% is planned for {v} ({_n(r.get('PLANNED') or 0)} store(s){co}) but the RDC has no stock of it "
                f"(not in MSA yet): arrange stock, or take {v} out of {plan} if it should not come.")
    if st == "NO_PLAN":
        if sellers and size:
            return f"Add {v} to the size curve in {plan} (the store's own curve, or CO for stores without one).{seller_txt}{mj}"
        if sellers:
            return f"Plan CONT% for {v} in {plan} (store rows, or CO for all).{seller_txt}{mj}"
        return f"No store plans or sells {v}: plan CONT% for the stores that should take it, or keep / move the stock at the RDC.{mj}"
    if st == "MBQ_ZERO":
        return (f"CONT% is planned in {_n(r['PLANNED'])} store(s) but MBQ is 0 everywhere — keep display (DISP_Q) for "
                f"{r['MAJ_CAT']} in Master_ALC_INPUT_ST_MAJ_CAT for the stores that should take it.{mj}")
    if st == "AT_MBQ":
        return f"Stores already hold their MBQ in {v}: raise CONT% / display where it sells, or hold the stock at the RDC.{seller_txt}{mj}"
    if st == "MORE_THAN_NEED":
        return (f"Stores need {_n(r['NEED'])}; {_n(r['NOT_NEEDED'])} is more than the need — raise CONT% for {v} where it "
                f"sells, or hold / move the rest.{seller_txt}")
    if st == "NO_STOCK":
        return f"Stores need {_n(r['NEED'])} in {v} but the RDC has no stock of it."
    return "RDC stock is within the need."


# ── reads ──────────────────────────────────────────────────────────────────
class GridBuilding(ValueError):
    """The grid (or the MJ grid) is being rebuilt by Grid Builder; info goes to the page."""

    def __init__(self, info: Dict[str, Any]):
        self.info = info
        super().__init__(info["MESSAGE"])


def build_state(conn) -> Dict[str, Dict[str, Any]]:
    """{GRID upper: {GRID, TABLE, STATUS, SINCE, BUILDING}} from Grid Builder's own table
    (age measured on the DB clock, which runs ahead of the app servers)."""
    if not ghr._exists(conn, ghr.GRID_TABLE):
        return {}
    rows = conn.execute(text(f"""
        SELECT grid_name, output_table, last_run_status, updated_at, last_run_at,
               CASE WHEN last_run_status = 'Running'
                      OR (last_run_status = 'Interrupted'
                          AND updated_at >= DATEADD(MINUTE, -{BUILD_WINDOW_MIN}, GETDATE())) THEN 1 ELSE 0 END
        FROM [{ghr.GRID_TABLE}]""")).fetchall()
    return {str(n).upper(): {"GRID": n, "TABLE": t, "STATUS": st, "SINCE": ghr._fmt_at(at)[:16] if at else None,
                             "BUILT_AT": ghr._fmt_at(run)[:16] if run else None, "BUILDING": bool(b)}
            for n, t, st, at, run, b in rows}


def _mj_state(state: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return next((b for b in state.values() if str(b["TABLE"] or "").upper() == MJ_TABLE.upper()), None)


def grids(conn, state: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Grids the report can read: Active, not article-level, with a value column and
    an output table holding MBQ / STK_TTL (grid_hierarchy_need's rule), then the size
    grid when its table, the MJ grid and Master_CONT_SZ are there. A grid Grid Builder
    is rebuilding stays in the list (its table may have no MBQ just then) with
    BUILDING; in Grid Builder's order."""
    state = build_state(conn) if state is None else state
    out = list(need._grid_specs(conn))
    if not any(str(s["COLUMN"]).upper() == SIZE_COL for s in out):
        sz = _size_spec(conn)
        if sz:
            out.append(sz)
    have = {s["GRID"].upper() for s in out}
    order = {}
    for i, g in enumerate(ghr._grids(conn)):
        order[g["GRID"].upper()] = i
        b = state.get(g["GRID"].upper())
        size = str(g["COLUMN"] or "").upper() == SIZE_COL
        if (g["GRID"].upper() in have or not b or not b["BUILDING"] or not g["ACTIVE"] or not g["COLUMN"]
                or not g["OUTPUT_TABLE"] or g.get("ARTICLE_LEVEL") or (g["PIVOT_ONLY"] and not size)):
            continue
        out.append({"GRID": g["GRID"], "COLUMN": SIZE_COL if size else g["COLUMN"], "TABLE": g["OUTPUT_TABLE"],
                    "GROUP": str(g["GROUP"] or "None").strip().capitalize(), "ROLE": "Size" if size else None,
                    "CAP_PCT": g["SEC_CAP_PCT"], "BUILT_AT": g["LAST_RUN_AT"]})
    for s in out:
        s["BUILDING"] = bool(state.get(s["GRID"].upper(), {}).get("BUILDING"))
    return sorted(out, key=lambda s: order.get(s["GRID"].upper(), len(order)))


def _building(spec: Dict[str, Any], state: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What stops the report reading the grid now: its own build or the MJ grid's."""
    mj = _mj_state(state)
    b = mj if mj and mj["BUILDING"] else state.get(spec["GRID"].upper()) if spec.get("BUILDING") else None
    if not b:
        return None
    what = (f"the MJ grid ({b['TABLE']}) — every grid's MAJ_CAT need comes from it" if b is mj
            else f"{spec['GRID']} ({spec['TABLE']})")
    note = (" Grid Builder shows it Interrupted (a server started during the run); if it is not done in "
            f"{BUILD_WINDOW_MIN} min, run the grid again in Grid Builder." if b["STATUS"] == "Interrupted" else "")
    return {"GRID": spec["GRID"], "BUILDING_GRID": b["GRID"], "TABLE": b["TABLE"], "STATUS": b["STATUS"],
            "SINCE": b["SINCE"], "WINDOW_MIN": BUILD_WINDOW_MIN,
            "MESSAGE": f"Grid Builder is rebuilding {what}, started {b['SINCE'] or '?'}. The table is emptied and "
                       f"refilled during the build, so the report waits for it — open it again when the build is done.{note}"}


def _size_spec(conn) -> Optional[Dict[str, Any]]:
    g = next((g for g in ghr._grids(conn) if g["ACTIVE"] and str(g["COLUMN"] or "").upper() == SIZE_COL
              and g["OUTPUT_TABLE"] and not g.get("ARTICLE_LEVEL")), None)
    if not g or not _table(conn, g["OUTPUT_TABLE"]) or not _table(conn, MJ_TABLE) or not plan_table(conn, SIZE_COL):
        return None
    if not {"WERKS", "MAJ_CAT", SIZE_COL, "STK_TTL"} <= set(_cols(conn, g["OUTPUT_TABLE"])):
        return None
    src = _msa_source(conn, SIZE_COL)
    return {"GRID": g["GRID"], "COLUMN": SIZE_COL, "TABLE": g["OUTPUT_TABLE"], "GROUP": "None", "ROLE": "Size",
            "CAP_PCT": None, "BUILT_AT": g["LAST_RUN_AT"], "MJ_DISP": "DISP_Q" in _cols(conn, MJ_TABLE),
            "MSA_COL": src[0] if src and not src[1] else None}


def _spec(conn, grid: Optional[str], state: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The asked grid (GRID or column name); none asked = MJ_RNG_SEG, else the first grid.
    Raises GridBuilding while Grid Builder rebuilds it or the MJ grid."""
    state = build_state(conn) if state is None else state
    specs = grids(conn, state)
    asked = str(grid or "").strip().upper()
    want = asked or DEFAULT_GRID
    s = next((x for x in specs if x["GRID"].upper() == want or str(x["COLUMN"]).upper() == want), None)
    if not s and not asked:
        s = next((x for x in specs if not x.get("BUILDING")), specs[0] if specs else None)
    if not s:
        g = next((x for x in ghr._grids(conn) if x["GRID"].upper() == want or str(x["COLUMN"] or "").upper() == want), None)
        b = state.get(g["GRID"].upper()) if g and g["ACTIVE"] else None
        if b and b["STATUS"] != "Success":
            raise ValueError(f"Grid {b['GRID']} cannot be read: its table has no MBQ / STK_TTL and Grid Builder's last run "
                             f"is {b['STATUS']} ({b['SINCE'] or '?'}) — run it again in Grid Builder.")
        raise ValueError(f"Grid {want} is not an Active grid with a value column "
                         f"(choose one of: {', '.join(x['GRID'] for x in specs) or 'none'}).")
    b = _building(s, state)
    if b:
        raise GridBuilding(b)
    return s


def _table(conn, name: str) -> Optional[str]:
    """The table's name as stored (MASTER_CONT_FIT), or None when it does not exist."""
    row = conn.execute(text("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = :t"), {"t": name}).first()
    return row[0] if row else None


def _cols(conn, table: str) -> Dict[str, str]:
    return {r[0].upper(): r[0] for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t ORDER BY ORDINAL_POSITION"),
        {"t": table}).fetchall()}


def plan_table(conn, column: str) -> Optional[Tuple[str, str]]:
    """(table, value column) of the grid's CONT plan — Grid Builder's
    Master_CONT_{last hierarchy column}; the value column by name, else by suffix
    (M_VND_CD ↔ VND_CD) as _apply_post_lookups resolves it. None = no usable table
    (Grid Builder then splits CONT 1 / N per store × MAJ_CAT)."""
    table = _table(conn, PLAN_PREFIX + column)
    if not table:
        return None
    cols = _cols(conn, table)
    if not {"ST_CD", "MAJ_CAT", "CONT"} <= set(cols):
        return None
    want = column.upper()
    if want in cols:
        return table, cols[want]
    for u, c in cols.items():
        if u not in _PLAN_KEYS and (want.endswith(u) or u.endswith(want)):
            return table, c
    return None


def _msa_source(conn, column: str) -> Optional[Tuple[str, Optional[Dict[str, str]]]]:
    """(vw_master_product column, merge map or None) that gives an MSA article its value."""
    vcols = _cols(conn, MASTER_VIEW)
    c = column.upper()
    if c.startswith(MERGE_COL_PREFIX) and c[len(MERGE_COL_PREFIX):] in vcols:
        parent = c[len(MERGE_COL_PREFIX):]
        return vcols[parent], {str(k).upper(): str(v).upper() for k, v in ghr._merge_map(conn, parent).items()}
    if c in vcols:
        return vcols[c], None
    return None


def _val_sql(expr: str) -> str:
    """A value as the report keys it — need._val in SQL: trimmed, upper case, blank = (BLANK)."""
    return f"UPPER(ISNULL(NULLIF(LTRIM(RTRIM(CAST({expr} AS NVARCHAR(200)))), ''), '(BLANK)'))"


def _mapped(v, mp: Optional[Dict[str, str]]) -> str:
    x = need._val(v)
    return mp.get(x, x) if mp else x


def _sale_sql(gcols: Dict[str, str], alias: str = "g") -> str:
    if SALE_COL.upper() not in gcols:
        return "CAST(0 AS FLOAT)"
    sale = f"ISNULL(TRY_CAST({alias}.[{gcols[SALE_COL.upper()]}] AS FLOAT), 0)"
    if LW_COL.upper() not in gcols:
        return sale
    lw = f"TRY_CAST({alias}.[{gcols[LW_COL.upper()]}] AS FLOAT)"
    return f"({sale} / CASE WHEN ISNULL({lw}, 0) = 0 THEN 1 ELSE {lw} END)"


def _rows_sql(spec: Dict[str, Any], gcols: Dict[str, str], plan: Optional[Tuple[str, str]],
              where: str = "") -> str:
    """One row per grid row (store × MAJ_CAT × value) with its plan source — the
    CTE every read builds on."""
    if spec.get("ROLE") == "Size":
        return _size_rows_sql(spec, gcols, plan, where)
    col, tbl = spec["COLUMN"], spec["TABLE"]
    gc = gcols[col.upper()]
    cont = f"TRY_CAST(g.[{gcols['CONT']}] AS FLOAT)" if "CONT" in gcols else "CAST(NULL AS FLOAT)"
    disp = f"ISNULL(TRY_CAST(g.[{gcols['DISP_Q']}] AS FLOAT), 0)" if "DISP_Q" in gcols else "CAST(0 AS FLOAT)"
    if plan:
        ptbl, pc = plan
        plan_cte = f"""
        pl AS (SELECT ST_CD, MAJ_CAT, [{pc}] AS v, MAX(TRY_CAST(CONT AS FLOAT)) AS cont
               FROM [{ptbl}] WITH (NOLOCK) WHERE ST_CD <> '{CO}' GROUP BY ST_CD, MAJ_CAT, [{pc}]),
        co AS (SELECT MAJ_CAT, [{pc}] AS v, MAX(TRY_CAST(CONT AS FLOAT)) AS cont
               FROM [{ptbl}] WITH (NOLOCK) WHERE ST_CD = '{CO}' GROUP BY MAJ_CAT, [{pc}]),
        own AS (SELECT ST_CD, MAJ_CAT, SUM(cont) AS own_sum FROM pl GROUP BY ST_CD, MAJ_CAT),"""
        plan_cols = """pl.cont AS own_cont, co.cont AS co_cont, own.own_sum,
               CASE WHEN pl.ST_CD IS NOT NULL THEN 'S' WHEN co.MAJ_CAT IS NOT NULL THEN 'C' ELSE 'N' END AS src"""
        plan_join = f"""
        LEFT JOIN pl ON pl.ST_CD = g.WERKS AND pl.MAJ_CAT = g.MAJ_CAT AND pl.v = g.[{gc}]
        LEFT JOIN co ON co.MAJ_CAT = g.MAJ_CAT AND co.v = g.[{gc}]
        LEFT JOIN own ON own.ST_CD = g.WERKS AND own.MAJ_CAT = g.MAJ_CAT"""
    else:
        plan_cte, plan_join = "", ""
        plan_cols = "CAST(NULL AS FLOAT) AS own_cont, CAST(NULL AS FLOAT) AS co_cont, CAST(NULL AS FLOAT) AS own_sum, 'A' AS src"
    return f""";WITH{plan_cte}
        sm AS (SELECT ST_CD, MAX(ST_NM) AS ST_NM, MAX(RDC) AS RDC FROM [{STORE_MASTER}] WITH (NOLOCK) GROUP BY ST_CD),
        x AS (
        SELECT g.WERKS, g.MAJ_CAT, {_val_sql(f'g.[{gc}]')} AS v,
               ISNULL(NULLIF(LTRIM(RTRIM(sm.RDC)), ''), '{NO_RDC}') AS rdc, sm.ST_NM,
               {cont} AS cont, ISNULL(TRY_CAST(g.MBQ AS FLOAT), 0) AS mbq,
               ISNULL(TRY_CAST(g.STK_TTL AS FLOAT), 0) AS stk, {disp} AS disp,
               {_sale_sql(gcols)} AS sale, {plan_cols}
        FROM [{tbl}] g WITH (NOLOCK){plan_join}
        LEFT JOIN sm ON sm.ST_CD = g.WERKS
        WHERE g.MAJ_CAT IS NOT NULL{where})"""


def _size_rows_sql(spec: Dict[str, Any], gcols: Dict[str, str], plan: Tuple[str, str], where: str = "") -> str:
    """The size grid's x: store × MAJ_CAT × size planned for a store of the MJ grid
    (own curve, else CO when the store has no own curve) or with stock / sale in the
    size grid. cont = the curve allocation uses; mbq = MJ MBQ × cont ÷ f for a size
    with RDC stock (car), f = MAX(1, Σ curve over those sizes), rounded, at least 1
    when planned; 0 for a size with no RDC stock."""
    tbl, gc = spec["TABLE"], gcols[SIZE_COL]
    ptbl, pc = plan
    disp = "MAX(ISNULL(TRY_CAST(DISP_Q AS FLOAT), 0))" if spec.get("MJ_DISP") else "CAST(0 AS FLOAT)"
    if spec.get("MSA_COL"):
        car = f"""SELECT DISTINCT m.MAJ_CAT, {_val_sql(f"p.[{spec['MSA_COL']}]")} AS v
               FROM [{MSA_TABLE}] m WITH (NOLOCK)
               JOIN [{MASTER_VIEW}] p WITH (NOLOCK) ON p.ARTICLE_NUMBER = m.ARTICLE_NUMBER
               WHERE m.FNL_Q > 0 AND m.MAJ_CAT IS NOT NULL"""
    else:                                                 # no size on the master: what the stores hold
        car = "SELECT DISTINCT MAJ_CAT, v FROM sg WHERE stk > 0"
    return f""";WITH
        p0 AS (SELECT LTRIM(RTRIM(CAST(ST_CD AS NVARCHAR(50)))) AS ST_CD, MAJ_CAT, {_val_sql(f'[{pc}]')} AS v,
                      TRY_CAST(CONT AS FLOAT) AS cont
               FROM [{ptbl}] WITH (NOLOCK) WHERE MAJ_CAT IS NOT NULL),
        own AS (SELECT ST_CD, MAJ_CAT, v, MAX(cont) AS cont FROM p0 WHERE ST_CD <> '{CO}' GROUP BY ST_CD, MAJ_CAT, v),
        co AS (SELECT MAJ_CAT, v, MAX(cont) AS cont FROM p0 WHERE ST_CD = '{CO}' GROUP BY MAJ_CAT, v),
        cv AS (SELECT ST_CD, MAJ_CAT, SUM(ISNULL(cont, 0)) AS own_sum FROM own GROUP BY ST_CD, MAJ_CAT
               HAVING MAX(ISNULL(cont, 0)) > 0),
        mj AS (SELECT WERKS, MAJ_CAT, MAX(TRY_CAST(MBQ AS FLOAT)) AS mbq, {disp} AS disp
               FROM [{MJ_TABLE}] WITH (NOLOCK) WHERE MAJ_CAT IS NOT NULL GROUP BY WERKS, MAJ_CAT),
        sg AS (SELECT WERKS, MAJ_CAT, v, SUM(stk) AS stk, SUM(sale) AS sale
               FROM (SELECT g.WERKS, g.MAJ_CAT, {_val_sql(f'g.[{gc}]')} AS v,
                            ISNULL(TRY_CAST(g.STK_TTL AS FLOAT), 0) AS stk, {_sale_sql(gcols)} AS sale
                     FROM [{tbl}] g WITH (NOLOCK) WHERE g.MAJ_CAT IS NOT NULL) t
               GROUP BY WERKS, MAJ_CAT, v),
        car AS ({car}),
        osum AS (SELECT o.ST_CD, o.MAJ_CAT, SUM(o.cont) AS s FROM own o
                 WHERE o.cont > 0 AND EXISTS (SELECT 1 FROM car WHERE car.MAJ_CAT = o.MAJ_CAT AND car.v = o.v)
                 GROUP BY o.ST_CD, o.MAJ_CAT),
        csum AS (SELECT c.MAJ_CAT, SUM(c.cont) AS s FROM co c
                 WHERE c.cont > 0 AND EXISTS (SELECT 1 FROM car WHERE car.MAJ_CAT = c.MAJ_CAT AND car.v = c.v)
                 GROUP BY c.MAJ_CAT),
        k AS (SELECT o.ST_CD AS WERKS, o.MAJ_CAT, o.v FROM own o
              JOIN mj ON mj.WERKS = o.ST_CD AND mj.MAJ_CAT = o.MAJ_CAT WHERE o.cont > 0
              UNION SELECT mj.WERKS, mj.MAJ_CAT, co.v FROM mj JOIN co ON co.MAJ_CAT = mj.MAJ_CAT
              WHERE co.cont > 0 AND NOT EXISTS (SELECT 1 FROM cv WHERE cv.ST_CD = mj.WERKS AND cv.MAJ_CAT = mj.MAJ_CAT)
              UNION SELECT WERKS, MAJ_CAT, v FROM sg),
        sm AS (SELECT ST_CD, MAX(ST_NM) AS ST_NM, MAX(RDC) AS RDC FROM [{STORE_MASTER}] WITH (NOLOCK) GROUP BY ST_CD),
        x AS (
        SELECT g.WERKS, g.MAJ_CAT, g.v,
               ISNULL(NULLIF(LTRIM(RTRIM(sm.RDC)), ''), '{NO_RDC}') AS rdc, sm.ST_NM, c.cont,
               CASE WHEN c.cont > 0 AND mj.mbq > 0 AND ca.MAJ_CAT IS NOT NULL
                    THEN CASE WHEN ROUND(mj.mbq * c.cont / c.f, 0) < 1 THEN 1 ELSE ROUND(mj.mbq * c.cont / c.f, 0) END
                    ELSE 0 END AS mbq,
               ISNULL(sg.stk, 0) AS stk, ISNULL(mj.disp, 0) AS disp, ISNULL(sg.sale, 0) AS sale,
               o.cont AS own_cont, co.cont AS co_cont, cv.own_sum,
               CASE WHEN cv.ST_CD IS NOT NULL THEN CASE WHEN o.ST_CD IS NOT NULL THEN 'S' ELSE 'N' END
                    WHEN co.MAJ_CAT IS NOT NULL THEN 'C' ELSE 'N' END AS src
        FROM k g
        LEFT JOIN cv ON cv.ST_CD = g.WERKS AND cv.MAJ_CAT = g.MAJ_CAT
        LEFT JOIN own o ON o.ST_CD = g.WERKS AND o.MAJ_CAT = g.MAJ_CAT AND o.v = g.v
        LEFT JOIN co ON co.MAJ_CAT = g.MAJ_CAT AND co.v = g.v
        LEFT JOIN osum ON osum.ST_CD = g.WERKS AND osum.MAJ_CAT = g.MAJ_CAT
        LEFT JOIN csum ON csum.MAJ_CAT = g.MAJ_CAT
        LEFT JOIN car ca ON ca.MAJ_CAT = g.MAJ_CAT AND ca.v = g.v
        LEFT JOIN mj ON mj.WERKS = g.WERKS AND mj.MAJ_CAT = g.MAJ_CAT
        LEFT JOIN sg ON sg.WERKS = g.WERKS AND sg.MAJ_CAT = g.MAJ_CAT AND sg.v = g.v
        LEFT JOIN sm ON sm.ST_CD = g.WERKS
        CROSS APPLY (SELECT CASE WHEN cv.ST_CD IS NOT NULL THEN o.cont ELSE co.cont END AS cont,
                            CASE WHEN cv.ST_CD IS NOT NULL THEN
                                      CASE WHEN ISNULL(osum.s, 0) > 1 THEN osum.s ELSE 1 END
                                 ELSE CASE WHEN ISNULL(csum.s, 0) > 1 THEN csum.s ELSE 1 END END AS f) c
        WHERE g.MAJ_CAT IS NOT NULL{where})"""


def _load(conn, spec: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.time()
    gcols = _cols(conn, spec["TABLE"])
    plan = plan_table(conn, spec["COLUMN"])
    cte = _rows_sql(spec, gcols, plan)

    # store side: one row per MAJ_CAT × value × RDC
    cells: Dict[Tuple[str, str], Dict[str, Dict[str, float]]] = {}
    for r in conn.execute(text(cte + """
        SELECT MAJ_CAT, v, rdc, COUNT(*),
               SUM(CASE WHEN src = 'S' THEN 1 ELSE 0 END), SUM(CASE WHEN src = 'C' THEN 1 ELSE 0 END),
               SUM(CASE WHEN cont > 0 THEN 1 ELSE 0 END), SUM(CASE WHEN cont > 0 THEN cont ELSE 0 END),
               SUM(CASE WHEN mbq > 0 THEN 1 ELSE 0 END), SUM(mbq), SUM(stk),
               SUM(CASE WHEN mbq - stk > 0 THEN mbq - stk ELSE 0 END), SUM(CASE WHEN mbq - stk > 0 THEN 1 ELSE 0 END),
               SUM(sale), SUM(CASE WHEN sale > 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN ISNULL(cont, 0) <= 0 AND sale > 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN ISNULL(cont, 0) <= 0 AND sale > 0 THEN sale ELSE 0 END)
        FROM x GROUP BY MAJ_CAT, v, rdc""")).fetchall():
        key = (str(r[0]).upper(), r[1])
        cells.setdefault(key, {})[r[2]] = {k: float(r[3 + i] or 0) for i, k in enumerate(_AGG)}

    # RDC stock per MAJ_CAT × value × RDC
    msa: Dict[Tuple[str, str], Dict[str, float]] = {}
    src = _msa_source(conn, spec["COLUMN"])
    if src and _table(conn, MSA_TABLE):
        pcol, mp = src
        for mc, rdc, pv, q in conn.execute(text(f"""
            SELECT m.MAJ_CAT, ISNULL(NULLIF(LTRIM(RTRIM(m.RDC)), ''), '{NO_RDC}'), p.[{pcol}], SUM(m.FNL_Q)
            FROM [{MSA_TABLE}] m WITH (NOLOCK)
            LEFT JOIN [{MASTER_VIEW}] p WITH (NOLOCK) ON p.ARTICLE_NUMBER = m.ARTICLE_NUMBER
            WHERE m.FNL_Q > 0 AND m.MAJ_CAT IS NOT NULL
            GROUP BY m.MAJ_CAT, ISNULL(NULLIF(LTRIM(RTRIM(m.RDC)), ''), '{NO_RDC}'), p.[{pcol}]""")).fetchall():
            d = msa.setdefault((str(mc).upper(), _mapped(pv, mp)), {})
            d[rdc] = d.get(rdc, 0.0) + float(q or 0)

    # MAJ_CAT need (MJ grid) per RDC — does the MAJ_CAT itself still need stock?
    mj: Dict[str, Dict[str, float]] = {}
    if _table(conn, MJ_TABLE):
        for mc, rdc, q in conn.execute(text(f"""
            SELECT g.MAJ_CAT, ISNULL(NULLIF(LTRIM(RTRIM(sm.RDC)), ''), '{NO_RDC}'),
                   SUM(CASE WHEN g.r > 0 THEN g.r ELSE 0 END)
            FROM (SELECT WERKS, MAJ_CAT, TRY_CAST(MBQ AS FLOAT) - ISNULL(TRY_CAST(STK_TTL AS FLOAT), 0) AS r
                  FROM [{MJ_TABLE}] WITH (NOLOCK) WHERE MAJ_CAT IS NOT NULL) g
            LEFT JOIN (SELECT ST_CD, MAX(RDC) AS RDC FROM [{STORE_MASTER}] WITH (NOLOCK) GROUP BY ST_CD) sm
                   ON sm.ST_CD = g.WERKS
            GROUP BY g.MAJ_CAT, ISNULL(NULLIF(LTRIM(RTRIM(sm.RDC)), ''), '{NO_RDC}')""")).fetchall():
            mj.setdefault(str(mc).upper(), {})[rdc] = float(q or 0)

    # CO (national) plan per MAJ_CAT × value
    co: Dict[Tuple[str, str], float] = {}
    if plan:
        ptbl, pc = plan
        for mc, v, c in conn.execute(text(f"""
            SELECT MAJ_CAT, {_val_sql(f'[{pc}]')}, MAX(TRY_CAST(CONT AS FLOAT))
            FROM [{ptbl}] WITH (NOLOCK) WHERE ST_CD = '{CO}' AND MAJ_CAT IS NOT NULL
            GROUP BY MAJ_CAT, {_val_sql(f'[{pc}]')}""")).fetchall():
            co[(str(mc).upper(), v)] = float(c or 0)

    # planned in the plan table but no grid row at all (no stock anywhere yet):
    # {MAJ_CAT × value: {rdc: own-planned stores of the MJ grid}}; {} = CO only
    plan_only: Dict[Tuple[str, str], Dict[str, int]] = {}
    if plan:
        ptbl, pc = plan
        in_mj = f" AND p.ST_CD IN (SELECT WERKS FROM [{MJ_TABLE}] WITH (NOLOCK))" if _table(conn, MJ_TABLE) else ""
        vexp = _val_sql(f"p.[{pc}]")
        rexp = f"ISNULL(NULLIF(LTRIM(RTRIM(sm.RDC)), ''), '{NO_RDC}')"
        for mc, v, rdc, n in conn.execute(text(f"""
            SELECT p.MAJ_CAT, {vexp}, {rexp}, COUNT(DISTINCT p.ST_CD)
            FROM [{ptbl}] p WITH (NOLOCK)
            LEFT JOIN (SELECT ST_CD, MAX(RDC) AS RDC FROM [{STORE_MASTER}] WITH (NOLOCK) GROUP BY ST_CD) sm
                   ON sm.ST_CD = p.ST_CD
            WHERE p.ST_CD <> '{CO}' AND p.MAJ_CAT IS NOT NULL AND TRY_CAST(p.CONT AS FLOAT) > 0{in_mj}
            GROUP BY p.MAJ_CAT, {vexp}, {rexp}""")).fetchall():
            key = (str(mc).upper(), v)
            if key not in cells:
                plan_only.setdefault(key, {})[rdc] = int(n or 0)
        for key, c in co.items():
            if c > 0 and key not in cells:
                plan_only.setdefault(key, {})

    info = {str(k).upper(): v for k, v in ghr._master_majcats(conn).items()}
    info.update({str(k).upper(): v for k, v in ghr._msa_majcats(conn).items()})
    rdcs = sorted({r for d in msa.values() for r in d} | {r for d in cells.values() for r in d} - {NO_RDC})
    data = {"spec": spec, "plan": plan, "msa_source": src[0] if src else None, "cells": cells, "msa": msa,
            "mj": mj, "co": co, "plan_only": plan_only, "info": info, "rdcs": rdcs,
            "computed_at": ghr._fmt_at(now_ist()), "secs": round(time.time() - t0, 1)}
    logger.info(f"[grid-stock] {spec['GRID']}: {len(cells)} MAJ_CAT × values, {len(msa)} with MSA in {data['secs']} s")
    return data


def _stamp(spec: Dict[str, Any], state: Dict[str, Dict[str, Any]]) -> tuple:
    """The builds the figures rest on: the grid's and the MJ grid's (last built, building now)."""
    g, mj = state.get(spec["GRID"].upper()) or {}, _mj_state(state) or {}
    return g.get("BUILT_AT"), g.get("BUILDING"), mj.get("BUILT_AT"), mj.get("BUILDING")


def _data(conn, spec: Dict[str, Any], refresh: bool = False) -> Dict[str, Any]:
    """The grid's figures, kept _TTL seconds unless the grid or the MJ grid was built since.
    A build that starts or ends during the read leaves mixed figures: say building, or
    read the new tables once more."""
    key, stamp = spec["GRID"].upper(), _stamp(spec, build_state(conn))
    with _lock:
        hit = _cache.get(key)
        if not refresh and hit and hit[1] == stamp and time.time() - hit[0] < _TTL:
            return hit[2]
    for _ in range(2):
        data = _load(conn, spec)
        after = build_state(conn)
        b = _building({**spec, "BUILDING": bool((after.get(key) or {}).get("BUILDING"))}, after)
        if b:
            raise GridBuilding(b)
        if _stamp(spec, after) == stamp:
            break
        stamp = _stamp(spec, after)
    with _lock:
        _cache[key] = (time.time(), stamp, data)
    return data


def flags(conn, column: str, size: bool = False) -> Dict[str, Any]:
    """{MAJ_CAT: raw flag} of the grid's column in ARS_GRID_HIERARCHY ({} = no table / column);
    the size grid reads SZ_APPLICABLE, the switch allocation uses."""
    if not ghr._exists(conn, ghr.TABLE):
        return {}
    cols = _cols(conn, ghr.TABLE)
    column = SIZE_FLAG if size else column
    if column.upper() not in cols or "MAJ_CAT" not in cols:
        return {}
    return {str(mc).strip().upper(): v for mc, v in conn.execute(text(
        f"SELECT MAJ_CAT, [{cols[column.upper()]}] FROM [{ghr.TABLE}] WITH (NOLOCK) WHERE MAJ_CAT IS NOT NULL")).fetchall()}


def grid_on(fl: Dict[str, Any], mc: str, size: bool = False) -> Tuple[bool, str]:
    """(on, flag as shown): no row = on (Listing applies every grid); else ghr._flag = 1.
    Size: off only for SZ_APPLICABLE 'N' (allocation reads ISNULL(SZ_APPLICABLE, 'Y') = 'N')."""
    if mc not in fl:
        return True, "no row"
    v = fl[mc]
    shown = "blank" if ghr._blank(v) else str(v).strip()
    if size:
        return shown.upper() != "N", shown.upper()
    return ghr._flag(v) == 1, shown


def _pick(d: Dict[str, Any], rdc: Optional[str]):
    """Sum a {rdc: figure-or-dict} over every RDC (national) or take one RDC."""
    if rdc:
        return d.get(rdc)
    vals = list(d.values())
    if not vals:
        return None
    if isinstance(vals[0], dict):
        return {k: sum(v.get(k, 0.0) for v in vals) for k in _AGG}
    return sum(vals)


def build_rows(d: Dict[str, Any], rdc: Optional[str] = None, fl: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """One row per MAJ_CAT × value with RDC stock or need, for the whole company
    (rdc None) or one RDC's stock against its own stores. fl = Grid Hierarchy flags."""
    spec, plan = d["spec"], d["plan"]
    ptxt = plan[0] if plan else None
    size = spec.get("ROLE") == "Size"
    plan_only = d.get("plan_only", {})
    out = []
    for key in set(d["cells"]) | set(d["msa"]) | set(plan_only):
        mc, v = key
        a = _pick(d["cells"].get(key, {}), rdc) or {k: 0.0 for k in _AGG}
        co_cont = d["co"].get(key)
        po = None if key in d["cells"] else plan_only.get(key)
        if po is not None:                               # planned, no grid row: own-planned stores, CO for all
            own_n = float(po.get(rdc, 0) if rdc else sum(po.values()))
            a = {**a, "OWN": own_n, "PLANNED": own_n}
        by = d["msa"].get(key, {})
        msa = float((by.get(rdc) if rdc else sum(by.values())) or 0)
        planned = int(a["PLANNED"])
        st = status(msa, planned or (1 if po is not None and (co_cont or 0) > 0 else 0), int(a["MBQ_ST"]), a["NEED"])
        if st is None:
            continue
        m = d["info"].get(mc, {})
        stores = int(a["STORES"])
        on, flag = grid_on(fl or {}, mc, size)
        row = {
            "SEG": m.get("SEG"), "DIV": m.get("DIV"), "SUB_DIV": m.get("SUB_DIV"), "MAJ_CAT": mc, "VALUE": v,
            "GRID_ON": on, "GRID_FLAG": flag,
            "RDC_STOCK": round(msa), "MSA_BY": {r: round(q) for r, q in by.items()},
            "STORES": stores, "PLAN_OWN": int(a["OWN"]), "PLAN_CO": int(a["CO"]),
            "PLAN_NONE": max(stores - int(a["OWN"]) - int(a["CO"]), 0) if plan else 0,
            "NO_GRID_ROW": po is not None,
            "CO_CONT": None if co_cont is None else round(co_cont * 100, 1),
            "PLANNED": planned, "AVG_CONT": round(a["CONT_SUM"] / planned * 100, 1) if planned else None,
            "MBQ_STORES": int(a["MBQ_ST"]), "MBQ": round(a["MBQ"]), "STORE_STK": round(a["STK"]),
            "NEED": round(a["NEED"]), "STORES_SHORT": int(a["SHORT"]),
            "CAN_GO": round(min(msa, a["NEED"])), "NOT_NEEDED": round(max(msa - a["NEED"], 0.0)),
            "SALE_7D": round(a["SALE"]), "SALE_STORES": int(a["SALE_ST"]),
            "UNPLANNED_SALE_STORES": int(a["UNPL_ST"]), "UNPLANNED_SALE_7D": round(a["UNPL_SALE"]),
            "MJ_NEED": round(_pick(d["mj"].get(mc, {}), rdc) or 0),
            "STATUS": st, "STATUS_TEXT": STATUS[st],
        }
        row["ACTION"] = action(st, row, ptxt, spec["COLUMN"], size)
        out.append(row)
    out.sort(key=lambda r: (-r["NOT_NEEDED"], -r["RDC_STOCK"], r["MAJ_CAT"], r["VALUE"]))
    return out


def summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by: Dict[str, Dict[str, int]] = {k: {"CELLS": 0, "MAJ_CATS": 0, "RDC_STOCK": 0, "NOT_NEEDED": 0, "NEED": 0, "CAN_GO": 0}
                                     for k in STATUS}
    mcs: Dict[str, set] = {k: set() for k in STATUS}
    for r in rows:
        b = by[r["STATUS"]]
        b["CELLS"] += 1
        mcs[r["STATUS"]].add(r["MAJ_CAT"])
        for k in ("RDC_STOCK", "NOT_NEEDED", "NEED", "CAN_GO"):
            b[k] += r[k]
    for k in STATUS:
        by[k]["MAJ_CATS"] = len(mcs[k])
    stock = [r for r in rows if r["RDC_STOCK"] > 0]
    return {"by_status": by,
            "RDC_STOCK": sum(r["RDC_STOCK"] for r in stock), "CAN_GO": sum(r["CAN_GO"] for r in stock),
            "NOT_NEEDED": sum(r["NOT_NEEDED"] for r in stock), "CELLS": len(stock),
            "MAJ_CATS": len({r["MAJ_CAT"] for r in stock})}


def _grid_info(d: Dict[str, Any]) -> Dict[str, Any]:
    s = d["spec"]
    return {"GRID": s["GRID"], "COLUMN": s["COLUMN"], "TABLE": s["TABLE"], "ROLE": s["ROLE"],
            "ROLE_TEXT": ROLE_TEXT[s["ROLE"]] + (f" {s['CAP_PCT']:.0f}%" if s["ROLE"] == "Cap" and s["CAP_PCT"] else ""),
            "BUILT_AT": s["BUILT_AT"], "PLAN_TABLE": d["plan"][0] if d["plan"] else None,
            "PLAN_COLUMN": d["plan"][1] if d["plan"] else None, "MSA_SOURCE": d["msa_source"]}


def report(conn, grid: Optional[str] = None, rdc: Optional[str] = None, refresh: bool = False,
           on: Optional[str] = None) -> Dict[str, Any]:
    """on = 'on' / 'off': only MAJ_CATs with the grid on / off in Grid Hierarchy (None = all).
    While Grid Builder rebuilds the grid (or the MJ grid): no rows, building = what and since when."""
    tabs = lambda: [{k: g[k] for k in ("GRID", "COLUMN", "ROLE", "BUILT_AT", "BUILDING")} for g in grids(conn)]
    try:
        spec = _spec(conn, grid)
        d = _data(conn, spec, refresh)
    except GridBuilding as e:
        return finish({"grid": None, "grids": tabs(), "building": e.info, "rdc": None, "rdcs": [],
                       "statuses": STATUS, "computed_at": None, "secs": 0}, [], on)
    rdc = (str(rdc).strip().upper() or None) if rdc else None
    if rdc and rdc not in d["rdcs"]:
        raise ValueError(f"RDC {rdc} has no stores or stock (RDCs: {', '.join(d['rdcs'])}).")
    rows = build_rows(d, rdc, flags(conn, spec["COLUMN"], spec.get("ROLE") == "Size"))
    data = {"grid": _grid_info(d), "grids": tabs(), "building": None,
            "rdc": rdc, "rdcs": d["rdcs"], "statuses": STATUS, "computed_at": d["computed_at"], "secs": d["secs"]}
    return finish(data, rows, on)


def finish(data: Dict[str, Any], rows: List[Dict[str, Any]], on: Optional[str] = None) -> Dict[str, Any]:
    """Grid on / off counts of the rows, then only the asked side, and the summary of what is left
    (the endpoint calls it again after the data scope)."""
    stock = [r for r in rows if r["RDC_STOCK"] > 0]
    on_counts = {}
    for k, want in (("on", True), ("off", False)):
        part = [r for r in stock if r["GRID_ON"] is want]
        on_counts[k] = {"VALUES": len(part), "RDC_STOCK": sum(r["RDC_STOCK"] for r in part),
                        "MAJ_CATS": len({r["MAJ_CAT"] for r in part})}
    on = (on or "").strip().lower() or None
    if on in ("on", "off"):
        rows = [r for r in rows if r["GRID_ON"] is (on == "on")]
    else:
        on = None
    return {**data, "on": on, "on_counts": on_counts, "rows": rows, "summary": summary(rows)}


# ── drills (one MAJ_CAT) ─────────────────────────────────────────────────────
def stores(conn, grid: str, maj_cat: str, value: str, rdc: Optional[str] = None) -> Dict[str, Any]:
    """Every store of a MAJ_CAT × value: plan source, CONT%, MBQ, stock, need, sale and
    its share of the store's MAJ_CAT sale (over the grid's values), MAJ_CAT need."""
    spec = _spec(conn, grid)
    gcols = _cols(conn, spec["TABLE"])
    plan = plan_table(conn, spec["COLUMN"])
    mc, val = str(maj_cat).strip().upper(), need._val(value)
    rdc = (str(rdc).strip().upper() or None) if rdc else None
    size = spec.get("ROLE") == "Size"
    on = grid_on(flags(conn, spec["COLUMN"], size), mc, size)[0] if size else True
    mj_join = ""
    mj_cols = "CAST(NULL AS FLOAT), CAST(NULL AS FLOAT), CAST(NULL AS FLOAT)"
    if _table(conn, MJ_TABLE):
        mj_join = f"LEFT JOIN [{MJ_TABLE}] j WITH (NOLOCK) ON j.WERKS = x.WERKS AND j.MAJ_CAT = x.MAJ_CAT"
        mj_cols = ("TRY_CAST(j.MBQ AS FLOAT), ISNULL(TRY_CAST(j.STK_TTL AS FLOAT), 0), "
                   + ("ISNULL(TRY_CAST(j.DISP_Q AS FLOAT), 0)" if "DISP_Q" in _cols(conn, MJ_TABLE) else "CAST(NULL AS FLOAT)"))
    rows = conn.execute(text(_rows_sql(spec, gcols, plan, " AND g.MAJ_CAT = :mc") + f"""
        SELECT x.WERKS, x.ST_NM, x.rdc, x.v, x.src, x.own_cont, x.co_cont, x.own_sum, x.cont, x.mbq, x.stk, x.disp,
               x.sale, SUM(x.sale) OVER (PARTITION BY x.WERKS) AS mc_sale,
               SUM(ISNULL(x.cont, 0)) OVER (PARTITION BY x.WERKS) AS cont_total, {mj_cols}
        FROM x {mj_join}"""), {"mc": mc}).fetchall()
    out = []
    for (st, nm, r_rdc, v, src, own_c, co_c, own_sum, cont, mbq, stk, disp, sale, mc_sale, cont_total,
         mj_mbq, mj_stk, mj_disp) in rows:
        if v != val or (rdc and r_rdc != rdc):
            continue
        mbq, stk, sale, mc_sale = float(mbq or 0), float(stk or 0), float(sale or 0), float(mc_sale or 0)
        s = store_status(cont, mbq, stk, sale)
        notes = []
        if size and src == "N" and own_sum is not None:
            notes.append(f"Own size curve has no row for {val}; CO is used only when a store has no curve — "
                         + ("allocation sends none of it" if on else f"{SIZE_FLAG} N: it gets an even share per option"))
        if not size and src == "C" and own_sum and (co_c or 0) > 0:
            notes.append(f"Own plan has no row for {val} — CO's {round((co_c or 0) * 100, 1)}% is used on top of own "
                         f"{round(own_sum * 100, 1)}%")
        if not size and (cont_total or 0) > 1.0001:
            notes.append(f"Plan used over the MAJ_CAT's values = {round(cont_total * 100, 1)}% (> 100%)")
        if s == "MBQ_ZERO":
            if not mj_disp:
                notes.append("No display (DISP_Q 0) for the MAJ_CAT")
            elif size and (mj_mbq or 0) > 0:
                notes.append(f"No RDC stock in {val} (not in MSA) — it gets an MBQ once stock comes")
            else:
                notes.append("MBQ rounds to 0")
        out.append({
            "ST_CD": st, "ST_NM": nm, "RDC": r_rdc, "PLAN": PLAN_SRC.get(src, src),
            "OWN_CONT": None if own_c is None else round(own_c * 100, 1),
            "CO_CONT": None if co_c is None else round(co_c * 100, 1),
            "CONT": None if cont is None else round(cont * 100, 1),
            "PLAN_TOTAL": round((cont_total or 0) * 100, 1),
            "OWN_PLAN_TOTAL": None if own_sum is None else round(own_sum * 100, 1),
            "MJ_DISP_Q": None if mj_disp is None else round(mj_disp),
            "MBQ": round(mbq), "STK": round(stk), "NEED": round(max(mbq - stk, 0.0)),
            "SALE_7D": round(sale, 1), "MC_SALE_7D": round(mc_sale, 1),
            "SALE_SHARE": round(sale / mc_sale * 100, 1) if mc_sale > 0 else None,
            "MJ_MBQ": None if mj_mbq is None else round(mj_mbq),
            "MJ_STK": None if mj_mbq is None else round(mj_stk or 0),
            "MJ_NEED": None if mj_mbq is None else round(max(mj_mbq - (mj_stk or 0), 0.0)),
            "STATUS": s, "STATUS_TEXT": STORE_STATUS[s], "NOTE": "; ".join(notes),
        })
    out.sort(key=lambda r: (["NO_PLAN_SELLING", "NEEDS", "MBQ_ZERO", "NO_PLAN", "AT_MBQ"].index(r["STATUS"]),
                            -r["SALE_7D"], r["ST_CD"]))
    counts: Dict[str, int] = {}
    for r in out:
        counts[r["STATUS"]] = counts.get(r["STATUS"], 0) + 1
    return {"grid": spec["GRID"], "column": spec["COLUMN"], "maj_cat": mc, "value": val, "rdc": rdc,
            "plan_table": plan[0] if plan else None, "size": size, "rows": out, "counts": counts, "statuses": STORE_STATUS}


def articles(conn, grid: str, maj_cat: str, value: str, rdc: Optional[str] = None) -> Dict[str, Any]:
    """The RDC stock of a MAJ_CAT × value by RDC × GEN_ART × colour — what to pick /
    arrange at the RDC."""
    spec = _spec(conn, grid)
    src = _msa_source(conn, spec["COLUMN"])
    mc, val = str(maj_cat).strip().upper(), need._val(value)
    rdc = (str(rdc).strip().upper() or None) if rdc else None
    if not src or not _table(conn, MSA_TABLE):
        return {"grid": spec["GRID"], "maj_cat": mc, "value": val, "rdc": rdc, "rows": [],
                "note": f"{spec['COLUMN']} is not a column of {MASTER_VIEW} — MSA stock cannot be split by it."}
    pcol, mp = src
    mcols = _cols(conn, MSA_TABLE)
    opt = {c: (f"MAX(m.[{mcols[c]}])" if c in mcols else "NULL") for c in ("GEN_ART_DESC", "MRP", "SSN", "M_VND_NM")}
    num = {c: (f"SUM(ISNULL(TRY_CAST(m.[{mcols[c]}] AS FLOAT), 0))" if c in mcols else "0") for c in ("STK_QTY", "PEND_QTY")}
    rows = conn.execute(text(f"""
        SELECT ISNULL(NULLIF(LTRIM(RTRIM(m.RDC)), ''), '{NO_RDC}'), m.GEN_ART_NUMBER, m.CLR, p.[{pcol}],
               {opt['GEN_ART_DESC']}, {opt['MRP']}, {opt['SSN']}, {opt['M_VND_NM']},
               COUNT(DISTINCT m.ARTICLE_NUMBER), SUM(m.FNL_Q), {num['STK_QTY']}, {num['PEND_QTY']}
        FROM [{MSA_TABLE}] m WITH (NOLOCK)
        LEFT JOIN [{MASTER_VIEW}] p WITH (NOLOCK) ON p.ARTICLE_NUMBER = m.ARTICLE_NUMBER
        WHERE m.MAJ_CAT = :mc AND m.FNL_Q > 0
        GROUP BY ISNULL(NULLIF(LTRIM(RTRIM(m.RDC)), ''), '{NO_RDC}'), m.GEN_ART_NUMBER, m.CLR, p.[{pcol}]"""),
        {"mc": mc}).fetchall()
    agg: Dict[tuple, Dict[str, Any]] = {}
    for r_rdc, ga, clr, pv, desc, mrp, ssn, vnd, n_art, q, stk, pend in rows:
        if _mapped(pv, mp) != val or (rdc and r_rdc != rdc):
            continue
        k = (r_rdc, ga, clr)
        a = agg.setdefault(k, {"RDC": r_rdc, "GEN_ART_NUMBER": ga, "CLR": clr, "GEN_ART_DESC": desc, "MRP": mrp,
                               "SSN": ssn, "M_VND_NM": vnd, "ARTICLES": 0, "FNL_Q": 0.0, "STK_QTY": 0.0, "PEND_QTY": 0.0})
        a["ARTICLES"] += int(n_art or 0)
        a["FNL_Q"] += float(q or 0)
        a["STK_QTY"] += float(stk or 0)
        a["PEND_QTY"] += float(pend or 0)
    out = sorted(agg.values(), key=lambda a: (-a["FNL_Q"], str(a["GEN_ART_NUMBER"])))
    for a in out:
        for c in ("FNL_Q", "STK_QTY", "PEND_QTY"):
            a[c] = round(a[c])
        if a["MRP"] is not None:
            try:
                a["MRP"] = round(float(a["MRP"]), 2)
            except (TypeError, ValueError):
                pass
    return {"grid": spec["GRID"], "column": spec["COLUMN"], "maj_cat": mc, "value": val, "rdc": rdc, "rows": out,
            "total": sum(a["FNL_Q"] for a in out)}


def checks(conn, grid: Optional[str] = None) -> Dict[str, Any]:
    """Store × MAJ_CAT whose plan, as Grid Builder used it, adds up to more than 100%:
    the store's own plan has no row for a value, so the CO % is added on top."""
    spec = _spec(conn, grid)
    gcols = _cols(conn, spec["TABLE"])
    plan = plan_table(conn, spec["COLUMN"])
    if not plan:
        return {"grid": spec["GRID"], "rows": [], "note": f"No plan table {PLAN_PREFIX}{spec['COLUMN']} — CONT is split 1 / N."}
    if spec.get("ROLE") == "Size":
        return {"grid": spec["GRID"], "rows": [], "note": (
            f"A size curve in {plan[0]} can hold more than one size set (A = 100% beside 28…42 = 100%), and CO is "
            f"used only for a store with no curve of its own, so a total above 100% is not a fault here — not checked.")}
    rows = conn.execute(text(_rows_sql(spec, gcols, plan) + """
        SELECT WERKS, MAX(ST_NM), MAX(rdc), MAJ_CAT, SUM(ISNULL(cont, 0)), MAX(own_sum),
               SUM(CASE WHEN src = 'C' THEN ISNULL(cont, 0) ELSE 0 END),
               STRING_AGG(CASE WHEN src = 'C' AND cont > 0 THEN v END, ', ')
        FROM x GROUP BY WERKS, MAJ_CAT
        HAVING SUM(ISNULL(cont, 0)) > 1.0001""")).fetchall()
    out = [{"ST_CD": st, "ST_NM": nm, "RDC": r, "MAJ_CAT": str(mc).upper(), "PLAN_TOTAL": round(float(t or 0) * 100, 1),
            "OWN_TOTAL": None if own is None else round(float(own) * 100, 1), "CO_ADDED": round(float(co or 0) * 100, 1),
            "CO_VALUES": vals or ""} for st, nm, r, mc, t, own, co, vals in rows]
    out.sort(key=lambda r: (-r["PLAN_TOTAL"], r["MAJ_CAT"], r["ST_CD"]))
    return {"grid": spec["GRID"], "column": spec["COLUMN"], "plan_table": plan[0], "rows": out,
            "majcats": len({r["MAJ_CAT"] for r in out})}


# ── why a store's need was not sent (the last Listing & Alloc run) ───────────
# The run's own codes (SKIP_REASON of the allocator, ELIG / LISTED_REASON of the
# listing) are read as the MSA vs Alloc review reads them (msa_alloc_why) and
# labelled on the page by the same table (msaAllocReviewReasons.js). WHY_OWN are
# this report's own conditions.
SESSIONS = "ARS_LISTING_SESSIONS"
LIST_WORK, ALLOC_WORK = "ARS_LISTING_WORKING", "ARS_ALLOC_WORKING"
WHY_OWN = {
    "SENT_LAST_RUN": "Sent in the last run",
    "NO_RDC_STOCK": "No RDC stock of the value",
    "MJ_NO_NEED": "MAJ_CAT needs nothing at the store",
    "NOT_IN_RUN": "No option of the value in the run",
    "NO_OPTION_WITH_STOCK": "No option with stock held back",
}
_RUN_TTL = 60
_run_cache: Dict[str, Any] = {"at": 0.0, "run": None}
_why_cache: Dict[tuple, Dict[str, Any]] = {}


RUN_SETTINGS = ("stock_threshold_pct", "min_size_count", "size_threshold", "size_cont_threshold",
                "tbl_size_check", "use_irod_eligibility", "mj_req_growth_pct")


def _run_settings(conn, session_id: str) -> Dict[str, Any]:
    """The run's own settings that explain its gates (REQUEST_JSON): Stock % and Min sizes
    of a new option (TBL_SIZE_LT_60), the live size cover (R07), I_ROD in the demand gates."""
    if "REQUEST_JSON" not in _cols(conn, SESSIONS):
        return {}
    raw = conn.execute(text(f"SELECT REQUEST_JSON FROM [{SESSIONS}] WITH (NOLOCK) WHERE SESSION_ID = :s"),
                       {"s": session_id}).scalar()
    try:
        req = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return {k: req[k] for k in RUN_SETTINGS if isinstance(req, dict) and k in req}


def last_run(conn, refresh: bool = False) -> Optional[Dict[str, Any]]:
    """The latest successful Listing & Alloc run (ARS_LISTING_SESSIONS) and where its
    rows are: the working tables while they still hold it (their SHIP_QTY total =
    the session's SHIP_QTY_TOTAL), else its HISTORY / PARKED snapshot. None = no run."""
    if not refresh and time.time() - _run_cache["at"] < _RUN_TTL:
        return _run_cache["run"]
    run = None
    if _table(conn, SESSIONS):
        r = conn.execute(text(f"""
            SELECT TOP 1 SESSION_ID, STARTED_AT, COMPLETED_AT, RDC_MODE, SHIP_QTY_TOTAL
            FROM [{SESSIONS}] WITH (NOLOCK) WHERE STATUS = 'SUCCESS' ORDER BY STARTED_AT DESC""")).mappings().first()
        if r:
            run = {"SESSION_ID": r["SESSION_ID"], "STARTED_AT": ghr._fmt_at(r["STARTED_AT"]),
                   "COMPLETED_AT": ghr._fmt_at(r["COMPLETED_AT"]), "RDC_MODE": str(r["RDC_MODE"] or "").lower(),
                   "SHIP_QTY": float(r["SHIP_QTY_TOTAL"] or 0), "listing": None, "alloc": None, "SOURCE": None,
                   "where_l": "1 = 1", "where_a": "1 = 1", "params": {}}
            ship = None
            if _table(conn, ALLOC_WORK) and _table(conn, LIST_WORK):
                ship = conn.execute(text(
                    f"SELECT SUM(CAST(ISNULL(SHIP_QTY, 0) AS FLOAT)) FROM [{ALLOC_WORK}] WITH (NOLOCK)")).scalar()
            if ship is not None and abs(float(ship) - run["SHIP_QTY"]) < 0.5:
                run.update(listing=LIST_WORK, alloc=ALLOC_WORK, SOURCE="WORKING")
            else:
                src = mar.resolve_sources(conn, run["SESSION_ID"])
                run.update(listing=src.listing, alloc=src.alloc, SOURCE=src.rem_src or "HISTORY",
                           where_l=src.where("L", "listing") if src.listing else "1 = 0",
                           where_a=src.where("A", "alloc") if src.alloc else "1 = 0", params=src.bind())
            run["SETTINGS"] = _run_settings(conn, run["SESSION_ID"])
    _run_cache.update(at=time.time(), run=run)
    return run


def run_reasons(conn, run: Dict[str, Any], spec: Dict[str, Any], mc: str, val: str) -> Dict[str, Dict[str, Any]]:
    """Per store, for the options of one MAJ_CAT × value in the run: SHIP / HOLD,
    options in the allocator and in the listing, every reason that held back
    need with RDC stock behind it — {CODE: {STAGE, QTY, OPTS}} (QTY = need held back) —
    and the options themselves: {(GEN_ART, CLR): {listing: LISTED, L_REQ, L_CODE (the
    gate that held it, only with MSA and requirement), MSA (MSA_FNL_Q at the run),
    VAR / VAR_FNL (sizes / sizes with stock); allocator: A_REQ (Σ SZ_REQ), SHIP, HOLD,
    A_CODES {code: requirement not sent}}}."""
    col, size = spec["COLUMN"].upper(), spec.get("ROLE") == "Size"
    p = {**run.get("params", {}), "mc": mc, "v": val}
    out: Dict[str, Dict[str, Any]] = {}

    def st(w):
        return out.setdefault(str(w), {"SHIP": 0.0, "HOLD": 0.0, "ALLOC_OPTS": 0, "LIST_OPTS": 0, "LISTED": 0,
                                       "reasons": {}, "options": {}})

    def add(w, stage, code, qty, n):
        r = st(w)["reasons"].setdefault(code, {"STAGE": stage, "QTY": 0.0, "OPTS": 0})
        r["QTY"] += float(qty or 0)
        r["OPTS"] += int(n or 0)

    def opt(w, g, c):
        return st(w)["options"].setdefault((str(g), str(c)), {
            "GEN_ART_NUMBER": str(g), "CLR": str(c), "DESC": None, "OPT_TYPE": None, "RDC": None, "MSA": 0.0,
            "VAR": None, "VAR_FNL": None, "IN_LIST": False, "LISTED": False, "L_REQ": 0.0, "L_CODE": None,
            "IN_ALLOC": False, "A_REQ": 0.0, "SHIP": 0.0, "HOLD": 0.0, "A_CODES": {},
            "OPT_MBQ": None, "STK": None, "I_ROD": None, "REQ_1": None, "REQ_ROD": None})

    def c_or_null(cols, c, agg="MAX", alias="A"):
        return f"{agg}({alias}.[{c}])" if c in cols else "NULL"

    if run.get("alloc"):
        acols = set(_cols(conn, run["alloc"]))
        if col in acols:
            base = f"FROM [{run['alloc']}] A WITH (NOLOCK)"
            where = f"WHERE {run['where_a']} AND A.MAJ_CAT = :mc AND {_val_sql(f'A.[{col}]')} = :v"
            for w, g, c, ship, hold, req, ot, desc, mbq, irod, req1 in conn.execute(text(f"""
                SELECT A.WERKS, A.GEN_ART_NUMBER, A.CLR, SUM(CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)),
                       SUM(CAST(ISNULL(A.HOLD_QTY, 0) AS FLOAT)), SUM(CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT)),
                       {c_or_null(acols, 'OPT_TYPE')}, {c_or_null(acols, 'GEN_ART_DESC')}, {c_or_null(acols, 'OPT_MBQ')},
                       {c_or_null(acols, 'I_ROD')}, {c_or_null(acols, 'OPT_REQ')}
                {base} {where} GROUP BY A.WERKS, A.GEN_ART_NUMBER, A.CLR"""), p).fetchall():
                s, o = st(w), opt(w, g, c)
                s["SHIP"] += float(ship or 0)
                s["HOLD"] += float(hold or 0)
                s["ALLOC_OPTS"] += 1
                o.update(IN_ALLOC=True, SHIP=float(ship or 0), HOLD=float(hold or 0), A_REQ=float(req or 0),
                         OPT_TYPE=o["OPT_TYPE"] or ot, DESC=o["DESC"] or desc)
                for k, x in (("OPT_MBQ", mbq), ("I_ROD", irod), ("REQ_1", req1)):   # the listing's figures win
                    if o[k] is None and x is not None:
                        o[k] = float(x)
            for w, g, c, code, unmet in conn.execute(text(f"""
                SELECT A.WERKS, A.GEN_ART_NUMBER, A.CLR, rs.code,
                       SUM(CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT))
                {base}{maw.skip_apply(acols)}
                {where} AND ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
                GROUP BY A.WERKS, A.GEN_ART_NUMBER, A.CLR, rs.code"""), p).fetchall():
                add(w, "ALLOC", code, unmet, 1)
                o = opt(w, g, c)
                o["A_CODES"][code] = o["A_CODES"].get(code, 0.0) + float(unmet or 0)
    if run.get("listing"):
        lcols = set(_cols(conn, run["listing"]))
        vf = None
        if size and spec.get("MSA_COL"):        # the listing is per option: options with an article in the size
            sz = _val_sql(f"p.[{spec['MSA_COL']}]")
            vf = (f" AND EXISTS (SELECT 1 FROM [{MSA_TABLE}] m WITH (NOLOCK)"
                  f" JOIN [{MASTER_VIEW}] p WITH (NOLOCK) ON p.ARTICLE_NUMBER = m.ARTICLE_NUMBER"
                  f" WHERE m.MAJ_CAT = :mc AND m.GEN_ART_NUMBER = L.GEN_ART_NUMBER AND m.CLR = L.CLR AND {sz} = :v)")
        elif not size and col in lcols:
            vf = f" AND {_val_sql(f'L.[{col}]')} = :v"
        if vf is not None:
            apply, reason, req, blocked = maw._listing_bits(lcols)
            held = f"{blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0"
            listed = "CASE WHEN ISNULL(L.LISTED_FLAG, 0) = 1 THEN 1 ELSE 0 END" if "LISTED_FLAG" in lcols else "0"
            col_l = lambda c, t="FLOAT": f"CAST(L.[{c}] AS {t})" if c in lcols else "NULL"   # noqa: E731
            for (w, g, c, code, n_listed, q, msa, nv, nf, ot, desc, rdc,
                 mbq, stk, irod, req1, rod) in conn.execute(text(f"""
                SELECT L.WERKS, L.GEN_ART_NUMBER, L.CLR, CASE WHEN {held} THEN {reason} END, {listed}, {req},
                       ISNULL(CAST(L.MSA_FNL_Q AS FLOAT), 0), {col_l('VAR_COUNT')}, {col_l('VAR_FNL_COUNT')},
                       {col_l('OPT_TYPE', 'NVARCHAR(20)')}, {col_l('GEN_ART_DESC', 'NVARCHAR(200)')}, {col_l('RDC', 'NVARCHAR(20)')},
                       {col_l('OPT_MBQ')}, {col_l('STK_TTL')}, {col_l('I_ROD')}, {col_l('OPT_REQ')}, {col_l('OPT_REQ_ROD')}
                FROM [{run['listing']}] L WITH (NOLOCK){apply}
                WHERE {run['where_l']} AND L.MAJ_CAT = :mc{vf}"""), p).fetchall():
                s, o = st(w), opt(w, g, c)
                s["LIST_OPTS"] += 1
                s["LISTED"] += int(n_listed or 0)
                o.update(IN_LIST=True, LISTED=bool(n_listed), L_REQ=o["L_REQ"] + float(q or 0), MSA=max(o["MSA"], float(msa or 0)),
                         VAR=nv, VAR_FNL=nf, OPT_TYPE=ot or o["OPT_TYPE"], DESC=desc or o["DESC"], RDC=rdc,
                         OPT_MBQ=mbq if mbq is not None else o["OPT_MBQ"], STK=stk, I_ROD=irod if irod is not None else o["I_ROD"],
                         REQ_1=req1 if req1 is not None else o["REQ_1"], REQ_ROD=rod)
                if code:
                    add(w, "LISTING", code, q, 1)
                    o["L_CODE"] = code
    return out


# ── why not sent, option by option and size by size ─────────────────────────
OPT_OWN = {"OPT_SENT": "Sent in the run", "OPT_COVERED": "No requirement — the store holds it",
           "OPT_NO_MSA": "No RDC stock in the option at the run", "OPT_NOT_SENT": "Not (fully) sent, no rule recorded"}


def opt_why(o: Dict[str, Any]) -> Dict[str, Any]:
    """One store × option of the run → REQ, SENT, HELD (requirement not sent) and the
    reason: the listing gate that kept it out of allocation, else the allocator rule
    that held back the most, else OPT_COVERED (no requirement) / OPT_SENT (all sent) /
    OPT_NO_MSA (no stock at the run) / OPT_NOT_SENT (short with no rule: pack rounding,
    a part fill)."""
    sent = o["SHIP"] + o["HOLD"]
    # a listing gate holds the option requirement (OPT_REQ); the allocator only made rows
    # for what got through (Σ SZ_REQ of the sizes it sized)
    req = o["L_REQ"] if o["L_CODE"] or not o["IN_ALLOC"] else o["A_REQ"]
    a_held = sum(o["A_CODES"].values())
    if o["L_CODE"]:
        code, stage, held = o["L_CODE"], "LISTING", max(o["L_REQ"] - sent, 0.0)
    elif o["A_CODES"]:
        code, stage, held = max(o["A_CODES"].items(), key=lambda kv: (kv[1], kv[0]))[0], "ALLOC", a_held
    elif req <= 0 and sent <= 0:
        code, stage, held = "OPT_COVERED", "RUN", 0.0
    elif sent >= req:
        code, stage, held = "OPT_SENT", "RUN", 0.0
    elif o["MSA"] <= 0 and not o["IN_ALLOC"]:
        code, stage, held = "OPT_NO_MSA", "STOCK", 0.0
    else:
        code, stage, held = "OPT_NOT_SENT", "RUN", max(req - sent, 0.0)
    return {"REQ": req, "SENT": sent, "HELD": held, "CODE": code, "STAGE": stage}


def _run_per(conn, spec: Dict[str, Any], mc: str, val: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """The last run and its per-store reasons for one MAJ_CAT × value (cached)."""
    run = last_run(conn)
    if not run or not (run.get("listing") or run.get("alloc")):
        return run, {}
    key = (run["SESSION_ID"], spec["GRID"], mc, val)
    if key not in _why_cache:
        t0 = time.time()
        _why_cache[key] = run_reasons(conn, run, spec, mc, val)
        logger.info(f"[grid-stock] why {spec['GRID']} {mc} {val}: run {run['SESSION_ID']} ({run['SOURCE']}) "
                    f"in {time.time() - t0:.1f} s")
        while len(_why_cache) > 60:
            _why_cache.pop(next(iter(_why_cache)))
    return run, _why_cache[key]


def why_options(conn, grid: str, maj_cat: str, value: str, rdc: Optional[str] = None,
                st_cd: Optional[str] = None, allow=None) -> Dict[str, Any]:
    """Option by option, why the last run did not send: for one store (st_cd), or
    summed over the stores that need the value (allow = the user's store scope)."""
    spec = _spec(conn, grid)
    mc, val = str(maj_cat).strip().upper(), need._val(value)
    st = str(st_cd).strip().upper() if st_cd else None
    d = why(conn, grid, mc, val, rdc)
    run, per = _run_per(conn, spec, mc, val)
    need_rows = {r["ST_CD"]: r for r in d["rows"] if allow is None or allow(r["ST_CD"])}
    stores_in = [st] if st else list(need_rows)
    agg: Dict[tuple, Dict[str, Any]] = {}
    for w in stores_in:
        for k, o in ((per.get(w) or {}).get("options") or {}).items():
            x = opt_why(o)
            a = agg.setdefault(k, {"GEN_ART_NUMBER": o["GEN_ART_NUMBER"], "CLR": o["CLR"], "DESC": o["DESC"],
                                   "OPT_TYPE": o["OPT_TYPE"], "msa": {}, "VAR": o["VAR"], "VAR_FNL": o["VAR_FNL"],
                                   "STORES": 0, "LISTED": 0, "IN_ALLOC": 0, "STORES_HELD": 0, "REQ": 0.0, "SENT": 0.0,
                                   "HELD": 0.0, "codes": {}, "a_codes": {}, "OPT_MBQ": 0.0, "STK": 0.0, "REQ_1": 0.0,
                                   "REQ_ROD": 0.0, "I_ROD": None, "IROD_STORES": 0})
            # the option's MBQ and its requirement over I_ROD rounds: OPT_REQ_ROD = I_ROD × OPT_MBQ − STK_TTL
            # (TBL: OPT_MBQ_WH + (I_ROD − 1) × OPT_MBQ − STK_TTL), as the listing worked it out
            for f in ("OPT_MBQ", "STK", "REQ_1", "REQ_ROD"):
                a[f] += float(o.get(f) or 0)
            if o.get("I_ROD") is not None:
                a["I_ROD"] = max(a["I_ROD"] or 0.0, float(o["I_ROD"]))
                a["IROD_STORES"] += int(float(o["I_ROD"]) > 1)
            a["msa"][o["RDC"] or w] = max(a["msa"].get(o["RDC"] or w, 0.0), o["MSA"])
            a["DESC"], a["OPT_TYPE"] = a["DESC"] or o["DESC"], a["OPT_TYPE"] or o["OPT_TYPE"]
            if o["VAR"] is not None:
                a["VAR"] = max(a["VAR"] or 0, o["VAR"])
                a["VAR_FNL"] = max(a["VAR_FNL"] or 0, o["VAR_FNL"] or 0)
            a["STORES"] += 1
            a["LISTED"] += int(o["LISTED"])
            a["IN_ALLOC"] += int(o["IN_ALLOC"])
            a["STORES_HELD"] += int(x["HELD"] > 0)
            for f in ("REQ", "SENT", "HELD"):
                a[f] += x[f]
            c = a["codes"].setdefault(x["CODE"], {"CODE": x["CODE"], "STAGE": x["STAGE"], "STORES": 0, "QTY": 0.0})
            c["STORES"] += 1
            c["QTY"] += x["HELD"]
            for code, q in o["A_CODES"].items():
                a["a_codes"][code] = a["a_codes"].get(code, 0.0) + q
    opts = []
    for a in agg.values():
        codes = sorted(a.pop("codes").values(), key=lambda c: (-c["QTY"], -c["STORES"], c["CODE"]))
        top = codes[0]
        a.update(MSA=round(sum(a.pop("msa").values())), REQ=round(a["REQ"]), SENT=round(a["SENT"]), HELD=round(a["HELD"]),
                 OPT_MBQ=round(a["OPT_MBQ"]), STK=round(a["STK"]), REQ_1=round(a["REQ_1"]), REQ_ROD=round(a["REQ_ROD"]),
                 CODE=top["CODE"], STAGE=top["STAGE"],
                 REASONS=[{**c, "QTY": round(c["QTY"])} for c in codes],
                 ALLOC_CODES=[{"CODE": k, "QTY": round(q)} for k, q in sorted(a.pop("a_codes").items(), key=lambda kv: -kv[1])])
        opts.append(a)
    opts.sort(key=lambda a: (-a["HELD"], -a["REQ"], a["GEN_ART_NUMBER"], a["CLR"]))
    store = None
    if st:
        r = per.get(st) or {}
        n = need_rows.get(st)
        store = {"ST_CD": st, "NEED": n["NEED"] if n else 0, "SHIP": round(r.get("SHIP", 0)), "HOLD": round(r.get("HOLD", 0)),
                 "WHY": n["WHY"] if n else None, "WHY_STAGE": n["WHY_STAGE"] if n else None}
    return {"grid": spec["GRID"], "column": spec["COLUMN"], "maj_cat": mc, "value": val, "rdc": d["rdc"], "run": d["run"],
            "store": store, "stores": len(stores_in), "options": opts}


def msa_now(conn, run: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The MSA the report reads now (ARS_MSA_TOTAL): its sequence, when it was worked
    out and whether that was after the run started — then its FNL_Q already takes out
    what the run allocated (pending allocation) and adds stock received since."""
    if not _table(conn, MSA_TABLE) or "SEQUENCE_ID" not in _cols(conn, MSA_TABLE):
        return None
    seq = conn.execute(text(f"SELECT MAX(sequence_id) FROM [{MSA_TABLE}] WITH (NOLOCK)")).scalar()
    at = None
    if seq is not None and _table(conn, MSA_SEQ_TABLE):
        at = conn.execute(text(f"SELECT MAX(calculation_date) FROM [{MSA_SEQ_TABLE}] WHERE sequence_id = :s"),
                          {"s": seq}).scalar()
    at_s = ghr._fmt_at(at)[:16] if at else None
    started = str((run or {}).get("STARTED_AT") or "")[:16]
    return {"SEQ": seq, "AT": at_s, "AFTER_RUN": bool(at_s and started and at_s > started)}


def size_note(x: Dict[str, Any], one_store: bool) -> str:
    """Why a variant's stock did or did not go — read with RDC AT RUN / LEFT / NOW:
      SENT            the run sent it (all that was needed)
      NO_NEED         in the run, nothing needed (store stock ≥ size MBQ)
      RULE_WITH_STOCK held back while the RDC still had it at the store's turn (one
                      store) or at the end of the run (all stores): a rule stopped it
      RAN_OUT         held back, the RDC had it at the start but stores ranked above
                      took it before this store
      NO_STOCK_AT_RUN held back, the RDC had none of it when the run started
      NOT_IN_RUN      no allocator row: no stock at the run or the option was held
                      back before allocation
      NO_STOCK        no row in the run and no RDC stock now"""
    if x["HELD"] <= 0:
        if x["SENT"] > 0:
            return "SENT"
        if not x["IN_RUN"]:
            return "NOT_IN_RUN" if x["NOW"] > 0 else "NO_STOCK"
        return "NO_NEED"
    left = x["TURN"] if one_store else x["END"]
    if x["POOL"] == 0:
        return "NO_STOCK_AT_RUN"
    if left is None:                       # an older snapshot without FNL_Q_REM
        return "HELD_BACK"
    return "RULE_WITH_STOCK" if left > 0 else "RAN_OUT"


def why_sizes(conn, grid: str, maj_cat: str, value: str, gen_art: str, clr: str, rdc: Optional[str] = None,
              st_cd: Optional[str] = None, allow=None) -> Dict[str, Any]:
    """Variant by variant (VAR_ART) for one option: the run's allocator rows (one store,
    or summed over the stores that need the value), the size plan, PAK_SZ and the RDC
    stock now — every variant of the option (vw_master_product), also those the run
    had no row for.
      POOL  RDC AT RUN        FNL_Q on the allocator rows: free RDC stock when the run started
      TURN  LEFT AT ITS TURN  FNL_Q_REM on the store's row: the pool left after that store drew
      END   LEFT AT RUN END   MIN FNL_Q_REM over every store's row: left when the run finished
      NOW   RDC NOW           FNL_Q in the MSA now (STK_QTY − PEND_QTY), with STK_NOW / PEND_NOW
    Every allocator row carries the variant's whole pool whatever the store's RDC, so it
    is counted once (msa_alloc_why: Σ per RDC doubles it)."""
    spec = _spec(conn, grid)
    mc, val = str(maj_cat).strip().upper(), need._val(value)
    st = str(st_cd).strip().upper() if st_cd else None
    g, c = str(gen_art).strip(), str(clr).strip().upper()
    d = why(conn, grid, mc, val, rdc)
    stores_in = {st} if st else {r["ST_CD"] for r in d["rows"] if allow is None or allow(r["ST_CD"])}
    run = last_run(conn)
    gp = int(g) if g.isdigit() else g
    rows: Dict[str, Dict[str, Any]] = {}

    def var(v, s=None):
        x = rows.setdefault(str(v), {"VAR_ART": str(v), "SZ": None, "PAK_SZ": None, "stores": set(), "cont_run": [],
                                     "OPT_MBQ": 0.0, "I_ROD": None, "SZ_MBQ": 0.0, "SZ_STK": 0.0, "REQ": 0.0, "SENT": 0.0,
                                     "HELD": 0.0, "pool": {}, "end": {}, "TURN": None, "codes": {}, "REMARK": None,
                                     "ROUND": None, "STATUS": None, "NOW": 0.0, "STK_NOW": 0.0, "PEND_NOW": 0.0,
                                     "IN_RUN": False})
        if s is not None and not x["SZ"]:
            x["SZ"] = str(s).strip() or "(BLANK)"
        return x
    if run and run.get("alloc"):
        acols = set(_cols(conn, run["alloc"]))
        a_ = lambda col, t="FLOAT": f"CAST(A.[{col}] AS {t})" if col in acols else "NULL"   # noqa: E731
        p = {**run.get("params", {}), "mc": mc, "g": gp, "c": c}
        for r in conn.execute(text(f"""
            SELECT A.WERKS, A.VAR_ART, A.SZ, {a_('CONT')} AS CONT, {a_('SZ_MBQ')} AS SZ_MBQ, {a_('SZ_STK')} AS SZ_STK,
                   CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT) AS REQ, CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT) AS SHIP,
                   CAST(ISNULL(A.HOLD_QTY, 0) AS FLOAT) AS HOLD, {a_('FNL_Q')} AS POOL, {a_('FNL_Q_REM')} AS LEFT_Q,
                   {a_('ALLOC_ROUND', 'INT')} AS RND, A.ALLOC_STATUS AS STATUS, rs.code AS CODE,
                   {a_('ALLOC_REMARKS', 'NVARCHAR(400)')} AS REMARK, {a_('SRC_RDC', 'NVARCHAR(20)')} AS SRC,
                   {a_('RDC', 'NVARCHAR(20)')} AS RDC, {a_('PAK_SZ')} AS PAK_SZ, {a_('OPT_MBQ')} AS OPT_MBQ,
                   {a_('I_ROD')} AS I_ROD
            FROM [{run['alloc']}] A WITH (NOLOCK){maw.skip_apply(acols)}
            WHERE {run['where_a']} AND A.MAJ_CAT = :mc AND A.GEN_ART_NUMBER = :g AND A.CLR = :c"""), p).mappings():
            x = var(r["VAR_ART"], r["SZ"])
            at = "pool"                                                      # one pool per variant, counted once
            left = float(r["LEFT_Q"]) if r["LEFT_Q"] is not None else None
            if left is not None:
                x["end"][at] = min(x["end"].get(at, left), left)          # every store: what the run left
            if r["POOL"] is not None:
                x["pool"][at] = max(x["pool"].get(at, 0.0), float(r["POOL"]))
            x["PAK_SZ"] = x["PAK_SZ"] or r["PAK_SZ"]
            if str(r["WERKS"]) not in stores_in:
                continue
            unmet = r["REQ"] - r["SHIP"] if str(r["STATUS"] or "") != "ALLOCATED" and r["REQ"] > r["SHIP"] else 0.0
            x["IN_RUN"] = True
            x["stores"].add(str(r["WERKS"]))
            if r["CONT"] is not None:
                x["cont_run"].append(float(r["CONT"]))
            x["OPT_MBQ"] += float(r["OPT_MBQ"] or 0)
            if r["I_ROD"] is not None:
                x["I_ROD"] = max(x["I_ROD"] or 0.0, float(r["I_ROD"]))
            x["SZ_MBQ"] += float(r["SZ_MBQ"] or 0)
            x["SZ_STK"] += float(r["SZ_STK"] or 0)
            x["REQ"] += r["REQ"]
            x["SENT"] += r["SHIP"] + r["HOLD"]
            x["HELD"] += unmet
            code = (r["CODE"] if unmet > 0 else "SENT" if r["SHIP"] + r["HOLD"] > 0
                    else r["CODE"] if str(r["CODE"] or "") not in ("", "NO_REASON") else "NO_REQ_LEFT")
            k = x["codes"].setdefault(code, {"CODE": code, "stores": set(), "QTY": 0.0})
            k["stores"].add(str(r["WERKS"]))
            k["QTY"] += unmet
            if st:
                x.update(TURN=left, REMARK=(r["REMARK"] or "").strip() or None, ROUND=r["RND"], STATUS=r["STATUS"])
    # every variant of the option, with its size and pack (the master the MSA reads)
    vcols = _cols(conn, MASTER_VIEW) if _table(conn, MASTER_VIEW) else {}
    if {"ARTICLE_NUMBER", "GEN_ART_NUMBER", "CLR", "SZ"} <= set(vcols):
        pak = "p.PAK_SZ" if "PAK_SZ" in vcols else "NULL"
        for v, s, pk in conn.execute(text(f"""
            SELECT p.ARTICLE_NUMBER, p.SZ, {pak} FROM [{MASTER_VIEW}] p WITH (NOLOCK)
            WHERE p.GEN_ART_NUMBER = :g AND p.CLR = :c"""), {"g": gp, "c": c}).fetchall():
            x = var(v, s)
            x["PAK_SZ"] = x["PAK_SZ"] or (float(pk) if pk is not None else None)
    # RDC stock of each variant now (MSA)
    mcols = _cols(conn, MSA_TABLE) if _table(conn, MSA_TABLE) else {}
    if mcols:
        num = lambda col: f"TRY_CAST(m.[{col}] AS FLOAT)" if col.upper() in mcols else "CAST(NULL AS FLOAT)"   # noqa: E731
        szc = "MAX(m.SZ)" if "SZ" in mcols else "NULL"
        pr = {"mc": mc, "g": gp, "c": c, **({"r": rdc} if rdc else {})}
        for v, s, q, stk, pend, pk in conn.execute(text(f"""
            SELECT m.ARTICLE_NUMBER, {szc}, SUM(CASE WHEN {num('FNL_Q')} > 0 THEN {num('FNL_Q')} ELSE 0 END),
                   SUM({num('STK_QTY')}), SUM({num('PEND_QTY')}), MAX({num('PAK_SZ')})
            FROM [{MSA_TABLE}] m WITH (NOLOCK)
            WHERE m.MAJ_CAT = :mc AND m.GEN_ART_NUMBER = :g AND m.CLR = :c{' AND m.RDC = :r' if rdc else ''}
            GROUP BY m.ARTICLE_NUMBER"""), pr).fetchall():
            x = var(v, s)
            x["NOW"] += float(q or 0)
            x["STK_NOW"] += float(stk or 0)
            x["PEND_NOW"] += float(pend or 0)
            x["PAK_SZ"] = x["PAK_SZ"] or pk
    # the size plan as allocation reads it: the store's own curve, CO only without one
    plan = plan_table(conn, SIZE_COL)
    curve: Dict[str, float] = {}
    co: Dict[str, float] = {}
    if plan:
        own: Dict[str, Dict[str, float]] = {}
        for s_, z, cont in conn.execute(text(f"""
            SELECT UPPER(LTRIM(RTRIM(ST_CD))), {_val_sql(plan[1])}, TRY_CAST(CONT AS FLOAT)
            FROM [{plan[0]}] WITH (NOLOCK) WHERE MAJ_CAT = :mc"""), {"mc": mc}).fetchall():
            own.setdefault(s_, {})[z] = float(cont or 0)
        co = own.pop(CO, {})
        for w in stores_in:
            for z, cont in (own.get(w) or co).items():
                curve[z] = curve.get(z, 0.0) + cont
        curve = {z: q / max(len(stores_in), 1) for z, q in curve.items()}    # one store, or the average
    out = []
    for x in rows.values():
        codes = sorted(({"CODE": k["CODE"], "STORES": len(k["stores"]), "QTY": round(k["QTY"])} for k in x.pop("codes").values()),
                       key=lambda k: (-k["QTY"], -k["STORES"], k["CODE"]))
        pool, end, cr = x.pop("pool"), x.pop("end"), x.pop("cont_run")
        zk = need._val(x["SZ"])
        x.update(STORES=len(x.pop("stores")), POOL=round(sum(pool.values())) if pool else None,
                 END=round(sum(end.values())) if end else None,
                 TURN=round(x["TURN"]) if x["TURN"] is not None else None,
                 CONT_RUN=sum(cr) / len(cr) if cr else None, PLAN_CONT=curve.get(zk, 0.0) if plan else None,
                 CO_CONT=co.get(zk) if plan else None,
                 CODE=codes[0]["CODE"] if codes else ("SZ_NOT_IN_RUN" if x["NOW"] > 0 else "NO_STOCK_SIZE"), REASONS=codes,
                 IS_VALUE=spec.get("ROLE") == "Size" and zk == val)
        for f in ("OPT_MBQ", "SZ_MBQ", "SZ_STK", "REQ", "SENT", "HELD", "NOW", "STK_NOW", "PEND_NOW"):
            x[f] = round(x[f])
        x["NOTE"] = size_note(x, bool(st))
        out.append(x)
    out.sort(key=lambda x: (_sz_key(x["SZ"]), x["VAR_ART"]))
    return {"grid": spec["GRID"], "maj_cat": mc, "value": val, "rdc": d["rdc"], "gen_art": g, "clr": c,
            "store": st, "stores": len(stores_in), "run": d["run"], "msa": msa_now(conn, run), "sizes": out}


_SZ_ORDER = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "4XL", "5XL", "6XL"]


def _sz_key(s) -> tuple:
    """Sizes in wearing order: numbers by value, letters S … 6XL, the rest by name."""
    t = str(s or "").strip().upper()
    try:
        return (0, float(t.split("-")[0].rstrip("YM")), t)
    except ValueError:
        return (1, _SZ_ORDER.index(t), t) if t in _SZ_ORDER else (2, 0, t)


def why_store(need_q: float, mj_need: Optional[float], value_stock: float, run_row: Optional[Dict[str, Any]],
              sent_counts: bool = True) -> Tuple[Optional[str], Optional[str], float]:
    """(code, stage, qty) — why a store's need in a value was not sent; first match:
      SENT_LAST_RUN   the run sent / held at least the need (it ran after the grid was
                      built, so the stock here does not hold it yet — sent_counts)
      <run code>      the run's reason that held back the most need (allocator
                      SKIP_REASON or listing ELIG / LISTED_REASON)
      NO_RDC_STOCK    the value has no RDC stock now
      MJ_NO_NEED      the MAJ_CAT needs nothing at the store (MJ grid)
      NOT_IN_RUN      no option of the value for the store in the run
      NO_OPTION_WITH_STOCK  in the run, but nothing with RDC stock was held back
    (None, None, 0) when the store needs nothing."""
    if need_q <= 0:
        return None, None, 0.0
    r = run_row or {}
    sent = float(r.get("SHIP", 0)) + float(r.get("HOLD", 0))
    if sent_counts and sent > 0 and sent >= need_q:
        return "SENT_LAST_RUN", "RUN", sent
    if r.get("reasons"):
        code, x = max(r["reasons"].items(), key=lambda kv: (kv[1]["QTY"], kv[0]))
        return code, x["STAGE"], x["QTY"]
    if value_stock <= 0:
        return "NO_RDC_STOCK", "STOCK", need_q
    if mj_need is not None and mj_need <= 0:
        return "MJ_NO_NEED", "STORE", need_q
    if not r.get("ALLOC_OPTS") and not r.get("LIST_OPTS"):
        return "NOT_IN_RUN", "RUN", need_q
    return "NO_OPTION_WITH_STOCK", "RUN", need_q


def why(conn, grid: str, maj_cat: str, value: str, rdc: Optional[str] = None,
        store_rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Every store of a MAJ_CAT × value that needs stock: what the last run sent and
    why the rest was not sent, plus the reasons summed over those stores."""
    spec = _spec(conn, grid)
    mc, val = str(maj_cat).strip().upper(), need._val(value)
    rdc = (str(rdc).strip().upper() or None) if rdc else None
    rows = store_rows if store_rows is not None else stores(conn, grid, mc, val, rdc)["rows"]
    by = _data(conn, spec)["msa"].get((mc, val), {})
    value_stock = float((by.get(rdc) if rdc else sum(by.values())) or 0)
    info, sent_counts = None, True
    run, per = _run_per(conn, spec, mc, val)
    if per or (run and (run.get("listing") or run.get("alloc"))):
        # a run that started before the grid was built is already in its stock (pending allocation)
        sent_counts = str(run.get("STARTED_AT") or "")[:16] >= str(spec.get("BUILT_AT") or "")[:16]
        info = {k: run.get(k) for k in ("SESSION_ID", "STARTED_AT", "COMPLETED_AT", "RDC_MODE", "SOURCE", "SETTINGS")}
        info["AFTER_GRID"] = sent_counts
    out = []
    for s in rows:
        code, stage, q = why_store(float(s.get("NEED") or 0), s.get("MJ_NEED"), value_stock,
                                   per.get(str(s["ST_CD"])), sent_counts)
        if not code:
            continue
        r = per.get(str(s["ST_CD"]), {})
        others = sorted(({"CODE": c, "STAGE": x["STAGE"], "QTY": round(x["QTY"]), "OPTS": x["OPTS"]}
                         for c, x in r.get("reasons", {}).items()), key=lambda x: -x["QTY"])
        out.append({"ST_CD": s["ST_CD"], "NEED": s["NEED"], "SHIP": round(r.get("SHIP", 0)), "HOLD": round(r.get("HOLD", 0)),
                    "ALLOC_OPTS": r.get("ALLOC_OPTS", 0), "LIST_OPTS": r.get("LIST_OPTS", 0), "LISTED": r.get("LISTED", 0),
                    "WHY": code, "WHY_STAGE": stage, "WHY_QTY": round(q), "REASONS": others})
    return {"grid": spec["GRID"], "maj_cat": mc, "value": val, "rdc": rdc, "run": info, "own": WHY_OWN,
            "value_stock": round(value_stock), "rows": out, "summary": why_summary(out), "held": why_held(out)}


def why_held(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every rule of the run over the stores with need — not only each store's main
    one: stores it held back, option requirement held (QTY) and store × options."""
    held: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        for x in r.get("REASONS") or []:
            b = held.setdefault(x["CODE"], {"CODE": x["CODE"], "STAGE": x["STAGE"], "STORES": 0, "QTY": 0, "OPTS": 0})
            b["STORES"] += 1
            b["QTY"] += x["QTY"]
            b["OPTS"] += x["OPTS"]
    return sorted(held.values(), key=lambda b: (-b["QTY"], -b["STORES"], b["CODE"]))


def why_summary(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Stores and need per reason, most stores first."""
    summ: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        b = summ.setdefault(r["WHY"], {"WHY": r["WHY"], "STAGE": r["WHY_STAGE"], "STORES": 0, "NEED": 0})
        b["STORES"] += 1
        b["NEED"] += r["NEED"]
    return sorted(summ.values(), key=lambda b: (-b["STORES"], -b["NEED"], b["WHY"]))
