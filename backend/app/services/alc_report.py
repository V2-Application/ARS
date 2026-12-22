"""
Reports › ALC Report — the "MR-ST-MJ-ALC-GAP-REPORT" Excel workbook (\\file\\…\\01-ALC MRST\\00-ST-MJ\\<MON-YY>\\<DD>)
as a live page: the same sheets (DASHBOARD, DIV-SUMMARY, 01-ST-ONE-LINER, 02-ST-MJ, 03-CO-MJ, 04-CO-ART,
GEN-CLR, VAR-MSA), the same column groups and the same formulas (row 14 of each sheet), worked out from the
ARS tables of the latest approved Listing & Alloc run instead of pasted files.

Sources (all read-only):
  02-ST-MJ          dbo.ALLRDC_usp_ars_grid_report @GridTable='ARS_GRID_MJ' — the file the Excel macro pastes
                    ("ARS_GRID_MJ", Report Generation) — + masters below; the Excel's DRAG formulas in Python.
  GEN-CLR / VAR-MSA dbo.ALLRDC_usp_ars_msa_master @Level='GEN_CLR,DETAIL' (the "MSA_OP_CL" files).
  masters           MASTER_ALC_GND (BGT GND / BGT DISP-Q), VW_MASTER_STORE (op date, zone, region, installed
                    fixtures ST_FIX), ARS_STORE_BDC_SCHEDULE (store scheduled on the run day, days a week),
                    Master_SZ_APPLICABLE (MJ-SZ applicable), ARS_MSA_GEN_ART (vendor, description, MRP …).
  01-ST-ONE-LINER, 03-CO-MJ, 04-CO-ART, DIV-SUMMARY, DASHBOARD = sums / counts of the sheets above, as the
  Excel's SUMIFS / COUNTIFS / MAXIFS.

Stock SLOC columns (0001, 0002, 0004, 0099, HUB_INTRA, HUB_PRD_Q, STO_PENDING, V06/V07, every <RDC>_PTL_*
…) are not columns: they are read from the grid as they come (a new SLOC in the grid shows by itself) and
shown in the hover of STK_TTL (user, 2026-11-17: "remove stock SLOC and show in hover in STK_TTL, same
thing if required with others"). Likewise the per-RDC splits (DH24 / DW01 …) of ALC-Q, hold and MSA are
in the hover of their total.

Built once per run in a background thread (the two procedures take a few minutes on 258k store × MAJ_CAT
rows), kept in memory and on disk (backend/cache/alc_report) so a restarted server answers at once; a new
approved run (or Rebuild) builds again. The approve hook in listing.py starts the build.

Columns of the Excel with no source in ARS (Puja stores / Puja MJ, 0001 aging buckets, PROC / UN-PROC GRT
DC stock, article sales and aging of 04-CO-ART, MJ status ACT / IN from the broader menu) are listed in
MISSING and on the page; MJ STAT = ACT when the store × MAJ_CAT is in the grid (LISTING = 1).
"""
from __future__ import annotations

import gzip
import os
import pickle
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.database.session import get_data_engine

GRID_TABLE = "ARS_GRID_MJ"
GRID_PROC = "dbo.ALLRDC_usp_ars_grid_report"
MSA_PROC = "dbo.ALLRDC_usp_ars_msa_master"
CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "alc_report"
CACHE_FILE = CACHE_DIR / "alc_report.pkl.gz"
STALE_BUILD_SEC = 3 * 3600          # a build "running" longer than this is taken as dead
CHECK_EVERY_SEC = 60                # how often a page read looks for a newer run

# ── column words (as in the workbook, row 7 + 8) ──────────────────────────────
# grid columns that are not stock (everything else numeric in the grid is a stock part of STK_TTL)
NON_STOCK = {"WERKS", "MAJ_CAT", "LISTING", "DISP_Q", "ACS_D", "ALC_D", "SAL_PD", "DISP_GR_DGR",
             "LW_ACT_SL_GR_DGR", "BGT_SL_GR_DGR", "CONT", "MBQ", "OPT_CNT", "STR", "STK_TTL"}
STOCK_WORDS = {"HUB_INTRA": "HUB INTRA-Q", "HUB_PRD_Q": "PRD-Q (HUB)", "PEND_ALC": "PND-DO INCL CURRENT ALC",
               "STO_PENDING": "PICK-PND-Q (STO)", "0099": "0099 IN-TRANSIT (INTRA-Q)"}
GAP_WORDS = {"GAP", "ALC NOT DONE", "EXCESS ALC", "MSA STK AVAILABLE VS STORE SHORT (ST_MAJ)", "LOW-FR%",
             "HIGH-FR%", "INSTALLED/ALC-FIX-NOT-GIVEN", "ZERO ALLOC", "SHORT DUE TO MSA", "LOW MSA",
             "OPTION SHORT", "MANUAL REVIEW", "BGT DISP IS ZERO", "MANUAL ALC", "IN-ACT-NO ALC"}

MISSING = [
    ("02-ST-MJ", "PUJA ST / PUJA MJ", "Puja store and MAJ_CAT lists (Excel DATA sheet) are not in ARS"),
    ("02-ST-MJ", "ALC FREQ", "shown as SCHLD DAYS/WK = days a week in ARS_STORE_BDC_SCHEDULE"),
    ("02-ST-MJ", "ALC GND", "ARS keeps one GND per store × MAJ_CAT (MASTER_ALC_GND) — shown as BGT GND"),
    ("02-ST-MJ", "MJ STAT (ACT / IN / T-ACT)", "broader-menu status is not in ARS — ACT when the store × MAJ_CAT is in the grid"),
    ("02-ST-MJ", "0001 AGING-STK-QTY (0-90 … 360+)", "the TTL-SCM aging file is not in ARS"),
    ("02-ST-MJ / 03-CO-MJ", "PROC GRT-Q / UN-PROC GRT (0032)", "DC GRT bin stock by SLOC is not in ARS"),
    ("02-ST-MJ", "TEMP ALC FOR CROSS", "a manual column — 0"),
    ("04-CO-ART", "sales (TD / MTD / L-7D / L-30D), aging days, store and DC stock by SLOC",
     "article sales, aging and DC SLOC stock are not in ARS — the aging / dispatch gaps that need them are left out"),
]


# ═══════════════════════════════════════════════════════════════════════════════
# reading
# ═══════════════════════════════════════════════════════════════════════════════
def _engine():
    return get_data_engine()


def latest_run(conn) -> Dict[str, Any]:
    """The latest Listing & Alloc run the procedures read (MAX SESSION_ID of the listing history)."""
    r = conn.execute(text(
        "SELECT TOP 1 SESSION_ID, MAX(APPROVED_AT) OVER () AS AP FROM ARS_LISTING_WORKING_HISTORY WITH (NOLOCK) "
        "WHERE SESSION_ID = (SELECT MAX(SESSION_ID) FROM ARS_LISTING_WORKING_HISTORY WITH (NOLOCK))")).first()
    if not r:
        return {"session_id": None, "approved_at": None}
    return {"session_id": str(r[0]), "approved_at": r[1]}


def _proc(sql: str) -> List[pd.DataFrame]:
    """Every result set of a procedure call, as DataFrames (Decimal → float)."""
    raw = _engine().raw_connection()
    out: List[pd.DataFrame] = []
    try:
        cur = raw.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SET NOCOUNT ON; " + sql)
        while True:
            if cur.description is not None:
                cols = [d[0] for d in cur.description]
                df = pd.DataFrame.from_records(cur.fetchall(), columns=cols)
                out.append(_floats(df))
            if not cur.nextset():
                break
    finally:
        raw.close()
    return out


def _floats(df: pd.DataFrame) -> pd.DataFrame:
    for c in df.columns:
        if df[c].dtype == object:
            s = df[c].dropna()
            if len(s) and all(isinstance(v, (int, float, np.number)) or type(v).__name__ == "Decimal" for v in s.head(50)):
                df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _read(conn, sql: str) -> Optional[pd.DataFrame]:
    """A small master read; None when the table / view is not there (the column then stays blank)."""
    try:
        r = conn.execute(text(sql))
        return _floats(pd.DataFrame(r.fetchall(), columns=list(r.keys())))
    except Exception as e:      # a master missing never stops the report
        logger.warning(f"[alc-report] master read failed: {e}")
        return None


def grid_columns(conn) -> List[str]:
    r = conn.execute(text("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t "
                          "ORDER BY ORDINAL_POSITION"), {"t": GRID_TABLE})
    return [x[0] for x in r]


def masters(conn) -> Dict[str, Optional[pd.DataFrame]]:
    return {
        "gnd": _read(conn, "SELECT ST_CD AS WERKS, MAJ_CAT, SUM(CAST(BGT_GND AS FLOAT)) AS BGT_GND, "
                           "SUM(CAST(BGT_DISP_Q AS FLOAT)) AS BGT_DISP FROM MASTER_ALC_GND WITH (NOLOCK) "
                           "GROUP BY ST_CD, MAJ_CAT"),
        "store": _read(conn, "SELECT ST_CD AS WERKS, MAX(OP_DT) AS OP_DT, MAX(ZONE) AS ZONE, MAX(REG) AS REG, "
                             "MAX(CAST(ST_FIX AS FLOAT)) AS ST_FIX FROM VW_MASTER_STORE WITH (NOLOCK) GROUP BY ST_CD"),
        "sched": _read(conn, "SELECT ST_CD AS WERKS, MON, TUE, WED, THU, FRI, SAT, IS_ACTIVE "
                             "FROM ARS_STORE_BDC_SCHEDULE WITH (NOLOCK)"),
        "szapp": _read(conn, "SELECT MAJ_CAT, MAX(SZ_APPLICABLE) AS SZ_APPLICABLE FROM Master_SZ_APPLICABLE WITH (NOLOCK) "
                             "GROUP BY MAJ_CAT"),
        "art": _read(conn, "SELECT MAJ_CAT, CAST(GEN_ART_NUMBER AS NVARCHAR(50)) AS GEN_ART_NUMBER, CLR, "
                           "MAX(M_VND_CD) AS M_VND_CD, MAX(M_VND_NM) AS M_VND_NM, MAX(GEN_ART_DESC) AS GEN_ART_DESC, "
                           "MAX(CAST(MRP AS FLOAT)) AS MRP, MAX(RNG_SEG) AS RNG_SEG, MAX(FAB) AS FAB, MAX(SSN) AS SSN "
                           "FROM ARS_MSA_GEN_ART WITH (NOLOCK) GROUP BY MAJ_CAT, GEN_ART_NUMBER, CLR"),
    }


# ═══════════════════════════════════════════════════════════════════════════════
# small helpers
# ═══════════════════════════════════════════════════════════════════════════════
def _n(df: pd.DataFrame, c: str) -> pd.Series:
    """A numeric column, 0 where missing / blank (the Excel's empty cell)."""
    if c not in df.columns:
        return pd.Series(0.0, index=df.index)
    return pd.to_numeric(df[c], errors="coerce").fillna(0.0).astype(float)


def _div(a, b) -> pd.Series:
    """IFERROR(a / b, 0)."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(b != 0, a / np.where(b == 0, 1, b), 0.0)
    return r


def _rdcs(cols: List[str], suffix: str) -> List[str]:
    """RDC codes that have a <RDC><suffix> column (DH24, DW01 …), in column order."""
    out = []
    for c in cols:
        m = re.match(r"^([A-Z]{2}\d{2})" + re.escape(suffix) + r"$", c)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def stock_parts(grid_cols: List[str], present: List[str]) -> List[str]:
    """The grid's stock columns (parts of STK_TTL): every grid column but the known non-stock ones and sales."""
    return [c for c in grid_cols if c in present and c not in NON_STOCK and "SALE" not in c.upper()]


def stock_word(c: str) -> str:
    if c in STOCK_WORDS:
        return STOCK_WORDS[c]
    if re.fullmatch(r"\d{4}", c):
        return f"{c} ACT STK"
    if c.startswith("ST_STK_"):
        return c.replace("ST_STK_", "").replace("_QTY", "") + " (ST STK)"
    return c


def store_slocs(parts: List[str]) -> List[str]:
    """Store SLOC stock (the Excel's 0001+0002+0004+0006+0017): four-digit SLOCs but 0099 (in transit)."""
    return [c for c in parts if re.fullmatch(r"\d{4}", c) and c != "0099"]


# ═══════════════════════════════════════════════════════════════════════════════
# 02-ST-MJ
# ═══════════════════════════════════════════════════════════════════════════════
WEEKDAY = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def build_st_mj(g: pd.DataFrame, gcols: List[str], m: Dict[str, Optional[pd.DataFrame]],
                run_day: Optional[str]) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    df = g.copy()
    df["WERKS"] = df["WERKS"].astype(str).str.strip().str.upper()
    df["MAJ_CAT"] = df["MAJ_CAT"].astype(str).str.strip().str.upper()
    parts = stock_parts(gcols, list(df.columns))
    for c in parts:
        df[c] = _n(df, c)

    # masters
    if m.get("gnd") is not None and len(m["gnd"]):
        gnd = m["gnd"].copy()
        gnd["WERKS"] = gnd["WERKS"].astype(str).str.strip().str.upper()
        gnd["MAJ_CAT"] = gnd["MAJ_CAT"].astype(str).str.strip().str.upper()
        df = df.merge(gnd, on=["WERKS", "MAJ_CAT"], how="left")
    st = m.get("store")
    if st is not None and len(st):
        st = st.copy()
        st["WERKS"] = st["WERKS"].astype(str).str.strip().str.upper()
        df = df.merge(st[["WERKS", "ZONE", "REG"]], on="WERKS", how="left")
    sch = m.get("sched")
    sched_map, days_map = {}, {}
    if sch is not None and len(sch):
        for _, r in sch.iterrows():
            w = str(r["WERKS"]).strip().upper()
            act = r.get("IS_ACTIVE")
            on = [d for d in WEEKDAY[:6] if _truthy(r.get(d))] if (act is None or _truthy(act)) else []
            days_map[w] = len(on)
            sched_map[w] = "Y" if run_day and run_day in on else ""
    df["SCHLD"] = df["WERKS"].map(sched_map).fillna("")
    df["SCH_DAYS"] = df["WERKS"].map(days_map)
    df["MJ_STAT"] = np.where(_n(df, "LISTING") > 0, "ACT", "IN")

    n = lambda c: _n(df, c)                                           # noqa: E731
    df["BGT_GND"] = n("BGT_GND")
    df["BGT_DISP"] = n("BGT_DISP")
    df["L7D_SALE"] = n("L-7 DAYS SALE-Q")
    df["L30D_SALE"] = n("LAST 30-DAYS_SALE_Q")
    df["L7D_PD"] = df["L7D_SALE"] / 7.0                                # =IFERROR(W/7,0)
    stk, alc, mbq, disp = n("STK_TTL"), n("ALC_Q"), n("MBQ"), n("DISP_Q")
    df["STK_TTL"] = stk
    parts_sum = df[parts].sum(axis=1) if parts else 0.0
    df["STK_OTHER"] = (stk - parts_sum).round(4)                       # STK_TTL not split by the grid's columns
    df["BGT_MBQ"] = np.round(df["BGT_DISP"] + n("SAL_PD") * n("ALC_D") * (df["BGT_DISP"] > 0), 0)   # BV
    df["STK_BEF"] = np.maximum(stk - alc, 0)                           # BZ =MAX(BN-CG,0)-BK (TEMP = 0)
    df["FR_BEF"] = _div(df["STK_BEF"], mbq)                            # CA
    df["REQ_BEF"] = np.maximum(mbq - df["STK_BEF"], 0)                 # CB
    df["STK_AFT"] = df["STK_BEF"] + alc                                # CH
    df["FR_AFT"] = _div(df["STK_AFT"], mbq)                            # DA
    slocs = store_slocs(parts)
    df["ST_SLOC_STK"] = df[slocs].sum(axis=1) if slocs else 0.0
    df["FR_WO_INTRA"] = _div(df["ST_SLOC_STK"], mbq)                   # DB
    df["STK_WO_ART_EXC"] = df["STK_AFT"] - n("ART_EXCESS_QTY")          # DC
    df["STK_WO_EXC"] = np.minimum(df["STK_AFT"], mbq)                  # DD
    df["SHORT_MBQ"] = np.maximum(mbq - df["STK_AFT"], 0)               # DF
    df["SHORT_BGT"] = np.maximum(df["BGT_MBQ"] - df["STK_AFT"], 0)     # DG
    df["EXCESS_Q"] = np.maximum(df["STK_AFT"] - mbq * 1.1, 0)          # DH
    df["EXCESS_ALC"] = np.minimum(df["EXCESS_Q"], alc)                 # DI
    df["BGT_OPT_CNT"] = np.round(_div(disp, n("ACS_D")), 0)            # DL =ROUND(BQ/V,0)
    df["SHORT_OPT"] = np.round(_div(df["SHORT_MBQ"], n("MJ_PER_OPT_MBQ")), 0)   # DR
    cnt_cols = [c for c in df.columns if c.startswith("CNT_")]
    df["TTL_ACT_OPT"] = df[cnt_cols].apply(pd.to_numeric, errors="coerce").fillna(0).sum(axis=1) if cnt_cols else 0.0

    # MSA of the MAJ_CAT over every store (SUMIFS(…, J:J, J14)): hold of the MAJ_CAT, all stores
    mj = df.groupby("MAJ_CAT")
    df["MJ_HOLD_OP"] = mj["HOLD_OPEN_REM"].transform("sum") if "HOLD_OPEN_REM" in df else 0.0      # EJ
    df["MJ_HOLD_ALC"] = mj["HOLD_ALC_Q"].transform("sum") if "HOLD_ALC_Q" in df else 0.0           # EK
    df["MJ_HOLD_CL"] = mj["HOLD_CLOSE_REM"].transform("sum") if "HOLD_CLOSE_REM" in df else 0.0     # ET
    rem = n("MSA_CL_Q")

    # GAPS (FB … FK)
    act = df["MJ_STAT"].isin(["ACT", "T-ACT"])
    old_upc = df["ST_STATUS"].astype(str).str.upper().isin(["OLD", "UPC"])
    not_done = (disp > 0) & (alc == 0) & (rem > 50) & (df["SHORT_MBQ"] > 0)
    df["G_ALC_CHECK"] = np.where(~act, "IN-ACT-NO ALC", np.where(old_upc, np.where(not_done, "ALC NOT DONE", "ALC DONE"), ""))
    df["G_EXC_ALC"] = np.where((df["FR_BEF"] > 1.1) & (alc > 0), "EXCESS ALC", "OKAY")
    df["G_MSA_SHORT"] = np.where((rem > 0) & (df["SHORT_MBQ"] > 0), "MSA STK AVAILABLE VS STORE SHORT (ST_MAJ)", "OKAY")
    df["G_DISP0_ALC"] = np.where((disp == 0) & (alc > 0), "GAP", "OKAY")
    df["G_DISP_NOALC"] = np.where((disp > 0) & (alc == 0) & (df["FR_BEF"] < 0.95) & (rem > 50), "GAP", "OKAY")
    df["HOLD_CHECK"] = (n("HOLD_OPEN_REM") - n("ALC_FROM_HOLD_Q") + n("HOLD_ALC_Q")) - n("HOLD_CLOSE_REM")   # FH
    df["MBQ_GAP"] = np.round(disp + n("SAL_PD") * n("ALC_D"), 0) * (disp != 0) - mbq                       # FI
    df["ART_EXC_CONT"] = _div(n("ART_EXCESS_QTY"), mbq)                                                    # FJ
    acs = n("ACS_D")
    df["G_DISP_GAP"] = np.where((acs > 0) & (disp > 0) & (disp < acs), "GAP", "")                          # FK
    meta = {"parts": parts, "slocs": slocs, "cnt": cnt_cols,
            "alcq": [c for c in df.columns if c.startswith("ALCQ_")],
            "rdc_alc": _rdcs(list(df.columns), "_ALC_Q"), "rdc_msa": _rdcs(list(df.columns), "_MSA_OP_Q"),
            "rdc_hold": _rdcs(list(df.columns), "_HOLD_CLOSE_REM")}
    return df, meta


def _truthy(v) -> bool:
    if v is None:
        return False
    if isinstance(v, (int, float, np.number)):
        return float(v) != 0
    return str(v).strip().upper() in ("1", "Y", "YES", "TRUE", "T")


# ═══════════════════════════════════════════════════════════════════════════════
# 01-ST-ONE-LINER, 03-CO-MJ, DIV-SUMMARY (sums of ST-MJ — worked out per request, so a data scope splits them)
# ═══════════════════════════════════════════════════════════════════════════════
SUM_COLS = ["BGT_GND", "L7D_SALE", "L7D_PD", "SAL_PD", "STK_TTL", "STK_OTHER", "BGT_DISP", "DISP_Q", "BGT_MBQ",
            "MBQ", "STR", "ART_EXCESS_QTY", "STK_BEF", "REQ_BEF", "ALC_Q", "STK_AFT", "HOLD_OPEN_REM",
            "ALC_FROM_HOLD_Q", "HOLD_CONSUMED_TODAY", "HOLD_ALC_Q", "HOLD_ADDED_TODAY", "HOLD_CLOSE_REM",
            "ST_SLOC_STK", "STK_WO_ART_EXC", "STK_WO_EXC", "SHORT_MBQ", "SHORT_BGT", "EXCESS_Q", "EXCESS_ALC",
            "BGT_OPT_CNT", "TTL_ACT_OPT", "SHORT_OPT", "PEND_ALC"]


def _rdc_cols(df: pd.DataFrame, meta: Dict[str, Any]) -> List[str]:
    out = []
    for r in meta["rdc_alc"]:
        out.append(f"{r}_ALC_Q")
    for r in meta["rdc_hold"]:
        out += [f"{r}_HOLD_OPEN_REM", f"{r}_HOLD_CONSUMED_TODAY", f"{r}_HOLD_ADDED_TODAY", f"{r}_HOLD_CLOSE_REM"]
    return [c for c in out if c in df.columns]


def build_st(stmj: pd.DataFrame, meta: Dict[str, Any], m: Dict[str, Optional[pd.DataFrame]]) -> pd.DataFrame:
    """01-ST-ONE-LINER: one row per store (SUMIFS over 02-ST-MJ on ST-CD)."""
    if stmj.empty:
        return pd.DataFrame()
    cols = [c for c in SUM_COLS + meta["parts"] + meta["cnt"] + meta["alcq"] + _rdc_cols(stmj, meta) if c in stmj.columns]
    cols = list(dict.fromkeys(cols))
    g = stmj.groupby("WERKS", sort=False)
    st = g[cols].sum()
    first = g[["STORE_NAME", "ST_STATUS", "RDC", "HUB", "SCHLD", "SCH_DAYS"] + [c for c in ("ZONE", "REG") if c in stmj]].first()
    st = first.join(st)
    st["ALC_D"] = g["ALC_D"].max() if "ALC_D" in stmj else 0
    low = (stmj["FR_AFT"] < 0.8) & (stmj["MJ_STAT"] != "IN") & (_n(stmj, "DISP_Q") > 0)
    high = (stmj["FR_AFT"] > 1.2) & (stmj["MJ_STAT"] != "IN") & (_n(stmj, "DISP_Q") > 0)
    st["LOW_FR_MJ"] = low.groupby(stmj["WERKS"]).sum()
    st["HIGH_FR_MJ"] = high.groupby(stmj["WERKS"]).sum()
    st = st.reset_index()
    sm = m.get("store")
    if sm is not None and len(sm):
        sm = sm.copy()
        sm["WERKS"] = sm["WERKS"].astype(str).str.strip().str.upper()
        st = st.merge(sm[["WERKS", "OP_DT", "ST_FIX"]], on="WERKS", how="left")
    else:
        st["OP_DT"], st["ST_FIX"] = None, np.nan
    inst = pd.to_numeric(st["ST_FIX"], errors="coerce").fillna(0)
    st["INSTALL_GND"] = inst
    gnd = _n(st, "BGT_GND")
    na = (inst == 0) | (gnd == 0)
    st["INT_VS_GND"] = np.where(na, np.nan, inst - gnd)                                       # U
    st["FR_BEF"] = _div(st["STK_BEF"], st["MBQ"])
    st["FR_AFT"] = _div(st["STK_AFT"], st["MBQ"])                                             # CX
    st["FR_WO_INTRA"] = _div(st["ST_SLOC_STK"], st["MBQ"])                                    # CY
    st["FR_WO_EXC"] = _div(st["STK_WO_EXC"], st["MBQ"])                                       # DB
    diff = st["INT_VS_GND"]
    st["G_INT_GND"] = np.where(na, "INSTALLED/ALC-FIX-NOT-GIVEN", np.where((diff > 5) | (diff < -5), "GAP", "OK"))   # EK
    stat = st["ST_STATUS"].astype(str).str.upper()
    fr = st["FR_AFT"]
    band = np.where(fr < 0.9, "LOW-FR%", np.where(fr > 1.1, "HIGH-FR%", "OK"))
    st["G_UPC_FR"] = np.where(stat == "UPC", band, "NA")                                       # EL
    st["G_OLD_FR"] = np.where(stat == "OLD", band, "NA")                                       # EM
    st["G_DISP0_ALC"] = np.where((st["DISP_Q"] == 0) & (st["ALC_Q"] > 0), "GAP", "OKAY")       # EN
    st["G_DISP_NOALC"] = np.where((st["DISP_Q"] > 0) & (st["ALC_Q"] == 0), "GAP", "OKAY")      # EO
    return st


def build_co_mj(stmj: pd.DataFrame, meta: Dict[str, Any], gen: pd.DataFrame, var: pd.DataFrame,
                m: Dict[str, Optional[pd.DataFrame]]) -> pd.DataFrame:
    """03-CO-MJ: one row per MAJ_CAT (SUMIFS over 02-ST-MJ on MJ; MSA from GEN-CLR / VAR-MSA by RDC)."""
    if stmj.empty:
        return pd.DataFrame()
    cols = [c for c in SUM_COLS + meta["parts"] + meta["cnt"] + meta["alcq"] + _rdc_cols(stmj, meta) if c in stmj.columns]
    cols = list(dict.fromkeys(cols))
    g = stmj.groupby("MAJ_CAT", sort=False)
    co = g[["SEG", "DIV", "SUB_DIV", "SSN", "MJ_STAT"]].first().join(g[cols].sum())
    sch = stmj["SCHLD"] == "Y"
    short, stat = stmj["SHORT_MBQ"], stmj["ST_STATUS"].astype(str).str.upper()
    by = stmj["MAJ_CAT"]
    co["SCHLD_SHORT"] = short.where(sch, 0).groupby(by).sum()                                 # BS / BT
    co["OLD_SHORT"] = short.where(sch & (stat == "OLD"), 0).groupby(by).sum()                  # BV
    co["OLD_SHORT_ST"] = ((short > 50) & sch & (stat == "OLD")).groupby(by).sum()              # BW
    co["UPC_SHORT"] = short.where(sch & (stat == "UPC"), 0).groupby(by).sum()                  # BX
    co["UPC_SHORT_ST"] = ((short > 50) & sch & (stat == "UPC")).groupby(by).sum()              # BY
    co["SHORT100_ST"] = ((short > 100) & sch).groupby(by).sum()                                # BZ
    co["MAX_BGT_OPT"] = g["BGT_OPT_CNT"].max()                                                # CD
    co["MAX_SHORT_OPT"] = g["SHORT_OPT"].max()                                                # CJ
    co["OPT_SH_ST"] = (stmj["SHORT_OPT"] > 0).groupby(by).sum()                               # CM
    co["ST_CNT"] = g.size()
    co = co.reset_index()
    if m.get("szapp") is not None and len(m["szapp"]):
        sz = m["szapp"].copy()
        sz["MAJ_CAT"] = sz["MAJ_CAT"].astype(str).str.strip().str.upper()
        co = co.merge(sz, on="MAJ_CAT", how="left")
    co["FR_BEF"] = _div(co["STK_BEF"], co["MBQ"])                                             # BF
    co["FR_AFT"] = _div(co["STK_AFT"], co["MBQ"])                                             # BQ
    co["FR_WO_INTRA"] = _div(co["ST_SLOC_STK"], co["MBQ"])                                    # BR

    # MSA by RDC from GEN-CLR (option = GEN_ART × CLR) and VAR-MSA (sizes)
    rdcs = sorted(gen["RDC"].dropna().astype(str).unique()) if not gen.empty else []
    if not gen.empty:
        gg = gen.groupby(["MAJ_CAT", "RDC"])
        piv = pd.DataFrame({"OP": gg["OP_MSA"].sum(), "OPT_OP": gg["OP_MSA"].apply(lambda s: int((s > 50).sum())),
                            "REM": gg["REM_MSA"].sum()}).reset_index()
        # REM option count: GM → options > 50; else > 50 with more than 2 sizes still holding stock (CO-ART CE / CG)
        vsz = (var[var["REM_MSA"] > 0].groupby(["RDC", "COMB"]).size().rename("SZ_REM")
               if not var.empty else pd.Series(dtype=float, name="SZ_REM"))
        gx = gen.merge(vsz.reset_index(), on=["RDC", "COMB"], how="left") if not var.empty else gen.assign(SZ_REM=0)
        gx["SZ_REM"] = gx["SZ_REM"].fillna(0)
        okopt = (gx["REM_MSA"] > 50) & ((gx["SEG"].astype(str).str.upper() == "GM") | (gx["SZ_REM"] > 2))
        piv = piv.merge(okopt.groupby([gx["MAJ_CAT"], gx["RDC"]]).sum().rename("OPT_REM").reset_index(),
                        on=["MAJ_CAT", "RDC"], how="left")
        for r in rdcs:
            p = piv[piv["RDC"] == r].set_index("MAJ_CAT")
            for k in ("OP", "OPT_OP", "REM", "OPT_REM"):
                co[f"{r}_{k}_MSA" if k in ("OP", "REM") else f"{r}_{k}"] = co["MAJ_CAT"].map(p[k]).fillna(0)
        tot = piv.groupby("MAJ_CAT")[["OP", "OPT_OP", "REM", "OPT_REM"]].sum()
        co["OP_MSA"] = co["MAJ_CAT"].map(tot["OP"]).fillna(0)                                 # CO + CR
        co["OPT_OP"] = co["MAJ_CAT"].map(tot["OPT_OP"]).fillna(0)
        co["REM_MSA"] = co["MAJ_CAT"].map(tot["REM"]).fillna(0)                               # DB = CV + CY
        co["OPT_REM"] = co["MAJ_CAT"].map(tot["OPT_REM"]).fillna(0)
        co["N_OPT"] = co["MAJ_CAT"].map(gen.groupby("MAJ_CAT")["COMB"].nunique()).fillna(0)
    else:
        for k in ("OP_MSA", "OPT_OP", "REM_MSA", "OPT_REM", "N_OPT"):
            co[k] = 0.0
    if not var.empty:
        asr = var[var["SZ"].astype(str).str.upper().isin(["A", "NA"])]
        a = asr.groupby(["MAJ_CAT", "RDC"])["REM_MSA"].sum()
        for r in rdcs:
            co[f"{r}_ASR_MSA"] = co["MAJ_CAT"].map(a.xs(r, level="RDC") if r in a.index.get_level_values("RDC") else {}).fillna(0)
        co["ASR_MSA"] = co["MAJ_CAT"].map(asr.groupby("MAJ_CAT")["REM_MSA"].sum()).fillna(0)  # DC + DD
    else:
        co["ASR_MSA"] = 0.0
    stk = np.maximum(co["STK_AFT"], 0)
    co["ST_CONT"] = _div(stk, stk + co["REM_MSA"])                                             # DP
    co["REM_CONT"] = _div(co["REM_MSA"], stk + co["REM_MSA"])                                  # DQ
    seg = co["SEG"].astype(str).str.upper()
    bt, db, bi, bb = co["SCHLD_SHORT"], co["REM_MSA"], co["ALC_Q"], co["DISP_Q"]
    co["G_ZERO_ALC"] = np.where((db > 0) & (bt > 0) & (bi == 0), "ZERO ALLOC", "NA")          # DR
    co["G_SHORT_MSA"] = np.where((seg == "APP") & (bt > 3000) & (db < 2000), "SHORT DUE TO MSA",
                                 np.where((seg == "GM") & (bt > 3000) & (db < 3000), "LOW MSA", "OK"))   # DS
    co["G_OPT_SHORT"] = np.where((co["OPT_SH_ST"] > 10) & (co["MAX_SHORT_OPT"] > 1), "OPTION SHORT", "OK")  # DT
    co["G_MSA_SHORT"] = np.where((db > 1000) & (bt > 1000), "MANUAL REVIEW", "NA")             # DU
    co["G_MSA_ZERO"] = np.where((bb > 0) & (db > 1000) & (bi == 0), "GAP", "OKAY")             # DV
    co["G_DISP_ZERO"] = np.where(co["MJ_STAT"].isin(["ACT", "T-ACT"]) & (co["BGT_DISP"] == 0), "BGT DISP IS ZERO", "OK")  # EB
    co["G_LOW_MSA"] = np.where((bt > 500) & (db < 500), "LOW MSA", "OK")                       # EC
    return co


def build_div(stmj: pd.DataFrame) -> Tuple[pd.DataFrame, List[str]]:
    """DIV-SUMMARY: SEG × DIV rows, one column group per season (SSN) — SUMIFS on DIV and SSN."""
    if stmj.empty:
        return pd.DataFrame(), []
    ssn = [s for s in ["S", "A", "PW", "SSNL", "HW", "MW", "OC"] if s in set(stmj["SSN"].astype(str))]
    ssn += sorted(set(stmj["SSN"].astype(str)) - set(ssn) - {""})
    keys = ["BGT_DISP", "BGT_MBQ", "DISP_Q", "MBQ", "STK_AFT", "SHORT_MBQ", "EXCESS_Q"]
    p = stmj.groupby(["SEG", "DIV", "SSN"])[keys].sum()
    out = stmj.groupby(["SEG", "DIV"])[keys].sum()
    out["FR"] = _div(out["STK_AFT"], out["MBQ"])
    out.columns = [f"TTL_{c}" for c in out.columns]
    for s in ssn:
        sub = p.xs(s, level="SSN") if s in p.index.get_level_values("SSN") else pd.DataFrame(columns=keys)
        for k in keys:
            out[f"{s}_{k}"] = sub[k] if k in sub else 0.0
        out[f"{s}_FR"] = _div(out[f"{s}_STK_AFT"].fillna(0), out[f"{s}_MBQ"].fillna(0))
    return out.fillna(0).reset_index(), ssn


# ═══════════════════════════════════════════════════════════════════════════════
# GEN-CLR, VAR-MSA, 04-CO-ART
# ═══════════════════════════════════════════════════════════════════════════════
MSA_MEAS = {"V02 BEFORE ALC": "V02_BEF", "PEND INT": "PEND_INT", "HOLD INT": "HOLD_INT",
            "OP MSA-Q USE IN ALC": "OP_MSA", "ALC-Q": "ALC_Q", "TD-ALC FROM HOLD_Q": "TD_ALC_HOLD",
            "TD-HOLD ALC-Q": "TD_HOLD_ALC", "PEND AFT ALC": "PEND_AFT", "HOLD AFT ALC": "HOLD_AFT",
            "REM MSA-Q": "REM_MSA"}
MSA_KEYS = {"RDC": "RDC", "SEG": "SEG", "DIV": "DIV", "SUB DIV": "SUB_DIV", "MAJ CAT": "MAJ_CAT",
            "GEN_ART_NUMBER": "GEN_ART_NUMBER", "CLR": "CLR", "ARTICLE_NUMBER": "ARTICLE_NUMBER", "PAK_SZ": "PAK_SZ",
            "SZ": "SZ", "FAB-MVGR-1": "FAB_MVGR_1", "FAB-MVGR-2": "FAB_MVGR_2", "RNG_SEG": "RNG_SEG",
            "ALLOC_TYPE": "ALLOC_TYPE", "SSN": "SSN", "LEVEL": "LEVEL", "STEP": "STEP"}


def _msa_frame(df: Optional[pd.DataFrame]) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "COMB"] + list(MSA_MEAS.values()))
    d = df.rename(columns={**MSA_KEYS, **MSA_MEAS}).copy()
    for c in MSA_MEAS.values():
        d[c] = _n(d, c)
    for c in ("RDC", "SEG", "DIV", "SUB_DIV", "MAJ_CAT", "CLR", "SZ"):
        if c in d:
            d[c] = d[c].fillna("").astype(str).str.strip()
    d["MAJ_CAT"] = d["MAJ_CAT"].str.upper()
    if "GEN_ART_NUMBER" in d:
        d["GEN_ART_NUMBER"] = d["GEN_ART_NUMBER"].map(_code)
    d["COMB"] = d["MAJ_CAT"] + d.get("GEN_ART_NUMBER", "").astype(str) + d.get("CLR", "").astype(str)
    if "ARTICLE_NUMBER" in d:
        d["ARTICLE_NUMBER"] = d["ARTICLE_NUMBER"].map(_code)
    return d.drop(columns=[c for c in ("SESSION_ID", "APPROVED_AT") if c in d.columns])


def _code(v) -> str:
    """An article number as text with no '.0' (12345.0 → '12345')."""
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return ""
    if isinstance(v, (float, np.floating)) and float(v).is_integer():
        return str(int(v))
    return str(v).strip()


def split_msa(sets: List[pd.DataFrame]) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """The GEN_CLR and DETAIL rows of the MSA procedure (one result set, told apart by its LEVEL column;
    older procs gave a set per level — then ARTICLE_NUMBER tells them apart)."""
    gen = var = None
    for d in sets:
        if "LEVEL" in d.columns:
            lv = d["LEVEL"].astype(str).str.upper()
            gen = d[lv == "GEN_CLR"].drop(columns=["ARTICLE_NUMBER", "PAK_SZ", "SZ", "FAB-MVGR-1", "FAB-MVGR-2",
                                                   "RNG_SEG", "ALLOC_TYPE"], errors="ignore")
            var = d[lv == "DETAIL"]
        elif "ARTICLE_NUMBER" in d.columns and d["ARTICLE_NUMBER"].notna().any():
            var = d
        elif "GEN_ART_NUMBER" in d.columns:
            gen = d
    gen, var = _msa_frame(gen), _msa_frame(var)
    for d in (gen, var):
        d.drop(columns=[c for c in ("STEP", "LEVEL") if c in d.columns], inplace=True)
    if "PAK_SZ" in var:
        var["PAK_SZ"] = pd.to_numeric(var["PAK_SZ"], errors="coerce")
    return gen.reset_index(drop=True), var.reset_index(drop=True)


def build_co_art(gen: pd.DataFrame, var: pd.DataFrame, stmj: pd.DataFrame, co: pd.DataFrame,
                 m: Dict[str, Optional[pd.DataFrame]]) -> pd.DataFrame:
    """04-CO-ART: one row per MAJ_CAT × GEN_ART × CLR, MSA by RDC from GEN-CLR (SUMIFS on COMB and RDC)."""
    if gen.empty:
        return pd.DataFrame()
    keys = ["SEG", "DIV", "SUB_DIV", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "COMB"]
    meas = ["V02_BEF", "OP_MSA", "ALC_Q", "TD_HOLD_ALC", "REM_MSA"]
    art = gen.groupby(keys, sort=False)[meas].sum()
    rdcs = sorted(gen["RDC"].unique())
    p = gen.pivot_table(index="COMB", columns="RDC", values=meas, aggfunc="sum", fill_value=0)
    art = art.reset_index()
    for r in rdcs:
        for k in meas:
            art[f"{r}_{k}"] = art["COMB"].map(p[(k, r)]) if (k, r) in p.columns else 0.0
    if not var.empty:
        v = var.copy()
        art["PAK_SZ"] = art["COMB"].map(pd.to_numeric(v["PAK_SZ"], errors="coerce").groupby(v["COMB"]).max()) if "PAK_SZ" in v else np.nan
        asr = v[v["SZ"].astype(str).str.upper().isin(["A", "NA"])]
        art["ASR_MSA"] = art["COMB"].map(asr.groupby("COMB")["REM_MSA"].sum()).fillna(0)          # CA + CB
        art["SZ_CNT"] = art["COMB"].map(v.groupby("COMB").size()).fillna(0)                      # CD + CF
        art["SZ_REM"] = art["COMB"].map(v[v["REM_MSA"] > 0].groupby("COMB").size()).fillna(0)    # CE + CG
        for r in rdcs:
            vr = v[v["RDC"] == r]
            art[f"{r}_SZ_CNT"] = art["COMB"].map(vr.groupby("COMB").size()).fillna(0)
            art[f"{r}_SZ_REM"] = art["COMB"].map(vr[vr["REM_MSA"] > 0].groupby("COMB").size()).fillna(0)
            ar = asr[asr["RDC"] == r]
            art[f"{r}_ASR_MSA"] = art["COMB"].map(ar.groupby("COMB")["REM_MSA"].sum()).fillna(0)
    a = m.get("art")
    if a is not None and len(a):
        a = a.copy()
        a["MAJ_CAT"] = a["MAJ_CAT"].astype(str).str.strip().str.upper()
        a["GEN_ART_NUMBER"] = a["GEN_ART_NUMBER"].map(_code)
        a["CLR"] = a["CLR"].fillna("").astype(str).str.strip()
        art = art.merge(a, on=["MAJ_CAT", "GEN_ART_NUMBER", "CLR"], how="left")
    if not stmj.empty:
        acs = stmj.groupby("MAJ_CAT")["ACS_D"].max() if "ACS_D" in stmj else pd.Series(dtype=float)
        art["ACS_D"] = art["MAJ_CAT"].map(acs).fillna(0)                                         # S
        sch = stmj["SCHLD"] == "Y"
        art["MJ_SHORT"] = art["MAJ_CAT"].map(stmj["SHORT_MBQ"].where(sch, 0).groupby(stmj["MAJ_CAT"]).sum()).fillna(0)   # BV / BW
        art["MJ_SH1000_ST"] = art["MAJ_CAT"].map((stmj["SHORT_MBQ"] > 1000).groupby(stmj["MAJ_CAT"]).sum()).fillna(0)   # BX
    mj_rem = art.groupby("MAJ_CAT")["REM_MSA"].transform("sum")
    art["G_MANUAL_ALC"] = np.where(((art["REM_MSA"] < 5) & (art["TD_HOLD_ALC"] == 0)) | (mj_rem < 50), "MANUAL ALC", "")   # CN
    return art


# ═══════════════════════════════════════════════════════════════════════════════
# DASHBOARD (the Excel's COUNTIFS on each sheet's GAPS columns)
# ═══════════════════════════════════════════════════════════════════════════════
# (level, subject, gap words, tab, column, value)
CHECKS = [
    ("ST-ONE-LINER", "GND GAP", "INSTALLED VS BGT GND", "st", "G_INT_GND", "GAP"),
    ("ST-ONE-LINER", "GND GAP", "INSTALLED / BGT GND NOT GIVEN", "st", "G_INT_GND", "INSTALLED/ALC-FIX-NOT-GIVEN"),
    ("ST-ONE-LINER", "FR% GAP", "HIGH FILLRATE IN UPC", "st", "G_UPC_FR", "HIGH-FR%"),
    ("ST-ONE-LINER", "FR% GAP", "LOW FILLRATE IN UPC", "st", "G_UPC_FR", "LOW-FR%"),
    ("ST-ONE-LINER", "FR% GAP", "HIGH FILLRATE IN OLD STORES", "st", "G_OLD_FR", "HIGH-FR%"),
    ("ST-ONE-LINER", "FR% GAP", "LOW FILLRATE IN OLD STORES", "st", "G_OLD_FR", "LOW-FR%"),
    ("ST-ONE-LINER", "DISP GAP", "DISP GIVEN BUT ZERO ALC", "st", "G_DISP_NOALC", "GAP"),
    ("ST-ONE-LINER", "DISP GAP", "DISP ZERO BUT ALC DONE", "st", "G_DISP0_ALC", "GAP"),
    ("ST-MJ", "ALC CHECK", "MSA AVAILABLE STILL ALC NOT DONE", "st_mj", "G_ALC_CHECK", "ALC NOT DONE"),
    ("ST-MJ", "ALC CHECK", "EXCESS ALC", "st_mj", "G_EXC_ALC", "EXCESS ALC"),
    ("ST-MJ", "ALC CHECK", "MSA AVAILABLE VS ST-SHORT", "st_mj", "G_MSA_SHORT", "MSA STK AVAILABLE VS STORE SHORT (ST_MAJ)"),
    ("ST-MJ", "DISP GAP", "DISP GIVEN BUT ZERO ALC", "st_mj", "G_DISP_NOALC", "GAP"),
    ("ST-MJ", "DISP GAP", "DISP ZERO BUT ALC DONE", "st_mj", "G_DISP0_ALC", "GAP"),
    ("ST-MJ", "DISP GAP", "ACC DENSITY > ALC DISP", "st_mj", "G_DISP_GAP", "GAP"),
    ("CO-MJ", "ZERO ALC", "REM MSA AVAILABLE & MJ SHORT & ALC ZERO", "co_mj", "G_ZERO_ALC", "ZERO ALLOC"),
    ("CO-MJ", "MSA GAP", "CO-SHORT VS LOW OR ZERO MSA (APP)", "co_mj", "G_SHORT_MSA", "SHORT DUE TO MSA"),
    ("CO-MJ", "MSA GAP", "CO-SHORT VS LOW MSA (GM)", "co_mj", "G_SHORT_MSA", "LOW MSA"),
    ("CO-MJ", "OPT GAP", "CO-SHORT VS OPT SHORT", "co_mj", "G_OPT_SHORT", "OPTION SHORT"),
    ("CO-MJ", "MSA GAP", "MSA VS CO-SHORT", "co_mj", "G_MSA_SHORT", "MANUAL REVIEW"),
    ("CO-MJ", "MSA GAP", "MSA AVAILABLE, DISP GIVEN, ZERO ALC", "co_mj", "G_MSA_ZERO", "GAP"),
    ("CO-MJ", "DISP GAP", "BGT DISP IS ZERO", "co_mj", "G_DISP_ZERO", "BGT DISP IS ZERO"),
    ("CO-MJ", "MSA GAP", "LOW MSA (SHORT > 500, MSA < 500)", "co_mj", "G_LOW_MSA", "LOW MSA"),
    ("CO-ART", "ALC GAP", "MANUAL ALC", "co_art", "G_MANUAL_ALC", "MANUAL ALC"),
]


# ═══════════════════════════════════════════════════════════════════════════════
# build, cache, state
# ═══════════════════════════════════════════════════════════════════════════════
_lock = threading.Lock()
_state: Dict[str, Any] = {"status": "idle", "session_id": None, "started_at": None, "finished_at": None,
                          "error": None, "step": None, "by": None, "secs": None}
_data: Optional[Dict[str, Any]] = None
_checked = {"at": 0.0, "run": None}


def build(user: Optional[str] = None) -> Dict[str, Any]:
    """Read both procedures + masters and work out every sheet. Returns the data dict (also kept and saved)."""
    global _data
    t0 = time.time()

    def step(s):
        _state["step"] = s
        logger.info(f"[alc-report] {s}")

    with _engine().connect() as conn:
        run = latest_run(conn)
        gcols = grid_columns(conn)
        step("reading masters")
        m = masters(conn)
    _state["session_id"] = run["session_id"]
    step("reading the grid report (ALLRDC_usp_ars_grid_report, a few minutes)")
    g = _proc(f"EXEC {GRID_PROC} @GridTable = N'{GRID_TABLE}'")[0]
    step("reading the MSA report (ALLRDC_usp_ars_msa_master GEN_CLR, DETAIL)")
    gen, var = split_msa(_proc(f"EXEC {MSA_PROC} @Level = N'GEN_CLR,DETAIL'"))
    step("working out the sheets")
    ap = run.get("approved_at")
    run_day = WEEKDAY[ap.weekday()] if ap is not None else None
    stmj, meta = build_st_mj(g, gcols, m, run_day)
    co_art = build_co_art(gen, var, stmj, pd.DataFrame(), m)
    data = {
        "run": {"session_id": run["session_id"], "approved_at": ap, "run_day": run_day},
        "built_at": now_ist(), "by": user, "secs": round(time.time() - t0, 1),
        "meta": meta, "masters": {k: (v if k in ("store", "szapp") else None) for k, v in m.items()},
        "st_mj": stmj, "gen_clr": gen, "var_msa": var, "co_art": co_art,
    }
    _save(data)
    _data = data
    _agg_cache.clear()
    return data


def _save(data: Dict[str, Any]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        with gzip.open(tmp, "wb", compresslevel=3) as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, CACHE_FILE)
    except Exception as e:     # the page still works from memory
        logger.warning(f"[alc-report] cache file not written: {e}")


def _load() -> Optional[Dict[str, Any]]:
    try:
        if CACHE_FILE.exists():
            with gzip.open(CACHE_FILE, "rb") as f:
                return pickle.load(f)
    except Exception as e:
        logger.warning(f"[alc-report] cache file not read: {e}")
    return None


def schedule_build(reason: str = "auto", user: Optional[str] = None) -> Dict[str, Any]:
    """Start a background build unless one is running (the approve hook, a new run seen, Rebuild)."""
    with _lock:
        if _state["status"] == "building" and _state["started_at"] and \
                (time.time() - _state["_t0"]) < STALE_BUILD_SEC:
            return {"started": False, **public_state()}
        _state.update(status="building", started_at=now_ist(), _t0=time.time(), finished_at=None, error=None,
                      step="starting", by=user or reason)

    def _work():
        try:
            d = build(user or reason)
            _state.update(status="ready", finished_at=now_ist(), step=None, secs=d["secs"],
                          session_id=d["run"]["session_id"])
        except Exception as e:
            logger.exception("[alc-report] build failed")
            _state.update(status="failed", finished_at=now_ist(), error=str(e)[:500], step=None)

    threading.Thread(target=_work, name="alc-report-build", daemon=True).start()
    return {"started": True, **public_state()}


def public_state() -> Dict[str, Any]:
    return {k: v for k, v in _state.items() if not k.startswith("_")}


def current(auto: bool = True) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """The built report (memory, else the disk file) and the build state; a newer run than the one built
    starts a build in the background (checked at most once a minute)."""
    global _data
    if _data is None:
        _data = _load()
    if auto and _state["status"] != "building" and time.time() - _checked["at"] > CHECK_EVERY_SEC:
        _checked["at"] = time.time()
        try:
            with _engine().connect() as conn:
                _checked["run"] = latest_run(conn)["session_id"]
        except Exception as e:
            logger.warning(f"[alc-report] latest run check failed: {e}")
        built = (_data or {}).get("run", {}).get("session_id")
        if _checked["run"] and _checked["run"] != built and _state["status"] != "failed":
            schedule_build("new run")
    return _data, public_state()


# ═══════════════════════════════════════════════════════════════════════════════
# what a request gets (scope → sums worked out on the rows the user may see)
# ═══════════════════════════════════════════════════════════════════════════════
_agg_cache: Dict[Any, Any] = {}


def _scoped(df: pd.DataFrame, allow_store: Optional[Callable], allow_mc: Optional[Callable]) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    mask = pd.Series(True, index=df.index)
    if allow_store is not None and "WERKS" in df:
        mask &= df["WERKS"].map(lambda s: bool(allow_store(s)))
    if allow_mc is not None and "MAJ_CAT" in df:
        mask &= df["MAJ_CAT"].map(lambda s: bool(allow_mc(s)))
    return df[mask]


def sheets(data: Dict[str, Any], allow_store=None, allow_mc=None) -> Dict[str, Any]:
    """Every sheet for the rows in scope (unscoped answers kept)."""
    key = (data["built_at"], allow_store is None and allow_mc is None)
    if key[1] and key in _agg_cache:
        return _agg_cache[key]
    stmj = _scoped(data["st_mj"], allow_store, allow_mc)
    gen = _scoped(data["gen_clr"], None, allow_mc)
    var = _scoped(data["var_msa"], None, allow_mc)
    st = build_st(stmj, data["meta"], data["masters"])
    co = build_co_mj(stmj, data["meta"], gen, var, data["masters"])
    div, ssn = build_div(stmj)
    co_art = _scoped(data["co_art"], None, allow_mc)
    out = {"st_mj": stmj, "st": st, "co_mj": co, "div": div, "ssn": ssn, "gen_clr": gen, "var_msa": var,
           "co_art": co_art}
    out["dashboard"] = dashboard(out)
    if key[1]:
        _agg_cache.clear()
        _agg_cache[key] = out
    return out


def dashboard(sh: Dict[str, Any]) -> pd.DataFrame:
    rows = []
    for i, (level, subject, gap, tab, col, val) in enumerate(CHECKS, 1):
        df = sh.get(tab)
        cnt = int((df[col] == val).sum()) if df is not None and not df.empty and col in df else 0
        rows.append({"SNO": i, "LEVEL": level, "SUBJECT": subject, "GAP": gap, "COUNT": cnt,
                     "TAB": tab, "COL": col, "VAL": val})
    return pd.DataFrame(rows)


def fr_buckets(st: pd.DataFrame) -> Dict[str, int]:
    """The counts at the top of 01-ST-ONE-LINER (FR% < 80 %, > 120 %; W/O EXCESS < 80 %, 80–90 %)."""
    if st is None or st.empty:
        return {}
    fr, fw = st["FR_AFT"], st["FR_WO_EXC"]
    return {"fr_lt80": int((fr < 0.8).sum()), "fr_gt120": int((fr > 1.2).sum()),
            "fwo_lt80": int((fw < 0.8).sum()), "fwo_80_90": int(((fw > 0.8) & (fw < 0.9)).sum())}


# drills (Table Standard 7.7 — a count opens its rows): name → (tab, row filter on that tab)
DRILLS: Dict[str, Tuple[str, Callable[[pd.DataFrame, Dict[str, str]], pd.Series]]] = {
    "low_fr": ("st_mj", lambda d, a: (d["WERKS"] == a.get("werks")) & (d["FR_AFT"] < 0.8) & (d["MJ_STAT"] != "IN") & (_n(d, "DISP_Q") > 0)),
    "high_fr": ("st_mj", lambda d, a: (d["WERKS"] == a.get("werks")) & (d["FR_AFT"] > 1.2) & (d["MJ_STAT"] != "IN") & (_n(d, "DISP_Q") > 0)),
    "old_short": ("st_mj", lambda d, a: (d["MAJ_CAT"] == a.get("maj_cat")) & (d["SHORT_MBQ"] > 50) & (d["SCHLD"] == "Y") & (d["ST_STATUS"].astype(str).str.upper() == "OLD")),
    "upc_short": ("st_mj", lambda d, a: (d["MAJ_CAT"] == a.get("maj_cat")) & (d["SHORT_MBQ"] > 50) & (d["SCHLD"] == "Y") & (d["ST_STATUS"].astype(str).str.upper() == "UPC")),
    "short100": ("st_mj", lambda d, a: (d["MAJ_CAT"] == a.get("maj_cat")) & (d["SHORT_MBQ"] > 100) & (d["SCHLD"] == "Y")),
    "opt_short": ("st_mj", lambda d, a: (d["MAJ_CAT"] == a.get("maj_cat")) & (d["SHORT_OPT"] > 0)),
    "mj_stores": ("st_mj", lambda d, a: d["MAJ_CAT"] == a.get("maj_cat")),
    "st_mjs": ("st_mj", lambda d, a: d["WERKS"] == a.get("werks")),
    "art_sizes": ("var_msa", lambda d, a: d["COMB"] == a.get("comb")),
    "mj_opts": ("co_art", lambda d, a: d["MAJ_CAT"] == a.get("maj_cat")),
    "mj_sh1000": ("st_mj", lambda d, a: (d["MAJ_CAT"] == a.get("maj_cat")) & (d["SHORT_MBQ"] > 1000)),
}


def rows(sh: Dict[str, Any], tab: str, div: Optional[str] = None, gap_col: Optional[str] = None,
         gap_val: Optional[str] = None, drill: Optional[str] = None, args: Optional[Dict[str, str]] = None) -> pd.DataFrame:
    """The rows of one sheet: a division part (02-ST-MJ: "DIV|SUB_DIV"), a gap (column = value) or a drill."""
    if drill:
        if drill not in DRILLS:
            raise ValueError(f"Unknown drill {drill}")
        tab, pred = DRILLS[drill]
        df = sh[tab]
        return df[pred(df, args or {})] if df is not None and not df.empty else df
    df = sh.get(tab)
    if df is None or (isinstance(df, pd.DataFrame) and df.empty):
        return pd.DataFrame()
    if gap_col:
        if gap_col not in df:
            raise ValueError(f"Unknown column {gap_col}")
        df = df[df[gap_col].astype(str) == str(gap_val)]
    if div and div != "ALL" and "DIV" in df:
        d, _, sub = div.partition("|")
        df = df[df["DIV"].astype(str) == d]
        if sub and "SUB_DIV" in df:
            df = df[df["SUB_DIV"].astype(str) == sub]
    return df


def divisions(sh: Dict[str, Any], tab: str) -> List[Dict[str, Any]]:
    """The parts a big sheet comes in — SEG · DIV · SUB_DIV with their row counts (key "DIV|SUB_DIV")."""
    df = sh.get(tab)
    if df is None or df.empty or "DIV" not in df:
        return []
    c = df.groupby(["SEG", "DIV", "SUB_DIV"]).size().reset_index(name="n").sort_values(["SEG", "DIV", "SUB_DIV"])
    return [{"key": f"{r.DIV}|{r.SUB_DIV}", "seg": str(r.SEG), "div": str(r.DIV), "sub": str(r.SUB_DIV), "n": int(r.n)}
            for r in c.itertuples()]


def columnar(df: pd.DataFrame, keys: List[str], packs: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    """Rows as columns (one list per key) — the browser rebuilds the row objects; figures rounded to 4 places.
    packs = {field: [columns]}: those columns travel as one field per row, the non-zero ones only, as
    [[index, value], …] (the 29 stock parts of TTL ST-STK-Q are mostly 0)."""
    out: Dict[str, Any] = {"n": int(len(df)), "cols": {}}
    for k in keys:
        if k not in df.columns:
            continue
        s = df[k]
        if pd.api.types.is_numeric_dtype(s):
            a = s.astype(float).round(4)
            out["cols"][k] = [None if (v != v) else (int(v) if float(v).is_integer() else float(v)) for v in a.tolist()]
        elif pd.api.types.is_datetime64_any_dtype(s):
            out["cols"][k] = [None if pd.isna(v) else v.strftime("%Y-%m-%d") for v in s]
        else:
            out["cols"][k] = [None if (v is None or (isinstance(v, float) and v != v)) else
                              (v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else str(v)) for v in s.tolist()]
    for field, cols in (packs or {}).items():
        have = [c for c in cols if c in df.columns]
        idx = [cols.index(c) for c in have]
        if not have:
            continue
        m = df[have].apply(pd.to_numeric, errors="coerce").fillna(0).round(4).to_numpy()
        lst = []
        for row in m:
            nz = np.nonzero(row)[0]
            lst.append([[idx[j], (int(row[j]) if float(row[j]).is_integer() else float(row[j]))] for j in nz] if len(nz) else None)
        out["cols"][field] = lst
    return out
