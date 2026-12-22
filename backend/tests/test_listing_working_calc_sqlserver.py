"""
Part 7 in one SELECT INTO (FS-LAR-25: growth + GH/H + PRI/SEC_CT% + ALLOC_FLAG)
— old vs new on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_listing_working_calc_sqlserver.py -v

A synthetic listing, a Grid Builder stand-in (#gb) and a hierarchy table
(#hier: text flags incl. 'x', NULLs, a MAJ_CAT it lacks, SZ_APPLICABLE)
become the working table twice:
  old  tests/_legacy_part7_ref.py — Part 7 generated verbatim from main @ 64dae21
  new  growth + hierarchy columns as one SELECT INTO (working_select), the
       DEFAULT 0 constraints added back, the ELIG index as before
They must match row for row, column for column (name, position, type,
length, nullability) and in which columns carry a DEFAULT, for growth
110 / 100 / 87.5, audit mode on and off, other grid groups, and no hierarchy
table. Session temp tables only — nothing persists.
"""
from __future__ import annotations

import contextlib
import os
import random
import sys
import urllib.parse
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_growth as lg  # noqa: E402
from app.services import listing_working_calc as wc  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

NUM = ["MJ_STK_TTL", "MJ_MBQ", "MJ_REQ", "MJ_STK_TTL_ORIG", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC",
       "MERGE_RNG_SEG_MBQ", "MERGE_RNG_SEG_STK_TTL", "MERGE_RNG_SEG_REQ",
       "RNG_SEG_MBQ", "RNG_SEG_STK_TTL", "RNG_SEG_REQ",
       "FAB_MBQ", "FAB_STK_TTL", "FAB_REQ",
       "SZ_MBQ",                                  # SZ grid: MBQ only
       "OPT_MBQ"]
GB_ROWS = [  # grid_name, hierarchy_columns, grid_group, pivot_only, status, seq
    ("MJ", '["WERKS", "MAJ_CAT"]', "Primary", 0, "ACTIVE", 1),
    ("MJ_MERGE_RNG_SEG", '["WERKS", "MAJ_CAT", "MERGE_RNG_SEG"]', "Primary", 0, "ACTIVE", 2),
    ("MJ_RNG_SEG", '["WERKS", "MAJ_CAT", "RNG_SEG"]', "Secondary", 0, "ACTIVE", 3),
    ("MJ_FAB", '["WERKS", "MAJ_CAT", "FAB"]', "Secondary", 0, "ACTIVE", 4),
    ("MJ_SZ", '["WERKS", "MAJ_CAT", "SZ"]', None, 0, "ACTIVE", 5),
    ("MJ_GEN_ART", '["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]', None, 1, "ACTIVE", 6),
    ("MJ_OLD", '["WERKS", "MAJ_CAT", "FIT"]', "Primary", 0, "INACTIVE", 7),
]


def _exists(c, t):
    from sqlalchemy import text
    return c.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"tempdb..{t}"}).scalar() is not None


def _cols(c, t):
    from sqlalchemy import text
    return [r[0] for r in c.execute(text(
        "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"
    ), {"t": f"tempdb..{t}"}).fetchall()]


def _meta(c, t):
    from sqlalchemy import text
    return [tuple(r) for r in c.execute(text(
        "SELECT name, column_id, TYPE_NAME(system_type_id), max_length, is_nullable "
        "FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"
    ), {"t": f"tempdb..{t}"}).fetchall()]


def _defaults(c, t):
    from sqlalchemy import text
    return sorted((r[0], r[1]) for r in c.execute(text(
        "SELECT col.name, dc.definition FROM tempdb.sys.default_constraints dc "
        "JOIN tempdb.sys.columns col ON col.object_id = dc.parent_object_id "
        " AND col.column_id = dc.parent_column_id "
        "WHERE dc.parent_object_id = OBJECT_ID(:t)"), {"t": f"tempdb..{t}"}).fetchall())


class DE:
    def __init__(self, c):
        self.c = c

    def connect(self):
        return contextlib.nullcontext(self.c)


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine, text
    from app.utils.db_helpers import run_sql
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    rnd = random.Random(77)

    def q():
        if rnd.random() < 0.08:
            return None
        v = rnd.randint(0, 50) + rnd.choice([0, 0.5])
        return -v if rnd.random() < 0.04 else float(v)

    run_sql(c, "IF OBJECT_ID('tempdb..#L_src') IS NOT NULL DROP TABLE #L_src")
    run_sql(c, "CREATE TABLE #L_src (WERKS NVARCHAR(50), MAJ_CAT NVARCHAR(100), GEN_ART_NUMBER BIGINT NULL, "
               "CLR NVARCHAR(100), OPT_TYPE NVARCHAR(10), "
               + ", ".join(f"[{x}] FLOAT NULL" for x in NUM)
               + ", ST_RANK INT NULL, ELIG_FLAG INT NOT NULL DEFAULT 0, ELIG_REASON NVARCHAR(50) NULL)")
    rows = []
    for i in range(2500):
        r = {"w": f"HS{rnd.randint(0, 7):02d}", "m": rnd.choice(["M_JEANS", "L_TOP", "KB_SHORTS"]),
             "g": i, "c": rnd.choice(["RED", "BLU"]), "o": rnd.choice(["RL", "TBC", "TBL"]),
             "sr": rnd.choice([None, 1, 2, 3]), "ef": rnd.choice([0, 1, 1]),
             "er": rnd.choice(["OK", "NO_STOCK", None])}
        for k, x in enumerate(NUM):
            r[f"n{k}"] = q()
        rows.append(r)
    names = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE"] + NUM + ["ST_RANK", "ELIG_FLAG", "ELIG_REASON"]
    binds = ["w", "m", "g", "c", "o"] + [f"n{k}" for k in range(len(NUM))] + ["sr", "ef", "er"]
    c.execute(text(f"INSERT INTO #L_src ({', '.join(f'[{x}]' for x in names)}) "
                   f"VALUES ({', '.join(':' + b for b in binds)})"), rows)

    run_sql(c, "IF OBJECT_ID('tempdb..#hier') IS NOT NULL DROP TABLE #hier")
    run_sql(c, "CREATE TABLE #hier (MAJ_CAT NVARCHAR(100), MERGE_RNG_SEG NVARCHAR(10), RNG_SEG INT, "
               "FAB NVARCHAR(10), SZ INT, SZ_APPLICABLE NVARCHAR(5))")
    c.execute(text("INSERT INTO #hier VALUES (:m, :a, :b, :f, :s, :y)"), [
        dict(m="M_JEANS", a="1", b=1, f="1", s=0, y="Y"),
        dict(m="L_TOP", a="x", b=0, f=None, s=1, y="N"),        # 'x' → TRY_CAST NULL → 0
    ])                                                          # KB_SHORTS not in the hierarchy
    c.commit()
    yield c
    c.close()
    eng.dispose()


def _gb(c, rows):
    from sqlalchemy import text
    from app.utils.db_helpers import run_sql
    run_sql(c, "IF OBJECT_ID('tempdb..#gb') IS NOT NULL DROP TABLE #gb")
    run_sql(c, "CREATE TABLE #gb (grid_name NVARCHAR(100), hierarchy_columns NVARCHAR(400), "
               "grid_group NVARCHAR(20), pivot_only INT, status NVARCHAR(20), seq INT)")
    c.execute(text("INSERT INTO #gb VALUES (:n, :h, :g, :p, :s, :q)"),
              [dict(n=a, h=b, g=g, p=p, s=s, q=q) for a, b, g, p, s, q in rows])
    c.commit()


def _new(c, final, req, audit_mode, hier_table):
    """The listing.py Part 7 new path, with the temp-table stand-ins."""
    from sqlalchemy import text
    from app.utils.db_helpers import run_sql
    run_sql(c, f"IF OBJECT_ID('{final}','U') IS NOT NULL DROP TABLE [{final}]")
    selected = _cols(c, "#L_src")
    where = bool(not audit_mode and "ELIG_FLAG" in {x.upper() for x in selected})
    prefixes = lg.grid_prefixes_from_rows(c.execute(text(
        "SELECT grid_name, ISNULL(pivot_only, 0) AS po FROM [#gb] WHERE UPPER(status) = 'ACTIVE'")).fetchall())
    hier_cols = _cols(c, hier_table) if _exists(c, hier_table) else None
    groups = wc.grid_groups_from_rows(c.execute(text(
        "SELECT grid_name, hierarchy_columns, ISNULL(grid_group, 'None') "
        "FROM [#gb] WHERE UPPER(status)='ACTIVE' ORDER BY seq")).fetchall()) if hier_cols is not None else {}
    types = {r[0].upper(): r[2] for r in _meta(c, "#L_src")}
    sql, info, blk = wc.working_select(selected, types, prefixes, float(req.mj_req_growth_pct or 100.0),
                                       hier_cols, groups, "#L_src", final, elig_filter=where,
                                       hier_table=hier_table)
    assert blk is None
    run_sql(c, sql)
    if info["hier"] is not None:
        wc.apply_defaults(c, run_sql, final, info["defaults"])
    try:
        run_sql(c, f"CREATE NONCLUSTERED INDEX IX_{final}_ELIG ON [{final}]([ELIG_FLAG])")
    except Exception:
        pass
    return info


def _compare(c, a, b):
    from sqlalchemy import text
    assert _meta(c, a) == _meta(c, b)
    assert _defaults(c, a) == _defaults(c, b)
    diff = c.execute(text(
        f"SELECT (SELECT COUNT(*) FROM (SELECT * FROM {a} EXCEPT SELECT * FROM {b}) x)"
        f"     + (SELECT COUNT(*) FROM (SELECT * FROM {b} EXCEPT SELECT * FROM {a}) y)")).scalar()
    assert diff == 0


def _scalar(c, sql):
    from sqlalchemy import text
    return c.execute(text(sql)).scalar()


@pytest.mark.parametrize("growth", [110.0, 100.0, 87.5])
@pytest.mark.parametrize("audit_mode", [True, False])
def test_one_select_into_equals_the_part7_passes(conn, growth, audit_mode):
    from app.utils.db_helpers import run_sql
    from tests import _legacy_part7_ref as ref
    _gb(conn, GB_ROWS)
    req = SimpleNamespace(mj_req_growth_pct=growth)
    ref.legacy_part7(DE(conn), run_sql, "#L_src", "#W_old", req, audit_mode, _exists, _cols, "#hier")
    info = _new(conn, "#W_new", req, audit_mode, "#hier")
    _compare(conn, "#W_old", "#W_new")
    # not vacuous
    assert info["hier"] is not None
    assert _scalar(conn, "SELECT COUNT(*) FROM #W_new WHERE ALLOC_FLAG = 1") > 50
    assert _scalar(conn, "SELECT COUNT(*) FROM #W_new WHERE ALLOC_FLAG = 0") > 50
    assert _scalar(conn, "SELECT COUNT(DISTINCT [SEC_CT%]) FROM #W_new") > 2
    assert _scalar(conn, "SELECT COUNT(*) FROM #W_new WHERE MAJ_CAT = 'KB_SHORTS' AND GH_FAB = 1") > 0
    assert _scalar(conn, "SELECT COUNT(*) FROM #W_new WHERE SZ_APPLICABLE = 'Y'") > 0
    assert _scalar(conn, "SELECT COUNT(*) FROM #W_new") == (
        2500 if audit_mode else _scalar(conn, "SELECT COUNT(*) FROM #L_src WHERE ELIG_FLAG = 1"))


def test_other_grid_groups(conn):
    from app.utils.db_helpers import run_sql
    from tests import _legacy_part7_ref as ref
    rows = [(n, h, {"MJ": "Secondary", "MJ_FAB": "Primary", "MJ_RNG_SEG": None}.get(n, g), p, s, q)
            for n, h, g, p, s, q in GB_ROWS]
    _gb(conn, rows)
    req = SimpleNamespace(mj_req_growth_pct=120.0)
    ref.legacy_part7(DE(conn), run_sql, "#L_src", "#W_old_g", req, True, _exists, _cols, "#hier")
    _new(conn, "#W_new_g", req, True, "#hier")
    _compare(conn, "#W_old_g", "#W_new_g")


def test_no_hierarchy_table(conn):
    from app.utils.db_helpers import run_sql
    from tests import _legacy_part7_ref as ref
    _gb(conn, GB_ROWS)
    req = SimpleNamespace(mj_req_growth_pct=110.0)
    ref.legacy_part7(DE(conn), run_sql, "#L_src", "#W_old_n", req, True, _exists, _cols, "#no_hier")
    info = _new(conn, "#W_new_n", req, True, "#no_hier")
    assert info["hier"] is None
    _compare(conn, "#W_old_n", "#W_new_n")
