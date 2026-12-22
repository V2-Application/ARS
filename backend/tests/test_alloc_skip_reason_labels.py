"""
Every SKIP_REASON the per-OPT finalise writes has a plain-language label and a
cause area on the MSA vs Alloc Review page.

Driver: 2026-10-27 the finalise (services/alloc_skip_reason.py) started
writing SZ_SHARE_ROUNDED, PAK_SZ_GATE and SZ_NOT_DRAWN instead of the
NO_POOL_MSA catch-all. The review page (frontend/src/pages/
msaAllocReviewReasons.js) did not know them, so they would have shown as a
bare code under "Partly filled / other".

The JS file is read as text (no frontend test runner in the repo); when node is
on PATH the module is also imported and reasonInfo / areaOf are called.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.alloc_skip_reason import finalise_status_sql  # noqa: E402

REASONS_JS = (Path(__file__).resolve().parents[2]
              / "frontend" / "src" / "pages" / "msaAllocReviewReasons.js")


def _finalise_skip_codes() -> set:
    """Codes in the SKIP_REASON CASE of the finalise (not the ALLOC_STATUS one)."""
    sql = finalise_status_sql("X")
    skip_case = sql.split("SKIP_REASON = CASE", 1)[1]
    return set(re.findall(r"THEN '([A-Z_]+)'", skip_case))


def _js() -> str:
    return REASONS_JS.read_text(encoding="utf-8")


def _why_keys(js: str) -> set:
    return set(re.findall(r"^  ([A-Z0-9_]+): \{ label:", js, flags=re.M))


def _area_of(js: str) -> dict:
    block = js.split("const AREA_OF = {", 1)[1].split("\n}", 1)[0]
    return dict(re.findall(r"([A-Z0-9_]+): '([A-Z_]+)'", block))


def _area_keys(js: str) -> set:
    return set(re.findall(r"\{ k: '([A-Z_]+)'", js))


def test_finalise_codes_are_the_expected_set():
    # Guards the parse below: a new finalise arm must be added to the page too.
    assert _finalise_skip_codes() == {
        "SZ_NOT_IN_PLAN", "ALREADY_STOCKED", "SZ_SHARE_ROUNDED", "NO_POOL_MSA", "PAK_SZ_GATE", "SZ_NOT_DRAWN"}


def test_every_finalise_code_has_a_label_and_an_area():
    js = _js()
    codes = _finalise_skip_codes()
    assert codes - _why_keys(js) == set()
    assert codes - set(_area_of(js)) == set()


def test_new_codes_land_in_their_cause_area():
    area = _area_of(_js())
    assert area["SZ_SHARE_ROUNDED"] == "UNSENT"   # never asked the pool, stock there
    assert area["SZ_NOT_DRAWN"] == "UNSENT"       # stock left, no known cause
    assert area["PAK_SZ_GATE"] == "OTHER"         # pack rounding, not stock
    assert area["NO_POOL_MSA"] == "STOCK"         # now only a real stock-out
    assert area["SZ_NOT_IN_PLAN"] == "SETUP"      # 0 % in the store's size plan (2026-11-04)


def test_area_of_names_only_known_areas():
    js = _js()
    assert set(_area_of(js).values()) - _area_keys(js) == set()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_page_module_labels_the_new_codes():
    script = (
        f"import {{ reasonInfo, areaOf }} from {json.dumps(REASONS_JS.as_uri())};\n"
        "const codes = ['SZ_SHARE_ROUNDED', 'PAK_SZ_GATE', 'SZ_NOT_DRAWN', 'NO_POOL_MSA', 'SZ_NOT_IN_PLAN'];\n"
        "console.log(JSON.stringify(codes.map(c => [c, reasonInfo(c).label, areaOf(c).k])));\n"
    )
    out = subprocess.run(["node", "--input-type=module", "-e", script],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    got = {c: (label, k) for c, label, k in json.loads(out)}
    assert got["SZ_SHARE_ROUNDED"] == ("Size share rounded away", "UNSENT")
    assert got["PAK_SZ_GATE"] == ("Need under half a pack", "OTHER")
    assert got["SZ_NOT_DRAWN"] == ("Stock left, size not drawn", "UNSENT")
    assert got["NO_POOL_MSA"] == ("Warehouse size ran out", "STOCK")
    label, area = got["SZ_NOT_IN_PLAN"]         # the em dash does not survive a cp1252 console
    assert label.startswith("Size not in the store's plan") and area == "SETUP"
