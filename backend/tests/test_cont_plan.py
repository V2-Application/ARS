"""Reports › CONT% Plan — the pure rules (no database). The SQL is checked on a real
SQL Server in test_cont_plan_sqlserver.py."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import cont_plan as cp  # noqa: E402


VCOLS = {"FIT": "FIT", "RNG_SEG": "RNG_SEG", "SZ": "SZ"}


def test_get_data_table_reads_as_a_plan_file():
    """A Get Data job's table (2026-12-04): which jobs hold plans, and the layout they read as."""
    long = cp.gd_shape(["GRID", "ST_CD", "MAJ_CAT", "VALUE", "CONT_PCT", "_GD_RUN_ID", "_GD_LOADED_AT"], VCOLS)
    assert (long["PLANS"], long["LAYOUT"], long["GRID"], long["GRID_COL"]) == (True, "long", None, True)
    table = cp.gd_shape(["ST_CD", "ST_NM", "SUB_DIV", "MAJ_CAT", "FIT", "CONT", "UPLOAD_DATETIME"], VCOLS)
    assert (table["LAYOUT"], table["GRID"]) == ("table", "FIT")
    assert long["SURE"] and table["SURE"]
    wide = cp.gd_shape(["st_cd", "maj_cat", "SLIM", "LOOSE", "_GD_RUN_ID", "_GD_LOADED_AT"], VCOLS)
    assert (wide["LAYOUT"], wide["VALUES"]) == ("wide", ["SLIM", "LOOSE"])           # Get Data's own columns are no values
    assert wide["SURE"] is False                                                     # any ST_CD × MAJ_CAT table (stock …)
    assert cp.gd_shape(["GRID", "ST_CD", "MAJ_CAT", "SLIM", "LOOSE"], VCOLS)["SURE"] is True
    assert cp.gd_shape(["ARTICLE", "MAJ_CAT", "QTY"], VCOLS) == {
        "PLANS": False, "SURE": False, "LAYOUT": None, "GRID": None, "GRID_COL": False, "VALUES": [],
        "WHY": "no ST_CD column"}
    assert cp.gd_shape(["ST_CD", "MAJ_CAT", "_GD_RUN_ID"], VCOLS)["PLANS"] is False   # keys only, no values
    # read_upload skips Get Data's own columns in a wide table too
    import pandas as pd
    p = cp.read_upload(pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 60, "LOOSE": 40, "_GD_RUN_ID": 7,
                                      "_GD_LOADED_AT": "2026-12-04 10:00"}]))
    assert p["plans"] == {("S1", "MJ"): {"SLIM": 60.0, "LOOSE": 40.0}} and p["errors"] == []


def test_difference_words():
    assert [cp._d(x) for x in (16.666, -16.666, -5, 0.004)] == ["+16.67", "-16.67", "-5", "0"]


def test_monthly_plan_get_data_jobs():
    """The monthly plans through Get Data (2026-12-07; the raw one-month view 2026-12-08 — user: "in job get data
    complete relevant columns only without change format. only cap plan_month"): one view per grid over the planners'
    VW_MTF_CONT_<X> — their rows as they are (no pivot, no × 100), the month running now (IST) only; one job per grid —
    Full replace, keyed MAJ_CAT, ST_CD, SUB_VALUE; a new job On a schedule (daily 00:15, 11:00, 14:00, 17:00 IST), its
    trigger Get Data's own from then on."""
    from app.services import cont_plan_sf as cps
    assert [g for g, _ in cps.SPECS] == ["RNG_SEG", "M_YARN_02", "SZ", "M_VND_CD", "WEAVE_2", "FIT", "CLR"]
    sql = cps.view_sql("SEG")
    assert sql == ("SELECT SRC, ST_CD, MAJ_CAT, SUB_VALUE, MONTH_DATE, CONT_PCT, UPDATED_AT\n"
                   "  FROM V2RETAIL.AKS_SILVER.VW_MTF_CONT_SEG\n"
                   " WHERE MONTH_DATE = DATE_TRUNC('MONTH', CONVERT_TIMEZONE('Asia/Kolkata', CURRENT_TIMESTAMP())::DATE)")
    assert not any(w in sql for w in ("100", "GROUP BY", "IFF", "_W", "UNION", ";"))       # as it is: no pivot, no × 100
    assert cps.source_view("VND") == "V2RETAIL.AKS_SILVER.VW_MTF_CONT_VND"
    # the jobs
    j = cps.job_payload("WEAVE_2", "YRN")
    assert (j["job_name"], j["source_object"], j["target_table"], j["use_prefix"]) == \
        ("CONT_PLAN_WEAVE_2", "V2RETAIL.ARS_GETDATA.V_GD_CONT_YRN", "SF_CONT_YRN", False)
    assert (j["load_mode"], j["key_cols"], j["trigger_type"], j["allow_empty"]) == \
        ("replace", ["MAJ_CAT", "ST_CD", "SUB_VALUE"], "schedule", False)
    assert "VW_MTF_CONT_YRN as it is" in j["description"]
    assert j["schedule_config"] == {"freq": "daily", "times": ["00:15", "11:00", "14:00", "17:00"]} and "watch_config" not in j
    from app.services.get_data_sync_service import _validate_schedule
    assert _validate_schedule(j["schedule_config"]) == j["schedule_config"]           # Get Data takes it as it is
    assert cps.watch_tables("CLR") == ["V2RETAIL.AKS_SILVER.SLV_MTF_ST_CONT_CLR_W", "V2RETAIL.AKS_SILVER.SLV_MTF_CONT_CLR_W"]
    # what of a job is not as CONT% needs: only its key — its trigger is Get Data's own (the live jobs: on change)
    old = {"KEY_COLS": ["MAJ_CAT", "ST_CD"], "TRIGGER_TYPE": "on_change",                  # the Wide view's key (08-Dec)
           "WATCH_CONFIG": {"tables": cps.watch_tables("FIT")}, "SCHEDULE_CONFIG": {"freq": "daily", "times": ["06:00"]},
           "JOB_NAME": "CONT_PLAN_FIT", "SOURCE_OBJECT": cps.view_object("FIT"), "TARGET_TABLE": "SF_CONT_FIT",
           "COLUMN_MAP": {"SLIM": "SLIM"}, "RETRY_DELAY_MIN": 20, "ENABLED": True, "ARCHIVE_ON": 1, "ARCHIVE_DAYS": 9}
    want = cps.job_payload("FIT", "FIT")
    assert cps._job_needs(old, want) == ["key"]
    now = cps._job_payload_now(old, want)
    assert (now["key_cols"], now["trigger_type"], now["watch_config"], now["schedule_config"], now["column_map"]) == \
        (["MAJ_CAT", "ST_CD", "SUB_VALUE"], "on_change", {"tables": cps.watch_tables("FIT")},
         {"freq": "daily", "times": ["06:00"]}, None)
    assert (now["retry_delay_min"], now["archive_on"], now["archive_days"], now["use_prefix"]) == (20, True, 9, False)
    same = {**old, "KEY_COLS": ["MAJ_CAT", "ST_CD", "SUB_VALUE"]}
    assert cps._job_needs(same, want) == []                                            # on change: kept, not a need
    assert cps._job_payload_now(same, want)["column_map"] == {"SLIM": "SLIM"}                      # same key: kept
    assert cps._parse_new("REGULAR=70;(BLANK)=0;A=B=1.5;bad;X=;") == [("REGULAR", 70.0), ("(BLANK)", 0.0), ("A=B", 1.5)]
    from datetime import date
    assert cps._add_months(date(2026, 12, 1), 0) == date(2026, 12, 1)
    assert cps._add_months(date(2026, 12, 1), 1) == date(2027, 1, 1) and cps._add_months(date(2026, 12, 1), 11) == date(2027, 11, 1)
    assert cps.label("SF_CONT_FIT", date(2026, 12, 1), {}, 512, "2026-12-07 06:01:10") ==         "Monthly plan: SF_CONT_FIT · Dec-2026, load #512 of 2026-12-07 06:01 IST"
    assert cps.month_of("2027-01-20").isoformat() == "2027-01-01" and cps.month_text(cps.month_of("2027-03")) == "Mar-2027"
    with pytest.raises(ValueError, match="not a month"):
        cps.month_of("Dec 2026")


def test_size_sets():
    assert [cp.size_set(s) for s in ("A", "NA", " a ")] == ["FREE"] * 3
    assert [cp.size_set(s) for s in ("XS", "S", "M", "L", "XL", "XXL", "2XL", "5XL")] == ["LETTER"] * 8
    assert [cp.size_set(s) for s in ("28", "44", "95")] == ["NUMERIC"] * 3
    assert [cp.size_set(s) for s in ("6-9M", "8-9Y", "12M", "3-4 Y")] == ["AGE"] * 4
    assert cp.size_set("FS-XL") == "OTHER"


def test_check_plan():
    assert cp.check_plan({"E": 0.6, "V": 0.4}, False) == []
    assert cp.check_plan({"E": 0.6, "V": 0.4004}, False) == []                    # within ± 0.05 points
    assert cp.check_plan({"SLIM": 0.65, "LOOSE": 0.37}, False) == ["adds up to 102.0%, not 100%"]
    assert "every value is 0%" in cp.check_plan({"E": 0, "V": 0}, False)[0]
    assert "not between 0 and 100%" in cp.check_plan({"E": 1.2, "V": -0.2}, False)[0]
    # HK04 · L_CIG_PANT: A = 100% beside S…5XL = 100%, 44 / XS / NA at 0 — each set 100%
    hk04 = {"A": 1, "NA": 0, "XS": 0, "44": 0, "S": 0.0546, "M": 0.0952, "L": 0.1146, "XL": 0.2706,
            "2XL": 0.3241, "3XL": 0.1182, "4XL": 0.0124, "5XL": 0.0103}
    assert cp.check_plan(hk04, True) == []
    assert cp.check_plan({**hk04, "S": 0.1}, True) == ["size set LETTER adds up to 104.54%, not 100%"]


def test_plan_sig():
    a = cp.plan_sig({"E": 0.6, "V": 0.4, "P": 0})
    assert a == cp.plan_sig({"v": 0.4, "e": 0.6})                                  # zeros, case, order ignored
    assert a != cp.plan_sig({"E": 0.61, "V": 0.39})
    assert cp.plan_sig({}) == cp.plan_sig({"E": 0})


def _rule(level, name, when="ALWAYS", th=None, grid="*", roles="", users="", active=True):
    return {"LEVEL": level, "NAME": name, "GRID": grid, "WHEN_RULE": when, "THRESHOLD": th, "ACTIVE": active,
            "ROLES": cp._split(roles), "USERS": cp._split(users)}


def test_levels_for():
    stats = {"PLANS": 3, "STORES": 2, "MAJ_CATS": 1, "HAS_CO": False, "MAX_MOVE": 0.03}
    assert [x["NAME"] for x in cp.levels_for([], "FIT", stats)] == ["Approval"]    # nothing set up: one level
    rules = [_rule(1, "Planner", roles="PLANNER"), _rule(2, "Head", "CO", users="head"),
             _rule(2, "Head", "STORES_GT", 50, users="head"), _rule(2, "Head", "MOVE_GT", 10, users="head"),
             _rule(3, "Size desk", grid="SZ", roles="SIZE_DESK"), _rule(4, "Off", active=False)]
    assert [x["LEVEL"] for x in cp.levels_for(rules, "FIT", stats)] == [1]
    assert [x["LEVEL"] for x in cp.levels_for(rules, "FIT", {**stats, "HAS_CO": True})] == [1, 2]
    assert [x["LEVEL"] for x in cp.levels_for(rules, "FIT", {**stats, "STORES": 51})] == [1, 2]
    assert [x["LEVEL"] for x in cp.levels_for(rules, "FIT", {**stats, "MAX_MOVE": 0.11})] == [1, 2]
    assert [x["LEVEL"] for x in cp.levels_for(rules, "SZ", stats)] == [1, 3]
    two = cp.levels_for(rules, "FIT", {**stats, "HAS_CO": True, "STORES": 60})[1]
    assert two["USERS"] == ["head"] and two["WHY"] == ["CO", "STORES_GT > 50"]


def test_can_approve_level():
    lvl = {"LEVEL": 1, "NAME": "Planner", "ROLES": ["PLANNER"], "USERS": ["ravi"]}       # a level from before mobiles
    assert cp.can_approve_level(lvl, "ravi", ["VIEWER"]) and cp.can_approve_level(lvl, "x", ["PLANNER"])
    assert not cp.can_approve_level(lvl, "x", ["VIEWER"])
    assert cp.can_approve_level(lvl, "x", ["SUPER_ADMIN"])
    assert cp.can_approve_level({"LEVEL": 1, "NAME": "Any", "ROLES": [], "USERS": []}, "x", [])
    # named by mobile: the same name twice is two people; +91 / spaces do not matter
    emp = {"LEVEL": 1, "NAME": "Desk", "MOBILES": ["9876543210"], "ROLES": [], "USERS": [],
           "APPROVERS": [{"MOBILE": "9876543210", "USERNAME": "ravi.k", "NAME": "Ravi", "LABEL": "Ravi (9876543210)"}]}
    assert cp.can_approve_level(emp, "someone", [], "+91 98765 43210") and cp.can_approve_level(emp, "ravi.k", [])
    assert not cp.can_approve_level(emp, "ravi", [], "9123456780")                # another Ravi
    assert not cp.can_approve_level(emp, "x", ["PLANNER"])                         # roles do not count here


def test_people_rules():
    from app.services import cont_plan_people as cpp
    from app.services.rls_scope import UNLIMITED, Scope
    assert cpp.mobile_key("+91 98765-43210") == "9876543210" and cpp.mobile_key("") == ""
    p = {"MOBILE": "9876543210", "USERNAME": "ravi", "NAME": "Ravi", "ACTIVE": True, "CAN_APPROVE": True, "SCOPE": UNLIMITED}
    plans = [("S1", "MJ"), ("CO", "MJ")]
    assert cpp.why_not(p, plans, "maker") is None
    assert cpp.why_not(p, plans, "RAVI") == "Ravi (9876543210) made the request"
    assert "no 'Approve / return / reject' right" in cpp.why_not({**p, "CAN_APPROVE": False}, plans)
    assert cpp.why_not({**p, "ACTIVE": False}, plans) == "Ravi (9876543210) is not active"
    narrow = {**p, "SCOPE": Scope(stores=frozenset({"S1"}))}                     # a store limit: CO is out of scope
    assert cpp.why_not(narrow, plans, whole=True) == "Ravi (9876543210)'s data scope leaves out CO · MJ"
    assert cpp.why_not(narrow, plans) is None and cpp.part(narrow, plans) == [("S1", "MJ")]   # approves their part
    assert cpp.why_not({**p, "SCOPE": Scope(majcats=frozenset({"MK"}))}, plans).endswith("leaves out S1 · MJ and 1 more plan(s)")
    assert cpp.part_text([("S1", "M_JEANS"), ("S2", "M_JEANS")]) == "M_JEANS · 2 plan(s)"
    assert cpp.part_text([("S1", "A")] * 3 + [("S1", "B")] * 2 + [("S1", "C"), ("S1", "D")]) == "A 3, B 2, C 1 (+1 MAJ_CATs) · 7 plan(s)"
    assert cpp.is_admin(["ADMIN"]) and cpp.is_admin(["super_admin"]) and not cpp.is_admin(["PLANNER"])


def test_cont_out():
    assert cp._cont_out(0.6, "nvarchar") == "0.6" and cp._cont_out(1.0, "nvarchar") == "1"
    assert cp._cont_out(0.0, "nvarchar") == "0" and cp._cont_out(0.125, "float") == 0.125


def test_fix_to_100():
    fixed, why = cp._fix({"SLIM": 70, "LOOSE": 40}, False, "proportional")
    assert why is None and fixed == {"SLIM": 63.64, "LOOSE": 36.36}
    fixed, _ = cp._fix({"SLIM": 70, "LOOSE": 40, "BGY": 0}, False, "largest")
    assert fixed == {"SLIM": 60, "LOOSE": 40, "BGY": 0}
    assert cp._fix({"A": 5, "B": 120}, False, "largest")[0] == {"A": 5, "B": 95}   # the biggest takes −25
    fixed, why = cp._fix({"A": 60, "B": 60, "C": 60}, False, "largest")             # −80 on 60 would go below 0
    assert fixed is None and "biggest value" in why
    # a size curve per set: the free size alone, the letters alone
    fixed, _ = cp._fix({"A": 100, "S": 30, "M": 30}, True, "proportional")
    assert fixed == {"A": 100, "S": 50, "M": 50}


def test_read_upload():
    import pandas as pd
    # as Data Management reads it: blank = keep today's value (not in the plan), '-' / '|' = 0%, a number = the value
    wide = pd.DataFrame([{"ST_CD": "s1", "MAJ_CAT": "mj", "SLIM": 63, "LOOSE": 37, "ST_NM": "x"},
                         {"ST_CD": "CO", "MAJ_CAT": "MJ", "SLIM": "30", "LOOSE": None},
                         {"ST_CD": "S2", "MAJ_CAT": "MJ", "SLIM": "-", "LOOSE": " | "},
                         {"ST_CD": None, "MAJ_CAT": None, "SLIM": None, "LOOSE": None}])      # an empty row: nothing
    r = cp.read_upload(wide)
    assert (r["layout"], r["unit"], r["errors"], r["rows"]) == ("wide", "%", [], 4)
    assert r["plans"] == {("S1", "MJ"): {"SLIM": 63.0, "LOOSE": 37.0}, ("CO", "MJ"): {"SLIM": 30.0},
                          ("S2", "MJ"): {"SLIM": 0.0, "LOOSE": 0.0}}
    frac = cp.read_upload(pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 0.63, "LOOSE": 0.37}]))
    assert frac["unit"] == "fraction" and frac["plans"][("S1", "MJ")] == {"SLIM": 63.0, "LOOSE": 37.0}
    # one cell changed is a % — never read as a fraction
    one = cp.read_upload(pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 1, "LOOSE": None}]))
    assert one["unit"] == "%" and one["plans"][("S1", "MJ")] == {"SLIM": 1.0}
    long = pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "VALUE": "slim", "CONT_PCT": 63},
                         {"ST_CD": "S1", "MAJ_CAT": "MJ", "VALUE": "LOOSE", "CONT_PCT": "37%"},
                         {"ST_CD": "S1", "MAJ_CAT": "MJ", "VALUE": "LOOSE", "CONT_PCT": 36},      # twice: the last counts
                         {"ST_CD": "S1", "MAJ_CAT": "MJ", "VALUE": "BGY", "CONT_PCT": "abc"},
                         {"ST_CD": "S1", "MAJ_CAT": None, "VALUE": "X", "CONT_PCT": 1}])
    r = cp.read_upload(long)
    assert r["layout"] == "long" and r["plans"][("S1", "MJ")] == {"SLIM": 63.0, "LOOSE": 36.0}
    assert [e["error"] for e in r["errors"]] == ["'abc' is not a number (blank keeps today's value, '-' sets 0%)",
                                                 "ST_CD or MAJ_CAT is blank"]
    # a template's GRID column is no value
    r = cp.read_upload(pd.DataFrame([{"GRID": "FIT", "ST_CD": "S1", "MAJ_CAT": "MJ", "SLIM": 60, "LOOSE": 40}]))
    assert r["plans"] == {("S1", "MJ"): {"SLIM": 60.0, "LOOSE": 40.0}}
    # the table's own layout: its value column + CONT as a fraction; ST_NM / SUB_DIV given go with the plan
    table = pd.DataFrame([{"ST_CD": "S1", "ST_NM": "ONE NEW", "SUB_DIV": None, "MAJ_CAT": "MJ", "FIT": "SLIM", "CONT": 0.6},
                          {"ST_CD": "S1", "ST_NM": None, "SUB_DIV": None, "MAJ_CAT": "MJ", "FIT": "LOOSE", "CONT": "0.4"},
                          {"ST_CD": "S2", "ST_NM": None, "SUB_DIV": None, "MAJ_CAT": "MJ", "FIT": "LOOSE", "CONT": None}])
    r = cp.read_upload(table, ["RNG_SEG", "FIT"])
    assert (r["layout"], r["unit"]) == ("table", "fraction")
    assert r["plans"] == {("S1", "MJ"): {"SLIM": 60.0, "LOOSE": 40.0}, ("S2", "MJ"): {}}
    assert r["details"] == {("S1", "MJ"): {"ST_NM": "ONE NEW"}}


def test_file_grid_and_pick():
    import pandas as pd
    names = {"FIT": "FIT", "M_YARN_02": "M_YARN_02", "RNG_SEG": "RNG_SEG", "M": "M"}
    table = pd.DataFrame([{"ST_CD": "S1", "MAJ_CAT": "MJ", "RNG_SEG": "E", "CONT": 1}])
    assert cp.file_grid(table, "x.xlsx", names) == ("RNG_SEG", "the file's RNG_SEG column")   # the table layout
    assert cp.file_grid(pd.DataFrame([{"GRID": "fit"}, {"GRID": None}]), "x.csv", names) == ("FIT", "the file's GRID column")
    plain = pd.DataFrame([{"ST_CD": "S1"}])
    # a template's name; the longest grid that fits (M_YARN_02, not M); a browser's " (1)" copy still reads
    assert cp.file_grid(plain, "cont_plan_M_YARN_02_M_JEANS (1).xlsx", names) == ("M_YARN_02", "the file name")
    assert cp.file_grid(plain, "cont_plan_FIT.xlsx", names) == ("FIT", "the file name")
    assert cp.file_grid(plain, "my plans.xlsx", names) is None
    with pytest.raises(ValueError, match="several grids"):
        cp.file_grid(pd.DataFrame([{"GRID": "FIT"}, {"GRID": "RNG_SEG"}]), "", names)
    with pytest.raises(ValueError, match="not a CONT% plan grid"):
        cp.file_grid(pd.DataFrame([{"GRID": "XYZ"}]), "", names)
    assert cp.pick_grid("", ("FIT", "the file name")) == ("FIT", "from the file name")
    assert cp.pick_grid("fit", ("FIT", "the file name")) == ("FIT", "chosen, matches the file name")
    assert cp.pick_grid("RNG_SEG", None) == ("RNG_SEG", "chosen")
    # the screenshot case: a FIT file checked as M_YARN_02
    with pytest.raises(ValueError, match="This file is for FIT .* but M_YARN_02 was chosen"):
        cp.pick_grid("M_YARN_02", ("FIT", "the file's GRID column"))
    with pytest.raises(ValueError, match="choose the grid"):
        cp.pick_grid("", None)


def test_monthly_plan_updates_one_at_a_time(monkeypatch):
    """Updates on one server queue behind each other (2026-12-10: seven loads ended together, seven updates ran at once,
    two failed on SQL Server deadlocks) — after-load hooks, the beat and Update now all go through run_claimed."""
    import threading
    import time as _t
    from app.services import cont_plan_sf as cps
    now, most = [0], [0]

    def fake(engine, rid):
        now[0] += 1
        most[0] = max(most[0], now[0])
        _t.sleep(0.03)
        now[0] -= 1
        return {"RUN_ID": rid}
    monkeypatch.setattr(cps, "_run_claimed", fake)
    ts = [threading.Thread(target=cps.run_claimed, args=(None, i)) for i in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert most[0] == 1
