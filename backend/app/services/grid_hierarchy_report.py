"""
Reports › Grid Hierarchy — what ARS_GRID_HIERARCHY holds and where it is used.

The table has one row per MAJ_CAT and one column per non-article grid, named
after the grid's last hierarchy column (RNG_SEG, FAB, CLR …). A grid column
holds 1 = that grid applies to the MAJ_CAT, 0 = it does not. Manual labels
sit beside them (SZ_APPLICABLE = Y/N). Grid Builder adds the columns
(add-only), Merge Rules re-derive MERGE_<X> from <X>; the values themselves
are kept by hand in Data Management — no process computes them.

Read-only. build_report() returns
    kpis     row / MAJ_CAT / column counts and coverage of the current MSA
    grids    every Grid Builder grid and the table column it maps to
    columns  one row per table column: kind, the grid behind it, what its
             flag switches on, value counts (all rows / MAJ_CATs in MSA)
    uses     where the table is read or written (USES — kept by hand from the
             code; add a row when a new consumer reads the table)
    matrix   one row per MAJ_CAT: SEG / DIV / SUB_DIV, in MSA, every column,
             and the grids its flags switch on (gate / cap / rank)
    checks   data problems, the MAJ_CATs behind each, and what each consumer
             does with them

save_changes() writes edits from the page or a bulk upload — now, or for a period
(ARS_GRID_HIERARCHY_PERIOD, started / ended by run_due_periods) — and logs each
changed cell to ARS_GRID_HIERARCHY_HISTORY; history() / periods() read them.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.api.v1.endpoints.grid_builder import (
    GRID_HIER_TABLE as TABLE, GRID_TABLE, _ARTICLE_LEVEL_COLS, _PROTECTED_MANUAL_COLS,
)
from app.core.ist_time import now_ist
from app.services.derived_masters import MERGE_COL_PREFIX, RULES_TABLE

MSA_TABLE = "ARS_MSA_TOTAL"
MASTER_VIEW = "vw_master_product"
LABEL_COLS = {c.upper() for c in _PROTECTED_MANUAL_COLS}

# Column sets a use can name instead of real columns (resolved per table).
#   *          every column           FLAGS     every column Listing turns into GH_<col>
#   GATE       Primary grids          RANK      Secondary grids
#   CAP        Primary + sec-cap-on   MERGE     MERGE_<X> columns
USES: List[Dict[str, Any]] = [
    dict(id="GB_STRUCT", area="Grid Builder", step="Keeps the columns", access="Structure",
         object="grid_builder.py · _ensure_hierarchy_table",
         when="App start, grid create / update / delete, Run All",
         cols=["*"],
         what="Creates the table (MAJ_CAT + one column per Active non-article grid + SZ_APPLICABLE) "
              "and adds a column when a new grid goes Active. Never drops: a deleted or inactive "
              "grid's column and its values stay.",
         missing="A new column starts blank for every MAJ_CAT; Listing reads blank as 0, so the new "
                 "grid applies nowhere until its values are filled in."),
    dict(id="GB_COMPACT", area="Grid Builder", step="Prune columns", access="Structure",
         object="POST /grid-builder/hierarchy/compact (dry run by default)",
         when="Only when an admin runs it",
         cols=["*"],
         what="Drops columns no Active grid uses. Keeps SZ_APPLICABLE and MERGE_<X> while <X> is "
              "still an Active grid.",
         missing="A manual column that is not protected (not SZ_APPLICABLE) is dropped with its data."),
    dict(id="DM_VALUES", area="Data Management", step="Fill the values", access="Writes",
         object="Table editor / upload of ARS_GRID_HIERARCHY",
         when="By hand",
         cols=["*"],
         what="The only place the 1/0 flags and SZ_APPLICABLE are set. No ARS process computes them.",
         missing="A MAJ_CAT that is never added gets the defaults listed on each use below."),
    dict(id="MR_MERGE", area="Merge Rules", step="Re-derive MERGE_<X>", access="Writes",
         object="grid_builder.py · _populate_merge_columns (called from merge_rules.py)",
         when="Every merge rule save / delete / toggle, every grid create / update / delete",
         cols=["MERGE"],
         what="MERGE_<X> = <X> mapped through ARS_MERGE_RULES (e.g. E / V → EV). The table holds 1/0 "
              "flags, which no rule maps, so MERGE_<X> becomes a copy of <X>'s flag.",
         missing="A value typed into MERGE_<X> by hand is overwritten at the next save — it cannot "
                 "differ from <X> for long."),
    dict(id="LST_PREFLIGHT", area="Listing", step="Pre-flight check", access="Reads",
         object="GET /grid-builder/hierarchy/gaps · Listing page banner",
         when="Opening Listing / Generate",
         cols=["*"],
         what="Lists MAJ_CATs of ARS_MSA_TOTAL that are missing from the table or have a blank column; "
              "Generate asks to confirm (Generate Anyway).",
         missing="Shown as a warning only — Generate can still run."),
    dict(id="LST_GH", area="Listing", step="Part 7 · GH_ / H_ columns", access="Reads",
         object="listing.py Part 7 · listing_working_calc.py",
         when="Every listing run",
         cols=["FLAGS"],
         what="GH_<col> = the MAJ_CAT's flag. H_<col> = 1 when the store × option still needs stock in "
              "that grid value (<col>_REQ > 0) and GH = 1.",
         missing="MAJ_CAT not in the table → GH = 1 for every grid (all grids apply). Blank or "
                 "not-a-number value → GH = 0 (grid not applied)."),
    dict(id="LST_GATE", area="Listing", step="ALLOC_FLAG gate", access="Reads",
         object="listing.py Part 7 · listing_working_calc.py",
         when="Every listing run",
         cols=["GATE"],
         what="PRI_CT% = Σ H ÷ Σ GH × 100 over the Primary grids (MJ always counts). ALLOC_FLAG = 1 only "
              "when PRI_CT% ≥ 100 — every Primary grid applied to the MAJ_CAT still needs stock.",
         missing="Flag 0 leaves that Primary grid out of the gate for the MAJ_CAT."),
    dict(id="ALC_RANK", area="Allocation", step="Option ranking", access="Reads",
         object="listing_working_calc.py (SEC_CT%) · rule_engine_new.py _stage_a_assign_rank",
         when="Every allocation",
         cols=["RANK"],
         what="SEC_CT% = Σ H ÷ Σ GH × 100 over the Secondary grids. Options of a store × MAJ_CAT are "
              "ranked by priority tier, then SEC_CT% (higher first), then daily sale.",
         missing="Flag 0 leaves that grid out of the share."),
    dict(id="ALC_CAP", area="Allocation", step="Primary / sec-cap", access="Reads",
         object="rule_engine_pandas.py · rule_engine_per_opt.py build_sec_cap_state",
         when="Every allocation (sec-cap on)",
         cols=["CAP"],
         what="Primary grids, and Secondary grids with sec-cap on, cap what a grid value can take "
              "(MBQ × cap % − stock) and can veto an option — only for MAJ_CATs whose flag is 1.",
         missing="Flag 0 → that grid neither caps nor blocks the MAJ_CAT."),
    dict(id="ALC_REFUND", area="Allocation", step="PRI_CT_REM", access="Reads",
         object="rule_engine_pandas.py (GH_ columns)",
         when="Every allocation",
         cols=["GATE"],
         what="PRI_CT_REM = Σ H_<grid>_REM ÷ Σ GH_<grid> × 100 over the Primary grids, re-worked as "
              "stock is shipped.",
         missing="Same GH rule as Listing."),
    dict(id="LST_SZ", area="Listing", step="Copy SZ_APPLICABLE", access="Reads",
         object="listing.py Part 7 · listing_working_calc.py",
         when="Every listing run",
         cols=["SZ_APPLICABLE"],
         what="Copied unchanged into the working table (a label, never a grid flag).",
         missing="Missing MAJ_CAT → blank."),
    dict(id="ALC_CONT", area="Allocation", step="Stage B · CONT fallback", access="Reads",
         object="rule_engine_new.py · _stage_b_fill_cont",
         when="Every allocation",
         cols=["SZ_APPLICABLE"],
         what="For SZ_APPLICABLE = 'N' MAJ_CATs, sizes still at CONT 0 get Uniform 1/N (P4) or a stock "
              "share (P3), then CONT is re-scaled to sum to 1. 'Y' MAJ_CATs are never touched.",
         missing="Missing MAJ_CAT or any value other than 'N' → treated as 'Y' (no fill)."),
    dict(id="VMP", area="Masters", step="Product master view", access="Reads",
         object="backend/sql/vw_master_product.sql",
         when="Every read of vw_master_product",
         cols=["SZ_APPLICABLE"],
         what="The view's SZ_APPLICABLE column is the table's value.",
         missing="Missing MAJ_CAT or blank → 'N'. Any other value passes through as it is."),
    dict(id="PARK_SP", area="Allocation", step="Park output", access="Reads",
         object="usp_park_temp.sql · ALLRDC_usp_park_temp.sql",
         when="Every park",
         cols=["SZ_APPLICABLE"],
         what="SIZE_APPLICABLE = 1 when SZ_APPLICABLE = 'Y', else 0.",
         missing="Missing MAJ_CAT or any value other than 'Y' → 0."),
    dict(id="SZ1", area="1SZ ALC", step="SZ Base / Requirement", access="Reads",
         object="sz1_base_service.py",
         when="1SZ ALC steps 1–2",
         cols=["SZ_APPLICABLE"],
         what="Only 'Y' MAJ_CATs are one-size candidates; 'N' splits the size share evenly "
              "(100 ÷ size count).",
         missing="Missing MAJ_CAT → not a candidate, share from the CONT curve."),
    dict(id="RPT_MSA", area="Reports", step="MSA vs Alloc Review", access="Reads",
         object="msa_alloc_review.py (ARS_RPT_MSA_ALLOC_GH)",
         when="Each review build",
         cols=["FLAGS"],
         what="Reads the GH_ flags the run stored in its listing snapshot (not this table) to say "
              "which grids were applied to each MAJ_CAT.",
         missing="Edits to this table after the run do not change a built review."),
    dict(id="DEV_SYNC", area="Settings", step="Dev Sync", access="Reads",
         object="dev_sync_service.py",
         when="Dev sync",
         cols=["*"],
         what="Classed as config — copied whole to the dev database.",
         missing="—"),
]

_CACHE_TTL = 600   # SEG / DIV / SUB_DIV of MAJ_CATs outside the MSA (vw_master_product, ~2 s)
_master_cache: Dict[str, Any] = {"at": 0.0, "data": {}}
_master_lock = threading.Lock()


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text(
        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = :t"), {"t": name}).scalar())


def _hier_col(hier: List[str]) -> Optional[str]:
    """The table column a grid maps to — grid_builder._ensure_hierarchy_table's rule."""
    if not hier or len(hier) < 2:
        return None
    if any(str(h).upper() in _ARTICLE_LEVEL_COLS for h in hier):
        return None
    last = str(hier[-1]).upper()
    return None if last in ("WERKS", "MAJ_CAT") else last


def _grids(conn) -> List[Dict[str, Any]]:
    if not _exists(conn, GRID_TABLE):
        return []
    rows = conn.execute(text(f"""
        SELECT grid_name, hierarchy_columns, seq, status, ISNULL(grid_group, 'None'),
               ISNULL(pivot_only, 0), ISNULL(sec_cap_applicable, 0), sec_cap_pct, output_table, last_run_at
        FROM [{GRID_TABLE}] ORDER BY seq, id""")).fetchall()
    out = []
    for name, hj, seq, status, group, pivot, sec_cap, cap_pct, out_table, last_run in rows:
        try:
            hier = json.loads(hj) if isinstance(hj, str) else (hj or [])
        except Exception:
            hier = []
        active = str(status or "").upper() == "ACTIVE"
        is_primary = str(group).strip().lower() == "primary"
        out.append({
            "GRID": name, "SEQ": seq, "STATUS": status, "GROUP": group,
            "HIERARCHY": " › ".join(hier), "COLUMN": _hier_col(hier),
            "PIVOT_ONLY": bool(pivot), "SEC_CAP": bool(sec_cap),
            "SEC_CAP_PCT": float(cap_pct) if cap_pct is not None else None,
            "ACTIVE": active, "IS_PRIMARY": is_primary,
            # allocation caps Primary grids always, Secondary ones only when opted in
            "CAPS": active and (is_primary or bool(sec_cap)),
            "ARTICLE_LEVEL": any(str(h).upper() in _ARTICLE_LEVEL_COLS for h in hier),
            "OUTPUT_TABLE": out_table,
            "LAST_RUN_AT": last_run.strftime("%Y-%m-%d %H:%M") if last_run else None,
        })
    return out


def _mj_requirement(conn, grids: List[Dict[str, Any]]) -> tuple:
    """REQ_REM at 100% per MAJ_CAT from the MJ grid (store × MAJ_CAT):
    Σ over stores of MAX(MBQ − STK_TTL, 0). The grid's MBQ is before the run's
    growth % (100%), and STK_TTL takes in PEND_ALC, which the pending-allocation
    sync moves after every approve — so this is what the stores still need after
    the last approved allocation. Matches the MSA vs Alloc Review's
    Σ MAX(REQ_ORIG − SHIP, 0) of that run (2026-10-28: LS_F_AIR FRSHENR 564,512
    here vs 562,236 there). Returns ({MAJ_CAT: {...}}, grid info)."""
    mj = next((g for g in grids if str(g["GRID"]).upper() == "MJ"), None)
    table = (mj or {}).get("OUTPUT_TABLE") or "ARS_GRID_MJ"
    info = {"table": table, "built_at": (mj or {}).get("LAST_RUN_AT")}
    if not _exists(conn, table):
        return {}, info
    rows = conn.execute(text(f"""
        SELECT MAJ_CAT,
               SUM(CASE WHEN r > 0 THEN r ELSE 0 END) AS REQ,
               SUM(CASE WHEN r > 0 THEN 1 ELSE 0 END) AS SHORT,
               COUNT(*) AS STORES, SUM(mbq) AS MBQ, SUM(stk) AS STK
        FROM (SELECT MAJ_CAT, TRY_CAST(MBQ AS FLOAT) AS mbq, ISNULL(TRY_CAST(STK_TTL AS FLOAT), 0) AS stk,
                     TRY_CAST(MBQ AS FLOAT) - ISNULL(TRY_CAST(STK_TTL AS FLOAT), 0) AS r
              FROM [{table}] WITH (NOLOCK) WHERE MAJ_CAT IS NOT NULL) x
        GROUP BY MAJ_CAT""")).fetchall()
    return ({r[0]: {"REQ": round(r[1] or 0), "SHORT": int(r[2] or 0), "STORES": int(r[3] or 0),
                    "MBQ": round(r[4] or 0), "STK": round(r[5] or 0)} for r in rows}, info)


def _msa_majcats(conn) -> Dict[str, Dict[str, Any]]:
    if not _exists(conn, MSA_TABLE):
        return {}
    rows = conn.execute(text(f"""
        SELECT MAJ_CAT, MAX(SEG), MAX(DIV), MAX(SUB_DIV),
               SUM(ISNULL(TRY_CAST(FNL_Q AS FLOAT), 0)), COUNT(DISTINCT GEN_ART_NUMBER)
        FROM [{MSA_TABLE}] WITH (NOLOCK)
        WHERE MAJ_CAT IS NOT NULL
        GROUP BY MAJ_CAT""")).fetchall()
    return {r[0]: {"SEG": r[1], "DIV": r[2], "SUB_DIV": r[3],
                   "MSA_FNL_Q": round(r[4] or 0), "MSA_GEN_ARTS": r[5]} for r in rows}


def _master_majcats(conn) -> Dict[str, Dict[str, Any]]:
    """SEG / DIV / SUB_DIV for MAJ_CATs that have no MSA stock today."""
    with _master_lock:
        if time.time() - _master_cache["at"] < _CACHE_TTL:
            return _master_cache["data"]
    data: Dict[str, Dict[str, Any]] = {}
    try:
        rows = conn.execute(text(f"""
            SELECT MAJ_CAT, MAX(SEG), MAX(DIV), MAX(SUB_DIV)
            FROM [{MASTER_VIEW}] WITH (NOLOCK)
            WHERE MAJ_CAT IS NOT NULL GROUP BY MAJ_CAT""")).fetchall()
        data = {r[0]: {"SEG": r[1], "DIV": r[2], "SUB_DIV": r[3]} for r in rows}
    except Exception as e:
        logger.warning(f"[grid-hier-report] {MASTER_VIEW} lookup skipped: {e}")
    with _master_lock:
        _master_cache.update(at=time.time(), data=data)
    return data


def _blank(v) -> bool:
    return v is None or str(v).strip() == ""


def _flag(v) -> Optional[int]:
    """What Listing reads: ISNULL(TRY_CAST(v AS INT), 0); None = not a whole number."""
    if _blank(v):
        return 0
    try:
        return int(str(v).strip())
    except ValueError:
        return None


def _kind(col: str, by_col: Dict[str, List[Dict[str, Any]]]) -> str:
    cu = col.upper()
    if cu == "MAJ_CAT":
        return "KEY"
    if cu in LABEL_COLS:
        return "LABEL"
    grids = by_col.get(cu, [])
    if any(g["ACTIVE"] for g in grids):
        return "GRID"
    if grids:
        return "INACTIVE GRID"
    return "NO GRID"


def _allowed(col: str, kind: str) -> Optional[List[str]]:
    """Values the page may write into a column; None = read-only (key, MERGE_<X>)."""
    cu = col.upper()
    if kind == "KEY" or cu.startswith(MERGE_COL_PREFIX):
        return None
    if kind == "LABEL" or cu.endswith("_APPLICABLE"):
        return ["Y", "N"]
    return ["1", "0"]


def _resolve(tokens: List[str], columns: List[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    for t in tokens:
        for c in columns:
            name = c["COLUMN"]
            hit = (t == "*"
                   or (t == "FLAGS" and c["FLAG"])
                   or (t == "GATE" and c["FLAG"] and c["GROUP"] == "Primary")
                   or (t == "RANK" and c["FLAG"] and c["GROUP"] == "Secondary")
                   or (t == "CAP" and c["FLAG"] and c["CAPS"])
                   or (t == "MERGE" and name.upper().startswith(MERGE_COL_PREFIX))
                   or t.upper() == name.upper())
            if hit and name not in out:
                out.append(name)
    return out


def build_report(conn) -> Dict[str, Any]:
    grids = _grids(conn)
    msa = _msa_majcats(conn)
    if not _exists(conn, TABLE):
        return {"table": TABLE, "exists": False, "grids": grids, "columns": [], "matrix": [],
                "uses": [dict(u, COLUMNS=[]) for u in USES], "checks": [],
                "kpis": {"rows": 0, "msa_majcats": len(msa), "msa_missing": len(msa)}}

    cols = [r[0] for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t "
        "ORDER BY ORDINAL_POSITION"), {"t": TABLE}).fetchall()]
    col_list = ", ".join(f"[{c}]" for c in cols)
    raw = [dict(zip(cols, r)) for r in conn.execute(text(
        f"SELECT {col_list} FROM [{TABLE}] WITH (NOLOCK) ORDER BY [MAJ_CAT]")).fetchall()]

    by_col: Dict[str, List[Dict[str, Any]]] = {}
    for g in grids:
        if g["COLUMN"]:
            by_col.setdefault(g["COLUMN"], []).append(g)

    # ── columns ────────────────────────────────────────────────────────────
    columns: List[Dict[str, Any]] = []
    for pos, c in enumerate(cols, 1):
        cu = c.upper()
        kind = _kind(c, by_col)
        gl = by_col.get(cu, [])
        act = [g for g in gl if g["ACTIVE"]]
        # Listing's grid-group map: last Active grid of this column wins
        group = act[-1]["GROUP"] if act else ("None" if kind not in ("KEY", "LABEL") else "")
        is_flag = kind not in ("KEY", "LABEL")
        caps = any(g["CAPS"] for g in act)
        parent = cu[len(MERGE_COL_PREFIX):] if cu.startswith(MERGE_COL_PREFIX) else None
        if kind == "KEY":
            role = "Row key — joined on MAJ_CAT by every consumer."
        elif kind == "LABEL":
            role = "Label (Y/N), not a grid flag — sizes, CONT fallback, park output, 1SZ ALC."
        elif not act:
            role = ("Not an Active grid: Listing still adds GH_" + cu + " (no group → gates nothing)."
                    + (" Compact would drop it." if kind == "NO GRID" else ""))
        elif group == "Primary":
            role = "Primary: 1 = the grid gates ALLOC_FLAG (PRI_CT%) and caps allocation."
        elif group == "Secondary":
            role = ("Secondary: 1 = counted in SEC_CT% (option rank)"
                    + (" and caps allocation (sec-cap on)." if caps else "; sec-cap off — no cap."))
        else:
            role = "Group None: GH_" + cu + " is set but gates, ranks and caps nothing."
        if parent:
            role += f" Re-copied from {parent} at every merge-rule / grid save."

        counts: Dict[str, int] = {}
        msa_counts: Dict[str, int] = {}
        for r in raw:
            v = r.get(c)
            key = "(blank)" if _blank(v) else str(v).strip()
            counts[key] = counts.get(key, 0) + 1
            if r["MAJ_CAT"] in msa:
                msa_counts[key] = msa_counts.get(key, 0) + 1
        on_v, off_v = ("1", "0") if is_flag else ("Y", "N")
        key = kind == "KEY"
        columns.append({
            "POS": pos, "COLUMN": c, "KIND": kind, "FLAG": is_flag, "GROUP": group,
            "CAPS": caps, "DERIVED_FROM": parent,
            "GRIDS": ", ".join(f"{g['GRID']} ({g['STATUS']})" for g in gl),
            "ROLE": role,
            "ON": None if key else counts.get(on_v, 0),
            "OFF": None if key else counts.get(off_v, 0),
            "BLANK": None if key else counts.get("(blank)", 0),
            "OTHER": None if key else sum(n for k, n in counts.items() if k not in (on_v, off_v, "(blank)")),
            "MSA_ON": None if key else msa_counts.get(on_v, 0),
            "MSA_OFF": None if key else msa_counts.get(off_v, 0),
            # a list, not a dict — JSON objects put "0" / "1" keys first in the browser
            "VALUES": [] if key else [{"VALUE": v, "N": n}
                                      for v, n in sorted(counts.items(), key=lambda kv: -kv[1])[:12]],
            "EDIT": _allowed(c, kind),
        })

    # ── uses (tokens → real columns) and "used by" on each column ──────────
    uses = []
    for u in USES:
        rc = _resolve(u["cols"], columns)
        uses.append({k: v for k, v in u.items() if k != "cols"} | {"COLUMNS": rc})
    for c in columns:
        # every consumer joins on MAJ_CAT
        c["USED_BY"] = [u["id"] for u in uses if c["KIND"] == "KEY" or c["COLUMN"] in u["COLUMNS"]]
        c["USES"] = len(c["USED_BY"])

    # ── matrix ─────────────────────────────────────────────────────────────
    master = _master_majcats(conn) if any(r["MAJ_CAT"] not in msa for r in raw) else {}
    req, req_info = _mj_requirement(conn, grids)

    def req_cols(mc):
        q = req.get(mc)
        return {"REQ_REM_100": q["REQ"] if q else None, "REQ_STORES_SHORT": q["SHORT"] if q else None,
                "REQ_STORES": q["STORES"] if q else None, "MJ_MBQ": q["MBQ"] if q else None,
                "MJ_STK": q["STK"] if q else None}
    flag_cols = [c for c in columns if c["FLAG"]]
    matrix = []
    for r in raw:
        mc = r["MAJ_CAT"]
        m = msa.get(mc) or master.get(mc) or {}
        on = [c for c in flag_cols if _flag(r.get(c["COLUMN"])) == 1]
        act_on = [c for c in on if c["GROUP"] in ("Primary", "Secondary")]
        row = {"MAJ_CAT": mc, "SEG": m.get("SEG"), "DIV": m.get("DIV"), "SUB_DIV": m.get("SUB_DIV"),
               "IN_MSA": "Y" if mc in msa else "N",
               "MSA_FNL_Q": (msa.get(mc) or {}).get("MSA_FNL_Q"), **req_cols(mc),
               "MSA_GEN_ARTS": (msa.get(mc) or {}).get("MSA_GEN_ARTS"), "NOT_IN_TABLE": False}
        for c in cols[1:]:
            row[c] = r.get(c)
        row["GRIDS_ON"] = len(act_on)
        row["GATE_GRIDS"] = ", ".join(["MJ"] + [c["COLUMN"] for c in on if c["GROUP"] == "Primary"])
        row["RANK_GRIDS"] = ", ".join(c["COLUMN"] for c in on if c["GROUP"] == "Secondary")
        row["CAP_GRIDS"] = ", ".join(c["COLUMN"] for c in on if c["CAPS"])
        matrix.append(row)
    # MSA MAJ_CATs with no row: every grid applies (GH = 1) — show them too
    in_table = {r["MAJ_CAT"] for r in raw}
    for mc, m in sorted(msa.items()):
        if mc in in_table:
            continue
        row = {"MAJ_CAT": mc, "SEG": m["SEG"], "DIV": m["DIV"], "SUB_DIV": m["SUB_DIV"],
               "IN_MSA": "Y", "MSA_FNL_Q": m["MSA_FNL_Q"], **req_cols(mc), "MSA_GEN_ARTS": m["MSA_GEN_ARTS"],
               "NOT_IN_TABLE": True}
        for c in cols[1:]:
            row[c] = None
        act = [c for c in flag_cols if c["GROUP"] in ("Primary", "Secondary")]
        row["GRIDS_ON"] = len(act)
        row["GATE_GRIDS"] = ", ".join(["MJ"] + [c["COLUMN"] for c in flag_cols if c["GROUP"] == "Primary"])
        row["RANK_GRIDS"] = ", ".join(c["COLUMN"] for c in flag_cols if c["GROUP"] == "Secondary")
        row["CAP_GRIDS"] = ", ".join(c["COLUMN"] for c in flag_cols if c["CAPS"])
        matrix.append(row)

    # ── change history on each row / cell (edits made from this page) ──────
    hist = _history_marks(conn)
    for row in matrix:
        h = hist.get(row["MAJ_CAT"])
        row["CHANGES"] = h["n"] if h else 0
        row["LAST_CHANGED_AT"] = h["at"] if h else None
        row["LAST_CHANGED_BY"] = h["by"] if h else None
        row["_H"] = h["cells"] if h else {}
        row["_P"] = h["periods"] if h else {}          # open dated changes per column
        row["PERIODS"] = sum(len(v) for v in row["_P"].values())

    checks = _checks(raw, cols, columns, grids, msa)
    kpis = {
        "rows": len(raw),
        "columns": len(cols),
        "grid_columns": sum(1 for c in columns if c["KIND"] == "GRID"),
        "label_columns": sum(1 for c in columns if c["KIND"] == "LABEL"),
        "other_columns": sum(1 for c in columns if c["KIND"] in ("INACTIVE GRID", "NO GRID")),
        "msa_majcats": len(msa),
        "msa_covered": sum(1 for mc in msa if mc in in_table),
        "msa_missing": sum(1 for mc in msa if mc not in in_table),
        "not_in_msa": sum(1 for mc in in_table if mc not in msa),
        "uses": len(uses),
        "issues": sum(1 for c in checks if c["SEVERITY"] in ("High", "Medium") and c["COUNT"]),
        "msa_with_stock": sum(1 for m in msa.values() if (m["MSA_FNL_Q"] or 0) > 0),
        "mj_grid_table": req_info["table"],
        "mj_grid_built_at": req_info["built_at"],
        "changes": sum(c["n"] for h in hist.values() for c in h["cells"].values()),
        "periods_open": sum(len(v) for h in hist.values() for v in h["periods"].values()),
        "majcats_changed": len(hist),
    }
    return {"table": TABLE, "exists": True, "kpis": kpis, "grids": grids, "columns": columns,
            "uses": uses, "matrix": matrix, "checks": checks}


def _checks(raw, cols, columns, grids, msa) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    in_table = {r["MAJ_CAT"] for r in raw}

    def add(cid, severity, title, majcats, effect, action, column=None, count=None):
        out.append({"ID": cid, "SEVERITY": severity, "TITLE": title, "COLUMN": column,
                    "COUNT": len(majcats) if count is None else count, "MAJ_CATS": sorted(majcats),
                    "EFFECT": effect, "ACTION": action})

    add("MSA_MISSING", "High", "MAJ_CAT in MSA, missing from the table",
        [mc for mc in msa if mc not in in_table],
        "Listing: every grid applies (GH = 1). vw_master_product: SZ_APPLICABLE = 'N'. CONT fallback: "
        "treated as 'Y'. Park output: SIZE_APPLICABLE = 0. The consumers disagree.",
        "Add a row for the MAJ_CAT with its 1/0 flags and SZ_APPLICABLE in Data Management.")

    for c in columns:
        name = c["COLUMN"]
        if c["FLAG"] and c["KIND"] == "GRID":
            blank = [r["MAJ_CAT"] for r in raw if _blank(r.get(name)) and r["MAJ_CAT"] in msa]
            add(f"BLANK_{name}", "Medium", f"{name} blank (MAJ_CAT in MSA)", blank,
                f"Listing reads blank as 0 — grid {name} does not apply to these MAJ_CATs.",
                "Fill 1 or 0.", name)
        if c["FLAG"]:
            bad = [r["MAJ_CAT"] for r in raw if _flag(r.get(name)) not in (0, 1)]
            add(f"BAD_{name}", "High" if c["KIND"] == "GRID" else "Low",
                f"{name} not 1 / 0 / blank", bad,
                "Listing casts it to a whole number: text → 0 (grid off), 2 or more → counted more "
                "than once in PRI_CT% / SEC_CT%.", "Use 1 or 0 only.", name)
        if c["KIND"] == "LABEL":
            odd = [r["MAJ_CAT"] for r in raw
                   if not _blank(r.get(name)) and str(r.get(name)).strip() not in ("Y", "N")]
            add(f"ODD_{name}", "High", f"{name} not Y / N", odd,
                "vw_master_product passes the value through; park output treats it as N "
                "(SIZE_APPLICABLE 0); CONT fallback treats it as Y (no fill); 1SZ ALC treats it as N.",
                "Set Y or N.", name)
            blank = [r["MAJ_CAT"] for r in raw if _blank(r.get(name)) and r["MAJ_CAT"] in msa]
            add(f"BLANK_{name}", "Medium", f"{name} blank (MAJ_CAT in MSA)", blank,
                "vw_master_product: 'N'; CONT fallback: treated as 'Y'; park output: 0.",
                "Set Y or N.", name)
        parent = c["DERIVED_FROM"]
        if parent and parent in cols:
            diff = [r["MAJ_CAT"] for r in raw
                    if str(r.get(name) or "").strip() != str(r.get(parent) or "").strip()]
            add(f"MERGE_{name}", "Info" if not diff else "Medium",
                f"{name} differs from {parent}", diff,
                f"{name} is re-copied from {parent} at the next merge-rule or grid save, so a "
                f"different value does not last. Today the same flag drives both grids.",
                f"Set {parent} instead — {name} follows it.", name)
        if c["KIND"] == "NO GRID":
            add(f"NOGRID_{name}", "Low", f"{name} has no grid and is not protected",
                [r["MAJ_CAT"] for r in raw if not _blank(r.get(name))],
                f"No code reads {name} by name. Listing still adds GH_{name} (gates nothing); "
                f"Grid Builder › compact would drop it with its data.",
                "Drop it if unused, or add it to the protected labels in Grid Builder.", name)
        if c["KIND"] == "INACTIVE GRID":
            add(f"INACTIVE_{name}", "Info", f"{name} belongs to an inactive grid",
                [r["MAJ_CAT"] for r in raw if _flag(r.get(name)) == 1],
                f"Listing still adds GH_{name} with no group — it gates nothing. Kept so the grid "
                f"can be re-activated with its values.", "None, or compact once the grid is gone.", name)

    have = {c.upper() for c in cols}
    for g in grids:
        if g["ACTIVE"] and g["COLUMN"] and g["COLUMN"] not in have:
            add(f"NOCOL_{g['GRID']}", "High", f"Active grid {g['GRID']} has no column ({g['COLUMN']})", [],
                "Listing cannot tell which MAJ_CATs the grid applies to.",
                "Save the grid in Grid Builder — it adds the column.", g["COLUMN"], count=1)

    # GET /grid-builder/hierarchy/gaps flags a row "partial" when ANY column is NULL
    nulls: Dict[str, int] = {}
    partial = []
    for r in raw:
        hit = [c for c in cols[1:] if r.get(c) is None]
        if hit:
            partial.append(r["MAJ_CAT"])
            for c in hit:
                nulls[c] = nulls.get(c, 0) + 1
    add("PREFLIGHT_PARTIAL", "Low", "Listing pre-flight shows the MAJ_CAT as 'partial'", partial,
        "The Listing banner counts a MAJ_CAT as partial when any column is NULL, labels and "
        "unused columns included. NULLs by column: "
        + (", ".join(f"{c} {n}" for c, n in sorted(nulls.items(), key=lambda kv: -kv[1])) or "none") + ".",
        "Fill the column, or drop a column nothing uses, so the banner shows only real gaps.")

    spaced = [r["MAJ_CAT"] for r in raw if str(r["MAJ_CAT"]) != str(r["MAJ_CAT"]).strip()]
    add("SPACES", "Medium", "MAJ_CAT with leading / trailing spaces", spaced,
        "Joins on MAJ_CAT miss the row — treated as missing.", "Trim the MAJ_CAT.")
    add("NOT_IN_MSA", "Info", "In the table, no MSA stock today",
        [mc for mc in in_table if mc not in msa],
        "No effect on today's listing or allocation.", "None.")
    order = {"High": 0, "Medium": 1, "Low": 2, "Info": 3}
    out.sort(key=lambda c: (c["COUNT"] == 0, order.get(c["SEVERITY"], 9), c["ID"]))
    return out


# ═══════════════════════════════════════════════════════════════════════════
# Edits, periods, bulk upload and their history (2026-10-28)
#
# A change is applied now, or for a period: VALID_FROM (default today) to
# VALID_TO (optional, last day of the new value). A period starting later
# waits in ARS_GRID_HIERARCHY_PERIOD (PENDING); on its first day the value is
# set and the value it replaces is kept as OLD_VALUE (ACTIVE, or DONE when it
# has no end); the day after VALID_TO the old value is put back (REVERTED) —
# unless the cell was changed by someone else meanwhile, then it is left as it
# is (SKIPPED, with a note). run_due_periods() does the starts / ends: the
# GridHierarchyScheduler thread every 5 minutes, and Listing before each run.
#
# Every save is one transaction: rows read under UPDLOCK, each cell checked
# against the value the user saw (someone else may have saved since), periods
# checked for overlap on the same cell, then one ARS_GRID_HIERARCHY_HISTORY
# row per changed cell: from → to, remarks, who, when (IST), how (SOURCE),
# file / period (REF). MERGE_<X> is not edited by hand — it moves with <X>
# through ARS_MERGE_RULES (what _populate_merge_columns does) and that move is
# logged as MERGE_FOLLOW. Edits made in Data Management are not logged here.
# ═══════════════════════════════════════════════════════════════════════════
HISTORY = "ARS_GRID_HIERARCHY_HISTORY"
PERIOD = "ARS_GRID_HIERARCHY_PERIOD"
SRC_PAGE = "REPORT"           # changed on Reports › Grid Hierarchy
SRC_UPLOAD = "UPLOAD"         # bulk upload (REF = file name)
SRC_FOLLOW = "MERGE_FOLLOW"   # MERGE_<X> moved with <X>
SRC_START = "PERIOD_START"    # a dated change reached its first day
SRC_END = "PERIOD_END"        # the old value put back after the period
OPEN = ("PENDING", "ACTIVE")
MAX_CHANGES = 20000
_UNSEEN = object()


class ConflictError(ValueError):
    """A cell changed in the table after the user loaded the page."""

    def __init__(self, conflicts: List[Dict[str, Any]]):
        super().__init__(f"{len(conflicts)} value(s) were changed by someone else since you loaded "
                         f"the page — refresh and redo them")
        self.conflicts = conflicts


class UploadErrors(ValueError):
    """Row-level problems of an upload or a dry run (nothing was written)."""

    def __init__(self, errors: List[Dict[str, Any]]):
        super().__init__(f"{len(errors)} problem(s) — nothing was saved")
        self.errors = errors


class _DryRun(Exception):
    """Leaves engine.begin() so the dry run's transaction is rolled back."""

    def __init__(self, result: Dict[str, Any]):
        super().__init__("dry run")
        self.result = result


def _ensure_tables(conn) -> None:
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{HISTORY}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{HISTORY} (
                ID              BIGINT IDENTITY(1,1) CONSTRAINT PK_{HISTORY} PRIMARY KEY,
                CHANGE_ID       NVARCHAR(40)   NOT NULL,   -- one per save / period start / end
                MAJ_CAT         NVARCHAR(100)  NOT NULL,
                COLUMN_NAME     NVARCHAR(128)  NOT NULL,
                OLD_VALUE       NVARCHAR(200)  NULL,       -- NULL + ACTION INSERT = the row did not exist
                NEW_VALUE       NVARCHAR(200)  NULL,
                ACTION          NVARCHAR(10)   NOT NULL,   -- UPDATE | INSERT
                SOURCE          NVARCHAR(20)   NOT NULL,   -- REPORT | UPLOAD | MERGE_FOLLOW | PERIOD_START | PERIOD_END
                REMARKS         NVARCHAR(1000) NOT NULL,
                CHANGED_BY      NVARCHAR(100)  NOT NULL,
                CHANGED_BY_NAME NVARCHAR(200)  NULL,
                CHANGED_AT      DATETIME2(0)   NOT NULL,   -- IST
                PERIOD_ID       BIGINT         NULL,
                PERIOD_FROM     DATE           NULL,
                PERIOD_TO       DATE           NULL,
                REF             NVARCHAR(260)  NULL        -- upload file name
            );
            CREATE INDEX IX_{HISTORY}_MC ON dbo.{HISTORY} (MAJ_CAT, CHANGED_AT DESC);
            CREATE INDEX IX_{HISTORY}_CID ON dbo.{HISTORY} (CHANGE_ID);
        END
        IF NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{HISTORY}') AND name = 'APPROVED_BY')
            ALTER TABLE dbo.{HISTORY} ADD APPROVED_BY NVARCHAR(400) NULL   -- who approved it (approvals), Name (mobile)"""))
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{PERIOD}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{PERIOD} (
                ID              BIGINT IDENTITY(1,1) CONSTRAINT PK_{PERIOD} PRIMARY KEY,
                CHANGE_ID       NVARCHAR(40)   NOT NULL,
                MAJ_CAT         NVARCHAR(100)  NOT NULL,
                COLUMN_NAME     NVARCHAR(128)  NOT NULL,
                NEW_VALUE       NVARCHAR(200)  NOT NULL,
                OLD_VALUE       NVARCHAR(200)  NULL,       -- the value put back; kept when the period starts
                VALID_FROM      DATE           NOT NULL,
                VALID_TO        DATE           NULL,       -- last day of NEW_VALUE; NULL = no end
                STATUS          NVARCHAR(12)   NOT NULL,   -- PENDING | ACTIVE | DONE | REVERTED | SKIPPED | CANCELLED
                SOURCE          NVARCHAR(20)   NOT NULL,   -- REPORT | UPLOAD
                REF             NVARCHAR(260)  NULL,
                REMARKS         NVARCHAR(1000) NOT NULL,
                CREATED_BY      NVARCHAR(100)  NOT NULL,
                CREATED_BY_NAME NVARCHAR(200)  NULL,
                CREATED_AT      DATETIME2(0)   NOT NULL,
                STARTED_AT      DATETIME2(0)   NULL,
                ENDED_AT        DATETIME2(0)   NULL,
                ENDED_BY        NVARCHAR(100)  NULL,
                ENDED_BY_NAME   NVARCHAR(200)  NULL,
                END_REMARKS     NVARCHAR(1000) NULL,
                NOTE            NVARCHAR(500)  NULL
            );
            CREATE INDEX IX_{PERIOD}_DUE ON dbo.{PERIOD} (STATUS, VALID_FROM, VALID_TO);
            CREATE INDEX IX_{PERIOD}_CELL ON dbo.{PERIOD} (MAJ_CAT, COLUMN_NAME);
        END"""))


def _norm(v) -> Optional[str]:
    return None if _blank(v) else str(v).strip().upper()


def _fmt_at(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d %H:%M:%S") if v is not None else None


def _fmt_d(v) -> Optional[str]:
    return v.strftime("%Y-%m-%d") if v is not None else None


_DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
                 "%d-%b-%Y", "%d %b %Y", "%d-%b-%y", "%Y/%m/%d")


def _date(v) -> Optional[date]:
    """A date from the page (YYYY-MM-DD) or an upload cell (Excel date, serial
    number or dd-mm-yyyy text). Blank = None; anything else raises."""
    if v is None or (isinstance(v, float) and v != v):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 20000 < v < 80000:                       # Excel serial day
            return date(1899, 12, 30) + timedelta(days=int(v))
        raise ValueError(f"'{v}' is not a date")
    s = str(v).strip()
    if not s or s.upper() in ("NAT", "NAN", "NONE"):
        return None
    if s.replace(".", "", 1).isdigit():
        return _date(float(s))
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError(f"'{s}' is not a date (use dd-mm-yyyy)")


_YES = {"Y", "YES", "1", "TRUE"}
_NO = {"N", "NO", "0", "FALSE"}


def _yes(v) -> bool:
    """CONTINUE (no end date) from the page (true / false) or an upload cell (Y / blank)."""
    if v is None or (isinstance(v, float) and v != v):
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    s = str(v).strip().upper()
    if not s or s in _NO:
        return False
    if s in _YES:
        return True
    raise ValueError(f"CONTINUE '{v}' — use Y or leave it blank")


def _show(v) -> str:
    return "blank" if v is None else str(v)


def _dd(d: Optional[date]) -> str:
    return d.strftime("%d-%m-%Y") if d else ""


# ── reading the history and the periods ───────────────────────────────────

def _history_rows(conn, maj_cat: Optional[str] = None) -> List[Dict[str, Any]]:
    if not _exists(conn, HISTORY):
        return []
    where, params = "", {}
    if maj_cat:
        where, params = "WHERE MAJ_CAT = :mc", {"mc": maj_cat}
    apb = "APPROVED_BY" if conn.execute(text(
        "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t AND COLUMN_NAME = 'APPROVED_BY'"),
        {"t": HISTORY}).scalar() else "CAST(NULL AS NVARCHAR(400)) AS APPROVED_BY"
    rows = conn.execute(text(f"""
        SELECT ID, CHANGE_ID, MAJ_CAT, COLUMN_NAME, OLD_VALUE, NEW_VALUE, ACTION, SOURCE,
               REMARKS, CHANGED_BY, CHANGED_BY_NAME, CHANGED_AT, PERIOD_ID, PERIOD_FROM, PERIOD_TO, REF, {apb}
        FROM [{HISTORY}] WITH (NOLOCK) {where} ORDER BY ID DESC"""), params).mappings().all()
    return [dict(r, CHANGED_AT=_fmt_at(r["CHANGED_AT"]), PERIOD_FROM=_fmt_d(r["PERIOD_FROM"]),
                 PERIOD_TO=_fmt_d(r["PERIOD_TO"])) for r in rows]


def _period_rows(conn, where: str = "", params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    if not _exists(conn, PERIOD):
        return []
    rows = conn.execute(text(f"""
        SELECT * FROM [{PERIOD}] WITH (NOLOCK) {where} ORDER BY ID DESC"""), params or {}).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        for k in ("VALID_FROM", "VALID_TO"):
            d[k] = _fmt_d(d[k])
        for k in ("CREATED_AT", "STARTED_AT", "ENDED_AT"):
            d[k] = _fmt_at(d[k])
        out.append(d)
    return out


def _history_marks(conn) -> Dict[str, Dict[str, Any]]:
    """Per MAJ_CAT: saves that touched it, the last save, per cell its change
    count and last from → to, and the open periods (pending / running)."""
    out: Dict[str, Dict[str, Any]] = {}
    for r in reversed(_history_rows(conn)):          # oldest first, so "last" wins
        h = out.setdefault(r["MAJ_CAT"], {"ids": set(), "at": None, "by": None, "cells": {}, "periods": {}})
        h["ids"].add(r["CHANGE_ID"])
        h["at"], h["by"] = r["CHANGED_AT"], r["CHANGED_BY_NAME"] or r["CHANGED_BY"]
        c = h["cells"].setdefault(r["COLUMN_NAME"], {"n": 0})
        c.update(n=c["n"] + 1, at=r["CHANGED_AT"], by=h["by"], frm=r["OLD_VALUE"], to=r["NEW_VALUE"],
                 action=r["ACTION"], source=r["SOURCE"], remarks=r["REMARKS"])
    for h in out.values():
        h["n"] = len(h.pop("ids"))
    for p in reversed(_period_rows(conn, "WHERE STATUS IN ('PENDING', 'ACTIVE')")):
        h = out.setdefault(p["MAJ_CAT"], {"n": 0, "at": None, "by": None, "cells": {}, "periods": {}})
        h["periods"].setdefault(p["COLUMN_NAME"], []).append({
            "id": p["ID"], "status": p["STATUS"], "value": p["NEW_VALUE"], "old": p["OLD_VALUE"],
            "from": p["VALID_FROM"], "to": p["VALID_TO"], "by": p["CREATED_BY_NAME"] or p["CREATED_BY"],
            "remarks": p["REMARKS"]})
    return out


def history(conn, maj_cat: Optional[str] = None, limit: int = 5000) -> Dict[str, Any]:
    rows = _history_rows(conn, maj_cat)
    summary: Dict[tuple, Dict[str, Any]] = {}
    for r in reversed(rows):
        who = r["CHANGED_BY_NAME"] or r["CHANGED_BY"]
        s = summary.setdefault((r["MAJ_CAT"], r["COLUMN_NAME"]), {
            "MAJ_CAT": r["MAJ_CAT"], "COLUMN_NAME": r["COLUMN_NAME"], "TIMES": 0,
            "FIRST_AT": r["CHANGED_AT"], "FIRST_FROM": r["OLD_VALUE"], "BY": set()})
        s["TIMES"] += 1
        s["BY"].add(who)
        s.update(LAST_AT=r["CHANGED_AT"], LAST_BY=who, LAST_FROM=r["OLD_VALUE"],
                 LAST_TO=r["NEW_VALUE"], LAST_REMARKS=r["REMARKS"], LAST_SOURCE=r["SOURCE"])
    summ = sorted(summary.values(), key=lambda s: (s["LAST_AT"] or ""), reverse=True)
    for s in summ:
        s["BY"] = ", ".join(sorted(s["BY"]))
    return {"items": rows[:limit], "total": len(rows), "summary": summ,
            "saves": len({r["CHANGE_ID"] for r in rows}),
            "users": sorted({r["CHANGED_BY_NAME"] or r["CHANGED_BY"] for r in rows})}


def periods(conn, status: Optional[str] = None, maj_cat: Optional[str] = None) -> Dict[str, Any]:
    conds, params = [], {}
    if status:
        conds.append("STATUS = :st")
        params["st"] = status.upper()
    if maj_cat:
        conds.append("MAJ_CAT = :mc")
        params["mc"] = maj_cat
    rows = _period_rows(conn, ("WHERE " + " AND ".join(conds)) if conds else "", params)
    counts: Dict[str, int] = {}
    for r in rows:
        counts[r["STATUS"]] = counts.get(r["STATUS"], 0) + 1
    return {"items": rows, "counts": counts, "today": _fmt_d(now_ist().date())}


# ── shared write helpers ──────────────────────────────────────────────────

def _merge_map(conn, parent: str) -> Dict[str, str]:
    """ARS_MERGE_RULES mapping of <parent> (derived_masters.get_mapping without its DDL)."""
    if not _exists(conn, RULES_TABLE):
        return {}
    rows = conn.execute(text(
        f"SELECT source_value, target_value FROM [{RULES_TABLE}] WHERE source_col = :c AND active = 1"),
        {"c": parent}).fetchall()
    return {str(a): b for a, b in rows}


def _in_list(prefix: str, values: List[str]):
    params = {f"{prefix}{i}": v for i, v in enumerate(values)}
    return ", ".join(f":{k}" for k in params), params


def _context(conn) -> Dict[str, Any]:
    by_col: Dict[str, List[Dict[str, Any]]] = {}
    for g in _grids(conn):
        if g["COLUMN"]:
            by_col.setdefault(g["COLUMN"], []).append(g)
    cols = [r[0] for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t "
        "ORDER BY ORDINAL_POSITION"), {"t": TABLE}).fetchall()]
    by_upper = {c.upper(): c for c in cols}
    kinds = {c: _kind(c, by_col) for c in cols}
    merge_cols = {c: by_upper[c.upper()[len(MERGE_COL_PREFIX):]] for c in cols
                  if c.upper().startswith(MERGE_COL_PREFIX)
                  and c.upper()[len(MERGE_COL_PREFIX):] in by_upper}
    return {"cols": cols, "by_upper": by_upper, "kinds": kinds, "merge_cols": merge_cols,
            "maps": {p: _merge_map(conn, p) for p in set(merge_cols.values())},
            "col_list": ", ".join(f"[{c}]" for c in cols)}


def _lock_rows(conn, ctx, mcs: List[str]) -> Dict[str, Dict[str, Any]]:
    """Current rows of these MAJ_CATs, locked for this transaction; key = upper MAJ_CAT."""
    cur: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(mcs), 500):
        ph, params = _in_list("m", mcs[i:i + 500])
        for r in conn.execute(text(
                f"SELECT {ctx['col_list']} FROM [{TABLE}] WITH (UPDLOCK, HOLDLOCK) WHERE [MAJ_CAT] IN ({ph})"),
                params).fetchall():
            cur[str(r[0]).upper()] = dict(zip(ctx["cols"], r))
    return cur


def _follow(ctx, row: Dict[str, Any], base: Dict[str, Any], is_new: bool) -> None:
    """MERGE_<X> follows <X> through ARS_MERGE_RULES."""
    for m_col, parent in ctx["merge_cols"].items():
        if is_new or _norm(row.get(parent)) != _norm(base.get(parent)):
            pv = row.get(parent)
            row[m_col] = None if pv is None else ctx["maps"].get(parent, {}).get(str(pv), pv)


def _write_row(conn, ctx, key: str, row: Dict[str, Any], changed: List[str], is_new: bool) -> None:
    cols = ctx["cols"]
    if is_new:
        ph = ", ".join(f":c{i}" for i in range(len(cols)))
        conn.execute(text(f"INSERT INTO [{TABLE}] ({ctx['col_list']}) VALUES ({ph})"),
                     {f"c{i}": row.get(c) for i, c in enumerate(cols)})
        return
    sets = ", ".join(f"[{c}] = :v{i}" for i, c in enumerate(changed))
    params = {f"v{i}": row.get(c) for i, c in enumerate(changed)}
    params["mc"] = key
    conn.execute(text(f"UPDATE [{TABLE}] SET {sets} WHERE [MAJ_CAT] = :mc"), params)


_HISTORY_READY = {"ok": False}     # APPROVED_BY added (once per process; the period job writes history too)


def _log(conn, entries: List[Dict[str, Any]]) -> None:
    if entries and not _HISTORY_READY["ok"]:
        _ensure_tables(conn)
        _HISTORY_READY["ok"] = True
    if entries:
        conn.execute(text(f"""
            INSERT INTO [{HISTORY}] (CHANGE_ID, MAJ_CAT, COLUMN_NAME, OLD_VALUE, NEW_VALUE, ACTION, SOURCE,
                                     REMARKS, CHANGED_BY, CHANGED_BY_NAME, CHANGED_AT,
                                     PERIOD_ID, PERIOD_FROM, PERIOD_TO, REF, APPROVED_BY)
            VALUES (:cid, :mc, :col, :old, :new, :act, :src, :rmk, :by, :byn, :at, :pid, :pf, :pt, :ref, :apb)"""),
            [{"pid": None, "pf": None, "pt": None, "ref": None, "apb": None, **e} for e in entries])


def _new_change_id(at: datetime) -> str:
    return f"{at:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"


def _overlaps(a_from: date, a_to: Optional[date], b_from: date, b_to: Optional[date]) -> bool:
    return a_from <= (b_to or date.max) and b_from <= (a_to or date.max)


# ── save (page and upload) ────────────────────────────────────────────────

def _validate(conn, ctx, changes: List[Dict[str, Any]], remarks: str, today: date) -> tuple:
    """Normalise the changes; returns (items, errors). errors carry the change's index."""
    by_upper, kinds = ctx["by_upper"], ctx["kinds"]
    items, errors = [], []
    for i, ch in enumerate(changes):
        mc = str(ch.get("maj_cat") or "").strip()
        col = by_upper.get(str(ch.get("column") or "").strip().upper())
        where = f"{mc or '?'} · {col or ch.get('column') or '?'}"

        def bad(msg):
            errors.append({"index": i, "row": ch.get("row"), "MAJ_CAT": mc, "COLUMN": col or ch.get("column"),
                           "error": msg, "where": where})
        if not mc or not col:
            bad("unknown MAJ_CAT or column")
            continue
        allowed = _allowed(col, kinds[col])
        if allowed is None:
            bad(f"{col} is not edited here" + (f" — it follows {col[len(MERGE_COL_PREFIX):]}"
                                              if col.upper().startswith(MERGE_COL_PREFIX) else ""))
            continue
        new = _norm(ch.get("value"))
        if new not in allowed:
            bad(f"'{ch.get('value')}' not allowed — use {' or '.join(allowed)}")
            continue
        try:
            vf, vt = _date(ch.get("valid_from")), _date(ch.get("valid_to"))
            no_end = _yes(ch.get("no_end"))
        except ValueError as e:
            bad(str(e))
            continue
        # From is required; then a To date or Continue (no end date) — one of the two
        if vf is None:
            bad("From date is required")
            continue
        if vf < today:
            bad(f"From date {_dd(vf)} is already over — use today or later")
            continue
        if vt and no_end:
            bad("give a To date or Continue (no end date), not both")
            continue
        if vt is None and not no_end:
            bad("To date is required — or Continue (no end date)")
            continue
        if vt and vt < vf:
            bad(f"To date {_dd(vt)} is before From date {_dd(vf)}")
            continue
        rmk = (ch.get("remarks") or remarks or "").strip()
        now = vf <= today
        items.append({"i": i, "row": ch.get("row"), "mc": mc, "MC": mc.upper(), "col": col, "new": new,
                      "seen": _norm(ch.get("old")) if "old" in ch else _UNSEEN,
                      "now": now, "from": today if now else vf, "to": vt, "remarks": rmk[:1000],
                      "no_remarks": len(rmk) < 3})          # reported after the other checks
    return items, errors


def _check_periods(conn, items: List[Dict[str, Any]], errors: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Overlap with open periods of the same cell (in the table or in this save);
    a change for good is refused while a period is running on the cell."""
    if not items:
        return items
    cells = sorted({(it["MC"], it["col"]) for it in items})
    open_p: Dict[tuple, List[Dict[str, Any]]] = {}
    if _exists(conn, PERIOD):
        mcs = sorted({c[0] for c in cells})          # upper case; the server compares case-insensitively
        for i in range(0, len(mcs), 500):
            ph, params = _in_list("p", mcs[i:i + 500])
            for p in conn.execute(text(f"""
                    SELECT ID, MAJ_CAT, COLUMN_NAME, STATUS, VALID_FROM, VALID_TO FROM [{PERIOD}] WITH (UPDLOCK)
                    WHERE STATUS IN ('PENDING', 'ACTIVE') AND MAJ_CAT IN ({ph})"""), params).mappings().all():
                open_p.setdefault((str(p["MAJ_CAT"]).upper(), p["COLUMN_NAME"].upper()), []).append(dict(p))
    ok, taken = [], {}
    for it in items:
        key = (it["MC"], it["col"].upper())
        clash = None
        for p in open_p.get(key, []):
            if it["to"] is None and it["now"]:
                if p["STATUS"] == "ACTIVE":
                    clash = (f"a period is running on this cell until {_dd(p['VALID_TO'])} (#{p['ID']}) — "
                             f"end it first, or give this change dates after it")
            elif _overlaps(it["from"], it["to"], p["VALID_FROM"], p["VALID_TO"]):
                clash = (f"overlaps period #{p['ID']} ({_dd(p['VALID_FROM'])} to "
                         f"{_dd(p['VALID_TO']) or 'no end'}, {p['STATUS'].lower()})")
            if clash:
                break
        if not clash and not (it["now"] and it["to"] is None):
            for o in taken.get(key, []):
                if _overlaps(it["from"], it["to"], o["from"], o["to"]):
                    clash = f"overlaps another dated change of this cell in the same save (row {o.get('row') or o['i'] + 1})"
                    break
        if clash:
            errors.append({"index": it["i"], "row": it["row"], "MAJ_CAT": it["mc"], "COLUMN": it["col"],
                           "error": clash, "where": f"{it['mc']} · {it['col']}"})
            continue
        if not (it["now"] and it["to"] is None):
            taken.setdefault(key, []).append(it)
        ok.append(it)
    return ok


def save_changes(engine, changes: List[Dict[str, Any]], remarks: str, user_name: str,
                 full_name: Optional[str] = None, source: str = SRC_PAGE, ref: Optional[str] = None,
                 dry_run: bool = False, approved_by: Optional[str] = None, conn=None) -> Dict[str, Any]:
    """changes: [{maj_cat, column, value, old?, valid_from, valid_to?, no_end?, remarks?, row?}]
    valid_from (today or later) is required, then valid_to or no_end (Continue = no end date);
    old = the value the user saw; remarks per change fall back to the save's remarks.
    dry_run: validate everything (inside the transaction) and write nothing.
    approved_by: who approved it (grid_hierarchy_approval), kept in the history; conn: write in
    the caller's transaction (no dry run)."""
    if not changes:
        raise ValueError("No changes to save.")
    if len(changes) > MAX_CHANGES:
        raise ValueError(f"Too many changes in one save ({len(changes):,}; at most {MAX_CHANGES:,}).")
    source = SRC_UPLOAD if str(source).upper() == SRC_UPLOAD else SRC_PAGE
    today = now_ist().date()
    if conn is not None:
        return _save_conn(conn, changes, remarks, user_name, full_name, source, ref, False, today, approved_by)
    try:
        return _save(engine, changes, remarks, user_name, full_name, source, ref, dry_run, today, approved_by)
    except _DryRun as d:
        return d.result


def _row_error(it: Dict[str, Any], msg: str) -> Dict[str, Any]:
    return {"index": it["i"], "row": it["row"], "MAJ_CAT": it["mc"], "COLUMN": it["col"],
            "where": f"{it['mc']} · {it['col']}", "error": msg}


def _save(engine, changes, remarks, user_name, full_name, source, ref, dry_run, today,
          approved_by=None) -> Dict[str, Any]:
    with engine.begin() as conn:
        return _save_conn(conn, changes, remarks, user_name, full_name, source, ref, dry_run, today, approved_by)


def _save_conn(conn, changes, remarks, user_name, full_name, source, ref, dry_run, today,
               approved_by=None) -> Dict[str, Any]:
    """The save in the caller's transaction (an approval applies its request with its own log rows)."""
    if not _exists(conn, TABLE):
        raise ValueError(f"{TABLE} does not exist.")
    ctx = _context(conn)
    cols, kinds = ctx["cols"], ctx["kinds"]
    items, errors = _validate(conn, ctx, changes, remarks, today)

    # one change per cell for changes made now and for good (the last one wins)
    last_now: Dict[tuple, Dict[str, Any]] = {}
    for it in items:
        if it["now"] and it["to"] is None:
            last_now[(it["MC"], it["col"])] = it
    items = [it for it in items if not (it["now"] and it["to"] is None) or last_now[(it["MC"], it["col"])] is it]

    cur = _lock_rows(conn, ctx, sorted({it["mc"] for it in items}))
    missing = sorted({it["MC"] for it in items if it["MC"] not in cur})
    if missing:
        in_msa = set()
        if _exists(conn, MSA_TABLE):
            names = sorted({it["mc"] for it in items if it["MC"] in set(missing)})
            for i in range(0, len(names), 500):
                ph, params = _in_list("n", names[i:i + 500])
                in_msa |= {str(r[0]).upper() for r in conn.execute(text(
                    f"SELECT DISTINCT MAJ_CAT FROM [{MSA_TABLE}] WITH (NOLOCK) WHERE MAJ_CAT IN ({ph})"),
                    params).fetchall()}
        kept = []
        for it in items:
            if it["MC"] in cur:
                kept.append(it)
            elif it["MC"] not in in_msa:
                errors.append(_row_error(it, f"MAJ_CAT is not in {TABLE} and not in {MSA_TABLE}"))
            elif not (it["now"] and it["to"] is None):
                errors.append(_row_error(it, "MAJ_CAT has no row yet — save it once from today with "
                                             "Continue (no end date), then give it a period"))
            else:
                kept.append(it)
        items = kept
    items = _check_periods(conn, items, errors)
    for it in items:
        if it["no_remarks"]:
            errors.append(_row_error(it, "remarks are required — say why the value is changed"))
    items = [it for it in items if not it["no_remarks"]]
    if errors and not dry_run:
        if source == SRC_UPLOAD:
            raise UploadErrors(errors)
        raise ValueError("; ".join(f"{e['where']}: {e['error']}" for e in errors[:20])
                         + (f" (+{len(errors) - 20} more)" if len(errors) > 20 else ""))

    at = now_ist().replace(microsecond=0)
    change_id = _new_change_id(at)
    conflicts, log, periods_new, noop = [], [], [], 0
    by_mc: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        by_mc.setdefault(it["MC"], []).append(it)
    rows_written = []
    for m, its in by_mc.items():
        is_new = m not in cur
        if is_new:
            base = {c: None for c in cols}
            row = {c: ("1" if kinds[c] == "GRID" and _allowed(c, kinds[c]) else None) for c in cols}
            row[cols[0]] = its[0]["mc"]
        else:
            base = cur[m]
            row = dict(base)
        key = row[cols[0]]
        now_cells = {}
        for it in its:
            was = _norm(base.get(it["col"]))
            if it["now"] and it["seen"] is not _UNSEEN and it["seen"] != was:
                conflicts.append({"MAJ_CAT": key, "COLUMN": it["col"], "YOU_SAW": it["seen"], "NOW": was,
                                  "row": it["row"], "index": it["i"]})
                continue
            if it["now"]:
                if not is_new and was == it["new"]:
                    noop += 1
                    continue
                row[it["col"]] = it["new"]
                now_cells[it["col"]] = it
                if it["to"]:
                    periods_new.append(dict(it, mc=key, status="ACTIVE", old=base.get(it["col"])))
            else:
                periods_new.append(dict(it, mc=key, status="PENDING", old=None))
        _follow(ctx, row, base, is_new)
        changed = [c for c in cols[1:] if _norm(row.get(c)) != _norm(base.get(c))]
        if not changed:
            continue
        rows_written.append((key, row, changed, is_new))
        for c in changed:
            it = now_cells.get(c)
            parent_it = now_cells.get(ctx["merge_cols"].get(c, ""))
            src_it = it or parent_it or its[0]
            log.append({"cid": change_id, "mc": key, "col": c, "old": base.get(c), "new": row.get(c),
                        "act": "INSERT" if is_new else "UPDATE",
                        "src": SRC_FOLLOW if (c in ctx["merge_cols"] and not it and not is_new) else source,
                        "rmk": src_it["remarks"], "by": user_name, "byn": full_name, "at": at,
                        "pf": src_it["from"] if src_it.get("to") else None, "pt": src_it.get("to"),
                        "ref": ref, "apb": approved_by, "_it": src_it})
    if dry_run:
        problems = errors + [{"index": c["index"], "row": c["row"], "MAJ_CAT": c["MAJ_CAT"], "COLUMN": c["COLUMN"],
                              "where": f"{c['MAJ_CAT']} · {c['COLUMN']}",
                              "error": f"changed since the file was read — now {_show(c['NOW'])}"}
                             for c in conflicts]
        if problems:
            raise UploadErrors(problems)
        raise _DryRun({"dry_run": True, "cells": len([e for e in log if e["src"] != SRC_FOLLOW]),
                       "followed": len([e for e in log if e["src"] == SRC_FOLLOW]),
                       "periods_running": sum(1 for p in periods_new if p["status"] == "ACTIVE"),
                       "periods_pending": sum(1 for p in periods_new if p["status"] == "PENDING"),
                       "unchanged": noop})
    if conflicts:
        raise ConflictError(conflicts)
    if not log and not periods_new:
        raise ValueError("Nothing changed — these values are already saved.")

    for key, row, changed, is_new in rows_written:
        _write_row(conn, ctx, key, row, changed, is_new)
    _ensure_tables(conn)
    pid_of: Dict[int, int] = {}
    for p in periods_new:
        pid_of[p["i"]] = conn.execute(text(f"""
            INSERT INTO [{PERIOD}] (CHANGE_ID, MAJ_CAT, COLUMN_NAME, NEW_VALUE, OLD_VALUE, VALID_FROM, VALID_TO,
                                    STATUS, SOURCE, REF, REMARKS, CREATED_BY, CREATED_BY_NAME, CREATED_AT, STARTED_AT)
            OUTPUT INSERTED.ID
            VALUES (:cid, :mc, :col, :new, :old, :vf, :vt, :st, :src, :ref, :rmk, :by, :byn, :at, :sa)"""),
            {"cid": change_id, "mc": p["mc"], "col": p["col"], "new": p["new"], "old": p["old"],
             "vf": p["from"], "vt": p["to"], "st": p["status"], "src": source, "ref": ref,
             "rmk": p["remarks"], "by": user_name, "byn": full_name, "at": at,
             "sa": at if p["status"] == "ACTIVE" else None}).scalar()
    for e in log:
        it = e.pop("_it")
        e["pid"] = pid_of.get(it["i"]) if it.get("to") else None
    _log(conn, log)

    n_follow = sum(1 for e in log if e["src"] == SRC_FOLLOW)
    n_pending = sum(1 for p in periods_new if p["status"] == "PENDING")
    logger.info(f"[grid-hier-report] save {change_id} ({source}{' ' + ref if ref else ''}) by {user_name}: "
            f"{len(log) - n_follow} cell(s) + {n_follow} MERGE follow, "
            f"{len(periods_new) - n_pending} running + {n_pending} pending period(s)")
    return {"change_id": change_id, "majcats": len({e["mc"] for e in log} | {p["mc"] for p in periods_new}),
        "cells": len(log) - n_follow, "followed": n_follow, "inserted": sum(1 for r in rows_written if r[3]),
        "periods_running": len(periods_new) - n_pending, "periods_pending": n_pending,
        "unchanged": noop, "changed_at": _fmt_at(at)}


# ── periods: start, end, cancel ───────────────────────────────────────────

def _period_cell(conn, ctx, p, value, source: str, by: str, byn: Optional[str], remarks: str,
                 at: datetime, change_id: str) -> Optional[str]:
    """Set one period cell (+ MERGE follow) and log it; returns a note when skipped."""
    cur = _lock_rows(conn, ctx, [p["MAJ_CAT"]])
    base = cur.get(str(p["MAJ_CAT"]).upper())
    col = ctx["by_upper"].get(str(p["COLUMN_NAME"]).upper())
    if base is None or col is None:
        return "MAJ_CAT row or column no longer in the table"
    row = dict(base)
    row[col] = value
    _follow(ctx, row, base, False)
    changed = [c for c in ctx["cols"][1:] if _norm(row.get(c)) != _norm(base.get(c))]
    if not changed:
        return None
    key = row[ctx["cols"][0]]
    _write_row(conn, ctx, key, row, changed, False)
    _log(conn, [{"cid": change_id, "mc": key, "col": c, "old": base.get(c), "new": row.get(c), "act": "UPDATE",
                 "src": SRC_FOLLOW if c != col else source, "rmk": remarks[:1000], "by": by, "byn": byn,
                 "at": at, "pid": p["ID"], "pf": p["VALID_FROM"], "pt": p["VALID_TO"], "ref": p.get("REF")}
                for c in changed])
    return None


def _end(conn, ctx, p, at: datetime, change_id: str, by: str, byn: Optional[str], remarks: str) -> str:
    """Put the old value back if the cell still holds the period's value."""
    cur = _lock_rows(conn, ctx, [p["MAJ_CAT"]]).get(str(p["MAJ_CAT"]).upper())
    col = ctx["by_upper"].get(str(p["COLUMN_NAME"]).upper())
    now_v = None if cur is None or col is None else _norm(cur.get(col))
    if cur is not None and col is not None and now_v == _norm(p["OLD_VALUE"]) != _norm(p["NEW_VALUE"]):
        conn.execute(text(f"""UPDATE [{PERIOD}] SET STATUS = 'REVERTED', ENDED_AT = :at, ENDED_BY = :by,
                                    ENDED_BY_NAME = :byn, END_REMARKS = :rmk, NOTE = :n WHERE ID = :id"""),
                     {"at": at, "by": by, "byn": byn, "rmk": remarks[:1000], "id": p["ID"],
                      "n": "the cell was already back to the old value — nothing to change"})
        return "REVERTED"
    if now_v != _norm(p["NEW_VALUE"]):
        conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = 'SKIPPED', ENDED_AT = :at, NOTE = :n WHERE ID = :id"),
                     {"at": at, "id": p["ID"],
                      "n": f"value is {_show(now_v)} now (changed after the period started) — left as it is, "
                           f"{_show(p['OLD_VALUE'])} not put back"})
        return "SKIPPED"
    note = _period_cell(conn, ctx, p, p["OLD_VALUE"], SRC_END, by, byn, remarks, at, change_id)
    conn.execute(text(f"""UPDATE [{PERIOD}] SET STATUS = :st, ENDED_AT = :at, ENDED_BY = :by,
                                ENDED_BY_NAME = :byn, END_REMARKS = :rmk, NOTE = :n WHERE ID = :id"""),
                 {"st": "SKIPPED" if note else "REVERTED", "at": at, "by": by, "byn": byn,
                  "rmk": remarks[:1000], "n": note, "id": p["ID"]})
    return "SKIPPED" if note else "REVERTED"


def run_due_periods(engine) -> Dict[str, int]:
    """Start the periods whose first day has come, end the ones whose last day
    has passed (ends first, so a cell can hand over from one period to the
    next). Safe on several servers at once: due rows are taken WITH (UPDLOCK,
    READPAST), so a row being handled elsewhere is skipped."""
    out = {"started": 0, "reverted": 0, "skipped": 0}
    with engine.connect() as conn:
        if not _exists(conn, PERIOD) or not _exists(conn, TABLE):
            return out
    today = now_ist().date()
    with engine.begin() as conn:
        ends = conn.execute(text(f"""
            SELECT * FROM [{PERIOD}] WITH (UPDLOCK, READPAST)
            WHERE STATUS = 'ACTIVE' AND VALID_TO < :d ORDER BY VALID_TO, ID"""), {"d": today}).mappings().all()
        starts = conn.execute(text(f"""
            SELECT * FROM [{PERIOD}] WITH (UPDLOCK, READPAST)
            WHERE STATUS = 'PENDING' AND VALID_FROM <= :d ORDER BY VALID_FROM, ID"""), {"d": today}).mappings().all()
        if not ends and not starts:
            return out
        ctx = _context(conn)
        at = now_ist().replace(microsecond=0)
        change_id = _new_change_id(at)
        for p in ends:
            st = _end(conn, ctx, p, at, change_id, p["CREATED_BY"], p["CREATED_BY_NAME"],
                      f"Back to the old value — period {_dd(p['VALID_FROM'])} to {_dd(p['VALID_TO'])} is over. "
                      f"{p['REMARKS']}")
            out["reverted" if st == "REVERTED" else "skipped"] += 1
        for p in starts:
            col = ctx["by_upper"].get(str(p["COLUMN_NAME"]).upper())
            row = _lock_rows(conn, ctx, [p["MAJ_CAT"]]).get(str(p["MAJ_CAT"]).upper())
            if row is None or col is None:
                conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = 'SKIPPED', ENDED_AT = :at, NOTE = :n WHERE ID = :id"),
                             {"at": at, "id": p["ID"], "n": "MAJ_CAT row or column no longer in the table"})
                out["skipped"] += 1
                continue
            old = row.get(col)
            # a period still ACTIVE on this cell (its end not reached) — wait
            busy = conn.execute(text(f"""SELECT COUNT(*) FROM [{PERIOD}] WHERE STATUS = 'ACTIVE'
                AND MAJ_CAT = :mc AND COLUMN_NAME = :c AND ID <> :id"""),
                {"mc": p["MAJ_CAT"], "c": p["COLUMN_NAME"], "id": p["ID"]}).scalar()
            if busy:
                continue
            _period_cell(conn, ctx, p, p["NEW_VALUE"], SRC_START, p["CREATED_BY"], p["CREATED_BY_NAME"],
                         f"Period {_dd(p['VALID_FROM'])} to {_dd(p['VALID_TO']) or 'no end'} started. {p['REMARKS']}",
                         at, change_id)
            conn.execute(text(f"UPDATE [{PERIOD}] SET STATUS = :st, OLD_VALUE = :old, STARTED_AT = :at WHERE ID = :id"),
                         {"st": "ACTIVE" if p["VALID_TO"] else "DONE", "old": old, "at": at, "id": p["ID"]})
            out["started"] += 1
    logger.info(f"[grid-hier-report] periods: {out}")
    return out


def end_period(engine, period_id: int, action: str, user_name: str, full_name: Optional[str],
               remarks: str) -> Dict[str, Any]:
    """action 'cancel' (a period not started yet) or 'end' (a running one: old value back now)."""
    remarks = (remarks or "").strip()
    if len(remarks) < 3:
        raise ValueError("Remarks are required.")
    with engine.begin() as conn:
        if not _exists(conn, PERIOD):
            raise ValueError("No periods yet.")
        p = conn.execute(text(f"SELECT * FROM [{PERIOD}] WITH (UPDLOCK) WHERE ID = :id"),
                         {"id": period_id}).mappings().first()
        if not p:
            raise ValueError(f"Period #{period_id} not found.")
        at = now_ist().replace(microsecond=0)
        if action == "cancel":
            if p["STATUS"] != "PENDING":
                raise ValueError(f"Period #{period_id} is {p['STATUS'].lower()} — only a pending one can be cancelled.")
            conn.execute(text(f"""UPDATE [{PERIOD}] SET STATUS = 'CANCELLED', ENDED_AT = :at, ENDED_BY = :by,
                                        ENDED_BY_NAME = :byn, END_REMARKS = :rmk WHERE ID = :id"""),
                         {"at": at, "by": user_name, "byn": full_name, "rmk": remarks[:1000], "id": period_id})
            status = "CANCELLED"
        elif action == "end":
            if p["STATUS"] != "ACTIVE":
                raise ValueError(f"Period #{period_id} is {p['STATUS'].lower()} — only a running one can be ended.")
            status = _end(conn, _context(conn), p, at, _new_change_id(at), user_name, full_name,
                          f"Period ended early: {remarks}")
        else:
            raise ValueError("action must be cancel or end")
    logger.info(f"[grid-hier-report] period #{period_id} {action} by {user_name}: {status}")
    return {"id": period_id, "status": status}


class GridHierarchyScheduler:
    """Starts / ends the dated changes every few minutes (run_due_periods)."""

    def __init__(self, interval_seconds: int = 300) -> None:
        self._interval = interval_seconds
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.last: Dict[str, Any] = {}

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="GridHierarchyPeriods", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def _loop(self) -> None:
        from app.database.session import get_data_engine
        end = time.time() + 15
        while self._running and time.time() < end:
            time.sleep(1)
        while self._running:
            try:
                self.last = {"at": _fmt_at(now_ist()), **run_due_periods(get_data_engine())}
            except Exception as e:
                logger.warning(f"[grid-hier-report] period job failed: {e}")
            try:                                    # Reports › CONT% Plan dated changes, same beat
                from app.services.cont_plan import run_due_periods as cont_due
                self.last["cont_plan"] = cont_due(get_data_engine())
            except Exception as e:
                logger.warning(f"[cont-plan] period job failed: {e}")
            try:                                    # CONT% Plan › Monthly plans: Auto after each new Get Data load + daily
                from app.services.cont_plan_sf import run_due as cont_sf_due
                self.last["cont_plan_sf"] = cont_sf_due(get_data_engine())
            except Exception as e:
                logger.warning(f"[cont-plan-sf] auto job failed: {e}")
            end = time.time() + self._interval
            while self._running and time.time() < end:
                time.sleep(2)


grid_hierarchy_scheduler = GridHierarchyScheduler()


# ── bulk upload ───────────────────────────────────────────────────────────

_ALIASES = {"FROM": "FROM_DATE", "VALID_FROM": "FROM_DATE", "FROM_DT": "FROM_DATE", "START_DATE": "FROM_DATE",
            "TO": "TO_DATE", "VALID_TO": "TO_DATE", "TO_DT": "TO_DATE", "END_DATE": "TO_DATE",
            "NO_END": "CONTINUE", "NO_END_DATE": "CONTINUE", "CONTINUES": "CONTINUE",
            "REMARK": "REMARKS", "COLUMN_NAME": "COLUMN", "NEW_VALUE": "VALUE"}
_INFO_COLS = {"SEG", "DIV", "SUB_DIV", "IN_MSA", "MSA_FNL_Q", "MSA_GEN_ARTS", "GRIDS_ON", "GATE_GRIDS",
              "REQ_REM_100", "REQ_REM_(100%)", "REQ_STORES_SHORT", "STORES_SHORT", "REQ_STORES", "MJ_MBQ", "MJ_STK",
              "RANK_GRIDS", "CAP_GRIDS", "CHANGES", "TIMES_CHANGED", "LAST_CHANGED_AT", "LAST_CHANGED_BY",
              "LAST_CHANGED_(IST)", "GATES_(PRIMARY)", "CAPS", "RANK_(SECONDARY)", "MSA_FNL_Q"}


def upload_template(conn, all_rows: bool = False) -> bytes:
    import io
    import pandas as pd
    data = build_report(conn)
    edit = [c["COLUMN"] for c in data["columns"] if c["EDIT"]]
    rows = [r for r in data["matrix"] if all_rows or (r["IN_MSA"] == "Y" and (r["MSA_FNL_Q"] or 0) > 0)]
    values = pd.DataFrame([{"MAJ_CAT": r["MAJ_CAT"], "SEG": r["SEG"], "DIV": r["DIV"], "SUB_DIV": r["SUB_DIV"],
                            "MSA_FNL_Q": r.get("MSA_FNL_Q"), "REQ_REM_100": r.get("REQ_REM_100"),
                            "STORES_SHORT": r.get("REQ_STORES_SHORT"),
                            **{c: r.get(c) for c in edit}, "FROM_DATE": None, "TO_DATE": None, "CONTINUE": None,
                            "REMARKS": None}
                           for r in rows if not r.get("NOT_IN_TABLE")])
    help_rows = [
        ("How to fill", ""),
        ("Values", f"Change the value in a column ({', '.join(edit)}). Grid columns take 1 or 0, "
                   f"*_APPLICABLE columns take Y or N. Leave the rest as they are — only cells that differ from "
                   f"today's value are uploaded; a blank cell is ignored."),
        ("FROM_DATE", "Required. Today = the change applies now. A later date = it waits and applies on that "
                      "day. A date before today is refused."),
        ("TO_DATE", "Required unless CONTINUE = Y. Last day of the new value; the day after, the old value is "
                    "put back automatically (unless someone changed the cell meanwhile)."),
        ("CONTINUE", "Y = no end date: the change stays until someone changes it (needs the 'Continue (no end "
                     "date)' right). Leave blank when you give a TO_DATE — fill one of the two, not both."),
        ("REMARKS", "Why the row is changed. Rows without remarks take the remarks you type on the upload "
                    "screen; one of the two is required."),
        ("Dates", "dd-mm-yyyy (or an Excel date). The dates and CONTINUE apply to every changed cell of the row."),
        ("Not uploaded", f"SEG, DIV, SUB_DIV, MSA_FNL_Q, REQ_REM_100 and STORES_SHORT are for reference; MERGE_ "
                         f"columns follow their parent column and are not in the template."),
        ("REQ_REM_100", "What the stores still need at 100% MBQ: Σ over stores of MAX(MBQ − store stock, 0) from "
                        "the MJ grid; store stock includes pending allocation (approved runs)."),
        ("One cell per row", "Long format also works: columns MAJ_CAT, COLUMN, VALUE, FROM_DATE, TO_DATE, "
                             "CONTINUE, REMARKS."),
    ]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        values.to_excel(xw, sheet_name="Values", index=False)
        pd.DataFrame(help_rows, columns=["Item", "How"]).to_excel(xw, sheet_name="How to fill", index=False)
    return buf.getvalue()


def parse_upload(engine, file_bytes: bytes, filename: str, remarks: str, user_name: str,
                 full_name: Optional[str], can_continue: bool = True, can_to: bool = True) -> Dict[str, Any]:
    """Read the file into changes (only cells that differ from today's value)
    and check them as a save would (dry run). Returns the changes, the problems
    by row, and counts; the page then saves the changes as they are.
    can_continue / can_to = the user's rights (Continue = EDIT, a To date = CREATE):
    rows the role can't save are listed as problems instead of failing the save."""
    import io
    import pandas as pd
    name = (filename or "").lower()
    try:
        if name.endswith((".xlsx", ".xlsm", ".xls")):
            xl = pd.ExcelFile(io.BytesIO(file_bytes))
            sheet = "Values" if "Values" in xl.sheet_names else xl.sheet_names[0]
            df = xl.parse(sheet, dtype=object)
        elif name.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(file_bytes), dtype=str, keep_default_na=False, encoding="utf-8-sig")
        else:
            raise ValueError("Upload an .xlsx or .csv file.")
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Could not read the file: {e}")
    df.columns = [_ALIASES.get(h, h) for h in
                  (str(c).strip().upper().replace(" ", "_") for c in df.columns)]
    if "MAJ_CAT" not in df.columns:
        raise ValueError("The file has no MAJ_CAT column.")

    with engine.connect() as conn:
        if not _exists(conn, TABLE):
            raise ValueError(f"{TABLE} does not exist.")
        ctx = _context(conn)
        rows = conn.execute(text(f"SELECT {ctx['col_list']} FROM [{TABLE}] WITH (NOLOCK)")).fetchall()
    cur = {str(r[0]).strip().upper(): dict(zip(ctx["cols"], r)) for r in rows}
    by_upper, kinds = ctx["by_upper"], ctx["kinds"]
    long_fmt = "COLUMN" in df.columns and "VALUE" in df.columns

    changes, errors, unchanged, ignored = [], [], 0, set()
    def cell(v):
        if v is None or (isinstance(v, float) and v != v):
            return None
        s = str(v).strip()
        if s.endswith(".0") and s[:-2].isdigit():
            s = s[:-2]
        return s or None

    for idx, rec in df.iterrows():
        rown = int(idx) + 2
        mc = cell(rec.get("MAJ_CAT"))
        if not mc:
            continue
        base = cur.get(mc.upper())
        rmk = cell(rec.get("REMARKS"))
        vf, vt, ne = rec.get("FROM_DATE"), rec.get("TO_DATE"), cell(rec.get("CONTINUE"))
        pairs = []
        if long_fmt:
            pairs = [(cell(rec.get("COLUMN")), cell(rec.get("VALUE")))]
        else:
            for h in df.columns:
                if h in ("MAJ_CAT", "FROM_DATE", "TO_DATE", "CONTINUE", "REMARKS"):
                    continue
                if h not in by_upper:
                    if h not in _INFO_COLS and not h.startswith("UNNAMED"):
                        ignored.add(h)
                    continue
                pairs.append((h, cell(rec.get(h))))
        for h, v in pairs:
            if not h:
                continue
            col = by_upper.get(h.upper())
            if col is None:
                errors.append({"row": rown, "MAJ_CAT": mc, "COLUMN": h, "error": "no such column in the table"})
                continue
            if v is None:
                continue                                    # blank = no change
            if _allowed(col, kinds[col]) is None:
                if base is not None and _norm(v) != _norm(base.get(col)) and col != ctx["cols"][0]:
                    errors.append({"row": rown, "MAJ_CAT": mc, "COLUMN": col,
                                   "error": f"{col} follows {ctx['merge_cols'].get(col, 'its parent')} — change that column instead"})
                continue
            old = None if base is None else base.get(col)
            if base is not None and _norm(v) == _norm(old):
                unchanged += 1                              # same as today's value — not a change
                continue
            changes.append({"row": rown, "maj_cat": base[ctx["cols"][0]] if base else mc, "column": col,
                            "value": v.upper(), "old": old, "valid_from": vf, "valid_to": vt, "no_end": ne,
                            "remarks": rmk})

    # normalise the dates and CONTINUE for the page; their errors are reported by the check below
    for ch in changes:
        for k in ("valid_from", "valid_to"):
            try:
                ch[k] = _fmt_d(_date(ch[k]))
            except ValueError:
                ch[k] = cell(ch[k])
        try:
            ch["no_end"] = _yes(ch["no_end"])
        except ValueError:
            pass
    # the same checks as a save (dates, overlaps, values, conflicts), nothing written;
    # remarks are checked when the upload is saved (rows without REMARKS take the screen's)
    summary, check_errors = {}, []
    if changes:
        try:
            summary = save_changes(engine, changes, remarks or "(preview)", user_name, full_name,
                                   source=SRC_UPLOAD, ref=filename, dry_run=True)
        except UploadErrors as e:
            check_errors = e.errors
    bad = {e["index"] for e in check_errors if e.get("index") is not None}
    ok_changes = []
    for i, c in enumerate(changes):
        if i in bad:
            continue
        why = ("CONTINUE (no end date) is not in your role — give a TO_DATE" if c.get("no_end") and not can_continue
               else "a TO_DATE (From–To change) is not in your role — use CONTINUE = Y" if c.get("valid_to") and not can_to
               else None)
        if why:
            errors.append({"row": c.get("row"), "MAJ_CAT": c.get("maj_cat"), "COLUMN": c.get("column"), "error": why})
        else:
            ok_changes.append(c)
    errors += [{k: e.get(k) for k in ("row", "MAJ_CAT", "COLUMN", "error")} for e in check_errors]
    errors.sort(key=lambda e: (e.get("row") or 0))
    today_s = _fmt_d(now_ist().date())
    return {"file": filename, "format": "long" if long_fmt else "wide", "rows_read": int(len(df)),
            "changes": ok_changes, "errors": errors, "unchanged": unchanged,
            "ignored_columns": sorted(ignored), "summary": summary,
            "now": sum(1 for c in ok_changes if c.get("valid_from") and c["valid_from"] <= today_s),
            "later": sum(1 for c in ok_changes if c.get("valid_from") and c["valid_from"] > today_s),
            "with_to": sum(1 for c in ok_changes if c.get("valid_to")),
            "continue": sum(1 for c in ok_changes if c.get("no_end")),
            "need_remarks": sum(1 for c in ok_changes if not c.get("remarks"))}
