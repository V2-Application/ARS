"""The approval engine without a database: the old CONT% levels → sets + rows, first-match rows,
engines judging what is left. The full flow on SQL Server: tests/test_cont_plan_sqlserver.py."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.approvals import engines, flow, migrate  # noqa: E402
from app.services.approvals.connectors.cont_plan import ContPlan  # noqa: E402


def _rule(i, lvl, name, mobiles, grid="*", when="ALWAYS", th=None, active=True, roles=()):
    return {"ID": i, "LEVEL": lvl, "NAME": name, "GRID": grid, "WHEN_RULE": when, "THRESHOLD": th, "ACTIVE": active,
            "MOBILES": list(mobiles), "ROLES": list(roles), "USERS": []}


def test_live_rule_becomes_one_set_and_one_row():
    sets, rows, notes = migrate.from_rules([_rule(1, 1, "planner", ["9990690011", "8896474739"])], "CONT% Plan")
    assert [(s["NAME"], s["LEVELS"]) for s in sets] == [
        ("CONT% Plan approvers", [{"LEVEL": 1, "NAME": "planner", "MOBILES": ["9990690011", "8896474739"]}])]
    assert rows == [{"SCOPE": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "SET": 0, "ENGINE": "ANY_ONE_ABOVE", "FROM_LEVEL": 1}]
    assert notes == []


def test_grid_ladders_conditions_and_roles():
    rules = [_rule(1, 1, "Planner", ["1"]), _rule(2, 3, "Head", ["2"], when="CO"),            # level 3 → renumbered 2
             _rule(3, 3, "Head", ["2"], when="STORES_GT", th=50), _rule(4, 5, "Size", ["3"], grid="sz"),
             _rule(5, 1, "Old", [], roles=["PLANNER"]), _rule(6, 1, "Off", ["9"], active=False)]
    sets, rows, notes = migrate.from_rules(rules, "CONT% Plan", lambda users, roles: ["4"] if "PLANNER" in roles else [])
    assert [(s["NAME"], [(lv["LEVEL"], lv["NAME"], lv["MOBILES"]) for lv in s["LEVELS"]]) for s in sets] == [
        ("CONT% Plan · SZ", [(1, "Planner", ["1", "4"]), (2, "Head", ["2"]), (3, "Size", ["3"])]),
        ("CONT% Plan · every grid", [(1, "Planner", ["1", "4"]), (2, "Head", ["2"])])]
    # per grid: the conditions (highest level first), then Any change from the lowest 'Always' level
    assert [(r["SCOPE"], r["WHEN_RULE"], r["THRESHOLD"], r["SET"], r["FROM_LEVEL"]) for r in rows] == [
        ("SZ", "CO", None, 0, 2), ("SZ", "STORES_GT", 50.0, 0, 2), ("SZ", "ALWAYS", None, 0, 1),
        ("*", "CO", None, 1, 2), ("*", "STORES_GT", 50.0, 1, 2), ("*", "ALWAYS", None, 1, 1)]
    assert notes == ["level 1 rule 'Old' named role PLANNER — now its employees by mobile (1)"]


def test_one_level_per_person_keeps_the_highest():
    sets, _, _ = migrate.from_rules([_rule(1, 1, "L1", ["1", "2"]), _rule(2, 2, "L2", ["2"])], "M")
    assert [lv["MOBILES"] for lv in sets[0]["LEVELS"]] == [["1"], ["2"]]


def test_first_matching_row_decides():
    c = ContPlan()
    rows = [{"SORT": 1, "SCOPE": "*", "WHEN_RULE": "CO", "THRESHOLD": None, "ACTIVE": True},
            {"SORT": 2, "SCOPE": "RNG_SEG", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "ACTIVE": True},
            {"SORT": 3, "SCOPE": "*", "WHEN_RULE": "MOVE_GT", "THRESHOLD": 10, "ACTIVE": False},
            {"SORT": 4, "SCOPE": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "ACTIVE": True}]
    f = {"SCOPE": "FIT", "HAS_CO": False, "STORES": 3, "MAX_MOVE": 0.2}
    assert flow.match(rows, f, c)["SORT"] == 4                              # row 3 is off
    assert flow.match(rows, {**f, "HAS_CO": True}, c)["SORT"] == 1
    assert flow.match(rows, {**f, "SCOPE": "RNG_SEG"}, c)["SORT"] == 2
    assert c.when_text({"SCOPE": "RNG_SEG", "WHEN_RULE": "STORES_GT", "THRESHOLD": 50}) == "Grid RNG_SEG · More stores than 50 stores"


class _Conn:
    """A connector stand-in for engines: everyone holds every item."""
    ITEMS = "item(s)"

    def part(self, p, items):
        return list(items) if p else []


def test_engines_say_what_is_left():
    ctx = engines.Ctx(_Conn(), ["x", "y"])
    a, b = {"MOBILE": "1"}, {"MOBILE": "2"}
    pool = {"POOL": True, "ENGINE": "ANY_ONE_ABOVE"}
    assert engines.left(pool, [], ctx)["ITEMS"] == ["x", "y"] and engines.left(pool, [(a, 3)], ctx) == {"ITEMS": [], "LEVELS": []}
    step = {"ENGINE": "STEP_BY_STEP", "LEVEL": 2}
    assert engines.left(step, [(a, 1)], ctx)["ITEMS"] == ["x", "y"] and not engines.left(step, [(a, 2)], ctx)["ITEMS"]
    every = {"ALL": True, "ENGINE": "ALL_APPROVE", "LEVELS": [{"LEVEL": 1, "NAME": "P"}, {"LEVEL": 2, "NAME": "H"}]}
    assert [x["LEVEL"] for x in engines.left(every, [(b, 2)], ctx)["LEVELS"]] == [1]
    assert engines.left(every, [(b, 2), (a, 1)], ctx) == {"ITEMS": [], "LEVELS": []}
    # requests parked before sets: a pool is Any one above, a level Step by step
    assert engines.of({"POOL": True}) is engines.ENGINES["ANY_ONE_ABOVE"]
    assert engines.of({"LEVEL": 1}) is engines.ENGINES["STEP_BY_STEP"]
    assert engines.everyone_at_once(every) and not engines.everyone_at_once(step)
