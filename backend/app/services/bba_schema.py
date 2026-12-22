"""
BIN2BIN ALC — whole-bin allocation: table names and schema self-heal.

The DDL lives in ONE place, backend/scripts/042_bba_module.sql. This module
executes that file batch by batch (split on GO), the same way sz1_schema runs
039, so the migration and the self-heal cannot drift apart. Every statement
is guarded by IF OBJECT_ID(...) IS NULL: cheap once the tables exist.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine

# ── the module's own tables ─────────────────────────────────────────────────
SETTING = "ARS_BBA_SETTING"            # run + builder defaults
BUILD = "ARS_BBA_BUILD"                # one row per input build: SCOPE | INV | REQ | PACK
SCOPE_STORE = "ARS_BBA_SCOPE_STORE"    # 1A store list, per build
BIN = "ARS_BBA_BIN"                    # 1B one row per bin, per build
BIN_STOCK = "ARS_BBA_BIN_STOCK"        # 1B bin × article, per build
REQ_MJ = "ARS_BBA_REQ_MJ"              # 1C store × MAJ_CAT requirement, per build
REQ_SZ = "ARS_BBA_REQ_SZ"              # 1C store × MAJ_CAT × SZ requirement, per build
SESSION = "ARS_BBA_SESSION"            # one row per run
ALIGNED = "ARS_BBA_ALIGNED"            # session × bin × article sent whole to a store
UNALIGNED = "ARS_BBA_UNALIGNED"        # session × bin that stayed, and why
ELIG_LOG = "ARS_BBA_ELIG_LOG"          # session × pass × bin × candidate store
BIN_LOCK = "ARS_BBA_BIN_LOCK"          # bins held by approved sessions

ALL_TABLES: List[str] = [SETTING, BUILD, SCOPE_STORE, BIN, BIN_STOCK, REQ_MJ, REQ_SZ,
                         SESSION, ALIGNED, UNALIGNED, ELIG_LOG, BIN_LOCK]

# ── read-only sources ───────────────────────────────────────────────────────
STORE_VIEW = "VW_MASTER_STORE"                # shared view: listed stores (LISTING = 1) + plant master
STORE_MASTER = "Master_ALC_INPUT_ST_MASTER"   # the view's base
PLANT_MASTER = "GD_SF_STORE_PLANT_MASTER"     # Snowflake store plant master (Get Data), joined by the view
PRODUCT = "VW_MASTER_PRODUCT"
GRT_BIN_MASTER = "ARS_B2B_BIN_MASTER"         # GRT ALC's loaded Bin Master
GRT_BIN_PLAN = "ARS_B2B_BIN_PLAN"             # GRT ALC picks (ROW_TYPE = ALLOC)
GRT_SESSION = "ARS_B2B_SESSION"
GRID_MJ = "ARS_GRID_MJ"
SZ1_REQ_BASE = "ARS_SZ1_ST_MJ_SZ_REQ_BASE"
SZ1_BUILD = "ARS_SZ1_BUILD"

SOURCES: List[str] = [STORE_MASTER, PLANT_MASTER, GRT_BIN_MASTER, GRID_MJ]
SOURCE_VIEWS: List[str] = [STORE_VIEW]

_DDL_FILE = Path(__file__).resolve().parents[2] / "scripts" / "042_bba_module.sql"
_STORE_VIEW_FILE = Path(__file__).resolve().parents[2] / "sql" / "vw_master_store.sql"
_GO = re.compile(r"^\s*GO\s*$", re.IGNORECASE | re.MULTILINE)

_lock = threading.Lock()
_ensured = False
_view_ensured = False


def q(name: str) -> str:
    return f"[dbo].[{name}]"


def _batches() -> List[str]:
    sql = _DDL_FILE.read_text(encoding="utf-8")
    return [b.strip() for b in _GO.split(sql) if b.strip()]


def ensure_tables(force: bool = False) -> None:
    """Create any ARS_BBA_* table that is missing. Idempotent; once per process
    unless forced (BIN2BIN ALC → Repair tables)."""
    global _ensured
    if _ensured and not force:
        return
    with _lock:
        if _ensured and not force:
            return
        batches = _batches()
        with data_engine.begin() as conn:
            for b in batches:
                conn.execute(text(b))
        _ensured = True
        logger.info(f"[bba] schema ensured ({len(batches)} batches from {_DDL_FILE.name})")
    ensure_store_view(force)


def ensure_store_view(force: bool = False) -> None:
    """Create the shared view VW_MASTER_STORE from backend/sql/vw_master_store.sql
    when it is missing. Never alters an existing view: every module may read
    it, so a changed definition is applied by running that file by hand."""
    global _view_ensured
    if _view_ensured and not force:
        return
    with _lock:
        if _view_ensured and not force:
            return
        with data_engine.begin() as conn:
            if conn.execute(text("SELECT OBJECT_ID(:n, 'V')"), {"n": f"dbo.{STORE_VIEW}"}).scalar() is None:
                batch = next(b for b in _GO.split(_STORE_VIEW_FILE.read_text(encoding="utf-8"))
                             if "CREATE OR ALTER VIEW" in b)
                try:
                    conn.execute(text(batch.strip()))
                except Exception as e:  # noqa: BLE001 — name the file to fix
                    raise RuntimeError(f"View {STORE_VIEW} is missing and could not be created from "
                                       f"backend/sql/{_STORE_VIEW_FILE.name}: {e}") from e
                logger.info(f"[bba] created view {STORE_VIEW} from {_STORE_VIEW_FILE.name}")
        _view_ensured = True


def table_counts() -> Dict[str, Optional[int]]:
    """Row counts of the module's tables and its sources, from partition
    metadata (instant); views are counted (a few hundred rows). -1 = missing."""
    names = ALL_TABLES + SOURCES
    wanted = ", ".join(f"'{t}'" for t in names)
    with data_engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT t.name, SUM(p.rows)
              FROM sys.tables t
              JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0, 1)
             WHERE t.name IN ({wanted}) AND SCHEMA_NAME(t.schema_id) = 'dbo'
             GROUP BY t.name
        """)).fetchall()
        have = {r[0]: int(r[1] or 0) for r in rows}
        for v in SOURCE_VIEWS:
            have[v] = conn.execute(text(f"SELECT COUNT(*) FROM {q(v)}")).scalar() if exists(conn, v) else -1
    return {t: have.get(t, -1) for t in names + SOURCE_VIEWS}


def exists(conn, name: str) -> bool:
    return conn.execute(text("SELECT OBJECT_ID(:n)"), {"n": f"dbo.{name}"}).scalar() is not None


def columns(conn, name: str) -> List[str]:
    return [r[0] for r in conn.execute(text(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = 'dbo' AND TABLE_NAME = :n "
        "ORDER BY ORDINAL_POSITION"), {"n": name})]
