"""
Slot counter run side (option slot plan Phase 3) on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 18 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_slot_counter_run_sqlserver.py -v

Session #temp tables only — nothing persists: the count opens its connections through
the engine, so the test hands it one shared connection (_OneConn), and the slot tables
are renamed #ZT_SLOT_WALL / #ZT_SLOT_LINE (+ _PARKED / _HISTORY) for the test. Checks, on the blueprint's HN42 YBW_PYJAMA wall:
  * before allocation: SLOT_STAGE LISTING, MIX 2, L 6, free 4 — and no line table;
  * after allocation: every wall figure equals the pure count (slot_counter.count_wall),
    one line per slot (12 + 0 NO_SLOT), SLOT_* written on the designs that reach a step
    (unsent TBL untouched), MIX line tagged;
  * write=False (the board's Check) gives the same figures and writes nothing;
  * a TBL not sent is not read; a wall without a plan is not counted;
  * park → approve → revert → reject → purge of the slot tables; Off drops them.
"""
from __future__ import annotations

import os
import sys
import urllib.parse
from contextlib import contextmanager

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import slot_counter as SC  # noqa: E402
from app.services import slot_counter_run as R  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

WORK = "#ZT_SLOT_WORKING"
# (GEN_ART, CLR, OPT_TYPE, STK, I_ROD, ALLOC_QTY, ALLOC_SEQ, OPT_STATUS)
HN42 = [
    (0, "MIX", "MIX", 28, None, None, None, None),
    (1131101238, "A_MIX", "RL", 55, 2, 0, None, "WRL"),
    (1130153302, "BIS_BEG", "L", 15, 1, 0, None, "L"),
    (1130153259, "JET_BLK", "RL", 11, 1, 0, None, "WRL"),
    (1131100786, "MCH_BRWN", "L", 8, 1, 0, None, "L"),
    (1131100572, "CML", "L", 8, 1, 0, None, "L"),
    (1131096824, "ECRU", "TBC", 2, 1, 10, 5, "RL"),
    (1131093200, "ASH_GRY", "TBC", 1, 1, 0, None, "MIX"),
    (1131093406, "ECRU", "TBC", 2, 1, 0, None, "MIX"),
    (1131096867, "NTRL_BEG", "TBC", 3, 1, 0, None, "MIX"),
    (1131104032, "A_MIX", "TBL", 0, 2, 23, 9, "NL"),
    (1131104033, "A_MIX", "TBL", 0, 1, 0, None, "UNQ"),
    (1131104089, "A_MIX", "TBL", 0, 1, 0, None, "UNQ"),
    (1131104092, "A_MIX", "TBL", 0, 1, 0, None, "UNQ"),
    (1131101162, "NTRL_BEG", "TBL", 0, 1, 0, None, "UNQ"),
    (1131103961, "NAV_BLU", "TBL", 0, 1, 0, None, "UNQ"),
]


class _OneConn:
    """Engine stand-in: every connect() hands out the one session connection (#temp tables live per session)."""

    def __init__(self, conn):
        self.c = conn

    @contextmanager
    def connect(self):
        yield self.c


@pytest.fixture(scope="module")
def eng():
    from sqlalchemy import create_engine
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN), fast_executemany=True)
    saved = (R.WALL_TABLE, R.LINE_TABLE, R.SLOT_TABLES)
    R.WALL_TABLE, R.LINE_TABLE = "#ZT_SLOT_WALL", "#ZT_SLOT_LINE"
    R.SLOT_TABLES = tuple((t, f"{t}_PARKED", f"{t}_HISTORY") for t in (R.WALL_TABLE, R.LINE_TABLE))
    with e.connect() as c:
        c.exec_driver_sql(f"""CREATE TABLE [{WORK}] (
            [WERKS] NVARCHAR(100), [MAJ_CAT] NVARCHAR(200), [GEN_ART_NUMBER] BIGINT, [CLR] NVARCHAR(200),
            [OPT_TYPE] NVARCHAR(20), [STK_TTL] FLOAT, [I_ROD] FLOAT, [ACS_D] FLOAT, [MJ_OPT_CNT] FLOAT,
            [MJ_MBQ] FLOAT, [MJ_STK_TTL_ORIG] FLOAT, [MJ_REQ] FLOAT, [MJ_DISP_Q] FLOAT, [RNG_SEG] NVARCHAR(400),
            [MIX_F] FLOAT, [ALLOC_QTY] FLOAT, [ALLOC_SEQ] INT, [OPT_STATUS] NVARCHAR(20))""")
        rows = [("HN42", "YBW_PYJAMA", g, clr, ot, stk, irod, 12, 12, 166, 134, 32, 144, None,
                 1.2 if ot == "MIX" else None, q, seq, st) for g, clr, ot, stk, irod, q, seq, st in HN42]
        # a wall without a plan: never counted
        rows.append(("HN42", "NO_PLAN_CAT", 99, "X", "L", 30, 1, 12, None, 10, 5, 5, 0, None, None, 0, None, "L"))
        c.exec_driver_sql(f"INSERT INTO [{WORK}] VALUES ({','.join('?' * 18)})", rows)
        c.commit()
        yield _OneConn(c)
    e.dispose()                                                   # session ends: every #temp table goes with it
    R.WALL_TABLE, R.LINE_TABLE, R.SLOT_TABLES = saved


def _run(conn, sql, params=None):
    from sqlalchemy import text
    conn.execute(text(sql), params or {})
    conn.commit()


def _rows(e, sql):
    from sqlalchemy import text
    with e.connect() as c:
        res = c.execute(text(sql))
        cols = list(res.keys())
        return [dict(zip(cols, r)) for r in res.fetchall()]


def _gone(e, t):
    return not _rows(e, f"SELECT OBJECT_ID('tempdb..{t}','U') AS X")[0]["X"]


def _pure():
    d = [SC.Design(g, clr, ot, stk=stk, sent=q or 0, i_rod=irod, seq=seq, opt_status=st, bag="")
         for g, clr, ot, stk, irod, q, seq, st in HN42]
    return SC.count_wall(SC.Wall("HN42", "YBW_PYJAMA", plan=12, acs=12, need=32), d, SC.Settings())


def test_listing_stage(eng):
    st = R.count(eng, _run, WORK, SC.Settings(), after_alloc=False, mix_mode="st_maj_rng", stage="LISTING",
                 session_id="S1")
    assert st["walls"] == 1 and st["walls_no_plan"] == 1
    w = _rows(eng, "SELECT * FROM #ZT_SLOT_WALL")
    assert len(w) == 1
    w = w[0]
    assert (w["SLOT_STAGE"], w["MJ_SLOT_PLAN"], w["MJ_SLOT_MIX1"], w["MJ_SLOT_L"], w["MJ_SLOT_ROOM1"]) == ("LISTING", 12, 2, 6, 4)
    assert w["SESSION_ID"] == "S1" and w["MIX_MODE"] == "st_maj_rng"
    assert _gone(eng, "#ZT_SLOT_LINE")


def test_final_count_matches_pure_count(eng):
    st = R.count(eng, _run, WORK, SC.Settings(), after_alloc=True, mix_mode="st_maj_rng", stage="END", session_id="S1")
    pure = _pure()
    w = _rows(eng, "SELECT * FROM #ZT_SLOT_WALL")[0]
    for k, v in pure["wall"].items():
        assert (w[k] == v) or (isinstance(v, float) and abs(w[k] - v) < 1e-9), (k, w[k], v)
    assert w["SLOT_STAGE"] == "END"
    lines = _rows(eng, "SELECT * FROM #ZT_SLOT_LINE ORDER BY SLOT_NO")
    assert len(lines) == len(pure["lines"]) == 12 == st["lines"]
    assert [ln["SLOT_TAG"] for ln in lines][:2] == ["MIX", "MIX"]
    assert lines[-1]["SLOT_TAG"] == "OPEN" and lines[-1]["SLOT_NOTE"] == "NEED_USED"
    d = {(r["GEN_ART_NUMBER"], r["CLR"]): r for r in _rows(eng, f"SELECT * FROM [{WORK}] WHERE MAJ_CAT = 'YBW_PYJAMA'")}
    assert d[(1131096824, "ECRU")]["SLOT_TAG"] == "RL" and d[(1131096824, "ECRU")]["SLOT_NO_FIRST"] == 9
    nl = d[(1131104032, "A_MIX")]
    assert (nl["SLOT_TAG"], nl["SLOT_STEP"], nl["SLOT_NO_FIRST"], nl["SLOT_NO_LAST"], nl["SLOT_HOOKS"]) == ("NL", "4 TBL", 10, 11, 2)
    assert d[(0, "MIX")]["SLOT_TAG"] == "MIX"
    assert d[(1131104033, "A_MIX")]["SLOT_TAG"] is None          # unsent TBL: not read, not written
    assert d[(1131093200, "ASH_GRY")]["SLOT_TAG"] == "MIX"        # TBC below display → its OPT_STATUS
    assert _rows(eng, f"SELECT SLOT_TAG FROM [{WORK}] WHERE MAJ_CAT = 'NO_PLAN_CAT'")[0]["SLOT_TAG"] is None


def test_dry_count_writes_nothing(eng):
    before = _rows(eng, "SELECT COUNT(*) AS N, MAX(COUNTED_AT) AS AT FROM #ZT_SLOT_WALL")[0]
    st = R.count(eng, None, WORK, SC.Settings(), after_alloc=True, mix_mode="st_maj_rng", write=False)
    assert len(st["wall_rows"]) == 1
    stored = _rows(eng, "SELECT * FROM #ZT_SLOT_WALL")[0]
    for k in ("MJ_SLOT_MIX1", "MJ_SLOT_L", "MJ_SLOT_ROOM1", "MJ_SLOT_TBC", "MJ_SLOT_NL", "MJ_SLOT_OPEN", "MJ_SLOT_OPEN_WHY"):
        assert st["wall_rows"][0][k] == stored[k]
    assert _rows(eng, "SELECT COUNT(*) AS N, MAX(COUNTED_AT) AS AT FROM #ZT_SLOT_WALL")[0] == before


def test_history_lifecycle(eng):
    assert R.history_action("park", "S1", engine=eng) == {"#ZT_SLOT_WALL": 1, "#ZT_SLOT_LINE": 12}
    assert R.history_action("park", "S1", engine=eng) == {"#ZT_SLOT_WALL": 1, "#ZT_SLOT_LINE": 12}   # again: no duplicates
    assert _rows(eng, "SELECT COUNT(*) AS N FROM #ZT_SLOT_LINE_PARKED")[0]["N"] == 12
    assert R.history_action("approve", "S1", "tester", engine=eng) == {"#ZT_SLOT_WALL": 1, "#ZT_SLOT_LINE": 12}
    assert _rows(eng, "SELECT COUNT(*) AS N FROM #ZT_SLOT_LINE_PARKED")[0]["N"] == 0
    h = _rows(eng, "SELECT * FROM #ZT_SLOT_WALL_HISTORY")
    assert len(h) == 1 and h[0]["APPROVED_BY"] == "tester" and h[0]["MJ_SLOT_PLAN"] == 12
    assert R.history_action("approve", "S1", "again", engine=eng)["#ZT_SLOT_WALL"] == 0           # nothing parked
    assert R.history_action("revert", "S1", engine=eng) == {"#ZT_SLOT_WALL": 1, "#ZT_SLOT_LINE": 12}
    assert _rows(eng, "SELECT COUNT(*) AS N FROM #ZT_SLOT_WALL_HISTORY")[0]["N"] == 0
    assert R.history_action("reject", "S1", engine=eng) == {"#ZT_SLOT_WALL": 1, "#ZT_SLOT_LINE": 12}
    assert _rows(eng, "SELECT COUNT(*) AS N FROM #ZT_SLOT_LINE_PARKED")[0]["N"] == 0
    R.history_action("park", "S2", engine=eng)
    with eng.connect() as c:
        _run(c, "UPDATE #ZT_SLOT_WALL_PARKED SET PARKED_AT = DATEADD(day, -20, SYSDATETIME())")
    assert R.history_action("purge", engine=eng, parked_days=14)["#ZT_SLOT_WALL"] == 1
    assert R.history_action("purge", engine=eng, parked_days=14)["#ZT_SLOT_LINE"] == 0        # lines still fresh


def test_off_drops_current_tables(eng):
    with eng.connect() as c:
        R.drop_tables(c, _run)
        R.drop_tables(c, _run)                                    # no-op when absent
    assert _gone(eng, "#ZT_SLOT_WALL")
    assert R.history_action("park", "S3", engine=eng) == {}      # nothing to park


# ── open-slot fill (point 6): the walls the engine reads, and the board's FILL count ──
def test_fill_load_walls_reads_every_tbl(eng):
    from app.services import slot_fill as SF
    with eng.connect() as c:
        w = SF.load_walls(c, WORK, "YBW_PYJAMA", SF.norm_settings(True))
    ch = w["chunk"]
    assert list(ch["walls"]) == [("HN42", "YBW_PYJAMA")]
    tbl = [r for r in ch["drows"] if r[ch["dcols"].index("OPT_TYPE")] == "TBL"]
    assert len(tbl) == 6                                          # sent or not: every TBL
    assert "ALLOC_QTY" not in ch["dcols"] and "SLOT_FILL" not in ch["dcols"]   # the pass brings its own sent
    assert len(ch["drows"]) == len(HN42)


def test_fill_slots_are_counted_on_the_board(eng):
    t = "#ZT_FILL_WORKING"
    with eng.connect() as c:
        _run(c, f"""CREATE TABLE [{t}] (
            [WERKS] NVARCHAR(100), [MAJ_CAT] NVARCHAR(200), [GEN_ART_NUMBER] BIGINT, [CLR] NVARCHAR(200),
            [OPT_TYPE] NVARCHAR(20), [STK_TTL] FLOAT, [I_ROD] FLOAT, [ACS_D] FLOAT, [MJ_OPT_CNT] FLOAT,
            [MJ_REQ] FLOAT, [ALLOC_QTY] FLOAT, [ALLOC_SEQ] INT, [OPT_STATUS] NVARCHAR(20),
            [ALLOC_REMARKS] NVARCHAR(MAX))""")
        _run(c, f"""INSERT INTO [{t}] VALUES
            ('HU70','M_TEES_HS',1,'A','TBL',0,1,20,4,20,20,1,'NL','B[TBL.r1.rk1] ship=20 hold=0;'),
            ('HU70','M_TEES_HS',2,'A','TBL',0,1,20,4,20,20,2,'NL','B[TBL.SLOT_FILL.rk2] ship=20 hold=0;'),
            ('HU70','M_TEES_HS',3,'A','TBL',0,1,20,4,20,0,NULL,'UNQ',NULL)""")
    st = R.count(eng, None, t, SC.Settings(), after_alloc=True, mix_mode="st_maj_rng", write=False)
    w = st["wall_rows"][0]
    assert (w["MJ_SLOT_NL"], w["MJ_SLOT_FILL"], w["MJ_SLOT_OPEN"]) == (2, 1, 2) and st["fill"] == 1
