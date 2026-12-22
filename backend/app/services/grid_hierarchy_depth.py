"""
Reports › Grid Hierarchy › By grid — the values window's last run and option
depth (2026-10-30, user: "add more deeper and add a column where it mentions how
much actually dispatched and how many options required").

The window's CAN GO compares value totals: MIN(MSA, Σ store need). A value's
stock goes out option by option, each store only up to its option MBQ, so CAN
GO sits far above what a run can send when the stock is in a few options the
short stores already hold (L_CIG_PANT · M_YARN_02 SLD, run 20261029_104102_766:
CAN GO 5,082, could still go 767 — 93% of the stock in 3 options that the 79
short stores held at option MBQ, the other SLD options down to 1 size). Per
value, per store of a value and per option at a store, read-only:

  from the grid table (today, the same rows as REQ_REM (100%)):
    PCS / OPTION      ACS_D — one option's display quantity at the store
                      (× DISP_GR_DGR when rule LST_ONE_GROWTH is on, as the listing)
    OPTIONS PLANNED   OPT_CNT — ROUND(DISP_Q × DISP_GR_DGR × CONT ÷ ACS_D)
                      (rule on: ROUND(DISP_Q × CONT ÷ ACS_D), Grid Builder)
    OPTIONS REQUIRED  CEIL(REQ_REM ÷ ACS_D) per short store: options at one
                      option's display that fill its need (value: Σ stores)
  from the MAJ_CAT's last approved run (newest DONE batch in the MAJ_CAT queue
  whose listing snapshot is in HISTORY) — MSA vs Alloc Review's own figures
  (msa_alloc_fit.fit_all; the first read of a MAJ_CAT × run takes 10–60 s and
  saves the review's cache rows, exactly as opening that page does):
    DISPATCHED        Σ SHIP_QTY of the value (the review's SHIPPED)
    COULD STILL GO    the review's could still go (whole pieces)
    OPTIONS LEFT      options with stock left after the run; SIZE-OK = their
                      sizes left pass the run's new-option size check — Count
                      (listing gate TBL_SIZE_LT_60: ≥ stock_threshold_pct of
                      the option's sizes, or ≥ min_size_count sizes) or, when
                      the run used CONT % (2026-11-10), Σ CO plan CONT of the
                      sizes left ≥ Size CONT % of CO's size plan (each store is
                      judged on its own plan at its turn; size A / NA = full)
    per store         MSA OPTIONS HELD (value options with MSA the store has
                      stock of after the run — it gets them only up to their
                      option MBQ), NEW OPTIONS (size-OK options left it does not
                      hold — what could still open there) — the store's option
                      rows of the run (STOPT, only options with MSA); the
                      value's NEW OPTIONS = Σ over its short stores, to set
                      against OPTIONS REQUIRED
  per option at a store: msa_alloc_fit.store_msa_options (what the allocator or
  the listing did with it there) plus the option's sizes left and size rule;
  the page hides options with no stock left unless the store was dispatched
  some (user, 2026-10-30: "don't show stock left 0").
  per size (VAR_ART) of an option at a store: the run's MSA / stock left, the
  allocator's size row there (size MBQ, store size stock, size need,
  dispatched, status, rule) and the size's could still go — or, when the
  option never reached the allocator at the store, the listing's gate.
"""
from __future__ import annotations

import gzip
import json
import math
import threading
import time
from collections import OrderedDict, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.services import grid_hierarchy_need as need
from app.services import grid_hierarchy_report as ghr
from app.services import msa_alloc_fit as fit
from app.services import msa_alloc_review as mar

MJ_VALUE = "(MAJ_CAT)"           # the window's MJ row
SIZE_PCT, MIN_SIZES = 0.6, 3     # listing defaults (stock_threshold_pct, min_size_count)
_TTL = 300
_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_CACHE_MAX = 16
_lock = threading.Lock()


def fit_key(grid: str) -> str:
    """The review's grid key: grid_name without MJ_ (MJ_M_YARN_02 → M_YARN_02)."""
    g = str(grid or "").strip().upper()
    return mar.MJ if g == mar.MJ else (g[3:] if g.startswith("MJ_") else g)


def _f(v) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return x if math.isfinite(x) else 0.0


def options_required(req: float, acs_d: Optional[float]) -> Optional[int]:
    """Options at one option's display quantity that fill a store's need:
    CEIL(need ÷ ACS_D); 0 without need, None when the need has no ACS_D."""
    if req <= 0:
        return 0
    if not acs_d or acs_d <= 0:
        return None
    return int(math.ceil(req / acs_d - 1e-9))


_SIZE_ORDER = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "5XL", "6XL", "FS", "FREE", "A", "NA"]


def size_rank(sz) -> tuple:
    """Sizes in shelf order: numbers by value (28 < 30 < 100), then S … 6XL / FS, then the rest."""
    s = str(sz or "").strip().upper()
    try:
        return (0, float(s), "")
    except ValueError:
        pass
    return (1, _SIZE_ORDER.index(s), "") if s in _SIZE_ORDER else (2, 0.0, s)


def size_ok(sizes: int, left: int, pct: float = SIZE_PCT, min_sizes: int = MIN_SIZES) -> bool:
    """The listing's new-option size gate (TBL_SIZE_LT_60) on the sizes left."""
    if left <= 0:
        return False
    return sizes <= 0 or left / sizes >= pct or (min_sizes > 0 and left >= min_sizes)


def size_ok_cont(sizes_left, plan: Dict[str, float], cap: float) -> bool:
    """Size CONT % check (run with tbl_size_check CONT) on the sizes left, company
    level: Σ CO plan CONT of the sizes left ÷ the CO size plan ≥ cap. Size A / NA
    left = a full option; no plan (an 'N' category) or cap 0 = not judged."""
    left = {str(s or "").strip().upper() for s in sizes_left} - {""}
    if not left:
        return False
    base = sum(plan.values())
    if left & {"A", "NA"} or cap <= 0 or base <= 0:
        return True
    return sum(plan.get(s, 0.0) for s in left) / base >= cap - 1e-9


def _co_size_plan(conn, maj_cat: str) -> Dict[str, float]:
    """CO's size plan of the MAJ_CAT (Master_CONT_SZ, real sizes, CONT > 0)."""
    try:
        rows = conn.execute(text("""
            SELECT UPPER(LTRIM(RTRIM(CAST(SZ AS NVARCHAR(200))))), MAX(TRY_CAST(CONT AS FLOAT))
            FROM Master_CONT_SZ WITH (NOLOCK)
            WHERE LTRIM(RTRIM(CAST(ST_CD AS NVARCHAR(50)))) = 'CO'
              AND LTRIM(RTRIM(CAST(MAJ_CAT AS NVARCHAR(200)))) = :mc
              AND UPPER(LTRIM(RTRIM(ISNULL(CAST(SZ AS NVARCHAR(200)), N'')))) NOT IN (N'A', N'NA', N'')
            GROUP BY UPPER(LTRIM(RTRIM(CAST(SZ AS NVARCHAR(200)))))"""), {"mc": maj_cat}).fetchall()
    except Exception as e:
        logger.warning(f"[grid-depth] CO size plan of {maj_cat} not read: {e}")
        return {}
    return {str(s): float(c) for s, c in rows if c and float(c) > 0}


def last_run(conn, maj_cat: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(the newest approved run that had the MAJ_CAT, newer runs skipped)."""
    if not ghr._exists(conn, mar.QUEUE_TABLE):
        return None, []
    rows = conn.execute(text(f"""
        SELECT TOP 10 BATCH_ID, MAX(CREATED_AT), SUM(ISNULL(SHIP_QTY, 0))
        FROM {mar.QUEUE_TABLE} WITH (NOLOCK)
        WHERE MAJ_CAT = :mc AND STATUS = 'DONE'
        GROUP BY BATCH_ID ORDER BY MAX(CREATED_AT) DESC"""), {"mc": maj_cat}).fetchall()
    skipped = []
    for bid, at, ship in rows:
        src = mar.resolve_sources(conn, bid)
        if src.listing and src.alloc and src.rem_src == "HISTORY":
            return {"BATCH_ID": bid, "AT": ghr._fmt_at(at), "SHIP_QTY": round(_f(ship))}, skipped
        skipped.append({"BATCH_ID": bid, "SNAPSHOT": src.rem_src or "NONE"})
    return None, skipped


def _size_rule(conn, batch_id: str) -> Dict[str, Any]:
    """The run's new-option size check: MODE COUNT — stock_threshold_pct /
    min_size_count it listed with (defaults 0.6 / 3; runs made before the
    one-at-a-time switch); MODE CONT — Size CONT % (CONT, share 0–1)."""
    try:
        r = conn.execute(text(f"""
            SELECT TRY_CAST(JSON_VALUE(REQUEST_JSON, '$.stock_threshold_pct') AS FLOAT),
                   TRY_CAST(JSON_VALUE(REQUEST_JSON, '$.min_size_count') AS INT),
                   JSON_VALUE(REQUEST_JSON, '$.tbl_size_check'),
                   TRY_CAST(JSON_VALUE(REQUEST_JSON, '$.size_cont_threshold') AS FLOAT)
            FROM {mar.SESSIONS_TABLE} WITH (NOLOCK) WHERE SESSION_ID = :b"""), {"b": batch_id}).first()
    except Exception:
        r = None
    pct = float(r[0]) if r and r[0] else SIZE_PCT
    rule = {"MODE": "COUNT", "PCT": pct, "MIN_SIZES": int(r[1]) if r and r[1] is not None else MIN_SIZES}
    if r and str(r[2] or "").strip().upper() == "CONT":
        cap = float(r[3] or 0)
        rule.update(MODE="CONT", CONT=min(cap / 100.0 if cap > 1 else max(cap, 0.0), 1.0))
    return rule


def _grid_table(conn, grid: str) -> Tuple[str, Optional[str]]:
    """(output table, value column) of the window's grid; MJ has no column."""
    if str(grid).upper() == mar.MJ:
        mj = next((g for g in ghr._grids(conn) if str(g["GRID"]).upper() == mar.MJ), None)
        return (mj or {}).get("OUTPUT_TABLE") or "ARS_GRID_MJ", None
    s = next((x for x in need._grid_specs(conn) if x["GRID"].upper() == str(grid).upper()), None)
    if not s:
        raise ValueError(f"Grid {grid} is not an Active grid with a table column.")
    return s["TABLE"], s["COLUMN"]


def _today_stores(conn, maj_cat: str, grid: str) -> Dict[tuple, Dict[str, Any]]:
    """{(WERKS, value): MBQ, STK, REQ_REM, ACS_D, OPT_CNT} from the grid table —
    the rows the window's REQ_REM (100%) adds up."""
    table, col = _grid_table(conn, grid)
    have = {r[0].upper() for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"), {"t": table}).fetchall()}
    num = lambda c: f"TRY_CAST([{c}] AS FLOAT)" if c in have else "CAST(NULL AS FLOAT)"  # noqa: E731
    v = need._val_sql(col) if col else f"N'{MJ_VALUE}'"
    # PCS / OPTION as the listing uses it (option slot plan point 5): ACS_D × GR when
    # rule LST_ONE_GROWTH is on, the column as it is when off (today).
    from app.services import one_growth as OG
    acs = OG.acs_sql(num("ACS_D"), "[DISP_GR_DGR]" if "DISP_GR_DGR" in have else None, OG.is_on())
    rows = conn.execute(text(f"""
        SELECT WERKS, {v if col else f'MAX({v})'} AS v, SUM({num('MBQ')}), SUM(ISNULL({num('STK_TTL')}, 0)),
               MAX({acs}), SUM({num('OPT_CNT')})
        FROM [{table}] WITH (NOLOCK)
        WHERE MAJ_CAT = :mc
        GROUP BY WERKS{', ' + v if col else ''}"""), {"mc": maj_cat}).fetchall()
    out = {}
    for w, x, mbq, stk, acs, cnt in rows:
        mbq, stk = _f(mbq), _f(stk)
        req = max(mbq - stk, 0.0)
        out[(fit._w(w), x)] = {"WERKS": fit._w(w), "MBQ": round(mbq), "STK": round(stk), "REQ_REM": round(req),
                               "ACS_D": _f(acs) if acs is not None else None,
                               "OPT_CNT": round(_f(cnt)) if cnt is not None else None,
                               "OPTS_REQUIRED": options_required(round(req), _f(acs) if acs is not None else None)}
    return out


def _store_opts(conn, batch_id: str, maj_cat: str) -> Dict[str, Dict[str, Any]]:
    """Every store's options of the run (STOPT rows saved with the review's read)."""
    rows = conn.execute(text(f"""
        SELECT WERKS, DATA FROM {mar.STOPT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND MAJ_CAT = :mc AND VERSION = :v
    """), {"b": batch_id, "mc": maj_cat, "v": fit.FIT_VERSION}).fetchall()
    return {fit._w(w): json.loads(gzip.decompress(bytes(d)).decode("utf-8")) for w, d in rows}


def _option_sizes(res: Dict[str, Any], fk: str, rule: Dict[str, Any],
                  plan: Optional[Dict[str, float]] = None) -> Dict[str, Dict[str, Any]]:
    """{GA|CLR: VALUE, SIZES, SIZES_LEFT, LEFT, SIZE_OK} over every RDC. SIZE_OK by
    the run's size check: COUNT — size_ok; CONT — size_ok_cont on the CO plan."""
    left: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    val: Dict[str, str] = {}
    sz: Dict[str, str] = {}
    for v in res.get("variants", []):
        ok = f"{v['GEN_ART_NUMBER']}|{v['CLR']}"
        left[ok][str(v["VAR_ART"])] += _f(v["LEFT"])
        val[ok] = (v.get("VALS") or {}).get(fk, "")
        sz[str(v["VAR_ART"])] = v.get("SZ") or ""
    cont = rule.get("MODE") == "CONT"
    out = {}
    for ok, by_v in left.items():
        n, k = len(by_v), sum(1 for q in by_v.values() if q >= 1)
        good = (size_ok_cont([sz.get(va, "") for va, q in by_v.items() if q >= 1], plan or {}, rule.get("CONT", 0.0))
                if cont else size_ok(n, k, rule["PCT"], rule["MIN_SIZES"]))
        out[ok] = {"VALUE": val[ok], "SIZES": n, "SIZES_LEFT": k, "LEFT": round(sum(max(q, 0.0) for q in by_v.values())),
                   "SIZE_OK": good}
    return out


def _at_store(so: Dict[str, Any], ok: str) -> Dict[str, Any]:
    """The option at one store after the run: stock (listing's, else the
    allocator's OPT_MBQ − OPT_REQ), option MBQ, shipped."""
    a, lr = (so.get("a") or {}).get(ok), (so.get("l") or {}).get(ok)
    a = dict(zip(fit._SO_A, a)) if a else None
    lr = dict(zip(fit._SO_L, lr)) if lr else None
    mbq = _f(a["OPT_MBQ"]) if a else (_f(lr["OPT_MBQ"]) if lr else 0.0)
    ship = _f(a["SHIP"]) if a else 0.0
    if lr:
        stk = _f(lr["STK_TTL"])
    elif a:
        stk = fit._opt_stk(a["OPT_MBQ"], a["OPT_REQ"])
        stk = mbq if stk is None else stk                  # OPT_REQ 0: at (or above) its MBQ
    else:
        stk = 0.0
    after = stk + ship
    return {"ON": bool(a or lr), "MBQ": mbq, "STK": stk, "SHIP": ship, "AFTER": after, "HELD": after > 0}


def _compute(conn, maj_cat: str, grid: str) -> Dict[str, Any]:
    t0 = time.time()
    mc = str(maj_cat).strip()
    fk = fit_key(grid)
    today = _today_stores(conn, mc, grid)
    run, skipped = last_run(conn, mc)
    base = {"maj_cat": mc, "grid": grid, "fit_grid": fk, "run": run, "skipped": skipped, "size_rule": None}
    per_val: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "STORES_SHORT": 0, "OPTS_REQUIRED": 0, "NO_ACS_D": 0, "ACS_SUM": 0.0, "ACS_N": 0})
    for (w, x), st in today.items():
        t = per_val[x]
        if st["REQ_REM"] > 0:
            t["STORES_SHORT"] += 1
            if st["OPTS_REQUIRED"] is None:
                t["NO_ACS_D"] += 1
            else:
                t["OPTS_REQUIRED"] += st["OPTS_REQUIRED"]
                t["ACS_SUM"] += st["ACS_D"]
                t["ACS_N"] += 1
    stores: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    if run is None:
        for (w, x), st in today.items():
            stores[x].append({**st, "VALUE": x})
        values = {x: {**t, "PCS_PER_OPT": round(t["ACS_SUM"] / t["ACS_N"], 1) if t["ACS_N"] else None}
                  for x, t in per_val.items()}
        return {**base, "values": values, "stores": dict(stores), "options": {},
                "seconds": round(time.time() - t0, 1)}

    bid = run["BATCH_ID"]
    res = fit.fit_all(conn, bid, mc)
    if fk not in res["fits"]:
        raise ValueError(f"Grid {fk} was not on run {bid}'s listing.")
    rule = _size_rule(conn, bid)
    gf = res["fits"][fk]
    so_all = _store_opts(conn, bid, mc)
    osz = _option_sizes(res, fk, rule, _co_size_plan(conn, mc) if rule.get("MODE") == "CONT" else None)
    win = (lambda x: MJ_VALUE) if fk == mar.MJ else (lambda x: x)            # review value → window value
    run_st: Dict[tuple, Dict[str, Any]] = {}
    for x, rows in gf["stores"].items():
        for r in rows:
            run_st[(r["WERKS"], win(x))] = r
    fitv = {win(v["GRID_VAL"]): v for v in gf["values"]}
    rdc_of = {r["WERKS"]: r.get("RDC") for r in res["fits"][mar.MJ]["stores"].get("", [])}
    # options of each window value with MSA (the review's option list)
    opts_of: Dict[str, List[str]] = defaultdict(list)
    for o in res.get("options", []):
        if fit._available(o):
            ok = f"{o['GEN_ART_NUMBER']}|{o['CLR']}"
            opts_of[win((o.get("VALS") or {}).get(fk, ""))].append(ok)

    for key in set(today) | set(run_st):
        w, x = key
        st = today.get(key) or {"WERKS": w, "MBQ": 0, "STK": 0, "REQ_REM": 0, "ACS_D": None, "OPT_CNT": None,
                                "OPTS_REQUIRED": 0, "NOT_IN_GRID": True}
        rs = run_st.get(key) or {}
        so = so_all.get(w, {})
        held = new = 0
        for ok in opts_of.get(x, []):
            at = _at_store(so, ok)
            held += at["HELD"]
            new += (not at["HELD"]) and osz.get(ok, {}).get("SIZE_OK", False)
        stores[x].append({**st, "VALUE": x, "RDC": rs.get("RDC") or rdc_of.get(w), "IN_RUN": bool(rs) or w in rdc_of,
                          "DISPATCHED": round(_f(rs.get("SHIP_QTY"))), "COULD_GO": int(rs.get("GO") or 0),
                          "MSA_OPTS_HELD": held, "NEW_OPTS": new})
    values = {}
    for x in set(per_val) | set(fitv) | set(opts_of):
        t = per_val[x]
        fv = fitv.get(x) or {}
        oks = [ok for ok, z in osz.items() if win(z["VALUE"]) == x and z["LEFT"] >= 1]
        rows = stores.get(x, [])
        values[x] = {**t, "PCS_PER_OPT": round(t["ACS_SUM"] / t["ACS_N"], 1) if t["ACS_N"] else None,
                     "DISPATCHED": sum(r["DISPATCHED"] for r in rows),
                     "STORES_DISPATCHED": sum(1 for r in rows if r["DISPATCHED"] > 0),
                     "COULD_GO": int(fv.get("FIT") or 0), "LEFT": int(fv.get("LEFT") or 0),
                     "OPTS_LEFT": len(oks), "OPTS_SIZE_OK": sum(1 for ok in oks if osz[ok]["SIZE_OK"]),
                     "MSA_OPTS": len(opts_of.get(x, [])),
                     "NEW_OPTS_SHORT": sum(r["NEW_OPTS"] for r in rows if r["REQ_REM"] > 0)}
    logger.info(f"[grid-hier-depth] {mc} × {grid}: run {bid}, {len(today)} grid rows, {len(so_all)} store option rows "
                f"in {time.time() - t0:.1f}s")
    return {**base, "size_rule": rule, "values": values, "stores": dict(stores), "options": osz,
            "pooled": res.get("pooled"), "seconds": round(time.time() - t0, 1)}


def _data(conn, maj_cat: str, grid: str) -> Dict[str, Any]:
    key = (str(maj_cat).strip().upper(), str(grid).strip().upper())
    with _lock:
        hit = _cache.get(key)
        if hit is not None and time.time() - hit["_at"] < _TTL:
            _cache.move_to_end(key)
            return hit
    d = _compute(conn, maj_cat, grid)
    d["_at"] = time.time()
    d["computed_at"] = ghr._fmt_at(ghr.now_ist())
    with _lock:
        _cache[key] = d
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return d


def depth(conn, maj_cat: str, grid: str) -> Dict[str, Any]:
    """GET /by-grid/depth: the run and option figures of every value."""
    d = _data(conn, maj_cat, grid)
    return {k: d[k] for k in ("maj_cat", "grid", "fit_grid", "run", "skipped", "size_rule", "values",
                              "computed_at", "seconds")}


def depth_stores(conn, maj_cat: str, grid: str, value: str) -> Dict[str, Any]:
    """GET /by-grid/depth/stores: one value's stores (today's need and option
    count, the run's dispatched / could still go and MSA options at the store)
    and the value's options with stock left after the run."""
    d = _data(conn, maj_cat, grid)
    x = str(value or "").strip().upper()
    rows = mar.enrich_stores(conn, [dict(r) for r in d["stores"].get(x, [])])
    rows.sort(key=lambda r: (-r["REQ_REM"], -r.get("DISPATCHED", 0), r["WERKS"]))
    win = (lambda v: MJ_VALUE) if d["fit_grid"] == mar.MJ else (lambda v: v)
    opts = [{"OPTION": ok, **z} for ok, z in d["options"].items() if win(z["VALUE"]) == x and z["LEFT"] >= 1]
    opts.sort(key=lambda z: -z["LEFT"])
    return {"maj_cat": d["maj_cat"], "grid": d["grid"], "value": x, "run": d["run"], "size_rule": d["size_rule"],
            "summary": d["values"].get(x), "stores": rows, "options_left": opts}


def depth_store_options(conn, maj_cat: str, grid: str, value: str, werks: str) -> Dict[str, Any]:
    """GET /by-grid/depth/store-options: every MSA option of the value at one
    store (msa_alloc_fit.store_msa_options) with its sizes left and size rule."""
    d = _data(conn, maj_cat, grid)
    if not d["run"]:
        raise ValueError("No approved allocation run has this MAJ_CAT — nothing to show per option.")
    x = str(value or "").strip().upper()
    fk = d["fit_grid"]
    out = fit.store_msa_options(conn, d["run"]["BATCH_ID"], d["maj_cat"], fk, None if fk == mar.MJ else x, werks)
    for it in out["items"]:
        z = d["options"].get(f"{it['GEN_ART_NUMBER']}|{it['CLR']}") or {}
        it.update(SIZES=z.get("SIZES"), SIZES_LEFT=z.get("SIZES_LEFT"), SIZE_OK=z.get("SIZE_OK"))
        stk = fit._f(it.get("OPT_STK")) if it.get("OPT_STK") is not None else None
        it["STK_AFTER"] = None if stk is None else stk + fit._f(it.get("SHIP_QTY"))
        mbq = fit._f(it.get("OPT_MBQ"))
        it["AT_MBQ"] = bool(mbq > 0 and it["STK_AFTER"] is not None and it["STK_AFTER"] >= mbq)
    today = next((r for r in d["stores"].get(x, []) if r["WERKS"] == fit._w(werks)), None)
    return {**out, "run": d["run"], "size_rule": d["size_rule"], "value": x, "today": today}


def depth_option_sizes(conn, maj_cat: str, grid: str, value: str, werks: str, gen_art, clr: str) -> Dict[str, Any]:
    """GET /by-grid/depth/option-sizes: one option at one store, size by size
    (VAR_ART): the run's MSA and stock left (all RDCs), the allocator's row at
    the store (size MBQ, store size stock, size need, dispatched, held, status,
    rule, remark) and what could still go in the size (the review's whole
    pieces for this grid). An option that never reached the allocator at the
    store has no size rows there: the listing's gate and option need come back
    as `listing` instead."""
    d = _data(conn, maj_cat, grid)
    if not d["run"]:
        raise ValueError("No approved allocation run has this MAJ_CAT — nothing to show per size.")
    bid, mc, fk = d["run"]["BATCH_ID"], d["maj_cat"], d["fit_grid"]
    w, ga, c = fit._w(werks), fit._art(gen_art), fit._clr(clr)
    if ga is None:
        raise ValueError("gen_art must be a number")
    res = fit.fit_all(conn, bid, mc)
    gf = res["fits"][fk]
    sizes: Dict[str, Dict[str, Any]] = {}
    for v in res.get("variants", []):
        if v["GEN_ART_NUMBER"] != ga or v["CLR"] != c:
            continue
        z = sizes.setdefault(str(v["VAR_ART"]), {"VAR_ART": str(v["VAR_ART"]), "SZ": v["SZ"], "MSA": 0.0, "LEFT": 0.0,
                                                 "SZ_MBQ": None, "SZ_STK": None, "SZ_REQ": None, "SHIP_QTY": 0.0,
                                                 "HOLD_QTY": 0.0, "STATUS": None, "REASON": "", "REMARKS": None,
                                                 "ASKED_LEFT": 0.0, "COULD_GO": 0, "IN_ALLOC": False})
        z["MSA"] += _f(v["MSA"])
        z["LEFT"] += _f(v["LEFT"])
    for s, _x, vv, _rd, _sg, rs, q, a, _inf in gf["cells"]:
        if s == w and str(vv) in sizes:
            z = sizes[str(vv)]
            z["COULD_GO"] += int(q)
            z["REASON"] = z["REASON"] or rs
    rows = fit._option_rows(conn, bid, mc, res["by_size"])
    for t in rows["alloc"].get((ga, c), []):
        r = dict(zip(fit._A_FIELDS, t))
        if fit._w(r["WERKS"]) != w:
            continue
        z = sizes.get(str(r["V"]).strip().upper()) or sizes.get(str(r["V"]))
        if z is None:                                 # a size with no MSA row in the run
            z = sizes.setdefault(str(r["V"]), {"VAR_ART": str(r["V"]), "SZ": r["SZ"], "MSA": 0.0, "LEFT": 0.0,
                                               "SHIP_QTY": 0.0, "HOLD_QTY": 0.0, "REASON": "", "COULD_GO": 0,
                                               "ASKED_LEFT": 0.0})
        szq, ship = _f(r["SZ_REQ"]), _f(r["SHIP_QTY"])
        done = str(r["ALLOC_STATUS"] or "").strip().upper() == "ALLOCATED"
        z.update(SZ=z.get("SZ") or r["SZ"], SZ_MBQ=r["SZ_MBQ"], SZ_STK=r["SZ_STK"], SZ_REQ=szq,
                 SHIP_QTY=z.get("SHIP_QTY", 0.0) + ship, HOLD_QTY=z.get("HOLD_QTY", 0.0) + _f(r["HOLD_QTY"]),
                 STATUS=r["ALLOC_STATUS"], REMARKS=r["ALLOC_REMARKS"], IN_ALLOC=True,
                 ASKED_LEFT=szq - ship if not done and szq > ship else 0.0,
                 REASON="" if done else (r["REASON"] or z.get("REASON") or ""))
    listing = None
    for t in rows["listing"].get((ga, c), []):
        r = dict(zip(fit._L_FIELDS, t))
        if fit._w(r["WERKS"]) == w:
            listing = {"REASON": r["REASON"], "OPTION_NEED": _f(r["REQ"]), "OPT_TYPE": r["OPT_TYPE"],
                       "OPT_MBQ": r["OPT_MBQ"], "STK_TTL": r["STK_TTL"]}
            break
    out = sorted(sizes.values(), key=lambda z: (size_rank(z.get("SZ")), z["VAR_ART"]))
    for z in out:
        z["LEFT"], z["MSA"] = round(z["LEFT"]), round(z["MSA"])
        if not z.get("IN_ALLOC"):
            z["STATUS"] = "NOT IN ALLOCATION"
            z["REASON"] = z["REASON"] or (listing or {}).get("REASON") or ""
    opt = d["options"].get(f"{ga}|{c}") or {}
    return {"maj_cat": mc, "grid": d["grid"], "value": str(value or "").strip().upper(), "werks": w,
            "gen_art": ga, "clr": c, "run": d["run"], "size_rule": d["size_rule"], "listing": listing,
            "option": {"SIZES": opt.get("SIZES"), "SIZES_LEFT": opt.get("SIZES_LEFT"), "SIZE_OK": opt.get("SIZE_OK"),
                       "LEFT": opt.get("LEFT")},
            "sizes": out}
