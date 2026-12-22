"""
Stage B on a REAL SQL Server: the ARS CONT% source rule (store plan, else CO —
rule_engine_new._stage_b_fill_cont) and the size CONT% cap's 100 % base per
TBL option (_stage_b_opt_cont_base) = the store's whole size plan.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_alloc_size_cont_base_sqlserver.py -v

Everything lives in session temp tables (#...) — nothing persists.

Drivers, batch 20261102_161227_345: HB20 IB_T_B_SUIT_FS (store plan 6-12M…18-24M,
stock 3-6M → CO under the old run-rows test), HN10 YGW_PYJAMA 1133102033 (2 of
5 sizes in stock), HD26 IB_TEES_FS 1130155460 (article in 2 of the curve's sizes).
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import rule_engine_new as rne  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

A_COLS = ["WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ", "OPT_TYPE", "FNL_Q", "CONT"]


@pytest.fixture()
def conn(monkeypatch):
    real_exists = rne._exists
    monkeypatch.setattr(rne, "_exists", lambda c, t: t.startswith("#") or real_exists(c, t))
    eng = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    with eng.connect() as c:
        c.execute(text("""
            CREATE TABLE #alloc (
                WERKS NVARCHAR(20), RDC NVARCHAR(20), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER BIGINT,
                CLR NVARCHAR(200), VAR_ART NVARCHAR(40), SZ NVARCHAR(50), OPT_TYPE NVARCHAR(10),
                FNL_Q FLOAT, CONT FLOAT)"""))
        c.execute(text("CREATE TABLE #cont (ST_CD NVARCHAR(20), MAJ_CAT NVARCHAR(200), SZ NVARCHAR(50), CONT FLOAT)"))
        c.execute(text("""
            CREATE TABLE #msa (RDC NVARCHAR(20), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER NVARCHAR(40),
                               CLR NVARCHAR(200), ARTICLE_NUMBER NVARCHAR(40), SZ NVARCHAR(50), FNL_Q FLOAT)"""))
        c.execute(text("CREATE TABLE #gh (MAJ_CAT NVARCHAR(200), SZ_APPLICABLE NVARCHAR(5))"))
        c.execute(text("CREATE TABLE #sza (VAR_ART BIGINT NOT NULL PRIMARY KEY, REMARKS NVARCHAR(100))"))
        c.commit()
        yield c
    eng.dispose()


def _load(c, alloc=(), cont=(), msa=(), gh=(), listed=()):
    for r in alloc:
        c.execute(text(f"INSERT INTO #alloc ({', '.join(A_COLS)}) VALUES ({', '.join(':' + k for k in A_COLS)})"),
                  {k: r.get(k) for k in A_COLS})
    for st, mc, sz, v in cont:
        c.execute(text("INSERT INTO #cont VALUES (:s, :m, :z, :v)"), {"s": st, "m": mc, "z": sz, "v": v})
    for rdc, mc, ga, clr, art, sz, fnl in msa:
        c.execute(text("INSERT INTO #msa VALUES (:r, :m, :g, :c, :a, :z, :f)"),
                  {"r": rdc, "m": mc, "g": ga, "c": clr, "a": art, "z": sz, "f": fnl})
    for mc, flag in gh:
        c.execute(text("INSERT INTO #gh VALUES (:m, :f)"), {"m": mc, "f": flag})
    for v in listed:
        c.execute(text("INSERT INTO #sza (VAR_ART) VALUES (:v)"), {"v": v})
    c.commit()


def _row(werks, sz, var, mc="IB_T_B_SUIT_FS", ga=1130100001, clr="NAVY", rdc="DW01", ot="TBL", fnl=100.0):
    return {"WERKS": werks, "RDC": rdc, "MAJ_CAT": mc, "GEN_ART_NUMBER": ga, "CLR": clr, "VAR_ART": var,
            "SZ": sz, "OPT_TYPE": ot, "FNL_Q": fnl, "CONT": None}


def _rows(c):
    return {(r.WERKS, r.VAR_ART): r for r in c.execute(text("SELECT * FROM #alloc")).fetchall()}


def _fill(c):
    rne._stage_b_fill_cont(c, "#alloc", "#cont", mode="STRICT")


def _base(c, central=False):
    return rne._stage_b_opt_cont_base(c, "#alloc", "#cont", "#msa", central_pool=central,
                                      hierarchy_table="#gh", var_art_table="#sza")


CURVE = [("6-12M", 0.3), ("12-18M", 0.4), ("18-24M", 0.3)]
CO = [("3-6M", 0.2), ("6-12M", 0.3), ("12-18M", 0.3), ("18-24M", 0.2)]


def _plans(store="HB20", mc="IB_T_B_SUIT_FS", curve=CURVE):
    return [(store, mc, sz, v) for sz, v in curve] + [("CO", mc, sz, v) for sz, v in CO]


# ── CONT% source: store plan, else CO (decided once per store × MAJ_CAT) ──────

def test_store_plan_is_used_even_when_no_stock_size_is_in_it(conn):
    # HB20: the plan lacks 3-6M; the old run-rows test switched the group to CO (0.2)
    _load(conn, alloc=[_row("HB20", "3-6M", "V1")], cont=_plans())
    _fill(conn)
    r = _rows(conn)[("HB20", "V1")]
    assert r.CONT_SRC == "ST" and (r.CONT or 0) == 0


def test_store_without_a_plan_takes_co_for_every_size(conn):
    _load(conn, alloc=[_row("HN99", "3-6M", "V1"), _row("HN99", "12-18M", "V2")], cont=_plans())
    _fill(conn)
    got = _rows(conn)
    assert got[("HN99", "V1")].CONT_SRC == "CO" and got[("HN99", "V1")].CONT == pytest.approx(0.2)
    assert got[("HN99", "V2")].CONT == pytest.approx(0.3)


def test_store_plan_of_zeros_counts_as_no_plan(conn):
    curve = [(sz, 0.0) for sz, _ in CURVE]
    _load(conn, alloc=[_row("HB21", "12-18M", "V1")], cont=_plans(store="HB21", curve=curve))
    _fill(conn)
    r = _rows(conn)[("HB21", "V1")]
    assert r.CONT_SRC == "CO" and r.CONT == pytest.approx(0.3)


def test_size_a_alone_is_not_a_store_plan(conn):
    # a store plan with only A (a full option of its own) leaves real sizes to CO
    _load(conn, alloc=[_row("HB22", "12-18M", "V1")], cont=_plans(store="HB22", curve=[("A", 1.0)]))
    _fill(conn)
    r = _rows(conn)[("HB22", "V1")]
    assert r.CONT_SRC == "CO" and r.CONT == pytest.approx(0.3)


def test_store_plan_values_are_kept(conn):
    _load(conn, alloc=[_row("HB20", "12-18M", "V1"), _row("HB20", "18-24M", "V2")], cont=_plans())
    _fill(conn)
    got = _rows(conn)
    assert (got[("HB20", "V1")].CONT, got[("HB20", "V2")].CONT) == (0.4, 0.3)
    assert {r.CONT_SRC for r in got.values()} == {"ST"}


# ── 100 % base per TBL option ────────────────────────────────────────────────

PYJ = "YGW_PYJAMA"
PYJ_CURVE = [("8-9Y", 0.193), ("10-11Y", 0.210), ("12-13Y", 0.175), ("14Y", 0.204), ("15Y", 0.218)]


def _pyjama(central=False, rdc_of_missing="DW01"):
    # HN10: the article has 5 sizes in MSA, only 10-11Y and 14Y have free stock
    msa = [(rdc_of_missing if sz not in ("10-11Y", "14Y") else "DW01", PYJ, "1133102033", "A_MIX",
            f"1133102033{i:03d}", sz, 600.0 if sz in ("10-11Y", "14Y") else 0.0)
           for i, (sz, _) in enumerate(PYJ_CURVE)]
    alloc = [_row("HN10", "10-11Y", "1133102033001", mc=PYJ, ga=1133102033, clr="A_MIX"),
             _row("HN10", "14Y", "1133102033003", mc=PYJ, ga=1133102033, clr="A_MIX")]
    cont = [("HN10", PYJ, sz, v) for sz, v in PYJ_CURVE]
    return alloc, cont, msa


def test_base_counts_plan_sizes_that_never_reached_the_warehouse(conn):
    alloc, cont, msa = _pyjama()
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(PYJ, "Y")])
    _fill(conn)
    assert _base(conn) == 1
    r = _rows(conn)[("HN10", "1133102033001")]
    assert r.OPT_CONT_BASE == pytest.approx(1.0) and r.OPT_SZ_CNT == 5
    assert r.OPT_SZ_NOT_IN_WH == "12-13Y,15Y,8-9Y" and r.FULL_OPT == 0


def test_base_is_the_store_plan_whatever_the_warehouse_holds(conn):
    # the missing sizes sit only at another RDC, or nowhere: the base is still the plan
    alloc, cont, msa = _pyjama(rdc_of_missing="DH24")
    _load(conn, alloc=alloc, cont=cont, msa=msa[:2], gh=[(PYJ, "Y")])
    _fill(conn)
    _base(conn, central=False)
    r = _rows(conn)[("HN10", "1133102033001")]
    assert r.OPT_SZ_CNT == 5 and r.OPT_CONT_BASE == pytest.approx(1.0)


def test_size_a_in_the_plan_is_not_part_of_the_base(conn):
    alloc, cont, msa = _pyjama()
    cont = cont + [("HN10", PYJ, "A", 1.0)]               # a 200 % plan: A beside the real sizes
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(PYJ, "Y")])
    _fill(conn)
    _base(conn)
    r = _rows(conn)[("HN10", "1133102033001")]
    assert r.OPT_CONT_BASE == pytest.approx(1.0) and r.OPT_SZ_CNT == 5


def test_base_uses_the_co_plan_when_the_store_has_none(conn):
    alloc, _, msa = _pyjama()
    co = [("CO", PYJ, sz, v) for sz, v in [("8-9Y", 0.1), ("10-11Y", 0.2), ("12-13Y", 0.2), ("14Y", 0.2), ("15Y", 0.2)]]
    _load(conn, alloc=alloc, cont=co, msa=msa, gh=[(PYJ, "Y")])
    _fill(conn)
    _base(conn)
    r = _rows(conn)[("HN10", "1133102033001")]
    assert r.CONT_SRC == "CO" and r.OPT_CONT_BASE == pytest.approx(0.9)


def test_article_made_in_fewer_sizes_is_judged_on_the_whole_curve(conn):
    # HD26 IB_TEES_FS: the article has 12-18M and 18-24M; 6-12M (23.7 %) is in the
    # store curve only — user, 2026-11-04: (61.8 + 14.5) ÷ 100, like A and B
    mc = "IB_TEES_FS"
    alloc = [_row("HD26", "12-18M", "1130155460001", mc=mc, ga=1130155460, clr="OFF_WHT"),
             _row("HD26", "18-24M", "1130155460002", mc=mc, ga=1130155460, clr="OFF_WHT")]
    msa = [("DW01", mc, "1130155460", "OFF_WHT", "1130155460001", "12-18M", 600.0),
           ("DW01", mc, "1130155460", "OFF_WHT", "1130155460002", "18-24M", 600.0)]
    cont = [("HD26", mc, "6-12M", 0.2371), ("HD26", mc, "12-18M", 0.6181), ("HD26", mc, "18-24M", 0.1447)]
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(mc, "Y")])
    _fill(conn)
    _base(conn)
    r = _rows(conn)[("HD26", "1130155460001")]
    assert r.OPT_CONT_BASE == pytest.approx(0.9999) and r.OPT_SZ_CNT == 3 and r.OPT_SZ_NOT_IN_WH == "6-12M"


def test_size_a_and_listed_variants_stay_out_of_the_base(conn):
    mc = "IBW_B_SUIT"
    alloc = [_row("HN60", "A", "1132600101001", mc=mc, ga=1132600101),
             _row("HN60", "S", "1132600101002", mc=mc, ga=1132600101),
             _row("HN60", "M", "1132600101003", mc=mc, ga=1132600101)]
    msa = [("DW01", mc, "1132600101", "NAVY", "1132600101001", "A", 50.0),
           ("DW01", mc, "1132600101", "NAVY", "1132600101002", "S", 50.0),
           ("DW01", mc, "1132600101", "NAVY", "1132600101003", "M", 50.0),
           ("DW01", mc, "1132600101", "NAVY", "1132600101004", "L", 0.0)]
    cont = [("HN60", mc, "S", 0.3), ("HN60", mc, "M", 0.4), ("HN60", mc, "L", 0.3)]
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(mc, "Y")], listed=[1132600101003])
    _fill(conn)
    _base(conn)
    got = _rows(conn)
    assert got[("HN60", "1132600101001")].FULL_OPT == 1           # size A
    assert got[("HN60", "1132600101003")].FULL_OPT == 1           # Size A list
    assert got[("HN60", "1132600101002")].FULL_OPT == 0
    r = got[("HN60", "1132600101002")]
    # M's only variant is on the Size A list (a full option), so M counts as missing
    assert r.OPT_CONT_BASE == pytest.approx(1.0) and r.OPT_SZ_CNT == 3 and r.OPT_SZ_NOT_IN_WH == "L,M"


def test_size_not_applicable_maj_cat_gets_no_base(conn):
    alloc, cont, msa = _pyjama()
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(PYJ, "N")])
    _fill(conn)
    assert _base(conn) == 0
    assert all(r.OPT_CONT_BASE is None for r in _rows(conn).values())


def test_only_tbl_options_get_a_base(conn):
    alloc, cont, msa = _pyjama()
    alloc = [dict(r, OPT_TYPE="RL") for r in alloc]
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(PYJ, "Y")])
    _fill(conn)
    _base(conn)
    assert all(r.OPT_CONT_BASE is None and r.FULL_OPT is None for r in _rows(conn).values())


def test_size_uplift_asks_for_rl_and_tbc_too(conn):
    # size uplift (Phase 4) builds the same base for every ticked type; TBL alone by default
    alloc, cont, msa = _pyjama()
    alloc = ([dict(r, OPT_TYPE="RL") for r in alloc]
             + [dict(r, OPT_TYPE="TBC", WERKS="HN11") for r in alloc]
             + [dict(r, WERKS="HN12") for r in alloc])
    cont = cont + [(st, PYJ, sz, v) for st in ("HN11", "HN12") for sz, v in PYJ_CURVE]
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(PYJ, "Y")])
    _fill(conn)
    assert rne._stage_b_opt_cont_base(conn, "#alloc", "#cont", "#msa", hierarchy_table="#gh",
                                      var_art_table="#sza", opt_types=["RL", "TBL"]) == 2
    got = _rows(conn)
    assert got[("HN10", "1133102033001")].OPT_CONT_BASE == pytest.approx(1.0)       # RL
    assert got[("HN12", "1133102033001")].OPT_CONT_BASE == pytest.approx(1.0)       # TBL
    assert got[("HN11", "1133102033001")].OPT_CONT_BASE is None                     # TBC not asked
    assert got[("HN10", "1133102033001")].OPT_SZ_NOT_IN_WH == "12-13Y,15Y,8-9Y"


def test_each_store_has_its_own_base(conn):
    alloc, cont, msa = _pyjama()
    alloc += [dict(r, WERKS="HN11") for r in alloc]
    cont += [("HN11", PYJ, sz, v) for sz, v in [("8-9Y", 0.0), ("10-11Y", 0.5), ("12-13Y", 0.0), ("14Y", 0.5), ("15Y", 0.0)]]
    _load(conn, alloc=alloc, cont=cont, msa=msa, gh=[(PYJ, "Y")])
    _fill(conn)
    assert _base(conn) == 2
    got = _rows(conn)
    assert got[("HN10", "1133102033001")].OPT_CONT_BASE == pytest.approx(1.0)
    assert got[("HN11", "1133102033001")].OPT_CONT_BASE == pytest.approx(1.0)
