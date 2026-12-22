"""
TBL size check — one at a time (user, 2026-11-10: "use one at a time").

listing._size_checks turns the run's choice into the engine's numbers: CONT =
only the Size CONT % check (count checks 0, listing TBL_SIZE_LT_60 off); COUNT
= only the size count checks (cap 0). Grid Hierarchy's size-OK follows the
run's check (size_ok_cont on CO's size plan). No database.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.v1.endpoints import listing as lst  # noqa: E402
from app.services import grid_hierarchy_depth as gd  # noqa: E402


@pytest.mark.parametrize("v, mode", [
    ("CONT", "CONT"), ("cont", "CONT"), (" Count ", "COUNT"),
    (None, "CONT"), ("", "CONT"), ("both", "CONT"),
])
def test_mode_defaults_to_cont(v, mode):
    assert lst._size_check_mode(v) == mode


def test_cont_turns_every_count_check_off():
    sc = lst._size_checks("CONT", 0.5, 3, 0.4)
    assert sc == {"mode": "CONT", "size_threshold": 0.0, "min_size_count": 0,
                  "size_cont_threshold": 0.4, "listing_gate": False}


def test_cont_reads_a_percent_and_zero_is_no_size_check():
    assert lst._size_checks("CONT", 0.5, 3, 40)["size_cont_threshold"] == 0.4
    sc = lst._size_checks("CONT", 0.5, 3, 0)
    assert sc["size_cont_threshold"] == 0.0 and sc["size_threshold"] == 0.0 and sc["min_size_count"] == 0


def test_count_turns_the_cap_off_and_keeps_the_count_numbers():
    sc = lst._size_checks("COUNT", 0.5, 0, 0.4)
    assert sc == {"mode": "COUNT", "size_threshold": 0.5, "min_size_count": 0,
                  "size_cont_threshold": 0.0, "listing_gate": True}
    assert lst._size_checks("COUNT", "0.6", "3", None)["min_size_count"] == 3


def test_request_default_is_cont_at_40():
    f = lst.GenerateRequest.model_fields
    req = lst.GenerateRequest.model_construct(**{k: v.default for k, v in f.items() if not v.is_required()})
    assert req.tbl_size_check == "CONT"
    sc = lst._req_size_checks(req)
    assert sc["mode"] == "CONT" and sc["size_cont_threshold"] == 0.4
    assert sc["size_threshold"] == 0.0 and sc["min_size_count"] == 0
    assert lst._SETTING_DEFAULTS["tbl_size_check"] == "CONT"


PLAN = {"S": 0.15, "M": 0.30, "L": 0.31, "XL": 0.16, "2XL": 0.08}   # CO plan, Σ 1.0


@pytest.mark.parametrize("left, cap, ok", [
    (["M", "L"], 0.4, True),          # 61 % of the plan — passes 40 %
    (["M", "L"], 0.7, False),
    (["S"], 0.4, False),              # 15 %
    (["XS", "S"], 0.4, False),        # a size outside the plan adds nothing
    (["A"], 0.4, True),               # size A = a full option
    (["S"], 0.0, True),               # cap 0 = not judged
    ([], 0.4, False),                 # nothing left
])
def test_size_ok_cont_on_cos_plan(left, cap, ok):
    assert gd.size_ok_cont(left, PLAN, cap) is ok


def test_size_ok_cont_without_a_plan_is_not_judged():
    assert gd.size_ok_cont(["FS"], {}, 0.4) is True


def test_option_sizes_follow_the_runs_check():
    res = {"variants": [
        {"GEN_ART_NUMBER": 1, "CLR": "RED", "VAR_ART": "v1", "SZ": "M", "LEFT": 4, "VALS": {"MJ": ""}},
        {"GEN_ART_NUMBER": 1, "CLR": "RED", "VAR_ART": "v2", "SZ": "L", "LEFT": 2, "VALS": {"MJ": ""}},
        {"GEN_ART_NUMBER": 1, "CLR": "RED", "VAR_ART": "v3", "SZ": "S", "LEFT": 0, "VALS": {"MJ": ""}},
        {"GEN_ART_NUMBER": 1, "CLR": "RED", "VAR_ART": "v4", "SZ": "XL", "LEFT": 0, "VALS": {"MJ": ""}},
        {"GEN_ART_NUMBER": 1, "CLR": "RED", "VAR_ART": "v5", "SZ": "2XL", "LEFT": 0, "VALS": {"MJ": ""}},
    ]}
    count = gd._option_sizes(res, "MJ", {"MODE": "COUNT", "PCT": 0.6, "MIN_SIZES": 0})
    cont = gd._option_sizes(res, "MJ", {"MODE": "CONT", "PCT": 0.6, "MIN_SIZES": 0, "CONT": 0.4}, PLAN)
    assert count["1|RED"]["SIZES_LEFT"] == 2 and count["1|RED"]["SIZE_OK"] is False   # 2 of 5 < 60 %
    assert cont["1|RED"]["SIZE_OK"] is True                                            # M + L = 61 %
    legacy = gd._option_sizes(res, "MJ", {"PCT": 0.4, "MIN_SIZES": 0})                # stub without MODE
    assert legacy["1|RED"]["SIZE_OK"] is True
