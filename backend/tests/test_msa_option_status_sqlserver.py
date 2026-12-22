"""
Reports › MSA Option Status — the SQL reads on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_msa_option_status_sqlserver.py -v

Every table the service reads (the MSA and its sequence, the run sessions, the
working listing and alloc tables, vw_master_product) is a session temp table: one
pinned connection, and a before_cursor_execute hook rewrites [X] / X to #X.

The data has a broken-size option (stock in two RDCs, a size with no free stock),
a complete one, one that came after the run, one sold out since the run, one with
no stock (left out) and an older MSA sequence (ignored). Its stores carry every
kind of reason: listing gates (LISTED_REASON list, ELIG_REASON), an allocator rule
with requirement left, an option-level skip written only on the listing row's
ALLOC_REMARKS, the sec-cap text remark, a later-round code on ALLOCATED rows, a
size whose share rounded away, a part fill with no rule and an allocator that met
its whole size target — plus a pre-2026-07-31 'TBL' status.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.services import msa_alloc_review as mar  # noqa: E402
from app.services import msa_option_status as mos  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

MSA_T, SEQ_T, SES_T, LW_T, AW_T, VIEW_T = ("ARS_MSA_TOTAL", "MSA_Calculation_Sequence", "ARS_LISTING_SESSIONS",
                                           "ARS_LISTING_WORKING", "ARS_ALLOC_WORKING", "vw_master_product")
SNAP_T = "ARS_MSA_TOTAL_HISTORY"
PLAN_T = "Master_CONT_SZ"
TABLES = [MSA_T, SEQ_T, SES_T, LW_T, AW_T, VIEW_T, SNAP_T, PLAN_T]

MSA = [  # seq, RDC, MAJ_CAT, GEN_ART, CLR, ARTICLE, SZ, STK, PEND, FNL
    (5, "R1", "MA", 11, "RED", 1101, "S", 10, 2, 8), (5, "R1", "MA", 11, "RED", 1102, "M", 5, 0, 5),
    (5, "R1", "MA", 11, "RED", 1103, "L", 3, 3, 0), (5, "R2", "MA", 11, "RED", 1101, "S", 4, 0, 4),
    (5, "R1", "MA", 12, "BLU", 1201, "S", 6, 0, 6), (5, "R1", "MA", 12, "BLU", 1202, "M", 6, 0, 6),
    (5, "R1", "MA", 12, "BLU", 1203, "3XL", 2, 0, 2),                        # free, not in the size plan
    (5, "R2", "MA", 11, "RED", 1102, "M", 0, 2, 0),                          # pending, no stock at R2
    (5, "R2", "MB", 21, "GRN", 2101, "A", 9, 0, 9),                          # came after the run
    (5, "R1", "MB", 22, "BLK", 2201, "S", 0, 0, 0),                          # sold out since the run
    (5, "R1", "MC", 31, "RED", 3101, "M", 0, 0, 0),                          # no stock, not in the run → out
    (4, "R1", "MC", 31, "RED", 3101, "M", 50, 0, 50),                        # older sequence → ignored
]
# the run's own MSA snapshot (seq 4, approved): what the run read — differs from the live MSA (seq 5)
SNAP = [  # RDC, MAJ_CAT, GEN_ART, CLR, ARTICLE, SZ, STK, PEND, FNL
    ("R1", "MA", 11, "RED", 1101, "S", 12, 4, 8), ("R1", "MA", 11, "RED", 1102, "M", 5, 0, 5),
    ("R1", "MA", 11, "RED", 1103, "L", 3, 3, 0), ("R2", "MA", 11, "RED", 1101, "S", 6, 2, 4),
    ("R1", "MA", 12, "BLU", 1201, "S", 6, 0, 6), ("R1", "MA", 12, "BLU", 1202, "M", 6, 0, 6),
    ("R2", "MA", 11, "RED", 1102, "M", 0, 1, 0),                             # pending, no stock at R2
    ("R1", "MB", 22, "BLK", 2201, "S", 7, 0, 7),                             # had stock at the run
]
# company size plan (CO): MA plans 5 sizes (A and 0 % left out); a store row and MB without a plan
PLAN = [("CO", "MA", "S", 0.3), ("CO", "MA", "M", 0.3), ("CO", "MA", "L", 0.2), ("CO", "MA", "XL", 0.1),
        ("CO", "MA", "XXL", 0.1), ("CO", "MA", "A", 0.5), ("CO", "MA", "3XL", 0.0), ("S1", "MA", "4XL", 0.4)]
VIEW = [  # ARTICLE, GEN_ART, CLR, SZ, PAK_SZ
    (1101, 11, "RED", "S", 1), (1102, 11, "RED", "M", 1), (1103, 11, "RED", "L", 1), (1104, 11, "RED", "XL", 1),
    (1201, 12, "BLU", "S", 2), (1202, 12, "BLU", "M", 2),
]
# WERKS, RDC, MAJ_CAT, GEN_ART, CLR, OPT_TYPE, OPT_STATUS, LISTED, LISTED_REASON, ELIG, ELIG_REASON,
# REQ_ROD, ALLOC, MSA_FNL_Q, MSA_FNL_Q_REM, ALLOC_REMARKS
LIST = [
    ("S1", "R1", "MA", 11, "RED", "TBL", "NL", 1, None, 1, "OK", 10, 6, 13, 9, None),
    ("S2", "R1", "MA", 11, "RED", "TBL", "UNQ", 0, "R06_PRI_100;R09_HEADROOM_TRIVIAL;", 1, "OK", 8, 0, 13, 9, None),
    ("S3", "R2", "MA", 11, "RED", "TBL", "TBL", 0, None, 0, "tbl_size_lt_60", 5, 0, 4, 2, None),
    ("S4", "R2", "MA", 11, "RED", "L", "L", 0, None, 1, "OK", 0, 0, 4, 2, None),
    ("S1", "R1", "MA", 12, "BLU", "TBC", "MIX", 1, None, 1, "OK", 4, 0, 12, 7,
     "SKIP_STORE_BROKEN(mj_rem=3.0); | ship=0; hold=0; sizes=0/0;"),
    ("S2", "R1", "MA", 12, "BLU", "RL", "RL", 1, None, 1, "OK", 9, 5, 12, 7, "B[RL.r1.rk2] ship=5 hold=0;"),
    ("S3", "R2", "MA", 12, "BLU", "TBL", "NL", 1, None, 1, "OK", 6, 2, 12, 7, None),
    ("S4", "R2", "MA", 12, "BLU", "TBL", "UNQ", 1, None, 1, "OK", 3, 0, 12, 7,
     "SKIPPED by sec-cap | grid=MJ_M_YARN_02 | grain already at stock 9 which meets/exceeds ceiling 8"),
    ("S5", "R1", "MA", 12, "BLU", "TBL", "UNQ", 1, None, 1, "OK", 2, 0, 12, 7, None),
    ("S6", "R2", "MA", 12, "BLU", "RL", "WRL", 1, None, 1, "OK", 1, 0, 12, 7, None),
    ("S1", "R1", "MB", 22, "BLK", "RL", "RL", 1, None, 1, "OK", 3, 3, 7, 4, None),
    ("S1", "R1", "MD", 41, "RED", "TBL", "UNQ", 0, "R04_MSA_POS;", 1, "NO_STOCK", 5, 0, 0, 0, None),   # no MSA → out
]
# WERKS, RDC, MAJ_CAT, GEN_ART, CLR, VAR_ART, SZ, SZ_REQ, SHIP, STATUS, SKIP_REASON, ROUND, FNL_Q, FNL_Q_REM, REMARKS
ALLOC = [
    ("S1", "R1", "MA", 11, "RED", 1101, "S", 5, 5, "ALLOCATED", None, 1, 12, 7, None),
    ("S1", "R1", "MA", 11, "RED", 1102, "M", 4, 1, "PARTIAL", "R07_SIZE_RATIO_LIVE(sizes_with_pool=1/3,ratio=0.33,thr=0.6,min=3)", 1, 5, 4, None),
    ("S1", "R1", "MA", 11, "RED", 1103, "L", 1, 0, "SKIPPED", "NO_POOL_MSA", 1, 0, 0, "POOL_EMPTY(FNL_Q=0,live_pool=0,consumed_prior=0)"),
    ("S2", "R1", "MA", 12, "BLU", 1201, "S", 3, 3, "ALLOCATED", None, 1, 6, 3, None),
    ("S2", "R1", "MA", 12, "BLU", 1202, "M", 2, 2, "ALLOCATED", None, 1, 6, 4, None),
    ("S3", "R2", "MA", 12, "BLU", 1201, "S", 1, 1, "ALLOCATED", "B[TBL.r1.rk4] ship=1 hold=0; SKIP_MJ_EXHAUSTED(mj_rem=0.0)", 1, 6, 2, None),
    ("S3", "R2", "MA", 12, "BLU", 1202, "M", 1, 1, "ALLOCATED", None, 1, 6, 3, None),
    ("S5", "R1", "MA", 12, "BLU", 1201, "S", 0, 0, "SKIPPED", "SZ_SHARE_ROUNDED", 0, 6, 2, None),
    ("S6", "R2", "MA", 12, "BLU", 1202, "M", 1, 0, "SKIPPED", None, 1, 6, 3, None),
    ("S1", "R1", "MB", 22, "BLK", 2201, "S", 3, 3, "ALLOCATED", None, 1, 7, 4, None),
]
SHIP = sum(a[8] for a in ALLOC)


def _rewrite(sql: str) -> str:
    for t in sorted(TABLES, key=len, reverse=True):
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w']){t}\b", f"#{t}", sql)
    return sql


@pytest.fixture(scope="module")
def conn():
    from urllib.parse import quote_plus

    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _hook(c, cursor, statement, parameters, context, executemany):
        return _rewrite(statement), parameters

    with eng.connect() as c:
        c.execute(text(f"""CREATE TABLE [{MSA_T}] (sequence_id INT, RDC NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT,
            CLR NVARCHAR(20), ARTICLE_NUMBER BIGINT, SZ NVARCHAR(10), STK_QTY FLOAT, PEND_QTY FLOAT, HOLD_QTY FLOAT,
            FNL_Q FLOAT, SEG NVARCHAR(10), DIV NVARCHAR(10), SUB_DIV NVARCHAR(10), GEN_ART_DESC NVARCHAR(50), MRP FLOAT,
            RNG_SEG NVARCHAR(10), FAB NVARCHAR(10), M_VND_NM NVARCHAR(50), SSN NVARCHAR(10), ALLOC_TYPE NVARCHAR(10))"""))
        c.execute(text(f"""INSERT INTO [{MSA_T}] VALUES (:q, :r, :m, :g, :c, :a, :z, :s, :p, 0, :f, 'APP', 'D1', 'SD1',
                           'DESC', 499, 'E', 'CTN', 'VEN', 'S26', 'FRESH')"""),
                  [dict(zip(("q", "r", "m", "g", "c", "a", "z", "s", "p", "f"), x)) for x in MSA])
        c.execute(text(f"""CREATE TABLE [{SNAP_T}] (SESSION_ID NVARCHAR(40), PARK_STATUS NVARCHAR(20), sequence_id INT,
            RDC NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT, CLR NVARCHAR(20), ARTICLE_NUMBER BIGINT,
            SZ NVARCHAR(10), STK_QTY FLOAT, PEND_QTY FLOAT, HOLD_QTY FLOAT, FNL_Q FLOAT, SEG NVARCHAR(10), DIV NVARCHAR(10),
            SUB_DIV NVARCHAR(10), GEN_ART_DESC NVARCHAR(50), MRP FLOAT)"""))
        c.execute(text(f"""INSERT INTO [{SNAP_T}] VALUES ('RUN1', 'APPROVED', 4, :r, :m, :g, :c, :a, :z, :s, :p, 0, :f,
                           'APP', 'D1', 'SD1', 'DESC', 499)"""),
                  [dict(zip(("r", "m", "g", "c", "a", "z", "s", "p", "f"), x)) for x in SNAP])
        c.execute(text(f"CREATE TABLE [{SEQ_T}] (sequence_id INT, calculation_date DATETIME)"))
        c.execute(text(f"INSERT INTO [{SEQ_T}] VALUES (4, '2026-11-03 08:00'), (5, '2026-11-04 06:00')"))
        c.execute(text(f"""CREATE TABLE [{SES_T}] (SESSION_ID NVARCHAR(40), STARTED_AT DATETIME, COMPLETED_AT DATETIME,
            STATUS NVARCHAR(20), RDC_MODE NVARCHAR(10), SHIP_QTY_TOTAL FLOAT)"""))
        c.execute(text(f"""INSERT INTO [{SES_T}] VALUES
            ('OLD', '2026-11-02 10:00', '2026-11-02 12:00', 'SUCCESS', 'all', 1),
            ('RUN1', '2026-11-03 16:49', '2026-11-03 18:18', 'SUCCESS', 'all', {SHIP}),
            ('BROKEN', '2026-11-03 20:00', NULL, 'FAILED', 'all', 0)"""))
        c.execute(text(f"""CREATE TABLE [{LW_T}] (WERKS NVARCHAR(10), RDC NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT,
            CLR NVARCHAR(20), OPT_TYPE NVARCHAR(10), OPT_STATUS NVARCHAR(10), LISTED_FLAG INT, LISTED_REASON NVARCHAR(400),
            ELIG_FLAG INT, ELIG_REASON NVARCHAR(100), OPT_REQ FLOAT, OPT_REQ_ROD FLOAT, ALLOC_QTY FLOAT, HOLD_QTY FLOAT,
            MSA_FNL_Q FLOAT, MSA_FNL_Q_REM FLOAT, ALLOC_REMARKS NVARCHAR(1000), STK_TTL FLOAT, OPT_MBQ FLOAT, I_ROD FLOAT,
            VAR_COUNT INT, VAR_FNL_COUNT INT, GEN_ART_DESC NVARCHAR(50), SEG NVARCHAR(10), ALLOC_STATUS NVARCHAR(20),
            MJ_DISP_Q FLOAT DEFAULT 10)"""))
        c.execute(text(f"""INSERT INTO [{LW_T}] VALUES (:w, :r, :m, :g, :c, :ot, :os, :lf, :lr, :ef, :er, :q, :q, :al, 0,
                           :msa, :rem, :rk, 2, 6, 1, 3, 2, 'DESC', 'APP', NULL, 10)"""),
                  [dict(zip(("w", "r", "m", "g", "c", "ot", "os", "lf", "lr", "ef", "er", "q", "al", "msa", "rem", "rk"), x))
                   for x in LIST])
        # stores with no display planned for the MAJ_CAT: not listed stores (one beside listed ones, one alone)
        c.execute(text(f"""INSERT INTO [{LW_T}] VALUES
            ('S7', 'R2', 'MA', 11, 'RED', 'TBL', 'UNQ', 0, NULL, 0, 'NO_DISPLAY', 6, 6, 0, 0, 4, 2, NULL, 3, 6, 1, 3, 2, 'DESC', 'APP', NULL, 0),
            ('S1', 'R1', 'MD', 42, 'WHT', 'TBL', 'UNQ', 0, NULL, 0, 'NO_DISPLAY', 4, 4, 0, 0, 5, 5, NULL, 0, 6, 1, 1, 1, 'DESC', 'APP', NULL, 0)"""))
        # the store's status at the run (store master → listing row): S4 upcoming, S3 blank, the rest old
        c.execute(text(f"ALTER TABLE [{LW_T}] ADD ST_STATUS NVARCHAR(50) NULL"))
        c.execute(text(f"UPDATE [{LW_T}] SET ST_STATUS = CASE WERKS WHEN 'S4' THEN 'upc ' WHEN 'S3' THEN NULL ELSE 'OLD' END"))
        c.execute(text(f"""CREATE TABLE [{AW_T}] (WERKS NVARCHAR(10), RDC NVARCHAR(10), MAJ_CAT NVARCHAR(50), GEN_ART_NUMBER BIGINT,
            CLR NVARCHAR(20), VAR_ART BIGINT, SZ NVARCHAR(10), CONT FLOAT, SZ_MBQ FLOAT, SZ_STK FLOAT, SZ_REQ FLOAT,
            SHIP_QTY FLOAT, HOLD_QTY FLOAT, ALLOC_STATUS NVARCHAR(20), SKIP_REASON NVARCHAR(400), ALLOC_ROUND INT,
            FNL_Q FLOAT, FNL_Q_REM FLOAT, ALLOC_REMARKS NVARCHAR(400), PAK_SZ FLOAT, SRC_RDC NVARCHAR(10))"""))
        c.execute(text(f"""INSERT INTO [{AW_T}] VALUES (:w, :r, :m, :g, :c, :v, :z, 0.5, 2, 0, :q, :s, 0, :st, :sk, :ro,
                           :fq, :fr, :rm, 1, NULL)"""),
                  [dict(zip(("w", "r", "m", "g", "c", "v", "z", "q", "s", "st", "sk", "ro", "fq", "fr", "rm"), x)) for x in ALLOC])
        c.execute(text(f"CREATE TABLE [{PLAN_T}] (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), SZ NVARCHAR(10), CONT FLOAT)"))
        c.execute(text(f"INSERT INTO [{PLAN_T}] VALUES (:s, :m, :z, :c)"), [dict(zip(("s", "m", "z", "c"), x)) for x in PLAN])
        c.execute(text(f"CREATE TABLE [{VIEW_T}] (ARTICLE_NUMBER BIGINT, GEN_ART_NUMBER BIGINT, CLR NVARCHAR(20), SZ NVARCHAR(10), PAK_SZ FLOAT)"))
        c.execute(text(f"INSERT INTO [{VIEW_T}] VALUES (:a, :g, :c, :z, :p)"),
                  [dict(zip(("a", "g", "c", "z", "p"), x)) for x in VIEW])
        c.commit()
        yield c
    eng.dispose()               # close the session now, not whenever the garbage collector gets to it


@pytest.fixture(autouse=True)
def _temp_tables(monkeypatch, tmp_path):
    """The service finds tables / columns through INFORMATION_SCHEMA; temp tables live in tempdb.
    Report files go to the test's own folder."""
    monkeypatch.setattr(mos, "CACHE_DIR", tmp_path / "mos_cache")
    def table(c, name):
        return name if c.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"tempdb..#{name}"}).scalar() else None

    def cols(c, name):
        return {r[0].upper() for r in c.execute(text(
            "SELECT name FROM tempdb.sys.columns WHERE object_id = OBJECT_ID(:t)"), {"t": f"tempdb..#{name}"}).fetchall()}
    monkeypatch.setattr(mos, "_table", table)
    monkeypatch.setattr(mos, "_cols", cols)
    monkeypatch.setattr(mar, "enrich_stores", lambda c, rows: rows)
    monkeypatch.setattr(mar, "_table_exists", lambda c, name: bool(table(c, name)))
    mos._run_cache.update(at=0.0, runs=None, latest_src=None)
    mos._snap_cache.clear()
    mos._cache.clear()
    mos._drill_cache.clear()
    mos._os_settings.clear()
    yield


def _by(rows):
    return {(r["MAJ_CAT"], str(r["GEN_ART_NUMBER"]), r["CLR"]): r for r in rows}


def test_run_and_msa(conn):
    run = mos.resolve_run(conn)
    assert (run["SESSION_ID"], run["SOURCE"], run["POOLED"], run["LATEST"]) == ("RUN1", "WORKING", True, True)
    assert mos.msa_seq(conn)["SEQ"] == 5
    with pytest.raises(ValueError):
        mos.resolve_run(conn, "BROKEN")


def test_stock_of_the_run_by_default(conn):
    """Stock = the run's own MSA snapshot (the MSA it read), not the live MSA."""
    d = mos.report(conn)
    assert (d["stock"]["BASIS"], d["stock"]["TABLE"], d["stock"]["SEQ"]) == ("RUN", SNAP_T, 4)
    assert d["stock"]["FILTER"] == "SESSION_ID = 'RUN1'"
    rows = _by(d["rows"])
    assert set(rows) == {("MA", "11", "RED"), ("MA", "12", "BLU"), ("MB", "22", "BLK"),    # MB 21 came after the run
                         ("MD", "42", "WHT")}
    o1 = rows[("MA", "11", "RED")]
    assert (o1["STK"], o1["PEND"], o1["FREE"], o1["FREE_BY"]) == (26, 9, 17, {"R1": 13, "R2": 4})
    assert o1["PEND_NO_STK"] == 1          # pending on a row with no stock: apart, not in PEND
    assert (o1["SZ"], o1["SZ_FREE"], o1["SIZE_SET"], o1["SZ_MISSING"]) == (5, 2, "BROKEN", "L, XL, XXL")
    assert (o1["SZ_BASIS"], o1["SZ_PLAN"], o1["SZ_OFF_PLAN"]) == ("PLAN", 5, None)
    assert (o1["SZ_FREE_CONT"], o1["SZ_PLAN_CONT"]) == (60.0, 100.0)                   # free S .3 + M .3 of the CO plan
    o4 = rows[("MB", "22", "BLK")]
    assert (o4["STK"], o4["FREE"], o4["SIZE_SET"], o4["IN_MSA"]) == (7, 7, "COMPLETE", True)
    assert (o4["SZ"], o4["SZ_FREE"], o4["SZ_BASIS"]) == (1, 1, "MSA")                  # no plan for MB: its MSA sizes
    assert o4["SZ_FREE_CONT"] is None
    assert d["sources"]["LISTING"] == {"TABLE": LW_T, "FILTER": "", "NOTE": "the working table holds only this run"}


def test_no_snapshot_falls_back_to_live(conn):
    conn.execute(text(f"UPDATE [{SNAP_T}] SET SESSION_ID = 'GONE'"))
    try:
        d = mos.report(conn)
        assert d["stock"]["BASIS"] == "LIVE" and "No MSA snapshot" in d["stock"]["NOTE"]
    finally:
        conn.execute(text(f"UPDATE [{SNAP_T}] SET SESSION_ID = 'RUN1'"))


def test_rows_live_stock_and_sizes(conn):
    d = mos.report(conn, live=True)
    assert (d["stock"]["BASIS"], d["stock"]["TABLE"], d["stock"]["SEQ"], d["stock"]["FILTER"]) == ("LIVE", MSA_T, 5, "sequence_id = 5")
    rows = _by(d["rows"])
    assert set(rows) == {("MA", "11", "RED"), ("MA", "12", "BLU"), ("MB", "21", "GRN"), ("MB", "22", "BLK"),
                         ("MD", "42", "WHT")}
    o1 = rows[("MA", "11", "RED")]
    assert (o1["STK"], o1["PEND"], o1["PEND_NO_STK"], o1["FREE"]) == (22, 5, 2, 17)
    assert o1["FREE_BY"] == {"R1": 13, "R2": 4} and o1["STK_BY"] == {"R1": 18, "R2": 4}
    assert (o1["SZ"], o1["SZ_FREE"], o1["SZ_STK"], o1["SIZE_SET"], o1["SZ_MISSING"]) == (5, 2, 3, "BROKEN", "L, XL, XXL")
    assert (o1["SEG"], o1["DIV"], o1["SUB_DIV"], o1["MRP"]) == ("APP", "D1", "SD1", 499)
    o2 = rows[("MA", "12", "BLU")]                     # 5 planned + 3XL free, not planned = 6 sizes, 3 free
    assert (o2["SZ"], o2["SZ_FREE"], o2["SIZE_SET"], o2["SZ_OFF_PLAN"], o2["SZ_MISSING"]) == (6, 3, "BROKEN", "3XL", "L, XL, XXL")
    assert o2["SZ_FREE_CONT"] == 60.0                  # S + M planned; 3XL free but CONT 0 in the plan → adds 0
    assert rows[("MB", "21", "GRN")]["STATUS"] == "NOT_IN_RUN"
    o4 = rows[("MB", "22", "BLK")]
    assert (o4["IN_MSA"], o4["SIZE_SET"], o4["MSA_RUN"], o4["STATUS"]) == (False, "NO_FREE", 7, "ALL_SENT")
    assert d["rdcs"] == ["R1", "R2"]
    assert sum(r["SENT"] for r in d["rows"]) == SHIP
    assert sum(r["ALC_Q"] for r in d["rows"]) == SHIP        # ALC_Q = what the run allocated (no holds here)


def test_run_figures_and_statuses(conn):
    rows = _by(mos.report(conn)["rows"])
    o1 = rows[("MA", "11", "RED")]
    # S7 has no display for MA: not a listed store, its stock and requirement kept apart
    assert (o1["RUN_STORES"], o1["STORES"], o1["NO_DISP_STORES"], o1["NO_DISP_STK"], o1["NO_DISP_STK_STORES"]) == (5, 4, 1, 3, 1)
    assert (o1["ST_STK"], o1["ST_STK_STORES"], o1["NO_DISP_SENT"], o1["OS_TOTAL"], o1["OT_TOTAL"]) == (8, 4, 0, 4, 4)
    assert (o1["STORES"], o1["OT_TBL"], o1["OT_L"]) == (4, 3, 1)
    # listed stores by store status at the run (S7 has no display: not counted); blank → OTHER
    assert (o1["SS_OLD"], o1["SS_NEW"], o1["SS_UPC"], o1["SS_OTHER"], o1["SS_TOTAL"]) == (2, 0, 1, 1, 4)
    o7 = rows[("MD", "42", "WHT")]
    assert (o7["STATUS"], o7["STORES"], o7["RUN_STORES"], o7["REQ"], o7["REASONS"]) == ("NO_DISPLAY", 0, 1, 0, [])
    assert (o1["OS_NL"], o1["OS_UNQ"], o1["OS_L"], o1["OS_OTHER"]) == (1, 2, 1, 0)        # 'TBL' → UNQ
    assert (o1["REQ_STORES"], o1["NO_REQ_STORES"], o1["REQ"], o1["SENT"], o1["SENT_STORES"]) == (3, 1, 23, 6, 1)
    assert (o1["REQ_LEFT"], o1["LEFT_STORES"], o1["NONE_STORES"], o1["PART_STORES"], o1["IN_ALLOC"]) == (17, 3, 2, 1, 1)
    assert o1["STATUS"] == "PART_SENT"
    assert (o1["ALC_Q"], o1["NO_DISP_SHIP"], o1["SHIP"]) == (6, 0, 6)      # ALC_Q: Σ ALLOC_QTY of every store row
    # an All-RDC run pools: the pool once (the largest), left = the lowest
    assert (o1["MSA_RUN"], o1["MSA_LEFT"], o1["VAR_RUN"], o1["VAR_FNL_RUN"]) == (13, 7, 3, 2)   # left = 13 − 6 sent



def test_free_after_alloc(conn):
    """FREE is before the run allocated; FREE_AFT = FREE − ALC_Q − held for stores (every store row),
    the run's own stock only (user 2026-11-20)."""
    rows = _by(mos.report(conn)["rows"])
    o1 = rows[("MA", "11", "RED")]
    assert (o1["FREE"], o1["ALC_Q"], o1["HELD_ALL"], o1["FREE_AFT"]) == (17, 6, 0, 11)
    for r in rows.values():
        assert r["FREE_AFT"] == max(r["FREE"] - r["ALC_Q"] - r["HELD_ALL"], 0)
    o4 = rows[("MB", "22", "BLK")]
    assert (o4["FREE"], o4["ALC_Q"], o4["FREE_AFT"]) == (7, 3, 4)
    # a warehouse hold reserves pieces: a listed store's hold and a no-display store's hold both come off
    conn.execute(text(f"""UPDATE L SET HOLD_QTY = 2 FROM (SELECT TOP (1) * FROM [{LW_T}]
                          WHERE MAJ_CAT = 'MA' AND GEN_ART_NUMBER = 11 AND MJ_DISP_Q > 0 ORDER BY WERKS) L"""))
    conn.execute(text(f"UPDATE [{LW_T}] SET HOLD_QTY = 1 WHERE WERKS = 'S7' AND MAJ_CAT = 'MA'"))
    try:
        mos._cache.clear()                                       # a refresh within 5 s gives the same copy
        o1 = _by(mos.report(conn, refresh=True)["rows"])[("MA", "11", "RED")]
        assert (o1["HOLD_RUN"], o1["NO_DISP_SENT"], o1["NO_DISP_SHIP"]) == (2, 1, 0)
        assert (o1["FREE"], o1["ALC_Q"], o1["HELD_ALL"], o1["FREE_AFT"]) == (17, 6, 3, 8)
    finally:
        conn.execute(text(f"UPDATE [{LW_T}] SET HOLD_QTY = 0"))
    # live stock: the latest MSA's pending already takes off an approved run — no "after"
    live = mos.report(conn, live=True, refresh=True)["rows"]
    assert live and all(r["FREE_AFT"] is None for r in live)

def test_store_figures_by_store_status(conn):
    """The page's Store status pick: every store figure kept per bucket (SSP) adds up to the row;
    an option whose store rows are all in one bucket carries just SSB; the reasons per bucket (SSR)."""
    d = mos.report(conn)
    F = d["ss_fields"]
    assert F == list(mos.SS_FIELDS)
    rows = _by(d["rows"])
    o1 = rows[("MA", "11", "RED")]
    P = {b: dict(zip(F, v)) for b, v in o1["SSP"].items()}
    assert set(P) == {"OLD", "UPC", "OTHER"} and "SSB" not in o1
    # OLD = S1 + S2 listed and S7 with no display; UPC = S4; OTHER = S3 (blank)
    assert (P["OLD"]["RUN_STORES"], P["OLD"]["STORES"], P["OLD"]["NO_DISP_STORES"], P["OLD"]["REQ"], P["OLD"]["SHIP"],
            P["OLD"]["REQ_LEFT"]) == (3, 2, 1, 18, 6, 12)
    assert (P["UPC"]["RUN_STORES"], P["UPC"]["STORES"], P["UPC"]["REQ"], P["UPC"]["OS_L"]) == (1, 1, 0, 1)
    assert (P["OTHER"]["STORES"], P["OTHER"]["REQ"], P["OTHER"]["REQ_LEFT"], P["OTHER"]["OS_UNQ"]) == (1, 5, 5, 1)
    R = {b: sorted(map(tuple, v)) for b, v in o1["SSR"].items()}
    assert R == {"OLD": [("R06_PRI_100 + R09_HEADROOM_TRIVIAL", "LISTING", 1, 8), ("R07_SIZE_RATIO_LIVE", "ALLOC", 1, 4)],
                 "OTHER": [("TBL_SIZE_LT_60", "LISTING", 1, 5)]}
    # one bucket only: SSB, no parts (MB 22 and MD 42 have only S1, OLD)
    assert (rows[("MB", "22", "BLK")]["SSB"], rows[("MD", "42", "WHT")]["SSB"]) == ("OLD", "OLD")
    assert "SSP" not in rows[("MB", "22", "BLK")]
    for r in d["rows"]:                       # the parts add up to the row, every figure and every reason
        if "SSP" not in r:
            continue
        for i, f in enumerate(F):
            assert sum(v[i] for v in r["SSP"].values()) == r[f], (r["GEN_ART_NUMBER"], f)
        for b in mos.SS_BUCKETS:
            assert r[f"SS_{b}"] == (dict(zip(F, r["SSP"][b]))["STORES"] if b in r["SSP"] else 0)
        got = {}
        for v in (r.get("SSR") or {}).values():
            for c, s, n, q in v:
                got[(c, s)] = (got.get((c, s), (0, 0))[0] + n, got.get((c, s), (0, 0))[1] + q)
        assert got == {(x["CODE"], x["STAGE"]): (x["STORES"], x["QTY"]) for x in r["REASONS"]}


def test_reasons_every_kind(conn):
    rows = _by(mos.report(conn)["rows"])
    o1 = rows[("MA", "11", "RED")]
    assert [(x["CODE"], x["STAGE"], x["STORES"], x["QTY"]) for x in o1["REASONS"]] == [
        ("R06_PRI_100 + R09_HEADROOM_TRIVIAL", "LISTING", 1, 8),
        ("TBL_SIZE_LT_60", "LISTING", 1, 5),
        ("R07_SIZE_RATIO_LIVE", "ALLOC", 1, 4)]                 # the allocator rule with most unmet; listing left = 10 − 6
    assert o1["WHY"] == "R06_PRI_100 + R09_HEADROOM_TRIVIAL"
    o2 = rows[("MA", "12", "BLU")]
    got = {x["CODE"]: (x["STAGE"], x["STORES"], x["QTY"]) for x in o2["REASONS"]}
    assert got == {
        "SKIP_STORE_BROKEN": ("ALLOC", 1, 4),                  # only on the listing row's ALLOC_REMARKS
        "OPT_TARGET_MET": ("RUN", 1, 4),                       # every size sent its target, listing asked 9
        "SKIP_MJ_EXHAUSTED": ("ALLOC", 1, 4),                  # later round, on an ALLOCATED row
        "SEC_CAP_PRE_MJ_M_YARN_02": ("ALLOC", 1, 3),           # 'SKIPPED by sec-cap | grid=…' remark
        "SZ_SHARE_ROUNDED": ("ALLOC", 1, 2),                   # SZ_REQ 0: no unmet, still the code
        "NO_REASON": ("ALLOC", 1, 1),                          # short with no rule
    }
    assert o2["WHY"] == "OPT_TARGET_MET"                       # ties: most stores, then by code
    assert "NO_DISPLAY" not in {x["CODE"] for x in o1["REASONS"]}                # S7 is not a listed store
    for r in rows.values():                                    # reasons add up to the requirement left
        assert sum(x["QTY"] for x in r["REASONS"]) == r["REQ_LEFT"]
        assert sum(x["STORES"] for x in r["REASONS"]) == r["LEFT_STORES"]


def test_own_rdc_run_counts_each_rdc(conn):
    conn.execute(text(f"UPDATE [{SES_T}] SET RDC_MODE = 'own' WHERE SESSION_ID = 'RUN1'"))
    try:
        o1 = _by(mos.report(conn)["rows"])[("MA", "11", "RED")]
        assert (o1["MSA_RUN"], o1["MSA_LEFT"]) == (17, 11)    # R1 13 + R2 4; left 17 − 6 sent
    finally:
        conn.execute(text(f"UPDATE [{SES_T}] SET RDC_MODE = 'all' WHERE SESSION_ID = 'RUN1'"))


def test_report_is_cached_and_refreshed(conn, monkeypatch):
    calls = []
    real = mos.compute
    monkeypatch.setattr(mos, "compute", lambda c, r, s: calls.append(1) or real(c, r, s))
    a = mos.report(conn)
    b = mos.report(conn)
    assert a is b and len(calls) == 1
    mos.report(conn, refresh=True)
    assert len(calls) == 1                                    # a refresh within 5 s of the read is the read
    a["_at"] -= 10
    mos.report(conn, refresh=True)
    assert len(calls) == 2


def _files(timeout: float = 5.0):
    """The report files once the background save has written them."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        fs = list(mos.CACHE_DIR.glob("*.json.gz")) if mos.CACHE_DIR.exists() else []
        if fs:
            return fs
        time.sleep(0.05)
    return []


def test_report_file_answers_a_restart(conn, monkeypatch):
    calls = []
    real = mos.compute
    monkeypatch.setattr(mos, "compute", lambda c, r, s: calls.append(1) or real(c, r, s))
    a = mos.report(conn)
    assert len(calls) == 1 and len(_files()) == 1
    mos._cache.clear()                                        # a restarted server: memory gone, the file kept
    b = mos.report(conn)
    assert len(calls) == 1                                    # answered from the file, not read again
    assert b["rows"] == a["rows"] and b["rdcs"] == a["rdcs"] and b["computed_at"] == a["computed_at"]
    assert not b.get("stale") and mos.report(conn) is b      # kept in memory again

    # an old file is served at once and read again in the background
    bg = []
    monkeypatch.setattr(mos, "_refresh_bg", lambda run, src, key: bg.append(key))
    mos._cache.clear()
    monkeypatch.setattr(mos, "TTL", 0)
    c = mos.report(conn)
    assert c["stale"] and len(bg) == 1 and len(calls) == 1

    # a file that can't be read costs a read, nothing else
    monkeypatch.setattr(mos, "TTL", 1800)
    _files()[0].write_bytes(b"not gzip")
    mos._cache.clear()
    assert mos.report(conn)["rows"] == a["rows"] and len(calls) == 2


def test_file_of_another_key_is_not_used(conn):
    mos.report(conn)
    f = _files()[0]
    run = mos.resolve_run(conn)
    other = mos._key(run, {**mos.stock_source(conn, run), "SEQ": 999})
    f.rename(mos._disk_path(other))                           # a file under the wrong name
    assert mos._disk_load(other) is None


def test_file_of_an_older_row_layout_is_not_used(conn, monkeypatch):
    """A report file kept before the rows gained a field (e.g. SZ_FREE_CONT) is not served after
    the upgrade: ROWS_V is part of the file name."""
    mos.report(conn)
    assert len(_files()) == 1                                 # the background save has written it
    run = mos.resolve_run(conn)
    key = mos._key(run, mos.stock_source(conn, run))
    assert mos._disk_load(key) is not None
    monkeypatch.setattr(mos, "ROWS_V", mos.ROWS_V + 1)
    assert mos._disk_load(key) is None


def test_reads_run_side_by_side_on_a_pooled_engine(conn):
    from urllib.parse import quote_plus

    from sqlalchemy import create_engine
    jobs = {"a": ("SELECT 1 AS x", {}), "b": ("SELECT :v AS x", {"v": 2})}
    got, side = mos._fetch(conn, jobs)                        # one pinned connection (tests): one after another
    assert not side and got["a"][0] == [{"x": 1}] and got["b"][0] == [{"x": 2}]
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN))     # pooled, as in the app
    try:
        with eng.connect() as c:
            got, side = mos._fetch(c, jobs)
        assert side and got["a"][0] == [{"x": 1}] and got["b"][0] == [{"x": 2}]
    finally:
        eng.dispose()


def test_warmer_reads_a_new_run_once(conn, monkeypatch):
    calls = []
    real = mos.compute
    monkeypatch.setattr(mos, "compute", lambda c, r, s: calls.append(1) or real(c, r, s))
    w = mos.Warmer()
    assert w.check(conn) == "RUN1" and len(calls) == 1
    assert w.check(conn) is None and len(calls) == 1          # nothing new since
    assert mos.report(conn)["run"]["SESSION_ID"] == "RUN1" and len(calls) == 1   # the viewer gets it ready


def test_stores_drill(conn):
    d = mos.stores(conn, "MA", "12", "BLU")
    why = {r["WERKS"]: (r["WHY"], r["WHY_STAGE"]) for r in d["rows"]}
    assert why == {"S1": ("SKIP_STORE_BROKEN", "ALLOC"), "S2": ("OPT_TARGET_MET", "RUN"), "S3": ("SKIP_MJ_EXHAUSTED", "ALLOC"),
                   "S4": ("SEC_CAP_PRE_MJ_M_YARN_02", "ALLOC"), "S5": ("SZ_SHARE_ROUNDED", "ALLOC"), "S6": ("NO_REASON", "ALLOC")}
    s2 = next(r for r in d["rows"] if r["WERKS"] == "S2")
    assert (s2["REQ"], s2["SENT"], s2["REQ_LEFT"], s2["OPT_STATUS"]) == (9, 5, 4, "RL")
    o1 = {r["WERKS"]: r for r in mos.stores(conn, "MA", "11", "RED")["rows"]}
    assert (o1["S4"]["WHY"], o1["S3"]["OPT_STATUS"]) == ("OPT_COVERED", "UNQ")
    assert (o1["S7"]["DISPLAY"], o1["S7"]["WHY"], o1["S1"]["DISPLAY"]) == (False, "NO_DISPLAY", True)
    assert (o1["S1"]["ST_STATUS"], o1["S4"]["ST_STATUS"], o1["S3"]["ST_STATUS"]) == ("OLD", "UPC", None)   # trimmed, upper case
    assert o1["S1"]["ALLOC_CODES"] == [{"CODE": "R07_SIZE_RATIO_LIVE", "QTY": 3}, {"CODE": "NO_POOL_MSA", "QTY": 1}]
    assert mos.stores(conn, "MB", "22", "BLK")["rows"][0]["WHY"] == "OPT_SENT"
    only = mos.stores(conn, "MA", "12", "BLU", allow=lambda w: w in ("S1", "S2"))["rows"]
    assert {r["WERKS"] for r in only} == {"S1", "S2"}


def test_sizes_drill(conn):
    d = mos.sizes(conn, "MA", "11", "RED")
    by = {x["SZ"]: x for x in d["sizes"]}
    assert list(by) == ["S", "M", "L", "XL", "XXL"]                       # master's XL, planned XXL, in wearing order
    s, m, l_, xl = by["S"], by["M"], by["L"], by["XL"]
    assert (s["PLAN"], xl["PLAN"], by["XXL"]["VAR_ART"], by["XXL"]["CODE"]) == (0.3, 0.1, None, "SZ_PLAN_NO_ART")
    assert d["stock"]["BASIS"] == "RUN"
    assert (s["STK"], s["PEND"], s["FREE"], s["FREE_BY"], s["POOL"], s["END"]) == (18, 6, 12, {"R1": 8, "R2": 4}, 12, 7)
    live = {x["SZ"]: x for x in mos.sizes(conn, "MA", "11", "RED", live=True)["sizes"]}
    assert (live["S"]["STK"], live["S"]["PEND"], live["S"]["FREE"]) == (14, 2, 12)
    assert (live["M"]["STK"], live["M"]["PEND"], live["M"]["PEND_NO_STK"]) == (5, 0, 2)
    assert (m["PEND"], m["PEND_NO_STK"]) == (0, 1)
    assert (s["REQ"], s["SENT"], s["HELD"], s["CODE"]) == (5, 5, 0, "SENT")
    assert (m["REQ"], m["SENT"], m["HELD"], m["HELD_STORES"], m["CODE"]) == (4, 1, 3, 1, "R07_SIZE_RATIO_LIVE")
    assert (l_["FREE"], l_["HELD"], l_["CODE"]) == (0, 1, "NO_POOL_MSA")   # round 1, pool 0: really ran out
    assert (xl["CODE"], xl["PAK_SZ"]) == ("NO_STOCK_SIZE", 1)
    one = mos.sizes(conn, "MA", "11", "RED", st_cd="S2")
    assert one["store_sizes"] == [] and {x["CODE"] for x in one["sizes"] if x["SZ"] not in ("XL", "XXL")} == {"SZ_NO_STORE_ROW"}
    s1 = mos.sizes(conn, "MA", "11", "RED", st_cd="s1")["store_sizes"]
    assert [(x["SZ"], x["REQ"], x["SHIP"], x["HELD"], x["CODE"]) for x in s1] == [
        ("S", 5, 5, 0, "SENT"), ("M", 4, 1, 3, "R07_SIZE_RATIO_LIVE"), ("L", 1, 0, 1, "NO_POOL_MSA")]
    assert d["plan_src"] == "CO"


def test_sizes_drill_store_plan(conn):
    """One store picked: CONT % PLAN is that store's own plan, as the allocator uses it — its rows when
    its real sizes sum > 0 (a size missing = not planned), else CO (user 2026-11-18)."""
    conn.execute(text(f"INSERT INTO [{PLAN_T}] VALUES ('S2', 'MA', 'S', 0.5), ('S2', 'MA', 'M', 0.5), (' s3 ', 'MA', 'A', 0.9)"))
    try:
        s2 = mos.sizes(conn, "MA", "11", "RED", st_cd="S2")
        by = {x["SZ"]: x for x in s2["sizes"]}
        assert s2["plan_src"] == "ST" and list(by) == ["S", "M", "L", "XL"]       # no XXL: not in S2's plan
        assert (by["S"]["PLAN"], by["M"]["PLAN"], by["L"]["PLAN"], by["XL"]["PLAN"]) == (0.5, 0.5, None, None)
        s3 = mos.sizes(conn, "MA", "11", "RED", st_cd="S3")                        # only A in its plan → CO
        assert s3["plan_src"] == "CO" and {x["SZ"]: x["PLAN"] for x in s3["sizes"]}["S"] == 0.3
        s1 = mos.sizes(conn, "MA", "11", "RED", st_cd="S1")                        # its plan: 4XL only
        b1 = {x["SZ"]: x for x in s1["sizes"]}
        assert s1["plan_src"] == "ST" and b1["S"]["PLAN"] is None
        assert (b1["4XL"]["PLAN"], b1["4XL"]["CODE"], b1["4XL"]["VAR_ART"]) == (0.4, "SZ_PLAN_NO_ART", None)
    finally:
        conn.execute(text(f"DELETE FROM [{PLAN_T}] WHERE LTRIM(RTRIM(ST_CD)) IN ('S2', 's3')"))



# OPT_TYPE, ALLOC_QTY, STK_TTL, ACS_D, OPT_STATUS (stamped) → status the report gives (thr 0.6, ACS_D 18 when none)
OS_CASES = [
    ("L", 5, 0, 10, None, "L"), ("MIX", 0, 0, 10, None, "MIX"),
    ("RL", 0, 20, 10, None, "WRL"), ("TBL", 0, 20, 10, None, "UNQ"),            # nothing sent this run
    ("TBL", 2, 1, 10, None, "MIX"), ("TBC", 0, 1, 10, None, "MIX"),             # 3 / 1 < 6: under the display
    ("TBL", 5, 2, 10, None, "NL"), ("TBC", 4, 3, 10, None, "RL"), ("RL", 3, 5, 10, None, "RL"),
    (None, 2, 9, 10, None, "RL"), (None, 0, 9, 10, None, "L"),                  # covered leftovers
    ("TBL", 5, 2, 0, None, "MIX"), ("TBL", 5, 2, None, None, "MIX"),            # no ACS_D → 18: 7 < 10.8
    (" tbl ", 5, 2, 10, None, "NL"),
    ("TBL", 0, 0, 10, "NL", "NL"), ("TBL", 0, 0, 10, " tbl", "UNQ"),          # the listing's stamp wins ('TBL' = UNQ)
    ("RL", 3, 5, 10, "XX", "RL"),                                               # a stamp not known → worked out
]


def test_opt_status_rule(conn):
    """OPT_STATUS after allocation: the listing's stamp, else worked out by the listing's own rule
    (Part 8.5) — kept runs have none, Part 8.5 stamps after Part 8.4 keeps the rows."""
    conn.execute(text("""CREATE TABLE #OSC (N INT, OPT_TYPE NVARCHAR(10), ALLOC_QTY FLOAT, STK_TTL FLOAT, ACS_D FLOAT,
                         OPT_STATUS NVARCHAR(10))"""))
    try:
        conn.execute(text("INSERT INTO #OSC VALUES (:n, :t, :a, :s, :d, :o)"),
                     [dict(zip(("n", "t", "a", "s", "d", "o"), (i, *x[:5]))) for i, x in enumerate(OS_CASES)])
        full = {"OPT_TYPE", "ALLOC_QTY", "STK_TTL", "ACS_D", "OPT_STATUS"}

        def got(lcols, *a):
            return [r[0] for r in conn.execute(text(f"SELECT {mos.opt_status_expr(lcols, *a)} FROM #OSC L ORDER BY N")).fetchall()]
        assert got(full) == [x[5] for x in OS_CASES]
        # the run's own threshold / default ACS_D: 0.25 × 10 = 2.5 → 3 is covered (NL), not MIX; no ACS_D → 0.25 × 4
        assert got(full, 0.25, 4.0)[4] == "NL" and got(full, 0.25, 4.0)[11] == "NL"
        # a snapshot without ACS_D: every row against the default; without OPT_STATUS: only the rule
        assert got(full - {"ACS_D"})[6] == "MIX"                                       # 7 < 0.6 × 18
        assert got(full - {"OPT_STATUS"})[14] == "UNQ"
        assert set(got({"OPT_STATUS"})) <= {None, "NL", "UNQ"}                          # no OPT_TYPE: the stamp only
    finally:
        conn.execute(text("DROP TABLE #OSC"))


def test_opt_status_worked_out_when_the_run_kept_none(conn):
    """A kept run's rows carry no OPT_STATUS: the stores by status after allocation come from the rule."""
    keep = conn.execute(text(f"SELECT WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR, OPT_STATUS FROM [{LW_T}]")).fetchall()
    conn.execute(text(f"UPDATE [{LW_T}] SET OPT_STATUS = NULL"))
    try:
        d = mos.report(conn)
        assert (d["os_rule"]["THR"], d["os_rule"]["ACS"]) == (0.6, 18.0)
        rows = _by(d["rows"])
        o1, o2 = rows[("MA", "11", "RED")], rows[("MA", "12", "BLU")]
        # STK_TTL 2 everywhere, no ACS_D → g = 0.6 × 18 = 10.8; S7 (no display) is not counted
        assert (o1["OS_NL"], o1["OS_MIX"], o1["OS_UNQ"], o1["OS_L"], o1["OS_OTHER"]) == (0, 1, 2, 1, 0)
        assert (o2["OS_MIX"], o2["OS_UNQ"], o2["OS_WRL"], o2["OS_RL"], o2["OS_OTHER"]) == (3, 2, 1, 0, 0)
        by = {r["WERKS"]: r["OPT_STATUS"] for r in mos.stores(conn, "MA", "12", "BLU")["rows"]}
        assert by == {"S1": "MIX", "S2": "MIX", "S3": "MIX", "S4": "UNQ", "S5": "UNQ", "S6": "WRL"}
        assert mos.stores(conn, "MA", "12", "BLU")["os_rule"]["THR"] == 0.6
    finally:
        conn.execute(text(f"""UPDATE [{LW_T}] SET OPT_STATUS = :o
                              WHERE WERKS = :w AND MAJ_CAT = :m AND GEN_ART_NUMBER = :g AND CLR = :c"""),
                     [{"w": w, "m": m, "g": g, "c": c, "o": o} for w, m, g, c, o in keep])


def test_run_os_settings(conn):
    """The threshold the run listed with (its request), else the listing defaults."""
    assert mos.run_os_settings(conn, "RUN1") == (0.6, 18.0)                    # no REQUEST_JSON column
    mos._os_settings.clear()
    conn.execute(text(f"ALTER TABLE [{SES_T}] ADD REQUEST_JSON NVARCHAR(MAX) NULL"))
    try:
        conn.execute(text(f"""UPDATE [{SES_T}] SET REQUEST_JSON = N'{{"stock_threshold_pct": 0.5, "default_acs_d": 12}}'
                              WHERE SESSION_ID = 'RUN1'"""))
        assert mos.run_os_settings(conn, "RUN1") == (0.5, 12.0)
        assert mos.run_os_settings(conn, "OLD") == (0.6, 18.0)                 # no request kept
    finally:
        conn.execute(text(f"ALTER TABLE [{SES_T}] DROP COLUMN REQUEST_JSON"))
        mos._os_settings.clear()

def test_history_run_falls_back(conn, monkeypatch):
    """When the working tables no longer hold the latest run, it is read by SESSION_ID (here: gone)."""
    monkeypatch.setattr(mos, "ALLOC_WORK", "NO_SUCH_TABLE")
    monkeypatch.setattr(mar, "resolve_sources", lambda c, sid: mar.Sources(batch_id=sid))
    with pytest.raises(ValueError, match="no longer kept"):
        mos.resolve_run(conn, refresh=True)
