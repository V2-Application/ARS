"""AGE of an option on MSA vs Alloc Review = today − its LAST goods receipt (user 2026-12-09:
"change age(days) formula Today-last GRC"); the first receipt when the master has no last one."""
import datetime

from app.services import msa_alloc_review as mar


def test_age_counts_from_the_last_grc():
    d = datetime.date
    ages = {"date": d(2026, 12, 9), "by": {
        (1111108650, "PST_GRN"): (d(2026, 11, 26), d(2026, 11, 30)),
        (1111125504, "SLV_GRY"): (d(2026, 11, 24), None),          # no last receipt: the first one
    }}
    rows = [{"GEN_ART_NUMBER": "1111108650", "CLR": "pst_grn "}, {"GEN_ART_NUMBER": 1111125504.0, "CLR": "SLV_GRY"},
            {"GEN_ART_NUMBER": "1111108650", "CLR": "A_MIX"}]                # not in the master
    mar.add_option_ages(rows, ages)
    assert (rows[0]["AGE"], rows[0]["LAST_GRC_DAYS"], rows[0]["FIRST_GRC"], rows[0]["LAST_GRC"]) == (9, 9, "2026-11-26", "2026-11-30")
    assert (rows[1]["AGE"], rows[1]["LAST_GRC_DAYS"]) == (15, None)
    assert rows[2]["AGE"] is None and rows[2]["FIRST_GRC"] is None
