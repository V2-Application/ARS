"""
SAL_PD NULL fix in ARS_CALC_ST_MAJ_CAT (2026-10-27).

Before: the ST_MAJ_CAT overlay skipped '0' for every column, but CM/NM sale
and days exist only in ST (CO_MAJ_CAT has none), so a 0 landed in CALC as
NULL and the SAL_PD formula went NULL (HA10 / MW_TEES_FS: CM 181.67 over 6
days, NM 0 over 4, ALC_D 10 -> NULL instead of 18.17; grid MBQ fell back to
display only).

No database: a fake connection answers INFORMATION_SCHEMA from an in-memory
schema and records every write, so the tests check the SQL each step emits.
The values themselves are checked on SQL Server in
test_grid_sal_pd_sqlserver.py.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import grid_calculations as gc  # noqa: E402

SALE_COLS = ["CM_SAL_Q", "CM_REM_D", "NM_SAL_Q", "NM_REM_D"]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalar(self):
        return self._rows[0][0] if self._rows else None

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    """INFORMATION_SCHEMA from `schema`; every write is recorded in `writes`."""

    def __init__(self, schema: Dict[str, List[str]]):
        self.schema = {t: list(c) for t, c in schema.items()}
        self.writes: List[str] = []

    def execute(self, stmt, params=None):
        sql, p = str(stmt), params or {}
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return _Result([(1 if p["t"] in self.schema else 0,)])
        if "COLUMN_NAME = :c" in sql:
            return _Result([(1 if p["c"] in self.schema.get(p["t"], []) else 0,)])
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            return _Result([(c,) for c in self.schema.get(p["t"], [])])
        if sql.lstrip().upper().startswith("SELECT"):
            return _Result([(0,)])
        self.writes.append(" ".join(sql.split()))
        m = re.match(r"\s*ALTER TABLE \[(.+?)\] ADD \[(.+?)\]", sql)
        if m:
            self.schema.setdefault(m.group(1), []).append(m.group(2))
        return _Result([])

    def commit(self):
        pass


def _flat(sql: str) -> str:
    return " ".join(sql.split())


def _overlay_filter(conn: FakeConn, col: str) -> str:
    """The NOT IN (...) list of the overlay UPDATE for `col`."""
    for w in conn.writes:
        if w.startswith(f"UPDATE C SET C.[{col}] = S.[{col}]"):
            return re.search(r"NOT IN (\(.*?\))", w).group(1)
    raise AssertionError(f"no overlay UPDATE for {col}")


# ── Overlay: 0 is copied for the sale columns only ──────────────────────────

def test_overlay_copies_zero_for_sale_columns_only():
    conn = FakeConn({
        "ARS_CALC_ST_MAJ_CAT": ["ST_CD", "MAJ_CAT", "I_ROD", "SL_CVR", "ALC_D", "SAL_PD", "SALE_COVER_SRC"],
        "Master_ALC_INPUT_ST_MAJ_CAT": ["ST_CD", "MAJ_CAT", "I_ROD", "SL_CVR", "DISP_Q"] + SALE_COLS,
    })
    steps: list = []
    gc._step_overlay_st_values(conn, steps)

    assert not [s for s in steps if s["status"] == "error"], steps
    for col in SALE_COLS:
        assert _overlay_filter(conn, col) == "('')", col
    # Every other column keeps "0 = not set, inherit the CO value".
    for col in ("I_ROD", "SL_CVR", "DISP_Q"):
        assert _overlay_filter(conn, col) == "('', '0')", col


# ── All four SAL_PD updates use the one shared formula ──────────────────────

def test_maj_cat_sal_pd_uses_shared_formula():
    conn = FakeConn({"ARS_CALC_ST_MAJ_CAT": ["ST_CD", "MAJ_CAT", "ALC_D", "SAL_PD"] + SALE_COLS})
    steps: list = []
    gc._step_sal_pd(conn, steps)

    want = _flat(gc._sal_pd_sql("[CM_SAL_Q]", "[CM_REM_D]", "[NM_SAL_Q]", "[NM_REM_D]", "[ALC_D]"))
    assert steps[-1]["status"] == "ok", steps
    assert conn.writes[-1] == f"UPDATE [ARS_CALC_ST_MAJ_CAT] SET [SAL_PD] = {want}"


def test_article_fallback_sal_pd_uses_shared_formula():
    conn = FakeConn({"ARS_CALC_ST_ART": ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "ALC_D", "SAL_PD"] + SALE_COLS})
    steps: list = []
    gc._step_art_sal_pd(conn, steps)

    want = _flat(gc._sal_pd_sql("[CM_SAL_Q]", "[CM_REM_D]", "[NM_SAL_Q]", "[NM_REM_D]", "[ALC_D]"))
    assert steps[-1]["step"] == "ART SAL_PD (fallback)" and steps[-1]["status"] == "ok", steps
    assert conn.writes[-1] == f"UPDATE [ARS_CALC_ST_ART] SET [SAL_PD] = {want}"


def test_article_sal_pd_from_sale_master_uses_shared_formula():
    conn = FakeConn({
        "ARS_CALC_ST_ART": ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "ALC_D", "SAL_PD"],
        "MASTER_GEN_ART_SALE": ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CM_SAL_Q", "NM_SAL_Q"],
        "Master_ALC_INPUT_ST_MAJ_CAT": ["ST_CD", "MAJ_CAT"] + SALE_COLS,
    })
    steps: list = []
    gc._step_art_sal_pd(conn, steps)

    want = _flat(gc._sal_pd_sql("SA.[CM_SAL_Q]", "ISNULL(MJ.[CM_REM_D], 0)",
                                "SA.[NM_SAL_Q]", "ISNULL(MJ.[NM_REM_D], 0)", "C.[ALC_D]"))
    assert steps[-1]["status"] == "ok", steps
    assert conn.writes[-1].startswith(f"UPDATE C SET C.[SAL_PD] = {want} FROM [ARS_CALC_ST_ART] C")


def test_master_gen_art_sale_sal_pd_uses_shared_formula():
    conn = FakeConn({
        "MASTER_GEN_ART_SALE": ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CM_SAL_Q", "NM_SAL_Q", "SAL_PD"],
        "ARS_CALC_ST_MAJ_CAT": ["ST_CD", "MAJ_CAT", "ALC_D", "CM_REM_D", "NM_REM_D"],
    })
    steps: list = []
    gc._step_master_sale_sal_pd(conn, steps)

    want = _flat(gc._sal_pd_sql("S.[CM_SAL_Q]", "MJ.[CM_REM_D]", "S.[NM_SAL_Q]", "MJ.[NM_REM_D]", "MJ.[ALC_D]"))
    assert steps[-1]["status"] == "ok", steps
    assert conn.writes[-1].startswith(f"UPDATE S SET S.[SAL_PD] = {want} FROM [MASTER_GEN_ART_SALE] S")
