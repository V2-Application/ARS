"""
MSA vs Alloc review — could the stock left still go, size by size, and what
stopped it.

For one MAJ_CAT of a batch, every grid value's stock left is matched to what
the stores still asked for in the same size:

  left(v)   = FNL_Q of variant v (MSA snapshot, ARTICLE_NUMBER) − Σ POOL_CONSUMED
              of v (alloc snapshot). Per RDC (stock left at an RDC, used = drawn
              from it: SRC_RDC, else the store's RDC) when the run never drew
              stock across RDCs; pooled over the RDCs when it did — rows that
              consumed pool with SRC_RDC ≠ RDC (20261024_111645_093: 48% of the
              pool used came from the other RDC).
  1 SIZE    alloc rows of v (of that RDC's stores when per RDC) with SZ_REQ >
            SHIP_QTY and status not ALLOCATED. FIT_SIZE = MIN(left, Σ unmet),
            shared over the rows' binding SKIP_REASON (msa_alloc_why's parsing)
            in proportion to their unmet quantity.
  2 LISTING what is still left of v goes to stores that never reached the
            allocator for its option (not listed / not eligible, MSA_FNL_Q > 0,
            requirement > 0). They have no size rows, so their option need
            (OPT_REQ_ROD, else OPT_REQ) is given to sizes by the option's size
            mix in the allocator (v's Σ SZ_REQ ÷ the option's; evenly over its
            variants when no store reached the allocator): FIT_LISTING =
            MIN(left, that share), shared over the listing reasons. An estimate.
  3 NO_NEED the rest — no store asked for that size of that option.

That is the size-level base (`compute`, cached per MAJ_CAT). The page's COULD
STILL GO is per grid (`grid_fit`, 2026-10-28): the same asks on sizes with stock
left, each store's asks in a value capped at its need left there in the grid
(plan − stock − shipped; MJ: the MAJ_CAT's), then each size at its stock left —
so a store whose plan for the value is met adds nothing. NO STORE NEEDS =
OVER_PLAN (asked beyond the plan) + NOT_ASKED (sizes nobody asked for). Every
piece of could still go has the rule that stopped it (REASONS).
Every MSA article (size) × RDC is returned too (`variants`: MSA, USED, LEFT,
its size need, its share of the listing need, the split and rules, and its value
per grid), so a value's figures can be checked article by article.
A variant's grid value is its article's value on the run's listing (as MSA_QTY
in the build); CLR from the MSA row; '' for MJ; an article not on the listing →
(NOT LISTED). Snapshots without ARTICLE_NUMBER (MSA) or VAR_ART (alloc) are
matched per option (GEN_ART_NUMBER × CLR) instead of per size.
Read live per MAJ_CAT (one listing scan, ~10–30 s) and kept in memory.

`detail` opens one option (or one size of it) store by store for a grid: every
allocator row (what the store asked for in the size, what it got, the rule on
the rest) and every store the option never reached the allocator in (option
need × the size's share, SHARE); COULD_GO is the ask within the store's need
left and the size's stock left (`grid_fit`), so the stores add up to the
article's could still go and, rule by rule, to its REASONS. A MAJ_CAT's store
rows are read once (~10–30 s) and kept in memory for its next options.

`value_stores` turns a grid value's stock left into stores and sizes: every
store with what it could still take of the value's sizes (the `detail` rows of
the value's options, added up per store — they add up to the value's could still
go and its REASONS), its plan and stock for the value (the grid's store rows)
and whether the value needs anything there (SEG: plan met, no plan, short); and
every size with stock no store asked for (its no store needs, how many stores
asked for it and how many already hold enough of it).

`national_options` (2026-10-29) lists the MAJ_CAT's MSA options and sizes over
every RDC — MSA (and by RDC), shipped, held, MSA left, the stores, still needed,
could still go (MJ) — so Σ MSA left = the MAJ_CAT's MSA_REM. `store_msa_options`
puts every MSA option (all RDCs, not only the store's) against one store: what
the allocator did with it there, else why the listing kept it out, else not on
the store's listing; Σ MSA left = the MAJ_CAT's (or the grid value's) MSA_REM.
Each store's options are saved with the MAJ_CAT's one read (STOPT_TABLE, one
row per store), so a store opens with one keyed read. Every option carries its
variants at closing (2026-11-03): sizes with MSA left after the run / sizes with
MSA at run time, every RDC.

`store_grids` (2026-11-03) reads one store's MJ_REQ_REM grid by grid: per grid
the values it is still short in (plan, stock, shipped, need left) and the
options that would fill them — CEIL(need left ÷ ACS_D), Grid Hierarchy's
OPTIONS REQUIRED — from the same one read. Both list only options
with MSA (an option that used more than its MSA stays, so the sums still tie).

Size plan (`_size_plan`, 2026-10-29): the Grid Builder's MBQ chain with SZ as
the grid's dimension — CONT = the store's Master_CONT_SZ row, else the company
('CO') row (the grid's lookup + CO fallback), DISP_Q = ROUND(MJ DISP_Q × CONT),
MBQ@100% = ROUND(MJ MBQ@100% × CONT) (MJ_CONT is 1, so MJ_MBQ_ORIG is the raw
MBQ), MBQ@growth = ROUND(that × growth %), as the listing grows every grid;
stock = the size grid ARS_GRID_MJ_SZ, need = MAX(MBQ − stock, 0), shipped /
held from the allocator rows of the size, need left = MAX(need − shipped, 0)
and the store's MJ requirement left split over its sizes as the grid values'
MJ_REQ_REM. 'A' / 'NA' are a full option: 100% in a MAJ_CAT without real sizes,
0 beside real sizes (their 1.0 in the curve would plan the MAJ_CAT twice);
SZ_APPLICABLE 'N' shares evenly over its sizes.
"""
from __future__ import annotations

import gzip
import json
import math
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.services import msa_alloc_review as mar
from app.services import msa_alloc_why as why

NO_NEED = "NO_NEED"
POOLED = "*"   # RDC key when the run drew stock across RDCs

_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_CACHE_MAX = 40
_lock = threading.Lock()


def _clr(v) -> str:
    return mar.BLANK if v is None or str(v).strip() == "" else str(v).strip().upper()


def _art(v) -> Optional[int]:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def _cross_rdc(conn, src: "mar.Sources", mc: str, acols: set) -> bool:
    """The run drew stock from another RDC than the store's for this MAJ_CAT."""
    if "SRC_RDC" not in acols:
        return False
    return bool(conn.execute(text(f"""
        SELECT TOP 1 1 FROM {mar._q(src.alloc)} A WITH (NOLOCK)
        WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT = :mc
          AND ISNULL(A.POOL_CONSUMED, 0) > 0
          AND ISNULL(NULLIF(LTRIM(RTRIM(A.SRC_RDC)), N''), A.RDC) <> A.RDC
    """), src.bind(mc=mc)).first())


def compute(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    """{grids: {grid: [{GRID_VAL, LEFT, FIT_SIZE, FIT_LISTING, FIT, NO_NEED, REASONS}]},
        variants: [one row per MSA article (size) × RDC, with VALS = its value per grid],
        pooled, by_size, seconds}"""
    t0 = time.time()
    src = mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    grids = mar.usable_grids(conn, src)
    lcols = mar._cols(conn, src.listing)
    acols = mar._cols(conn, src.alloc) if src.alloc else set()
    mcols = mar._cols(conn, src.msa)
    by_size = "ARTICLE_NUMBER" in mcols and "VAR_ART" in acols
    pooled = bool(src.alloc) and _cross_rdc(conn, src, maj_cat, acols)
    p = src.bind(mc=maj_cat)

    rkey = lambda r: POOLED if pooled else (r or "")                      # noqa: E731
    vkey = lambda v: str(v).strip().upper()                                # noqa: E731
    info: Dict[str, Dict[str, Any]] = {}                   # variant → article, CLR, size, desc
    msa_q: Dict[tuple, float] = defaultdict(float)         # (variant, rdc) → run-time MSA
    used_q: Dict[tuple, float] = defaultdict(float)        # (variant, rdc) → pool drawn

    def note(v: str, ga, clr, sz=None, desc=None) -> None:
        e = info.setdefault(v, {"GA": _art(ga), "CLR": _clr(clr), "SZ": None, "DESC": None})
        e["SZ"] = e["SZ"] or sz
        e["DESC"] = e["DESC"] or desc

    # Stock of the MAJ_CAT: variant (or option) × RDC.
    vkey_m = "M.ARTICLE_NUMBER" if by_size else "CONCAT(M.GEN_ART_NUMBER, N'|', M.CLR)"
    sz_m = "MAX(M.SZ)" if "SZ" in mcols and by_size else "CAST(NULL AS NVARCHAR(50))"
    desc_m = "MAX(M.GEN_ART_DESC)" if "GEN_ART_DESC" in mcols else "CAST(NULL AS NVARCHAR(200))"
    for r in conn.execute(text(f"""
        SELECT {vkey_m} AS V, M.GEN_ART_NUMBER AS GA, M.CLR, M.RDC, {sz_m} AS SZ, {desc_m} AS DESCR,
               SUM(CAST(ISNULL(M.FNL_Q, 0) AS FLOAT)) AS MSA
        FROM {mar._q(src.msa)} M WITH (NOLOCK)
        WHERE {src.where('M', 'msa')} AND M.MAJ_CAT = :mc
        GROUP BY {vkey_m}, M.GEN_ART_NUMBER, M.CLR, M.RDC
    """), p).mappings():
        k = vkey(r["V"])
        msa_q[(k, rkey(r["RDC"]))] += float(r["MSA"] or 0)
        note(k, r["GA"], r["CLR"], r["SZ"], r["DESCR"])

    unmet: Dict[tuple, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    sz_req: Dict[str, float] = defaultdict(float)          # variant → Σ SZ_REQ (size mix)
    if src.alloc:
        vkey_a = "A.VAR_ART" if by_size else "CONCAT(A.GEN_ART_NUMBER, N'|', A.CLR)"
        used_rdc = ("ISNULL(NULLIF(LTRIM(RTRIM(A.SRC_RDC)), N''), A.RDC)" if "SRC_RDC" in acols else "A.RDC")
        sz_a = "MAX(A.SZ)" if "SZ" in acols and by_size else "CAST(NULL AS NVARCHAR(50))"
        for r in conn.execute(text(f"""
            SELECT {vkey_a} AS V, {used_rdc} AS RDC, MAX(A.GEN_ART_NUMBER) AS GA, MAX(A.CLR) AS CLR, {sz_a} AS SZ,
                   SUM(CAST(ISNULL(A.POOL_CONSUMED, 0) AS FLOAT)) AS USED,
                   SUM(CAST(ISNULL(A.SZ_REQ, 0) AS FLOAT)) AS SZQ
            FROM {mar._q(src.alloc)} A WITH (NOLOCK)
            WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT = :mc
            GROUP BY {vkey_a}, {used_rdc}
        """), p).mappings():
            k = vkey(r["V"])
            used_q[(k, rkey(r["RDC"]))] += float(r["USED"] or 0)
            sz_req[k] += float(r["SZQ"] or 0)
            note(k, r["GA"], r["CLR"], r["SZ"])
        for r in conn.execute(text(f"""
            SELECT {vkey_a} AS V, A.RDC, rs.code AS REASON,
                   SUM(CAST(A.SZ_REQ AS FLOAT) - CAST(ISNULL(A.SHIP_QTY, 0) AS FLOAT)) AS UNMET
            FROM {mar._q(src.alloc)} A WITH (NOLOCK){why.skip_apply(acols)}
            WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT = :mc
              AND ISNULL(A.ALLOC_STATUS, N'') <> N'ALLOCATED' AND ISNULL(A.SZ_REQ, 0) > ISNULL(A.SHIP_QTY, 0)
            GROUP BY {vkey_a}, A.RDC, rs.code
        """), p).mappings():
            unmet[(vkey(r["V"]), rkey(r["RDC"]))][r["REASON"]] += float(r["UNMET"] or 0)

    # One listing scan: article → grid values, and the option need of stores the
    # option never reached the allocator in (by listing reason).
    attrs = sorted({g["attr"] for g in grids if g["attr"] and g["attr"].upper() != "CLR"})
    apply, reason, req, blocked = why._listing_bits(lcols)
    amax = "".join(f", MAX({mar.val_expr('L.' + mar._q(a))}) AS {mar._q(a)}" for a in attrs)
    art_vals: Dict[Optional[int], Dict[str, str]] = {}
    need_l: Dict[tuple, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in conn.execute(text(f"""
        SELECT L.GEN_ART_NUMBER AS GA, L.CLR, L.RDC,
               CASE WHEN {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0 THEN {reason} END AS REASON,
               SUM(CASE WHEN {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0 THEN {req} ELSE 0 END) AS REQ{amax}
        FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
        WHERE {src.where('L', 'listing')} AND L.MAJ_CAT = :mc
        GROUP BY L.GEN_ART_NUMBER, L.CLR, L.RDC,
                 CASE WHEN {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0 THEN {reason} END
    """), p).mappings():
        ga = _art(r["GA"])
        av = art_vals.setdefault(ga, {})
        for a in attrs:
            if r[a] is not None and (av.get(a) is None or r[a] > av[a]):   # MAX, as the build's art map
                av[a] = r[a]
        if r["REASON"] and float(r["REQ"] or 0) > 0:
            need_l[(ga, _clr(r["CLR"]), rkey(r["RDC"]))][r["REASON"]] += float(r["REQ"])

    def value_of(g: Dict[str, Any], ga: Optional[int], clr: str) -> str:
        if not g["attr"]:
            return ""
        if g["attr"].upper() == "CLR":
            return clr
        return art_vals.get(ga, {}).get(g["attr"]) or mar.NOT_LISTED

    # Size mix of each option: a variant's share of the option's size requirement
    # (over the variants that have stock, as the stock is what gets shared).
    stocked = {v for (v, _r) in msa_q}
    opt_sz: Dict[tuple, float] = defaultdict(float)
    opt_n: Dict[tuple, int] = defaultdict(int)
    for v in stocked:
        o = (info[v]["GA"], info[v]["CLR"])
        opt_sz[o] += sz_req.get(v, 0.0)
        opt_n[o] += 1

    def share(v: str) -> float:
        o = (info[v]["GA"], info[v]["CLR"])
        return sz_req.get(v, 0.0) / opt_sz[o] if opt_sz[o] > 0 else 1.0 / opt_n[o]

    # Per variant × RDC: 1 size need, 2 option need of listing-blocked stores, 3 the rest.
    variants: List[Dict[str, Any]] = []
    for key in sorted(set(msa_q) | set(used_q)):
        v, rdc = key
        e = info[v]
        q = msa_q.get(key, 0.0) - used_q.get(key, 0.0)
        u = unmet.get(key, {})
        w = share(v) if v in stocked else 0.0
        nl = need_l.get((e["GA"], e["CLR"], rdc), {})
        row = {"VAR_ART": v, "GEN_ART_NUMBER": e["GA"], "CLR": e["CLR"], "SZ": e["SZ"], "DESC": e["DESC"],
               "RDC": "ALL" if pooled else rdc, "MSA": msa_q.get(key, 0.0), "USED": used_q.get(key, 0.0),
               "LEFT": q, "SIZE_NEED": sum(u.values()), "LIST_NEED": sum(nl.values()) * w, "SHARE": w,
               "FIT_SIZE": 0.0, "FIT_LISTING": 0.0, "NO_NEED": 0.0, "_r": defaultdict(float)}
        if q > 0 and v in stocked:
            tot = sum(u.values())
            fit = min(q, tot)
            for rs, x in u.items():
                if fit > 0 and x > 0:
                    row["_r"][("ALLOC", rs)] += fit * x / tot
            row["FIT_SIZE"] = fit
            q2 = q - fit
            tot2 = sum(nl.values()) * w
            fit2 = min(q2, tot2)
            for rs, x in nl.items():
                if fit2 > 0 and x > 0:
                    row["_r"][("LISTING", rs)] += fit2 * x * w / tot2
            row["FIT_LISTING"] = fit2
            row["NO_NEED"] = q2 - fit2
        row["FIT"] = row["FIT_SIZE"] + row["FIT_LISTING"]
        row["REASONS"] = [{"STAGE": s, "REASON": rs, "QTY": x}
                          for (s, rs), x in sorted(row.pop("_r").items(), key=lambda kv: -kv[1])]
        row["VALS"] = {g["grid"]: value_of(g, e["GA"], e["CLR"]) for g in grids}
        variants.append(row)

    # Grid values: the variants' stock left that is > 0, split the same way.
    out: Dict[str, List[Dict[str, Any]]] = {}
    for g in grids:
        rows: Dict[str, Dict[str, Any]] = {}
        for vr in variants:
            if vr["LEFT"] <= 0 or vr["VAR_ART"] not in stocked:
                continue
            gv = vr["VALS"][g["grid"]]
            e = rows.setdefault(gv, {"GRID_VAL": gv, "LEFT": 0.0, "FIT_SIZE": 0.0, "FIT_LISTING": 0.0,
                                     "NO_NEED": 0.0, "_r": defaultdict(float)})
            for k in ("LEFT", "FIT_SIZE", "FIT_LISTING", "NO_NEED"):
                e[k] += vr[k]
            for x in vr["REASONS"]:
                e["_r"][(x["STAGE"], x["REASON"])] += x["QTY"]
        for e in rows.values():
            e["FIT"] = e["FIT_SIZE"] + e["FIT_LISTING"]
            e["REASONS"] = [{"STAGE": s, "REASON": rs, "QTY": q}
                            for (s, rs), q in sorted(e.pop("_r").items(), key=lambda kv: -kv[1])]
        out[g["grid"]] = sorted(rows.values(), key=lambda e: -e["LEFT"])
    res = {"grids": out, "variants": variants, "pooled": pooled, "by_size": by_size,
           "seconds": round(time.time() - t0, 1)}
    logger.info(f"[msa-alloc] size fit {batch_id} {maj_cat}: pooled={pooled} by_size={by_size} "
                f"{len(variants)} variants in {res['seconds']}s")
    return res


def size_fit(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    key = (batch_id, maj_cat)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    res = compute(conn, batch_id, maj_cat)
    with _lock:
        _cache[key] = res
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return res


# Columns shown store by store, when the snapshot has them.
_ALLOC_DETAIL = ("OPT_TYPE", "ST_RANK", "OPT_MBQ", "OPT_REQ", "SZ_MBQ", "SZ_STK", "SZ_REQ", "SHIP_QTY",
                 "HOLD_QTY", "POOL_CONSUMED", "ALLOC_STATUS", "ALLOC_ROUND", "ALLOC_REMARKS")
_LIST_DETAIL = ("OPT_TYPE", "ST_RANK", "OPT_MBQ", "STK_TTL", "MSA_FNL_Q")
_A_FIELDS = ("WERKS", "RDC", "SRC_RDC", "V", "SZ", "REASON") + _ALLOC_DETAIL
_L_FIELDS = ("WERKS", "RDC", "REASON", "REQ") + _LIST_DETAIL

# Store rows of a MAJ_CAT by option, read once: the snapshots are heaps with a
# SESSION_ID index only, so one option costs as much to read as the whole MAJ_CAT.
_rows_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_ROWS_MAX = 4


def _pick(cols: set, want, alias: str) -> str:
    return ", ".join(f"{alias}.{mar._q(c)} AS {mar._q(c)}" if c in cols else f"NULL AS {mar._q(c)}"
                     for c in want)


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _option_rows(conn, batch_id: str, maj_cat: str, by_size: bool) -> Dict[str, Any]:
    """{alloc: {(GA, CLR): [_A_FIELDS tuples]}, listing: {(GA, CLR): [_L_FIELDS tuples]}}:
    every allocator row of the MAJ_CAT, and the stores each option never reached
    the allocator in (the filter of `compute`'s listing need)."""
    key = (batch_id, maj_cat)
    with _lock:
        if key in _rows_cache:
            _rows_cache.move_to_end(key)
            return _rows_cache[key]
    t0 = time.time()
    src = mar.resolve_sources(conn, batch_id)
    p = src.bind(mc=maj_cat)
    alloc: Dict[tuple, list] = defaultdict(list)
    listing: Dict[tuple, list] = defaultdict(list)
    if src.alloc:
        acols = mar._cols(conn, src.alloc)
        vkey_a = "A.VAR_ART" if by_size else "CONCAT(A.GEN_ART_NUMBER, N'|', A.CLR)"
        src_rdc = ("ISNULL(NULLIF(LTRIM(RTRIM(A.SRC_RDC)), N''), A.RDC)" if "SRC_RDC" in acols else "A.RDC")
        sz = "A.SZ" if "SZ" in acols else "CAST(NULL AS NVARCHAR(50))"
        for r in conn.execute(text(f"""
            SELECT A.GEN_ART_NUMBER AS GA, A.CLR AS CLR_, A.WERKS, A.RDC, {src_rdc} AS SRC_RDC, {vkey_a} AS V,
                   {sz} AS SZ, rs.code AS REASON, {_pick(acols, _ALLOC_DETAIL, 'A')}
            FROM {mar._q(src.alloc)} A WITH (NOLOCK){why.skip_apply(acols)}
            WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT = :mc
        """), p):
            alloc[(_art(r[0]), _clr(r[1]))].append(tuple(r[2:]))
    if src.listing:
        lcols = mar._cols(conn, src.listing)
        apply, reason, req, blocked = why._listing_bits(lcols)
        for r in conn.execute(text(f"""
            SELECT L.GEN_ART_NUMBER AS GA, L.CLR AS CLR_, L.WERKS, L.RDC, {reason} AS REASON, {req} AS REQ,
                   {_pick(lcols, _LIST_DETAIL, 'L')}
            FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
            WHERE {src.where('L', 'listing')} AND L.MAJ_CAT = :mc
              AND {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0
        """), p):
            listing[(_art(r[0]), _clr(r[1]))].append(tuple(r[2:]))
    res = {"alloc": dict(alloc), "listing": dict(listing)}
    logger.info(f"[msa-alloc] option rows {batch_id} {maj_cat}: {sum(map(len, alloc.values()))} alloc, "
                f"{sum(map(len, listing.values()))} listing in {time.time() - t0:.1f}s")
    with _lock:
        _rows_cache[key] = res
        while len(_rows_cache) > _ROWS_MAX:
            _rows_cache.popitem(last=False)
    return res


# ---------------------------------------------------------------------------
# The page's could still go (2026-10-28): every grid of a MAJ_CAT at once, in
# whole pieces, from ONE read of the run — MSA, allocation and the listing twice
# (the snapshots are heaps with a SESSION_ID index only: every read of a MAJ_CAT
# scans the run) — kept in FIT_TABLE, so a MAJ_CAT is read once per batch, by
# whoever opens it first, and is instant for every reviewer after that.
#
# Per grid, value x of the grid, store s:
#   asks     size-level asks on sizes with stock left: allocator rows not
#            ALLOCATED (SZ_REQ − SHIP, rule = SKIP_REASON) and stores the option
#            never reached the allocator in (option need × the size's SHARE, rule
#            = the listing gate)
#   need     the store's need left in the value: <grid>_REQ − shipped in the value
#            (the review's store rows; MJ: the MAJ_CAT's)
#   caps     a store's asks in x at its need, then each size at its stock left
#            (pro rata); whole pieces: each value's total rounded once and shared
#            over its stores, each store's over its asks (largest remainder)
# COULD STILL GO = Σ pieces; NO STORE NEEDS = stock left − could still go =
# OVER_PLAN (asked beyond a met plan) + NOT_ASKED (beyond every ask).
# ---------------------------------------------------------------------------
FIT_VERSION = 8
_fit_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_FIT_MAX = 16
_fit_locks: Dict[tuple, threading.Lock] = {}
_A_X = ("GA", "CLR", "WERKS", "RDC", "SRC_RDC", "V", "SZ", "REASON", "POOL", "SZ_REQ", "SHIP", "STATUS",
        "OPT_TYPE", "SZ_MBQ", "SZ_STK", "REMARK", "OPT_MBQ", "OPT_REQ", "HOLD", "I_ROD")
# A store's option as the allocator and the listing saw it (STOPT_TABLE rows, compact).
_SO_A = ("OPT_TYPE", "OPT_MBQ", "OPT_REQ", "SZ_REQ", "SHIP", "HOLD", "ROWS", "ROWS_SHIPPED", "SZ_CNT", "STATUS",
         "REASON", "I_ROD")
_SO_L = ("OPT_TYPE", "OK", "LISTED", "ELIG", "REASON", "ALLOC_REASON", "OPT_MBQ", "STK_TTL", "REQ", "MSA_FNL_Q",
         "OPT_REQ", "I_ROD")      # REQ: the gates' need (OPT_REQ_ROD, else OPT_REQ); OPT_REQ: one round, as the allocator's
# A store x size of the size plan (fit_all "sz_plan" rows, compact).
SZ_PLAN_FIELDS = ("WERKS", "SZ", "SHARE", "SRC", "DISP_Q", "MBQ_ORIG", "MBQ", "STK", "REQ_ORIG", "REQ_OP",
                  "SHIP_QTY", "HOLD_QTY", "REQ_REM", "MJ_REQ_REM")
SZ_FULL = {"A", "NA"}            # a full option, not a size (1SZ FULL_OPT)
_L_X = ("GA", "CLR", "WERKS", "RDC", "REASON", "REQ", "OPT_TYPE", "OPT_MBQ", "STK_TTL")


def _w(v) -> str:
    return str(v or "").strip().upper()


def _sz(v) -> str:
    return "" if v is None else str(v).strip().upper()


def _r0(x: float) -> int:
    """SQL ROUND(x, 0) of a quantity: half away from zero."""
    return int(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1)


def _available(o: Dict[str, Any]) -> bool:
    """An option with MSA at some RDC (or one that used more than its MSA — kept
    so the MSA left still adds up)."""
    return _f(o.get("MSA")) > 0 or abs(_f(o.get("LEFT"))) >= 0.5


def _opt_stk(mbq, req) -> Optional[float]:
    """The option's store stock from the allocator's OPT_MBQ / OPT_REQ. OPT_REQ =
    MAX(OPT_MBQ − STK_TTL, 0) (the listing's, the allocator carries it as is), so
    the stock is MBQ − REQ whenever REQ > 0 — at or above the MBQ (unknown) else."""
    mbq, req = _f(mbq), _f(req)
    return mbq - req if req > 0 else None


def apportion(total: int, weights: List[float]) -> List[int]:
    """`total` whole pieces shared over `weights` by largest remainder (ties:
    the bigger weight first, then order). Σ = total when the weights sum > 0."""
    s = sum(weights)
    if total <= 0 or s <= 0:
        return [0] * len(weights)
    raw = [w * total / s for w in weights]
    out = [int(math.floor(x + 1e-9)) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: (-(raw[i] - out[i]), -weights[i], i))[:total - sum(out)]:
        out[i] += 1
    return out


def _extract(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    """The run's rows of one MAJ_CAT, read once: MSA by variant, every allocator
    row, the listing's store rows of every grid (one GROUPING SETS scan, as the
    review's store rows) with the articles' grid values, and the stores each
    option never reached the allocator in."""
    src = mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    grids = mar.usable_grids(conn, src)
    lcols = mar._cols(conn, src.listing)
    acols = mar._cols(conn, src.alloc) if src.alloc else set()
    mcols = mar._cols(conn, src.msa)
    by_size = "ARTICLE_NUMBER" in mcols and "VAR_ART" in acols
    p = src.bind(mc=maj_cat)
    attrs = sorted({g["attr"] for g in grids if g["attr"]})

    vkey_m = "M.ARTICLE_NUMBER" if by_size else "CONCAT(M.GEN_ART_NUMBER, N'|', M.CLR)"
    sz_m = "MAX(M.SZ)" if "SZ" in mcols and by_size else "CAST(NULL AS NVARCHAR(50))"
    desc_m = "MAX(M.GEN_ART_DESC)" if "GEN_ART_DESC" in mcols else "CAST(NULL AS NVARCHAR(200))"
    msa = [tuple(r) for r in conn.execute(text(f"""
        SELECT {vkey_m} AS V, M.GEN_ART_NUMBER AS GA, M.CLR, M.RDC, {sz_m} AS SZ, {desc_m} AS DESCR,
               SUM(CAST(ISNULL(M.FNL_Q, 0) AS FLOAT)) AS MSA
        FROM {mar._q(src.msa)} M WITH (NOLOCK)
        WHERE {src.where('M', 'msa')} AND M.MAJ_CAT = :mc
        GROUP BY {vkey_m}, M.GEN_ART_NUMBER, M.CLR, M.RDC
    """), p)]

    alloc, a_attrs = [], []
    if src.alloc:
        a_attrs = [a for a in attrs if a.upper() in acols]
        num = lambda c: f"CAST(ISNULL(A.{mar._q(c)}, 0) AS FLOAT)" if c in acols else "CAST(0 AS FLOAT)"  # noqa: E731
        vkey_a = "A.VAR_ART" if by_size else "CONCAT(A.GEN_ART_NUMBER, N'|', A.CLR)"
        src_rdc = ("ISNULL(NULLIF(LTRIM(RTRIM(A.SRC_RDC)), N''), A.RDC)" if "SRC_RDC" in acols else "A.RDC")
        sz = "A.SZ" if "SZ" in acols else "CAST(NULL AS NVARCHAR(50))"
        opt = "A.OPT_TYPE" if "OPT_TYPE" in acols else "CAST(NULL AS NVARCHAR(10))"
        stat = "ISNULL(A.ALLOC_STATUS, N'')" if "ALLOC_STATUS" in acols else "N''"
        rem = "LEFT(ISNULL(A.ALLOC_REMARKS, N''), 300)" if "ALLOC_REMARKS" in acols else "N''"
        av = "".join(f", {mar.val_expr('A.' + mar._q(a))}" for a in a_attrs)
        alloc = [tuple(r) for r in conn.execute(text(f"""
            SELECT A.GEN_ART_NUMBER, A.CLR, A.WERKS, A.RDC, {src_rdc}, {vkey_a}, {sz}, rs.code,
                   {num('POOL_CONSUMED')}, {num('SZ_REQ')}, {num('SHIP_QTY')}, {stat},
                   {opt}, {num('SZ_MBQ')}, {num('SZ_STK')}, {rem}, {num('OPT_MBQ')}, {num('OPT_REQ')},
                   {num('HOLD_QTY')}, {num('I_ROD')}{av}
            FROM {mar._q(src.alloc)} A WITH (NOLOCK){why.skip_apply(acols)}
            WHERE {src.where('A', 'alloc')} AND A.MAJ_CAT = :mc
        """), p)]

    # Listing, one scan: store rows of every grid (as mar.store_rows_sql: MAX of the
    # grid columns per store × value) and each article's grid values (MAX, as the
    # build's article map).
    gcols: List[str] = []
    for g in grids:
        gcols += list(mar.grid_columns(g).values())
        stk = "MJ_STK_TTL_ORIG" if g["grid"] == mar.MJ else f"{g['grid']}_STK_TTL"
        if stk.upper() in lcols:
            gcols.append(stk)
    gcols = list(dict.fromkeys(c for c in gcols + ["ACS_D"] if c.upper() in lcols))
    vsel = "".join(f", {mar.val_expr('L.' + mar._q(a))} AS [v{i}]" for i, a in enumerate(attrs))
    csel = "".join(f", CAST(L.{mar._q(c)} AS FLOAT) AS [c{j}]" for j, c in enumerate(gcols))
    lst = "CASE WHEN L.LISTED_FLAG = 1 THEN 1 ELSE 0 END" if "LISTED_FLAG" in lcols else "0"
    sets = ", ".join(["(r.WERKS)"] + [f"(r.WERKS, r.[v{i}])" for i in range(len(attrs))] + ["(r.GA)"])
    agg = [tuple(x) for x in conn.execute(text(f"""
        WITH r AS (
            SELECT L.WERKS, L.RDC, L.GEN_ART_NUMBER AS GA, CAST(ISNULL(L.STK_TTL, 0) AS FLOAT) AS STK,
                   {lst} AS LST{vsel}{csel}
            FROM {mar._q(src.listing)} L WITH (NOLOCK)
            WHERE {src.where('L', 'listing')} AND L.MAJ_CAT = :mc
        )
        SELECT GROUPING(r.WERKS), GROUPING(r.GA){''.join(f', GROUPING(r.[v{i}])' for i in range(len(attrs)))},
               r.WERKS, r.GA{''.join(f', r.[v{i}]' for i in range(len(attrs)))},
               MAX(r.RDC), SUM(r.STK), SUM(r.LST){''.join(f', MAX(r.[v{i}])' for i in range(len(attrs)))}
               {''.join(f', MAX(r.[c{j}])' for j in range(len(gcols)))}
        FROM r
        GROUP BY GROUPING SETS ({sets})
    """), p)]

    apply, reason, req, blocked = why._listing_bits(lcols)
    num_l = lambda c: f"CAST(ISNULL(L.{mar._q(c)}, 0) AS FLOAT)" if c in lcols else "CAST(0 AS FLOAT)"  # noqa: E731
    listing = [tuple(r) for r in conn.execute(text(f"""
        SELECT L.GEN_ART_NUMBER, L.CLR, L.WERKS, L.RDC, {reason}, {req},
               {'L.OPT_TYPE' if 'OPT_TYPE' in lcols else 'NULL'}, {num_l('OPT_MBQ')}, {num_l('STK_TTL')}
        FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
        WHERE {src.where('L', 'listing')} AND L.MAJ_CAT = :mc
          AND {blocked} AND ISNULL(L.MSA_FNL_Q, 0) > 0 AND {req} > 0
    """), p)]
    # Every store x option on the listing (the store view's status of an option the
    # allocator never saw there): listed and eligible, else the gate that kept it out.
    flag = lambda c, d: f"ISNULL(L.{c}, {d})" if c in lcols else "NULL"                    # noqa: E731
    txt = lambda c: f"NULLIF(LTRIM(RTRIM(L.{c})), N'')" if c in lcols else "NULL"          # noqa: E731
    store_list = [tuple(r) for r in conn.execute(text(f"""
        SELECT L.WERKS, L.GEN_ART_NUMBER, L.CLR, {'L.OPT_TYPE' if 'OPT_TYPE' in lcols else 'NULL'},
               CASE WHEN {blocked} THEN 0 ELSE 1 END, {flag('LISTED_FLAG', 0)}, {flag('ELIG_FLAG', 1)},
               {reason}, {txt('ALLOC_REASON')}, {num_l('OPT_MBQ')}, {num_l('STK_TTL')}, {req}, {num_l('MSA_FNL_Q')},
               {num_l('OPT_REQ')}, {num_l('I_ROD')}
        FROM {mar._q(src.listing)} L WITH (NOLOCK){apply}
        WHERE {src.where('L', 'listing')} AND L.MAJ_CAT = :mc
    """), p)]
    return {"grids": grids, "attrs": attrs, "a_attrs": a_attrs, "gcols": gcols, "by_size": by_size,
            "has_src_rdc": "SRC_RDC" in acols, "msa": msa, "alloc": alloc, "agg": agg, "listing": listing,
            "store_list": store_list}


def _compute_all(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    t0 = time.time()
    ex = _extract(conn, batch_id, maj_cat)
    t_read = time.time() - t0
    grids, attrs, a_attrs, gcols = ex["grids"], ex["attrs"], ex["a_attrs"], ex["gcols"]
    vkey = lambda v: str(v).strip().upper()                                # noqa: E731
    alloc = [dict(zip(_A_X + tuple(f"a:{a}" for a in a_attrs), r)) for r in ex["alloc"]]
    pooled = ex["has_src_rdc"] and any(
        r["POOL"] > 0 and str(r["SRC_RDC"] or "").strip().upper() != str(r["RDC"] or "").strip().upper() for r in alloc)
    rk = lambda r: POOLED if pooled else (r or "")                         # noqa: E731

    # The size-level base, as `compute`.
    info: Dict[str, Dict[str, Any]] = {}
    msa_q: Dict[tuple, float] = defaultdict(float)
    msa_rdc: Dict[tuple, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    used_q: Dict[tuple, float] = defaultdict(float)
    ship_q: Dict[tuple, float] = defaultdict(float)
    hold_q: Dict[tuple, float] = defaultdict(float)
    sz_req: Dict[str, float] = defaultdict(float)
    unmet_v: Dict[tuple, float] = defaultdict(float)

    def note(v, ga, clr, sz=None, desc=None):
        e = info.setdefault(v, {"GA": _art(ga), "CLR": _clr(clr), "SZ": None, "DESC": None})
        e["SZ"] = e["SZ"] or sz
        e["DESC"] = e["DESC"] or desc

    for v, ga, clr, rdc, sz, desc, q in ex["msa"]:
        k = vkey(v)
        msa_q[(k, rk(rdc))] += float(q or 0)
        msa_rdc[(k, rk(rdc))][_w(rdc)] += float(q or 0)
        note(k, ga, clr, sz, desc)
    for r in alloc:
        k = vkey(r["V"])
        used_q[(k, rk(r["SRC_RDC"]))] += r["POOL"]
        ship_q[(k, rk(r["SRC_RDC"]))] += r["SHIP"]
        hold_q[(k, rk(r["SRC_RDC"]))] += r["HOLD"]
        sz_req[k] += r["SZ_REQ"]
        note(k, r["GA"], r["CLR"], r["SZ"])
        r["_un"] = (r["SZ_REQ"] - r["SHIP"]
                    if str(r["STATUS"]).strip().upper() != "ALLOCATED" and r["SZ_REQ"] > r["SHIP"] else 0.0)
        if r["_un"] > 0:
            unmet_v[(k, rk(r["RDC"]))] += r["_un"]
    nv = 2 + len(attrs)                                   # GROUPING flags before the values
    art_vals: Dict[Optional[int], Dict[str, str]] = {}
    for row in ex["agg"]:
        gw, gg = row[0], row[1]
        if gw == 1 and gg == 0:                           # the (GA) set
            mx = row[nv + 2 + len(attrs) + 3:][:len(attrs)]
            art_vals[_art(row[nv + 1])] = {a: mx[i] for i, a in enumerate(attrs) if mx[i] is not None}
    need_l: Dict[tuple, float] = defaultdict(float)
    listing = [dict(zip(_L_X, r)) for r in ex["listing"]]
    for r in listing:
        need_l[(_art(r["GA"]), _clr(r["CLR"]), rk(r["RDC"]))] += float(r["REQ"] or 0)

    def value_of(g, ga, clr):
        if not g["attr"]:
            return ""
        if g["attr"].upper() == "CLR":
            return clr
        return art_vals.get(ga, {}).get(g["attr"]) or mar.NOT_LISTED

    stocked = {v for (v, _r) in msa_q}
    opt_sz: Dict[tuple, float] = defaultdict(float)
    opt_n: Dict[tuple, int] = defaultdict(int)
    for v in stocked:
        o = (info[v]["GA"], info[v]["CLR"])
        opt_sz[o] += sz_req.get(v, 0.0)
        opt_n[o] += 1

    def share(v):
        o = (info[v]["GA"], info[v]["CLR"])
        return sz_req.get(v, 0.0) / opt_sz[o] if opt_sz[o] > 0 else 1.0 / opt_n[o]

    variants, live = [], {}
    for key in sorted(set(msa_q) | set(used_q)):
        v, rdc = key
        e = info[v]
        w = share(v) if v in stocked else 0.0
        row = {"VAR_ART": v, "GEN_ART_NUMBER": e["GA"], "CLR": e["CLR"], "SZ": e["SZ"], "DESC": e["DESC"],
               "RDC": "ALL" if pooled else rdc, "MSA": msa_q.get(key, 0.0), "USED": used_q.get(key, 0.0),
               "LEFT": msa_q.get(key, 0.0) - used_q.get(key, 0.0), "SIZE_NEED": unmet_v.get(key, 0.0),
               "MSA_RDC": dict(msa_rdc.get(key, {})), "SHIP": ship_q.get(key, 0.0), "HOLD": hold_q.get(key, 0.0),
               "LIST_NEED": need_l.get((e["GA"], e["CLR"], rdc), 0.0) * w, "SHARE": w,
               "VALS": {g["grid"]: value_of(g, e["GA"], e["CLR"]) for g in grids}}
        variants.append(row)
        if row["LEFT"] > 0 and v in stocked:
            live[key] = row
    by_opt: Dict[tuple, List[tuple]] = defaultdict(list)
    for key, row in live.items():
        by_opt[(row["GEN_ART_NUMBER"], row["CLR"])].append(key)

    # The option at each store as the allocator saw it: Σ its size needs, shipped.
    opt_a: Dict[tuple, List[float]] = defaultdict(lambda: [0.0, 0.0])
    for r in alloc:
        t = opt_a[(_w(r["WERKS"]), _art(r["GA"]), _clr(r["CLR"]))]
        t[0] += r["SZ_REQ"]
        t[1] += r["SHIP"]

    # Every ask on a size with stock left; the grid only picks the value.
    asks = []          # (store, size key, stage, reason, qty, info)
    for r in alloc:
        key = (vkey(r["V"]), rk(r["RDC"]))
        if r["_un"] > 0 and key in live:
            asks.append((_w(r["WERKS"]), key, "ALLOC", r["REASON"] or "", r["_un"],
                         [r["OPT_TYPE"], r["SZ_MBQ"], r["SZ_STK"], r["SZ_REQ"], r["SHIP"], r["REMARK"],
                          r["OPT_MBQ"], r["OPT_REQ"], *opt_a[(_w(r["WERKS"]), _art(r["GA"]), _clr(r["CLR"]))]]))
    for r in listing:
        k = rk(r["RDC"])
        q = float(r["REQ"] or 0)
        for key in by_opt.get((_art(r["GA"]), _clr(r["CLR"])), ()):
            if key[1] == k and q * live[key]["SHARE"] > 0:
                asks.append((_w(r["WERKS"]), key, "LISTING", r["REASON"] or "", q * live[key]["SHARE"],
                             [r["OPT_TYPE"], r["OPT_MBQ"], r["STK_TTL"], q]))

    # Store rows of every grid from the listing scan, shipped from the allocator rows.
    ai = {a: i for i, a in enumerate(attrs)}
    cix = {c: j for j, c in enumerate(gcols)}
    base_c = nv + 2 + len(attrs) + 3 + len(attrs)
    fits = {}
    for g in grids:
        gc = mar.grid_columns(g)
        stk_c = "MJ_STK_TTL_ORIG" if g["grid"] == mar.MJ else f"{g['grid']}_STK_TTL"
        ship: Dict[tuple, float] = defaultdict(float)
        for r in alloc:
            x = "" if not g["attr"] else r.get(f"a:{g['attr']}")
            if x is not None:
                ship[(_w(r["WERKS"]), x)] += r["SHIP"]
        rows: Dict[tuple, Dict[str, Any]] = {}
        for row in ex["agg"]:
            gw, gg = row[0], row[1]
            if gw != 0 or gg != 1:
                continue
            flags = row[2:nv]
            if g["attr"]:
                i = ai[g["attr"]]
                if flags[i] != 0 or sum(flags) != len(flags) - 1:
                    continue
                x = row[nv + 2 + i]
            else:
                if any(f == 0 for f in flags):
                    continue
                x = ""
            col = lambda c: (row[base_c + cix[c]] if c in cix else None)            # noqa: E731
            w = _w(row[nv])
            stk = col(stk_c) if stk_c in cix else row[nv + 2 + len(attrs) + 1]
            req = _f(col(gc["REQ_OP"]))
            sh = ship.get((w, x), 0.0)
            rows[(w, x)] = {"WERKS": w, "RDC": row[nv + 2 + len(attrs)], "MBQ": _f(col(gc["MBQ"])),
                            "MBQ_ORIG": _f(col(gc["MBQ_ORIG"])), "DISP_Q": _f(col(gc["DISP_Q"])),
                            "ACS_D": _f(col("ACS_D")) if "ACS_D" in cix else None,
                            "STK": _f(stk), "REQ_OP": req, "SHIP_QTY": sh, "REQ_REM": max(req - sh, 0.0)}
        fits[g["grid"]] = _fit_grid(g, rows, live, asks)
    options, st_opts = _options_of(variants, alloc, ex["store_list"])
    sz_plan = _size_plan(conn, batch_id, maj_cat, fits[mar.MJ]["stores"].get("", []), alloc,
                         {_sz(v["SZ"]) for v in variants if _sz(v["SZ"])})
    res = {"version": FIT_VERSION, "pooled": pooled, "by_size": ex["by_size"], "grids": [g["grid"] for g in grids],
           "grid_meta": [{k: g.get(k) for k in ("grid", "attr", "group", "sec_cap", "sec_cap_pct")} for g in grids],
           "variants": variants, "fits": fits, "options": options, "sz_plan": sz_plan, "_st_opts": st_opts,
           "read_s": round(t_read, 1), "seconds": round(time.time() - t0, 1)}
    logger.info(f"[msa-alloc] fit {batch_id} {maj_cat}: {len(alloc)} alloc, {len(listing)} listing rows, "
                f"{len(asks)} asks, read {t_read:.1f}s, total {res['seconds']}s")
    return res


def _size_curve(conn, maj_cat: str) -> Tuple[Dict[str, Dict[str, float]], Any]:
    """The MAJ_CAT's size plan: {store (or CO): {size: CONT}} from Master_CONT_SZ, and its
    ARS_GRID_HIERARCHY SZ_APPLICABLE (N = sizes split evenly)."""
    curve: Dict[str, Dict[str, float]] = defaultdict(dict)
    if mar._table_exists(conn, "Master_CONT_SZ"):
        for st, sz, c in conn.execute(text("""
            SELECT ST_CD, SZ, MAX(TRY_CAST(CONT AS FLOAT)) FROM [Master_CONT_SZ] WITH (NOLOCK)
            WHERE MAJ_CAT = :mc GROUP BY ST_CD, SZ
        """), {"mc": maj_cat}):
            if c is not None:
                curve[_w(st)][_sz(sz)] = float(c)
    sz_app = None
    if mar._table_exists(conn, "ARS_GRID_HIERARCHY"):
        sz_app = conn.execute(text("""
            SELECT MAX(SZ_APPLICABLE) FROM [ARS_GRID_HIERARCHY] WITH (NOLOCK) WHERE MAJ_CAT = :mc
        """), {"mc": maj_cat}).scalar()
    return curve, sz_app


def _plan_share(curve: Dict[str, Dict[str, float]], w: str, z: str, real: List[str], even: bool) -> Tuple[float, str]:
    """CONT of size z in store w's size plan (the grid's MBQ chain): A / NA = the whole option when the
    MAJ_CAT has no real sizes, else 0 beside them; SZ_APPLICABLE N = even over the real sizes; else the
    store's Master_CONT_SZ row, else the company row (CO)."""
    if z in SZ_FULL:
        return (0.0, "BESIDE_SIZES") if real else (1.0, "FULL")
    if even:
        return 1.0 / len(real), "EVEN_N"
    cs = curve.get(w, {})
    if z in cs:                                   # the store's row (the grid's lookup)
        return cs[z], "STORE"
    co = curve.get("CO", {})
    if z in co:                                   # else the company row (its CO fallback)
        return co[z], "CO"
    return 0.0, "NONE"


def _size_plan(conn, batch_id: str, maj_cat: str, mj_rows: List[Dict[str, Any]], alloc: List[Dict[str, Any]],
               sizes: set) -> Dict[str, Any]:
    """The grid's MBQ chain per store x size (see the module docstring): rows
    SZ_PLAN_FIELDS for every listing store and size with a plan, stock or a
    shipment; sizes = the MAJ_CAT's MSA / allocator sizes and the real sizes of
    the company curve."""
    g = mar.growth_pct(conn, batch_id)
    curve, sz_app = _size_curve(conn, maj_cat)
    even = _sz(sz_app) == "N"
    stock: Dict[tuple, float] = {}
    stk_at = None
    if mar._table_exists(conn, "ARS_GRID_MJ_SZ"):
        for w, sz, q in conn.execute(text("""
            SELECT WERKS, SZ, SUM(CAST(ISNULL(STK_TTL, 0) AS FLOAT)) FROM [ARS_GRID_MJ_SZ] WITH (NOLOCK)
            WHERE MAJ_CAT = :mc GROUP BY WERKS, SZ
        """), {"mc": maj_cat}):
            stock[(_w(w), _sz(sz))] = float(q or 0)
        if "LAST_RUN_AT" in mar._cols(conn, "ARS_GRID_BUILDER"):
            stk_at = conn.execute(text("""
                SELECT MAX(last_run_at) FROM [ARS_GRID_BUILDER] WITH (NOLOCK) WHERE grid_name = 'MJ_SZ'
            """)).scalar()
    co = curve.get("CO", {})
    sizes = set(sizes) | {z for z, c in co.items() if c > 0 and z not in SZ_FULL}
    real = [z for z in sizes if z not in SZ_FULL]

    def share(w: str, z: str) -> Tuple[float, str]:
        return _plan_share(curve, w, z, real, even)

    moved: Dict[tuple, List[float]] = defaultdict(lambda: [0.0, 0.0])
    for r in alloc:
        t = moved[(_w(r["WERKS"]), _sz(r["SZ"]))]
        t[0] += r["SHIP"]
        t[1] += r["HOLD"]
    rows: List[list] = []
    for st in mj_rows:
        if st.get("RDC") is None:                     # asked without a listing row
            continue
        w = st["WERKS"]
        mine = []
        for z in sorted(sizes):
            sh, src = share(w, z)
            mo = _r0(_f(st["MBQ_ORIG"]) * sh) if sh > 0 else 0
            m = _r0(mo * g / 100.0)
            disp = _r0(_f(st["DISP_Q"]) * sh) if sh > 0 else 0
            stk = stock.get((w, z), 0.0)
            ship, hold = moved.get((w, z), (0.0, 0.0))
            if mo <= 0 and stk <= 0 and ship <= 0 and hold <= 0:
                continue
            req_o, req = max(mo - stk, 0.0), max(m - stk, 0.0)
            mine.append([w, z, round(sh, 6), src, disp, mo, m, stk, req_o, req, ship, hold, max(req - ship, 0.0), 0.0])
        mj_rem = _f(st.get("REQ_REM"))
        if mj_rem > 0 and mine:                       # the MJ split of the grid values (mar._mj_split_ctes)
            t_rem, t_op = sum(x[12] for x in mine), sum(x[9] for x in mine)
            for x in mine:
                x[13] = mj_rem * (x[12] / t_rem if t_rem > 0 else x[9] / t_op if t_op > 0 else 1.0 / len(mine))
        rows.extend(mine)
    return {"rows": rows, "growth": g, "sz_applicable": sz_app,
            "stk_at": stk_at.isoformat() if hasattr(stk_at, "isoformat") else stk_at}


def _options_of(variants: List[Dict[str, Any]], alloc: List[Dict[str, Any]],
                store_list: List[tuple]) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """The MAJ_CAT's options (every option with an MSA or an allocator row), all
    RDCs: MSA, by RDC, used, left, shipped, held, sizes, grid values and stores
    (on the listing, listed, in allocation, shipped) — and each store's options:
    {store: {"a": {GA|CLR: _SO_A}, "l": {GA|CLR: _SO_L}}}."""
    opts: Dict[str, Dict[str, Any]] = {}
    for v in variants:
        ok = f"{v['GEN_ART_NUMBER']}|{v['CLR']}"
        e = opts.get(ok)
        if e is None:
            e = opts[ok] = {"GEN_ART_NUMBER": v["GEN_ART_NUMBER"], "CLR": v["CLR"], "DESC": v["DESC"],
                            "VALS": v["VALS"], "_v": set(), "MSA_RDC": defaultdict(float),
                            **{k: 0.0 for k in ("MSA", "USED", "LEFT", "SHIP", "HOLD")},
                            **{k: 0 for k in ("STORES_LISTING", "STORES_LISTED", "STORES_ALLOC", "STORES_SHIP")}}
        e["DESC"] = e["DESC"] or v["DESC"]
        e["_v"].add(v["VAR_ART"])
        for k in ("MSA", "USED", "LEFT", "SHIP", "HOLD"):
            e[k] += v[k]
        for r, q in v["MSA_RDC"].items():
            e["MSA_RDC"][r] += q
    st: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"a": {}, "l": {}})
    acc: Dict[tuple, Dict[str, Any]] = {}
    for r in alloc:
        w, ok = _w(r["WERKS"]), f"{_art(r['GA'])}|{_clr(r['CLR'])}"
        e = acc.get((w, ok))
        if e is None:
            e = acc[(w, ok)] = {"T": r["OPT_TYPE"], "MBQ": r["OPT_MBQ"], "REQ": r["OPT_REQ"], "SZQ": 0.0, "SH": 0.0,
                                "HO": 0.0, "N": 0, "NS": 0, "NA": 0, "SZ": set(), "ST": set(), "R": Counter(), "IR": 0.0}
        stat = str(r["STATUS"] or "").strip().upper()
        e["SZQ"] += r["SZ_REQ"]
        e["SH"] += r["SHIP"]
        e["HO"] += r["HOLD"]
        e["IR"] = max(e["IR"], r["I_ROD"])
        e["N"] += 1
        e["NS"] += r["SHIP"] > 0
        e["NA"] += stat == "ALLOCATED"
        e["ST"].add(stat)
        e["SZ"].add(r["SZ"])
        if stat != "ALLOCATED" and r["REASON"]:
            e["R"][r["REASON"]] += 1
    for (w, ok), e in acc.items():
        # as the allocator's option status: every size allocated, some shipped, else its status
        stat = "ALLOCATED" if e["NA"] == e["N"] else "PARTIAL" if e["SH"] > 0 else max(e["ST"])
        why_ = min(e["R"].items(), key=lambda x: (-x[1], x[0]))[0] if e["R"] else ""
        st[w]["a"][ok] = [e["T"], e["MBQ"], e["REQ"], e["SZQ"], e["SH"], e["HO"], e["N"], e["NS"], len(e["SZ"]),
                          stat, why_, e["IR"]]
        o = opts.get(ok)
        if o is not None:
            o["STORES_ALLOC"] += 1
            o["STORES_SHIP"] += e["SH"] > 0
    for w, ga, clr, typ, ok_, listed, elig, why_, alloc_why, mbq, stk, req, mf, oq, ir in store_list:
        ok = f"{_art(ga)}|{_clr(clr)}"
        if ok not in opts:
            continue
        w = _w(w)
        old = st[w]["l"].get(ok)
        if old is None:
            opts[ok]["STORES_LISTING"] += 1
        if old is None or (not old[1] and ok_):            # a store's rows of one option: the listed one
            st[w]["l"][ok] = [typ, int(ok_ or 0), listed, elig, why_ or "", alloc_why or "",
                              _f(mbq), _f(stk), _f(req), _f(mf), _f(oq), _f(ir)]
            opts[ok]["STORES_LISTED"] += 1 if ok_ else 0
    out = []
    for e in opts.values():
        e["SIZES"] = len(e.pop("_v"))
        e["MSA_RDC"] = dict(e["MSA_RDC"])
        out.append(e)
    out.sort(key=lambda e: (-e["LEFT"], e["GEN_ART_NUMBER"] or 0, e["CLR"]))
    return out, dict(st)


def _fit_grid(g: Dict[str, Any], stores: Dict[tuple, Dict[str, Any]], live: Dict[tuple, Dict[str, Any]],
              asks: List[tuple]) -> Dict[str, Any]:
    """Whole-piece could still go of one grid (see the section comment)."""
    gname = g["grid"]
    by_sx: Dict[tuple, List[int]] = defaultdict(list)
    for i, (s, key, _sg, _rs, _a, _inf) in enumerate(asks):
        by_sx[(s, live[key]["VALS"].get(gname, ""))].append(i)
    # 1. Exact caps: a store's asks in the value at its need left, then each size
    #    at its stock left (pro rata).
    fac = {}
    for (s, x), ix in by_sx.items():
        tot = sum(asks[i][4] for i in ix)
        fac[(s, x)] = min(1.0, max(stores.get((s, x), {}).get("REQ_REM", 0.0), 0.0) / tot) if tot > 0 else 0.0
    by_v: Dict[tuple, List[int]] = defaultdict(list)
    for i, a in enumerate(asks):
        by_v[a[1]].append(i)
    frac = [0.0] * len(asks)
    asked_v: Dict[tuple, float] = defaultdict(float)
    for key, ix in by_v.items():
        asked_v[key] = sum(asks[i][4] for i in ix)
        inp = [asks[i][4] * fac[(asks[i][0], live[key]["VALS"].get(gname, ""))] for i in ix]
        d = sum(inp)
        g_ = min(max(live[key]["LEFT"], 0.0), d) / d if d > 0 else 0.0
        for i, q in zip(ix, inp):
            frac[i] = q * g_
    # 2. Whole pieces. Each value's total is rounded once and shared over its
    #    stores (largest remainder; never above a store's need, which is whole).
    #    Every ask keeps the whole part of its share; the stores' remaining pieces
    #    go one by one to their asks with the largest fraction left, skipping
    #    sizes whose stock is used up — then, if still short, a second piece per
    #    ask up to what it asked. A store never above its need left, an option at
    #    a store never above what it asked (its option need, whole), a size never
    #    above its stock left; a piece stays out only when the stock is not there.
    c2 = [int(math.floor(f + 1e-9)) for f in frac]
    rem_v = {key: int(math.floor(max(live[key]["LEFT"], 0.0) + 1e-9)) - sum(c2[i] for i in ix)
             for key, ix in by_v.items()}
    by_x: Dict[str, List[tuple]] = defaultdict(list)
    for (s, x), ix in by_sx.items():
        by_x[x].append((s, ix))
    rem_s: Dict[tuple, int] = {}
    for x, sx in by_x.items():
        fs = [sum(frac[i] for i in ix) for _s, ix in sx]
        for (s, ix), n in zip(sx, apportion(int(round(sum(fs))), fs)):
            need = int(math.floor(max(stores.get((s, x), {}).get("REQ_REM", 0.0), 0.0) + 1e-9))
            rem_s[(s, x)] = min(n, need) - sum(c2[i] for i in ix)
    opt_of = lambda i: (asks[i][0], live[asks[i][1]]["GEN_ART_NUMBER"], live[asks[i][1]]["CLR"])  # noqa: E731
    asked_o: Dict[tuple, float] = defaultdict(float)
    for i in range(len(asks)):
        asked_o[opt_of(i)] += asks[i][4]
    rem_o = {o: int(round(q)) for o, q in asked_o.items()}
    for i in range(len(asks)):
        rem_o[opt_of(i)] -= c2[i]
    order = sorted(range(len(asks)), key=lambda i: (-(frac[i] - c2[i]), -frac[i], i))
    for second in (False, True):
        for i in order:
            s, key = asks[i][0], asks[i][1]
            sx = (s, live[key]["VALS"].get(gname, ""))
            o = opt_of(i)
            if rem_s.get(sx, 0) <= 0 or rem_v[key] <= 0 or rem_o[o] <= 0:
                continue
            if (not second and c2[i] > math.floor(frac[i] + 1e-9)) or c2[i] >= math.ceil(asks[i][4] - 1e-9):
                continue
            c2[i] += 1
            rem_s[sx] -= 1
            rem_v[key] -= 1
            rem_o[o] -= 1
    cells, vf = [], {}
    for i, (s, key, sg, rs, a, inf) in enumerate(asks):
        if c2[i] > 0:
            x = live[key]["VALS"].get(gname, "")
            cells.append([s, x, key[0], key[1], sg, rs, c2[i], round(a, 2), inf])
            e = vf.setdefault(key, {"FIT_SIZE": 0, "FIT_LISTING": 0, "_r": defaultdict(int)})
            e["FIT_SIZE" if sg == "ALLOC" else "FIT_LISTING"] += c2[i]
            e["_r"][(sg, rs)] += c2[i]
    rl = lambda m: sorted(({"STAGE": sg, "REASON": rs, "QTY": q} for (sg, rs), q in m.items()),  # noqa: E731
                          key=lambda z: -z["QTY"])
    vfit, vals = {}, {}
    for key, row in live.items():
        e = vf.get(key) or {"FIT_SIZE": 0, "FIT_LISTING": 0, "_r": {}}
        left = int(round(row["LEFT"]))
        fit = e["FIT_SIZE"] + e["FIT_LISTING"]
        over = max(min(left, int(round(asked_v.get(key, 0.0)))) - fit, 0)
        r = rl(e["_r"])
        vfit[f"{key[0]}|{key[1]}"] = [fit, e["FIT_SIZE"], e["FIT_LISTING"], round(asked_v.get(key, 0.0), 1),
                                      over, left - fit - over, r]
        x = row["VALS"].get(gname, "")
        t = vals.setdefault(x, {"GRID_VAL": x, "LEFT": 0, "FIT": 0, "FIT_SIZE": 0, "FIT_LISTING": 0, "ASKED": 0.0,
                                "OVER_PLAN": 0, "NOT_ASKED": 0, "_r": defaultdict(int)})
        t["LEFT"] += left
        t["FIT"] += fit
        t["FIT_SIZE"] += e["FIT_SIZE"]
        t["FIT_LISTING"] += e["FIT_LISTING"]
        t["ASKED"] += asked_v.get(key, 0.0)
        t["OVER_PLAN"] += over
        t["NOT_ASKED"] += left - fit - over
        for z in r:
            t["_r"][(z["STAGE"], z["REASON"])] += z["QTY"]
    need_x: Dict[str, float] = defaultdict(float)
    for (_s, x), st in stores.items():
        need_x[x] += st["REQ_REM"]
    for x, t in vals.items():
        t["NO_NEED"] = t["LEFT"] - t["FIT"]
        t["NEED"] = need_x.get(x, 0.0)
        t["ASKED"] = round(t["ASKED"], 1)
        t["REASONS"] = rl(t.pop("_r"))
    # Store rows per value, with what each store could still take.
    go: Dict[tuple, Dict[str, Any]] = {}
    for c in cells:
        e = go.setdefault((c[0], c[1]), {"GO": 0, "_o": set(), "_r": defaultdict(int)})
        e["GO"] += c[6]
        v = live[(c[2], c[3])]
        e["_o"].add((v["GEN_ART_NUMBER"], v["CLR"]))
        e["_r"][(c[4], c[5])] += c[6]
    by_x: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for (s, x), st in stores.items():
        e = go.get((s, x)) or {"GO": 0, "_o": set(), "_r": {}}
        by_x[x].append({**st, "GO": e["GO"], "OPTS": len(e["_o"]), "RULES": rl(e["_r"])})
    for (s, x), e in go.items():                       # asked without a store row of the value
        if (s, x) not in stores:
            by_x[x].append({"WERKS": s, "RDC": None, "MBQ": 0.0, "MBQ_ORIG": 0.0, "DISP_Q": 0.0, "ACS_D": None,
                            "STK": 0.0, "REQ_OP": 0.0, "SHIP_QTY": 0.0, "REQ_REM": 0.0, "GO": e["GO"],
                            "OPTS": len(e["_o"]), "RULES": rl(e["_r"])})
    return {"values": sorted(vals.values(), key=lambda t: -t["LEFT"]), "vfit": vfit, "stores": dict(by_x),
            "cells": cells}


def fit_all(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    """Could still go of every grid of a MAJ_CAT: memory, else FIT_TABLE, else
    one read of the run (then saved). One read at a time per MAJ_CAT."""
    key = (batch_id, maj_cat)
    with _lock:
        if key in _fit_cache:
            _fit_cache.move_to_end(key)
            return _fit_cache[key]
        lk = _fit_locks.setdefault(key, threading.Lock())
    with lk:
        with _lock:
            if key in _fit_cache:
                return _fit_cache[key]
        mar.ensure_tables(conn)
        row = conn.execute(text(f"""
            SELECT DATA FROM {mar.FIT_TABLE} WITH (NOLOCK)
            WHERE BATCH_ID = :b AND MAJ_CAT = :mc AND VERSION = :v
        """), {"b": batch_id, "mc": maj_cat, "v": FIT_VERSION}).first()
        if row is not None:
            res = json.loads(gzip.decompress(bytes(row[0])).decode("utf-8"))
        else:
            res = _compute_all(conn, batch_id, maj_cat)
            st_opts = res.pop("_st_opts")
            blob = gzip.compress(json.dumps(res, default=str, separators=(",", ":")).encode("utf-8"))
            for t in (mar.FIT_TABLE, mar.STOPT_TABLE):
                conn.execute(text(f"DELETE FROM {t} WHERE BATCH_ID = :b AND MAJ_CAT = :mc"),
                             {"b": batch_id, "mc": maj_cat})
            conn.execute(text(f"""
                INSERT INTO {mar.FIT_TABLE} (BATCH_ID, MAJ_CAT, VERSION, SECONDS, DATA)
                VALUES (:b, :mc, :v, :s, :d)
            """), {"b": batch_id, "mc": maj_cat, "v": FIT_VERSION, "s": res["seconds"], "d": blob})
            if st_opts:
                conn.execute(text(f"""
                    INSERT INTO {mar.STOPT_TABLE} (BATCH_ID, MAJ_CAT, WERKS, VERSION, DATA)
                    VALUES (:b, :mc, :w, :v, :d)
                """), [{"b": batch_id, "mc": maj_cat, "w": w, "v": FIT_VERSION,
                        "d": gzip.compress(json.dumps(x, default=str, separators=(",", ":")).encode("utf-8"))}
                       for w, x in st_opts.items()])
            conn.commit()
            res = json.loads(json.dumps(res, default=str))            # the shape a later read gets
        with _lock:
            _fit_cache[key] = res
            while len(_fit_cache) > _FIT_MAX:
                _fit_cache.popitem(last=False)
    return res


def _grid_of(res: Dict[str, Any], grid: str) -> Dict[str, Any]:
    if grid not in res["fits"]:
        raise ValueError(f"grid {grid} is not available for this batch")
    return res["fits"][grid]


def _vrow(v: Dict[str, Any], fit: Optional[list]) -> Dict[str, Any]:
    f = fit or [0, 0, 0, 0.0, 0, max(int(round(v["LEFT"])), 0), []]
    return {**v, "FIT": f[0], "FIT_SIZE": f[1], "FIT_LISTING": f[2], "ASKED": f[3], "OVER_PLAN": f[4],
            "NOT_ASKED": f[5], "NO_NEED": f[4] + f[5], "REASONS": f[6]}


def grid_view(conn, batch_id: str, maj_cat: str, grid: str = mar.MJ) -> Dict[str, Any]:
    """GET /size-fit: every grid's values, and the MSA articles (sizes) with
    this grid's could still go."""
    res = fit_all(conn, batch_id, maj_cat)
    gf = _grid_of(res, grid)
    pk = lambda v: f"{v['VAR_ART']}|{POOLED if res['pooled'] else v['RDC']}"     # noqa: E731
    return {"grid": grid, "grids": {g: f["values"] for g, f in res["fits"].items()},
            "variants": [_vrow(v, gf["vfit"].get(pk(v))) for v in res["variants"]],
            "pooled": res["pooled"], "by_size": res["by_size"], "seconds": res["seconds"]}


# The value at the store after the run: its need left caps what it could take.
SEG_LABEL = {"SHORT": "Still needs this value", "MET": "Plan met (stock + shipped ≥ plan)",
             "NO_PLAN": "No plan for this value (MBQ 0)"}


def _seg(st: Dict[str, Any]) -> str:
    if _f(st.get("MBQ")) <= 0:
        return "NO_PLAN"
    return "SHORT" if _f(st.get("REQ_REM")) > 0 else "MET"


def value_stores(conn, batch_id: str, maj_cat: str, grid: str = mar.MJ,
                 grid_val: Optional[str] = None) -> Dict[str, Any]:
    """The stores of a grid value — plan, stock, need at start, shipped, need
    left, what each could still take (GO, whole pieces), its options and rules —
    and the value's sizes holding stock no store needs. Σ GO = the value's FIT."""
    res = fit_all(conn, batch_id, maj_cat)
    gf = _grid_of(res, grid)
    gv = "" if grid == mar.MJ else (grid_val or "")
    row = next((v for v in gf["values"] if v["GRID_VAL"] == gv), None) or {}
    stores = [{**s, "GRID_STK": s["STK"], "SEG": _seg(s),
               "TOP_STAGE": s["RULES"][0]["STAGE"] if s["RULES"] else None,
               "TOP_REASON": s["RULES"][0]["REASON"] if s["RULES"] else None} for s in gf["stores"].get(gv, [])]
    pk = lambda v: f"{v['VAR_ART']}|{POOLED if res['pooled'] else v['RDC']}"     # noqa: E731
    sizes = [_vrow(v, gf["vfit"].get(pk(v))) for v in res["variants"]
             if v["LEFT"] > 0 and v["VALS"].get(grid, "") == gv]
    return {"grid": grid, "grid_val": gv, "LEFT": row.get("LEFT", 0), "FIT": row.get("FIT", 0),
            "NEED": row.get("NEED", 0.0), "OVER_PLAN": row.get("OVER_PLAN", 0), "NOT_ASKED": row.get("NOT_ASKED", 0),
            "NO_NEED": row.get("NO_NEED", 0), "REASONS": row.get("REASONS", []), "pooled": res["pooled"],
            "stores": stores, "sizes": [z for z in sizes if z["NO_NEED"] > 0]}


def store_options(conn, batch_id: str, maj_cat: str, grid: str, grid_val: Optional[str],
                  werks: str) -> Dict[str, Any]:
    """What one store could still take of a grid value: its options (GEN_ART ×
    CLR) with whole pieces and the rules that stopped them, each with its sizes
    (could still go, the rule, the store's size MBQ / stock / need / shipped and
    the allocator's remark — or, where the option never reached the allocator,
    the store's option MBQ, option stock and option need). Each option carries
    its MBQ / stock / need at the store, Σ its size needs and shipped (allocator;
    before allocation the listing's, size need = option need). need_basis = the
    run's mj_need_basis, so the page words the MAJ_CAT checks the way they ran."""
    res = fit_all(conn, batch_id, maj_cat)
    gf = _grid_of(res, grid)
    gv = "" if grid == mar.MJ else (grid_val or "")
    w = _w(werks)
    var = {f"{v['VAR_ART']}|{POOLED if res['pooled'] else v['RDC']}": v for v in res["variants"]}
    # The store's row in every grid (plan, stock, need) — what each rule weighed.
    srow = {(g, x): r for g, f in res["fits"].items() for x, rows in f["stores"].items() for r in rows if r["WERKS"] == w}
    meta = {m["grid"]: m for m in res.get("grid_meta", [])}
    sizes_of: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for v in res["variants"]:
        sizes_of[(v["GEN_ART_NUMBER"], v["CLR"])].append(v)

    def ctx_of(v):
        out = []
        for g in res["grids"]:
            x = v["VALS"].get(g, "")
            r = srow.get((g, x)) or {}
            m = meta.get(g, {})
            out.append({"GRID": g, "VAL": x, "GROUP": m.get("group"), "CAP_PCT": m.get("sec_cap_pct"),
                        "CHECKED": g == mar.MJ or m.get("group") == "Primary" or bool(m.get("sec_cap")),
                        **{k: r.get(k) for k in ("MBQ", "MBQ_ORIG", "STK", "REQ_OP", "SHIP_QTY", "REQ_REM",
                                                 "DISP_Q", "ACS_D")}})
        return out
    opts: Dict[tuple, Dict[str, Any]] = {}
    for s, x, vv, rdc, sg, rs, q, a, inf in gf["cells"]:
        if s != w or x != gv:
            continue
        v = var[f"{vv}|{rdc}"]
        ok = (v["GEN_ART_NUMBER"], v["CLR"])
        if ok not in opts:
            sz = sizes_of[ok]
            opts[ok] = {"GEN_ART_NUMBER": v["GEN_ART_NUMBER"], "CLR": v["CLR"], "DESC": v["DESC"], "RDC": v["RDC"],
                        "GO": 0, "_r": defaultdict(int), "sizes": [], "CTX": ctx_of(v),
                        "SIZES_TOTAL": len({z["VAR_ART"] for z in sz}),
                        "SIZES_STOCK": len({z["VAR_ART"] for z in sz if z["MSA"] > 0})}
        o = opts[ok]
        o["GO"] += q
        o["_r"][(sg, rs)] += q
        z = {"VAR_ART": v["VAR_ART"], "SZ": v["SZ"], "GO": q, "STAGE": sg, "REASON": rs, "ASK": a,
             "LEFT": v["LEFT"], "MSA": v["MSA"], "SHARE": v["SHARE"]}
        if sg == "ALLOC":
            z.update(OPT_TYPE=inf[0], SZ_MBQ=inf[1], SZ_STK=inf[2], SZ_REQ=inf[3], SHIP_QTY=inf[4], REMARK=inf[5])
            of = {"OPT_MBQ": inf[6], "OPT_STK": _opt_stk(inf[6], inf[7]), "OPT_REQ": inf[7],
                  "OPT_SZ_REQ": inf[8], "OPT_SHIP": inf[9]}
        else:
            z.update(OPT_TYPE=inf[0], OPT_MBQ=inf[1], OPT_STK=inf[2], OPT_REQ=inf[3])
            of = {"OPT_MBQ": inf[1], "OPT_STK": inf[2], "OPT_REQ": inf[3], "OPT_SZ_REQ": inf[3], "OPT_SHIP": 0.0}
        if sg == "ALLOC" or "OPT_MBQ" not in o:       # the allocator's when it reached it
            o.update(of)
        o["sizes"].append(z)
    out = []
    for o in opts.values():
        r = sorted(({"STAGE": sg, "REASON": rs, "QTY": q} for (sg, rs), q in o.pop("_r").items()),
                   key=lambda z: -z["QTY"])
        o["sizes"].sort(key=lambda z: str(z["VAR_ART"]))
        out.append({**o, "SIZES": len(o["sizes"]), "RULES": r, "TOP_STAGE": r[0]["STAGE"], "TOP_REASON": r[0]["REASON"]})
    st = next((s for s in gf["stores"].get(gv, []) if s["WERKS"] == w), None)
    return {"grid": grid, "grid_val": gv, "werks": w, "store": st, "grid_meta": res.get("grid_meta", []),
            "need_basis": mar.need_basis(conn, batch_id),
            "options": sorted(out, key=lambda o: (-o["GO"], o["GEN_ART_NUMBER"] or 0, o["CLR"]))}


_NUMS = ("MSA", "USED", "LEFT", "SHIP", "HOLD", "SIZE_NEED", "LIST_NEED", "FIT", "FIT_SIZE", "FIT_LISTING",
         "OVER_PLAN", "NOT_ASKED", "NO_NEED")


def _roll(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Σ of size rows (_vrow): figures, MSA by RDC and the rules, largest first."""
    t: Dict[str, Any] = {k: sum(_f(r.get(k)) for r in rows) for k in _NUMS}
    rd: Dict[str, float] = defaultdict(float)
    rs: Dict[tuple, int] = defaultdict(int)
    for r in rows:
        for k, q in (r.get("MSA_RDC") or {}).items():
            rd[k] += q
        for z in r.get("REASONS") or []:
            rs[(z["STAGE"], z["REASON"])] += z["QTY"]
    t["MSA_RDC"] = dict(rd)
    t["REASONS"] = sorted(({"STAGE": a, "REASON": b, "QTY": q} for (a, b), q in rs.items()), key=lambda z: -z["QTY"])
    return t


def national_options(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    """GET /size-fit/national: the MAJ_CAT's options and sizes over every RDC —
    MSA (by RDC), shipped, held, MSA left, the stores, what is still needed and
    the MAJ_CAT's could still go — and the size rows (variants) under them.
    Σ LEFT = the MJ row's MSA_REM; Σ FIT = its could still go."""
    res = fit_all(conn, batch_id, maj_cat)
    gf = _grid_of(res, mar.MJ)
    pk = lambda v: f"{v['VAR_ART']}|{POOLED if res['pooled'] else v['RDC']}"     # noqa: E731
    rows = []
    for v in res["variants"]:
        r = _vrow(v, gf["vfit"].get(pk(v)))
        r.pop("VALS", None)
        rows.append(r)
    by_o: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    by_s: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_o[(r["GEN_ART_NUMBER"], r["CLR"])].append(r)
        by_s[_sz(r["SZ"])].append(r)
    keep = ("GEN_ART_NUMBER", "CLR", "DESC", "SIZES", "STORES_LISTING", "STORES_LISTED", "STORES_ALLOC", "STORES_SHIP")
    options = [{**{k: o.get(k) for k in keep}, **_roll(by_o.get((o["GEN_ART_NUMBER"], o["CLR"]), []))}
               for o in res.get("options", [])]
    plan = res.get("sz_plan") or {"rows": []}
    by_p: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for x in plan["rows"]:
        by_p[x[1]].append(dict(zip(SZ_PLAN_FIELDS, x)))
    pnum = ("DISP_Q", "MBQ_ORIG", "MBQ", "STK", "REQ_ORIG", "REQ_OP", "SHIP_QTY", "HOLD_QTY", "REQ_REM", "MJ_REQ_REM")
    sizes = []
    for sz in sorted(set(by_s) | set(by_p)):
        rs, ps = by_s.get(sz, []), by_p.get(sz, [])
        z = {"SZ": sz, "OPTIONS": len({(r["GEN_ART_NUMBER"], r["CLR"]) for r in rs if _available(r)}), **_roll(rs),
             **{k: sum(_f(p[k]) for p in ps) for k in pnum},
             "STORES": len(ps), "STORES_SHORT": sum(1 for p in ps if p["REQ_REM"] > 0),
             "MJ_STORES_SHORT": sum(1 for p in ps if p["MJ_REQ_REM"] > 0)}
        if not ps:                                   # no plan row: shipped from the size rows
            z["SHIP_QTY"], z["HOLD_QTY"] = z["SHIP"], z["HOLD"]
        z["PARAMETER"] = mar.parameter_of(z["LEFT"], z["MJ_REQ_REM"])
        sizes.append(z)
    sizes.sort(key=lambda z: -z["LEFT"])
    rdcs = sorted({k for r in rows for k in (r.get("MSA_RDC") or {})})
    return {"options": [o for o in options if _available(o)], "sizes": sizes,
            "variants": [r for r in rows if _available(r)], "rdcs": rdcs,
            "sz_fields": SZ_PLAN_FIELDS, "sz_stores": plan["rows"], "growth": plan.get("growth"),
            "sz_stk_at": plan.get("stk_at"), "sz_applicable": plan.get("sz_applicable"),
            "pooled": res["pooled"], "by_size": res["by_size"]}


def store_msa_options(conn, batch_id: str, maj_cat: str, grid: str, grid_val: Optional[str],
                      werks: str) -> Dict[str, Any]:
    """Every MSA option of the MAJ_CAT (of a grid value), all RDCs, at one store:
    MSA (by RDC), shipped / held / left over every store, and at the store what
    the allocator did with it (status, rule, option MBQ / stock / need, size need,
    shipped), else why the listing kept it out, else not on its listing; with
    what the store could still take of it (GO). Σ LEFT = the MSA_REM of the
    MAJ_CAT (MJ) or of the grid value."""
    res = fit_all(conn, batch_id, maj_cat)
    gf = _grid_of(res, grid)
    gv = "" if grid == mar.MJ else (grid_val or "")
    w = _w(werks)
    row = conn.execute(text(f"""
        SELECT DATA FROM {mar.STOPT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND MAJ_CAT = :mc AND WERKS = :w AND VERSION = :v
    """), {"b": batch_id, "mc": maj_cat, "w": w, "v": FIT_VERSION}).first()
    so = json.loads(gzip.decompress(bytes(row[0])).decode("utf-8")) if row is not None else {}
    sa, sl = so.get("a", {}), so.get("l", {})
    var = {f"{v['VAR_ART']}|{POOLED if res['pooled'] else v['RDC']}": v for v in res["variants"]}
    # Variants of each option at run time and at closing (MSA left), every RDC.
    by_var: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    for v in res["variants"]:
        t = by_var[f"{v['GEN_ART_NUMBER']}|{v['CLR']}"][v["VAR_ART"]]
        t[0] += v["MSA"]
        t[1] += v["LEFT"]
    go: Dict[str, int] = defaultdict(int)
    for s, x, vv, rd, _sg, _rs, q, _a, _inf in gf["cells"]:
        if s == w and x == gv:
            v = var[f"{vv}|{rd}"]
            go[f"{v['GEN_ART_NUMBER']}|{v['CLR']}"] += q
    st = next((s for s in gf["stores"].get(gv, []) if s["WERKS"] == w), None)
    mj = next((s for s in res["fits"][mar.MJ]["stores"].get("", []) if s["WERKS"] == w), None) or {}
    rdc = _w((st or {}).get("RDC") or mj.get("RDC")) or None
    items = []
    for o in res.get("options", []):
        if (grid != mar.MJ and o["VALS"].get(grid, "") != gv) or not _available(o):
            continue
        ok = f"{o['GEN_ART_NUMBER']}|{o['CLR']}"
        it = {"GEN_ART_NUMBER": o["GEN_ART_NUMBER"], "CLR": o["CLR"], "DESC": o["DESC"], "SIZES_ALL": o["SIZES"],
              "MSA": o["MSA"], "MSA_RDC": o["MSA_RDC"], "MSA_AT": o["MSA_RDC"].get(rdc, 0.0) if rdc else None,
              "SHIP_ALL": o["SHIP"], "HOLD_ALL": o["HOLD"], "USED": o["USED"], "LEFT": o["LEFT"],
              "GO": go.get(ok, 0), "OPT_TYPE": None, "OPT_MBQ": None, "OPT_STK": None, "OPT_REQ": None,
              "SZ_REQ": None, "SHIP_QTY": 0.0, "HOLD_QTY": 0.0, "SIZES": None, "SIZES_SHIPPED": None, "SZ_CNT": None,
              "I_ROD": None,
              "VARS_MSA": sum(1 for m, _l in by_var[ok].values() if m > 0),
              "VARS_LEFT": sum(1 for _m, l in by_var[ok].values() if l >= 0.5)}
        a, lr = sa.get(ok), sl.get(ok)
        if a:
            a = dict(zip(_SO_A, a))
            it.update(AT="ALLOC", STATUS=a["STATUS"] or "", REASON="" if a["STATUS"] == "ALLOCATED" else a["REASON"],
                      OPT_TYPE=a["OPT_TYPE"], OPT_MBQ=a["OPT_MBQ"], OPT_REQ=a["OPT_REQ"],
                      OPT_STK=lr[7] if lr else _opt_stk(a["OPT_MBQ"], a["OPT_REQ"]), SZ_REQ=a["SZ_REQ"],
                      SHIP_QTY=a["SHIP"], HOLD_QTY=a["HOLD"], SIZES=a["ROWS"], SIZES_SHIPPED=a["ROWS_SHIPPED"],
                      SZ_CNT=a["SZ_CNT"], I_ROD=a["I_ROD"] or (lr[11] if lr else None))
        elif lr:
            lr = dict(zip(_SO_L, lr))
            status = ("LISTED" if lr["OK"] else
                      "NOT ELIGIBLE" if _f(lr["LISTED"]) == 1 else "NOT LISTED")
            it.update(AT="LISTING", STATUS=status, REASON=lr["ALLOC_REASON"] if lr["OK"] else lr["REASON"],
                      OPT_TYPE=lr["OPT_TYPE"], OPT_MBQ=lr["OPT_MBQ"], OPT_STK=lr["STK_TTL"], OPT_REQ=lr["OPT_REQ"],
                      I_ROD=lr["I_ROD"])
        else:
            it.update(AT="NONE", STATUS="NOT ON LISTING", REASON="")
        items.append(it)
    items.sort(key=lambda i: (-i["LEFT"], i["GEN_ART_NUMBER"] or 0, i["CLR"]))
    rdcs = sorted({k for o in res.get("options", []) for k in o["MSA_RDC"]})
    return {"grid": grid, "grid_val": gv, "werks": w, "rdc": rdc, "rdcs": rdcs, "pooled": res["pooled"],
            "store": st, "items": items}


_STAGE_RANK = {"ALLOC": 4, "PLAN_MET": 3, "LISTING": 2, "SHIPPED": 1, "NO_NEED": 0}


def store_option_sizes(conn, batch_id: str, maj_cat: str, gen_art, clr, werks: str) -> Dict[str, Any]:
    """GET /size-fit/store-option-sizes — one option at one store, size by size (user 2026-11-27: "store
    opt to var/size in that opt"): the option's sizes (variant articles) with their MSA at the run / left
    over every RDC, and the store's own size rows of the run (detail(): the allocator rows — size MBQ,
    size stock, size need, shipped, held, still needed, could still go, the rule and round — or, when the
    option never reached the allocator at the store, the listing gate with its need shared over the sizes
    by each size's share, EST). A size the store has no row for: NO_NEED when the option reached the
    allocator there (it did not ask for the size); NO_ROW when the store has no size row of the option in
    the run at all (listed but not in the allocation, no need, not listed, not on its listing — the page
    shows the option's own status at the store)."""
    d = detail(conn, batch_id, maj_cat, gen_art, clr)
    w = _w(werks)
    out: Dict[str, Dict[str, Any]] = {}

    def size(v: str, sz=None) -> Dict[str, Any]:
        return out.setdefault(v, {"VAR_ART": v, "SZ": sz, "MSA": 0.0, "USED": 0.0, "LEFT": 0.0, "MSA_RDC": {}, "SHARE": None,
                                  "SZ_MBQ": None, "SZ_STK": None, "SZ_REQ": None, "SHIP_QTY": 0.0, "HOLD_QTY": 0.0,
                                  "NEED": 0.0, "COULD_GO": 0, "EST": False, "STAGE": None, "REASON": "",
                                  "ALLOC_STATUS": None, "ALLOC_ROUND": None, "SRC_RDC": None, "REMARKS": None})
    for v in d["sizes"]:                                   # one per variant × RDC (pooled: one)
        s = size(str(v["VAR_ART"]).strip().upper(), v.get("SZ"))
        s["MSA"] += _f(v["MSA"])
        s["USED"] += _f(v["USED"])
        s["LEFT"] += _f(v["LEFT"])
        s["SHARE"] = v.get("SHARE")
        for k, q in (v.get("MSA_RDC") or {}).items():
            s["MSA_RDC"][k] = s["MSA_RDC"].get(k, 0.0) + _f(q)
    mine = [r for r in d["rows"] if _w(r["WERKS"]) == w]
    alloc = [r for r in mine if not r["EST"]]
    listing = [r for r in mine if r["EST"]]
    best: Dict[str, float] = {}
    for r in alloc:
        v = str(r["VAR_ART"] or "").strip().upper()
        s = size(v, r.get("SZ"))
        s["SZ"] = s["SZ"] or r.get("SZ")
        for k in ("SZ_MBQ", "SZ_STK"):
            if r.get(k) is not None:
                s[k] = max(_f(s[k]) if s[k] is not None else 0.0, _f(r[k]))
        s["SZ_REQ"] = (s["SZ_REQ"] or 0.0) + _f(r["SZ_REQ"])
        s["SHIP_QTY"] += _f(r["SHIP_QTY"])
        s["HOLD_QTY"] += _f(r["HOLD_QTY"])
        s["NEED"] += _f(r["NEED"])
        s["COULD_GO"] += int(r["COULD_GO"] or 0)
        if r.get("ALLOC_ROUND") is not None:
            s["ALLOC_ROUND"] = max(int(_f(s["ALLOC_ROUND"] or 0)), int(_f(r["ALLOC_ROUND"])))
        s["SRC_RDC"] = s["SRC_RDC"] or r.get("SRC_RDC")
        if r.get("REMARKS"):
            s["REMARKS"] = r["REMARKS"] if not s["REMARKS"] or r["REMARKS"] in s["REMARKS"] else f"{s['REMARKS']} | {r['REMARKS']}"
        key = (_STAGE_RANK.get(r["STAGE"], 0), _f(r["NEED"]))
        if v not in best or key > best[v]:                # the row with the most need left says the stage / rule
            best[v] = key
            s["STAGE"], s["REASON"], s["ALLOC_STATUS"] = r["STAGE"], r["REASON"] or "", r["ALLOC_STATUS"]
    gate = None
    if listing and not alloc:                             # never reached the allocator here: the listing's gate
        top = max(listing, key=lambda r: (_STAGE_RANK.get(r["STAGE"], 0), _f(r["NEED"])))
        gate = {"STAGE": top["STAGE"], "REASON": top["REASON"] or "", "OPT_REQ": sum(_f(r["OPT_REQ"]) for r in listing),
                "OPT_MBQ": top["OPT_MBQ"], "OPT_STK": top["OPT_STK"], "COULD_GO": sum(int(r["COULD_GO"] or 0) for r in listing)}
        live = [s for s in out.values() if (s["SHARE"] or 0) > 0]
        for s, q in zip(live, apportion(gate["COULD_GO"], [s["SHARE"] for s in live])):
            s["COULD_GO"] = q
        for s in out.values():
            s["NEED"] = gate["OPT_REQ"] * (s["SHARE"] or 0)
            s["EST"] = True
            s["STAGE"], s["REASON"] = gate["STAGE"], gate["REASON"]
    # each size's plan CONT % at the store (user 2026-12-09: "add sz plan cont% also") — the size plan of
    # the Sizes tab: the store's Master_CONT_SZ row, else CO; A / NA, SZ_APPLICABLE N as there
    curve, sz_app = _size_curve(conn, maj_cat)
    even = _sz(sz_app) == "N"
    real = sorted({_sz(s["SZ"]) for s in out.values() if s["SZ"] and _sz(s["SZ"]) not in SZ_FULL}
                  | {z for z, c in curve.get("CO", {}).items() if c > 0 and z not in SZ_FULL})
    for s in out.values():
        if s["STAGE"] is None:
            s["STAGE"] = "NO_NEED" if alloc else "NO_ROW"
        s["SHARE_PCT"] = round(s["SHARE"] * 100, 1) if s["SHARE"] is not None else None
        c, src = _plan_share(curve, w, _sz(s["SZ"]), real, even) if s["SZ"] else (None, None)
        s["SZ_PLAN_PCT"] = round(c * 100, 2) if c is not None else None
        s["SZ_PLAN_SRC"] = src
    rows = sorted(out.values(), key=lambda s: (-(s["LEFT"] or 0), str(s["SZ"] or "")))
    rdcs = sorted({k for s in rows for k in s["MSA_RDC"]})
    return {"werks": w, "gen_art": _art(gen_art), "clr": _clr(clr), "rows": rows, "rdcs": rdcs, "gate": gate,
            "pooled": d["pooled"], "by_size": d["by_size"]}


def _opts_needed(req: float, acs_d) -> Optional[int]:
    """Options at one option's display quantity that fill a need: CEIL(need ÷
    ACS_D); 0 without need, None without ACS_D (grid_hierarchy_depth's
    options_required — that module imports this one)."""
    if req <= 0:
        return 0
    if not acs_d or acs_d <= 0:
        return None
    return int(math.ceil(req / acs_d - 1e-9))


def store_grids(conn, batch_id: str, maj_cat: str, werks: str) -> Dict[str, Any]:
    """GET /size-fit/store-grids: one store's need left in every grid of the
    MAJ_CAT (Grid Builder order, MJ first) — per grid its plan, stock, shipped
    and need left over the values it has a row in, the values it is still short
    in, and the options that would fill them, and every value it has a row in
    (short first, largest need first); whether the run checks the grid for the
    MAJ_CAT (group / sec-cap and the listing's GH flag).

    User 2026-11-26 ("in store mj_req_rem hover add msa stock and same msa rem opts
    as well as option cont calculation based on opt mbq instead of acs_d"), per value:
      MSA / MSA_LEFT  the value's MSA at the run and left after it — its options,
                      every RDC (the store's RDC when the run did not draw across RDCs);
                      a grid's = Σ over the values the store is short in (*_ALL: every value)
      OPTS_LEFT / OPTS_OK  its options with MSA left (≥ 1) / those passing the run's TBL
                      size check on the sizes left (msa_alloc_optrem, all RDCs)
      OPT_MBQ         the store's option MBQ in the value: the average OPT_MBQ of its
                      listing rows of the value's options (else of all its options)
      OPTS            CEIL(need left ÷ OPT_MBQ) — options at one option MBQ that fill
                      the need; ÷ ACS_D only when the store has no OPT_MBQ (OPTS_BASIS)"""
    res = fit_all(conn, batch_id, maj_cat)
    w = _w(werks)
    meta = {m["grid"]: m for m in res.get("grid_meta", [])}
    try:
        applies = mar.gh_flags(conn, batch_id, maj_cat)
    except Exception as ex:                           # the flags only label the rows
        logger.warning(f"[msa-alloc] GH flags of {batch_id} not available: {ex}")
        applies = {}
    try:                                              # options left and the TBL size check (msa_alloc_optrem)
        from app.services import msa_alloc_optrem as orm
        orem: Optional[Dict[tuple, bool]] = {
            (str(o["GEN_ART_NUMBER"]), str(o["CLR"] or "").strip().upper()): bool(o["PASS"])
            for o in orm.options(conn, batch_id, maj_cat)["items"]}
    except Exception as ex:
        logger.warning(f"[msa-alloc] options left of {batch_id} {maj_cat} not available: {ex}")
        orem = None
    row = conn.execute(text(f"""
        SELECT DATA FROM {mar.STOPT_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND MAJ_CAT = :mc AND WERKS = :w AND VERSION = :v
    """), {"b": batch_id, "mc": maj_cat, "w": w, "v": FIT_VERSION}).first()
    so = json.loads(gzip.decompress(bytes(row[0])).decode("utf-8")) if row is not None else {}
    mbq_ok: Dict[str, float] = {}                     # the store's OPT_MBQ of each option
    for ok, a in so.get("a", {}).items():
        if _f(a[1]) > 0:
            mbq_ok[ok] = _f(a[1])
    for ok, lr in so.get("l", {}).items():
        if _f(lr[6]) > 0:
            mbq_ok[ok] = _f(lr[6])
    mbq_all = sum(mbq_ok.values()) / len(mbq_ok) if mbq_ok else None
    mj = next((s for s in res["fits"][mar.MJ]["stores"].get("", []) if s["WERKS"] == w), None) or {}
    rdc = _w(mj.get("RDC")) or None
    at: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0.0])     # option → [MSA, LEFT] it can draw
    for v in res["variants"]:
        if res["pooled"] or not rdc or _w(v["RDC"]) == rdc:
            t = at[f"{v['GEN_ART_NUMBER']}|{v['CLR']}"]
            t[0] += _f(v["MSA"])
            t[1] += _f(v["LEFT"])
    by_gv: Dict[tuple, List[str]] = defaultdict(list)
    for o in res.get("options", []):
        ok = f"{o['GEN_ART_NUMBER']}|{o['CLR']}"
        for g in res["grids"]:
            by_gv[(g, str((o.get("VALS") or {}).get(g, "") or ""))].append(ok)

    def value_msa(g: str, x) -> Dict[str, Any]:
        oks = by_gv.get((g, str(x or "")), [])
        mb = [mbq_ok[k] for k in oks if k in mbq_ok]
        d = {"MSA": sum(at[k][0] for k in oks if k in at), "MSA_LEFT": sum(at[k][1] for k in oks if k in at),
             "OPT_MBQ": (sum(mb) / len(mb)) if mb else mbq_all}
        if orem is not None:
            keys = [(k.split("|", 1)[0], k.split("|", 1)[1].upper()) for k in oks]
            d["OPTS_LEFT"] = sum(1 for k in keys if k in orem)
            d["OPTS_OK"] = sum(1 for k in keys if orem.get(k))
            d["REM_KEYS"] = sorted(f"{k[0]}|{k[1]}" for k in keys if k in orem)   # the options behind OPTS_LEFT (hover)
        return d

    out = []
    for g in res["grids"]:
        vals = []
        for x, rows in res["fits"][g]["stores"].items():
            for st in rows:
                if st["WERKS"] != w or (st.get("RDC") is None and _f(st.get("REQ_OP")) <= 0):
                    continue
                rem = _f(st.get("REQ_REM"))
                vm = value_msa(g, x)
                by_mbq = vm["OPT_MBQ"] and vm["OPT_MBQ"] > 0
                vals.append({"VAL": x, "MBQ": _f(st.get("MBQ")), "STK": _f(st.get("STK")),
                             "SHIP_QTY": _f(st.get("SHIP_QTY")), "REQ_OP": _f(st.get("REQ_OP")), "REQ_REM": rem,
                             "ACS_D": st.get("ACS_D"), **vm,
                             "OPTS": _opts_needed(rem, vm["OPT_MBQ"] if by_mbq else st.get("ACS_D")),
                             "OPTS_BASIS": "OPT_MBQ" if by_mbq else "ACS_D",
                             "OPTS_ACS": _opts_needed(rem, st.get("ACS_D"))})
        short = sorted((v for v in vals if v["REQ_REM"] > 0), key=lambda v: -v["REQ_REM"])
        m = meta.get(g, {})
        # MSA / options left of the grid = in the values the store is short in (user 2026-11-26: "msa left and
        # opts based on grid not mj"); *_ALL = every value it has a row in (MJ: the MAJ_CAT's)
        rem_k = ("OPTS_LEFT", "OPTS_OK") if orem is not None else ()
        out.append({"GRID": g, "GROUP": m.get("group"), "SEC_CAP": m.get("sec_cap"), "CAP_PCT": m.get("sec_cap_pct"),
                    "APPLIES": applies.get(g), "VALUES": len(vals), "SHORT": len(short),
                    **{k: sum(v[k] for v in vals) for k in ("MBQ", "STK", "SHIP_QTY", "REQ_OP", "REQ_REM")},
                    **{k: sum(v.get(k) or 0 for v in short) for k in ("MSA", "MSA_LEFT") + rem_k},
                    **{f"{k}_ALL": sum(v.get(k) or 0 for v in vals) for k in ("MSA", "MSA_LEFT") + rem_k},
                    **({"REM_KEYS": sorted({x for v in short for x in v.get("REM_KEYS") or []}),
                        "REM_KEYS_ALL": sorted({x for v in vals for x in v.get("REM_KEYS") or []})} if orem is not None else {}),
                    "OPTS": sum(v["OPTS"] or 0 for v in short), "NO_ACS": sum(1 for v in short if v["OPTS"] is None),
                    "ROWS": sorted(vals, key=lambda v: (-v["REQ_REM"], str(v["VAL"])))})
    return {"werks": w, "maj_cat": maj_cat, "grids": out, "rdc": rdc, "pooled": res["pooled"],
            "opt_mbq": mbq_all, "rem_opts": orem is not None}


def store_fits(conn, batch_id: str, maj_cat: str) -> Dict[str, Any]:
    """GET /size-fit/store-fits: per store of the MAJ_CAT, the MSA left that could still go
    to it under the grids the run checks (user 2026-11-26: "add msa rem in store report with
    msa rem opts") — the options whose value in every checked grid (Primary, or with a cap,
    and not switched off for the MAJ_CAT: the GH flag) is a value the store is short in, at a
    store still short in the MAJ_CAT:
      MSA_REM    Σ MSA left of those options (every RDC on a pooled run, else the store's RDC)
      OPTS_LEFT / OPTS_OK  those with MSA left ≥ 1 / passing the run's TBL size check on the
                 sizes left (msa_alloc_optrem); REM_KEYS = them ('GEN_ART|CLR', the hover)"""
    res = fit_all(conn, batch_id, maj_cat)
    meta = {m["grid"]: m for m in res.get("grid_meta", [])}
    try:
        applies = mar.gh_flags(conn, batch_id, maj_cat)
    except Exception as ex:                           # unknown flags: the grid's group / cap decide
        logger.warning(f"[msa-alloc] GH flags of {batch_id} not available: {ex}")
        applies = {}
    checked = [g for g in res["grids"] if g != mar.MJ and applies.get(g) is not False
               and (str(meta.get(g, {}).get("group") or "").lower() == "primary" or meta.get(g, {}).get("sec_cap"))]
    try:
        from app.services import msa_alloc_optrem as orm
        orem: Optional[Dict[tuple, bool]] = {
            (str(o["GEN_ART_NUMBER"]), str(o["CLR"] or "").strip().upper()): bool(o["PASS"])
            for o in orm.options(conn, batch_id, maj_cat)["items"]}
    except Exception as ex:
        logger.warning(f"[msa-alloc] options left of {batch_id} {maj_cat} not available: {ex}")
        orem = None
    left: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))   # RDC (or *) → option → left
    for v in res["variants"]:
        left[POOLED if res["pooled"] else _w(v["RDC"])][f"{v['GEN_ART_NUMBER']}|{v['CLR']}"] += _f(v["LEFT"])
    short: Dict[str, Dict[str, set]] = {g: defaultdict(set) for g in checked}
    for g in checked:
        for x, rows in res["fits"][g]["stores"].items():
            for st in rows:
                if _f(st.get("REQ_REM")) > 0:
                    short[g][st["WERKS"]].add(str(x or ""))
    opts = [(f"{o['GEN_ART_NUMBER']}|{o['CLR']}", o.get("VALS") or {}) for o in res.get("options", [])]
    out = []
    for st in res["fits"][mar.MJ]["stores"].get("", []):
        w = st["WERKS"]
        lf = left[POOLED if res["pooled"] else _w(st.get("RDC"))]
        fit_ok = [] if _f(st.get("REQ_REM")) <= 0 else [
            ok for ok, vals in opts if all(str(vals.get(g, "") or "") in short[g].get(w, ()) for g in checked)]
        d = {"WERKS": w, "MSA_REM": sum(max(lf.get(ok, 0.0), 0.0) for ok in fit_ok)}
        if orem is not None:
            keys = [(ok.split("|", 1)[0], ok.split("|", 1)[1].upper()) for ok in fit_ok]
            rk = [k for k in keys if k in orem]
            d.update(OPTS_LEFT=len(rk), OPTS_OK=sum(1 for k in rk if orem[k]), REM_KEYS=sorted(f"{a}|{b}" for a, b in rk))
        out.append(d)
    return {"maj_cat": maj_cat, "checked": [mar.MJ] + checked, "pooled": res["pooled"], "items": out,
            "rem_opts": orem is not None}


_over_rows_cache: "OrderedDict[tuple, List[Dict[str, Any]]]" = OrderedDict()
_over_lock = threading.Lock()


def _over_size_rows(conn, batch_id: str, maj_cat: str, src: "mar.Sources", attrs: List[str]) -> List[Dict[str, Any]]:
    """The MAJ_CAT's shipped size rows with each attribute's value (one read of
    the run's allocation rows, a few seconds), kept per batch × MAJ_CAT."""
    key = (batch_id, maj_cat)
    with _over_lock:
        if key in _over_rows_cache:
            _over_rows_cache.move_to_end(key)
            return _over_rows_cache[key]
    acols = mar._cols(conn, src.alloc)
    rows = [dict(r) for r in conn.execute(text(mar.over_size_sql(src, acols, " AND A.MAJ_CAT = :mc", attrs)),
                                          src.bind(mc=maj_cat)).mappings()]
    with _over_lock:
        _over_rows_cache[key] = rows
        while len(_over_rows_cache) > 40:
            _over_rows_cache.popitem(last=False)
    return rows


def over_plan(conn, batch_id: str, maj_cat: str, werks: Optional[str] = None) -> Dict[str, Any]:
    """GET /size-fit/over-plan: what the run shipped above 100 % of plan,
    bottom-up — measured on each shipped size (store × variant) and added up
    to the option, the grid value, the store and the MAJ_CAT (user 2026-11-25:
    "over 100% should be bottom up"):
        room = MAX(SZ_MBQ − SZ_STK, 0)   what the size could take before 100 %
                                          of its size plan
        over = MAX(SHIP − room, 0)       shipped above it
    and why (mar.over_cause): PACK (within one pack above the room), ROUNDS
    (a 2nd+ round), OTHER. Grid by grid (Grid Builder order, MJ first) and
    value by value, for the MAJ_CAT or one store of it (werks); a size counts
    in the value its option has in each grid, so every grid adds up to the
    MAJ_CAT (MJ = the MAJ_CAT table's OVER 100%). Whether the run checks each
    grid as in store_grids."""
    src = mar.resolve_sources(conn, batch_id)
    if not src.alloc:
        raise RuntimeError("no allocation snapshot for this batch")
    grids = mar.usable_grids(conn, src)
    attrs = sorted({g["attr"] for g in grids if g["attr"]})
    rows = _over_size_rows(conn, batch_id, maj_cat, src, attrs)
    w = _w(werks) if werks else None
    try:
        applies = mar.gh_flags(conn, batch_id, maj_cat)
    except Exception as ex:                           # the flags only label the rows
        logger.warning(f"[msa-alloc] GH flags of {batch_id} not available: {ex}")
        applies = {}
    sizes = []
    for r in rows:
        if w and _w(r["WERKS"]) != w:
            continue
        ship = _f(r["SHIP"])
        over = max(ship - max(_f(r["SZ_MBQ"]) - _f(r["SZ_STK"]), 0.0), 0.0)
        sizes.append((r, ship, over, mar.over_cause(over, _f(r["PAK"]) or 1.0, _f(r["RND"])) if over > 0 else None))
    sums = ("SHIP_QTY", "OVER") + tuple(f"OVER_{c}" for c in mar.OVER_CAUSES)
    out = []
    for g in grids:
        vals: Dict[str, Dict[str, Any]] = {}
        st_over: Dict[str, set] = defaultdict(set)
        for r, ship, over, cause in sizes:
            x = "" if not g["attr"] else (r.get(f"a:{g['attr']}") or mar.BLANK)
            t = vals.setdefault(x, {"VAL": x, "SIZES_OVER": 0, **{k: 0.0 for k in sums}})
            t["SHIP_QTY"] += ship
            if over > 0:
                t["OVER"] += over
                t[f"OVER_{cause}"] += over
                t["SIZES_OVER"] += 1
                st_over[x].add(r["WERKS"])
        vrows = sorted(vals.values(), key=lambda v: (-v["OVER"], -v["SHIP_QTY"], str(v["VAL"])))
        for v in vrows:
            v["STORES_OVER"] = len(st_over[v["VAL"]])
        out.append({"GRID": g["grid"], "GROUP": g.get("group"), "SEC_CAP": g.get("sec_cap"), "CAP_PCT": g.get("sec_cap_pct"),
                    "APPLIES": applies.get(g["grid"]), "VALUES": len(vrows),
                    "VALUES_OVER": sum(1 for v in vrows if v["OVER"] > 0),
                    "STORES_OVER": len(set().union(*st_over.values())) if st_over else 0,
                    "SIZES_OVER": sum(v["SIZES_OVER"] for v in vrows),
                    **{k: sum(v[k] for v in vrows) for k in sums}, "ROWS": vrows})
    return {"maj_cat": maj_cat, "werks": w, "grids": out}


def detail(conn, batch_id: str, maj_cat: str, gen_art=None, clr=None, var_art: Optional[str] = None,
           rdc: Optional[str] = None, grid: str = mar.MJ) -> Dict[str, Any]:
    """{sizes: the option's sizes with this grid's could still go, rows: one per
    allocator row of the option (or of var_art) and one per store the option never
    reached the allocator in}. STAGE: ALLOC (asked, a rule kept it back), LISTING
    (never reached the allocator), PLAN_MET (asked, but the store needs nothing
    more in the option's value of the grid), SHIPPED, NO_NEED (did not ask for
    the size). NEED = what it asked; COULD_GO = its whole pieces (fit_all), so the
    stores add up to the sizes' could still go and, rule by rule, to their
    REASONS. Without gen_art it only reads the MAJ_CAT (warm-up)."""
    res = fit_all(conn, batch_id, maj_cat)
    if gen_art is None:
        return {"ready": True, "seconds": res["seconds"]}
    gf = _grid_of(res, grid)
    opts = _option_rows(conn, batch_id, maj_cat, res["by_size"])
    ga, c = _art(gen_art), _clr(clr)
    if ga is None:
        raise ValueError("gen_art must be a number")
    pooled = res["pooled"]
    rk = lambda r: POOLED if pooled else (r or "")                         # noqa: E731
    want_rdc = None if pooled or not rdc or rdc == "ALL" else rdc
    v_want = str(var_art).strip().upper() if var_art else None
    pk = lambda v: f"{v['VAR_ART']}|{POOLED if pooled else v['RDC']}"     # noqa: E731
    sizes = [_vrow(v, gf["vfit"].get(pk(v))) for v in res["variants"]
             if v["GEN_ART_NUMBER"] == ga and v["CLR"] == c and (want_rdc is None or v["RDC"] == want_rdc)]
    by_v = {(v["VAR_ART"], POOLED if pooled else v["RDC"]): v for v in sizes}
    x_of = (sizes[0]["VALS"].get(grid, "") if sizes else "")
    need = {s["WERKS"]: s["REQ_REM"] for s in gf["stores"].get(x_of, [])}
    cell_a: Dict[tuple, int] = defaultdict(int)
    cell_l: Dict[tuple, int] = defaultdict(int)
    for s, x, vv, rd, sg, rs, q, _a, _inf in gf["cells"]:
        if (vv, rd) in by_v and (not v_want or vv == v_want):
            if sg == "ALLOC":
                cell_a[(s, vv, rd, rs)] += q
            else:
                cell_l[(s, rd, rs)] += q
    rows: List[Dict[str, Any]] = []
    groups_a: Dict[tuple, List[int]] = defaultdict(list)
    for t in opts["alloc"].get((ga, c), []):
        r = dict(zip(_A_FIELDS, t))
        v = str(r["V"]).strip().upper()
        key = (v, rk(r["RDC"]))
        if (v_want and v != v_want) or (want_rdc and key[1] != want_rdc):
            continue
        szq, ship = _f(r["SZ_REQ"]), _f(r["SHIP_QTY"])
        done = str(r["ALLOC_STATUS"] or "").strip().upper() == "ALLOCATED"
        unmet = szq - ship if not done and szq > ship else 0.0
        s = _w(r["WERKS"])
        vr = by_v.get(key)
        gn = need.get(s, 0.0) if vr else None
        stage = ((("PLAN_MET" if vr is not None and vr["LEFT"] > 0 and (gn or 0) <= 0 else "ALLOC") if unmet > 0
                 else "SHIPPED" if ship > 0 or done else "NO_NEED"))
        rows.append({"STAGE": stage, "REASON": r["REASON"] if stage in ("ALLOC", "PLAN_MET") else "",
                     "WERKS": r["WERKS"], "RDC": r["RDC"], "SRC_RDC": r["SRC_RDC"], "VAR_ART": v,
                     "SZ": r["SZ"], "OPT_TYPE": r["OPT_TYPE"], "ST_RANK": r["ST_RANK"],
                     "OPT_MBQ": r["OPT_MBQ"], "OPT_STK": _opt_stk(r["OPT_MBQ"], r["OPT_REQ"]), "OPT_REQ": r["OPT_REQ"],
                     "SZ_MBQ": r["SZ_MBQ"], "SZ_STK": r["SZ_STK"], "SZ_REQ": szq, "SHIP_QTY": ship,
                     "HOLD_QTY": r["HOLD_QTY"], "POOL_CONSUMED": r["POOL_CONSUMED"], "NEED": unmet,
                     "EST": False, "GRID_NEED": gn, "COULD_GO": 0, "ALLOC_STATUS": r["ALLOC_STATUS"],
                     "ALLOC_ROUND": r["ALLOC_ROUND"], "REMARKS": r["ALLOC_REMARKS"]})
        if unmet > 0:
            groups_a[(s, v, key[1], r["REASON"] or "")].append(len(rows) - 1)
    for k, ix in groups_a.items():                    # one cell over its rows (normally one)
        for i, q in zip(ix, apportion(cell_a.get(k, 0), [rows[i]["NEED"] for i in ix])):
            rows[i]["COULD_GO"] = q
    groups_l: Dict[tuple, List[int]] = defaultdict(list)
    for t in opts["listing"].get((ga, c), []):
        r = dict(zip(_L_FIELDS, t))
        k = rk(r["RDC"])
        if want_rdc and k != want_rdc:
            continue
        q = _f(r["REQ"])
        s = _w(r["WERKS"])
        ts = [vr for (vv, kk), vr in by_v.items() if kk == k and (not v_want or vv == v_want)]
        lv = [vr for vr in ts if vr["LEFT"] > 0]
        gn = need.get(s, 0.0) if ts else None
        one = ts[0] if v_want and ts else None
        rows.append({"STAGE": "PLAN_MET" if lv and (gn or 0) <= 0 else "LISTING", "REASON": r["REASON"],
                     "WERKS": r["WERKS"], "RDC": r["RDC"], "SRC_RDC": None,
                     "VAR_ART": one["VAR_ART"] if one else None, "SZ": one["SZ"] if one else None,
                     "OPT_TYPE": r["OPT_TYPE"], "ST_RANK": r["ST_RANK"], "OPT_MBQ": r["OPT_MBQ"],
                     "OPT_STK": r["STK_TTL"], "OPT_REQ": q, "SZ_MBQ": None, "SZ_STK": None, "SZ_REQ": None,
                     "SHIP_QTY": 0.0, "HOLD_QTY": None, "POOL_CONSUMED": None,
                     "NEED": sum(q * vr["SHARE"] for vr in ts), "EST": True, "GRID_NEED": gn, "COULD_GO": 0,
                     "ALLOC_STATUS": None, "ALLOC_ROUND": None, "REMARKS": None})
        groups_l[(s, k, r["REASON"] or "")].append(len(rows) - 1)
    for k, ix in groups_l.items():
        for i, q in zip(ix, apportion(cell_l.get(k, 0), [max(rows[i]["NEED"], 1e-9) for i in ix])):
            rows[i]["COULD_GO"] = q
    return {"sizes": sizes, "rows": rows, "pooled": pooled, "by_size": res["by_size"], "grid": grid}
