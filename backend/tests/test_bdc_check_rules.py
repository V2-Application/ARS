"""BDC Check rules (bdc_check_service.evaluate / summarize / fix_lists / excel) — no database, no SAP."""
import datetime as dt
import io

from openpyxl import load_workbook

from app.services import bdc_check_service as BC


def line(i, store, art, qty, bdc="2627-DH24-014", src="DH24", atype="FRESH", maj="M_TEES", day=dt.date(2026, 11, 30)):
    return {"id": i, "bdc_no": bdc, "src": src, "store": store, "art": BC.norm_art(art), "art_raw": art,
            "maj_cat": maj, "qty": float(qty), "atype": atype, "status": "OPEN", "bdc_date": day}


def masters(**kw):
    m = {
        "t001w": {"HK34": "1001", "HB06": "1002", "HX01": ""},
        "mara": {"1110000001": {"mstae": "", "raube": "91"}, "1110000002": {"mstae": "03", "raube": "91"},
                 "1110000003": {"mstae": "", "raube": ""}, "1110000004": {"mstae": "", "raube": "91"}},
        "mbew_v": {("1110000001", "DH24"): 120.0, ("1110000004", "DH24"): 0.0},
        "map_pc": {("1110000001", "DH24"): 120.0, ("1110000002", "DH24"): 50.0, ("1110000003", "DH24"): 50.0},
        "hub": {"HK34": {"hub": "HK34", "rdc": "DH24"}, "HB06": {"hub": "HB99", "rdc": "DW01"}},
        "stock": {("DH24", "1110000001"): 15.0, ("DH24", "1110000002"): 100.0, ("DH24", "1110000003"): 100.0},
        "stock_asof": "DH24 29-11-2026",
        "snap": {"DH24": dt.date(2026, 11, 29), "DW01": dt.date(2026, 11, 29)},
    }
    m.update(kw)
    return m


def marc_ok(lines, m):
    """Every (plant, article) extended the right way."""
    out = {}
    for x in lines:
        out[(x["src"], x["art"])] = {"lvorm": "", "mmsta": "", "lgfsb": "0001", "mtvfp": "KP"}
        out[(x["store"], x["art"])] = {"lvorm": "", "mmsta": "", "lgfsb": "0002", "mtvfp": "KP"}
        h = BC.hub_of(x["store"], m["hub"])
        if h:
            out[(h, x["art"])] = {"lvorm": "", "mmsta": "", "lgfsb": "0002", "mtvfp": "KP"}
    return out


def codes(issues, hist_id=None):
    return sorted(i["check_code"] for i in issues if hist_id is None or i["hist_id"] == hist_id)


def test_clean_line_has_no_issue():
    ls = [line(1, "HK34", "1110000001", 10)]
    m = masters()
    assert BC.evaluate(ls, m, marc_ok(ls, m)) == []


def test_article_and_store_master_errors():
    ls = [line(1, "HX01", "1110000002", 5), line(2, "ZZ99", "1110000009", 5), line(3, "HK34", "1110000003", 5)]
    m = masters()
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    assert "BUSINESS_PLACE" in codes(iss, 1) and "ARTICLE_BLOCKED" in codes(iss, 1)
    assert "STORE_NOT_FOUND" in codes(iss, 2) and "ARTICLE_NOT_EXIST" in codes(iss, 2)
    assert "STORAGE_COND" in codes(iss, 3)                       # warning only
    assert {i["level"] for i in iss if i["hist_id"] == 3} == {"WARNING"}


def test_map_zero_is_error_and_missing_is_warning():
    ls = [line(1, "HK34", "1110000004", 5), line(2, "HK34", "1110000009", 5)]
    m = masters(mara={**masters()["mara"], "1110000009": {"mstae": "", "raube": "91"}})
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    assert "MAP_ZERO" in codes(iss, 1)
    assert "MAP_MISSING" in codes(iss, 2)
    assert [i["level"] for i in iss if i["check_code"] == "MAP_ZERO"] == ["ERROR"]


def test_listing_rdc_hub_store_and_flags():
    ls = [line(1, "HB06", "1110000001", 5)]                       # HB06 goes through hub HB99
    m = masters()
    mc = marc_ok(ls, m)
    del mc[("HB99", "1110000001")]                                # not at the hub
    mc[("HB06", "1110000001")] = {"lvorm": "", "mmsta": "", "lgfsb": "0001", "mtvfp": "KP"}   # wrong store location
    mc[("DH24", "1110000001")] = {"lvorm": "", "mmsta": "Z1", "lgfsb": "0050", "mtvfp": "02"}  # avail check not KP
    iss = BC.evaluate(ls, m, mc)
    assert set(codes(iss)) >= {"NOT_EXT_HUB", "NOT_EXT_STORE", "AVAIL_CHECK", "PLANT_STATUS"}
    msg = [i["message"] for i in iss if i["check_code"] == "NOT_EXT_STORE"][0]
    assert "needs 0002" in msg
    mc2 = marc_ok(ls, m)
    mc2[("DH24", "1110000001")] = {"lvorm": "X", "mmsta": "", "lgfsb": "0001", "mtvfp": "KP"}
    del mc2[("HB06", "1110000001")]
    iss2 = BC.evaluate(ls, m, mc2)
    assert "DELETION_FLAG" in codes(iss2) and "NOT_EXT_STORE" in codes(iss2)


def test_no_sap_means_no_listing_checks():
    ls = [line(1, "HK34", "1110000001", 5)]
    iss = BC.evaluate(ls, masters(), None)
    assert not [i for i in iss if i["check_code"].startswith("NOT_EXT")]
    s = BC.summarize(ls, iss, False)
    assert [c for c in s["checks"] if c["code"] == "NOT_EXT_STORE"][0]["checked"] is False


def test_stock_used_up_in_file_order_and_grt_skipped():
    ls = [line(1, "HB06", "1110000001", 10), line(2, "HK34", "1110000001", 10), line(3, "HX01", "1110000001", 10),
          line(4, "HK34", "1110000005", 4, atype="GRT")]
    m = masters(t001w={"HK34": "1", "HB06": "2", "HX01": "3"},
                mara={**masters()["mara"], "1110000005": {"mstae": "", "raube": "91"}},
                map_pc={**masters()["map_pc"], ("1110000005", "DH24"): 9.0})
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    assert codes(iss, 1) == []                                     # 15 → 5 left
    short = [i for i in iss if i["hist_id"] == 2][0]
    assert short["check_code"] == "STOCK_SHORT" and short["sap_qty"] == 5.0
    assert codes(iss, 3) == ["NO_STOCK"]
    assert codes(iss, 4) == []                                     # GRT: no stock check
    s = BC.summarize(ls, iss, True)
    assert s["per_bdc"]["2627-DH24-014"]["cut_qty"] == 15.0        # 5 cut + 10 dropped
    assert s["per_bdc"]["2627-DH24-014"]["verdict"] == "WARNINGS"


def test_blank_fields_and_blocked_dc():
    ls = [line(1, "", "1110000001", 5), line(2, "HK34", "1110000001", 0), line(3, "HK34", "1110000001", 5, src="DH26")]
    m = masters()
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    assert codes(iss, 1) == ["FIELD_BLANK"] and codes(iss, 2) == ["FIELD_BLANK"]
    assert "BLOCKED_DC" in codes(iss, 3)


def test_verdict_per_bdc_and_fix_lists():
    ls = [line(1, "HK34", "1110000002", 5, bdc="A"), line(2, "HB06", "1110000002", 7, bdc="A"),
          line(3, "HK34", "1110000001", 3, bdc="B")]
    m = masters()
    mc = marc_ok(ls, m)
    del mc[("HK34", "1110000002")]
    iss = BC.evaluate(ls, m, mc)
    s = BC.summarize(ls, iss, True)
    assert s["per_bdc"]["A"]["verdict"] == "REJECTED" and s["per_bdc"]["A"]["err_lines"] == 2
    assert s["per_bdc"]["B"]["verdict"] == "CLEAN"
    fl = BC.fix_lists(iss)
    art = [r for r in fl["article"] if r["check_code"] == "ARTICLE_BLOCKED"][0]
    assert art["lines"] == 2 and art["qty"] == 12 and art["store_count"] == 2
    ext = [r for r in fl["extend"] if r["plant"] == "HK34"][0]
    assert ext["issue"] == BC.CHECKS["NOT_EXT_STORE"][1] and ext["plant_role"] == "STORE"


def test_excel_has_every_sheet():
    ls = [line(1, "HK34", "1110000002", 5), line(2, "HX01", "1110000004", 5)]
    m = masters()
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    run = {"run_id": 7, "bdc_nos": ["2627-DH24-014"], "created_by": "t", "finished_at": "2026-11-30 12:00",
           "summary": BC.summarize(ls, iss, True)}
    wb = load_workbook(io.BytesIO(BC.excel(run, iss)), read_only=True)
    assert wb.sheetnames == ["SUMMARY", "ISSUES", "EXTEND ARTICLE", "MAP", "ARTICLE MASTER", "STORE MASTER", "STOCK"]
    rows = list(wb["ISSUES"].iter_rows(values_only=True))
    assert rows[0][0] == "BDC NO" and len(rows) == 1 + len(iss)


def test_marc_pairs_and_chunked_read():
    ls = [line(1, "HB06", "1110000001", 5), line(2, "HK34", "1110000002", 5)]
    m = masters()
    want = BC.marc_pairs(ls, m["hub"])
    assert want == {"DH24": {"1110000001", "1110000002"}, "HB06": {"1110000001"}, "HB99": {"1110000001"},
                    "HK34": {"1110000002"}}
    seen = []

    def fake(table, fields, where, limit):
        seen.append(where)
        plant = where.split("'")[1]
        arts = [a.strip("'") for a in where.split("IN (")[1].rstrip(")").split(",")]
        return {"rows": [{"MATNR": a, "WERKS": plant, "LVORM": "", "MMSTA": "", "LGFSB": "0002", "MTVFP": "KP"}
                         for a in arts]}
    got = BC.read_marc(want, fake)
    assert len(seen) == 4 and ("HB99", "1110000001") in got
    assert all("'000000001110000001'" in w or "'000000001110000002'" in w for w in seen)


def test_no_stock_check_when_snapshot_is_not_older_than_the_bdc():
    """A snapshot on / after the BDC day already has the BDC's picks taken out — no stock check then."""
    ls = [line(1, "HK34", "1110000001", 500, day=dt.date(2026, 11, 29)),   # same day as the snapshot
          line(2, "HK34", "1110000001", 500, day=dt.date(2026, 11, 28))]   # older than the snapshot
    m = masters()
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    assert not [i for i in iss if i["check_code"] in ("NO_STOCK", "STOCK_SHORT")]
    m2 = masters(snap={})                                                  # no snapshot for the RDC
    assert not [i for i in BC.evaluate(ls, m2, marc_ok(ls, m2)) if i["check_code"] in ("NO_STOCK", "STOCK_SHORT")]


def test_open_means_sap_has_not_taken_it():
    """User 2026-12-01: only open BDCs — none DO'd, not closed. 2026-12-03: lines cancelled in ARS after Generate
    (Adhoc Close) do NOT close the BDC — 2627-DH24-023 (13 of 43,441 lines adhoc-closed, nothing DO'd) was missing."""
    counts = {
        "2627-DW01-015": (1706, 1706, 0, 0),           # every line OPEN → checked
        "2627-DH24-023": (43441, 43428, 0, 13, 0),     # 13 adhoc-closed in ARS, nothing DO'd → checked
        "2627-DH24-014": (38980, 0, 37364, 1616, 0),   # DO'd → SAP took it
        "2627-DW01-005": (58670, 0, 0, 58670, 231),    # closed on the Open BDC Report
        "2627-DW01-099": (12, 0, 0, 12, 0),            # every line cancelled → nothing open
    }
    msgs = BC.not_open(counts)
    assert [m.split(":")[0] for m in msgs] == ["2627-DH24-014", "2627-DW01-005", "2627-DW01-099"]
    assert "37,364 of 38,980 lines DO'd" in msgs[0]
    assert "closed on the Open BDC Report (231 of 58,670 lines)" in msgs[1]
    assert "no line open (12 cancelled of 12 lines)" in msgs[2]
    assert BC.not_open({"2627-DH24-023": (43441, 43428, 0, 13, 0)}) == []
    assert BC.not_open({"2627-DH24-023": (43441, 43427, 1, 13, 0)})            # one DO'd line → out


def test_cancelled_line_issues_say_the_line_is_still_in_the_file():
    ls = [line(1, "HK34", "1110000003", 2), line(2, "HK34", "1110000003", 3)]
    ls[1]["status"] = "CANCELLED"
    m = masters()
    iss = BC.evaluate(ls, m, marc_ok(ls, m))
    assert {i["hist_id"] for i in iss} == {1, 2}
    assert BC.mark_cancelled(ls, iss) == len([i for i in iss if i["hist_id"] == 2])
    assert all(i["message"].endswith(BC.CANCELLED_NOTE) for i in iss if i["hist_id"] == 2)
    assert not any(BC.CANCELLED_NOTE in i["message"] for i in iss if i["hist_id"] == 1)
    assert BC.mark_cancelled(ls, iss) == 0                                       # marked once
    assert all(len(i["message"]) <= 400 for i in iss)
