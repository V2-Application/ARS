"""
MSA vs Alloc review — opening store stock (OP_STK) by SLOC.

The run's listing snapshot keeps, on every store × option row, the stock of
each store SLOC column (0001, 0002, 0099, PEND_ALC, HUB_INTRA, *_PTL_*, …).
The columns that count into STK_TTL are the store SLOC settings with
kpi = 'STK' and status 'Active' (ARS_STORE_SLOC_SETTINGS); Σ of them over a
store's options = its OP_STK (MW_JKT_FS / HD22 on 20261024_111645_093: 2,078).
Settings are read when the split is made, so later changes don't move it.

SLOC_TABLE rows: BATCH_ID, GRID, SCOPE, MAJ_CAT, GRID_VAL, WERKS, SLOC, QTY.
  SCOPE '*'        MJ, every MAJ_CAT, national (WERKS '*') — a build step, or
                   on first request for older builds
  SCOPE <MAJ_CAT>  one MAJ_CAT × grid, per store (national of a value = Σ WERKS)
  SCOPE 'W:<store>' one store × grid, every MAJ_CAT (the store view)
SLOC_DONE_TABLE marks what exists.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.services import msa_alloc_review as mar

SLOC_TABLE = mar.SLOC_TABLE
SLOC_DONE_TABLE = mar.SLOC_DONE_TABLE
SETTINGS_TABLE = "ARS_STORE_SLOC_SETTINGS"
ALL = "*"


def sloc_columns(conn, src: "mar.Sources") -> List[str]:
    """Active STK store SLOCs that are columns of the run's listing snapshot,
    in settings order."""
    if not mar._table_exists(conn, SETTINGS_TABLE):
        return []
    lcols = mar._cols(conn, src.listing)
    rows = conn.execute(text(f"""
        SELECT sloc FROM {SETTINGS_TABLE} WITH (NOLOCK)
        WHERE UPPER(kpi) = 'STK' AND UPPER(status) = 'ACTIVE' ORDER BY id
    """)).fetchall()
    seen, out = set(), []
    for (s,) in rows:
        s = str(s).strip()
        if s and s.upper() in lcols and s.upper() not in seen:
            seen.add(s.upper())
            out.append(s)
    return out


def sloc_sql(g: Dict[str, Any], src: "mar.Sources", cols: List[str], scope: str,
             insert: bool = False) -> str:
    """Stock per SLOC. scope: '*' (national, every MAJ_CAT), 'mc' (one MAJ_CAT,
    per store, binds :mc) or 'werks' (one store, binds :w)."""
    lv = mar.val_expr(f"L.{mar._q(g['attr'])}" if g["attr"] else None)
    values = ",\n            ".join(
        f"(N'{c.replace(chr(39), chr(39) * 2)}', TRY_CAST(L.{mar._q(c)} AS FLOAT))" for c in cols)
    filt = {"*": "", "mc": " AND L.MAJ_CAT = :mc", "werks": " AND L.WERKS = :w"}[scope]
    werks_out = "N'*'" if scope == "*" else "WERKS"
    werks_gb = "" if scope == "*" else ", WERKS"
    ins = (f"INSERT INTO {SLOC_TABLE} (BATCH_ID, GRID, SCOPE, MAJ_CAT, GRID_VAL, WERKS, SLOC, QTY)\n"
           f"SELECT :bid, :grid, :scope, " if insert else "SELECT ")
    return f"""WITH l AS (
    SELECT L.MAJ_CAT, {lv} AS GRID_VAL, L.WERKS, v.SLOC, v.QTY
    FROM {mar._q(src.listing)} L WITH (NOLOCK)
    CROSS APPLY (VALUES
            {values}) v(SLOC, QTY)
    WHERE {src.where('L', 'listing')} AND L.MAJ_CAT IS NOT NULL{filt} AND ISNULL(v.QTY, 0) <> 0
)
{ins}MAJ_CAT, GRID_VAL, {werks_out}, SLOC, SUM(QTY)
FROM l GROUP BY MAJ_CAT, GRID_VAL{werks_gb}, SLOC"""


_locks_guard = threading.Lock()
_locks: Dict[tuple, threading.Lock] = {}


def _lock_for(key: tuple) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _scope_key(maj_cat: Optional[str], werks: Optional[str]) -> str:
    return f"W:{werks}" if werks else (maj_cat or ALL)


def _done(conn, batch_id: str, grid: str, scope: str) -> bool:
    return bool(conn.execute(text(f"""
        SELECT 1 FROM {SLOC_DONE_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g AND SCOPE = :s
    """), {"b": batch_id, "g": grid, "s": scope}).first())


def compute(conn, batch_id: str, grid: str = mar.MJ, maj_cat: Optional[str] = None,
            werks: Optional[str] = None, src: Optional["mar.Sources"] = None) -> int:
    """Write one scope's SLOC rows; returns the number of SLOC columns used."""
    t0 = time.time()
    src = src or mar.resolve_sources(conn, batch_id)
    if not src.listing:
        raise RuntimeError("no listing snapshot for this batch")
    g = next((x for x in mar.usable_grids(conn, src) if x["grid"] == grid), None)
    if not g:
        raise ValueError(f"grid {grid} is not available for this batch")
    scope = _scope_key(maj_cat, werks)
    if scope == ALL and grid != mar.MJ:
        raise ValueError("a grid other than MJ needs maj_cat or werks")
    params = src.bind(grid=grid, scope=scope, **({"mc": maj_cat} if maj_cat else {}),
                      **({"w": werks} if werks else {}))
    conn.execute(text(f"DELETE FROM {SLOC_TABLE} WHERE BATCH_ID = :bid AND GRID = :grid AND SCOPE = :scope"), params)
    conn.execute(text(f"DELETE FROM {SLOC_DONE_TABLE} WHERE BATCH_ID = :bid AND GRID = :grid AND SCOPE = :scope"), params)
    cols = sloc_columns(conn, src)
    if cols:
        kind = "werks" if werks else ("mc" if maj_cat else "*")
        conn.execute(text(sloc_sql(g, src, cols, kind, insert=True)), params)
    conn.execute(text(f"INSERT INTO {SLOC_DONE_TABLE} (BATCH_ID, GRID, SCOPE) VALUES (:bid, :grid, :scope)"), params)
    conn.commit()
    logger.info(f"[msa-alloc] sloc {batch_id} {grid} {scope}: {len(cols)} SLOCs in {time.time() - t0:.1f}s")
    return len(cols)


def sloc_rows(conn, batch_id: str, grid: str = mar.MJ, maj_cat: Optional[str] = None,
              werks: Optional[str] = None) -> List[Dict[str, Any]]:
    mar.ensure_tables(conn)
    scope = _scope_key(maj_cat, werks)
    if not _done(conn, batch_id, grid, scope):
        with _lock_for((batch_id, grid, scope)):
            if not _done(conn, batch_id, grid, scope):
                compute(conn, batch_id, grid, maj_cat, werks)
    rows = conn.execute(text(f"""
        SELECT MAJ_CAT, GRID_VAL, WERKS, SLOC, QTY FROM {SLOC_TABLE} WITH (NOLOCK)
        WHERE BATCH_ID = :b AND GRID = :g AND SCOPE = :s
    """), {"b": batch_id, "g": grid, "s": scope}).mappings().all()
    return [dict(r) for r in rows]
