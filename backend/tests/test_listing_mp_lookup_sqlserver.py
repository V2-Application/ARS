"""
vw_master_product read once (FS-LAR-20) — old vs new on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_listing_mp_lookup_sqlserver.py -v

Replays the listing steps that touch the product master, in run order:
  3.6  GEN_ART_DESC        3.7  MIX rows collapsed to GEN_ART_NUMBER 0 lines
  4    attribute pre-resolve   4c  SEG per MAJ_CAT
once the old way (view joins) and once the new way (#lst_mp / #lst_seg),
through SQLAlchemy + db_helpers.run_sql like Part 4 itself, on a synthetic
listing and a stand-in view (#vw_mp) with NULLs, padded text, articles the
listing lacks, listing articles the view lacks, and an ARTICLE_NUMBER 0 row.
Everything is a session temp table — nothing persists.
"""
from __future__ import annotations

import os
import random
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_mp_lookup as mp  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

VIEW = "#vw_mp"
HIERARCHIES = [["WERKS", "MAJ_CAT"], ["WERKS", "MAJ_CAT", "FAB"], ["WERKS", "MAJ_CAT", "RNG_SEG"],
               ["WERKS", "MAJ_CAT", "FIT"], ["WERKS", "MAJ_CAT", "M_VND_CD"],
               ["WERKS", "MAJ_CAT", "MRP_BAND"], ["WERKS", "MAJ_CAT", "CLR"]]
VIEW_TYPES = {"ARTICLE_NUMBER": "bigint", "GEN_ART_DESC": "nvarchar", "MAJ_CAT": "varchar",
              "SEG": "varchar", "FAB": "nvarchar", "RNG_SEG": "nvarchar", "FIT": "nvarchar",
              "M_VND_CD": "nvarchar", "MRP_BAND": "int", "CLR": "varchar"}
VIEW_ACTUAL = {k: k for k in VIEW_TYPES}
MAJ_CATS = ["M_JEANS", "M_TEES_HS", "L_TOP", "IBW_B_SUIT", "KB_SHORTS"]


# ── The pre-change SQL (main @ 64dae21), verbatim ───────────────────────────
def old_desc_sql(LISTING_TABLE, view):                       # listing.py:2005-2011
    return f"""
                    UPDATE L SET L.[GEN_ART_DESC] = MP.[GEN_ART_DESC]
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [{view}] MP WITH (NOLOCK)
                        ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
                    WHERE MP.[GEN_ART_DESC] IS NOT NULL
                """


def old_seg_sql(LISTING_TABLE, _seg_src):                    # listing.py:2595-2606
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
                    """


# ── fixtures ────────────────────────────────────────────────────────────────
def _view_rows(seed=11, dup_article=None):
    rnd = random.Random(seed)
    pad = lambda s: rnd.choice(["", " ", "  "]) + s + rnd.choice(["", " "])  # noqa: E731
    rows = []
    for a in list(range(1000, 1800)) + list(range(5000, 5050)):     # 5000+ never on the listing
        mc = rnd.choice(MAJ_CATS)
        if mc == "KB_SHORTS":
            mc = "  KB_SHORTS"                                       # only ever leading-padded
        rows.append((
            a,
            None if rnd.random() < 0.1 else f"Desc {a}",
            mc,
            None if rnd.random() < 0.2 else rnd.choice(["APP", "GM", " APP ", "NA"]),
            None if rnd.random() < 0.1 else pad(rnd.choice(["COT", "DEN", "LIN", "POL"])),
            None if rnd.random() < 0.05 else rnd.choice(["E", "V", "P", "SP"]),
            None if rnd.random() < 0.3 else rnd.choice(["SLIM", "REG"]),
            rnd.choice(["V1", "V2", "V3"]),
            None if rnd.random() < 0.1 else rnd.randint(1, 9),
            "RED",
        ))
    # MAS rows with a NULL article become ARTICLE_NUMBER 0 in the real view —
    # Part 3.7's MIX lines (GEN_ART_NUMBER 0) join to it.
    rows.append((0, "ZERO DESC", "M_JEANS", "GM", "ZERO_FAB", "E", None, "V9", 4, "RED"))
    if dup_article is not None:
        rows.append((dup_article, None, "M_JEANS", "APP", "DUP_FAB", "V", "REG", "V1", 1, "RED"))
    return rows


def _listing_rows(seed=5, n=4000):
    rnd = random.Random(seed)
    stores = [f"HS{i:02d}" for i in range(12)]
    rows = []
    for _ in range(n):
        rows.append((
            rnd.choice(stores), "DW01",
            rnd.choice(["M_JEANS", "M_TEES_HS", "L_TOP", "IBW_B_SUIT", "KB_SHORTS"]),
            None if rnd.random() < 0.01 else rnd.randint(900, 1899),  # 900-999 and 1800-1899 not on view
            rnd.choice(["RED", "BLU"]),
            "MIX" if rnd.random() < 0.3 else rnd.choice(["RL", "TBC", "TBL"]),
            float(rnd.randint(0, 40)),
        ))
    return rows


@pytest.fixture(scope="module")
def eng():
    from sqlalchemy import create_engine
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    yield e
    e.dispose()


def _setup(c, run, dup_article=None):
    from sqlalchemy import text
    run(c, mp.drop_if_exists(VIEW))
    run(c, f"""CREATE TABLE {VIEW} (ARTICLE_NUMBER BIGINT, GEN_ART_DESC NVARCHAR(200),
        MAJ_CAT VARCHAR(100), SEG VARCHAR(20), FAB NVARCHAR(50), RNG_SEG NVARCHAR(10),
        FIT NVARCHAR(20), M_VND_CD NVARCHAR(20), MRP_BAND INT, CLR VARCHAR(20))""")
    c.execute(text(f"INSERT INTO {VIEW} VALUES (:a,:d,:m,:s,:f,:r,:t,:v,:b,:c)"),
              [dict(zip("admsfrtvbc", r)) for r in _view_rows(dup_article=dup_article)])
    run(c, mp.drop_if_exists("#src"))
    run(c, """CREATE TABLE #src (WERKS NVARCHAR(50), RDC NVARCHAR(50), MAJ_CAT NVARCHAR(100),
        GEN_ART_NUMBER BIGINT NULL, CLR NVARCHAR(100), OPT_TYPE NVARCHAR(10), STK_TTL FLOAT)""")
    c.execute(text("INSERT INTO #src VALUES (:w,:r,:m,:g,:c,:o,:s)"),
              [dict(zip("wrmgcos", r)) for r in _listing_rows()])
    c.commit()


def _copy(c, run, name):
    run(c, mp.drop_if_exists(name))
    run(c, f"SELECT * INTO {name} FROM #src")
    run(c, f"ALTER TABLE {name} ADD [GEN_ART_DESC] NVARCHAR(500) NULL")      # Part 3.6 ALTER


def _part_37(c, run, t):
    """Part 3.7 MIX collapse (GEN_ART_NUMBER 0, CLR/desc 'MIX', sums)."""
    run(c, mp.drop_if_exists("#mix_agg"))
    run(c, f"""SELECT L.[WERKS], MAX(L.[RDC]) AS [RDC], L.[MAJ_CAT], CAST(0 AS BIGINT) AS [GEN_ART_NUMBER],
               CAST('MIX' AS NVARCHAR(100)) AS [CLR], CAST('MIX' AS NVARCHAR(500)) AS [GEN_ART_DESC],
               CAST('MIX' AS NVARCHAR(10)) AS [OPT_TYPE], SUM(ISNULL(L.[STK_TTL], 0)) AS [STK_TTL]
               INTO #mix_agg FROM {t} L WHERE L.[OPT_TYPE] = 'MIX' GROUP BY L.[WERKS], L.[MAJ_CAT]""")
    run(c, f"DELETE FROM {t} WHERE [OPT_TYPE] = 'MIX'")
    cols = "[WERKS], [RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [GEN_ART_DESC], [OPT_TYPE], [STK_TTL]"
    run(c, f"INSERT INTO {t} ({cols}) SELECT {cols} FROM #mix_agg")
    run(c, "DROP TABLE #mix_agg")


def _add_attr_cols(c, run, t, needed):
    for mc in sorted(needed):
        dtype = "BIGINT NULL" if VIEW_TYPES[mc] in ("int", "bigint") else "NVARCHAR(200) NULL"
        run(c, f"ALTER TABLE {t} ADD [{mc}] {dtype}")


def _run_old(c, run, t, needed):
    run(c, old_desc_sql(t, VIEW))                                            # 3.6
    _part_37(c, run, t)                                                      # 3.7
    _add_attr_cols(c, run, t, needed)                                        # 4 pre-resolve
    run(c, mp.legacy_preresolve_sql(t, mp.mp_set_parts(needed, VIEW_TYPES, VIEW_ACTUAL), VIEW))
    run(c, f"ALTER TABLE {t} ADD [SEG] NVARCHAR(50) NULL")                   # 4c
    run(c, old_seg_sql(t, VIEW))


def _run_new(c, run, t, needed, fail_combined=False):
    lookup = mp.build_mp_lookup(c, run, t, needed, VIEW_ACTUAL, view=VIEW)  # 3.6
    assert lookup is not None
    _part_37(c, run, t)                                                      # 3.7
    _add_attr_cols(c, run, t, needed)                                        # 4 pre-resolve
    runner = run
    if fail_combined:
        def runner(cn, sql):                                                 # noqa: E306
            if "INNER JOIN #lst_mp MP" in sql and "GEN_ART_DESC] = CASE" in sql:
                raise RuntimeError("injected: combined pre-resolve fails")
            run(cn, sql)
    src = mp.preresolve(c, runner, t, mp.mp_set_parts(needed, VIEW_TYPES, VIEW_ACTUAL),
                        needed, lookup, view=VIEW)
    desc_src = mp.finish_mp_lookup(c, run, t, lookup, view=VIEW)
    run(c, f"ALTER TABLE {t} ADD [SEG] NVARCHAR(50) NULL")                   # 4c
    assert mp.apply_seg_from_lookup(c, run, t, VIEW)
    return lookup, src, desc_src


def _diff(c, a, b):
    from sqlalchemy import text
    return c.execute(text(
        f"SELECT (SELECT COUNT(*) FROM (SELECT * FROM {a} EXCEPT SELECT * FROM {b}) x)"
        f"     + (SELECT COUNT(*) FROM (SELECT * FROM {b} EXCEPT SELECT * FROM {a}) y)")).scalar()


def _scalar(c, sql):
    from sqlalchemy import text
    return c.execute(text(sql)).scalar()


# ── tests ───────────────────────────────────────────────────────────────────
def test_read_once_equals_view_joins(eng):
    from app.utils.db_helpers import run_sql
    needed = mp.mp_needed_columns(HIERARCHIES, set(VIEW_TYPES))
    assert needed == {"FAB", "RNG_SEG", "FIT", "M_VND_CD", "MRP_BAND"}
    with eng.connect() as c:
        _setup(c, run_sql)
        _copy(c, run_sql, "#L_old")
        _copy(c, run_sql, "#L_new")
        _run_old(c, run_sql, "#L_old", needed)
        lookup, src, desc_src = _run_new(c, run_sql, "#L_new", needed)

        assert (src, desc_src, lookup["desc_done"], lookup["duplicates"]) == ("#lst_mp", None, True, 0)
        # only articles on the listing (+ 0) — never the 5000+ ones it lacks
        assert lookup["articles"] == 1 + _scalar(
            c, f"SELECT COUNT(DISTINCT GEN_ART_NUMBER) FROM #src "
               f"WHERE GEN_ART_NUMBER IN (SELECT ARTICLE_NUMBER FROM {VIEW})")
        assert _diff(c, "#L_old", "#L_new") == 0

        # not vacuous: every path really fired
        assert _scalar(c, "SELECT COUNT(*) FROM #L_old WHERE GEN_ART_DESC LIKE 'Desc %'") > 1000
        assert _scalar(c, "SELECT COUNT(*) FROM #L_old WHERE GEN_ART_NUMBER = 0") > 20
        assert _scalar(c, "SELECT COUNT(*) FROM #L_new WHERE GEN_ART_NUMBER = 0 "
                          "AND GEN_ART_DESC = 'MIX' AND FAB = 'ZERO_FAB' AND MRP_BAND = 4") == \
            _scalar(c, "SELECT COUNT(*) FROM #L_new WHERE GEN_ART_NUMBER = 0")
        assert _scalar(c, "SELECT COUNT(*) FROM #L_new WHERE FAB = 'NA'") > 0          # NULL → 'NA'
        assert _scalar(c, "SELECT COUNT(*) FROM #L_new WHERE FAB IS NULL") > 0         # not on view
        assert _scalar(c, "SELECT COUNT(*) FROM #L_new WHERE MAJ_CAT = 'KB_SHORTS' AND SEG IS NOT NULL") > 0
        assert _scalar(c, "SELECT COUNT(*) FROM tempdb.sys.tables "
                          "WHERE name LIKE '#lst[_]mp%' OR name LIKE '#lst[_]seg%'") == 0


def test_combined_pass_failure_falls_back_with_same_result(eng):
    from app.utils.db_helpers import run_sql
    needed = mp.mp_needed_columns(HIERARCHIES, set(VIEW_TYPES))
    with eng.connect() as c:
        _setup(c, run_sql)
        _copy(c, run_sql, "#L_old2")
        _copy(c, run_sql, "#L_fb")
        _run_old(c, run_sql, "#L_old2", needed)
        lookup, src, desc_src = _run_new(c, run_sql, "#L_fb", needed, fail_combined=True)
        assert (src, desc_src) == (VIEW, "#lst_mp")
        assert _diff(c, "#L_old2", "#L_fb") == 0


def test_no_attribute_columns_still_fills_description(eng):
    """Grid Builder needs no product attribute → only the deferred desc."""
    from app.utils.db_helpers import run_sql
    with eng.connect() as c:
        _setup(c, run_sql)
        _copy(c, run_sql, "#L_old3")
        _copy(c, run_sql, "#L_d")
        run_sql(c, old_desc_sql("#L_old3", VIEW))
        _part_37(c, run_sql, "#L_old3")
        lookup = mp.build_mp_lookup(c, run_sql, "#L_d", set(), VIEW_ACTUAL, view=VIEW)
        _part_37(c, run_sql, "#L_d")
        assert mp.preresolve(c, run_sql, "#L_d", [], set(), lookup, view=VIEW) is None
        assert mp.finish_mp_lookup(c, run_sql, "#L_d", lookup, view=VIEW) == "#lst_mp"
        assert _diff(c, "#L_old3", "#L_d") == 0


def test_duplicate_article_is_counted_and_keeps_the_described_row(eng):
    from app.utils.db_helpers import run_sql
    needed = mp.mp_needed_columns(HIERARCHIES, set(VIEW_TYPES))
    with eng.connect() as c:
        _setup(c, run_sql, dup_article=1001)        # 2nd row for 1001: NULL desc, FAB 'DUP_FAB'
        _copy(c, run_sql, "#L_dup")
        lookup, _, _ = _run_new(c, run_sql, "#L_dup", needed)
        assert lookup["duplicates"] == 1
        desc_1001 = _scalar(c, f"SELECT GEN_ART_DESC FROM {VIEW} WHERE ARTICLE_NUMBER = 1001 "
                               f"AND GEN_ART_DESC IS NOT NULL")
        if desc_1001 is not None:
            assert _scalar(c, "SELECT COUNT(*) FROM #L_dup WHERE GEN_ART_NUMBER = 1001 "
                              "AND (FAB = 'DUP_FAB' OR GEN_ART_DESC IS NULL)") == 0
