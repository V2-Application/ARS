"""
Manual upload / DO speed fix (2026-12-11, prod hot fix ported to DEV 2026-12-14) on a REAL SQL Server.

Guards the three changes in pend_alc_service.py:

  1. `_build_rollup_delta_sql(..., pre_agg=<temp>)` groups the delta into its own temp table and then runs the
     UPDATE. Several grids run IN A ROW ON ONE CONNECTION, each with its own temp name — a shared name made every
     grid after the first fail with "Invalid column name" (SQL Server binds a batch's columns at compile time).
     The rows it changes are the same as the old inline form, and rowcount = the UPDATE's rows (NOCOUNT).
  2. `apply_pend_alc_delta` gives every grid its own #dagg_ name, drops it, and a grid it has to skip makes
     result["error"] say so (the callers then log delta_applied=False, not True).
  3. `apply_do_deductions` overflow: the applied qty is grouped once into #do_applied_; a blank-store DO line
     compares with every store's applied qty for (rdc, art), a store line with its own store only.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_pend_delta_speed_sqlserver.py -v

Everything lives in temp tables (# and ##) that go with the test.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import pend_alc_service as pas

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

G_MJ, G_FAB, G_CLR = "##pds_grid_mj", "##pds_grid_fab", "##pds_grid_clr"
G_MJ_OLD, G_FAB_OLD = "##pds_grid_mj_old", "##pds_grid_fab_old"
PA, BH, SM = "##pds_pa", "##pds_bh", "##pds_sm"
GRIDS = [G_MJ, G_FAB, G_CLR, G_MJ_OLD, G_FAB_OLD]
HIER = {G_MJ: ["MAJ_CAT"], G_FAB: ["FAB", "MAJ_CAT"], G_CLR: ["CLR", "MAJ_CAT"],
        G_MJ_OLD: ["MAJ_CAT"], G_FAB_OLD: ["FAB", "MAJ_CAT"]}

# delta lines: (st_cd, art, maj_cat, gen_art, clr, qty)
DELTA = [
    ("HU89", "1001", "M_JEANS", "100", "BLU", 3),
    ("HU89", "1002", "M_JEANS", "100", "RED", 2),
    ("HU89", "1003", "M_JEANS", "101", "BLU", 4),   # FAB KNIT (others DENIM)
    ("HU89", "1001", "M_JEANS", "100", "BLU", 1),   # same article again → grouped
    ("V001", "1001", "M_JEANS", "100", "BLU", 5),
    ("V001", "2001", "L_TOPS",  "200", "",    7),   # blank CLR, article not in the master → FAB NULL
]
MASTER = [("1001", "DENIM"), ("1002", "DENIM"), ("1003", "KNIT")]


@pytest.fixture
def eng():
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN), fast_executemany=True)
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")

    def drop_all():
        for t in GRIDS + [PA, BH, SM]:
            keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))

    drop_all()
    for g in GRIDS:
        extra = "".join(f", [{c}] NVARCHAR(50) NULL" for c in HIER[g] if c != "MAJ_CAT")
        keep.execute(text(f"CREATE TABLE {g} (WERKS NVARCHAR(20), MAJ_CAT NVARCHAR(50){extra}, "
                          f"STK_TTL FLOAT, PEND_ALC FLOAT)"))
    for g in (G_MJ, G_MJ_OLD):
        keep.execute(text(f"INSERT INTO {g} VALUES ('HU89','M_JEANS', 10, 0), ('V001','M_JEANS', 4, 1), "
                          f"('V001','L_TOPS', 0, 0), ('HU90','M_JEANS', 8, 0)"))
    for g in (G_FAB, G_FAB_OLD):
        keep.execute(text(f"INSERT INTO {g} (WERKS, MAJ_CAT, FAB, STK_TTL, PEND_ALC) VALUES "
                          f"('HU89','M_JEANS','DENIM', 6, 0), ('HU89','M_JEANS','KNIT', 2, 0), "
                          f"('V001','M_JEANS','DENIM', 4, 1), ('V001','L_TOPS', NULL, 0, 0)"))
    keep.execute(text(f"INSERT INTO {G_CLR} (WERKS, MAJ_CAT, CLR, STK_TTL, PEND_ALC) VALUES "
                      f"('HU89','M_JEANS','BLU', 5, 0), ('HU89','M_JEANS','RED', 5, 0), "
                      f"('V001','M_JEANS','BLU', 4, 1), ('V001','L_TOPS','', 0, 0)"))
    yield e, keep
    drop_all()
    keep.close()
    e.dispose()


def _load_delta_and_master(c):
    """Session temp tables on connection `c`, shaped like apply_pend_alc_delta's #delta and #mp."""
    from sqlalchemy import text
    c.execute(text("CREATE TABLE #pds_delta (rdc NVARCHAR(20), st_cd NVARCHAR(20), art NVARCHAR(30), "
                   "maj_cat NVARCHAR(200), gen_art NVARCHAR(30), clr NVARCHAR(50), alloc_type NVARCHAR(10), qty FLOAT)"))
    c.execute(text("INSERT INTO #pds_delta VALUES ('DH24', :s, :a, :m, :g, :c, 'FRESH', :q)"),
              [{"s": s, "a": a, "m": m, "g": g, "c": cl, "q": q} for s, a, m, g, cl, q in DELTA])
    c.execute(text("CREATE TABLE #pds_mp (ARTICLE_NUMBER NVARCHAR(30), FAB NVARCHAR(50))"))
    c.execute(text("INSERT INTO #pds_mp VALUES (:a, :f)"), [{"a": a, "f": f} for a, f in MASTER])
    c.execute(text("CREATE CLUSTERED INDEX cx ON #pds_mp (ARTICLE_NUMBER)"))


def _grid(keep, g):
    from sqlalchemy import text
    keys = [c for c in HIER[g]]
    rows = keep.execute(text(f"SELECT WERKS, {', '.join(f'[{k}]' for k in keys)}, STK_TTL, PEND_ALC FROM {g}")).fetchall()
    return {tuple(r[:-2]): (float(r[-2]), float(r[-1])) for r in rows}


def _exists(c, tmp):
    from sqlalchemy import text
    return c.execute(text(f"SELECT OBJECT_ID('tempdb..{tmp}')")).scalar() is not None


def test_pre_agg_runs_grid_after_grid_on_one_connection(eng):
    e, keep = eng
    from sqlalchemy import text
    counts, names = {}, []
    with e.connect() as c:
        _load_delta_and_master(c)
        for g in (G_MJ, G_FAB, G_CLR):          # three grids, one connection, as in apply_pend_alc_delta
            c.execute(text(pas._build_rollup_insert_sql(g, HIER[g], "#pds_delta", mp_source="#pds_mp")))
            dagg = f"#dagg_{len(names)}x{g[-3:]}"
            names.append(dagg)
            sql = pas._build_rollup_delta_sql(g, HIER[g], "#pds_delta", "ARTICLE_NUMBER",
                                              mp_source="#pds_mp", pre_agg=dagg)
            try:
                counts[g] = int(c.execute(text(sql)).rowcount or 0)
            finally:
                pas._drop_tmp(c, dagg)
            assert not _exists(c, dagg)
        c.commit()
    assert len(set(names)) == 3

    # MJ: HU89 +10, V001 M_JEANS +5, V001 L_TOPS +7; HU90 untouched
    assert _grid(keep, G_MJ) == {("HU89", "M_JEANS"): (20.0, 10.0), ("V001", "M_JEANS"): (9.0, 6.0),
                                 ("V001", "L_TOPS"): (7.0, 7.0), ("HU90", "M_JEANS"): (8.0, 0.0)}
    # FAB from the master temp table: DENIM 6 / KNIT 4 at HU89; the article missing from the master lands on FAB NULL
    assert _grid(keep, G_FAB) == {("HU89", "DENIM", "M_JEANS"): (12.0, 6.0), ("HU89", "KNIT", "M_JEANS"): (6.0, 4.0),
                                  ("V001", "DENIM", "M_JEANS"): (9.0, 6.0), ("V001", None, "L_TOPS"): (7.0, 7.0)}
    # CLR straight from the delta; blank CLR matches the '' row
    assert _grid(keep, G_CLR) == {("HU89", "BLU", "M_JEANS"): (13.0, 8.0), ("HU89", "RED", "M_JEANS"): (7.0, 2.0),
                                  ("V001", "BLU", "M_JEANS"): (9.0, 6.0), ("V001", "", "L_TOPS"): (7.0, 7.0)}
    # rowcount = the UPDATE's rows only (SET NOCOUNT around the SELECT INTO)
    assert counts == {G_MJ: 3, G_FAB: 4, G_CLR: 4}


def test_pre_agg_changes_the_same_rows_as_the_inline_update(eng):
    e, keep = eng
    from sqlalchemy import text
    with e.connect() as c:
        _load_delta_and_master(c)
        for new, old in ((G_MJ, G_MJ_OLD), (G_FAB, G_FAB_OLD)):
            n = c.execute(text(pas._build_rollup_delta_sql(new, HIER[new], "#pds_delta", "ARTICLE_NUMBER",
                                                           mp_source="#pds_mp", pre_agg=f"#dagg_{new[-3:]}"))).rowcount
            pas._drop_tmp(c, f"#dagg_{new[-3:]}")
            o = c.execute(text(pas._build_rollup_delta_sql(old, HIER[old], "#pds_delta", "ARTICLE_NUMBER",
                                                           mp_source="#pds_mp"))).rowcount
            assert n == o
        c.commit()
    assert _grid(keep, G_MJ) == _grid(keep, G_MJ_OLD)
    assert _grid(keep, G_FAB) == _grid(keep, G_FAB_OLD)


def test_a_shared_temp_name_breaks_the_next_grid_own_names_do_not(eng):
    """Why every grid gets its OWN #dagg_ name: when the previous grid's temp of the same name still exists while
    the next batch compiles, SQL Server binds the UPDATE to the OLD temp's columns → 'Invalid column name'."""
    e, _ = eng
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    with e.connect() as c:
        _load_delta_and_master(c)
        drop = "IF OBJECT_ID('tempdb..#dagg_same') IS NOT NULL DROP TABLE #dagg_same;"
        c.execute(text(drop + pas._build_rollup_delta_sql(G_MJ, HIER[G_MJ], "#pds_delta", "ARTICLE_NUMBER",
                                                          mp_source="#pds_mp", pre_agg="#dagg_same")))
        with pytest.raises(DBAPIError, match="Invalid column name 'CLR'"):
            c.execute(text(drop + pas._build_rollup_delta_sql(G_CLR, HIER[G_CLR], "#pds_delta", "ARTICLE_NUMBER",
                                                              mp_source="#pds_mp", pre_agg="#dagg_same")))
        c.rollback()
    with e.connect() as c:
        _load_delta_and_master(c)
        for i, g in enumerate((G_MJ, G_CLR)):
            c.execute(text(pas._build_rollup_delta_sql(g, HIER[g], "#pds_delta", "ARTICLE_NUMBER",
                                                       mp_source="#pds_mp", pre_agg=f"#dagg_own{i}")))
        c.rollback()


def test_default_builder_output_is_unchanged_for_other_callers():
    sql = pas._build_rollup_delta_sql("ARS_GRID_MJ_FAB", ["FAB", "MAJ_CAT"], "#d", "ARTICLE_NUMBER")
    assert "LEFT JOIN dbo.vw_master_product MP" in sql and "INTO" not in sql and "OPTION" not in sql
    ins = pas._build_rollup_insert_sql("ARS_GRID_MJ_FAB", ["FAB", "MAJ_CAT"], "#d")
    assert "LEFT JOIN dbo.vw_master_product MP" in ins


def test_apply_delta_gives_each_grid_its_own_temp_and_reports_a_skipped_grid(eng, monkeypatch):
    e, keep = eng
    missing = "##pds_grid_gone"                       # discovered but dropped meanwhile → must be reported
    monkeypatch.setattr(pas, "_discover_grid_rollup_tables", lambda conn: [G_MJ, G_CLR, missing])
    monkeypatch.setattr(pas, "_discover_grid_hierarchy",
                        lambda conn, t: HIER.get(t, ["MAJ_CAT"]))
    seen = []
    real = pas._build_rollup_delta_sql

    def spy(*a, **kw):
        seen.append(kw.get("pre_agg"))
        return real(*a, **kw)
    monkeypatch.setattr(pas, "_build_rollup_delta_sql", spy)

    rows = [{"rdc": "DH24", "st_cd": s, "article_number": a, "maj_cat": m, "gen_art_number": g, "clr": cl,
             "alloc_qty": q, "alloc_type": None} for s, a, m, g, cl, q in DELTA]
    with e.connect() as c:
        res = pas.apply_pend_alc_delta(c, rows=rows, sign=+1)
        left = [n for n in seen if n and _exists(c, n)]
    # one name per grid (incl. the missing one, which fails in its INSERT before the UPDATE is built)
    assert len(seen) == 2 and all(n and n.startswith("#dagg_") for n in seen) and len(set(seen)) == 2
    assert left == []
    assert res["grid_rollup"] == 3 + 4
    assert res["error"] == f"rollup grids skipped: {missing}"
    # 2026-12-14: "skipped" lists every table (this test has no ARS_MSA_* tables, so those are listed too)
    assert missing in res["skipped"] and "ARS_MSA_TOTAL" in res["skipped"]
    assert _grid(keep, G_MJ)[("HU89", "M_JEANS")] == (20.0, 10.0)
    assert _grid(keep, G_CLR)[("HU89", "BLU", "M_JEANS")] == (13.0, 8.0)

    # revert (-1) with the same rows puts both grids back; only the missing grid is reported again
    monkeypatch.setattr(pas, "_discover_grid_rollup_tables", lambda conn: [G_MJ, G_CLR])
    with e.connect() as c:
        res = pas.apply_pend_alc_delta(c, rows=rows, sign=-1)
    assert res["error"] is None
    assert [t for t in res["skipped"] if not t.startswith("ARS_MSA_")] == []      # no grid skipped (no MSA here)
    assert _grid(keep, G_MJ)[("HU89", "M_JEANS")] == (10.0, 0.0)
    assert _grid(keep, G_CLR)[("V001", "", "L_TOPS")] == (0.0, 0.0)


@pytest.fixture
def do_eng(eng, monkeypatch):
    e, keep = eng
    from sqlalchemy import text
    keep.execute(text(f"""CREATE TABLE {PA} (ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
        RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL,
        MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL, CLR NVARCHAR(20) NULL,
        ALLOC_MODE NVARCHAR(10) NOT NULL DEFAULT 'AUTO', SOURCE NVARCHAR(20) NOT NULL DEFAULT 'AUTO', ALLOC_TYPE NVARCHAR(10) NULL,
        ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
        PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL DEFAULT GETDATE(),
        LAST_BDC_AT DATETIME NULL, DO_NUMBER NVARCHAR(100) NULL, DO_UPLOADED_AT DATETIME NULL, LAST_DO_AT DATETIME NULL,
        IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) NULL)"""))
    keep.execute(text(f"""CREATE TABLE {BH} (ID BIGINT IDENTITY(1,1) PRIMARY KEY, BDC_DATE DATETIME NOT NULL DEFAULT GETDATE(),
        ALLOCATION_NUMBER NVARCHAR(50) NOT NULL, RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
        ARTICLE_NUMBER NVARCHAR(30) NOT NULL, MAJ_CAT NVARCHAR(50) NULL, BDC_QTY FLOAT NOT NULL DEFAULT 0,
        DO_RECEIVED FLOAT NOT NULL DEFAULT 0, STATUS NVARCHAR(20) NOT NULL DEFAULT 'OPEN', LAST_DO_AT DATETIME NULL)"""))
    keep.execute(text(f"CREATE TABLE {SM} (ST_CD NVARCHAR(20), RDC NVARCHAR(20))"))
    keep.execute(text(f"INSERT INTO {SM} VALUES ('V001','DH24'), ('V002','DH24'), ('V003','DH24')"))
    # open lines: art 5001 at V001 (4) and V002 (3); art 5002 at V001 (2)
    for sid, st, art, q, at in (("S1", "V001", "5001", 4, "2026-12-01"), ("S1", "V002", "5001", 3, "2026-12-01"),
                                ("S2", "V001", "5002", 2, "2026-12-02")):
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, ALLOC_QTY, APPROVED_AT)
                              VALUES (:s, 'DH24', 'DH24', :st, :a, :q, :at)"""), {"s": sid, "st": st, "a": art, "q": q, "at": at})
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(pas, "BDC_HISTORY_TABLE", BH)
    monkeypatch.setattr(pas, "_ST_MASTER", SM)
    monkeypatch.setattr(pas, "_TABLES_PREWARMED", True)
    monkeypatch.setattr(pas, "_STORE_RDC_COL", {})
    return e, keep


def test_do_overflow_store_and_blank_store_lines(do_eng):
    e, keep = do_eng
    from sqlalchemy import text
    rows = [
        {"rdc": "DH24", "st_cd": "V001", "article_number": "5001", "do_qty": 6, "do_number": "DO1"},  # cap 4 → 2 over
        {"rdc": "DH24", "st_cd": "V003", "article_number": "5001", "do_qty": 1, "do_number": "DO1"},  # no line → 1 over
        {"rdc": "DH24", "st_cd": "",     "article_number": "5002", "do_qty": 5, "do_number": "DO1"},  # any store, cap 2 → 3 over
        {"rdc": "DH24", "st_cd": "",     "article_number": "5001", "do_qty": 2, "do_number": "DO1"},  # V002 cap 3 → fits
    ]
    with e.connect() as c:
        res = pas.apply_do_deductions(c, rows)
        left = c.execute(text("SELECT COUNT(*) FROM tempdb.sys.objects WHERE name LIKE '#do_applied[_]%'")).scalar()
        c.commit()
    over = {(r["st_cd"], r["art"]): (r["do_qty"], r["applied_qty"], r["overflow_qty"]) for r in res["overflow_rows"]}
    assert over == {("V001", "5001"): (6.0, 4.0, 2.0),
                    ("V003", "5001"): (1.0, 0.0, 1.0),
                    # blank store compares with EVERY store's applied qty of (rdc, art 5002) — 2 at V001
                    ("", "5002"): (5.0, 2.0, 3.0)}
    # blank-store 5001 line (2): applied qty over all stores of 5001 = 4 (V001) + 2 (V002) = 6 ≥ 2 → no overflow
    assert left == 0
    got = {(r[0], r[1]): float(r[2]) for r in keep.execute(text(f"SELECT ST_CD, ARTICLE_NUMBER, DO_QTY FROM {PA}"))}
    assert got == {("V001", "5001"): 4.0, ("V002", "5001"): 2.0, ("V001", "5002"): 2.0}


def test_do_preview_shows_what_the_do_would_do_and_saves_nothing(do_eng, monkeypatch):
    # 2026-12-14 (hand-off C.2 / C.3): the preview runs the real DO steps on one transaction and rolls back;
    # its figures equal the real upload's, and the tables are as before.
    e, keep = do_eng
    from sqlalchemy import text
    from app.api.v1.endpoints import pend_alc as ep
    monkeypatch.setattr(ep, "_engine", lambda: e)
    for alloc, st, art, q in (("A1", "V001", "5001", 4), ("A1", "V002", "5001", 3), ("A2", "V001", "5002", 2)):
        keep.execute(text(f"INSERT INTO {BH} (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY) "
                          f"VALUES (:al, 'DH24', 'DH24', :st, :a, :q)"), {"al": alloc, "st": st, "a": art, "q": q})
    lines = [("V001", "5001", 6), ("V003", "5001", 1), ("V001", "5002", 0)]      # 2 + 1 over; 5002 line cancelled
    body = ep.DoUpdateRequest(rows=[ep.DoUpdateRow(src_rdc="DH24", st_cd=st, article_number=a, do_qty=q, do_number="DO9")
                                    for st, a, q in lines])

    def state():
        return (sorted(tuple(r) for r in keep.execute(text(f"SELECT ID, DO_QTY, IS_CLOSED FROM {PA}"))),
                sorted(tuple(r) for r in keep.execute(text(f"SELECT ID, DO_RECEIVED, STATUS FROM {BH}"))))
    before = state()
    pv = ep.pend_alc_do_preview(body, current_user=type("U", (), {"username": "t"})())
    assert state() == before                                                     # nothing saved
    assert pv["lines"] == 3 and pv["do_qty"] == 7 and pv["applied_qty"] == 4
    assert pv["overflow_lines"] == 2 and pv["overflow_qty"] == 3
    assert [(o["st_cd"], o["art"], o["overflow_qty"]) for o in pv["overflow"]] == [("V001", "5001", 2.0),
                                                                                    ("V003", "5001", 1.0)]
    assert pv["pend_rows_closed"] == 1 and pv["bdc_cancelled"] == 1

    # the real DO on the same lines gives the same figures
    rows = [{"rdc": "DH24", "st_cd": st, "article_number": a, "do_qty": q, "do_number": "DO9",
             "allocation_number": None, "alloc_type": None} for st, a, q in lines]
    with e.connect() as c:
        do = pas.apply_do_deductions(c, rows)
        hist = pas.update_bdc_history_with_do(c, rows, do["pend_updates"])
    by = {}
    for h in hist["history_updates"]:
        by[h["new_status"]] = by.get(h["new_status"], 0) + 1
    assert do["overflow_total_qty"] == pv["overflow_qty"] and len(do["overflow_rows"]) == pv["overflow_lines"]
    assert sum(1 for u in do["pend_updates"] if u["was_just_closed"]) == pv["pend_rows_closed"]
    assert by == pv["bdc_lines_by_status"] and by.get("CONFIRMED", 0) == pv["bdc_confirmed"] == 1
    assert pv["bdc_closed_short"] == 0
    assert state() != before                                                     # the real one saves
