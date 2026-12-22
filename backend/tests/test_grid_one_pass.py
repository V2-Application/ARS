"""
Grid Builder one-pass build (Business Rule GB_ONE_PASS) — plain unit tests.

The one-pass build (app/services/grid_build_one_pass.py) carries copies of
the old UPDATE formulas and mirrors the old lookup list. These tests fail as
soon as grid_builder.py changes one of them without the one-pass copy, so the
two builds cannot drift apart silently. The SQL Server proof that both builds
give the same grid table is tests/test_grid_one_pass_sqlserver.py.
"""
from __future__ import annotations

import inspect
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import grid_builder as gb  # noqa: E402
from app.services import grid_build_one_pass as gbop  # noqa: E402


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _src(fn) -> str:
    return _ws(inspect.getsource(fn))


# ── formulas: the one-pass copies are the old UPDATE texts ──────────────────────

def test_mbq_raw_text_is_the_old_update():
    assert _ws(gbop.mbq_raw_sql("{_alc_col}")) in _src(gb._calculate_grid_columns)


def test_mbq_cont_text_is_the_old_update():
    assert _ws(gbop.MBQ_CONT_SQL) in _src(gb._calculate_grid_columns)


def test_str_text_is_the_old_update():
    assert _ws(gbop.str_sql("{_sale_q_col}")) in _src(gb._calculate_grid_columns)


def test_disp_q_text_is_the_old_update():
    assert _ws(gbop.DISP_Q_SQL) in _src(gb._calculate_grid_columns)


def test_lw_text_is_the_old_update():
    assert _ws(gbop.lw_sql("{_sale_q_col}")) in _src(gb._apply_lw_sale_growth)


def test_opt_cnt_uses_the_shared_builder():
    src = _src(gb._calculate_grid_columns)
    assert "one_growth.opt_cnt_sql(_acs_col, _one_growth)" in src
    assert 'opt_required = ["DISP_Q", "CONT", _acs_col] + ([] if _one_growth else ["DISP_GR_DGR"])' in src


def test_lookup_steps_are_the_old_ones():
    """The lookup / CO fallback / filter / 1-over-count / key-fill texts the
    planner mirrors are still the ones grid_builder.py runs."""
    lk = _src(gb._apply_post_lookups)
    for piece in (
        "UPDATE O SET {set_parts} FROM [{out_table}] O INNER JOIN [{lookup_table}] L WITH (NOLOCK) ON {join_parts}",
        "co_join_parts.append(f\"L.[ST_CD] = 'CO'\")",
        'null_check = " AND ".join(f"O.[{c}] IS NULL" for c in columns)',
        "WHERE ISNULL(CAST([{fcol}] AS NVARCHAR(50)), '') <> :fval",
        "UPDATE O SET O.[{col}] = CAST(1.0 / G.cnt AS FLOAT)",
        "if \"Master_CONT_\" in cfg.get(\"lookup_table\", \"\") and \"CONT\" in columns:",
        "if resolved_lkp.upper().endswith(actual_upper) or actual_upper.endswith(resolved_lkp.upper()):",
        "col_type = _get_col_type_sql(conn, lookup_table, col)",
    ):
        assert _ws(piece) in lk, piece
    build = _src(gb._build_and_run_grid)
    for piece in (
        "_run(conn, f\"UPDATE [{out_table}] SET [{c}] = 0 WHERE [{c}] IS NULL\")",
        "_run(conn, f\"UPDATE [{out_table}] SET [{c}] = 'NA' WHERE [{c}] IS NULL\")",
        "ROW_NUMBER() OVER (PARTITION BY {pk_cols_str} ORDER BY [STK_TTL] DESC) AS rn",
        "DELETE FROM CTE WHERE rn > 1",
        "_run(conn, f\"ALTER TABLE [{out_table}] ADD CONSTRAINT [{pk_name}] PRIMARY KEY ({pk_cols_str})\")",
    ):
        assert _ws(piece) in build, piece


def test_post_pivot_steps_order_is_the_old_one():
    src = _src(gb._apply_post_pivot_steps)
    assert 'is_article_grid = any(c in hier_cols for c in ["GEN_ART_NUMBER", "ARTICLE_NUMBER", "GEN_ART", "VAR_ART"])' in src
    assert gbop._ARTICLE_COLS == ["GEN_ART_NUMBER", "ARTICLE_NUMBER", "GEN_ART", "VAR_ART"]
    assert "_apply_post_lookups( conn, out_table, hier_cols, filters_only=True, skip_cont=True )" in src
    assert "warnings = _apply_post_lookups(conn, out_table, hier_cols, skip_cont=True)" in src
    assert "warnings.extend(_calculate_grid_columns(conn, out_table))" in src


def test_lookup_list_uses_only_known_keys():
    """A new kind of lookup entry (another key, another filter) needs the
    one-pass planner taught first — this fails until then."""
    known = {"lookup_table", "join_on", "columns", "requires", "filter", "run_on_pivot_only"}
    for cfg in gb.POST_PIVOT_LOOKUPS:
        assert set(cfg) <= known, cfg
        if cfg.get("filter"):
            assert set(cfg["filter"]) == {"column", "value"}, cfg


# ── SQL builders ─────────────────────────────────────────────────────────────────

def test_dup_key_sql_compares_like_the_join():
    sql = gbop._dup_key_sql("Master_CONT_M_VND_CD", [("NVARCHAR(200)", "ST_CD", "nvarchar"),
                                                       ("BIGINT", "VND_CD", "nvarchar"),
                                                       ("BIGINT", "X", "int")])
    assert "TRY_CAST(L.[VND_CD] AS BIGINT)" in sql
    assert "L.[ST_CD] IS NOT NULL" in sql and "L.[X] IS NOT NULL" in sql
    assert sql.endswith("HAVING COUNT(*) > 1")


def _plan():
    cols = [{"name": "WERKS", "upper": "WERKS", "cast": "NVARCHAR(200)", "ddl": "", "nullable": True},
            {"name": "GEN_ART_NUMBER", "upper": "GEN_ART_NUMBER", "cast": "BIGINT", "ddl": "", "nullable": True},
            {"name": "0001", "upper": "0001", "cast": "FLOAT", "ddl": "", "nullable": True},
            {"name": "STK_TTL", "upper": "STK_TTL", "cast": "FLOAT", "ddl": "", "nullable": True}]
    return gbop._Plan("ZZ_GRID", cols)


def test_final_sql_fills_keys_in_one_select():
    p = _plan()
    sql = _ws(p.final_sql(["WERKS", "GEN_ART_NUMBER"], {"GEN_ART_NUMBER"}))
    assert "ISNULL(V.[WERKS], 'NA') AS [WERKS]" in sql
    assert "ISNULL(V.[GEN_ART_NUMBER], 0) AS [GEN_ART_NUMBER]" in sql
    assert "V.[__gbrn] AS [__ord] INTO #gb_calc" in sql and "G.[__rn] AS [__gbrn]" in sql
    assert sql.endswith("WHERE 1 = 1")
    assert "ROW_NUMBER" not in sql            # no sort of the wide rows


def test_dedupe_is_the_old_statement():
    old = _src(gb._build_and_run_grid).replace("{pk_cols_str}", "{keys}").replace("[{out_table}]", "{CALC}")
    new = _src(gbop._prepare)
    piece = _ws("""
                ;WITH CTE AS (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY [STK_TTL] DESC) AS rn
                    FROM {CALC}
                )
                DELETE FROM CTE WHERE rn > 1""")
    assert piece in old and piece in new


def test_lookup_column_named_like_a_grid_column_falls_back():
    p = _plan()
    with pytest.raises(gbop.Fallback):
        p.add_column("STK_TTL", lambda: "FLOAT", lambda t: "")


def test_levels_read_the_level_below():
    p = _plan()
    p.add_column("LW_ACT_SL_GR_DGR", lambda: "FLOAT", lambda t: f"ALTER TABLE [ZZ_GRID] ADD [LW_ACT_SL_GR_DGR] {t} NULL")
    p.level([("LW_ACT_SL_GR_DGR", "CAST(2 AS FLOAT)")])
    p.level([("STK_TTL", "CAST([STK_TTL] * [LW_ACT_SL_GR_DGR] AS FLOAT)")])
    sql = _ws(p.render())
    assert sql.count("FROM (") == 2
    assert p.adds == ["ALTER TABLE [ZZ_GRID] ADD [LW_ACT_SL_GR_DGR] FLOAT NULL"]
    assert p.order == ["WERKS", "GEN_ART_NUMBER", "0001", "STK_TTL", "LW_ACT_SL_GR_DGR"]


# ── the switch ───────────────────────────────────────────────────────────────────

def test_rule_off_by_default():
    assert gbop.is_on() is False
    assert gb._one_pass_for({}) is False


def test_rule_on(business_rule):
    business_rule("GB_ONE_PASS")
    assert gbop.is_on() is True
    assert gb._one_pass_for({"grid_name": "X"}) is True


def test_pinned_value_wins(business_rule):
    business_rule("GB_ONE_PASS")
    assert gb._one_pass_for({"_one_pass": False}) is False
    business_rule("GB_ONE_PASS", active=False)
    assert gb._one_pass_for({"_one_pass": True}) is True


def test_rule_read_failure_means_off(monkeypatch):
    from app.services import business_rules as br

    def boom(*a, **k):
        raise RuntimeError("rules table unreachable")
    monkeypatch.setattr(br, "rule_flag", boom)
    assert gbop.is_on() is False


# ── Run All: pin once, biggest first only when ON ────────────────────────────────

def _run_all(monkeypatch, grids):
    started, seen = [], []

    def fake_single(g):
        started.append(g["grid_name"])
        seen.append((g.get("_one_pass"), g.get("_row_scope")))
        return {"grid_name": g["grid_name"], "status": "Success", "rows": 1, "error": None, "warnings": []}

    monkeypatch.setattr(gb, "get_data_engine", lambda: object())
    monkeypatch.setattr(gb, "_build_calc_table_once", lambda: ([], 0))
    monkeypatch.setattr(gb, "_grid_row_scope", lambda grid=None: "COMPANY")
    monkeypatch.setattr(gb, "_run_single_grid", fake_single)
    with gb._run_all_lock:
        gb._run_all_state.update({"running": True, "results": [], "error": None})
    gb._do_run_all_background(grids, workers=1)
    with gb._run_all_lock:
        results = [r["grid_name"] for r in gb._run_all_state["results"]]
    return started, seen, results


GRIDS = [{"grid_name": "MJ", "last_run_rows": 30000}, {"grid_name": "MJ_CLR", "last_run_rows": 6_000_000},
         {"grid_name": "NEW", "last_run_rows": None}, {"grid_name": "MJ_VAR_ART", "last_run_rows": 12_600_000},
         {"grid_name": "MJ_GEN_ART", "last_run_rows": 7_700_000}]


def test_run_all_off_keeps_seq_order(monkeypatch):
    started, seen, results = _run_all(monkeypatch, [dict(g) for g in GRIDS])
    assert started == [g["grid_name"] for g in GRIDS]
    assert seen == [(False, "COMPANY")] * len(GRIDS)
    assert results == [g["grid_name"] for g in GRIDS]


def test_run_all_on_starts_biggest_first(monkeypatch, business_rule):
    business_rule("GB_ONE_PASS")
    started, seen, results = _run_all(monkeypatch, [dict(g) for g in GRIDS])
    assert started == ["MJ_VAR_ART", "MJ_GEN_ART", "MJ_CLR", "MJ", "NEW"]
    assert seen == [(True, "COMPANY")] * len(GRIDS)
    assert results == [g["grid_name"] for g in GRIDS]          # shown in seq order as before
