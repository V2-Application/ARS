"""
Listing Part 4e — single-pass grid REQ after excess (listing_grid_req).

Offline tests (no DB):
  * the legacy statement is the pre-change listing.py SQL, unchanged
  * the single pass uses the same SET expressions per grid (alias only)
  * the grid list is dynamic — a new Grid Builder grid needs no code change
  * a failed single pass never deducts a grid twice

    run with:  python -m pytest tests/test_listing_grid_req.py -v
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_grid_req as gr  # noqa: E402

TABLE = "ARS_LISTING"

# Today's 9 grids (prod log 2026-10-18) — hierarchy as in ARS_GRID_BUILDER.
GRIDS = {
    "MJ":               ["WERKS", "MAJ_CAT"],
    "MJ_MERGE_RNG_SEG": ["WERKS", "MAJ_CAT", "MERGE_RNG_SEG"],
    "MJ_RNG_SEG":       ["WERKS", "MAJ_CAT", "RNG_SEG"],
    "MJ_FIT":           ["WERKS", "MAJ_CAT", "FIT"],
    "MJ_M_YARN_02":     ["WERKS", "MAJ_CAT", "M_YARN_02"],
    "MJ_WEAVE_2":       ["WERKS", "MAJ_CAT", "WEAVE_2"],
    "MJ_FAB":           ["WERKS", "MAJ_CAT", "FAB"],
    "MJ_CLR":           ["WERKS", "MAJ_CAT", "CLR"],
    "MJ_M_VND_CD":      ["WERKS", "MAJ_CAT", "M_VND_CD"],
}


def listing_cols_for(grids):
    cols = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ART_EXCESS"]
    for g, hier in grids.items():
        p = gr.grid_prefix(g)
        cols += [f"{p}_STK_TTL", f"{p}_MBQ"]
        cols += [h for h in hier if h not in cols]
    return cols


def specs_for(grids):
    cols = listing_cols_for(grids)
    return [gr.grid_spec(g, h, cols) for g, h in grids.items()]


def norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


# ---------------------------------------------------------------------------
# The pre-change listing.py Part 4e body, verbatim (main @ 64dae21,
# listing.py:2755-2883) — the reference the legacy path must reproduce.
# ---------------------------------------------------------------------------
def original_sql(gname, ghier, listing_cols, LISTING_TABLE=TABLE):
    prefix = gname.upper()
    if prefix.startswith("MJ_"):
        prefix = prefix[3:]
    mbq_col = f"{prefix}_MBQ"
    stk_col = f"{prefix}_STK_TTL"
    req_col = f"{prefix}_REQ"
    group_cols = [
        h.upper() for h in ghier
        if h.upper() in {c.upper() for c in listing_cols}
        and h.upper() not in {"WERKS", "MAJ_CAT"}
    ]
    extra_sel  = (", " + ", ".join(f"[{c}]" for c in group_cols)) if group_cols else ""
    extra_join = (" AND " + " AND ".join(f"L.[{c}] = E.[{c}]" for c in group_cols)) if group_cols else ""
    deducted_stk = (
        f"CASE WHEN ISNULL(L.[{stk_col}], 0) - ISNULL(E.exc, 0) > 0 "
        f"THEN ROUND(ISNULL(L.[{stk_col}], 0) - ISNULL(E.exc, 0), 0) "
        f"ELSE 0 END"
    )
    if prefix == "MJ":
        with_exc_expr = (
            f"CASE WHEN ISNULL(L.[{mbq_col}], 0) - ISNULL(L.[{stk_col}], 0) > 0 "
            f"THEN ROUND(ISNULL(L.[{mbq_col}], 0) - ISNULL(L.[{stk_col}], 0), 0) "
            f"ELSE 0 END"
        )
        no_exc_expr = (
            f"CASE WHEN ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}) > 0 "
            f"THEN ROUND(ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}), 0) "
            f"ELSE 0 END"
        )
        min_expr = (
            f"CASE WHEN ({with_exc_expr}) < ({no_exc_expr}) "
            f"THEN ({with_exc_expr}) ELSE ({no_exc_expr}) END"
        )
        return f"""
                        ;WITH ExcessByGrid AS (
                            SELECT [WERKS], [MAJ_CAT]{extra_sel},
                                   SUM(ISNULL([ART_EXCESS], 0)) AS exc
                            FROM [{LISTING_TABLE}]
                            WHERE [WERKS] IS NOT NULL
                            GROUP BY [WERKS], [MAJ_CAT]{extra_sel}
                        )
                        UPDATE L SET
                            L.[MJ_STK_TTL_ORIG] = ISNULL(L.[{stk_col}], 0),
                            L.[MJ_REQ_WITH_EXC] = {with_exc_expr},
                            L.[MJ_REQ_NO_EXC]   = {no_exc_expr},
                            L.[{stk_col}]       = {deducted_stk},
                            L.[{req_col}]       = CASE WHEN ({min_expr}) > 0
                                                       THEN ({min_expr})
                                                       ELSE 0 END
                        FROM [{LISTING_TABLE}] L
                        LEFT JOIN ExcessByGrid E
                          ON L.[WERKS] = E.[WERKS]
                         AND L.[MAJ_CAT] = E.[MAJ_CAT]{extra_join}
                    """
    return f"""
                    ;WITH ExcessByGrid AS (
                        SELECT [WERKS], [MAJ_CAT]{extra_sel},
                               SUM(ISNULL([ART_EXCESS], 0)) AS exc
                        FROM [{LISTING_TABLE}]
                        WHERE [WERKS] IS NOT NULL
                        GROUP BY [WERKS], [MAJ_CAT]{extra_sel}
                    )
                    UPDATE L SET
                        L.[{stk_col}] = {deducted_stk},
                        L.[{req_col}] = CASE
                            WHEN ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}) > 0
                            THEN ROUND(ISNULL(L.[{mbq_col}], 0) - ({deducted_stk}), 0)
                            ELSE 0
                        END
                    FROM [{LISTING_TABLE}] L
                    LEFT JOIN ExcessByGrid E
                      ON L.[WERKS] = E.[WERKS]
                     AND L.[MAJ_CAT] = E.[MAJ_CAT]{extra_join}
                """


def original_set_clause_text(gname, ghier, listing_cols):
    """The SET list of the original statement (between SET and FROM)."""
    sql = norm(original_sql(gname, ghier, listing_cols))
    return sql.split("UPDATE L SET ", 1)[1].split(f" FROM [{TABLE}] L", 1)[0]


# ---------------------------------------------------------------------------
# Spec discovery
# ---------------------------------------------------------------------------
def test_grid_prefix():
    assert gr.grid_prefix("MJ") == "MJ"
    assert gr.grid_prefix("MJ_RNG_SEG") == "RNG_SEG"
    assert gr.grid_prefix("mj_fab") == "FAB"


def test_grid_spec_keys_drop_base_and_missing_cols():
    s = gr.grid_spec("MJ_FAB", ["werks", "MAJ_CAT", "fab", "NOT_ON_LISTING"],
                     ["WERKS", "MAJ_CAT", "FAB", "FAB_MBQ", "FAB_STK_TTL"])
    assert s["keys"] == ["FAB"]
    assert (s["prefix"], s["mbq_col"], s["stk_col"], s["req_col"]) == \
        ("FAB", "FAB_MBQ", "FAB_STK_TTL", "FAB_REQ")
    assert not s["is_mj"]
    assert gr.grid_spec("MJ", ["WERKS", "MAJ_CAT"], ["WERKS", "MAJ_CAT"])["keys"] == []


# ---------------------------------------------------------------------------
# Legacy path == pre-change SQL
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("gname", list(GRIDS))
def test_legacy_statement_is_the_original_sql(gname):
    cols = listing_cols_for(GRIDS)
    spec = gr.grid_spec(gname, GRIDS[gname], cols)
    assert norm(gr.legacy_grid_statement(spec, TABLE)) == norm(original_sql(gname, GRIDS[gname], cols))


def test_legacy_statement_multi_key_grid():
    grids = {"MJ_FAB_CLR": ["WERKS", "MAJ_CAT", "FAB", "CLR"]}
    cols = listing_cols_for(grids) + ["FAB_CLR_STK_TTL", "FAB_CLR_MBQ"]
    spec = gr.grid_spec("MJ_FAB_CLR", grids["MJ_FAB_CLR"], cols)
    assert spec["keys"] == ["FAB", "CLR"]
    assert norm(gr.legacy_grid_statement(spec, TABLE)) == \
        norm(original_sql("MJ_FAB_CLR", grids["MJ_FAB_CLR"], cols))


# ---------------------------------------------------------------------------
# Single pass — same expressions, dynamic shape
# ---------------------------------------------------------------------------
def test_single_pass_uses_the_original_set_expressions():
    cols = listing_cols_for(GRIDS)
    specs = specs_for(GRIDS)
    updates = gr.single_pass_update_statements(specs, TABLE)
    by_grid = {}
    for idxs, sql in updates:
        for i in idxs:
            by_grid[i] = norm(sql)
    for i, gname in enumerate(GRIDS):
        want = original_set_clause_text(gname, GRIDS[gname], cols).replace("E.exc", f"E{i}.exc")
        assert want in by_grid[i], f"{gname}: SET expressions differ from the original"
        on = " AND ".join(f"L.[{c}] = E{i}.[{c}]" for c in ["WERKS", "MAJ_CAT"] + specs[i]["keys"])
        assert f"LEFT JOIN #lst_exc_{i} E{i} ON {on}" in by_grid[i]


def test_prep_reads_only_excess_rows_with_union_of_keys():
    specs = specs_for(GRIDS)
    prep = [norm(s) for s in gr.single_pass_prep_statements(specs, TABLE)]
    exc = next(s for s in prep if s.startswith("SELECT") and "INTO #lst_exc FROM" in s)
    for k in ["CLR", "FAB", "FIT", "MERGE_RNG_SEG", "M_VND_CD", "M_YARN_02", "RNG_SEG", "WEAVE_2"]:
        assert f"[{k}]" in exc
    assert "ISNULL([ART_EXCESS], 0) <> 0" in exc
    assert f"FROM [{TABLE}]" in exc
    aggs = [s for s in prep if "INTO #lst_exc_" in s]
    assert len(aggs) == len(GRIDS)
    for i, s in enumerate(specs):
        agg = next(a for a in aggs if f"INTO #lst_exc_{i} " in a)
        assert "FROM #lst_exc GROUP BY" in agg          # never re-reads the listing
        assert agg.endswith("GROUP BY [WERKS], [MAJ_CAT]" + "".join(f", [{k}]" for k in s["keys"]))


def test_new_grid_builder_grid_needs_no_code_change():
    grids = dict(GRIDS, MJ_MACRO_MVGR=["WERKS", "MAJ_CAT", "MACRO_MVGR"])
    specs = specs_for(grids)
    prep = " ".join(norm(s) for s in gr.single_pass_prep_statements(specs, TABLE))
    assert "[MACRO_MVGR]" in prep and "INTO #lst_exc_9 " in prep
    updates = gr.single_pass_update_statements(specs, TABLE, chunk=6)
    assert [idxs for idxs, _ in updates] == [[0, 1, 2, 3, 4, 5], [6, 7, 8, 9]]
    last = norm(updates[-1][1])
    assert "L.[MACRO_MVGR_REQ] =" in last and "LEFT JOIN #lst_exc_9 E9" in last


def test_chunk_size_bounds_statement_count():
    specs = specs_for(GRIDS)
    assert len(gr.single_pass_update_statements(specs, TABLE, chunk=1)) == 9
    assert len(gr.single_pass_update_statements(specs, TABLE, chunk=100)) == 1


def test_blocker_none_for_todays_grids():
    assert gr.single_pass_blocker(specs_for(GRIDS)) is None


def test_blocker_two_grids_same_prefix():
    cols = listing_cols_for(GRIDS)
    specs = [gr.grid_spec("MJ_FAB", ["WERKS", "MAJ_CAT", "FAB"], cols),
             gr.grid_spec("FAB", ["WERKS", "MAJ_CAT", "FAB"], cols)]
    assert "FAB_STK_TTL" in gr.single_pass_blocker(specs)


def test_blocker_key_written_by_another_grid():
    cols = listing_cols_for(GRIDS) + ["FAB_REQ"]
    specs = [gr.grid_spec("MJ_FAB", ["WERKS", "MAJ_CAT", "FAB"], cols),
             gr.grid_spec("MJ_ODD", ["WERKS", "MAJ_CAT", "FAB_REQ"], cols)]
    assert "FAB_REQ" in gr.single_pass_blocker(specs)


# ---------------------------------------------------------------------------
# Runner — fallback never deducts a grid twice
# ---------------------------------------------------------------------------
class FakeConn:
    def __init__(self):
        self.rollbacks = 0

    def rollback(self):
        self.rollbacks += 1


class Recorder:
    """`run(conn, sql)` stand-in. fail_on(n, sql) → True raises."""
    def __init__(self, fail_on=None):
        self.sql = []
        self.fail_on = fail_on or (lambda n, sql: False)

    def __call__(self, conn, sql):
        n = len(self.sql)
        self.sql.append(norm(sql))
        if self.fail_on(n, norm(sql)):
            raise RuntimeError("boom")


def legacy_grids_run(rec, specs):
    """Grid indexes whose legacy statement was executed."""
    out = []
    for sql in rec.sql:
        if "ExcessByGrid" in sql:
            out += [i for i, s in enumerate(specs)
                    if norm(gr.legacy_grid_statement(s, TABLE)) == sql]
    return out


def updates_run(rec):
    return [s for s in rec.sql if s.startswith("UPDATE L SET") and "#lst_exc_" in s]


def test_runner_single_pass_happy_path():
    specs = specs_for(GRIDS)
    rec = Recorder()
    log, mode = gr.apply_grid_excess_req(FakeConn(), rec, TABLE, specs)
    assert mode == "single-pass"
    assert legacy_grids_run(rec, specs) == []
    assert len(updates_run(rec)) == 2
    assert log == [gr.req_log_label(s) for s in specs]
    assert log[0] == "MJ_REQ=MIN(WITH_EXC,NO_EXC) by WERKS,MAJ_CAT"
    assert log[-1] == "M_VND_CD_REQ(by WERKS,MAJ_CAT,M_VND_CD)"
    # temp tables dropped at the end
    for t in gr.temp_tables(specs):
        assert f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}" in rec.sql[-len(specs) - 1:]


def test_runner_failure_in_second_update_runs_legacy_only_for_unwritten_grids():
    specs = specs_for(GRIDS)
    seen = {"updates": 0}

    def fail(n, sql):
        if sql.startswith("UPDATE L SET") and "#lst_exc_" in sql:
            seen["updates"] += 1
            return seen["updates"] == 2
        return False

    conn = FakeConn()
    rec = Recorder(fail)
    log, mode = gr.apply_grid_excess_req(conn, rec, TABLE, specs, chunk=6)
    assert mode == "single-pass+legacy"
    assert legacy_grids_run(rec, specs) == [6, 7, 8]      # chunk 1 (0-5) is NOT re-deducted
    assert conn.rollbacks == 1
    assert log == [gr.req_log_label(s) for s in specs]


def test_runner_failure_in_prep_runs_legacy_for_all():
    specs = specs_for(GRIDS)
    rec = Recorder(lambda n, sql: "INTO #lst_exc_3" in sql)
    log, mode = gr.apply_grid_excess_req(FakeConn(), rec, TABLE, specs)
    assert mode == "legacy"
    assert updates_run(rec) == []
    assert legacy_grids_run(rec, specs) == list(range(9))
    assert len(log) == 9


def test_runner_rule_off_is_legacy_only():
    specs = specs_for(GRIDS)
    rec = Recorder()
    log, mode = gr.apply_grid_excess_req(FakeConn(), rec, TABLE, specs, single_pass=False)
    assert mode == "legacy"
    assert not any("#lst_exc" in s for s in rec.sql)
    assert legacy_grids_run(rec, specs) == list(range(9))


def test_runner_legacy_grid_failure_keeps_other_grids():
    specs = specs_for(GRIDS)
    bad = norm(gr.legacy_grid_statement(specs[2], TABLE))
    rec = Recorder(lambda n, sql: sql == bad)
    log, mode = gr.apply_grid_excess_req(FakeConn(), rec, TABLE, specs, single_pass=False)
    assert gr.req_log_label(specs[2]) not in log
    assert len(log) == 8


def test_runner_blocked_single_pass_goes_legacy():
    cols = listing_cols_for(GRIDS)
    specs = [gr.grid_spec("MJ_FAB", ["WERKS", "MAJ_CAT", "FAB"], cols),
             gr.grid_spec("FAB", ["WERKS", "MAJ_CAT", "FAB"], cols)]
    rec = Recorder()
    _, mode = gr.apply_grid_excess_req(FakeConn(), rec, TABLE, specs)
    assert mode == "legacy"
    assert not any("#lst_exc" in s for s in rec.sql)
    # both grids generate the same statement — two runs, one per grid, in order
    assert [s for s in rec.sql if "ExcessByGrid" in s] == \
        [norm(gr.legacy_grid_statement(s, TABLE)) for s in specs]


def test_runner_no_grids():
    rec = Recorder()
    assert gr.apply_grid_excess_req(FakeConn(), rec, TABLE, []) == ([], "legacy")
    assert rec.sql == []
