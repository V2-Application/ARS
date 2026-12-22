"""
Parts 4a–4d in two passes (FS-LAR-22/23) — old vs new on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_listing_opt_calc_sqlserver.py -v

A synthetic listing, three grid tables (text values incl. 'NA', unmatched
keys, a listing column that already holds values), a MANUAL_DENSITY source
and a SEG view stand-in — all session temp tables — go through:
  old  tests/_legacy_part4_ref.py (generated verbatim from main @ 64dae21)
  new  the listing.py 4a loop's ALTERs + apply_grid_joins(single pass),
       then build_opt_ctx + opt_calc_alters + run_opt_calc_single_pass
The two tables must match row for row and column for column (name, position,
type, length, nullability) for several run settings, and a failed single
pass followed by the old code must also match. Nothing persists.
"""
from __future__ import annotations

import json
import os
import random
import sys
import urllib.parse
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_opt_calc as oc  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

SALE = "L-7 DAYS SALE-Q"
STORES = [f"HS{i:02d}" for i in range(6)]
MAJ_CATS = ["M_JEANS", "L_TOP", "KB_SHORTS"]
GRID_ROWS = [
    ("MJ", "#g_mj", '["WERKS", "MAJ_CAT"]'),
    ("MJ_FAB", "#g_fab", '["WERKS", "MAJ_CAT", "FAB"]'),
    ("MJ_RNG_SEG", "#g_rng", '["WERKS", "MAJ_CAT", "RNG_SEG"]'),
]
DIRECT = {"WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "FAB", "RNG_SEG"}


def _exists(conn, t):
    from sqlalchemy import text
    return conn.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"tempdb..{t}"}).scalar() is not None


def _cols(conn, t):
    from sqlalchemy import text
    return [r[0] for r in conn.execute(text(
        "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"
    ), {"t": f"tempdb..{t}"}).fetchall()]


def _meta(conn, t):
    from sqlalchemy import text
    return [tuple(r) for r in conn.execute(text(
        "SELECT name, column_id, TYPE_NAME(system_type_id), max_length, is_nullable "
        "FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"
    ), {"t": f"tempdb..{t}"}).fetchall()]


def _num(rnd, p_null=0.08, neg=0.04, hi=40):
    if rnd.random() < p_null:
        return None
    v = rnd.randint(0, hi) + rnd.choice([0, 0.25, 0.5, 0.75])
    return -v if rnd.random() < neg else float(v)


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine, text
    from app.utils.db_helpers import run_sql
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    rnd = random.Random(31)

    listing = []
    for i in range(3000):
        listing.append(dict(
            WERKS=rnd.choice(STORES), MAJ_CAT=rnd.choice(MAJ_CATS), GEN_ART_NUMBER=rnd.randint(1, 300),
            CLR=rnd.choice(["RED", "BLU"]), FAB=rnd.choice(["COT", "DEN", None]),
            RNG_SEG=rnd.choice(["E", "V", "P"]), OPT_TYPE=rnd.choice(["RL", "TBC", "TBL", "TBL", "MIX", "L"]),
            STK_TTL=_num(rnd), ACS_D=_num(rnd, neg=0, hi=20), ALC_D=_num(rnd, neg=0, hi=30),
            AUTO_GEN_ART_SALE=_num(rnd, hi=5), AGE=rnd.choice([None, 0, 5, 14, 15, 40]),
            I_ROD=rnd.choice([None, 0, 1, 2, 3]),
            ST_STATUS=rnd.choice(["UPC", " upc ", "NEW", None]),
            SALE=rnd.choice([None, "14", "3.5", "0", "x", "70"]),
            FAB_STR=rnd.choice([None, 99.0]),          # already holds values before 4a
        ))
    run_sql(c, "IF OBJECT_ID('tempdb..#L_src') IS NOT NULL DROP TABLE #L_src")
    run_sql(c, f"""CREATE TABLE #L_src (WERKS NVARCHAR(50), MAJ_CAT NVARCHAR(100), GEN_ART_NUMBER BIGINT NULL,
        CLR NVARCHAR(100), FAB NVARCHAR(200), RNG_SEG NVARCHAR(200), OPT_TYPE NVARCHAR(10),
        STK_TTL FLOAT NULL, ACS_D FLOAT NULL, ALC_D FLOAT NULL, AUTO_GEN_ART_SALE FLOAT NULL,
        AGE FLOAT NULL, I_ROD FLOAT NULL, ST_STATUS NVARCHAR(50) NULL, [{SALE}] NVARCHAR(20) NULL,
        FAB_STR FLOAT NULL)""")
    keys = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "FAB", "RNG_SEG", "OPT_TYPE", "STK_TTL", "ACS_D",
            "ALC_D", "AUTO_GEN_ART_SALE", "AGE", "I_ROD", "ST_STATUS", "SALE", "FAB_STR"]
    cols_sql = ", ".join(f"[{SALE}]" if k == "SALE" else f"[{k}]" for k in keys)
    c.execute(text(f"INSERT INTO #L_src ({cols_sql}) VALUES ({', '.join(':' + k for k in keys)})"), listing)

    def grid(name, extra, cols, skip=0.12):
        run_sql(c, f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}")
        key_cols = ["WERKS", "MAJ_CAT"] + extra
        ddl = ", ".join([f"[{k}] NVARCHAR(100) NOT NULL" for k in key_cols]
                        + [f"[{v}] NVARCHAR(20) NULL" for v in cols])
        run_sql(c, f"CREATE TABLE {name} ({ddl}, PRIMARY KEY ({', '.join(key_cols)}))")
        seen = set()
        rows = []
        for r in listing:
            k = tuple(r[x] for x in key_cols)
            if None in k or k in seen or rnd.random() < skip:
                seen.add(k)
                continue
            seen.add(k)
            rows.append({**{f"k{i}": v for i, v in enumerate(k)},
                         **{v: rnd.choice([None, "NA", str(rnd.randint(0, 60)), f"{rnd.randint(0, 9)}.5"])
                            for v in cols}})
        names = [f"k{i}" for i in range(len(key_cols))] + cols
        c.execute(text(f"INSERT INTO {name} ({', '.join(f'[{x}]' for x in key_cols + cols)}) "
                       f"VALUES ({', '.join(':' + n for n in names)})"), rows)

    grid("#g_mj", [], ["STK_TTL", "STR", "CONT", "MBQ", "OPT_CNT", "DISP_Q"])
    grid("#g_fab", ["FAB"], ["STK_TTL", "STR", "MBQ", "DISP_Q"])
    grid("#g_rng", ["RNG_SEG"], ["MBQ", "DISP_Q"])

    run_sql(c, "IF OBJECT_ID('tempdb..#md_src') IS NOT NULL DROP TABLE #md_src")
    run_sql(c, "CREATE TABLE #md_src (ST_CD NVARCHAR(50), MAJ_CAT NVARCHAR(100), GEN_ART_NUMBER BIGINT, "
               "MANUAL_DENSITY FLOAT NULL)")
    md_keys = {(r["WERKS"], r["MAJ_CAT"], r["GEN_ART_NUMBER"]) for r in listing if rnd.random() < 0.15}
    c.execute(text("INSERT INTO #md_src VALUES (:s, :m, :g, :d)"),
              [dict(s=s, m=m, g=g, d=rnd.choice([None, 0.0, 5.0, 12.5])) for s, m, g in md_keys])

    run_sql(c, "IF OBJECT_ID('tempdb..#seg_view') IS NOT NULL DROP TABLE #seg_view")
    run_sql(c, "CREATE TABLE #seg_view (MAJ_CAT VARCHAR(100), SEG VARCHAR(20))")
    c.execute(text("INSERT INTO #seg_view VALUES (:m, :s)"), [
        dict(m="M_JEANS", s="APP"), dict(m="M_JEANS", s=None), dict(m="L_TOP", s=" GM "),
        dict(m="L_TOP", s="APP"), dict(m=" L_TOP", s="GM"), dict(m="OTHER", s="APP")])  # KB_SHORTS absent
    c.commit()
    yield c
    c.close()
    eng.dispose()


def _copy(c, name, drop_cols=()):
    from app.utils.db_helpers import run_sql
    keep = [x for x in _cols(c, "#L_src") if x not in drop_cols]
    run_sql(c, f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}")
    run_sql(c, f"SELECT {', '.join(f'[{x}]' for x in keep)} INTO {name} FROM #L_src")


def _old(c, t, req, opt_grid, md, seg):
    from app.utils.db_helpers import run_sql
    from tests import _legacy_part4_ref as ref
    ref.legacy_part4a(c, run_sql, t, GRID_ROWS, set(DIRECT), oc.SRC_COLS, _exists, _cols)
    ref.legacy_part4bd(c, run_sql, t, req, _exists, _cols, opt_grid,
                       ["#md_src"] if md else [], ["#seg_view"] if seg else [])


def _new_4a(c, t):
    from app.utils.db_helpers import run_sql
    specs = []
    for gname, gtable, h in GRID_ROWS:                     # the listing.py 4a loop
        ghier = json.loads(h)
        available = [x for x in oc.SRC_COLS if x in _cols(c, gtable)]
        if not all(hc.upper() in DIRECT for hc in ghier):
            continue
        for x in available:
            try:
                run_sql(c, f"ALTER TABLE [{t}] ADD [{oc.grid_prefix(gname)}_{x}] FLOAT NULL")
            except Exception:
                pass
        specs.append(oc.grid_join_spec(gname, gtable, ghier, available))
    mapped, mode, _ = oc.apply_grid_joins(c, run_sql, t, specs, single_pass=True)
    assert mode == "single-pass" and len(mapped) == 3


def _new_ctx(c, t, req, opt_grid, md, seg):
    ctx, blk = oc.build_opt_ctx(
        _cols(c, t), opt_grid=opt_grid,
        md_source=("#md_src", _cols(c, "#md_src")) if md else None,
        seg_src="#seg_view" if seg else None, acs_type="float",
        age_threshold=req.age_threshold, hold_days=req.hold_days,
        excess_multiplier=req.excess_multiplier, skip_hold_upc=req.skip_hold_upc,
        apply_hold_seg_app=req.apply_hold_seg_app, apply_hold_seg_gm=req.apply_hold_seg_gm)
    assert blk is None
    return ctx


def _alters(c, t, ctx):
    from app.utils.db_helpers import run_sql
    for sql in oc.opt_calc_alters(ctx, _cols(c, t), t):
        try:
            run_sql(c, sql)
        except Exception:
            pass


def _diff(c, a, b):
    from sqlalchemy import text
    return c.execute(text(
        f"SELECT (SELECT COUNT(*) FROM (SELECT * FROM {a} EXCEPT SELECT * FROM {b}) x)"
        f"     + (SELECT COUNT(*) FROM (SELECT * FROM {b} EXCEPT SELECT * FROM {a}) y)")).scalar()


def _scalar(c, sql):
    from sqlalchemy import text
    return c.execute(text(sql)).scalar()


SUPPRESS_ALL = dict(skip_hold_upc=True, apply_hold_seg_app=False, apply_hold_seg_gm=False)
SUPPRESS_NONE = dict(skip_hold_upc=False, apply_hold_seg_app=True, apply_hold_seg_gm=True)
CASES = {
    "everything":         dict(req=dict(age_threshold=15, hold_days=15, excess_multiplier=2.0, **SUPPRESS_ALL),
                               opt="MJ_RNG_SEG", md=True, seg=True),
    "upc_only":           dict(req=dict(age_threshold=15, hold_days=10, excess_multiplier=2.0,
                                        skip_hold_upc=True, apply_hold_seg_app=True, apply_hold_seg_gm=True),
                               opt="MJ_RNG_SEG", md=True, seg=True),
    "app_only_no_seg_src": dict(req=dict(age_threshold=30, hold_days=7, excess_multiplier=1.5,
                                         skip_hold_upc=False, apply_hold_seg_app=False, apply_hold_seg_gm=True),
                                opt="MJ_RNG_SEG", md=False, seg=False),
    "plain":              dict(req=dict(age_threshold=15, hold_days=0, excess_multiplier=2.0, **SUPPRESS_NONE),
                               opt=None, md=False, seg=False),
    "no_auto_no_age":     dict(req=dict(age_threshold=15, hold_days=15, excess_multiplier=3.0, **SUPPRESS_ALL),
                               opt="MJ_RNG_SEG", md=True, seg=True, drop=("AUTO_GEN_ART_SALE", "AGE")),
}


@pytest.mark.parametrize("name", list(CASES))
def test_two_passes_equal_the_old_steps(conn, name):
    from app.utils.db_helpers import run_sql
    case = CASES[name]
    req = SimpleNamespace(**case["req"])
    _copy(conn, "#L_old", case.get("drop", ()))
    _copy(conn, "#L_new", case.get("drop", ()))

    _old(conn, "#L_old", req, case["opt"], case["md"], case["seg"])

    _new_4a(conn, "#L_new")
    ctx = _new_ctx(conn, "#L_new", req, case["opt"], case["md"], case["seg"])
    _alters(conn, "#L_new", ctx)
    out = oc.run_opt_calc_single_pass(conn, run_sql, "#L_new", ctx)

    assert _meta(conn, "#L_new") == _meta(conn, "#L_old")
    assert _diff(conn, "#L_old", "#L_new") == 0

    # the diagnostic counts equal what the old statements saw
    assert out["exc_sum"] == pytest.approx(_scalar(conn, "SELECT ISNULL(SUM(ART_EXCESS), 0) FROM #L_old"))
    if oc.suppress_parts(ctx):
        sup = " OR ".join(oc.suppress_parts(ctx))
        assert out["suppressed"] == _scalar(conn, f"SELECT COUNT(*) FROM #L_old WHERE ({sup})")
    # not vacuous
    assert _scalar(conn, "SELECT COUNT(*) FROM #L_new WHERE MJ_MBQ IS NOT NULL") > 1000
    assert _scalar(conn, "SELECT COUNT(*) FROM #L_new WHERE FAB_STR = 99") > 50          # kept where unmatched
    if req.hold_days:                                    # hold days lift TBL rows' OPT_MBQ_WH
        assert _scalar(conn, "SELECT COUNT(*) FROM #L_new WHERE OPT_MBQ_WH <> OPT_MBQ") > 50
    if case["md"]:
        assert out["md_rows"] > 0
    if case["opt"]:
        assert _scalar(conn, "SELECT COUNT(*) FROM #L_new WHERE PER_OPT_SALE <> 0") > 50


def test_failed_single_pass_then_old_steps_is_identical(conn):
    """listing.py: ALTERs ran, the single UPDATE failed → the old 4b–4d code runs."""
    from app.utils.db_helpers import run_sql
    from tests import _legacy_part4_ref as ref
    case = CASES["everything"]
    req = SimpleNamespace(**case["req"])
    _copy(conn, "#L_old2")
    _copy(conn, "#L_fb")
    _old(conn, "#L_old2", req, case["opt"], case["md"], case["seg"])

    _new_4a(conn, "#L_fb")
    ctx = _new_ctx(conn, "#L_fb", req, case["opt"], case["md"], case["seg"])
    _alters(conn, "#L_fb", ctx)

    def failing(cn, sql):
        if "CROSS APPLY" in sql:
            raise RuntimeError("injected")
        run_sql(cn, sql)
    with pytest.raises(RuntimeError):
        oc.run_opt_calc_single_pass(conn, failing, "#L_fb", ctx)
    ref.legacy_part4bd(conn, run_sql, "#L_fb", req, _exists, _cols, case["opt"], ["#md_src"], ["#seg_view"])

    assert _meta(conn, "#L_fb") == _meta(conn, "#L_old2")
    assert _diff(conn, "#L_old2", "#L_fb") == 0
