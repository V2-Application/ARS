"""UPC Store Tracking — bulk layout/display/remarks sheet parsing and per-user
table prefs cleaning. Pure functions only (no DB)."""
import io
from datetime import date, datetime

import pandas as pd
import pytest

from app.services import upc_store_track_service as svc


def _xlsx(rows, columns):
    buf = io.BytesIO()
    pd.DataFrame(rows, columns=columns).to_excel(buf, index=False, engine="openpyxl")
    return buf.getvalue()


COLS = ["ST_CD", "SITE_NAME", "LAYOUT_GENERATED", "LAYOUT_REC_DATE",
        "DISPLAY_SHARED", "FIRST_DISPLAY_DATE", "REMARKS"]


def test_blank_cells_mean_no_change():
    res = svc.parse_bulk(_xlsx([["hk32", "X", None, None, None, None, None]], COLS))
    assert res["errors"] == []
    it = res["items"][0]
    assert it["st_cd"] == "HK32"
    assert (it["lay"], it["lay_dt"], it["dsp"], it["dsp_dt"], it["rmk"]) == (None, None, None, None, None)


def test_flags_dates_and_remarks():
    res = svc.parse_bulk(_xlsx([
        ["A1", "", "Y", datetime(2026, 10, 1), "no", "05-10-2026", "  layout ok  "],
        ["A2", "", "N", None, "yes", None, "nan"],
    ], COLS))
    assert res["errors"] == []
    a1, a2 = res["items"]
    assert (a1["lay"], a1["lay_dt"]) == (True, date(2026, 10, 1))
    assert (a1["dsp"], a1["dsp_dt"]) == (False, date(2026, 10, 5))    # DD-MM-YYYY text
    assert a1["rmk"] == "layout ok"
    assert (a2["lay"], a2["dsp"], a2["rmk"]) == (False, True, None)   # 'nan' remark ignored


def test_date_without_flag_implies_yes():
    res = svc.parse_bulk(_xlsx([["A1", "", None, "2026-09-30", None, None, None]], COLS))
    it = res["items"][0]
    assert it["lay"] is True and it["lay_dt"] == date(2026, 9, 30)
    assert it["dsp"] is None


def test_bad_values_and_duplicates_are_errors():
    res = svc.parse_bulk(_xlsx([
        ["A1", "", "maybe", None, None, None, None],
        ["A2", "", None, "not a date", None, None, None],
        ["A3", "", "Y", None, None, None, None],
        ["a3", "", "N", None, None, None, None],
        [None, "", "Y", None, None, None, None],
    ], COLS))
    assert [i["st_cd"] for i in res["items"]] == ["A3"]
    assert res["skipped"] == 1
    joined = " | ".join(res["errors"])
    assert "row 2 (A1): LAYOUT_GENERATED must be Y or N" in joined
    assert "row 3 (A2): LAYOUT_REC_DATE is not a date" in joined
    assert "row 5 (A3): duplicate — already on row 4" in joined


def test_header_aliases_and_missing_columns():
    res = svc.parse_bulk(_xlsx([["B1", "first remark"]], ["Store Code", "Remark"]))
    assert res["items"][0]["rmk"] == "first remark"
    with pytest.raises(ValueError, match="ST_CD"):
        svc.parse_bulk(_xlsx([["x"]], ["REMARKS"]))
    with pytest.raises(ValueError, match="nothing to update"):
        svc.parse_bulk(_xlsx([["B1", "n"]], ["ST_CD", "SITE_NAME"]))


def test_clean_prefs():
    out = svc._clean_prefs({"hidden": ["mbq_100", "bad key!", 5, "mbq_100"],
                            "widths": {"site_name": 9999, "st_cd": "12", "x y": 100, "rdc": "wide"},
                            "font": "M", "order": ["status", "st_cd", "status", "bad key!", 7], "junk": 1})
    assert out == {"hidden": ["mbq_100"], "widths": {"site_name": 1200, "st_cd": 30}, "font": "M",
                   "order": ["status", "st_cd"], "charts": False, "tables": {}}
    assert svc._clean_prefs(None) == {"hidden": [], "widths": {}, "font": "S", "order": [], "charts": False,
                                       "tables": {}}
    assert svc._clean_prefs({"font": "XL"})["font"] == "S"
    assert svc._clean_prefs({"charts": True})["charts"] is True


def test_clean_prefs_popup_tables():
    out = svc._clean_prefs({"tables": {
        "excess-stores": {"hidden": ["rdc", "bad key!"], "widths": {"st_cd": 5000}, "order": ["to_stop", "st_cd"], "junk": 1},
        "bad id!": {"hidden": ["x"]},
        "sloc": "not a dict"}})
    assert out["tables"] == {"excess-stores": {"hidden": ["rdc"], "widths": {"st_cd": 1200}, "order": ["to_stop", "st_cd"]}}
