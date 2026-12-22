"""
BDC Hold (2026-11-23) on a REAL SQL Server — app.services.bdc_hold_service:

  - STORE = ALL holds a MAJ_CAT / division for every store (Generate BDC leaves it out);
  - a rule holds only inside its period: UPCOMING (from > today) and EXPIRED (to < today)
    do not hold; blank = permanent; a period already over is refused;
  - add / edit / delete are logged (history) with the old and new period;
  - unknown stores are refused, unknown MAJ_CATs only warned;
  - rules() shows what each rule covers and holds; gap_lines() lists the open pending
    held now vs already in an open BDC;
  - Generate BDC's per-run MAJ_CAT leave-out.

Opt-in like tests/test_bdc_generate_sqlserver.py (same fixture, ARS_TEST_MSSQL).
"""
from __future__ import annotations

import datetime as dt

import pytest

from app.services import bdc_generate_service as B
from app.services import bdc_hold_service as H
from tests.test_bdc_generate_sqlserver import DSN, _q, _rewrite_sql, eng  # noqa: F401  (fixture)

pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


def _setup(keep):
    from sqlalchemy import text
    for d in ("CREATE TABLE ARS_HOLD_ARTICLE_BDC (GEN_ART_NUMBER VARCHAR(255) NOT NULL, CLR VARCHAR(255) NOT NULL)",
              "CREATE TABLE ARS_DIVISION_DELETE_BDC (STORE VARCHAR(255) NOT NULL, DIV VARCHAR(255) NULL)",
              "CREATE TABLE ARS_MSA_GEN_ART (MAJ_CAT NVARCHAR(200), DIV NVARCHAR(50), GEN_ART_NUMBER NVARCHAR(40))",
              "INSERT INTO ARS_MSA_GEN_ART VALUES ('M_JEANS','MENS','G1'), ('L_TOPS','KIDS','G2'), ('HELD_MC','HOME','G3')"):
        keep.execute(text(_rewrite_sql(d)))


def _units(e, stores, **kw):
    with e.connect() as c:
        return B.preview(c, "FRESH", stores, **kw)["totals"]


def test_all_store_rule_period_and_history(eng):
    e, keep = eng
    _setup(keep)
    base = _units(e, ["V001", "V004"])
    assert base["units"] == 13 and base["held_units"] == 7          # V004 HELD_MC (fixture rule)

    tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    with e.connect() as c:
        res = H.add_rules(c, "store_majcat", stores="ALL", values="M_JEANS", valid_from=tomorrow, user="t",
                          note="festival")
    assert res["added"] == 1 and res["unknown_values"] == []
    assert _units(e, ["V001", "V004"])["units"] == 13                 # UPCOMING: holds nothing yet
    with e.connect() as c:
        r = {(x["k1"], x["k2"]): x for x in H.rules(c, "STORE_MAJCAT")}
        assert r[("ALL", "M_JEANS")]["status"] == "UPCOMING" and r[("ALL", "M_JEANS")]["st_nm"] == "every store"
        # covers every store and both types: FRESH 7 + 4 (V001) + 6 (V002), GRT 7 + 3 (V001)
        x = r[("ALL", "M_JEANS")]
        assert (x["units"], x["fresh_units"], x["grt_units"], x["stores"]) == (27, 17, 10, 2)
        assert x["held_units"] == 0                                    # not ACTIVE yet
        H.edit_rules(c, "STORE_MAJCAT", [["ALL", "M_JEANS"]], valid_from=None, valid_to=None, user="t")
    after = _units(e, ["V001", "V004"])                               # now ACTIVE, permanent
    assert after["units"] == 2 and after["held_units"] == 7 + 11
    res = B.generate(e, alloc_type="FRESH", file_date="2026-11-29", stores=["V001", "V004"], username="t")
    assert res["row_count"] == 1 and res["total_qty"] == 2          # only V004's L_TOPS goes

    with e.connect() as c:
        with pytest.raises(H.HoldError):                              # a period already over
            H.edit_rules(c, "STORE_MAJCAT", [["ALL", "M_JEANS"]], valid_to="2020-01-01")
        with pytest.raises(H.HoldError):                              # to before from
            H.add_rules(c, "STORE_MAJCAT", stores="V001", values="L_TOPS", valid_from=tomorrow,
                        valid_to=dt.date.today().isoformat())
        with pytest.raises(H.HoldError):                              # unknown store
            H.add_rules(c, "STORE_MAJCAT", stores="ZZ99", values="L_TOPS")
        w = H.add_rules(c, "STORE_MAJCAT", stores="V001, V004", values="NEW_MC")
        assert w["added"] == 2 and w["unknown_values"] == ["NEW_MC"]   # warned, still added
        again = H.add_rules(c, "STORE_MAJCAT", stores="V001", values="NEW_MC")
        assert again["added"] == 0 and again["already"] == 1
    # EXPIRED (to yesterday, set directly) no longer holds
    keep.execute(__import__("sqlalchemy").text(_rewrite_sql(
        "UPDATE ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC SET VALID_TO = DATEADD(DAY, -1, CAST(SYSDATETIME() AS DATE)) "
        "WHERE STORE = 'V004' AND MAJ_CAT = 'HELD_MC'")))
    with e.connect() as c:
        s = H.summary(c)["tables"]["STORE_MAJCAT"]
        assert (s["expired"], s["all_store_rules"]) == (1, 1)
        assert H.gap_lines(c, "STORE_MAJCAT", "V004", "HELD_MC") == []   # an expired rule holds nothing
        H.delete_rules(c, "STORE_MAJCAT", [["ALL", "M_JEANS"], ["V001", "NEW_MC"]], user="t", note="done")
        hist = H.history(c)
    acts = [(h["action"], h["k1"], h["k2"]) for h in hist]
    assert ("ADD", "ALL", "M_JEANS") in acts and ("EDIT", "ALL", "M_JEANS") in acts
    assert ("DELETE", "ALL", "M_JEANS") in acts and ("DELETE", "V001", "NEW_MC") in acts
    edit = next(h for h in hist if h["action"] == "EDIT")
    assert edit["old_from"] == tomorrow and edit["valid_from"] is None and edit["changed_by"] == "t"
    add = next(h for h in hist if h["action"] == "ADD" and h["k2"] == "M_JEANS")
    assert add["note"] == "festival"


def test_division_and_article_rules_and_gap(eng):
    e, keep = eng
    _setup(keep)
    with e.connect() as c:
        H.add_rules(c, "DIV_DELETE", stores="ALL", values="KIDS", user="t")      # L_TOPS = KIDS
        r = H.add_rules(c, "ARTICLE_HOLD", articles="G1 red\n", user="t")
        assert r["added"] == 1
        with pytest.raises(H.HoldError):
            H.add_rules(c, "ARTICLE_HOLD", articles="G1")                         # no CLR
    keep.execute(__import__("sqlalchemy").text(_rewrite_sql(
        "UPDATE ARS_PEND_ALC SET GEN_ART_NUMBER = 'G1', CLR = 'RED' WHERE ST_CD = 'V001' AND ARTICLE_NUMBER = '0001110002'")))
    keep.execute(__import__("sqlalchemy").text(_rewrite_sql(
        """INSERT INTO ARS_BDC_HISTORY (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY)
           VALUES ('2627-DH24-007', 'DH24', 'DH24', 'V004', '0001110003', 7)""")))
    with e.connect() as c:
        held = B.held_by_store(c, "FRESH", ["V001", "V004"])
        assert [h["rule"] for h in held["V001"]] == ["ARTICLE_HOLD"] and held["V001"][0]["keys"] == ["G1 / RED"]
        assert [(h["rule"], h["keys"]) for h in held["V004"]] == [("DIV_DELETE", ["KIDS"])]
        gap = H.gap_lines(c)
        by = {(g["st_cd"], g["article_number"]): g for g in gap}
        assert by[("V004", "0001110003")]["status"] == "IN OPEN BDC"
        assert by[("V004", "0001110003")]["open_bdc_no"] == "2627-DH24-007"
        assert by[("V004", "0001110004")]["status"] == "HELD NOW" and by[("V004", "0001110004")]["rule"] == "division delete"
        assert by[("V001", "0001110002")]["rules"] == "article hold"
        assert all(g["status"] == "HELD NOW" for g in H.gap_lines(c, include_open_bdc=False))
        one = H.gap_lines(c, "DIV_DELETE", "ALL", "KIDS")
        assert [(g["st_cd"], g["article_number"]) for g in one] == [("V004", "0001110004")]
        rr = {(x["k1"], x["k2"]): x for x in H.rules(c, "ARTICLE_HOLD")}
        assert rr[("G1", "RED")]["units"] == 4 and rr[("G1", "RED")]["held_units"] == 4


def test_reads_before_bdc_hold_wrote_the_tables(eng):
    """Tables without the period columns (as on prod before the first add): every read
    works and every rule counts as ACTIVE / permanent."""
    e, keep = eng
    _setup(keep)
    with e.connect() as c:
        assert not B.has_period(c, "ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC")
        r = H.rules(c, "STORE_MAJCAT")
        assert [(x["k1"], x["k2"], x["status"], x["valid_to"], x["held_units"]) for x in r] == [
            ("V004", "HELD_MC", "ACTIVE", None, 7.0)]
        assert H.rules(c, "DIV_DELETE") == [] and H.rules(c, "ARTICLE_HOLD") == []
        s = H.summary(c)
        assert s["tables"]["STORE_MAJCAT"]["active"] == 1 and s["held_units"] == 7
        assert H.history(c) == []
        assert len(H.gap_lines(c)) == 1


def test_value_list_for_the_add_form(eng):
    """The add form's MAJ_CAT / division choices carry the open pending each has now;
    a value ARS knows with no open pending is listed with 0 (nothing to hold today)."""
    e, keep = eng
    _setup(keep)
    keep.execute(__import__("sqlalchemy").text(_rewrite_sql(
        "INSERT INTO ARS_MSA_GEN_ART VALUES ('NO_PEND_MC','SPARE','G9')")))
    with e.connect() as c:
        v = {x["value"]: x for x in H.values(c, "STORE_MAJCAT")}
        cover = {(x["k1"], x["k2"]): x for x in H.rules(c, "STORE_MAJCAT")}
        assert (v["HELD_MC"]["units"], v["HELD_MC"]["stores"], v["HELD_MC"]["lines"]) == (
            cover[("V004", "HELD_MC")]["units"], 1, cover[("V004", "HELD_MC")]["lines"])   # lines = store × article, as rules()
        assert v["M_JEANS"]["units"] == 27 and v["M_JEANS"]["stores"] == 2      # = ALL × M_JEANS coverage
        assert (v["NO_PEND_MC"]["lines"], v["NO_PEND_MC"]["units"]) == (0, 0)
        d = {x["value"]: x for x in H.values(c, "DIV_DELETE")}
        assert d["MENS"]["units"] == v["M_JEANS"]["units"] and d["HOME"]["units"] == v["HELD_MC"]["units"]
        assert d["SPARE"]["lines"] == 0
        assert H.values(c, "ARTICLE_HOLD") == []


def test_leave_out_maj_cat_this_run(eng):
    e, keep = eng
    full = _units(e, ["V001", "V004"])["units"]
    out = _units(e, ["V001", "V004"], maj_cat={"in": [], "out": ["M_JEANS"]})["units"]
    assert (full, out) == (13, 2)
    res = B.generate(e, alloc_type="FRESH", file_date="2026-11-29", stores=["V001", "V004"],
                     maj_cat={"out": ["M_JEANS"]}, username="t")
    assert res["row_count"] == 1 and res["total_qty"] == 2


def test_upload_check_and_apply(eng):
    """Upload (2026-11-24): every row checked first (ADD / ALREADY THERE / UPDATE PERIOD /
    NO CHANGE / ERROR with why), the check writes nothing, the save adds only the good rows in
    one go, logged as UPLOAD · <file>; rules already there take the file's period only when asked."""
    e, keep = eng
    _setup(keep)
    today = dt.date.today()
    tomorrow, yesterday = (today + dt.timedelta(days=1)).isoformat(), (today - dt.timedelta(days=1)).isoformat()
    rows = [
        {"row": 2, "k1": "all", "k2": " m_jeans ", "note": "festival"},          # ADD, the window's period
        {"row": 3, "k1": "V001", "k2": "L_TOPS", "valid_from": tomorrow},       # ADD, its own period
        {"row": 4, "k1": "V004", "k2": "HELD_MC"},                               # already a rule
        {"row": 5, "k1": "ZZ99", "k2": "L_TOPS"},                                # store not in master
        {"row": 6, "k1": "v001", "k2": "l_tops"},                                # same rule as row 3
        {"row": 7, "k1": "V002", "k2": "M_JEANS", "valid_to": "2020-01-01"},     # already over
        {"row": 8, "k1": "V001", "k2": "NEW_MC", "valid_from": "31-12-2026"},    # not a date (page sends ISO)
        {"row": 9, "k1": "V002", "k2": ""},                                       # blank MAJ_CAT
        {"row": 10, "k1": "V002", "k2": "NEW_MC"},                                # ADD, unknown MAJ_CAT warned
    ]
    with e.connect() as c:
        plan = H.check_upload(c, "STORE_MAJCAT", rows)
        by = {x["row"]: x for x in plan["rows"]}
        assert plan["counts"] == {"ADD": 3, "UPDATE PERIOD": 0, "ALREADY THERE": 1, "NO CHANGE": 0, "ERROR": 5}
        a = by[2]
        assert (a["k1"], a["k2"], a["st_nm"], a["valid_from"], a["valid_to"]) == ("ALL", "M_JEANS", "every store", None, None)
        assert (a["units"], a["lines"], a["stores"]) == (27, 4, 2)               # = the ALL × M_JEANS coverage
        assert (by[3]["valid_from"], by[3]["valid_to"], by[3]["units"]) == (tomorrow, None, 0)
        assert "no open pending" in by[3]["warn"]
        assert by[4]["is_rule"] and by[4]["outcome"] == "ALREADY THERE"
        assert "not in the store master" in by[5]["why"] and by[6]["why"] == "the same rule as row 3"
        assert "already over" in by[7]["why"] and "not a date" in by[8]["why"] and "MAJ_CAT is blank" in by[9]["why"]
        assert by[10]["outcome"] == "ADD" and "check the spelling" in by[10]["warn"]
        assert [(x["k1"], x["k2"]) for x in H.rules(c, "STORE_MAJCAT")] == [("V004", "HELD_MC")]   # check wrote nothing
        # the open pending a rule would cover, before it exists
        prev = H.gap_lines(c, "STORE_MAJCAT", "ALL", "L_TOPS", any_pending=True)
        assert [(g["st_cd"], g["article_number"], g["status"]) for g in prev] == [("V004", "0001110004", "PENDING")]
        assert H.gap_lines(c, "STORE_MAJCAT", "ALL", "L_TOPS") == []

        res = H.apply_upload(c, "STORE_MAJCAT", rows, user="t", note="bulk", file_name="holds.xlsx")
        assert (res["added"], res["updated"], res["errors"], res["already"]) == (3, 0, 5, 1)
        r = {(x["k1"], x["k2"]): x for x in H.rules(c, "STORE_MAJCAT")}
        assert r[("ALL", "M_JEANS")]["note"] == "festival" and r[("V002", "NEW_MC")]["note"] == "bulk"
        assert r[("V001", "L_TOPS")]["status"] == "UPCOMING"
        adds = [h for h in H.history(c) if h["action"] == "ADD"]
        assert len(adds) == 3 and {h["source"] for h in adds} == {"UPLOAD · holds.xlsx"}
    assert _units(e, ["V001", "V004"])["units"] == 2                             # ALL × M_JEANS holds V001

    again = [{"row": 2, "k1": "ALL", "k2": "M_JEANS", "valid_from": tomorrow}, {"row": 3, "k1": "V004", "k2": "HELD_MC"}]
    with e.connect() as c:
        assert H.check_upload(c, "STORE_MAJCAT", again)["counts"]["ALREADY THERE"] == 2
        with pytest.raises(H.HoldError):                                          # nothing to save
            H.apply_upload(c, "STORE_MAJCAT", again, user="t")
        p2 = H.check_upload(c, "STORE_MAJCAT", again, update_existing=True)["rows"]
        assert [x["outcome"] for x in p2] == ["UPDATE PERIOD", "NO CHANGE"]       # V004: same (permanent) period
        assert (p2[0]["now_from"], p2[0]["valid_from"]) == (None, tomorrow)
        res = H.apply_upload(c, "STORE_MAJCAT", again, update_existing=True, user="t", file_name="p.csv")
        assert (res["added"], res["updated"], res["unchanged"]) == (0, 1, 1)
        edit = next(h for h in H.history(c) if h["action"] == "EDIT")
        assert (edit["k1"], edit["old_from"], edit["valid_from"], edit["source"]) == ("ALL", None, tomorrow, "UPLOAD · p.csv")
        page = [h for h in H.history(c) if h["source"] == "PAGE"]
        assert page == []                                                         # nothing was done on the page
    assert _units(e, ["V001", "V004"])["units"] == 13                            # UPCOMING again: V001 goes
    # an EXPIRED rule sent back with its own period is NO CHANGE, not 'already over'
    keep.execute(__import__("sqlalchemy").text(_rewrite_sql(
        f"UPDATE ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC SET VALID_TO = '{yesterday}' WHERE STORE = 'V004'")))
    with e.connect() as c:
        x = H.check_upload(c, "STORE_MAJCAT", [{"k1": "V004", "k2": "HELD_MC", "valid_to": yesterday}],
                           update_existing=True)["rows"][0]
        assert (x["row"], x["outcome"]) == (2, "NO CHANGE")
        art = H.check_upload(c, "ARTICLE_HOLD", [{"k1": 1130141797.0, "k2": "red"}])["rows"][0]
        assert (art["k1"], art["k2"], art["outcome"]) == ("1130141797", "RED", "ADD") and "GEN_ART" in art["warn"]


def test_separate_bdc_list_on_the_hold_page(eng):
    """Separate BDC (2026-11-26) is kept like a store x MAJ_CAT rule (ALL = every store), but it
    holds nothing: the rules count what goes in the separate BDC, the gap report is untouched."""
    e, keep = eng
    _setup(keep)
    from tests.test_bdc_generate_sqlserver import _add_sep_pending
    _add_sep_pending(keep)
    with e.connect() as c:
        r = {(x["k1"], x["k2"]): x for x in H.rules(c, "SEPARATE_BDC")}      # the table is made here
        assert len(r) == len(B.SEPARATE_SEED) and r[("ALL", "HAND WASH")]["held_units"] == 11
        assert r[("ALL", "HAND WASH")]["stores"] == 2 and r[("ALL", "CLN_DISH_WASH")]["grt_units"] == 4
        s = H.summary(c)
        assert s["tables"]["SEPARATE_BDC"]["rules"] == 8 and s["tables"]["SEPARATE_BDC"]["all_store_rules"] == 8
        assert (s["separate_units"], s["separate_stores"], s["separate_grt_units"]) == (18, 2, 4)
        assert s["held_units"] == 7                         # holds only — the separate list holds nothing
        assert all(x["maj_cat"] != "HAND WASH" for x in H.gap_lines(c))
        assert "HAND WASH" in {x["value"] for x in H.values(c, "SEPARATE_BDC")}
        res = H.add_rules(c, "SEPARATE_BDC", stores="V001", values=["CLN_BTHRM_CLNR"], user="t", note="bathroom cleaner")
        assert res["added"] == 1
        plan = H.check_upload(c, "SEPARATE_BDC", [{"row": 2, "k1": "all", "k2": "hand wash"},
                                                 {"row": 3, "k1": "V001", "k2": "L_TOPS"}])
        assert [x["outcome"] for x in plan["rows"]] == ["ALREADY THERE", "ADD"]
        assert plan["rows"][1]["warn"].startswith("no open pending now — it goes in the separate BDC")
        g = H.gap_lines(c, "SEPARATE_BDC", "ALL", "HAND WASH", any_pending=True)
        assert {x["st_cd"] for x in g} == {"V001", "V004"} and {x["status"] for x in g} == {"PENDING"}
        h = H.history(c)
        assert (h[0]["kind"], h[0]["action"], h[0]["k2"], h[0]["label"]) == ("SEPARATE_BDC", "ADD", "CLN_BTHRM_CLNR", "separate BDC")
        H.delete_rules(c, "SEPARATE_BDC", [["ALL", "HAND WASH"]], user="t")
        pv = B.preview(c, "FRESH", ["V001", "V004"])
        assert pv["totals"]["sep_units"] == 3               # only FACE WASH (DW01) left separate
