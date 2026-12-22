"""
UPC Excess Control — what to stop, store by store, so a new store doesn't get
more stock than its MBQ.

Stock comes ONLY from the Grid Builder grids (ARS_GRID_BUILDER output tables, as
of their last build). No live stock table is read — ET_STORE_STOCK is not used,
and nothing is "brought up to date": what the grid says is what is planned on.

Excess is worked out per store × MAJ_CAT (selected segments) on the MJ grid:

    excess to stop = MAX(STK_TTL − MBQ, 0)

STK_TTL already holds every Active STK SLOC — store SLOCs, PTL, hub PRD, hub
intra, V07, pending allocation (PEND_ALC) and DO / STO (DH24/DW01_STO_QTY_Q).

What each grid SLOC column is comes from its category in Data Validation →
Store Sloc Validation (ARS_STORE_SLOC_SETTINGS.category, app.services.
sloc_category; a SLOC with none set gets one from its name). The category
list is ARS_SLOC_CATEGORY, edited there too: each category is in one of the
four stop steps below, or in none (has left the RDC).

It is stopped in the owner's process order (27 / 28-Oct-2026), the lines
coming from the article grid (MJ_VAR_ART):

  1. Pending allocation (PEND_ALC) — per store × article. ARS's Adhoc
     Close closes whole (SRC_RDC, ARTICLE_NUMBER, ST_CD) keys, so whole keys are
     picked: not yet BDC'd first, then the largest; a key is taken only if it
     fits in what is left, so a category is never cut below its MBQ. The open
     ARS_PEND_ALC lines only name the key (SRC_RDC, BDC sent, approved); grid
     pending with no open key any more can't be closed and is not counted.
  2. DO / STO (STO_DO — DH24_STO_QTY_Q / DW01_STO_QTY_Q), partial, per article.
  3. PRD at the RDC (RDC_PRD — DH24_PRD_QTY / DW01_PRD_QTY), partial — only when
     such SLOCs are in the grid. They are Inactive in ARS_STORE_SLOC_SETTINGS
     today, so no grid holds them and step 3 stays empty.
  4. PTL (DC picking, <RDC>_PTL_<Vxx>_Q), partial, per article × SLOC.
  Stock that has left the RDC can't be stopped: hub PRD, hub INT, in transit
  (0099) and store stock (0001 / 0002 / 0004, V07), other — "can't stop".

Every cut is checked against the LIMIT of each cell it touches — each cell with
its own grid's stock. The limit follows the Grid Builder (owner, 28-Oct-2026):
for a grid active for the secondary cap it is the cell's cap, MBQ × growth%, the
growth% coming from the sec-cap growth matrix (ARS_SEC_CAP_GROWTH_MATRIX, by the
cell's share of the MAJ_CAT's MBQ in that grid) when the matrix is on, else the
grid's sec_cap_pct — exactly the ceiling allocation uses. `limit="mbq"` uses the
plain cell MBQ instead. A gen art whose need in a cell is more than its headroom
is still cancelled whole when more than half of it (`cover`, 0.5) is within the
headroom; otherwise it is held whole. By default (owner, 28-Oct-2026) the checks are the
grids active for the secondary cap (ARS_GRID_BUILDER sec_cap_applicable = 1 —
MJ_FIT, MJ_RNG_SEG, MJ_M_YARN_02 today; read at run time): cell STK_TTL against
cell MBQ. On request (`checks`) also:
  • the primary attribute grids (grid_group = 'Primary' — MJ_MERGE_RNG_SEG);
  • OPTION (GEN_ART × CLR): MJ_GEN_ART grid STK_TTL against OPT_MBQ × I_ROD
    (rounds allowed; TBL = OPT_MBQ_WH + (I_ROD − 1) × OPT_MBQ) of the latest
    completed listing session.
Everything is stopped or held as a COMPLETE OPTION (owner, 28-Oct-2026 gen art-wise;
24-Nov-2026 "cancel complete option, means each var art of the option"): the unit
is one gen art × colour across EVERY stop step — its pending, DO / STO, PRD and
PTL lines, all its sizes (variant articles) and SLOCs together — never single
sizes and never one step while the option's other sizes still flow
(option_units / stop_options). Options that start at an earlier step go first
(pending, not-yet-BDC first), then the largest. A unit is taken whole only if it
fits in what is left of the excess (so the MAJ_CAT never goes below MBQ) and fits
every checked cell; if a check stops it, the whole option is held. Stock of the
option that has already left the RDC can't be stopped and stays.

Excess to stop = 1 + 2 + 3 + 4 + held back by the checks + can't stop.
  held     = what the steps would stop with no checks − what they stop with them;
  can't stop = excess no whole unit could take (stock past the RDC, or every
             unit left is bigger than the remaining excess).
Each held unit names the cell that stopped it; "held_cells" sums them per cell
with its stock, limit and headroom before / after. The tile is split over the
checks / cells in proportion to what they blocked ("held_share"), so the
by-check numbers add up to it.
Article → grid attributes (RNG_SEG, FIT, …) are looked up in vw_master_product.

Read-only: this suggests actions. Step 1 can be applied with the Adhoc Close
upload file it produces (Pending Allocation → Adhoc Close); steps 2–4 are SAP /
DC actions.
"""
from __future__ import annotations

import io
import json
from collections import defaultdict
from typing import Any, Dict, List, Optional

import pandas as pd
from sqlalchemy import bindparam, text

from app.core.ist_time import now_ist
from app.database.session import data_engine
from app.services import sec_cap_growth_matrix as gm
from app.services import sloc_category as slc
from app.services import upc_store_track_service as svc

ACTIVE_STATUSES = ("ACTIVE", "HOLD")
OPTION_HIER = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]
# the four stop steps → the plan's step lists, keyed by the built-in category of each step
STOP_LIST = {"PEND_ALC": "pend", "STO_DO": "sto", "RDC_PRD": "prd", "PTL": "ptl"}
STEP_KEY = dict(zip((1, 2, 3, 4), STOP_LIST))      # slc stop step → STOP_LIST key


def sloc_map(cols, cats: List[dict]) -> Dict[str, Dict[str, Any]]:
    """Grid stock columns → {"category", "source"} (Store Sloc Validation, else the name).
    The MJ grid's SLOC columns are read now, once (never kept: grid builds drop / add them)."""
    with data_engine.connect() as c:
        live = set(svc._sloc_cols(c))
        stock = [c_ for c_ in cols if c_ in live]
        return slc.categories_for(c, stock, cats)


def by_category(cmap: Dict[str, Dict[str, Any]], cols, cats: List[dict]) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {k["code"]: [] for k in cats}
    for c_ in cols:
        if c_ in cmap:
            out[cmap[c_]["category"]].append(c_)
    return out


def _stores(st_cd: Optional[str]) -> List[Dict[str, Any]]:
    """One tracked store, or every Active / Hold UPC store."""
    with data_engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT h.st_cd, m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub,
                   CASE WHEN h.status IN ('ACTIVE','OPENED','HOLD','CANCELLED') THEN h.status
                        WHEN h.actual_open_dt IS NOT NULL THEN 'OPENED' ELSE 'ACTIVE' END AS status,
                   h.latest_proposed_dt
            FROM {svc.HEAD} h LEFT JOIN {svc.MASTER} m ON m.ST_CD = h.st_cd""")).mappings().all()
    rows = [dict(r) for r in rows]
    if st_cd:
        want = st_cd.strip().upper()
        return [r for r in rows if r["st_cd"] == want]
    return [r for r in rows if r["status"] in ACTIVE_STATUSES]


STEP_NAME = {"pend": "1 Pending", "sto": "2 DO / STO", "prd": "3 RDC PRD", "ptl": "4 PTL"}


def stop_plan(to_stop: float, steps: List[tuple], room: Optional[Dict[Any, float]] = None,
              cover: Optional[float] = None) -> Dict[str, Any]:
    """Decide what to stop for ONE store × MAJ_CAT. Pure — no DB.

    `steps` = [(name, units)] in stop order ("pend", "sto", "prd", "ptl"). A unit
    is one gen art × colour at that step — {"key", "gen_art", "clr", "qty",
    "lines": [...], "cells": {cell: qty}} — and is stopped whole or not at all:
      • it must fit in what is left of the excess → never below the MAJ_CAT MBQ
        (a unit that doesn't fit is skipped; a smaller one may still fit);
      • it must fit the headroom of every cell it touches (`room`; a cell key's
        first element names the check) — otherwise the whole unit is held back.
        With `cover` (e.g. 0.5) a unit is still cancelled whole when MORE than
        that share of its need in the cell is within the headroom; the cell then
        ends below its limit by the rest (reported in "over").
    Pending goes not-yet-BDC first, then the largest; other steps the largest."""
    room = room if room is not None else {}
    rem = max(0.0, float(to_stop or 0))
    out: Dict[str, Any] = {"pend": [], "sto": [], "prd": [], "ptl": [], "cut_pend": 0.0, "cut_sto": 0.0,
                           "cut_prd": 0.0, "cut_ptl": 0.0, "blocked": defaultdict(float), "held": [],
                           "cover_units": 0, "cover_qty": 0.0}
    for name, units in steps:
        for u in sorted(units, key=lambda u: (bool(u.get("bdc")) if name == "pend" else False, -u["qty"], str(u.get("key")))):
            if rem <= 1e-9:
                break
            if u["qty"] > rem + 1e-9:
                continue                                     # whole gen art would cut below MBQ
            short, over = [], {}
            for ck, q in (u.get("cells") or {}).items():
                if ck in room and room[ck] < q - 1e-9:
                    if cover is not None and room[ck] > cover * q + 1e-9:
                        over[ck] = q - room[ck]                # most of it fits → still cancel it whole
                    else:
                        short.append((ck, room[ck]))
            if short:                                        # the tightest cell holds the whole unit
                ck, hr = min(short, key=lambda x: x[1] - u["cells"][x[0]])
                need = u["cells"][ck]
                out["blocked"][ck[0]] += u["qty"]
                out["held"].append({"step": STEP_NAME[name], "gen_art": u.get("gen_art"), "clr": u.get("clr"),
                                    "articles": u.get("articles"), "held": round(u["qty"], 3), "by": ck[0], "cell": ck,
                                    "need": round(need, 3), "headroom": round(max(0.0, hr), 3),
                                    "within_pct": round(100.0 * max(0.0, hr) / need, 1) if need > 0 else 0.0})
                continue
            rem -= u["qty"]; out[f"cut_{name}"] += u["qty"]
            for ck, q in (u.get("cells") or {}).items():
                if ck in room:
                    room[ck] -= q
            taken = {k: v for k, v in u.items() if k != "cells"}
            if over:
                out["cover_units"] += 1; out["cover_qty"] += u["qty"]
                taken["over"] = over                         # cell → how far it ends below its limit
            out[name].append(taken)
    out["left"] = max(0.0, rem)
    out["blocked"] = dict(out["blocked"])
    return out


STEP_ORDER = ("pend", "sto", "prd", "ptl")


def option_units(step_units: Dict[str, List[dict]]) -> List[dict]:
    """One store × MAJ_CAT's per-step units → ONE unit per option (gen art × colour) across every
    stop step: its pending, DO / STO, PRD and PTL parts together, every size (VAR_ART) in them.
    Each option: {"key", "gen_art", "clr", "qty" (all steps), "parts": {step: that step's unit},
    "cells" (summed), "bdc", "articles" (sizes in the cut), "first" (index of its first step),
    "steps" ("2 DO / STO + 4 PTL")}. Pure — no DB."""
    by: Dict[str, dict] = {}
    for name in STEP_ORDER:
        for u in step_units.get(name) or []:
            o = by.setdefault(u["key"], {"key": u["key"], "gen_art": u.get("gen_art"), "clr": u.get("clr"), "qty": 0.0,
                                         "parts": {}, "cells": defaultdict(float), "bdc": False, "arts": set()})
            o["qty"] += u["qty"]
            o["parts"][name] = u
            for ck, q in (u.get("cells") or {}).items():
                o["cells"][ck] += q
            o["bdc"] = o["bdc"] or bool(u.get("bdc"))
            o["arts"] |= {ln.get("article") for ln in u.get("lines") or []}
    out = []
    for o in by.values():
        o["cells"] = dict(o["cells"])
        o["articles"] = len(o.pop("arts") - {None})
        o["first"] = min(STEP_ORDER.index(n) for n in o["parts"])
        o["steps"] = " + ".join(STEP_NAME[n] for n in STEP_ORDER if n in o["parts"])
        out.append(o)
    return out


def stop_options(to_stop: float, options: List[dict], room: Optional[Dict[Any, float]] = None,
                 cover: Optional[float] = None) -> Dict[str, Any]:
    """Decide what to stop for ONE store × MAJ_CAT, a COMPLETE OPTION at a time (user, 2026-11-24:
    "cancel complete option, means each var art of the option"): an option (from option_units) is
    stopped in every stop step it is in — all its sizes, pending + DO / STO + PRD + PTL — or held
    whole; it is never cancelled at one step while its other sizes still go to the store.
      • it must fit in what is left of the excess → never below the MAJ_CAT MBQ;
      • it must fit the headroom of every cell it touches (`room`), else it is held whole; with
        `cover` it is still cancelled when MORE than that share of its need in the cell fits.
    Order: options that start at an earlier step first (pending, then DO / STO, PRD, PTL — pending
    not yet BDC'd before BDC'd), then the largest. Same result shape as stop_plan: each taken
    option's step parts go to out[step] with option_qty / option_steps / option_articles."""
    room = room if room is not None else {}
    rem = max(0.0, float(to_stop or 0))
    out: Dict[str, Any] = {"pend": [], "sto": [], "prd": [], "ptl": [], "cut_pend": 0.0, "cut_sto": 0.0,
                           "cut_prd": 0.0, "cut_ptl": 0.0, "blocked": defaultdict(float), "held": [],
                           "cover_units": 0, "cover_qty": 0.0}
    order = lambda o: (o["first"], bool(o.get("bdc")) if o["first"] == 0 else False, -o["qty"], str(o.get("key")))
    for o in sorted(options, key=order):
        if rem <= 1e-9:
            break
        if o["qty"] > rem + 1e-9:
            continue                                         # the whole option would cut below MBQ
        short, over = [], {}
        for ck, q in (o.get("cells") or {}).items():
            if ck in room and room[ck] < q - 1e-9:
                if cover is not None and room[ck] > cover * q + 1e-9:
                    over[ck] = q - room[ck]
                else:
                    short.append((ck, room[ck]))
        if short:                                            # the tightest cell holds the whole option
            ck, hr = min(short, key=lambda x: x[1] - o["cells"][x[0]])
            need = o["cells"][ck]
            out["blocked"][ck[0]] += o["qty"]
            out["held"].append({"step": o["steps"], "gen_art": o.get("gen_art"), "clr": o.get("clr"),
                                "articles": o["articles"], "held": round(o["qty"], 3), "by": ck[0], "cell": ck,
                                "need": round(need, 3), "headroom": round(max(0.0, hr), 3),
                                "within_pct": round(100.0 * max(0.0, hr) / need, 1) if need > 0 else 0.0})
            continue
        rem -= o["qty"]
        for ck, q in (o.get("cells") or {}).items():
            if ck in room:
                room[ck] -= q
        if over:
            out["cover_units"] += 1
            out["cover_qty"] += o["qty"]
        for name in STEP_ORDER:
            u = o["parts"].get(name)
            if not u:
                continue
            out[f"cut_{name}"] += u["qty"]
            taken = {k: v for k, v in u.items() if k != "cells"}
            taken.update(option_qty=o["qty"], option_steps=o["steps"], option_articles=o["articles"])
            if over:
                taken["over"] = over
            out[name].append(taken)
    out["left"] = max(0.0, rem)
    out["blocked"] = dict(out["blocked"])
    return out


def split_left(to_stop: float, plain_cut: float, cut: float) -> tuple:
    """What was not stopped, split in two: (held back by the checks, can't stop).
    `plain_cut` = what the same steps cut with no checks. Can't stop = excess no
    whole unit could take (stock already past the RDC, or every unit left is
    bigger than the remaining excess). cut + held + can't stop = to_stop exactly."""
    reach = max(plain_cut, cut)
    return max(0.0, reach - cut), max(0.0, to_stop - reach)


def shares(total: float, parts: Dict[Any, float]) -> Dict[Any, float]:
    """Split `total` over `parts` in proportion to their size (all 0 when parts sum to 0)."""
    t = sum(parts.values())
    return {k: (total * v / t if t > 0 else 0.0) for k, v in parts.items()}


SEC_CAP_DEFAULT = 130.0           # business rule GRD_SEC_CAP_DEFAULT: cap % when a grid has none


def growth_matrix() -> tuple:
    """(enabled, bands) of the Grid Builder sec-cap growth matrix — read only (the
    allocation's own loader also creates / seeds the tables, which a plan must not)."""
    try:
        with data_engine.connect() as c:
            if c.execute(text("SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME IN (:a, :b)"),
                         {"a": gm.BANDS_TABLE, "b": gm.CFG_TABLE}).scalar() != 2:
                return False, []
            on = c.execute(text(f"SELECT is_enabled FROM {gm.CFG_TABLE} WHERE id = 1")).scalar()
            rows = c.execute(text(f"SELECT cont_pct_lo, cont_pct_hi, growth_pct FROM {gm.BANDS_TABLE} "
                                  "ORDER BY seq, cont_pct_lo")).fetchall()
        bands = [(float(lo), None if hi is None else float(hi), max(100.0, float(g))) for lo, hi, g in rows]
        return bool(on) and bool(bands), bands
    except Exception:
        return False, []


def _norm(v: Any) -> str:
    return "" if v is None else str(v).strip()


def _art(v: Any) -> str:
    """Article number as text: the grid holds bigint, ARS_PEND_ALC nvarchar."""
    s = _norm(v)
    return s[:-2] if s.endswith(".0") else s


def grid_sources() -> Dict[str, Any]:
    """The Grid Builder grids the plan reads (ARS_GRID_BUILDER, Active only):
      checks  — grids a cut can be checked against: not pivot-only, and Primary or
                active for the secondary cap (`cap`: on by default); `attrs` =
                hierarchy below MAJ_CAT; the MJ grid (no attrs) is the base;
      article — the grid with ARTICLE_NUMBER in its hierarchy (MJ_VAR_ART): the
                lines to stop (its columns in a stop category);
      option  — WERKS × MAJ_CAT × GEN_ART_NUMBER × CLR (MJ_GEN_ART): option stock."""
    with data_engine.connect() as c:
        rows = c.execute(text("""
            SELECT grid_name, hierarchy_columns, output_table, grid_group, pivot_only, sec_cap_applicable,
                   sec_cap_pct, last_run_at, last_run_status
            FROM ARS_GRID_BUILDER
            WHERE status = 'Active'""")).mappings().all()
        mp_cols = {r[0] for r in c.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='vw_master_product'")).fetchall()}
        out: Dict[str, Any] = {"checks": [], "article": None, "option": None}
        for r in rows:
            try:
                hier = [h for h in json.loads(r["hierarchy_columns"] or "[]")]
            except ValueError:
                continue
            if hier[:2] != ["WERKS", "MAJ_CAT"]:
                continue
            cols = {x[0] for x in c.execute(text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME=:t"), {"t": r["output_table"]}).fetchall()}
            if "STK_TTL" not in cols:
                continue
            g = {"name": r["grid_name"], "table": r["output_table"], "attrs": hier[2:],
                 "group": r["grid_group"], "cap": bool(r["sec_cap_applicable"]), "cap_pct": r["sec_cap_pct"],
                 "built": r["last_run_at"], "build_status": r["last_run_status"], "cols": sorted(cols)}
            if {"ARTICLE_NUMBER", "GEN_ART_NUMBER", "CLR"} <= set(hier):
                out["article"] = g
            elif hier == OPTION_HIER:
                out["option"] = g
            elif (not r["pivot_only"] and (r["grid_group"] == "Primary" or r["sec_cap_applicable"])
                  and "MBQ" in cols and all(a in mp_cols for a in g["attrs"])):
                out["checks"].append(g)
    out["checks"].sort(key=lambda g: (len(g["attrs"]), g["name"]))        # MJ (no attrs) first
    return out


def build_plan(st_cd: Optional[str] = None, segments=svc.DEFAULT_SEG,
               checks: Optional[List[str]] = None, limit: str = "cap", cover: Optional[float] = 0.5) -> Dict[str, Any]:
    """`checks` = names of the grids (and "OPTION") that may hold a cut back;
    None = every grid active for the secondary cap (owner's default).
    `limit` = "cap" (cell cap from the Grid Builder: MBQ × matrix / grid cap %)
    or "mbq" (plain cell MBQ). `cover` = share of a gen art that must be within
    a cell's headroom to cancel it whole anyway (None / 0 = never)."""
    limit = "mbq" if str(limit).lower() == "mbq" else "cap"
    cover = cover if cover and 0 < cover < 1 else None
    segs = svc._clean_segments(segments)
    stores = _stores(st_cd)
    st_rdc = {s["st_cd"]: str(s.get("rdc") or "").strip().upper() for s in stores}
    codes = [s["st_cd"] for s in stores]
    src = grid_sources()
    art_g, opt_g = src["article"], src["option"]
    base = next((g for g in src["checks"] if not g["attrs"]), None)       # the MAJ_CAT grid
    avail = [g for g in src["checks"] if g["attrs"]]
    on = ({g["name"].upper() for g in avail if g["cap"]} if checks is None
          else {c_.strip().upper() for c_ in checks if c_ and c_.strip()})
    others = [g for g in avail if g["name"].upper() in on]
    check_options = "OPTION" in on and opt_g is not None
    grids = ([base] if base else []) + others
    attrs_all = sorted({a for g in others for a in g["attrs"]})
    # SLOC categories as set in Store Sloc Validation now (ARS_SLOC_CATEGORY); every category in a
    # stop step adds its SLOCs to that step
    with data_engine.connect() as c:
        cats = slc.load(c)
    cat_keys = tuple(k["code"].lower() for k in cats)       # per-category stock on the store / MAJ_CAT rows
    cmap = sloc_map(sorted(set(base["cols"] if base else []) | set(art_g["cols"] if art_g else [])), cats)
    base_cat = by_category(cmap, base["cols"] if base else [], cats)
    art_cat = by_category(cmap, art_g["cols"], cats) if art_g else {k["code"]: [] for k in cats}
    step_cols: Dict[str, List[str]] = {code: [] for code in STOP_LIST}
    for k in cats:
        if k["step"]:
            step_cols[STEP_KEY[k["step"]]] += art_cat[k["code"]]
    out: Dict[str, Any] = {"scope": st_cd.strip().upper() if st_cd else "ALL", "segments": list(segs),
                           "generated_at": now_ist().isoformat(timespec="seconds"),
                           "limit_basis": limit, "cover": cover,
                           "checks": [{"name": g["name"], "group": g["group"], "cap_pct": g["cap_pct"] if g["cap"] else None}
                                      for g in others] + ([{"name": "OPTION", "group": "Listing (latest session) OPT_MBQ × I_ROD",
                                                            "cap_pct": None}] if check_options else []),
                           # every check that can be switched on, and whether it is on in this plan
                           "checks_available": [{"name": g["name"], "group": g["group"], "cap": g["cap"],
                                                 "cap_pct": g["cap_pct"] if g["cap"] else None, "on": g in others}
                                                for g in avail] + ([{"name": "OPTION", "group": "Listing OPT_MBQ × I_ROD",
                                                                     "cap": False, "cap_pct": None, "on": check_options}]
                                                                   if opt_g else []),
                           # every grid read, with its last build — the plan is as of these builds
                           "grids": [{"name": g["name"], "table": g["table"], "status": g["build_status"],
                                      "built": g["built"].isoformat(timespec="minutes") if g["built"] else None}
                                     for g in grids + [x for x in (art_g, opt_g if check_options else None) if x]],
                           "line_grid": art_g["name"] if art_g else None,
                           "prd_slocs": step_cols["RDC_PRD"],
                           # SLOC categories in use (Store Sloc Validation) — stop steps, then left the RDC
                           "categories": [{"code": k["code"], "key": k["code"].lower(), "label": k["label"],
                                           "step": k["step"],
                                           "slocs": [{"sloc": x, "source": cmap[x]["source"]} for x in base_cat[k["code"]]],
                                           "line_slocs": art_cat[k["code"]] if k["step"] else []}
                                          for k in cats],
                           "stores": [], "mj": [], "pend": [], "sto": [], "prd": [], "ptl": [], "held": [],
                           "held_cells": [], "totals": {}}
    if not codes or not base:
        return out

    P = {"segs": list(segs), "codes": codes}
    exp = lambda *names: [bindparam(n, expanding=True) for n in names]
    seg_mj = f"JOIN (SELECT DISTINCT MAJ_CAT FROM {svc.MPROD} WHERE SEG IN :segs) sc ON sc.MAJ_CAT = g.MAJ_CAT"
    sum_of = lambda cols_: " + ".join(f"SUM(ISNULL(g.[{x}],0))" for x in cols_) or "0"
    with data_engine.connect() as c:
        # 1) each checked grid's cells, from that grid
        cells: Dict[str, Dict[tuple, dict]] = {}
        for g in grids:
            ac = "".join(f", g.[{a}]" for a in g["attrs"])
            # the MJ grid also splits its stock by SLOC category
            cat_sql = "".join(f", {sum_of(cols_)} AS [c_{code.lower()}]"
                              for code, cols_ in base_cat.items()) if not g["attrs"] else ""
            rows = c.execute(text(f"""
                SELECT g.WERKS AS st, g.MAJ_CAT AS mj{ac},
                       SUM(ISNULL(g.MBQ,0)) AS mbq, SUM(ISNULL(g.STK_TTL,0)) AS stk{cat_sql}
                FROM {g["table"]} g {seg_mj}
                WHERE g.WERKS IN :codes
                GROUP BY g.WERKS, g.MAJ_CAT{ac}""").bindparams(*exp("segs", "codes")), P).mappings().all()
            cells[g["name"]] = {(r["st"], r["mj"], *[_norm(r[a]) for a in g["attrs"]]):
                                {"mbq": float(r["mbq"] or 0), "stk": max(0.0, float(r["stk"] or 0)),
                                 **{k[2:]: float(r[k] or 0) for k in r.keys() if k.startswith("c_")}} for r in rows}
        # 2) the article lines that can be stopped, from the article grid
        lines = []
        q_cols = [x for code in STOP_LIST for x in step_cols[code]]
        if q_cols:
            mp_cols = "".join(f", MAX(M.[{a}]) AS [{a}]" for a in attrs_all)
            x_cols = "".join(f", mp.[{a}]" for a in attrs_all)
            lines = c.execute(text(f"""
                WITH x AS (
                    SELECT g.WERKS AS st, g.MAJ_CAT AS mj, g.ARTICLE_NUMBER AS article,
                           MAX(g.GEN_ART_NUMBER) AS gen_art, MAX(g.CLR) AS clr
                           {"".join(f", SUM(ISNULL(g.[{x}],0)) AS [{x}]" for x in q_cols)}
                    FROM {art_g["table"]} g {seg_mj}
                    WHERE g.WERKS IN :codes
                    GROUP BY g.WERKS, g.MAJ_CAT, g.ARTICLE_NUMBER
                    HAVING {" OR ".join(f"SUM(ISNULL(g.[{x}],0)) > 0" for x in q_cols)}),
                mp AS (
                    SELECT M.ARTICLE_NUMBER{mp_cols} FROM dbo.vw_master_product M WITH (NOLOCK)
                    WHERE M.ARTICLE_NUMBER IN (SELECT article FROM x)
                    GROUP BY M.ARTICLE_NUMBER)
                SELECT x.*{x_cols} FROM x LEFT JOIN mp ON mp.ARTICLE_NUMBER = x.article""").bindparams(
                    *exp("segs", "codes")), P).mappings().all()
        # 3) which pending keys are open to close (key only — the quantity is the grid's),
        #    per session: the Adhoc Close file names the session of every row (2026-11-26)
        open_keys: Dict[tuple, List[dict]] = defaultdict(list)
        if step_cols["PEND_ALC"]:
            for r in c.execute(text("""
                SELECT P.ST_CD AS st_cd, P.ARTICLE_NUMBER AS article, ISNULL(NULLIF(P.SRC_RDC,''), P.RDC) AS src_rdc,
                       P.SESSION_ID AS session_id,
                       COUNT(*) AS lines, SUM(CASE WHEN ISNULL(P.BDC_QTY,0) > 0 THEN 1 ELSE 0 END) AS bdc_lines,
                       MIN(P.APPROVED_AT) AS first_approved, MAX(P.APPROVED_AT) AS last_approved
                FROM ARS_PEND_ALC P WITH (NOLOCK)
                WHERE P.IS_CLOSED = 0 AND P.PEND_QTY > 0 AND P.ST_CD IN :codes
                GROUP BY P.ST_CD, P.ARTICLE_NUMBER, ISNULL(NULLIF(P.SRC_RDC,''), P.RDC), P.SESSION_ID""").bindparams(
                    *exp("codes")), P).mappings().all():
                open_keys[(r["st_cd"], _art(r["article"]))].append(dict(r))
        # 4) option cells: stock from the option grid, limit from the latest listing session
        opts: Dict[tuple, dict] = {}
        if check_options:
            # latest COMPLETED listing session; ARS_LISTING is rebuilt during a run, so it
            # is used only while nothing newer has started — otherwise that session's history
            sess = c.execute(text("SELECT TOP 1 SESSION_ID, STATUS FROM ARS_LISTING_SESSIONS ORDER BY STARTED_AT DESC")).first()
            ok = c.execute(text("SELECT TOP 1 SESSION_ID FROM ARS_LISTING_SESSIONS WHERE STATUS='SUCCESS' "
                                "ORDER BY STARTED_AT DESC")).scalar()
            live_ok = bool(sess) and sess[1] == "SUCCESS" and sess[0] == ok
            lsrc = "ARS_LISTING L WITH (NOLOCK)" if live_ok else "ARS_LISTING_WORKING_HISTORY L WITH (NOLOCK)"
            sess_filter = "" if live_ok else "L.SESSION_ID = :sid AND "
            out["listing_session"] = {"session_id": ok, "source": "ARS_LISTING" if live_ok else "ARS_LISTING_WORKING_HISTORY",
                                      "latest_status": sess[1] if sess else None}
            limits = {(r["st"], r["mj"], _norm(r["gen_art"]), _norm(r["clr"])): float(r["lim"] or 0)
                      for r in ([] if not ok else c.execute(text(f"""
                SELECT L.WERKS AS st, L.MAJ_CAT AS mj, L.GEN_ART_NUMBER AS gen_art, L.CLR AS clr,
                       -- option stock the listing allows = OPT_MBQ × I_ROD rounds (listing's own demand
                       -- formula: TBL counts its hold buffer once; I_ROD 0/NULL = 1 round)
                       SUM(CASE WHEN L.OPT_TYPE = 'TBL'
                                THEN ISNULL(L.OPT_MBQ_WH, ISNULL(L.OPT_MBQ,0)) + (ISNULL(NULLIF(L.I_ROD,0),1) - 1) * ISNULL(L.OPT_MBQ,0)
                                ELSE ISNULL(NULLIF(L.I_ROD,0),1) * ISNULL(L.OPT_MBQ,0) END) AS lim
                FROM {lsrc}
                JOIN (SELECT DISTINCT MAJ_CAT FROM {svc.MPROD} WHERE SEG IN :segs) sc ON sc.MAJ_CAT = L.MAJ_CAT
                WHERE {sess_filter}L.WERKS IN :codes
                GROUP BY L.WERKS, L.MAJ_CAT, L.GEN_ART_NUMBER, L.CLR""").bindparams(*exp("segs", "codes")),
                {**P, **({} if live_ok else {"sid": ok})}).mappings().all())}
            ostk = {(r["st"], r["mj"], _norm(r["gen_art"]), _norm(r["clr"])): max(0.0, float(r["stk"] or 0))
                    for r in c.execute(text(f"""
                SELECT g.WERKS AS st, g.MAJ_CAT AS mj, g.GEN_ART_NUMBER AS gen_art, g.CLR AS clr,
                       SUM(ISNULL(g.STK_TTL,0)) AS stk
                FROM {opt_g["table"]} g {seg_mj}
                WHERE g.WERKS IN :codes
                GROUP BY g.WERKS, g.MAJ_CAT, g.GEN_ART_NUMBER, g.CLR""").bindparams(*exp("segs", "codes")), P).mappings().all()}
            opts = {k: {"mbq": lim, "stk": ostk.get(k, 0.0)} for k, lim in limits.items()}

    def cell_keys(st, mj, r):
        ks = [(g["name"], (st, mj, *[_norm(r.get(a)) for a in g["attrs"]])) for g in others]
        if check_options:
            ks.append(("OPTION", (st, mj, _norm(r.get("gen_art")), _norm(r.get("clr")))))
        return ks

    # the units to choose from: per store × MAJ_CAT × step, one per gen art × colour
    # (all its sizes / SLOCs together); the article lines inside are what gets actioned
    units: Dict[str, Dict[tuple, Dict[tuple, dict]]] = {name: defaultdict(dict) for name in STOP_LIST.values()}
    pend_not_open: Dict[tuple, float] = defaultdict(float)

    def unit(name, st, mj, r):
        k = (_norm(r["gen_art"]), _norm(r["clr"]))
        return units[name][(st, mj)].setdefault(k, {"key": f"{k[0]}|{k[1]}", "gen_art": k[0], "clr": r["clr"],
                                                    "qty": 0.0, "articles": set(), "lines": [], "cells": defaultdict(float)})

    def add(u, art, q, line, ks):
        u["qty"] += q; u["articles"].add(art); u["lines"].append({"article": art, "qty": q, **line})
        for ck in ks:
            u["cells"][ck] += q

    for r in lines:
        st, mj, art = r["st"], r["mj"], _art(r["article"])
        if not mj:
            continue
        ks = cell_keys(st, mj, r)
        q = sum(float(r.get(x) or 0) for x in step_cols["PEND_ALC"])
        if q > 0:
            ok_ = open_keys.get((st, art), [])
            if ok_:
                last = max((o["last_approved"] for o in ok_ if o["last_approved"]), default=None)
                u = unit("pend", st, mj, r)
                bdc = any(int(o["bdc_lines"] or 0) > 0 for o in ok_)
                u["bdc"] = u.get("bdc", False) or bdc
                add(u, art, q, {"src_rdc": ", ".join(sorted({_norm(o["src_rdc"]) for o in ok_})),
                                "sessions": session_text(ok_),
                                "pend_lines": sum(int(o["lines"] or 0) for o in ok_), "bdc": bdc,
                                "last_approved": last.isoformat(timespec="minutes") if last else None}, ks)
            else:
                pend_not_open[(st, mj)] += q                     # no open key → nothing to Adhoc Close
        for code in ("STO_DO", "RDC_PRD", "PTL"):
            for col in step_cols[code]:
                q = float(r.get(col) or 0)
                if q > 0:
                    # the SLOC's warehouse; a SLOC that names none (STO_PENDING, ST_STK_V07_QTY) → the store's RDC
                    add(unit(STOP_LIST[code], st, mj, r), art, q, {"rdc": slc.rdc_of(col) or st_rdc.get(st, ""), "sloc": col}, ks)
    for by_mj in units.values():
        for d in by_mj.values():
            for u in d.values():
                u["articles"] = len(u["articles"]); u["cells"] = dict(u["cells"])

    # each cell's limit as the Grid Builder sets it, and its headroom = grid stock − limit.
    # Cap grids: cap = MBQ × growth% — growth% from the sec-cap growth matrix by the cell's
    # share of the MAJ_CAT's MBQ in that grid (as allocation does), else the grid's cap %.
    mx_on, mx_bands = growth_matrix()
    out["matrix"] = {"enabled": mx_on, "bands": [{"lo": lo, "hi": hi, "growth": g_} for lo, hi, g_ in mx_bands]}
    room: Dict[tuple, float] = {}
    cell_info: Dict[tuple, dict] = {}
    for g in others:
        tot: Dict[tuple, float] = defaultdict(float)
        for key, v in cells[g["name"]].items():
            tot[key[:2]] += v["mbq"]
        flat = float(g["cap_pct"] or SEC_CAP_DEFAULT) if g["cap"] else 100.0
        for key, v in cells[g["name"]].items():
            cont = v["mbq"] / tot[key[:2]] * 100.0 if tot[key[:2]] > 0 else 0.0
            growth = gm.resolve_growth(cont, mx_bands, flat)[0] if (g["cap"] and mx_on) else flat
            cap_q = v["mbq"] * growth / 100.0
            lim = cap_q if limit == "cap" else v["mbq"]
            room[(g["name"], key)] = max(0.0, v["stk"] - lim)
            cell_info[(g["name"], key)] = {"stock": v["stk"], "limit": lim, "mbq": v["mbq"], "cont": cont,
                                           "growth": growth, "cap": cap_q,
                                           "label": " · ".join(f"{a}={key[2 + i] or '(blank)'}" for i, a in enumerate(g["attrs"]))}
    for key, v in opts.items():
        room[("OPTION", key)] = max(0.0, v["stk"] - v["mbq"])
        cell_info[("OPTION", key)] = {"stock": v["stk"], "limit": v["mbq"], "mbq": v["mbq"], "cont": None, "growth": 100.0,
                                      "cap": v["mbq"], "label": f"option {key[2]} / {key[3] or '(blank)'}"}
    info = lambda ck: cell_info.get(ck) or {"stock": None, "limit": None, "mbq": None, "cont": None, "growth": None,
                                            "cap": None, "label": str(ck)}
    r3 = lambda x: round(x, 3) if x is not None else None
    start_room = dict(room)
    cell_agg: Dict[tuple, Dict[str, Any]] = {}          # cell → what it held back (summed over its lines)

    agg = {s["st_cd"]: defaultdict(float) for s in stores}
    blocked_tot: Dict[str, float] = defaultdict(float)
    reason = f"UPC excess control {now_ist().date().isoformat()}"
    for key in sorted(cells[base["name"]], key=lambda k: (k[0], _norm(k[1]))):
        st, mj = key
        if st not in agg or not mj:
            continue
        v = cells[base["name"]][key]
        mbq, stk = v["mbq"], v["stk"]
        to_stop = max(stk - mbq, 0.0)
        a = agg[st]
        bk = {k_: v.get(k_, 0.0) for k_ in cat_keys}
        for k_, val in (("mbq", mbq), ("stk", stk), ("to_stop", to_stop), *bk.items()):
            a[k_] += val
        if to_stop <= 0:
            continue
        # a complete option at a time: every size in every stop step together (user, 2026-11-24)
        options = option_units({name: list(units[name].get(key, {}).values()) for name in STEP_ORDER})
        plain = stop_options(to_stop, [dict(o, cells={}) for o in options])
        r = stop_options(to_stop, options, room, cover)
        cut_of = lambda x: x["cut_pend"] + x["cut_sto"] + x["cut_prd"] + x["cut_ptl"]
        held, beyond = split_left(to_stop, cut_of(plain), cut_of(r))
        # the held quantity split over the cells that blocked units, in proportion to what each blocked
        gross: Dict[tuple, float] = defaultdict(float)
        for h in r["held"]:
            gross[h["cell"]] += h["held"]
        share = shares(held, gross)
        by_check: Dict[str, float] = defaultdict(float)
        for ck, v_ in share.items():
            by_check[ck[0]] += v_
        for g_, q_ in by_check.items():
            blocked_tot[g_] += q_
        # the actions — one row per article line of every unit taken, with its gen art × colour
        for name, dest in (("pend", "pend"), ("sto", "sto"), ("prd", "prd"), ("ptl", "ptl")):
            for u in r[name]:
                for ln in u["lines"]:
                    # option_qty / articles / option_steps = the COMPLETE option (every step); step_qty = this step's part
                    row = {"st_cd": st, "maj_cat": mj, "gen_art": u["gen_art"], "clr": u["clr"],
                           "option_qty": u.get("option_qty", u["qty"]), "articles": u.get("option_articles", u["articles"]),
                           "option_steps": u.get("option_steps", STEP_NAME[name]), "step_qty": u["qty"], **ln,
                           # cancelled whole under the >50 % rule: which cell ends below its limit, by how much
                           "rule": "; ".join(f"{info(ck)['label']} −{round(q_)} below limit" for ck, q_ in (u.get("over") or {}).items())}
                    if name == "pend":
                        row.update({"reason": reason})
                    else:
                        row.update({"on_order": ln["qty"], "cancel_qty": ln["qty"]})
                    out[dest].append(row)
        for h in r["held"]:
            ca = cell_agg.setdefault(h["cell"], {"held": 0.0, "share": 0.0, "units": 0, "steps": set()})
            ca["held"] += h["held"]; ca["units"] += 1; ca["steps"].add(h["step"])
            ci = info(h["cell"])
            out["held"].append({"st_cd": st, "maj_cat": mj, **{k: v for k, v in h.items() if k != "cell"},
                                "cell": ci["label"], "cell_stock": r3(ci["stock"]), "cell_limit": r3(ci["limit"]),
                                "cell_mbq": r3(ci["mbq"]), "growth_pct": r3(ci["growth"])})
        for ck, v_ in share.items():
            cell_agg[ck]["share"] += v_
        a["cut_pend"] += r["cut_pend"]; a["cut_sto"] += r["cut_sto"]; a["cut_prd"] += r["cut_prd"]
        a["cut_ptl"] += r["cut_ptl"]; a["left"] += r["left"]; a["held"] += held; a["beyond"] += beyond
        a["final"] += cut_of(r); a["cover_qty"] += r["cover_qty"]; a["cover_units"] += r["cover_units"]
        a["mj_excess"] += 1
        a["pend_not_open"] += pend_not_open.get(key, 0.0)
        out["mj"].append({"st_cd": st, "maj_cat": mj, "mbq": mbq, "stk": stk, **bk, "to_stop": to_stop,
                          "cut_pend": r["cut_pend"], "cut_sto": r["cut_sto"], "cut_prd": r["cut_prd"],
                          "cut_ptl": r["cut_ptl"], "final": cut_of(r), "cover_qty": r["cover_qty"],
                          "held": held, "beyond": beyond, "left": r["left"],
                          "pend_not_open": pend_not_open.get(key, 0.0),
                          "held_by": ", ".join(f"{k} {round(q)}" for k, q in sorted(by_check.items(), key=lambda x: -x[1]))})

    # every cell that held something back: its stock, limit and headroom before / after the plan
    for ck, ca in cell_agg.items():
        ci = info(ck)
        out["held_cells"].append({"check": ck[0], "st_cd": ck[1][0], "maj_cat": ck[1][1], "cell": ci["label"],
                                  "cell_stock": r3(ci["stock"]), "cell_limit": r3(ci["limit"]), "cell_mbq": r3(ci["mbq"]),
                                  "cont_pct": round(ci["cont"], 1) if ci["cont"] is not None else None,
                                  "growth_pct": r3(ci["growth"]), "cell_cap": r3(ci["cap"]),
                                  # what the cell can give = stock over its limit; what the plan takes through it
                                  "can_reduce": round(max(0.0, (ci["stock"] or 0) - (ci["limit"] or 0)), 3),
                                  "headroom_start": round(start_room.get(ck, 0.0), 3),
                                  "used": round(start_room.get(ck, 0.0) - room.get(ck, 0.0), 3),
                                  "headroom_left": round(room.get(ck, 0.0), 3),
                                  "held_share": round(ca["share"], 3), "blocked": round(ca["held"], 3),
                                  "units": ca["units"], "steps": ", ".join(sorted(ca["steps"]))})
    out["held_cells"].sort(key=lambda r: (-r["held_share"], -r["blocked"]))

    nums = ("mbq", "stk", "to_stop", "cut_pend", "cut_sto", "cut_prd", "cut_ptl", "final", "cover_qty", "cover_units",
            "held", "beyond", "left", "pend_not_open", *cat_keys)
    for s in stores:
        a = agg[s["st_cd"]]
        out["stores"].append({"st_cd": s["st_cd"], "site_name": s["site_name"], "rdc": s["rdc"], "hub": s["hub"],
                              "status": s["status"],
                              "opening_dt": s["latest_proposed_dt"].isoformat() if s["latest_proposed_dt"] else None,
                              **{k: round(a[k], 3) for k in nums}, "mj_excess": int(a["mj_excess"])})
    out["stores"].sort(key=lambda r: -r["to_stop"])
    out["mj"].sort(key=lambda r: (-r["to_stop"]))
    t = {k: round(sum(r[k] for r in out["stores"]), 3) for k in nums}
    t.update({"stores": len(out["stores"]), "stores_with_excess": sum(1 for r in out["stores"] if r["to_stop"] > 0),
              "pend_keys": len(out["pend"]), "pend_bdc_keys": sum(1 for p in out["pend"] if p["bdc"]),
              "sto_lines": len(out["sto"]), "prd_lines": len(out["prd"]), "ptl_lines": len(out["ptl"]),
              **{f"{k}_units": len({(x["st_cd"], x["maj_cat"], x["gen_art"], x["clr"]) for x in out[k]})
                 for k in ("pend", "sto", "prd", "ptl")},
              "held_units": len(out["held"]), "held_cells": len(out["held_cells"]),
              # the Held tile split by check (adds up to "held"); "blocked_gross" = units the check stopped
              "blocked_by": {k: round(v) for k, v in sorted(blocked_tot.items(), key=lambda x: -x[1])},
              "blocked_gross": {k: round(sum(h["held"] for h in out["held"] if h["by"] == k))
                                for k in sorted({h["by"] for h in out["held"]})}})
    out["totals"] = t
    return with_store_names(out)


def with_store_names(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Every line list of the plan gets the store's name right after ST_CD (screen and Excel
    tables read it there); the names come from the plan's own store rows."""
    names = {s["st_cd"]: s.get("site_name") for s in plan.get("stores") or []}
    for k in ("mj", "pend", "sto", "prd", "ptl", "held", "held_cells"):
        rows = plan.get(k)
        if not rows:
            continue
        out = []
        for x in rows:
            if "site_name" in x or "st_cd" not in x:
                out.append(x)
                continue
            y = {}
            for key, v in x.items():
                y[key] = v
                if key == "st_cd":
                    y["site_name"] = names.get(v)
            out.append(y)
        plan[k] = out
    return plan


# ── Files ──────────────────────────────────────────────────────────────────────
# The Pending Allocation → Adhoc Close upload, column for column as its own template
# (AdhocClosePage downloadTemplate; /pend-alc/close-rows-file). SESSION_ID is required
# there since 2026-11-26, so step 1 writes one row per session that has the key pending;
# QTY blank = all of that session's pending — the whole key, so the whole option goes.
ADHOC_COLS = ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]


def session_text(keys: List[dict]) -> str:
    """'DH24:20261124_132116_952, DW01:…' — a pending line's (source RDC, session)
    pairs, oldest session first; what adhoc_rows writes one row each for."""
    seen, out = set(), []
    for o in sorted(keys, key=lambda o: (o.get("first_approved") is None, o.get("first_approved") or 0,
                                         str(o.get("session_id")))):
        k = (_norm(o.get("src_rdc")), str(o.get("session_id") or "").strip())
        if k[0] and k[1] and k not in seen:
            seen.add(k)
            out.append(f"{k[0]}:{k[1]}")
    return ", ".join(out)


def _rdc_sessions(p: Dict[str, Any]) -> List[tuple]:
    """(source RDC, session) pairs of a pending line; a line without `sessions` (a plan
    built before 2026-11-26) gives its RDCs with no session — refused by the upload."""
    pairs = [tuple(x.strip().split(":", 1)) for x in str(p.get("sessions") or "").split(",") if ":" in x]
    if pairs:
        return [(r.strip(), s.strip()) for r, s in pairs]
    return [(x.strip(), "") for x in str(p.get("src_rdc") or "").split(",") if x.strip()]


def adhoc_rows(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Step 1 as Adhoc Close rows: one per (source RDC, store, article, session) of every
    option taken — every size of the option, every session that has it pending, ST_CD always
    filled (the upload never touches other stores)."""
    rows, seen = [], set()
    for p in sorted(plan.get("pend") or [], key=lambda p: (p["st_cd"], str(p.get("maj_cat")), str(p.get("gen_art")),
                                                            str(p.get("clr")), str(p.get("article")))):
        for rdc, sid in _rdc_sessions(p):
            k = (rdc, p["st_cd"], str(p["article"]), sid)
            if k in seen:
                continue
            seen.add(k)
            # plain ASCII: it lands in ARS_PEND_ALC.REMARKS and BDC files
            reason = f"{p.get('reason') or 'UPC excess control'} - whole option {p.get('gen_art')}/{p.get('clr')} - {p.get('maj_cat')}"
            rows.append({"SRC_RDC": rdc, "ST_CD": p["st_cd"], "ARTICLE_NUMBER": str(p["article"]),
                         "SESSION_ID": sid, "QTY": "", "REASON": reason[:400]})
    return rows


def adhoc_close_file(plan: Dict[str, Any]) -> bytes:
    """Step 1 in the exact Pending Allocation → Adhoc Close upload format (ADHOC_COLS, first sheet)."""
    df = pd.DataFrame(adhoc_rows(plan), columns=ADHOC_COLS)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="AdhocClose")
        ws = w.sheets["AdhocClose"]
        for col, width in zip("ABCDEF", (9, 8, 18, 20, 7, 60)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = "A2"
    return buf.getvalue()


# ── Action files: one per step, and the held-back options ─────────────────────
STEP_FILE = {
    "sto": ("DO-STO to cancel", "DO / STO", "on_order"),
    "prd": ("PRD to cancel", "PRD at RDC", "on_order"),
    "ptl": ("PTL to cancel", "PTL (DC picking)", "on_order"),
}


def _held_why(h: Dict[str, Any]) -> str:
    """Why an option was held, in plain words."""
    hr, need = float(h.get("headroom") or 0), float(h.get("need") or 0)
    if hr <= 0:
        return (f"{h.get('cell')} is already at or below its limit ({round(h.get('cell_limit') or 0)}): "
                f"nothing can come out of it")
    return (f"{h.get('cell')}: only {round(hr)} can come out before its limit ({round(h.get('cell_limit') or 0)}), "
            f"this option needs {round(need)} — so the whole option is kept")


def _cell_why(c: Dict[str, Any]) -> str:
    if (c.get("headroom_start") or 0) > 0:
        return (f"stock {round(c.get('cell_stock') or 0)} vs limit {round(c.get('cell_limit') or 0)}: "
                f"{round(c['headroom_start'])} could come out, all used by other cuts")
    return f"stock {round(c.get('cell_stock') or 0)} already at / below limit {round(c.get('cell_limit') or 0)}: nothing can come out"


def _book(sheets: Dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, df in sheets.items():
            df.to_excel(w, index=False, sheet_name=name[:31])
            ws = w.sheets[name[:31]]
            for col in ws.columns:
                width = max((len(str(c.value)) for c in col[:300] if c.value is not None), default=8)
                ws.column_dimensions[col[0].column_letter].width = min(max(8, width + 2), 60)
            ws.freeze_panes = "A2"
    return buf.getvalue()


def step_file(plan: Dict[str, Any], step: str) -> bytes:
    """A ready list for one action (user, 2026-11-24):
      • sto / prd / ptl — the article lines to cancel at that step, every size of each option taken,
        by RDC → SLOC → store → option; plus the options (one row each, with the steps they are in)
        and a summary by RDC × store;
      • held — the options the checks held back, with the check, the cell and why in plain words;
        plus the cells at their limit and the totals by check."""
    stamp = plan.get("generated_at")
    if step in STEP_FILE:
        title, label, qty_key = STEP_FILE[step]
        lines = sorted(plan.get(step) or [], key=lambda x: (str(x.get("rdc")), str(x.get("sloc")), x["st_cd"],
                                                             str(x.get("maj_cat")), str(x.get("gen_art")),
                                                             str(x.get("clr")), str(x.get("article"))))
        cols = [("rdc", "RDC"), ("sloc", "SLOC"), ("st_cd", "ST_CD"), ("site_name", "STORE NAME"), ("maj_cat", "MAJ_CAT"),
                ("gen_art", "GEN_ART"), ("clr", "CLR"), ("article", "ARTICLE_NUMBER"), ("cancel_qty", "CANCEL QTY"),
                (qty_key, f"ON {label.upper()}"), ("step_qty", "OPTION QTY AT THIS STEP"),
                ("option_qty", "COMPLETE OPTION QTY (ALL STEPS)"), ("option_steps", "OPTION CANCELLED IN"),
                ("articles", "SIZES"), ("rule", ">50% RULE")]
        df = pd.DataFrame([{h: x.get(k) for k, h in cols} for x in lines], columns=[h for _, h in cols])
        opt: Dict[tuple, Dict[str, Any]] = {}
        for x in lines:
            k = (x["st_cd"], x.get("maj_cat"), x.get("gen_art"), x.get("clr"))
            o = opt.setdefault(k, {"ST_CD": x["st_cd"], "STORE NAME": x.get("site_name"), "MAJ_CAT": x.get("maj_cat"),
                                   "GEN_ART": x.get("gen_art"), "CLR": x.get("clr"), "RDC": set(), "ARTICLES": set(),
                                   "CANCEL QTY": 0.0, "COMPLETE OPTION QTY (ALL STEPS)": x.get("option_qty"),
                                   "OPTION CANCELLED IN": x.get("option_steps")})
            o["RDC"].add(str(x.get("rdc"))); o["ARTICLES"].add(str(x.get("article"))); o["CANCEL QTY"] += x.get("cancel_qty") or 0
        orows = [{**o, "RDC": ", ".join(sorted(o["RDC"])), "ARTICLES": len(o["ARTICLES"])} for o in opt.values()]
        summ: Dict[tuple, Dict[str, Any]] = {}
        for x in lines:
            s = summ.setdefault((x.get("rdc"), x["st_cd"]), {"RDC": x.get("rdc"), "ST_CD": x["st_cd"],
                                                            "STORE NAME": x.get("site_name"), "OPTIONS": set(),
                                                            "ARTICLE LINES": 0, "CANCEL QTY": 0.0})
            s["OPTIONS"].add((x.get("gen_art"), x.get("clr"))); s["ARTICLE LINES"] += 1; s["CANCEL QTY"] += x.get("cancel_qty") or 0
        srows = [{**s, "OPTIONS": len(s["OPTIONS"])} for s in summ.values()]
        note = pd.DataFrame({"What": ["Scope", "Generated (IST)", "Step", "Rule", "Columns"], "How": [
            plan.get("scope"), stamp, f"{STEP_NAME[step]} — {label}",
            "Each option (gen art × colour) is cancelled complete: every size, in every stop step it is in "
            "(see OPTION CANCELLED IN) — never part of an option.",
            "CANCEL QTY = this article at this SLOC; COMPLETE OPTION QTY = the option over all its steps; "
            "RDC = the SLOC's warehouse, or the store's RDC (store master) when the SLOC names none (e.g. STO_PENDING)."]})
        return _book({title: df, "Options": pd.DataFrame(orows), "By RDC x store": pd.DataFrame(srows), "About": note})
    if step == "held":
        held = sorted(plan.get("held") or [], key=lambda h: (h["st_cd"], str(h.get("maj_cat")), -float(h.get("held") or 0)))
        hcols = [("st_cd", "ST_CD"), ("site_name", "STORE NAME"), ("maj_cat", "MAJ_CAT"), ("gen_art", "GEN_ART"),
                 ("clr", "CLR"), ("step", "OPTION IN STEPS"), ("articles", "SIZES"), ("held", "HELD QTY (WHOLE OPTION)"),
                 ("by", "HELD BY CHECK"), ("cell", "CELL"), ("cell_stock", "CELL STOCK"), ("cell_limit", "CELL LIMIT"),
                 ("headroom", "CAN COME OUT OF THE CELL"), ("need", "OPTION NEEDS FROM THE CELL"), ("within_pct", "WITHIN LIMIT %")]
        hdf = pd.DataFrame([{**{h: x.get(k) for k, h in hcols}, "WHY": _held_why(x)} for x in held],
                           columns=[h for _, h in hcols] + ["WHY"])
        ccols = [("check", "CHECK"), ("st_cd", "ST_CD"), ("site_name", "STORE NAME"), ("maj_cat", "MAJ_CAT"), ("cell", "CELL"),
                 ("cell_stock", "CELL STOCK"), ("cell_mbq", "CELL MBQ"), ("growth_pct", "GROWTH %"), ("cell_limit", "CELL LIMIT"),
                 ("can_reduce", "CAN REDUCE (OVER LIMIT)"), ("used", "USED BY THE PLAN"), ("held_share", "HELD (SHARE)"),
                 ("blocked", "BLOCKED (GROSS)"), ("units", "OPTIONS BLOCKED")]
        cells = plan.get("held_cells") or []
        cdf = pd.DataFrame([{**{h: x.get(k) for k, h in ccols}, "WHY": _cell_why(x)} for x in cells],
                           columns=[h for _, h in ccols] + ["WHY"])
        by: Dict[str, Dict[str, Any]] = {}
        for x in cells:
            b = by.setdefault(x["check"], {"CHECK": x["check"], "HELD (SHARE)": 0.0, "BLOCKED (GROSS)": 0.0,
                                           "OPTIONS BLOCKED": 0, "CELLS AT LIMIT": 0})
            b["HELD (SHARE)"] += x.get("held_share") or 0; b["BLOCKED (GROSS)"] += x.get("blocked") or 0
            b["OPTIONS BLOCKED"] += x.get("units") or 0; b["CELLS AT LIMIT"] += 1
        note = pd.DataFrame({"What": ["Scope", "Generated (IST)", "Held option", "Cell", "HELD (SHARE)"], "How": [
            plan.get("scope"), stamp,
            "An option that would have been cancelled, but cutting it takes a checked grid cell below its limit — "
            "so the whole option is kept (every size, every step).",
            "One value of a checked grid for the store × MAJ_CAT, e.g. FIT=REG_FIT; limit = cell MBQ × growth % (Grid Builder cap).",
            "The 'Held by checks' tile split over the cells by what each blocked, so the shares add up to the tile."]})
        return _book({"Held options": hdf, "Held by cell": cdf,
                      "Held by check": pd.DataFrame(sorted(by.values(), key=lambda b: -b["HELD (SHARE)"])), "About": note})
    raise ValueError(f"unknown step file '{step}' — use sto, prd, ptl or held")


def plan_xlsx(plan: Dict[str, Any]) -> bytes:
    t = plan["totals"]
    summary = pd.DataFrame([
        ["Scope", plan["scope"]], ["Segments", " + ".join(plan["segments"])], ["Generated (IST)", plan["generated_at"]],
        ["Stock source", "Grid Builder grids only, as last built: "
                         + ", ".join(f"{g['name']} {g['built'] or '—'}" for g in plan.get("grids", []))],
        ["Stores", t.get("stores")], ["Stores with excess to stop", t.get("stores_with_excess")],
        ["MBQ", t.get("mbq")], ["Stock (grid Total Stk)", t.get("stk")],
        ["Excess to stop (Stock − MBQ)", t.get("to_stop")],
        ["Final qty to reduce (steps 1–4)", t.get("final")],
        ["Cell limit", "cap from Grid Builder (MBQ × matrix / grid cap %)" if plan.get("limit_basis") == "cap" else "cell MBQ"],
        ["Whole gen art cancelled when more than this share is within the headroom",
         f"{plan['cover']:.0%}" if plan.get("cover") else "off"],
        ["   gen arts cancelled under that rule / qty", f"{t.get('cover_units', 0):.0f} / {t.get('cover_qty', 0):.0f}"],
        ["1. Stop from pending allocation", t.get("cut_pend")], ["   keys to Adhoc Close", t.get("pend_keys")],
        ["   of which already BDC'd", t.get("pend_bdc_keys")],
        ["   gen art × colour units (stopped whole)", t.get("pend_units")],
        ["   grid pending with no open key (can't close)", t.get("pend_not_open")],
        ["2. Cancel from DO / STO", t.get("cut_sto")],
        ["3. Cancel from PRD at RDC", t.get("cut_prd") if plan.get("prd_slocs")
         else "— RDC PRD SLOCs are Inactive, so they are in no grid"],
        ["4. Cancel from PTL (DC picking)", t.get("cut_ptl")],
        ["Held back by checks", t.get("held")],
        ["Can't stop (left the RDC: hub PRD, hub intra, in transit 0099, at store)", t.get("beyond")],
        ["Checked against", ", ".join(c["name"] for c in plan.get("checks", []))],
    ] + [[f"   held by {k} (share of held)", v] for k, v in (t.get("blocked_by") or {}).items()]
      + [[f"SLOC category · {c['label']}" + (f" (step {c['step']})" if c["step"] else " (left the RDC)"),
          ", ".join(x["sloc"] for x in c["slocs"]) or "—"] for c in plan.get("categories", [])],
      columns=["Item", "Value"])
    sheets = {
        "Summary": summary,
        "By store": pd.DataFrame(plan["stores"]),
        "By store x MAJ_CAT": pd.DataFrame(plan["mj"]),
        "1 Pending to close": pd.DataFrame(plan["pend"]),
        "2 DO-STO to cancel": pd.DataFrame(plan["sto"]),
        "3 RDC PRD to cancel": pd.DataFrame(plan["prd"]),
        "4 PTL to cancel": pd.DataFrame(plan.get("ptl", [])),
        "Held back by checks": pd.DataFrame(plan.get("held", [])),
        "Held by cell": pd.DataFrame(plan.get("held_cells", [])),
    }
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for name, df in sheets.items():
            df.to_excel(w, index=False, sheet_name=name)
            ws = w.sheets[name]
            for col in ws.columns:
                width = max((len(str(c.value)) for c in col[:300] if c.value is not None), default=8)
                ws.column_dimensions[col[0].column_letter].width = min(max(9, width + 2), 45)
            ws.freeze_panes = "A2"
    return buf.getvalue()


def trimmed(plan: Dict[str, Any], limit: int = 1000) -> Dict[str, Any]:
    """The plan for the screen: every summary row, but at most `limit` lines per
    action list (the full lists are in the Excel / Adhoc Close files)."""
    out = dict(plan)
    for k in ("pend", "sto", "prd", "ptl", "held", "held_cells"):
        out[f"{k}_total_lines"] = len(plan[k])
        out[k] = plan[k][:limit]
    return out
