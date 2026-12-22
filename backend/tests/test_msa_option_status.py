"""Reports › MSA Option Status — the pure rules (no database)."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import msa_option_status as mos  # noqa: E402


def test_dispatch_status():
    assert mos.dispatch_status(0, 0, 0, 0) == "NOT_IN_RUN"
    assert mos.dispatch_status(5, 0, 0, 0) == "NO_REQ"
    assert mos.dispatch_status(5, 10, 0, 10) == "NOT_SENT"
    assert mos.dispatch_status(5, 10, 4, 6) == "PART_SENT"
    assert mos.dispatch_status(5, 10, 10, 0) == "ALL_SENT"
    assert mos.dispatch_status(5, 10, 12, 0.2) == "ALL_SENT"      # under half a piece left = sent
    assert mos.dispatch_status(0, 0, 0, 0, 3) == "NO_DISPLAY"     # in the run, no store with display


def test_size_set():
    assert mos.size_set(0, 0) == "NO_FREE"
    assert mos.size_set(4, 0) == "NO_FREE"
    assert mos.size_set(4, 3) == "BROKEN"
    assert mos.size_set(4, 4) == "COMPLETE"
    assert mos.size_set(1, 1) == "COMPLETE"


def test_opt_status_key():
    assert mos.opt_status_key(" nl ") == "NL"
    assert mos.opt_status_key("TBL") == "UNQ"           # snapshots before 2026-07-31
    assert mos.opt_status_key(None) == "OTHER"
    assert mos.opt_status_key("NA") == "OTHER"


def test_store_why():
    assert mos.store_why(0, 0, None, None) == ("OPT_COVERED", "RUN")
    assert mos.store_why(0, 3, None, None) == ("OPT_SENT", "RUN")
    assert mos.store_why(5, 5, "X", "ALLOC") == ("OPT_SENT", "RUN")
    assert mos.store_why(5, 2, "NO_DISPLAY", "LISTING") == ("NO_DISPLAY", "LISTING")
    assert mos.store_why(5, 0, None, None) == ("OPT_NOT_SENT", "RUN")


def test_sizes_in_wearing_order():
    got = sorted(["XL", "S", "2XL", "M", "A", "32", "28", "L"], key=mos.sz_key)
    assert got == ["28", "32", "S", "M", "L", "XL", "2XL", "A"]


def test_remark_codes_cover_option_level_skips():
    # the allocator writes these on the listing row when it stops an option before its size rows
    for c in ("SKIP_STORE_BROKEN", "SKIP_PRI_BROKEN", "SKIP_MJ_EXHAUSTED", "TBL_MJ_REQ_GATE_FAIL", "NO_POOL_MSA"):
        assert c in mos.REMARK_CODES


def test_option_sizes_plan_and_free():
    plan = {"S": .2, "M": .3, "L": .3, "XL": .1, "XXL": .1, "A": .5}
    # 5 planned + 3XL with stock, not planned = 6 sizes; 3 free
    x = mos.option_sizes({"S": (5, 5), "M": (3, 3), "L": (0, 0), "3XL": (4, 4)}, plan)
    assert (x["SZ"], x["SZ_FREE"], x["SZ_PLAN"], x["SZ_OFF_PLAN"], x["SZ_MISSING"], x["SZ_BASIS"]) == \
        (6, 3, 5, "3XL", "L, XL, XXL", "PLAN")
    assert mos.size_set(x["SZ"], x["SZ_FREE"]) == "BROKEN"
    # plan CONT % the free sizes cover: S .2 + M .3 (3XL is free but not planned → adds 0)
    assert (x["SZ_FREE_CONT"], x["SZ_PLAN_CONT"]) == (50.0, 100.0)
    # the no-stock planned sizes L .3 + XL .1 + XXL .1 = 50 %; size by size in wearing order
    assert x["SZ_MISS_CONT"] == 50.0
    assert x["SZ_ROWS"] == [["S", 20.0, 5, 5], ["M", 30.0, 3, 3], ["L", 30.0, 0, 0], ["XL", 10.0, 0, 0],
                            ["XXL", 10.0, 0, 0], ["3XL", None, 4, 4]]
    # every planned size free → full
    full = mos.option_sizes({z: (1, 1) for z in ("S", "M", "L", "XL", "XXL")}, plan)
    assert (full["SZ"], full["SZ_FREE"], full["SZ_MISSING"], full["SZ_FREE_CONT"], full["SZ_MISS_CONT"]) == (5, 5, None, 100.0, 0.0)
    # an A / NA-only option is one size, whatever the plan — 100 % when free
    one = mos.option_sizes({"A": (9, 9)}, plan)
    assert (one["SZ"], one["SZ_BASIS"], one["SZ_FREE_CONT"]) == (1, "ONE_SIZE", 100.0)
    assert mos.option_sizes({"A": (9, 0)}, plan)["SZ_FREE_CONT"] == 0.0
    # A / NA free beside zero-stock real sizes (YGW_TOP 1133102398 OFF_WHT: 8-9Y … 16Y planned, no stock,
    # A 439 free) → one size: 1 / 1, complete, 100 % (user 2026-11-10), not 1 / 6 broken 0 %
    ygw = {"8-9Y": .18, "10-11Y": .2, "12-13Y": .25, "14Y": .32, "16Y": .05}
    y = mos.option_sizes({"8-9Y": (0, 0), "10-11Y": (0, 0), "12-13Y": (0, 0), "14Y": (0, 0), "16Y": (0, 0), "A": (439, 439)}, ygw)
    assert (y["SZ"], y["SZ_FREE"], y["SZ_BASIS"], y["SZ_FREE_CONT"], y["SZ_MISS_CONT"], y["SZ_MISSING"]) == (1, 1, "ONE_SIZE", 100.0, 0.0, None)
    assert mos.size_set(y["SZ"], y["SZ_FREE"]) == "COMPLETE" and y["SZ_ROWS"] == [["A", None, 439, 439]]
    # A free beside free real sizes: still one size (A is the whole option); the real sizes are listed, not counted
    mix = mos.option_sizes({"S": (1, 1), "M": (590, 590), "L": (0, 0), "A": (2720, 2720)}, plan)
    assert (mix["SZ"], mix["SZ_FREE"], mix["SZ_FREE_CONT"]) == (1, 1, 100.0)
    assert mix["SZ_ROWS"] == [["A", None, 2720, 2720], ["S", None, 1, 1], ["M", None, 590, 590]]
    # A / NA the only stock, none free (all pending) → one size, nothing free
    pend = mos.option_sizes({"S": (0, 0), "A": (50, 0)}, plan)
    assert (pend["SZ"], pend["SZ_FREE"], pend["SZ_BASIS"], pend["SZ_FREE_CONT"]) == (1, 0, "ONE_SIZE", 0.0)
    # A with no stock beside real sizes with stock: the plan, as before
    assert mos.option_sizes({"S": (5, 5), "A": (0, 0)}, plan)["SZ_BASIS"] == "PLAN"
    # no company plan: the option's MSA sizes (zero-stock placeholders too) — no CONT % to sum
    assert (mos.option_sizes({"S": (1, 1), "M": (0, 0)}, None)["SZ"], mos.option_sizes({"S": (1, 1), "M": (0, 0)}, {})["SZ_BASIS"]) == (2, "MSA")
    assert mos.option_sizes({"S": (1, 1)}, None)["SZ_FREE_CONT"] is None
    nop = mos.option_sizes({"S": (1, 1), "M": (2, 0)}, None)
    assert (nop["SZ_MISS_CONT"], nop["SZ_ROWS"]) == (None, [["S", None, 1, 1], ["M", None, 0, 2]])
    # nothing free
    nf = mos.option_sizes({"S": (4, 0)}, plan)
    assert (nf["SZ"], nf["SZ_FREE"], mos.size_set(nf["SZ"], nf["SZ_FREE"]), nf["SZ_MISSING"]) == (5, 0, "NO_FREE", None)
    assert (nf["SZ_FREE_CONT"], nf["SZ_MISS_CONT"]) == (0.0, 100.0)
    # a plan that does not add up to 100 %: the sum as it is (SZ_PLAN_CONT shows the plan's own total)
    odd = mos.option_sizes({"S": (1, 1), "M": (1, 0)}, {"S": .25, "M": .5})
    assert (odd["SZ_FREE_CONT"], odd["SZ_PLAN_CONT"]) == (25.0, 75.0)


def test_warmer_restarts_cleanly():
    """The duties switch can turn the warm-up off and on again at once: a thread still on its
    way out is replaced, and only one stays."""
    w = mos.Warmer()
    w.start()
    first = w._thread
    assert w.running
    w.start()                                   # already running → the same thread
    assert w._thread is first
    w.stop()
    assert not w.running
    w.start()                                   # right after stop
    assert w.running and w._thread is not first
    first.join(2)
    assert not first.is_alive()                 # the old one ended
    w.stop()
    w._thread.join(2)
    assert not w._thread.is_alive()
