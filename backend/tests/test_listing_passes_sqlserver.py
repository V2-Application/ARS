"""
Listing speed Part F — LST_FEWER_PASSES and LST_LISTING_CX on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_listing_passes_sqlserver.py -v

Every table is a session temp table: one pinned connection (StaticPool) and a
before_cursor_execute hook that rewrites dbo.X / [X] / X to #X. Nothing
persists after the connection closes.

A synthetic listing (stores × options, CLR A / A_MIX / RED / BLU, a NULL CLR
and a NULL GEN_ART_NUMBER row, NULL / zero stock, IS_NEW rows) and every
source Parts 3.5 – 3.6 read are built as #temp tables: ARS_CALC_ST_MAJ_CAT
(missing store × MAJ_CAT rows, '' / 'x' / '0' ACS_D, DISP_GR_DGR NULL / 0),
ARS_CALC_ST_ART ('' / ' 0 ' / NULL cascade values), MASTER_GEN_ART_SALE
('abc' SAL_PD), MASTER_GEN_ART_AGE, ARS_NL_TBL_HOLD_TRACKING (closed, zero,
other-type and NULL-CLR holds), ARS_MSA_GEN_ART (VARCHAR(MAX) columns with
padded MAJ_CAT / CLR, '1000005.0' article numbers, '' / '-3' / 'x' FNL_Q,
the same option at both RDCs, typed rows) and ARS_MSA_VAR_ART (sizes at one
or both RDCs).

OLD = the per-step updates (legacy_part35_to_355 + legacy_part36_classify,
moved unchanged from listing.py) on one copy; NEW = run_fewer_passes (with its
fallback, as listing.py runs it) on an identical copy. Every column of every
row must match (order-independent, floats to 6 places), the column list and
types must match, and so must the counts the run logs.

Opt-in timing: ARS_TEST_PASSES_BENCH=<listing rows> (e.g. 1000000) runs
test_bench_old_vs_new and prints seconds per path (SQL Express).
"""
from __future__ import annotations

import os
import re
import sys
import time
from collections import Counter
from types import SimpleNamespace

import pytest
from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_passes as lp  # noqa: E402
from app.utils.db_helpers import run_sql  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

LST = "ARS_LISTING"
MSA = "ARS_MSA_GEN_ART"
TABLES = [LST, lp.CALC_MAJ, lp.CALC_ART, lp.SALE_TABLE, lp.AGE_TABLE, lp.HOLD_TABLE, MSA, lp.VAR_TABLE]


def _rewrite(sql: str) -> str:
    for t in sorted(TABLES, key=len, reverse=True):
        sql = re.sub(rf"OBJECT_ID\('dbo\.{t}'", f"OBJECT_ID('tempdb..#{t}'", sql)
        sql = re.sub(rf"dbo\.{t}\b", f"#{t}", sql)
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w]){t}\b", f"#{t}", sql)
    return sql


@pytest.fixture(scope="module")
def engine():
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool
    from urllib.parse import quote_plus

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _hook(conn, cursor, statement, parameters, context, executemany):
        return _rewrite(statement), parameters

    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine):
    with engine.connect() as c:
        _drop_all(c)
        yield c
        c.rollback()
        _drop_all(c)


def _drop_all(c):
    for t in TABLES:
        c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))
    c.commit()


# listing.py's table_exists / get_columns read INFORMATION_SCHEMA of the
# current database by name; the #temp twins live in tempdb.
def _exists(c, name):
    return c.execute(text(f"SELECT OBJECT_ID('tempdb..#{name}')")).scalar() is not None


def _cols(c, name):
    return [r[0] for r in c.execute(text(
        f"SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID('tempdb..#{name}') "
        f"ORDER BY column_id")).fetchall()]


def _types(c, name):
    return {r[0].upper(): r[1].lower() for r in c.execute(text(
        f"SELECT c.name, t.name FROM tempdb.sys.columns c "
        f"JOIN tempdb.sys.types t ON t.user_type_id = c.user_type_id "
        f"WHERE c.object_id = OBJECT_ID('tempdb..#{name}')")).fetchall()}


# ---------------------------------------------------------------------------
# Synthetic listing + sources
# ---------------------------------------------------------------------------
def make_listing(c, n_rows: int, n_stores: int = 12, n_maj: int = 7, edge_rows: bool = True):
    """Part 1 / Part 2 shape of ARS_LISTING (heap). Row i: store i % S,
    option k = i // S → article k // 4 (one MAJ_CAT per article), CLR by k % 4."""
    run_sql(c, f"""
        CREATE TABLE {LST} (
            [WERKS] NVARCHAR(50), [RDC] NVARCHAR(50), [MAJ_CAT] NVARCHAR(100),
            [GEN_ART_NUMBER] BIGINT NULL, [CLR] NVARCHAR(100),
            [0001] FLOAT NULL, [L-7 DAYS SALE-Q] FLOAT NULL,
            [STK_TTL] FLOAT NULL DEFAULT 0, [STR] FLOAT NULL DEFAULT 0,
            [IS_NEW] BIT NOT NULL DEFAULT 0, [OPT_TYPE] NVARCHAR(10) NULL,
            [ST_STATUS] NVARCHAR(50) NULL)""")
    run_sql(c, f"""
        ;WITH n AS (SELECT TOP ({int(n_rows)}) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) - 1 AS i
                    FROM sys.all_columns a CROSS JOIN sys.all_columns b
                    CROSS JOIN (VALUES (1), (2), (3), (4)) z(x))
        INSERT INTO {LST} ([WERKS], [RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [0001],
                           [L-7 DAYS SALE-Q], [STK_TTL], [STR], [IS_NEW], [OPT_TYPE], [ST_STATUS])
        SELECT 'S' + RIGHT('000' + CAST(a.s AS VARCHAR(10)), 3),
               CASE WHEN a.s % 3 = 0 THEN 'DW01' ELSE 'DH24' END,
               'M' + RIGHT('00' + CAST(b.art % {int(n_maj)} AS VARCHAR(10)), 2),
               CAST(1000000 + b.art AS BIGINT),
               CASE b.ci WHEN 0 THEN 'A' WHEN 1 THEN 'A_MIX' WHEN 2 THEN 'RED' ELSE 'BLU' END,
               CAST((n.i * 37) % 50 AS FLOAT), CAST((n.i * 13) % 7 AS FLOAT),
               CASE WHEN n.i % 97 = 5 THEN NULL
                    WHEN (n.i * 7) % 10 < 3 THEN 0
                    WHEN n.i % 89 = 3 THEN 2.5
                    ELSE CAST((n.i * 37) % 50 AS FLOAT) END,
               CAST((n.i * 13) % 7 AS FLOAT),
               CASE WHEN n.i % 11 = 0 THEN 1 ELSE 0 END, NULL, ''
        FROM n
        CROSS APPLY (SELECT n.i % {int(n_stores)} AS s, n.i / {int(n_stores)} AS k) a
        CROSS APPLY (SELECT a.k / 4 AS art, a.k % 4 AS ci) b""")
    if edge_rows:
        run_sql(c, f"""
            INSERT INTO {LST} ([WERKS], [RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [STK_TTL], [IS_NEW], [ST_STATUS])
            VALUES ('S001', 'DH24', 'M00', NULL, 'RED', 4, 0, ''),
                   ('S001', 'DH24', 'M00', 1000000, NULL, 0, 1, ''),
                   ('S002', 'DH24', 'M01', 1000001, NULL, 30, 0, NULL),
                   ('S004', 'DH24', 'M99', 1999999, 'A', 0, 0, '')""")
    return c.execute(text(f"SELECT COUNT(*) FROM {LST}")).scalar()


def make_sources(c, s):
    """Every source of Parts 3.5 – 3.55 from the listing's own keys, shaped
    by the scenario `s`. Hashes are CHECKSUMs → deterministic."""
    opts = (f"SELECT DISTINCT [WERKS], [RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], "
            f"ABS(CHECKSUM([WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR])) AS h FROM {LST}")
    if s.calc:
        acs, alc = ("DPN", "SAL_D") if s.calc == "legacy" else ("ACS_D", "ALC_D")
        gr = ", CAST(CASE X.h % 5 WHEN 0 THEN NULL WHEN 1 THEN 0 WHEN 2 THEN 1.25 ELSE 0.9 END AS FLOAT) AS [DISP_GR_DGR]" \
            if s.gr_col else ""
        run_sql(c, f"""
            SELECT X.[ST_CD], X.[MAJ_CAT],
                   CAST(CASE X.h % 7 WHEN 0 THEN '' WHEN 1 THEN 'x' WHEN 2 THEN '0'
                        ELSE CAST(X.h % 30 + 1 AS NVARCHAR(10)) END AS NVARCHAR(50)) AS [{acs}],
                   CAST(CASE WHEN X.h % 13 = 0 THEN NULL ELSE (X.h % 20) / 2.0 END AS FLOAT) AS [{alc}]
                   {gr},
                   CAST(CASE X.h % 4 WHEN 0 THEN '1' WHEN 1 THEN '0' WHEN 2 THEN NULL ELSE '2' END AS NVARCHAR(10)) AS [LISTING],
                   CAST(CASE X.h % 5 WHEN 0 THEN NULL WHEN 1 THEN 1 WHEN 2 THEN 3 ELSE 2 END AS FLOAT) AS [I_ROD],
                   CAST(X.h % 3 AS FLOAT) AS [CLR_MIN], CAST(X.h % 9 AS FLOAT) AS [CLR_MAX]
            INTO {lp.CALC_MAJ}
            FROM (SELECT DISTINCT [WERKS] AS [ST_CD], [MAJ_CAT], ABS(CHECKSUM([WERKS], [MAJ_CAT])) AS h
                  FROM {LST}) X
            WHERE X.h % 10 <> 0""")
    if s.art:
        keys = ["[GEN_ART_NUMBER]"] + (["[CLR]"] if s.art_clr else [])
        run_sql(c, f"""
            SELECT X.[ST_CD], X.[MAJ_CAT], {', '.join('X.' + k for k in keys)},
                   CAST(CASE X.h % 5 WHEN 0 THEN '' WHEN 1 THEN ' 0 ' WHEN 2 THEN NULL WHEN 3 THEN '2' ELSE '1' END AS NVARCHAR(50)) AS [LISTING],
                   CAST(CASE X.h % 4 WHEN 0 THEN '1' WHEN 1 THEN '0' WHEN 2 THEN '4' ELSE NULL END AS NVARCHAR(50)) AS [I_ROD],
                   CAST(CASE X.h % 3 WHEN 0 THEN 0 WHEN 1 THEN 5 ELSE NULL END AS FLOAT) AS [FOCUS_W_CAP],
                   CAST(CASE WHEN X.h % 2 = 0 THEN 7 ELSE NULL END AS FLOAT) AS [FOCUS_WO_CAP]
            INTO {lp.CALC_ART}
            FROM (SELECT DISTINCT [WERKS] AS [ST_CD], [MAJ_CAT], {', '.join(keys)},
                         ABS(CHECKSUM([WERKS], [MAJ_CAT], {', '.join(keys)})) AS h
                  FROM {LST} WHERE [GEN_ART_NUMBER] IS NOT NULL) X
            WHERE X.h % 3 = 0""")
    if s.sale:
        sal = "SAL_PD" if s.sale == "sal_pd" else "SAL_X"
        run_sql(c, f"""
            SELECT O.[WERKS] AS [ST_CD], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR],
                   CAST(CASE O.h % 6 WHEN 0 THEN 'abc' WHEN 1 THEN ''
                        ELSE CAST((O.h % 100) / 10.0 AS NVARCHAR(50)) END AS NVARCHAR(50)) AS [{sal}]
            INTO {lp.SALE_TABLE}
            FROM ({opts}) O WHERE O.h % 2 = 0""")
    if s.age:
        age = "AGE" if s.age == "age" else "AGE_DAYS"
        run_sql(c, f"""
            SELECT O.[WERKS] AS [ST_CD], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR],
                   CAST(O.h % 400 AS INT) AS [{age}]
            INTO {lp.AGE_TABLE}
            FROM ({opts}) O WHERE O.h % 5 <> 0""")
    if s.hold:
        hold_rem = "CAST('abc' AS NVARCHAR(20))" if s.hold == "broken" else \
            "CAST(CASE Z.sz WHEN 1 THEN O.h % 9 WHEN 2 THEN 0 ELSE 3 END AS FLOAT)"
        typ = (", CAST(CASE O.h % 4 WHEN 0 THEN 'GRT' WHEN 1 THEN NULL WHEN 2 THEN '' ELSE 'FRESH' END "
               "AS NVARCHAR(10)) AS [ALLOC_TYPE]") if s.typed else ""
        run_sql(c, f"""
            SELECT O.[WERKS], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR],
                   CAST(O.[GEN_ART_NUMBER] * 10 + Z.sz AS BIGINT) AS [VAR_ART],
                   {hold_rem} AS [HOLD_REM],
                   CAST(CASE WHEN Z.sz = 3 AND O.h % 2 = 0 THEN 1 WHEN Z.sz = 2 AND O.h % 3 = 0 THEN NULL ELSE 0 END AS BIT) AS [IS_CLOSED]
                   {typ}
            INTO {lp.HOLD_TABLE}
            FROM ({opts}) O CROSS JOIN (VALUES (1), (2), (3)) Z(sz)
            WHERE O.h % 7 IN (0, 1) AND O.[CLR] IS NOT NULL""")
        # NULL-CLR options: an open hold that matches through ISNULL(CLR, '')
        run_sql(c, f"""
            INSERT INTO {lp.HOLD_TABLE} ([WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [VAR_ART],
                                         [HOLD_REM], [IS_CLOSED]{', [ALLOC_TYPE]' if s.typed else ''})
            SELECT [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], NULL, [GEN_ART_NUMBER] * 10, '5', 0
                   {", 'FRESH'" if s.typed else ''}
            FROM {LST} WHERE [CLR] IS NULL AND [GEN_ART_NUMBER] IS NOT NULL""")
    typ_msa = (", CAST(CASE X.h % 5 WHEN 0 THEN 'GRT' WHEN 1 THEN NULL ELSE 'FRESH' END AS NVARCHAR(MAX)) AS [ALLOC_TYPE]"
               if s.typed else "")
    fnl = ("CAST(CASE (X.h + Z.d) % 6 WHEN 0 THEN '0' WHEN 1 THEN '' WHEN 2 THEN '-3' WHEN 3 THEN 'x' "
           "ELSE CAST((X.h + Z.d) % 40 AS NVARCHAR(10)) END AS NVARCHAR(MAX)) AS [FNL_Q]")
    run_sql(c, f"""
        SELECT CAST(X.[RDC] AS NVARCHAR(MAX)) AS [RDC],
               CAST(CASE WHEN X.h % 3 = 0 THEN ' ' + X.[MAJ_CAT] + ' ' ELSE X.[MAJ_CAT] END AS NVARCHAR(MAX)) AS [MAJ_CAT],
               CAST(CASE WHEN X.h % 4 = 0 THEN CAST(X.[GEN_ART_NUMBER] AS NVARCHAR(30)) + '.0'
                         ELSE CAST(X.[GEN_ART_NUMBER] AS NVARCHAR(30)) END AS NVARCHAR(MAX)) AS [GEN_ART_NUMBER],
               CAST(CASE WHEN X.h % 5 = 0 THEN X.[CLR] + ' ' ELSE X.[CLR] END AS NVARCHAR(MAX)) AS [CLR],
               {fnl if s.msa_fnl else "CAST(CASE WHEN X.h >= 0 THEN '1' END AS NVARCHAR(MAX)) AS [QTY]"}
               {typ_msa}
        INTO {MSA}
        FROM (SELECT R.[RDC], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR],
                     ABS(CHECKSUM(R.[RDC], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR])) AS h
              FROM (SELECT DISTINCT [MAJ_CAT], [GEN_ART_NUMBER], [CLR] FROM {LST}) O
              CROSS JOIN (VALUES ('DH24'), ('DW01'), ('DB03')) R([RDC])) X
        CROSS JOIN (VALUES (1), (2)) Z(d)
        WHERE X.h % 4 <> 1""")
    run_sql(c, f"INSERT INTO {MSA} ([RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR]) VALUES ('DH24', NULL, '1000001', 'RED')")
    if s.var:
        rdc = "CAST(X.[RDC] AS NVARCHAR(MAX)) AS [RDC], " if s.var_rdc else ""
        sz = ("CAST(CASE Z.sz WHEN 1 THEN 'S' WHEN 2 THEN ' M' ELSE 'L ' END AS NVARCHAR(MAX)) AS [SZ], "
              if "sz" in s.var else "")
        art = ("CAST(X.[GEN_ART_NUMBER] * 10 + Z.sz AS NVARCHAR(MAX)) AS [ARTICLE_NUMBER], "
               if "art" in s.var else "")
        typ_var = (", CAST(CASE X.h % 6 WHEN 0 THEN 'GRT' ELSE 'FRESH' END AS NVARCHAR(MAX)) AS [ALLOC_TYPE]"
                   if s.typed else "")
        vfnl = ("CAST(CASE (X.h + Z.sz) % 5 WHEN 0 THEN '0' WHEN 1 THEN '' ELSE CAST((X.h + Z.sz) % 9 AS NVARCHAR(10)) END "
                "AS NVARCHAR(MAX)) AS [FNL_Q]")
        run_sql(c, f"""
            SELECT {rdc}CAST(X.[MAJ_CAT] AS NVARCHAR(MAX)) AS [MAJ_CAT],
                   CAST(X.[GEN_ART_NUMBER] AS NVARCHAR(MAX)) AS [GEN_ART_NUMBER],
                   CAST(X.[CLR] AS NVARCHAR(MAX)) AS [CLR], {sz}{art}{vfnl}
                   {typ_var}
            INTO {lp.VAR_TABLE}
            FROM (SELECT R.[RDC], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR],
                         ABS(CHECKSUM(R.[RDC], O.[MAJ_CAT], O.[GEN_ART_NUMBER], O.[CLR])) AS h
                  FROM (SELECT DISTINCT [MAJ_CAT], [GEN_ART_NUMBER], [CLR] FROM {LST}) O
                  CROSS JOIN (VALUES ('DH24'), ('DW01')) R([RDC])) X
            CROSS JOIN (VALUES (1), (2), (3)) Z(sz)
            WHERE (X.h + Z.sz) % 3 <> 0""")


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
BASE = dict(calc="new", gr_col=True, art=True, art_clr=True, sale="sal_pd", age="age",
            hold="ok", typed=True, msa_fnl=True, var="sz+art", var_rdc=True,
            rdc_mode="own", rdc_filter=True, mc_where=False, growth=True, floor=2,
            threshold=0.6, default_acs=18)


def scen(**kw):
    d = dict(BASE)
    d.update(kw)
    return SimpleNamespace(**d)


SCENARIOS = {
    "own_everything": scen(),
    "own_growth_off_no_floor": scen(growth=False, floor=None, threshold=0.5, default_acs=None),
    "all_rdcs_club_by_size": scen(rdc_mode="all", rdc_filter=False, floor=3),
    "all_rdcs_club_by_article": scen(rdc_mode="all", rdc_filter=False, var="art"),
    "own_no_var_rdc": scen(var_rdc=False, mc_where=True),
    "legacy_names_untyped": scen(calc="legacy", gr_col=False, art_clr=False, sale="no_sal_pd",
                                 age="no_age_col", hold=None, typed=False, mc_where=True),
    "no_sources": scen(calc=None, art=False, sale=None, age=None, hold=None, msa_fnl=False,
                       var=None, floor=None),
    "growth_on_without_gr_column": scen(gr_col=False),
}
# One pass refused → the per-step updates (same table, by construction)
REFUSED = {
    "cross_rdc": scen(rdc_mode="cross"),
    "all_rdcs_var_without_size_key": scen(rdc_mode="all", rdc_filter=False, var="none"),
}


def req_of(s):
    return SimpleNamespace(msa_table=MSA, alloc_type="FRESH", rdc_mode=s.rdc_mode,
                           stock_threshold_pct=s.threshold, size_threshold=0.5,
                           default_acs_d=s.default_acs)


def filters_of(s):
    rdc_filter = (" AND LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(100)))) IN ('DH24', 'DW01')"
                  if s.rdc_filter else "")
    mc_where = " AND [MAJ_CAT] IN ('M00', 'M01', 'M02', 'M04', 'M05', 'M06')" if s.mc_where else ""
    return rdc_filter, mc_where


def _time_step_into(labels):
    def _time_step(label, t0):
        labels.append(label)
        return time.time()
    return _time_step


def _set_rules(business_rule, s):
    if s.floor:
        business_rule("LST_IROD_AMIX_FLOOR", s.floor)
    else:
        business_rule("LST_IROD_AMIX_FLOOR", 2, active=False)


def old_path(c, s, total, labels):
    """Today: the per-step updates (OFF path of listing.py)."""
    rdc_filter, mc_where = filters_of(s)
    req = req_of(s)
    ts = _time_step_into(labels)
    t0 = lp.legacy_part35_to_355(c, run_sql, LST, req, s.growth, s.rdc_mode == "all",
                                 "RDC", rdc_filter, mc_where, _exists, _cols, ts, time.time())
    rl, mixl, tbl, toc, untagged, t0 = lp.legacy_part36_classify(
        c, run_sql, LST, req, total, ts, t0, 0, 0, 0, 0, total)
    mix_before = c.execute(text(f"SELECT COUNT(*) FROM [{LST}] WHERE [OPT_TYPE] = 'MIX'")).scalar() or 0
    return {"RL": rl, "MIX": mixl, "TBL": tbl, "TBC": toc, "untagged": untagged,
            "mix_before": mix_before}


def new_path(c, s, total, labels):
    """LST_FEWER_PASSES ON, exactly as listing.py wires it (fallback included)."""
    rdc_filter, mc_where = filters_of(s)
    req = req_of(s)
    fp = lp.run_fewer_passes(c, run_sql, LST, req=req, one_growth_on=s.growth,
                             central_pool=s.rdc_mode == "all", msa_rdc_col="RDC",
                             msa_rdc_filter=rdc_filter, mc_where=mc_where,
                             table_exists=_exists, get_columns=_cols, column_types=_types,
                             total=total)
    if fp is not None:
        labels.append("one pass")
        return {k: fp[k] for k in ("RL", "MIX", "TBL", "TBC", "untagged", "mix_before")}
    labels.append("fallback")
    return old_path(c, s, total, labels)


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------
def snapshot(c):
    meta = [tuple(r) for r in c.execute(text(
        f"SELECT name, column_id, system_type_id, max_length, precision, scale, is_nullable, "
        f"CASE WHEN default_object_id = 0 THEN 0 ELSE 1 END "
        f"FROM tempdb.sys.columns WHERE object_id = OBJECT_ID('tempdb..#{LST}') "
        f"ORDER BY column_id")).fetchall()]
    res = c.execute(text(f"SELECT * FROM {LST}"))
    rows = Counter(tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in res.fetchall())
    return meta, rows


def assert_same(old, new):
    (m1, r1), (m2, r2) = old, new
    assert m1 == m2, f"column metadata differs:\nold {m1}\nnew {m2}"
    if r1 != r2:
        only_old = list((r1 - r2).elements())[:5]
        only_new = list((r2 - r1).elements())[:5]
        raise AssertionError(f"rows differ ({sum((r1 - r2).values())} old-only, "
                             f"{sum((r2 - r1).values())} new-only)\nold: {only_old}\nnew: {only_new}")


def run_both(c, s, business_rule, n_rows=6000, cx=False, new=new_path, prep=None):
    _set_rules(business_rule, s)
    total = make_listing(c, n_rows)
    if prep:
        prep(c)
    make_sources(c, s)
    lo, ln = [], []
    old_counts = old_path(c, s, total, lo)
    old = snapshot(c)
    run_sql(c, f"DROP TABLE {LST}")
    assert make_listing(c, n_rows) == total
    if prep:
        prep(c)
    if cx:
        assert lp.create_listing_indexes_cx(c, run_sql, LST) == "clustered"
    new_counts = new(c, s, total, ln)
    after = snapshot(c)
    assert_same(old, after)
    assert new_counts == old_counts
    return old, after, old_counts, lo, ln


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_one_pass_equals_per_step_updates(conn, business_rule, name):
    s = SCENARIOS[name]
    old, new, counts, lo, ln = run_both(conn, s, business_rule)
    assert ln == ["one pass"], f"{name}: one pass was not used ({ln})"
    # the data really exercises the rules: several OPT_TYPEs, written values
    types = {r[0] for r in conn.execute(text(f"SELECT DISTINCT [OPT_TYPE] FROM {LST}")).fetchall()}
    assert {"MIX", "L"} <= types
    if s.msa_fnl:
        assert {"TBL", "TBC", "RL"} <= types, types
    assert counts["untagged"] == 0
    assert counts["mix_before"] == counts["MIX"] > 0


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refused_settings_run_the_per_step_updates(conn, business_rule, name):
    s = REFUSED[name]
    _, _, _, _, ln = run_both(conn, s, business_rule)
    assert ln[0] == "fallback" and "one pass" not in ln


def test_failed_one_pass_falls_back_to_the_same_table(conn, business_rule):
    # HOLD_REM as text: SUM() cannot compile → the one UPDATE fails, is rolled
    # back, and the per-step updates run (where the hold step fails and is
    # skipped, exactly as today).
    s = scen(hold="broken")
    _, _, _, _, ln = run_both(conn, s, business_rule)
    assert ln[0] == "fallback" and "one pass" not in ln
    assert conn.execute(text(f"SELECT COUNT(*) FROM {LST} WHERE [RL_HOLD_QTY] IS NOT NULL")).scalar() == 0


def test_pre_existing_non_float_column_runs_the_per_step_updates(conn, business_rule):
    # e.g. a grid that carries an AGE column (INT): the old steps store into
    # it and re-read; the one pass would hand FLOAT values on — refused.
    def int_age(c):
        run_sql(c, f"ALTER TABLE {LST} ADD [AGE] INT NULL")
        run_sql(c, f"UPDATE {LST} SET [AGE] = 7 WHERE [IS_NEW] = 1")
    _, _, _, _, ln = run_both(conn, scen(), business_rule, prep=int_age)
    assert ln[0] == "fallback" and "one pass" not in ln


def test_one_pass_after_a_failed_one_pass_is_idempotent(conn, business_rule):
    """A one pass that was written and then followed by the per-step updates
    (e.g. the count read failed) leaves the per-step table."""
    def twice(c, s, total, labels):
        new_path(c, s, total, [])
        return old_path(c, s, total, labels)
    run_both(conn, scen(), business_rule, new=twice)


def test_values_spot_checks(conn, business_rule):
    """A few hand-checked rows, so 'equal' is not 'equally wrong'."""
    s = scen()
    _set_rules(business_rule, s)
    total = make_listing(conn, 6000)
    make_sources(conn, s)
    new_path(conn, s, total, [])
    # every A / A_MIX row has I_ROD >= the floor; others untouched by it
    low = conn.execute(text(
        f"SELECT COUNT(*) FROM {LST} WHERE UPPER([CLR]) IN ('A', 'A_MIX') AND ISNULL([I_ROD], 0) < 2")).scalar()
    assert low == 0
    # ACS_D = ACS_D_BASE × ACS_GR wherever the master matched
    bad = conn.execute(text(
        f"SELECT COUNT(*) FROM {LST} WHERE [ACS_D_BASE] IS NOT NULL "
        f"AND ABS([ACS_D] - [ACS_D_BASE] * [ACS_GR]) > 1e-9")).scalar()
    assert bad == 0
    # OPT_TYPE rule by hand on every row
    rows = conn.execute(text(
        f"SELECT [STK_TTL], [ACS_D], [MSA_FNL_Q], [RL_HOLD_QTY], [OPT_TYPE] FROM {LST}")).fetchall()
    for stk, acs, msa, hold, typ in rows:
        stk0, msa0, hold0 = stk or 0, msa or 0, hold or 0
        g = 0.6 * (acs if acs not in (None, 0) else 18)
        if stk0 < g and msa0 == 0 and hold0 == 0:
            want = "MIX"
        elif stk0 >= g and msa0 == 0 and hold0 == 0:
            want = "L"
        elif (stk0 >= g and (msa0 > 0 or hold0 > 0)) or (stk0 <= 0 and msa0 == 0 and hold0 > 0):
            want = "RL"
        elif stk0 > 0 and stk is not None and stk < g and (msa0 > 0 or hold0 > 0):
            want = "TBC"
        elif stk0 <= 0 and msa0 > 0:
            want = "TBL"
        else:
            want = "MIX"
        assert typ == want, (stk, acs, msa, hold, typ, want)
    # holds: closed / zero / other-type rows left out, NULL CLR matched as ''
    null_clr_hold = conn.execute(text(
        f"SELECT COUNT(*) FROM {LST} WHERE [CLR] IS NULL AND [RL_HOLD_QTY] > 0")).scalar()
    assert null_clr_hold >= 1


@pytest.mark.parametrize("fewer", [False, True])
def test_clustered_option_key_gives_the_same_table(conn, business_rule, fewer):
    """LST_LISTING_CX: the option key clustered (Part 2.5) changes no value,
    with the per-step updates or with the one pass."""
    s = scen()
    new = new_path if fewer else (lambda c, s_, t, labels: old_path(c, s_, t, labels))
    run_both(conn, s, business_rule, cx=True, new=new)
    idx = {r[0]: (r[1], r[2]) for r in conn.execute(text(
        f"SELECT name, type_desc, is_unique FROM tempdb.sys.indexes "
        f"WHERE object_id = OBJECT_ID('tempdb..#{LST}') AND name IS NOT NULL")).fetchall()}
    assert idx[f"CX_{LST}_OPTKEY"] == ("CLUSTERED", False)
    assert idx[f"IX_{LST}_WERKS_MJ"][0] == "NONCLUSTERED"
    assert idx[f"IX_{LST}_GENART"][0] == "NONCLUSTERED"
    assert f"IX_{LST}_OPTKEY" not in idx
    assert lp.refresh_stats(conn, run_sql, LST) is True


def test_clustered_build_failure_keeps_todays_indexes(conn):
    make_listing(conn, 500)
    run_sql(conn, f"CREATE CLUSTERED INDEX CX_OTHER ON {LST} ([WERKS])")   # 2nd clustered → fails
    assert lp.create_listing_indexes_cx(conn, run_sql, LST) == "heap"
    names = {r[0] for r in conn.execute(text(
        f"SELECT name FROM tempdb.sys.indexes WHERE object_id = OBJECT_ID('tempdb..#{LST}') "
        f"AND name IS NOT NULL")).fetchall()}
    assert {f"IX_{LST}_WERKS_MJ", f"IX_{LST}_GENART", f"IX_{LST}_OPTKEY"} <= names


def test_stats_failure_never_stops_a_run(conn):
    assert lp.refresh_stats(conn, run_sql, "NO_SUCH_TABLE_ZZ") is False
    assert conn.execute(text("SELECT 1")).scalar() == 1


# ---------------------------------------------------------------------------
# Opt-in timing (SQL Express): ARS_TEST_PASSES_BENCH=<rows>
# ---------------------------------------------------------------------------
BENCH = int(os.getenv("ARS_TEST_PASSES_BENCH", "0") or 0)


@pytest.mark.skipif(not BENCH, reason="ARS_TEST_PASSES_BENCH not set")
def test_bench_old_vs_new(conn, business_rule):
    s = scen()
    _set_rules(business_rule, s)
    n_stores = 300
    results, snaps = {}, {}
    for path in ("heap + per-step (today)", "heap + one pass", "clustered + per-step", "clustered + one pass"):
        _drop_all(conn)
        total = make_listing(conn, BENCH, n_stores=n_stores, n_maj=40, edge_rows=False)
        make_sources(conn, s)
        t = time.time()
        if path.startswith("clustered"):
            lp.create_listing_indexes_cx(conn, run_sql, LST)
        else:
            for sql in lp.nc_index_sql(LST):
                run_sql(conn, sql)
        t_idx = time.time() - t
        t = time.time()
        if path.endswith("one pass"):
            new_path(conn, s, total, [])
        else:
            old_path(conn, s, total, [])
        t_pass = time.time() - t
        t = time.time()
        if path.startswith("clustered"):
            lp.refresh_stats(conn, run_sql, LST)
        t_stats = time.time() - t
        results[path] = (t_idx, t_pass, t_stats)
        snaps[path] = snapshot(conn)
    base = snaps["heap + per-step (today)"]
    for path, snap in snaps.items():
        assert_same(base, snap)
    print(f"\nSQL Express, {total:,} listing rows ({n_stores} stores):")
    for path, (a, b, st) in results.items():
        print(f"  {path:26s} Part 2.5 indexes {a:7.1f}s | Parts 3.5-3.6 {b:7.1f}s"
              f" | stats {st:5.1f}s | total {a + b + st:7.1f}s")
