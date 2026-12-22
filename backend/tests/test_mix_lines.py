"""
MIX lines by MIX-LINE AGGREGATION + MIX factor (option slot plan Phase 2).

MAJ only must give exactly today's Part 3.7 strings; MAJ + RNG adds the range
segment; Part 4 pre-resolve keeps a MIX line's segment only when asked. The
SQL values are checked on a real SQL Server in test_mix_lines_sqlserver.py.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import mix_factor as mf  # noqa: E402
from app.services import mix_lines as ml  # noqa: E402
from app.services.listing_mp_lookup import mp_set_parts  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
LISTING_PY = os.path.join(APP, "api", "v1", "endpoints", "listing.py")


def _src(*parts):
    return open(os.path.join(APP, *parts), encoding="utf-8").read()


def _ws(s):
    return " ".join(s.split())


# ── the page setting ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("value, mode, unknown", [
    ("st_maj_rng", "st_maj_rng", False), ("ST_MAJ", "st_maj", False), ("each", "each", False),
    ("aggregate", "st_maj", False), ("mark", "each", False),       # legacy names
    (None, "st_maj_rng", False), ("", "st_maj_rng", False),
    ("by_vendor", "st_maj_rng", True),
])
def test_normalise_mode(value, mode, unknown):
    assert ml.normalise_mode(value) == (mode, unknown)


def test_only_maj_rng_splits_by_segment():
    assert [m for m in ml.MODES if ml.by_segment(m)] == ["st_maj_rng"]


# ── Part 3.7 SQL ──────────────────────────────────────────────────────────────
def test_maj_only_is_todays_grouping():
    p = ml.staging_parts(False)
    # main @ dd77ade, listing.py Part 3.7
    assert p == {"select": "CAST(NULL AS NVARCHAR(100)) AS [RNG_SEG]", "join": "",
                 "group_by": "L.[WERKS], L.[MAJ_CAT]",
                 "label": "per (WERKS, MAJ_CAT) — max 1 MIX per store×MAJ_CAT"}
    assert ml.dupes_sql("ARS_LISTING", False) == (
        "SELECT COUNT(*) FROM (SELECT [WERKS], [MAJ_CAT], COUNT(*) AS cnt "
        "FROM [ARS_LISTING] WHERE [OPT_TYPE] = 'MIX' "
        "GROUP BY [WERKS], [MAJ_CAT] HAVING COUNT(*) > 1) X")


def test_maj_rng_groups_by_segment():
    p = ml.staging_parts(True)
    assert p["group_by"] == "L.[WERKS], L.[MAJ_CAT], S.[RNG_SEG]"
    assert p["join"] == "LEFT JOIN #mix_seg S ON S.[ARTICLE_NUMBER] = L.[GEN_ART_NUMBER]"
    assert "[RNG_SEG]" in ml.dupes_sql("ARS_LISTING", True)


def test_staging_query_is_todays_for_maj_only():
    sql = ml.staging_select_sql("ARS_LISTING", "#mix_agg", "MAX(TRY_CAST(C.[ACS_D] AS FLOAT))",
                                "MAX(TRY_CAST(C.[ALC_D] AS FLOAT))", "", ml.staging_parts(False),
                                ", SUM(ISNULL([L].[STK_TTL], 0)) AS [STK_TTL]", "LEFT JOIN C")
    legacy = """SELECT L.[WERKS], MAX(L.[RDC]) AS [RDC], L.[MAJ_CAT], CAST(0 AS BIGINT) AS [GEN_ART_NUMBER],
        CAST('MIX' AS NVARCHAR(100)) AS [CLR], CAST('MIX' AS NVARCHAR(500)) AS [GEN_ART_DESC],
        CAST(0 AS BIT) AS [IS_NEW], CAST('MIX' AS NVARCHAR(10)) AS [OPT_TYPE],
        CAST(MAX(TRY_CAST(C.[ACS_D] AS FLOAT)) AS FLOAT) AS [ACS_D],
        CAST(MAX(TRY_CAST(C.[ALC_D] AS FLOAT)) AS FLOAT) AS [ALC_D],
        CAST(NULL AS NVARCHAR(100)) AS [RNG_SEG] , SUM(ISNULL([L].[STK_TTL], 0)) AS [STK_TTL]
        INTO #mix_agg FROM [ARS_LISTING] L LEFT JOIN C WHERE L.[OPT_TYPE] = 'MIX'
        GROUP BY L.[WERKS], L.[MAJ_CAT]"""
    assert _ws(sql) == _ws(legacy)


def test_segment_lookup_uses_the_pre_resolve_value():
    stm = ml.seg_lookup_statements("ARS_LISTING", "#lst_mp")
    body = _ws(stm[1])
    assert "ISNULL(LTRIM(RTRIM(CAST(MP.[RNG_SEG] AS NVARCHAR(200)))), 'NA') AS [RNG_SEG]" in body
    assert "FROM #lst_mp MP" in body and "WITH (NOLOCK)" not in body
    assert "WHERE [OPT_TYPE] = 'MIX' AND [GEN_ART_NUMBER] IS NOT NULL" in body
    view = _ws(ml.seg_lookup_statements("ARS_LISTING", "vw_master_product", "Rng_Seg")[1])
    assert "FROM [vw_master_product] MP WITH (NOLOCK)" in view and "MP.[Rng_Seg]" in view
    # same text as the Part 4 pre-resolve SET for a text column
    pre = mp_set_parts({"RNG_SEG"}, {"RNG_SEG": "nvarchar"}, {"RNG_SEG": "RNG_SEG"})[0]
    assert pre.endswith(ml.seg_value_sql("MP.[RNG_SEG]"))


class _FakeConn:
    def __init__(self, seg_col="RNG_SEG", fail_on=()):
        self.seg_col, self.fail_on, self.sql, self.rolled = seg_col, fail_on, [], 0

    def execute(self, stmt, params=None):
        class R:
            def __init__(s, v): s.v = v
            def fetchone(s): return s.v
        return R((self.seg_col,) if self.seg_col else None)

    def rollback(self):
        self.rolled += 1


def _runner(conn, sql):
    if any(f in sql for f in conn.fail_on):
        raise RuntimeError("boom")
    conn.sql.append(sql)


def test_build_seg_lookup_prefers_lst_mp_then_view_then_gives_up():
    c = _FakeConn()
    assert ml.build_seg_lookup(c, _runner, "ARS_LISTING", {"cols": {"RNG_SEG", "FAB"}}) == "#lst_mp"
    c = _FakeConn()
    assert ml.build_seg_lookup(c, _runner, "ARS_LISTING", {"cols": {"FAB"}}) == "vw_master_product"
    assert ml.build_seg_lookup(_FakeConn(), _runner, "ARS_LISTING", None) == "vw_master_product"
    c = _FakeConn(fail_on=("FROM #lst_mp",))
    assert ml.build_seg_lookup(c, _runner, "ARS_LISTING", {"cols": {"RNG_SEG"}}) == "vw_master_product"
    assert c.rolled == 1
    c = _FakeConn(fail_on=("SELECT X.",))
    assert ml.build_seg_lookup(c, _runner, "ARS_LISTING", {"cols": {"RNG_SEG"}}) is None
    assert ml.build_seg_lookup(_FakeConn(seg_col=None), _runner, "ARS_LISTING", None) is None


# ── Part 4 pre-resolve keeps the MIX line's segment ───────────────────────────
def test_pre_resolve_unchanged_without_keep():
    tm = {"RNG_SEG": "nvarchar", "M_VND_CD": "bigint"}
    am = {"RNG_SEG": "RNG_SEG", "M_VND_CD": "M_VND_CD"}
    assert mp_set_parts({"RNG_SEG", "M_VND_CD"}, tm, am) == [
        "L.[M_VND_CD] = ISNULL(TRY_CAST(MP.[M_VND_CD] AS BIGINT), 0)",
        "L.[RNG_SEG] = ISNULL(LTRIM(RTRIM(CAST(MP.[RNG_SEG] AS NVARCHAR(200)))), 'NA')",
    ]
    kept = mp_set_parts({"RNG_SEG", "M_VND_CD"}, tm, am, keep_on_mix=("RNG_SEG",))
    assert kept[0] == "L.[M_VND_CD] = ISNULL(TRY_CAST(MP.[M_VND_CD] AS BIGINT), 0)"
    assert kept[1] == ("L.[RNG_SEG] = CASE WHEN L.[OPT_TYPE] = 'MIX' AND L.[GEN_ART_NUMBER] = 0 "
                       "THEN L.[RNG_SEG] ELSE ISNULL(LTRIM(RTRIM(CAST(MP.[RNG_SEG] AS NVARCHAR(200)))), 'NA') END")


# ── listing.py wiring ─────────────────────────────────────────────────────────
def test_listing_follows_the_page_setting():
    src = _src("api", "v1", "endpoints", "listing.py")
    i37 = src.index("# ── PART 3.7: MIX handling")
    i4 = src.index("# ── PART 4: Add CONT, MBQ, OPT_CNT, DISP_Q")
    part = src[i37:i4]
    assert "mix_lines.normalise_mode(req.mix_mode)" in part
    assert "mix_lines.build_seg_lookup(conn, _run, LISTING_TABLE, mp_lookup)" in part
    assert "mix_lines.staging_select_sql(" in part and "mix_lines.dupes_sql(" in part
    assert 'rng_select_col = "CAST(NULL AS NVARCHAR(100)) AS [RNG_SEG]"' not in part   # no fixed grain
    # the segment lookup is built before the MIX rows are deleted
    assert part.index("build_seg_lookup") < part.index("DELETE FROM [{LISTING_TABLE}] WHERE [OPT_TYPE] = 'MIX'")
    assert 'keep_on_mix=(("RNG_SEG",) if _mix_by_seg else ())' in src[i4:]


def test_mix_factor_setting_is_saved_audited_and_kept():
    src = _src("api", "v1", "endpoints", "listing.py")
    assert '"mix_factor": str(mix_factor.DEFAULT),' in src             # page default 1.2
    assert '"mix_factor": str(req.mix_factor),' in src                 # saved at run start
    assert '("LISTING",    "mix_factor",            str(req.mix_factor)),' in src
    assert '("MIX_FACTOR", _c, str(_v)) for _c, _v in sorted(_mix_f_cats.items())' in src
    # read once per run; the retry of failed MAJ_CATs reads it once more (open-slot
    # fill counts walls with the MIX factors, point 6) — never per MAJ_CAT
    gen = src[src.index("def generate_listing"):src.index("def retry_failed")] \
        if "def retry_failed" in src else src
    assert gen.count("mix_factor.load(") == 1
    assert src.count("mix_factor.load(") == 2
    keep = re.search(r"_FINAL_KEEP_COLS = \{(.*?)\n\}", src, re.S).group(1)
    assert '"MIX_F"' in keep
    non_sloc = re.search(r"non_sloc = \{(.*?)\}", src, re.S).group(1)
    assert '"MIX_F"' in non_sloc                                         # not a SLOC stock column


def test_mix_lines_stay_out_of_allocation():
    # MIX lines are never allocated: R02 keeps them off the listed table and the
    # engine loads listed rows only — the grain of the MIX lines cannot move a piece.
    new = _src("services", "rule_engine_new.py")
    assert "RULE_R02_NOT_MIX          = True" in new
    assert "CASE WHEN ISNULL([OPT_TYPE],'') = 'MIX' THEN 'R02_NOT_MIX;' ELSE '' END" in new
    pandas = _src("services", "rule_engine_pandas.py")
    assert 'where_w = "WHERE LISTED_FLAG = 1"' in pandas


# ── MIX factor ────────────────────────────────────────────────────────────────
def test_mix_factor_bounds():
    assert mf.DEFAULT == 1.2 and (mf.MIN, mf.MAX) == (0.5, 5.0)
    assert mf.validate("1.234") == 1.23 and mf.validate(5) == 5.0 and mf.validate(0.5) == 0.5
    for bad in (0.49, 5.01, "x", None, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            mf.validate(bad)
    assert mf.clean_cat("  YBW_PYJAMA ") == "YBW_PYJAMA"
    with pytest.raises(ValueError):
        mf.clean_cat("  ")


def test_run_request_takes_the_default_and_rejects_bad_values():
    from app.api.v1.endpoints.listing import GenerateRequest
    kw = dict(stock_consider_dt="2026-12-04", picking_dt="2026-12-04", alloc_type="FRESH")
    assert GenerateRequest(**kw).mix_factor == 1.2
    assert GenerateRequest(mix_factor=1.5, **kw).mix_factor == 1.5
    with pytest.raises(Exception):
        GenerateRequest(mix_factor=0, **kw)


def test_times_are_ist():
    src = _src("services", "mix_factor.py")
    assert "SYSDATETIME()" in src and "SYSUTCDATETIME" not in src and "GETUTCDATE" not in src
