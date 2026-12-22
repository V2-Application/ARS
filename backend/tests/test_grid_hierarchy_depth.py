"""
Grid Hierarchy › By grid values window — last run and option depth
(grid_hierarchy_depth.py). No database: the grid rows, the run and the review's
fit are stubbed; the shapes follow msa_alloc_fit (fits / variants / options /
STOPT rows).
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import grid_hierarchy_depth as gd  # noqa: E402
from app.services import msa_alloc_fit as fit  # noqa: E402
from app.services import msa_alloc_review as mar  # noqa: E402


@pytest.mark.parametrize("grid,key", [("MJ_M_YARN_02", "M_YARN_02"), ("mj", "MJ"), ("MJ", "MJ"), ("FAB", "FAB")])
def test_fit_key_is_the_reviews_grid_prefix(grid, key):
    assert gd.fit_key(grid) == key


@pytest.mark.parametrize("req,acs,expected", [
    (499, 16, 32),      # HY06 · L_CIG_PANT SLD, 2026-10-30: 499 ÷ 16 = 31.2 → 32 options
    (18, 18, 1),
    (19, 18, 2),
    (0, 16, 0),         # no need, no options
    (10, None, None),   # need without ACS_D: unknown, not 0
    (10, 0, None),
])
def test_options_required_is_need_over_one_options_display(req, acs, expected):
    assert gd.options_required(req, acs) == expected


@pytest.mark.parametrize("sizes,left,pct,min_sizes,ok", [
    (6, 6, 0.6, 3, True),
    (6, 1, 0.6, 3, False),     # 1121131286 WHT: only S left
    (12, 6, 0.6, 0, False),    # 1121110432 JET_BLK: 50% and no Min sizes rescue in that run
    (12, 6, 0.6, 3, True),     # … with Min sizes 3 it would open
    (6, 3, 0.5, 0, True),      # exactly the Stock % passes (listing: >=)
    (6, 0, 0.6, 3, False),     # nothing left
    (0, 1, 0.6, 3, True),      # VAR_COUNT 0: the listing lets it through
])
def test_size_ok_follows_the_listing_new_option_gate(sizes, left, pct, min_sizes, ok):
    assert gd.size_ok(sizes, left, pct, min_sizes) is ok


def _l(mbq, stk):                       # a STOPT listing row (fit._SO_L order)
    return ["RL", 1, 1, 1, "", "", mbq, stk, max(mbq - stk, 0), 100, max(mbq - stk, 0), 1]


def _a(mbq, req, ship):                 # a STOPT allocator row (fit._SO_A order)
    return ["TBL", mbq, req, req, ship, 0, 6, 1 if ship else 0, 6, "ALLOCATED" if ship else "SKIPPED", "", 1]


def test_at_store_stock_after_the_run():
    assert gd._at_store({"l": {"1|A": _l(18, 17)}}, "1|A")["AFTER"] == 17
    # only an allocator row: stock = OPT_MBQ − OPT_REQ, plus what it shipped
    at = gd._at_store({"a": {"1|A": _a(18, 18, 2)}}, "1|A")
    assert (at["STK"], at["AFTER"], at["HELD"]) == (0, 2, True)
    # OPT_REQ 0 on the allocator: stock at (or above) its MBQ — held
    assert gd._at_store({"a": {"1|A": _a(18, 0, 0)}}, "1|A")["HELD"] is True
    assert gd._at_store({}, "1|A")["HELD"] is False


# ── a small run: SLD stock in one deep option S1 already holds, one broken option ──
def _var(va, ga, clr, left, val, sz=None):
    return {"VAR_ART": va, "GEN_ART_NUMBER": ga, "CLR": clr, "LEFT": left, "MSA": max(left, 1), "SZ": sz,
            "VALS": {"MJ": "", "M_YARN_02": val}}


RES = {
    "pooled": True,
    "fits": {
        "MJ": {"stores": {"": [{"WERKS": "S1", "RDC": "DH24", "SHIP_QTY": 12, "GO": 3},
                               {"WERKS": "S2", "RDC": "DW01", "SHIP_QTY": 0, "GO": 0}]},
               "values": [{"GRID_VAL": "", "FIT": 3, "LEFT": 99}]},
        "M_YARN_02": {"stores": {"SLD": [{"WERKS": "S1", "RDC": "DH24", "SHIP_QTY": 10, "GO": 3}],
                                 "PRT": [{"WERKS": "S1", "RDC": "DH24", "SHIP_QTY": 2, "GO": 0}]},
                      "values": [{"GRID_VAL": "SLD", "FIT": 3, "LEFT": 95}, {"GRID_VAL": "PRT", "FIT": 0, "LEFT": 4}],
                      # [store, value, VAR_ART, rdc, stage, rule, pieces, asked, info]
                      "cells": [["S4", "SLD", "B1", "*", "LISTING", "TBL_SIZE_LT_60", 3, 18.0, []],
                                ["S1", "SLD", "A1", "*", "ALLOC", "R06_PRI_100", 1, 1.0, []]]},
    },
    "by_size": True,
    "variants": [
        _var("A1", 1, "OFF", 30, "SLD", "XL"), _var("A2", 1, "OFF", 30, "SLD", "S"), _var("A3", 1, "OFF", 30, "SLD", "M"),
        _var("B1", 2, "WHT", 5, "SLD", "S"), _var("B2", 2, "WHT", 0, "SLD", "M"), _var("B3", 2, "WHT", 0, "SLD", "L"),
        _var("C1", 3, "RED", 2, "PRT"), _var("C2", 3, "RED", 2, "PRT"),
    ],
    "options": [
        {"GEN_ART_NUMBER": 1, "CLR": "OFF", "MSA": 90, "LEFT": 90, "VALS": {"MJ": "", "M_YARN_02": "SLD"}},
        {"GEN_ART_NUMBER": 2, "CLR": "WHT", "MSA": 10, "LEFT": 5, "VALS": {"MJ": "", "M_YARN_02": "SLD"}},
        {"GEN_ART_NUMBER": 3, "CLR": "RED", "MSA": 6, "LEFT": 4, "VALS": {"MJ": "", "M_YARN_02": "PRT"}},
    ],
}
STOPT = {"S1": {"l": {"1|OFF": _l(18, 17)}, "a": {"2|WHT": _a(18, 18, 2)}}, "S2": {"l": {}, "a": {}}}


def _today(w, x, mbq, stk, acs, cnt):
    req = max(mbq - stk, 0)
    return {"WERKS": w, "MBQ": mbq, "STK": stk, "REQ_REM": req, "ACS_D": acs, "OPT_CNT": cnt,
            "OPTS_REQUIRED": gd.options_required(req, acs)}


@pytest.fixture
def stubbed(monkeypatch):
    today = {("S1", "SLD"): _today("S1", "SLD", 120, 70, 18, 6),
             ("S2", "SLD"): _today("S2", "SLD", 20, 40, 18, 1),
             ("S3", "SLD"): _today("S3", "SLD", 20, 0, None, None),      # need, no ACS_D, not in the run
             ("S4", "SLD"): _today("S4", "SLD", 36, 0, 18, 2),           # short, holds nothing
             ("S1", "PRT"): _today("S1", "PRT", 10, 0, 18, 1)}
    mj_today = {("S1", gd.MJ_VALUE): _today("S1", gd.MJ_VALUE, 140, 70, 18, 7),
                ("S2", gd.MJ_VALUE): _today("S2", gd.MJ_VALUE, 40, 40, 18, 2)}
    monkeypatch.setattr(gd, "_today_stores", lambda conn, mc, grid: mj_today if grid == "MJ" else today)
    monkeypatch.setattr(gd, "last_run", lambda conn, mc: ({"BATCH_ID": "B1", "AT": "2026-10-29 11:37:40", "SHIP_QTY": 12}, []))
    monkeypatch.setattr(fit, "fit_all", lambda conn, b, mc: RES)
    monkeypatch.setattr(gd, "_size_rule", lambda conn, b: {"PCT": 0.6, "MIN_SIZES": 0})
    monkeypatch.setattr(gd, "_store_opts", lambda conn, b, mc: STOPT)
    monkeypatch.setattr(mar, "enrich_stores", lambda conn, rows: rows)
    gd._cache.clear()
    yield
    gd._cache.clear()


def test_value_figures(stubbed):
    v = gd.depth(None, "L_CIG_PANT", "MJ_M_YARN_02")["values"]["SLD"]
    assert v["STORES_SHORT"] == 3                       # S1, S3, S4 (S2 holds more than its MBQ)
    assert v["OPTS_REQUIRED"] == 3 + 2                  # S1 50 ÷ 18 → 3, S4 36 ÷ 18 → 2
    assert v["NO_ACS_D"] == 1                           # S3: need, no ACS_D — not counted as 0
    assert (v["DISPATCHED"], v["STORES_DISPATCHED"], v["COULD_GO"], v["LEFT"]) == (10, 1, 3, 95)
    assert (v["OPTS_LEFT"], v["OPTS_SIZE_OK"], v["MSA_OPTS"]) == (2, 1, 2)   # B has 1 of 3 sizes left
    # S1 holds A (17 of 18) and got 2 of B: no new option; S3 and S4 hold nothing: A can open there
    assert v["NEW_OPTS_SHORT"] == 2


def test_store_rows(stubbed):
    d = gd.depth_stores(None, "L_CIG_PANT", "MJ_M_YARN_02", "sld")
    by = {r["WERKS"]: r for r in d["stores"]}
    assert [r["WERKS"] for r in d["stores"]][:2] == ["S1", "S4"]           # most need first
    assert (by["S1"]["MSA_OPTS_HELD"], by["S1"]["NEW_OPTS"], by["S1"]["DISPATCHED"], by["S1"]["COULD_GO"]) == (2, 0, 10, 3)
    assert (by["S4"]["MSA_OPTS_HELD"], by["S4"]["NEW_OPTS"], by["S4"]["IN_RUN"]) == (0, 1, False)
    assert by["S2"]["RDC"] == "DW01" and by["S2"]["IN_RUN"]               # no SLD row in the run: RDC from MJ
    assert by["S3"]["OPTS_REQUIRED"] is None
    assert [o["OPTION"] for o in d["options_left"]] == ["1|OFF", "2|WHT"]
    assert [o["SIZE_OK"] for o in d["options_left"]] == [True, False]


def test_mj_window_value_maps_to_the_reviews_blank_value(stubbed):
    v = gd.depth(None, "L_CIG_PANT", "MJ")["values"][gd.MJ_VALUE]
    assert (v["DISPATCHED"], v["COULD_GO"], v["LEFT"]) == (12, 3, 99)
    assert v["OPTS_LEFT"] == 3 and v["OPTS_SIZE_OK"] == 2          # A, C size-OK; B broken


def test_no_approved_run_keeps_todays_option_figures(monkeypatch, stubbed):
    monkeypatch.setattr(gd, "last_run", lambda conn, mc: (None, [{"BATCH_ID": "B2", "SNAPSHOT": "PARKED"}]))
    monkeypatch.setattr(fit, "fit_all", lambda *a: pytest.fail("no run → no review read"))
    d = gd.depth(None, "L_CIG_PANT", "MJ_M_YARN_02")
    assert d["run"] is None and d["skipped"][0]["SNAPSHOT"] == "PARKED"
    assert d["values"]["SLD"]["OPTS_REQUIRED"] == 5
    with pytest.raises(ValueError):
        gd.depth_store_options(None, "L_CIG_PANT", "MJ_M_YARN_02", "SLD", "S1")


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Conn:
    def execute(self, *a, **k):
        return _Rows([("B3", None, 0), ("B2", None, 50), ("B1", None, 12)])


def test_last_run_is_the_newest_approved_batch(monkeypatch):
    snap = {"B3": ("PARKED", True), "B2": (None, False), "B1": ("HISTORY", True)}

    def src(conn, bid):
        label, has = snap[bid]
        return mar.Sources(batch_id=bid, listing="L" if has else None, alloc="A" if has else None, rem_src=label)
    monkeypatch.setattr(mar, "resolve_sources", src)
    monkeypatch.setattr(gd.ghr, "_exists", lambda conn, t: True)
    run, skipped = gd.last_run(_Conn(), "L_CIG_PANT")
    assert run["BATCH_ID"] == "B1" and run["SHIP_QTY"] == 12
    assert skipped == [{"BATCH_ID": "B3", "SNAPSHOT": "PARKED"}, {"BATCH_ID": "B2", "SNAPSHOT": "NONE"}]


@pytest.mark.parametrize("sizes,order", [
    (["XL", "S", "3XL", "M", "2XL", "L"], ["S", "M", "L", "XL", "2XL", "3XL"]),
    (["42", "30", "100", "28"], ["28", "30", "42", "100"]),          # numbers by value, not text
    (["FS", "ZZ", "S"], ["S", "FS", "ZZ"]),                           # unknown sizes last
])
def test_size_rank_is_shelf_order(sizes, order):
    assert sorted(sizes, key=gd.size_rank) == order


def _arow(werks, v, sz, mbq, stk, req, ship, status, reason=""):     # fit._A_FIELDS order
    return (werks, "DH24", "DH24", v, sz, reason, "RL", 1, 18, 1, mbq, stk, req, ship, 0, ship, status, 1, "remark")


def test_option_sizes_at_a_store(monkeypatch, stubbed):
    rows = {"alloc": {(1, "OFF"): [_arow("S1", "A1", "XL", 5, 5, 0, 0, "SKIPPED", "ALREADY_STOCKED"),
                                   _arow("S1", "A2", "S", 1, 0, 1, 1, "ALLOCATED"),
                                   _arow("S9", "A3", "M", 2, 0, 2, 2, "ALLOCATED")]},     # another store
            "listing": {(2, "WHT"): [("S4", "DH24", "TBL_SIZE_LT_60", 18.0, "TBL", 1, 18, 0, 5)]}}
    monkeypatch.setattr(fit, "_option_rows", lambda conn, b, mc, by_size: rows)
    d = gd.depth_option_sizes(None, "L_CIG_PANT", "MJ_M_YARN_02", "SLD", "s1", 1, "off")
    assert [z["SZ"] for z in d["sizes"]] == ["S", "M", "XL"]                     # shelf order
    by = {z["VAR_ART"]: z for z in d["sizes"]}
    assert (by["A1"]["SZ_MBQ"], by["A1"]["SZ_STK"], by["A1"]["STATUS"], by["A1"]["REASON"]) == (5, 5, "SKIPPED", "ALREADY_STOCKED")
    assert by["A1"]["COULD_GO"] == 1                                             # the review's cell
    assert (by["A2"]["SHIP_QTY"], by["A2"]["STATUS"], by["A2"]["REASON"]) == (1, "ALLOCATED", "")
    assert by["A3"]["STATUS"] == "NOT IN ALLOCATION" and by["A3"]["SHIP_QTY"] == 0   # S9's row is not S1's
    assert d["listing"] is None and d["option"]["SIZE_OK"] is True
    # an option that never reached the allocator at the store: the listing gate on every size
    d = gd.depth_option_sizes(None, "L_CIG_PANT", "MJ_M_YARN_02", "SLD", "S4", 2, "WHT")
    assert d["listing"]["REASON"] == "TBL_SIZE_LT_60" and d["listing"]["OPTION_NEED"] == 18
    assert {z["STATUS"] for z in d["sizes"]} == {"NOT IN ALLOCATION"}
    assert {z["VAR_ART"]: z["COULD_GO"] for z in d["sizes"]} == {"B1": 3, "B2": 0, "B3": 0}
    assert d["option"]["SIZES_LEFT"] == 1 and d["option"]["SIZE_OK"] is False
