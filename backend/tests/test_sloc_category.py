"""SLOC categories (Store Sloc Validation): defaults from the SLOC name, what a
saved value may be, and how a save treats a request without a category."""
import pytest

from app.services import sloc_category as slc


@pytest.mark.parametrize("sloc, cat", [
    ("PEND_ALC", "PEND_ALC"), ("DH24_STO_QTY_Q", "STO_DO"), ("DW01_STO_QTY_Q", "STO_DO"),
    ("DH24_PRD_QTY", "RDC_PRD"), ("DW01_PRD_QTY", "RDC_PRD"),
    ("DH24_PTL_V06_Q", "PTL"), ("DK04_PTL_V07_Q", "PTL"),
    ("HUB_PRD", "HUB_PRD"), ("HUB_PRD_Q", "HUB_PRD"), ("HUB_INTRA", "HUB_INT"),
    ("0099", "TRANSIT"), ("0001", "STORE"), ("0004", "STORE"), ("ST_STK_V07_QTY", "STORE"),
    ("ADHOC", "OTHER"), ("V07", "OTHER"),
])
def test_default_category_from_the_name(sloc, cat):
    assert slc.default_category(sloc) == cat


def test_built_ins_four_stop_steps_in_order():
    assert [(c, step) for c, _, step in slc.BUILTIN if step] == [
        ("PEND_ALC", 1), ("STO_DO", 2), ("RDC_PRD", 3), ("PTL", 4)]
    assert sorted(slc.STEPS) == [1, 2, 3, 4]


def test_list_order_is_stop_steps_then_the_rest():
    cats = slc._order([{"code": "ZED", "label": "z", "step": None, "sort_order": 5, "locked": False},
                       {"code": "HUB_DO", "label": "h", "step": 2, "sort_order": 100, "locked": False}]
                      + slc._builtin_rows())
    assert [k["code"] for k in cats][:5] == ["PEND_ALC", "STO_DO", "HUB_DO", "RDC_PRD", "PTL"]
    assert [k["code"] for k in cats][5] == "ZED"            # sort_order 5, before HUB_PRD (50)
    assert [k["code"] for k in cats if k["locked"]] == ["OTHER"]


def test_default_falls_back_to_other_when_its_category_was_removed():
    codes = [c for c, _, _ in slc.BUILTIN if c != "TRANSIT"]
    assert slc.default_category("0099", codes) == "OTHER"
    assert slc.default_category("0001", codes) == "STORE"


def test_new_code_from_label_and_checks():
    assert slc.new_code(None, "Hub DO / STO") == "HUB_DO_STO"
    assert slc.new_code("  rdc_hold ", "whatever") == "RDC_HOLD"
    for bad in ("9ABC", "MBQ", "held", "auto", "", "___"):
        with pytest.raises(ValueError):
            slc.new_code(bad, bad)
    with pytest.raises(ValueError):
        slc._step(5)
    assert slc._step("") is None and slc._step("3") == 3


def test_clean_accepts_codes_and_auto_only():
    assert slc.clean("ptl") == "PTL"
    assert slc.clean("") is None and slc.clean(None) is None and slc.clean("Auto") is None
    with pytest.raises(ValueError):
        slc.clean("HUB")
    assert slc.clean("hub_do", ["HUB_DO", "OTHER"]) == "HUB_DO"      # a category added in the list
    with pytest.raises(ValueError):
        slc.clean("PTL", ["HUB_DO", "OTHER"])                         # one that was removed


def test_rdc_of():
    assert slc.rdc_of("DH24_STO_QTY_Q") == "DH24"
    assert slc.rdc_of("DK04_PTL_V06_Q") == "DK04"
    assert slc.rdc_of("HUB_PRD_Q") == "" and slc.rdc_of("0099") == ""


def test_save_without_category_leaves_it_alone():
    from fastapi import HTTPException
    from app.api.v1.endpoints.sloc_validation import BulkUpdateItem, _checked, _upsert_params
    codes = [c for c, _, _ in slc.BUILTIN]
    keep = BulkUpdateItem(sloc="HUB_INTRA", kpi="STK", status="Active")             # older page: no category
    auto = BulkUpdateItem(sloc="HUB_INTRA", kpi="STK", status="Active", category="")
    setc = BulkUpdateItem(sloc="HUB_INTRA", kpi="STK", status="Active", category="hub_int")
    p = lambda it: _upsert_params(it.sloc, it.kpi, it.status, _checked(it.category, codes))  # noqa: E731
    assert p(keep)["cat_set"] == 0
    assert p(auto) == {"sloc": "HUB_INTRA", "kpi": "STK", "status": "Active", "cat_set": 1, "category": ""}
    assert p(setc)["category"] == "HUB_INT"
    with pytest.raises(HTTPException) as e:                           # not on the list → 400
        _checked(BulkUpdateItem(sloc="X", status="Active", category="NOPE").category, codes)
    assert e.value.status_code == 400
