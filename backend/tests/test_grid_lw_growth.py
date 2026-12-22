"""
LW_ACT_SL_GR_DGR growth on article-grain grids (port of the prod fix of
2026-10-16, ars_prod for_merge).

Before the fix, pivot_only grids (MJ_GEN_ART, MJ_SZ, MJ_VAR_ART) never got
the ARS_CALC_ST_MAJ_CAT lookup, so LW_ACT_SL_GR_DGR was missing there and
[L-7 DAYS SALE-Q] *= LW silently did nothing: Listing read raw L-7 (e.g.
HU54 / CLN_TOILET CLEANER, LW 0.1: 184 instead of 18.4, OPT_MBQ 377 vs 300).

No database: a fake connection answers INFORMATION_SCHEMA from an in-memory
schema and records every write, so the tests see which lookups run and
which columns each one joins. The UPDATE itself is checked on SQL Server in
test_grid_lw_growth_sqlserver.py.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Dict, List

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import grid_builder as gb  # noqa: E402

ST_MAJ_CAT_COLS = ["DISP_Q", "ACS_D", "ALC_D", "DPN", "SAL_D", "SAL_PD", "DISP_GR_DGR",
                   "LW_ACT_SL_GR_DGR", "BGT_SL_GR_DGR", "CONT"]
GEN_ART_HIER = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]
VAR_ART_HIER = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "ARTICLE_NUMBER", "CLR", "SZ"]
SZ_HIER = ["WERKS", "MAJ_CAT", "SZ"]
MJ_HIER = ["WERKS", "MAJ_CAT"]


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

    def _cols(self, table):
        return self.schema.get(table, [])

    def execute(self, stmt, params=None):
        sql, p = str(stmt), params or {}
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return _Result([(1 if p["tn"] in self.schema else 0,)])
        if "COLUMN_NAME = 'ST_CD'" in sql:
            return _Result([(1 if "ST_CD" in self._cols(p["tbl"]) else 0,)])
        if "COLUMN_NAME = :c" in sql:
            return _Result([(1 if p["c"] in self._cols(p["t"]) else 0,)])
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            return _Result([(c,) for c in self._cols(p["tbl"])])
        if sql.lstrip().upper().startswith("SELECT"):
            return _Result([(0,)])
        self.writes.append(" ".join(sql.split()))
        m = re.match(r"\s*ALTER TABLE \[(.+?)\] ADD \[(.+?)\]", sql)
        if m:
            self.schema.setdefault(m.group(1), []).append(m.group(2))
        return _Result([])

    def commit(self):
        pass


def _schema(out_table, hier):
    last = hier[-1]
    return {
        out_table: hier + ["L-7 DAYS SALE-Q", "STK_TTL", "V01"],
        "Master_ALC_INPUT_ST_MASTER": ["ST_CD", "LISTING"],
        "ARS_CALC_ST_MAJ_CAT": ["ST_CD", "MAJ_CAT"] + ST_MAJ_CAT_COLS,
        f"Master_CONT_{last}": ["ST_CD", "MAJ_CAT", last, "CONT"],
    }


def _joined(conn, lookup_table):
    """Columns the lookup UPDATE wrote, or None when that lookup never ran."""
    for w in conn.writes:
        if w.startswith("UPDATE O SET") and f"INNER JOIN [{lookup_table}] L" in w and "WHERE" not in w:
            return re.findall(r"O\.\[([^\]]+)\] = L\.\[\1\]", w.split(" FROM ")[0])
    return None


@pytest.fixture(autouse=True)
def _fixed_col_type(monkeypatch):
    monkeypatch.setattr(gb, "_get_col_type_sql", lambda conn, t, c: "FLOAT")


# ── Steps 1–3: which lookups run, with which columns ────────────────────────

@pytest.mark.parametrize("out_table,hier", [
    ("ARS_GRID_MJ_GEN_ART", GEN_ART_HIER),
    ("ARS_GRID_MJ_VAR_ART", VAR_ART_HIER),
    ("ARS_GRID_MJ_SZ", SZ_HIER),
])
def test_pivot_only_gets_st_maj_cat_minus_cont(out_table, hier):
    conn = FakeConn(_schema(out_table, hier))
    gb._apply_post_lookups(conn, out_table, hier, filters_only=True, skip_cont=True)

    assert _joined(conn, "Master_ALC_INPUT_ST_MASTER") == ["LISTING"]
    assert any(w.startswith(f"DELETE FROM [{out_table}]") for w in conn.writes), "LISTING filter must still run"
    assert _joined(conn, "ARS_CALC_ST_MAJ_CAT") == [c for c in ST_MAJ_CAT_COLS if c != "CONT"]
    assert not any("Master_CONT_" in w for w in conn.writes)
    assert "LW_ACT_SL_GR_DGR" in conn.schema[out_table]
    assert "CONT" not in conn.schema[out_table]


def test_article_grid_without_pivot_only_also_keeps_lw():
    conn = FakeConn(_schema("ARS_GRID_X_GEN_ART", GEN_ART_HIER))
    gb._apply_post_lookups(conn, "ARS_GRID_X_GEN_ART", GEN_ART_HIER, skip_cont=True)

    assert _joined(conn, "ARS_CALC_ST_MAJ_CAT") == [c for c in ST_MAJ_CAT_COLS if c != "CONT"]
    assert _joined(conn, "Master_CONT_CLR") is None
    assert "CONT" not in conn.schema["ARS_GRID_X_GEN_ART"]


def test_maj_grain_grid_lookups_unchanged():
    conn = FakeConn(_schema("ARS_GRID_MJ", MJ_HIER))
    gb._apply_post_lookups(conn, "ARS_GRID_MJ", MJ_HIER)

    assert _joined(conn, "ARS_CALC_ST_MAJ_CAT") == ST_MAJ_CAT_COLS
    assert _joined(conn, "Master_CONT_MAJ_CAT") == ["CONT"]


def test_filters_only_still_skips_unflagged_lookups(monkeypatch):
    extra = {"lookup_table": "ZZ_EXTRA", "columns": ["X"], "join_on": {"WERKS": "ST_CD"},
             "requires": ["WERKS"]}
    monkeypatch.setattr(gb, "POST_PIVOT_LOOKUPS", gb.POST_PIVOT_LOOKUPS + [extra])
    schema = _schema("ARS_GRID_MJ_GEN_ART", GEN_ART_HIER)
    schema["ZZ_EXTRA"] = ["ST_CD", "X"]
    conn = FakeConn(schema)
    gb._apply_post_lookups(conn, "ARS_GRID_MJ_GEN_ART", GEN_ART_HIER, filters_only=True, skip_cont=True)

    assert _joined(conn, "ZZ_EXTRA") is None
    assert _joined(conn, "ARS_CALC_ST_MAJ_CAT") is not None


def test_only_st_maj_cat_is_flagged_for_pivot_only():
    flagged = [c["lookup_table"] for c in gb.POST_PIVOT_LOOKUPS if c.get("run_on_pivot_only")]
    assert flagged == ["ARS_CALC_ST_MAJ_CAT"]


# ── Steps 4–6: every grid gets the growth exactly once ──────────────────────

@pytest.fixture
def calls(monkeypatch):
    log = []

    def lookups(conn, out_table, hier_cols, skip_cont=False, filters_only=False):
        log.append(("lookups", skip_cont, filters_only))
        return ["w-lookup"]

    def growth(conn, out_table):
        log.append(("growth",))
        return ["w-growth"]

    def calc(conn, out_table):
        log.append(("calc",))
        return ["w-calc"]

    monkeypatch.setattr(gb, "_apply_post_lookups", lookups)
    monkeypatch.setattr(gb, "_apply_lw_sale_growth", growth)
    monkeypatch.setattr(gb, "_calculate_grid_columns", calc)
    return log


@pytest.mark.parametrize("hier", [GEN_ART_HIER, VAR_ART_HIER, SZ_HIER])
def test_pivot_only_grid_steps(calls, hier):
    w = gb._apply_post_pivot_steps(None, {"pivot_only": True}, "T", hier)
    assert calls == [("lookups", True, True), ("growth",)]
    assert w == ["w-lookup", "w-growth"]


def test_non_pivot_article_grid_steps(calls):
    w = gb._apply_post_pivot_steps(None, {"pivot_only": False}, "T", GEN_ART_HIER)
    assert calls == [("lookups", True, False), ("growth",)]
    assert w == ["w-lookup", "w-growth"]


@pytest.mark.parametrize("hier", [MJ_HIER, ["WERKS", "MAJ_CAT", "CLR"], ["WERKS", "MAJ_CAT", "SZ"]])
def test_maj_grain_grid_steps(calls, hier):
    # growth runs inside _calculate_grid_columns for these grids
    w = gb._apply_post_pivot_steps(None, {"pivot_only": False}, "T", hier)
    assert calls == [("lookups", False, False), ("calc",)]
    assert w == ["w-lookup", "w-calc"]


def test_calculate_grid_columns_applies_growth_once(monkeypatch):
    n = []
    monkeypatch.setattr(gb, "_apply_lw_sale_growth", lambda conn, t: n.append(t) or [])
    conn = FakeConn({"ARS_GRID_MJ": MJ_HIER + ["L-7 DAYS SALE-Q", "LW_ACT_SL_GR_DGR"]})
    gb._calculate_grid_columns(conn, "ARS_GRID_MJ")
    assert n == ["ARS_GRID_MJ"]
    assert not any("LW_ACT_SL_GR_DGR" in w for w in conn.writes), "no inline copy of the growth left"


def test_growth_is_a_no_op_without_both_columns():
    for cols in (["L-7 DAYS SALE-Q"], ["LW_ACT_SL_GR_DGR"], []):
        conn = FakeConn({"T": cols})
        assert gb._apply_lw_sale_growth(conn, "T") == []
        assert conn.writes == []
