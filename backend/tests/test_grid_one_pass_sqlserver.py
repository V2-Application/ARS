"""
Grid Builder one-pass build (Business Rule GB_ONE_PASS) on a REAL SQL Server:
the OLD steps and the ONE-PASS build give the same grid table.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_grid_one_pass_sqlserver.py -v

The whole `grid_builder._build_and_run_grid` runs — SLOC discovery, the stage
pivot, S5 store rows, lookups, MBQ / OPT_CNT / STR / L-7 / DISP_Q, key fill,
de-duplication, primary key — once with the rule OFF (old steps) and once ON,
on the same synthetic inputs, for nine grids (MJ, CLR, FAB without a
Master_CONT table → 1/COUNT, MERGE_RNG_SEG with a derived master, M_VND_CD
with a BIGINT key against a text VND_CD, a KPI-filtered grid, GEN_ART and
VAR_ART pivot-only grids, a non-pivot article grid), starting from an absent
table, a table the old steps left, a table the one-pass build left, and a
table with a stale and a missing SLOC column. Every column of every row
(order-free, floats to 6 places), the column list with types / NULL / collation,
the indexes and the warnings must be equal.

Every table is a session temp table (one pinned connection; a hook rewrites
the table names and INFORMATION_SCHEMA to this session's #tables). Nothing
persists. An opt-in scale run (ARS_GB_PERF_STORES=200 …) times both builds.
"""
from __future__ import annotations

import os
import random
import re
import sys
import time
from collections import Counter
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.api.v1.endpoints import grid_builder as gb  # noqa: E402
from app.services import business_rules as br  # noqa: E402
from app.services import grid_build_one_pass as gbop  # noqa: E402
from app.services import one_growth  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

INPUTS = [
    "ET_STORE_STOCK", "ARS_STORE_SLOC_SETTINGS", "ARS_PEND_ALC", "vw_master_product", "ARS_MSA_TOTAL",
    "Master_ALC_INPUT_ST_MASTER", "ARS_CALC_ST_MAJ_CAT", "Master_CONT_MAJ_CAT", "Master_CONT_CLR",
    "Master_CONT_RNG_SEG", "Master_CONT_MERGE_RNG_SEG", "Master_CONT_M_VND_CD", "ARS_MERGE_RULES",
    "Master_CONT_FAB",   # never created: the FAB grid takes the 1/COUNT path
]


def _grid(gid, name, hier, out, pivot_only=False, kpi=None):
    return {"id": gid, "grid_name": name, "hierarchy_columns": hier, "kpi_filter": kpi,
            "output_table": out, "pivot_only": pivot_only, "last_run_rows": 0}


GRIDS = [
    _grid(1, "MJ", ["WERKS", "MAJ_CAT"], "ZZOP_GRID_MJ"),
    _grid(2, "MJ_CLR", ["WERKS", "MAJ_CAT", "CLR"], "ZZOP_GRID_MJ_CLR"),
    _grid(3, "MJ_FAB", ["WERKS", "MAJ_CAT", "FAB"], "ZZOP_GRID_MJ_FAB"),
    _grid(4, "MJ_MERGE_RNG_SEG", ["WERKS", "MAJ_CAT", "MERGE_RNG_SEG"], "ZZOP_GRID_MJ_MRS"),
    _grid(5, "MJ_M_VND_CD", ["WERKS", "MAJ_CAT", "M_VND_CD"], "ZZOP_GRID_MJ_VND"),
    _grid(6, "MJ_STK", ["WERKS", "MAJ_CAT"], "ZZOP_GRID_MJ_STK", kpi="STK"),
    _grid(7, "MJ_GEN_ART", ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"], "ZZOP_GRID_MJ_GEN_ART", pivot_only=True),
    _grid(8, "MJ_VAR_ART", ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ARTICLE_NUMBER"],
          "ZZOP_GRID_MJ_VAR_ART", pivot_only=True),
    _grid(9, "GEN_ART_LIST", ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER"], "ZZOP_GRID_GA_NP"),
]
ARTICLE_GRIDS = {7, 8, 9}          # carry GEN_ART_NUMBER — the junk key rows hit these
TABLES = INPUTS + [g["output_table"] for g in GRIDS]
_UPPER = {t.upper(): t for t in TABLES}

_IS_TABLES = (
    "(SELECT RTRIM(LEFT(TABLE_NAME, 116), '_') AS TABLE_NAME, TABLE_SCHEMA, TABLE_TYPE "
    "FROM tempdb.INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME LIKE '#%' "
    "AND OBJECT_ID('tempdb..' + TABLE_NAME) = OBJECT_ID('tempdb..' + RTRIM(LEFT(TABLE_NAME, 116), '_'))) AS ISV")
_IS_COLUMNS = (
    "(SELECT RTRIM(LEFT(TABLE_NAME, 116), '_') AS TABLE_NAME, COLUMN_NAME, ORDINAL_POSITION, DATA_TYPE, "
    "CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE, COLLATION_NAME "
    "FROM tempdb.INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME LIKE '#%' "
    "AND OBJECT_ID('tempdb..' + TABLE_NAME) = OBJECT_ID('tempdb..' + RTRIM(LEFT(TABLE_NAME, 116), '_'))) AS ISV")


def _rewrite(sql: str) -> str:
    for t in sorted(TABLES, key=len, reverse=True):
        sql = re.sub(rf"COL_LENGTH\('dbo\.{t}'", f"COL_LENGTH('tempdb..#{t}'", sql)
        sql = re.sub(rf"OBJECT_ID\('dbo\.{t}'", f"OBJECT_ID('tempdb..#{t}'", sql)
        sql = re.sub(rf"dbo\.{t}\b", f"#{t}", sql)
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w]){t}\b", f"#{t}", sql)
    sql = re.sub(r"INFORMATION_SCHEMA\.TABLES\b", _IS_TABLES, sql)
    sql = re.sub(r"INFORMATION_SCHEMA\.COLUMNS\b", _IS_COLUMNS, sql)
    return sql


def _param(p):
    if isinstance(p, str) and p.upper() in _UPPER:
        return "#" + _UPPER[p.upper()]
    return p


def _make_engine():
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool
    from urllib.parse import quote_plus

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _hook(conn, cursor, statement, parameters, context, executemany):
        statement = _rewrite(statement)
        if executemany and isinstance(parameters, (list, tuple)):
            parameters = type(parameters)(type(p)(_param(x) for x in p) if isinstance(p, (list, tuple)) else p
                                          for p in parameters)
        elif isinstance(parameters, (list, tuple)):
            parameters = type(parameters)(_param(x) for x in parameters)
        return statement, parameters

    return eng


# ---------------------------------------------------------------------------
# Synthetic inputs
# ---------------------------------------------------------------------------
SLOCS = [("0001", "STK", "Active"), ("0002", "STK", "ACTIVE"), ("L-7 DAYS SALE-Q", "SALE", "Active"),
         ("INTRANSIT", "TRN", "Active"), ("0099", "STK", "Inactive"), ("PEND_ALC", "PEND", "Active")]
MERGE = [("RNG_SEG", "E", "EV"), ("RNG_SEG", "V", "EV"), ("RNG_SEG", "P", "PSP"), ("RNG_SEG", "SP", "PSP")]


def _stores(n_extra: int):
    """ST_CD, RDC, ST_STATUS, LISTING. S04 has no stock (S5 rows only), S05 is
    not listed, S06 is CLOSED (outside the S5 universe), S08 has no calc rows;
    S07 / DH24 stock but are not in the store master."""
    base = [("S01", "DH24", "OLD", "1"), ("S02", "DH24", "new", "1 "), ("S03", "DW01", "UPC", "1"),
            ("S04", "DW01", "OLD", "1"), ("S05", "DW01", "OLD", "0"), ("S06", "DH24", "CLOSED", "1"),
            ("S08", "DW01", "OLD", "1")]
    extra = [(f"X{i:03d}", "DH24" if i % 2 else "DW01", "OLD", "1") for i in range(n_extra)]
    return base + extra


def _make_data(conn, n_extra_stores=0, n_majcat=3, n_gen=4, colours=("RED", "BLU", None),
               sizes=("S", "M"), seed=7, junk=True):
    rnd = random.Random(seed)
    majcats = ["M_TEES", "L_KURTI", "K_SET"][:n_majcat] + [f"MC{i:02d}" for i in range(max(0, n_majcat - 3))]
    stores = _stores(n_extra_stores)
    arts = []   # ARTICLE_NUMBER, MAJ_CAT, GEN_ART_NUMBER, CLR, RNG_SEG, FAB, M_VND_CD, SZ
    for mi, mc in enumerate(majcats):
        for g in range(n_gen):
            gen = 1100000000 + mi * 1000 + g
            for ci, clr in enumerate(colours):
                for si, sz in enumerate(sizes):
                    arts.append((gen * 1000 + ci * 10 + si, mc, gen, clr, ["E", "V", "P", "SP", None][(g + ci) % 5],
                                 ["COTTON", "LINEN", None][(g + si) % 3], [500101, 500202, None][(g + ci) % 3], sz))
    new_cat = [(1199999000 + i, "NEW_CAT", 1199999, "GRN", "E", "COTTON", 500101, "M") for i in range(2)]
    mp_rows = arts + new_cat

    c = conn
    c.execute(text("""CREATE TABLE ET_STORE_STOCK (WERKS NVARCHAR(10), MATNR BIGINT, SLOC NVARCHAR(30),
                      PARTICULARS_VALUE DECIMAL(18,3), GEN_ART_NUMBER NVARCHAR(20))"""))
    c.execute(text("CREATE TABLE ARS_STORE_SLOC_SETTINGS (SLOC NVARCHAR(50), KPI NVARCHAR(20), STATUS NVARCHAR(20))"))
    c.execute(text("""CREATE TABLE ARS_PEND_ALC (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER NVARCHAR(20),
                      CLR NVARCHAR(20), ARTICLE_NUMBER BIGINT, PEND_QTY FLOAT, IS_CLOSED INT, ALLOC_TYPE NVARCHAR(10))"""))
    c.execute(text("""CREATE TABLE vw_master_product (ARTICLE_NUMBER BIGINT, MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT,
                      CLR NVARCHAR(20), RNG_SEG NVARCHAR(5), FAB NVARCHAR(30), M_VND_CD BIGINT, SZ NVARCHAR(10))"""))
    c.execute(text("""CREATE TABLE ARS_MSA_TOTAL (sequence_id INT, RDC NVARCHAR(10), MAJ_CAT NVARCHAR(50),
                      GEN_ART_NUMBER NVARCHAR(20), CLR NVARCHAR(20), ARTICLE_NUMBER NVARCHAR(20), FNL_Q FLOAT)"""))
    c.execute(text("""CREATE TABLE Master_ALC_INPUT_ST_MASTER (ST_CD NVARCHAR(10), RDC NVARCHAR(10),
                      ST_STATUS NVARCHAR(20), LISTING NVARCHAR(10))"""))
    c.execute(text("""CREATE TABLE ARS_CALC_ST_MAJ_CAT (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), DISP_Q DECIMAL(10,2),
                      ACS_D INT, ALC_D FLOAT, SAL_PD FLOAT, DISP_GR_DGR NVARCHAR(10), LW_ACT_SL_GR_DGR FLOAT,
                      BGT_SL_GR_DGR FLOAT, CONT DECIMAL(9,4))"""))
    c.execute(text("CREATE TABLE Master_CONT_MAJ_CAT (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), CONT FLOAT)"))
    c.execute(text("CREATE TABLE Master_CONT_CLR (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), CLR NVARCHAR(20), CONT FLOAT)"))
    c.execute(text("CREATE TABLE Master_CONT_RNG_SEG (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), RNG_SEG NVARCHAR(5), CONT FLOAT)"))
    c.execute(text("""CREATE TABLE Master_CONT_MERGE_RNG_SEG (ST_CD NVARCHAR(50) NOT NULL, MAJ_CAT NVARCHAR(100) NOT NULL,
                      MERGE_RNG_SEG NVARCHAR(200) NOT NULL, CONT FLOAT NULL, derived_at DATETIME NOT NULL DEFAULT GETDATE())"""))
    c.execute(text("""CREATE TABLE Master_CONT_M_VND_CD (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), VND_CD NVARCHAR(20),
                      CONT NVARCHAR(20))"""))
    c.execute(text("""CREATE TABLE ARS_MERGE_RULES (rule_id INT IDENTITY(1,1), source_col NVARCHAR(100) NOT NULL,
                      source_value NVARCHAR(200) NOT NULL, target_value NVARCHAR(200) NOT NULL,
                      agg NVARCHAR(20) NOT NULL DEFAULT 'SUM', active BIT NOT NULL DEFAULT 1,
                      created_at DATETIME NOT NULL DEFAULT GETDATE(), modified_at DATETIME NOT NULL DEFAULT GETDATE(),
                      modified_by NVARCHAR(100) NULL)"""))

    def lit(v):
        if v is None:
            return "NULL"
        if isinstance(v, str):
            return "N'" + v.replace("'", "''") + "'"
        return repr(float(v)) if isinstance(v, float) else str(v)

    def ins(table, cols, rows):
        if len(rows) > 2000:     # scale run: literal 1000-row VALUES batches (no per-row round trip)
            for i in range(0, len(rows), 1000):
                vals = ", ".join("(" + ", ".join(lit(v) for v in r) + ")" for r in rows[i:i + 1000])
                c.execute(text(f"INSERT INTO {table} ({', '.join(cols)}) VALUES {vals}"))
        elif rows:
            c.execute(text(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + x for x in cols)})"),
                      [dict(zip(cols, r)) for r in rows])

    ins("ARS_STORE_SLOC_SETTINGS", ["SLOC", "KPI", "STATUS"], SLOCS)
    ins("ARS_MERGE_RULES", ["source_col", "source_value", "target_value"], MERGE)
    ins("vw_master_product", ["ARTICLE_NUMBER", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "RNG_SEG", "FAB", "M_VND_CD", "SZ"],
        mp_rows)
    ins("Master_ALC_INPUT_ST_MASTER", ["ST_CD", "RDC", "ST_STATUS", "LISTING"], stores)

    stock_stores = [s[0] for s in stores if s[0] != "S04"] + ["S07", "DH24"]
    stk = []
    for st in stock_stores:
        for a in arts:
            if rnd.random() < 0.45:
                continue
            for sloc in ("0001", "0002", "L-7 DAYS SALE-Q", "INTRANSIT", "0099", "XXXX"):
                if rnd.random() < 0.35:
                    continue
                v = Decimal(rnd.randint(-3, 40)) / Decimal(rnd.choice([1, 4])) if sloc == "0002" else \
                    Decimal(rnd.randint(0, 25)) + Decimal(rnd.choice([0, 0.5, 0.125]))
                stk.append((st, a[0], sloc, float(v), str(a[2])))   # quarters / eighths: exact in FLOAT and DECIMAL(18,3)
    stk.append(("S01", 9999999999, "0001", Decimal(5), "9999999"))                 # article not in the master
    if junk:   # a key the stock cannot cast (→ NULL) and a pending line with junk (→ 0): one key after the fill
        stk.append(("S01", arts[0][0], "0001", Decimal(7), "X12"))
    ins("ET_STORE_STOCK", ["WERKS", "MATNR", "SLOC", "PARTICULARS_VALUE", "GEN_ART_NUMBER"], stk)

    pend = []
    for i, a in enumerate(arts[: max(12, len(arts) // 6)]):
        st = stock_stores[i % len(stock_stores)]
        pend.append((st, a[1], str(a[2]), a[3], a[0], float(rnd.randint(1, 9)), 0, None))
    pend += [("S04", arts[1][1], str(arts[1][2]), arts[1][3], arts[1][0], 3.0, 0, "ALLOC"),   # store without stock
             ("S01", arts[2][1], str(arts[2][2]), arts[2][3], arts[2][0], 4.0, 1, None),      # closed
             ("S02", arts[3][1], str(arts[3][2]), arts[3][3], arts[3][0], 6.0, 0, "FA")]      # FA & CONS line
    if junk:
        pend.append(("S01", arts[0][1], "BAD", arts[0][3], arts[0][0], 2.0, 0, None))
    ins("ARS_PEND_ALC", ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ARTICLE_NUMBER", "PEND_QTY",
                         "IS_CLOSED", "ALLOC_TYPE"], pend)

    msa = []
    for a in arts + new_cat:
        for rdc in ("DH24", "DW01"):
            if a[1] == "NEW_CAT" and rdc == "DH24":
                continue
            if rnd.random() < 0.6:
                msa.append((2, rdc, a[1], str(a[2]), a[3], str(a[0]), float(rnd.randint(1, 50))))
    msa += [(1, "DH24", "OLD_ONLY", "1", "PNK", "1", 9.0)]                               # an older MSA run
    ins("ARS_MSA_TOTAL", ["sequence_id", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ARTICLE_NUMBER", "FNL_Q"], msa)

    calc = []
    for st, *_ in stores:
        if st == "S08":
            continue
        for mi, mc in enumerate(majcats + ["NEW_CAT"]):
            if (st, mc) == ("S01", "L_KURTI"):
                continue
            k = len(calc)
            calc.append((st, mc, [Decimal("12.50"), Decimal(0), None, Decimal("30.25"), Decimal(8)][k % 5],
                         [4, 0, 6, None, 3][k % 5], [10.0, 0.0, 14.0, None][k % 4], [1.25, 0.0, None, 3.333][k % 4],
                         ["1.2", "", None, "0", "1"][k % 5], [0.1, None, 0.0, 1.25, 1.0][k % 5],
                         [1.1, None, 0.0, 1.0][k % 4], [Decimal("0.5"), None, Decimal(0), Decimal(1),
                                                         Decimal("0.3333")][k % 5]))
    ins("ARS_CALC_ST_MAJ_CAT", ["ST_CD", "MAJ_CAT", "DISP_Q", "ACS_D", "ALC_D", "SAL_PD", "DISP_GR_DGR",
                                "LW_ACT_SL_GR_DGR", "BGT_SL_GR_DGR", "CONT"], calc)

    store_ids = [s[0] for s in stores]
    cont_mc = [(s, mc, rnd.choice([0.25, 0.5, None, 1.0])) for s in store_ids[::2] for mc in majcats]
    cont_mc += [("CO", mc, 0.75) for mc in majcats[:-1]]
    ins("Master_CONT_MAJ_CAT", ["ST_CD", "MAJ_CAT", "CONT"], cont_mc)
    clr_vals = [c_ for c_ in colours if c_] + ["NA"]
    cont_clr = [(s, mc, cl, rnd.choice([0.123456789, 0.5, None, 0.0, 0.33333333])) for s in store_ids[1::2]
                for mc in majcats for cl in clr_vals]
    cont_clr += [("CO", mc, cl, 0.2468013579) for mc in majcats for cl in clr_vals[:-1]]
    ins("Master_CONT_CLR", ["ST_CD", "MAJ_CAT", "CLR", "CONT"], cont_clr)
    cont_rng = [(s, mc, r, rnd.choice([0.1, 0.2, 0.3, None])) for s in store_ids for mc in majcats
                for r in ("E", "V", "P", "SP")]
    cont_rng += [("CO", mc, r, 0.25) for mc in majcats for r in ("E", "V", "P", "SP")]
    ins("Master_CONT_RNG_SEG", ["ST_CD", "MAJ_CAT", "RNG_SEG", "CONT"], cont_rng)
    cont_vnd = [(s, mc, v, rnd.choice(["0.25", "0.5", None])) for s in store_ids[:4] for mc in majcats
                for v in ("500101", "500202")]
    cont_vnd += [("CO", mc, "500101", "0.6") for mc in majcats]
    ins("Master_CONT_M_VND_CD", ["ST_CD", "MAJ_CAT", "VND_CD", "CONT"], cont_vnd)
    conn.commit()
    return len(stk)


# ---------------------------------------------------------------------------
# Run + snapshot
# ---------------------------------------------------------------------------
RULES: dict = {}
ONE_GROWTH = {"on": False}


def _build(engine, grid, one_pass, **extra):
    return gb._build_and_run_grid(engine, dict(grid, _one_pass=one_pass, **extra))


def _drop(engine, table):
    with engine.connect() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..#{table}') IS NOT NULL DROP TABLE [{table}]"))
        c.commit()


def _norm(v):
    if isinstance(v, float):
        r = round(v, 6)
        return 0.0 if r == 0 else r
    if isinstance(v, Decimal):
        return v.normalize() if v != 0 else Decimal(0)
    return v


def _snap(engine, table):
    with engine.connect() as c:
        t = f"tempdb..#{table}"
        cols = [tuple(r) for r in c.execute(text(
            "SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.is_nullable, "
            "c.collation_name FROM tempdb.sys.columns c WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id"),
            {"t": t}).fetchall()]
        idx = sorted(tuple(r) for r in c.execute(text(
            "SELECT i.name, i.type_desc, i.is_primary_key, i.is_unique, "
            "STUFF((SELECT ',' + c.name FROM tempdb.sys.index_columns ic JOIN tempdb.sys.columns c "
            "       ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "       WHERE ic.object_id = i.object_id AND ic.index_id = i.index_id ORDER BY ic.key_ordinal "
            "       FOR XML PATH('')), 1, 1, '') "
            "FROM tempdb.sys.indexes i WHERE i.object_id = OBJECT_ID(:t) AND i.index_id > 0"),
            {"t": t}).fetchall())
        rows = Counter(tuple(_norm(v) for v in r) for r in c.execute(text(f"SELECT * FROM [{table}]")).fetchall())
        c.commit()
    return {"columns": cols, "indexes": idx, "rows": rows}


def _assert_same(old, new, label):
    assert new["columns"] == old["columns"], f"{label}: columns differ\nold={old['columns']}\nnew={new['columns']}"
    assert new["indexes"] == old["indexes"], f"{label}: indexes differ\nold={old['indexes']}\nnew={new['indexes']}"
    if new["rows"] != old["rows"]:
        only_old = list((old["rows"] - new["rows"]).elements())[:5]
        only_new = list((new["rows"] - old["rows"]).elements())[:5]
        cols = [c[0] for c in old["columns"]]
        pytest.fail(f"{label}: rows differ ({sum(old['rows'].values())} old / {sum(new['rows'].values())} new)\n"
                    f"cols={cols}\nonly old: {only_old}\nonly new: {only_new}")


def _pre(engine, grid, state):
    """Bring the grid table to a start state."""
    _drop(engine, grid["output_table"])
    if state == "absent":
        return
    _build(engine, grid, one_pass=(state == "after_new"))
    if state == "evolved":          # a SLOC column gone and a stale one left from an older SLOC list
        with engine.connect() as c:
            c.execute(text(f"ALTER TABLE [{grid['output_table']}] DROP COLUMN [0002]"))
            c.execute(text(f"ALTER TABLE [{grid['output_table']}] ADD [ZZ_OLD_SLOC] FLOAT NULL"))
            c.commit()


def _pair(engine, grid, state="absent", **extra):
    _pre(engine, grid, state)
    r_old = _build(engine, grid, one_pass=False, **extra)
    s_old = _snap(engine, grid["output_table"])
    _pre(engine, grid, state)
    r_new = _build(engine, grid, one_pass=True, **extra)
    s_new = _snap(engine, grid["output_table"])
    return r_old, s_old, r_new, s_new


def _check_pair(res, label, one_pass_used=True):
    r_old, s_old, r_new, s_new = res
    _assert_same(s_old, s_new, label)
    assert r_new["rows"] == r_old["rows"] == sum(s_old["rows"].values()), label
    assert r_new["warnings"] == r_old["warnings"], f"{label}: warnings\nold={r_old['warnings']}\nnew={r_new['warnings']}"
    assert (r_new.get("build") == "one-pass") is one_pass_used, f"{label}: build={r_new.get('build')}"
    assert "build" not in r_old


@pytest.fixture(scope="module")
def engine():
    mp = pytest.MonkeyPatch()
    # Business rules never come from a database here (module fixtures run before conftest's)
    mp.setattr(br, "_load_all", lambda force=False: RULES)
    mp.setattr(one_growth, "_rule_flag", lambda key, default: ONE_GROWTH["on"])
    eng = _make_engine()
    with eng.connect() as c:
        _make_data(c)
    yield eng
    eng.dispose()
    mp.undo()


@pytest.fixture(scope="module")
def junk_results(engine):
    """Inputs WITH a key the stock cannot cast (NULL) colliding with a pending line's 0."""
    out = {}
    for g in GRIDS:
        out[g["id"]] = _pair(engine, g, "absent")
    # steady state for the article grids: the old steps fail on the NULL key (the
    # previous run's primary key is in place) — and so does a one-pass run
    errs = {}
    for g in GRIDS:
        if g["id"] not in ARTICLE_GRIDS:
            continue
        got = []
        for one_pass in (False, True):
            _pre(engine, g, "after_old")
            try:
                _build(engine, g, one_pass=one_pass)
                got.append(None)
            except Exception as e:  # noqa: BLE001
                got.append(re.sub(r"_{3,}[0-9A-F]{12}", "", type(e).__name__ + ": " + str(e).split("\n")[0])[:400])
        errs[g["id"]] = got
    return out, errs


@pytest.fixture(scope="module")
def results(engine, junk_results):
    """Junk rows removed: every grid from every start state."""
    with engine.connect() as c:
        c.execute(text("DELETE FROM ET_STORE_STOCK WHERE TRY_CAST(GEN_ART_NUMBER AS BIGINT) IS NULL"))
        c.execute(text("DELETE FROM ARS_PEND_ALC WHERE TRY_CAST(GEN_ART_NUMBER AS BIGINT) IS NULL"))
        c.commit()
    out = {}
    for g in GRIDS:
        for state in ("absent", "after_old", "after_new", "evolved"):
            out[(g["id"], state)] = _pair(engine, g, state)
    return out


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("gid", [g["id"] for g in GRIDS])
def test_null_keys_fresh_table_same(junk_results, gid):
    out, _ = junk_results
    _check_pair(out[gid], f"grid {gid} (NULL keys, new table)")


def test_null_key_collision_kept_highest_stk_ttl(junk_results):
    out, _ = junk_results
    _, s_old, _, _ = out[7]
    cols = [c[0] for c in s_old["columns"]]
    rows = [dict(zip(cols, r)) for r in s_old["rows"].elements()]
    zero = [r for r in rows if r["WERKS"] == "S01" and r["GEN_ART_NUMBER"] == 0]
    assert len(zero) == 1 and zero[0]["STK_TTL"] == 7.0, zero     # the stock row (7) won over the pending row (0)


@pytest.mark.parametrize("gid", sorted(ARTICLE_GRIDS))
def test_null_keys_on_existing_key_fail_both_ways(junk_results, gid):
    _, errs = junk_results
    old, new = errs[gid]
    assert old and new, errs[gid]
    assert "NULL" in old and old == new


@pytest.mark.parametrize("state", ["absent", "after_old", "after_new", "evolved"])
@pytest.mark.parametrize("gid", [g["id"] for g in GRIDS])
def test_same_grid_table(results, gid, state):
    _check_pair(results[(gid, state)], f"grid {gid} from {state}")


def test_inputs_cover_the_cases(results):
    """The synthetic inputs really hit the branches the proof is about."""
    r_mj = results[(1, "absent")]
    s = r_mj[1]
    cols = [c[0] for c in s["columns"]]
    rows = [dict(zip(cols, r)) for r in s["rows"].elements()]
    werks = {r["WERKS"] for r in rows}
    assert "S04" in werks                                   # S5 rows for a store without stock
    assert not werks & {"S05", "S07", "DH24"}               # LISTING filter
    assert "NEW_CAT" in {r["MAJ_CAT"] for r in rows}        # S5 key only the MSA carries
    s08 = [r for r in rows if r["WERKS"] == "S08"]
    assert s08 and all(r["ACS_D"] is None and r["DISP_Q"] == 0 for r in s08)   # lookup without a match
    for c in ("LISTING", "DISP_Q", "ACS_D", "ALC_D", "SAL_PD", "DISP_GR_DGR", "LW_ACT_SL_GR_DGR",
              "BGT_SL_GR_DGR", "CONT", "MBQ", "OPT_CNT", "STR"):
        assert c in cols, c
    assert any(r["MBQ"] for r in rows) and any(r["OPT_CNT"] for r in rows) and any(r["STR"] for r in rows)
    fab = results[(3, "absent")][0]["warnings"]
    assert "Lookup table 'Master_CONT_FAB' not found in DB" in fab
    assert any("1/COUNT" in w for w in fab)
    def rows_of(gid):
        s_ = results[(gid, "absent")][1]
        cs = [c[0] for c in s_["columns"]]
        return [dict(zip(cs, r)) for r in s_["rows"].elements()]

    clr = rows_of(2)
    assert any(r["CLR"] == "NA" for r in clr)                           # NULL key filled
    # CONT keeps the type of ARS_CALC_ST_MAJ_CAT.CONT (DECIMAL(9,4)), so the CO value 0.2468013579 is 0.2468
    assert any(r["CONT"] is not None and float(r["CONT"]) == 0.2468 for r in clr)       # CO fallback row
    assert any(r["CONT"] is not None and float(r["CONT"]) not in (0.0, 0.2468) for r in clr)
    mrs = rows_of(4)
    assert {"EV", "PSP"} <= {r["MERGE_RNG_SEG"] for r in mrs}           # derived master keys
    assert any(r["CONT"] not in (None, 0) for r in mrs if r["MERGE_RNG_SEG"] in ("EV", "PSP"))
    assert any(r["CONT"] not in (None, 0) for r in rows_of(5))          # BIGINT key ↔ text VND_CD
    vnd_cols = [c[0] for c in results[(5, "absent")][1]["columns"]]
    assert dict((c[0], c[1]) for c in results[(5, "absent")][1]["columns"])["M_VND_CD"] == "bigint"
    assert "CONT" in vnd_cols
    stk_cols = [c[0] for c in results[(6, "absent")][1]["columns"]]
    assert "L-7 DAYS SALE-Q" not in stk_cols and "STR" not in stk_cols
    art_cols = [c[0] for c in results[(7, "absent")][1]["columns"]]
    assert "LW_ACT_SL_GR_DGR" in art_cols and "CONT" not in art_cols and "MBQ" not in art_cols
    evolved = [c[0] for c in results[(1, "evolved")][1]["columns"]]
    assert "ZZ_OLD_SLOC" not in evolved and evolved.index("0002") > evolved.index("STK_TTL")


def test_row_scope_rdc_same(engine, results):
    for gid in (1, 2, 4):
        g = next(x for x in GRIDS if x["id"] == gid)
        _check_pair(_pair(engine, g, "after_old", _row_scope="RDC"), f"grid {gid} RDC scope")


def test_one_growth_on_same(engine, results):
    ONE_GROWTH["on"] = True
    try:
        for gid in (1, 2):
            g = next(x for x in GRIDS if x["id"] == gid)
            _check_pair(_pair(engine, g, "after_new"), f"grid {gid} LST_ONE_GROWTH on")
    finally:
        ONE_GROWTH["on"] = False


def test_duplicate_lookup_key_runs_old_steps(engine, results):
    """A store twice in the store master: the old UPDATE took either row; the
    one-pass build does not guess — it hands over to the old steps."""
    with engine.connect() as c:
        c.execute(text("INSERT INTO Master_ALC_INPUT_ST_MASTER SELECT TOP 1 * FROM Master_ALC_INPUT_ST_MASTER "
                       "WHERE ST_CD = 'S01'"))
        c.commit()
    try:
        g = GRIDS[1]
        _check_pair(_pair(engine, g, "after_old"), "duplicate store row", one_pass_used=False)
    finally:
        with engine.connect() as c:
            c.execute(text(";WITH d AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY ST_CD ORDER BY ST_CD) rn "
                           "FROM Master_ALC_INPUT_ST_MASTER) DELETE FROM d WHERE rn > 1"))
            c.commit()


def test_extra_index_runs_old_steps(engine, results):
    g = GRIDS[0]
    states = []
    for one_pass in (False, True):
        _pre(engine, g, "after_old")
        with engine.connect() as c:
            c.execute(text(f"CREATE INDEX IX_ZZOP_STK ON [{g['output_table']}] ([STK_TTL])"))
            c.commit()
        r = _build(engine, g, one_pass=one_pass)
        states.append((r, _snap(engine, g["output_table"])))
    (r_old, s_old), (r_new, s_new) = states
    _assert_same(s_old, s_new, "extra index")
    assert "build" not in r_new and r_new["warnings"] == r_old["warnings"]
    assert any(i[0] == "IX_ZZOP_STK" for i in s_new["indexes"])


def test_calc_without_cont_same(engine, results):
    """CONT then comes only from Master_CONT_<X> (its own type) — or 1/COUNT as FLOAT."""
    with engine.connect() as c:
        c.execute(text("SELECT * INTO #ZZOP_CALC_KEEP FROM ARS_CALC_ST_MAJ_CAT"))
        c.execute(text("ALTER TABLE ARS_CALC_ST_MAJ_CAT DROP COLUMN CONT"))
        c.commit()
    try:
        for gid in (1, 2, 3, 5):
            g = next(x for x in GRIDS if x["id"] == gid)
            _check_pair(_pair(engine, g, "after_old"), f"grid {gid} calc without CONT")
    finally:
        with engine.connect() as c:
            c.execute(text("DROP TABLE ARS_CALC_ST_MAJ_CAT"))
            c.execute(text("SELECT * INTO ARS_CALC_ST_MAJ_CAT FROM #ZZOP_CALC_KEEP"))
            c.execute(text("DROP TABLE #ZZOP_CALC_KEEP"))
            c.commit()


@pytest.mark.parametrize("flag_on", [False, True])
def test_business_rule_switches_the_build(engine, results, business_rule, flag_on):
    if flag_on:
        business_rule("GB_ONE_PASS")
    g = dict(GRIDS[1])               # no `_one_pass` pin: the build reads the rule itself
    _pre(engine, g, "after_old")
    r = gb._build_and_run_grid(engine, g)
    assert (r.get("build") == "one-pass") is flag_on


def test_old_path_unchanged_when_off(engine, results, monkeypatch):
    """OFF never enters the one-pass module."""
    def boom(*a, **k):
        raise AssertionError("one-pass build called with the rule off")
    monkeypatch.setattr(gbop, "build", boom)
    for g in GRIDS[:2]:
        _pre(engine, g, "after_old")
        assert "build" not in _build(engine, g, one_pass=False)


# ---------------------------------------------------------------------------
# Opt-in scale run: ARS_GB_PERF_STORES=200 ARS_GB_PERF_MAJCAT=40 ARS_GB_PERF_GEN=6
# ---------------------------------------------------------------------------
PERF_STORES = int(os.getenv("ARS_GB_PERF_STORES", "0") or 0)


@pytest.mark.skipif(PERF_STORES <= 0, reason="ARS_GB_PERF_STORES not set (opt-in timing run)")
def test_scale_timing_and_same_tables():
    mp = pytest.MonkeyPatch()
    mp.setattr(br, "_load_all", lambda force=False: RULES)
    mp.setattr(one_growth, "_rule_flag", lambda key, default: False)
    eng = _make_engine()
    try:
        with eng.connect() as c:
            n_stock = _make_data(c, n_extra_stores=PERF_STORES, n_majcat=int(os.getenv("ARS_GB_PERF_MAJCAT", "30")),
                                 n_gen=int(os.getenv("ARS_GB_PERF_GEN", "6")),
                                 colours=tuple(f"C{i:02d}" for i in range(int(os.getenv("ARS_GB_PERF_CLR", "8")))),
                                 seed=11, junk=False)
        lines = [f"stock rows {n_stock}"]
        tot_old = tot_new = 0.0
        for g in [GRIDS[i] for i in (0, 1, 6, 7)]:          # MJ, CLR, GEN_ART, VAR_ART
            times = {}
            snaps = {}
            for one_pass in (False, True):
                _pre(eng, g, "after_old" if not one_pass else "after_new")
                t = time.time()
                r = _build(eng, g, one_pass=one_pass)
                times[one_pass] = time.time() - t
                snaps[one_pass] = (r, _snap(eng, g["output_table"]))
            _assert_same(snaps[False][1], snaps[True][1], f"scale {g['grid_name']}")
            assert snaps[True][0].get("build") == "one-pass"
            tot_old += times[False]
            tot_new += times[True]
            lines.append(f"{g['grid_name']:<12} rows {snaps[False][0]['rows']:>9}  "
                         f"old {times[False]:7.1f}s  one-pass {times[True]:7.1f}s")
        lines.append(f"{'TOTAL':<12} {'':>14}  old {tot_old:7.1f}s  one-pass {tot_new:7.1f}s")
        print("\n" + "\n".join(lines))
    finally:
        eng.dispose()
        mp.undo()
