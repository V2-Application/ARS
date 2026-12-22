"""
Reports › MSA Option Status — every option with MSA stock, company level (every RDC
together): its RDC stock and sizes now, and what a Listing & Alloc run did with it
in the stores — OPT_STATUS after allocation, requirement, dispatched, requirement
not dispatched and why. Read-only; no tables of its own.

Option = MAJ_CAT × GEN_ART_NUMBER × CLR.
Rows = options with RDC stock in the stock source (Σ STK_QTY or FNL_Q over every RDC and
FRESH / GRT > 0) plus options the run read with free stock (listing MSA_FNL_Q > 0).

RDC STOCK — of the run by default (stock_source): the run's own MSA snapshot, i.e. the
MSA it read (ARS_MSA_TOTAL_HISTORY / _PARKED by SESSION_ID); with live, the latest MSA
(ARS_MSA_TOTAL, latest sequence — its pending is re-synced from the ledger after every
approve / DO while its stock stays at the MSA's stock date, so it moves apart from the run)
  STK / PEND / HOLD / FREE   Σ STK_QTY / PEND_QTY / HOLD_QTY / FNL_Q > 0 over every RDC;
                             FREE = what the run could allocate (FREE_BY = per RDC)
            PEND counts only MSA rows (variant × RDC × type) that hold stock (STK_QTY > 0):
            pending on a row with no stock cannot hold any stock back
  PEND_NO_STK  pending on MSA rows with no stock (STK_QTY ≤ 0 / blank), shown apart
            (Σ PEND_QTY = PEND + PEND_NO_STK; STK − PEND − HOLD = FREE except where a
            row's pending is above its stock — FNL_Q stops at 0)
  SZ_FREE   free sizes: sizes with free stock (Σ FNL_Q of the size over every RDC > 0)
  SZ        sizes of the option (option_sizes): the MAJ_CAT's planned sizes — the company
            CONT % plan (Master_CONT_SZ, ST_CD 'CO', CONT > 0; A / NA left out) — plus
            every free size that is not planned (5 planned + 1 more with stock = 6).
            An option whose sizes are only A / NA is a one-size option (its own sizes) — and so
            is one with free stock in an A / NA size, or whose only stock is A / NA: an A / NA
            article is the whole option in one, so 1 / 1, COMPLETE, FREE SZ CONT 100 % (user
            2026-11-10; real sizes with free stock beside it are listed in SZ_ROWS, not counted);
            a MAJ_CAT with no company plan keeps the option's MSA sizes (every variant
            the MSA holds, zero-stock ones as placeholders). SZ_BASIS says which.
  SZ_PLAN   planned sizes of the MAJ_CAT · SZ_OFF_PLAN free sizes not in the plan
  SZ_FREE_CONT  the plan CONT % the free sizes cover: Σ company CONT of the free planned sizes
            × 100 (FREE SZ 4 / 5 → the 4 free sizes' CONT; a free size not in the plan adds 0).
            SZ_PLAN_CONT = Σ CONT of every planned size (100 % for 299 of 301 MAJ_CATs).
            One-size option: 100 % when free, else 0. No company plan (SZ_BASIS MSA): blank.
  SZ_MISS_CONT  the planned CONT % of the sizes with no free stock = SZ_PLAN_CONT − SZ_FREE_CONT
            (0 when every planned size is free; one-size: 100 when not free; no plan: blank)
  SZ_ROWS   size by size for the hover: [size, plan CONT % (None = not planned / no plan), free qty,
            RDC stock], in wearing order — planned sizes and free sizes not planned
  SZ_STK    sizes with any RDC stock (Σ STK_QTY > 0)
  SIZE_SET  COMPLETE = every size free · BROKEN = some sizes free · NO_FREE = none
  SZ_MISSING the sizes with no free stock (BROKEN only; a planned size the option has
            no article in counts too)

THE RUN (its listing: one row per store × option; its allocator rows per size)
  MSA_RUN / MSA_LEFT  free RDC stock the run read (MSA_FNL_Q) / left at the run end = MSA_RUN − all
            it sent. An 'All RDCs' run pools the RDCs and every row carries the national pool →
            counted once; an Own / Cross run → once per RDC, summed. (The listing's MSA_FNL_Q_REM
            is not kept up to date with every store's draw — CLN_TOILET CLEANER 1240061685:
            81,771 on the listing vs 81,231 on the allocator rows = 81,831 − 600 sent.)
  VAR_RUN / VAR_FNL_RUN  sizes / sizes with stock the run saw (VAR_COUNT / VAR_FNL_COUNT)
  RUN_STORES every store row of the run for the option (one per store × option)
  STORES    listed stores = rows whose store has a display planned for the MAJ_CAT (MJ_DISP_Q > 0).
            A store with no display is NOT counted as listed: the listing marks it NO_DISPLAY and
            the allocator never sends there. Every figure below counts listed stores only.
  NO_DISP_STORES / NO_DISP_STK / NO_DISP_STK_STORES / NO_DISP_SENT   the stores with no display:
            how many, their stock of the option (STK_TTL) — stock not aligned with a display —,
            how many hold some, and anything sent there (should be 0)
  OT_<t>    stores by OPT_TYPE (before allocation): RL TBC TBL MIX L (+ OT_OTHER, OT_TOTAL = STORES)
  SS_<s>    listed stores by the store's own status at the run (the listing row's ST_STATUS, from the
            store master): OLD NEW UPC; SS_OTHER = blank / anything else; SS_TOTAL = STORES
  SSB / SSP / SSR  the store figures by store status, for the page's Store status pick (it adds up
            the statuses picked and works the row's derived figures out again): SSB = the one
            bucket when every store row of the option is in it; else SSP = {bucket: [SS_FIELDS
            values]} and SSR = {bucket: [[code, stage, stores, qty]]} (the reasons). The report's
            ss_fields names SS_FIELDS. Stock, sizes and the run's pool (MSA_RUN / MSA_LEFT) stay
            the option's.
  OS_<s>    stores by OPT_STATUS (after allocation, listing Part 8.5): NL RL WRL UNQ MIX L
            (an old snapshot's 'TBL' status is UNQ; anything else → OS_OTHER; OS_TOTAL = STORES)
  REQ       Σ requirement over the run's I_ROD rounds (OPT_REQ_ROD, else OPT_REQ; > 0 only)
  REQ_STORES / NO_REQ_STORES  listed stores with / without requirement
  SHIP / HOLD_RUN / SENT  Σ ALLOC_QTY / HOLD_QTY / both; SENT_STORES got something
  ALC_Q     what the run allocated out of the RDC stock: Σ ALLOC_QTY of every store row (listed
            and no display; NO_DISP_SHIP = the no-display part, should be 0). Held qty (HOLD_RUN) is
            not in it. Shown in the RDC stock band next to FREE.
  FREE_AFT  free stock after the run (user 2026-11-20: FREE is before allocation; show after too):
            MAX(FREE − ALC_Q − HELD_ALL, 0), HELD_ALL = Σ HOLD_QTY of every store row (a warehouse
            hold reserves pieces: listed HOLD_RUN + the no-display part). The run's own stock only —
            None with live stock (the latest MSA's pending already takes off an approved run). Stays
            the option's under the Store status pick, like the stock and the pool. Shown after ALC_Q.
  REQ_LEFT  Σ MAX(requirement − sent, 0): requirement not dispatched
  LEFT_STORES still short · NONE_STORES requirement and nothing sent · PART_STORES part
  IN_ALLOC  stores where the option reached the allocator (listed and eligible)
  ST_STK / ST_STK_STORES   Σ store stock of the option at the run (STK_TTL) / stores holding some
  STATUS    the option's dispatch, company level:
              NOT_IN_RUN  no listing row in the run (stock came after it, or never listed)
              NO_DISPLAY  in the run, but no store has a display planned for it
              NO_REQ      listed, no store needed it
              NOT_SENT    stores needed it, nothing sent
              PART_SENT   sent, requirement left in some stores
              ALL_SENT    every store's requirement sent
  WHY / WHY_STAGE / REASONS  why requirement was not dispatched. Per store × option
            with requirement left, first match:
              LISTING  never reached the allocator: ELIG_REASON (not eligible) else the
                       LISTED_REASON gates (msa_alloc_why._listing_bits)
              ALLOC    the allocator's SKIP_REASON with the most unmet size requirement
                       (msa_alloc_why.skip_apply: NO_POOL_MSA split into _UNSENT)
              RUN      OPT_NO_MSA (no stock at the run) / OPT_NOT_SENT (no rule recorded:
                       pack rounding, a part fill)
            REASONS = [{CODE, STAGE, STORES, QTY}] (QTY = requirement left), most QTY first;
            WHY = the first.

Drills (one option): stores() — its listing rows with the run's reason per store;
sizes() — its variants: stock now by RDC, the run's pool, requirement, sent, held and
reasons over the stores (or one store's size rows with st_cd).

Reads: latest run = its working tables while they still hold it (their SHIP_QTY total
= the session's SHIP_QTY_TOTAL), else HISTORY / PARKED by SESSION_ID (heaps with only a
SESSION_ID index: a whole run ≈ 45 s, one option ≈ 35 s — cached). The four reads (MSA
by option, MSA by size, listing, reasons) run side by side on their own connections, so a
read takes as long as the slowest (the reasons, ≈ 20 s on the 10 GB working listing). The
report is cached per run × stock source × MSA sequence for TTL seconds (MSA approve deltas
change ARS_MSA_TOTAL in place without a new sequence) — in memory and as a file under
backend/cache/msa_option_status (the newest DISK_KEEP), so a restarted server answers from
the file at once; older than TTL → served, read again in the background. Where the run's
rows sit (working tables or history) is not part of the key: it is the same run.
Warm-up (servers with SCHEDULERS_ENABLED): a watcher reads the latest run as soon as it
appears (one-row check every WARM_EVERY s), so the first person to open it does not wait.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text
from sqlalchemy.pool import QueuePool

from app.core.ist_time import now_ist
from app.services import grid_hierarchy_report as ghr
from app.services import msa_alloc_review as mar
from app.services import msa_alloc_why as maw

SESSIONS = "ARS_LISTING_SESSIONS"
LIST_WORK, ALLOC_WORK = "ARS_LISTING_WORKING", "ARS_ALLOC_WORKING"
MSA_TABLE = "ARS_MSA_TOTAL"
MSA_SEQ_TABLE = "MSA_Calculation_Sequence"
MASTER_VIEW = "vw_master_product"
PLAN_TABLE = "Master_CONT_SZ"   # size CONT % plan: store rows and the company row (ST_CD 'CO')
SZ_FULL = ("A", "NA")           # not a real size: a one-size option
RUNS_SHOWN = 5
TTL = 1800                   # report cache (s): older → served, read again in the background
RUN_TTL = 60                 # where the latest run lives (s)
CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "msa_option_status"   # backend/cache/…
DISK_KEEP = 8                # report files kept (newest)
ROWS_V = 9                   # row layout of the report files: raise when a row gains / changes a field (2: SZ_FREE_CONT, 3: ALC_Q, 4: SZ_ROWS / SZ_MISS_CONT, 5: SS_*, 6: SSB / SSP / SSR, 7: A / NA free = one size, 8: OS_* worked out when the run kept no OPT_STATUS, 9: FREE_AFT / HELD_ALL)
WARM_EVERY = 120             # s between the warm-up watcher's checks for a new run
OPT_TYPES = ("RL", "TBC", "TBL", "MIX", "L")
OPT_STATUSES = ("NL", "RL", "WRL", "UNQ", "MIX", "L")
ST_STATUSES = ("OLD", "NEW", "UPC")   # the store's status (ST_STATUS, store master → listing row); the rest → SS_OTHER
SS_BUCKETS = (*ST_STATUSES, "OTHER")
# the store figures of a row, kept per store status bucket (SSP) so the page can add up the statuses picked
SS_INT = ("RUN_STORES", "STORES", "NO_DISP_STORES", "NO_DISP_STK_STORES", "ST_STK_STORES", "REQ_STORES", "SENT_STORES",
          "LEFT_STORES", "NONE_STORES", "IN_ALLOC", *(f"OT_{t}" for t in OPT_TYPES), *(f"OS_{s}" for s in OPT_STATUSES))
SS_FLT = ("REQ", "SHIP", "HOLD_RUN", "REQ_LEFT", "ST_STK", "NO_DISP_STK", "NO_DISP_SENT", "ALC_Q", "NO_DISP_SHIP")
SS_FIELDS = SS_INT + SS_FLT
STATUS_ORDER = ("NOT_SENT", "PART_SENT", "ALL_SENT", "NO_REQ", "NO_DISPLAY", "NOT_IN_RUN")
SIZE_SETS = ("COMPLETE", "BROKEN", "NO_FREE")
POOLED_MODES = ("all",)      # an 'All RDCs' run always pools (listing.py)


# ── small helpers ───────────────────────────────────────────────────────────
def _table(conn, name: str) -> Optional[str]:
    row = conn.execute(text("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = :t"),
                       {"t": name}).first()
    return row[0] if row else None


def _cols(conn, table: str) -> set:
    return {r[0].upper() for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"), {"t": table}).fetchall()}


def _f(v) -> float:
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _s(v) -> Optional[str]:
    if v is None:
        return None
    t = str(v).strip()
    return t or None


_SZ_ORDER = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL", "4XL", "5XL", "6XL"]


def _ssb(v) -> str:
    """A store status bucket from the SQL (SSB) — OLD / NEW / UPC, else OTHER."""
    s = str(v or "").strip().upper()
    return s if s in ST_STATUSES else "OTHER"


def sz_key(s) -> tuple:
    """Sizes in wearing order: numbers by value, letters XXS … 6XL, the rest by name."""
    t = str(s or "").strip().upper()
    try:
        return (0, float(t.split("-")[0].rstrip("YM")), t)
    except ValueError:
        return (1, _SZ_ORDER.index(t), t) if t in _SZ_ORDER else (2, 0, t)


def opt_status_key(v) -> str:
    """OPT_STATUS as stored → one of OPT_STATUSES or OTHER (old snapshots wrote 'TBL' for UNQ)."""
    t = (str(v).strip().upper() if v is not None else "")
    if t == "TBL":
        return "UNQ"
    return t if t in OPT_STATUSES else "OTHER"


OS_THR, OS_ACS = 0.6, 18.0      # the listing's defaults: stock_threshold_pct, default_acs_d
_os_settings: Dict[str, Tuple[float, float]] = {}


def run_os_settings(conn, session_id: Optional[str]) -> Tuple[float, float]:
    """(threshold, default ACS_D) the run classified OPT_STATUS with (Listing Part 8.5):
    stock_threshold_pct / default_acs_d of the run's request (ARS_LISTING_SESSIONS.REQUEST_JSON),
    else the listing defaults 0.6 / 18."""
    sid = str(session_id or "")
    if sid in _os_settings:
        return _os_settings[sid]
    thr, acs = OS_THR, OS_ACS
    try:
        r = conn.execute(text(f"""
            SELECT TRY_CAST(JSON_VALUE(REQUEST_JSON, '$.stock_threshold_pct') AS FLOAT),
                   TRY_CAST(JSON_VALUE(REQUEST_JSON, '$.default_acs_d') AS FLOAT)
            FROM [{SESSIONS}] WITH (NOLOCK) WHERE SESSION_ID = :s"""), {"s": sid}).first()
        if r:
            thr = float(r[0]) if r[0] else OS_THR          # the listing: req.stock_threshold_pct or 0.6
            acs = float(r[1]) if r[1] else OS_ACS
    except Exception:
        pass          # no REQUEST_JSON (older table) → defaults
    _os_settings[sid] = (thr, acs)
    return thr, acs


def opt_status_expr(lcols: set, thr: float = OS_THR, acs: float = OS_ACS) -> str:
    """OPT_STATUS after allocation of listing row L, one of OPT_STATUSES (NULL when it can't be told).
    The listing stamps it in Part 8.5. Up to 2026-12-02 Part 8.4 had already kept the run's rows in
    ARS_LISTING_WORKING_HISTORY / _PARKED, so those kept runs have none (FSD R-02); since
    business rule LST_STATUS_BEFORE_PARK (on by default) parking comes after the stamp. The stamped value
    is used when there is one ('TBL' of old runs = UNQ); else it is worked out from the row by the
    same rule, first match, on the stock after allocation (STK_TTL + ALLOC_QTY) against
    g = thr × ACS_D (acs when ACS_D is 0 / blank):
      OPT_TYPE L → L · MIX → MIX · RL nothing sent → WRL · TBL nothing sent → UNQ ·
      stock after < g → MIX · TBL → NL · TBC / RL → RL · else sent → RL, not sent → L"""
    stored = None
    if "OPT_STATUS" in lcols:
        s = "UPPER(LTRIM(RTRIM(CAST(L.OPT_STATUS AS NVARCHAR(20)))))"
        keys = ", ".join(f"N'{x}'" for x in OPT_STATUSES)
        stored = f"CASE WHEN {s} = N'TBL' THEN N'UNQ' WHEN {s} IN ({keys}) THEN {s} END"
    if not {"OPT_TYPE", "ALLOC_QTY"} <= lcols:
        return stored or "CAST(NULL AS NVARCHAR(10))"
    ot = "UPPER(LTRIM(RTRIM(CAST(L.OPT_TYPE AS NVARCHAR(20)))))"
    ship = "ISNULL(CAST(L.ALLOC_QTY AS FLOAT), 0)"
    stk = "ISNULL(CAST(L.STK_TTL AS FLOAT), 0)" if "STK_TTL" in lcols else "0.0"
    acs_d = f"ISNULL(NULLIF(CAST(L.ACS_D AS FLOAT), 0), {float(acs)!r})" if "ACS_D" in lcols else repr(float(acs))
    rule = (f"CASE WHEN {ot} = N'L' THEN N'L' WHEN {ot} = N'MIX' THEN N'MIX' "
            f"WHEN {ot} = N'RL' AND {ship} = 0 THEN N'WRL' WHEN {ot} = N'TBL' AND {ship} = 0 THEN N'UNQ' "
            f"WHEN {stk} + {ship} < {float(thr)!r} * {acs_d} THEN N'MIX' "
            f"WHEN {ot} = N'TBL' THEN N'NL' WHEN {ot} IN (N'TBC', N'RL') THEN N'RL' "
            f"WHEN {ship} > 0 THEN N'RL' ELSE N'L' END")
    return f"COALESCE({stored}, {rule})" if stored else rule


def os_rule(run: Optional[Dict[str, Any]], lcols: set, thr: float, acs: float) -> Dict[str, Any]:
    """How the report got OPT_STATUS, for the screen: LISTING = the listing's own stamp (the working
    table while it holds the run; a row without one is worked out), RULE = worked out (kept runs)."""
    stamped = bool(run) and run.get("SOURCE") == "WORKING" and "OPT_STATUS" in lcols
    return {"BASIS": "LISTING" if stamped else "RULE", "THR": thr, "ACS": acs}


def dispatch_status(stores: int, req: float, sent: float, req_left: float, run_stores: Optional[int] = None) -> str:
    """The option's dispatch, company level (see the module doc). stores = listed stores (display
    planned); run_stores = every store row of the run (None = the same)."""
    if not (stores if run_stores is None else run_stores):
        return "NOT_IN_RUN"
    if not stores:
        return "NO_DISPLAY"
    if req <= 0:
        return "NO_REQ"
    if sent <= 0:
        return "NOT_SENT"
    return "PART_SENT" if req_left >= 0.5 else "ALL_SENT"


def sz_norm(s) -> str:
    return str(s).strip().upper() if s is not None and str(s).strip() else "(BLANK)"


def option_sizes(by: Dict[str, Tuple[float, float]], plan: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """An option's sizes (see the module doc). by = {size: (STK, FNL_Q > 0)} of the option over
    every RDC; plan = the MAJ_CAT's company plan {size: CONT}."""
    free = {z for z, (_, f) in by.items() if f > 0}
    real = {z for z in by if z not in SZ_FULL}
    plan_real = {z for z, c in (plan or {}).items() if c > 0 and z not in SZ_FULL}
    # an A / NA article is the whole option in one (every size): free stock in it, or the only stock
    # of the option in it, makes a one-size option — 1 / 1, complete, 100 % (user, 2026-11-10: "a/na sz
    # stock and not in planned sz → 1/1, full, 100 %"); real sizes with free stock still show in the rows
    full = {z for z in by if z in SZ_FULL}
    full_free = full & free
    full_stk = {z for z in full if by[z][0] > 0}
    real_stk = {z for z in real if by[z][0] > 0 or by[z][1] > 0}
    extra: set = set()
    if full_free or (full_stk and not real_stk):
        base, basis = (full_free or full_stk), "ONE_SIZE"
        extra = free - base                     # shown in the rows, not counted
        free = free & base
    elif plan_real and real:
        base, basis = plan_real, "PLAN"
    else:
        base, basis = set(by), ("ONE_SIZE" if by and not real else "MSA")
    sizes = base | free
    missing = sorted(sizes - free, key=sz_key)
    off = sorted(free - base, key=sz_key) if basis == "PLAN" else []
    # the plan CONT % the free sizes cover (4 free of 5 planned → Σ CONT of those 4); a free size not
    # in the plan adds nothing; a one-size option is 100 % when free; no company plan → None
    if basis == "PLAN":
        free_cont = round(sum(plan[z] for z in free if z in plan_real) * 100, 2)
        plan_cont = round(sum(plan[z] for z in plan_real) * 100, 2)
    elif basis == "ONE_SIZE":
        free_cont, plan_cont = (100.0 if free else 0.0), 100.0
    else:
        free_cont = plan_cont = None
    # the planned CONT % of the sizes with no free stock (plan − free; 0 when every planned size is free)
    miss_cont = None if free_cont is None else round(max(plan_cont - free_cont, 0.0), 2)
    # size by size for the hover: [size, plan CONT % (None = not planned / no plan), free qty, RDC stock]
    rows = [[z, round(plan[z] * 100, 2) if basis == "PLAN" and z in plan_real else None,
             round(by.get(z, (0.0, 0.0))[1]), round(by.get(z, (0.0, 0.0))[0])] for z in sorted(sizes, key=sz_key)]
    rows += [[z, None, round(by[z][1]), round(by[z][0])] for z in sorted(extra, key=sz_key)]
    return {"SZ": len(sizes), "SZ_FREE": len(free), "SZ_STK": sum(1 for s, _ in by.values() if s > 0),
            "SZ_PLAN": len(plan_real) if basis == "PLAN" else None, "SZ_OFF_PLAN": ", ".join(off) or None,
            "SZ_MISSING": ", ".join(missing) if 0 < len(free) < len(sizes) else None, "SZ_BASIS": basis,
            "SZ_FREE_CONT": free_cont, "SZ_PLAN_CONT": plan_cont, "SZ_MISS_CONT": miss_cont, "SZ_ROWS": rows}


def size_plan(conn, maj_cat: Optional[str] = None) -> Dict[str, Dict[str, float]]:
    """The company size plan {MAJ_CAT: {size: CONT}} — Master_CONT_SZ rows of ST_CD 'CO' with CONT > 0."""
    if not _table(conn, PLAN_TABLE):
        return {}
    out: Dict[str, Dict[str, float]] = {}
    one = " AND MAJ_CAT = :mc" if maj_cat else ""
    for mc, sz, c in conn.execute(text(f"""
            SELECT MAJ_CAT, SZ, MAX(TRY_CAST(CONT AS FLOAT)) FROM [{PLAN_TABLE}] WITH (NOLOCK)
            WHERE UPPER(LTRIM(RTRIM(ST_CD))) = 'CO'{one} GROUP BY MAJ_CAT, SZ"""), {"mc": maj_cat} if maj_cat else {}):
        if _f(c) > 0:
            d = out.setdefault(str(mc or "").strip().upper(), {})
            z = sz_norm(sz)
            d[z] = max(d.get(z, 0.0), _f(c))
    return out


def store_size_plan(conn, st_cd: str, maj_cat: str) -> Tuple[Dict[str, float], str]:
    """The size plan the allocator uses for one store × MAJ_CAT (rule_engine_new._stage_b_fill_cont,
    user 2026-11-04): the store's own Master_CONT_SZ rows when Σ CONT of its real sizes (A / NA left
    out) > 0 → ({size: CONT}, 'ST'), a size missing from it = 0; else the company plan → (…, 'CO').
    Sizes with CONT > 0 only, as size_plan."""
    mc = str(maj_cat or "").strip().upper()
    co = size_plan(conn, mc).get(mc, {})
    if not _table(conn, PLAN_TABLE) or not st_cd:
        return co, "CO"
    own: Dict[str, float] = {}
    for sz, c in conn.execute(text(f"""
            SELECT SZ, MAX(TRY_CAST(CONT AS FLOAT)) FROM [{PLAN_TABLE}] WITH (NOLOCK)
            WHERE MAJ_CAT = :mc AND UPPER(LTRIM(RTRIM(ST_CD))) = :st GROUP BY SZ"""),
            {"mc": mc, "st": str(st_cd).strip().upper()}):
        if _f(c) > 0:
            z = sz_norm(sz)
            own[z] = max(own.get(z, 0.0), _f(c))
    if sum(v for z, v in own.items() if z not in SZ_FULL) > 0:
        return own, "ST"
    return co, "CO"


def size_set(sz: int, sz_free: int) -> str:
    if not sz or sz_free <= 0:
        return "NO_FREE"
    return "COMPLETE" if sz_free >= sz else "BROKEN"


def store_why(req: float, sent: float, why_left: Optional[str], stage_left: Optional[str]) -> Tuple[str, str]:
    """(code, stage) for one store × option of the run: OPT_COVERED (no requirement),
    OPT_SENT (all sent), else the reason the requirement left was not sent (row_why_sql)."""
    if req <= 0:
        return ("OPT_COVERED", "RUN") if sent <= 0 else ("OPT_SENT", "RUN")
    if sent >= req - 1e-9:
        return "OPT_SENT", "RUN"
    return why_left or "OPT_NOT_SENT", stage_left or "RUN"


# Codes the allocator writes on the listing row's ALLOC_REMARKS when it stops an option
# before (or between) its size rows — the first one found names the reason.
REMARK_CODES = ("SKIP_STORE_BROKEN", "SKIP_PRI_BROKEN", "SKIP_MJ_EXHAUSTED", "SKIP_MSA_EXHAUSTED",
                "TBL_MJ_REQ_GATE_FAIL", "R07_SIZE_RATIO_LIVE", "REVALIDATION_SKIP", "MBQ_CAP", "MJ_REQ_CAP",
                "SEC_CAP_PRE", "PRIMARY_CAP_PRE", "SEC_CAP_MBQ_ZERO", "SEC_CAP_GRID_NULL", "SEC_CAP_NULL",
                "ALREADY_STOCKED", "SZ_SHARE_ROUNDED", "PAK_SZ_GATE", "SZ_NOT_DRAWN", "NO_POOL_MSA")
SEC_CAP_TEXT = "SKIPPED by sec-cap"


# ── runs ────────────────────────────────────────────────────────────────────
_run_cache: Dict[str, Any] = {"at": 0.0, "runs": None, "latest_src": None}
_run_lock = threading.Lock()


def runs(conn, limit: int = RUNS_SHOWN) -> List[Dict[str, Any]]:
    """The last successful Listing & Alloc runs, newest first."""
    if not _table(conn, SESSIONS):
        return []
    rows = conn.execute(text(f"""
        SELECT TOP (:n) SESSION_ID, STARTED_AT, COMPLETED_AT, RDC_MODE, SHIP_QTY_TOTAL
        FROM [{SESSIONS}] WITH (NOLOCK) WHERE STATUS = 'SUCCESS' ORDER BY STARTED_AT DESC"""), {"n": int(limit)}).mappings().all()
    return [{"SESSION_ID": r["SESSION_ID"], "STARTED_AT": ghr._fmt_at(r["STARTED_AT"]),
             "COMPLETED_AT": ghr._fmt_at(r["COMPLETED_AT"]), "RDC_MODE": str(r["RDC_MODE"] or "").lower(),
             "SHIP_QTY": _f(r["SHIP_QTY_TOTAL"])} for r in rows]


def _working_holds(conn, ship_total: float) -> bool:
    """The working tables still hold the run: their SHIP_QTY total is the session's."""
    if not (_table(conn, ALLOC_WORK) and _table(conn, LIST_WORK)):
        return False
    ship = conn.execute(text(f"SELECT SUM(CAST(ISNULL(SHIP_QTY, 0) AS FLOAT)) FROM [{ALLOC_WORK}] WITH (NOLOCK)")).scalar()
    return ship is not None and abs(float(ship) - ship_total) < 0.5


def resolve_run(conn, session_id: Optional[str] = None, refresh: bool = False) -> Optional[Dict[str, Any]]:
    """The run to report (None = the latest successful one) and where its rows are:
    {SESSION_ID, STARTED_AT, COMPLETED_AT, RDC_MODE, SHIP_QTY, POOLED, SOURCE,
    listing, alloc, where_l, where_a, params, LATEST}. No run at all → None;
    an unknown session or one whose rows are gone → ValueError."""
    with _run_lock:
        if refresh or _run_cache["runs"] is None or time.time() - _run_cache["at"] > RUN_TTL:
            rs = runs(conn)
            _run_cache.update(at=time.time(), runs=rs,
                              latest_src=("WORKING" if rs and _working_holds(conn, rs[0]["SHIP_QTY"]) else None))
        rs, latest_src = _run_cache["runs"], _run_cache["latest_src"]
    if not rs:
        return None
    sid = str(session_id).strip() if session_id else rs[0]["SESSION_ID"]
    base = next((r for r in rs if r["SESSION_ID"] == sid), None)
    if base is None:
        r = conn.execute(text(f"""
            SELECT SESSION_ID, STARTED_AT, COMPLETED_AT, RDC_MODE, SHIP_QTY_TOTAL, STATUS
            FROM [{SESSIONS}] WITH (NOLOCK) WHERE SESSION_ID = :s"""), {"s": sid}).mappings().first()
        if not r or str(r["STATUS"] or "").upper() != "SUCCESS":
            raise ValueError(f"Run {sid} is not a successful Listing & Alloc run")
        base = {"SESSION_ID": r["SESSION_ID"], "STARTED_AT": ghr._fmt_at(r["STARTED_AT"]),
                "COMPLETED_AT": ghr._fmt_at(r["COMPLETED_AT"]), "RDC_MODE": str(r["RDC_MODE"] or "").lower(),
                "SHIP_QTY": _f(r["SHIP_QTY_TOTAL"])}
    run = {**base, "POOLED": base["RDC_MODE"] in POOLED_MODES, "LATEST": sid == rs[0]["SESSION_ID"],
           "listing": None, "alloc": None, "SOURCE": None, "where_l": "1 = 0", "where_a": "1 = 0", "params": {}}
    if run["LATEST"] and latest_src == "WORKING":
        run.update(listing=LIST_WORK, alloc=ALLOC_WORK, SOURCE="WORKING", where_l="1 = 1", where_a="1 = 1")
        return run
    src = mar.resolve_sources(conn, sid)
    if not src.listing:
        raise ValueError(f"The rows of run {sid} are no longer kept (history is purged after 30 days)")
    run.update(listing=src.listing, alloc=src.alloc, SOURCE=src.rem_src or "HISTORY",
               where_l=src.where("L", "listing"), where_a=src.where("A", "alloc") if src.alloc else "1 = 0",
               params=src.bind())
    return run


def _seq_at(conn, seq) -> Optional[str]:
    if seq is None or not _table(conn, MSA_SEQ_TABLE):
        return None
    at = conn.execute(text(f"SELECT MAX(calculation_date) FROM [{MSA_SEQ_TABLE}] WITH (NOLOCK) WHERE sequence_id = :s"),
                      {"s": seq}).scalar()
    return ghr._fmt_at(at)[:16] if at else None


_snap_cache: Dict[str, Any] = {}
SNAP_TTL = 600


def stock_source(conn, run: Optional[Dict[str, Any]], live: bool = False) -> Dict[str, Any]:
    """Where RDC stock is read.
      RUN   (default) the run's own MSA snapshot — the MSA the run read, kept with it:
            ARS_MSA_TOTAL_HISTORY for an approved run, ARS_MSA_TOTAL_PARKED for a parked
            (or rejected) one, by SESSION_ID. Stock, pending, hold and free stock as they were
            when the run started.
      LIVE  (live = True, or no snapshot kept) the latest MSA: ARS_MSA_TOTAL, latest sequence.
            Its PEND_QTY / HOLD_QTY are re-synced from the ledgers as orders are approved and
            delivered, while STK_QTY stays at the MSA's stock date — so live free stock can
            differ from the run's by what moved since.
    → {BASIS, TABLE, WHERE (alias m), PARAMS, SEQ, AT, LABEL, NOTE}"""
    note = None
    if run and not live:
        sid = run["SESSION_ID"]
        hit = _snap_cache.get(sid)
        if hit is None or time.time() - hit["at"] > SNAP_TTL:
            table, status, label = mar._locate(conn, mar.MSA_HIST, mar.MSA_PARK, sid)
            src = None
            if table:
                where = "m.SESSION_ID = :msid" + (" AND m.PARK_STATUS = :mst" if status else "")
                params = {"msid": sid, **({"mst": status} if status else {})}
                seq = conn.execute(text(f"SELECT TOP 1 m.sequence_id FROM [{table}] m WITH (NOLOCK) WHERE {where}"),
                                   params).scalar()
                src = {"BASIS": "RUN", "TABLE": table, "WHERE": where, "PARAMS": params, "SEQ": seq,
                       "AT": _seq_at(conn, seq), "LABEL": label, "NOTE": None}
            hit = _snap_cache[sid] = {"at": time.time(), "src": src}
        if hit["src"]:
            return hit["src"]
        note = f"No MSA snapshot of run {sid} is kept any more — the latest MSA is shown instead"
    seq = msa_seq(conn) or {}
    return {"BASIS": "LIVE", "TABLE": MSA_TABLE, "WHERE": "m.sequence_id = :seq", "PARAMS": {"seq": seq.get("SEQ")},
            "SEQ": seq.get("SEQ"), "AT": seq.get("AT"), "LABEL": "LIVE", "NOTE": note}


def _public_stock(src: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not src:
        return None
    return {k: src.get(k) for k in ("BASIS", "TABLE", "SEQ", "AT", "LABEL", "NOTE")} | {
        "FILTER": filter_text(src["WHERE"], src["PARAMS"])}


def filter_text(where: str, params: Dict[str, Any]) -> str:
    """A WHERE as someone would type it to check the figures: parameters filled in, aliases off."""
    if not where or where.strip() == "1 = 1":
        return ""
    t = re.sub(r"\b[LAm]\.", "", where)
    for k, v in sorted(params.items(), key=lambda kv: -len(kv[0])):
        t = t.replace(f":{k}", f"'{v}'" if isinstance(v, str) else str(v))
    return t


def sources(run: Optional[Dict[str, Any]], src: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The tables the report read, with the filter that picks this run — to check any figure."""
    out = {}
    if run and run.get("listing"):
        out["LISTING"] = {"TABLE": run["listing"], "FILTER": filter_text(run["where_l"], run["params"]),
                          "NOTE": "the working table holds only this run" if run["SOURCE"] == "WORKING" else None}
    if run and run.get("alloc"):
        out["ALLOC"] = {"TABLE": run["alloc"], "FILTER": filter_text(run["where_a"], run["params"]),
                        "NOTE": "the working table holds only this run" if run["SOURCE"] == "WORKING" else None}
    if src:
        out["STOCK"] = {"TABLE": src["TABLE"], "FILTER": filter_text(src["WHERE"], src["PARAMS"]), "NOTE": src.get("NOTE")}
    out["PENDING_LEDGER"] = {"TABLE": "ARS_PEND_ALC", "FILTER": "IS_CLOSED = 0",
                             "NOTE": "open pending allocation now (PEND_QTY = ALLOC_QTY − DO_QTY), by COALESCE(NULLIF(SRC_RDC,''), RDC)"}
    return out


def msa_seq(conn) -> Optional[Dict[str, Any]]:
    """The MSA the report reads (latest sequence of ARS_MSA_TOTAL) and when it was worked out."""
    if not _table(conn, MSA_TABLE):
        return None
    seq = conn.execute(text(f"SELECT MAX(sequence_id) FROM [{MSA_TABLE}] WITH (NOLOCK)")).scalar()
    at = None
    if seq is not None and _table(conn, MSA_SEQ_TABLE):
        at = conn.execute(text(f"SELECT MAX(calculation_date) FROM [{MSA_SEQ_TABLE}] WITH (NOLOCK) WHERE sequence_id = :s"),
                          {"s": seq}).scalar()
    return {"SEQ": seq, "AT": ghr._fmt_at(at)[:16] if at else None}


# ── SQL ─────────────────────────────────────────────────────────────────────
def _req_expr(lcols: set) -> str:
    return maw._listing_bits(lcols)[2]


def _lc(lcols: set, c: str, t: str = "FLOAT", agg: Optional[str] = None, alias: str = "L") -> str:
    """A listing column (cast), or NULL when the snapshot lacks it."""
    if c.upper() not in lcols:
        return "NULL" if not agg else f"CAST(NULL AS {t})"
    e = f"CAST({alias}.[{c}] AS {t})"
    return f"{agg}({e})" if agg else e


def display_expr(lcols: set) -> str:
    """1 when the store has a display planned for the MAJ_CAT (MJ_DISP_Q > 0), else 0. A store with
    no display is not counted as listed for its options (the listing gives it NO_DISPLAY and the
    allocator never sends there). Older snapshots without MJ_DISP_Q count every store."""
    return "CASE WHEN ISNULL(CAST(L.MJ_DISP_Q AS FLOAT), 0) > 0 THEN 1 ELSE 0 END" if "MJ_DISP_Q" in lcols else "1"


def ss_bucket_expr(lcols: set) -> str:
    """The store's status at the run as one of SS_BUCKETS: the listing row's ST_STATUS (store
    master) when OLD / NEW / UPC, else OTHER (blank / anything else; no column → OTHER)."""
    if "ST_STATUS" not in lcols:
        return "N'OTHER'"
    s = "UPPER(LTRIM(RTRIM(CAST(L.ST_STATUS AS NVARCHAR(50)))))"
    return f"CASE WHEN {s} IN ({', '.join(f'N{x!r}' for x in ST_STATUSES)}) THEN {s} ELSE N'OTHER' END"


def option_sql(lcols: set, where_l: str, listing: str, thr: float = OS_THR, acs: float = OS_ACS) -> str:
    """Listing rows of the run, per option × the row's RDC × the store's status bucket (SSB).
    Every store figure counts listed stores only (x.d = 1: display planned); RUN_STORES /
    NO_DISP_* are the rest. OS_* count OPT_STATUS as opt_status_expr gives it (thr / acs: the run's)."""
    req = _req_expr(lcols)
    ot = ", ".join(f"SUM(CASE WHEN x.d = 1 AND UPPER(LTRIM(RTRIM(L.OPT_TYPE))) = '{t}' THEN 1 ELSE 0 END) AS OT_{t}"
                   for t in OPT_TYPES) if "OPT_TYPE" in lcols else ", ".join(f"0 AS OT_{t}" for t in OPT_TYPES)
    os_ = ", ".join(f"SUM(CASE WHEN x.d = 1 AND x.os = N'{s}' THEN 1 ELSE 0 END) AS OS_{s}" for s in OPT_STATUSES)
    in_alloc = ("CASE WHEN ISNULL(L.LISTED_FLAG, 0) = 1 AND ISNULL(L.ELIG_FLAG, 1) = 1 THEN 1 ELSE 0 END"
                if {"LISTED_FLAG", "ELIG_FLAG"} <= lcols else
                "CASE WHEN ISNULL(L.LISTED_FLAG, 0) = 1 THEN 1 ELSE 0 END" if "LISTED_FLAG" in lcols else "0")
    hold = "CAST(ISNULL(L.HOLD_QTY, 0) AS FLOAT)" if "HOLD_QTY" in lcols else "0.0"
    ship = "CAST(ISNULL(L.ALLOC_QTY, 0) AS FLOAT)" if "ALLOC_QTY" in lcols else "0.0"
    rdc = "ISNULL(L.RDC, N'')" if "RDC" in lcols else "N''"
    stk = f"CAST(ISNULL({_lc(lcols, 'STK_TTL')}, 0) AS FLOAT)"
    return f"""
        SELECT L.MAJ_CAT, L.GEN_ART_NUMBER, L.CLR, {rdc} AS RDC, x.ssb AS SSB, COUNT(*) AS RUN_STORES, SUM(x.d) AS STORES, {ot}, {os_},
               SUM(CASE WHEN x.d = 0 THEN 1 ELSE 0 END) AS NO_DISP_STORES,
               SUM(CASE WHEN x.d = 0 THEN x.stk ELSE 0 END) AS NO_DISP_STK,
               SUM(CASE WHEN x.d = 0 AND x.stk > 0 THEN 1 ELSE 0 END) AS NO_DISP_STK_STORES,
               SUM(CASE WHEN x.d = 0 THEN x.ship + x.hold ELSE 0 END) AS NO_DISP_SENT,
               SUM(CASE WHEN x.d = 1 AND x.req > 0 THEN 1 ELSE 0 END) AS REQ_STORES,
               SUM(CASE WHEN x.d = 1 THEN x.req ELSE 0 END) AS REQ,
               SUM(CASE WHEN x.d = 1 THEN x.ship ELSE 0 END) AS SHIP, SUM(CASE WHEN x.d = 1 THEN x.hold ELSE 0 END) AS HOLD_RUN,
               SUM(x.ship) AS ALC_Q, SUM(CASE WHEN x.d = 0 THEN x.ship ELSE 0 END) AS NO_DISP_SHIP,
               SUM(CASE WHEN x.d = 1 AND x.ship + x.hold > 0 THEN 1 ELSE 0 END) AS SENT_STORES,
               SUM(CASE WHEN x.d = 1 AND x.req > x.ship + x.hold THEN 1 ELSE 0 END) AS LEFT_STORES,
               SUM(CASE WHEN x.d = 1 AND x.req > 0 AND x.ship + x.hold <= 0 THEN 1 ELSE 0 END) AS NONE_STORES,
               SUM(CASE WHEN x.d = 1 AND x.req > x.ship + x.hold THEN x.req - x.ship - x.hold ELSE 0 END) AS REQ_LEFT,
               SUM(CASE WHEN x.d = 1 THEN x.ia ELSE 0 END) AS IN_ALLOC,
               SUM(CASE WHEN x.d = 1 THEN x.stk ELSE 0 END) AS ST_STK,
               SUM(CASE WHEN x.d = 1 AND x.stk > 0 THEN 1 ELSE 0 END) AS ST_STK_STORES,
               {_lc(lcols, 'MSA_FNL_Q', agg='MAX')} AS MSA_RUN, {_lc(lcols, 'MSA_FNL_Q_REM', agg='MIN')} AS MSA_LEFT,
               {_lc(lcols, 'VAR_COUNT', agg='MAX')} AS VAR_RUN, {_lc(lcols, 'VAR_FNL_COUNT', agg='MAX')} AS VAR_FNL_RUN,
               {_lc(lcols, 'GEN_ART_DESC', 'NVARCHAR(200)', 'MAX')} AS DESC_L, {_lc(lcols, 'SEG', 'NVARCHAR(20)', 'MAX')} AS SEG_L
        FROM [{listing}] L WITH (NOLOCK)
        CROSS APPLY (SELECT CASE WHEN {req} > 0 THEN {req} ELSE 0 END AS req, {ship} AS ship, {hold} AS hold,
                            {display_expr(lcols)} AS d, {stk} AS stk, {in_alloc} AS ia, {ss_bucket_expr(lcols)} AS ssb,
                            {opt_status_expr(lcols, thr, acs)} AS os) x
        WHERE {where_l}
        GROUP BY L.MAJ_CAT, L.GEN_ART_NUMBER, L.CLR, {rdc}, x.ssb"""


def _gate_sql(lcols: set) -> Tuple[str, str]:
    """(CROSS APPLY, CASE …) — the listing gate that kept a row from the allocator, else NULL."""
    apply, reason, _req, blocked = maw._listing_bits(lcols)
    return apply, f"CASE WHEN {blocked} THEN {reason} END"


def _alloc_top_cte(acols: set, alloc: str, where_a: str, extra: str = "") -> str:
    """CTEs `a`, `t`: per store × option the allocator's codes over its size rows and the one
    that names the reason (rn = 1): a real code with requirement not sent (most of it), then
    a real code on any row (e.g. a later I_ROD round stopped on an ALLOCATED row, a size whose
    share rounded to 0), then NO_REASON with requirement not sent, then NO_REASON."""
    return f"""
        a AS (
            SELECT A.WERKS, A.MAJ_CAT, A.GEN_ART_NUMBER, A.CLR, rs.code, COUNT(*) AS n,
                   SUM(CASE WHEN ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
                            THEN CAST(A.SZ_REQ AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT) ELSE 0 END) AS unmet
            FROM [{alloc}] A WITH (NOLOCK){maw.skip_apply(acols)}
            WHERE {where_a}{extra}
            GROUP BY A.WERKS, A.MAJ_CAT, A.GEN_ART_NUMBER, A.CLR, rs.code),
        t AS (
            SELECT WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR, code, unmet,
                   ROW_NUMBER() OVER (PARTITION BY WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR
                                      ORDER BY CASE WHEN code <> N'NO_REASON' AND unmet > 0 THEN 0
                                                    WHEN code <> N'NO_REASON' THEN 1 WHEN unmet > 0 THEN 2 ELSE 3 END,
                                               unmet DESC, n DESC, code) AS rn
            FROM a)"""


def _remark_apply(lcols: set, need: str) -> Tuple[str, str]:
    """(OUTER APPLY …, code expression) — the first REMARK_CODES code on the listing row's
    ALLOC_REMARKS (with its grid: 'SEC_CAP_MBQ_ZERO[MJ_FIT]' → 'SEC_CAP_MBQ_ZERO FIT'), or the
    grid of a 'SKIPPED by sec-cap | grid=MJ_X …' remark as SEC_CAP_PRE_MJ_X. Worked out only
    where `need` holds."""
    if "ALLOC_REMARKS" not in lcols:
        return "", "CAST(NULL AS NVARCHAR(200))"
    codes = ", ".join(f"(N'{c}')" for c in REMARK_CODES)
    apply = f"""
            OUTER APPLY (SELECT TOP 1 CHARINDEX(k.c, L.ALLOC_REMARKS) AS p FROM (VALUES {codes}) k(c)
                         WHERE {need} AND CHARINDEX(k.c, L.ALLOC_REMARKS) > 0 ORDER BY CHARINDEX(k.c, L.ALLOC_REMARKS)) rk0
            OUTER APPLY (SELECT SUBSTRING(L.ALLOC_REMARKS, rk0.p, 400) AS t,
                                PATINDEX(N'%[(,; []%', SUBSTRING(L.ALLOC_REMARKS, rk0.p, 400) + N' ') AS q
                         WHERE rk0.p IS NOT NULL) rk1
            OUTER APPLY (SELECT CHARINDEX(N'grid=', L.ALLOC_REMARKS) AS g
                         WHERE {need} AND rk0.p IS NULL AND L.ALLOC_REMARKS LIKE N'%{SEC_CAP_TEXT}%grid=%') rk2"""
    code = (f"CASE WHEN rk1.t IS NOT NULL THEN LEFT(rk1.t, rk1.q - 1)"
            f" + CASE WHEN SUBSTRING(rk1.t, rk1.q, 1) = N'[' THEN N' ' + REPLACE(SUBSTRING(rk1.t, rk1.q + 1,"
            f" CHARINDEX(N']', rk1.t + N']') - rk1.q - 1), N'MJ_', N'') ELSE N'' END"
            f" WHEN rk2.g > 0 THEN N'SEC_CAP_PRE_' + SUBSTRING(L.ALLOC_REMARKS, rk2.g + 5,"
            f" CHARINDEX(N' ', L.ALLOC_REMARKS + N' ', rk2.g + 5) - rk2.g - 5) END")
    return apply, code


def row_why_sql(lcols: set, acols: Optional[set], run: Dict[str, Any], extra_a: str = "") -> Dict[str, str]:
    """The pieces that give each listing row (alias L) the reason its requirement left was
    not sent — first match:
      LISTING  the listing gate (never reached the allocator)
      ALLOC    the allocator's code on its size rows (t, rn = 1; not NO_REASON)
      ALLOC    the code the allocator wrote on the listing row's ALLOC_REMARKS (option-level
               skips before any size row: SKIP_STORE_BROKEN, SKIP_PRI_BROKEN, sec-cap …)
      ALLOC    NO_REASON — size rows short with no rule (pack rounding, a part fill)
      RUN      OPT_TARGET_MET — the allocator sent every size its full target; the listing's
               requirement over I_ROD rounds was higher (size shares, rounding)
      RUN      OPT_NO_MSA (no RDC stock at the run) / OPT_NOT_SENT (nothing recorded)
    → {cte, from (after FROM listing L), why, stage}; cte ends with a comma or is empty."""
    apply, gate = _gate_sql(lcols)
    has_alloc = bool(acols) and bool(run.get("alloc"))
    msa = "L.MSA_FNL_Q" if "MSA_FNL_Q" in lcols else "NULL"
    if has_alloc:
        cte = _alloc_top_cte(acols, run["alloc"], run["where_a"], extra_a) + ","
        join = ("\n            LEFT JOIN t ON t.rn = 1 AND t.WERKS = L.WERKS AND t.MAJ_CAT = L.MAJ_CAT"
                " AND t.GEN_ART_NUMBER = L.GEN_ART_NUMBER AND t.CLR = L.CLR")
        real = "CASE WHEN t.code <> N'NO_REASON' THEN t.code END"
        noreason = "CASE WHEN t.code = N'NO_REASON' AND t.unmet > 0 THEN N'NO_REASON' END"
        met = "CASE WHEN t.WERKS IS NOT NULL THEN N'OPT_TARGET_MET' END"
        need = f"({gate}) IS NULL AND (t.code IS NULL OR t.code = N'NO_REASON')"
    else:
        cte, join = "", ""
        real = noreason = met = "CAST(NULL AS NVARCHAR(200))"
        need = f"({gate}) IS NULL"
    rapply, rcode = _remark_apply(lcols, need)
    why = (f"COALESCE({gate}, {real}, {rcode}, {noreason}, {met},"
           f" CASE WHEN ISNULL({msa}, 0) <= 0 THEN N'OPT_NO_MSA' ELSE N'OPT_NOT_SENT' END)")
    stage = (f"CASE WHEN ({gate}) IS NOT NULL THEN N'LISTING'"
             f" WHEN COALESCE({real}, {rcode}, {noreason}) IS NOT NULL THEN N'ALLOC' ELSE N'RUN' END")
    return {"cte": cte, "from": apply + join + rapply, "why": why, "stage": stage}


def reason_sql(lcols: set, acols: Optional[set], run: Dict[str, Any]) -> str:
    """Per option × store status bucket × reason: stores whose requirement was not (fully)
    dispatched and the requirement left (row_why_sql)."""
    req = _req_expr(lcols)
    w = row_why_sql(lcols, acols, run)
    ship = "CAST(ISNULL(L.ALLOC_QTY, 0) AS FLOAT)" if "ALLOC_QTY" in lcols else "0.0"
    hold = "CAST(ISNULL(L.HOLD_QTY, 0) AS FLOAT)" if "HOLD_QTY" in lcols else "0.0"
    return f"""
        WITH {w['cte']} l AS (
            SELECT L.MAJ_CAT, L.GEN_ART_NUMBER, L.CLR, x.ssb, x.req - x.sent AS left_q, {w['why']} AS why, {w['stage']} AS stage
            FROM [{run['listing']}] L WITH (NOLOCK)
            CROSS APPLY (SELECT CAST({req} AS FLOAT) AS req, {ship} + {hold} AS sent, {display_expr(lcols)} AS d,
                                {ss_bucket_expr(lcols)} AS ssb) x{w['from']}
            WHERE {run['where_l']} AND x.d = 1 AND x.req > 0 AND x.req > x.sent)
        SELECT MAJ_CAT, GEN_ART_NUMBER, CLR, ssb AS SSB, stage, why, COUNT(*) AS STORES, SUM(left_q) AS QTY
        FROM l GROUP BY MAJ_CAT, GEN_ART_NUMBER, CLR, ssb, stage, why"""


def _msa_num(mcols: set, c: str) -> str:
    return f"TRY_CAST(m.[{c}] AS FLOAT)" if c.upper() in mcols else "CAST(NULL AS FLOAT)"


def _msa_txt(mcols: set, c: str) -> str:
    return f"MAX(CAST(m.[{c}] AS NVARCHAR(200)))" if c.upper() in mcols else "CAST(NULL AS NVARCHAR(200))"


def _pend_cols(mcols: set) -> str:
    """Pending split row by row: on rows that hold stock (PEND) and on rows with none (PEND_NO_STK)."""
    stk, pend = _msa_num(mcols, "STK_QTY"), _msa_num(mcols, "PEND_QTY")
    return (f"SUM(CASE WHEN {stk} > 0 THEN ISNULL({pend}, 0) ELSE 0 END) AS PEND, "
            f"SUM(CASE WHEN {stk} > 0 THEN 0 ELSE ISNULL({pend}, 0) END) AS PEND_NO_STK")


def msa_option_sql(mcols: set, src: Dict[str, Any]) -> str:
    fnl = _msa_num(mcols, "FNL_Q")
    return f"""
        SELECT m.MAJ_CAT, m.GEN_ART_NUMBER, m.CLR, ISNULL(m.RDC, N'') AS RDC,
               SUM(ISNULL({_msa_num(mcols, 'STK_QTY')}, 0)) AS STK, {_pend_cols(mcols)},
               SUM(ISNULL({_msa_num(mcols, 'HOLD_QTY')}, 0)) AS HOLD, SUM(CASE WHEN {fnl} > 0 THEN {fnl} ELSE 0 END) AS FREE,
               {_msa_txt(mcols, 'SEG')} AS SEG, {_msa_txt(mcols, 'DIV')} AS DIV, {_msa_txt(mcols, 'SUB_DIV')} AS SUB_DIV,
               {_msa_txt(mcols, 'GEN_ART_DESC')} AS DESCR, MAX({_msa_num(mcols, 'MRP')}) AS MRP,
               {_msa_txt(mcols, 'RNG_SEG')} AS RNG_SEG, {_msa_txt(mcols, 'FAB')} AS FAB,
               {_msa_txt(mcols, 'M_VND_NM')} AS VENDOR, {_msa_txt(mcols, 'SSN')} AS SSN
        FROM [{src['TABLE']}] m WITH (NOLOCK)
        WHERE {src['WHERE']}
        GROUP BY m.MAJ_CAT, m.GEN_ART_NUMBER, m.CLR, ISNULL(m.RDC, N'')"""


def msa_size_sql(mcols: set, src: Dict[str, Any]) -> str:
    """Each option × size: RDC stock and free stock over every RDC (option_sizes counts them)."""
    fnl = _msa_num(mcols, "FNL_Q")
    sz = "ISNULL(NULLIF(UPPER(LTRIM(RTRIM(CAST(m.SZ AS NVARCHAR(40))))), N''), N'(BLANK)')" if "SZ" in mcols else "N'(BLANK)'"
    return f"""
        SELECT m.MAJ_CAT, m.GEN_ART_NUMBER, m.CLR, {sz} AS SZ,
               SUM(ISNULL({_msa_num(mcols, 'STK_QTY')}, 0)) AS STK, SUM(CASE WHEN {fnl} > 0 THEN {fnl} ELSE 0 END) AS FNL
        FROM [{src['TABLE']}] m WITH (NOLOCK)
        WHERE {src['WHERE']}
        GROUP BY m.MAJ_CAT, m.GEN_ART_NUMBER, m.CLR, {sz}"""


# ── the report ──────────────────────────────────────────────────────────────
_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_locks: Dict[tuple, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(key: tuple) -> threading.Lock:
    with _locks_guard:
        if len(_locks) > 500:      # drop the locks nobody holds
            for k in [k for k, lk in _locks.items() if not lk.locked()]:
                _locks.pop(k, None)
        return _locks.setdefault(key, threading.Lock())


def _okey(mc, g, c) -> Tuple[str, str, str]:
    return (str(mc or "").strip().upper(), str(g if g is not None else "").strip(), str(c or "").strip().upper())


def _fetch(conn, jobs: Dict[str, Tuple[str, Dict[str, Any]]]):
    """Run the report's reads → ({name: (rows as dicts, seconds)}, side by side?). Each is a full
    pass over a big table, so on a pooled engine they run at once on their own connections (the
    read then takes as long as the slowest); on one pinned connection (tests) one after another."""
    def one(c, sql, params):
        t = time.time()
        rows = [dict(r) for r in c.execute(text(sql), params).mappings()]
        return rows, time.time() - t

    side = len(jobs) > 1 and isinstance(getattr(conn.engine, "pool", None), QueuePool)
    if not side:
        return {n: one(conn, s, p) for n, (s, p) in jobs.items()}, False

    def work(sql, params):
        with conn.engine.connect() as c:
            return one(c, sql, params)

    with ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="mos-read") as ex:
        futs = {n: ex.submit(work, s, p) for n, (s, p) in jobs.items()}
        return {n: f.result() for n, f in futs.items()}, True


def compute(conn, run: Optional[Dict[str, Any]], src: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Every option row (see the module doc) for one run, stock from src (stock_source)."""
    t0 = time.time()
    run_stock = bool(src) and src.get("BASIS") == "RUN"   # FREE_AFT: only when the stock is the run's own snapshot
    opts: Dict[tuple, Dict[str, Any]] = {}
    mc_h: Dict[str, Tuple[Optional[str], Optional[str], Optional[str]]] = {}
    rdcs: set = set()

    def opt(k):
        o = opts.get(k)
        if o is None:
            o = opts[k] = {
                "MAJ_CAT": k[0], "GEN_ART_NUMBER": k[1], "CLR": k[2], "SEG": None, "DIV": None, "SUB_DIV": None,
                "DESC": None, "MRP": None, "RNG_SEG": None, "FAB": None, "VENDOR": None, "SSN": None,
                "STK": 0.0, "PEND": 0.0, "PEND_NO_STK": 0.0, "HOLD": 0.0, "FREE": 0.0, "FREE_BY": {}, "STK_BY": {},
                "SZ": 0, "SZ_FREE": 0, "SZ_STK": 0, "SZ_MISSING": None, "SZ_PLAN": None, "SZ_OFF_PLAN": None,
                "SZ_BASIS": None, "SZ_FREE_CONT": None, "SZ_PLAN_CONT": None, "SZ_MISS_CONT": None, "SZ_ROWS": [],
                "IN_MSA": False,
                "MSA_RUN": 0.0, "MSA_LEFT": None, "VAR_RUN": None, "VAR_FNL_RUN": None,
                "RUN_STORES": 0, "STORES": 0, "NO_DISP_STORES": 0, "NO_DISP_STK": 0.0, "NO_DISP_STK_STORES": 0,
                "NO_DISP_SENT": 0.0, "ALC_Q": 0.0, "NO_DISP_SHIP": 0.0, "HELD_ALL": 0.0, "FREE_AFT": None,
                **{f"OT_{t}": 0 for t in OPT_TYPES}, **{f"OS_{s}": 0 for s in OPT_STATUSES}, "OS_OTHER": 0,
                **{f"SS_{s}": 0 for s in SS_BUCKETS},
                "REQ_STORES": 0, "REQ": 0.0, "SHIP": 0.0, "HOLD_RUN": 0.0, "SENT_STORES": 0, "LEFT_STORES": 0,
                "NONE_STORES": 0, "REQ_LEFT": 0.0, "IN_ALLOC": 0, "ST_STK": 0.0, "ST_STK_STORES": 0, "REASONS": []}
        return o

    # the reads (each a full pass over a big table) — side by side when the engine pools connections
    jobs: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    if src and src.get("TABLE") and (src["BASIS"] == "RUN" or src.get("SEQ") is not None) and _table(conn, src["TABLE"]):
        mcols = _cols(conn, src["TABLE"])
        jobs["msa"] = (msa_option_sql(mcols, src), src["PARAMS"])
        if "SZ" in mcols:
            jobs["sz"] = (msa_size_sql(mcols, src), src["PARAMS"])
    rule = None
    if run and run.get("listing"):
        lcols = _cols(conn, run["listing"])
        acols = _cols(conn, run["alloc"]) if run.get("alloc") else None
        thr, acs = run_os_settings(conn, run.get("SESSION_ID"))
        rule = os_rule(run, lcols, thr, acs)
        jobs["listing"] = (option_sql(lcols, run["where_l"], run["listing"], thr, acs), run["params"])
        jobs["reasons"] = (reason_sql(lcols, acols, run), run["params"])
    plan = size_plan(conn) if "sz" in jobs else {}
    got, side = _fetch(conn, jobs)
    t1 = time.time()

    # 1. the MSA (the run's snapshot, or live): stock by option × RDC, then sizes
    if "msa" in got:
        for r in got["msa"][0]:
            k = _okey(r["MAJ_CAT"], r["GEN_ART_NUMBER"], r["CLR"])
            o = opt(k)
            rdc = str(r["RDC"] or "").strip().upper() or "(NO RDC)"
            stk, free = _f(r["STK"]), _f(r["FREE"])
            o["STK"] += stk
            o["PEND"] += _f(r["PEND"])
            o["PEND_NO_STK"] += _f(r["PEND_NO_STK"])
            o["HOLD"] += _f(r["HOLD"])
            o["FREE"] += free
            if stk:
                o["STK_BY"][rdc] = o["STK_BY"].get(rdc, 0.0) + stk
                rdcs.add(rdc)
            if free:
                o["FREE_BY"][rdc] = o["FREE_BY"].get(rdc, 0.0) + free
                rdcs.add(rdc)
            for f, col in (("SEG", "SEG"), ("DIV", "DIV"), ("SUB_DIV", "SUB_DIV"), ("DESC", "DESCR"), ("RNG_SEG", "RNG_SEG"),
                           ("FAB", "FAB"), ("VENDOR", "VENDOR"), ("SSN", "SSN")):
                o[f] = o[f] or _s(r[col])
            if r["MRP"] is not None:
                o["MRP"] = max(o["MRP"] or 0.0, _f(r["MRP"]))
            if o["SEG"] or o["DIV"]:
                mc_h.setdefault(k[0], (o["SEG"], o["DIV"], o["SUB_DIV"]))
        if "sz" in got:
            by_sz: Dict[tuple, Dict[str, Tuple[float, float]]] = {}
            for r in got["sz"][0]:
                k = _okey(r["MAJ_CAT"], r["GEN_ART_NUMBER"], r["CLR"])
                if k in opts:
                    z, s = sz_norm(r["SZ"]), by_sz.setdefault(k, {})
                    st, fr = s.get(z, (0.0, 0.0))
                    s[z] = (st + _f(r["STK"]), fr + _f(r["FNL"]))
            for k, s in by_sz.items():
                opts[k].update(option_sizes(s, plan.get(k[0])))
        for o in opts.values():
            o["IN_MSA"] = o["STK"] > 0 or o["FREE"] > 0

    # 2. the run: listing per option × RDC, then the reasons
    reasons_n = 0
    # the store figures per store status bucket (OLD / NEW / UPC / OTHER) and the reasons per bucket
    ss_parts: Dict[tuple, Dict[str, Dict[str, float]]] = {}
    ss_why: Dict[tuple, Dict[str, Dict[Tuple[str, str], List[float]]]] = {}
    if "listing" in got:
        pooled = run.get("POOLED", True)
        msa_by: Dict[tuple, Dict[str, Tuple[float, Optional[float]]]] = {}
        for r in got["listing"][0]:
            k = _okey(r["MAJ_CAT"], r["GEN_ART_NUMBER"], r["CLR"])
            o = opt(k)
            p = ss_parts.setdefault(k, {}).setdefault(_ssb(r["SSB"]), dict.fromkeys(SS_FIELDS, 0))
            for f in SS_INT:
                v = int(r[f] or 0)
                o[f] += v
                p[f] += v
            for f in SS_FLT:
                v = _f(r[f])
                o[f] += v
                p[f] += v
            for f, x in (("VAR_RUN", r["VAR_RUN"]), ("VAR_FNL_RUN", r["VAR_FNL_RUN"])):
                if x is not None:
                    o[f] = max(o[f] or 0, int(_f(x)))
            o["DESC"] = o["DESC"] or _s(r["DESC_L"])
            o["SEG"] = o["SEG"] or _s(r["SEG_L"])
            # MSA at the run: the pool once (pooled) or once per RDC
            at = "*" if pooled else (str(r["RDC"] or "").strip().upper() or "(NO RDC)")
            cur = msa_by.setdefault(k, {}).get(at)
            m, left = _f(r["MSA_RUN"]), (None if r["MSA_LEFT"] is None else _f(r["MSA_LEFT"]))
            if cur is None:
                msa_by[k][at] = (m, left)
            else:
                lo = cur[1] if left is None else left if cur[1] is None else min(cur[1], left)
                msa_by[k][at] = (max(cur[0], m), lo)
        for k, by in msa_by.items():
            o = opts[k]
            o["MSA_RUN"] = sum(v[0] for v in by.values())
            lefts = [v[1] for v in by.values() if v[1] is not None]
            o["MSA_LEFT"] = sum(lefts) if lefts else None
        all_why: Dict[tuple, Dict[Tuple[str, str], List[float]]] = {}
        for r in got["reasons"][0]:
            k = _okey(r["MAJ_CAT"], r["GEN_ART_NUMBER"], r["CLR"])
            if k not in opts:
                continue
            n, q, cs = int(r["STORES"] or 0), _f(r["QTY"]), (r["why"], r["stage"])
            for m in (all_why.setdefault(k, {}), ss_why.setdefault(k, {}).setdefault(_ssb(r["SSB"]), {})):
                x = m.setdefault(cs, [0, 0.0])
                x[0] += n
                x[1] += q
        for k, m in all_why.items():
            opts[k]["REASONS"] = [{"CODE": c, "STAGE": s, "STORES": x[0], "QTY": x[1]} for (c, s), x in m.items()]
            reasons_n += len(m)
        logger.info(f"[msa-option-status] run {run['SESSION_ID']} ({run['SOURCE']}): " +
                    ", ".join(f"{k} {v[1]:.1f} s" for k, v in got.items()) + (" (side by side)" if side else ""))

    # 3. the rows: options with stock now or at the run
    rows = []
    for k, o in opts.items():
        if not (o["IN_MSA"] or o["MSA_RUN"] > 0):
            continue
        if not (o["SEG"] and o["DIV"]) and k[0] in mc_h:
            seg, div, sub = mc_h[k[0]]
            o.update(SEG=o["SEG"] or seg, DIV=o["DIV"] or div, SUB_DIV=o["SUB_DIV"] or sub)
        o["SENT"] = o["SHIP"] + o["HOLD_RUN"]
        # free stock after the run: FREE (before) less what it allocated and held for stores (every store row)
        o["HELD_ALL"] = o["HOLD_RUN"] + max(o["NO_DISP_SENT"] - o["NO_DISP_SHIP"], 0.0)
        if run_stock:
            o["FREE_AFT"] = max(o["FREE"] - o["ALC_Q"] - o["HELD_ALL"], 0.0)
        if o["RUN_STORES"]:      # the pool less what the run sent (the listing's MSA_FNL_Q_REM lags the allocator)
            o["MSA_LEFT"] = max(o["MSA_RUN"] - o["SENT"] - o["NO_DISP_SENT"], 0.0)
        o["NO_REQ_STORES"] = o["STORES"] - o["REQ_STORES"]
        o["PART_STORES"] = max(o["LEFT_STORES"] - o["NONE_STORES"], 0)
        o["OS_OTHER"] = max(o["STORES"] - sum(o[f"OS_{x}"] for x in OPT_STATUSES), 0)
        o["OT_OTHER"] = max(o["STORES"] - sum(o[f"OT_{x}"] for x in OPT_TYPES), 0)
        o["OS_TOTAL"] = o["OT_TOTAL"] = o["SS_TOTAL"] = o["STORES"]
        # store status: listed stores per bucket (SS_OTHER = blank / any other status), and for the page's
        # Store status pick the store figures per bucket — SSB when every store row is in one bucket,
        # else SSP {bucket: [SS_FIELDS values]} + SSR {bucket: [[code, stage, stores, qty]]}
        pp = ss_parts.get(k) or {}
        for b in SS_BUCKETS:
            o[f"SS_{b}"] = int(pp[b]["STORES"]) if b in pp else 0
        if len(pp) == 1:
            o["SSB"] = next(iter(pp))
        elif pp:
            o["SSP"] = {b: [round(v[f]) for f in SS_FIELDS] for b, v in pp.items()}
            wb = ss_why.get(k)
            if wb:
                o["SSR"] = {b: [[c, s, x[0], round(x[1])] for (c, s), x in m.items()] for b, m in wb.items()}
        o["STATUS"] = dispatch_status(o["STORES"], o["REQ"], o["SENT"], o["REQ_LEFT"], o["RUN_STORES"])
        o["SIZE_SET"] = size_set(o["SZ"], o["SZ_FREE"])
        rs = sorted(o["REASONS"], key=lambda x: (-x["QTY"], -x["STORES"], str(x["CODE"])))
        o["REASONS"] = [{**x, "QTY": round(x["QTY"])} for x in rs]
        o["WHY"] = rs[0]["CODE"] if rs else None
        o["WHY_STAGE"] = rs[0]["STAGE"] if rs else None
        o["WHY_STORES"] = rs[0]["STORES"] if rs else 0
        for f in ("STK", "PEND", "PEND_NO_STK", "HOLD", "FREE", "MSA_RUN", "REQ", "SHIP", "HOLD_RUN", "SENT", "REQ_LEFT",
                  "ST_STK", "NO_DISP_STK", "NO_DISP_SENT", "ALC_Q", "NO_DISP_SHIP", "HELD_ALL"):
            o[f] = round(o[f])
        for f in ("MSA_LEFT", "FREE_AFT"):
            if o[f] is not None:
                o[f] = round(o[f])
        o["FREE_BY"] = {x: round(q) for x, q in o["FREE_BY"].items()}
        o["STK_BY"] = {x: round(q) for x, q in o["STK_BY"].items()}
        o["MRP"] = round(o["MRP"], 2) if o["MRP"] is not None else None
        rows.append(o)
    rows.sort(key=lambda o: (STATUS_ORDER.index(o["STATUS"]), -o["REQ_LEFT"], o["MAJ_CAT"], o["GEN_ART_NUMBER"], o["CLR"]))
    logger.info(f"[msa-option-status] {len(rows)} options ({reasons_n} option × reason rows) in {time.time() - t0:.1f} s "
                f"(reads {t1 - t0:.1f} s)")
    return {"rows": rows, "rdcs": sorted(rdcs), "ss_fields": list(SS_FIELDS), "os_rule": rule}


def _public_run(run: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not run:
        return None
    return {k: run.get(k) for k in ("SESSION_ID", "STARTED_AT", "COMPLETED_AT", "RDC_MODE", "SHIP_QTY", "POOLED",
                                    "SOURCE", "LATEST")}


def _key(run: Optional[Dict[str, Any]], src: Dict[str, Any]) -> tuple:
    """The report's cache key: the run, its stock table and MSA sequence. Where the run's rows
    sit (working tables while they hold it, then history) is left out — it is the same run, so
    a run on screen is not read again when the next run starts filling the working tables."""
    return ((run or {}).get("SESSION_ID"), src["BASIS"], src["TABLE"], src.get("SEQ"))


def _remember(key: tuple, data: Dict[str, Any]) -> None:
    _cache[key] = data
    _cache.move_to_end(key)
    while len(_cache) > 4:
        _cache.popitem(last=False)


def _disk_path(key: tuple) -> Path:
    # ROWS_V in the name: a file kept before the rows gained a field is not served after an upgrade
    h = hashlib.sha1(json.dumps([ROWS_V, *[str(x) for x in key]]).encode("utf-8")).hexdigest()[:16]
    sid = re.sub(r"[^A-Za-z0-9_]", "_", str(key[0] or "none"))[:40]
    return CACHE_DIR / f"{sid}_{h}.json.gz"


def _disk_save(p: Path, key: tuple, body: Dict[str, Any]) -> None:
    """Keep the report as a file p (gzip JSON, ≈ 2 MB), written whole then swapped in; only the
    newest DISK_KEEP files stay. A failure only costs the next restart a read."""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        raw = json.dumps({**body, "_key": [str(x) for x in key]}, default=str, separators=(",", ":")).encode("utf-8")
        tmp.write_bytes(gzip.compress(raw, compresslevel=5))
        os.replace(tmp, p)
        files = sorted(p.parent.glob("*.json.gz"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files[DISK_KEEP:]:
            f.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f"[msa-option-status] could not keep the report file: {e}")


def _disk_load(key: tuple) -> Optional[Dict[str, Any]]:
    """The report kept as a file for this key (its own read time in _at / computed_at), with
    today's run list; None when there is none or it can't be read."""
    p = _disk_path(key)
    if not p.is_file():
        return None
    try:
        data = json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
    except Exception as e:
        logger.warning(f"[msa-option-status] report file {p.name} unreadable: {e}")
        return None
    if data.pop("_key", None) != [str(x) for x in key] or "_at" not in data:
        return None
    data["runs"] = _run_cache["runs"] or data.get("runs") or []
    logger.info(f"[msa-option-status] run {key[0]}: report from its file (read {data.get('computed_at')})")
    return data


def _build(conn, run, src, key) -> Dict[str, Any]:
    t0 = time.time()
    data = compute(conn, run, src)
    data.update(run=_public_run(run), stock=_public_stock(src), sources=sources(run, src), runs=_run_cache["runs"] or [],
                computed_at=ghr._fmt_at(now_ist()), took=round(time.time() - t0, 1), _at=time.time())
    _remember(key, data)
    body = {k: v for k, v in data.items() if not k.startswith("_")} | {"_at": data["_at"]}
    threading.Thread(target=_disk_save, args=(_disk_path(key), key, body), name="msa-option-status-save",
                     daemon=True).start()
    return data


_refreshing: set = set()


def _refresh_bg(run, src, key) -> None:
    """Read the report again in the background; the stale copy is served meanwhile."""
    def work():
        try:
            from app.database.session import get_data_engine
            with _lock_for(key), get_data_engine().connect() as conn:
                _build(conn, run, src, key)
        except Exception as e:                                     # the stale copy stays
            logger.warning(f"[msa-option-status] background re-read failed: {e}")
        finally:
            _refreshing.discard(key)
    if key in _refreshing:
        return
    _refreshing.add(key)
    threading.Thread(target=work, name="msa-option-status-refresh", daemon=True).start()


def report(conn, session_id: Optional[str] = None, refresh: bool = False, live: bool = False) -> Dict[str, Any]:
    """The cached report for a run (None = latest), stock from the run's own MSA snapshot
    (live = the latest MSA): {rows, rdcs, run, stock, sources, runs, computed_at, took, stale}.
    Not in memory → its file (a restarted server answers at once). Older than TTL → served as
    it is (stale = True) while it is read again in the background; refresh = read now."""
    run = resolve_run(conn, session_id, refresh)
    if refresh:
        _snap_cache.clear()
    src = stock_source(conn, run, live)
    key = _key(run, src)
    hit = _cache.get(key)
    if hit is None and not refresh:
        with _lock_for(key):
            hit = _cache.get(key)
            if hit is None:
                hit = _disk_load(key)
                if hit is not None:
                    _remember(key, hit)
    if hit and not refresh:
        if time.time() - hit["_at"] >= TTL:
            _refresh_bg(run, src, key)
            return {**hit, "stale": True}
        _cache.move_to_end(key)
        return hit
    with _lock_for(key):
        hit = _cache.get(key)
        if hit and not refresh:          # another request read it while this one waited
            return hit
        if hit and refresh and time.time() - hit["_at"] < 5:
            return hit
        return _build(conn, run, src, key)


class Warmer:
    """Reads the latest run's report as soon as the run appears, so nobody waits for the first
    read: every WARM_EVERY s one row from ARS_LISTING_SESSIONS (the latest successful run); a new
    one → report() (memory, else its file, else a read). Started by background_duties on
    servers with SCHEDULERS_ENABLED; the first check comes a minute after start."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._gen = 0                       # each start / stop: a thread of an older one ends
        self._thread: Optional[threading.Thread] = None
        self.last: Optional[str] = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def start(self) -> None:
        """Start (or keep) the watcher. Safe right after stop(): the switch can turn duties
        off and on again quickly, and a thread still on its way out is replaced."""
        with self._lock:
            if self.running:
                return
            self._gen += 1
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, args=(self._gen,), name="msa-option-status-warm",
                                            daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._stop.set()

    def _loop(self, gen: int) -> None:
        if self._stop.wait(60) or gen != self._gen:
            return
        while gen == self._gen and not self._stop.is_set():
            try:
                self.check()
            except Exception as e:
                logger.warning(f"[msa-option-status] warm-up failed (tried again in {WARM_EVERY} s): {e}")
            if self._stop.wait(WARM_EVERY):
                return

    def check(self, conn=None) -> Optional[str]:
        """Warm the latest run if it is new since the last check → its SESSION_ID, else None."""
        if conn is None:
            from app.database.session import get_data_engine
            with get_data_engine().connect() as c:
                return self.check(c)
        if not _table(conn, SESSIONS):
            return None
        sid = conn.execute(text(f"SELECT TOP 1 SESSION_ID FROM [{SESSIONS}] WITH (NOLOCK) "
                                f"WHERE STATUS = 'SUCCESS' ORDER BY STARTED_AT DESC")).scalar()
        if not sid or sid == self.last:
            return None
        t0 = time.time()
        resolve_run(conn, None, refresh=True)          # the run list as of now
        data = report(conn)
        self.last = sid
        logger.info(f"[msa-option-status] warm-up: run {sid} ready ({len(data.get('rows') or [])} options, "
                    f"{time.time() - t0:.1f} s)")
        return sid


warmer = Warmer()


def public(data: Dict[str, Any], rows: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The report without its cache stamp (rows = the user's scope of them)."""
    out = {k: v for k, v in data.items() if not k.startswith("_")}
    if rows is not None:
        out["rows"] = rows
    return out


# ── drills: one option ──────────────────────────────────────────────────────
_drill_cache: "OrderedDict[tuple, Any]" = OrderedDict()
_DRILL_MAX = 200


def _drill_get(key: tuple, fn: Callable[[], Any]) -> Any:
    with _lock_for(("drill",) + key):
        if key in _drill_cache:
            _drill_cache.move_to_end(key)
            return _drill_cache[key]
        v = fn()
        _drill_cache[key] = v
        while len(_drill_cache) > _DRILL_MAX:
            _drill_cache.popitem(last=False)
        return v


def _gp(g: str):
    g = str(g).strip()
    return int(g) if g.isdigit() else g


def stores(conn, maj_cat: str, gen_art: str, clr: str, session_id: Optional[str] = None,
           allow: Optional[Callable[[str], bool]] = None) -> Dict[str, Any]:
    """One option of the run, store by store: OPT_TYPE / OPT_STATUS, store stock, MBQ,
    requirement, sent, requirement left and the reason (store_why); DISPLAY = the store has a
    display planned for the MAJ_CAT (MJ_DISP_Q > 0) — the stores without are not listed stores."""
    run = resolve_run(conn, session_id)
    mc, g, c = _okey(maj_cat, gen_art, clr)
    if not run or not run.get("listing"):
        return {"run": _public_run(run), "rows": []}

    def read():
        lcols = _cols(conn, run["listing"])
        acols = _cols(conn, run["alloc"]) if run.get("alloc") else None
        req = _req_expr(lcols)
        p = {**run["params"], "mc": mc, "g": _gp(g), "c": c}
        opt_a = " AND A.MAJ_CAT = :mc AND A.GEN_ART_NUMBER = :g AND A.CLR = :c"
        codes_by: Dict[str, Dict[str, float]] = {}
        if acols:     # every allocator code of the store's size rows, with the requirement it held
            for w, code, unmet in conn.execute(text(f"""
                SELECT A.WERKS, rs.code, SUM(CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT))
                FROM [{run['alloc']}] A WITH (NOLOCK){maw.skip_apply(acols)}
                WHERE {run['where_a']}{opt_a}
                  AND ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
                GROUP BY A.WERKS, rs.code"""), p).fetchall():
                codes_by.setdefault(str(w), {})[code] = _f(unmet)
        why = row_why_sql(lcols, acols, run, opt_a)
        thr, acs = run_os_settings(conn, run.get("SESSION_ID"))
        cols = [("RDC", "NVARCHAR(20)"), ("OPT_TYPE", "NVARCHAR(20)"),
                ("ALLOC_STATUS", "NVARCHAR(40)"), ("ST_RANK", "FLOAT"), ("ACS_D", "FLOAT"), ("STK_TTL", "FLOAT"),
                ("OPT_MBQ", "FLOAT"), ("I_ROD", "FLOAT"), ("OPT_REQ", "FLOAT"), ("ALLOC_QTY", "FLOAT"),
                ("HOLD_QTY", "FLOAT"), ("MSA_FNL_Q", "FLOAT"), ("MSA_FNL_Q_REM", "FLOAT"), ("VAR_COUNT", "FLOAT"),
                ("VAR_FNL_COUNT", "FLOAT"), ("LISTED_FLAG", "INT"), ("ELIG_FLAG", "INT"), ("ELIG_REASON", "NVARCHAR(100)"),
                ("LISTED_REASON", "NVARCHAR(400)"), ("ALLOC_REMARKS", "NVARCHAR(1000)"), ("HOLD_RELEASED_QTY", "FLOAT"),
                ("MJ_REQ_REM", "FLOAT"), ("MJ_DISP_Q", "FLOAT"), ("ST_STATUS", "NVARCHAR(50)"),
                # plain-language result (alloc_notes.py); NULL on runs before it
                ("ALLOC_RESULT", "NVARCHAR(20)"), ("ALLOC_WHY", "NVARCHAR(60)"),
                ("ALLOC_NOTE", "NVARCHAR(400)"), ("ALLOC_STEPS", "NVARCHAR(1500)")]
        sel = ", ".join(f"{_lc(lcols, n, t)} AS [{n}]" for n, t in cols)
        has_disp = "MJ_DISP_Q" in lcols
        out = []
        for r in conn.execute(text(f"""
            {('WITH ' + why['cte'].rstrip().rstrip(',')) if why['cte'] else ''}
            SELECT L.WERKS, {sel}, {opt_status_expr(lcols, thr, acs)} AS OPT_STATUS,
                   CAST({req} AS FLOAT) AS REQ, {why['why']} AS WHY_LEFT, {why['stage']} AS STAGE_LEFT
            FROM [{run['listing']}] L WITH (NOLOCK){why['from']}
            WHERE {run['where_l']} AND L.MAJ_CAT = :mc AND L.GEN_ART_NUMBER = :g AND L.CLR = :c"""), p).mappings():
            w = str(r["WERKS"])
            reqv = max(_f(r["REQ"]), 0.0)
            ship, hold = _f(r["ALLOC_QTY"]), _f(r["HOLD_QTY"])
            codes = codes_by.get(w) or {}
            code, stage = store_why(reqv, ship + hold, r["WHY_LEFT"], r["STAGE_LEFT"])
            out.append({
                "WERKS": w, "RDC": _s(r["RDC"]), "OPT_TYPE": _s(r["OPT_TYPE"]),
                "ST_STATUS": (_s(r["ST_STATUS"]) or "").upper() or None,     # the store's status at the run
                "OPT_STATUS": opt_status_key(r["OPT_STATUS"]) if r["OPT_STATUS"] is not None else None,
                "ALLOC_STATUS": _s(r["ALLOC_STATUS"]), "ST_RANK": r["ST_RANK"], "ACS_D": r["ACS_D"],
                "ST_STK": _f(r["STK_TTL"]), "OPT_MBQ": r["OPT_MBQ"], "I_ROD": r["I_ROD"],
                "REQ_1": r["OPT_REQ"], "REQ": round(reqv), "SHIP": round(ship), "HOLD": round(hold),
                "SENT": round(ship + hold), "REQ_LEFT": round(max(reqv - ship - hold, 0.0)),
                "MSA_RUN": r["MSA_FNL_Q"], "MSA_LEFT": r["MSA_FNL_Q_REM"],
                "VAR": r["VAR_COUNT"], "VAR_FNL": r["VAR_FNL_COUNT"],
                "LISTED": r["LISTED_FLAG"], "ELIG": r["ELIG_FLAG"], "ELIG_REASON": _s(r["ELIG_REASON"]),
                "LISTED_REASON": _s(r["LISTED_REASON"]), "REMARKS": _s(r["ALLOC_REMARKS"]),
                "HOLD_RELEASED": r["HOLD_RELEASED_QTY"], "MJ_REQ_REM": r["MJ_REQ_REM"],
                "DISP_Q": r["MJ_DISP_Q"], "DISPLAY": (not has_disp) or _f(r["MJ_DISP_Q"]) > 0,
                "WHY": code, "WHY_STAGE": stage,
                "ALLOC_RESULT": _s(r["ALLOC_RESULT"]), "ALLOC_WHY": _s(r["ALLOC_WHY"]),
                "ALLOC_NOTE": _s(r["ALLOC_NOTE"]), "ALLOC_STEPS": _s(r["ALLOC_STEPS"]),
                "ALLOC_CODES": [{"CODE": k, "QTY": round(q)} for k, q in sorted(codes.items(), key=lambda kv: -kv[1])]})
        out.sort(key=lambda x: (-x["REQ_LEFT"], -x["REQ"], x["WERKS"]))
        return {"rows": out, "os_rule": os_rule(run, lcols, thr, acs)}

    t0 = time.time()
    got = _drill_get(("stores", run["SESSION_ID"], run["SOURCE"], mc, g, c), read)
    took = time.time() - t0
    rows = [dict(r) for r in got["rows"] if allow is None or allow(r["WERKS"])]
    mar.enrich_stores(conn, rows)
    return {"run": _public_run(run), "maj_cat": mc, "gen_art": g, "clr": c, "rows": rows, "took": round(took, 1),
            "os_rule": got["os_rule"]}


def sizes(conn, maj_cat: str, gen_art: str, clr: str, session_id: Optional[str] = None,
          st_cd: Optional[str] = None, allow: Optional[Callable[[str], bool]] = None, live: bool = False) -> Dict[str, Any]:
    """One option, variant by variant: every variant (MSA now + vw_master_product + the
    run's allocator rows) with
      STK / PEND / FREE / FREE_BY   the run's MSA snapshot (live: the latest MSA), every RDC
      PEND_NO_STK   pending on the variant's MSA rows with no stock (PEND = rows with stock)
      PLAN   the size's company CONT % (Master_CONT_SZ, CO); with st_cd the store's own plan as
             the allocator uses it (store_size_plan: store rows when its real sizes sum > 0, else
             CO; plan_src 'ST' / 'CO'). A planned size the option has no article in comes as its
             own row (CODE SZ_PLAN_NO_ART)
      POOL   free RDC stock of the variant at the run (FNL_Q on the allocator rows, once)
      END    left at the run end (lowest FNL_Q_REM)
      STORES stores the allocator sized it for · REQ_STORES with SZ_REQ > 0
      REQ / SHIP / HOLD / SENT / HELD   Σ SZ_REQ / SHIP_QTY / HOLD_QTY / both / requirement
             not sent (rows not ALLOCATED), over the stores (or one store, st_cd)
      HELD_STORES  stores with requirement held · CODE / REASONS  the allocator's reasons
    With st_cd also that store's own size rows (CONT, SZ_MBQ, SZ_STK, status, remark)."""
    run = resolve_run(conn, session_id)
    mc, g, c = _okey(maj_cat, gen_art, clr)
    st = str(st_cd).strip().upper() if st_cd else None

    def read_alloc():
        if not run or not run.get("alloc"):
            return []
        acols = _cols(conn, run["alloc"])
        a_ = lambda col, t="FLOAT": f"CAST(A.[{col}] AS {t})" if col.upper() in acols else f"CAST(NULL AS {t})"   # noqa: E731
        p = {**run["params"], "mc": mc, "g": _gp(g), "c": c}
        return [dict(r) for r in conn.execute(text(f"""
            SELECT A.WERKS, CAST(A.VAR_ART AS NVARCHAR(40)) AS VAR_ART, CAST(A.SZ AS NVARCHAR(40)) AS SZ,
                   {a_('CONT')} AS CONT, {a_('SZ_MBQ')} AS SZ_MBQ, {a_('SZ_STK')} AS SZ_STK,
                   CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT) AS REQ, CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT) AS SHIP,
                   CAST(ISNULL(A.HOLD_QTY, 0) AS FLOAT) AS HOLD, {a_('FNL_Q')} AS POOL, {a_('FNL_Q_REM')} AS LEFT_Q,
                   A.ALLOC_STATUS AS STATUS, rs.code AS CODE, {a_('ALLOC_REMARKS', 'NVARCHAR(1000)')} AS REMARK,
                   {a_('PAK_SZ')} AS PAK_SZ, {a_('ALLOC_ROUND', 'INT')} AS RND, {a_('SRC_RDC', 'NVARCHAR(20)')} AS SRC_RDC,
                   {a_('RDC', 'NVARCHAR(20)')} AS RDC,
                   {a_('ALLOC_RESULT', 'NVARCHAR(20)')} AS ALLOC_RESULT, {a_('ALLOC_WHY', 'NVARCHAR(60)')} AS ALLOC_WHY,
                   {a_('ALLOC_NOTE', 'NVARCHAR(400)')} AS ALLOC_NOTE, {a_('ALLOC_STEPS', 'NVARCHAR(1500)')} AS ALLOC_STEPS
            FROM [{run['alloc']}] A WITH (NOLOCK){maw.skip_apply(acols)}
            WHERE {run['where_a']} AND A.MAJ_CAT = :mc AND A.GEN_ART_NUMBER = :g AND A.CLR = :c"""), p).mappings()]

    t0 = time.time()
    arows = _drill_get(("alloc", (run or {}).get("SESSION_ID"), (run or {}).get("SOURCE"), mc, g, c), read_alloc)
    vs: Dict[str, Dict[str, Any]] = {}

    def var(v, s=None):
        x = vs.setdefault(str(v), {"VAR_ART": str(v), "SZ": None, "PAK_SZ": None, "STK": 0.0, "PEND": 0.0, "PEND_NO_STK": 0.0, "FREE": 0.0,
                                   "FREE_BY": {}, "pool": None, "end": None, "stores": set(), "req_st": set(),
                                   "held_st": set(), "sent_st": set(), "REQ": 0.0, "SHIP": 0.0, "HOLD": 0.0,
                                   "HELD": 0.0, "codes": {}, "IN_RUN": False})
        if s is not None and not x["SZ"]:
            x["SZ"] = _s(s) or "(BLANK)"
        return x

    own = []
    for r in arows:
        x = var(r["VAR_ART"], r["SZ"])
        x["IN_RUN"] = True
        if r["POOL"] is not None:                      # every row carries the variant's whole pool → once
            x["pool"] = max(x["pool"] or 0.0, _f(r["POOL"]))
        if r["LEFT_Q"] is not None:
            x["end"] = _f(r["LEFT_Q"]) if x["end"] is None else min(x["end"], _f(r["LEFT_Q"]))
        x["PAK_SZ"] = x["PAK_SZ"] or r["PAK_SZ"]
        w = str(r["WERKS"])
        if (st and w != st) or (allow is not None and not allow(w)):
            continue
        req, sent = r["REQ"], r["SHIP"] + r["HOLD"]
        held = req - r["SHIP"] if str(r["STATUS"] or "") != "ALLOCATED" and req > r["SHIP"] else 0.0
        x["stores"].add(w)
        if req > 0:
            x["req_st"].add(w)
        if sent > 0:
            x["sent_st"].add(w)
        if held > 0:
            x["held_st"].add(w)
            k = x["codes"].setdefault(r["CODE"], {"CODE": r["CODE"], "stores": set(), "QTY": 0.0})
            k["stores"].add(w)
            k["QTY"] += held
        x["REQ"] += req
        x["SHIP"] += r["SHIP"]
        x["HOLD"] += r["HOLD"]
        x["HELD"] += held
        if st:
            own.append({"VAR_ART": str(r["VAR_ART"]), "SZ": _s(r["SZ"]) or "(BLANK)", "CONT": r["CONT"],
                        "SZ_MBQ": r["SZ_MBQ"], "SZ_STK": r["SZ_STK"], "REQ": round(req), "SHIP": round(r["SHIP"]),
                        "HOLD": round(r["HOLD"]), "HELD": round(held), "POOL": r["POOL"], "LEFT": r["LEFT_Q"],
                        "STATUS": r["STATUS"], "CODE": r["CODE"] if held > 0 else ("SENT" if sent > 0 else
                                                                                     "NO_REQ_LEFT" if req <= 0 else r["CODE"]),
                        "REMARK": _s(r["REMARK"]), "ROUND": r["RND"], "PAK_SZ": r["PAK_SZ"],
                        "SRC_RDC": _s(r["SRC_RDC"]), "RDC": _s(r["RDC"]),
                        # plain-language result (alloc_notes.py); empty on runs before it
                        "ALLOC_RESULT": _s(r.get("ALLOC_RESULT")), "ALLOC_WHY": _s(r.get("ALLOC_WHY")),
                        "ALLOC_NOTE": _s(r.get("ALLOC_NOTE")), "ALLOC_STEPS": _s(r.get("ALLOC_STEPS"))})
    # every variant of the option with its size (master), and its stock (run snapshot or live) — cached
    gp = _gp(g)
    src = stock_source(conn, run, live)

    def read_vars():
        master, msa_rows = [], []
        if _table(conn, MASTER_VIEW):
            vcols = _cols(conn, MASTER_VIEW)
            if {"ARTICLE_NUMBER", "GEN_ART_NUMBER", "CLR", "SZ"} <= vcols:
                pak = "p.PAK_SZ" if "PAK_SZ" in vcols else "NULL"
                master = [tuple(r) for r in conn.execute(text(f"""
                    SELECT p.ARTICLE_NUMBER, p.SZ, {pak} FROM [{MASTER_VIEW}] p WITH (NOLOCK)
                    WHERE p.GEN_ART_NUMBER = :g AND p.CLR = :c"""), {"g": gp, "c": c}).fetchall()]
        if src.get("TABLE") and (src["BASIS"] == "RUN" or src.get("SEQ") is not None) and _table(conn, src["TABLE"]):
            mcols = _cols(conn, src["TABLE"])
            fnl = _msa_num(mcols, "FNL_Q")
            szc = "MAX(CAST(m.SZ AS NVARCHAR(40)))" if "SZ" in mcols else "NULL"
            msa_rows = [tuple(r) for r in conn.execute(text(f"""
                SELECT CAST(m.ARTICLE_NUMBER AS NVARCHAR(40)), {szc}, ISNULL(m.RDC, N''),
                       SUM(ISNULL({_msa_num(mcols, 'STK_QTY')}, 0)), {_pend_cols(mcols)},
                       SUM(CASE WHEN {fnl} > 0 THEN {fnl} ELSE 0 END)
                FROM [{src['TABLE']}] m WITH (NOLOCK)
                WHERE {src['WHERE']} AND m.MAJ_CAT = :mc AND m.GEN_ART_NUMBER = :g AND m.CLR = :c
                GROUP BY m.ARTICLE_NUMBER, ISNULL(m.RDC, N'')"""), {**src["PARAMS"], "mc": mc, "g": gp, "c": c}).fetchall()]
        return master, msa_rows

    master, msa_rows = _drill_get(("vars2", src["TABLE"], tuple(sorted(src["PARAMS"].items())), mc, g, c), read_vars)
    # one store: its own plan as the allocator used it (store plan, else CO); every store: CO
    if st:
        plan, plan_src = _drill_get(("plan_st", st, mc), lambda: store_size_plan(conn, st, mc))
    else:
        plan, plan_src = _drill_get(("plan", mc), lambda: size_plan(conn, mc)).get(mc, {}), "CO"
    for v, s_, pk in master:
        x = var(v, s_)
        x["PAK_SZ"] = x["PAK_SZ"] or (_f(pk) if pk is not None else None)
    for v, s_, rdc, stk, pend, pend_no_stk, free in msa_rows:
        x = var(v, s_)
        x["STK"] += _f(stk)
        x["PEND"] += _f(pend)
        x["PEND_NO_STK"] += _f(pend_no_stk)
        x["FREE"] += _f(free)
        if _f(free):
            k = str(rdc or "").strip().upper() or "(NO RDC)"
            x["FREE_BY"][k] = x["FREE_BY"].get(k, 0.0) + round(_f(free))
    have = {sz_norm(x["SZ"]) for x in vs.values()}
    if any(z not in SZ_FULL for z in have):              # a sized option: planned sizes it has no article in
        for z in plan:
            if z not in SZ_FULL and z not in have:
                var(f"(plan) {z}", z)["NO_ART"] = True
    out = []
    for x in vs.values():
        x["PLAN"] = plan.get(sz_norm(x["SZ"]))
        no_art = x.pop("NO_ART", False)
        if no_art:
            x["VAR_ART"] = None
        codes = sorted(({"CODE": k["CODE"], "STORES": len(k["stores"]), "QTY": round(k["QTY"])} for k in x.pop("codes").values()),
                       key=lambda k: (-k["QTY"], -k["STORES"], str(k["CODE"])))
        pool, end = x.pop("pool"), x.pop("end")
        sent = x["SHIP"] + x["HOLD"]
        if no_art:
            code = "SZ_PLAN_NO_ART"
        elif codes:
            code = codes[0]["CODE"]
        elif not x["IN_RUN"]:
            code = "SZ_NOT_IN_RUN" if x["FREE"] > 0 else "NO_STOCK_SIZE"
        elif not x["stores"]:            # rows for other stores, none for this store (scope)
            code = "SZ_NO_STORE_ROW"
        elif sent > 0:
            code = "SENT"
        else:
            code = "NO_REQ_LEFT"
        x.update(STORES=len(x.pop("stores")), REQ_STORES=len(x.pop("req_st")), HELD_STORES=len(x.pop("held_st")),
                 SENT_STORES=len(x.pop("sent_st")), POOL=round(pool) if pool is not None else None,
                 END=round(end) if end is not None else None, SENT=round(sent), CODE=code, REASONS=codes)
        for f in ("STK", "PEND", "PEND_NO_STK", "FREE", "REQ", "SHIP", "HOLD", "HELD"):
            x[f] = round(x[f])
        out.append(x)
    out.sort(key=lambda x: (sz_key(x["SZ"]), x["VAR_ART"] or ""))
    own.sort(key=lambda x: (sz_key(x["SZ"]), x["VAR_ART"]))
    return {"run": _public_run(run), "stock": _public_stock(src), "maj_cat": mc, "gen_art": g, "clr": c, "store": st,
            "plan_src": plan_src, "sizes": out, "store_sizes": own if st else None, "took": round(time.time() - t0, 1)}
