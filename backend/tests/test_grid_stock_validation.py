"""Reports › Grid Stock Validation — the pure rules (no database).

The SQL reads are checked on a real SQL Server in
test_grid_stock_validation_sqlserver.py.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import grid_stock_validation as gsv  # noqa: E402


def test_status_order():
    # no RDC stock: shown when stores need it, or when it is planned (not in MSA yet)
    assert gsv.status(0, 0, 0, 0) is None
    assert gsv.status(0, 0, 0, 12) == "NO_STOCK"
    assert gsv.status(0, 5, 5, 0) == "PLAN_NO_STOCK"
    assert gsv.status(0, 5, 5, 3) == "NO_STOCK"
    # stock: plan first, then MBQ, then need
    assert gsv.status(50, 0, 0, 0) == "NO_PLAN"
    assert gsv.status(50, 3, 0, 0) == "MBQ_ZERO"
    assert gsv.status(50, 3, 3, 0) == "AT_MBQ"
    assert gsv.status(50, 3, 3, 20) == "MORE_THAN_NEED"
    assert gsv.status(20, 3, 3, 20) == "OK"
    assert gsv.status(10, 3, 3, 20) == "OK"


def test_store_status():
    assert gsv.store_status(None, 0, 0, 3) == "NO_PLAN_SELLING"
    assert gsv.store_status(0.0, 0, 5, 0) == "NO_PLAN"
    assert gsv.store_status(0.4, 0, 0, 0) == "MBQ_ZERO"
    assert gsv.store_status(0.4, 10, 4, 0) == "NEEDS"
    assert gsv.store_status(0.4, 10, 10, 0) == "AT_MBQ"


def _cell(**kw):
    a = {k: 0.0 for k in gsv._AGG}
    a.update({k: float(v) for k, v in kw.items()})
    return a


def _data():
    spec = {"GRID": "MJ_RNG_SEG", "COLUMN": "RNG_SEG", "TABLE": "ARS_GRID_MJ_RNG_SEG", "ROLE": "Cap",
            "CAP_PCT": 130.0, "BUILT_AT": "2026-10-29 10:32"}
    return {
        "spec": spec, "plan": ("Master_CONT_RNG_SEG", "RNG_SEG"), "msa_source": "RNG_SEG",
        "cells": {
            # planned in both RDCs, need 30 + 10, stock 100 → more than need
            ("MA", "E"): {"R1": _cell(STORES=2, OWN=1, CO=1, PLANNED=2, CONT_SUM=0.8, MBQ_ST=2, MBQ=60, STK=30, NEED=30,
                                      SHORT=1, SALE=9, SALE_ST=2),
                          "R2": _cell(STORES=1, OWN=1, PLANNED=1, CONT_SUM=0.5, MBQ_ST=1, MBQ=20, STK=10, NEED=10,
                                      SHORT=1, SALE=1, SALE_ST=1)},
            # nobody planned, two stores sell it
            ("MA", "P"): {"R1": _cell(STORES=2, SALE=4, SALE_ST=2, UNPL_ST=2, UNPL_SALE=4)},
            # need but no RDC stock
            ("MB", "V"): {"R2": _cell(STORES=1, OWN=1, PLANNED=1, CONT_SUM=1, MBQ_ST=1, MBQ=8, STK=2, NEED=6, SHORT=1)},
            # planned, no stock and no need → not shown
            ("MB", "SP"): {"R2": _cell(STORES=1, OWN=1, PLANNED=1, CONT_SUM=1, MBQ_ST=1, MBQ=8, STK=9)},
        },
        "msa": {("MA", "E"): {"R1": 70.0, "R2": 30.0}, ("MA", "P"): {"R1": 15.0}, ("MC", "E"): {"R2": 5.0}},
        "mj": {"MA": {"R1": 40.0, "R2": 0.0}, "MB": {"R2": 6.0}},
        "co": {("MA", "E"): 0.3, ("MA", "P"): 0.0, ("MD", "V"): 0.4},
        # planned in the plan table, no grid row at all: own-planned stores per RDC; {} = CO only
        "plan_only": {("MD", "E"): {"R1": 2}, ("MD", "V"): {}},
        "info": {"MA": {"SEG": "APP", "DIV": "D1", "SUB_DIV": "S1"}},
        "rdcs": ["R1", "R2"], "computed_at": "x", "secs": 0,
    }


def test_build_rows_national():
    rows = {(r["MAJ_CAT"], r["VALUE"]): r for r in gsv.build_rows(_data())}
    assert set(rows) == {("MA", "E"), ("MA", "P"), ("MB", "V"), ("MB", "SP"), ("MC", "E"), ("MD", "E"), ("MD", "V")}
    e = rows[("MA", "E")]
    assert (e["STATUS"], e["RDC_STOCK"], e["NEED"], e["CAN_GO"], e["NOT_NEEDED"]) == ("MORE_THAN_NEED", 100, 40, 40, 60)
    assert e["MSA_BY"] == {"R1": 70, "R2": 30}
    assert (e["STORES"], e["PLAN_OWN"], e["PLAN_CO"], e["PLAN_NONE"], e["PLANNED"]) == (3, 2, 1, 0, 3)
    assert e["AVG_CONT"] == round(1.3 / 3 * 100, 1) and e["CO_CONT"] == 30.0 and e["MJ_NEED"] == 40
    assert e["SEG"] == "APP"
    p = rows[("MA", "P")]
    assert (p["STATUS"], p["NOT_NEEDED"], p["PLAN_NONE"], p["UNPLANNED_SALE_STORES"]) == ("NO_PLAN", 15, 2, 2)
    assert "Plan CONT% for P in Master_CONT_RNG_SEG" in p["ACTION"] and "2 store(s)" in p["ACTION"]
    assert rows[("MB", "V")]["STATUS"] == "NO_STOCK"
    sp = rows[("MB", "SP")]                             # planned, stores at MBQ, no RDC stock
    assert (sp["STATUS"], sp["PLANNED"], sp["NO_GRID_ROW"]) == ("PLAN_NO_STOCK", 1, False)
    assert "not in MSA yet" in sp["ACTION"]
    c = rows[("MC", "E")]                               # MSA with no grid row at all
    assert (c["STATUS"], c["STORES"], c["NOT_NEEDED"]) == ("NO_PLAN", 0, 5)
    assert "needs nothing now" in c["ACTION"]
    de, dv = rows[("MD", "E")], rows[("MD", "V")]       # planned, no grid row, no stock
    assert (de["STATUS"], de["PLANNED"], de["PLAN_OWN"], de["PLAN_NONE"], de["NO_GRID_ROW"]) == ("PLAN_NO_STOCK", 2, 2, 0, True)
    assert (dv["STATUS"], dv["PLANNED"], dv["CO_CONT"]) == ("PLAN_NO_STOCK", 0, 40.0)
    assert "CO 40.0%" in dv["ACTION"]


def test_build_rows_one_rdc():
    rows = {(r["MAJ_CAT"], r["VALUE"]): r for r in gsv.build_rows(_data(), "R2")}
    # R2: MA E stock 30 vs need 10; MA P has no R2 stock and no R2 need → gone;
    # MD E is planned only at R1 stores → gone, MD V is CO (every store) → kept
    assert set(rows) == {("MA", "E"), ("MB", "V"), ("MB", "SP"), ("MC", "E"), ("MD", "V")}
    e = rows[("MA", "E")]
    assert (e["RDC_STOCK"], e["NEED"], e["NOT_NEEDED"], e["STORES"], e["MJ_NEED"]) == (30, 10, 20, 1, 0)
    assert e["MSA_BY"] == {"R1": 70, "R2": 30}           # the split stays visible


def test_summary():
    s = gsv.summary(gsv.build_rows(_data()))
    assert s["RDC_STOCK"] == 120 and s["CAN_GO"] == 40 and s["NOT_NEEDED"] == 80
    assert s["CELLS"] == 3 and s["MAJ_CATS"] == 2           # MB V has no stock
    assert s["by_status"]["NO_PLAN"] == {"CELLS": 2, "MAJ_CATS": 2, "RDC_STOCK": 20, "NOT_NEEDED": 20, "NEED": 0, "CAN_GO": 0}
    assert s["by_status"]["NO_STOCK"]["NEED"] == 6
    assert s["by_status"]["PLAN_NO_STOCK"]["CELLS"] == 3 and s["by_status"]["PLAN_NO_STOCK"]["MAJ_CATS"] == 2


def test_size_flag_and_action():
    fl = {"MA": "Y", "MB": "N", "MC": None, "MD": "0", "ME": " n "}
    assert gsv.grid_on(fl, "MA", size=True) == (True, "Y")
    assert gsv.grid_on(fl, "MB", size=True) == (False, "N")
    assert gsv.grid_on(fl, "MC", size=True) == (True, "BLANK")     # allocation: ISNULL(…, 'Y')
    assert gsv.grid_on(fl, "MD", size=True) == (True, "0")         # only 'N' switches the curve off
    assert gsv.grid_on(fl, "ME", size=True) == (False, "N")
    assert gsv.grid_on(fl, "MZ", size=True) == (True, "no row")
    r = {"VALUE": "XL", "MAJ_CAT": "MB", "PLANNED": 0, "NEED": 0, "NOT_NEEDED": 9, "MJ_NEED": 5, "GRID_ON": False,
         "GRID_FLAG": "N", "UNPLANNED_SALE_STORES": 3, "UNPLANNED_SALE_7D": 7}
    txt = gsv.action("NO_PLAN", r, "Master_CONT_SZ", "SZ", size=True)
    assert txt.startswith("Sizes are not applied for MB (SZ_APPLICABLE N)")
    assert "Add XL to the size curve in Master_CONT_SZ" in txt


def test_why_store_ladder():
    run = {"SHIP": 4.0, "HOLD": 1.0, "ALLOC_OPTS": 2, "LIST_OPTS": 3,
           "reasons": {"R07_SIZE_RATIO_LIVE": {"STAGE": "ALLOC", "QTY": 6.0, "OPTS": 1},
                       "R06_PRI_100": {"STAGE": "LISTING", "QTY": 9.0, "OPTS": 2}}}
    assert gsv.why_store(0, 5, 100, run) == (None, None, 0.0)                     # no need: nothing to say
    assert gsv.why_store(5, 5, 100, run) == ("SENT_LAST_RUN", "RUN", 5.0)         # ship + hold covers it
    assert gsv.why_store(5, 5, 100, run, sent_counts=False)[0] == "R06_PRI_100"   # run before the grid: in stock
    assert gsv.why_store(8, 5, 100, run) == ("R06_PRI_100", "LISTING", 9.0)       # most need held back
    bare = {"SHIP": 0, "HOLD": 0, "ALLOC_OPTS": 1, "LIST_OPTS": 1, "reasons": {}}
    assert gsv.why_store(8, 5, 0, bare)[0] == "NO_RDC_STOCK"
    assert gsv.why_store(8, 0, 10, bare)[0] == "MJ_NO_NEED"
    assert gsv.why_store(8, None, 10, bare)[0] == "NO_OPTION_WITH_STOCK"
    assert gsv.why_store(8, 5, 10, None)[0] == "NOT_IN_RUN"
    assert gsv.why_store(8, 5, 10, {**bare, "ALLOC_OPTS": 0, "LIST_OPTS": 0})[0] == "NOT_IN_RUN"


def test_why_summary():
    rows = [{"WHY": "A", "WHY_STAGE": "ALLOC", "NEED": 5}, {"WHY": "B", "WHY_STAGE": "RUN", "NEED": 9},
            {"WHY": "A", "WHY_STAGE": "ALLOC", "NEED": 2}]
    assert gsv.why_summary(rows) == [{"WHY": "A", "STAGE": "ALLOC", "STORES": 2, "NEED": 7},
                                     {"WHY": "B", "STAGE": "RUN", "STORES": 1, "NEED": 9}]


def test_action_texts():
    base = {"VALUE": "E", "MAJ_CAT": "MA", "PLANNED": 4, "NEED": 10, "NOT_NEEDED": 90, "MJ_NEED": 5,
            "UNPLANNED_SALE_STORES": 0, "UNPLANNED_SALE_7D": 0}
    assert "No store plans or sells E" in gsv.action("NO_PLAN", base, "Master_CONT_RNG_SEG")
    assert "keep display (DISP_Q) for MA" in gsv.action("MBQ_ZERO", base, None)
    assert "already hold their MBQ" in gsv.action("AT_MBQ", base, None)
    assert "Stores need 10; 90 is more than the need" in gsv.action("MORE_THAN_NEED", base, None)
    assert gsv.action("OK", base, None) == "RDC stock is within the need."


def test_grid_on_flag():
    fl = {"MA": "1", "MB": "0", "MC": None, "MD": " 1 "}
    assert gsv.grid_on(fl, "MA") == (True, "1")
    assert gsv.grid_on(fl, "MB") == (False, "0")
    assert gsv.grid_on(fl, "MC") == (False, "blank")         # Listing reads blank as 0
    assert gsv.grid_on(fl, "MD") == (True, "1")
    assert gsv.grid_on(fl, "MZ") == (True, "no row")         # no row: every grid applies


def test_rows_carry_flag_and_finish_filters():
    rows = gsv.build_rows(_data(), None, {"MA": "0"})
    by = {(r["MAJ_CAT"], r["VALUE"]): r for r in rows}
    assert by[("MA", "E")]["GRID_ON"] is False and by[("MA", "E")]["GRID_FLAG"] == "0"
    assert by[("MA", "E")]["ACTION"].startswith("RNG_SEG is off for MA in Grid Hierarchy (flag 0)")
    assert by[("MC", "E")]["GRID_ON"] is True and not by[("MC", "E")]["ACTION"].startswith("RNG_SEG is off")
    done = gsv.finish({}, rows, "off")
    assert {r["MAJ_CAT"] for r in done["rows"]} == {"MA"} and done["on"] == "off"
    assert done["on_counts"]["off"] == {"VALUES": 2, "RDC_STOCK": 115, "MAJ_CATS": 1}
    assert done["on_counts"]["on"] == {"VALUES": 1, "RDC_STOCK": 5, "MAJ_CATS": 1}
    assert done["summary"]["RDC_STOCK"] == 115
    assert gsv.finish({}, rows, "bogus")["on"] is None


# ── Grid Builder rebuilding a grid ───────────────────────────────────────────
def _g(grid, column, table, active=True, pivot=False, article=False):
    return {"GRID": grid, "COLUMN": column, "OUTPUT_TABLE": table, "ACTIVE": active, "PIVOT_ONLY": pivot,
            "ARTICLE_LEVEL": article, "GROUP": "Secondary", "SEC_CAP_PCT": None, "LAST_RUN_AT": "2026-10-29 10:30"}


def _b(grid, table, status="Success", building=False):
    return {grid.upper(): {"GRID": grid, "TABLE": table, "STATUS": status, "SINCE": "2026-10-30 10:47",
                           "BUILT_AT": "2026-10-29 10:30", "BUILDING": building}}


def _builder(monkeypatch, ready):
    """Grid Builder's list (MJ, RNG_SEG, FIT, GEN_ART, SZ); ready = the grids whose table has MBQ now."""
    gl = [_g("MJ", None, "ARS_GRID_MJ"), _g("MJ_RNG_SEG", "RNG_SEG", "ARS_GRID_MJ_RNG_SEG"),
          _g("MJ_FIT", "FIT", "ARS_GRID_MJ_FIT"), _g("MJ_GEN_ART", "GEN_ART_NUMBER", "ARS_GRID_MJ_GEN_ART", pivot=True, article=True),
          _g("MJ_SZ", "SZ", "ARS_GRID_MJ_SZ", pivot=True)]
    monkeypatch.setattr(gsv.ghr, "_grids", lambda c: gl)
    monkeypatch.setattr(gsv.need, "_grid_specs", lambda c: [
        {"GRID": g["GRID"], "COLUMN": g["COLUMN"], "TABLE": g["OUTPUT_TABLE"], "GROUP": "Secondary", "ROLE": "Rank",
         "CAP_PCT": None, "BUILT_AT": g["LAST_RUN_AT"]} for g in gl if g["GRID"] in ready and g["GRID"] != "MJ_SZ"])
    monkeypatch.setattr(gsv, "_size_spec", lambda c: {"GRID": "MJ_SZ", "COLUMN": "SZ", "TABLE": "ARS_GRID_MJ_SZ", "ROLE": "Size",
                                                      "BUILT_AT": None} if "MJ_SZ" in ready else None)


def test_grid_being_rebuilt_keeps_its_tab(monkeypatch):
    # 30 Oct 10:43: Grid Builder had emptied RNG_SEG (no MBQ) → the default grid was missing → "Grid None …"
    _builder(monkeypatch, {"MJ_FIT", "MJ_SZ"})
    state = {**_b("MJ", "ARS_GRID_MJ"), **_b("MJ_RNG_SEG", "ARS_GRID_MJ_RNG_SEG", "Running", True),
             **_b("MJ_FIT", "ARS_GRID_MJ_FIT"), **_b("MJ_SZ", "ARS_GRID_MJ_SZ")}
    tabs = gsv.grids(None, state)
    assert [(g["GRID"], g["BUILDING"]) for g in tabs] == [("MJ_RNG_SEG", True), ("MJ_FIT", False), ("MJ_SZ", False)]
    with pytest.raises(gsv.GridBuilding) as e:
        gsv._spec(None, None, state)                                  # the default: building, not "Grid None"
    assert e.value.info["GRID"] == "MJ_RNG_SEG" and e.value.info["STATUS"] == "Running"
    assert "Grid Builder is rebuilding MJ_RNG_SEG (ARS_GRID_MJ_RNG_SEG), started 2026-10-30 10:47" in str(e.value)
    assert gsv._spec(None, "FIT", state)["GRID"] == "MJ_FIT"          # the other grids still read


def test_mj_grid_building_stops_every_grid(monkeypatch):
    _builder(monkeypatch, {"MJ_RNG_SEG", "MJ_FIT", "MJ_SZ"})
    state = {**_b("MJ", "ARS_GRID_MJ", "Interrupted", True), **_b("MJ_RNG_SEG", "ARS_GRID_MJ_RNG_SEG")}
    with pytest.raises(gsv.GridBuilding) as e:
        gsv._spec(None, "MJ_SZ", state)
    assert e.value.info["GRID"] == "MJ_SZ" and e.value.info["BUILDING_GRID"] == "MJ"
    assert "the MJ grid (ARS_GRID_MJ)" in str(e.value) and "shows it Interrupted" in str(e.value)


def test_default_grid_missing_and_unknown_grid(monkeypatch):
    _builder(monkeypatch, {"MJ_FIT", "MJ_SZ"})                         # RNG_SEG not readable, not building
    state = {**_b("MJ", "ARS_GRID_MJ"), **_b("MJ_RNG_SEG", "ARS_GRID_MJ_RNG_SEG", "Failed")}
    assert gsv._spec(None, None, state)["GRID"] == "MJ_FIT"           # no grid asked: the first one
    with pytest.raises(ValueError, match=r"MJ_RNG_SEG cannot be read: .* last run is Failed"):
        gsv._spec(None, "RNG_SEG", state)
    with pytest.raises(ValueError, match=r"^Grid NOPE is not an Active grid .*MJ_FIT, MJ_SZ"):
        gsv._spec(None, "nope", state)


def _opt(**kw):
    o = {"MSA": 10.0, "IN_LIST": True, "LISTED": True, "L_REQ": 18.0, "L_CODE": None, "IN_ALLOC": False,
         "A_REQ": 0.0, "SHIP": 0.0, "HOLD": 0.0, "A_CODES": {}}
    return {**o, **kw}


def test_opt_why_ladder():
    # a listing gate holds the option requirement, less what got through anyway
    assert gsv.opt_why(_opt(L_CODE="TBL_SIZE_LT_60", IN_ALLOC=True, A_REQ=1, SHIP=1)) == \
        {"REQ": 18, "SENT": 1, "HELD": 17, "CODE": "TBL_SIZE_LT_60", "STAGE": "LISTING"}
    # allocator: the rule that held back the most of Σ SZ_REQ
    assert gsv.opt_why(_opt(IN_ALLOC=True, A_REQ=17, SHIP=4, A_CODES={"NO_POOL_MSA": 13, "R07_SIZE_RATIO_LIVE": 0})) == \
        {"REQ": 17, "SENT": 4, "HELD": 13, "CODE": "NO_POOL_MSA", "STAGE": "ALLOC"}
    assert gsv.opt_why(_opt(IN_ALLOC=True, A_REQ=5, SHIP=5))["CODE"] == "OPT_SENT"
    assert gsv.opt_why(_opt(L_REQ=0))["CODE"] == "OPT_COVERED"
    assert gsv.opt_why(_opt(MSA=0))["CODE"] == "OPT_NO_MSA"
    assert gsv.opt_why(_opt(IN_ALLOC=True, A_REQ=6, SHIP=2)) == {"REQ": 6, "SENT": 2, "HELD": 4, "CODE": "OPT_NOT_SENT", "STAGE": "RUN"}


def test_size_order():
    sizes = ["XL", "S", "3XL", "M", "A", "2XL", "L", "32", "28", "6-9M", "3-6M"]
    assert sorted(sizes, key=gsv._sz_key) == ["3-6M", "6-9M", "28", "32", "S", "M", "L", "XL", "2XL", "3XL", "A"]


def test_size_note():
    base = {"HELD": 0, "SENT": 0, "IN_RUN": True, "NOW": 0, "POOL": 10, "TURN": None, "END": None}
    note = lambda one=True, **kw: gsv.size_note({**base, **kw}, one)   # noqa: E731
    assert note(SENT=2) == "SENT"
    assert note() == "NO_NEED"
    assert note(IN_RUN=False, NOW=4) == "NOT_IN_RUN" and note(IN_RUN=False) == "NO_STOCK"
    assert note(HELD=3, TURN=5) == "RULE_WITH_STOCK"                  # stock left at its turn: a rule
    assert note(HELD=3, TURN=0) == "RAN_OUT"
    assert note(False, HELD=3, END=0, TURN=7) == "RAN_OUT"            # all stores: what the run left
    assert note(HELD=3, POOL=0, TURN=0) == "NO_STOCK_AT_RUN"
    assert note(HELD=3, POOL=None) == "HELD_BACK"
