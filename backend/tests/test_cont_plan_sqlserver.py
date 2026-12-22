"""Reports › CONT% Plan on a real SQL Server: plans, requests, levels, apply, history,
dated changes, upload and the e-mail after every transaction.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch database (local SQL
Express, DATABASE=tempdb). Every table — plan tables, store master, request tables —
is a session #temp table on one connection: statements are rewritten to the #names,
and the service's table lookups (_exists / _cols / _plan_tables) read tempdb.
E-mails go inline to a fake people directory and a recording deliver — nothing is sent.
Approvers are named by mobile (PEOPLE) in approval sets (services/approvals, #temp too);
_only() turns level rules of the older shape into sets + CONT% Plan rows (approvals.migrate);
by default set A level 1 'Approval' names chk, planner and head, engine Any one above.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import timedelta
from urllib.parse import quote_plus

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.core.ist_time import now_ist as _real_now  # noqa: E402
from app.services import cont_plan as cp  # noqa: E402
from app.services import cont_plan_sf as cps  # noqa: E402
from app.services import cont_plan_mailact as mailact  # noqa: E402
from app.services import cont_plan_notify as notify  # noqa: E402
from app.services import cont_plan_people as cpp  # noqa: E402
from app.services.approvals import flow, migrate, registry, store  # noqa: E402
from app.services.rls_scope import UNLIMITED, Scope  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

FIT, RNG, SZ, MRG = "Master_CONT_FIT", "Master_CONT_RNG_SEG", "Master_CONT_SZ", "Master_CONT_MERGE_RNG_SEG"
GDT = "GD_SF_CONT_NEW_PLANS"                         # a Get Data job's table (Snowflake → Rep_Data)
SFT = "SF_CONT_FIT"                                  # FIT's monthly plan job table (Get Data, wide by month)
GDV = "GD_VIEW"                                      # Get Data's own list of the views it made
OURS = [FIT, RNG, SZ, MRG, GDT, SFT, GDV, cp.STORE_MASTER, cp.REQ, cp.LINE, cp.LOG, cp.HIST, cp.LEVELS, cp.PERIOD, cp.NOTIFY,
        cps.SRC, cps.RUN, cps.GD_RUN, *store.TABLES]
PEOPLE = {  # user name: (mobile, Approve right, data scope); role PLANNER = planner
    "maker": ("9000000001", True, None), "chk": ("9000000002", True, None), "planner": ("9000000003", True, None),
    "head": ("9000000004", True, None), "ann": ("9000000005", True, None), "bob": ("9000000006", True, None),
    "viewer": ("9000000007", False, None),                                    # no Approve right
    "narrow": ("9000000008", True, Scope(stores=frozenset({"S2"}))),          # data scope: store S2 only
    "s1only": ("9000000009", True, Scope(stores=frozenset({"S1"}))),          # data scope: store S1 only
    "boss": ("9000000010", True, None),                                       # role ADMIN (see _people)
}
REAL_DELIVER = notify.deliver
SENT: list = []                                     # (to, cc, subject) of every e-mail "sent"
ATTS: list = []                                     # their attachments
BODIES: list = []                                   # their html


def M(u):
    """A test user's mobile."""
    return PEOPLE[u][0]
STORES = [("S1", "ONE", "R1"), ("S2", "TWO", "R1"), ("S3", "THREE", "R2")]
FIT_ROWS = [  # ST_CD, MAJ_CAT, FIT, CONT
    ("CO", "MJ", "SLIM", 0.3), ("CO", "MJ", "LOOSE", 0.7),
    ("S1", "MJ", "SLIM", 0.65), ("S1", "MJ", "LOOSE", 0.37),             # 102%
    ("S2", "MJ", "SLIM", 0.5), ("S2", "MJ", "LOOSE", 0.5),
    ("CO", "MK", "A", 0.6), ("CO", "MK", "B", 0.4),
]
RNG_ROWS = [("CO", "MJ", "E", "0.6"), ("CO", "MJ", "V", "0.4"), ("S1", "MJ", "E", "1"), ("S1", "MJ", "V", "0")]
SZ_ROWS = [("S1", "MJ", "A", 1), ("S1", "MJ", "S", 0.5), ("S1", "MJ", "M", 0.5), ("S1", "MJ", "28", 0),
           ("CO", "MJ", "A", 1), ("CO", "MJ", "S", 0.4), ("CO", "MJ", "M", 0.6)]


def _rewrite(sql: str) -> str:
    for t in sorted(OURS, key=len, reverse=True):
        sql = sql.replace(f"OBJECT_ID('dbo.{t}', 'U')", f"OBJECT_ID('tempdb..#{t}')")
        sql = re.sub(rf"\bdbo\.{t}\b", f"#{t}", sql)
        sql = re.sub(rf"\[{t}\]", f"[#{t}]", sql)
        sql = re.sub(rf"(?<![#.\w']){t}\b", f"#{t}", sql)
    return sql


def _drop(c):
    for t in OURS:
        c.execute(text(f"IF OBJECT_ID('tempdb..#{t}') IS NOT NULL DROP TABLE #{t}"))


@pytest.fixture()
def eng(monkeypatch):
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import StaticPool
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + quote_plus(DSN), poolclass=StaticPool)

    @event.listens_for(e, "before_cursor_execute", retval=True)
    def _hook(c, cursor, statement, parameters, context, executemany):
        return _rewrite(statement), parameters

    def exists(c, name):
        return name if c.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"tempdb..#{name}"}).scalar() else None

    def cols(c, name):
        return {n.upper(): (n, t.lower()) for n, t in c.execute(text(
            "SELECT c.name, t.name FROM tempdb.sys.columns c JOIN tempdb.sys.types t ON t.user_type_id = c.user_type_id "
            "WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id"), {"t": f"tempdb..#{name}"}).fetchall()}

    monkeypatch.setattr(cp, "_exists", exists)
    monkeypatch.setattr(store, "_exists", lambda c, name: bool(exists(c, name)))
    monkeypatch.setattr(store, "_READY", set())         # the #temp tables are new in every test
    monkeypatch.setattr(cp, "_cols", cols)
    monkeypatch.setattr(cp, "_plan_tables", lambda c: [t for t in (FIT, MRG, RNG, SZ) if exists(c, t)])
    SENT.clear()
    BODIES.clear()
    ATTS.clear()
    monkeypatch.setattr(notify, "SYNC", True)
    monkeypatch.setattr(cpp, "people", _people)
    monkeypatch.setattr(notify, "deliver", lambda to, cc, s, b, att=None: SENT.append((to, cc, s)) or BODIES.append(b)
                        or ATTS.append(att) or ("SENT", None))
    monkeypatch.setattr(notify, "_app_url", lambda: "")
    monkeypatch.setitem(notify.ORIGIN, "url", "")
    monkeypatch.setattr(mailact, "_secret", lambda: b"test-key")   # never the installation's APP_ENC_KEY
    monkeypatch.setattr(cp, "CODE_LEN", 2)              # the test stores are S1, S2, S3 (real ones: 4 letters)
    with e.begin() as c:
        _drop(c)
        c.execute(text(f"CREATE TABLE [{cp.STORE_MASTER}] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), RDC NVARCHAR(10))"))
        c.execute(text(f"INSERT INTO [{cp.STORE_MASTER}] VALUES (:s, :n, :r)"), [{"s": s, "n": n, "r": r} for s, n, r in STORES])
        c.execute(text(f"CREATE TABLE [{FIT}] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), SUB_DIV NVARCHAR(20), MAJ_CAT NVARCHAR(50), "
                       f"FIT NVARCHAR(50), CONT FLOAT, UPLOAD_DATETIME DATETIME)"))
        c.execute(text(f"INSERT INTO [{FIT}] (ST_CD, SUB_DIV, MAJ_CAT, FIT, CONT) VALUES (:s, 'SD1', :m, :v, :c)"),
                  [{"s": s, "m": m, "v": v, "c": cc} for s, m, v, cc in FIT_ROWS])
        c.execute(text(f"CREATE TABLE [{RNG}] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), SUB_DIV NVARCHAR(20), MAJ_CAT NVARCHAR(50), "
                       f"RNG_SEG NVARCHAR(10), CONT NVARCHAR(MAX), UPLOAD_DATETIME DATETIME)"))
        c.execute(text(f"INSERT INTO [{RNG}] (ST_CD, SUB_DIV, MAJ_CAT, RNG_SEG, CONT) VALUES (:s, 'SD1', :m, :v, :c)"),
                  [{"s": s, "m": m, "v": v, "c": cc} for s, m, v, cc in RNG_ROWS])
        c.execute(text(f"CREATE TABLE [{SZ}] (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), SZ NVARCHAR(10), CONT FLOAT)"))
        c.execute(text(f"INSERT INTO [{SZ}] VALUES (:s, :m, :v, :c)"), [{"s": s, "m": m, "v": v, "c": cc} for s, m, v, cc in SZ_ROWS])
        c.execute(text(f"CREATE TABLE [{MRG}] (ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), MERGE_RNG_SEG NVARCHAR(10), "
                       f"CONT FLOAT, derived_at DATETIME)"))
    cp._cache.clear()
    # set A, level 1 'Approval': employees chk, planner and head; one CONT% Plan row 'Every grid · Any change'
    _only(e, {"LEVEL": 1, "NAME": "Approval", "APPROVER_MOBILES": [M("chk"), M("planner"), M("head")]})
    yield e
    with e.begin() as c:
        _drop(c)
    e.dispose()


def _people(mobiles=(), usernames=(), roles=()):
    """The fake rbac_users: by mobile, user name, or role (PLANNER = planner)."""
    ms = {cpp.mobile_key(m) for m in mobiles}
    us = {str(u).strip().lower() for u in usernames}
    rs = {str(r).upper() for r in roles}
    return {m: {"MOBILE": m, "USERNAME": u, "NAME": u.title(), "EMAIL": f"{u}@t", "ACTIVE": True,
                "ROLES": ["PLANNER"] if u == "planner" else ["ADMIN"] if u == "boss" else [], "CAN_APPROVE": ok,
                "SCOPE": sc or UNLIMITED}
            for u, (m, ok, sc) in PEOPLE.items() if m in ms or u in us or ("PLANNER" in rs and u == "planner")
            or (rs & {"ADMIN", "SUPER_ADMIN"} and u == "boss")}


def _waiting():
    """(approvers mailed with their own review link, people told without one) of the last mails
    of a request waiting for a level (one mail per approver, then one to the others)."""
    subj, tail = SENT[-1][2], []
    for i in range(len(SENT) - 1, -1, -1):
        if SENT[i][2] != subj:
            break
        tail.append(i)
    own = sorted(SENT[i][0][0] for i in tail if ATTS[i])           # an approver's own mail carries the comparison
    told = sorted(e for i in tail if not ATTS[i] for e in SENT[i][0])
    return own, told


def _split(v):
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _only(eng, *rules, engine=None):
    """Only these level rules (the older CONT% shape: LEVEL, NAME, GRID, WHEN_RULE, THRESHOLD,
    APPROVER_MOBILES / _ROLES) — as approval sets + CONT% Plan rows (approvals.migrate), every
    earlier set and row gone; engine = another engine on every row."""
    rules = [{"ID": i, "GRID": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "ACTIVE": True, **r,
              "MOBILES": [cpp.mobile_key(m) for m in r.get("APPROVER_MOBILES") or []],
              "ROLES": _split(r.get("APPROVER_ROLES")), "USERS": _split(r.get("APPROVER_USERS"))}
             for i, r in enumerate(rules, start=1)]
    sets, rows, _ = migrate.from_rules(rules, "CONT% Plan",
                                       lambda users, roles: [p["MOBILE"] for p in _people(usernames=users, roles=roles).values()])
    con = registry.get("CONT_PLAN")
    with eng.begin() as c:
        store.ensure_tables(c)
        for t in (store.FLOW, store.MEMBER, store.LEVEL, store.SET):
            c.execute(text(f"DELETE FROM [{t}]"))
        ids = [store.write_set(c, {"CODE": chr(65 + i), "NAME": s["NAME"], "LEVELS": s["LEVELS"]}, "admin", check=False)["SET_ID"]
               for i, s in enumerate(sets)]
        store.write_flows(c, con, [{"SORT": i, "SCOPE": r["SCOPE"], "WHEN_RULE": r["WHEN_RULE"], "THRESHOLD": r["THRESHOLD"],
                                    "SET_ID": ids[r["SET"]], "ENGINE": engine or r["ENGINE"], "FROM_LEVEL": r["FROM_LEVEL"],
                                    "ACTIVE": True} for i, r in enumerate(rows, start=1)], "admin", check=False)


def _clock(monkeypatch, days):
    """The service's clock some days on (the e-mail log keeps the real one)."""
    monkeypatch.setattr(cp, "now_ist", lambda: _real_now() + timedelta(days=days))


def _today():
    return cp.now_ist().date()


def _fit(e, st, mc="MJ"):
    with e.connect() as c:
        return {v: x for v, x in c.execute(text(f"SELECT FIT, CONT FROM [{FIT}] WHERE ST_CD = :s AND MAJ_CAT = :m"),
                                           {"s": st, "m": mc}).fetchall()}


def _dated(e, maker, st, mc, vals, vf, vt):
    rid = cp.add_plans(e, maker, None, "FIT", mc, [st], vals)["REQ_ID"]
    cp.submit(e, maker, None, rid, "dated", cp.DATED, vf, vt)
    return cp.decide(e, "chk", None, [], rid, "APPROVE")


def test_grids_and_plans(eng):
    with eng.connect() as c:
        gs = {g["GRID"]: g for g in cp.grids(c)}
        assert set(gs) == {"FIT", "RNG_SEG", "SZ"}                       # MERGE_ (derived_at) left out
        assert gs["RNG_SEG"]["CONT_TYPE"] == "nvarchar" and gs["FIT"]["VALUE_COL"] == "FIT"
        d = cp.plans(c, gs["FIT"], "mj")
        assert d["values"] == ["LOOSE", "SLIM"]                          # CO's biggest share first
        rows = {r["ST_CD"]: r for r in d["rows"]}
        assert [r["ST_CD"] for r in d["rows"]] == ["CO", "S1", "S2", "S3"]
        assert (rows["S1"]["OK"], rows["S1"]["TOTAL"], rows["S1"]["KIND"]) == (False, 1.02, "OWN")
        assert rows["S3"]["KIND"] == "USES_CO" and rows["S3"]["VALUES"] == {"SLIM": 0.3, "LOOSE": 0.7}
        assert d["summary"] == {"PLANS": 3, "NOT_100": 1, "USES_CO": 1, "PARKED": 0}
        assert {r["MAJ_CAT"]: r["NOT_100"] for r in cp.majcats(c, gs["FIT"])} == {"MJ": 1, "MK": 0}
        sz = {r["ST_CD"]: r for r in cp.plans(c, gs["SZ"], "MJ")["rows"]}
        assert sz["S1"]["OK"] and sz["S1"]["SETS"] == {"FREE": 1.0, "LETTER": 1.0, "NUMERIC": 0.0}


def test_maker_checker_one_level(eng):
    with pytest.raises(ValueError, match="not 100%"):
        cp.add_plans(eng, "maker", "Maker", "FIT", "MJ", ["S1"], {"SLIM": 64, "LOOSE": 37})
    d = cp.add_plans(eng, "maker", "Maker", "FIT", "MJ", ["S1"], {"SLIM": 63, "LOOSE": 37})
    rid = d["REQ_ID"]
    assert d["STATUS"] == "DRAFT" and d["PLANS"] == 1
    p = d["plans"][0]
    assert {x["VALUE"]: (x["WAS"], x["NEW"]) for x in p["VALUES"]} == {"SLIM": (0.65, 0.63), "LOOSE": (0.37, 0.37)}
    with pytest.raises(ValueError, match="Remarks"):
        cp.submit(eng, "maker", "Maker", rid, "")
    d = cp.submit(eng, "maker", "Maker", rid, "fix 102%")
    assert d["STATUS"] == "PARKED" and [x["NAME"] for x in d["LEVELS"]] == ["Approval"]
    assert _fit(eng, "S1")["SLIM"] == 0.65                               # parked: the table is untouched
    with eng.connect() as c:
        assert cp.plans(c, cp.grid(c, "FIT"), "MJ")["summary"]["PARKED"] == 1
    with pytest.raises(PermissionError, match="someone else approves"):
        cp.decide(eng, "maker", "Maker", ["PLANNER"], rid, "APPROVE")
    with pytest.raises(PermissionError, match="approved by one of: Chk \\(9000000002\\), Head \\(9000000004\\), "
                                              "Planner \\(9000000003\\)"):
        cp.decide(eng, "bob", "Bob", [], rid, "APPROVE")                   # not named at the level
    d = cp.decide(eng, "chk", "Checker", [], rid, "APPROVE", mobile=M("chk"))
    assert d["STATUS"] == "APPLIED" and d["applied"] == {"grid": "FIT", "table": FIT, "plans": 1, "values": 1}
    assert _fit(eng, "S1") == {"SLIM": 0.63, "LOOSE": 0.37}
    with eng.connect() as c:
        h = cp.history(c, "FIT", "MJ", "S1")
    # the approver as Name (mobile): names repeat, mobiles do not
    assert [(x["VALUE"], x["FROM_CONT"], x["TO_CONT"], x["MADE_BY"], x["APPROVED_BY"]) for x in h] == \
        [("SLIM", 0.65, 0.63, "maker", "Checker (9000000002)")]
    assert [(x["ACTION"], x["BY_MOBILE"]) for x in d["log"]] == [("SUBMIT", M("maker")), ("APPROVE", M("chk")), ("APPLY", None)]


def test_one_approval_from_any_eligible_level(eng):
    """The approver mechanism: ONE approval from anyone at a level above the maker's own writes it."""
    _only(eng, {"LEVEL": 1, "NAME": "Planner", "APPROVER_MOBILES": [M("planner")]},
          {"LEVEL": 2, "NAME": "Head", "APPROVER_MOBILES": [M("head")]},
          {"LEVEL": 3, "NAME": "Business", "APPROVER_MOBILES": [M("ann")]})
    # a plain maker: levels 1–3, any one of them
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid, "any one")
    nl = d["NEXT_LEVEL"]
    assert (nl["POOL"], nl["LEVEL"], nl["TO_LEVEL"], len(d["LEVELS"])) == (True, 1, 3, 1)
    assert [(a["LABEL"], a["LEVEL"]) for a in nl["APPROVERS"]] == [
        ("Planner (9000000003)", 1), ("Head (9000000004)", 2), ("Ann (9000000005)", 3)]
    assert _waiting() == (["ann@t", "head@t", "planner@t"], ["maker@t"])
    assert ("one approval from: Planner (9000000003) (level 1); Head (9000000004) (level 2); Ann (9000000005) (level 3) "
            "— or an admin") in BODIES[-1]
    with pytest.raises(PermissionError, match="approved by one of: Planner"):
        cp.decide(eng, "viewer", None, ["VIEWER"], rid, "APPROVE")
    d = cp.decide(eng, "head", "Head", [], rid, "APPROVE", mobile=M("head"))   # level 2 alone is enough
    assert d["STATUS"] == "APPLIED" and _fit(eng, "S2") == {"SLIM": 0.55, "LOOSE": 0.45}
    assert d["DECIDED"]["TEXT"] == "Approved by Head (9000000004) — level 2" and d["log"][1]["LEVEL"] == 2
    # the decision mail: to the maker, and every other approver told who approved
    assert SENT[-1][:2] == (["maker@t"], ["ann@t", "head@t", "planner@t"])
    assert "approved by Head (9000000004) and applied" in SENT[-1][2]
    assert "Approved by</td><td>Head (9000000004) — Level 2 — Head" in BODIES[-1] and "no action needed" in BODIES[-1]
    # a level-1 approver's request: levels 2–3 only — the level-1 peer cannot
    rid2 = cp.add_plans(eng, "planner", "Planner", "FIT", "MJ", ["S2"], {"SLIM": 50, "LOOSE": 50})["REQ_ID"]
    d = cp.submit(eng, "planner", "Planner", rid2, "mine", mobile=M("planner"))
    assert (d["NEXT_LEVEL"]["LEVEL"], [a["LABEL"] for a in d["NEXT_LEVEL"]["APPROVERS"]]) == (2, ["Head (9000000004)", "Ann (9000000005)"])
    assert "the maker approves level 1" in d["NEXT_LEVEL"]["WHY"] and [x["ACTION"] for x in d["log"]] == ["SUBMIT"]
    assert cp.decide(eng, "ann", "Ann", [], rid2, "APPROVE", mobile=M("ann"))["STATUS"] == "APPLIED"
    # a level condition raises the floor: a CO plan with the CO rule at level 2 → levels 2–3
    _only(eng, {"LEVEL": 1, "NAME": "Planner", "APPROVER_MOBILES": [M("planner")]},
          {"LEVEL": 2, "NAME": "Head", "WHEN_RULE": "CO", "APPROVER_MOBILES": [M("head")]},
          {"LEVEL": 3, "NAME": "Business", "APPROVER_MOBILES": [M("ann")]})
    rid3 = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["CO"], {"SLIM": 40, "LOOSE": 60})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid3, "national")
    assert [a["LABEL"] for a in d["NEXT_LEVEL"]["APPROVERS"]] == ["Head (9000000004)", "Ann (9000000005)"]
    with pytest.raises(PermissionError, match="approved by one of: Head"):
        cp.decide(eng, "planner", None, [], rid3, "APPROVE", mobile=M("planner"))
    # returned by one of them: the whole request goes back, the maker and the others hear who and why
    d = cp.decide(eng, "ann", "Ann", [], rid3, "RETURN", "redo the CO split", mobile=M("ann"))
    assert d["STATUS"] == "RETURNED" and d["DECIDED"]["TEXT"] == "Returned by Ann (9000000005)"
    assert SENT[-1][:2] == (["maker@t"], ["ann@t", "head@t"]) and "returned to the maker by Ann (9000000005)" in SENT[-1][2]
    # a request parked before the pool (levels one after another) finishes that way
    rid4 = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 45, "LOOSE": 55})["REQ_ID"]
    cp.submit(eng, "maker", None, rid4, "old style")
    old = [{"LEVEL": n, "NAME": nm, "MOBILES": [M(u)], "USERS": [], "ROLES": [], "WHY": ["ALWAYS"],
            "APPROVERS": [{"MOBILE": M(u), "USERNAME": u, "NAME": u.title(), "LABEL": f"{u.title()} ({M(u)})"}]}
           for n, nm, u in ((1, "Planner", "planner"), (2, "Head", "head"))]
    with eng.begin() as c:
        c.execute(text(f"UPDATE [{cp.REQ}] SET LEVELS = :lv, LEVEL_DONE = 0 WHERE REQ_ID = :r"), {"lv": cp.json.dumps(old), "r": rid4})
    d = cp.decide(eng, "planner", "Planner", [], rid4, "APPROVE", mobile=M("planner"))
    assert (d["STATUS"], d["LEVEL_DONE"]) == ("PARKED", 1)
    assert cp.decide(eng, "head", "Head", [], rid4, "APPROVE", mobile=M("head"))["STATUS"] == "APPLIED"


def test_out_of_date_return_rebase(eng):
    a = cp.add_plans(eng, "ann", None, "FIT", "MJ", ["S2"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    b = cp.add_plans(eng, "bob", None, "FIT", "MJ", ["S2"], {"SLIM": 45, "LOOSE": 55})["REQ_ID"]
    cp.submit(eng, "ann", None, a, "a")
    cp.submit(eng, "bob", None, b, "b")
    cp.decide(eng, "chk", None, [], a, "APPROVE")
    assert _fit(eng, "S2") == {"SLIM": 0.6, "LOOSE": 0.4}
    with eng.connect() as c:
        assert cp.request_detail(c, b)["out_of_date"] == 1
    with pytest.raises(cp.OutOfDate) as e:
        cp.decide(eng, "chk", None, [], b, "APPROVE")
    assert e.value.plans == [{"ST_CD": "S2", "MAJ_CAT": "MJ"}]
    assert _fit(eng, "S2") == {"SLIM": 0.6, "LOOSE": 0.4}                # nothing written
    with eng.connect() as c:
        r = cp.request_detail(c, b)
    assert (r["STATUS"], r["LEVEL_DONE"]) == ("PARKED", 0) and [x["ACTION"] for x in r["log"]] == ["SUBMIT"]
    with pytest.raises(ValueError, match="Say why"):
        cp.decide(eng, "chk", None, [], b, "RETURN")
    assert cp.decide(eng, "chk", None, [], b, "RETURN", "plan changed, update it")["STATUS"] == "RETURNED"
    d = cp.rebase(eng, "bob", b)
    assert d["out_of_date"] == 0 and {x["VALUE"]: x["WAS"] for x in d["plans"][0]["VALUES"]} == {"SLIM": 0.6, "LOOSE": 0.4}
    cp.submit(eng, "bob", None, b, "updated")
    assert cp.decide(eng, "chk", None, [], b, "APPROVE")["STATUS"] == "APPLIED"
    assert _fit(eng, "S2") == {"SLIM": 0.45, "LOOSE": 0.55}


def test_text_cont_new_value_and_closing(eng):
    # RNG_SEG keeps CONT as text; a value the plan never had is inserted (with ST_NM / SUB_DIV)
    rid = cp.add_plans(eng, "maker", None, "RNG_SEG", "MJ", ["S1", "S3"], {"E": 70, "V": 30, "P": 0})["REQ_ID"]
    cp.submit(eng, "maker", None, rid, "two stores")
    d = cp.decide(eng, "chk", None, [], rid, "APPROVE")
    assert d["applied"]["plans"] == 2
    with eng.connect() as c:
        rows = {(s, v): (cc, nm, sd) for s, v, cc, nm, sd in c.execute(text(
            f"SELECT ST_CD, RNG_SEG, CONT, ST_NM, SUB_DIV FROM [{RNG}] WHERE ST_CD IN ('S1', 'S3')")).fetchall()}
    assert rows[("S1", "E")][0] == "0.7" and rows[("S1", "V")][0] == "0.3" and rows[("S1", "P")][0] == "0"
    assert rows[("S3", "E")] == ("0.7", "THREE", "SD1")                   # S3 had no own plan: new rows
    # withdraw, reject
    w = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 50, "B": 50})["REQ_ID"]
    assert cp.withdraw(eng, "maker", None, w)["STATUS"] == "WITHDRAWN"
    r = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 50, "B": 50})["REQ_ID"]
    assert r != w
    cp.submit(eng, "maker", None, r, "r")
    with pytest.raises(ValueError, match="Say why"):
        cp.decide(eng, "chk", None, [], r, "REJECT")
    assert cp.decide(eng, "chk", None, [], r, "REJECT", "no")["STATUS"] == "REJECTED"
    with eng.connect() as c:
        assert {x["REQ_ID"] for x in cp.list_requests(c, "maker", [], "mine")} >= {rid, w, r}
        assert cp.list_requests(c, "chk", [], "approve") == []


# ── dated changes ────────────────────────────────────────────────────────────
def test_dated_change_runs_and_comes_back(eng, monkeypatch):
    today, d = _today(), timedelta(days=1)
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 70, "LOOSE": 30})["REQ_ID"]
    with pytest.raises(ValueError, match="in the past"):
        cp.submit(eng, "maker", None, rid, "promo", cp.DATED, today - d, today + 2 * d)
    with pytest.raises(ValueError, match="before the From"):
        cp.submit(eng, "maker", None, rid, "promo", cp.DATED, today + 2 * d, today)
    r = cp.submit(eng, "maker", None, rid, "promo", "dated", today.isoformat(), (today + 2 * d).isoformat())
    assert (r["STATUS"], r["KIND"], r["VALID_FROM"], r["VALID_TO"]) == \
        ("PARKED", "DATED", today.isoformat(), (today + 2 * d).isoformat())
    assert _fit(eng, "S2") == {"SLIM": 0.5, "LOOSE": 0.5}                  # parked: nothing yet
    r = cp.decide(eng, "chk", None, [], rid, "APPROVE")                     # From = today: starts now
    assert r["STATUS"] == "SCHEDULED" and (r["applied"]["started"], r["applied"]["values"]) == (1, 2)
    assert _fit(eng, "S2") == {"SLIM": 0.7, "LOOSE": 0.3}
    assert [(p["ST_CD"], p["STATUS"]) for p in r["periods"]] == [("S2", "ACTIVE")]
    with eng.connect() as c:
        s2 = {x["ST_CD"]: x for x in cp.plans(c, cp.grid(c, "FIT"), "MJ")["rows"]}["S2"]
    assert [(p["REQ_ID"], p["STATUS"]) for p in s2["PERIODS"]] == [(rid, "ACTIVE")]
    # a change for good waits for the end; dated changes never overlap
    nxt = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 40, "LOOSE": 60})["REQ_ID"]
    with pytest.raises(ValueError, match="end it first"):
        cp.submit(eng, "maker", None, nxt, "for good")
    with pytest.raises(ValueError, match="overlaps dated change"):
        cp.submit(eng, "maker", None, nxt, "next promo", cp.DATED, today + 2 * d, None)
    cp.submit(eng, "maker", None, nxt, "next promo", cp.DATED, today + 3 * d, today + 4 * d)
    r = cp.decide(eng, "chk", None, [], nxt, "APPROVE")
    assert r["applied"]["started"] == 0 and [p["STATUS"] for p in r["periods"]] == ["PENDING"]
    assert cp.run_due_periods(eng) == {"started": 0, "ended": 0, "skipped": 0, "failed": 0}
    # day 3: the first ends (old plan back) BEFORE the next starts, so the next keeps 50/50
    _clock(monkeypatch, 3)
    assert cp.run_due_periods(eng) == {"started": 1, "ended": 1, "skipped": 0, "failed": 0}
    assert _fit(eng, "S2") == {"SLIM": 0.4, "LOOSE": 0.6}
    _clock(monkeypatch, 5)
    assert cp.run_due_periods(eng)["ended"] == 1
    assert _fit(eng, "S2") == {"SLIM": 0.5, "LOOSE": 0.5}
    with eng.connect() as c:
        assert {p["REQ_ID"]: p["STATUS"] for p in cp.period_list(c, "FIT", "MJ")} == {rid: "PUT_BACK", nxt: "PUT_BACK"}
        ev = [x["EVENT"] for x in reversed(cp.history(c, "FIT", "MJ", "S2"))]
        mails = [m["EVENT"] for m in reversed(cp.request_detail(c, rid)["emails"])]
    assert ev == ["PERIOD_START"] * 2 + ["PERIOD_END"] * 2 + ["PERIOD_START"] * 2 + ["PERIOD_END"] * 2
    # SUBMIT: one mail per approver (chk, planner, head) + the maker's
    assert mails == ["SUBMIT"] * 4 + ["SCHEDULED", "PERIOD_START", "PERIOD_END"]


def test_dated_cancel_end_early_skip(eng, monkeypatch):
    today, d = _today(), timedelta(days=1)
    # not started: its maker (or an approver) cancels it
    a = _dated(eng, "maker", "CO", "MK", {"A": 70, "B": 30}, today + d, today + 5 * d)
    assert (a["STATUS"], a["applied"]["started"]) == ("SCHEDULED", 0) and _fit(eng, "CO", "MK") == {"A": 0.6, "B": 0.4}
    pid = a["periods"][0]["ID"]
    with pytest.raises(PermissionError, match="maker of the request or an approver"):
        cp.cancel_period(eng, "x", None, pid, approver=False)
    assert cp.cancel_period(eng, "maker", None, pid, approver=False)["event"] == "PERIOD_CANCELLED"
    # running: only an approver ends it early — the old plan comes back
    b = _dated(eng, "maker", "S2", "MJ", {"SLIM": 70, "LOOSE": 30}, today, today + d)
    pid = b["periods"][0]["ID"]
    with pytest.raises(PermissionError, match="Only an approver"):
        cp.cancel_period(eng, "maker", None, pid, approver=False)
    out = cp.cancel_period(eng, "chk", None, pid, approver=True)
    assert out["event"] == "PERIOD_END" and (out["period"][0]["STATUS"], out["period"][0]["NOTE"]) == ("PUT_BACK", "ended early")
    assert _fit(eng, "S2") == {"SLIM": 0.5, "LOOSE": 0.5}
    # changed in the table during the period: left as it is at the end
    c2 = _dated(eng, "maker", "S2", "MJ", {"SLIM": 80, "LOOSE": 20}, today, today + d)
    with eng.begin() as c:
        c.execute(text(f"UPDATE [{FIT}] SET CONT = CASE FIT WHEN 'SLIM' THEN 0.45 ELSE 0.55 END "
                       f"WHERE ST_CD = 'S2' AND MAJ_CAT = 'MJ'"))
    # a dated change whose days all went by before it ran (server down) is skipped, not written
    late = _dated(eng, "maker", "CO", "MK", {"A": 20, "B": 80}, today, today)
    with eng.begin() as c:                                                   # as if never started
        c.execute(text(f"UPDATE [{cp.PERIOD}] SET STATUS = 'PENDING' WHERE REQ_ID = :r"), {"r": late["REQ_ID"]})
        c.execute(text(f"UPDATE [{FIT}] SET CONT = CASE FIT WHEN 'A' THEN 0.6 ELSE 0.4 END WHERE ST_CD = 'CO' AND MAJ_CAT = 'MK'"))
    _clock(monkeypatch, 2)
    assert cp.run_due_periods(eng) == {"started": 0, "ended": 0, "skipped": 2, "failed": 0}
    assert _fit(eng, "S2") == {"SLIM": 0.45, "LOOSE": 0.55} and _fit(eng, "CO", "MK") == {"A": 0.6, "B": 0.4}
    with eng.connect() as c:
        st = {p["REQ_ID"]: (p["STATUS"], p["NOTE"]) for p in cp.period_list(c, "FIT")}
    assert st[a["REQ_ID"]][0] == "CANCELLED" and st[c2["REQ_ID"]][0] == "SKIPPED" and "changed" in st[c2["REQ_ID"]][1]
    assert st[late["REQ_ID"]][0] == "SKIPPED" and "passed" in st[late["REQ_ID"]][1]
    # no To date: written for good (DONE), nothing to put back
    e = _dated(eng, "maker", "S1", "MJ", {"SLIM": 60, "LOOSE": 40}, _today(), None)
    assert [p["STATUS"] for p in e["periods"]] == ["DONE"] and _fit(eng, "S1") == {"SLIM": 0.6, "LOOSE": 0.4}
    with eng.connect() as c:                                                 # and a change for good is allowed again
        assert cp._open_periods(c, "FIT", [("S1", "MJ")]) == {}


# ── upload ───────────────────────────────────────────────────────────────────
def test_template_round_trip(eng):
    import pandas as pd
    with eng.connect() as c:
        g = cp.grid(c, "FIT")
        wide = cp.template(c, g, ["mj", "MK"], "wide")
        long = cp.template(c, g, ["MJ"], "long")
        table = cp.template(c, g, ["MJ"], "table")
        every = cp.template(c, g, None, "long")
        back = cp.check_upload(c, g, cp.read_upload(wide), "none", user="maker")
        back_t = cp.check_upload(c, g, cp.read_upload(table, ["FIT", "RNG_SEG", "SZ"]), "none", user="maker")
    assert list(zip(wide["ST_CD"], wide["MAJ_CAT"])) == [("CO", "MJ"), ("S1", "MJ"), ("S2", "MJ"), ("CO", "MK")]
    assert list(wide.columns) == ["GRID", "ST_CD", "MAJ_CAT", "LOOSE", "SLIM", "A", "B"] and set(wide["GRID"]) == {"FIT"}
    s1 = wide[(wide.ST_CD == "S1") & (wide.MAJ_CAT == "MJ")].iloc[0]
    assert (s1["SLIM"], s1["LOOSE"]) == (65.0, 37.0) and pd.isna(s1["A"])
    assert list(long.columns) == ["GRID", "ST_CD", "MAJ_CAT", "VALUE", "CONT_PCT"] and len(long) == 6 and len(every) == 8
    assert list(table.columns) == ["ST_CD", "ST_NM", "SUB_DIV", "MAJ_CAT", "FIT", "CONT", "UPLOAD_DATETIME"] and len(table) == 6
    assert cp.file_grid(long, "any.xlsx", {"FIT": "FIT", "RNG_SEG": "RNG_SEG"}) == ("FIT", "the file's GRID column")
    assert cp.file_grid(table, "any.xlsx", {"FIT": "FIT", "RNG_SEG": "RNG_SEG"}) == ("FIT", "the file's FIT column")
    # uploaded back as it is: nothing changes — S1 is 102% today, but the file does not touch it
    for b in (back, back_t):
        assert {x["STATUS"] for x in b["rows"]} == {"SAME"} and b["ok"] == {}


def test_upload_back_at_download_precision_is_no_change(eng):
    """The download writes CONT to 4 decimals of %; a plan sent back unchanged is no change even when
    the table keeps more decimals (live REQ-11: 1,028 'changes' of 0 points)."""
    import pandas as pd
    with eng.begin() as c:
        c.execute(text(f"UPDATE [{FIT}] SET CONT = CASE FIT WHEN 'SLIM' THEN 0.6183123 ELSE 0.3816877 END "
                       "WHERE ST_CD = 'S2' AND MAJ_CAT = 'MJ'"))
    cp._cache.clear()
    with eng.connect() as c:
        g = cp.grid(c, "FIT")
        wide = cp.template(c, g, ["MJ"], "wide")
        assert wide[wide.ST_CD == "S2"].iloc[0]["SLIM"] == 61.8312
        same = cp.check_upload(c, g, cp.read_upload(wide), "none", user="maker")
        moved = cp.check_upload(c, g, cp.read_upload(pd.DataFrame([{"ST_CD": "S2", "MAJ_CAT": "MJ", "SLIM": 61.8313,
                                                                     "LOOSE": 38.1687}])), "none", user="maker")
    assert {x["ST_CD"]: x["STATUS"] for x in same["rows"]}["S2"] == "SAME" and same["ok"] == {}
    assert moved["rows"][0]["STATUS"] == "READY" and moved["ok"][("S2", "MJ")] == {"SLIM": 0.618313, "LOOSE": 0.381687}


def test_upload_of_another_grid_refused(eng):
    import pandas as pd
    # a FIT plan checked as RNG_SEG with "allow new values": would write SLIM / LOOSE beside E / V
    fit_file = pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 60, "LOOSE": 40}])
    with eng.connect() as c:
        r = cp.check_upload(c, cp.grid(c, "RNG_SEG"), cp.read_upload(fit_file), "none", allow_new=True, user="maker")
    assert r["rows"][0]["STATUS"] == "ERROR" and "another grid" in r["rows"][0]["NOTE"] and r["ok"] == {}
    # a real new value beside the known ones still goes with "allow new values"
    ok_file = pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "E": 60, "V": 30, "P": 10}])
    with eng.connect() as c:
        r = cp.check_upload(c, cp.grid(c, "RNG_SEG"), cp.read_upload(ok_file), "none", allow_new=True, user="maker")
    assert r["rows"][0]["STATUS"] == "READY"


def test_upload_upsert_check_and_commit(eng, monkeypatch):
    import pandas as pd
    filled = pd.DataFrame([
        {"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 63, "LOOSE": None},              # LOOSE blank: stays 37 → 100%
        {"ST_CD": "co", "MAJ_CAT": "MJ", "SLIM": 70, "LOOSE": None},              # 70 + 70 = 140%
        {"ST_CD": "S2", "MAJ_CAT": "MJ", "SLIM": "-", "LOOSE": 100},              # '-' = 0%
        {"ST_CD": "S3", "MAJ_CAT": "MJ", "SLIM": 30, "LOOSE": 60, "BGY": 10},     # no plan yet; a value MJ never had
        {"ST_CD": "S9", "MAJ_CAT": "MJ", "SLIM": 50, "LOOSE": 50},              # not in the store master
        {"ST_CD": "S10", "MAJ_CAT": "MJ", "SLIM": 50, "LOOSE": 50},             # 3 letters (the test stores have 2): skipped
        {"ST_CD": "S2", "MAJ_CAT": "ZZ", "SLIM": 50, "LOOSE": 50},                # no plan for ZZ
        {"ST_CD": "CO", "MAJ_CAT": "MK", "A": 60, "B": 40},                       # as it is
    ])
    parsed = cp.read_upload(filled)
    with eng.connect() as c:
        g = cp.grid(c, "FIT")
        with pytest.raises(ValueError, match="Fix must be"):
            cp.check_upload(c, g, parsed, "round")
        r = cp.check_upload(c, g, parsed, "none", user="maker")
        scoped = cp.check_upload(c, g, parsed, "none", allow_new=True, allows=lambda s, m: s != "S3", user="maker")
        r2 = cp.check_upload(c, g, parsed, "proportional", allow_new=True, allow_unlisted=True, user="maker")
    st = {(x["ST_CD"], x["MAJ_CAT"]): x for x in r["rows"]}
    assert {k: x["STATUS"] for k, x in st.items()} == {
        ("S1", "MJ"): "READY", ("CO", "MJ"): "ERROR", ("S2", "MJ"): "READY", ("S3", "MJ"): "ERROR", ("S9", "MJ"): "ERROR",
        ("S10", "MJ"): "SKIPPED", ("S2", "ZZ"): "ERROR", ("CO", "MK"): "SAME"}
    assert st[("S1", "MJ")]["CHANGES"] == "SLIM 65→63" and st[("S1", "MJ")]["TOTAL"] == 100
    assert st[("S2", "MJ")]["CHANGES"] == "LOOSE 50→100, SLIM 50→0"
    assert st[("CO", "MJ")]["TOTAL"] == 140 and "140" in st[("CO", "MJ")]["NOTE"]
    assert "BGY" in st[("S3", "MJ")]["NOTE"] and "store master" in st[("S9", "MJ")]["NOTE"]
    assert "not 2 letters" in st[("S10", "MJ")]["NOTE"] and "MAJ_CAT ZZ has no plan" in st[("S2", "ZZ")]["NOTE"]
    assert r["summary"] == {"PLANS": 8, "READY": 2, "FIXED": 0, "SAME": 1, "SKIPPED": 1, "ERROR": 4, "CHANGED": 2,
                            "MAX_PLANS": cp.MAX_PLANS, "DATED": 0, "FILE_ERRORS": 0, "FILE_ROWS": 8}
    assert {x["ST_CD"]: x["NOTE"] for x in scoped["rows"] if x["MAJ_CAT"] == "MJ"}["S3"] == "outside your data scope"
    st2 = {(x["ST_CD"], x["MAJ_CAT"]): x for x in r2["rows"]}
    assert st2[("CO", "MJ")]["STATUS"] == "FIXED" and st2[("CO", "MJ")]["CHANGES"] == "LOOSE 70→50, SLIM 30→50"
    assert st2[("S9", "MJ")]["STATUS"] == "READY" and "not in the store master — allowed" in st2[("S9", "MJ")]["NOTE"]
    assert set(r2["ok"]) == {("S1", "MJ"), ("CO", "MJ"), ("S2", "MJ"), ("S3", "MJ"), ("S9", "MJ")}
    with pytest.raises(ValueError, match="nothing to add"):
        cp.commit_upload(eng, "maker", None, "FIT", "x.xlsx", {})
    real_max = cp.MAX_PLANS
    monkeypatch.setattr(cp, "MAX_PLANS", 4)
    with pytest.raises(ValueError, match="5 plans change — a request holds at most 4. Split the file by MAJ_CAT"):
        cp.commit_upload(eng, "maker", None, "FIT", "x.xlsx", r2["ok"])
    monkeypatch.setattr(cp, "MAX_PLANS", real_max)
    d = cp.commit_upload(eng, "maker", "Maker", "FIT", "plans.xlsx", r2["ok"])
    assert (d["STATUS"], d["SOURCE"], d["FILE_NAME"], d["PLANS"], d["HAS_CO"]) == ("DRAFT", "UPLOAD", "plans.xlsx", 5, True)
    assert _fit(eng, "CO")["SLIM"] == 0.3                                   # a draft: nothing written
    cp.submit(eng, "maker", None, d["REQ_ID"], "from file")
    assert cp.decide(eng, "chk", None, [], d["REQ_ID"], "APPROVE")["STATUS"] == "APPLIED"
    assert _fit(eng, "S1") == {"SLIM": 0.63, "LOOSE": 0.37}
    assert _fit(eng, "CO") == {"SLIM": 0.5, "LOOSE": 0.5}
    assert _fit(eng, "S2") == {"SLIM": 0.0, "LOOSE": 1.0}                   # SLIM kept as a 0% row
    assert _fit(eng, "S3") == {"SLIM": 0.3, "LOOSE": 0.6, "BGY": 0.1}
    assert _fit(eng, "S9") == {"SLIM": 0.5, "LOOSE": 0.5}
    with eng.connect() as c:
        rows = {(s, v): (n, sd, at is not None) for s, v, n, sd, at in c.execute(text(
            f"SELECT ST_CD, FIT, ST_NM, SUB_DIV, UPLOAD_DATETIME FROM [{FIT}] WHERE MAJ_CAT = 'MJ'")).fetchall()}
    # ARS fills: ST_NM from the store master (blank ones on changed rows too), SUB_DIV from the MAJ_CAT, the upload time
    assert rows[("S3", "BGY")] == ("THREE", "SD1", True) and rows[("S1", "SLIM")] == ("ONE", "SD1", True)
    assert rows[("CO", "SLIM")] == ("CO", "SD1", True) and rows[("S9", "SLIM")] == (None, "SD1", True)
    assert rows[("S1", "LOOSE")] == (None, "SD1", False)                   # not changed: not touched


def test_blank_cell_sets_zero_when_chosen(eng):
    """User, 2026-12-04: "x not filled and want 0" — blank = 'zero': the file's row is the whole plan."""
    import pandas as pd
    filled = pd.DataFrame([
        {"ST_CD": "S2", "MAJ_CAT": "MJ", "SLIM": 100, "LOOSE": None},    # LOOSE blank → 0% (keep: 150% → error)
        {"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": None, "LOOSE": None},   # no number at all: left alone
        {"ST_CD": "CO", "MAJ_CAT": "MJ", "SLIM": 30, "LOOSE": 70},       # as it is
    ])
    parsed = cp.read_upload(filled)
    with eng.connect() as c:
        g = cp.grid(c, "FIT")
        keep = cp.check_upload(c, g, parsed, "none", user="maker")
        zero = cp.check_upload(c, g, parsed, "none", user="maker", blank="zero")
        with pytest.raises(ValueError, match="Blank must be"):
            cp.check_upload(c, g, parsed, "none", blank="nil")
    k = {x["ST_CD"]: x for x in keep["rows"]}
    z = {x["ST_CD"]: x for x in zero["rows"]}
    assert k["S2"]["STATUS"] == "ERROR" and k["S2"]["TOTAL"] == 150
    assert z["S2"]["STATUS"] == "READY" and z["S2"]["CHANGES"] == "SLIM 50→100, LOOSE 50→0"
    assert z["S2"]["DIFF"] == "SLIM +50, LOOSE -50" and (z["S2"]["MOVED"], z["S2"]["MAX_MOVE"]) == (2, 50)
    assert (z["S2"]["TOTAL_TODAY"], z["S2"]["TOTAL"]) == (100, 100)
    assert zero["ok"] == {("S2", "MJ"): {"SLIM": 1.0, "LOOSE": 0.0}}
    # why a plan is "no change"
    assert z["S1"]["STATUS"] == "SAME" and z["S1"]["NOTE"] == "no change — every cell blank, today's values kept"
    assert z["S1"]["TOTAL_TODAY"] == 102 and z["S1"]["DIFF"] == "" and z["S1"]["MAX_MOVE"] == 0
    assert z["CO"]["STATUS"] == "SAME" and z["CO"]["NOTE"] == "no change — the file's values are today's"


def test_upload_on_plans_with_dated_changes(eng, monkeypatch):
    """User, 2026-12-04: a dated change configured, and new plans arrive by upload / Get Data in between.
    Running on the plan → that plan is an error (a change for good waits for it), the rest still makes a
    draft that submits; not started yet → ready, its note says the dated change will hold over it."""
    import pandas as pd
    today, d = _today(), timedelta(days=1)
    run = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 70, "LOOSE": 30})["REQ_ID"]
    cp.submit(eng, "maker", None, run, "promo", cp.DATED, today, today + 5 * d)
    cp.decide(eng, "chk", None, [], run, "APPROVE")                            # S2: running now
    later = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 80, "B": 20})["REQ_ID"]
    cp.submit(eng, "maker", None, later, "next month", cp.DATED, today + 10 * d, today + 12 * d)
    cp.decide(eng, "chk", None, [], later, "APPROVE")                          # CO · MK: not started
    filled = pd.DataFrame([{"ST_CD": "S2", "MAJ_CAT": "MJ", "SLIM": 40, "LOOSE": 60},
                           {"ST_CD": "CO", "MAJ_CAT": "MK", "A": 55, "B": 45},
                           {"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 63}])
    with eng.connect() as c:
        r = cp.check_upload(c, cp.grid(c, "FIT"), cp.read_upload(filled), "none", user="maker")
        same = cp.check_upload(c, cp.grid(c, "FIT"), cp.read_upload(pd.DataFrame(
            [{"ST_CD": "S2", "MAJ_CAT": "MJ", "SLIM": 70, "LOOSE": 30}])), "none", user="maker")
    st = {(x["ST_CD"], x["MAJ_CAT"]): x for x in r["rows"]}
    s2, co = st[("S2", "MJ")], st[("CO", "MK")]
    assert (s2["STATUS"], s2["DATED"]) == ("ERROR", "ACTIVE")
    assert s2["NOTE"].startswith(f"dated change REQ-{run} runs on this plan until {(today + 5 * d).isoformat()}")
    assert (co["STATUS"], co["DATED"]) == ("READY", "PENDING")
    assert f"dated change REQ-{later} holds {(today + 10 * d).isoformat()} → {(today + 12 * d).isoformat()}, " \
           f"then this plan comes back" in co["NOTE"]
    assert st[("S1", "MJ")]["DATED"] is None and r["summary"]["DATED"] == 2
    assert same["rows"][0]["STATUS"] == "SAME" and same["rows"][0]["DATED"] is None    # untouched: no flag
    d2 = cp.commit_upload(eng, "maker", None, "FIT", "f.xlsx", r["ok"], r["details"])
    assert set(r["ok"]) == {("CO", "MK"), ("S1", "MJ")}
    assert cp.submit(eng, "maker", None, d2["REQ_ID"], "file")["STATUS"] == "PARKED"   # S2 left out: submits
    # a whole grid is checked with one read of its open requests and dated changes (2026-12-10, speed): the same rows,
    # notes and plans as MAJ_CAT by MAJ_CAT
    with eng.connect() as c:
        g = cp.grid(c, "FIT")
        each = cp.check_upload(c, g, cp.read_upload(filled), "none", user="chk")
        monkeypatch.setattr(cp, "BULK_MCS", 0)
        bulk = cp.check_upload(c, g, cp.read_upload(filled), "none", user="chk")
    assert any(f"also in REQ-{d2['REQ_ID']} (parked)" in x["NOTE"] for x in each["rows"])
    assert any(x["DATED"] for x in each["rows"])
    assert (bulk["rows"], bulk["ok"], bulk["summary"]) == (each["rows"], each["ok"], each["summary"])


def test_get_data_job_table_checked_like_a_file(eng):
    """A Get Data job's table (2026-12-04) is read like a file: Get Data's own columns left out,
    only the MAJ_CATs asked, too many rows refused; its draft says GET_DATA."""
    with eng.begin() as c:
        c.execute(text(f"CREATE TABLE [{GDT}] (GRID NVARCHAR(20), ST_CD NVARCHAR(10), MAJ_CAT NVARCHAR(50), "
                       f"VALUE NVARCHAR(20), CONT_PCT DECIMAL(9, 4), _GD_RUN_ID BIGINT, _GD_LOADED_AT DATETIME2(0))"))
        c.execute(text(f"INSERT INTO [{GDT}] VALUES ('FIT', :s, :m, :v, :c, 9, SYSDATETIME())"), [
            {"s": "S2", "m": "MJ", "v": "SLIM", "c": 60}, {"s": "S2", "m": "MJ", "v": "LOOSE", "c": 40},
            {"s": "CO", "m": "MK", "v": "A", "c": 50}, {"s": "CO", "m": "MK", "v": "B", "c": 50}])
    with eng.connect() as c:
        df = cp.gd_frame(c, GDT)
        assert list(df.columns) == ["GRID", "ST_CD", "MAJ_CAT", "VALUE", "CONT_PCT"] and len(df) == 4
        only = cp.gd_frame(c, GDT, ["mj"])
        assert set(only["MAJ_CAT"]) == {"MJ"}
        with pytest.raises(ValueError, match="no rows for these MAJ_CATs"):
            cp.gd_frame(c, GDT, ["ZZ"])
        with pytest.raises(ValueError, match="not in Rep_Data yet"):
            cp.gd_frame(c, "GD_SF_NOT_THERE")
        vcols = {x["GRID"]: x["VALUE_COL"] for x in cp.grids(c)}
        assert cp.file_grid(df, GDT, vcols) == ("FIT", "the file's GRID column")
        r = cp.check_upload(c, cp.grid(c, "FIT"), cp.read_upload(df, vcols.values()), "none", user="maker")
    assert {(x["ST_CD"], x["MAJ_CAT"]): x["STATUS"] for x in r["rows"]} == {("S2", "MJ"): "READY", ("CO", "MK"): "READY"}
    import app.services.cont_plan as mod
    real = mod.MAX_GD_ROWS
    mod.MAX_GD_ROWS = 3
    try:
        with eng.connect() as c, pytest.raises(ValueError, match="holds 4 rows for this check — at most 3"):
            cp.gd_frame(c, GDT)
    finally:
        mod.MAX_GD_ROWS = real
    d = cp.commit_upload(eng, "maker", None, "FIT", "Get Data: NEW PLANS (GD_SF_CONT_NEW_PLANS)", r["ok"], r["details"],
                         "GET_DATA")
    assert (d["SOURCE"], d["FILE_NAME"], d["PLANS"]) == ("GET_DATA", "Get Data: NEW PLANS (GD_SF_CONT_NEW_PLANS)", 2)


JOB: dict = {}                                       # the fake Get Data job of FIT (job_state)


def _sf_job(monkeypatch, **kw):
    """FIT's monthly plan job as Get Data has it (no GD_JOB / GD_RUN here): job 77 loads SF_CONT_FIT, last good load #500."""
    JOB.clear()
    JOB.update({"JOB_ID": 77, "JOB_NAME": "CONT_PLAN_FIT", "SOURCE_OBJECT": "V2RETAIL.ARS_GETDATA.V_GD_CONT_FIT",
                "TARGET_TABLE": SFT, "TRIGGER_TYPE": "on_change", "ENABLED": True, "RUNNING": False, "RUN_NOW": None,
                "LOAD_ID": 500, "LOADED_AT": "2026-12-07 06:01:10", "LOADED_ROWS": 6, "LAST_RUN_ID": 500,
                "LAST_STATUS": "success", "LAST_AT": "2026-12-07 06:01:10", "LAST_MESSAGE": None, **kw})
    monkeypatch.setattr(cps, "job_state", lambda conn, jid: dict(JOB) if jid == 77 else None)
    monkeypatch.setattr(cps, "_default_job", lambda conn, g, x=None: 77 if g == "FIT" else None)


def _sf_create(eng):
    """The job's table as Get Data loads V_GD_CONT_FIT: wide, M0 … M11 from FIRST_MONTH_DATE, + Get Data's own columns."""
    m = ", ".join(f"M{i} DECIMAL(18,6)" for i in range(12))
    with eng.begin() as c:
        c.execute(text(f"CREATE TABLE [{SFT}] (SRC NVARCHAR(10), ST_CD NVARCHAR(20), MAJ_CAT NVARCHAR(100), "
                       f"SUB_VALUE NVARCHAR(100), FIRST_MONTH_DATE DATE, {m}, UPDATED_AT DATETIME2, _GD_RUN_ID BIGINT, "
                       f"_GD_LOADED_AT DATETIME2)"))


def _sf_rows(eng, rows, updated="2026-12-03 16:16:03"):
    """Load the table again: (ST_CD, MAJ_CAT, SUB_VALUE, {month index: fraction}), FIRST_MONTH_DATE 2026-12-01
    (M0 = Dec-2026, M1 = Jan-2027 …)."""
    cols = ", ".join(f"M{i}" for i in range(12))
    with eng.begin() as c:
        c.execute(text(f"DELETE FROM [{SFT}]"))
        for st, mc, v, ms in rows:
            c.execute(text(f"INSERT INTO [{SFT}] (SRC, ST_CD, MAJ_CAT, SUB_VALUE, FIRST_MONTH_DATE, {cols}, UPDATED_AT) "
                           f"VALUES ('STORE', :st, :mc, :v, '2026-12-01', {', '.join(f':p{i}' for i in range(12))}, :u)"),
                      {"st": st, "mc": mc, "v": v, "u": updated, **{f"p{i}": ms.get(i) for i in range(12)}})


def _sf_auto(eng):
    """The run after a new load of FIT's job, now: (its result, the run row)."""
    rid = cps.start_run(eng, "FIT", cps.AUTO_USER, auto=True)
    assert rid, "the run after the load should have its turn"
    out = cps.run_claimed(eng, rid)
    with eng.connect() as c:
        return out, cps.runs(c, "FIT", 1)[0]


def test_monthly_plan_read_from_get_data_table(eng):
    """A month of a Get Data job's monthly plan table (2026-12-07): the month's column M<k> (k from FIRST_MONTH_DATE),
    × 100, one plan per ST_CD × MAJ_CAT (keys trimmed, upper case); a NULL cell = the value is not in the plan; a NULL
    SUB_VALUE = (BLANK); the stamp follows the numbers, not the row order or UPDATED_AT."""
    _sf_create(eng)
    rows = [("HA10", "M_JEANS", "E", {0: 0.2805, 1: 0.5}), ("HA10", "M_JEANS", "V", {0: 0.7195, 1: 0.5}),
            ("co", "M_JEANS", "E", {0: 0.1}), ("co", "M_JEANS", "V", {0: 0.9}),
            ("HB05", " m_jeans ", "E", {}), ("HB05", " m_jeans ", "V", {0: 1}), ("HB05", " m_jeans ", None, {0: 0}),
            ("HA10", "M_SHIRT", "E", {0: 1})]
    _sf_rows(eng, rows)
    with eng.connect() as c:
        parsed, info = cps.read_month(c, SFT, cps.month_of("2026-12"), ["m_jeans"])
        assert parsed["plans"] == {("HA10", "M_JEANS"): {"E": 28.05, "V": 71.95}, ("CO", "M_JEANS"): {"E": 10.0, "V": 90.0},
                                   ("HB05", "M_JEANS"): {"V": 100.0, "(BLANK)": 0.0}}
        assert (parsed["layout"], parsed["unit"], info["ROWS"], info["PLANS"], info["VALUES"], info["TABLE"]) == \
            ("wide", "%", 7, 3, 3, SFT)
        assert info["UPDATED"] == "2026-12-03 16:16:03" and info["MONTH"] == "2026-12-01"
        jan = cps.read_month(c, SFT, cps.month_of("2027-01"), ["M_JEANS"])[0]["plans"]
        assert jan[("HA10", "M_JEANS")] == {"E": 50.0, "V": 50.0} and jan[("CO", "M_JEANS")] == {}   # no number: not planned
        ms = cps.months(c, SFT)
        assert [m["MONTH"] for m in ms][:2] == ["2026-12-01", "2027-01-01"] and len(ms) == 12
        assert (ms[0]["ROWS"], ms[0]["FILLED"], ms[1]["FILLED"], ms[11]["FILLED"], ms[0]["UPDATED"]) == \
            (8, 7, 2, 0, "2026-12-03 16:16")
    _sf_rows(eng, rows[::-1], updated="2026-12-05 09:00:00")               # the same numbers, another order, a later load
    with eng.connect() as c:
        assert cps.read_month(c, SFT, cps.month_of("2026-12-15"), ["M_JEANS"])[1]["STAMP"] == info["STAMP"]
        with pytest.raises(ValueError, match="has no plan for Dec-2027"):                    # past M11
            cps.read_month(c, SFT, cps.month_of("2027-12"))
        with pytest.raises(ValueError, match="SF_CONT_GONE is not in Rep_Data yet"):
            cps.read_month(c, "SF_CONT_GONE", cps.month_of("2026-12"))
        with pytest.raises(ValueError, match="not a monthly plan table — no .*MONTH_DATE"):  # a plan table is no monthly plan
            cps.months(c, FIT)


def test_monthly_plan_update_now_and_after_each_load(eng, monkeypatch):
    """CONT% Plan › Monthly plans (2026-12-04; through Get Data 2026-12-07; made simple 2026-12-08 — the job's schedule
    is Get Data's, the update runs after each load, on by default): a month of the grid's Get Data table, each row the whole plan (a
    value it does not list → 0%), compared with the plan table; only the plans that change are updated, for approval
    (a 'Snowflake auto' request) or directly. Update now acts on the last load; 'after each load' does it on its own
    once per new load, nothing while the numbers stay the same, waits while the job is loading, withdraws its waiting
    request when they change; a run that cannot read tries the same load again 30 minutes on."""
    _sf_create(eng)
    plan = [("S1", "MJ", "SLIM", {0: 0.60}), ("S1", "MJ", "LOOSE", {0: 0.40}),     # 65 / 37 today → changes
            ("S2", "MJ", "SLIM", {0: 0.5}), ("S2", "MJ", "LOOSE", {0: 0.5}),       # today's plan → no change
            ("CO", "MJ", "SLIM", {0: 0.30}), ("CO", "MJ", "LOOSE", {})]            # LOOSE blank → 0%: 30% → error
    _sf_rows(eng, plan)
    _sf_job(monkeypatch)
    with eng.begin() as c:
        cps.ensure_tables(c)
        lks = {x["GRID"]: x for x in cps.links(c)}
    assert set(lks) == {"RNG_SEG", "M_YARN_02", "SZ", "M_VND_CD", "WEAVE_2", "FIT", "CLR"}
    assert (lks["FIT"]["JOB_ID"], lks["FIT"]["JOB"]["TARGET_TABLE"], lks["FIT"]["VIEW"]) == \
        (77, SFT, "V2RETAIL.ARS_GETDATA.V_GD_CONT_FIT")
    assert lks["SZ"]["JOB"] is None and all(x["ON_LOAD"] for x in lks.values())  # after each load on (08-Dec)
    assert {x["UPDATE_MODE"] for x in lks.values()} == {"SUBMIT"}
    with eng.connect() as c:
        assert cps.due(c) == ["FIT"]                                  # on: the job's last load is acted on
    cps.save_link(eng, "boss", "FIT", None, False)                    # switched off
    for bad, why in ((("FIT", 999), "Get Data job 999 not found"), (("FIT", None, True, "SOMETIMES"), "update way must be"),
                     (("NOPE", None), "not a CONT% plan table"), (("SZ", None), "No Get Data job loads SZ")):
        with pytest.raises(ValueError, match=why):
            cps.save_link(eng, "boss", *bad)
    # by hand, as the upload window does: the whole plan, blank = zero
    with eng.connect() as c:
        res, info = cps.check(c, cp.grid(c, "FIT"), SFT, cps.month_of("2026-12"), None, "none", True, None, "maker", False)
    st = {(x["ST_CD"], x["MAJ_CAT"]): x for x in res["rows"]}
    assert {k: x["STATUS"] for k, x in st.items()} == {("S1", "MJ"): "READY", ("S2", "MJ"): "SAME", ("CO", "MJ"): "ERROR"}
    assert st[("CO", "MJ")]["CHANGES"] == "LOOSE 70→0" and info["MONTH"] == "2026-12-01"
    # 'after each load' off: nothing on its own
    assert cps.start_run(eng, "FIT", cps.AUTO_USER, auto=True) is None
    with eng.connect() as c:
        assert cps.due(c) == []
    # Update now (for approval): the last load compared, only the change sent; the load it read is logged
    today = _today()
    out = cps.run_claimed(eng, cps.start_run(eng, "FIT", "boss"))
    first = out["REQ_ID"]
    with eng.connect() as c:
        run = cps.runs(c, "FIT", 1)[0]
        r = cp.request_detail(c, first)
    assert (out["STATUS"], out["REQ_STATUS"], run["TRIGGER_BY"], run["MODE"]) == ("OK", "PARKED", "MANUAL", "SUBMIT")
    assert (run["CHANGED"], run["SAME"], run["ERRORS"]) == (1, 1, 1) and run["DETAIL"][0]["ST_CD"] == "CO"
    assert (run["GD_JOB_ID"], run["GD_TABLE"], run["LOAD_ID"], run["LOADED_AT"]) == (77, SFT, 500, "2026-12-07 06:01:10")
    assert (r["CREATED_BY"], r["SOURCE"], r["PLANS"]) == (cps.AUTO_USER, "SNOWFLAKE", 1)
    assert r["FILE_NAME"] == "Monthly plan: SF_CONT_FIT · Dec-2026, load #500 of 2026-12-07 06:01 IST"
    assert "Update now by boss" in r["REMARKS"]
    assert _fit(eng, "S1")["SLIM"] == 0.65                                           # waits for approval
    # 'after each load' on: load #500 is done already — the next load is acted on
    cps.save_link(eng, "boss", "FIT", None, True)
    with eng.connect() as c:
        assert cps.due(c) == []
    assert cps.start_run(eng, "FIT", cps.AUTO_USER, auto=True) is None
    # the planners publish new numbers and Get Data loads them: wait for the load, then a new request, the old withdrawn
    plan[0], plan[1] = ("S1", "MJ", "SLIM", {0: 0.61}), ("S1", "MJ", "LOOSE", {0: 0.39})
    _sf_rows(eng, plan)
    JOB.update(RUNNING=True, RUN_NOW=501)
    with eng.connect() as c:
        assert cps.due(c) == []                                                      # still loading
    JOB.update(RUNNING=False, RUN_NOW=None, LOAD_ID=501, LOADED_AT="2026-12-07 14:20:00")
    with eng.connect() as c:
        assert cps.due(c) == ["FIT"]
    out, run = _sf_auto(eng)
    assert (out["STATUS"], out["REQ_STATUS"], run["TRIGGER_BY"], run["MODE"], run["LOAD_ID"]) == \
        ("OK", "PARKED", "LOAD", "SUBMIT", 501)
    assert f"withdrew the earlier auto request REQ-{first}" in run["MESSAGE"]
    second = out["REQ_ID"]
    with eng.connect() as c:
        assert cp.request_detail(c, first)["STATUS"] == "WITHDRAWN"
        assert "after load #501" in cp.request_detail(c, second)["REMARKS"]
        assert cps.due(c) == []                                                      # that load is done
    # the next scheduled load, the same numbers: nothing to do, the request keeps waiting
    JOB.update(LOAD_ID=502)
    out, run = _sf_auto(eng)
    assert out["STATUS"] == "NO_CHANGE" and "same numbers" in run["MESSAGE"] and run["TRIGGER_BY"] == "LOAD"
    with eng.connect() as c:
        assert cp.request_detail(c, second)["STATUS"] == "PARKED"
    # straight to the plan table (no approval), from the next load: written at once, the history says why
    cps.save_link(eng, "boss", "FIT", 77, True, "APPLY")
    JOB.update(LOAD_ID=503)
    out, run = _sf_auto(eng)
    assert (out["STATUS"], out["REQ_STATUS"], run["MODE"]) == ("OK", "APPLIED", "APPLY")
    assert "written (no approval)" in run["MESSAGE"] and _fit(eng, "S1") == {"SLIM": 0.61, "LOOSE": 0.39}
    with eng.connect() as c:
        assert cp.request_detail(c, second)["STATUS"] == "WITHDRAWN"
        h = cp.history(c, "FIT", "MJ", "S1")
    assert h[0]["MADE_BY"] == cps.AUTO_USER and "monthly plan link of FIT is set to update directly" in h[0]["APPROVED_BY"]
    # the job's table gone at a load: failed, the same load tried again 30 minutes on
    JOB.update(TARGET_TABLE="SF_CONT_GONE", LOAD_ID=504)
    out, run = _sf_auto(eng)
    assert out["STATUS"] == "FAILED" and "SF_CONT_GONE is not in Rep_Data yet" in run["MESSAGE"]
    with eng.connect() as c:
        lk = cps.link(c, "FIT")
        assert lk["LAST_LOAD_ID"] is None and lk["NEXT_TRY_AT"] > cp.now_ist() and not lk["RUN_LOCK"]
        assert cps.due(c, cp.now_ist()) == [] and cps.due(c, cp.now_ist() + timedelta(minutes=31)) == ["FIT"]
    assert today == _today()


# ── one month, Wide or Long (2026-12-08) ──────────────────────────────────────
def _sf_one(eng, layout, rows, month="2026-12-01", updated="2026-12-08 00:20:00"):
    """FIT's job table as the one-month views load it: WIDE rows (ST_CD, MAJ_CAT, {SLIM, LOOSE}, NEW_VALUES) — a
    column per value + NEW_VALUES; LONG rows (ST_CD, MAJ_CAT, VALUE, CONT_PCT). CONT in %, + Get Data's own columns."""
    with eng.begin() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..#{SFT}') IS NOT NULL DROP TABLE [{SFT}]"))
        if layout == "WIDE":
            c.execute(text(f"CREATE TABLE [{SFT}] (SRC NVARCHAR(10), ST_CD NVARCHAR(20), MAJ_CAT NVARCHAR(100), PLAN_MONTH DATE, "
                           f"[SLIM] DECIMAL(18,4), [LOOSE] DECIMAL(18,4), NEW_VALUES NVARCHAR(4000), UPDATED_AT DATETIME2, "
                           f"_GD_RUN_ID BIGINT, _GD_LOADED_AT DATETIME2)"))
            for st, mc, v, new in rows:
                c.execute(text(f"INSERT INTO [{SFT}] (SRC, ST_CD, MAJ_CAT, PLAN_MONTH, [SLIM], [LOOSE], NEW_VALUES, UPDATED_AT) "
                               f"VALUES ('STORE', :st, :mc, :m, :a, :b, :n, :u)"),
                          {"st": st, "mc": mc, "m": month, "a": v.get("SLIM"), "b": v.get("LOOSE"), "n": new, "u": updated})
        else:
            c.execute(text(f"CREATE TABLE [{SFT}] (SRC NVARCHAR(10), ST_CD NVARCHAR(20), MAJ_CAT NVARCHAR(100), "
                           f"[VALUE] NVARCHAR(200), PLAN_MONTH DATE, CONT_PCT DECIMAL(18,4), UPDATED_AT DATETIME2, "
                           f"_GD_RUN_ID BIGINT, _GD_LOADED_AT DATETIME2)"))
            for st, mc, v, x in rows:
                c.execute(text(f"INSERT INTO [{SFT}] (SRC, ST_CD, MAJ_CAT, [VALUE], PLAN_MONTH, CONT_PCT, UPDATED_AT) "
                               f"VALUES ('STORE', :st, :mc, :v, :m, :x, :u)"),
                          {"st": st, "mc": mc, "v": v, "m": month, "x": x, "u": updated})


def _sf_raw(eng, rows, month="2026-12-01", updated="2026-12-08 16:20:00"):
    """FIT's job table as the raw view loads it (2026-12-08 later — user: "in job get data complete relevant columns
    only without change format"): the planners' rows as they are, rows (ST_CD, MAJ_CAT, SUB_VALUE, CONT_PCT fraction),
    + Get Data's own columns."""
    with eng.begin() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..#{SFT}') IS NOT NULL DROP TABLE [{SFT}]"))
        c.execute(text(f"CREATE TABLE [{SFT}] (SRC NVARCHAR(10), ST_CD NVARCHAR(20), MAJ_CAT NVARCHAR(100), "
                       f"SUB_VALUE NVARCHAR(200), MONTH_DATE DATE, CONT_PCT DECIMAL(38,6), UPDATED_AT DATETIME2, "
                       f"_GD_RUN_ID BIGINT, _GD_LOADED_AT DATETIME2)"))
        for st, mc, v, x in rows:
            c.execute(text(f"INSERT INTO [{SFT}] (SRC, ST_CD, MAJ_CAT, SUB_VALUE, MONTH_DATE, CONT_PCT, UPDATED_AT) "
                           f"VALUES (:src, :st, :mc, :v, :m, :x, :u)"),
                      {"src": "RDC" if st == "DW01" else "STORE", "st": st, "mc": mc, "v": v, "m": month, "x": x,
                       "u": updated})


ONE_MONTH = {("S1", "MJ"): {"SLIM": 60.0, "LOOSE": 40.0}, ("S2", "MJ"): {"SLIM": 50.0, "LOOSE": 50.0},
             ("CO", "MJ"): {"SLIM": 30.0, "REGULAR": 70.0}, ("S3", "MK"): {"A": 100.0, "B": 0.0, "(BLANK)": 0.0}}
WIDE_ROWS = [("S1", "MJ", {"SLIM": 60, "LOOSE": 40}, None), ("S2", "MJ", {"SLIM": 50, "LOOSE": 50}, None),
             ("CO", "MJ", {"SLIM": 30}, "REGULAR=70"),                    # REGULAR: a value with no column yet
             (" s3 ", "mk", {}, "A=100;B=0;(BLANK)=0")]                   # keys trimmed, upper case
LONG_ROWS = [("S1", "MJ", "SLIM", 60), ("S1", "MJ", "LOOSE", 40), ("S2", "MJ", "SLIM", 50), ("S2", "MJ", "LOOSE", 50),
             ("CO", "MJ", "SLIM", 30), ("CO", "MJ", "LOOSE", None), ("CO", "MJ", "REGULAR", 70),
             (" s3 ", "mk", "A", 100), (" s3 ", "mk", "B", 0), (" s3 ", "mk", None, 0)]
RAW_ROWS = [(st, mc, v, None if x is None else x / 100) for st, mc, v, x in LONG_ROWS]      # the planners' fractions


def test_monthly_plan_one_month_wide_and_long(eng, monkeypatch):
    """The one-month tables (2026-12-08): Wide reads the value columns + NEW_VALUES (a value with no column yet), Long
    reads VALUE + CONT_PCT, raw (the view since 2026-12-08 later) reads SUB_VALUE + CONT_PCT × 100 — the same plans
    and the same stamp every way; a table holding another month is refused
    with the month it holds; table_info names the month and the values waiting for a column; compare shows the month
    against the plan table as the link's run would check it (nothing written); wide_frame is the Upload Wide file."""
    monkeypatch.setattr(cps, "_INFO", {})
    _sf_one(eng, "WIDE", WIDE_ROWS)
    with eng.connect() as c:
        sh = cps.shape(c, SFT)
        assert (sh["SHAPE"], sh["VALUE_COLS"]) == ("WIDE", ["SLIM", "LOOSE"])
        parsed, info = cps.read_month(c, SFT, cps.month_of("2026-12"))
        assert parsed["plans"] == ONE_MONTH
        assert (parsed["layout"], info["SHAPE"], info["ROWS"], info["PLANS"], info["VALUES"], info["MONTH"]) == \
            ("wide", "WIDE", 4, 4, 6, "2026-12-01")
        assert set(cps.read_month(c, SFT, cps.month_of("2026-12-31"), ["mj"])[0]["plans"]) == \
            {("S1", "MJ"), ("S2", "MJ"), ("CO", "MJ")}
        with pytest.raises(ValueError, match="holds Dec-2026, not Jan-2027"):
            cps.read_month(c, SFT, cps.month_of("2027-01"))
        assert cps.months(c, SFT) == [{"MONTH": "2026-12-01", "ROWS": 4, "FILLED": 4, "UPDATED": "2026-12-08 00:20"}]
        ti = cps.table_info(c, SFT, 600)
        assert (ti["SHAPE"], ti["MONTH"], ti["VALUE_COLS"]) == ("WIDE", "2026-12-01", 2)
        assert ti["NEW"] == [{"VALUE": v, "PLANS": 1} for v in ("(BLANK)", "A", "B", "REGULAR")]
        assert cps.table_info(c, SFT, 600) is ti and cps.table_info(c, "SF_CONT_GONE", 9) is None   # kept per load
    stamp = info["STAMP"]
    _sf_one(eng, "LONG", LONG_ROWS[::-1], updated="2026-12-08 11:20:00")
    with eng.connect() as c:
        assert cps.shape(c, SFT)["SHAPE"] == "LONG"
        parsed, info = cps.read_month(c, SFT, cps.month_of("2026-12"))
        assert parsed["plans"] == ONE_MONTH and parsed["layout"] == "long" and info["STAMP"] == stamp   # same numbers
        assert cps.months(c, SFT) == [{"MONTH": "2026-12-01", "ROWS": 10, "FILLED": 9, "UPDATED": "2026-12-08 11:20"}]
        ti = cps.table_info(c, SFT, 601)
        assert (ti["SHAPE"], ti["MONTH"], ti["VALUE_COLS"], ti["NEW"]) == ("LONG", "2026-12-01", 0, [])
    # compare: the link's check of the month against Master_CONT_FIT, nothing written
    _sf_job(monkeypatch, LOAD_ID=601)
    before = _fit(eng, "S1")
    with eng.connect() as c:
        cmp_ = cps.compare(c, "FIT", "2026-12", None, "boss")
        assert (cmp_["TABLE"], cmp_["PLAN_TABLE"], cmp_["MONTH"], cmp_["LOAD_ID"]) == (SFT, FIT, "2026-12-01", 601)
        mj = next(x for x in cmp_["MAJ_CATS"] if x["MAJ_CAT"] == "MJ")
        assert (mj["PLANS"], mj["CHANGE"], mj["SAME"], mj["ERROR"]) == (3, 2, 1, 0)
        assert cmp_["MAJ_CATS"][0]["MAJ_CAT"] == "MJ" and {x["MAJ_CAT"] for x in cmp_["MAJ_CATS"]} == {"MJ", "MK"}
        one = cps.compare(c, "FIT", "2026-12", "mj", "boss")
        assert one["MAJ_CAT"] == "MJ" and one["VALUES"] == ["SLIM", "LOOSE", "REGULAR"]      # biggest share first
        rows = {r["ST_CD"]: r for r in one["ROWS"]}
        assert [r["ST_CD"] for r in one["ROWS"]] == ["CO", "S1", "S2"]
        assert rows["CO"]["CELLS"] == {"SLIM": [30.0, 30.0], "LOOSE": [70.0, 0.0], "REGULAR": [None, 70.0]}
        assert rows["S1"]["CELLS"] == {"SLIM": [65.0, 60.0], "LOOSE": [37.0, 40.0]} and rows["S1"]["STATUS"] == "READY"
        assert rows["S2"]["STATUS"] == "SAME" and rows["S2"]["CELLS"] == {"SLIM": [50.0, 50.0], "LOOSE": [50.0, 50.0]}
        assert len(cps.compare(c, "FIT", "2026-12", "MJ", "boss", keep=lambda s, mc: s != "S2")["ROWS"]) == 2  # scope
        df, rinfo, lk = cps.wide_frame(c, "FIT", "2026-12", ["MJ"])
    assert _fit(eng, "S1") == before                                                    # nothing written
    assert list(df.columns) == ["GRID", "ST_CD", "MAJ_CAT", "SLIM", "LOOSE", "REGULAR"]
    assert df[["ST_CD", "SLIM"]].values.tolist() == [["CO", 30.0], ["S1", 60.0], ["S2", 50.0]]
    assert df.loc[0, "REGULAR"] == 70.0 and df.loc[0, "LOOSE"] != df.loc[0, "LOOSE"]         # blank: not in the plan
    assert (rinfo["TABLE"], lk["GRID"]) == (SFT, "FIT")
    # the raw table (user, 2026-12-08: "conversion of data after get data based on requirement wide/long"): the
    # planners' rows as they are, converted here — × 100, one plan per ST_CD × MAJ_CAT
    _sf_raw(eng, RAW_ROWS[3:] + RAW_ROWS[:3] + [("DW01", "MJ", "SLIM", 0.55), ("DW01", "MJ", "LOOSE", 0.45)])
    JOB.update(LOAD_ID=602)
    with eng.connect() as c:
        sh = cps.shape(c, SFT)
        assert (sh["SHAPE"], sh["VALUE_COLS"], sh["MONTH_COL"]) == ("RAW", [], "MONTH_DATE")
        parsed, info = cps.read_month(c, SFT, cps.month_of("2026-12"))
        assert parsed["plans"] == {**ONE_MONTH, ("DW01", "MJ"): {"SLIM": 55.0, "LOOSE": 45.0}}   # an RDC row too
        assert (parsed["layout"], info["SHAPE"], info["ROWS"], info["PLANS"], info["UPDATED"]) == \
            ("long", "RAW", 12, 5, "2026-12-08 16:20:00")
        assert cps.read_month(c, SFT, cps.month_of("2026-12"), ["MJ", "MK"])[1]["STAMP"] != stamp   # DW01 added
        with pytest.raises(ValueError, match="holds Dec-2026, not Jan-2027"):
            cps.read_month(c, SFT, cps.month_of("2027-01"))
        assert cps.months(c, SFT) == [{"MONTH": "2026-12-01", "ROWS": 12, "FILLED": 11, "UPDATED": "2026-12-08 16:20"}]
        ti = cps.table_info(c, SFT, 602)
        assert (ti["SHAPE"], ti["MONTH"], ti["VALUE_COLS"], ti["NEW"]) == ("RAW", "2026-12-01", 0, [])
        assert cps.link(c, "FIT")["TABLE_INFO"]["SHAPE"] == "RAW"
        wide = cps.wide_frame(c, "FIT", "2026-12", ["MJ"])[0]
        long_, _, _ = cps.wide_frame(c, "FIT", "2026-12", ["MJ"], layout="long")
    _sf_raw(eng, RAW_ROWS)
    with eng.connect() as c:
        assert cps.read_month(c, SFT, cps.month_of("2026-12"))[1]["STAMP"] == stamp    # the same numbers as Wide / Long
    assert list(wide.columns) == ["GRID", "ST_CD", "MAJ_CAT", "SLIM", "LOOSE", "REGULAR"]
    assert wide["ST_CD"].tolist() == ["CO", "DW01", "S1", "S2"]
    assert list(long_.columns) == ["GRID", "ST_CD", "MAJ_CAT", "VALUE", "CONT_PCT"]               # Download Long
    assert long_[["ST_CD", "VALUE", "CONT_PCT"]].values.tolist() == [
        ["CO", "SLIM", 30.0], ["CO", "REGULAR", 70.0], ["DW01", "SLIM", 55.0], ["DW01", "LOOSE", 45.0],
        ["S1", "SLIM", 60.0], ["S1", "LOOSE", 40.0], ["S2", "SLIM", 50.0], ["S2", "LOOSE", 50.0]]


def test_monthly_plan_new_month_load(eng, monkeypatch):
    """A new month (2026-12-08): a linked job whose table still holds last month is loaded again by the 5-minute beat —
    at most once an hour, not while it loads or is switched off — and the update waits for that load before it reads."""
    from datetime import datetime
    monkeypatch.setattr(cps, "_INFO", {})
    _sf_raw(eng, RAW_ROWS[:4], month="2026-11-01")
    _sf_job(monkeypatch, LOAD_ID=600)
    started = []
    monkeypatch.setattr(cps, "_start_load", lambda jid, user: started.append((jid, user)) or 900 + len(started))
    cps.save_link(eng, "boss", "FIT", None, True)
    dec1 = datetime(2026, 12, 1, 0, 5)
    with eng.connect() as c:
        assert cps.link(c, "FIT")["TABLE_INFO"]["MONTH"] == "2026-11-01"
        assert cps.due(c, datetime(2026, 11, 30, 23, 0)) == ["FIT"]                 # November: its month
        assert cps.due(c, dec1.replace(hour=7)) == []                                # December: wait for the load
    assert cps.month_loads(eng, dec1) == [{"GRID": "FIT", "JOB_ID": 77, "GD_RUN_ID": 901, "HELD": "2026-11-01"}]
    assert started == [(77, cps.MONTH_USER)]
    assert cps.month_loads(eng, dec1 + timedelta(minutes=30)) == []                 # at most hourly
    JOB.update(RUNNING=True, RUN_NOW=901)
    assert cps.month_loads(eng, dec1 + timedelta(minutes=61)) == []                 # loading now
    JOB.update(RUNNING=False, RUN_NOW=None, ENABLED=False)
    assert cps.month_loads(eng, dec1 + timedelta(minutes=61)) == []                 # switched off
    JOB.update(ENABLED=True)
    assert [x["GD_RUN_ID"] for x in cps.month_loads(eng, dec1 + timedelta(minutes=61))] == [902]
    _sf_raw(eng, RAW_ROWS[:4], month="2026-12-01")                                   # the load brings December
    JOB.update(LOAD_ID=601)
    assert cps.month_loads(eng, dec1 + timedelta(hours=3)) == [] and len(started) == 2
    with eng.connect() as c:
        assert cps.due(c, dec1.replace(hour=7)) == ["FIT"]
        assert cps.link(c, "FIT")["MONTH_LOAD_AT"] == dec1 + timedelta(minutes=61)


def test_monthly_plan_link_and_setup(eng, monkeypatch):
    """A link (after each load on by default, for approval — user, 2026-12-08: "run automate after complete job") and
    Set up jobs: the view made when its SQL is not the raw one-month view (none yet, or an earlier Wide / Long /
    12-month view), the job made (On a schedule, daily 00:15, 11:00, 14:00, 17:00 IST) or its key set to MAJ_CAT,
    ST_CD, SUB_VALUE — its trigger is Get Data's own, never changed here (user, 2026-12-08: "already implemented
    schedule in get job than why using here") — a load when the view or job is new. Get Data and Snowflake are
    fakes here."""
    from app.services import get_data_snowflake as gsf
    from app.services import get_data_sync_service as gds
    _sf_job(monkeypatch)
    with eng.begin() as c:
        cps.ensure_tables(c)
        cps.ensure_tables(c)                                    # again: the added columns are there
        c.execute(text(f"ALTER TABLE [{cps.SRC}] ADD LAYOUT NVARCHAR(10) NULL, VIEW_LAYOUT NVARCHAR(10) NULL"))  # 08-Dec
        lk = cps.link(c, "FIT")
        c.execute(text(f"CREATE TABLE [{GDV}] (VIEW_NAME NVARCHAR(128), VIEW_SQL NVARCHAR(MAX), STATUS NVARCHAR(20), "
                       f"SF_DATABASE NVARCHAR(128), SF_SCHEMA NVARCHAR(128))"))
    assert (lk["ON_LOAD"], lk["UPDATE_MODE"], lk["OWN_JOB"], lk["VIEW_AT"]) == (True, "SUBMIT", True, None)
    assert not {"LAYOUT", "VIEW_LAYOUT"} & set(lk)                                    # an earlier layout: not read
    out = cps.save_link(eng, "boss", "FIT", None, False, "APPLY")
    assert (out["ON_LOAD"], out["UPDATE_MODE"]) == (False, "APPLY")
    assert cps.save_link(eng, "boss", "FIT", None)["ON_LOAD"] is True                # on by default
    with eng.connect() as c:                                                          # no schedule on the link
        cols = {r[0] for r in c.execute(text(f"SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('dbo.{cps.SRC}')"))}
    assert {"ON_LOAD", "UPDATE_MODE", "VIEW_AT", "VIEW_BY", "MONTH_LOAD_AT", "SF_NAME"} <= cols
    assert not cols & {"GD_TRIGGER", "GD_SCHEDULE", "AUTO_MODE", "AUTO_TIME", "LAST_AUTO_DAY"}
    # Set up / update with fake Get Data + Snowflake
    jobs, views, pushed, started = {}, [], [], []

    def create_view(name, sql, desc, user):
        views.append((name, sql))
        with eng.begin() as c:
            c.execute(text(f"DELETE FROM [{GDV}] WHERE VIEW_NAME = :n"), {"n": name})
            c.execute(text(f"INSERT INTO [{GDV}] VALUES (:n, :s, 'active', :d, :sc)"),
                      {"n": name, "s": sql, "d": gsf.GD_DATABASE, "sc": gsf.GD_SCHEMA})
        return {"created": True}

    def create_job(p, user):
        jobs[77] = {"JOB_ID": 77, "JOB_NAME": p["job_name"], "SOURCE_OBJECT": p["source_object"],
                    "TARGET_TABLE": p["target_table"], "KEY_COLS": p["key_cols"], "TRIGGER_TYPE": p["trigger_type"],
                    "SCHEDULE_CONFIG": p.get("schedule_config"), "WATCH_CONFIG": p.get("watch_config"), "ENABLED": True}
        return dict(jobs[77])

    def push(jid, p, user):
        pushed.append(p)
        jobs[jid].update(KEY_COLS=p["key_cols"], TRIGGER_TYPE=p["trigger_type"], SCHEDULE_CONFIG=p.get("schedule_config"),
                         WATCH_CONFIG=p.get("watch_config"))
        return dict(jobs[jid])

    monkeypatch.setattr(gds, "ensure_tables", lambda: None)
    monkeypatch.setattr(gds, "list_jobs", lambda *a, **k: [dict(j) for j in jobs.values()])
    monkeypatch.setattr(gds, "create_job", create_job)
    monkeypatch.setattr(gds, "get_job", lambda jid, raw=False: dict(jobs[jid]) if jid in jobs else None)
    monkeypatch.setattr(gsf, "create_view", create_view)
    monkeypatch.setattr(cps, "_push_job", push)
    monkeypatch.setattr(cps, "_start_load", lambda jid, user: started.append(jid) or 700 + len(started))

    def setup(**kw):
        return cps.setup_jobs(eng, "boss", grids=["FIT"], **kw)[0]

    r = setup(run="changed")
    assert (r["VIEW_DONE"], r["JOB_DONE"], r["JOB_ID"], r["TABLE"], r["RUN_ID"], r["ERROR"]) == \
        ("made", "made", 77, SFT, 701, None)
    assert not {"LAYOUT", "VALUES", "COLUMNS"} & set(r)
    assert views == [("V_GD_CONT_FIT", cps.view_sql("FIT"))]                          # the raw one-month view
    assert (jobs[77]["KEY_COLS"], jobs[77]["TRIGGER_TYPE"], jobs[77]["SCHEDULE_CONFIG"]) == \
        (["MAJ_CAT", "ST_CD", "SUB_VALUE"], "schedule", cps.DEFAULT_SCHEDULE)
    with eng.connect() as c:
        lk = cps.link(c, "FIT")
    assert lk["VIEW_BY"] == "boss" and lk["VIEW_AT"] is not None
    r = setup(run="changed")                                                     # nothing new: nothing done
    assert (r["VIEW_DONE"], r["JOB_DONE"], r["RUN_ID"], len(views), pushed) == ("kept", "kept", None, 1, [])
    jobs[77].update(TRIGGER_TYPE="on_change", SCHEDULE_CONFIG={"freq": "daily", "times": ["06:00"]},  # Get Data › Sync
                    WATCH_CONFIG={"tables": cps.watch_tables("FIT")})                                # Jobs changed it
    r = setup(run="changed")
    assert (r["VIEW_DONE"], r["JOB_DONE"], r["RUN_ID"], pushed) == ("kept", "kept", None, [])         # kept as it is
    # the live view + job of 08-Dec 15:17 (Wide, keyed MAJ_CAT, ST_CD): the view made again, only the key set
    with eng.begin() as c:
        c.execute(text(f"UPDATE [{GDV}] SET VIEW_SQL = 'SELECT ST_CD, MAJ_CAT, PLAN_MONTH, [SLIM] FROM W'"))
    jobs[77]["KEY_COLS"] = ["MAJ_CAT", "ST_CD"]
    r = setup(run="changed")
    assert (r["VIEW_DONE"], r["JOB_DONE"], r["RUN_ID"]) == ("made again", "changed (key)", 702)
    assert views[-1] == ("V_GD_CONT_FIT", cps.view_sql("FIT")) and jobs[77]["KEY_COLS"] == ["MAJ_CAT", "ST_CD", "SUB_VALUE"]
    assert (pushed[-1]["trigger_type"], pushed[-1]["watch_config"]) == ("on_change", {"tables": cps.watch_tables("FIT")})
    # Get Data refuses the view: that grid's error, no load
    with eng.begin() as c:
        c.execute(text(f"UPDATE [{GDV}] SET STATUS = 'error'"))
    monkeypatch.setattr(gsf, "create_view", lambda *a: {"created": False, "validation": {"checks": [
        {"ok": False, "label": "Read-only", "detail": "not a SELECT"}]}})
    r = setup(run=True)
    assert (r["ERROR"], r["RUN_ID"], len(started)) == ("Get Data refused the view — Read-only: not a SELECT", None, 2)


def test_monthly_plan_update_when_the_load_ends(eng, monkeypatch):
    """The update when the load ends (user, 2026-12-08: "simple mai chahta hun ki run automate after complete job
    related the same"): Get Data calls its after-load hooks after each good load; CONT% Plan's starts the update of
    the grids whose link uses that job ('after each load' on) — the raw rows converted (× 100, one plan per store ×
    MAJ_CAT), compared with the plan table, the changed plans sent for approval. Once per load, whatever started it —
    a Run now by hand on a server that runs no scheduled work too (user, 2026-12-10: "in case run job manual than also
    complete process after get data"); the run says how the load started. Another job's load or a link switched off:
    nothing."""
    from app.services import background_duties as bd
    from app.services import get_data_sync_service as gds
    assert cps.on_gd_load in gds._AFTER_LOAD                                         # hooked when the module loads
    got = []
    monkeypatch.setattr(gds, "_AFTER_LOAD", [lambda j, r: 1 / 0, lambda j, r: got.append((j, r))])
    gds._after_load(77, 610)
    assert got == [(77, 610)]                                                        # one hook failing stops no other
    monkeypatch.setattr(cps, "_INFO", {})
    _sf_raw(eng, [("S1", "MJ", "SLIM", 0.6), ("S1", "MJ", "LOOSE", 0.4),             # 65 / 37 today → changes
                  ("S2", "MJ", "SLIM", 0.5), ("S2", "MJ", "LOOSE", 0.5)],            # today's plan → no change
            month=cps.month_of(None).isoformat())                            # an auto run reads the month running now
    _sf_job(monkeypatch, LOAD_ID=610)
    with eng.begin() as c:
        cps.ensure_tables(c)
    monkeypatch.setattr(bd, "applied", lambda: False)                                # a server with no scheduled work
    from app.database import session as dbs
    monkeypatch.setattr(dbs, "get_data_engine", lambda: eng)                         # (no engine given: Get Data's)
    _gd_run(eng, 610, "MANUAL", "santosh")
    assert cps.on_gd_load(78, 611, wait=True) == []                                  # another job's load
    assert cps.on_gd_load(77, 610, wait=True) == ["FIT"]                             # Run now by hand: updated too
    with eng.connect() as c:
        runs = cps.runs(c, "FIT")
        lk = cps.link(c, "FIT")
        r = cp.request_detail(c, runs[0]["REQ_ID"])
    assert len(runs) == 1
    assert (runs[0]["STATUS"], runs[0]["REQ_STATUS"], runs[0]["TRIGGER_BY"], runs[0]["LOAD_ID"], runs[0]["MODE"]) == \
        ("OK", "PARKED", "LOAD", 610, "SUBMIT")
    assert (runs[0]["CHANGED"], runs[0]["SAME"], runs[0]["ERRORS"]) == (1, 1, 0)
    assert (lk["LAST_LOAD_ID"], r["CREATED_BY"], r["PLANS"]) == (610, cps.AUTO_USER, 1)
    assert "after load #610 (Run now by santosh)" in r["REMARKS"] and "load #610 (Run now by santosh)" in runs[0]["MESSAGE"]
    assert _fit(eng, "S1")["SLIM"] == 0.65                                           # waits for approval
    assert cps.on_gd_load(77, 610, eng, wait=True) == ["FIT"]                        # the same load again: no new run
    with eng.connect() as c:
        assert len(cps.runs(c, "FIT")) == 1 and cps.due(c) == []
    cps.save_link(eng, "boss", "FIT", None, False)                                   # switched off: nothing
    JOB.update(LOAD_ID=612)
    assert cps.on_gd_load(77, 612, eng, wait=True) == []
    cps.save_link(eng, "boss", "FIT", None, True)                                    # on again: the scheduled load
    _gd_run(eng, 612, "AUTO", "scheduler")
    assert cps.on_gd_load(77, 612, eng, wait=True) == ["FIT"]
    with eng.connect() as c:
        last = cps.runs(c, "FIT", 1)[0]
    # switched on again = acted on afresh (save_link clears the stamp): a new request, the earlier one withdrawn
    assert last["STATUS"] == "OK" and "load #612 (scheduled)" in last["MESSAGE"] and "withdrew the earlier" in last["MESSAGE"]


def test_monthly_plan_add_and_remove_grid(eng, monkeypatch):
    """Which grids are on Monthly plans is the link table's, not the code's (user, 2026-12-10: "in case if need to remove
    one of grid and add another one than how to setup and manage?"): the seven are seeded once with their
    VW_MTF_CONT_<X> (SF_NAME); Remove deletes the link and switches its Get Data job off (never seeded again, no update
    after its loads); Add grid checks the grid's plan table, the planners' view (columns, read by no other grid), switches
    an earlier job on again and sets it up; Add grid's lists come from the plan tables and Snowflake (fakes here)."""
    from app.services import get_data_snowflake as gsf
    from app.services import get_data_sync_service as gds
    _sf_job(monkeypatch)
    with eng.begin() as c:
        cps.ensure_tables(c)
        assert cps._specs(c) == cps.SPECS                                            # seeded with their views
        assert {r[0]: r[1] for r in c.execute(text(f"SELECT GRID, SF_NAME FROM [{cps.SRC}]"))} == dict(cps.SPECS)
        c.execute(text(f"ALTER TABLE [{cps.SRC}] DROP COLUMN SF_NAME"))               # a table of 08-Dec (live)
        cps.ensure_tables(c)                                                         # gets the column, filled
        assert {r[0]: r[1] for r in c.execute(text(f"SELECT GRID, SF_NAME FROM [{cps.SRC}]"))} == dict(cps.SPECS)
    switched = []
    monkeypatch.setattr(gds, "set_enabled", lambda jid, on, user: switched.append((jid, on, user)))
    # Remove FIT: off the list, its job switched off; the table is not seeded again
    out = cps.remove_grid(eng, "boss", "fit")
    assert (out["GRID"], out["JOB_ID"], out["JOB_OFF"], out["SHARED_WITH"]) == ("FIT", 77, True, [])
    assert switched == [(77, False, "boss")]
    with eng.begin() as c:
        cps.ensure_tables(c)
        assert "FIT" not in {lk["GRID"] for lk in cps.links(c)} and cps.due(c) == []
        with pytest.raises(ValueError, match="has no monthly plan link"):
            cps.link(c, "FIT")
    assert cps.on_gd_load(77, 900, eng, wait=True) == []                             # its loads update nothing
    with pytest.raises(ValueError, match="has no monthly plan link"):
        cps.remove_grid(eng, "boss", "FIT")
    # Add grid's lists: the plan tables (listed or not) and the planners' views
    monkeypatch.setattr(gsf, "list_objects", lambda schema, like=None, database=None, limit=1000: [
        {"name": "VW_MTF_CONT_FIT", "object": "V2RETAIL.AKS_SILVER.VW_MTF_CONT_FIT", "type": "view"},
        {"name": "VW_MTF_CONT_SEG", "object": "V2RETAIL.AKS_SILVER.VW_MTF_CONT_SEG", "type": "view"},
        {"name": "VW_MTF_CONT_NEW", "object": "V2RETAIL.AKS_SILVER.VW_MTF_CONT_NEW", "type": "view"},
        {"name": "VW_MTF_CONT_OLD_T", "object": "V2RETAIL.AKS_SILVER.VW_MTF_CONT_OLD_T", "type": "table"}])
    with eng.connect() as c:
        src = cps.sources(c)
    assert [(v["X"], v["USED_BY"]) for v in src["VIEWS"]] == [("FIT", None), ("SEG", "RNG_SEG"), ("NEW", None)]
    assert {g["GRID"]: g["LISTED"] for g in src["GRIDS"]} == {"FIT": False, "RNG_SEG": True, "SZ": True}
    # Add FIT back: checked, its old job switched on again, set up for it alone
    cols = list(cps.RAW_COLS)
    monkeypatch.setattr(gsf, "describe_object", lambda obj: {"object": obj, "columns": [{"name": c} for c in cols]})
    monkeypatch.setattr(gds, "list_jobs", lambda *a, **k: [{"JOB_ID": 77, "SOURCE_OBJECT": cps.view_object("FIT"),
                                                            "ENABLED": False}])
    calls = []
    monkeypatch.setattr(cps, "setup_jobs", lambda engine, user, run=False, grids=None: calls.append((run, grids)) or [
        {"GRID": "FIT", "JOB_ID": 77, "VIEW_DONE": "kept", "JOB_DONE": "kept", "RUN_ID": 701, "ERROR": None}])
    with pytest.raises(ValueError, match="is the monthly plan of RNG_SEG already"):
        cps.add_grid(eng, "boss", "FIT", "seg")
    with pytest.raises(ValueError, match="not a monthly plan view name"):
        cps.add_grid(eng, "boss", "FIT", "fit plan")
    cols.remove("CONT_PCT")
    with pytest.raises(ValueError, match="VW_MTF_CONT_FIT has no CONT_PCT column"):
        cps.add_grid(eng, "boss", "FIT", "VW_MTF_CONT_FIT")
    cols.append("CONT_PCT")
    out = cps.add_grid(eng, "boss", "FIT", "V2RETAIL.AKS_SILVER.VW_MTF_CONT_FIT")
    assert (out["GRID"], out["SF_NAME"], out["SETUP"]["JOB_DONE"]) == ("FIT", "FIT", "kept · switched on again")
    assert calls == [(True, ["FIT"])] and switched[-1] == (77, True, "boss")
    with eng.connect() as c:
        lk = cps.link(c, "FIT")
        assert (lk["SF_NAME"], lk["ON_LOAD"], lk["UPDATE_MODE"], lk["JOB_ID"], lk["VIEW"]) == \
            ("FIT", True, "SUBMIT", 77, cps.view_object("FIT"))
        assert cps._specs(c) == cps.SPECS                                        # back in its place among the seven
    with pytest.raises(ValueError, match="on the Monthly plans list already"):
        cps.add_grid(eng, "boss", "FIT", "NEW")
    # another grid on another view: SZ off, then on with VW_MTF_CONT_NEW
    cps.remove_grid(eng, "boss", "SZ")
    out = cps.add_grid(eng, "boss", "SZ", "new", run=False)
    with eng.connect() as c:
        assert dict(cps._specs(c))["SZ"] == "NEW" and cps.link(c, "SZ")["VIEW"] == cps.view_object("NEW")
    with pytest.raises(ValueError, match="no plan table|not a CONT% plan table"):
        cps.add_grid(eng, "boss", "NOPE", "NEW2")


def _gd_run(eng, run_id, run_type, by):
    """A Get Data run as GD_RUN logs it (only what CONT% reads: how the load started)."""
    with eng.begin() as c:
        c.execute(text(f"IF OBJECT_ID('tempdb..#{cps.GD_RUN}') IS NULL CREATE TABLE [{cps.GD_RUN}] "
                       f"(RUN_ID BIGINT, RUN_TYPE NVARCHAR(10), TRIGGERED_BY NVARCHAR(200))"))
        c.execute(text(f"INSERT INTO [{cps.GD_RUN}] (RUN_ID, RUN_TYPE, TRIGGERED_BY) VALUES (:r, :t, :b)"),
                  {"r": run_id, "t": run_type, "b": by})


def test_monthly_plan_load_errors(eng, monkeypatch):
    """Load errors (user, 2026-12-10: "also validate error"): a value given twice in a plan with different numbers →
    that plan is an ERROR — left out (today's plan stays), listed by Compare and the run, counted in ERRORS; the same
    number twice is no harm; a blank ST_CD is an ERROR row too; the other plans go on."""
    monkeypatch.setattr(cps, "_INFO", {})
    month = cps.month_of(None)
    _sf_raw(eng, [("S1", "MJ", "SLIM", 0.6), ("S1", "MJ", "LOOSE", 0.4), ("S1", "MJ", "LOOSE", 0.3),   # LOOSE 40 / 30
                  ("S2", "MJ", "SLIM", 0.6), ("S2", "MJ", "LOOSE", 0.4), ("S2", "MJ", "LOOSE", 0.4),   # 40 twice: fine
                  ("", "MJ", "SLIM", 1.0)],                                                            # no ST_CD
            month=month.isoformat())
    _sf_job(monkeypatch, LOAD_ID=620)
    with eng.begin() as c:
        cps.ensure_tables(c)
    with eng.connect() as c:
        parsed, info = cps.read_month(c, SFT, month)
        cmp_ = cps.compare(c, "FIT", month, None, "boss")
        one = cps.compare(c, "FIT", month, "MJ", "boss")
    assert parsed["plans"] == {("S2", "MJ"): {"SLIM": 60.0, "LOOSE": 40.0}}
    errs = {(e["ST_CD"], e["MAJ_CAT"]): e["error"] for e in parsed["errors"]}
    assert set(errs) == {("S1", "MJ"), ("", "MJ")} and info["PLANS"] == 1
    assert errs[("S1", "MJ")] == ("the load gives LOOSE 2 times (40% / 30%) — left out, today's plan stays "
                                  "(fix it in Snowflake)")
    assert {k: cmp_["MAJ_CATS"][0][k] for k in ("MAJ_CAT", "PLANS", "CHANGE", "ERROR")} == \
        {"MAJ_CAT": "MJ", "PLANS": 3, "CHANGE": 1, "ERROR": 2}
    assert cmp_["SUMMARY"]["ERROR"] == 2 and cmp_["SUMMARY"]["FILE_ERRORS"] == 2
    rows = {r["ST_CD"]: r for r in one["ROWS"]}
    assert rows["S1"]["STATUS"] == "ERROR" and "LOOSE 2 times" in rows["S1"]["NOTE"]
    assert rows["S1"]["CELLS"]["LOOSE"] == [37.0, 37.0]                              # today's stays
    assert rows[""]["STATUS"] == "ERROR" and rows["S2"]["STATUS"] == "READY"
    out, run = _sf_auto(eng)
    assert (out["STATUS"], run["CHANGED"], run["ERRORS"]) == ("OK", 1, 2)
    assert "2 errors (2 in the load itself, left out)" in run["MESSAGE"]
    assert {(d["ST_CD"], d["STATUS"]) for d in run["DETAIL"]} == {("S1", "ERROR"), ("", "ERROR")}
    with eng.connect() as c:
        assert cp.request_detail(c, run["REQ_ID"])["PLANS"] == 1                      # S2 only goes for approval
    assert _fit(eng, "S1") == {"SLIM": 0.65, "LOOSE": 0.37}


def test_upload_table_layout_writes_its_names(eng):
    import pandas as pd
    table = pd.DataFrame([
        {"ST_CD": "S1", "ST_NM": "ONE NEW", "SUB_DIV": None, "MAJ_CAT": "MJ", "FIT": "SLIM", "CONT": 0.6},
        {"ST_CD": "S1", "ST_NM": None, "SUB_DIV": "SD9", "MAJ_CAT": "MJ", "FIT": "LOOSE", "CONT": 0.4},
        {"ST_CD": "S2", "ST_NM": "TWO NEW", "SUB_DIV": None, "MAJ_CAT": "MJ", "FIT": "LOOSE", "CONT": None},   # CONT blank: no change
    ])
    with eng.connect() as c:
        g = cp.grid(c, "FIT")
        r = cp.check_upload(c, g, cp.read_upload(table, ["FIT", "RNG_SEG", "SZ"]), "none", user="maker")
    assert {x["ST_CD"]: x["STATUS"] for x in r["rows"]} == {"S1": "READY", "S2": "SAME"}
    assert r["details"] == {("S1", "MJ"): {"ST_NM": "ONE NEW", "SUB_DIV": "SD9"}}
    d = cp.commit_upload(eng, "maker", None, "FIT", "t.xlsx", r["ok"], r["details"])
    cp.submit(eng, "maker", None, d["REQ_ID"], "names")
    cp.decide(eng, "chk", None, [], d["REQ_ID"], "APPROVE")
    with eng.connect() as c:
        got = sorted(tuple(x) for x in c.execute(text(f"SELECT FIT, ST_NM, SUB_DIV, CONT FROM [{FIT}] WHERE ST_CD = 'S1'")).fetchall())
    assert got == [("LOOSE", "ONE NEW", "SD9", 0.4), ("SLIM", "ONE NEW", "SD9", 0.6)]


# ── e-mails ──────────────────────────────────────────────────────────────────
def test_email_after_every_transaction(eng, monkeypatch):
    # viewer is named too, but has no Approve right: never mailed as an approver
    _only(eng, {"LEVEL": 1, "NAME": "Planner", "APPROVER_MOBILES": [M("planner"), M("viewer")]})
    rid = cp.add_plans(eng, "maker", "Maker", "FIT", "MJ", ["S2"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    assert SENT == []                                                        # a draft tells nobody
    cp.submit(eng, "maker", "Maker", rid, "why")
    cp.decide(eng, "planner", "Planner", ["PLANNER"], rid, "APPROVE")
    # waiting: the approver alone with an own review link + the comparison as Excel; the maker told apart
    assert [(to, cc) for to, cc, _ in SENT] == [(["planner@t"], []), (["maker@t"], []), (["maker@t"], ["planner@t"])]
    assert "REQ-%d FIT — waiting for your approval" % rid in SENT[0][2] and "approved by Planner and applied" in SENT[2][2]
    assert "/api/v1/cont-plan/mail/decide?t=" not in BODIES[0]                 # no address known yet: no link
    assert ATTS[0][0][0] == "REQ-%d_FIT_comparison.xlsx" % rid and ATTS[0][0][1][:2] == b"PK" and ATTS[1] is None
    assert "What changes</b> — 1 plan(s), 2 value(s) change, biggest move 10 points" in BODIES[0]
    with eng.connect() as c:
        mails = cp.request_detail(c, rid)["emails"]
    assert [(m["EVENT"], m["STATUS"], m["TO_LIST"], m["CC_LIST"]) for m in mails] == \
        [("APPLY", "SENT", "maker@t", "planner@t"), ("SUBMIT", "SENT", "maker@t", None), ("SUBMIT", "SENT", "planner@t", None)]
    # withdraw tells the level it waited on; return / reject tell the maker
    SENT.clear()
    w = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    cp.submit(eng, "maker", None, w, "w")
    cp.withdraw(eng, "maker", None, w)
    rt = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 52, "LOOSE": 48})["REQ_ID"]
    cp.submit(eng, "maker", None, rt, "r")
    cp.decide(eng, "planner", None, ["PLANNER"], rt, "RETURN", "redo")
    assert [(s.split(" — ")[1], to, cc) for to, cc, s in SENT] == [
        ("waiting for your approval", ["planner@t"], []), ("waiting for your approval", ["maker@t"], []),
        ("withdrawn by the maker", ["planner@t"], ["maker@t"]),
        ("waiting for your approval", ["planner@t"], []), ("waiting for your approval", ["maker@t"], []),
        ("returned to the maker by planner", ["maker@t"], ["planner@t"])]
    # an upload's draft tells its maker; nobody with an address → logged NOT_SENT
    SENT.clear()
    ok = {("S1", "MJ"): {"SLIM": 0.6, "LOOSE": 0.4}}
    up = cp.commit_upload(eng, "maker", None, "FIT", "a.xlsx", ok)
    ghost = cp.commit_upload(eng, "ghost", None, "FIT", "b.xlsx", ok)
    assert SENT == [(["maker@t"], [], SENT[0][2])] and "draft ready to submit" in SENT[0][2]
    with eng.connect() as c:
        assert [(m["EVENT"], m["STATUS"]) for m in cp.request_detail(c, up["REQ_ID"])["emails"]] == [("UPLOAD", "SENT")]
        g = cp.request_detail(c, ghost["REQ_ID"])["emails"]
    assert [(m["STATUS"], m["ERROR"]) for m in g] == [("NOT_SENT", "nobody to tell")]
    # a mail that blows up never stops the change
    monkeypatch.setattr(notify, "deliver", lambda *a: 1 / 0)
    x = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 55, "B": 45})["REQ_ID"]
    assert cp.submit(eng, "maker", None, x, "x")["STATUS"] == "PARKED"


def test_maker_skips_own_level_and_top_level_writes_directly(eng):
    _only(eng, {"LEVEL": 1, "NAME": "Planner", "APPROVER_MOBILES": [M("planner"), M("chk")]},
          {"LEVEL": 2, "NAME": "Head", "WHEN_RULE": "CO", "APPROVER_MOBILES": [M("head")]})
    # planner approves level 1: a store change (only level 1 needed) goes to the levels above — head
    rid = cp.add_plans(eng, "planner", "Planner", "FIT", "MJ", ["S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    d = cp.submit(eng, "planner", "Planner", rid, "own store", mobile=M("planner"))
    assert ([x["LEVEL"] for x in d["LEVELS"]], d["LEVEL_DONE"], d["NEXT_LEVEL"]["NAME"]) == ([2], 0, "Head")
    assert "the maker approves level 1" in d["NEXT_LEVEL"]["WHY"]
    assert [x["ACTION"] for x in d["log"]] == ["SUBMIT"] and _waiting() == (["head@t"], ["planner@t"])
    with pytest.raises(PermissionError, match="approved by one of: Head"):
        cp.decide(eng, "chk", None, [], rid, "APPROVE")                     # a level-1 peer cannot pass it
    assert cp.decide(eng, "head", None, [], rid, "APPROVE")["STATUS"] == "APPLIED"
    # head approves the top level: nobody above — a change of theirs is written at submit, like an admin's
    rid2 = cp.add_plans(eng, "head", "Head", "FIT", "MJ", ["S2"], {"SLIM": 50, "LOOSE": 50})["REQ_ID"]
    d2 = cp.submit(eng, "head", "Head", rid2, "mine", mobile=M("head"))
    assert (d2["STATUS"], d2["DIRECT"], d2["LEVELS"]) == ("APPLIED", "the top-level approver (level 2)", [])
    assert [(x["ACTION"], x["COMMENT"]) for x in d2["log"]][1] == ("NO_APPROVAL", "made by the top-level approver (level 2) — no approval needed")
    assert _fit(eng, "S2") == {"SLIM": 0.5, "LOOSE": 0.5}
    # the maker is told, and the admins
    assert SENT[-1][:2] == (["head@t"], ["boss@t"])
    assert "applied — no approval needed (made by the top-level approver (level 2))" in SENT[-1][2]
    with eng.connect() as c:
        assert cp.history(c, "FIT", "MJ", "S2")[0]["APPROVED_BY"] == "no approval needed — made by the top-level approver (level 2)"
    # ... a dated one is scheduled the same way
    rid4 = cp.add_plans(eng, "head", "Head", "FIT", "MK", ["CO"], {"A": 50, "B": 50})["REQ_ID"]
    d4 = cp.submit(eng, "head", "Head", rid4, "for a day", cp.DATED, _today(), _today(), mobile=M("head"))
    assert d4["STATUS"] == "SCHEDULED" and d4["applied"]["started"] == 1 and _fit(eng, "CO", "MK") == {"A": 0.5, "B": 0.5}
    # a top-level approver whose data scope leaves out a plan is refused with why
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("narrow")]})
    rid5 = cp.add_plans(eng, "narrow", "Narrow", "FIT", "MJ", ["S1", "S2"], {"SLIM": 50, "LOOSE": 50})["REQ_ID"]
    with pytest.raises(ValueError, match="written without approval — but Narrow \\(9000000008\\)'s data scope leaves out S1"):
        cp.submit(eng, "narrow", "Narrow", rid5, "two stores", mobile=M("narrow"))
    _only(eng, {"LEVEL": 1, "NAME": "Planner", "APPROVER_MOBILES": [M("planner"), M("chk")]},
          {"LEVEL": 2, "NAME": "Head", "WHEN_RULE": "CO", "APPROVER_MOBILES": [M("head")]})
    # a maker named nowhere: the levels as they are
    rid3 = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 45, "LOOSE": 55})["REQ_ID"]
    d3 = cp.submit(eng, "maker", None, rid3, "plain")
    assert ([x["LEVEL"] for x in d3["LEVELS"]], d3["LEVEL_DONE"]) == ([1], 0)


def test_submit_needs_someone_who_can_approve(eng):
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("viewer"), M("narrow")]})
    # S1: viewer has no Approve right, narrow's data scope is store S2 only — nobody can
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    with pytest.raises(ValueError) as e:
        cp.submit(eng, "maker", None, rid, "s1")
    assert "Nobody at level 1 can approve this request" in str(e.value)
    assert "Viewer (9000000007) has no 'Approve / return / reject' right" in str(e.value)
    assert "Narrow (9000000008)'s data scope leaves out S1 · MJ" in str(e.value)
    cp.remove_plan(eng, "maker", rid, "S1", "MJ")
    cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 60, "LOOSE": 40}, rid)
    d = cp.submit(eng, "maker", None, rid, "s2")                            # S2: narrow can
    assert [a["LABEL"] for a in d["NEXT_LEVEL"]["APPROVERS"]] == ["Narrow (9000000008)"]
    assert _waiting() == (["narrow@t"], ["maker@t"])                         # mailed: only who can approve
    # a rule from before employees were named still works through its role (the live rule "ajay")
    _only(eng, {"LEVEL": 1, "NAME": "Old", "APPROVER_ROLES": "PLANNER"})
    rid2 = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 50, "B": 50})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid2, "x")
    assert [a["LABEL"] for a in d["NEXT_LEVEL"]["APPROVERS"]] == ["Planner (9000000003)"]
    assert _waiting() == (["planner@t"], ["maker@t"])
    cp.withdraw(eng, "maker", None, rid2)
    rid2 = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 50, "B": 50})["REQ_ID"]
    # nothing set up is refused
    with eng.begin() as c:
        c.execute(text(f"DELETE FROM [{store.FLOW}]"))
    with pytest.raises(ValueError, match="Approval is not set up for CONT% Plan"):
        cp.submit(eng, "maker", None, rid2, "x")
    with eng.begin() as c:
        with pytest.raises(ValueError, match="No ARS user has the mobile number 9999999999"):
            store.write_set(c, {"CODE": "X", "NAME": "X", "LEVELS": [{"NAME": "X", "MOBILES": ["+91 99999 99999"]}]}, "admin",
                            people=_people)
        with pytest.raises(ValueError, match="names nobody"):
            store.write_set(c, {"CODE": "X", "NAME": "X", "LEVELS": [{"NAME": "X", "MOBILES": []}]}, "admin", people=_people)


def test_mail_link_and_rls(eng):
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("planner"), M("narrow")]})
    notify.remember_origin("https://arsv3.v2retail.net/reports/cont-plan?tab=mine")
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    cp.submit(eng, "maker", None, rid, "two stores")
    # narrow's scope holds S2 only: mailed for that part, its comparison only S2
    assert _waiting() == (["narrow@t", "planner@t"], ["maker@t"])
    assert "/api/v1/cont-plan/mail/decide?t=" in BODIES[-2] and "Review and approve REQ-%d" % rid in BODIES[-2]
    assert "Your part</td><td>MJ · 1 plan(s) of 2" in BODIES[-2] and ">S1<" not in BODIES[-2] and ">S2<" in BODIES[-2]
    assert f"https://arsv3.v2retail.net/reports/cont-plan?tab=approve&amp;req={rid}" in BODIES[-1]
    assert "Waiting for</td><td>one approval from: Narrow (9000000008), Planner (9000000003) (level 1) — or an admin" in BODIES[-1]
    cp.decide(eng, "planner", "Planner", [], rid, "APPROVE", mobile=M("planner"))
    assert f"cont-plan?tab=mine&amp;req={rid}" in BODIES[-1]
    assert "<b>REQ-%d FIT</b> — approved by Planner (9000000003) and applied" % rid in BODIES[-1]
    with eng.connect() as c:
        s = store.load_sets(c)
    assert [(x["CODE"], x["LEVELS"][0]["NAME"], sorted(x["LEVELS"][0]["MOBILES"])) for x in s] == \
        [("A", "Desk", sorted([M("planner"), M("narrow")]))]


# ── parts by data scope, admins, the mail's review page, the bell ───────────────
def test_level_split_by_data_scope(eng):
    """L_JEANS to Harsh, M_JEANS to Ajay: each approver approves the plans in their scope; the level
    is done when the parts together hold every plan."""
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("s1only"), M("narrow")]})
    bad = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S3"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    with pytest.raises(ValueError, match="Nobody at level 1 has a data scope holding S3 · MJ"):
        cp.submit(eng, "maker", None, bad, "s3 has nobody")
    cp.withdraw(eng, "maker", None, bad)
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid, "two parts")
    assert sorted((a["LABEL"], a["PART"], a["WHOLE"]) for a in d["NEXT_LEVEL"]["APPROVERS"]) == [
        ("Narrow (9000000008)", "MJ · 1 plan(s)", False), ("S1Only (9000000009)", "MJ · 1 plan(s)", False)]
    assert _waiting() == (["narrow@t", "s1only@t"], ["maker@t"])
    with pytest.raises(PermissionError, match="is approved by"):
        cp.decide(eng, "planner", None, [], rid, "APPROVE", mobile=M("planner"))     # not named
    d = cp.decide(eng, "narrow", "Narrow", [], rid, "APPROVE", mobile=M("narrow"))   # its part: S2
    assert (d["STATUS"], d["LEVEL_DONE"], d["PLANS_LEFT"]) == ("PARKED", 0, 1) and _fit(eng, "S2") == {"SLIM": 0.5, "LOOSE": 0.5}
    assert sorted((x["LABEL"], x["DONE"]) for x in d["PARTS"]) == [("Narrow (9000000008)", True), ("S1Only (9000000009)", False)]
    assert d["log"][-1]["COMMENT"] == "part: MJ · 1 plan(s)"
    assert SENT[-1][0] == ["maker@t"] and "part approved by Narrow (9000000008) — the rest waits" in SENT[-1][2]
    with eng.connect() as c:
        r = cp._req(c, rid)
        assert cp.may_decide(c, r, "narrow", [], M("narrow"))[1].startswith("You approved your part — the rest waits for S1Only")
        assert cp.may_decide(c, r, "s1only", [], M("s1only")) == (True, "")
        assert [x["REQ_ID"] for x in cp.list_requests(c, "s1only", [], "approve", mobile=M("s1only"))] == [rid]
        assert cp.list_requests(c, "narrow", [], "approve", mobile=M("narrow")) == []
    d = cp.decide(eng, "s1only", "S1only", [], rid, "APPROVE", mobile=M("s1only"))   # the rest: S1 → applied
    assert d["STATUS"] == "APPLIED" and _fit(eng, "S1") == {"SLIM": 0.6, "LOOSE": 0.4} and _fit(eng, "S2") == {"SLIM": 0.6, "LOOSE": 0.4}
    with eng.connect() as c:
        h = cp.history(c, "FIT", "MJ", "S1")
    assert h[0]["APPROVED_BY"] == "Narrow (9000000008), S1only (9000000009)"


def test_admin_needs_no_approval_and_approves_all(eng):
    # a change made by an ADMIN / SUPER_ADMIN is written at submit — no level, no approver
    rid = cp.add_plans(eng, "boss", "Boss", "FIT", "MJ", ["S2"], {"SLIM": 70, "LOOSE": 30})["REQ_ID"]
    d = cp.submit(eng, "boss", "Boss", rid, "admin change", roles=["ADMIN"])
    assert d["STATUS"] == "APPLIED" and d["applied"]["values"] == 2 and _fit(eng, "S2") == {"SLIM": 0.7, "LOOSE": 0.3}
    assert [x["ACTION"] for x in d["log"]] == ["SUBMIT", "NO_APPROVAL", "APPLY"] and d["LEVELS"] == []
    with eng.connect() as c:
        assert cp.history(c, "FIT", "MJ", "S2")[0]["APPROVED_BY"] == "no approval needed — made by an admin"
    assert SENT[-1][:2] == (["boss@t"], []) and "applied — no approval needed (made by an admin)" in SENT[-1][2]
    # an admin approves any level, every plan (a split level done at once)
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("s1only"), M("narrow")]})
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    cp.submit(eng, "maker", None, rid, "two parts")
    assert cp.decide(eng, "boss", "Boss", ["ADMIN"], rid, "APPROVE", mobile=M("boss"))["STATUS"] == "APPLIED"
    # an admin is an approver of every level by default: one approval of theirs writes any request
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("planner")]},
          {"LEVEL": 2, "NAME": "Head", "APPROVER_MOBILES": [M("head")]})
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 52, "LOOSE": 48})["REQ_ID"]
    cp.submit(eng, "maker", None, rid, "two levels")
    d = cp.decide(eng, "boss", "Boss", ["ADMIN"], rid, "APPROVE", mobile=M("boss"))
    assert d["STATUS"] == "APPLIED" and _fit(eng, "S2") == {"SLIM": 0.52, "LOOSE": 0.48}
    assert "Approved by</td><td>Boss (9000000010) — Admin" in BODIES[-1]


def _token(rid, who="planner"):
    """The review link the last mail to `who` carried."""
    i = max(i for i, (to, _, _) in enumerate(SENT) if to == [f"{who}@t"])
    return re.search(r"mail/decide\?t=([\w.\-]+)", BODIES[i]).group(1)


def test_decide_from_the_mail(eng):
    import time as _t
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("planner"), M("viewer")]},
          {"LEVEL": 2, "NAME": "Head", "APPROVER_MOBILES": [M("head")]})
    notify.remember_origin("http://localhost:3001/reports/cont-plan")
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    cp.submit(eng, "maker", None, rid, "via mail")
    t = _token(rid)
    title, page, code = mailact.page(eng, t)
    assert code == 200 and "waiting for your approval" in page and "Planner (9000000003)" in page
    assert "<td style='padding:3px 8px;border:1px solid #e5e7eb;text-align:left;font-size:12px'>SLIM</td>" in page
    assert "name='action' value='APPROVE'" in page and "http://localhost:3001/reports/cont-plan?tab=approve" in page
    # tampered, someone else's (viewer: no Approve right), expired
    bad = t[:-3] + ("AAA" if not t.endswith("AAA") else "BBB")
    assert mailact.page(eng, bad)[2] == 410 and "not genuine" in mailact.page(eng, bad)[1]
    with eng.connect() as c:
        sub = cp._req(c, rid)["SUBMITTED_AT"]
    assert "no &#x27;Approve / return / reject&#x27; right" in mailact.page(eng, mailact.make_token(rid, 1, M("viewer"), sub))[1]
    old = mailact.make_token(rid, 1, M("planner"), sub, now=_t.time() - 8 * 86400)
    assert "has expired" in mailact.page(eng, old)[1]
    # return needs a comment; one approval (planner, level 1, by e-mail) writes it
    assert mailact.decide_page(eng, t, "RETURN", "")[2] == 400
    head = _token(rid, "head")
    title, page, code = mailact.decide_page(eng, t, "APPROVE", "")
    assert code == 200 and "approved and applied" in page and _fit(eng, "S1") == {"SLIM": 0.6, "LOOSE": 0.4}
    with eng.connect() as c:
        d = cp.request_detail(c, rid)
    assert (d["log"][1]["ACTION"], d["log"][1]["BY_USER"], d["log"][1]["COMMENT"]) == ("APPROVE", "planner", "by e-mail")
    # the same link again, and head's link: inactive — who approved, nothing to do
    for tok in (t, head):
        title, page, code = mailact.page(eng, tok)
        assert code == 200 and "Nothing to do" in page and "Approved by Planner (9000000003) — level 1 on " in page
        assert "name='action'" not in page
    assert "Nothing to do" in mailact.decide_page(eng, head, "APPROVE", "")[1]


def test_bell_tells_other_approvers_and_admins(eng):
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("planner")]},
          {"LEVEL": 2, "NAME": "Head", "APPROVER_MOBILES": [M("head")]})
    rid = cp.add_plans(eng, "maker", "Maker", "FIT", "MJ", ["S1"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    cp.submit(eng, "maker", "Maker", rid, "bell")
    cp.decide(eng, "head", "Head", [], rid, "APPROVE", mobile=M("head"))
    with eng.connect() as c:
        items = cp.inbox(c, "planner", [], mobile=M("planner"))
    assert [(x["TITLE"], x["MESSAGE"]) for x in items] == [(f"REQ-{rid} FIT approved by Head", "no action needed")]
    # a top-level approver's own change: the admins hear of it
    rid2 = cp.add_plans(eng, "head", "Head", "FIT", "MJ", ["S2"], {"SLIM": 51, "LOOSE": 49})["REQ_ID"]
    cp.submit(eng, "head", "Head", rid2, "top", mobile=M("head"))
    with eng.connect() as c:
        adm = cp.inbox(c, "boss", [], mobile=M("boss"), admin=True)
    assert [(x["TITLE"], x["MESSAGE"]) for x in adm] == [
        (f"REQ-{rid2} FIT written by top approver Head", "no approval needed — made by the top-level approver (level 2)")]


def test_inbox_for_the_bell(eng):
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("planner")]})
    rid = cp.add_plans(eng, "maker", "Maker", "FIT", "MJ", ["S1"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    cp.submit(eng, "maker", "Maker", rid, "bell")
    with eng.connect() as c:
        waiting = cp.list_requests(c, "planner", [], "approve", mobile=M("planner"))
        items = cp.inbox(c, "planner", waiting)
    assert [(x["KIND"], x["ID"], x["LINK"]) for x in items] == [("approve", f"cp-wait-{rid}-1", f"/reports/cont-plan?tab=approve&req={rid}")]
    assert items[0]["TITLE"] == f"REQ-{rid} FIT is waiting for your approval" and "by Maker — bell" in items[0]["MESSAGE"]
    cp.decide(eng, "planner", "Planner", [], rid, "APPROVE", mobile=M("planner"))
    with eng.connect() as c:
        mine = cp.inbox(c, "maker", [])
        assert cp.inbox(c, "planner", cp.list_requests(c, "planner", [], "approve", mobile=M("planner"))) == []
    assert [x["TITLE"] for x in mine] == [f"REQ-{rid} FIT approved and applied", f"REQ-{rid} FIT approved at level 1"]
    assert mine[0]["LINK"] == f"/reports/cont-plan?tab=mine&req={rid}" and mine[1]["MESSAGE"] == "by Planner"


def test_deliver_needs_smtp_and_switch(monkeypatch):
    from app.api.v1.endpoints import settings as st
    from app.services import report_delivery
    monkeypatch.setattr(report_delivery, "_smtp_config", lambda: {"host": ""})
    assert REAL_DELIVER(["a@t"], [], "s", "<p>b</p>") == ("NOT_SENT", "SMTP is not set up (Settings › Email)")
    monkeypatch.setattr(report_delivery, "_smtp_config", lambda: {"host": "smtp.invalid", "port": 25})
    monkeypatch.setattr(st, "load_app_settings", lambda: {"email": {"notifications_enabled": False}})
    status, why = REAL_DELIVER(["a@t"], [], "s", "<p>b</p>")
    assert status == "NOT_SENT" and "notifications are off" in why


# ── the approval engine: sets, rows, engines (services/approvals) ─────────────────
def _sets_rows(eng, sets, rows):
    """Write sets {CODE: [(level name, [users])]} and CONT% Plan rows (SET = code) — every earlier one gone."""
    con = registry.get("CONT_PLAN")
    with eng.begin() as c:
        store.ensure_tables(c)
        for t in (store.FLOW, store.MEMBER, store.LEVEL, store.SET):
            c.execute(text(f"DELETE FROM [{t}]"))
        ids = {code: store.write_set(c, {"CODE": code, "NAME": f"Set {code}",
                                         "LEVELS": [{"NAME": n, "MOBILES": [M(u) for u in us]} for n, us in lv]},
                                     "admin", people=_people)["SET_ID"] for code, lv in sets.items()}
        store.write_flows(c, con, [{**r, "SET_ID": ids.get(r.get("SET"))} for r in rows], "admin")
    return ids


def test_step_by_step_and_all_approve(eng):
    three = [{"LEVEL": 1, "NAME": "Planner", "APPROVER_MOBILES": [M("planner")]},
             {"LEVEL": 2, "NAME": "Head", "APPROVER_MOBILES": [M("head")]},
             {"LEVEL": 3, "NAME": "Business", "APPROVER_MOBILES": [M("ann")]}]
    # Step by step: L1, then L2, then L3 — each mailed when its turn comes
    _only(eng, *three, engine="STEP_BY_STEP")
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid, "steps")
    assert [(x["LEVEL"], x["ENGINE"], x["STEP"]) for x in d["LEVELS"]] == [(1, "STEP_BY_STEP", 1), (2, "STEP_BY_STEP", 2),
                                                                         (3, "STEP_BY_STEP", 3)]
    assert (d["APPROVAL"]["SET_CODE"], d["APPROVAL"]["ENGINE_NAME"], d["APPROVAL"]["ROW"]) == ("A", "Step by step", 1)
    assert _waiting() == (["planner@t"], ["maker@t"])
    assert "Approval</td><td>set A (CONT% Plan approvers) · Step by step" in BODIES[-1]
    with pytest.raises(PermissionError, match="Level 1 \\(Planner\\) is approved by Planner"):
        cp.decide(eng, "head", None, [], rid, "APPROVE", mobile=M("head"))
    d = cp.decide(eng, "planner", None, [], rid, "APPROVE", mobile=M("planner"))
    assert (d["STATUS"], d["LEVEL_DONE"]) == ("PARKED", 1) and _waiting()[0] == ["head@t"]
    assert cp.decide(eng, "head", None, [], rid, "APPROVE", mobile=M("head"))["LEVEL_DONE"] == 2
    d = cp.decide(eng, "ann", None, [], rid, "APPROVE", mobile=M("ann"))
    assert d["STATUS"] == "APPLIED" and _fit(eng, "S2") == {"SLIM": 0.55, "LOOSE": 0.45}
    # All approve: every level, any order — everyone asked at once
    _only(eng, *three, engine="ALL_APPROVE")
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 50, "LOOSE": 50})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid, "all of them")
    nl = d["NEXT_LEVEL"]
    assert (nl["ALL"], nl["LEVEL"], nl["TO_LEVEL"], len(d["LEVELS"])) == (True, 1, 3, 1)
    assert _waiting() == (["ann@t", "head@t", "planner@t"], ["maker@t"])
    assert ("an approval from every level: Planner (9000000003) (level 1); Head (9000000004) (level 2); "
            "Ann (9000000005) (level 3) — or an admin") in BODIES[-1]
    d = cp.decide(eng, "ann", "Ann", [], rid, "APPROVE", mobile=M("ann"))
    assert d["STATUS"] == "PARKED" and [(x["LEVEL"], x["DONE"]) for x in d["WAITING_LEVELS"]] == [(1, False), (2, False), (3, True)]
    assert "part approved by Ann (9000000005)" in SENT[-1][2] and "level 1 (Planner), level 2 (Head)" in BODIES[-1]
    with pytest.raises(PermissionError, match="You approved your part"):
        cp.decide(eng, "ann", "Ann", [], rid, "APPROVE", mobile=M("ann"))
    assert cp.decide(eng, "planner", None, [], rid, "APPROVE", mobile=M("planner"))["STATUS"] == "PARKED"
    d = cp.decide(eng, "head", "Head", [], rid, "APPROVE", mobile=M("head"))
    assert d["STATUS"] == "APPLIED" and d["DECIDED"]["TEXT"] == ("Approved by Ann (9000000005) — level 3, planner (9000000003) — level 1, "
                                                       "Head (9000000004) — level 2")
    # an admin's approval writes it at once
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 45, "LOOSE": 55})["REQ_ID"]
    cp.submit(eng, "maker", None, rid, "admin")
    assert cp.decide(eng, "boss", "Boss", ["ADMIN"], rid, "APPROVE", mobile=M("boss"))["STATUS"] == "APPLIED"


def test_rows_pick_set_and_engine_no_approval_reroute(eng):
    ids = _sets_rows(eng, {"A": [("Planner", ["planner"]), ("Head", ["head"])], "B": [("Owner", ["ann"])]}, [
        {"SCOPE": "RNG_SEG", "WHEN_RULE": "ALWAYS", "ENGINE": "NO_APPROVAL"},
        {"SCOPE": "*", "WHEN_RULE": "STORES_GT", "THRESHOLD": 1, "SET": "A", "ENGINE": "ANY_ONE_ABOVE", "FROM_LEVEL": 2},
        {"SCOPE": "*", "WHEN_RULE": "ALWAYS", "SET": "B", "ENGINE": "ANY_ONE_ABOVE"}])
    # RNG_SEG: row 1, no approval — written at submit; the history names the row
    rid = cp.add_plans(eng, "maker", None, "RNG_SEG", "MJ", ["S1"], {"E": 70, "V": 30})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid, "rng")
    assert d["STATUS"] == "APPLIED" and d["LEVELS"] == []
    assert d["DIRECT_NOTE"] == "no approval needed — Settings › Approvals: CONT% Plan row 1 (Grid RNG_SEG · Any change)"
    assert "applied — no approval needed" in SENT[-1][2] and SENT[-1][1] == []          # nobody else told
    with eng.connect() as c:
        assert cp.history(c, "RNG_SEG", "MJ", "S1")[0]["APPROVED_BY"].startswith("no approval needed — Settings › Approvals: CONT% Plan row 1")
    # two stores: row 2 → set A from level 2 → head only
    rid2 = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 50, "LOOSE": 50})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid2, "two stores")
    assert [a["LABEL"] for a in d["NEXT_LEVEL"]["APPROVERS"]] == ["Head (9000000004)"]
    assert "the rule asks for level 2 or above" in d["NEXT_LEVEL"]["WHY"] and d["APPROVAL"]["ROW"] == 2
    # one store: row 3 → set B → ann
    rid3 = cp.add_plans(eng, "maker", None, "FIT", "MK", ["S2"], {"A": 50, "B": 50})["REQ_ID"]
    assert [a["LABEL"] for a in cp.submit(eng, "maker", None, rid3, "one")["NEXT_LEVEL"]["APPROVERS"]] == ["Ann (9000000005)"]
    # set B now names bob; an admin re-routes the waiting request: ann's turn is gone, bob's mailed
    with eng.begin() as c:
        store.write_set(c, {"SET_ID": ids["B"], "CODE": "B", "NAME": "Set B", "LEVELS": [{"NAME": "Owner", "MOBILES": [M("bob")]}]},
                        "admin", people=_people)
    SENT.clear(), BODIES.clear(), ATTS.clear()
    d = cp.reroute(eng, "boss", "Boss", rid3, M("boss"))
    assert [a["LABEL"] for a in d["NEXT_LEVEL"]["APPROVERS"]] == ["Bob (9000000006)"] and d["log"][-1]["ACTION"] == "REROUTE"
    assert _waiting() == (["bob@t"], ["maker@t"])
    with pytest.raises(PermissionError, match="approved by one of: Bob"):
        cp.decide(eng, "ann", None, [], rid3, "APPROVE", mobile=M("ann"))
    assert cp.decide(eng, "bob", "Bob", [], rid3, "APPROVE", mobile=M("bob"))["STATUS"] == "APPLIED"
    with pytest.raises(ValueError, match="not waiting for approval"):
        cp.reroute(eng, "boss", "Boss", rid3)
    # Settings › Approvals › Requests lists every one with its set and engine
    with eng.connect() as c:
        rows = {r["REF"]: r for r in cp.approval_requests(c)}
    assert (rows[rid]["ENGINE"], rows[rid]["SET"]) == ("No approval needed", None)
    assert (rows[rid2]["SET"], rows[rid2]["ENGINE"], rows[rid2]["STATUS"]) == ("A · Set A", "Any one above", "PARKED")
    assert rows[rid2]["WAITING_FOR"] == "one approval from: Head (9000000004) (level 2) — or an admin"
    # the test panel: who would approve a made-up change
    con = registry.get("CONT_PLAN")
    with eng.begin() as c:
        x = flow.explain(c, con, con.sample_facts({"SCOPE": "FIT", "STORES": 3}), M("maker"))
        y = flow.explain(c, con, con.sample_facts({"SCOPE": "FIT", "STORES": 3}), M("head"))
        z = flow.explain(c, con, con.sample_facts({"SCOPE": "RNG_SEG"}), M("maker"))
    assert (x["ROW"], x["SET"], x["ENGINE"], x["WAITING"]) == (2, "A · Set A", "Any one above",
                                                               "one approval from: Head (9000000004) (level 2) — or an admin")
    assert y["DIRECT"].startswith("written at once — made by the top-level approver (level 2); every admin")
    assert z["DIRECT"].startswith("no approval needed — Settings › Approvals: CONT% Plan row 1")


def test_sets_and_rows_are_checked(eng):
    con = registry.get("CONT_PLAN")
    with eng.begin() as c:
        a = store.load_sets(c)[0]
        assert (a["CODE"], [lv["NAME"] for lv in a["LEVELS"]]) == ("A", ["Approval"])
        with pytest.raises(ValueError, match="sits in one level of a set"):
            store.write_set(c, {"CODE": "X", "NAME": "X", "LEVELS": [{"NAME": "1", "MOBILES": [M("ann")]},
                                                                   {"NAME": "2", "MOBILES": ["+91 " + M("ann")]}]}, "admin", people=_people)
        with pytest.raises(ValueError, match="Set A exists already"):
            store.write_set(c, {"CODE": "a", "NAME": "X", "LEVELS": [{"NAME": "1", "MOBILES": [M("ann")]}]}, "admin", people=_people)
        with pytest.raises(ValueError, match="is used by CONT% Plan row 1 — change those rows before deactivating"):
            store.write_set(c, {**a, "ACTIVE": False}, "admin", people=_people, module_names={"CONT_PLAN": "CONT% Plan"})
        with pytest.raises(ValueError, match="is used by CONT% Plan row 1"):
            store.delete_set(c, a["SET_ID"], "admin", module_names={"CONT_PLAN": "CONT% Plan"})
        with pytest.raises(ValueError, match="must be 'Every grid' \\+ 'Any change'"):
            store.write_flows(c, con, [{"SCOPE": "*", "WHEN_RULE": "CO", "SET_ID": a["SET_ID"], "ENGINE": "ANY_ONE_ABOVE"}], "admin")
        with pytest.raises(ValueError, match="set A has levels 1–1; 'from level' 2 is outside"):
            store.write_flows(c, con, [{"SCOPE": "*", "WHEN_RULE": "ALWAYS", "SET_ID": a["SET_ID"], "ENGINE": "ANY_ONE_ABOVE",
                                        "FROM_LEVEL": 2}], "admin")
        with pytest.raises(ValueError, match="give the stores for 'More stores than'"):
            store.write_flows(c, con, [{"SCOPE": "*", "WHEN_RULE": "STORES_GT", "SET_ID": a["SET_ID"], "ENGINE": "ANY_ONE_ABOVE"},
                                       {"SCOPE": "*", "WHEN_RULE": "ALWAYS", "SET_ID": a["SET_ID"], "ENGINE": "ANY_ONE_ABOVE"}], "admin")
        with pytest.raises(ValueError, match="Grid 'NOPE' is not one CONT% Plan has"):
            store.write_flows(c, con, [{"SCOPE": "nope", "WHEN_RULE": "ALWAYS", "SET_ID": a["SET_ID"], "ENGINE": "ANY_ONE_ABOVE"},
                                       {"SCOPE": "*", "WHEN_RULE": "ALWAYS", "SET_ID": a["SET_ID"], "ENGINE": "ANY_ONE_ABOVE"}], "admin")
        assert [x["ACTION"] for x in store.changes(c)][:1] == ["SAVE"]


def test_old_levels_become_sets_once(eng):
    """The live CONT% level rules turn into sets + rows the first time approvals are used — nothing changes for users."""
    with eng.begin() as c:
        for t in (store.FLOW, store.MEMBER, store.LEVEL, store.SET, store.CHANGE):
            c.execute(text(f"DELETE FROM [{t}]"))
        cp.ensure_tables(c)
        c.execute(text(f"INSERT INTO [{cp.LEVELS}] (LEVEL, NAME, GRID, WHEN_RULE, THRESHOLD, APPROVER_MOBILES, ACTIVE) VALUES "
                       f"(1, 'Planner', '*', 'ALWAYS', NULL, :p, 1), (2, 'Head', '*', 'CO', NULL, :h, 1), "
                       f"(3, 'Size head', 'SZ', 'ALWAYS', NULL, :a, 1), (1, 'Old', '*', 'ALWAYS', NULL, :b, 0)"),
                  {"p": M("planner"), "h": M("head"), "a": M("ann"), "b": M("bob")})
    store._READY.clear()
    # a plain FIT change: set B (every grid) — planner or head, one approval
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    d = cp.submit(eng, "maker", None, rid, "fit")
    assert [(a["LABEL"], a["LEVEL"]) for a in d["NEXT_LEVEL"]["APPROVERS"]] == [("Planner (9000000003)", 1), ("Head (9000000004)", 2)]
    # a CO change: from level 2
    rid2 = cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 50, "B": 50})["REQ_ID"]
    assert [a["LABEL"] for a in cp.submit(eng, "maker", None, rid2, "co")["NEXT_LEVEL"]["APPROVERS"]] == ["Head (9000000004)"]
    with eng.connect() as c:
        sets = {s["CODE"]: (s["NAME"], [(lv["NAME"], lv["MOBILES"]) for lv in s["LEVELS"]]) for s in store.load_sets(c)}
        rows = [(r["SORT"], r["SCOPE"], r["WHEN_RULE"], r["FROM_LEVEL"], r["ENGINE"]) for r in store.load_flows(c, "CONT_PLAN")]
        mig = [x for x in store.changes(c) if x["WHAT"] == "MIGRATE"]
    assert sets == {"A": ("CONT% Plan · SZ", [("Planner", [M("planner")]), ("Head", [M("head")]), ("Size head", [M("ann")])]),
                    "B": ("CONT% Plan · every grid", [("Planner", [M("planner")]), ("Head", [M("head")])])}
    assert rows == [(1, "SZ", "CO", 2, "ANY_ONE_ABOVE"), (2, "SZ", "ALWAYS", 1, "ANY_ONE_ABOVE"),
                    (3, "*", "CO", 2, "ANY_ONE_ABOVE"), (4, "*", "ALWAYS", 1, "ANY_ONE_ABOVE")]
    assert len(mig) == 1 and mig[0]["NOTE"].startswith("3 active CONT% Plan level rule(s) → 2 set(s), 4 row(s)")
    store._READY.clear()                                  # a restart: nothing made twice
    with eng.begin() as c:
        assert migrate.once(c, registry.get("CONT_PLAN")) == 0
        assert len(store.load_sets(c)) == 2


# ── a big request opens per MAJ_CAT; a waiting auto request out of date is replaced (2026-12-14) ─────────────────
def _set_fit(eng, st, mc, vals):
    """The plan table changed under the requests (a Data Management upload): {value: fraction}."""
    with eng.begin() as c:
        for v, x in vals.items():
            c.execute(text(f"UPDATE [{FIT}] SET CONT = :c WHERE ST_CD = :s AND MAJ_CAT = :m AND FIT = :v"),
                      {"c": x, "s": st, "m": mc, "v": v})
    cp._cache.clear()


@pytest.mark.parametrize("bulk", [False, True])
def test_big_request_opens_per_majcat(eng, monkeypatch, bulk):
    """REQ-29 (1.26 L plans) sent 40 MB and 4.7 L rows to the window, which hung (2026-12-14): a request of more than
    FULL_PLANS plans comes as one row per MAJ_CAT; a MAJ_CAT's plans and the out-of-date check are asked on their own
    (the check reads the plan table once — live_many — over more than BULK_MCS MAJ_CATs). The mails still get every plan."""
    monkeypatch.setattr(cp, "FULL_PLANS", 2)
    if bulk:
        monkeypatch.setattr(cp, "BULK_MCS", 0)
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    assert cp.add_plans(eng, "maker", None, "FIT", "MK", ["CO"], {"A": 50, "B": 50}, rid)["REQ_ID"] == rid
    with eng.connect() as c:
        d = cp.request_detail(c, rid, "maker")
        full = cp.request_detail(c, rid, full=True)
    assert (d["PAGED"], d["plans"], d["out_of_date"], d["PLAN_COUNT"], d["PLANS"]) == (True, [], None, 3, 3)
    assert d["MAJ_CAT_ROWS"] == [
        {"MAJ_CAT": "MJ", "PLANS": 2, "STORES": 2, "HAS_CO": False, "VALUES": 4, "MAX_MOVE": 10.0},   # S1 SLIM 65 → 55
        {"MAJ_CAT": "MK", "PLANS": 1, "STORES": 0, "HAS_CO": True, "VALUES": 2, "MAX_MOVE": 10.0}]
    assert (full["PAGED"], len(full["plans"]), full["out_of_date"], full["MAJ_CAT_ROWS"]) == (False, 3, 0, None)
    with eng.connect() as c:
        p = cp.request_plans(c, rid, "mj", "maker")
        s = cp.stale_counts(c, rid, "maker")
    assert [x["ST_CD"] for x in p["plans"]] == ["S1", "S2"] and (p["MAJ_CAT"], p["out_of_date"], p["MINE"]) == ("MJ", 0, True)
    assert p["plans"] == [x for x in full["plans"] if x["MAJ_CAT"] == "MJ"]      # drawn as the whole request draws it
    assert (s["OPEN"], s["TOTAL"], s["BY_MAJ_CAT"], s["PLANS"]) == (True, 0, {}, 3)
    _set_fit(eng, "S2", "MJ", {"SLIM": 0.4, "LOOSE": 0.6})                    # the table changed under S2's plan
    narrow = lambda st, mc: st == "S2"                                          # noqa: E731 — a data scope: S2 only
    with eng.connect() as c:
        s = cp.stale_counts(c, rid)
        p = cp.request_plans(c, rid, "MJ")
        d2 = cp.request_detail(c, rid, "narrow", allow=narrow)
        p2 = cp.request_plans(c, rid, "MJ", "narrow", allow=narrow)
        s2 = cp.stale_counts(c, rid, "narrow", allow=lambda st, mc: st == "S1")
        own = cp.request_detail(c, rid, "maker", allow=narrow)                   # the maker's own: every plan
    assert (s["TOTAL"], s["BY_MAJ_CAT"]) == (1, {"MJ": 1})
    assert [(x["ST_CD"], x["OUT_OF_DATE"]) for x in p["plans"]] == [("S1", False), ("S2", True)] and p["out_of_date"] == 1
    assert (d2["PLAN_COUNT"], d2["plans_hidden"], [(x["MAJ_CAT"], x["PLANS"]) for x in d2["MAJ_CAT_ROWS"]]) == (1, 2, [("MJ", 1)])
    assert ([x["ST_CD"] for x in p2["plans"]], p2["plans_hidden"]) == (["S2"], 1)
    assert (s2["TOTAL"], s2["BY_MAJ_CAT"]) == (1, {})                         # in all 1 (approval refused), none in S1
    assert (own["PLAN_COUNT"], "plans_hidden" in own) == (3, False)
    cp.withdraw(eng, "maker", None, rid)
    with eng.connect() as c:
        assert cp.stale_counts(c, rid)["OPEN"] is False and cp.stale_counts(c, rid)["TOTAL"] == 0


def test_small_request_keeps_every_plan_and_scope(eng):
    """Up to FULL_PLANS plans the window gets every plan, as before; someone else's request only the plans of their
    data scope (plans_hidden), the out-of-date count over all."""
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 55, "LOOSE": 45})["REQ_ID"]
    _set_fit(eng, "S1", "MJ", {"SLIM": 0.6, "LOOSE": 0.4})
    with eng.connect() as c:
        d = cp.request_detail(c, rid, "narrow", allow=lambda st, mc: st == "S2")
    assert (d["PAGED"], [x["ST_CD"] for x in d["plans"]], d["plans_hidden"], d["out_of_date"], d["PLAN_COUNT"]) == \
        (False, ["S2"], 1, 1, 1)


def test_monthly_plan_same_numbers_but_request_out_of_date(eng, monkeypatch):
    """REQ-25 (CLR) waited out of date for days — the plan table was uploaded under it, so it could never be approved —
    while every run said NO_CHANGE (same Snowflake numbers). Now a run with the same numbers checks the grid's waiting
    auto request: out of date → the month is checked against today's plans, a fresh request made, the old withdrawn."""
    _sf_create(eng)
    plan = [("S1", "MJ", "SLIM", {0: 0.60}), ("S1", "MJ", "LOOSE", {0: 0.40}),     # 65 / 37 today → changes
            ("S2", "MJ", "SLIM", {0: 0.5}), ("S2", "MJ", "LOOSE", {0: 0.5})]       # today's plan → no change
    _sf_rows(eng, plan)
    _sf_job(monkeypatch)
    with eng.begin() as c:
        cps.ensure_tables(c)
    out, run = _sf_auto(eng)
    first = out["REQ_ID"]
    assert (out["STATUS"], out["REQ_STATUS"]) == ("OK", "PARKED")
    JOB.update(LOAD_ID=501)                                                       # same numbers, nothing changed under it
    out, run = _sf_auto(eng)
    assert out["STATUS"] == "NO_CHANGE" and "same numbers" in run["MESSAGE"]
    _set_fit(eng, "S1", "MJ", {"SLIM": 0.62, "LOOSE": 0.38})                     # a Data Management upload under it
    JOB.update(LOAD_ID=502)
    out, run = _sf_auto(eng)
    second = out["REQ_ID"]
    assert (out["STATUS"], out["REQ_STATUS"]) == ("OK", "PARKED") and second != first
    assert f"REQ-{first} is out of date (1 of 1 plans changed in the table since)" in run["MESSAGE"]
    assert f"withdrew the earlier auto request REQ-{first}" in run["MESSAGE"]
    with eng.connect() as c:
        assert cp.request_detail(c, first)["STATUS"] == "WITHDRAWN"
        d = cp.request_detail(c, second, full=True)
    assert d["out_of_date"] == 0 and {x["VALUE"]: x["WAS"] for x in d["plans"][0]["VALUES"]} == {"SLIM": 0.62, "LOOSE": 0.38}
    JOB.update(LOAD_ID=503)                                                       # the fresh one is not out of date
    out, run = _sf_auto(eng)
    assert out["STATUS"] == "NO_CHANGE" and "same numbers" in run["MESSAGE"]
    _set_fit(eng, "S1", "MJ", {"SLIM": 0.6, "LOOSE": 0.4})                       # the table now holds the monthly plan
    JOB.update(LOAD_ID=504)
    out, run = _sf_auto(eng)
    assert out["STATUS"] == "NO_CHANGE" and "already match" in run["MESSAGE"] and f"REQ-{second} is out of date" in run["MESSAGE"]
    with eng.connect() as c:
        assert cp.request_detail(c, second)["STATUS"] == "WITHDRAWN"              # withdrawn, nothing new to approve
    JOB.update(LOAD_ID=505)
    out, run = _sf_auto(eng)
    assert out["STATUS"] == "NO_CHANGE" and "nothing to do" in run["MESSAGE"]


# ── the mails of a big request (REQ-39, 14-Dec-2026: 17 L values froze the app for 15 minutes) ──
def _xlsx(att):
    """The rows of a mail's Excel."""
    import io
    from openpyxl import load_workbook
    return [list(r) for r in load_workbook(io.BytesIO(att[0][1]), read_only=True)["Comparison"].iter_rows(values_only=True)]


def _three_stores(eng):
    """A request of 2 plans waiting for planner, chk (every plan) and narrow (S2 only)."""
    _only(eng, {"LEVEL": 1, "NAME": "Desk", "APPROVER_MOBILES": [M("planner"), M("chk"), M("narrow")]})
    notify.remember_origin("http://localhost:3001/reports/cont-plan")
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    SENT.clear(), ATTS.clear(), BODIES.clear()
    cp.submit(eng, "maker", None, rid, "two stores")
    return rid


def test_big_request_mails_say_the_same_and_make_each_excel_once(eng, monkeypatch):
    made = []
    real = notify.compare_xlsx
    monkeypatch.setattr(notify, "compare_xlsx", lambda d, only=None: made.append(only) or real(d, only))
    small = _three_stores(eng)
    to1, att1 = [x[0] for x in SENT], list(ATTS)
    with eng.connect() as c:
        cp_rows = {r: n for r, n in ((small, cp.line_count(c, small)),)}
    assert cp_rows == {small: 4} and len(made) == 2             # 3 approvers, 2 parts: every plan once, S2 once
    cp.withdraw(eng, "maker", None, small)
    made.clear()
    monkeypatch.setattr(notify, "CHILD_MIN_LINES", 1)            # the same change as a big request
    full = []
    detail = cp.request_detail
    monkeypatch.setattr(cp, "request_detail", lambda *a, **k: full.append(k.get("full")) or detail(*a, **k))
    _three_stores(eng)
    assert [x[0] for x in SENT] == to1 and len(made) == 2
    assert True not in full                                      # its plans were never all read
    assert [_xlsx(a) for a in ATTS if a] == [_xlsx(a) for a in att1 if a]
    assert [a and a[0][0].split("_", 1)[1] for a in ATTS] == [a and a[0][0].split("_", 1)[1] for a in att1]
    mine = next(b for (to, _, _), b in zip(SENT, BODIES) if to == ["narrow@t"])
    assert "1 plan(s), 2 value(s) change, biggest move 10 points" in mine and ">S2<" in mine and ">S1<" not in mine
    assert "Your part</td><td>MJ · 1 plan(s) of 2" in mine


def test_big_request_without_excel_over_the_cap(eng, monkeypatch):
    monkeypatch.setattr(notify, "CHILD_MIN_LINES", 1)
    monkeypatch.setattr(notify, "XLSX_MAX_LINES", 3)             # every plan = 4 values, narrow's part = 2
    monkeypatch.setattr(notify, "COMPARE_LINES", 1)
    rid = _three_stores(eng)
    by = {to[0]: (att, body) for (to, _, _), att, body in zip(SENT, ATTS, BODIES)}
    for who in ("planner@t", "chk@t"):
        att, body = by[who]
        assert not att and f"too large to attach (4 values, at most 3) — open the review page, or REQ-{rid} in ARS" in body
        assert "in the attached Excel" not in body and "Review and approve REQ-%d" % rid in body
    assert by["narrow@t"][0] and "Excel</td>" not in by["narrow@t"][1]
    # the review page a mail opens, and the out-of-date check on it
    _set_fit(eng, "S2", "MJ", {"SLIM": 0.4, "LOOSE": 0.6})
    with eng.connect() as c:
        r = cp._req(c, rid)
    title, page, code = mailact.page(eng, mailact.make_token(rid, 1, M("planner"), r["SUBMITTED_AT"]))
    assert code == 200 and "2 plan(s), 4 value(s) change" in page and "1 plan(s) changed in the table since" in page
    title, page, code = mailact.page(eng, mailact.make_token(rid, 1, M("narrow"), r["SUBMITTED_AT"]))
    assert code == 200 and ">S2<" in page and ">S1<" not in page


def test_top_changes_are_the_biggest_moves(eng):
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1", "S2"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    with eng.connect() as c:
        every = notify.compare_rows(cp.request_detail(c, rid, full=True), changed_only=True)
        top = cp.top_changes(c, rid, 3)
        s1 = cp.top_changes(c, rid, 10, {("S1", "MJ")})
        none = cp.top_changes(c, rid, 10, set())
        keys = cp._plan_keys(c, rid)
    best = sorted(every, key=lambda r: (-abs(r["CHANGE"]), r["MAJ_CAT"], r["ST_CD"], r["VALUE"]))
    assert top == [{k: r[k] for k in top[0]} for r in best[:3]]
    assert {r["ST_CD"] for r in s1} == {"S1"} and len(s1) == sum(1 for r in every if r["ST_CD"] == "S1") and none == []
    assert sum(x["CHANGED"] for x in keys.values()) == len(every)


def test_big_request_goes_to_its_own_process(eng, monkeypatch):
    monkeypatch.setattr(notify, "SYNC", False)
    went = []
    monkeypatch.setattr(notify, "_run", lambda e, evs: went.append(("app", len(evs))))
    monkeypatch.setattr(notify, "_run_in_child", lambda e, evs, n: went.append(("process", len(evs), n)))
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    ev = [{"EVENT": "SUBMIT", "REQ_ID": rid}]
    monkeypatch.setattr(notify, "_REAL_DELIVER", notify.deliver)
    notify._send(eng, ev)                                        # 2 values: a thread of the app, as before
    monkeypatch.setattr(notify, "CHILD_MIN_LINES", 1)
    notify._send(eng, ev)
    monkeypatch.setattr(notify, "_REAL_DELIVER", REAL_DELIVER)   # a review server's deliver(): never a process that sends
    notify._send(eng, ev)
    assert went == [("app", 1), ("process", 1, 2), ("app", 1)]


@pytest.mark.parametrize("case", ["ends early", "hangs", "cannot start"])
def test_mail_process_trouble_is_logged_on_the_request(eng, monkeypatch, case):
    import multiprocessing
    rid = cp.add_plans(eng, "maker", None, "FIT", "MJ", ["S1"], {"SLIM": 60, "LOOSE": 40})["REQ_ID"]
    stopped, ran = [], []

    class Proc:
        pid, exitcode = 1, 3 if case == "ends early" else None

        def __init__(self, target, args, name, daemon):
            assert daemon and target is notify._child            # it ends with the app
            args[2].value = 1                                    # the first event's mails went out

        def start(self):
            if case == "cannot start":
                raise RuntimeError("no process")

        def join(self, seconds):
            pass

        def is_alive(self):
            return case == "hangs"

        def terminate(self):
            stopped.append(1)

    class Ctx:
        Process = Proc

        @staticmethod
        def Value(kind, start):
            return type("V", (), {"value": start})()

    monkeypatch.setattr(multiprocessing, "get_context", lambda how: Ctx)
    monkeypatch.setattr(notify, "_run", lambda e, evs: ran.append(len(evs)))
    notify._run_in_child(eng, [{"EVENT": "UPLOAD", "REQ_ID": rid}, {"EVENT": "SUBMIT", "REQ_ID": rid}], 99)
    with eng.connect() as c:
        mails = [(m["EVENT"], m["STATUS"], m["ERROR"]) for m in cp.request_detail(c, rid)["emails"]]
    assert (mails, stopped, ran) == {
        "ends early": ([("SUBMIT", "FAILED", "the mail process ended early (exit code 3)")], [], []),
        "hangs": ([("SUBMIT", "FAILED", "the mail process was stopped after 30 minutes")], [1], []),
        "cannot start": ([], [], [2])}[case]
