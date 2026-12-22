"""
Manual Entry on the approval engine, end to end on a real SQL Server (2026-12-11): a planner's upload becomes one
request with a line per MAJ_CAT; each approver approves the MAJ_CATs of their data scope and those rows are written
to pending at once (REMARKS "REQ-<n>…", rows over the check "APPROVED AS IS"); a data error at approval time
refuses it and writes nothing; an admin's send is written at once; the lists read without the lines' rows.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch database (local SQL Express, DATABASE=tempdb).
Every table is a session #temp table on one connection (as test_approval_requests_sqlserver); the stock / need
check and the pending writer are stubbed (the writer inserts into a #temp pending table on the engine's
transaction); people are stubbed; mails are recorded, nothing is sent.
"""
from __future__ import annotations

import os
import re
import sys
from urllib.parse import quote_plus

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.services import manual_pend_check as mpc  # noqa: E402
from app.services import pend_alc_service as pas  # noqa: E402
from app.services import sz1_approve_service as sz1  # noqa: E402
from app.services.approvals import mail as amail  # noqa: E402
from app.services.approvals import request_mail as rmail  # noqa: E402
from app.services.approvals import requests as rq  # noqa: E402
from app.services.approvals import store  # noqa: E402
from app.services.approvals.connectors.manual_pend import ManualPend  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

PEND = "ZZT_MANUAL_PEND"
OURS = [PEND, rq.REQ, rq.LINE, rq.LOG, rq.NOTIFY, *store.TABLES]


def _rewrite(sql: str) -> str:
    for t in sorted(OURS, key=len, reverse=True):
        sql = sql.replace(f"OBJECT_ID('dbo.{t}', 'U')", f"OBJECT_ID('tempdb..#{t}')")
        sql = re.sub(rf"\bdbo\.{t}\b", f"#{t}", sql)
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w']){t}\b", f"#{t}", sql)
    return sql


class _Scope:
    def __init__(self, mcs=None):
        self.majcats = None if mcs is None else frozenset(m.upper() for m in mcs)
        self.unlimited = mcs is None

    def allows(self, majcat=None, store=None):
        return self.majcats is None or str(majcat).upper() in self.majcats


def _p(mobile, user, name, mcs=None, right=True, roles=("PLANNER",)):
    return {"MOBILE": mobile, "USERNAME": user, "NAME": name, "EMAIL": f"{user}@x", "ACTIVE": True,
            "ROLES": list(roles), "CAN_APPROVE": right, "SCOPE": _Scope(mcs)}


PEOPLE = {p["MOBILE"]: p for p in (
    _p("9000000001", "ajay", "Ajay", ["M_JEANS"]), _p("9000000002", "harsh", "Harsh", ["L_KURTI"]),
    _p("9000000003", "suresh", "Suresh"), _p("9000000004", "deepak", "Deepak", right=False),
    _p("9000000009", "boss", "Boss", roles=("ADMIN",)))}
M = {p["USERNAME"]: p["MOBILE"] for p in PEOPLE.values()}


class Manual(ManualPend):
    def people_by(self, mobiles=(), usernames=(), roles=()):
        ms, us, rs = set(mobiles), {str(u).lower() for u in usernames}, {str(r).upper() for r in roles}
        return {m: p for m, p in PEOPLE.items() if m in ms or p["USERNAME"] in us or rs & set(p["ROLES"])}


C = Manual()
SENT: list = []
# article → (MAJ_CAT, errors): [] = OK, NO_STOCK = over the check (approvable), NO_STORE = data error
OUTCOME: dict = {}


def fake_check(conn, rows, default_alloc_type=None):
    lines = []
    for r in rows:
        mc, errs = OUTCOME[r["article_number"]]
        lines.append({"row": r["row"], "status": "ERROR" if errs else "OK", "errors": errs,
                      "error_text": "; ".join(f"{e} text" for e in errs), "src_rdc": r.get("src_rdc") or "DW01",
                      "st_cd": r["st_cd"], "article_number": r["article_number"], "alloc_qty": float(r["alloc_qty"]),
                      "maj_cat": mc, "gen_art_number": "", "clr": "", "remarks": r.get("remarks"),
                      "stock_type": r.get("alloc_type") or "FRESH", "can_approve": bool(errs) and mpc.can_approve(errs)})
    return {"lines": lines}


def fake_write(conn, rows, session_id=None):
    assert isinstance(conn, sz1.NoCommit)
    for r in rows:
        conn.execute(text(f"INSERT INTO {PEND} (SESSION_ID, ST_CD, ARTICLE, MAJ_CAT, QTY, REMARKS) "
                          "VALUES (:s, :st, :a, :m, :q, :r)"),
                     {"s": session_id, "st": r["st_cd"], "a": r["article_number"], "m": r["maj_cat"],
                      "q": r["alloc_qty"], "r": r["remarks"]})
    return {"inserted": len(rows), "inserted_ids": [], "msa_adjusted": {}}


@pytest.fixture()
def eng(monkeypatch):
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(e, "before_cursor_execute", retval=True)
    def _hook(c, cursor, statement, parameters, context, executemany):
        return _rewrite(statement), parameters

    def exists(c, name):
        return bool(c.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"tempdb..#{name}"}).scalar())

    monkeypatch.setattr(rq, "_exists", exists)
    monkeypatch.setattr(store, "_exists", exists)
    monkeypatch.setattr(rq, "_READY", set())
    monkeypatch.setattr(store, "_READY", set())
    monkeypatch.setattr(rmail, "SYNC", True)
    SENT.clear()
    monkeypatch.setattr(rmail, "deliver", lambda to, cc, s, b, a=None: (SENT.append((tuple(to), tuple(cc), s, b)), ("SENT", None))[1])
    monkeypatch.setattr(amail, "base_url", lambda: "http://ars")
    monkeypatch.setattr(mpc, "check_manual_rows", fake_check)
    monkeypatch.setattr(mpc, "take_lock", lambda conn: True)
    monkeypatch.setattr(mpc, "release_lock", lambda conn: None)
    monkeypatch.setattr(pas, "write_manual_pend_alc", fake_write)
    monkeypatch.setattr(pas, "log_operation", lambda conn, **k: None)
    OUTCOME.clear()
    OUTCOME.update({"A1": ("M_JEANS", []), "A2": ("M_JEANS", ["NO_STOCK"]), "A3": ("L_KURTI", []),
                    "A4": ("L_KURTI", [])})

    def drop():
        with e.begin() as c:
            for t in OURS:
                c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))
    drop()
    with e.begin() as c:
        c.execute(text(f"CREATE TABLE {PEND} (SESSION_ID NVARCHAR(100), ST_CD NVARCHAR(20), ARTICLE NVARCHAR(40), "
                       "MAJ_CAT NVARCHAR(40), QTY FLOAT, REMARKS NVARCHAR(500))"))
        store.ensure_tables(c)
        s = store.write_set(c, {"CODE": "A", "NAME": "Planners", "ACTIVE": True, "LEVELS": [
            {"NAME": "Category planner", "MOBILES": [M["ajay"], M["harsh"]]}, {"NAME": "Head", "MOBILES": [M["suresh"]]}]},
            "t", "T", people=C.people_by, module_names={"MANUAL_PEND": "Manual Entry"})
        store.write_flows(c, C, [{"SCOPE": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "SET_ID": s["SET_ID"],
                                  "ENGINE": "ANY_ONE_ABOVE", "FROM_LEVEL": 1, "ACTIVE": True}], "t", "T")
    yield e
    drop()
    e.dispose()


def _row(n, art, qty=10, st="S001", rmk=None):
    return {"row": n, "src_rdc": "DW01", "st_cd": st, "article_number": art, "alloc_qty": str(qty), "remarks": rmk}


ROWS = [_row(1, "A1", 10, rmk="festive"), _row(2, "A2", 7, st="S002"), _row(3, "A3", 5), _row(4, "A4", 4, st="S003")]


def _sub(e, rows=ROWS, user="deepak", roles=("PLANNER",), include_over=True):
    return rq.submit(e, C, {"rows": rows, "include_over": include_over, "remarks": "festive top up"},
                     user, user.title(), M.get(user, ""), list(roles))


def _dec(e, rid, user, action="APPROVE", comment="", roles=("PLANNER",)):
    return rq.decide(e, C, user, user.title(), list(roles), rid, action, comment, M.get(user, ""))


def _pend(e):
    with e.connect() as c:
        return [tuple(r) for r in c.execute(text(f"SELECT ARTICLE, MAJ_CAT, QTY, REMARKS, SESSION_ID FROM {PEND} "
                                                 "ORDER BY ARTICLE")).fetchall()]


def test_each_approver_writes_their_maj_cats(eng):
    r = _sub(eng)
    rid = r["REQ_ID"]
    assert r["STATUS"] == "PARKED" and _pend(eng) == []
    assert sorted(x[0][0] for x in SENT if "waiting for your approval" in x[2]) == ["ajay@x", "harsh@x", "suresh@x"]
    r = _dec(eng, rid, "ajay")                               # M_JEANS only
    got = _pend(eng)
    assert [(a, m, q) for a, m, q, _, _ in got] == [("A1", "M_JEANS", 10.0), ("A2", "M_JEANS", 7.0)]
    assert got[0][3] == f"REQ-{rid}: festive" and got[1][3] == f"REQ-{rid} APPROVED AS IS (NO STOCK)"
    assert got[0][4].startswith("MANUAL-") and f"-REQ{rid}-" in got[0][4]
    assert r["STATUS"] == "PARKED" and r["LEFT"] == ["L_KURTI"]
    r = _dec(eng, rid, "harsh")
    assert r["STATUS"] == "APPLIED" and [x[0] for x in _pend(eng)] == ["A1", "A2", "A3", "A4"]
    with eng.connect() as conn:                              # the lists read the lines without their rows
        lst = rq.list_requests(conn, C, "deepak", ["PLANNER"], M["deepak"], "mine")
    assert lst[0]["REQ_ID"] == rid and lst[0]["STATUS"] == "APPLIED"


def test_a_data_error_at_approval_writes_nothing(eng):
    rid = _sub(eng)["REQ_ID"]
    OUTCOME["A1"] = ("M_JEANS", ["NO_STORE"])                # the store was closed after the send
    with pytest.raises(ValueError, match="data error now"):
        _dec(eng, rid, "ajay")
    assert _pend(eng) == []
    with eng.connect() as conn:
        assert rq._approvals(conn, rq._req(conn, rid)) == []


def test_rows_over_the_check_are_refused_unless_sent_with_them(eng):
    with pytest.raises(rq.Refused, match="no longer pass the stock / MAJ_CAT need check"):
        _sub(eng, include_over=False)
    rid = _sub(eng, [ROWS[0], ROWS[2]], include_over=False)["REQ_ID"]
    assert _sub(eng, [ROWS[0]])["REQ_ID"] != rid             # rows waiting in a request never block a new send


def test_an_admin_send_is_written_at_once(eng):
    r = _sub(eng, user="boss", roles=("ADMIN",))
    assert r["STATUS"] == "APPLIED" and r["DIRECT"] == "an admin" and len(_pend(eng)) == 4


def test_the_top_level_approver_writes_their_own_rows_over_the_check(eng):
    r = _sub(eng, user="suresh")
    assert r["STATUS"] == "APPLIED" and r["DIRECT"].startswith("the top-level approver")
    assert sum(1 for x in _pend(eng) if "APPROVED AS IS" in x[3]) == 1


def test_return_and_resend_sends_the_same_rows(eng):
    rid = _sub(eng)["REQ_ID"]
    _dec(eng, rid, "harsh", "RETURN", "split S003 qty")
    r = rq.resubmit(eng, C, rid, "deepak", "Deepak", M["deepak"], ["PLANNER"], None, "kept as is")
    assert r["STATUS"] == "PARKED" and r["ROUND"] == 2
    _dec(eng, rid, "suresh")                                 # Head: every MAJ_CAT
    assert len(_pend(eng)) == 4
