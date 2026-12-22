"""
Reports › ALC Report — the columns of every sheet, in ONE place: the Excel's header words, its column
groups and their colours, what each column is (the Excel formula in words) and which hover a cell opens.
The page (frontend/src/pages/AlcReportPage.jsx) draws every tab from this; app.services.alc_report works
the figures out.

Column: key, label (the Excel header), band, fmt ('t' text · 'n' figure · 'd' figure with decimals · 'p' % ·
'date'), tip (rows of the header hover), hover (a hover of this sheet: the parts of the figure), drill (a
count that opens its rows: name of alc_report.DRILLS + the row fields it passes), ratio (a % worked out on
the TOTAL row as sum(num) / sum(den)), hidden (left out until the user shows it — Columns).
Band colours = the Excel's header fills: blue #DDEBF7, pink #FF99CC, green #92D050, yellow #FFFF00,
cyan #00FFFF, orange #FFC000, grey #D9E1F2.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.services.alc_report import stock_word


def C(key, label, band, fmt="n", tip=None, hover=None, drill=None, ratio=None, hidden=False, link=None):
    c = {"key": key, "label": label, "band": band, "fmt": fmt}
    if tip:
        c["tip"] = tip
    if hover:
        c["hover"] = hover
    if drill:
        c["drill"] = drill
    if ratio:
        c["ratio"] = ratio
    if hidden:
        c["hidden"] = True
    if link:
        c["link"] = link
    return c


def B(key, label, color, tip=None):
    return {"key": key, "label": label, "color": color, **({"tip": tip} if tip else {})}


SRC_GRID = "Source: ALLRDC_usp_ars_grid_report (ARS_GRID_MJ, latest run)"


def _rdc_hover(title: str, rdcs: List[str], fmt_key: str, total: str, total_label: str) -> Dict[str, Any]:
    return {"title": title, "head": ["RDC", "Qty"],
            "rows": [[r, fmt_key.format(r=r)] for r in rdcs], "total": [total_label, total]}


def _hovers(meta: Dict[str, Any], co: bool = False) -> Dict[str, Any]:
    parts = meta.get("parts", [])
    ra, rh = meta.get("rdc_alc", []), meta.get("rdc_hold", [])
    rm = meta.get("rdc_msa", [])
    hv = {
        "stk": {"title": "TTL ST-STK-Q — stock by SLOC", "head": ["SLOC / part", "Qty"],
                "rows": [[stock_word(c), c] for c in parts] + [["Not split in the grid", "STK_OTHER"]],
                "total": ["TTL ST-STK-Q (STK_TTL)", "STK_TTL"], "pack": "_STK",
                "note": "From the grid's own stock columns; a new SLOC in the grid shows here by itself"},
        "sloc": {"title": "Store SLOC stock (no in-transit)", "head": ["SLOC", "Qty"],
                 "rows": [[stock_word(c), c] for c in meta.get("slocs", [])],
                 "total": ["Store SLOC stock", "ST_SLOC_STK"], "foot": [["ALC (MBQ)", "MBQ"]]},
        "alc": _rdc_hover("TTL ALC-Q by RDC", ra, "{r}_ALC_Q", "ALC_Q", "TTL ALC-Q"),
        "hold_op": _rdc_hover("OP HOLD-Q by RDC", rh, "{r}_HOLD_OPEN_REM", "HOLD_OPEN_REM", "TTL"),
        "hold_cons": _rdc_hover("TD-HOLD CONSUMED by RDC", rh, "{r}_HOLD_CONSUMED_TODAY", "HOLD_CONSUMED_TODAY", "TTL"),
        "hold_add": _rdc_hover("HOLD ADDED TODAY by RDC", rh, "{r}_HOLD_ADDED_TODAY", "HOLD_ADDED_TODAY", "TTL"),
        "hold_cl": _rdc_hover("REM HOLD MSA-Q by RDC", rh, "{r}_HOLD_CLOSE_REM", "HOLD_CLOSE_REM", "TTL"),
    }
    if co:
        hv.update({
            "msa_op": _rdc_hover("OP-MSA by RDC", rm, "{r}_OP_MSA", "OP_MSA", "TTL"),
            "opt_op": _rdc_hover("Options > 50 pcs (opening) by RDC", rm, "{r}_OPT_OP", "OPT_OP", "TTL"),
            "msa_cl": _rdc_hover("REM-MSA by RDC", rm, "{r}_REM_MSA", "REM_MSA", "TTL"),
            "opt_cl": _rdc_hover("Options > 50 pcs (remaining) by RDC", rm, "{r}_OPT_REM", "OPT_REM", "TTL"),
            "asr": _rdc_hover("ASR (A / NA) size MSA by RDC", rm, "{r}_ASR_MSA", "ASR_MSA", "TTL"),
        })
    else:
        hv.update({
            "msa_op": _rdc_hover("OP-MSA V02 (W/O HOLD) by RDC", rm, "{r}_MSA_OP_Q", "MSA_OP_Q", "TTL"),
            "opt_op": _rdc_hover("OPT COUNT > 50 pcs (opening) by RDC", rm, "{r}_OP_OPT_CNT_>50_PCS", "OP_OPT_CNT_>50_PCS", "TTL"),
            "msa_cl": _rdc_hover("REM MSA-Q by RDC", rm, "{r}_MSA_CL_Q", "MSA_CL_Q", "TTL"),
            "opt_cl": _rdc_hover("OPT > 50 pcs (remaining) by RDC", rm, "{r}_CL_OPT_CNT_>50_PCS", "CL_OPT_CNT_>50_PCS", "TTL"),
        })
    return hv


def _opt_cols(meta: Dict[str, Any], band: str = "opt") -> List[Dict[str, Any]]:
    """OPT_STATUS counts and quantities of the run (dynamic — CNT_<status> / ALCQ_<status>)."""
    out = []
    for c in meta.get("cnt", []):
        s = c[4:]
        out.append(C(c, f"{s}-ART CNT", band, tip=f"Options of status {s} after allocation (COUNT DISTINCT GEN_ART|CLR)\n{SRC_GRID}"))
    for c in meta.get("alcq", []):
        s = c[5:]
        out.append(C(c, f"{s} ALC QTY", band, tip=f"Quantity allocated to options of status {s}\n{SRC_GRID}"))
    return out


# ── the shared groups of ST-MJ / ST / CO-MJ ───────────────────────────────────
def _stock_alloc(level: str) -> List[Dict[str, Any]]:
    """Stock, display, MBQ, before / after allocation and hold — the same words on the three sheets."""
    return [
        C("STK_TTL", "TTL ST-STK-Q (AFT ALC)", "stk", hover="stk",
          tip="Store stock, all SLOCs, in transit and pending (grid STK_TTL — it already holds this run's allocation)\n"
              "Hover: the SLOC / part split (the Excel's TTL-ST-STK-BREAKUP columns)\n" + SRC_GRID),
        C("BGT_DISP", "BGT DISP-Q", "disp", tip="Budget display quantity\nSource: MASTER_ALC_GND.BGT_DISP_Q"),
        C("DISP_Q", "ALC DISP-Q", "disp", tip="Display the allocation used (grid DISP_Q)\n" + SRC_GRID),
        *([C("ALC_D", "ALC COVER DAYS", "disp", tip="Sale cover days of the allocation (grid ALC_D)" + ("; the store's highest" if level == "st" else "") + "\n" + SRC_GRID)]
          if level != "co" else []),
        *([C("DISP_GR_DGR", "DISP GRWTH/ DE-GRWTH", "disp", "d"), C("LW_ACT_SL_GR_DGR", "LW-ACT-SALE GR/DE-GR", "disp", "d"),
           C("BGT_SL_GR_DGR", "BGT-SALE GR/DE-GR", "disp", "d")] if level == "st_mj" else []),
        C("BGT_MBQ", "BGT (MBQ) ST-TTL", "mbq", tip="= ROUND(BGT DISP-Q + PD SALE BGT-Q × ALC COVER DAYS, 0), only when BGT DISP-Q > 0"),
        C("MBQ", "ALC (MBQ) ST-TTL", "mbq", tip="MBQ the allocation filled to (grid MBQ)\n" + SRC_GRID),
        *([C("STR", "STR ('TTL-ST-STK BEF-ALC)", "mbq", tip="Grid STR\n" + SRC_GRID),
           C("ART_EXCESS_QTY", "ART-EXCESS ST-STK-Q NOT CONSID", "mbq", tip="Article stock above its own need, not counted in the allocation (listing ART_EXCESS)")]
          if level != "co" else []),
        C("STK_BEF", "ST-TTL STK-Q (BEFORE)", "bef", tip="= MAX(TTL ST-STK-Q − TTL ALC-Q, 0)"),
        C("FR_BEF", "ST-MJ FR% (BEFORE)", "bef", "p", ratio=["STK_BEF", "MBQ"], tip="= ST-TTL STK-Q (BEFORE) / ALC (MBQ)"),
        *([C("REQ_BEF", "ST-MJ REQ (BEFORE)", "bef", tip="= MAX(ALC (MBQ) − ST-TTL STK-Q (BEFORE), 0)")] if level != "co" else []),
        C("ALC_Q", "TTL ALC-Q", "alc", hover="alc", tip="Allocated in this run (listing ALLOC_QTY); hover: by RDC"),
        C("STK_AFT", "ST-TTL STK-Q (AFT ALC)", "alc", tip="= ST-TTL STK-Q (BEFORE) + TTL ALC-Q"),
        C("HOLD_OPEN_REM", "OP HOLD-Q", "hold", hover="hold_op", tip="Hold open before the run = closing − added today + consumed today; hover: by RDC"),
        C("ALC_FROM_HOLD_Q", "TD-ALC FROM HOLD_Q", "hold", tip="Allocated today out of the store's hold"),
        C("HOLD_CONSUMED_TODAY", "TD-HOLD CONSUMED", "hold", hover="hold_cons"),
        C("HOLD_ALC_Q", "TD-HOLD ALC-Q", "hold", tip="Put on hold in this run"),
        C("HOLD_ADDED_TODAY", "HOLD ADDED TODAY", "hold", hover="hold_add"),
        C("HOLD_CLOSE_REM", "REM HOLD MSA-Q", "hold", hover="hold_cl", tip="Hold left (ARS_NL_TBL_HOLD_TRACKING.HOLD_REM); hover: by RDC"),
        C("FR_AFT", "FILL RATE% (AFT-ALC)", "aft", "p", ratio=["STK_AFT", "MBQ"], tip="= ST-TTL STK-Q (AFT ALC) / ALC (MBQ)"),
        C("FR_WO_INTRA", "FR% W/O INTRA", "aft", "p", ratio=["ST_SLOC_STK", "MBQ"], hover="sloc",
          tip="= store SLOC stock (four-digit SLOCs but 0099 in transit) / ALC (MBQ); hover: the SLOCs"),
    ]


def _bands_common() -> List[Dict[str, Any]]:
    return [
        B("stk", "TTL-ST-STK", "blue", "Store stock — the SLOC split is in the hover of TTL ST-STK-Q"),
        B("disp", "DISPLAY", "pink"), B("mbq", "MBQ", "blue"), B("bef", "BEFORE ALC", "blue"),
        B("alc", "ALLOCATION", "cyan"), B("hold", "TTL-HOLD ALC-DETAILS", "grey", "Hold movement; every figure's RDC split is in its hover"),
        B("aft", "AFTER ALC", "blue"), B("opt", "OPT-COUNT DETAILS (AFT ALC)", "green"),
    ]


# ═══════════════════════════════════════════════════════════════════════════════
def st_mj(meta: Dict[str, Any]) -> Dict[str, Any]:
    cols = [
        C("WERKS", "ST-CD", "st", "t", link="st_mjs"), C("ST_STATUS", "ST STAT", "st", "t"), C("STORE_NAME", "ST-NM", "st", "t"),
        C("RDC", "RDC", "st", "t"), C("HUB", "HUB", "st", "t"), C("ZONE", "ZONE", "st", "t", hidden=True), C("REG", "REG", "st", "t", hidden=True),
        C("SEG", "SEG", "prod", "t"), C("DIV", "DIV", "prod", "t"), C("SUB_DIV", "SUB DIV", "prod", "t"),
        C("MAJ_CAT", "MJ", "prod", "t", link="mj_stores"),
        C("MJ_STAT", "MJ STAT", "prod", "t", tip="ACT = the store × MAJ_CAT is in the grid (LISTING = 1)\nNote: the broader-menu status (ACT / IN / T-ACT) is not in ARS"),
        C("SSN", "SSN", "prod", "t"),
        C("SCHLD", "SCHLD ST", "sch", "t", tip="Y = the store's BDC day is the run's day\nSource: ARS_STORE_BDC_SCHEDULE"),
        C("SCH_DAYS", "SCHLD DAYS/WK", "sch", tip="BDC days a week (the Excel's ALC FREQ)\nSource: ARS_STORE_BDC_SCHEDULE"),
        C("BGT_GND", "BGT GND", "gnd", "d", tip="Budget GND (fixtures)\nSource: MASTER_ALC_GND.BGT_GND"),
        C("ACS_D", "ACC DENSITY", "gnd", tip="Grid ACS_D\n" + SRC_GRID),
        C("L7D_SALE", "L-7D SALE-Q", "sale"), C("L7D_PD", "L-7D PD", "sale", "d", tip="= L-7D SALE-Q / 7"),
        C("SAL_PD", "PD SALE BGT-Q", "sale", "d", tip="Grid SAL_PD\n" + SRC_GRID),
        C("L30D_SALE", "L-30D SALE-Q", "sale", hidden=True),
        *_stock_alloc("st_mj"),
        C("STK_WO_ART_EXC", "ST-STK W/O ART EXCESS STK", "aft", tip="= ST-TTL STK-Q (AFT ALC) − ART-EXCESS"),
        C("STK_WO_EXC", "ST-STK W/O EXCESS STK", "aft", tip="= MIN(ST-TTL STK-Q (AFT ALC), ALC (MBQ))"),
        C("SHORT_MBQ", "SHORT-Q AFTER ALC-MBQ", "aft", tip="= MAX(ALC (MBQ) − ST-TTL STK-Q (AFT ALC), 0)"),
        C("SHORT_BGT", "SHORT-Q AFTER ALC-BGT DISP", "aft", tip="= MAX(BGT (MBQ) − ST-TTL STK-Q (AFT ALC), 0)"),
        C("EXCESS_Q", "EXCESS Q AFTER ALC", "aft", tip="= MAX(ST-TTL STK-Q (AFT ALC) − ALC (MBQ) × 110 %, 0)"),
        C("EXCESS_ALC", "EXCESS ALC-Q (110%)", "aft", tip="= MIN(EXCESS Q, TTL ALC-Q)"),
        C("MJ_PER_OPT_MBQ", "PER OPT MBQ", "opt", "d", tip="= ACS_D + SAL_PD / OPT_CNT × ALC_D (grid MJ_PER_OPT_MBQ)"),
        C("BGT_OPT_CNT", "BGT OPT CNT", "opt", tip="= ROUND(ALC DISP-Q / ACC DENSITY, 0)"),
        *_opt_cols(meta),
        *([C("TTL_ACT_OPT", "TTL-ACT OPT CNT", "opt")] if meta.get("cnt") else []),
        C("SHORT_OPT", "SHORT OPT", "opt", tip="= ROUND(SHORT-Q AFTER ALC-MBQ / PER OPT MBQ, 0)"),
        C("MSA_OP_Q", "V02 (W/O HOLD)", "msa_op", hover="msa_op", tip="Opening MSA of the MAJ_CAT, all RDCs (MSA_OP_Q); hover: by RDC"),
        C("OP_OPT_CNT_>50_PCS", "OPT COUNT", "msa_op", hover="opt_op", tip="Options (GEN_ART × CLR) with more than 50 pcs of opening MSA"),
        C("MJ_HOLD_OP", "HOLD MSA-Q", "msa_op", tip="= SUMIFS(OP HOLD-Q, MJ) — the MAJ_CAT's open hold, every store"),
        C("MJ_HOLD_ALC", "ALL-ST HOLD ALC-Q", "msa_op", tip="= SUMIFS(TD-HOLD ALC-Q, MJ) — every store"),
        C("MSA_CL_Q", "REM MSA-Q", "msa_cl", hover="msa_cl", tip="MSA left after the run = opening − allocated − held (MSA_CL_Q); hover: by RDC"),
        C("CL_OPT_CNT_>50_PCS", "OPT", "msa_cl", hover="opt_cl", tip="Options with more than 50 pcs of MSA left"),
        C("MJ_HOLD_CL", "HOLD MSA-Q", "msa_cl", tip="= SUMIFS(REM HOLD MSA-Q, MJ) — every store"),
        C("G_ALC_CHECK", "ST-MJ ALC-CHECK", "gaps", "t",
          tip="MJ not ACT → IN-ACT-NO ALC; OLD / UPC store with ALC DISP > 0, ALC-Q = 0, REM MSA > 50 and SHORT > 0 → ALC NOT DONE, else ALC DONE"),
        C("G_EXC_ALC", "EXC-ALC ST-MJ", "gaps", "t", tip="FR% (BEFORE) > 110 % and ALC-Q > 0 → EXCESS ALC"),
        C("G_MSA_SHORT", "MSA STK AVAILABLE VS ST-SHORT (ST_MAJ)", "gaps", "t", tip="REM MSA > 0 and SHORT-Q AFTER ALC > 0"),
        C("G_DISP0_ALC", "DISP=0 & ALC DONE", "gaps", "t", tip="ALC DISP-Q = 0 and ALC-Q > 0 → GAP"),
        C("G_DISP_NOALC", "DISP GIVEN & ALC NOT DONE", "gaps", "t", tip="ALC DISP-Q > 0, ALC-Q = 0, FR% (BEFORE) < 95 % and REM MSA > 50 → GAP"),
        C("HOLD_CHECK", "HOLD ALC CHECK", "gaps", tip="= (OP HOLD-Q − TD-ALC FROM HOLD + TD-HOLD ALC-Q) − REM HOLD MSA-Q (0 = the hold adds up)"),
        C("MBQ_GAP", "MBQ GAP", "gaps", tip="= ROUND(ALC DISP-Q + PD SALE × ALC COVER DAYS, 0) − ALC (MBQ), when ALC DISP-Q > 0"),
        C("ART_EXC_CONT", "ART EXCESS CONT%", "gaps", "p", ratio=["ART_EXCESS_QTY", "MBQ"], tip="= ART-EXCESS / ALC (MBQ)"),
        C("G_DISP_GAP", "DISP GAP", "gaps", "t", tip="ACC DENSITY > 0 and 0 < ALC DISP-Q < ACC DENSITY → GAP"),
    ]
    bands = [B("st", "STORE", "blue"), B("prod", "PRODUCT", "blue"), B("sch", "SCHEDULE", "yellow"),
             B("gnd", "GND", "pink"), B("sale", "SALE-Q", "blue"), *_bands_common(),
             B("msa_op", "TTL-OP-MSA", "blue", "Opening MSA; every figure's RDC split is in its hover"),
             B("msa_cl", "TTL-REM-MSA", "cyan", "MSA left after the run; RDC split in the hover"),
             B("gaps", "GAPS", "orange")]
    return {"key": "st_mj", "label": "02-ST-MJ", "title": "MR-ST-MJ-ALC-REPORT", "grain": "store × MAJ_CAT",
            "scope": "div", "columns": cols, "bands": bands, "hovers": _hovers(meta), "sort": {"key": "WERKS", "dir": "asc"}}


def st(meta: Dict[str, Any]) -> Dict[str, Any]:
    stock = [c for c in _stock_alloc("st") if c["key"] not in ("ALC_D",)]
    cols = [
        C("WERKS", "ST-CD", "st", "t", link="st_mjs"), C("ST_STATUS", "ST STAT", "st", "t"), C("OP_DT", "ST OP DT", "st", "date"),
        C("STORE_NAME", "ST-NM", "st", "t"), C("RDC", "RDC", "st", "t"), C("HUB", "HUB", "st", "t"),
        C("ZONE", "ZONE", "st", "t", hidden=True), C("REG", "REG", "st", "t", hidden=True),
        C("SCHLD", "SCHLD ST", "sch", "t", tip="Y = the store's BDC day is the run's day\nSource: ARS_STORE_BDC_SCHEDULE"),
        C("SCH_DAYS", "SCHLD DAYS/WK", "sch", tip="BDC days a week (the Excel's ALC FREQ)"),
        C("BGT_GND", "BGT GND", "gnd", "d", tip="= SUMIFS(BGT GND, ST-CD) over 02-ST-MJ"),
        C("INSTALL_GND", "INSTALL GND", "gnd", "d", tip="Installed fixtures\nSource: VW_MASTER_STORE.ST_FIX"),
        C("INT_VS_GND", "INT VS BGT GND", "gnd", "d", tip="= INSTALL GND − BGT GND (blank when either is 0)"),
        C("L7D_SALE", "L-7D SALE-Q", "sale"), C("L7D_PD", "L-7D PD", "sale", "d"), C("SAL_PD", "PD SALE BGT-Q", "sale", "d"),
        *stock[:3], C("ALC_D", "ALC COVER DAYS", "disp", tip="The highest ALC_D of the store's MAJ_CATs (grid)"), *stock[3:],
        C("STK_WO_ART_EXC", "ST-STK W/O ART EXCESS STK", "aft"), C("STK_WO_EXC", "ST-STK W/O EXCESS STK", "aft"),
        C("FR_WO_EXC", "FR% W/O EXCESS STK", "aft", "p", ratio=["STK_WO_EXC", "MBQ"], tip="= ST-STK W/O EXCESS STK / ALC (MBQ)"),
        C("SHORT_MBQ", "SHORT-Q AFTER ALC", "aft"), C("SHORT_BGT", "SHORT-Q AFTER ALC-BGT DISP", "aft"),
        C("EXCESS_Q", "EXCESS Q AFTER ALC", "aft"), C("EXCESS_ALC", "EXCESS ALC-Q (110%)", "aft"),
        C("LOW_FR_MJ", "LOW FR% MJ-COUNT", "aft", drill={"name": "low_fr", "args": ["werks:WERKS"]},
          tip="MAJ_CATs of the store with FILL RATE% < 80 %, MJ not IN and ALC DISP-Q > 0 — click: those rows"),
        C("HIGH_FR_MJ", "HIGH FR% MJ-COUNT", "aft", drill={"name": "high_fr", "args": ["werks:WERKS"]},
          tip="MAJ_CATs of the store with FILL RATE% > 120 % — click: those rows"),
        C("BGT_OPT_CNT", "BGT OPT CNT", "opt"), *_opt_cols(meta),
        *([C("TTL_ACT_OPT", "TTL-ACT OPT CNT", "opt")] if meta.get("cnt") else []),
        C("SHORT_OPT", "SHORT OPT", "opt"),
        C("G_INT_GND", "INT VS ALC GND", "gaps", "t", tip="INSTALL or BGT GND missing → INSTALLED/ALC-FIX-NOT-GIVEN; |INT − BGT GND| > 5 → GAP"),
        C("G_UPC_FR", "UPC-ST FR%", "gaps", "t", tip="UPC store: FILL RATE% < 90 % LOW-FR%, > 110 % HIGH-FR%"),
        C("G_OLD_FR", "OLD-ST FR%", "gaps", "t", tip="OLD store: FILL RATE% < 90 % LOW-FR%, > 110 % HIGH-FR%"),
        C("G_DISP0_ALC", "DISP=0 & ALC DONE", "gaps", "t"), C("G_DISP_NOALC", "DISP GIVEN & ALC NOT DONE", "gaps", "t"),
    ]
    bands = [B("st", "STORE", "blue"), B("sch", "SCHEDULE", "yellow"), B("gnd", "GND", "pink"), B("sale", "SALE-Q", "blue"),
             *_bands_common(), B("gaps", "GAPS", "orange")]
    return {"key": "st", "label": "01-ST-ONE-LINER", "title": "MR-ST-MJ-ALC-REPORT", "grain": "store",
            "columns": cols, "bands": bands, "hovers": _hovers(meta), "sort": {"key": "WERKS", "dir": "asc"}}


def co_mj(meta: Dict[str, Any]) -> Dict[str, Any]:
    cols = [
        C("SEG", "SEG", "prod", "t"), C("DIV", "DIV", "prod", "t"), C("SUB_DIV", "SUB DIV", "prod", "t"), C("SSN", "SSN", "prod", "t"),
        C("MAJ_CAT", "MAJ-CAT", "prod", "t", link="mj_stores"), C("MJ_STAT", "MJ STS", "prod", "t"),
        C("SZ_APPLICABLE", "MJ-SZ APPLICABLE", "prod", "t", tip="Source: Master_SZ_APPLICABLE"),
        C("ST_CNT", "ST COUNT", "prod", drill={"name": "mj_stores", "args": ["maj_cat:MAJ_CAT"]}, tip="Stores of the MAJ_CAT in the grid — click: their rows"),
        C("N_OPT", "OPTIONS", "prod", drill={"name": "mj_opts", "args": ["maj_cat:MAJ_CAT"]}, tip="Options (GEN_ART × CLR) with MSA — click: 04-CO-ART rows"),
        C("BGT_GND", "BGT GND", "gnd", "d"), C("L7D_PD", "L-7D PD-Q", "gnd", "d"), C("SAL_PD", "PD SALE BGT-Q", "gnd", "d"),
        *_stock_alloc("co"),
        C("SCHLD_SHORT", "SCHLD ST SHORT AFTER ALC (MBQ)", "aft", tip="= SUMIFS(SHORT-Q AFTER ALC-MBQ, MJ, SCHLD ST = Y)"),
        C("SHORT_BGT", "SHORT AFTER ALC BGT DISP", "aft"),
        C("OLD_SHORT", "OLD ST SHORT AFT ALC", "aft", tip="Scheduled OLD stores"),
        C("OLD_SHORT_ST", "ST COUNT (OLD > 50)", "aft", drill={"name": "old_short", "args": ["maj_cat:MAJ_CAT"]}, tip="Scheduled OLD stores short more than 50 — click: those rows"),
        C("UPC_SHORT", "UPC ST SHORT AFT ALC", "aft"),
        C("UPC_SHORT_ST", "ST COUNT (UPC > 50)", "aft", drill={"name": "upc_short", "args": ["maj_cat:MAJ_CAT"]}),
        C("SHORT100_ST", "ST-SH- CNT >100 PC", "aft", drill={"name": "short100", "args": ["maj_cat:MAJ_CAT"]}),
        C("EXCESS_Q", "EXCESS AFTER ALC", "aft"), C("EXCESS_ALC", "EXCESS ALC-Q (110%)", "aft"),
        C("MAX_BGT_OPT", "MAX-BGT OPT CNT", "opt", tip="= MAXIFS(BGT OPT CNT, MJ)"), *_opt_cols(meta),
        C("MAX_SHORT_OPT", "SHORT OPT", "opt", tip="= MAXIFS(SHORT OPT, MJ)"),
        C("OPT_SH_ST", "OPT SH ST-COUNT", "opt", drill={"name": "opt_short", "args": ["maj_cat:MAJ_CAT"]}, tip="Stores with SHORT OPT > 0 — click: those rows"),
        C("OP_MSA", "OP-MSA", "msa_op", hover="msa_op", tip="Opening MSA used in the run (GEN-CLR OP MSA-Q USE IN ALC); hover: by RDC"),
        C("OPT_OP", "OPT", "msa_op", hover="opt_op", tip="Options with more than 50 pcs of opening MSA"),
        C("REM_MSA", "TTL MSA (REM)", "msa_cl", hover="msa_cl", tip="MSA left after the run (GEN-CLR REM MSA-Q); hover: by RDC"),
        C("OPT_REM", "OPT", "msa_cl", hover="opt_cl", tip="Options with more than 50 pcs left (APP / other: and more than 2 sizes with stock)"),
        C("ASR_MSA", "ASR SZ MSA-Q", "msa_cl", hover="asr", tip="MSA left on A / NA (free) sizes (VAR-MSA)"),
        C("ST_CONT", "ST CONT%", "cont", "p", tip="= MAX(ST-TTL STK-Q (AFT ALC), 0) / (that + TTL MSA)"),
        C("REM_CONT", "REM MSA CONT%", "cont", "p", tip="= TTL MSA / (store stock + TTL MSA)"),
        C("G_ZERO_ALC", "ZERO ALC", "gaps", "t", tip="REM MSA > 0, SCHLD ST SHORT > 0 and ALC-Q = 0 → ZERO ALLOC"),
        C("G_SHORT_MSA", "CO SHORT VS LOW OR ZERO MSA", "gaps", "t", tip="APP: SHORT > 3000 and MSA < 2000 → SHORT DUE TO MSA; GM: SHORT > 3000 and MSA < 3000 → LOW MSA"),
        C("G_OPT_SHORT", "CO SHORT VS OPT- SHORT", "gaps", "t", tip="OPT SH ST-COUNT > 10 and SHORT OPT > 1 → OPTION SHORT"),
        C("G_MSA_SHORT", "MSA VS CO-SHORT", "gaps", "t", tip="TTL MSA > 1000 and SHORT > 1000 → MANUAL REVIEW"),
        C("G_MSA_ZERO", "MSA VS ZERO ALC CO-SHORT", "gaps", "t", tip="ALC DISP > 0, TTL MSA > 1000 and ALC-Q = 0 → GAP"),
        C("G_DISP_ZERO", "DISP ZERO", "gaps", "t", tip="MJ ACT and BGT DISP-Q = 0"),
        C("G_LOW_MSA", "LOW MSA", "gaps", "t", tip="SHORT > 500 and TTL MSA < 500"),
    ]
    bands = [B("prod", "PRODUCT-HIERARCHY", "blue"), B("gnd", "GND / SALE", "pink"), *_bands_common(),
             B("msa_op", "OP-MSA", "blue", "RDC split in the hover"), B("msa_cl", "REM-MSA", "cyan", "RDC split in the hover"),
             B("cont", "CONT%", "green"), B("gaps", "GAPS", "orange")]
    return {"key": "co_mj", "label": "03-CO-MJ", "title": "MR-DC-MJ-ALC-REPORT", "grain": "MAJ_CAT",
            "columns": cols, "bands": bands, "hovers": _hovers(meta, co=True), "sort": {"key": "SEG", "dir": "asc"}}


def co_art(meta: Dict[str, Any], rdcs: List[str]) -> Dict[str, Any]:
    def rh(title, k):
        return _rdc_hover(title, rdcs, "{r}_" + k, k, "TTL")
    cols = [
        C("M_VND_CD", "M_VND_CD", "vnd", "t"), C("M_VND_NM", "M_VND_NM", "vnd", "t"),
        C("SEG", "SEG", "prod", "t"), C("DIV", "DIV", "prod", "t"), C("SUB_DIV", "SUB-DIV", "prod", "t"), C("MAJ_CAT", "MAJ-CAT", "prod", "t"),
        C("GEN_ART_NUMBER", "GEN-ARTICLE", "prod", "t", link="art_sizes"), C("GEN_ART_DESC", "ART-DESC", "prod", "t"),
        C("CLR", "COLOR", "prod", "t", link="art_sizes"), C("MRP", "MRP", "prod"), C("RNG_SEG", "RNG SEG", "prod", "t"),
        C("FAB", "FAB", "prod", "t"), C("SSN", "SSN", "prod", "t"),
        C("ACS_D", "ACC DENSITY", "prod", tip="= MAXIFS(ACC DENSITY, MJ) over 02-ST-MJ"), C("PAK_SZ", "PAK SZ", "prod", tip="= MAXIFS(PAK SZ) over VAR-MSA"),
        C("V02_BEF", "V02 BEFORE ALC", "msa", hover="v02", tip="GEN-CLR V02 BEFORE ALC; hover: by RDC"),
        C("OP_MSA", "OP MSA-Q USE IN ALC", "msa", hover="op"), C("ALC_Q", "ALC-Q", "msa", hover="alc"),
        C("TD_HOLD_ALC", "TD-HOLD ALC-Q", "msa", hover="hold"), C("REM_MSA", "REM MSA-Q", "msa", hover="rem"),
        C("SZ_CNT", "SZ COUNT", "sz", hover="szc", drill={"name": "art_sizes", "args": ["comb:COMB"]}, tip="Sizes (variants) in VAR-MSA — click: those rows"),
        C("SZ_REM", "SZ WITH REM MSA", "sz", hover="szr"), C("ASR_MSA", "ASR SZ MSA-Q", "sz", hover="asr", tip="REM MSA on A / NA sizes"),
        C("MJ_SHORT", "MJ CO-SHORT (SCHLD ST)", "short", tip="= SUMIFS(SHORT-Q AFTER ALC-MBQ, MJ, SCHLD ST = Y) over 02-ST-MJ"),
        C("MJ_SH1000_ST", "ST COUNT SHORT > 1000", "short", drill={"name": "mj_sh1000", "args": ["maj_cat:MAJ_CAT"]}),
        C("G_MANUAL_ALC", "MANUAL ALC", "gaps", "t", tip="REM MSA < 5 and TD-HOLD ALC-Q = 0, or the MAJ_CAT's REM MSA < 50 → MANUAL ALC"),
    ]
    hv = {"v02": rh("V02 BEFORE ALC by RDC", "V02_BEF"), "op": rh("OP MSA by RDC", "OP_MSA"), "alc": rh("ALC-Q by RDC", "ALC_Q"),
          "hold": rh("TD-HOLD ALC-Q by RDC", "TD_HOLD_ALC"), "rem": rh("REM MSA-Q by RDC", "REM_MSA"),
          "szc": rh("Sizes by RDC", "SZ_CNT"), "szr": rh("Sizes with REM MSA by RDC", "SZ_REM"), "asr": rh("ASR size MSA by RDC", "ASR_MSA")}
    bands = [B("vnd", "VENDOR", "blue"), B("prod", "ARTICLE", "blue"), B("msa", "MSA (GEN-CLR)", "cyan", "RDC split in the hover"),
             B("sz", "SIZES (VAR-MSA)", "green"), B("short", "CO-SHORT", "pink"), B("gaps", "GAPS", "orange")]
    return {"key": "co_art", "label": "04-CO-ART", "title": "MR-DC-COL-GEN-ALC-REPORT", "grain": "MAJ_CAT × GEN_ART × CLR",
            "columns": cols, "bands": bands, "hovers": hv, "sort": {"key": "MAJ_CAT", "dir": "asc"}}


MSA_COLS = [("V02_BEF", "V02 BEFORE ALC"), ("PEND_INT", "PEND INT"), ("HOLD_INT", "HOLD INT"), ("OP_MSA", "OP MSA-Q USE IN ALC"),
            ("ALC_Q", "ALC-Q"), ("TD_ALC_HOLD", "TD-ALC FROM HOLD_Q"), ("TD_HOLD_ALC", "TD-HOLD ALC-Q"), ("PEND_AFT", "PEND AFT ALC"),
            ("HOLD_AFT", "HOLD AFT ALC"), ("REM_MSA", "REM MSA-Q")]


def gen_clr() -> Dict[str, Any]:
    cols = [C("RDC", "RDC", "key", "t"), C("SEG", "SEG", "key", "t"), C("DIV", "DIV", "key", "t"), C("SUB_DIV", "SUB DIV", "key", "t"),
            C("MAJ_CAT", "MAJ CAT", "key", "t"), C("GEN_ART_NUMBER", "GEN_ART_NUMBER", "key", "t", link="art_sizes"),
            C("CLR", "CLR", "key", "t", link="art_sizes"),
            *[C(k, l, "msa", tip="Source: ALLRDC_usp_ars_msa_master @Level = GEN_CLR") for k, l in MSA_COLS]]
    return {"key": "gen_clr", "label": "GEN-CLR", "title": "MSA_OP_CL_GEN_CLR", "grain": "RDC × GEN_ART × CLR",
            "columns": cols, "bands": [B("key", "OPTION", "blue"), B("msa", "MSA OPENING → CLOSING", "cyan")], "hovers": {},
            "sort": {"key": "RDC", "dir": "asc"}}


def var_msa() -> Dict[str, Any]:
    cols = [C("RDC", "RDC", "key", "t"), C("SEG", "SEG", "key", "t"), C("DIV", "DIV", "key", "t"), C("SUB_DIV", "SUB DIV", "key", "t"),
            C("MAJ_CAT", "MAJ CAT", "key", "t"), C("GEN_ART_NUMBER", "GEN_ART NUMBER", "key", "t"), C("CLR", "CLR", "key", "t"),
            C("ARTICLE_NUMBER", "ARTICLE_NUMBER", "key", "t"), C("PAK_SZ", "PAK SZ", "key"), C("SZ", "SZ", "key", "t"),
            C("FAB_MVGR_1", "FAB-MVGR-1", "attr", "t"), C("FAB_MVGR_2", "FAB MVGR-2", "attr", "t"), C("RNG_SEG", "RNG SEG", "attr", "t"),
            C("ALLOC_TYPE", "ALLOC TYPE", "attr", "t"),
            *[C(k, l, "msa", tip="Source: ALLRDC_usp_ars_msa_master @Level = DETAIL") for k, l in MSA_COLS]]
    return {"key": "var_msa", "label": "VAR-MSA", "title": "MSA_OP_CL_DETAIL", "grain": "RDC × variant article",
            "columns": cols, "bands": [B("key", "VARIANT", "blue"), B("attr", "ATTRIBUTES", "grey"), B("msa", "MSA OPENING → CLOSING", "cyan")],
            "hovers": {}, "sort": {"key": "RDC", "dir": "asc"}}


DIV_METRICS = [("BGT_DISP", "BGT DISP"), ("BGT_MBQ", "BGT MBQ"), ("DISP_Q", "ALC DISP"), ("MBQ", "ALC MBQ"),
               ("STK_AFT", "ST STK"), ("FR", "FR%"), ("SHORT_MBQ", "SHORT"), ("EXCESS_Q", "EXCESS")]
SSN_COLORS = ["pink", "blue", "green", "yellow", "cyan", "grey", "orange"]


def div(ssn: List[str]) -> Dict[str, Any]:
    cols = [C("SEG", "SEG", "key", "t"), C("DIV", "DIV", "key", "t")]
    bands = [B("key", "DIVISION", "blue")]
    for i, s in enumerate(["TTL"] + list(ssn)):
        for k, l in DIV_METRICS:
            cols.append(C(f"{s}_{k}", l, f"b_{s}", "p" if k == "FR" else "n",
                          ratio=[f"{s}_STK_AFT", f"{s}_MBQ"] if k == "FR" else None,
                          tip=("= ST STK / ALC MBQ" if k == "FR" else f"= SUMIFS({l}, DIV, SSN = {s}) over 02-ST-MJ") if s != "TTL" else
                          ("= ST STK / ALC MBQ" if k == "FR" else f"{l}, every season")))
        bands.append(B(f"b_{s}", "TOTAL" if s == "TTL" else f"SSN {s}", "orange" if s == "TTL" else SSN_COLORS[i % len(SSN_COLORS)]))
    return {"key": "div", "label": "DIV-SUMMARY", "title": "DIV-SUMMARY", "grain": "SEG × DIV, by season",
            "columns": cols, "bands": bands, "hovers": {}, "sort": {"key": "SEG", "dir": "asc"}}


def dashboard() -> Dict[str, Any]:
    cols = [C("SNO", "S.NO", "d"), C("LEVEL", "LEVEL", "d", "t"), C("SUBJECT", "SUBJECT", "d", "t"), C("GAP", "GAP", "d", "t"),
            C("COUNT", "GAP'S COUNT", "d", drill={"name": "gap"}, tip="Rows of the sheet with this gap — click: those rows")]
    return {"key": "dashboard", "label": "DASHBOARD", "title": "DASHBOARD", "grain": "gap check",
            "columns": cols, "bands": [B("d", "GAPS", "orange")], "hovers": {}, "sort": {"key": "SNO", "dir": "asc"}}


TABS = ["dashboard", "div", "st", "st_mj", "co_mj", "co_art", "gen_clr", "var_msa"]


def spec(tab: str, meta: Dict[str, Any], ssn: Optional[List[str]] = None, rdcs: Optional[List[str]] = None) -> Dict[str, Any]:
    if tab == "dashboard":
        return dashboard()
    if tab == "div":
        return div(ssn or [])
    if tab == "st":
        return st(meta)
    if tab == "st_mj":
        return st_mj(meta)
    if tab == "co_mj":
        return co_mj(meta)
    if tab == "co_art":
        return co_art(meta, rdcs or [])
    if tab == "gen_clr":
        return gen_clr()
    if tab == "var_msa":
        return var_msa()
    raise ValueError(f"Unknown tab {tab}")


def used_hovers(sp: Dict[str, Any]) -> Dict[str, Any]:
    hv = sp.get("hovers", {})
    return {c["hover"]: hv[c["hover"]] for c in sp["columns"] if c.get("hover") in hv}


def packs(sp: Dict[str, Any]) -> Dict[str, List[str]]:
    """Hovers whose parts travel packed (non-zero only): {field: [row fields]}."""
    return {h["pack"]: [r[1] for r in h["rows"]] for h in used_hovers(sp).values() if h.get("pack")}


def fields(sp: Dict[str, Any]) -> List[str]:
    """Every row field the page needs: the columns, what their hovers list and what their drills pass."""
    out = [c["key"] for c in sp["columns"]]
    for h in used_hovers(sp).values():
        if not h.get("pack"):
            out += [r[1] for r in h.get("rows", [])]
        out += [h["total"][1]] + [r[1] for r in h.get("foot", [])]
    for c in sp["columns"]:
        for a in (c.get("drill") or {}).get("args", []):
            out.append(a.split(":")[1])
        for r in (c.get("ratio") or []):
            out.append(r)
    out += ["COMB", "TAB", "COL", "VAL"]
    return list(dict.fromkeys(out))
