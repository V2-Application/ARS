"""
Central pending step 3 (2026-11-30) on a REAL SQL Server — FA & CONS lines (ALLOC_TYPE FA / CONS) in the central
Pending Allocation tools:

  - Manual Entry: a FA / CONS row is checked against FA & CONS — the store ACTIVE 1 on the FA & CONS Store
    Master, the article DIV FA / CO, its ref article (REF_ART, or 'G~' + GEN_ART when REF_ART is 0 / blank)
    planned in the FA & CONS MBQ — never MSA stock / the MAJ_CAT grid; the line carries the ref as GEN_ART and
    the MBQ's MAJ_CAT; FA & CONS errors are data errors (never approved as they are);
  - the write: FA / CONS rows of an upload go in under SESSION_ID FACONS-<session> (the FA & CONS page lists
    them), clothing rows keep the session; the MSA / grid delta skips them; revert removes both;
  - DO upload typed CONS drains only the CONS line; Adhoc Close closes an FACONS- session's line.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_pend_central_step3_sqlserver.py -v

Everything lives in global temp tables (##...) that go with the test.
"""
from __future__ import annotations

import os
import urllib.parse

import pytest

from app.services import manual_pend_check as mpc
from app.services import pend_alc_service as pas
from app.services import facons_pend_service as fps
from app.services.pend_types import fa_cons_session

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PA, BH, SM = "##s3_pa", "##s3_bh", "##s3_sm"
T = {"GRID_MJ": "##s3_grid", "MSA_TOTAL": "##s3_msa", "ST_MASTER": SM, "PROD_VIEW": "##s3_prod",
     "SETTINGS_TABLE": "##s3_set", "FC_STORES": "##s3_fcs", "FC_MBQ": "##s3_mbq"}
FC_REQ = "##s3_fcreq"
ALL = [PA, BH, FC_REQ] + list(T.values())


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN), fast_executemany=True)
    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in ALL:
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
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
    # masters: V001 / V002 on the FA & CONS Store Master (V002 set 0); V003 not on it
    keep.execute(text(f"CREATE TABLE {SM} (ST_CD NVARCHAR(20), RDC NVARCHAR(20))"))
    keep.execute(text(f"INSERT INTO {SM} VALUES ('V001','DH24'), ('V002','DW01'), ('V003','DH24')"))
    keep.execute(text(f"CREATE TABLE {T['FC_STORES']} (st_cd NVARCHAR(20), is_active BIT)"))
    keep.execute(text(f"INSERT INTO {T['FC_STORES']} VALUES ('V001',1), ('V002',0)"))
    keep.execute(text(f"""CREATE TABLE {T['PROD_VIEW']} (ARTICLE_NUMBER BIGINT, MAJ_CAT NVARCHAR(50),
        GEN_ART_NUMBER BIGINT, CLR NVARCHAR(20), DIV NVARCHAR(10), REF_ART NVARCHAR(30))"""))
    keep.execute(text(f"""INSERT INTO {T['PROD_VIEW']} VALUES
        (5000000001, 'CO_BAGS', 5000000001, 'NA', 'CO', '5000000900'),     -- CONS article, ref 5000000900
        (5000000002, 'CO_BAGS', 5000000002, 'NA', 'CO', '0'),              -- CONS article, no ref → G~5000000002
        (6000000001, 'FA_RACK', 6000000001, 'NA', 'FA', '6000000900'),     -- FA article
        (5000000003, 'CO_BAGS', 5000000003, 'NA', 'CO', '5000000903'),     -- CONS article, ref not in MBQ
        (1110112278002, 'M_JEANS', 1110112278, 'BLU', 'MEN', NULL)         -- clothing article"""))
    keep.execute(text(f"CREATE TABLE {T['FC_MBQ']} (stream NVARCHAR(10), st_cd NVARCHAR(20), ref_art NVARCHAR(40), "
                      f"maj_cat NVARCHAR(80), is_active BIT DEFAULT 1)"))
    keep.execute(text(f"""INSERT INTO {T['FC_MBQ']} (stream, st_cd, ref_art, maj_cat, is_active) VALUES
        ('CONS','V001','5000000900','CO_BAGS_MBQ',1), ('CONS','V001','G~5000000002','CO_BAGS',1),
        ('FA','V001','6000000900','FA_RACK',1), ('CONS','V002','5000000900','CO_BAGS',1),
        ('CONS','V001','5000000903','CO_BAGS',0)"""))
    # clothing check tables (the FRESH row of the mixed upload passes them)
    keep.execute(text(f"""CREATE TABLE {T['MSA_TOTAL']} (RDC NVARCHAR(20), ARTICLE_NUMBER NVARCHAR(30), ALLOC_TYPE NVARCHAR(10),
        STK_QTY FLOAT, PEND_QTY FLOAT, HOLD_QTY FLOAT, FNL_Q FLOAT)"""))
    keep.execute(text(f"INSERT INTO {T['MSA_TOTAL']} VALUES ('DH24','1110112278002','FRESH', 30, 0, 0, 30)"))
    keep.execute(text(f"CREATE TABLE {T['GRID_MJ']} (WERKS NVARCHAR(20), MAJ_CAT NVARCHAR(50), MBQ FLOAT, STK_TTL FLOAT, PEND_ALC FLOAT)"))
    keep.execute(text(f"INSERT INTO {T['GRID_MJ']} VALUES ('V001','M_JEANS', 20, 5, 0)"))
    keep.execute(text(f"CREATE TABLE {T['SETTINGS_TABLE']} (setting_key NVARCHAR(100), setting_value NVARCHAR(100))"))
    keep.execute(text(f"""CREATE TABLE {FC_REQ} (id INT IDENTITY PRIMARY KEY, source NVARCHAR(10), alloc_session_id INT,
        stream NVARCHAR(10), st_cd NVARCHAR(20), rdc NVARCHAR(20), ref_art NVARCHAR(40), article_number NVARCHAR(30),
        sz NVARCHAR(20), clr NVARCHAR(20), qty FLOAT, status NVARCHAR(20), decided_by NVARCHAR(100), decided_at DATETIME,
        decision_note NVARCHAR(500), reason NVARCHAR(500), created_by NVARCHAR(100), created_at DATETIME DEFAULT GETDATE())"""))
    for k, v in T.items():
        monkeypatch.setattr(mpc, k, v)
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", PA)
    monkeypatch.setattr(pas, "BDC_HISTORY_TABLE", BH)
    monkeypatch.setattr(pas, "_ST_MASTER", SM)
    monkeypatch.setattr(pas, "_TABLES_PREWARMED", True)
    monkeypatch.setattr(pas, "_STORE_RDC_COL", {})
    monkeypatch.setattr(fps, "CENTRAL", PA)
    monkeypatch.setattr(fps, "PEND", FC_REQ)
    monkeypatch.setattr(fps, "data_engine", e)
    monkeypatch.setattr(fps, "ensure_tables", lambda: None)
    yield e, keep
    for t in ALL:
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _row(qty, art, typ, st="V001", src="DH24", **kw):
    return {"src_rdc": src, "st_cd": st, "article_number": art, "alloc_qty": str(qty), "alloc_type": typ, **kw}


def _q(keep, sql, **p):
    from sqlalchemy import text
    return keep.execute(text(sql), p).fetchall()


# ── Manual Entry check ───────────────────────────────────────────────────────
def test_fa_cons_rows_take_the_fa_cons_checks_not_stock_or_grid(eng):
    e, _ = eng
    with e.connect() as c:
        res = mpc.check_manual_rows(c, [
            _row(4, "5000000001", "CONS"),                 # ref 5000000900 planned for V001 → OK
            _row(2, "5000000002", "cons"),                 # REF_ART 0 → G~5000000002, planned → OK
            _row(3, "6000000001", "FA"),                   # FA article, FA MBQ → OK
            _row(1, "5000000001", "FA"),                   # a CONS article on a FA row → FC_DIV
            _row(1, "5000000001", "CONS", st="V002"),      # store set 0 on the FA & CONS Store Master
            _row(1, "5000000001", "CONS", st="V003"),      # store not on it, and no MBQ there
            _row(1, "5000000003", "CONS"),                 # its MBQ row is inactive → not planned
            _row(1, "5000000001", "XYZ"),                  # not a type
        ])
    ln = res["lines"]
    assert [x["status"] for x in ln[:3]] == ["OK", "OK", "OK"]
    # the line carries the ref article as GEN_ART and the MBQ's MAJ_CAT; no stock / grid figures
    assert (ln[0]["gen_art_number"], ln[0]["maj_cat"]) == ("5000000900", "CO_BAGS_MBQ")
    assert ln[1]["gen_art_number"] == "G~5000000002" and ln[1]["alloc_type"] == "CONS"
    assert ln[0]["stock_checked"] is False and ln[0]["need"] is None and ln[0]["mbq"] is None
    assert "FA & CONS line" in ln[0]["note"]
    assert ln[3]["errors"] == ["FC_DIV"]
    assert ln[4]["errors"] == ["FC_STORE"]
    assert ln[5]["errors"] == ["FC_STORE", "FC_NO_MBQ"]
    assert ln[6]["errors"] == ["FC_NO_MBQ"] and "MBQ Master" in ln[6]["error_text"]
    assert ln[7]["errors"][0] == "BAD_TYPE" and "FA, CONS" in ln[7]["error_text"]
    # FA & CONS errors are data errors: never saved "as they are", no suggested qty
    assert not any(x["can_approve"] for x in ln[3:7])
    assert {x["result"] for x in ln[3:7]} == {"ERROR"}


def test_fa_cons_rows_do_not_use_up_clothing_stock_or_need(eng):
    e, _ = eng
    with e.connect() as c:
        res = mpc.check_manual_rows(c, [_row(4, "5000000001", "CONS"), _row(15, "1110112278002", "FRESH")])
    # the clothing row still has all 15 of the M_JEANS need (20 − 5) and 30 free stock
    assert [x["status"] for x in res["lines"]] == ["OK", "OK"]
    assert (res["lines"][1]["stock_before"], res["lines"][1]["need_before"]) == (30, 15)


# ── the write, the MSA delta, revert, and the FA & CONS page ─────────────────
def test_upload_writes_fa_cons_rows_under_fc_session_and_reverts_them(eng):
    e, keep = eng
    with e.connect() as c:
        chk = mpc.check_manual_rows(c, [_row(4, "5000000001", "CONS"), _row(3, "1110112278002", "FRESH")])
        rows = []
        for ln in chk["lines"]:
            assert ln["status"] == "OK"
            rows.append({"src_rdc": ln["src_rdc"], "st_cd": ln["st_cd"], "article_number": ln["article_number"],
                         "alloc_qty": ln["alloc_qty"], "alloc_type": ln["alloc_type"], "maj_cat": ln["maj_cat"],
                         "gen_art_number": ln["gen_art_number"], "clr": ln["clr"]})
        res = pas.write_manual_pend_alc(c, rows, session_id="MANUAL-20261130-abc123")
    assert res["inserted"] == 2 and len(res["inserted_ids"]) == 2
    got = {r[0]: r[1:] for r in _q(keep, f"SELECT ALLOC_TYPE, SESSION_ID, GEN_ART_NUMBER, MAJ_CAT, SOURCE, RDC FROM {PA}")}
    assert got["CONS"] == ("FACONS-MANUAL-20261130-abc123", "5000000900", "CO_BAGS_MBQ", "MANUAL", "DH24")
    assert got["FRESH"][0] == "MANUAL-20261130-abc123"
    assert fa_cons_session("FACONS-X") == "FACONS-X"

    # the FA & CONS page lists the CONS line (central, manual), not the clothing one
    lines = fps.list_pend(stream="CONS")
    assert [(x["st_cd"], x["ref_art"], x["source"], x["session"], x["balance"]) for x in lines] == \
        [("V001", "5000000900", "manual", "FACONS-MANUAL-20261130-abc123", 4.0)]
    assert fps.summary()["balance"] == 4.0

    # revert of the upload removes both rows (the FACONS- one too)
    with e.connect() as c:
        out = pas._revert_manual(c, {"session_id": "MANUAL-20261130-abc123"})
        c.commit()
    assert out["pend_alc_rows_deleted"] == 2
    assert _q(keep, f"SELECT COUNT(*) FROM {PA}")[0][0] == 0


def test_msa_delta_skips_fa_cons_rows(eng):
    e, _ = eng
    row = {"rdc": "DH24", "st_cd": "V001", "article_number": "5000000001", "alloc_qty": 4, "alloc_type": "CONS"}
    with e.connect() as c:
        # only FA / CONS rows → nothing to apply, no MSA / grid table is read
        res = pas.apply_pend_alc_delta(c, [row, {**row, "alloc_type": "fa"}], sign=+1)
    assert res["error"] is None and res["skipped"] == []
    assert sum(v for k, v in res.items() if k not in ("error", "skipped")) == 0


def test_alloc_type_check_takes_fa_cons():
    assert pas._norm_alloc_type(" cons ") == "CONS" and pas._norm_alloc_type("fa") == "FA"
    assert pas._norm_alloc_type("") is None
    with pytest.raises(ValueError) as ex:
        pas._norm_alloc_type("XYZ")
    assert "FA, CONS" in str(ex.value)


# ── DO upload and Adhoc Close on FA & CONS lines ──────────────────────────────
def _seed_lines(keep):
    from sqlalchemy import text
    for sid, art, typ, q, at in (("FACONS-12", "5000000001", "CONS", 6, "2026-11-28 10:00"),
                                 ("FACONS-MANUAL-20261130", "5000000001", "CONS", 2, "2026-11-30 10:00"),
                                 ("2411", "5000000001", "FRESH", 5, "2026-11-27 10:00")):
        keep.execute(text(f"""INSERT INTO {PA} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, GEN_ART_NUMBER, ALLOC_TYPE,
                               ALLOC_QTY, APPROVED_AT) VALUES (:s, 'DH24', 'DH24', 'V001', :a, '5000000900', :t, :q, :at)"""),
                     {"s": sid, "a": art, "t": typ, "q": q, "at": at})


def test_do_upload_typed_cons_drains_only_cons_lines(eng):
    e, keep = eng
    _seed_lines(keep)
    with e.connect() as c:
        res = pas.apply_do_deductions(c, [{"rdc": "DH24", "st_cd": "V001", "article_number": "5000000001",
                                           "do_qty": 7, "do_number": "DO1", "alloc_type": "CONS"}])
        c.commit()
    assert res["touched"] == 2
    got = {r[0]: (float(r[1]), int(r[2])) for r in _q(keep, f"SELECT SESSION_ID, DO_QTY, CAST(IS_CLOSED AS INT) FROM {PA}")}
    # oldest CONS line first (FC-12: 6, closed), then FACONS-MANUAL (1 of 2); the older FRESH line untouched
    assert got == {"FACONS-12": (6.0, 1), "FACONS-MANUAL-20261130": (1.0, 0), "2411": (0.0, 0)}


def test_adhoc_close_closes_an_fc_session_line(eng):
    e, keep = eng
    _seed_lines(keep)
    with e.connect() as c:
        res = pas.apply_adhoc_close(c, [{"src_rdc": "DH24", "st_cd": "V001", "article_number": "5000000001",
                                         "session_id": "FACONS-MANUAL-20261130"}], created_by="t", reason="not needed")
        c.commit()
    assert res["rows_closed"] == 1 and res["qty_cancelled"] == 2
    open_ = {r[0] for r in _q(keep, f"SELECT SESSION_ID FROM {PA} WHERE IS_CLOSED = 0")}
    assert open_ == {"FACONS-12", "2411"}
    # the FA & CONS page sees it closed
    closed = [x for x in fps.list_pend(stream="CONS") if x["status"] == "CLOSED"]
    assert [x["session"] for x in closed] == ["FACONS-MANUAL-20261130"]
