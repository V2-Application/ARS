"""
Reports › Size Swap — MSA stock on sizes the size plan does not have, and the
size swap (Master_ALC_INPUT_SWAP_SZ) that moves it onto a plan size.

Size plan: Master_CONT_SZ holds the size curve (CONT) per store (ST_CD) and the
'CO' default, per MAJ_CAT × SZ. Allocation Stage B
(rule_engine_new._stage_b_fill_cont) joins it on the article's SZ, so a size
with no plan row gets CONT 0 → SZ_MBQ 0 and its warehouse stock is never sent.
That holds for SZ_APPLICABLE = 'Y' MAJ_CATs (blank / missing counts as 'Y', as
in Stage B); 'N' MAJ_CATs split the option evenly over its sizes and need no plan.

Size swap: VW_MASTER_PRODUCT emits SIZE_PLN for an article whose (effective
MAJ_CAT, MASTER_PRODUCT.SZ) is (MAJ_CAT, SIZE_INV) in the swap table. The MSA
reads the view, so a swap saved here moves the stock onto the plan size from
the next MSA run — Grid, Listing and Allocation follow from there.

build_report() returns
    msa      the MSA run read (sequence, date)
    kpis     counts and quantities per state
    rows     one row per MAJ_CAT × inventory size (MASTER_PRODUCT.SZ) whose MSA
             size has FNL_Q > 0 and no plan row (CONT > 0) at any store or CO
    plans    per MAJ_CAT: its plan sizes (stores, CO, average CONT)
    swaps    every swap row: is SIZE_PLN a plan size, MSA stock it moves
save_changes() adds / changes / deletes swap rows in one transaction (checked
against the value the user saw) and logs each to ARS_SWAP_SZ_HISTORY.
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services.grid_hierarchy_report import _master_majcats

MSA_TABLE = "ARS_MSA_TOTAL"
SWAP_TABLE = "Master_ALC_INPUT_SWAP_SZ"
PLAN_TABLE = "Master_CONT_SZ"
PRODUCT_TABLE = "MASTER_PRODUCT"
HIER_TABLE = "ARS_GRID_HIERARCHY"
HISTORY = "ARS_SWAP_SZ_HISTORY"
SRC_NO_PLAN = "NO_PLAN"       # saved from the Sizes without plan tab
SRC_SWAP = "SWAP"             # saved from the Size swap tab
MAX_CHANGES = 2000

# What a row of Sizes without plan needs
STATES = {
    "NO_SWAP": "Pick a plan size",
    "SWAP_UNPLANNED": "Swap goes to a size that is not planned",
    "WAITING_MSA": "Swap saved — moves at the next MSA run",
    "NO_INV_SIZE": "Article has no size in the product master — cannot be swapped",
    "NO_PLAN": "MAJ_CAT has no size plan — upload Master_CONT_SZ first",
}

# What a row of the swap table (Size swap tab) needs
SWAP_STATES = {
    "UNPLANNED": "SIZE_PLN is not a plan size — stock swapped onto it gets CONT 0; pick a plan size",
    "INV_PLANNED": "SIZE_INV is itself a plan size — the swap is not needed; delete it",
    "OK": "Swap goes to a plan size",
    "NO_PLAN": "MAJ_CAT has no size plan — upload Master_CONT_SZ first",
}

_CACHE_TTL = 300              # the plan: GROUP BY over ~1.8M Master_CONT_SZ rows
_plan_lock = threading.Lock()
_plan_cache: Dict[str, Any] = {"at": 0.0, "data": None}


class ConflictError(ValueError):
    """A swap row changed after the user loaded the page."""

    def __init__(self, conflicts: List[Dict[str, Any]]):
        super().__init__(f"{len(conflicts)} swap(s) were changed by someone else since you loaded "
                         f"the page — refresh and redo them")
        self.conflicts = conflicts


class SaveErrors(ValueError):
    """Row-level problems (nothing was written)."""

    def __init__(self, errors: List[Dict[str, Any]]):
        super().__init__(f"{len(errors)} problem(s) — nothing was saved")
        self.errors = errors


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT CASE WHEN OBJECT_ID(:t, 'U') IS NULL THEN 0 ELSE 1 END"),
                             {"t": f"dbo.{name}"}).scalar())


def _clean(v) -> Optional[str]:
    s = None if v is None else str(v).strip()
    return s or None


def _key(mc, inv) -> Tuple[str, str]:
    """Swap key as SQL Server compares it (trimmed, case-insensitive collation)."""
    return ((mc or "").strip().upper(), (inv or "").strip().upper())


_LETTER = ["XXXS", "XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "5XL", "6XL", "7XL", "8XL"]


def size_order(sz: str) -> tuple:
    """Sort sizes the way a buyer reads them: 0-3M < 3-6M < … < 2-3Y < … < 28 < 30;
    S < M < L < XL < 2XL; FS / A and other words last."""
    s = (sz or "").strip().upper()
    if s in _LETTER:
        return (1, _LETTER.index(s), 0.0, s)
    m = re.match(r"^(\d+(?:\.\d+)?)", s)
    if m:
        unit = 0 if s.endswith("M") and not s.endswith("CM") else 1 if s.endswith("Y") else 2
        return (0, unit, float(m.group(1)), s)
    return (2, 0, 0.0, s)


# ── reading ───────────────────────────────────────────────────────────────

def _plans(conn, refresh: bool = False) -> Dict[str, Dict[str, Any]]:
    """Per MAJ_CAT (upper): sizes with CONT > 0 at a store or CO."""
    with _plan_lock:
        if not refresh and _plan_cache["data"] is not None and time.time() - _plan_cache["at"] < _CACHE_TTL:
            return _plan_cache["data"]
    out: Dict[str, Dict[str, Any]] = {}
    if _exists(conn, PLAN_TABLE):
        rows = conn.execute(text(f"""
            SELECT LTRIM(RTRIM(MAJ_CAT)) AS MAJ_CAT, LTRIM(RTRIM(SZ)) AS SZ,
                   COUNT(DISTINCT CASE WHEN LTRIM(RTRIM(ST_CD)) <> 'CO' THEN ST_CD END) AS STORES,
                   MAX(CASE WHEN LTRIM(RTRIM(ST_CD)) = 'CO' THEN TRY_CAST(CONT AS FLOAT) END) AS CO_CONT,
                   AVG(TRY_CAST(CONT AS FLOAT)) AS AVG_CONT
            FROM [{PLAN_TABLE}] WITH (NOLOCK)
            WHERE TRY_CAST(CONT AS FLOAT) > 0 AND NULLIF(LTRIM(RTRIM(SZ)), '') IS NOT NULL
              AND NULLIF(LTRIM(RTRIM(MAJ_CAT)), '') IS NOT NULL
            GROUP BY LTRIM(RTRIM(MAJ_CAT)), LTRIM(RTRIM(SZ))""")).fetchall()
        for mc, sz, stores, co, avg in rows:
            p = out.setdefault(mc.upper(), {"MAJ_CAT": mc, "sizes": [], "set": set()})
            p["sizes"].append({"SZ": sz, "STORES": int(stores or 0),
                               "CO_CONT": None if co is None else round(co, 4),
                               "AVG_CONT": None if avg is None else round(avg, 4)})
            p["set"].add(sz.upper())
        for p in out.values():
            p["sizes"].sort(key=lambda s: size_order(s["SZ"]))
    with _plan_lock:
        _plan_cache.update(at=time.time(), data=out)
    return out


def _sz_applicable(conn) -> Dict[str, str]:
    if not _exists(conn, HIER_TABLE):
        return {}
    rows = conn.execute(text(f"SELECT MAJ_CAT, SZ_APPLICABLE FROM [{HIER_TABLE}] WITH (NOLOCK)")).fetchall()
    return {str(mc).strip().upper(): (str(v).strip().upper() if v is not None else "") for mc, v in rows if mc}


def _swaps(conn) -> Dict[Tuple[str, str], Dict[str, Any]]:
    if not _exists(conn, SWAP_TABLE):
        return {}
    rows = conn.execute(text(f"""
        SELECT MAJ_CAT, SIZE_INV, SIZE_PLN, UPLOAD_DATETIME
        FROM [{SWAP_TABLE}] WITH (NOLOCK)""")).fetchall()
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for mc, inv, pln, at in rows:
        k = _key(mc, inv)
        cur = out.get(k)
        pln = _clean(pln)
        # the view takes MIN(SIZE_PLN) over a duplicated key and ignores blank
        if cur is None or (pln and (cur["SIZE_PLN"] is None or pln < cur["SIZE_PLN"])):
            out[k] = {"MAJ_CAT": _clean(mc), "SIZE_INV": _clean(inv), "SIZE_PLN": pln,
                      "UPLOAD_DATETIME": _clean(at), "ROWS": (cur or {}).get("ROWS", 0) + 1}
        else:
            cur["ROWS"] += 1
    return out


def _msa_run(conn) -> Dict[str, Any]:
    r = conn.execute(text(f"""
        SELECT MAX(sequence_id), MAX([DATE]), COUNT(*) FROM [{MSA_TABLE}] WITH (NOLOCK)""")).fetchone()
    d = r[1]
    return {"sequence_id": r[0], "date": d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else (str(d)[:10] if d else None),
            "rows": int(r[2] or 0)}


def _msa_sizes(conn) -> List[Dict[str, Any]]:
    """MSA stock per MAJ_CAT × MSA size × inventory size (MASTER_PRODUCT.SZ), FNL_Q > 0."""
    base = f"""
        FROM [{MSA_TABLE}] T WITH (NOLOCK)
        LEFT JOIN [{PRODUCT_TABLE}] MP WITH (NOLOCK)
               ON MP.ARTICLE_NUMBER = TRY_CAST(T.ARTICLE_NUMBER AS BIGINT)
        WHERE T.MAJ_CAT IS NOT NULL"""
    raw = "NULLIF(LTRIM(RTRIM(MP.SZ)), '')"
    rows = conn.execute(text(f"""
        SELECT T.MAJ_CAT, LTRIM(RTRIM(T.SZ)) AS SZ, {raw} AS INV_SZ,
               MAX(T.SEG), MAX(T.DIV), MAX(T.SUB_DIV),
               SUM(ISNULL(T.FNL_Q, 0)), SUM(ISNULL(T.STK_QTY, 0)),
               COUNT(DISTINCT T.ARTICLE_NUMBER), COUNT(DISTINCT T.GEN_ART_NUMBER),
               SUM(CASE WHEN MP.ARTICLE_NUMBER IS NULL THEN 1 ELSE 0 END)
        {base}
        GROUP BY T.MAJ_CAT, LTRIM(RTRIM(T.SZ)), {raw}
        HAVING SUM(ISNULL(T.FNL_Q, 0)) > 0""")).fetchall()
    by_rdc = conn.execute(text(f"""
        SELECT T.MAJ_CAT, LTRIM(RTRIM(T.SZ)), {raw}, T.RDC, SUM(ISNULL(T.FNL_Q, 0)),
               COUNT(DISTINCT T.ARTICLE_NUMBER)
        {base}
        GROUP BY T.MAJ_CAT, LTRIM(RTRIM(T.SZ)), {raw}, T.RDC
        HAVING SUM(ISNULL(T.FNL_Q, 0)) > 0""")).fetchall()
    rdcs: Dict[tuple, List[tuple]] = {}
    for mc, sz, inv, rdc, q, arts in by_rdc:
        rdcs.setdefault((mc, sz, inv), []).append((rdc or "?", q, int(arts or 0)))
    out = []
    for mc, sz, inv, seg, div, sub, fnl, stk, arts, gens, unmatched in rows:
        parts = sorted(rdcs.get((mc, sz, inv), []), key=lambda x: -x[1])
        out.append({"MAJ_CAT": mc, "SZ": sz, "INV_SZ": inv, "SEG": seg, "DIV": div, "SUB_DIV": sub,
                    "FNL_Q": round(fnl or 0), "STK_QTY": round(stk or 0), "ARTICLES": int(arts or 0),
                    "GEN_ARTS": int(gens or 0), "NOT_IN_MASTER": int(unmatched or 0),
                    "RDC_Q": " · ".join(f"{r} {round(q):,}" for r, q, _ in parts), "RDCS": len(parts),
                    "RDC_LIST": [{"RDC": r, "FNL_Q": round(q), "VAR_ART": a} for r, q, a in parts]})
    return out


def _history_marks(conn) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Per swap key: times changed, last change."""
    if not _exists(conn, HISTORY):
        return {}
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in conn.execute(text(f"""
            SELECT MAJ_CAT, SIZE_INV, OLD_SIZE_PLN, NEW_SIZE_PLN, ACTION, REMARKS,
                   CHANGED_BY, CHANGED_BY_NAME, CHANGED_AT
            FROM [{HISTORY}] WITH (NOLOCK) ORDER BY ID""")).mappings():
        h = out.setdefault(_key(r["MAJ_CAT"], r["SIZE_INV"]), {"n": 0})
        h.update(n=h["n"] + 1, at=_fmt_at(r["CHANGED_AT"]), by=r["CHANGED_BY_NAME"] or r["CHANGED_BY"],
                 frm=r["OLD_SIZE_PLN"], to=r["NEW_SIZE_PLN"], action=r["ACTION"], remarks=r["REMARKS"])
    return out


def _fmt_at(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d %H:%M:%S") if v is not None else None


def _nearest(inv: str, plan: Dict[str, Any]) -> Optional[str]:
    """Closest plan size of the same kind (16-17Y → 15Y, 3-6M → 6-12M, 4XL → 3XL, 42 → 40)."""
    o = size_order(inv)
    if o[0] == 2:
        return None
    best = None
    for s in plan["sizes"]:
        p = size_order(s["SZ"])
        if p[0] != o[0] or (o[0] == 0 and p[1] != o[1]):
            continue
        d = abs(p[2] - o[2]) if o[0] == 0 else abs(p[1] - o[1])
        if best is None or d < best[0]:
            best = (d, s["SZ"])
    return best[1] if best else None


def _suggest(inv: Optional[str], plan: Optional[Dict[str, Any]],
             targets: Dict[str, Dict[str, int]], pln: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """The inventory size itself when it is a plan size (= delete the swap); else the
    nearest plan size to the inventory size, then to the current SIZE_PLN (36 → XS
    with XS unplanned → S); else the plan size other MAJ_CATs swap this size to most;
    else the plan's only size."""
    if not inv or not plan:
        return None, None
    own = next((s["SZ"] for s in plan["sizes"] if s["SZ"].upper() == inv.strip().upper()), None)
    if own:
        return own, f"{inv} is itself a plan size — delete the swap so its stock stays on {own}"
    cands = {t: n for t, n in (targets.get(inv.upper()) or {}).items() if t in plan["set"]}
    other = None
    if cands:
        best = max(cands, key=lambda t: (cands[t], t))
        name = next((s["SZ"] for s in plan["sizes"] if s["SZ"].upper() == best), best)
        other = (name, f"{cands[best]} other MAJ_CAT(s) swap {inv} to {name}")
    also = lambda near: f"; {other[1]}" if other and other[0] != near else ""   # noqa: E731
    near = _nearest(inv, plan)
    if near:
        return near, "Nearest plan size" + also(near)
    near = _nearest(pln, plan) if pln else None
    if near:
        return near, f"Nearest plan size to the current swap size {pln}" + also(near)
    if not other and len(plan["sizes"]) == 1:       # free-size plan (KI_BOOTY: A only)
        return plan["sizes"][0]["SZ"], "The only plan size of the MAJ_CAT"
    return other or (None, None)


def swap_tally(swap_rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """Swap rows and the MSA stock on them, per swap state (the Size swap tab's filter)."""
    return {s: {"rows": sum(1 for r in swap_rows if r["STATE"] == s),
                "fnl_q": sum(r["MSA_FNL_Q"] for r in swap_rows if r["STATE"] == s)} for s in SWAP_STATES}


def build_report(conn, refresh: bool = False) -> Dict[str, Any]:
    plans = _plans(conn, refresh)
    sza = _sz_applicable(conn)
    swaps = _swaps(conn)
    marks = _history_marks(conn)
    msa = _msa_sizes(conn)
    hier = _master_majcats(conn)

    # how other MAJ_CATs swap each inventory size (for a suggestion)
    targets: Dict[str, Dict[str, int]] = {}
    for (mc_u, inv_u), s in swaps.items():
        if s["SIZE_PLN"]:
            t = targets.setdefault(inv_u, {})
            t[s["SIZE_PLN"].upper()] = t.get(s["SIZE_PLN"].upper(), 0) + 1

    stock_by_inv: Dict[Tuple[str, str], Dict[str, Any]] = {}
    rows, skipped = [], {"rows": 0, "majcats": set(), "fnl_q": 0}
    for m in msa:
        if m["INV_SZ"]:
            s = stock_by_inv.setdefault(_key(m["MAJ_CAT"], m["INV_SZ"]),
                                        {"FNL_Q": 0, "ARTICLES": 0, "MSA_SZ": set(), "RDC": {}})
            s["FNL_Q"] += m["FNL_Q"]
            s["ARTICLES"] += m["ARTICLES"]
            s["MSA_SZ"].add(m["SZ"])
            for x in m["RDC_LIST"]:
                d = s["RDC"].setdefault(x["RDC"], {"RDC": x["RDC"], "FNL_Q": 0, "VAR_ART": 0})
                d["FNL_Q"] += x["FNL_Q"]
                d["VAR_ART"] += x["VAR_ART"]
        mc_u = m["MAJ_CAT"].upper()
        plan = plans.get(mc_u)
        if plan and (m["SZ"] or "").upper() in plan["set"]:
            continue
        if sza.get(mc_u) == "N":
            skipped["rows"] += 1
            skipped["majcats"].add(m["MAJ_CAT"])
            skipped["fnl_q"] += m["FNL_Q"]
            continue
        swap = swaps.get(_key(m["MAJ_CAT"], m["INV_SZ"])) if m["INV_SZ"] else None
        cur = swap["SIZE_PLN"] if swap else None
        if not plan:
            state = "NO_PLAN"
        elif not m["INV_SZ"]:
            state = "NO_INV_SIZE"
        elif cur and cur.upper() in plan["set"]:
            state = "WAITING_MSA"
        elif cur:
            state = "SWAP_UNPLANNED"
        else:
            state = "NO_SWAP"
        sug, why = _suggest(m["INV_SZ"], plan, targets, cur) if state in ("NO_SWAP", "SWAP_UNPLANNED") else (None, None)
        h = marks.get(_key(m["MAJ_CAT"], m["INV_SZ"])) if m["INV_SZ"] else None
        rows.append({**m, "SZ_APPLICABLE": sza.get(mc_u) or "(blank = Y)",
                     "SWAP_NOW": cur, "SWAP_ROWS": swap["ROWS"] if swap else 0,
                     "INV_PLANNED": "Y" if plan and m["INV_SZ"] and m["INV_SZ"].upper() in plan["set"] else "",
                     "PLAN_SIZES": len(plan["sizes"]) if plan else 0,
                     "PLAN_LIST": ", ".join(s["SZ"] for s in plan["sizes"]) if plan else "",
                     "STATE": state, "STATE_TEXT": STATES[state], "SUGGEST": sug, "SUGGEST_WHY": why,
                     "CHANGES": (h or {}).get("n", 0), "_H": h})
    rows.sort(key=lambda r: (-r["FNL_Q"], r["MAJ_CAT"], size_order(r["INV_SZ"] or "")))

    swap_rows = []
    for k, s in swaps.items():
        plan = plans.get(k[0])
        stock = stock_by_inv.get(k) or {}
        h = marks.get(k)
        hi = hier.get(s["MAJ_CAT"]) or {}
        plan_ok = "No plan" if not plan else "Y" if s["SIZE_PLN"] and s["SIZE_PLN"].upper() in plan["set"] else "N"
        inv_planned = bool(plan) and k[1] in plan["set"]
        state = ("NO_PLAN" if not plan else "INV_PLANNED" if inv_planned
                 else "OK" if plan_ok == "Y" else "UNPLANNED")
        sug, why = (_suggest(s["SIZE_INV"], plan, targets, s["SIZE_PLN"])
                    if state in ("UNPLANNED", "INV_PLANNED") else (None, None))
        swap_rows.append({
            "MAJ_CAT": s["MAJ_CAT"], "SIZE_INV": s["SIZE_INV"], "SIZE_PLN": s["SIZE_PLN"],
            "SEG": hi.get("SEG"), "DIV": hi.get("DIV"), "SUB_DIV": hi.get("SUB_DIV"),
            "SZ_APPLICABLE": sza.get(k[0]) or "(blank = Y)",
            "PLAN_OK": plan_ok, "INV_PLANNED": "Y" if inv_planned else "",
            "STATE": state, "STATE_TEXT": SWAP_STATES[state], "SUGGEST": sug, "SUGGEST_WHY": why,
            "MSA_FNL_Q": stock.get("FNL_Q", 0), "MSA_ARTICLES": stock.get("ARTICLES", 0),
            "MSA_SZ": ", ".join(sorted(stock.get("MSA_SZ") or [])),
            "RDC_LIST": sorted((stock.get("RDC") or {}).values(), key=lambda x: -x["FNL_Q"]),
            "ROWS": s["ROWS"], "UPLOAD_DATETIME": s["UPLOAD_DATETIME"],
            "CHANGES": (h or {}).get("n", 0), "_H": h})
    swap_rows.sort(key=lambda r: (r["MAJ_CAT"] or "", size_order(r["SIZE_INV"] or "")))

    def tally(state):
        rs = [r for r in rows if r["STATE"] == state]
        return {"rows": len(rs), "fnl_q": sum(r["FNL_Q"] for r in rs)}

    kpis = {
        "rows": len(rows), "majcats": len({r["MAJ_CAT"] for r in rows}),
        "fnl_q": sum(r["FNL_Q"] for r in rows), "articles": sum(r["ARTICLES"] for r in rows),
        "states": {s: tally(s) for s in STATES},
        "skipped_na": {"rows": skipped["rows"], "majcats": len(skipped["majcats"]), "fnl_q": skipped["fnl_q"]},
        "swaps": len(swap_rows),
        "swaps_unplanned": sum(1 for r in swap_rows if r["PLAN_OK"] == "N"),
        "swaps_unplanned_q": sum(r["MSA_FNL_Q"] for r in swap_rows if r["PLAN_OK"] == "N"),
        "swap_states": swap_tally(swap_rows),
        "plan_majcats": len(plans),
        "changes": sum(h["n"] for h in marks.values()),
    }
    return {"msa": _msa_run(conn), "kpis": kpis, "states": STATES, "swap_states": SWAP_STATES,
            "rows": rows, "swaps": swap_rows,
            "plans": {p["MAJ_CAT"]: p["sizes"] for p in plans.values()},
            "read_at": _fmt_at(now_ist())}


def history(conn, maj_cat: Optional[str] = None, limit: int = 5000) -> Dict[str, Any]:
    if not _exists(conn, HISTORY):
        return {"items": [], "total": 0, "saves": 0, "users": []}
    where, params = "", {}
    if maj_cat:
        where, params = "WHERE MAJ_CAT = :mc", {"mc": maj_cat}
    rows = [dict(r, CHANGED_AT=_fmt_at(r["CHANGED_AT"])) for r in conn.execute(text(f"""
        SELECT ID, CHANGE_ID, MAJ_CAT, SIZE_INV, OLD_SIZE_PLN, NEW_SIZE_PLN, ACTION, SOURCE,
               MSA_SZ, MSA_FNL_Q, MSA_SEQ, REMARKS, CHANGED_BY, CHANGED_BY_NAME, CHANGED_AT
        FROM [{HISTORY}] WITH (NOLOCK) {where} ORDER BY ID DESC"""), params).mappings()]
    return {"items": rows[:limit], "total": len(rows), "saves": len({r["CHANGE_ID"] for r in rows}),
            "users": sorted({r["CHANGED_BY_NAME"] or r["CHANGED_BY"] for r in rows})}


# ── saving ────────────────────────────────────────────────────────────────

def _ensure_history(conn) -> None:
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{HISTORY}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{HISTORY} (
                ID              BIGINT IDENTITY(1,1) CONSTRAINT PK_{HISTORY} PRIMARY KEY,
                CHANGE_ID       NVARCHAR(40)   NOT NULL,   -- one per save
                MAJ_CAT         NVARCHAR(255)  NOT NULL,
                SIZE_INV        NVARCHAR(50)   NOT NULL,
                OLD_SIZE_PLN    NVARCHAR(50)   NULL,       -- NULL = there was no swap row
                NEW_SIZE_PLN    NVARCHAR(50)   NULL,       -- NULL = swap row deleted
                ACTION          NVARCHAR(10)   NOT NULL,   -- INSERT | UPDATE | DELETE
                SOURCE          NVARCHAR(20)   NOT NULL,   -- NO_PLAN | SWAP (tab it was saved from)
                MSA_SZ          NVARCHAR(200)  NULL,       -- size(s) the MSA showed for it at save time
                MSA_FNL_Q       FLOAT          NULL,       -- MSA stock on that inventory size at save time
                MSA_SEQ         INT            NULL,
                REMARKS         NVARCHAR(1000) NOT NULL,
                CHANGED_BY      NVARCHAR(100)  NOT NULL,
                CHANGED_BY_NAME NVARCHAR(200)  NULL,
                CHANGED_AT      DATETIME2(0)   NOT NULL    -- IST
            );
            CREATE INDEX IX_{HISTORY}_KEY ON dbo.{HISTORY} (MAJ_CAT, SIZE_INV, CHANGED_AT DESC);
        END"""))


def _validate(changes: List[Dict[str, Any]], plans: Dict[str, Dict[str, Any]]) -> tuple:
    items, errors, seen = [], [], set()
    for i, ch in enumerate(changes):
        mc, inv = _clean(ch.get("maj_cat")), _clean(ch.get("size_inv"))
        new = _clean(ch.get("size_pln"))
        where = f"{mc or '?'} · {inv or '?'}"

        def bad(msg):
            errors.append({"index": i, "where": where, "error": msg})

        if not mc or not inv:
            bad("MAJ_CAT and inventory size are required")
            continue
        if len(mc) > 255 or len(inv) > 50 or (new and len(new) > 50):
            bad("too long (MAJ_CAT ≤ 255, sizes ≤ 50 characters)")
            continue
        k = _key(mc, inv)
        if k in seen:
            bad("changed twice in one save")
            continue
        seen.add(k)
        if new and new.upper() == k[1]:
            bad("plan size is the inventory size — delete the swap instead")
            continue
        plan = plans.get(k[0])
        if new and plan and new.upper() not in plan["set"]:
            bad(f"{new} is not a plan size of {mc} (plan: {', '.join(s['SZ'] for s in plan['sizes'])})")
            continue
        if new and plan:          # keep the plan's spelling
            new = next(s["SZ"] for s in plan["sizes"] if s["SZ"].upper() == new.upper())
        old = ch.get("old", None)
        items.append({"i": i, "where": where, "mc": mc, "inv": inv, "key": k, "new": new,
                      "old": _clean(old), "check": "old" in ch, "source": ch.get("source") or SRC_NO_PLAN})
    return items, errors


def save_changes(engine, changes: List[Dict[str, Any]], remarks: str, user_name: str,
                 full_name: Optional[str], source: str = SRC_NO_PLAN) -> Dict[str, Any]:
    """changes: [{maj_cat, size_inv, size_pln (blank = delete the swap), old (SIZE_PLN the
    user saw; None = no swap row; leave out = no check)}]."""
    remarks = (remarks or "").strip()
    if len(remarks) < 3:
        raise ValueError("Remarks are required (why the swap changes)")
    if not changes:
        raise ValueError("Nothing to save")
    if len(changes) > MAX_CHANGES:
        raise ValueError(f"At most {MAX_CHANGES} changes per save")
    src = source if source in (SRC_NO_PLAN, SRC_SWAP) else SRC_NO_PLAN
    at = now_ist()
    change_id = f"{at:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    with engine.begin() as conn:
        plans = _plans(conn, refresh=True)
        items, errors = _validate(changes, plans)
        if errors:
            raise SaveErrors(errors)
        # MSA stock on each inventory size, for the log (read before taking any lock)
        msa: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for m in _msa_sizes(conn):
            if m["INV_SZ"]:
                s = msa.setdefault(_key(m["MAJ_CAT"], m["INV_SZ"]), {"SZ": set(), "FNL_Q": 0})
                s["SZ"].add(m["SZ"])
                s["FNL_Q"] += m["FNL_Q"]
        seq = _msa_run(conn)["sequence_id"]
        _ensure_history(conn)

        # current rows of these MAJ_CATs, locked (HOLDLOCK also stops a parallel insert)
        mcs = sorted({it["mc"] for it in items})
        cur: Dict[Tuple[str, str], List[tuple]] = {}
        for j in range(0, len(mcs), 500):
            chunk = mcs[j:j + 500]
            ph = ", ".join(f":m{n}" for n in range(len(chunk)))
            for mc, inv, pln in conn.execute(text(f"""
                    SELECT MAJ_CAT, SIZE_INV, SIZE_PLN FROM [{SWAP_TABLE}] WITH (UPDLOCK, HOLDLOCK)
                    WHERE LTRIM(RTRIM(MAJ_CAT)) IN ({ph})"""),
                    {f"m{n}": v for n, v in enumerate(chunk)}).fetchall():
                cur.setdefault(_key(mc, inv), []).append((mc, inv, _clean(pln)))

        conflicts, todo = [], []
        for it in items:
            rows = cur.get(it["key"], [])
            now = min((p for _, _, p in rows if p), default=None)
            if it["check"] and (now or "").upper() != (it["old"] or "").upper():
                conflicts.append({"MAJ_CAT": it["mc"], "SIZE_INV": it["inv"], "YOU_SAW": it["old"], "NOW": now})
                continue
            if (now or "").upper() == (it["new"] or "").upper() and (rows or not it["new"]):
                continue                                   # nothing changes
            todo.append((it, rows, now))
        if conflicts:
            raise ConflictError(conflicts)

        stamp = at.strftime("%Y-%m-%d %H:%M:%S")
        log, counts = [], {"INSERT": 0, "UPDATE": 0, "DELETE": 0}
        for it, rows, now in todo:
            if not it["new"]:
                action = "DELETE"
                for mc, inv, _ in rows:
                    conn.execute(text(f"DELETE FROM [{SWAP_TABLE}] WHERE MAJ_CAT = :mc AND SIZE_INV = :inv"),
                                 {"mc": mc, "inv": inv})
            elif rows:
                action = "UPDATE"
                for mc, inv, _ in rows:
                    conn.execute(text(f"""
                        UPDATE [{SWAP_TABLE}] SET SIZE_PLN = :p, UPLOAD_DATETIME = :at
                        WHERE MAJ_CAT = :mc AND SIZE_INV = :inv"""),
                        {"p": it["new"], "at": stamp, "mc": mc, "inv": inv})
            else:
                action = "INSERT"
                conn.execute(text(f"""
                    INSERT INTO [{SWAP_TABLE}] (MAJ_CAT, SIZE_INV, SIZE_PLN, UPLOAD_DATETIME)
                    VALUES (:mc, :inv, :p, :at)"""), {"mc": it["mc"], "inv": it["inv"], "p": it["new"], "at": stamp})
            counts[action] += 1
            m = msa.get(it["key"])
            log.append({"cid": change_id, "mc": rows[0][0].strip() if rows else it["mc"],
                        "inv": rows[0][1].strip() if rows else it["inv"], "old": now, "new": it["new"],
                        "act": action, "src": it["source"] if it["source"] in (SRC_NO_PLAN, SRC_SWAP) else src,
                        "msz": ", ".join(sorted(m["SZ"])) if m else None, "q": m["FNL_Q"] if m else None,
                        "seq": seq,
                        "rmk": remarks[:1000], "by": user_name, "byn": full_name, "at": at})
        if log:
            conn.execute(text(f"""
                INSERT INTO [{HISTORY}] (CHANGE_ID, MAJ_CAT, SIZE_INV, OLD_SIZE_PLN, NEW_SIZE_PLN, ACTION,
                                         SOURCE, MSA_SZ, MSA_FNL_Q, MSA_SEQ, REMARKS, CHANGED_BY,
                                         CHANGED_BY_NAME, CHANGED_AT)
                VALUES (:cid, :mc, :inv, :old, :new, :act, :src, :msz, :q, :seq, :rmk, :by, :byn, :at)"""), log)
    moved = sum(e["q"] or 0 for e in log if e["new"])
    logger.info(f"[swap-sz-report] {change_id} by {user_name}: {counts} ({len(items) - len(todo)} unchanged), "
                f"MSA stock {moved:,.0f} pcs moves at the next MSA run")
    return {"change_id": change_id, "saved": len(log), "unchanged": len(items) - len(todo),
            "counts": counts, "msa_fnl_q": round(moved)}
