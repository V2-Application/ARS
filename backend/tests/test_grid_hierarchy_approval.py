"""
Grid Hierarchy approvals on the approval engine (grid_hierarchy_approval.py + services/approvals): who
approves comes from Settings › Approvals — the first Grid Hierarchy row whose column and condition hold
picks a set and an engine; one approval per MAJ_CAT by data scope (Any one above), each level in turn
(Step by step) or every level (All approve); a MAJ_CAT is written as soon as nothing more is needed for
it; the top-level approver / admins / a No approval row write at once; any eligible approver returns.
No database: the sets, rows, people and the request tables are stubbed.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import grid_hierarchy_approval as gha  # noqa: E402
from app.services import grid_hierarchy_approval_mail as ghm  # noqa: E402
from app.services.approvals import mail as amail  # noqa: E402
from app.services.approvals import store  # noqa: E402


class _Scope:
    def __init__(self, mcs=None):
        self.majcats = None if mcs is None else frozenset(m.upper() for m in mcs)
        self.unlimited = mcs is None

    def allows(self, majcat=None, store=None):
        return self.majcats is None or str(majcat).upper() in self.majcats


def _p(mobile, user, name, mcs=None, right=True, active=True, roles=("PLANNER",)):
    return {"MOBILE": mobile, "USERNAME": user, "NAME": name, "EMAIL": f"{user}@x", "ACTIVE": active,
            "ROLES": list(roles), "CAN_APPROVE": right, "SCOPE": _Scope(mcs)}


AJAY = _p("9000000001", "ajay", "Ajay", ["M_JEANS"])
HARSH = _p("9000000002", "harsh", "Harsh", ["L_JEANS"])
SURESH = _p("9000000003", "suresh", "Suresh")                     # no limit
DEEPAK = _p("9000000004", "deepak", "Deepak", ["M_JEANS", "L_JEANS"])
PEOPLE = {p["MOBILE"]: p for p in (AJAY, HARSH, SURESH, DEEPAK)}

SET_A = {"SET_ID": 1, "CODE": "A", "NAME": "Grid planners", "ACTIVE": True,
         "LEVELS": [{"LEVEL": 1, "NAME": "Category planner", "MOBILES": [AJAY["MOBILE"], HARSH["MOBILE"]]},
                    {"LEVEL": 2, "NAME": "Planning head", "MOBILES": [SURESH["MOBILE"]]}]}
SET_B = {"SET_ID": 2, "CODE": "B", "NAME": "Heads only", "ACTIVE": True,
         "LEVELS": [{"LEVEL": 1, "NAME": "Planning head", "MOBILES": [SURESH["MOBILE"]]}]}


def _row(sort, set_id=1, engine="ANY_ONE_ABOVE", scope="*", when="ALWAYS", th=None, frm=1, active=True):
    return {"FLOW_ID": sort, "MODULE": "GRID_HIER", "SORT": sort, "SCOPE": scope, "WHEN_RULE": when, "THRESHOLD": th,
            "SET_ID": set_id, "ENGINE": engine, "FROM_LEVEL": frm, "ACTIVE": active}


def _ch(mc, col="RNG_SEG", no_end=False):
    return {"maj_cat": mc, "column": col, "value": "1", "old": "0", "valid_from": "2026-11-11",
            "valid_to": None if no_end else "2026-11-30", "no_end": no_end}


@pytest.fixture
def world(monkeypatch):
    state = {"rows": [_row(1)], "sets": {1: SET_A, 2: SET_B}}
    monkeypatch.setattr(store, "ready", lambda conn, c: None)
    monkeypatch.setattr(store, "load_flows", lambda conn, module=None, active_only=False: [
        r for r in state["rows"] if r["ACTIVE"] or not active_only])
    monkeypatch.setattr(store, "get_set", lambda conn, sid: state["sets"].get(sid))
    monkeypatch.setattr(gha, "people", lambda mobiles=(), usernames=(), roles=(): {
        m: p for m, p in PEOPLE.items() if m in set(mobiles) or p["USERNAME"] in {str(u).lower() for u in usernames}})
    monkeypatch.setattr(gha, "person_of", lambda user, mobile="": next(
        (p for p in PEOPLE.values() if p["MOBILE"] == mobile or p["USERNAME"] == user), None))
    return state


# ── who approves (route → Settings › Approvals) ──────────────────────────────
def test_route_parts_by_data_scope(world):
    rt = gha.route(None, [_ch("M_JEANS"), _ch("L_JEANS")], "deepak", DEEPAK["MOBILE"])
    by = {a["USERNAME"]: a for a in rt["APPROVERS"]}
    assert rt["DIRECT"] is None and set(by) == {"ajay", "harsh", "suresh"}
    assert by["ajay"]["MCS"] == ["M_JEANS"] and by["harsh"]["MCS"] == ["L_JEANS"] and by["suresh"]["WHOLE"]
    assert rt["SET_TEXT"] == "A · Grid planners" and rt["ENGINE_NAME"] == "Any one above"
    assert rt["RULE"] == "Grid Hierarchy row 1 (Every column · Any change)"
    e = rt["ENTRIES"][0]
    assert e["POOL"] and (e["SET_CODE"], e["ENGINE"], e["ROW"]) == ("A", "ANY_ONE_ABOVE", 1)


def test_route_maker_at_l1_goes_to_l2_only(world):
    rt = gha.route(None, [_ch("M_JEANS")], "ajay", AJAY["MOBILE"])
    assert [a["USERNAME"] for a in rt["APPROVERS"]] == ["suresh"] and "the maker approves level 1" in rt["WHY"]


def test_route_a_maj_cat_nobody_holds_is_refused(world):
    world["sets"][1] = {**SET_A, "LEVELS": SET_A["LEVELS"][:1]}
    with pytest.raises(ValueError, match="holding W_JEANS"):
        gha.route(None, [_ch("M_JEANS"), _ch("W_JEANS")], "deepak", DEEPAK["MOBILE"])


def test_route_top_level_approver_writes_at_once(world):
    rt = gha.route(None, [_ch("M_JEANS")], "suresh", SURESH["MOBILE"])
    assert rt["DIRECT"] == "the top-level approver (level 2)" and rt["TOP_APPROVER"]


def test_route_top_level_approver_without_right_is_refused(world, monkeypatch):
    weak = {**SURESH, "CAN_APPROVE": False}
    monkeypatch.setattr(gha, "person_of", lambda user, mobile="": weak)
    with pytest.raises(ValueError, match="top level"):
        gha.route(None, [_ch("M_JEANS")], "suresh", SURESH["MOBILE"])


def test_route_admin_writes_at_once(world):
    assert gha.route(None, [_ch("M_JEANS")], "boss", "", ["ADMIN"])["DIRECT"] == "an admin"


def test_route_nothing_set_up_or_matching(world):
    world["rows"] = []
    with pytest.raises(ValueError, match="Approval is not set up for Grid Hierarchy"):
        gha.route(None, [_ch("M_JEANS")], "deepak", DEEPAK["MOBILE"])
    world["rows"] = [_row(1, scope="FIT")]
    with pytest.raises(ValueError, match="No approval row of Grid Hierarchy matches"):
        gha.route(None, [_ch("M_JEANS")], "deepak", DEEPAK["MOBILE"])


def test_a_column_row_holds_when_the_change_touches_its_column(world):
    world["rows"] = [_row(1, set_id=2, scope="FIT"), _row(2)]
    assert gha.route(None, [_ch("M_JEANS")], "deepak", DEEPAK["MOBILE"])["SET_TEXT"].startswith("A ·")
    rt = gha.route(None, [_ch("M_JEANS"), _ch("M_JEANS", "FIT")], "deepak", DEEPAK["MOBILE"])
    assert rt["SET_TEXT"] == "B · Heads only" and [a["USERNAME"] for a in rt["APPROVERS"]] == ["suresh"]


def test_continue_and_maj_cats_conditions(world):
    world["rows"] = [_row(1, when="CONTINUE", frm=2), _row(2, when="MAJ_CATS_GT", th=1, frm=2), _row(3)]
    assert {a["USERNAME"] for a in gha.route(None, [_ch("M_JEANS")], "deepak", DEEPAK["MOBILE"])["APPROVERS"]} == \
        {"ajay", "suresh"}                                                       # From–To, one MAJ_CAT: row 3
    rt = gha.route(None, [_ch("M_JEANS", no_end=True)], "deepak", DEEPAK["MOBILE"])
    assert [a["USERNAME"] for a in rt["APPROVERS"]] == ["suresh"] and "the rule asks for level 2 or above" in rt["WHY"]
    rt = gha.route(None, [_ch("M_JEANS"), _ch("L_JEANS")], "deepak", DEEPAK["MOBILE"])
    assert rt["RULE"].startswith("Grid Hierarchy row 2") and [a["USERNAME"] for a in rt["APPROVERS"]] == ["suresh"]


def test_no_approval_row_writes_at_once_and_says_which_row(world):
    world["rows"] = [_row(1, engine="NO_APPROVAL", scope="RNG_SEG"), _row(2)]
    rt = gha.route(None, [_ch("M_JEANS")], "deepak", DEEPAK["MOBILE"])
    assert rt["DIRECT"] == "no approval rule" and "Grid Hierarchy row 1 (Column RNG_SEG · Any change)" in rt["NOTE"]
    assert not rt["TOP_APPROVER"]


def test_step_by_step_and_all_approve_entries(world):
    world["rows"] = [_row(1, engine="STEP_BY_STEP")]
    rt = gha.route(None, [_ch("M_JEANS"), _ch("L_JEANS")], "deepak", DEEPAK["MOBILE"])
    assert [(e["LEVEL"], e["STEP"], [a["USERNAME"] for a in e["APPROVERS"]]) for e in rt["ENTRIES"]] == [
        (1, 1, ["ajay", "harsh"]), (2, 2, ["suresh"])]
    assert "→ then" in rt["WAITING"]
    world["rows"] = [_row(1, engine="ALL_APPROVE")]
    e, = gha.route(None, [_ch("M_JEANS"), _ch("L_JEANS")], "deepak", DEEPAK["MOBILE"])["ENTRIES"]
    assert e["ALL"] and [lv["LEVEL"] for lv in e["LEVELS"]] == [1, 2]


# ── who may decide now ───────────────────────────────────────────────────────
def _ap(p, level, mcs):
    return {"MOBILE": p["MOBILE"], "USERNAME": p["USERNAME"], "NAME": p["NAME"], "LABEL": f"{p['NAME']} ({p['MOBILE']})",
            "LEVEL": level, "LEVEL_NAME": "L", "PART": gha.part_text(mcs), "PART_TEXT": gha.part_text(mcs), "MCS": mcs,
            "WHOLE": len(mcs) == 2}


POOL = [{"POOL": True, "ENGINE": "ANY_ONE_ABOVE", "ENGINE_NAME": "Any one above", "LEVEL": 1, "TO_LEVEL": 2, "NAME": "any",
         "SET_CODE": "A", "SET_NAME": "Grid planners", "ROW": 1, "RULE": "Every column · Any change",
         "APPROVERS": [_ap(AJAY, 1, ["M_JEANS"]), _ap(HARSH, 1, ["L_JEANS"]), _ap(SURESH, 2, ["M_JEANS", "L_JEANS"])]}]
STEPS = [{"ENGINE": "STEP_BY_STEP", "LEVEL": 1, "NAME": "Category planner", "STEP": 1, "STEPS": 2,
          "APPROVERS": [_ap(AJAY, 1, ["M_JEANS"]), _ap(HARSH, 1, ["L_JEANS"])]},
         {"ENGINE": "STEP_BY_STEP", "LEVEL": 2, "NAME": "Planning head", "STEP": 2, "STEPS": 2,
          "APPROVERS": [_ap(SURESH, 2, ["M_JEANS", "L_JEANS"])]}]
EVERY = [{"ALL": True, "ENGINE": "ALL_APPROVE", "LEVEL": 1, "TO_LEVEL": 2, "NAME": "every level",
          "LEVELS": [{"LEVEL": 1, "NAME": "Category planner"}, {"LEVEL": 2, "NAME": "Planning head"}],
          "APPROVERS": [_ap(AJAY, 1, ["M_JEANS"]), _ap(HARSH, 1, ["L_JEANS"]), _ap(SURESH, 2, ["M_JEANS", "L_JEANS"])]}]
MCS = ["M_JEANS", "L_JEANS"]


def _req(status="PARKED", entries=POOL, maker="deepak", done=0):
    return {"REQ_ID": 7, "STATUS": status, "CREATED_BY": maker, "CREATED_MOBILE": DEEPAK["MOBILE"],
            "LEVELS": json.dumps(entries), "LEVEL_DONE": done, "SUBMITTED_AT": datetime(2026, 11, 11, 9, 0),
            "DECIDED_BY": "Suresh (9000000003)" if status != "PARKED" else None,
            "DECIDED_AT": datetime(2026, 11, 11, 10, 5) if status != "PARKED" else None}


def _approval(p, level, mcs, at="2026-11-11 10:00:00"):
    return {"BY_USER": p["USERNAME"], "BY_NAME": p["NAME"], "BY_MOBILE": p["MOBILE"], "LEVEL": level, "AT": at, "PART": mcs}


def test_one_approval_per_maj_cat(world):
    ok, _, todo = gha.can_decide(_req(), MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY)
    assert ok and todo == ["M_JEANS"]
    ok, _, todo = gha.can_decide(_req(), MCS, "suresh", ["PLANNER"], SURESH["MOBILE"], SURESH)
    assert ok and todo == MCS


def test_the_maker_never_approves(world):
    ok, why, _ = gha.can_decide(_req(maker="ajay"), MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY)
    assert not ok and "You made this request" in why


def test_not_named_cannot_decide(world):
    ok, why, _ = gha.can_decide(_req(), MCS, "deepak2", ["PLANNER"], "9999999999", {**DEEPAK, "USERNAME": "deepak2"})
    assert not ok and "not an approver of REQ-7" in why and "one approval from" in why


def test_admin_approves_every_maj_cat_left(world):
    ok, _, todo = gha.can_decide(_req(), ["L_JEANS"], "boss", ["SUPER_ADMIN"], "", None)
    assert ok and todo == ["L_JEANS"]


def test_return_needs_only_a_part(world):
    ok, _, part = gha.can_decide(_req(), MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY, "RETURN")
    assert ok and part == ["M_JEANS"]


def test_a_closed_request_says_who_decided(world):
    ok, why, _ = gha.can_decide(_req("APPLIED"), MCS, "harsh", ["PLANNER"], HARSH["MOBILE"], HARSH)
    assert not ok and "approved and written by Suresh (9000000003) on 2026-11-11 10:05:00" in why


def test_lost_right_is_checked_again_at_the_decision(world):
    ok, why, _ = gha.can_decide(_req(), MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY | {"CAN_APPROVE": False})
    assert not ok and "no 'Approve / return / reject' right on Grid Hierarchy" in why


def test_a_written_part_leaves_nothing_in_scope(world):
    ok, why, _ = gha.can_decide(_req(), ["L_JEANS"], "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY)
    assert not ok and "Nothing of REQ-7 still waiting is in your data scope" in why


def test_step_by_step_waits_level_by_level(world):
    r = _req(entries=STEPS)
    ok, why, _ = gha.can_decide(r, MCS, "suresh", ["PLANNER"], SURESH["MOBILE"], SURESH)
    assert not ok and "first — your level comes after it" in why
    ok, why, _ = gha.can_decide(r, MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY, approvals=[_approval(AJAY, 1, ["M_JEANS"])])
    assert not ok and "approved already — by Ajay (9000000001)" in why
    ok, _, todo = gha.can_decide(r, MCS, "harsh", ["PLANNER"], HARSH["MOBILE"], HARSH, approvals=[_approval(AJAY, 1, ["M_JEANS"])])
    assert ok and todo == ["L_JEANS"]
    ok, why, _ = gha.can_decide(_req(entries=STEPS, done=1), MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY)
    assert not ok and "Your level approved REQ-7 already" in why
    ok, _, todo = gha.can_decide(_req(entries=STEPS, done=1), MCS, "suresh", ["PLANNER"], SURESH["MOBILE"], SURESH)
    assert ok and todo == MCS


def test_all_approve_counts_each_level_on_its_own(world):
    r = _req(entries=EVERY)
    ap = [_approval(SURESH, 2, MCS)]
    ok, why, _ = gha.can_decide(r, MCS, "suresh", ["PLANNER"], SURESH["MOBILE"], SURESH, approvals=ap)
    assert not ok and "approved already" in why
    ok, _, todo = gha.can_decide(r, MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY, approvals=ap)
    assert ok and todo == ["M_JEANS"]


def test_a_request_from_before_the_engine_reads_as_one_pool(world):
    old = {"MIN": 1, "TOP": 2, "WHY": [], "APPROVERS": [
        {"MOBILE": AJAY["MOBILE"], "USERNAME": "ajay", "LABEL": "Ajay", "LEVEL": 1, "PART": ["M_JEANS"], "PART_TEXT": "M_JEANS · 1 MAJ_CAT"}]}
    r = {**_req(), "LEVELS": json.dumps(old)}
    e, = gha._entries(r)
    assert e["POOL"] and e["APPROVERS"][0]["MCS"] == ["M_JEANS"]
    ok, _, todo = gha.can_decide(r, MCS, "ajay", ["PLANNER"], AJAY["MOBILE"], AJAY)
    assert ok and todo == ["M_JEANS"]


# ── decide: what an approval writes, and when the next level is asked ────────
class _Conn:
    def __init__(self):
        self.sql = []

    def execute(self, stmt, params=None):
        self.sql.append((str(stmt), params or {}))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Engine:
    def __init__(self):
        self.conn = _Conn()

    def begin(self):
        return self.conn

    connect = begin


@pytest.fixture
def desk(world, monkeypatch):
    """A request in memory: its row, lines (MAJ_CAT → written?) and approvals; decide() runs on it."""
    st = {"r": _req(), "written": set(), "approvals": [], "events": [], "applied": []}

    def _apply(conn, r, by, user, name, mobile="", mcs=None):
        todo = [m for m in MCS if m not in st["written"] and (mcs is None or m in mcs)]
        st["written"] |= set(todo)
        st["applied"].append((todo, by))
        left = [m for m in MCS if m not in st["written"]]
        if not left:
            st["r"]["STATUS"] = "APPLIED"
        return {"cells": len(todo), "MCS": todo, "LEFT": left}

    def _log(conn, rid, action, user, name, mobile="", level=None, comment=None, part_mcs=None, at=None):
        if action == "APPROVE":
            p = gha.person_of(user, mobile) or {"USERNAME": user, "NAME": name, "MOBILE": mobile}
            st["approvals"].append(_approval(p, level, part_mcs))

    def _exec(stmt, params=None):
        m = str(stmt)
        if "LEVEL_DONE = :d" in m:
            st["r"]["LEVEL_DONE"] = params["d"]
        return engine.conn

    engine = _Engine()
    engine.conn.execute = _exec
    monkeypatch.setattr(gha, "_req", lambda conn, rid, lock=False: st["r"])
    monkeypatch.setattr(gha, "_lines", lambda conn, rid: [{"MAJ_CAT": m, "WRITTEN_AT": "x" if m in st["written"] else None} for m in MCS])
    monkeypatch.setattr(gha, "_approvals", lambda conn, r: list(st["approvals"]))
    monkeypatch.setattr(gha, "_apply", _apply)
    monkeypatch.setattr(gha, "_log", _log)
    monkeypatch.setattr(gha, "request_detail", lambda conn, rid, *a, **k: {"REQ_ID": rid, "STATUS": st["r"]["STATUS"]})
    monkeypatch.setattr(ghm, "emit", lambda eng, events: st["events"].extend(e["EVENT"] for e in events))
    st["engine"] = engine
    return st


def _go(desk, p, action="APPROVE", roles=("PLANNER",), comment=""):
    return gha.decide(desk["engine"], p["USERNAME"], p["NAME"], list(roles), 7, action, comment, p["MOBILE"])


def test_any_one_above_writes_each_part_at_once(desk):
    _go(desk, AJAY)
    assert desk["applied"] == [(["M_JEANS"], "Ajay (9000000001)")] and desk["events"] == ["APPROVE_PART"]
    _go(desk, HARSH)
    assert desk["applied"][-1][0] == ["L_JEANS"] and desk["events"][-1] == "APPLY" and desk["r"]["STATUS"] == "APPLIED"


def test_step_by_step_moves_on_then_the_last_level_writes(desk):
    desk["r"] = _req(entries=STEPS)
    _go(desk, AJAY)
    assert desk["applied"] == [] and desk["events"] == ["APPROVE_PART"] and desk["r"]["LEVEL_DONE"] == 0
    _go(desk, HARSH)
    assert desk["applied"] == [] and desk["events"][-1] == "NEXT_LEVEL" and desk["r"]["LEVEL_DONE"] == 1
    with pytest.raises(PermissionError, match="Your level approved"):
        _go(desk, HARSH)
    _go(desk, SURESH)                     # the history names, per MAJ_CAT, the approvers whose parts held it
    assert desk["applied"] == [(["M_JEANS"], "Ajay (9000000001), Suresh (9000000003)"),
                               (["L_JEANS"], "Harsh (9000000002), Suresh (9000000003)")]
    assert desk["events"][-1] == "APPLY"


def test_all_approve_writes_a_maj_cat_once_every_level_holds_it(desk):
    desk["r"] = _req(entries=EVERY)
    _go(desk, SURESH)                                                   # level 2: nothing complete yet
    assert desk["applied"] == [] and desk["events"] == ["APPROVE_PART"]
    _go(desk, AJAY)                                                     # M_JEANS: levels 1 and 2 — written
    assert desk["applied"] == [(["M_JEANS"], "Suresh (9000000003), Ajay (9000000001)")]
    _go(desk, HARSH)
    assert desk["applied"][-1][0] == ["L_JEANS"] and desk["events"][-1] == "APPLY"


def test_an_admin_writes_every_maj_cat_left(desk):
    desk["r"] = _req(entries=STEPS)
    boss = _p("9000000099", "boss", "Boss", roles=("ADMIN",))
    _go(desk, boss, roles=("ADMIN",))
    assert desk["applied"] == [(MCS, "Boss (9000000099)")] and desk["events"] == ["APPLY"]


def test_return_needs_a_comment_and_writes_nothing(desk):
    with pytest.raises(ValueError, match="Say why"):
        _go(desk, AJAY, "RETURN")
    _go(desk, AJAY, "RETURN", comment="wrong dates")
    assert desk["applied"] == [] and desk["events"] == ["RETURN"]


# ── mail link and the shared review page ─────────────────────────────────────
def test_token_round_trip_tamper_expiry_and_module(monkeypatch):
    monkeypatch.setattr(amail, "secret", lambda ns=amail.NS: b"k")
    at = datetime(2026, 11, 11, 9, 0, 0, 123000)
    t = ghm.make_token(7, "+91 90000 00001", at, now=1_000_000)
    got = ghm.read_token(t, now=1_000_100)
    assert (got["k"], got["r"], got["m"], got["s"]) == ("GRID_HIER", 7, "9000000001", amail.stamp(at))
    with pytest.raises(amail.BadLink, match="not genuine"):
        ghm.read_token(t[:-2] + ("A" if t[-1] != "A" else "B") * 2, now=1_000_100)
    with pytest.raises(amail.BadLink, match="expired"):
        ghm.read_token(t, now=1_000_000 + amail.TTL_DAYS * 86400 + 1)
    other = amail.make_token("CONT_PLAN", 7, "9000000001", at, now=1_000_000)
    with pytest.raises(amail.BadLink, match="not for a Grid Hierarchy request"):
        ghm.read_token(other, now=1_000_100)


def test_the_shared_page_hands_the_link_to_its_module(monkeypatch):
    monkeypatch.setattr(amail, "secret", lambda ns=amail.NS: b"k")
    monkeypatch.setattr(ghm, "page", lambda engine, t, token: ("t", f"GRID page for REQ-{t['r']}", 200))
    title, body, status = amail.page(None, amail.make_token("GRID_HIER", 9, "9000000001", datetime(2026, 11, 11)))
    assert (body, status) == ("GRID page for REQ-9", 200)
    _, body, status = amail.page(None, amail.make_token("NO_SUCH", 9, "1", datetime(2026, 11, 11)))
    assert status == 410 and "no longer uses approvals" in body
    _, body, status = amail.page(None, "garbage")
    assert status == 410 and "not complete" in body


D = {"REQ_ID": 7, "CELLS": 2, "MAJ_CATS": 2, "COLUMNS": "RNG_SEG", "CREATED_BY": "deepak", "CREATED_NAME": "Deepak",
     "SUBMITTED_AT": "2026-11-11 09:00:00", "MCS": MCS, "WHY": [], "REMARKS": "trial", "STATUS": "PARKED",
     "SET_TEXT": "A · Grid planners", "ENGINE_NAME": "Step by step", "RULE": "row 1 (Every column · Any change)",
     "STEP": 2, "STEPS": 2, "WAITING_FOR": "Level 2 — Planning head (step 2 of 2): Suresh (9000000003)",
     "cells": [{"MAJ_CAT": m, "COLUMN": "RNG_SEG", "OLD": "0", "NOW": "0", "NEW": "1", "VALID_FROM": "2026-11-11",
                "VALID_TO": "2026-11-30", "NO_END": False, "REMARKS": None, "OUT_OF_DATE": False} for m in MCS]}


def test_decision_mail_names_who_decided():
    subject, body = ghm.compose({"EVENT": "APPLY", "REQ_ID": 7, "BY": "Suresh (9000000003)", "INFO": {"cells": 2}}, D)
    assert subject == "[ARS Grid Hierarchy] REQ-7 — approved by Suresh (9000000003) — written to Grid Hierarchy"
    assert "M_JEANS" in body and "2026-11-11 → 2026-11-30" in body and "set A · Grid planners · Step by step" in body
    subject, _ = ghm.compose({"EVENT": "APPLY", "REQ_ID": 7, "BY": "Boss", "COMMENT": "made by an admin — no approval needed"}, D)
    assert "no approval needed (made by an admin)" in subject


def test_next_level_mails_say_which_step():
    ev = {"EVENT": "NEXT_LEVEL", "REQ_ID": 7, "BY": "Harsh (9000000002)"}
    subject, body = ghm.compose(ev, D, decide_link="http://x/mail?t=1")
    assert subject == "[ARS Grid Hierarchy] REQ-7 — approved at the level before — waiting for your approval (step 2 of 2)"
    subject, body = ghm.compose(ev, D)                                  # the maker's copy
    assert subject.endswith("approved by Harsh (9000000002) — waiting for step 2 of 2") and "Planning head" in body


def test_resent_mail_names_the_round_the_return_and_the_reply():
    d = {**D, "CELLS": 1, "MAJ_CATS": 1, "MCS": ["M_JEANS"], "ROUND": 2, "RETURNED_BY": "Suresh (9000000003)",
         "RETURNED_AT": "2026-11-11 18:00:00", "RETURN_COMMENT": "give a To date", "cells": D["cells"][:1]}
    ev = {"EVENT": "RESUBMIT", "REQ_ID": 7, "BY": "Deepak", "COMMENT": "To date added"}
    subject, body = ghm.compose(ev, d, decide_link="http://x/mail?t=1")
    assert subject == "[ARS Grid Hierarchy] REQ-7 — resent (round 2) — waiting for your approval"
    assert "give a To date" in body and "To date added" in body and "Maker&#x27;s reply" in body
    subject, _ = ghm.compose(ev, d)                      # the maker's own copy
    assert subject.endswith("resent (round 2) — waiting for approval")
