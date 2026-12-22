"""
Master › Size A Articles (services/sz_a_var_art.py) — read, check, save and the stock-end
check on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_sz_a_var_art_sqlserver.py -v

Every table the service names is rewritten to a session temp table (#...) on one
pinned connection — nothing persists. VW_MASTER_PRODUCT is a plain #table here.

Data: IGW_JKT_FS option 1135100701 BIS_BEG at DH24 (2026-11-03): variant 001 has
no size (A), 002 / 003 / 004 are 6-12M / 12-18M / 18-24M.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, event, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.ist_time import now_ist  # noqa: E402
from app.services import swap_sz_report as ssr  # noqa: E402
from app.services import sz_a_var_art as sza  # noqa: E402
from app.services.rls_scope import Scope  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

TABLES = [sza.TABLE, sza.HISTORY, sza.PRODUCT_VIEW, sza.MSA_TABLE, "ARS_MSA_TOTAL", "MASTER_PRODUCT", "Master_CONT_SZ"]
_NAMES = "|".join(TABLES)


def _to_temp(conn, cursor, statement, parameters, context, executemany):
    s = re.sub(rf"OBJECT_ID\('dbo\.({_NAMES})', 'U'\)", r"OBJECT_ID('tempdb..#\1')", statement)
    s = re.sub(rf"\bdbo\.({_NAMES})\b", r"#\1", s)
    s = re.sub(rf"\[({_NAMES})\]", r"[#\1]", s)
    if isinstance(parameters, (list, tuple)) and not executemany:
        parameters = type(parameters)(f"tempdb..#{p[4:]}" if isinstance(p, str) and p[4:] in TABLES
                                      and p.startswith("dbo.") else p for p in parameters)
    return s, parameters


GA, CLR, MC = 1135100701, "BIS_BEG", "IGW_JKT_FS"
V1, V2, V3, V4 = 1135100701001, 1135100701002, 1135100701003, 1135100701004
TODAY = now_ist().date()


def _d(n):
    return (TODAY + timedelta(days=n)).isoformat()


@pytest.fixture()
def engine():
    eng = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    event.listen(eng, "before_cursor_execute", _to_temp, retval=True)
    ssr._plan_cache.update(at=0.0, data=None)
    with eng.begin() as c:
        c.execute(text("CREATE TABLE #VW_MASTER_PRODUCT (ARTICLE_NUMBER BIGINT, ARTICLE_DESC VARCHAR(100), "
                       "GEN_ART_NUMBER BIGINT, CLR VARCHAR(35), SZ VARCHAR(50), MAJ_CAT VARCHAR(100), SEG VARCHAR(10), "
                       "DIV VARCHAR(50), SUB_DIV VARCHAR(50), MRP NUMERIC(9,2), SZ_APPLICABLE VARCHAR(5))"))
        c.execute(text("CREATE TABLE #ARS_MSA_VAR_ART (sequence_id INT, MAJ_CAT NVARCHAR(200), SZ NVARCHAR(200), "
                       "GEN_ART_NUMBER NVARCHAR(200), ARTICLE_NUMBER NVARCHAR(200), CLR NVARCHAR(200), FNL_Q FLOAT, "
                       "STK_QTY FLOAT, RDC NVARCHAR(200), ALLOC_TYPE NVARCHAR(10))"))
        c.execute(text("CREATE TABLE #ARS_MSA_TOTAL (sequence_id INT, [DATE] DATE)"))
        c.execute(text("CREATE TABLE #Master_CONT_SZ (ST_CD NVARCHAR(50), MAJ_CAT NVARCHAR(255), SZ NVARCHAR(50), CONT FLOAT)"))
        c.execute(text("INSERT INTO #ARS_MSA_TOTAL VALUES (431, '2026-11-03')"))
        for va, sz in ((V1, "A"), (V2, "6-12M"), (V3, "12-18M"), (V4, "18-24M")):
            c.execute(text("INSERT INTO #VW_MASTER_PRODUCT VALUES (:v, 'JKT', :ga, :clr, :sz, :mc, 'APP', 'KIDS', "
                           "'IG', 799, 'Y')"), {"v": va, "ga": GA, "clr": CLR, "sz": sz, "mc": MC})
        c.execute(text("INSERT INTO #VW_MASTER_PRODUCT VALUES (2122002850004, 'SHIRT', 2122002850, 'OFF_WHT', 'XL', "
                       "'M_K_SHIRT_HS', 'APP', 'MENS', 'MU', 499, 'Y')"))
        for va, sz, q, rdc in ((V1, "A", 1238, "DH24"), (V2, "6-12M", 284, "DH24"), (V2, "6-12M", 16, "DB03"),
                               (V3, "12-18M", 225, "DH24"), (V4, "18-24M", 781, "DH24")):
            c.execute(text("INSERT INTO #ARS_MSA_VAR_ART VALUES (431, :mc, :sz, :ga, :v, :clr, :q, :q, :rdc, 'FRESH')"),
                      {"mc": MC, "sz": sz, "ga": str(GA), "v": str(va), "clr": CLR, "q": q, "rdc": rdc})
        # a GRT row: never in FNL_Q, but its warehouse stock counts for stock end
        c.execute(text("INSERT INTO #ARS_MSA_VAR_ART VALUES (431, :mc, '6-12M', :ga, :v, :clr, 999, 999, 'DH24', 'GRT')"),
                  {"mc": MC, "ga": str(GA), "v": str(V2), "clr": CLR})
        # size plan: 6-12M / 12-18M planned (CO + 2 stores), 18-24M only at a store, A never
        for st, sz, cont in (("CO", "6-12M", 0.22), ("HB13", "6-12M", 0.2201), ("HB14", "6-12M", 0.25),
                             ("CO", "12-18M", 0.24), ("HB13", "18-24M", 0.5456), ("CO", "A", 0.0)):
            c.execute(text("INSERT INTO #Master_CONT_SZ VALUES (:st, :mc, :sz, :c)"), {"st": st, "mc": MC, "sz": sz, "c": cont})
    yield eng
    eng.dispose()


def _by(rows):
    return {r["VAR_ART"]: r for r in rows}


def _report(engine):
    with engine.connect() as c:
        return _by(sza.build_report(c)["rows"])


def _set_stock(engine, va, q):
    with engine.begin() as c:
        c.execute(text("UPDATE #ARS_MSA_VAR_ART SET STK_QTY = :q, FNL_Q = :q WHERE ARTICLE_NUMBER = :v"),
                  {"q": q, "v": str(va)})


def _sweep(engine, **kw):
    with engine.begin() as c:
        return sza.sweep_stock_end(c, **kw)


def test_check_reads_master_stock_option_plan_and_state(engine):
    with engine.connect() as c:
        out = sza.check(c, [str(V2), "000001135100701003", "abc", str(V2), "999", "", "1135100701001.0"])
    got = _by(out["rows"])
    assert out["invalid"] == ["abc"] and out["duplicates"] == 1
    assert set(got) == {str(V1), str(V2), str(V3), "999"}
    r = got[str(V2)]
    assert (r["MAJ_CAT"], r["SZ"], r["FNL_Q"], r["STK"]) == (MC, "6-12M", 300, 1299)      # FNL_Q FRESH; STK all pools
    assert [x["RDC"] for x in r["RDC_LIST"]] == ["DH24", "DB03"]
    assert r["OPT_SIZES"] == 4 and r["OPT_OTHER_SIZES"] == "18-24M"
    assert r["STATE"] == "BESIDE_SIZES" and r["LISTED"] is False and r["STATUS"] is None
    # the size plan's CONT for that size: CO 22 %, mean of the planned stores and CO
    assert r["PLAN_CO"] == pytest.approx(0.22) and r["PLAN_STORES"] == 2
    assert r["PLAN_AVG"] == pytest.approx((0.22 + 0.2201 + 0.25) / 3, abs=1e-4)
    assert [v["PLAN_CO"] for v in r["OPT_VARIANTS"]] == [None, pytest.approx(0.22), pytest.approx(0.24), None]
    assert got[str(V1)]["STATE"] == "ALREADY_A" and got[str(V1)]["PLAN_CO"] is None    # A rows are 0 → not planned
    assert got["999"]["STATE"] == "NOT_IN_MASTER"


def test_save_creates_the_tables_adds_with_period_and_logs(engine):
    out = sza.save_changes(engine, [{"var_art": str(V2)}, {"var_art": str(V4), "remarks": "own note", "to_date": _d(30)}], [],
                           "18-24M stuck at DH24", "santosh", "Santosh Kumar", period={"from_date": _d(0)})
    assert (out["added"], out["removed"], out["unchanged"], out["msa_fnl_q"]) == (2, 0, 0, 1081)
    with engine.connect() as c:
        rows = c.execute(text(f"SELECT VAR_ART, REMARKS, ADDED_BY, FROM_DATE, TO_DATE, TILL_STOCK_END, STATUS, MAJ_CAT "
                              f"FROM [{sza.TABLE}] ORDER BY VAR_ART")).fetchall()
        hist = sza.history(c)
    assert [(r[0], r[1], r[2], str(r[3]), r[4] and str(r[4]), bool(r[5]), r[6], r[7]) for r in rows] == [
        (V2, "18-24M stuck at DH24", "santosh", _d(0), None, False, "ACTIVE", MC),
        (V4, "own note", "santosh", _d(0), _d(30), False, "ACTIVE", MC)]
    got = _report(engine)
    assert got[str(V2)]["STATUS"] == "ACTIVE" and got[str(V2)]["END"] == "No end"
    assert got[str(V4)]["END"] == f"To {_d(30)}" and got[str(V2)]["CHANGES"] == 1
    assert hist["total"] == 2 and {h["ACTION"] for h in hist["items"]} == {"ADD"}
    assert {h["TO_DATE"] for h in hist["items"]} == {None, _d(30)} and hist["items"][0]["MSA_SEQ"] == 431


def test_scheduled_and_expired_status(engine):
    sza.save_changes(engine, [{"var_art": str(V2)}], [], "next week", "santosh", None,
                     period={"from_date": _d(7), "to_date": _d(14)})
    assert _report(engine)[str(V2)]["STATUS"] == "SCHEDULED"
    with engine.begin() as c:                              # time passes: the To date is behind us
        c.execute(text(f"UPDATE [{sza.TABLE}] SET FROM_DATE = :f, TO_DATE = :t"), {"f": _d(-10), "t": _d(-1)})
    assert _report(engine)[str(V2)]["STATUS"] == "EXPIRED"


def test_period_is_checked(engine):
    with pytest.raises(sza.SaveErrors, match="nothing was saved") as e:
        sza.save_changes(engine, [{"var_art": str(V2)}], [], "bad", "santosh", None, period={"to_date": _d(-1)})
    assert "already passed" in e.value.errors[0]["error"]
    with pytest.raises(sza.SaveErrors) as e:
        sza.save_changes(engine, [{"var_art": str(V2), "from_date": _d(5), "to_date": _d(2)}], [], "bad", "santosh", None)
    assert "before From" in e.value.errors[0]["error"]
    with pytest.raises(sza.SaveErrors):
        sza.save_changes(engine, [{"var_art": str(V2), "from_date": "04-11-2026"}], [], "bad", "santosh", None)


def test_till_stock_end_ends_and_a_restock_does_not_reactivate(engine):
    sza.save_changes(engine, [{"var_art": str(V4)}], [], "until 18-24M is gone", "santosh", None,
                     period={"till_stock_end": True})
    got = _report(engine)[str(V4)]
    assert got["END"] == "Till stock end" and got["STOCK_SEEN"] is True and got["STATUS"] == "ACTIVE"
    assert _sweep(engine) == {"seen": 0, "ended": []}                  # stock 781: nothing ends

    _set_stock(engine, V4, 0)                                          # sold out → next MSA run
    assert _sweep(engine)["ended"] == [str(V4)]
    got = _report(engine)[str(V4)]
    assert got["STATUS"] == "STOCK_ENDED" and got["ENDED_AT"] and got["TIMES_ENDED"] == 1
    with engine.connect() as c:
        h = sza.history(c, str(V4))["items"][0]
    assert (h["ACTION"], h["SOURCE"], h["CHANGED_BY"], h["MSA_SEQ"], h["MSA_STK"]) == ("END", "MSA", "SYSTEM", 431, 0)

    _set_stock(engine, V4, 120)                                        # restock arrives
    assert _sweep(engine) == {"seen": 0, "ended": []}                  # never reactivated by the check
    got = _report(engine)[str(V4)]
    assert got["STATUS"] == "RESTOCKED" and "MSA run #431" in got["SUGGEST"] and "120 pcs" in got["SUGGEST"]
    with engine.connect() as c:
        assert c.execute(text(f"SELECT STATUS FROM [{sza.TABLE}]")).scalar() == "ENDED"

    out = sza.save_changes(engine, [], [], "restocked — ship as A again", "santosh", None, update=[str(V4)],
                           period={"till_stock_end": True})
    assert out["reactivated"] == 1
    got = _report(engine)[str(V4)]
    assert got["STATUS"] == "ACTIVE" and got["STOCK_SEEN"] is True and got["ENDED_AT"] is None


def test_till_stock_end_waits_for_stock_when_added_without_any(engine):
    _set_stock(engine, V3, 0)
    sza.save_changes(engine, [{"var_art": str(V3)}], [], "coming in", "santosh", None, period={"till_stock_end": True})
    assert _report(engine)[str(V3)]["STOCK_SEEN"] is False
    assert _sweep(engine) == {"seen": 0, "ended": []}                  # never had stock: not ended
    _set_stock(engine, V3, 40)
    assert _sweep(engine)["seen"] == 1
    _set_stock(engine, V3, 0)
    assert _sweep(engine)["ended"] == [str(V3)]


def test_stock_end_needs_the_msa_to_cover_the_maj_cat(engine):
    sza.save_changes(engine, [{"var_art": str(V4)}], [], "till end", "santosh", None, period={"till_stock_end": True})
    with engine.begin() as c:                              # a MAJ_CAT-filtered MSA run without IGW_JKT_FS
        c.execute(text("DELETE FROM #ARS_MSA_VAR_ART"))
        c.execute(text("INSERT INTO #ARS_MSA_VAR_ART VALUES (432, 'M_JEANS', '32', '1', '1001', 'BLK', 5, 5, 'DH24', 'FRESH')"))
    assert _sweep(engine)["ended"] == []
    with engine.begin() as c:                              # the full run covers it and it is gone
        c.execute(text("INSERT INTO #ARS_MSA_VAR_ART VALUES (432, :mc, '12-18M', :ga, :v, :clr, 9, 9, 'DH24', 'FRESH')"),
                  {"mc": MC, "ga": str(GA), "v": str(V3), "clr": CLR})
    assert _sweep(engine)["ended"] == [str(V4)]


def test_scheduled_and_date_only_entries_are_not_swept(engine):
    sza.save_changes(engine, [{"var_art": str(V4), "from_date": _d(3)}], [], "later", "santosh", None,
                     period={"till_stock_end": True})
    sza.save_changes(engine, [{"var_art": str(V3)}], [], "dates", "santosh", None, period={"to_date": _d(5)})
    _set_stock(engine, V4, 0)
    _set_stock(engine, V3, 0)
    assert _sweep(engine)["ended"] == []


def test_update_existing_changes_the_period_only_when_asked(engine):
    sza.save_changes(engine, [{"var_art": str(V2)}], [], "first", "santosh", None)
    out = sza.save_changes(engine, [{"var_art": str(V2), "to_date": _d(9)}], [], "again", "santosh", None)
    assert (out["added"], out["changed"], out["unchanged"]) == (0, 0, 1)
    out = sza.save_changes(engine, [{"var_art": str(V2), "to_date": _d(9)}], [], "again", "santosh", None,
                           update_existing=True)
    assert out["changed"] == 1 and _report(engine)[str(V2)]["TO_DATE"] == _d(9)
    out = sza.save_changes(engine, [], [str(V2)], "plan fixed", "santosh", None)
    assert out["removed"] == 1
    with engine.connect() as c:
        assert c.execute(text(f"SELECT COUNT(*) FROM [{sza.TABLE}]")).scalar() == 0
        hist = sza.history(c, str(V2))
    assert [h["ACTION"] for h in hist["items"]] == ["REMOVE", "CHANGE", "ADD"] and hist["saves"] == 3


def test_update_needs_the_row_on_the_list(engine):
    sza.save_changes(engine, [{"var_art": str(V2)}], [], "first", "santosh", None)
    with pytest.raises(sza.SaveErrors) as e:
        sza.save_changes(engine, [], [], "change", "santosh", None, update=[str(V3)], period={"to_date": _d(3)})
    assert "not on the list" in e.value.errors[0]["error"]


def test_not_in_master_and_out_of_scope_are_refused_and_nothing_is_written(engine):
    with pytest.raises(sza.SaveErrors) as e:
        sza.save_changes(engine, [{"var_art": "999"}, {"var_art": "2122002850004"}, {"var_art": str(V2)}], [],
                         "try", "maker", None, scope=Scope(majcats=frozenset({MC})))
    errs = {x["where"]: x["error"] for x in e.value.errors}
    assert "product master" in errs["999"] and "outside your data scope" in errs["2122002850004"]
    with engine.connect() as c:
        assert not sza._exists(c, sza.TABLE)                  # failed before any DDL


def test_remarks_and_input_are_checked(engine):
    with pytest.raises(ValueError, match="Remarks"):
        sza.save_changes(engine, [{"var_art": str(V2)}], [], " ", "santosh", None)
    with pytest.raises(sza.SaveErrors):
        sza.save_changes(engine, [{"var_art": "12a"}], [], "bad number", "santosh", None)
    with pytest.raises(sza.SaveErrors):
        sza.save_changes(engine, [{"var_art": str(V2)}], [str(V2)], "both ways", "santosh", None)


def test_hand_made_table_without_period_columns_reads_and_upgrades(engine):
    with engine.begin() as c:
        c.execute(text(f"CREATE TABLE [{sza.TABLE}] (VAR_ART BIGINT PRIMARY KEY)"))
        c.execute(text(f"INSERT INTO [{sza.TABLE}] VALUES (:v)"), {"v": V2})
    got = _report(engine)[str(V2)]
    assert (got["STATUS"], got["END"]) == ("ACTIVE", "No end")
    assert _sweep(engine) == {"seen": 0, "ended": []}           # no period columns: nothing to check
    sza.save_changes(engine, [{"var_art": str(V3)}], [], "upgrade", "santosh", None, period={"till_stock_end": True})
    with engine.connect() as c:
        assert sza._has_col(c, sza.TABLE, "TILL_STOCK_END") and sza._has_col(c, sza.TABLE, "STOCK_SEEN")


def test_no_stock_state(engine):
    with engine.begin() as c:
        c.execute(text("DELETE FROM #ARS_MSA_VAR_ART WHERE ARTICLE_NUMBER = :v"), {"v": str(V3)})
    with engine.connect() as c:
        out = sza.check(c, [str(V3)])
    assert out["rows"][0]["STATE"] == "NO_STOCK" and out["rows"][0]["FNL_Q"] == 0


def test_empty_report_without_tables(engine):
    with engine.connect() as c:
        rep = sza.build_report(c)
    assert rep["rows"] == [] and rep["table_exists"] is False and rep["kpis"]["rows"] == 0


def test_parse_helpers():
    assert sza.parse_var_art(" 000001135100701003 ") == V3
    assert sza.parse_var_art(1135100701001.0) == V1
    assert sza.parse_var_art("1135100701001.0") == V1
    assert sza.parse_var_art("-5") is None and sza.parse_var_art("0") is None and sza.parse_var_art("x1") is None
    assert sza.parse_date("2026-11-04").isoformat() == "2026-11-04" and sza.parse_date("") is None
    assert sza.end_text({"TO_DATE": "2026-11-30", "TILL_STOCK_END": True}) == "Till stock end or 2026-11-30"
