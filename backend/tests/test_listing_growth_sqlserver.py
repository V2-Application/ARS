"""
Part 7 growth in the SELECT INTO (FS-LAR-25) — old vs new on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_listing_growth_sqlserver.py -v

A synthetic listing (NULL / negative / .5 values, a prefix without stock, one
without REQ, one without MBQ) is turned into the working table twice: the
pre-change way (SELECT INTO, then the per-prefix ALTER + UPDATE loop, copied
verbatim) and the new way (growth in the SELECT INTO). The two tables must
match row for row AND column for column (name, position, type, nullability),
for growth 110 / 100 / 87.5 and with and without the ELIG_FLAG filter.
Session temp tables only — nothing persists.
"""
from __future__ import annotations

import os
import random
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_growth as lg  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PREFIXES = ["MJ", "FAB", "RNG_SEG", "FIT", "CLR", "PIVOTISH"]
TEXT_COLS = ["WERKS", "MAJ_CAT", "CLR", "FAB", "RNG_SEG"]
NUM_COLS = [
    "MJ_STK_TTL", "MJ_MBQ", "MJ_REQ", "MJ_STK_TTL_ORIG", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC",
    "FAB_STK_TTL", "FAB_MBQ", "FAB_REQ",
    "RNG_SEG_STK_TTL", "RNG_SEG_MBQ", "RNG_SEG_REQ",
    "FIT_MBQ", "FIT_REQ",           # no FIT_STK_TTL
    "CLR_MBQ",                      # no CLR_REQ
    "MJ_DISP_Q",
]


# ── The pre-change Part 7 growth loop (main @ 64dae21, listing.py:3220-3310) ─
def legacy_growth(wc, _run, cols, FINAL_TABLE, grid_prefixes, growth_pct):
    final_cols_upper = {c.upper() for c in cols}
    lifted_log = []
    for prefix in grid_prefixes:
        mbq_col      = f"{prefix}_MBQ"
        mbq_rev_col  = f"{prefix}_MBQ_REV"
        mbq_orig_col = f"{prefix}_MBQ_ORIG"
        req_col      = f"{prefix}_REQ"
        req_rev_col  = f"{prefix}_REQ_REV"
        req_orig_col = f"{prefix}_REQ_ORIG"
        stk_col      = f"{prefix}_STK_TTL"

        if mbq_col.upper() not in final_cols_upper:
            continue  # grid's MBQ column not materialised on FINAL_TABLE

        has_req = req_col.upper() in final_cols_upper
        has_stk = stk_col.upper() in final_cols_upper

        for _rev_col in (mbq_orig_col, mbq_rev_col,
                         req_orig_col if has_req else None,
                         req_rev_col  if has_req else None):
            if not _rev_col:
                continue
            try:
                _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{_rev_col}] FLOAT NULL")
            except Exception:
                pass  # idempotent — column may already exist

        _run(wc, f"""
            UPDATE [{FINAL_TABLE}]
            SET [{mbq_orig_col}] = [{mbq_col}]
            WHERE [{mbq_orig_col}] IS NULL
        """)
        if has_req:
            _run(wc, f"""
                UPDATE [{FINAL_TABLE}]
                SET [{req_orig_col}] = [{req_col}]
                WHERE [{req_orig_col}] IS NULL
            """)

        _run(wc, f"""
            UPDATE [{FINAL_TABLE}]
            SET [{mbq_rev_col}] = ROUND(ISNULL([{mbq_orig_col}], 0) * {growth_pct} / 100.0, 0)
        """)
        if has_req and has_stk:
            if prefix == "MJ" and "MJ_STK_TTL_ORIG" in final_cols_upper:
                with_exc_branch = (
                    f"CASE WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([MJ_STK_TTL_ORIG], 0) > 0 "
                    f"THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([MJ_STK_TTL_ORIG], 0), 0) "
                    f"ELSE 0 END"
                )
                no_exc_branch = (
                    f"CASE WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0) > 0 "
                    f"THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0), 0) "
                    f"ELSE 0 END"
                )
                min_branch = (
                    f"CASE WHEN ({with_exc_branch}) < ({no_exc_branch}) "
                    f"THEN ({with_exc_branch}) ELSE ({no_exc_branch}) END"
                )
                _run(wc, f"""
                    UPDATE [{FINAL_TABLE}]
                    SET [MJ_REQ_WITH_EXC] = {with_exc_branch},
                        [MJ_REQ_NO_EXC]   = {no_exc_branch},
                        [{req_rev_col}]   = CASE WHEN ({min_branch}) > 0
                                                 THEN ({min_branch})
                                                 ELSE 0 END
                """)
            else:
                _run(wc, f"""
                    UPDATE [{FINAL_TABLE}]
                    SET [{req_rev_col}] = CASE
                        WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0) > 0
                        THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0), 0)
                        ELSE 0 END
                """)

        if growth_pct != 100.0:
            _run(wc, f"UPDATE [{FINAL_TABLE}] SET [{mbq_col}] = [{mbq_rev_col}]")
            if has_req:
                _run(wc, f"UPDATE [{FINAL_TABLE}] SET [{req_col}] = [{req_rev_col}]")
            lifted_log.append(prefix)
    return lifted_log


def _rows(n=2500, seed=21):
    rnd = random.Random(seed)

    def q(p_null=0.06, neg=0.05):
        if rnd.random() < p_null:
            return None
        v = rnd.randint(0, 60) + rnd.choice([0, 0.25, 0.5, 0.75])
        return -v if rnd.random() < neg else float(v)

    out = []
    for i in range(n):
        r = {
            "GEN_ART_NUMBER": i, "ELIG_FLAG": rnd.choice([0, 1, 1]),
            "WERKS": f"HS{rnd.randint(0, 9):02d}", "MAJ_CAT": rnd.choice(["M_JEANS", "L_TOP"]),
            "CLR": rnd.choice(["RED", None]), "FAB": rnd.choice(["COT", "DEN", None]),
            "RNG_SEG": rnd.choice(["E", "V"]),
        }
        for c in NUM_COLS:
            r[c] = q()
        out.append(r)
    return out


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine, text
    from app.utils.db_helpers import run_sql
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    ddl = (["[GEN_ART_NUMBER] BIGINT NULL", "[ELIG_FLAG] INT NOT NULL DEFAULT 0"]
           + [f"[{x}] NVARCHAR(100) NULL" for x in TEXT_COLS]
           + [f"[{x}] FLOAT NULL" for x in NUM_COLS])
    run_sql(c, "IF OBJECT_ID('tempdb..#lst') IS NOT NULL DROP TABLE #lst")
    run_sql(c, f"CREATE TABLE #lst ({', '.join(ddl)})")
    cols = ["GEN_ART_NUMBER", "ELIG_FLAG"] + TEXT_COLS + NUM_COLS
    c.execute(text(f"INSERT INTO #lst ({', '.join(f'[{x}]' for x in cols)}) "
                   f"VALUES ({', '.join(':' + x for x in cols)})"), _rows())
    c.commit()
    yield c
    c.close()
    eng.dispose()


def _cols(c, tbl):
    from sqlalchemy import text
    return c.execute(text(
        "SELECT name, column_id, TYPE_NAME(system_type_id), max_length, is_nullable "
        "FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"
    ), {"t": f"tempdb..{tbl}"}).fetchall()


def _scalar(c, sql):
    from sqlalchemy import text
    return c.execute(text(sql)).scalar()


@pytest.mark.parametrize("growth_pct", [110.0, 100.0, 87.5])
@pytest.mark.parametrize("where_sql", ["", "WHERE [ELIG_FLAG] = 1"])
def test_growth_in_select_equals_per_prefix_updates(conn, growth_pct, where_sql):
    from app.utils.db_helpers import run_sql
    src_cols = [r[0] for r in _cols(conn, "#lst")]
    col_list = ", ".join(f"[{x}]" for x in src_cols)
    for t in ("#w_old", "#w_new"):
        run_sql(conn, f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")

    # old: copy, then per-prefix ALTER + UPDATE
    run_sql(conn, f"SELECT {col_list} INTO [#w_old] FROM [#lst] {where_sql}")
    lifted_old = legacy_growth(conn, run_sql, src_cols, "#w_old", PREFIXES, growth_pct)

    # new: everything in the SELECT INTO
    types = {r[0].upper(): r[2] for r in _cols(conn, "#lst")}
    sel, lifted_new, blk = lg.growth_select_list(src_cols, PREFIXES, growth_pct, types)
    assert blk is None
    run_sql(conn, f"SELECT {sel} INTO [#w_new] FROM [#lst] {where_sql}")

    assert lifted_new == lifted_old
    assert [tuple(r) for r in _cols(conn, "#w_new")] == [tuple(r) for r in _cols(conn, "#w_old")]
    diff = _scalar(conn,
                   "SELECT (SELECT COUNT(*) FROM (SELECT * FROM #w_old EXCEPT SELECT * FROM #w_new) a)"
                   "     + (SELECT COUNT(*) FROM (SELECT * FROM #w_new EXCEPT SELECT * FROM #w_old) b)")
    assert diff == 0
    n = _scalar(conn, "SELECT COUNT(*) FROM #w_new")
    assert n == _scalar(conn, f"SELECT COUNT(*) FROM #w_old") and n > 1000

    # not vacuous: the lift and the MJ audit refresh really happened
    if growth_pct != 100.0:
        assert _scalar(conn, "SELECT COUNT(*) FROM #w_new W JOIN #lst L ON L.GEN_ART_NUMBER = W.GEN_ART_NUMBER "
                             "WHERE ISNULL(W.MJ_MBQ, -1) <> ISNULL(L.MJ_MBQ, -1)") > 500
    assert _scalar(conn, "SELECT COUNT(*) FROM #w_new W JOIN #lst L ON L.GEN_ART_NUMBER = W.GEN_ART_NUMBER "
                         "WHERE ISNULL(W.MJ_REQ_WITH_EXC, -1) <> ISNULL(L.MJ_REQ_WITH_EXC, -1)") > 500
    assert _scalar(conn, "SELECT COUNT(*) FROM #w_new WHERE FIT_REQ_REV IS NOT NULL") == 0
