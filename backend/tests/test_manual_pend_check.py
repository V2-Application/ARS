"""
Manual Entry stock + MAJ_CAT need check (2026-11-19) — the rules, without a database.

  stock  : free = MSA FNL_Q at (SRC_RDC, article, type); blank type = FRESH
  need   : ROUND(MBQ × growth % / 100) − STK_TTL (STK_TTL already holds pending)
  order  : rows are taken in entry order; a passing row uses stock + need up for
           the rows after it, a failing row uses nothing; a row is never cut.
"""
from __future__ import annotations

from app.services import manual_pend_check as mpc


def _ref(**kw):
    ref = {
        "products": {"A1": {"maj_cat": "M_JEANS", "gen_art": "G1", "clr": "BLU"},
                     "A2": {"maj_cat": "M_JEANS", "gen_art": "G2", "clr": "RED"},
                     "A3": {"maj_cat": "M_JEANS", "gen_art": "G3", "clr": "GRN"},
                     "A4": {"maj_cat": "M_JEANS", "gen_art": "G4", "clr": "YLW"},
                     "B1": {"maj_cat": "L_TOPS", "gen_art": "G9", "clr": "BLK"}},
        "stores": {"V001", "V002", "V003"},
        "stock": {("DH24", "A1", "FRESH"): {"free": 10, "stk": 30, "pend": 15, "hold": 5},
                  ("DH24", "A1", "GRT"): {"free": 4, "stk": 4, "pend": 0, "hold": 0},
                  ("DH24", "A2", "FRESH"): {"free": 50, "stk": 50, "pend": 0, "hold": 0},
                  ("DH24", "B1", "FRESH"): {"free": 50, "stk": 50, "pend": 0, "hold": 0},
                  ("DH24", "A3", "FRESH"): {"free": 50, "stk": 50, "pend": 0, "hold": 0},
                  ("DH24", "A4", "FRESH"): {"free": 50, "stk": 50, "pend": 0, "hold": 0}},
        # MBQ 20, stock incl. pending 12 → need 8 at 100 %
        "grid": {("V001", "M_JEANS"): {"mbq": 20, "stk_ttl": 12, "pend_alc": 2},
                 ("V002", "M_JEANS"): {"mbq": 20, "stk_ttl": 25, "pend_alc": 0},
                 ("V001", "L_TOPS"): {"mbq": 0, "stk_ttl": 0, "pend_alc": 0},
                 ("V003", "M_JEANS"): {"mbq": 20, "stk_ttl": 0, "pend_alc": 0}},      # need 20
        "growth_pct": 100.0, "growth_source": "test",
        "grid_ready": True, "msa_ready": True, "msa_typed": True,
    }
    ref.update(kw)
    return ref


def _row(qty, art="A1", st="V001", src="DH24", **kw):
    return {"src_rdc": src, "st_cd": st, "article_number": art, "alloc_qty": qty, **kw}


def _run(rows, ref=None, default=None):
    return mpc.evaluate(mpc.normalize(rows, default), ref or _ref())


def test_row_within_stock_and_need_passes_with_figures():
    r = _run([_row(5)])
    ln = r["lines"][0]
    assert ln["status"] == "OK" and ln["errors"] == []
    assert (ln["stock_before"], ln["stock_after"]) == (10, 5)
    assert (ln["mbq"], ln["mbq_grown"], ln["stk_ttl"], ln["need"], ln["need_before"], ln["need_after"]) == \
           (20, 20, 12, 8, 8, 3)
    assert ln["maj_cat"] == "M_JEANS" and ln["gen_art_number"] == "G1" and ln["clr"] == "BLU"
    assert r["ok_rows"] == 1 and r["error_rows"] == 0 and r["ok_qty"] == 5


def test_need_exceeded_is_refused_not_cut():
    ln = _run([_row(9)])["lines"][0]
    assert ln["status"] == "ERROR" and ln["errors"] == ["NEED_SHORT"]
    assert "need left 8" in ln["error_text"] and "asked 9" in ln["error_text"]
    assert ln["stock_after"] is None and ln["need_after"] is None


def test_growth_raises_the_need():
    # 20 × 150 % = 30 − 12 = 18
    ln = _run([_row(9)], _ref(growth_pct=150.0))["lines"][0]
    assert ln["status"] == "OK" and ln["mbq_grown"] == 30 and ln["need"] == 18


def test_growth_rounds_half_up_like_sql():
    # 15 × 110 % = 16.5 → 17 (SQL ROUND), Python round() would give 16
    ref = _ref(growth_pct=110.0)
    ref["grid"][("V001", "M_JEANS")] = {"mbq": 15, "stk_ttl": 0, "pend_alc": 0}
    ln = _run([_row(1)], ref)["lines"][0]
    assert ln["mbq_grown"] == 17 and ln["need"] == 17


def test_stock_short_and_no_stock():
    r = _run([_row(11, st="V001")], _ref(growth_pct=200.0))     # need 28, stock 10
    assert r["lines"][0]["errors"] == ["STOCK_SHORT"]
    assert "Only 10 FRESH free at DH24" in r["lines"][0]["error_text"]
    ln = _run([_row(1, src="DW01")])["lines"][0]                # no MSA row at all
    assert ln["errors"] == ["NO_STOCK"] and ln["stock_free"] == 0


def test_type_picks_the_typed_msa_row_and_blank_is_fresh():
    # FRESH free 10, GRT free 4 — GRT rows are not stock-checked (2026-11-23), only the need (8)
    assert _run([_row(11, alloc_type="FRESH")], _ref(growth_pct=200.0))["lines"][0]["errors"] == ["STOCK_SHORT"]
    assert _run([_row(6)])["lines"][0]["status"] == "OK"                                # blank → FRESH 10
    ln = _run([_row(6, alloc_type="GRT")])["lines"][0]                                  # GRT free 4, asked 6
    assert ln["status"] == "OK" and ln["stock_free"] == 4 and ln["stock_checked"] is False
    assert ln["stock_after"] is None and "GRT: stock not checked" in ln["note"]
    assert _run([_row(6)], default="GRT")["lines"][0]["status"] == "OK"                 # page default GRT


def test_grt_rows_skip_stock_but_keep_the_need_check():
    ref = _ref()
    ref["stock"].pop(("DH24", "A1", "GRT"))                                             # no GRT stock in MSA at all
    r = _run([_row(5, alloc_type="GRT"), _row(5, alloc_type="GRT", src="DW01"), _row(9, alloc_type="GRT", st="V002")], ref)
    ln = r["lines"]
    assert ln[0]["status"] == "OK"                                                      # need 8 → 3
    assert ln[1]["errors"] == ["NEED_SHORT"] and "MSA" not in ln[1]["error_text"]       # need left 3, no stock error
    assert ln[1]["result"] == "REVISE" and ln[1]["suggested_qty"] == 3                  # capped by the need alone
    assert ln[1]["fit_stock_left"] is None and "GRT: stock not checked" in ln[1]["suggest_text"]
    assert ln[2]["errors"] == ["NO_NEED"]
    # MSA empty: FRESH rows can't be checked, GRT rows still can
    r2 = _run([_row(1), _row(1, alloc_type="GRT")], _ref(msa_ready=False))
    assert r2["lines"][0]["errors"] == ["MSA_NOT_READY"] and r2["lines"][1]["status"] == "OK"


def test_duplicate_rows_are_refused_every_copy():
    rows = [_row(2), _row(3, src="dh24", st="v001"),                                    # same key, other case
            _row(1, alloc_type="GRT"),                                                  # other type → not a copy
            _row(1, st="V002"),                                                         # other store → not a copy
            _row(2, alloc_type="FRESH"), _row(1, art="A2")]                             # FRESH = blank → 3rd copy
    r = _run(rows)
    ln = r["lines"]
    assert [x["status"] for x in ln] == ["ERROR", "ERROR", "OK", "ERROR", "ERROR", "OK"]
    assert ln[0]["errors"] == ["DUPLICATE"] and ln[0]["dup_rows"] == [2, 5]
    assert "same SRC_RDC + store + article + type as row 2, 5" in ln[0]["error_text"]
    assert ln[3]["errors"] == ["NO_NEED"]                                               # V002 needs nothing — not a dup
    # a duplicate is a data error: no suggestion, never approvable, and it uses no stock / need
    assert ln[1]["result"] == "ERROR" and ln[1]["suggested_qty"] is None and ln[1]["can_approve"] is False
    assert ln[5]["need_before"] == 8 - 1                                                # only the GRT row used need
    assert r["by_error"][0]["code"] == "DUPLICATE" and r["by_error"][0]["rows"] == 3
    assert r["fix_rows"] == 3 and r["approve_rows"] == 1                                # the NO_NEED row may be approved
    # incomplete rows are not duplicates of each other
    assert _run([_row(1, st=""), _row(1, st="")])["lines"][0]["errors"] == ["NO_STORE"]


def test_rows_use_up_stock_and_need_in_order_failed_rows_use_nothing():
    rows = [_row(5),                 # OK  V001 need 8→3, DH24 A1 stock 10→5
            _row(4, art="A2"),       # V001 need left 3 → refused
            _row(3, st="V003"),      # OK  V003 need 20, A1 stock 5→2 (stock shared by stores)
            _row(3, art="A3"),       # OK  V001 need 3→0
            _row(1, art="A4"),       # V001 need 0 left after earlier rows → NEED_SHORT
            _row(2, st="V002")]      # V002 stock 25 ≥ MBQ 20 → needs nothing
    r = _run(rows)
    assert [ln["status"] for ln in r["lines"]] == ["OK", "ERROR", "OK", "OK", "ERROR", "ERROR"]
    assert r["lines"][1]["errors"] == ["NEED_SHORT"] and r["lines"][1]["need_before"] == 3
    assert r["lines"][2]["stock_before"] == 5 and r["lines"][2]["stock_after"] == 2
    assert r["lines"][4]["errors"] == ["NEED_SHORT"] and "after earlier rows" in r["lines"][4]["error_text"]
    assert r["lines"][5]["errors"] == ["NO_NEED"]
    assert (r["ok_rows"], r["error_rows"], r["ok_qty"], r["error_qty"]) == (3, 3, 11, 7)


def test_stock_is_shared_across_stores_need_is_per_store():
    ref = _ref(growth_pct=300.0)   # V001 need 48, V002 need 35
    r = _run([_row(8, st="V001"), _row(3, st="V002")], ref)
    assert r["lines"][0]["status"] == "OK"
    assert r["lines"][1]["errors"] == ["STOCK_SHORT"] and r["lines"][1]["stock_before"] == 2


def test_incomplete_and_unknown_rows():
    rows = [{"src_rdc": "", "st_cd": "", "article_number": "", "alloc_qty": ""},
            _row("2.5"), _row("-1", art="A2"), _row("abc", art="A3"), _row(1, art="A4", alloc_type="XX"),
            _row(1, st="V999"), _row(1, art="ZZ")]
    r = _run(rows)
    errs = [ln["errors"] for ln in r["lines"]]
    assert errs[0] == ["NO_SRC_RDC", "NO_STORE", "NO_ARTICLE", "BAD_QTY"]
    assert errs[1] == ["BAD_QTY"] and errs[2] == ["BAD_QTY"] and errs[3] == ["BAD_QTY"]
    assert errs[4] == ["BAD_TYPE"]
    assert errs[5] == ["STORE_UNKNOWN"]
    assert errs[6] == ["ART_UNKNOWN", "NO_STOCK"]
    assert {e["code"] for e in r["by_error"]} >= {"NO_SRC_RDC", "BAD_QTY", "STORE_UNKNOWN", "ART_UNKNOWN"}


def test_no_mbq_and_grid_or_msa_not_ready():
    assert _run([_row(1, art="B1")])["lines"][0]["errors"] == ["NO_MBQ"]      # MBQ 0
    assert _run([_row(1, art="B1", st="V002")])["lines"][0]["errors"] == ["NO_MBQ"]  # no grid row
    assert _run([_row(1)], _ref(grid_ready=False))["lines"][0]["errors"] == ["GRID_NOT_READY"]
    assert _run([_row(1)], _ref(msa_ready=False))["lines"][0]["errors"] == ["MSA_NOT_READY"]


def test_maj_cat_from_product_master_with_note():
    ln = _run([_row(1, maj_cat="WRONG", gen_art_number="G7")])["lines"][0]
    assert ln["status"] == "OK" and ln["maj_cat"] == "M_JEANS" and ln["maj_cat_in"] == "WRONG"
    assert "MAJ_CAT WRONG → M_JEANS" in ln["note"] and "GEN_ART G7 → G1" in ln["note"]
    assert _run([_row(1)])["lines"][0]["note"] == "MAJ_CAT filled from the product master"
    assert _run([_row(1, maj_cat="m_jeans")])["lines"][0]["note"] == ""


def test_excel_article_and_row_numbers():
    lines = mpc.normalize([{"src_rdc": "DH24", "st_cd": "V001", "article_number": 1110112278002.0,
                            "alloc_qty": 3.0, "row": 7},
                           {"src_rdc": "DH24", "st_cd": "V001", "article_number": "1110112278002.0",
                            "alloc_qty": "1,000"}])
    assert lines[0]["article_number"] == "1110112278002" and lines[0]["row"] == 7
    assert lines[1]["article_number"] == "1110112278002" and lines[1]["row"] == 2
    assert lines[1]["alloc_qty"] == 1000


def test_round0_matches_sql_round():
    assert [mpc.round0(x) for x in (0.5, 1.5, 2.5, 16.5, -0.5, 2.4)] == [1, 2, 3, 17, -1, 2]


# ── suggested qty (2026-11-19): what still fits after every OK row ───────────
def test_later_ok_rows_keep_their_qty_so_nothing_fits():
    # need 8: rows 1 (5) and 3 (3) are OK and take all of it — row 2 gets nothing even though
    # it comes before row 3 (OK rows are never cut for a failed row)
    r = _run([_row(5), _row(4, art="A2"), _row(3, art="A3"), _row(1, art="A4"), _row(2, st="V002")])
    assert [ln["result"] for ln in r["lines"]] == ["OK", "ERROR", "OK", "ERROR", "ERROR"]
    assert [ln["suggested_qty"] for ln in r["lines"]] == [5, 0, 3, 0, 0]
    assert r["lines"][1]["fit_need_left"] == 0 and "Nothing fits" in r["lines"][1]["suggest_text"]
    assert (r["revise_rows"], r["fail_rows"]) == (0, 3)


def test_need_short_row_gets_what_is_left_after_ok_rows():
    # need 8: 5 OK → 3 left; 6 refused; 2 OK → 1 left for the refused row
    r = _run([_row(5), _row(6, art="A2"), _row(2, art="A3")])
    ln = r["lines"][1]
    assert ln["status"] == "ERROR" and ln["result"] == "REVISE" and ln["suggested_qty"] == 1
    assert ln["fit_need_left"] == 1 and "capped by the MAJ_CAT need left" in ln["suggest_text"]
    assert (r["revise_rows"], r["revise_qty_asked"], r["revise_qty"], r["fail_rows"]) == (1, 6, 1, 0)


def test_stock_short_row_capped_by_stock():
    r = _run([_row(8), _row(5, st="V003")], _ref(growth_pct=300.0))   # V003 need 60, A1 stock 10 − 8
    ln = r["lines"][1]
    assert ln["errors"] == ["STOCK_SHORT"] and ln["result"] == "REVISE" and ln["suggested_qty"] == 2
    assert "capped by the free stock left" in ln["suggest_text"]


def test_suggestions_share_the_leftover_in_list_order():
    # need 8, both refused (10 and 9 are each above 8): the first gets all 8, the second 0
    r = _run([_row(10), _row(9, art="A2")])
    assert [(ln["result"], ln["suggested_qty"]) for ln in r["lines"]] == [("REVISE", 8), ("ERROR", 0)]


def test_fractional_free_stock_rounds_down():
    ref = _ref(growth_pct=300.0)
    ref["stock"][("DH24", "A1", "FRESH")]["free"] = 2.6
    ln = _run([_row(5)], ref)["lines"][0]
    assert ln["result"] == "REVISE" and ln["suggested_qty"] == 2


def test_data_errors_get_no_suggestion():
    r = _run([_row(1, st="V999"), _row(1, art="B1"), _row("abc"), _row(1, art="ZZ")])
    assert [ln["result"] for ln in r["lines"]] == ["ERROR"] * 4
    assert [ln["suggested_qty"] for ln in r["lines"]] == [None] * 4
    assert all("fix the row first" in ln["suggest_text"] for ln in r["lines"])


def test_list_with_suggestions_put_in_passes_the_check():
    import random
    rnd = random.Random(7)
    ref = _ref(growth_pct=150.0)
    for _ in range(200):
        rows = [_row(rnd.randint(1, 12), art=rnd.choice(["A1", "A2", "B1", "ZZ"]),
                     st=rnd.choice(["V001", "V002"]), alloc_type=rnd.choice(["", "GRT"]))
                for _ in range(rnd.randint(1, 12))]
        r1 = _run(rows, ref)
        keep = []
        for row, ln in zip(rows, r1["lines"]):
            if ln["result"] == "OK":
                keep.append((row, "OK"))
            elif ln["result"] == "REVISE":
                keep.append(({**row, "alloc_qty": ln["suggested_qty"]}, "REVISE"))
        r2 = _run([k[0] for k in keep], ref)
        assert all(ln["status"] == "OK" for ln in r2["lines"]), (rows, r1, r2)
        assert r2["ok_qty"] == r1["ok_qty"] + r1["revise_qty"]


def test_reply_lists_every_suggestion_even_when_lines_are_capped():
    r = _run([_row(10), _row(5, art="A2"), _row(9, st="V002")])
    rep = mpc.for_reply(r, ok_cap=0, err_cap=0)
    # row 2 (5) is OK and keeps its qty → row 1 gets the 3 left
    assert rep["lines"] == [] and rep["suggested"] == [[1, 3]]


def test_stock_and_need_errors_can_be_approved_data_errors_cannot():
    # approve without correction (2026-11-20): only rows refused by the stock / MAJ_CAT need check
    r = _run([_row(9), _row(5, src="DW01"), _row(1, st="V999"), _row(1, art="B1"), _row("abc", art="A3"),
              _row(3, art="A2")])
    ln = r["lines"]
    assert [x["errors"] for x in ln[:5]] == [["NEED_SHORT"], ["NO_STOCK"], ["STORE_UNKNOWN"], ["NO_MBQ"], ["BAD_QTY"]]
    assert [x["can_approve"] for x in ln] == [True, True, False, True, False, False]   # an OK row needs no approval
    assert (r["approve_rows"], r["approve_qty"], r["fix_rows"], r["fix_qty"]) == (3, 15, 2, 1)
    assert mpc.approve_note(["NEED_SHORT", "STOCK_SHORT"]) == "STOCK SHORT, NEED SHORT"
    assert mpc.can_approve([]) is False and mpc.can_approve(["NO_STOCK", "ART_UNKNOWN"]) is False
    # every approvable row number comes back even when the shown lines are capped
    assert mpc.for_reply(r, ok_cap=0, err_cap=0)["approve_row_numbers"] == [1, 2, 4]
