"""
Reports › ALC Report downloads (user, 2026-11-19: "export xlsx format only summary / small data, and rest
of csv only").

  Excel (.xlsx)  the summary sheets — every sheet of up to XLSX_MAX_ROWS rows (DASHBOARD, DIV-SUMMARY,
                 01-ST-ONE-LINER, 03-CO-MJ): the Excel's group row in its header colours, a TOTAL row of
                 SUBTOTAL formulas (it follows Excel's filter, like the workbook's row 12), the header row
                 with a filter, frozen panes. What a figure's hover shows on the page (the SLOC split of
                 TTL ST-STK-Q, the DH24 / DW01 split) sits in collapsed columns right after it (+ opens
                 them). An INFO sheet names the run and the sheets that come as CSV.
  CSV            any sheet, every row (the big ones only so): the page's columns, the hover parts too.
Measured on run 20261118_223030_946: 02-ST-MJ as .xlsx ~70 s vs CSV 4 s, so big sheets are CSV only.
Rows follow the user's data scope (the sheets passed in are already scoped). .xlsb cannot be written
without Excel itself — open the .xlsx and Save As .xlsb.
"""
from __future__ import annotations

import gzip
import io
from typing import Any, Dict, List, Tuple

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.services import alc_report_spec as sp

XLSX_MAX_ROWS = 10_000
# the Excel's header fills (alc_report_spec band colours) — group row, header row
FILL = {"blue": ("BDD7EE", "DDEBF7"), "pink": ("FF99CC", "FFCCE5"), "green": ("92D050", "D8EFC4"),
        "yellow": ("FFFF00", "FFFFB3"), "cyan": ("00FFFF", "CCFFFF"), "orange": ("FFC000", "FFE699"),
        "grey": ("B4C6E7", "D9E1F2")}
BAD = {"GAP", "ALC NOT DONE", "EXCESS ALC", "MSA STK AVAILABLE VS STORE SHORT (ST_MAJ)", "LOW-FR%", "HIGH-FR%",
       "ZERO ALLOC", "SHORT DUE TO MSA", "LOW MSA", "OPTION SHORT", "BGT DISP IS ZERO", "MANUAL ALC"}
NUMFMT = {"n": "#,##0", "d": "#,##0.00", "p": "0%"}
THIN = Side(style="thin", color="BFBFBF")


def _clean(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and v != v:
        return None
    if hasattr(v, "item"):               # numpy scalar
        v = v.item()
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return v


def _layout(spec: Dict[str, Any], df: pd.DataFrame) -> List[Dict[str, Any]]:
    """The sheet's columns in order, each followed by its hover's parts (outline level 1, collapsed)."""
    hv = spec.get("hovers", {})
    out = []
    for c in spec["columns"]:
        if c["key"] not in df.columns:
            continue
        out.append({**c, "part": False})
        h = hv.get(c.get("hover"))
        if h:
            for label, field in h.get("rows", []):
                if field in df.columns and field != c["key"] and df[field].fillna(0).astype(float).abs().sum() > 0:
                    out.append({"key": field, "label": f"{c['label']} · {label}", "band": c["band"], "fmt": "n", "part": True})
    return out


def _sheet(wb: Workbook, title: str, spec: Dict[str, Any], df: pd.DataFrame) -> None:
    ws = wb.create_sheet(title[:31])
    cols = _layout(spec, df)
    bands = {b["key"]: b for b in spec.get("bands", [])}
    n = len(df)
    first, last = 4, 3 + max(n, 1)
    for i, c in enumerate(cols, 1):
        L = get_column_letter(i)
        ws.column_dimensions[L].width = 14 if c.get("fmt") != "t" else min(28, max(10, len(c["label"]) * 0.9))
        if c["part"]:
            ws.column_dimensions[L].outlineLevel = 1
            ws.column_dimensions[L].hidden = True
    ws.freeze_panes = "B4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(cols))}{last}"

    def fill(c, which):
        col = FILL.get(bands.get(c["band"], {}).get("color", "blue"), FILL["blue"])[which]
        return PatternFill("solid", fgColor=col)

    # row 1: the group of each column (its name on the group's first column)
    row, prev = [], None
    for c in cols:
        b = bands.get(c["band"])
        cell = WriteOnlyCell(ws, value=(b["label"] if b and c["band"] != prev else None))
        cell.fill, cell.font = fill(c, 0), Font(bold=True, size=9)
        row.append(cell)
        prev = c["band"]
    ws.append(row)
    # row 2: TOTAL — SUBTOTAL(109, …) follows Excel's filter; a % is sum ÷ sum when both sides are on the sheet
    pos = {c["key"]: i for i, c in enumerate(cols, 1)}
    row = []
    for i, c in enumerate(cols, 1):
        L = get_column_letter(i)
        v = None
        if i == 1:
            v = f"TOTAL · {n:,}"
        elif c.get("fmt") in ("n", "d") and not c.get("drill", {}).get("name") == "gap" and c["key"] not in ("SNO", "ACS_D", "ALC_D", "SCH_DAYS", "MRP", "PAK_SZ", "MJ_PER_OPT_MBQ") and not c["key"].endswith("_GR_DGR"):
            v = f"=SUBTOTAL(109,{L}{first}:{L}{last})"
        elif c.get("fmt") == "p" and c.get("ratio") and all(k in pos for k in c["ratio"]):
            a, b2 = (get_column_letter(pos[k]) for k in c["ratio"])
            v = f"=IFERROR(SUBTOTAL(109,{a}{first}:{a}{last})/SUBTOTAL(109,{b2}{first}:{b2}{last}),0)"
        cell = WriteOnlyCell(ws, value=v)
        cell.font = Font(bold=True, size=9)
        cell.fill = PatternFill("solid", fgColor="E0E7FF")
        if c.get("fmt") in NUMFMT:
            cell.number_format = NUMFMT[c["fmt"]]
        row.append(cell)
    ws.append(row)
    # row 3: the Excel's header words
    row = []
    for c in cols:
        cell = WriteOnlyCell(ws, value=c["label"])
        cell.fill, cell.font = fill(c, 1), Font(bold=True, size=9)
        cell.alignment = Alignment(wrap_text=True, vertical="bottom", horizontal="center")
        cell.border = Border(bottom=THIN)
        row.append(cell)
    ws.append(row)
    # rows
    keys = [c["key"] for c in cols]
    fmts = [c.get("fmt") for c in cols]
    gap = [c["band"] == "gaps" and c.get("fmt") == "t" for c in cols]
    bad_fill = PatternFill("solid", fgColor="FDE2E2")
    numfmt = [NUMFMT.get(f) for f in fmts]
    for rec in df[keys].itertuples(index=False, name=None):
        row = []
        for j, v in enumerate(rec):
            v = _clean(v)
            if numfmt[j] or (gap[j] and v in BAD):
                cell = WriteOnlyCell(ws, value=v)
                if numfmt[j]:
                    cell.number_format = numfmt[j]
                if gap[j] and v in BAD:
                    cell.fill = bad_fill
                row.append(cell)
            else:
                row.append(v)
        ws.append(row)


def xlsx(sh: Dict[str, Any], data: Dict[str, Any], rdcs: List[str]) -> Tuple[bytes, List[Tuple[str, int]]]:
    """The summary workbook (sheets up to XLSX_MAX_ROWS rows) and the sheets left to CSV [(label, rows)]."""
    wb = Workbook(write_only=True)
    info = wb.create_sheet("INFO")
    run = data["run"]
    small, bigs = [], []
    for t in sp.TABS:
        df = sh.get(t)
        n = 0 if df is None else len(df)
        spec = sp.spec(t, data["meta"], sh.get("ssn"), rdcs)
        (small if n <= XLSX_MAX_ROWS else bigs).append((t, spec, n))
    info.append(["ALC REPORT (MR-ST-MJ-ALC-GAP-REPORT)"])
    info.append(["Run", run.get("session_id")])
    info.append(["Approved (IST)", str(run.get("approved_at") or "")])
    info.append(["Read (IST)", str(data.get("built_at") or "")])
    info.append([])
    info.append(["Sheets in this file", "Rows"])
    for t, spec, n in small:
        info.append([spec["label"], n])
    info.append([])
    info.append([f"Sheets of more than {XLSX_MAX_ROWS:,} rows — download as CSV on the page", "Rows"])
    for t, spec, n in bigs:
        info.append([spec["label"], n])
    info.append([])
    info.append(["Hover parts (SLOC split of TTL ST-STK-Q, DH24 / DW01 splits) sit in collapsed columns right after "
                 "their figure — click + above the column letters to open them."])
    for t, spec, n in small:
        _sheet(wb, spec["label"], spec, sh[t])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), [(spec["label"], n) for t, spec, n in bigs]


def csv_gz(spec: Dict[str, Any], df: pd.DataFrame) -> bytes:
    """One sheet, every row, as gzip'd CSV (the browser unpacks it): the page's columns and the hover parts,
    figures to 2 decimals. pyarrow writes it: 02-ST-MJ (2.6 lakh rows × 114 columns) ~4 s + 1 s gzip;
    pandas took 14 s, the csv module 18 s."""
    import pyarrow as pa
    import pyarrow.csv as pc
    cols = _layout(spec, df)
    arrs = []
    for c in cols:
        s = df[c["key"]]
        if pd.api.types.is_float_dtype(s):
            arrs.append(pa.array(s.round(2), from_pandas=True))
        elif pd.api.types.is_numeric_dtype(s):
            arrs.append(pa.array(s, from_pandas=True))
        else:
            arrs.append(pa.array(s.map(lambda v: None if v is None or (isinstance(v, float) and v != v)
                                       else (v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else str(v))), type=pa.string()))
    buf = io.BytesIO()
    buf.write("﻿".encode("utf-8"))          # Excel opens it as UTF-8
    pc.write_csv(pa.Table.from_arrays(arrs, names=[c["label"] for c in cols]), buf)
    return gzip.compress(buf.getvalue(), compresslevel=1)
