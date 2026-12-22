"""
Listing — vw_master_product read once (listing_mp_lookup, FS-LAR-20).

Offline tests (no DB):
  * the SET list and the view-path statements are the pre-change SQL
  * the attribute columns stay Grid-Builder-dynamic
  * #lst_mp reads only the listing's articles (+ 0 for MIX lines), one row each
  * GEN_ART_DESC is only filled where still NULL (MIX lines keep 'MIX')
  * every failure falls back to the view path

    run with:  python -m pytest tests/test_listing_mp_lookup.py -v
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_mp_lookup as mp  # noqa: E402

TABLE = "ARS_LISTING"

HIERARCHIES = [
    ["WERKS", "MAJ_CAT"],
    ["WERKS", "MAJ_CAT", "MERGE_RNG_SEG"],
    ["WERKS", "MAJ_CAT", "RNG_SEG"],
    ["WERKS", "MAJ_CAT", "FIT"],
    ["WERKS", "MAJ_CAT", "M_YARN_02"],
    ["WERKS", "MAJ_CAT", "WEAVE_2"],
    ["WERKS", "MAJ_CAT", "FAB"],
    ["WERKS", "MAJ_CAT", "CLR"],
    ["WERKS", "MAJ_CAT", "M_VND_CD"],
]
VIEW_TYPES = {
    "ARTICLE_NUMBER": "bigint", "GEN_ART_NUMBER": "bigint", "GEN_ART_DESC": "nvarchar",
    "MAJ_CAT": "varchar", "CLR": "varchar", "SEG": "varchar", "MERGE_RNG_SEG": "nvarchar",
    "RNG_SEG": "nvarchar", "FIT": "nvarchar", "M_YARN_02": "nvarchar", "WEAVE_2": "nvarchar",
    "FAB": "nvarchar", "M_VND_CD": "nvarchar", "MACRO_MVGR": "nvarchar", "MRP_BAND": "int",
}
VIEW_ACTUAL = {k: k for k in VIEW_TYPES}
VIEW_ACTUAL["FAB"] = "Fab"           # real view names need not be upper case


def norm(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


# ── The pre-change listing.py code (main @ 64dae21), verbatim ───────────────
def original_needed(grid_hiers, mp_cols_set):
    listing_direct_cols = {"WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"}
    mp_needed_cols = set()
    for _h in grid_hiers:                                   # listing.py:2273-2281
        for hc in (_h or []):
            hcu = hc.upper()
            if hcu not in listing_direct_cols and hcu in mp_cols_set:
                mp_needed_cols.add(hcu)
    return mp_needed_cols


def original_set_parts(mp_needed_cols, mp_type_map, mp_actual_map):
    _NUM = {'bigint','int','smallint','tinyint','float','real','decimal','numeric','money','smallmoney'}
    set_parts = []
    for mc in mp_needed_cols:                               # listing.py:2306-2312
        actual = mp_actual_map.get(mc, mc)
        is_num = mp_type_map.get(mc, '') in _NUM
        if is_num:
            set_parts.append(f"L.[{mc}] = ISNULL(TRY_CAST(MP.[{actual}] AS BIGINT), 0)")
        else:
            set_parts.append(f"L.[{mc}] = ISNULL(LTRIM(RTRIM(CAST(MP.[{actual}] AS NVARCHAR(200)))), 'NA')")
    return set_parts


def original_preresolve_sql(set_parts, LISTING_TABLE=TABLE):
    return f"""
                        UPDATE L SET {', '.join(set_parts)}
                        FROM [{LISTING_TABLE}] L
                        INNER JOIN [vw_master_product] MP WITH (NOLOCK)
                            ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
                    """                                     # listing.py:2315-2320


def original_seg_sql(_seg_src, LISTING_TABLE=TABLE):
    return f"""
                        UPDATE L SET L.[SEG] = S.[SEG]
                        FROM [{LISTING_TABLE}] L
                        INNER JOIN (
                            SELECT [MAJ_CAT],
                                   MAX(LTRIM(RTRIM(CAST([SEG] AS NVARCHAR(50))))) AS SEG
                            FROM [{_seg_src}] WITH (NOLOCK)
                            WHERE [MAJ_CAT] IS NOT NULL AND [SEG] IS NOT NULL
                            GROUP BY [MAJ_CAT]
                        ) S ON LTRIM(RTRIM(CAST(L.[MAJ_CAT] AS NVARCHAR(200))))
                             = LTRIM(RTRIM(CAST(S.[MAJ_CAT] AS NVARCHAR(200))))
                    """                                     # listing.py:2596-2606


# ── Which columns — dynamic, same rule as before ────────────────────────────
def test_needed_columns_match_original_rule():
    cols = set(VIEW_TYPES)
    assert mp.mp_needed_columns(HIERARCHIES, cols) == original_needed(HIERARCHIES, cols)
    assert mp.mp_needed_columns(HIERARCHIES, cols) == \
        {"MERGE_RNG_SEG", "RNG_SEG", "FIT", "M_YARN_02", "WEAVE_2", "FAB", "M_VND_CD"}


def test_new_grid_builder_attribute_needs_no_code_change():
    cols = set(VIEW_TYPES)
    needed = mp.mp_needed_columns(HIERARCHIES + [["werks", "maj_cat", "macro_mvgr"]], cols)
    assert "MACRO_MVGR" in needed
    build = norm(" ".join(mp.mp_build_statements(TABLE, [VIEW_ACTUAL[c] for c in sorted(needed)], "GEN_ART_DESC")))
    assert "MP.[MACRO_MVGR] AS [MACRO_MVGR]" in build


def test_attribute_not_on_view_is_ignored():
    assert mp.mp_needed_columns([["WERKS", "MAJ_CAT", "NOT_ON_VIEW"]], set(VIEW_TYPES)) == set()


def test_set_parts_are_the_original_expressions():
    needed = mp.mp_needed_columns(HIERARCHIES + [["WERKS", "MAJ_CAT", "MRP_BAND"]], set(VIEW_TYPES))
    new = mp.mp_set_parts(needed, VIEW_TYPES, VIEW_ACTUAL)
    assert sorted(new) == sorted(original_set_parts(needed, VIEW_TYPES, VIEW_ACTUAL))
    assert "L.[MRP_BAND] = ISNULL(TRY_CAST(MP.[MRP_BAND] AS BIGINT), 0)" in new
    assert "L.[FAB] = ISNULL(LTRIM(RTRIM(CAST(MP.[Fab] AS NVARCHAR(200)))), 'NA')" in new


def test_legacy_preresolve_is_the_original_sql():
    parts = mp.mp_set_parts({"FAB", "FIT"}, VIEW_TYPES, VIEW_ACTUAL)
    assert norm(mp.legacy_preresolve_sql(TABLE, parts)) == norm(original_preresolve_sql(parts))


# ── #lst_mp ─────────────────────────────────────────────────────────────────
def test_build_reads_listing_articles_plus_zero_one_row_each():
    stmts = [norm(s) for s in mp.mp_build_statements(TABLE, ["Fab", "FIT"], "GEN_ART_DESC")]
    raw = next(s for s in stmts if "INTO #lst_mp_raw" in s)
    assert f"FROM [vw_master_product] MP WITH (NOLOCK)" in raw
    assert (f"MP.[ARTICLE_NUMBER] IN ( SELECT [GEN_ART_NUMBER] FROM [{TABLE}] "
            f"WHERE [GEN_ART_NUMBER] IS NOT NULL UNION SELECT 0)") in raw
    assert "PARTITION BY MP.[ARTICLE_NUMBER] ORDER BY CASE WHEN MP.[GEN_ART_DESC] IS NULL THEN 1 ELSE 0 END" in raw
    assert "MP.[GEN_ART_DESC] AS [GEN_ART_DESC], MP.[Fab] AS [Fab], MP.[FIT] AS [FIT]" in raw
    keep = next(s for s in stmts if "INTO #lst_mp FROM" in s)
    assert keep == ("SELECT [ARTICLE_NUMBER], [GEN_ART_DESC], [Fab], [FIT] "
                    "INTO #lst_mp FROM #lst_mp_raw WHERE [_RN] = 1")
    assert "CREATE UNIQUE CLUSTERED INDEX UX_lst_mp ON #lst_mp ([ARTICLE_NUMBER])" in stmts


def test_build_without_description_column():
    stmts = " ".join(norm(s) for s in mp.mp_build_statements(TABLE, ["FIT"], None))
    assert "GEN_ART_DESC" not in stmts


def test_combined_update_writes_attributes_and_null_descriptions_only():
    parts = mp.mp_set_parts({"FAB", "FIT"}, VIEW_TYPES, VIEW_ACTUAL)
    sql = norm(mp.mp_update_sql(TABLE, parts, with_desc=True))
    for p in parts:
        assert p in sql
    assert ("L.[GEN_ART_DESC] = CASE WHEN L.[GEN_ART_DESC] IS NULL AND MP.[GEN_ART_DESC] IS NOT NULL "
            "THEN MP.[GEN_ART_DESC] ELSE L.[GEN_ART_DESC] END") in sql
    assert "INNER JOIN #lst_mp MP ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]" in sql
    assert "GEN_ART_DESC" not in norm(mp.mp_update_sql(TABLE, parts, with_desc=False))


def test_desc_fill_sources_keep_mix_lines():
    for src, frm in (("#lst_mp", "INNER JOIN #lst_mp MP"),
                     ("vw_master_product", "INNER JOIN [vw_master_product] MP WITH (NOLOCK)")):
        sql = norm(mp.desc_fill_sql(TABLE, src))
        assert frm in sql
        assert sql.endswith("WHERE MP.[GEN_ART_DESC] IS NOT NULL AND L.[GEN_ART_DESC] IS NULL")


def test_lookup_covers():
    lk = {"cols": {"FAB", "FIT"}}
    assert mp.lookup_covers(lk, {"FAB"})
    assert not mp.lookup_covers(lk, {"FAB", "RNG_SEG"})
    assert not mp.lookup_covers(None, {"FAB"})


# ── #lst_seg — same aggregate, same join ────────────────────────────────────
def test_seg_lookup_is_the_original_aggregate_and_join():
    orig = norm(original_seg_sql("vw_master_product"))
    agg = norm(mp.seg_build_statements("vw_master_product")[1])
    assert agg.startswith("SELECT [MAJ_CAT], MAX(LTRIM(RTRIM(CAST([SEG] AS NVARCHAR(50))))) AS SEG,")
    assert ("FROM [vw_master_product] WITH (NOLOCK) WHERE [MAJ_CAT] IS NOT NULL AND [SEG] IS NOT NULL "
            "GROUP BY [MAJ_CAT]") in agg and "FROM [vw_master_product] WITH (NOLOCK) WHERE [MAJ_CAT] IS NOT NULL AND [SEG] IS NOT NULL GROUP BY [MAJ_CAT]" in orig
    upd = norm(mp.seg_update_sql(TABLE))
    assert "ON LTRIM(RTRIM(CAST(L.[MAJ_CAT] AS NVARCHAR(200)))) = S.MAJ_CAT_KEY" in upd
    assert "LTRIM(RTRIM(CAST([MAJ_CAT] AS NVARCHAR(200)))) AS MAJ_CAT_KEY" in agg


# ── Runner fallbacks (fake connection) ──────────────────────────────────────
class FakeResult:
    def __init__(self, v):
        self.v = v

    def scalar(self):
        return self.v


class FakeConn:
    def __init__(self, scalars=(3, 120)):
        self.rollbacks = 0
        self._scalars = list(scalars)

    def rollback(self):
        self.rollbacks += 1

    def execute(self, *_a, **_k):
        return FakeResult(self._scalars.pop(0) if self._scalars else 0)


class Recorder:
    def __init__(self, fail=lambda sql: False):
        self.sql, self.fail = [], fail

    def __call__(self, conn, sql):
        self.sql.append(norm(sql))
        if self.fail(norm(sql)):
            raise RuntimeError("boom")


def test_build_returns_lookup_with_counts():
    rec = Recorder()
    lk = mp.build_mp_lookup(FakeConn(scalars=(3, 120)), rec, TABLE, {"FAB"}, VIEW_ACTUAL)
    assert lk == {"cols": {"FAB"}, "has_desc": True, "desc_done": False, "articles": 120, "duplicates": 3}
    assert rec.sql[-1] == "IF OBJECT_ID('tempdb..#lst_mp_raw') IS NOT NULL DROP TABLE #lst_mp_raw"


def test_build_failure_returns_none_and_drops_temps():
    rec = Recorder(lambda s: "INTO #lst_mp_raw" in s)
    assert mp.build_mp_lookup(FakeConn(), rec, TABLE, {"FAB"}, VIEW_ACTUAL) is None
    assert "IF OBJECT_ID('tempdb..#lst_mp') IS NOT NULL DROP TABLE #lst_mp" in rec.sql


def _lookup(cols=("FAB", "FIT")):
    return {"cols": set(cols), "has_desc": True, "desc_done": False, "articles": 1, "duplicates": 0}


def test_preresolve_uses_lookup_and_writes_desc_in_same_pass():
    parts = mp.mp_set_parts({"FAB", "FIT"}, VIEW_TYPES, VIEW_ACTUAL)
    rec, lk = Recorder(), _lookup()
    assert mp.preresolve(FakeConn(), rec, TABLE, parts, {"FAB", "FIT"}, lk) == "#lst_mp"
    assert len(rec.sql) == 1 and "INNER JOIN #lst_mp MP" in rec.sql[0]
    assert lk["desc_done"]
    rec2 = Recorder()
    assert mp.finish_mp_lookup(FakeConn(), rec2, TABLE, lk) is None      # desc already written
    assert not any("SET L.[GEN_ART_DESC] = MP.[GEN_ART_DESC]" in s for s in rec2.sql)
    assert "IF OBJECT_ID('tempdb..#lst_mp') IS NOT NULL DROP TABLE #lst_mp" in rec2.sql


def test_preresolve_falls_back_to_view_then_desc_from_lookup():
    parts = mp.mp_set_parts({"FAB", "FIT"}, VIEW_TYPES, VIEW_ACTUAL)
    conn, lk = FakeConn(), _lookup()
    rec = Recorder(lambda s: "INNER JOIN #lst_mp MP" in s and "GEN_ART_DESC] = CASE" in s)
    assert mp.preresolve(conn, rec, TABLE, parts, {"FAB", "FIT"}, lk) == "vw_master_product"
    assert rec.sql[-1] == norm(original_preresolve_sql(parts))
    assert conn.rollbacks == 1 and not lk["desc_done"]
    assert mp.finish_mp_lookup(conn, rec, TABLE, lk) == "#lst_mp"


def test_preresolve_not_covered_uses_view_directly():
    parts = mp.mp_set_parts({"FAB", "RNG_SEG"}, VIEW_TYPES, VIEW_ACTUAL)
    rec = Recorder()
    assert mp.preresolve(FakeConn(), rec, TABLE, parts, {"FAB", "RNG_SEG"}, _lookup()) == "vw_master_product"
    assert rec.sql == [norm(original_preresolve_sql(parts))]


def test_rule_off_path_is_the_original_sql():
    parts = mp.mp_set_parts({"FAB"}, VIEW_TYPES, VIEW_ACTUAL)
    rec = Recorder()
    assert mp.preresolve(FakeConn(), rec, TABLE, parts, {"FAB"}, None) == "vw_master_product"
    assert rec.sql == [norm(original_preresolve_sql(parts))]
    assert mp.finish_mp_lookup(FakeConn(), rec, TABLE, None) is None
    assert len(rec.sql) == 1


def test_desc_fill_falls_back_to_view():
    rec = Recorder(lambda s: "INNER JOIN #lst_mp MP" in s)
    assert mp.finish_mp_lookup(FakeConn(), rec, TABLE, _lookup()) == "vw_master_product"


def test_seg_failure_reports_false_and_drops():
    rec = Recorder(lambda s: s.startswith("UPDATE L SET L.[SEG]"))
    assert mp.apply_seg_from_lookup(FakeConn(), rec, TABLE, "vw_master_product") is False
    assert rec.sql[-1] == "IF OBJECT_ID('tempdb..#lst_seg') IS NOT NULL DROP TABLE #lst_seg"
