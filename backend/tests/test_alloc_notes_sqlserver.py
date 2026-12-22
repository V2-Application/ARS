"""
alloc_notes.write_alloc_notes + the Stage D words for articles left out at
listing, on a REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_alloc_notes_sqlserver.py -v

The two tables are global temp tables (##...) so the function's own
connection can see them; they go when the test's connection closes. Nothing
persists.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from app.services import alloc_notes as an  # noqa: E402
from alloc_notes_cases import CASES  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
sqlalchemy = pytest.importorskip("sqlalchemy")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

ALLOC = "##na_alloc_test"
LIST = "##na_list_test"
S_COLS = ["WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ", "OPT_TYPE", "I_ROD",
          "SZ_MBQ", "SZ_STK", "CONT", "FNL_Q", "FNL_Q_REM", "PAK_SZ", "SHIP_QTY", "HOLD_QTY",
          "ALLOC_STATUS", "SKIP_REASON", "ALLOC_REMARKS"]
A_COLS = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE", "OPT_REQ", "OPT_MBQ", "I_ROD",
          "STK_TTL", "ACS_D", "MJ_REQ_REM", "MSA_FNL_Q", "MSA_FNL_Q_REM", "ALLOC_QTY", "HOLD_QTY",
          "ALLOC_STATUS", "ALLOC_REASON", "ALLOC_REMARKS"]


@pytest.fixture()
def tables(monkeypatch):
    monkeypatch.setattr(an, "notes_enabled", lambda: True)
    hold = pyodbc.connect(DSN, autocommit=True)
    cur = hold.cursor()
    for t in (ALLOC, LIST):
        cur.execute(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
    cur.execute(f"""
        CREATE TABLE {ALLOC} (
            WERKS NVARCHAR(100), RDC NVARCHAR(100), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER BIGINT,
            CLR NVARCHAR(200), VAR_ART NVARCHAR(400), SZ NVARCHAR(400), OPT_TYPE NVARCHAR(20),
            I_ROD FLOAT, SZ_MBQ FLOAT, SZ_STK FLOAT, CONT FLOAT, FNL_Q FLOAT, FNL_Q_REM FLOAT,
            PAK_SZ FLOAT, SHIP_QTY FLOAT, HOLD_QTY FLOAT, ALLOC_STATUS NVARCHAR(100),
            SKIP_REASON NVARCHAR(1000), ALLOC_REMARKS NVARCHAR(MAX), ALLOC_REASON NVARCHAR(160))""")
    cur.execute(f"""
        CREATE TABLE {LIST} (
            WERKS NVARCHAR(100), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER BIGINT, CLR NVARCHAR(200),
            OPT_TYPE NVARCHAR(20), OPT_REQ FLOAT, OPT_MBQ FLOAT, I_ROD FLOAT, STK_TTL FLOAT, ACS_D FLOAT,
            MJ_REQ_REM FLOAT, MSA_FNL_Q FLOAT, MSA_FNL_Q_REM FLOAT, ALLOC_QTY FLOAT, HOLD_QTY FLOAT,
            ALLOC_STATUS NVARCHAR(100), ALLOC_REASON NVARCHAR(160), ALLOC_REMARKS NVARCHAR(MAX),
            LISTED_FLAG INT, LISTED_REASON NVARCHAR(1000), ELIG_REASON NVARCHAR(100))""")
    for c in CASES.values():
        a = c["article"]
        cur.execute(f"INSERT INTO {LIST} ({', '.join(A_COLS)}, LISTED_FLAG) VALUES ({', '.join('?' * len(A_COLS))}, 1)",
                    *[a.get(k) for k in A_COLS])
        for s in c["sizes"]:
            cur.execute(f"INSERT INTO {ALLOC} ({', '.join(S_COLS)}) VALUES ({', '.join('?' * len(S_COLS))})",
                        *[s.get(k) for k in S_COLS])
    # An article left out at listing, and a store's line with an empty CLR.
    cur.execute(f"INSERT INTO {LIST} (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR, LISTED_FLAG, LISTED_REASON, ELIG_REASON) "
                f"VALUES ('HA10', 'M_JEANS', 1112132597, 'PWD_BLU', 0, 'R05_REQ_POS;R06_PRI_100;R09_HEADROOM_TRIVIAL;', 'NO_DEMAND')")
    eng = sqlalchemy.create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    yield hold, eng
    eng.dispose()
    hold.close()


def test_write_alloc_notes_fills_both_tables(tables):
    hold, eng = tables
    out = an.write_alloc_notes(eng, LIST, ALLOC, chunk_rows=3)       # several chunks
    assert out["ok"], out
    assert out["articles"] == len(CASES)
    assert out["sizes"] == sum(len(c["sizes"]) for c in CASES.values())
    assert out["no_note"] == 0
    cur = hold.cursor()
    rows = {(r[0], r[1]): r[2:] for r in cur.execute(
        f"SELECT WERKS, GEN_ART_NUMBER, ALLOC_RESULT, ALLOC_WHY, ALLOC_NOTE, ALLOC_STEPS, ALLOC_REASON, ALLOC_STATUS "
        f"FROM {LIST} WHERE LISTED_FLAG = 1").fetchall()}
    for c in CASES.values():
        exp, s_exp = an.classify_option(c["article"], c["sizes"])
        got = rows[(c["article"]["WERKS"], c["article"]["GEN_ART_NUMBER"])]
        assert list(got) == [exp["ALLOC_RESULT"], exp["ALLOC_WHY"], exp["ALLOC_NOTE"], exp["ALLOC_STEPS"],
                             exp["ALLOC_REASON"], exp["ALLOC_STATUS"]]
        for s, o in zip(c["sizes"], s_exp):
            r = cur.execute(f"SELECT ALLOC_RESULT, ALLOC_WHY, ALLOC_NOTE, ALLOC_REASON FROM {ALLOC} "
                            f"WHERE WERKS = ? AND VAR_ART = ? AND SZ = ?", s["WERKS"], s["VAR_ART"], s["SZ"]).fetchone()
            assert list(r) == [o["ALLOC_RESULT"], o["ALLOC_WHY"], o["ALLOC_NOTE"], o["ALLOC_REASON"]]
    # Remarks and SKIP_REASON untouched.
    assert cur.execute(f"SELECT ALLOC_REMARKS FROM {LIST} WHERE GEN_ART_NUMBER = 1133101986").fetchone()[0] \
        == CASES["HA10|1133101986|A_MIX"]["article"]["ALLOC_REMARKS"]
    # Again (Retry failed on one MAJ_CAT): same words, no error.
    out2 = an.write_alloc_notes(eng, LIST, ALLOC, only_majcats=["KGW_CAP"])
    assert out2["ok"] and out2["articles"] == 1


def test_stage_d_words_for_articles_left_out(tables):
    hold, _ = tables
    cur = hold.cursor()
    for col, typ in an.NEW_COLS:
        cur.execute(f"IF COL_LENGTH('{LIST}', '{col}') IS NULL ALTER TABLE [{LIST}] ADD [{col}] {typ} NULL")
    why_sql, note_sql = an.listing_gate_sql()
    cur.execute(f"UPDATE [{LIST}] SET ALLOC_RESULT = '{an.RESULT_OUT}', ALLOC_WHY = {why_sql}, "
                f"ALLOC_NOTE = LEFT({note_sql}, {an.NOTE_MAX}) WHERE ISNULL(LISTED_FLAG, 0) = 0")
    r = cur.execute(f"SELECT ALLOC_RESULT, ALLOC_WHY, ALLOC_NOTE FROM {LIST} WHERE LISTED_FLAG = 0").fetchone()
    why, note = an.listing_gate_texts("R05_REQ_POS;R06_PRI_100;R09_HEADROOM_TRIVIAL;", "NO_DEMAND", "M_JEANS")
    assert list(r) == [an.RESULT_OUT, why, note]
