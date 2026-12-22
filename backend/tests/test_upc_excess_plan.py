"""UPC excess control — the per store × MAJ_CAT stopping rules (pure, no DB).
stop_plan: one gen art × colour at one step; stop_options (what build_plan uses since
2026-11-24): one COMPLETE option — every size in every stop step — stopped or held
whole: pending → DO/STO → RDC PRD → PTL, never below the MAJ_CAT MBQ."""
from app.services.upc_excess_service import shares, split_left, stop_plan, with_store_names


def _u(gen, qty, sizes=1, cells=None, bdc=False, clr="X"):
    return {"key": f"{gen}|{clr}", "gen_art": gen, "clr": clr, "qty": qty, "articles": sizes,
            "lines": [{"article": f"{gen}00{i}", "qty": qty / sizes} for i in range(1, sizes + 1)],
            "cells": cells or {}, "bdc": bdc}


def _plan(to_stop, pend=(), sto=(), prd=(), ptl=(), room=None):
    return stop_plan(to_stop, [("pend", list(pend)), ("sto", list(sto)), ("prd", list(prd)), ("ptl", list(ptl))], room)


def test_order_pending_sto_prd_ptl_whole_gen_arts():
    r = _plan(100, [_u("P", 30)], [_u("S", 40, sizes=4)], [_u("R", 10)], [_u("T", 20)])
    assert (r["cut_pend"], r["cut_sto"], r["cut_prd"], r["cut_ptl"], r["left"]) == (30, 40, 10, 20, 0)
    assert len(r["sto"][0]["lines"]) == 4 and "cells" not in r["sto"][0]          # every size of the gen art


def test_a_gen_art_bigger_than_what_is_left_is_skipped_never_split():
    # 25 to stop: the 30-piece gen art would cut below MBQ → skipped (not split); 20 fits; 10 no longer fits
    r = _plan(25, sto=[_u("BIG", 30, sizes=6), _u("MID", 20), _u("SMALL", 10)])
    assert [u["gen_art"] for u in r["sto"]] == ["MID"]
    assert (r["cut_sto"], r["left"]) == (20, 5) and r["held"] == []


def test_not_yet_bdc_pending_goes_first():
    r = _plan(15, pend=[_u("SENT", 15, bdc=True), _u("NEW", 15)])
    assert [u["gen_art"] for u in r["pend"]] == ["NEW"]


def test_rest_cannot_be_stopped():
    r = _plan(100, sto=[_u("S", 30)], ptl=[_u("T", 20)])
    assert (r["cut_sto"], r["cut_ptl"], r["left"]) == (30, 20, 50)
    assert _plan(0, pend=[_u("A", 5)])["pend"] == []


def test_a_check_holds_the_whole_gen_art():
    sp = ("MJ_RNG_SEG", ("HF02", "L_H_TOP_HS", "SP"))
    room = {sp: 4}                                   # cell stock 38, MBQ 34 → only 4 may come out
    r = _plan(648, sto=[_u("1123117367", 24, sizes=5, cells={sp: 24}), _u("1123117555", 30, sizes=6)], room=room)
    assert [u["gen_art"] for u in r["sto"]] == ["1123117555"] and r["cut_sto"] == 30
    h = r["held"][0]
    assert (h["gen_art"], h["articles"], h["held"], h["by"], h["need"], h["headroom"]) == ("1123117367", 5, 24, "MJ_RNG_SEG", 24, 4)
    assert room[sp] == 4                             # nothing taken out of the cell


def test_cell_room_is_used_up_gen_art_by_gen_art():
    fit = ("MJ_FIT", ("S", "M", "REG"))
    room = {fit: 10}
    r = _plan(30, sto=[_u("A", 8, cells={fit: 8}), _u("B", 5, cells={fit: 5}), _u("C", 4)], room=room)
    assert [u["gen_art"] for u in r["sto"]] == ["A", "C"] and room[fit] == 2
    assert r["blocked"] == {"MJ_FIT": 5} and r["held"][0]["gen_art"] == "B"


def test_every_cell_a_gen_art_touches_must_fit():
    fit, yarn = ("MJ_FIT", ("S", "M", "REG")), ("MJ_M_YARN_02", ("S", "M", "CTN"))
    r = _plan(20, sto=[_u("A", 12, cells={fit: 12, yarn: 12})], room={fit: 50, yarn: 3})
    assert r["sto"] == [] and r["held"][0]["by"] == "MJ_M_YARN_02"


def test_left_splits_into_held_and_cant_stop():
    assert split_left(100, 60, 45) == (15, 40)       # 60 reachable, checks let 45 through
    assert split_left(100, 100, 100) == (0, 0)
    assert split_left(25, 20, 25) == (0, 0)          # checked run cut more than plain — never a negative hold
    held, cant = split_left(100, 60, 45)
    assert 45 + held + cant == 100


def test_held_is_shared_over_the_checks_in_proportion():
    # held 10 at MAJ_CAT level; FIT blocked 60 pcs and YARN 20 → 7.5 + 2.5 = 10
    sh = shares(10, {"MJ_FIT": 60, "MJ_M_YARN_02": 20})
    assert sh == {"MJ_FIT": 7.5, "MJ_M_YARN_02": 2.5} and sum(sh.values()) == 10
    assert shares(5, {"MJ_FIT": 0}) == {"MJ_FIT": 0.0}


def test_adhoc_close_writes_one_row_per_source_rdc():
    import io
    import pandas as pd
    from app.services.upc_excess_service import _art, adhoc_close_file
    plan = {"pend": [{"src_rdc": "DH24, DW01", "article": _art(1123111037002), "st_cd": "HF02", "reason": "r"},
                     {"src_rdc": "DH24", "article": _art("1123117367001.0"), "st_cd": "HF02", "reason": "r"}]}
    df = pd.read_excel(io.BytesIO(adhoc_close_file(plan)), dtype=str, keep_default_na=False)
    # the Adhoc Close page's own template, column for column (SESSION_ID / QTY blank = every session, all pending)
    assert list(df.columns) == ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]
    assert df[["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY"]].values.tolist() == [
        ["DH24", "HF02", "1123111037002", "", ""], ["DW01", "HF02", "1123111037002", "", ""],
        ["DH24", "HF02", "1123117367001", "", ""]]
    assert all(r.startswith("r - whole option") for r in df["REASON"])


def test_more_than_half_within_the_limit_cancels_the_whole_gen_art():
    sp = ("MJ_RNG_SEG", ("HF02", "YB_TEES_FS", "SP"))
    # headroom 11, gen art needs 14 → 79 % within → cancelled whole, cell ends 3 below its limit
    room = {sp: 11}
    r = stop_plan(50, [("sto", [_u("A", 14, sizes=3, cells={sp: 14})])], room, cover=0.5)
    assert r["cut_sto"] == 14 and r["cover_units"] == 1 and r["sto"][0]["over"] == {sp: 3} and room[sp] == -3
    # headroom 4, gen art needs 24 → 17 % within → held whole
    room = {sp: 4}
    r = stop_plan(50, [("sto", [_u("B", 24, sizes=5, cells={sp: 24})])], room, cover=0.5)
    assert r["cut_sto"] == 0 and r["held"][0]["within_pct"] == 16.7
    # exactly half is not "more than half"; without the rule nothing over the headroom is cancelled
    assert stop_plan(50, [("sto", [_u("C", 8, cells={sp: 8})])], {sp: 4}, cover=0.5)["cut_sto"] == 0
    assert stop_plan(50, [("sto", [_u("A", 14, cells={sp: 14})])], {sp: 11})["cut_sto"] == 0


def test_once_a_cell_is_below_its_limit_nothing_more_comes_out():
    sp = ("MJ_RNG_SEG", ("S", "M", "SP"))
    room = {sp: 6}
    r = stop_plan(50, [("sto", [_u("A", 10, cells={sp: 10}), _u("B", 2, cells={sp: 2})])], room, cover=0.5)
    assert [u["gen_art"] for u in r["sto"]] == ["A"] and room[sp] == -4 and r["held"][0]["gen_art"] == "B"


def test_cell_limit_follows_the_growth_matrix():
    from app.services.sec_cap_growth_matrix import resolve_growth
    bands = [(0.0, 5.0, 300.0), (5.0, 10.0, 250.0), (10.0, 15.0, 200.0), (15.0, 30.0, 150.0), (30.0, None, 130.0)]
    # HF02 × L_H_TOP_HS RNG_SEG: SP MBQ 34 of 297 → 11.4 % → 200 % → cap 68; V 122 → 41 % → 130 % → 158.6
    assert resolve_growth(34 / 297 * 100, bands, 130.0)[0] == 200.0
    assert resolve_growth(122 / 297 * 100, bands, 130.0)[0] == 130.0


def test_every_line_list_gets_the_store_name_after_st_cd():
    plan = {"stores": [{"st_cd": "U139", "site_name": "AMROHA"}],
            "mj": [{"st_cd": "U139", "maj_cat": "M_JEANS", "to_stop": 5}],
            "sto": [{"st_cd": "U139", "maj_cat": "M_JEANS", "gen_art": "G1"}], "pend": [],
            "held_cells": [{"check": "FIT", "st_cd": "U999", "maj_cat": "X"}]}
    out = with_store_names(plan)
    assert list(out["mj"][0]) == ["st_cd", "site_name", "maj_cat", "to_stop"] and out["mj"][0]["site_name"] == "AMROHA"
    assert out["sto"][0]["site_name"] == "AMROHA" and out["pend"] == []
    assert list(out["held_cells"][0])[:3] == ["check", "st_cd", "site_name"] and out["held_cells"][0]["site_name"] is None


# ── complete option (user, 2026-11-24): every size, every stop step, or nothing ──
from io import BytesIO

import pandas as pd

from app.services.upc_excess_service import (ADHOC_COLS, adhoc_rows, option_units, step_file,  # noqa: E402
                                             stop_options)


def _su(gen, qty, arts=("1",), cells=None, bdc=False, clr="X"):
    return {"key": f"{gen}|{clr}", "gen_art": gen, "clr": clr, "qty": qty, "articles": len(arts), "bdc": bdc,
            "lines": [{"article": f"{gen}{a}", "qty": qty / len(arts)} for a in arts], "cells": cells or {}}


def test_option_units_join_the_steps_of_an_option():
    opts = {o["key"]: o for o in option_units({"sto": [_su("A", 30, ("1", "2"))], "ptl": [_su("A", 10, ("3",)), _su("B", 5)]})}
    a = opts["A|X"]
    assert a["qty"] == 40 and set(a["parts"]) == {"sto", "ptl"} and a["articles"] == 3
    assert a["steps"] == "2 DO / STO + 4 PTL" and a["first"] == 1
    assert opts["B|X"]["steps"] == "4 PTL"


def test_an_option_is_cancelled_in_every_step_or_not_at_all():
    opts = option_units({"sto": [_su("A", 30, ("1", "2"))], "ptl": [_su("A", 10, ("3",)), _su("B", 5)]})
    r = stop_options(42, opts)                      # A (40) fits whole, then B (5) no longer fits
    assert [u["gen_art"] for u in r["sto"]] == ["A"] and [u["gen_art"] for u in r["ptl"]] == ["A"]
    assert (r["cut_sto"], r["cut_ptl"], r["left"]) == (30, 10, 2)
    assert r["ptl"][0]["option_qty"] == 40 and r["ptl"][0]["option_steps"] == "2 DO / STO + 4 PTL"
    r2 = stop_options(35, opts)                     # A (40) too big as a whole → never just its DO / STO part
    assert all(u["gen_art"] != "A" for u in r2["sto"] + r2["ptl"]) and r2["cut_ptl"] == 5


def test_a_held_option_is_held_in_every_step():
    cell = ("MJ_FIT", ("U1", "MJ", "REG"))
    opts = option_units({"sto": [_su("A", 30, cells={cell: 30})], "ptl": [_su("A", 10, cells={cell: 10})]})
    r = stop_options(100, opts, {cell: 25.0})       # needs 40 from the cell, only 25 can come out
    assert r["sto"] == [] and r["ptl"] == [] and r["held"][0]["held"] == 40
    assert r["held"][0]["step"] == "2 DO / STO + 4 PTL" and r["held"][0]["need"] == 40


def test_options_starting_at_pending_go_first():
    opts = option_units({"pend": [_su("P", 20)], "sto": [_su("S", 30)]})
    assert [u["gen_art"] for u in stop_options(25, opts)["pend"]] == ["P"]


def test_adhoc_rows_follow_the_adhoc_close_template():
    plan = {"pend": [{"st_cd": "U1", "maj_cat": "MJ", "gen_art": "G", "clr": "RED", "article": "G001",
                      "src_rdc": "DH24, DW01", "reason": "UPC excess control 2026-11-24"},
                     {"st_cd": "U1", "maj_cat": "MJ", "gen_art": "G", "clr": "RED", "article": "G002",
                      "src_rdc": "DH24", "reason": "UPC excess control 2026-11-24"}]}
    rows = adhoc_rows(plan)
    assert ADHOC_COLS == ["SRC_RDC", "ST_CD", "ARTICLE_NUMBER", "SESSION_ID", "QTY", "REASON"]
    assert [(r["SRC_RDC"], r["ARTICLE_NUMBER"]) for r in rows] == [("DH24", "G001"), ("DW01", "G001"), ("DH24", "G002")]
    assert all(r["ST_CD"] == "U1" and r["SESSION_ID"] == "" and r["QTY"] == "" for r in rows)
    assert "whole option G/RED" in rows[0]["REASON"]


def test_adhoc_rows_write_one_row_per_session():
    # SESSION_ID is required on Adhoc Close (2026-11-26): one row per (RDC, session) with pending
    plan = {"pend": [{"st_cd": "U1", "maj_cat": "MJ", "gen_art": "G", "clr": "RED", "article": "G001",
                      "src_rdc": "DH24, DW01", "sessions": "DH24:S1, DW01:S1, DH24:S2", "reason": "r"}]}
    rows = adhoc_rows(plan)
    assert [(r["SRC_RDC"], r["SESSION_ID"], r["QTY"]) for r in rows] == [("DH24", "S1", ""), ("DW01", "S1", ""),
                                                                         ("DH24", "S2", "")]
    assert all(r["ST_CD"] == "U1" and r["ARTICLE_NUMBER"] == "G001" for r in rows)


def test_session_text_is_oldest_session_first():
    import datetime as dt
    from app.services.upc_excess_service import session_text
    keys = [{"src_rdc": "DH24", "session_id": "S2", "first_approved": dt.datetime(2026, 11, 24)},
            {"src_rdc": "DW01", "session_id": "S1", "first_approved": dt.datetime(2026, 11, 22)},
            {"src_rdc": "DH24", "session_id": "S1", "first_approved": dt.datetime(2026, 11, 22)},
            {"src_rdc": "DH24", "session_id": "S1", "first_approved": dt.datetime(2026, 11, 22)}]   # repeat
    assert session_text(keys) == "DW01:S1, DH24:S1, DH24:S2"


def test_step_and_held_files():
    line = {"st_cd": "U1", "site_name": "S1", "maj_cat": "MJ", "gen_art": "G", "clr": "RED", "article": "G001",
            "rdc": "DH24", "sloc": "STO_PENDING", "cancel_qty": 4, "on_order": 4, "step_qty": 10, "option_qty": 14,
            "option_steps": "2 DO / STO + 4 PTL", "articles": 3, "rule": ""}
    plan = {"scope": "U1", "generated_at": "2026-11-24 10:00", "sto": [line, dict(line, article="G002", cancel_qty=6)],
            "held": [{"st_cd": "U1", "site_name": "S1", "maj_cat": "MJ", "gen_art": "H", "clr": "BLU", "step": "4 PTL",
                      "articles": 2, "held": 8, "by": "MJ_FIT", "cell": "FIT=REG", "cell_stock": 50, "cell_limit": 50,
                      "headroom": 0, "need": 8, "within_pct": 0}],
            "held_cells": [{"check": "MJ_FIT", "st_cd": "U1", "site_name": "S1", "maj_cat": "MJ", "cell": "FIT=REG",
                            "cell_stock": 50, "cell_limit": 50, "headroom_start": 0, "held_share": 8, "blocked": 8, "units": 1}]}
    sto = pd.read_excel(BytesIO(step_file(plan, "sto")), sheet_name=None)
    assert list(sto) == ["DO-STO to cancel", "Options", "By RDC x store", "About"]
    assert len(sto["DO-STO to cancel"]) == 2 and sto["Options"].loc[0, "CANCEL QTY"] == 10
    assert sto["Options"].loc[0, "OPTION CANCELLED IN"] == "2 DO / STO + 4 PTL"
    held = pd.read_excel(BytesIO(step_file(plan, "held")), sheet_name=None)
    assert list(held)[:3] == ["Held options", "Held by cell", "Held by check"]
    assert "already at or below its limit" in held["Held options"].loc[0, "WHY"]
