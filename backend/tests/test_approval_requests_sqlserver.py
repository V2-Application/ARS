"""
The engine's shared request store (services/approvals/requests.py + request_mail.py) on a real SQL Server:
submit → route → part writes per MAJ_CAT (Any one above, Step by step, All approve), admins and the
top-level approver write at once, return / resend (round 2), reject, withdraw, re-route, one open request
per key, mails and the review page's checks.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch database (local SQL Express, DATABASE=tempdb).
Every table is a session #temp table on one connection (statements rewritten to the #names, as in
test_cont_plan_sqlserver); a stand-in module (connector) keeps a little list table and writes to it;
people are stubbed; mails are recorded, nothing is sent.
"""
from __future__ import annotations

import os
import re
import sys
from urllib.parse import quote_plus

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.services.approvals import mail as amail  # noqa: E402
from app.services.approvals import request_mail as rmail  # noqa: E402
from app.services.approvals import requests as rq  # noqa: E402
from app.services.approvals import store  # noqa: E402
from app.services.approvals.connector import RequestConnector  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

LIST = "ZZT_DEMO_LIST"
OURS = [LIST, rq.REQ, rq.LINE, rq.LOG, rq.NOTIFY, *store.TABLES]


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
    _p("9000000001", "ajay", "Ajay", ["M_JEANS"]), _p("9000000002", "harsh", "Harsh", ["L_JEANS"]),
    _p("9000000003", "suresh", "Suresh"), _p("9000000004", "deepak", "Deepak", right=False),
    _p("9000000009", "boss", "Boss", roles=("ADMIN",)))}
M = {p["USERNAME"]: p["MOBILE"] for p in PEOPLE.values()}


class Demo(RequestConnector):
    """A stand-in module: a list of codes, each in a MAJ_CAT; a payload adds {code: MAJ_CAT} rows."""
    KEY = "DEMO"
    NAME = "Demo list"
    PAGE = "PAGE_DEMO"
    APPROVE_CODE = "PAGE_DEMO.APPROVE"
    LINK = "/demo"
    SCOPE_LABEL = "Kind"
    SCOPE_ANY = "Every kind"

    def people_by(self, mobiles=(), usernames=(), roles=()):
        ms, us, rs = set(mobiles), {str(u).lower() for u in usernames}, {str(r).upper() for r in roles}
        return {m: p for m, p in PEOPLE.items() if m in ms or p["USERNAME"] in us or rs & set(p["ROLES"])}

    def scopes(self, conn):
        return ["ADD"]

    def facts_of(self, datas, items):
        return {"SCOPES": ["ADD"], "MAJ_CATS": len(set(items))}

    def prepare(self, conn, payload, user, scope):
        if len(str(payload.get("remarks") or "")) < 3:
            raise rq.Refused("Remarks are required")
        lines = [{"KEY": code, "ITEM": mc, "DATA": {"CODE": code, "MAJ_CAT": mc}} for code, mc in payload["add"].items()]
        return {"LINES": lines, "FACTS": self.facts_of(None, [x["ITEM"] for x in lines]), "TITLE": f"{len(lines)} add",
                "SUMMARY": {"ADD": len(lines)}}

    def payload_of(self, lines, req):
        return {"add": {x["DATA"]["CODE"]: x["DATA"]["MAJ_CAT"] for x in lines}, "remarks": req.get("REMARKS")}

    def write(self, conn, req, lines, approved_by):
        if any(x["DATA"]["CODE"] == "BAD" for x in lines):
            raise ValueError("BAD cannot be written")
        for x in lines:
            conn.execute(text(f"INSERT INTO {LIST} (CODE, MAJ_CAT, BY_WHO) VALUES (:c, :m, :b)"),
                         {"c": x["DATA"]["CODE"], "m": x["DATA"]["MAJ_CAT"], "b": approved_by})
        return {"added": len(lines), "RESULT": f"w{len(lines)}"}

    def written_text(self, out):
        return f"{out.get('added', 0)} added"

    def line_columns(self):
        return [{"key": "CODE", "label": "CODE"}, {"key": "MAJ_CAT", "label": "MAJ_CAT"}]


C = Demo()
SENT: list = []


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

    def drop():
        with e.begin() as c:
            for t in OURS:
                c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))
    drop()
    with e.begin() as c:
        c.execute(text(f"CREATE TABLE {LIST} (CODE NVARCHAR(20), MAJ_CAT NVARCHAR(40), BY_WHO NVARCHAR(400))"))
        store.ensure_tables(c)
        s = store.write_set(c, {"CODE": "A", "NAME": "Planners", "ACTIVE": True, "LEVELS": [
            {"NAME": "Category planner", "MOBILES": [M["ajay"], M["harsh"]]}, {"NAME": "Head", "MOBILES": [M["suresh"]]}]},
            "t", "T", people=C.people_by, module_names={"DEMO": "Demo list"})
        e.set_id = s["SET_ID"]
    _rows(e, "ANY_ONE_ABOVE")
    yield e
    drop()
    e.dispose()


def _rows(e, engine_key, frm=1):
    with e.begin() as c:
        store.write_flows(c, C, [{"SCOPE": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "SET_ID": e.set_id,
                                  "ENGINE": engine_key, "FROM_LEVEL": frm, "ACTIVE": True}], "t", "T")


def _listed(e):
    with e.connect() as c:
        return {r[0]: r[2] for r in c.execute(text(f"SELECT CODE, MAJ_CAT, BY_WHO FROM {LIST} ORDER BY CODE")).fetchall()}


def _sub(e, add, user="deepak", roles=("PLANNER",)):
    return rq.submit(e, C, {"add": add, "remarks": "test change"}, user, user.title(), M.get(user, ""), list(roles))


def _dec(e, rid, user, action="APPROVE", comment="", roles=("PLANNER",)):
    return rq.decide(e, C, user, user.title(), list(roles), rid, action, comment, M.get(user, ""))


TWO = {"C1": "M_JEANS", "C2": "L_JEANS"}


def test_any_one_above_writes_each_part_at_once_and_mails(eng):
    r = _sub(eng, TWO)
    assert r["STATUS"] == "PARKED" and r["ENGINE_NAME"] == "Any one above" and r["SET_TEXT"] == "A · Planners"
    own = [s for s in SENT if "waiting for your approval" in s[2]]
    assert sorted(x[0][0] for x in own) == ["ajay@x", "harsh@x", "suresh@x"]
    assert "/api/v1/approvals/mail/decide?t=" in own[0][3]
    r = _dec(eng, r["REQ_ID"], "ajay")
    assert _listed(eng) == {"C1": "Ajay (9000000001)"} and r["STATUS"] == "PARKED" and r["LEFT"] == ["L_JEANS"]
    with pytest.raises(PermissionError, match="Nothing of REQ-1 still waiting is in your data scope"):
        _dec(eng, r["REQ_ID"], "ajay")
    r = _dec(eng, r["REQ_ID"], "harsh")
    assert r["STATUS"] == "APPLIED" and set(_listed(eng)) == {"C1", "C2"}
    assert any("approved by Harsh" in s[2] and s[0] == ("deepak@x",) for s in SENT)


def test_step_by_step_moves_on_and_the_last_level_writes(eng):
    _rows(eng, "STEP_BY_STEP")
    r = _sub(eng, TWO)
    rid = r["REQ_ID"]
    with pytest.raises(PermissionError, match="your level comes after it"):
        _dec(eng, rid, "suresh")
    _dec(eng, rid, "ajay")
    r = _dec(eng, rid, "harsh")
    assert r["STEP"] == 2 and _listed(eng) == {} and "Level 2" in r["WAITING_FOR"]
    assert any("waiting for your approval (step 2 of 2)" in s[2] and s[0] == ("suresh@x",) for s in SENT)
    r = _dec(eng, rid, "suresh")
    assert r["STATUS"] == "APPLIED"
    assert _listed(eng) == {"C1": "Ajay (9000000001), Suresh (9000000003)", "C2": "Harsh (9000000002), Suresh (9000000003)"}


def test_all_approve_writes_once_every_level_holds_it(eng):
    _rows(eng, "ALL_APPROVE")
    rid = _sub(eng, TWO)["REQ_ID"]
    _dec(eng, rid, "suresh")
    assert _listed(eng) == {}
    _dec(eng, rid, "ajay")
    assert set(_listed(eng)) == {"C1"}
    assert _dec(eng, rid, "harsh")["STATUS"] == "APPLIED"


def test_admin_and_top_level_approver_write_at_once(eng):
    r = _sub(eng, {"C1": "M_JEANS"}, "boss", ("ADMIN",))
    assert r["STATUS"] == "APPLIED" and r["DIRECT"] == "an admin"
    r = _sub(eng, {"C2": "L_JEANS"}, "suresh")
    assert r["STATUS"] == "APPLIED" and r["DIRECT"].startswith("the top-level approver")
    assert any("written without approval by the top-level approver" in s[2] and s[0] == ("boss@x",) for s in SENT)


def test_one_open_request_per_key(eng):
    _sub(eng, TWO)
    with pytest.raises(rq.Refused, match=r"C1 \(REQ-1\)"):
        _sub(eng, {"C1": "M_JEANS"})


def test_return_resend_round_two_and_dead_link(eng):
    rid = _sub(eng, TWO)["REQ_ID"]
    with pytest.raises(ValueError, match="Say why"):
        _dec(eng, rid, "harsh", "RETURN")
    r = _dec(eng, rid, "harsh", "RETURN", "wrong MAJ_CAT")
    assert r["STATUS"] == "RETURNED" and r["RETURN_COMMENT"] == "wrong MAJ_CAT"
    with pytest.raises(rq.Refused, match="reply"):
        rq.resubmit(eng, C, rid, "deepak", "Deepak", M["deepak"], ["PLANNER"], None, "")
    r = rq.resubmit(eng, C, rid, "deepak", "Deepak", M["deepak"], ["PLANNER"], None, "checked")
    assert r["STATUS"] == "PARKED" and r["ROUND"] == 2
    # a link of round 1 is dead
    with eng.connect() as conn:
        t = {"k": "DEMO", "r": rid, "m": M["ajay"], "s": "20000101000000000000"}
        with pytest.raises(amail.BadLink, match="sent again"):
            rmail.check(conn, C, t)


def test_a_write_that_fails_rolls_back_the_approval(eng):
    rid = _sub(eng, {"BAD": "M_JEANS"})["REQ_ID"]
    with pytest.raises(ValueError, match="BAD cannot be written — return it"):
        _dec(eng, rid, "ajay")
    with eng.connect() as conn:
        assert rq._approvals(conn, rq._req(conn, rid)) == []


def _gone(e, tables):
    with e.begin() as c:
        for t in tables:
            c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))


def test_a_refused_first_submit_keeps_the_request_tables(eng):
    # a database without the request tables yet (first deploy), this process never made them
    _gone(eng, [rq.REQ, rq.LINE, rq.LOG, rq.NOTIFY])
    with eng.begin() as c:
        c.execute(text(f"DELETE FROM {store.FLOW}"))
    with pytest.raises(ValueError, match="Approval is not set up for Demo list"):
        _sub(eng, TWO)
    with eng.connect() as conn:
        assert rq._exists(conn, rq.REQ) and rq._exists(conn, rq.LINE)
    _rows(eng, "ANY_ONE_ABOVE")
    r = _sub(eng, TWO)
    assert r["STATUS"] == "PARKED" and r["REQ_ID"] == 1


def test_a_refused_first_submit_on_an_empty_database(eng):
    # no approval table at all: the Settings › Approvals tables made by the first submit stay too
    _gone(eng, [rq.REQ, rq.LINE, rq.LOG, rq.NOTIFY, *store.TABLES])
    with pytest.raises(ValueError, match="Approval is not set up for Demo list"):
        _sub(eng, TWO)
    with eng.begin() as c:  # an admin adds a set + row on Settings › Approvals
        store.ready(c, C)
        s = store.write_set(c, {"CODE": "A", "NAME": "Planners", "ACTIVE": True, "LEVELS": [
            {"NAME": "Category planner", "MOBILES": [M["ajay"], M["harsh"]]}, {"NAME": "Head", "MOBILES": [M["suresh"]]}]},
            "t", "T", people=C.people_by, module_names={"DEMO": "Demo list"})
        eng.set_id = s["SET_ID"]
    _rows(eng, "ANY_ONE_ABOVE")
    r = _sub(eng, TWO)
    assert r["STATUS"] == "PARKED" and r["SET_TEXT"] == "A · Planners"


def test_withdraw_reject_reroute_and_lists(eng):
    rid = _sub(eng, TWO)["REQ_ID"]
    r = rq.reroute(eng, C, "boss", "Boss", rid, M["boss"])
    assert r["STATUS"] == "PARKED" and any(x["ACTION"] == "REROUTE" for x in r["log"])
    with eng.connect() as conn:
        mine = rq.list_requests(conn, C, "deepak", ["PLANNER"], M["deepak"], "mine")
        todo = rq.list_requests(conn, C, "ajay", ["PLANNER"], M["ajay"], "approve")
        all_ = rq.approval_requests(conn, C)
        bell = rq.inbox(conn, C, "ajay", ["PLANNER"], M["ajay"], todo)
        keys = rq.waiting_keys(conn, C)
    assert [x["REQ_ID"] for x in mine] == [rid] and todo[0]["YOUR_PART"].startswith("M_JEANS")
    assert all_[0]["SET"] == "A · Planners" and all_[0]["CAN_REROUTE"] and keys == {"C1": rid, "C2": rid}
    assert bell[0]["KIND"] == "approve" and bell[0]["LINK"] == f"/demo?tab=approve&req={rid}"
    r = rq.withdraw(eng, C, "deepak", "Deepak", rid, M["deepak"])
    assert r["STATUS"] == "WITHDRAWN"
    rid2 = _sub(eng, {"C3": "M_JEANS"})["REQ_ID"]
    assert _dec(eng, rid2, "ajay", "REJECT", "no")["STATUS"] == "REJECTED"
    with pytest.raises(PermissionError, match="rejected"):
        _dec(eng, rid2, "suresh")
