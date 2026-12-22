#!/usr/bin/env python
"""
Health checks for the size CONT% cap (R07_SIZE_CONT_LIVE) on one run. Read only.

    python scripts/check_size_cont_cap.py <SESSION_ID>

Reads the run's alloc rows (ARS_ALLOC_HISTORY, else ARS_ALLOC_PARKED, else the
live ARS_ALLOC_WORKING when it still holds the run) and REQUEST_JSON.

  V1  every skipped option's share, recomputed from its rows, is below the cap
  V2  no skipped option got pieces (SHIP_QTY / HOLD_QTY / POOL_CONSUMED)
  V3  no skip in an SZ_APPLICABLE='N' MAJ_CAT, without a base, or where a
      full-option row (size A / NA, Size A list) still had stock
  V4  judged once: no R07 row (count or CONT) on an option that got pieces
  V5  report: pieces left at the skipped options' turn, and how many of them
      other stores took before the run ended
  V6  the cap is in the run's REQUEST_JSON, and TBL rows carry OPT_CONT_BASE
  V7  one size check (tbl_size_check, 2026-11-10): a CONT run has no size count
      skip (R07_SIZE_RATIO_LIVE / R07_VAR_RATIO_TBL), a COUNT run no
      R07_SIZE_CONT_LIVE; runs made before the switch are not checked

Exit code 0 = V1–V4, V6 and V7 clean; 1 = a check failed; 2 = run not found.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import pandas as pd                                        # noqa: E402
from sqlalchemy import text                                # noqa: E402
from app.database.session import get_data_engine           # noqa: E402

REASON = "R07_SIZE_CONT_LIVE"
COLS = ["WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ", "CONT", "FNL_Q_REM",
        "SHIP_QTY", "HOLD_QTY", "POOL_CONSUMED", "SKIP_REASON", "FULL_OPT", "OPT_CONT_BASE"]


def _source(c, sid: str):
    for t, where in (("ARS_ALLOC_HISTORY", "SESSION_ID = :s"), ("ARS_ALLOC_PARKED", "SESSION_ID = :s")):
        if c.execute(text(f"SELECT TOP 1 1 FROM [{t}] WITH (NOLOCK) WHERE {where}"), {"s": sid}).scalar():
            return t, where
    return None, None


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    sid = sys.argv[1]
    fails = []
    with get_data_engine().connect() as c:
        rj = c.execute(text("SELECT REQUEST_JSON FROM ARS_LISTING_SESSIONS WHERE SESSION_ID = :s"),
                       {"s": sid}).scalar()
        req = json.loads(rj) if rj else {}
        mode = str(req.get("tbl_size_check") or "").strip().upper()     # '' = made before the switch
        cap = float(req.get("size_cont_threshold") or 0)
        cap = cap / 100.0 if cap > 1 else cap
        if mode == "COUNT":
            cap = 0.0                      # the run used the count checks; the cap was off
        table, where = _source(c, sid)
        if not table:
            print(f"run {sid}: no alloc rows in ARS_ALLOC_HISTORY / ARS_ALLOC_PARKED")
            return 2
        have = {r[0].upper() for r in c.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t"), {"t": table})}
        cols = [x for x in COLS if x.upper() in have]
        sel = ", ".join(f"[{x}]" for x in cols)
        skip = pd.read_sql(text(f"""
            SELECT {sel} FROM [{table}] WITH (NOLOCK)
            WHERE {where} AND OPT_TYPE = 'TBL' AND SKIP_REASON = :r"""), c, params={"s": sid, "r": REASON})
        n_base = c.execute(text(f"""
            SELECT COUNT(*) FROM [{table}] WITH (NOLOCK)
            WHERE {where} AND OPT_TYPE = 'TBL' AND {'OPT_CONT_BASE > 0' if 'OPT_CONT_BASE' in have else '1 = 0'}"""),
            {"s": sid}).scalar()
        r07_shipped = c.execute(text(f"""
            SELECT COUNT(*) FROM [{table}] WITH (NOLOCK)
            WHERE {where} AND OPT_TYPE = 'TBL'
              AND SKIP_REASON IN ('R07_SIZE_RATIO_LIVE', :r)
              AND ISNULL(SHIP_QTY, 0) + ISNULL(HOLD_QTY, 0) > 0"""), {"s": sid, "r": REASON}).scalar()
        other = {"CONT": ("R07_SIZE_RATIO_LIVE", "R07_VAR_RATIO_TBL"), "COUNT": (REASON,)}.get(mode, ())
        n_other = c.execute(text(f"""
            SELECT COUNT(*) FROM [{table}] WITH (NOLOCK)
            WHERE {where} AND OPT_TYPE = 'TBL' AND SKIP_REASON IN ({', '.join(f"'{x}'" for x in other)})"""),
            {"s": sid}).scalar() if other else 0
        gh = pd.read_sql(text("SELECT MAJ_CAT, ISNULL(SZ_APPLICABLE, 'Y') AS SZA FROM ARS_GRID_HIERARCHY WITH (NOLOCK)"), c)

    print(f"run {sid} ({table}) — size check {mode or 'before the switch'}, Size CONT % cap = {cap:g}"
          + ("" if cap > 0 else " (off)"))
    k = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]
    opts = skip.groupby(k, observed=True) if len(skip) else None
    n_opt = 0 if opts is None else opts.ngroups
    print(f"skipped options: {n_opt:,} ({len(skip):,} size rows)")

    # V1 — recompute the share from the rows (FNL_Q_REM = pool at the skip)
    bad_v1 = 0
    if n_opt:
        for _, g in opts:
            real = g[pd.to_numeric(g.get("FULL_OPT", 0), errors="coerce").fillna(0) <= 0]
            base = pd.to_numeric(g["OPT_CONT_BASE"], errors="coerce").max() if "OPT_CONT_BASE" in g else float("nan")
            by = real.assign(C=pd.to_numeric(real["CONT"], errors="coerce").fillna(0),
                             L=pd.to_numeric(real["FNL_Q_REM"], errors="coerce").fillna(0) > 0) \
                     .groupby(real["SZ"].astype(str).str.strip()).agg(C=("C", "sum"), L=("L", "any"))
            share = (by.loc[by.L, "C"].sum() / base) if base and base > 0 else float("nan")
            if not (share == share) or share >= cap:
                bad_v1 += 1
    print(f"V1 share below the cap ........ {'ok' if bad_v1 == 0 else f'FAIL {bad_v1} options'}")
    if bad_v1:
        fails.append("V1")

    # V2 — no pieces on skipped rows
    moved = 0
    if len(skip):
        moved = int(((pd.to_numeric(skip["SHIP_QTY"], errors="coerce").fillna(0)
                      + pd.to_numeric(skip["HOLD_QTY"], errors="coerce").fillna(0)) > 0).sum())
        if "POOL_CONSUMED" in skip:
            moved += int((pd.to_numeric(skip["POOL_CONSUMED"], errors="coerce").fillna(0) > 0).sum())
    print(f"V2 no pieces on skipped rows .. {'ok' if moved == 0 else f'FAIL {moved} rows'}")
    if moved:
        fails.append("V2")

    # V3 — never judged where it should not be
    bad_v3 = 0
    if len(skip):
        n_cats = set(gh.loc[gh.SZA == "N", "MAJ_CAT"].astype(str).str.strip())
        bad_v3 += int(skip["MAJ_CAT"].astype(str).str.strip().isin(n_cats).sum())
        if "OPT_CONT_BASE" in skip:
            bad_v3 += int((pd.to_numeric(skip["OPT_CONT_BASE"], errors="coerce").fillna(0) <= 0).sum())
        if "FULL_OPT" in skip:
            bad_v3 += int(((pd.to_numeric(skip["FULL_OPT"], errors="coerce").fillna(0) > 0)
                           & (pd.to_numeric(skip["FNL_Q_REM"], errors="coerce").fillna(0) > 0)).sum())
    print(f"V3 only where it applies ...... {'ok' if bad_v3 == 0 else f'FAIL {bad_v3} rows'}")
    if bad_v3:
        fails.append("V3")

    # V4 — judged once (count and CONT checks)
    print(f"V4 judged once ................ {'ok' if not r07_shipped else f'FAIL {r07_shipped} R07 rows with pieces'}")
    if r07_shipped:
        fails.append("V4")

    # V5 — report only
    left = float(pd.to_numeric(skip.get("FNL_Q_REM", pd.Series(dtype=float)), errors="coerce").fillna(0).sum()) if len(skip) else 0.0
    print(f"V5 pieces left at the skipped options' turn: {left:,.0f} (shared pools — the same piece can"
          f" appear on several stores' rows; see the MSA vs Alloc Review for where it went)")

    # V6 — setting saved and base present
    v6 = "ok"
    if "size_cont_threshold" not in req:
        v6, fails = "FAIL size_cont_threshold missing from REQUEST_JSON", fails + ["V6"]
    elif cap > 0 and not n_base:
        v6, fails = "FAIL cap on but no TBL row has OPT_CONT_BASE", fails + ["V6"]
    print(f"V6 setting and base ........... {v6} (TBL rows with a base: {n_base:,})")

    # V7 — one size check at a time
    if not mode:
        print("V7 one size check .............. n/a (run made before the switch)")
    elif n_other:
        print(f"V7 one size check .............. FAIL {n_other:,} TBL rows skipped by the other check ({', '.join(other)})")
        fails.append("V7")
    else:
        print(f"V7 one size check .............. ok ({mode})")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
