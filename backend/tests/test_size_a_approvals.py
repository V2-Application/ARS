"""Size A Articles on the approval engine (approvals/connectors/size_a.py): a save becomes request lines (one per
VAR_ART, item = its MAJ_CAT), the rows' kinds and conditions, the rights a payload needs, the payload that
sends the lines again and the write's errors. No database: sz_a_var_art.plan_save / save_changes are stubbed."""
from __future__ import annotations

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import sz_a_var_art as sza  # noqa: E402
from app.services.approvals import flow  # noqa: E402
from app.services.approvals.connectors.size_a import SizeA  # noqa: E402
from app.services.approvals.requests import Refused  # noqa: E402

C = SizeA()
D = date(2026, 11, 11)
PLAN = {
    "todo": [(1001, "ADD", "new", (D, None, True)), (1002, "REACTIVATE", "back", (D, date(2026, 12, 31), False))],
    "to_remove": [1003], "unchanged": 1, "remarks": "monthly review",
    "master": {1001: {"MAJ_CAT": "M_JEANS", "GEN_ART_NUMBER": 11, "CLR": "BLU", "SZ": "32"},
               1002: {"MAJ_CAT": "L_JEANS", "GEN_ART_NUMBER": 12, "CLR": "RED", "SZ": "M"}, 1003: {}},
    "msa": {1001: {"FNL_Q": 120, "STK": 150}, 1002: {"FNL_Q": 30, "STK": 30}},
    "cur": {1002: {"FROM_DATE": date(2026, 10, 1), "TO_DATE": None, "TILL": True, "STATUS": "ENDED", "MAJ_CAT": "L_JEANS"},
            1003: {"FROM_DATE": date(2026, 9, 1), "TO_DATE": None, "TILL": False, "STATUS": "ACTIVE", "MAJ_CAT": "M_JEANS"}},
}


def test_a_save_becomes_lines_per_var_art_with_their_maj_cat(monkeypatch):
    monkeypatch.setattr(sza, "plan_save", lambda *a, **k: PLAN)
    prep = C.prepare(None, {"add": [{"var_art": "1001"}], "update": ["1002"], "remove": ["1003"], "remarks": "monthly review"},
                     "deepak", None)
    assert [(x["KEY"], x["ITEM"], x["DATA"]["ACTION"]) for x in prep["LINES"]] == [
        ("1001", "M_JEANS", "ADD"), ("1002", "L_JEANS", "REACTIVATE"), ("1003", "M_JEANS", "REMOVE")]
    assert prep["FACTS"] == {"SCOPES": ["ADD", "PERIOD", "REMOVE"], "VAR_ARTS": 3, "MAJ_CATS": 2, "STOCK": 150.0}
    assert prep["TITLE"] == "1 add · 1 reactivate · 1 remove (MSA free stock 150 pcs)"
    assert prep["LINES"][1]["DATA"]["WAS"] == "ended — 2026-10-01 → till stock end"
    v = C.line_view(prep["LINES"][0]["DATA"])
    assert v["CHANGE"] == "Add" and v["PERIOD"] == "2026-11-11 → till stock end" and v["WAS"] == "not listed"


def test_check_errors_refuse_the_submit_with_the_rows(monkeypatch):
    def bad(*a, **k):
        raise sza.SaveErrors([{"where": "1009", "error": "not in the product master (VW_MASTER_PRODUCT)"}])
    monkeypatch.setattr(sza, "plan_save", bad)
    with pytest.raises(Refused) as e:
        C.prepare(None, {"add": [{"var_art": "1009"}], "remarks": "x y z"}, "deepak", None)
    assert e.value.errors[0]["where"] == "1009"


def test_payload_sends_the_same_lines_again_and_names_its_rights():
    lines = [{"DATA": {"VAR_ART": "1001", "ACTION": "ADD", "FROM_DATE": "2026-11-11", "TO_DATE": None, "TILL_STOCK_END": True,
                       "REMARKS": "new"}},
             {"DATA": {"VAR_ART": "1002", "ACTION": "CHANGE", "FROM_DATE": "2026-11-11", "TO_DATE": "2026-12-31",
                       "TILL_STOCK_END": False, "REMARKS": "r"}},
             {"DATA": {"VAR_ART": "1003", "ACTION": "REMOVE"}}]
    p = C.payload_of(lines, {"REMARKS": "monthly review", "SOURCE": "UPLOAD"})
    assert p["add"] == [{"var_art": "1001", "from_date": "2026-11-11", "to_date": None, "till_stock_end": True, "remarks": "new"}]
    assert [u["var_art"] for u in p["update"]] == ["1002"] and p["remove"] == ["1003"] and p["update_existing"]
    assert C.rights(p) == ["UPLOAD", "CREATE", "DELETE", "EDIT"]


def test_rows_by_kind_and_conditions():
    rows = [{"SORT": 1, "SCOPE": "REMOVE", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "ACTIVE": True},
            {"SORT": 2, "SCOPE": "*", "WHEN_RULE": "STOCK_GT", "THRESHOLD": 100, "ACTIVE": True},
            {"SORT": 3, "SCOPE": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "ACTIVE": True}]
    assert flow.match(rows, {"SCOPES": ["ADD"], "STOCK": 40, "VAR_ARTS": 2}, C)["SORT"] == 3
    assert flow.match(rows, {"SCOPES": ["ADD"], "STOCK": 140, "VAR_ARTS": 2}, C)["SORT"] == 2
    assert flow.match(rows, {"SCOPES": ["ADD", "REMOVE"], "STOCK": 0}, C)["SORT"] == 1
    assert C.when_text(rows[0]) == "Remove VAR_ARTs · Any change"
    assert C.when_text(rows[1]) == "Every change · MSA free stock added more than 100 pcs"


def test_a_write_the_list_refuses_is_out_of_date(monkeypatch):
    def bad(*a, **k):
        raise sza.SaveErrors([{"where": "1002", "error": "not on the list any more — refresh"}])
    monkeypatch.setattr(sza, "save_changes", bad)
    with pytest.raises(ValueError, match="1002: not on the list any more"):
        C.write(None, {"REQ_ID": 4, "REMARKS": "r r r", "CREATED_BY": "deepak", "SOURCE": "PAGE"},
                [{"DATA": {"VAR_ART": "1002", "ACTION": "CHANGE"}}], "Ajay (9000000001)")
