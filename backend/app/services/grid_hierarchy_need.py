"""
Reports › Grid Hierarchy › By grid — need and MSA stock per grid value.

For every MAJ_CAT × Active grid (and MJ), read-only:

    REQ_REM (100%) per value = Σ over stores of MAX(MBQ − STK_TTL, 0) in the
                   grid's own table (ARS_GRID_MJ_<grid>): MBQ before the run's
                   growth %, STK_TTL with PEND_ALC — the need left after the last
                   approved allocation (same basis as the matrix's REQ_REM).
    MSA per value  = Σ FNL_Q of ARS_MSA_TOTAL, the article's value from
                   vw_master_product (the source Grid Builder uses; one row per
                   article); MERGE_<X> = <X> through ARS_MERGE_RULES.
    CAN_GO         = Σ over values MIN(MSA, REQ_REM)
    MSA_NO_NEED    = Σ over values MAX(MSA − REQ_REM, 0) — stock in values the
                   grid has no need for at 100%
    NEED_NO_MSA    = Σ over values MAX(REQ_REM − MSA, 0)
    HELD           = MAX(MJ CAN_GO − grid CAN_GO, 0) — what the MAJ_CAT could take
                   but this grid's values cannot; the reading is based on it, so
                   a grid is never blamed for stock the MAJ_CAT does not need

What a grid can do to that stock depends on its role (Grid Builder + the
MAJ_CAT's flag): Primary = gate (ALLOC_FLAG needs every applied Primary grid's
value to still need stock) and cap; Secondary with sec-cap = cap (MBQ × cap % −
stock per value; MBQ 0 is a hard block); other Secondary = rank only (SEC_CT%);
None = nothing. The reading says "holds back" only for gate / cap grids. The
gate and the cap use the requirement after growth, so the 100% figures are the
conservative side.

The grid tables and the MSA change only with grid runs, the pending-allocation
sync and MSA runs, so their figures are cached for 5 minutes; the flags are read
fresh every call.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.services import grid_hierarchy_report as ghr

MSA_TABLE = "ARS_MSA_TOTAL"
MASTER_VIEW = "vw_master_product"
_TTL = 300
_cache: Dict[str, Any] = {"at": 0.0, "data": None}
_lock = threading.Lock()

ROLE_TEXT = {
    "Gate": "Primary: gate + cap",
    "Cap": "Secondary, sec-cap on",
    "Rank": "Secondary: rank only",
    "None": "Group None: no effect",
}
STATE_ORDER = {"HOLDS": 0, "MAY_LIMIT": 1, "MISMATCH": 2, "NO_PLAN": 3, "NO_NEED": 4, "OK": 5, "NO_MSA": 6, "OFF": 7}


def _val_sql(col: str) -> str:
    return f"UPPER(ISNULL(NULLIF(LTRIM(RTRIM(CAST([{col}] AS NVARCHAR(200)))), ''), '(BLANK)'))"


def _val(v) -> str:
    s = "" if v is None else str(v).strip()
    return s.upper() if s else "(BLANK)"


def _grid_specs(conn) -> List[Dict[str, Any]]:
    """Active non-article grids with a hierarchy column and an output table that
    has MBQ (pivot-only grids such as MJ_SZ have none — they gate, cap and rank
    nothing)."""
    out = []
    for g in ghr._grids(conn):
        if not g["ACTIVE"] or not g["COLUMN"] or not g["OUTPUT_TABLE"] or g["PIVOT_ONLY"]:
            continue
        if not ghr._exists(conn, g["OUTPUT_TABLE"]):
            continue
        have = {r[0].upper() for r in conn.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"),
            {"t": g["OUTPUT_TABLE"]}).fetchall()}
        if not {"MBQ", "STK_TTL", "MAJ_CAT", g["COLUMN"].upper()} <= have:
            continue
        grp = str(g["GROUP"] or "None").strip().capitalize()
        role = "Gate" if grp == "Primary" else ("Cap" if grp == "Secondary" and g["SEC_CAP"] else
                                                ("Rank" if grp == "Secondary" else "None"))
        out.append({"GRID": g["GRID"], "COLUMN": g["COLUMN"], "TABLE": g["OUTPUT_TABLE"], "GROUP": grp,
                    "ROLE": role, "CAP_PCT": g["SEC_CAP_PCT"], "BUILT_AT": g["LAST_RUN_AT"]})
    return out


def _load(conn) -> Dict[str, Any]:
    t0 = time.time()
    specs = _grid_specs(conn)
    mj, mj_info = ghr._mj_requirement(conn, ghr._grids(conn))

    # need per MAJ_CAT × value, each grid's own table
    need: Dict[str, Dict[str, Dict[str, Dict[str, float]]]] = {}
    for s in specs:
        col, tbl = s["COLUMN"], s["TABLE"]
        rows = conn.execute(text(f"""
            SELECT MAJ_CAT, v, SUM(mbq), SUM(stk),
                   SUM(CASE WHEN d > 0 THEN d ELSE 0 END), SUM(CASE WHEN d > 0 THEN 1 ELSE 0 END), COUNT(*)
            FROM (SELECT MAJ_CAT, {_val_sql(col)} AS v, TRY_CAST(MBQ AS FLOAT) AS mbq,
                         ISNULL(TRY_CAST(STK_TTL AS FLOAT), 0) AS stk,
                         TRY_CAST(MBQ AS FLOAT) - ISNULL(TRY_CAST(STK_TTL AS FLOAT), 0) AS d
                  FROM [{tbl}] WITH (NOLOCK) WHERE MAJ_CAT IS NOT NULL) x
            GROUP BY MAJ_CAT, v""")).fetchall()
        per = need.setdefault(s["GRID"], {})
        for mc, v, mbq, stk, req, short, n in rows:
            per.setdefault(str(mc).upper(), {})[v] = {"MBQ": float(mbq or 0), "STK": float(stk or 0),
                                                      "REQ": float(req or 0), "SHORT": int(short or 0),
                                                      "STORES": int(n or 0)}

    # MSA per MAJ_CAT × value of every grid column (vw_master_product values)
    msa: Dict[str, Dict[str, Dict[str, float]]] = {s["GRID"]: {} for s in specs}
    msa_mc: Dict[str, float] = {}
    if ghr._exists(conn, MSA_TABLE):
        vcols = {r[0].upper() for r in conn.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"), {"t": MASTER_VIEW}).fetchall()}
        src: Dict[str, tuple] = {}                        # grid → (kind, column, merge map)
        for s in specs:
            c = s["COLUMN"].upper()
            if c.startswith(ghr.MERGE_COL_PREFIX) and c[len(ghr.MERGE_COL_PREFIX):] in vcols:
                parent = c[len(ghr.MERGE_COL_PREFIX):]
                src[s["GRID"]] = ("merge", parent, {str(k).upper(): str(v).upper()
                                                    for k, v in ghr._merge_map(conn, parent).items()})
            elif c in vcols:
                src[s["GRID"]] = ("view", c, None)
        pcols = sorted({c for _, c, _ in src.values()})
        sel = ", ".join(f"p.[{c}]" for c in pcols)
        rows = conn.execute(text(f"""
            SELECT m.MAJ_CAT{', ' + sel if sel else ''}, SUM(m.FNL_Q)
            FROM [{MSA_TABLE}] m WITH (NOLOCK)
            LEFT JOIN [{MASTER_VIEW}] p WITH (NOLOCK) ON p.ARTICLE_NUMBER = m.ARTICLE_NUMBER
            WHERE m.FNL_Q > 0 AND m.MAJ_CAT IS NOT NULL
            GROUP BY m.MAJ_CAT{', ' + sel if sel else ''}""")).fetchall()
        idx = {c: i + 1 for i, c in enumerate(pcols)}
        for r in rows:
            mc, q = str(r[0]).upper(), float(r[-1] or 0)
            msa_mc[mc] = msa_mc.get(mc, 0.0) + q
            for grid, (kind, c, mp) in src.items():
                v = _val(r[idx[c]])
                if kind == "merge":
                    v = mp.get(v, v)
                d = msa[grid].setdefault(mc, {})
                d[v] = d.get(v, 0.0) + q
    data = {"specs": specs, "need": need, "msa": msa, "msa_mc": msa_mc,
            "mj": {str(k).upper(): v for k, v in mj.items()}, "mj_info": mj_info,
            "computed_at": ghr._fmt_at(ghr.now_ist()), "secs": round(time.time() - t0, 1)}
    logger.info(f"[grid-hier-need] read {len(specs)} grids, {len(msa_mc)} MSA MAJ_CATs in {data['secs']} s")
    return data


def _data(conn, refresh: bool = False) -> Dict[str, Any]:
    with _lock:
        if not refresh and _cache["data"] is not None and time.time() - _cache["at"] < _TTL:
            return _cache["data"]
    data = _load(conn)
    with _lock:
        _cache.update(at=time.time(), data=data)
    return data


def _values(need_v: Dict[str, Dict[str, float]], msa_v: Dict[str, float]) -> List[Dict[str, Any]]:
    out = []
    for v in set(need_v) | set(msa_v):
        n = need_v.get(v) or {}
        req, ms = n.get("REQ", 0.0), msa_v.get(v, 0.0)
        out.append({"VALUE": v, "MBQ": round(n.get("MBQ", 0.0)), "STK": round(n.get("STK", 0.0)),
                    "REQ_REM": round(req), "STORES_SHORT": n.get("SHORT", 0), "STORES": n.get("STORES", 0),
                    "MSA": round(ms), "CAN_GO": round(min(ms, req)), "MSA_NO_NEED": round(max(ms - req, 0.0)),
                    "NEED_NO_MSA": round(max(req - ms, 0.0)), "IN_GRID": bool(n)})
    out.sort(key=lambda r: -(r["REQ_REM"] + r["MSA"]))
    return out


def _reading(role: str, applied: bool, mbq: float, msa: float, held: float, can_go: float,
             req: float, cap_pct: Optional[float], is_mj: bool, mj_req: float = 0.0) -> tuple:
    """(STATE, plain reading) for one MAJ_CAT × grid. held = what the MAJ_CAT could
    take (MJ can go) but this grid's values cannot (grid can go) — stock in
    values with no need, only as far as the MAJ_CAT itself still needs it."""
    n = f"{round(held):,}"
    if is_mj:
        if msa <= 0:
            return "NO_MSA", "No MSA stock for this MAJ_CAT."
        if req <= 0:
            return "NO_NEED", "Stores hold their MBQ at 100% — only the run's growth % can still ask."
        return "OK", f"Stores still need {round(req):,}; {round(can_go):,} of the MSA can go against it."
    if not applied:
        warn = ""
        if role in ("Gate", "Cap") and msa > 0 and mj_req > 0 and (mbq <= 0 or held > 0):
            warn = (" If set to 1 it would stop the MAJ_CAT (no MBQ in any value)." if mbq <= 0
                    else f" If set to 1 it would hold back up to {n}.")
        return "OFF", "Flag 0 — not applied to this MAJ_CAT." + warn
    if mbq <= 0:
        if role == "Gate":
            return "HOLDS", "No MBQ in any value — with flag 1 the gate stops every option of the MAJ_CAT."
        if role == "Cap":
            return "HOLDS", "No MBQ in any value — sec-cap blocks options with MBQ 0 (SEC_CAP_MBQ_ZERO)."
        return "NO_PLAN", "Flag 1 but no MBQ in any value — the grid measures nothing (only lowers SEC_CT%)."
    if msa <= 0:
        return "NO_MSA", "No MSA stock for this MAJ_CAT."
    if mj_req <= 0:
        return "NO_NEED", "The MAJ_CAT has no need at 100% — nothing for this grid to hold back."
    if held >= max(1.0, 0.05 * min(msa, mj_req)):
        share = f"{held / min(msa, mj_req):.0%}"
        if role == "Gate":
            return "HOLDS", (f"{n} ({share}) of the MSA the MAJ_CAT could take is in values with no need — "
                             f"the gate holds it back.")
        if role == "Cap":
            cap = f"{cap_pct:.0f}%" if cap_pct else "its cap %"
            return "MAY_LIMIT", (f"{n} ({share}) of the MSA the MAJ_CAT could take is in values with no need at 100% "
                                 f"— sec-cap lets it go only up to {cap} of MBQ there.")
        return "MISMATCH", (f"{n} ({share}) of the MSA the MAJ_CAT could take is in values with no need — this grid "
                            f"does not hold it back (rank only); check the values (plan or master data).")
    return "OK", "The MSA is in values that need it."


def by_grid(conn, refresh: bool = False) -> Dict[str, Any]:
    d = _data(conn, refresh)
    # flags fresh (edits on the page show at once)
    flags: Dict[str, Dict[str, Any]] = {}
    if ghr._exists(conn, ghr.TABLE):
        cols = [r[0] for r in conn.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t ORDER BY ORDINAL_POSITION"),
            {"t": ghr.TABLE}).fetchall()]
        for r in conn.execute(text(f"SELECT {', '.join(f'[{c}]' for c in cols)} FROM [{ghr.TABLE}] WITH (NOLOCK)")).fetchall():
            flags[str(r[0]).upper()] = {str(c).upper(): r[i] for i, c in enumerate(cols)}
    names: Dict[str, str] = {}
    for mc in flags:
        names[mc] = flags[mc].get("MAJ_CAT") or mc
    mcs = sorted(set(d["msa_mc"]) | {mc for mc, q in d["mj"].items() if q["MBQ"] > 0})
    rows = []
    for mc in mcs:
        msa_tot = d["msa_mc"].get(mc, 0.0)
        q = d["mj"].get(mc) or {}
        req, mbq = float(q.get("REQ") or 0), float(q.get("MBQ") or 0)
        mj_can = min(msa_tot, req)
        st, rd = _reading("Gate", True, mbq, msa_tot, 0.0, mj_can, req, None, True)
        name = names.get(mc, mc)
        rows.append({"MAJ_CAT": name, "GRID": "MJ", "COLUMN": "MJ", "FLAG": "1", "ROLE": "Gate",
                     "ROLE_TEXT": "Primary: gate (always)", "MBQ": round(mbq), "STK": round(float(q.get("STK") or 0)),
                     "REQ_REM": round(req), "MSA": round(msa_tot), "CAN_GO": round(mj_can), "HELD": 0,
                     "MSA_NO_NEED": round(max(msa_tot - req, 0.0)), "NEED_NO_MSA": round(max(req - msa_tot, 0.0)),
                     "VALUES": 1, "PLANNED": 1 if mbq > 0 else 0, "STATE": st, "READING": rd,
                     "IN_MSA_STOCK": msa_tot > 0, "NO_ROW": mc not in flags})
        for s in d["specs"]:
            vals = _values(d["need"].get(s["GRID"], {}).get(mc, {}), d["msa"].get(s["GRID"], {}).get(mc, {}))
            fl = flags.get(mc, {}).get(s["COLUMN"].upper()) if mc in flags else None
            applied = (mc not in flags) or ghr._flag(fl) == 1      # no row → Listing applies every grid
            g_mbq = sum(v["MBQ"] for v in vals)
            g_req = sum(v["REQ_REM"] for v in vals)
            g_msa = sum(v["MSA"] for v in vals)
            can_go = sum(v["CAN_GO"] for v in vals)
            no_need = sum(v["MSA_NO_NEED"] for v in vals)
            held = max(mj_can - can_go, 0.0)
            st, rd = _reading(s["ROLE"], applied, g_mbq, g_msa, held, can_go, g_req, s["CAP_PCT"], False, req)
            rows.append({"MAJ_CAT": name, "GRID": s["GRID"], "COLUMN": s["COLUMN"],
                         "FLAG": ("1 (no row)" if mc not in flags else (None if fl is None else str(fl).strip())),
                         "ROLE": s["ROLE"], "ROLE_TEXT": ROLE_TEXT[s["ROLE"]]
                         + (f" {s['CAP_PCT']:.0f}%" if s["ROLE"] == "Cap" and s["CAP_PCT"] else ""),
                         "MBQ": g_mbq, "STK": sum(v["STK"] for v in vals), "REQ_REM": g_req, "MSA": g_msa,
                         "CAN_GO": can_go, "HELD": round(held), "MSA_NO_NEED": no_need,
                         "NEED_NO_MSA": sum(v["NEED_NO_MSA"] for v in vals),
                         "VALUES": len(vals), "PLANNED": sum(1 for v in vals if v["MBQ"] > 0),
                         "STATE": st, "READING": rd, "IN_MSA_STOCK": msa_tot > 0, "NO_ROW": mc not in flags})
    counts: Dict[str, int] = {}
    for r in rows:
        if r["IN_MSA_STOCK"]:
            counts[r["STATE"]] = counts.get(r["STATE"], 0) + 1
    return {"rows": rows, "counts": counts, "computed_at": d["computed_at"], "secs": d["secs"],
            "grids": [{k: s[k] for k in ("GRID", "COLUMN", "ROLE", "GROUP", "CAP_PCT", "BUILT_AT")} for s in d["specs"]],
            "mj_built_at": d["mj_info"].get("built_at")}


def grid_values(conn, maj_cat: str, grid: str) -> Dict[str, Any]:
    d = _data(conn)
    mc = str(maj_cat or "").strip().upper()
    if str(grid).upper() == "MJ":
        q = d["mj"].get(mc) or {}
        ms = d["msa_mc"].get(mc, 0.0)
        vals = _values({"(MAJ_CAT)": {"MBQ": q.get("MBQ", 0), "STK": q.get("STK", 0), "REQ": q.get("REQ", 0),
                                      "SHORT": q.get("SHORT", 0), "STORES": q.get("STORES", 0)}} if q else {},
                       {"(MAJ_CAT)": ms} if ms else {})
        return {"maj_cat": maj_cat, "grid": "MJ", "column": "MJ", "values": vals, "computed_at": d["computed_at"]}
    s = next((x for x in d["specs"] if x["GRID"].upper() == str(grid).upper()), None)
    if not s:
        raise ValueError(f"Grid {grid} is not an Active grid with a table column.")
    vals = _values(d["need"].get(s["GRID"], {}).get(mc, {}), d["msa"].get(s["GRID"], {}).get(mc, {}))
    return {"maj_cat": maj_cat, "grid": s["GRID"], "column": s["COLUMN"], "role": s["ROLE"],
            "role_text": ROLE_TEXT[s["ROLE"]], "values": vals, "computed_at": d["computed_at"],
            "table": s["TABLE"], "built_at": s["BUILT_AT"]}
