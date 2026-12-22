"""
BIN2BIN ALC — engine tests (pure: no database).

Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §6 (→ manual/bin2bin_alc.md).

    worked example §6.9         exact bins, stores, excess, per-row fields
    store-first strategy        the same pack walked store by store
    R-5  no split               every invariant (BB_*) on random packs, every combination
    R-7  phase-2 remainder      a size phase's units also fill the category
    R-9  ties / FIRST_FIT       the highest-demanded store wins (no store priority)
    R-10 warehouse rule         SAME never crosses; HOME_FIRST only as a fallback
    R-12 determinism            same pack + settings + seed → same result
    guards                      MAX_BINS_PER_STORE, MAX_STORE_EXCESS_PCT

    run with:  python -m pytest tests/test_bba_engine.py -v
"""
from __future__ import annotations

import itertools
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import bba_engine as E  # noqa: E402
from app.services import bba_settings  # noqa: E402
from app.services.bba_keys import has_prefix, key_sz, parse_ts, strip_matnr  # noqa: E402


def settings(**kw):
    return bba_settings.clean(kw)


def worked_pack() -> E.PackIn:
    """§6.9: three DH24 stores, four bins, requirement at MAJ_CAT level."""
    stores = [E.StoreIn("HB05", "DH24", 1, "Gurgaon"), E.StoreIn("HC02", "DH24", 2, "Ambikapur"),
              E.StoreIn("HD22", "DH24", 3, "Kapashera")]
    req_mj = {("HB05", "M_TEES"): 30, ("HB05", "M_JEANS"): 0,
              ("HC02", "M_TEES"): 25, ("HC02", "M_JEANS"): 10,
              ("HD22", "M_TEES"): 10, ("HD22", "M_JEANS"): 4}
    bins = [
        E.BinIn("B1", "DH24", [E.RowIn("A1", "M_TEES", "M", 20), E.RowIn("A2", "M_TEES", "L", 12), E.RowIn("A3", "M_JEANS", "32", 8)]),
        E.BinIn("B2", "DH24", [E.RowIn("A1", "M_TEES", "M", 16), E.RowIn("A3", "M_JEANS", "32", 4)]),
        E.BinIn("B3", "DH24", [E.RowIn("A4", "M_JEANS", "30", 30)]),
        E.BinIn("B4", "DH24", [E.RowIn("A1", "M_TEES", "M", 18), E.RowIn("A3", "M_JEANS", "32", 2)]),
    ]
    return E.PackIn(stores=stores, bins=bins, req_mj=req_mj, req_sz={})


def run(pack, rule="SAME", **kw):
    prep = E.Prepared(pack)
    st = settings(**kw)
    res = E.allocate(prep, st, rule)
    rows = E.aligned_rows(prep, res, st["STRATEGY"])
    return prep, res, rows, st


def placed(prep, res):
    return {prep.bins[a.bin_i].code: (prep.stores[a.store_i].st_cd, a.threshold, round(a.cont, 2)) for a in res.aligned}


# ── §6.9 worked example ─────────────────────────────────────────────────────
def test_worked_example():
    prep, res, rows, st = run(worked_pack(), THRESHOLD_PATTERN="CASCADING", THRESHOLD_START=75, THRESHOLD_MIN=70,
                              THRESHOLD_STEP=5)
    assert E.thresholds(st) == [75.0, 70.0]
    assert placed(prep, res) == {"B1": ("HC02", 75.0, 82.5), "B2": ("HB05", 75.0, 80.0), "B4": ("HB05", 70.0, 70.0)}
    t = res.totals
    assert (t["bins_aligned"], t["qty_aligned"], t["qty_excess"], t["excess_pct"]) == (3, 80, 17, 21.25)
    [u] = res.unaligned
    assert prep.bins[u["bin_i"]].code == "B3" and u["reason"] == "BELOW_THRESHOLD"
    assert prep.stores[u["best_store_i"]].st_cd == "HD22" and u["best_cont"] == pytest.approx(13.3333, abs=1e-3)
    assert prep.stores[u["ceiling_store_i"]].st_cd == "HC02" and u["ceiling_cont"] == pytest.approx(33.3333, abs=1e-3)

    b1 = {r["ART"]: r for r in rows if r["BIN"] == "B1"}
    # B1 → HC02: TEES REV_REQ 25, consumed 25 of 32 (A1 20 then A2 5 → A2 excess 7); JEANS 10, consumed 8
    assert {a: (r["REV_REQ"], r["MIN_BIN_QTY_OR_REV_QTY"], r["REQ_CONSUMED"], r["EXCESS"]) for a, r in b1.items()} == {
        "A1": (25, 25, 20, 0), "A2": (25, 25, 5, 7), "A3": (10, 8, 8, 0)}
    assert {(r["TOTAL_QTY_BIN_WISE"], r["TOTAL_MIN_BIN_REV_QTY_BIN_WISE"], r["CONT_PERCENT"]) for r in b1.values()} == {(40, 33, 82.5)}
    assert all(r["BIN_QTY_AFTER_ALIGNMENT"] == 0 for r in rows)
    assert all(c["ok"] for c in E.checks(prep, res, rows, st, "SAME")), E.checks(prep, res, rows, st, "SAME")


def test_fixed_threshold_marks_req_taken():
    """At a fixed 75 %, B4 stays: at the start HB05 needed 90 % of it, but B2 took that requirement."""
    prep, res, _, _ = run(worked_pack(), THRESHOLD_START=75)
    assert set(placed(prep, res)) == {"B1", "B2"}
    reasons = {prep.bins[u["bin_i"]].code: u["reason"] for u in res.unaligned}
    assert reasons == {"B3": "BELOW_THRESHOLD", "B4": "REQ_TAKEN"}


def test_store_first_strategy():
    prep, res, rows, st = run(worked_pack(), STRATEGY="ONE_STORE_ALL_BINS", THRESHOLD_PATTERN="CASCADING",
                              THRESHOLD_START=75, THRESHOLD_MIN=70, THRESHOLD_STEP=5)
    # served by total requirement: HC02 (35) first takes B2 (100 %, ties B4 on % and POT → bin order);
    # HB05 (30) then takes B4 (90 %); B1 and B3 fit nobody after that
    assert [prep.stores[i].st_cd for i in res.store_order] == ["HC02", "HB05", "HD22"]
    assert placed(prep, res) == {"B4": ("HB05", 75.0, 90.0), "B2": ("HC02", 75.0, 100.0)}
    assert (res.totals["qty_aligned"], res.totals["qty_excess"]) == (40, 2)
    reasons = {prep.bins[u["bin_i"]].code: u["reason"] for u in res.unaligned}
    assert reasons == {"B1": "REQ_TAKEN", "B3": "BELOW_THRESHOLD"}
    assert all(c["ok"] for c in E.checks(prep, res, rows, st, "SAME"))
    # STORE_SEQ on the rows = the store's place in the order the run used
    assert {r["ST_CD"]: r["STORE_SEQ"] for r in rows} == {"HC02": 1, "HB05": 2}


def test_first_fit_takes_highest_demand():
    """B1 is eligible for HB05 (75 %) and HC02 (82.5 %). FIRST_FIT takes the eligible store that
    needs B1's categories most: HC02 (TEES 25 + JEANS 10 = 35 vs HB05 30). Store-list seq is ignored."""
    prep, res, _, _ = run(worked_pack(), STORE_PICK="FIRST_FIT", THRESHOLD_START=75)
    assert placed(prep, res)["B1"][0] == "HC02"
    prep, res, _, _ = run(worked_pack(), STORE_PICK="BEST_FIT", THRESHOLD_START=75)
    assert placed(prep, res)["B1"][0] == "HC02"


def test_tie_goes_to_higher_bin_demand():
    """Both stores fit X 100 %; S2 needs 40 of C, S1 only 12 → S2, though S1 is first by code and seq."""
    stores = [E.StoreIn("S1", "DH24", 1), E.StoreIn("S2", "DH24", 2)]
    pack = E.PackIn(stores, [E.BinIn("X", "DH24", [E.RowIn("A", "C", "M", 10)])],
                    {("S1", "C"): 12, ("S2", "C"): 40}, {})
    for pick in ("BEST_FIT", "FIRST_FIT"):
        prep, res, _, _ = run(pack, THRESHOLD_START=75, STORE_PICK=pick)
        assert placed(prep, res)["X"][0] == "S2", pick


def test_tie_then_total_requirement_then_code():
    """Same demand for the bin's category: the bigger total requirement wins (S1, other category D);
    everything equal → store code, whatever the store-list seq says."""
    stores = [E.StoreIn("S2", "DH24", 1), E.StoreIn("S1", "DH24", 2)]
    bins = [E.BinIn("X", "DH24", [E.RowIn("A", "C", "M", 10)]), E.BinIn("Y", "DH24", [E.RowIn("B", "D", "M", 99)])]
    pack = E.PackIn(stores, bins, {("S1", "C"): 20, ("S1", "D"): 50, ("S2", "C"): 20}, {})
    prep, res, _, _ = run(pack, THRESHOLD_START=75)
    assert placed(prep, res)["X"][0] == "S1"
    pack = E.PackIn(stores, bins[:1], {("S1", "C"): 10, ("S2", "C"): 10}, {})
    prep, res, _, _ = run(pack, THRESHOLD_START=75)
    assert placed(prep, res)["X"][0] == "S1"


def test_store_first_serves_highest_demand_first():
    """Two stores both fit X: the store with the bigger total requirement is served first and takes
    it (the old store-list order would have given it to A). Total requirement counts only the
    categories the bins hold — B's D counts because bin Y holds D (Y fits nobody: 50 of 99)."""
    stores = [E.StoreIn("A", "DH24", 1), E.StoreIn("B", "DH24", 2)]
    bins = [E.BinIn("X", "DH24", [E.RowIn("A1", "C", "M", 10)]), E.BinIn("Y", "DH24", [E.RowIn("B1", "D", "M", 99)])]
    pack = E.PackIn(stores, bins, {("A", "C"): 10, ("B", "C"): 10, ("B", "D"): 50}, {})
    prep, res, _, _ = run(pack, STRATEGY="ONE_STORE_ALL_BINS", THRESHOLD_START=75)
    assert [prep.stores[i].st_cd for i in res.store_order] == ["B", "A"]
    assert placed(prep, res) == {"X": ("B", 75.0, 100.0)}


def test_blank_requirement_counts_as_zero():
    """A store with no / NULL requirement is served last and never receives a bin."""
    stores = [E.StoreIn("Z", "DH24", 1), E.StoreIn("S1", "DH24", 2)]
    pack = E.PackIn(stores, [E.BinIn("X", "DH24", [E.RowIn("A", "C", "M", 10)])],
                    {("Z", "C"): None, ("S1", "C"): 10}, {})
    prep, res, _, _ = run(pack, THRESHOLD_START=75)
    assert [prep.stores[i].st_cd for i in res.store_order] == ["S1", "Z"]
    assert placed(prep, res)["X"][0] == "S1"


def test_store_order_setting():
    assert settings()["STORE_ORDER"] == "REQ_DESC"
    assert settings(STORE_ORDER="SCOPE_SEQ")["STORE_ORDER"] == "REQ_DESC"      # legacy value still accepted
    with pytest.raises(ValueError):
        settings(STORE_ORDER="PRIORITY")


# ── R-7: the category remainder falls with every unit received ────────────
def test_phase_two_respects_size_phase_units():
    stores = [E.StoreIn("S1", "DH24", 1)]
    pack = E.PackIn(stores, [E.BinIn("X", "DH24", [E.RowIn("A", "TEES", "M", 10)]),
                             E.BinIn("Y", "DH24", [E.RowIn("B", "TEES", "L", 10)])],
                    req_mj={("S1", "TEES"): 10}, req_sz={("S1", "TEES", "M"): 10})
    prep, res, rows, st = run(pack, ALLOC_LEVEL="MAJ_CAT_SIZE", THRESHOLD_START=75)
    assert placed(prep, res) == {"X": ("S1", 75.0, 100.0)}
    [u] = res.unaligned
    assert prep.bins[u["bin_i"]].code == "Y" and u["reason"] == "REQ_TAKEN"
    assert rows[0]["PHASE"] == "SIZE" and rows[0]["ALLOC_KEY"] == key_sz("TEES", "M")


def test_size_level_matches_size():
    stores = [E.StoreIn("S1", "DH24", 1)]
    pack = E.PackIn(stores, [E.BinIn("X", "DH24", [E.RowIn("A", "TEES", "L", 10)])],
                    req_mj={("S1", "TEES"): 10}, req_sz={("S1", "TEES", "M"): 10})
    prep, res, _, _ = run(pack, ALLOC_LEVEL="SIZE", THRESHOLD_START=75)
    assert not res.aligned                           # size L is not wanted at size level
    prep, res, _, _ = run(pack, ALLOC_LEVEL="MAJ_CAT", THRESHOLD_START=75)
    assert len(res.aligned) == 1                     # the category is


# ── warehouse rule ──────────────────────────────────────────────────────────
def two_rdc_pack():
    """Only the DW01 store wants what the DH24 bin holds."""
    stores = [E.StoreIn("H1", "DH24", 1), E.StoreIn("W1", "DW01", 2)]
    bins = [E.BinIn("DH24-X", "DH24", [E.RowIn("A", "C", "M", 10)])]
    return E.PackIn(stores, bins, {("W1", "C"): 10, ("H1", "C"): 0}, {})


def test_same_rdc_never_crosses():
    prep, res, rows, st = run(two_rdc_pack(), rule="SAME", THRESHOLD_START=75)
    assert not res.aligned and res.unaligned[0]["reason"] == "NO_STORE_FOR_RDC"


def test_home_first_falls_back_and_any_crosses():
    prep, res, rows, _ = run(two_rdc_pack(), rule="HOME_FIRST", THRESHOLD_START=75)
    assert placed(prep, res)["DH24-X"][0] == "W1" and rows[0]["CROSS_RDC"] == 1
    prep, res, _, _ = run(two_rdc_pack(), rule="ANY", THRESHOLD_START=75)
    assert res.totals["cross_rdc_bins"] == 1


def test_home_first_prefers_home_when_eligible():
    pack = two_rdc_pack()
    pack.req_mj[("H1", "C")] = 8                      # home store now reaches 80 %
    prep, res, _, _ = run(pack, rule="HOME_FIRST", THRESHOLD_START=75)
    assert placed(prep, res)["DH24-X"][0] == "H1"     # though W1 would give 100 %


def test_warehouse_rule_required():
    with pytest.raises(ValueError):
        bba_settings.rule("")
    assert bba_settings.rule("same") == "SAME"


# ── guards ──────────────────────────────────────────────────────────────────
def test_max_bins_per_store():
    stores = [E.StoreIn("S1", "DH24", 1)]
    bins = [E.BinIn(f"X{i}", "DH24", [E.RowIn("A", "C", "M", 10)]) for i in range(3)]
    pack = E.PackIn(stores, bins, {("S1", "C"): 100}, {})
    prep, res, rows, st = run(pack, THRESHOLD_START=75, MAX_BINS_PER_STORE=2)
    assert len(res.aligned) == 2 and res.unaligned[0]["reason"] == "STORE_CAPS"
    assert all(c["ok"] for c in E.checks(prep, res, rows, st, "SAME"))


def test_max_store_excess():
    stores = [E.StoreIn("S1", "DH24", 1)]
    bins = [E.BinIn("X", "DH24", [E.RowIn("A", "C", "M", 8), E.RowIn("B", "D", "M", 2)])]   # 80 % fit, 20 % excess
    pack = E.PackIn(stores, bins, {("S1", "C"): 100}, {})
    prep, res, _, _ = run(pack, THRESHOLD_START=75, MAX_STORE_EXCESS_PCT=10)
    assert not res.aligned and res.unaligned[0]["reason"] == "STORE_CAPS"
    prep, res, _, _ = run(pack, THRESHOLD_START=75, MAX_STORE_EXCESS_PCT=25)
    assert len(res.aligned) == 1


def test_small_bins_never_move():
    pack = worked_pack()
    prep, res, _, _ = run(pack, THRESHOLD_START=75, MIN_BIN_QTY=25)
    assert "B2" not in placed(prep, res)
    assert {prep.bins[u["bin_i"]].code: u["reason"] for u in res.unaligned}["B2"] == "SMALL_BIN"


def test_unmapped_units_count_in_the_total():
    stores = [E.StoreIn("S1", "DH24", 1)]
    pack = E.PackIn(stores, [E.BinIn("X", "DH24", [E.RowIn("A", "C", "M", 7), E.RowIn("Z", "#UNMAPPED", "A", 3)])],
                    {("S1", "C"): 50}, {})
    prep, res, _, _ = run(pack, THRESHOLD_START=75)
    assert not res.aligned                            # 7 of 10 = 70 %
    prep, res, _, _ = run(pack, THRESHOLD_START=70)
    assert placed(prep, res)["X"][2] == 70.0


def test_no_demand_key():
    stores = [E.StoreIn("S1", "DH24", 1)]
    pack = E.PackIn(stores, [E.BinIn("X", "DH24", [E.RowIn("A", "BAGS", "A", 10)])], {("S1", "C"): 50}, {})
    _, res, _, _ = run(pack, THRESHOLD_START=75)
    assert res.unaligned[0]["reason"] == "NO_DEMAND_KEY"


# ── log, simulate, ceiling ──────────────────────────────────────────────────
def test_log_top_n_marks_the_chosen_store():
    prep, res, _, _ = run(worked_pack(), THRESHOLD_START=75, LOG_MODE="TOP_N", LOG_TOP_N=5)
    first = [r for r in E.log_rows(prep, res) if r["BIN"] == "B1" and r["PASS_NO"] == 1]
    assert [(r["ST_CD"], r["RANK_NO"], r["IS_CHOSEN"]) for r in first] == [("HC02", 1, 1), ("HB05", 2, 0), ("HD22", 3, 0)]
    assert first[1]["IS_ELIGIBLE"] == 1 and first[1]["CONT_PCT"] == 75.0


def test_simulate_and_ceiling():
    prep = E.Prepared(worked_pack())
    st = settings(THRESHOLD_START=75)
    sweep = E.simulate(prep, st, "SAME", levels=(90, 75, 70, 50))
    # at 90 % B2 goes to HC02 (100 %) and B4 to HB05 (90 %); at 75 % B1 takes HC02's TEES first
    assert [r["bins_aligned"] for r in sweep] == [2, 2, 3, 3]
    ceil = E.ceiling(prep, st, "SAME", levels=(90, 75, 30))
    assert [x["bins"] for x in ceil["levels"]] == [2, 3, 4]       # B2, B4 100 % (HC02), B1 82.5, B3 33.3


# ── R-12 determinism ────────────────────────────────────────────────────────
def test_deterministic_with_seed():
    a = run(random_pack(7), STORE_ORDER="RANDOM", RANDOM_SEED=42, THRESHOLD_START=60)
    b = run(random_pack(7), STORE_ORDER="RANDOM", RANDOM_SEED=42, THRESHOLD_START=60)
    assert a[2] == b[2]


# ── invariants on random packs, every combination ───────────────────────────
def random_pack(seed: int) -> E.PackIn:
    rnd = random.Random(seed)
    cats = [f"C{i}" for i in range(8)]
    sizes = ["S", "M", "L", "A"]
    stores = [E.StoreIn(f"S{i:02d}", rnd.choice(["DH24", "DW01"]), i + 1) for i in range(25)]
    req_mj, req_sz = {}, {}
    for s in stores:
        for c in rnd.sample(cats, 5):
            tot = 0
            for z in sizes:
                v = rnd.choice([0, 0, 2, 5, 9, 14])
                req_sz[(s.st_cd, c, z)] = v
                tot += v
            req_mj[(s.st_cd, c)] = tot + rnd.choice([0, 3])
    bins = []
    for i in range(120):
        rows = [E.RowIn(f"A{j}", rnd.choice(cats), rnd.choice(sizes), rnd.randint(1, 12)) for j in range(rnd.randint(1, 5))]
        if rnd.random() < 0.05:
            rows.append(E.RowIn("Z", "#UNMAPPED", "A", 2))
        bins.append(E.BinIn(f"{'DH24' if i % 3 else 'DW01'}-B{i:03d}", "DH24" if i % 3 else "DW01", rows))
    return E.PackIn(stores, bins, req_mj, req_sz)


COMBOS = list(itertools.product(("ONE_BIN_ALL_STORES", "ONE_STORE_ALL_BINS"), ("MAJ_CAT", "SIZE", "MAJ_CAT_SIZE"),
                                ("FIXED", "CASCADING"), ("SAME", "HOME_FIRST", "ANY"), ("BEST_FIT", "FIRST_FIT")))


@pytest.mark.parametrize("strategy,level,pattern,rule,pick", COMBOS)
def test_invariants_every_combination(strategy, level, pattern, rule, pick):
    prep, res, rows, st = run(random_pack(3), rule=rule, STRATEGY=strategy, ALLOC_LEVEL=level, THRESHOLD_PATTERN=pattern,
                              THRESHOLD_START=80, THRESHOLD_MIN=50, THRESHOLD_STEP=10, STORE_PICK=pick,
                              BIN_ORDER="QTY_DESC", MAX_BINS_PER_STORE=6, MAX_STORE_EXCESS_PCT=40)
    bad = [c for c in E.checks(prep, res, rows, st, rule) if not c["ok"]]
    assert not bad, bad
    assert res.totals["bins_aligned"] + res.totals["bins_unaligned"] == prep.B
    assert res.totals["qty_aligned"] == sum(r["QTY"] for r in rows)
    assert res.totals["qty_excess"] == sum(r["EXCESS"] for r in rows)
    assert {u["reason"] for u in res.unaligned} <= set(E.REASONS)


# ── keys ────────────────────────────────────────────────────────────────────
def test_keys():
    assert key_sz(" m_tees ", "") == "M_TEES|A" and key_sz("M_TEES", "na") == "M_TEES|A"
    assert has_prefix("B-M_TEES_HS") and not has_prefix("M_TEES_HS")
    assert strip_matnr("000001134113788006") == "1134113788006"


def test_settings_validation():
    with pytest.raises(ValueError):
        settings(THRESHOLD_PATTERN="CASCADING", THRESHOLD_START=60, THRESHOLD_MIN=70)
    assert settings(THRESHOLD_START=60)["THRESHOLD_START"] == 60     # fixed: the minimum is not used
    with pytest.raises(ValueError):
        settings(STRATEGY="ROUND_ROBIN")


def test_inventory_settings_from_p0_findings():
    """D1: storage type per RDC + bin type G1; D2: VERME; data up to 26 h old."""
    d = bba_settings.defaults()
    assert bba_settings.rdc_lgtyp(d["INV_RDC_LGTYP"]) == {"DH24": ["E01"], "DW01": ["E03"]}
    assert bba_settings.bin_types(d["INV_BIN_TYPE_LIST"]) == ["G1"]
    assert bba_settings.bin_types("*") == []                          # * = any bin type
    assert (d["INV_QTY_BASIS"], d["INV_MAX_AGE_HRS"], d["INV_LQUA_TABLE"]) == ("VERME", 26.0, "SAP_LQUA_BBA")
    assert settings(INV_RDC_LGTYP="dh24:e01; dw01 : e03, DH24:E01")["INV_RDC_LGTYP"] == "DH24:E01,DW01:E03"
    with pytest.raises(ValueError):
        settings(INV_RDC_LGTYP="E01")                                 # no RDC
    assert settings(INV_BIN_TYPE_LIST="g1, F1")["INV_BIN_TYPE_LIST"] == "G1,F1"


def test_parse_sap_stamp():
    from datetime import timezone
    a = parse_ts("2026-10-15 12:32:56.123 -0700")
    assert a and a.astimezone(timezone.utc).isoformat().startswith("2026-10-15T19:32:56.123")
    assert parse_ts("2026-10-15T12:32:56-07:00") == parse_ts("2026-10-15 19:32:56 Z")
    assert parse_ts("2026-10-15 12:32:56") is None                    # no zone → not trusted
    assert parse_ts("") is None and parse_ts("junk") is None
