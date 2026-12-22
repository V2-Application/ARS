"""GRT ALC — Open bin first (ALLOC_BIN_PICK = OPEN_FIRST) and the 25-Nov-2026 defaults.

User rule 2026-11-25: "in case one art allocated 3 pcs for the store and only 1 pcs
remain in opened bin, then pick 1 from open and then select next bin" — plus Own RDC
first as the default warehouse rule.

    R-1  an opened bin (picked earlier in the run, still holding some) is finished first,
         the one with least left first; the rest is taken the MAX_CONSUMPTION way
    R-2  the bin rule never changes what a store receives, and never overdraws a bin
    R-3  MAX_CONSUMPTION and BIN_ORDER are unchanged (parity with the tool)
    R-4  the new defaults are Own RDC first + Open bin first; only an untouched DEFAULT
         row is READ as them, and nothing is written (prod's older code shares the DB)
"""
import random

import pandas as pd
import pytest

from app.services import b2b_alloc_engine as E


def slot(b, left, held=None, rdc="DW01"):
    return [b, left, left if held is None else held, rdc]


def pool_of(*slots):
    return sorted(slots, key=lambda s: (s[1], s[0]))


# ── R-1 ─────────────────────────────────────────────────────────────────────
def test_user_example_one_left_in_opened_bin():
    """Needs 3; opened bin A has 1 left; untouched B holds 5 → 1 from A + 2 from B."""
    a, b = slot("A", 1, held=3), slot("B", 5)
    got = E._draw_open_first(pool_of(a, b), 3)
    assert [(s[0], t) for s, t in got] == [("A", 1), ("B", 2)]
    assert a[1] == 0 and b[1] == 3


def test_fewest_picks_leaves_the_opened_bin_behind():
    a, b = slot("A", 1, held=3), slot("B", 5)
    got = E._draw_max_consumption(pool_of(a, b), 3)
    assert [(s[0], t) for s, t in got] == [("B", 3)]
    assert a[1] == 1 and b[1] == 2                  # two bins left half done


def test_opened_bin_bigger_than_need_is_used_before_a_fresh_one():
    a, b = slot("A", 10, held=12), slot("B", 3)
    got = E._draw_open_first(pool_of(a, b), 3)
    assert [(s[0], t) for s, t in got] == [("A", 3)]
    assert b[1] == 3                                # the untouched bin stays untouched


def test_least_left_opened_bin_first():
    a, b, c = slot("A", 2, held=5), slot("B", 1, held=4), slot("C", 9)
    got = E._draw_open_first(pool_of(a, b, c), 2)
    assert [(s[0], t) for s, t in got] == [("B", 1), ("A", 1)]


def test_no_opened_bin_is_plain_fewest_picks():
    p1 = pool_of(slot("A", 2), slot("B", 5), slot("C", 9))
    p2 = pool_of(slot("A", 2), slot("B", 5), slot("C", 9))
    assert [(s[0], t) for s, t in E._draw_open_first(p1, 4)] == \
           [(s[0], t) for s, t in E._draw_max_consumption(p2, 4)]


def _session11_case():
    """Article 1134116719001 in session 11 (23 Nov 2026), as the run had it."""
    art = "1134116719001"
    held = {"DH24-L4-1205-B4": 3, "DW01-A5-0403-C2": 1, "DW01-A5-0612-A4": 1, "DW01-A5-2206-A4": 1,
            "DW01-B5-0913-C5": 1, "DW01-B5-2014-D1": 1, "DW01-C5-0907-B4": 1, "DW01-A5-1411-C1": 3,
            "DW01-D5-1001-A2": 5, "DW01-B5-0314-A3": 13}
    bins = pd.DataFrame([{"BIN": b, "ART": art, "QTY": q, "BIN_RDC": b[:4]} for b, q in held.items()])
    store_rdc = {"HS09": "DH24", "HW20": "DW01", "HX16": "DH24"}
    lines = [{"STORE_CODE": st, "ART": art, "ALLOC_QTY": q, "ALLOC_SEQ": i, "ST_NM": None, "SEG": None, "DIV": None,
              "SUB_DIV": None, "MAJ_CAT": None, "BIN_SIZE": None, "SZ": None, "SEASON": None}
             for i, (st, q) in enumerate((("HS09", 5), ("HW20", 3), ("HX16", 5)), 1)]
    return lines, bins, store_rdc, held


def _by_store(out):
    got = {}
    for r in out:
        got.setdefault(r["STORE_CODE"], []).append((r["BIN"], r["QTY"]))
    return got


def test_session11_article_open_first():
    lines, bins, store_rdc, held = _session11_case()
    out, unf = E.split_to_bins(lines, bins, store_rdc, "OPEN_FIRST", "ANY")
    assert unf == 0
    assert _by_store(out) == {
        "HS09": [("DH24-L4-1205-B4", 3), ("DW01-A5-1411-C1", 2)],
        "HW20": [("DW01-A5-1411-C1", 1), ("DW01-D5-1001-A2", 2)],     # 1 from the opened bin, then the next
        "HX16": [("DW01-D5-1001-A2", 3), ("DW01-B5-0314-A3", 2)],
    }
    left = {b: q - sum(r["QTY"] for r in out if r["BIN"] == b) for b, q in held.items()}
    assert [b for b in ("DW01-A5-1411-C1", "DW01-D5-1001-A2", "DW01-B5-0314-A3") if 0 < left[b] < held[b]] \
        == ["DW01-B5-0314-A3"]                                        # 1 bin half done, not 3


def test_session11_article_fewest_picks_unchanged():
    """R-3: today's rule gives exactly what the live session wrote."""
    lines, bins, store_rdc, _ = _session11_case()
    out, _ = E.split_to_bins(lines, bins, store_rdc, "MAX_CONSUMPTION", "ANY")
    assert _by_store(out) == {
        "HS09": [("DH24-L4-1205-B4", 3), ("DW01-A5-1411-C1", 2)],
        "HW20": [("DW01-D5-1001-A2", 3)],
        "HX16": [("DW01-B5-0314-A3", 5)],
    }


# ── R-2 ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("cross", E.CROSS_RDCS)
def test_quantities_never_change_and_bins_never_overdraw(cross):
    rnd = random.Random(25112026)
    rows, lines = [], []
    store_rdc = {f"S{i:02d}": ("DH24" if i % 2 else "DW01") for i in range(30)}
    for a in range(40):
        art = f"A{a:03d}"
        for k in range(rnd.randint(1, 8)):
            rdc = rnd.choice(("DH24", "DW01"))
            rows.append({"BIN": f"{rdc}-B{a:03d}-{k}", "ART": art, "QTY": rnd.randint(1, 15), "BIN_RDC": rdc})
    bins = pd.DataFrame(rows)
    stock = {}
    for r in rows:
        stock[(r["BIN_RDC"], r["ART"])] = stock.get((r["BIN_RDC"], r["ART"]), 0) + r["QTY"]
    left = dict(stock)
    rdcs = {}
    for rdc, art in sorted(stock):
        rdcs[art] = rdcs.get(art, ()) + (rdc,)
    seq = 0
    for _ in range(400):                                   # lines the allocation could really make
        st, art = rnd.choice(list(store_rdc)), f"A{rnd.randrange(40):03d}"
        pools = E.pool_order(store_rdc[st], art, rdcs, cross)
        q = min(rnd.randint(1, 6), sum(left.get((p, art), 0) for p in pools))
        if q <= 0:
            continue
        need = q
        for p in pools:
            t = min(need, left.get((p, art), 0)); left[(p, art)] = left.get((p, art), 0) - t; need -= t
        seq += 1
        lines.append({"STORE_CODE": st, "ART": art, "ALLOC_QTY": q, "ALLOC_SEQ": seq, "ST_NM": None, "SEG": None,
                      "DIV": None, "SUB_DIV": None, "MAJ_CAT": None, "BIN_SIZE": None, "SZ": None, "SEASON": None})
    held = {(r["BIN"], r["ART"]): r["QTY"] for r in rows}
    for pick in E.BIN_PICKS:
        out, unf = E.split_to_bins(lines, bins, store_rdc, pick, cross)
        assert unf == 0
        per_line, per_bin = {}, {}
        for r in out:
            per_line[r["ALLOC_SEQ"]] = per_line.get(r["ALLOC_SEQ"], 0) + r["QTY"]
            per_bin[(r["BIN"], r["ART"])] = per_bin.get((r["BIN"], r["ART"]), 0) + r["QTY"]
            if cross == "SAME":
                assert r["BIN_RDC"] == r["STORE_RDC"]
        assert per_line == {ln["ALLOC_SEQ"]: ln["ALLOC_QTY"] for ln in lines}, pick
        assert all(q <= held[k] for k, q in per_bin.items()), pick


# ── R-4 ─────────────────────────────────────────────────────────────────────
def test_new_defaults_and_upgrade_map():
    from app.services import b2b_settings as S
    assert S.BY_KEY["ALLOC_CROSS_RDC"]["default"] == "HOME_FIRST"
    assert S.BY_KEY["ALLOC_BIN_PICK"]["default"] == "OPEN_FIRST"
    for key, (old, new) in S.UPGRADES.items():
        spec = S.BY_KEY[key]
        assert new == spec["default"] and old in spec["choices"] and new in spec["choices"]
    assert set(S.BY_KEY["ALLOC_BIN_PICK"]["choices"]) == set(E.BIN_PICKS)
    assert S.normalise("ALLOC_BIN_PICK", "open_first") == "OPEN_FIRST"
    assert set(E.TOOL_BIN_PICKS) < set(E.BIN_PICKS)


def test_untouched_old_defaults_read_as_new():
    from app.services import b2b_settings as S
    # HOPC866 on 25 Nov 2026: both rows untouched code defaults
    assert S.read_as("ALLOC_CROSS_RDC", "ANY", "DEFAULT") == ("HOME_FIRST", "UPGRADE")
    assert S.read_as("ALLOC_BIN_PICK", "MAX_CONSUMPTION", "DEFAULT") == ("OPEN_FIRST", "UPGRADE")
    # a value someone chose is used as it is
    assert S.read_as("ALLOC_CROSS_RDC", "ANY", "USER") == ("ANY", "USER")
    assert S.read_as("ALLOC_BIN_PICK", "MAX_CONSUMPTION", "LEGACY") == ("MAX_CONSUMPTION", "LEGACY")
    assert S.read_as("ALLOC_BIN_PICK", "BIN_ORDER", "DEFAULT") == ("BIN_ORDER", "DEFAULT")
    assert S.read_as("ALLOC_FILL_MODE", "GREEDY", "DEFAULT") == ("GREEDY", "DEFAULT")
    assert S.read_as("ALLOC_CROSS_RDC", None, None) == (None, None)


def test_settings_module_never_rewrites_a_row_for_a_new_default():
    import inspect
    from app.services import b2b_settings as S
    assert not hasattr(S, "upgrade")
    assert "UPGRADE" not in inspect.getsource(S.seed)
