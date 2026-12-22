"""
Reports › Size Swap (services/swap_sz_report.py) — read and save on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_swap_sz_report_sqlserver.py -v

Every table the service names is rewritten to a session temp table (#...) on one
pinned connection — nothing persists.

Driver: MSA run 431 (2026-10-28): YBW_SWEATER_FS 16-17Y was swapped to 16Y, which
is not in its size plan (8-9Y … 15Y), so 3,820 pcs got CONT 0 and never shipped.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, event, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import swap_sz_report as ssr  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

TABLES = [ssr.SWAP_TABLE, ssr.PLAN_TABLE, ssr.MSA_TABLE, ssr.PRODUCT_TABLE, ssr.HIER_TABLE, ssr.HISTORY]
_NAMES = "|".join(TABLES)


def _to_temp(conn, cursor, statement, parameters, context, executemany):
    s = re.sub(rf"OBJECT_ID\('dbo\.({_NAMES})', 'U'\)", r"OBJECT_ID('tempdb..#\1')", statement)
    s = re.sub(rf"\bdbo\.({_NAMES})\b", r"#\1", s)
    s = re.sub(rf"\[({_NAMES})\]", r"[#\1]", s)
    if isinstance(parameters, (list, tuple)) and not executemany:
        parameters = type(parameters)(f"tempdb..#{p[4:]}" if isinstance(p, str) and p[4:] in TABLES
                                      and p.startswith("dbo.") else p for p in parameters)
    return s, parameters


@pytest.fixture()
def engine():
    eng = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    event.listen(eng, "before_cursor_execute", _to_temp, retval=True)
    ssr._plan_cache.update(at=0.0, data=None)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE #Master_ALC_INPUT_SWAP_SZ (MAJ_CAT NVARCHAR(255) NOT NULL, "
                       "SIZE_INV NVARCHAR(50) NOT NULL, SIZE_PLN NVARCHAR(50), UPLOAD_DATETIME NVARCHAR(30), "
                       "PRIMARY KEY (MAJ_CAT, SIZE_INV))"))
        c.execute(text("CREATE TABLE #Master_CONT_SZ (ST_CD NVARCHAR(50), ST_NM NVARCHAR(100), SUB_DIV NVARCHAR(50), "
                       "MAJ_CAT NVARCHAR(255), SZ NVARCHAR(50), CONT FLOAT, UPLOAD_DATETIME NVARCHAR(30))"))
        c.execute(text("CREATE TABLE #ARS_MSA_TOTAL (sequence_id INT, [DATE] NVARCHAR(200), MAJ_CAT NVARCHAR(200), "
                       "SZ NVARCHAR(200), ARTICLE_NUMBER NVARCHAR(200), GEN_ART_NUMBER NVARCHAR(200), "
                       "RDC NVARCHAR(200), FNL_Q FLOAT, STK_QTY FLOAT, SEG NVARCHAR(200), DIV NVARCHAR(200), "
                       "SUB_DIV NVARCHAR(200))"))
        c.execute(text("CREATE TABLE #MASTER_PRODUCT (ARTICLE_NUMBER BIGINT, SZ NVARCHAR(50))"))
        c.execute(text("CREATE TABLE #ARS_GRID_HIERARCHY (MAJ_CAT NVARCHAR(200), SZ_APPLICABLE NVARCHAR(5))"))
        plan = [("YBW_SWEATER_FS", ["8-9Y", "10-11Y", "12-13Y", "14Y", "15Y", "A"]),
                ("MW_JKT_FS", ["S", "M", "L", "XL", "2XL", "3XL", "5XL"]),
                ("M_BRIEF", ["S", "M", "L"])]
        for mc, sizes in plan:
            for st in ("CO", "HN60", "HD02"):
                for sz in sizes:
                    c.execute(text("INSERT INTO #Master_CONT_SZ (ST_CD, MAJ_CAT, SZ, CONT) VALUES (:s, :m, :z, :c)"),
                              {"s": st, "m": mc, "z": sz, "c": round(1 / len(sizes), 4)})
        c.execute(text("INSERT INTO #Master_ALC_INPUT_SWAP_SZ VALUES ('YBW_SWEATER_FS', '16-17Y', '16Y', '')"))
        c.execute(text("INSERT INTO #ARS_GRID_HIERARCHY VALUES ('YBW_SWEATER_FS', 'Y'), ('MW_JKT_FS', 'Y'), "
                       "('M_HOLI_TEES_HS', 'Y'), ('M_BRIEF', 'N')"))
        # article, raw size (MASTER_PRODUCT), MAJ_CAT, MSA size (after the swap), RDC, FNL_Q
        arts = [(1001, "16-17Y", "YBW_SWEATER_FS", "16Y", "DH24", 3820),
                (1002, "14Y", "YBW_SWEATER_FS", "14Y", "DH24", 500),          # planned — not shown
                (2001, "4XL", "MW_JKT_FS", "4XL", "DH24", 322),
                (2002, "4XL", "MW_JKT_FS", "4XL", "DW01", 1),
                (3001, "M", "M_HOLI_TEES_HS", "M", "DH24", 536),             # MAJ_CAT has no plan
                (4001, "XL", "M_BRIEF", "XL", "DH24", 90),                   # SZ_APPLICABLE N — skipped
                (5001, None, "MW_JKT_FS", "A", "DH24", 1),                   # no size in the master
                (6001, "L", "MW_JKT_FS", "L", "DH24", 0)]                    # no stock — not shown
        for a, raw, mc, sz, rdc, q in arts:
            c.execute(text("INSERT INTO #MASTER_PRODUCT VALUES (:a, :r)"), {"a": a, "r": raw})
            c.execute(text("INSERT INTO #ARS_MSA_TOTAL VALUES (431, '2026-10-28T00:00:00.000', :m, :z, :a, :g, :r, "
                           ":q, :q, 'APP', 'KIDS', 'YB')"),
                      {"m": mc, "z": sz, "a": str(a), "g": str(a // 10), "r": rdc, "q": q})
    yield eng
    eng.dispose()


def _report(engine):
    with engine.connect() as c:
        return ssr.build_report(c, refresh=True)


def _by(rows):
    return {(r["MAJ_CAT"], r["INV_SZ"]): r for r in rows}


def _swap(engine, mc, inv):
    with engine.connect() as c:
        return c.execute(text("SELECT SIZE_PLN FROM [Master_ALC_INPUT_SWAP_SZ] WHERE MAJ_CAT = :m AND SIZE_INV = :i"),
                         {"m": mc, "i": inv}).scalar()


def _history(engine):
    with engine.connect() as c:
        return ssr.history(c)["items"]


def test_report_shows_only_unplanned_msa_sizes(engine):
    d = _report(engine)
    rows = _by(d["rows"])
    assert set(rows) == {("YBW_SWEATER_FS", "16-17Y"), ("MW_JKT_FS", "4XL"), ("M_HOLI_TEES_HS", "M"),
                         ("MW_JKT_FS", None)}
    sw = rows[("YBW_SWEATER_FS", "16-17Y")]
    assert (sw["SZ"], sw["SWAP_NOW"], sw["STATE"], sw["SUGGEST"], sw["FNL_Q"]) == ("16Y", "16Y", "SWAP_UNPLANNED", "15Y", 3820)
    jk = rows[("MW_JKT_FS", "4XL")]
    assert (jk["STATE"], jk["SUGGEST"], jk["FNL_Q"], jk["RDCS"]) == ("NO_SWAP", "3XL", 323, 2)
    # hover / click table on MSA FNL_Q: per RDC, biggest first, adds up to the row
    assert [x["RDC"] for x in jk["RDC_LIST"]] == [r for r, _ in sorted(
        ((x["RDC"], x["FNL_Q"]) for x in jk["RDC_LIST"]), key=lambda t: -t[1])]
    assert sum(x["FNL_Q"] for x in jk["RDC_LIST"]) == jk["FNL_Q"]
    assert all(x["VAR_ART"] >= 1 for x in jk["RDC_LIST"])
    assert rows[("M_HOLI_TEES_HS", "M")]["STATE"] == "NO_PLAN"
    assert rows[("MW_JKT_FS", None)]["STATE"] == "NO_INV_SIZE"
    assert d["kpis"]["skipped_na"] == {"rows": 1, "majcats": 1, "fnl_q": 90}
    assert d["kpis"]["swaps_unplanned"] == 1
    assert [s["SZ"] for s in d["plans"]["MW_JKT_FS"]] == ["S", "M", "L", "XL", "2XL", "3XL", "5XL"]


def test_swap_tab_states_and_suggestions(engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO [Master_ALC_INPUT_SWAP_SZ] VALUES ('MW_JKT_FS', '36', 'XS', ''), "
                       "('MW_JKT_FS', 'M', 'L', ''), ('MW_JKT_FS', '6XL', '5XL', ''), ('M_HOLI_TEES_HS', 'M', 'L', '')"))
    d = _report(engine)
    sw = {(r["MAJ_CAT"], r["SIZE_INV"]): r for r in d["swaps"]}
    got = {k: (r["STATE"], r["SUGGEST"]) for k, r in sw.items()}
    assert got == {
        ("YBW_SWEATER_FS", "16-17Y"): ("UNPLANNED", "15Y"),    # nearest plan size to the inventory size
        ("MW_JKT_FS", "36"): ("UNPLANNED", "S"),               # 36 is not a letter size: nearest to XS
        ("MW_JKT_FS", "M"): ("INV_PLANNED", "M"),              # own size is planned: delete the swap
        ("MW_JKT_FS", "6XL"): ("OK", None),
        ("M_HOLI_TEES_HS", "M"): ("NO_PLAN", None),
    }
    assert "current swap size XS" in sw[("MW_JKT_FS", "36")]["SUGGEST_WHY"]
    assert "itself a plan size" in sw[("MW_JKT_FS", "M")]["SUGGEST_WHY"]
    yb = sw[("YBW_SWEATER_FS", "16-17Y")]
    assert (yb["MSA_FNL_Q"], yb["RDC_LIST"]) == (3820, [{"RDC": "DH24", "FNL_Q": 3820, "VAR_ART": 1}])
    assert d["kpis"]["swap_states"] == {"UNPLANNED": {"rows": 2, "fnl_q": 3820}, "INV_PLANNED": {"rows": 1, "fnl_q": 0},
                                        "OK": {"rows": 1, "fnl_q": 0}, "NO_PLAN": {"rows": 1, "fnl_q": 536}}


def test_suggest_falls_back_to_the_only_plan_size():
    plan = {"sizes": [{"SZ": "A"}], "set": {"A"}}
    assert ssr._suggest("6-9M", plan, {}, "6-12M") == ("A", "The only plan size of the MAJ_CAT")


def test_save_update_insert_then_waiting_for_msa(engine):
    out = ssr.save_changes(engine, [
        {"maj_cat": "YBW_SWEATER_FS", "size_inv": "16-17Y", "size_pln": "15y", "old": "16Y", "source": "NO_PLAN"},
        {"maj_cat": "MW_JKT_FS", "size_inv": "4XL", "size_pln": "3XL", "old": None, "source": "NO_PLAN"},
    ], "plan has no 16Y / 4XL", "tester", "Test User")
    assert out["counts"] == {"INSERT": 1, "UPDATE": 1, "DELETE": 0}
    assert out["msa_fnl_q"] == 3820 + 323
    assert _swap(engine, "YBW_SWEATER_FS", "16-17Y") == "15Y"       # the plan's spelling
    assert _swap(engine, "MW_JKT_FS", "4XL") == "3XL"
    h = {(r["MAJ_CAT"], r["SIZE_INV"]): r for r in _history(engine)}
    assert (h[("YBW_SWEATER_FS", "16-17Y")]["OLD_SIZE_PLN"], h[("YBW_SWEATER_FS", "16-17Y")]["ACTION"],
            h[("YBW_SWEATER_FS", "16-17Y")]["MSA_FNL_Q"], h[("YBW_SWEATER_FS", "16-17Y")]["MSA_SEQ"]) == ("16Y", "UPDATE", 3820, 431)
    assert (h[("MW_JKT_FS", "4XL")]["OLD_SIZE_PLN"], h[("MW_JKT_FS", "4XL")]["ACTION"]) == (None, "INSERT")
    rows = _by(_report(engine)["rows"])                              # MSA not re-run yet
    assert rows[("YBW_SWEATER_FS", "16-17Y")]["STATE"] == "WAITING_MSA"
    assert rows[("MW_JKT_FS", "4XL")]["STATE"] == "WAITING_MSA"
    assert rows[("MW_JKT_FS", "4XL")]["CHANGES"] == 1


def test_conflict_writes_nothing(engine):
    with pytest.raises(ssr.ConflictError) as e:
        ssr.save_changes(engine, [
            {"maj_cat": "MW_JKT_FS", "size_inv": "4XL", "size_pln": "3XL", "old": None},
            {"maj_cat": "YBW_SWEATER_FS", "size_inv": "16-17Y", "size_pln": "15Y", "old": None},   # saw no row
        ], "two at once", "tester", None)
    assert e.value.conflicts == [{"MAJ_CAT": "YBW_SWEATER_FS", "SIZE_INV": "16-17Y", "YOU_SAW": None, "NOW": "16Y"}]
    assert _swap(engine, "MW_JKT_FS", "4XL") is None
    assert _history(engine) == []


def test_validation(engine):
    with pytest.raises(ssr.SaveErrors) as e:
        ssr.save_changes(engine, [
            {"maj_cat": "MW_JKT_FS", "size_inv": "4XL", "size_pln": "4XL", "old": None},
            {"maj_cat": "MW_JKT_FS", "size_inv": "6XL", "size_pln": "7XL", "old": None},
        ], "bad ones", "tester", None)
    msgs = [x["error"] for x in e.value.errors]
    assert "delete the swap instead" in msgs[0]
    assert "not a plan size of MW_JKT_FS" in msgs[1]
    with pytest.raises(ValueError, match="Remarks"):
        ssr.save_changes(engine, [{"maj_cat": "MW_JKT_FS", "size_inv": "4XL", "size_pln": "3XL", "old": None}],
                         " ", "tester", None)
    # a MAJ_CAT with no plan takes any size
    out = ssr.save_changes(engine, [{"maj_cat": "M_HOLI_TEES_HS", "size_inv": "M", "size_pln": "FREE", "old": None}],
                           "no plan yet", "tester", None)
    assert out["counts"]["INSERT"] == 1


def test_delete_and_unchanged(engine):
    out = ssr.save_changes(engine, [
        {"maj_cat": "YBW_SWEATER_FS", "size_inv": "16-17Y", "size_pln": "", "old": "16Y", "source": "SWAP"},
        {"maj_cat": "MW_JKT_FS", "size_inv": "4XL", "size_pln": None, "old": None},     # no row, stays none
    ], "drop the bad swap", "tester", None)
    assert out["counts"] == {"INSERT": 0, "UPDATE": 0, "DELETE": 1} and out["unchanged"] == 1
    assert _swap(engine, "YBW_SWEATER_FS", "16-17Y") is None
    (h,) = _history(engine)
    assert (h["ACTION"], h["OLD_SIZE_PLN"], h["NEW_SIZE_PLN"], h["SOURCE"]) == ("DELETE", "16Y", None, "SWAP")
    rows = _by(_report(engine)["rows"])
    assert rows[("YBW_SWEATER_FS", "16-17Y")]["STATE"] == "NO_SWAP"


def test_size_order():
    sizes = ["A", "3XL", "M", "16-17Y", "6-12M", "0-3M", "2-3Y", "XS", "30", "28", "FS", "2XL"]
    assert sorted(sizes, key=ssr.size_order) == ["0-3M", "6-12M", "2-3Y", "16-17Y", "28", "30",
                                                  "XS", "M", "2XL", "3XL", "A", "FS"]
