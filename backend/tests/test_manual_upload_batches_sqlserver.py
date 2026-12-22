"""
Manual Entry upload batch by batch (2026-12-14, DEV hand-off part A-extra) on a REAL SQL Server.

  * the rows and their operations-log row are committed together, BEFORE the MSA / Grid adjustment (B.6);
  * each batch is recorded by number in the session's one log row; a batch sent again is "already saved" and is
    never written twice; the upload state tells Saved from Not sent (B.1 / B.2);
  * lines equal to an open manual line saved today in another session are refused unless "upload again anyway" (B.3);
  * one upload at a time: a lease from the first batch to the last, or until idle LEASE_SEC (B.4);
  * every table the adjustment skipped is listed, MSA too, and Re-apply re-seeds from the open lines (B.5);
  * Check reports the duplicates and the MANUAL_BIG_STORE_LINES rule (B.3 / B.8).

The stock / need check (check_manual_rows) and the MSA / Grid adjustment are stubbed: they have their own tests.
ARS_PEND_ALC, ARS_PEND_ALC_OPERATIONS, ARS_PEND_ALC_MANUAL_LEASE and ARS_GRID_BUILDER are #temp tables on one
pinned connection (a before_cursor_execute hook rewrites the names); nothing persistent is made.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_manual_upload_batches_sqlserver.py -v
"""
from __future__ import annotations

import json
import os
import re

import pytest

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

from app.services import pend_alc_service as _pas

REAL_DELTA = _pas.apply_pend_alc_delta               # before any test stubs it
TABLES = ["ARS_PEND_ALC_MANUAL_LEASE", "ARS_PEND_ALC_OPERATIONS", "ARS_PEND_ALC", "ARS_GRID_BUILDER"]


def _rewrite(sql: str) -> str:
    for t in TABLES:                                   # longest first
        sql = re.sub(rf"OBJECT_ID\('dbo\.{t}'", f"OBJECT_ID('tempdb..#{t}'", sql)
        sql = re.sub(rf"dbo\.{t}\b", f"#{t}", sql)
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w]){t}\b", f"#{t}", sql)
    return sql


@pytest.fixture
def env(monkeypatch):
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.pool import StaticPool
    from urllib.parse import quote_plus
    from app.api.v1.endpoints import pend_alc as ep
    from app.services import manual_pend_check as mpc
    from app.services import manual_upload_batches as mub
    from app.services import pend_alc_service as pas

    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(eng, "before_cursor_execute", retval=True)
    def _hook(conn, cursor, statement, parameters, context, executemany):
        return _rewrite(statement), parameters

    with eng.connect() as c:
        for t in TABLES:
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))
        c.execute(text("""CREATE TABLE #ARS_PEND_ALC (
            ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL, RDC NVARCHAR(20) NOT NULL,
            SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL,
            MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL, CLR NVARCHAR(20) NULL,
            ALLOC_MODE NVARCHAR(10) NOT NULL DEFAULT 'AUTO', SOURCE NVARCHAR(20) NOT NULL DEFAULT 'AUTO',
            ALLOC_TYPE NVARCHAR(10) NULL, ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0,
            DO_QTY FLOAT NOT NULL DEFAULT 0, PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED,
            APPROVED_AT DATETIME NOT NULL DEFAULT GETDATE(), IS_CLOSED BIT NOT NULL DEFAULT 0,
            REMARKS NVARCHAR(500) NULL)"""))
        c.execute(text("CREATE TABLE #ARS_GRID_BUILDER (output_table NVARCHAR(200), status NVARCHAR(50))"))
        c.commit()

    # the real table names stay in the code; the raw-cursor INSERT (no hook) needs the temp name itself
    monkeypatch.setattr(pas, "PEND_ALC_TABLE", "#ARS_PEND_ALC")
    monkeypatch.setattr(pas, "_TABLES_PREWARMED", False)
    monkeypatch.setattr(pas, "ensure_pend_alc_table", lambda conn: None)
    monkeypatch.setattr(pas, "_probe_rdc_col", lambda conn: None)
    monkeypatch.setattr(ep, "_engine", lambda: eng)
    monkeypatch.setattr(ep, "_manual_needs_request", lambda user: False)

    def fake_check(conn, rows, default_alloc_type=None):
        lines = [{"row": r.get("row"), "status": "OK", "can_approve": False, "errors": [],
                  "st_cd": str(r.get("st_cd") or "").upper(), "article_number": str(r["article_number"]),
                  "alloc_qty": float(r.get("alloc_qty") or 0),
                  "alloc_type": r.get("alloc_type") or default_alloc_type,
                  "maj_cat": "M_JEANS", "gen_art_number": "100", "clr": "BLU"} for r in rows]
        return {"rows": len(rows), "lines": lines}
    monkeypatch.setattr(mpc, "check_manual_rows", fake_check)
    monkeypatch.setattr(mpc, "for_reply", lambda res: {"rows": res["rows"], "lines": res["lines"]})

    adjust = {"res": {"skipped": [], "error": None}}
    monkeypatch.setattr(pas, "apply_pend_alc_delta",
                        lambda conn, rows=None, sign=1, from_session_id=None: dict(adjust["res"]))
    yield {"eng": eng, "ep": ep, "mub": mub, "pas": pas, "adjust": adjust}
    with eng.connect() as c:
        for t in TABLES:
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))
        c.commit()
    eng.dispose()


USER = type("U", (), {"username": "planner", "role_codes": ["PLANNER"]})()


def _rows(*lines):
    """(st_cd, article, qty[, type]) → ManualRow list"""
    from app.api.v1.endpoints import pend_alc as ep
    return [ep.ManualRow(row=i + 1, src_rdc="DH24", st_cd=x[0], article_number=x[1], alloc_qty=x[2],
                         alloc_type=(x[3] if len(x) > 3 else None)) for i, x in enumerate(lines)]


def _send(env, sid, rows, batch_no=None, batch_count=None, last=True, **kw):
    ep = env["ep"]
    body = ep.ManualUploadRequest(rows=rows, session_id=sid, batch_no=batch_no, batch_count=batch_count,
                                  is_first_chunk=batch_no in (None, 1), is_last_chunk=last, **kw)
    return ep.pend_alc_manual_upload(body, current_user=USER)


def _q(env, sql, **p):
    from sqlalchemy import text
    with env["eng"].connect() as c:
        return c.execute(text(sql), p).fetchall()


def _ops(env, sid):
    rows = _q(env, "SELECT OP_ID, ROWS_AFFECTED, QTY_TOTAL, PAYLOAD FROM ARS_PEND_ALC_OPERATIONS "
                   "WHERE OP_TYPE = 'MANUAL' AND OP_KEY = :k", k=sid)
    return [(r[0], r[1], r[2], json.loads(r[3])) for r in rows]


def _pend(env, sid=None):
    where = "WHERE SESSION_ID = :s" if sid else ""
    return _q(env, f"SELECT SESSION_ID, ST_CD, ARTICLE_NUMBER, ALLOC_QTY, ALLOC_TYPE FROM ARS_PEND_ALC {where} "
                   f"ORDER BY ID", **({"s": sid} if sid else {}))


def test_rows_and_their_log_are_saved_before_the_adjustment(env, monkeypatch):
    # the adjustment fails: the rows and their log row are already committed, the batch says "not adjusted"
    seen = []

    def boom(conn, rows=None, sign=1, from_session_id=None):
        from sqlalchemy import text
        # the log row is there (and committed: @@TRANCOUNT 0) before the adjustment starts
        seen.append((conn.execute(text("SELECT COUNT(*) FROM ARS_PEND_ALC_OPERATIONS WHERE OP_KEY = 'MANUAL-A'"))
                     .scalar(), conn.execute(text("SELECT @@TRANCOUNT")).scalar()))
        raise RuntimeError("grid lock time-out")
    monkeypatch.setattr(env["pas"], "apply_pend_alc_delta", boom)
    out = _send(env, "MANUAL-A", _rows(("HU89", "1001", 3), ("HU89", "1002", 2)), batch_no=1, batch_count=1)
    assert seen[0][0] == 1
    assert out["inserted_rows"] == 2 and out["adjusted"]["ok"] is False and "grid lock" in out["adjusted"]["error"]
    ops = _ops(env, "MANUAL-A")
    assert len(ops) == 1 and ops[0][1] == 2 and ops[0][2] == 5
    assert ops[0][3]["batches"] == [1] and len(ops[0][3]["inserted_ids"]) == 2
    assert ops[0][3]["adjust_pending"][0]["batch"] == 1
    assert len(_pend(env, "MANUAL-A")) == 2


def test_a_failing_log_row_saves_nothing(env, monkeypatch):
    from fastapi import HTTPException

    def no_log(conn, **kw):
        raise RuntimeError("log table full")
    monkeypatch.setattr(env["pas"], "log_operation_upsert", no_log)     # the endpoint imports it at call time
    with pytest.raises(HTTPException) as ex:
        _send(env, "MANUAL-L", _rows(("HU89", "1001", 3)), batch_no=1, batch_count=1)
    assert ex.value.status_code == 500
    assert _pend(env, "MANUAL-L") == []                 # rolled back with the log row


def test_a_batch_sent_again_is_not_saved_twice_and_batches_share_one_log_row(env):
    rows1, rows2 = _rows(("HU89", "1001", 3)), _rows(("HU89", "1002", 4), ("V001", "1001", 1))
    a = _send(env, "MANUAL-B", rows1, batch_no=1, batch_count=3, last=False)
    again = _send(env, "MANUAL-B", rows1, batch_no=1, batch_count=3, last=False)     # reply lost → sent again
    b = _send(env, "MANUAL-B", rows2, batch_no=2, batch_count=3, last=False)
    assert a["inserted_rows"] == 1 and a["adjusted"] == {"ok": True, "skipped": [], "error": None}
    assert again["already_saved"] is True and again["inserted_rows"] == 0
    assert b["inserted_rows"] == 2
    ops = _ops(env, "MANUAL-B")
    assert len(ops) == 1 and ops[0][1] == 3 and ops[0][2] == 8 and ops[0][3]["batches"] == [1, 2]
    assert len(_pend(env, "MANUAL-B")) == 3
    # the page asks what the server holds: batch 3 was never sent
    with env["eng"].connect() as c:
        st = env["mub"].session_state(c, "MANUAL-B")
    assert st["saved_batches"] == [1, 2] and st["rows"] == 3 and st["live_rows"] == 3 and st["live_qty"] == 8
    assert st["adjust_pending"] == []


def test_duplicate_lines_of_another_session_today_are_refused_unless_allowed(env):
    from fastapi import HTTPException
    _send(env, "MANUAL-C1", _rows(("HU89", "1001", 3), ("HU89", "1002", 2, "GRT")), batch_no=1, batch_count=1)
    same = _rows(("HU89", "1001", 3), ("HU89", "1002", 2, "GRT"), ("HU89", "1003", 1))
    with pytest.raises(HTTPException) as ex:
        _send(env, "MANUAL-C2", same, batch_no=1, batch_count=1)
    d = ex.value.detail["duplicate"]
    assert ex.value.status_code == 409 and d["rows"] == 2 and d["sessions"] == ["MANUAL-C1"]
    assert [x["row"] for x in d["lines"]] == [1, 2] and _pend(env, "MANUAL-C2") == []
    # other qty / other type / a closed line / a line of another day are not duplicates
    assert _send(env, "MANUAL-C3", _rows(("HU89", "1001", 4), ("HU89", "1002", 2, "FRESH")),
                 batch_no=1, batch_count=1)["inserted_rows"] == 2
    from sqlalchemy import text
    with env["eng"].connect() as c:
        c.execute(text("UPDATE ARS_PEND_ALC SET IS_CLOSED = 1 WHERE SESSION_ID = 'MANUAL-C1' AND ARTICLE_NUMBER = '1001'"))
        c.execute(text("UPDATE ARS_PEND_ALC SET APPROVED_AT = DATEADD(DAY, -1, GETDATE()) "
                       "WHERE SESSION_ID = 'MANUAL-C1' AND ARTICLE_NUMBER = '1002'"))
        c.commit()
    assert _send(env, "MANUAL-C4", same[:2], batch_no=1, batch_count=1)["inserted_rows"] == 2
    # "upload again anyway"
    out = _send(env, "MANUAL-C5", same[:2], batch_no=1, batch_count=1, allow_duplicate=True)
    assert out["inserted_rows"] == 2


def test_one_upload_at_a_time_until_the_last_batch_or_idle(env):
    from fastapi import HTTPException
    from sqlalchemy import text
    _send(env, "MANUAL-D1", _rows(("HU89", "1001", 1)), batch_no=1, batch_count=2, last=False)
    with pytest.raises(HTTPException) as ex:
        _send(env, "MANUAL-D2", _rows(("V001", "2001", 1)), batch_no=1, batch_count=1)
    assert ex.value.status_code == 409 and ex.value.detail["busy"]["session_id"] == "MANUAL-D1"
    assert ex.value.detail["busy"]["username"] == "planner" and _pend(env, "MANUAL-D2") == []
    _send(env, "MANUAL-D1", _rows(("HU89", "1002", 1)), batch_no=2, batch_count=2, last=True)   # ends: released
    assert _send(env, "MANUAL-D2", _rows(("V001", "2001", 1)), batch_no=1, batch_count=2, last=False)["inserted_rows"] == 1
    # D2 stops sending (page closed): after LEASE_SEC idle the next upload goes
    with env["eng"].connect() as c:
        c.execute(text(f"UPDATE ARS_PEND_ALC_MANUAL_LEASE SET RENEWED_AT = DATEADD(SECOND, -{env['mub'].LEASE_SEC + 5}, "
                       f"SYSDATETIME())"))
        c.commit()
    assert _send(env, "MANUAL-D3", _rows(("V002", "2001", 1)), batch_no=1, batch_count=1)["inserted_rows"] == 1
    # /done lets the next in at once
    _send(env, "MANUAL-D4", _rows(("V003", "2001", 1)), batch_no=1, batch_count=2, last=False)
    assert env["ep"].pend_alc_manual_upload_done("MANUAL-D4", current_user=USER)["released"] is True
    assert _send(env, "MANUAL-D5", _rows(("V004", "2001", 1)), batch_no=1, batch_count=1)["inserted_rows"] == 1


def test_reapply_reseeds_and_clears_the_note_only_when_it_ran_clean(env, monkeypatch):
    from app.services import pend_alc_service as pas
    env["adjust"]["res"] = {"skipped": ["ARS_GRID_MJ_FAB"], "error": "rollup grids skipped: ARS_GRID_MJ_FAB"}
    out = _send(env, "MANUAL-E", _rows(("HU89", "1001", 3)), batch_no=1, batch_count=1)
    assert out["adjusted"] == {"ok": False, "skipped": ["ARS_GRID_MJ_FAB"],
                               "error": "rollup grids skipped: ARS_GRID_MJ_FAB"}
    calls = []
    monkeypatch.setattr(pas, "bootstrap_msa_pend_sync", lambda conn: calls.append("msa") or {"error": None})
    monkeypatch.setattr(pas, "bootstrap_grid_pend_sync",
                        lambda conn: calls.append("grid") or {"error": "ARS_GRID_MJ_FAB locked"})
    r1 = env["ep"].pend_alc_manual_upload_reapply("MANUAL-E", current_user=USER)
    assert r1["ok"] is False and calls == ["msa", "grid"]
    assert len(env["ep"].pend_alc_manual_upload_state("MANUAL-E", current_user=USER)["adjust_pending"]) == 1
    monkeypatch.setattr(pas, "bootstrap_grid_pend_sync", lambda conn: calls.append("grid") or {"error": None})
    r2 = env["ep"].pend_alc_manual_upload_reapply("MANUAL-E", current_user=USER)
    assert r2["ok"] is True
    assert env["ep"].pend_alc_manual_upload_state("MANUAL-E", current_user=USER)["adjust_pending"] == []


def test_check_reports_duplicates_and_the_big_store_rule(env, business_rule):
    ep = env["ep"]
    _send(env, "MANUAL-F", _rows(("HU89", "1001", 3)), batch_no=1, batch_count=1)
    body = ep.ManualCheckRequest(rows=[ep.ManualCheckRow(row=7, src_rdc="DH24", st_cd="hu89", article_number="1001",
                                                         alloc_qty="3"),
                                       ep.ManualCheckRow(row=8, src_rdc="DH24", st_cd="HU89", article_number="1002",
                                                         alloc_qty="3")],
                                 default_alloc_type="FRESH")
    out = ep.pend_alc_manual_check(body, current_user=None)
    assert out["duplicates"]["rows"] == 1 and out["duplicates"]["lines"][0]["row"] == 7
    assert out["big_store_lines"] == 0                                   # rule not set → never ask
    business_rule("MANUAL_BIG_STORE_LINES", "2000")
    assert ep.pend_alc_manual_check(body, current_user=None)["big_store_lines"] == 2000
    business_rule("MANUAL_BIG_STORE_LINES", "2000", active=False)
    assert ep.pend_alc_manual_check(body, current_user=None)["big_store_lines"] == 0


def test_an_old_client_without_session_or_batch_still_saves_once_with_one_log_row(env):
    out = _send(env, None, _rows(("HU89", "1001", 3)))
    sid = out["session_id"]
    assert sid.startswith("MANUAL-") and out["inserted_rows"] == 1
    ops = _ops(env, sid)
    assert len(ops) == 1 and ops[0][3]["batches"] == []
    # its lease is released (is_last_chunk defaults to True)
    assert _send(env, "MANUAL-G", _rows(("V001", "2001", 1)), batch_no=1, batch_count=1)["inserted_rows"] == 1


def test_the_delta_lists_a_skipped_msa_table(env):
    # the real apply_pend_alc_delta: no ARS_MSA_* tables here → all three listed as skipped; "error" stays as before
    # (grids only: 1SZ / BIN2BIN approve refuse on it) and the batch's "adjusted" says no through "skipped"
    from sqlalchemy import text
    with env["eng"].connect() as c:
        res = REAL_DELTA(c, [{"rdc": "DH24", "st_cd": "HU89", "article_number": "1001",
                                            "maj_cat": "M_JEANS", "gen_art_number": "100", "clr": "BLU",
                                            "alloc_qty": 3, "alloc_type": None}], sign=+1)
        assert c.execute(text("SELECT 1")).scalar() == 1
    assert {"ARS_MSA_TOTAL", "ARS_MSA_VAR_ART", "ARS_MSA_GEN_ART"} <= set(res["skipped"])
    assert res["error"] is None
    assert env["mub"].adjust_entry(res)["ok"] is False
