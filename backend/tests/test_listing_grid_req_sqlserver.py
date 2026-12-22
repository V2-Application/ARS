"""
Listing Part 4e — legacy vs single pass on a REAL SQL Server, same input.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_listing_grid_req_sqlserver.py -v

Everything lives in session temp tables (#...) — nothing persists after the
connection closes. A synthetic listing (NULL keys, NULL/negative/fractional
stock, NULL WERKS, mostly-zero excess) is copied three times and run through
the legacy path, the single pass (chunked), and a single pass that fails
mid-way and falls back. All three must match row for row, column for column.
"""
from __future__ import annotations

import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_grid_req as gr  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

GRIDS = {
    "MJ":          ["WERKS", "MAJ_CAT"],
    "MJ_RNG_SEG":  ["WERKS", "MAJ_CAT", "RNG_SEG"],
    "MJ_FAB":      ["WERKS", "MAJ_CAT", "FAB"],
    "MJ_CLR":      ["WERKS", "MAJ_CAT", "CLR"],
    "MJ_M_VND_CD": ["WERKS", "MAJ_CAT", "M_VND_CD"],
}
KEY_COLS = ["WERKS", "MAJ_CAT", "CLR", "RNG_SEG", "FAB", "M_VND_CD"]


def _num_cols():
    cols = []
    for g in GRIDS:
        p = gr.grid_prefix(g)
        cols += [f"{p}_STK_TTL", f"{p}_MBQ", f"{p}_REQ"]
    return cols + ["MJ_STK_TTL_ORIG", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC", "ART_EXCESS"]


def _rows(n=3000, seed=42):
    rnd = random.Random(seed)
    stores = [f"HS{i:02d}" for i in range(15)]
    pick = lambda vals, p_null=0.0: None if rnd.random() < p_null else rnd.choice(vals)  # noqa: E731

    def qty(p_null=0.05, neg=0.05):
        if rnd.random() < p_null:
            return None
        v = rnd.randint(0, 80) + rnd.choice([0, 0.25, 0.5, 0.75])
        return -v if rnd.random() < neg else float(v)

    def excess():
        r = rnd.random()
        if r < 0.10:
            return None
        if r < 0.75:
            return 0.0
        return float(rnd.randint(1, 30)) + rnd.choice([0, 0.5])

    rows = []
    for i in range(n):
        row = {
            "ROW_ID":   i,
            "WERKS":    pick(stores, 0.01),
            "MAJ_CAT":  pick(["M_TEES_HS", "M_JEANS", "L_TOP", "IBW_B_SUIT"]),
            "CLR":      pick(["RED", "BLU", "BLK", "WHT", "A_MIX"], 0.05),
            "RNG_SEG":  pick(["E", "V", "P", "SP"], 0.03),
            "FAB":      pick(["COT", "DEN", "LIN", "POL", "VIS", "NA"], 0.05),
            "M_VND_CD": pick(["V1", "V2", "V3", "V4"], 0.03),
            "ART_EXCESS": excess(),
        }
        for g in GRIDS:
            p = gr.grid_prefix(g)
            row[f"{p}_STK_TTL"] = qty()
            row[f"{p}_MBQ"] = qty(neg=0.0)
            row[f"{p}_REQ"] = None
        row["MJ_STK_TTL_ORIG"] = row["MJ_REQ_WITH_EXC"] = row["MJ_REQ_NO_EXC"] = None
        rows.append(row)
    return rows


def _run(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    conn.commit()
    cur.close()


def _scalar(conn, sql):
    cur = conn.cursor()
    v = cur.execute(sql).fetchone()[0]
    cur.close()
    return v


@pytest.fixture(scope="module")
def conn():
    cn = pyodbc.connect(DSN, autocommit=False, timeout=15)
    cols = ["ROW_ID"] + KEY_COLS + _num_cols()
    ddl = ", ".join(
        ["[ROW_ID] INT NOT NULL"]
        + [f"[{c}] NVARCHAR(50) NULL" for c in KEY_COLS]
        + [f"[{c}] FLOAT NULL" for c in _num_cols()]
    )
    _run(cn, f"CREATE TABLE #src ({ddl})")
    cur = cn.cursor()
    cur.executemany(
        f"INSERT INTO #src ({', '.join(f'[{c}]' for c in cols)}) "
        f"VALUES ({', '.join('?' * len(cols))})",
        [tuple(r[c] for c in cols) for r in _rows()],
    )
    cn.commit()
    cur.close()
    yield cn
    cn.close()


def _fresh_copy(cn, name):
    _run(cn, f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}")
    _run(cn, f"SELECT * INTO {name} FROM #src")


def _specs():
    listing_cols = ["ROW_ID"] + KEY_COLS + _num_cols()
    return [gr.grid_spec(g, h, listing_cols) for g, h in GRIDS.items()]


def _diff(cn, a, b):
    return _scalar(cn, f"SELECT COUNT(*) FROM (SELECT * FROM {a} EXCEPT SELECT * FROM {b}) d") + \
        _scalar(cn, f"SELECT COUNT(*) FROM (SELECT * FROM {b} EXCEPT SELECT * FROM {a}) d")


def test_single_pass_equals_legacy_on_sql_server(conn):
    specs = _specs()
    _fresh_copy(conn, "#L_legacy")
    _fresh_copy(conn, "#L_single")

    log_l, mode_l = gr.apply_grid_excess_req(conn, _run, "#L_legacy", specs, single_pass=False)
    log_s, mode_s = gr.apply_grid_excess_req(conn, _run, "#L_single", specs, chunk=2)
    assert (mode_l, mode_s) == ("legacy", "single-pass")
    assert log_l == log_s and len(log_s) == len(GRIDS)

    # the deduction really happened (not a vacuous comparison)
    changed = _scalar(conn, """
        SELECT COUNT(*) FROM #L_legacy L JOIN #src S ON S.ROW_ID = L.ROW_ID
        WHERE ISNULL(L.FAB_STK_TTL, -999) <> ISNULL(S.FAB_STK_TTL, -999)
          AND ISNULL(S.FAB_STK_TTL, 0) - ROUND(ISNULL(S.FAB_STK_TTL, 0), 0) = 0
          AND ISNULL(S.FAB_STK_TTL, 0) > 0""")
    assert changed > 100
    assert _scalar(conn, "SELECT COUNT(*) FROM #L_legacy WHERE MJ_REQ IS NULL") == 0

    assert _diff(conn, "#L_legacy", "#L_single") == 0
    # temp tables of the single pass are gone
    assert _scalar(conn, "SELECT COUNT(*) FROM tempdb.sys.tables WHERE name LIKE '#lst[_]exc%'") == 0


def test_failed_single_pass_falls_back_without_double_deduction(conn):
    specs = _specs()
    _fresh_copy(conn, "#L_legacy2")
    _fresh_copy(conn, "#L_fail")
    gr.apply_grid_excess_req(conn, _run, "#L_legacy2", specs, single_pass=False)

    state = {"updates": 0}

    def flaky_run(cn, sql):
        if sql.lstrip().startswith("UPDATE L SET") and "#lst_exc_" in sql:
            state["updates"] += 1
            if state["updates"] == 2:
                raise RuntimeError("injected failure in the 2nd single-pass UPDATE")
        _run(cn, sql)

    _, mode = gr.apply_grid_excess_req(conn, flaky_run, "#L_fail", specs, chunk=2)
    assert mode == "single-pass+legacy"
    assert _diff(conn, "#L_legacy2", "#L_fail") == 0


def test_single_pass_through_sqlalchemy_run_sql():
    """Prod executes through a SQLAlchemy Connection + db_helpers.run_sql
    (execute + commit per statement). The #lst_exc temp tables must survive
    between those statements, exactly as Part 4 runs them."""
    import urllib.parse
    from sqlalchemy import create_engine, text
    from app.utils.db_helpers import run_sql

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    rows = _rows(n=800, seed=7)
    cols = ["ROW_ID"] + KEY_COLS + _num_cols()
    ddl = ", ".join(
        ["[ROW_ID] INT NOT NULL"]
        + [f"[{c}] NVARCHAR(50) NULL" for c in KEY_COLS]
        + [f"[{c}] FLOAT NULL" for c in _num_cols()]
    )
    specs = _specs()
    with eng.connect() as c:
        run_sql(c, f"CREATE TABLE #sa_src ({ddl})")
        c.execute(
            text(f"INSERT INTO #sa_src ({', '.join(f'[{x}]' for x in cols)}) "
                 f"VALUES ({', '.join(':' + x for x in cols)})"),
            [{x: r[x] for x in cols} for r in rows],
        )
        c.commit()
        run_sql(c, "SELECT * INTO #sa_legacy FROM #sa_src")
        run_sql(c, "SELECT * INTO #sa_single FROM #sa_src")

        _, mode_l = gr.apply_grid_excess_req(c, run_sql, "#sa_legacy", specs, single_pass=False)
        _, mode_s = gr.apply_grid_excess_req(c, run_sql, "#sa_single", specs)
        assert (mode_l, mode_s) == ("legacy", "single-pass")

        diff = c.execute(text(
            "SELECT (SELECT COUNT(*) FROM (SELECT * FROM #sa_legacy EXCEPT SELECT * FROM #sa_single) a)"
            "     + (SELECT COUNT(*) FROM (SELECT * FROM #sa_single EXCEPT SELECT * FROM #sa_legacy) b)"
        )).scalar()
        assert diff == 0
    eng.dispose()
