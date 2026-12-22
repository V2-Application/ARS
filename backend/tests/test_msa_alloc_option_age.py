"""
MSA vs Alloc Review — ageing of an option in MSA (user 2026-11-27: "add ageing in opt so that can easily
understand ageing of art in msa"; then "for msa/rdc ageing consider vw_master_product"):
msa_alloc_review.add_option_ages puts AGE (days since the option's LAST goods receipt — user 2026-12-09:
"change age(days) formula Today-last GRC"; the first receipt only when there is no last), FIRST_GRC,
LAST_GRC and LAST_GRC_DAYS on option rows from the article master's F_GRC_DATE / L_GRC_DATE
(vw_master_product, earliest first / latest last receipt of the option's articles).

    python -m pytest tests/test_msa_alloc_option_age.py -v
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import msa_alloc_review as mar  # noqa: E402

TODAY = dt.date(2026, 11, 27)
AGES = {"date": TODAY, "by": {
    (1121099833, "JET_BLK"): (dt.date(2023, 10, 13), dt.date(2026, 10, 26)),
    (1124021607, "BRT_RD"): (dt.date(2026, 3, 25), dt.date(2026, 7, 10)),
    (1124000113, "NA"): (None, dt.date(2026, 11, 20)),            # a last receipt only
}}


def test_age_is_days_since_the_last_goods_receipt():
    rows = [{"GEN_ART_NUMBER": "1121099833", "CLR": " jet_blk", "MSA_RDC": {"DH24": 40}}]
    mar.add_option_ages(rows, AGES)
    r = rows[0]
    assert r["AGE"] == (TODAY - dt.date(2026, 10, 26)).days == 32
    assert r["FIRST_GRC"] == "2023-10-13" and r["LAST_GRC"] == "2026-10-26" and r["LAST_GRC_DAYS"] == 32


def test_missing_dates_stay_blank():
    rows = [{"GEN_ART_NUMBER": 1124000113.0, "CLR": "NA"},              # no first receipt: age from the last
            {"GEN_ART_NUMBER": 1124021607, "CLR": "WHT"},               # option not in the master
            {"GEN_ART_NUMBER": None, "CLR": "X"}]
    mar.add_option_ages(rows, AGES)
    assert rows[0]["AGE"] == 7 and rows[0]["FIRST_GRC"] is None and rows[0]["LAST_GRC_DAYS"] == 7
    assert all(r["AGE"] is None and r["FIRST_GRC"] is None and r["LAST_GRC"] is None for r in rows[1:])


def test_master_dates_read_from_text_or_date():
    assert mar._day("2026-03-25") == dt.date(2026, 3, 25)
    assert mar._day(dt.date(2026, 3, 25)) == dt.date(2026, 3, 25)
    assert mar._day("0") is None and mar._day("") is None and mar._day(None) is None and mar._day("bad") is None
