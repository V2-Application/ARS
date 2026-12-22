"""BIN2BIN bin lock → Pend ALC › Adhoc Close rows (2026-11-26) on a REAL SQL Server:
one row per article of the bin for its store, SESSION_ID 'BBA-<sid>', QTY = the bin's
units of that article (not the pending row's, which also holds the session's other bins),
unmapped / zero lines left out. Read only.

Opt-in like the other *_sqlserver tests: set ARS_TEST_MSSQL (never prod)."""
from __future__ import annotations

import os
import urllib.parse

import pytest

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

LOCK, ALIGNED, PA = "##t_bba_lock", "##t_bba_aligned", "##t_bba_pa"


@pytest.fixture
def bba(monkeypatch):
    from sqlalchemy import create_engine, text
    from app.services import bba_approve_service as ap
    from app.services import bba_schema as S
    from app.services.bba_keys import UNMAPPED
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in (LOCK, ALIGNED, PA):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.execute(text(f"""CREATE TABLE {LOCK} (LOCK_ID INT PRIMARY KEY, BIN NVARCHAR(60), BIN_RDC NVARCHAR(20),
                          SESSION_ID INT, ST_CD NVARCHAR(20), STATUS NVARCHAR(20))"""))
    keep.execute(text(f"INSERT INTO {LOCK} VALUES (1, 'DH24-A-01', 'DH24', 42, 'V001', 'ACTIVE')"))
    keep.execute(text(f"""CREATE TABLE {ALIGNED} (SESSION_ID INT, BIN NVARCHAR(60), ST_CD NVARCHAR(20),
                          ART NVARCHAR(30), MAJ_CAT NVARCHAR(50), QTY FLOAT)"""))
    for r in ((42, "DH24-A-01", "V001", "1110001", "MJ", 5), (42, "DH24-A-01", "V001", "1110002", "MJ", 3),
              (42, "DH24-A-02", "V001", "1110001", "MJ", 4),          # the same article in another bin
              (42, "DH24-A-01", "V001", "1110003", UNMAPPED, 2),      # unmapped — never posted
              (41, "DH24-A-01", "V001", "1110004", "MJ", 6)):         # another session's line
        keep.execute(text(f"INSERT INTO {ALIGNED} VALUES (:s, :b, :st, :a, :m, :q)"),
                     dict(s=r[0], b=r[1], st=r[2], a=r[3], m=r[4], q=r[5]))
    keep.execute(text(f"""CREATE TABLE {PA} (SESSION_ID NVARCHAR(50), RDC NVARCHAR(20), SRC_RDC NVARCHAR(20),
                          ST_CD NVARCHAR(20), ARTICLE_NUMBER NVARCHAR(30), PEND_QTY FLOAT, IS_CLOSED BIT)"""))
    for a, p in (("1110001", 9), ("1110002", 3)):
        keep.execute(text(f"INSERT INTO {PA} VALUES ('BBA-42', 'DH24', 'DH24', 'V001', :a, :p, 0)"), dict(a=a, p=p))
    names = {S.BIN_LOCK: LOCK, S.ALIGNED: ALIGNED}
    monkeypatch.setattr(S, "q", lambda n: names[n])
    monkeypatch.setattr(S, "exists", lambda c, n: True)
    monkeypatch.setattr(ap, "data_engine", e)
    monkeypatch.setattr(ap, "PEND_TABLE", PA)
    yield ap
    for t in (LOCK, ALIGNED, PA):
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def test_lock_gives_the_bins_articles_in_its_session(bba):
    out = bba.lock_adhoc_rows(1)
    assert out["pend_session_id"] == "BBA-42"
    got = [(r["src_rdc"], r["st_cd"], r["article_number"], r["session_id"], r["qty"], r["pending"]) for r in out["rows"]]
    assert got == [("DH24", "V001", "1110001", "BBA-42", 5, 9.0), ("DH24", "V001", "1110002", "BBA-42", 3, 3.0)]
    assert all(r["reason"] == "Bin DH24-A-01 not going to V001" for r in out["rows"])


def test_unknown_lock_is_refused(bba):
    with pytest.raises(ValueError, match="Lock 9 not found"):
        bba.lock_adhoc_rows(9)
