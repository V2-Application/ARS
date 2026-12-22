"""
Stage B: size 'A' / 'NA' is a single-size option — CONT 100 % in an
SZ_APPLICABLE='Y' MAJ_CAT (rule_engine_new._stage_b_full_option_sizes) — on a
REAL SQL Server.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_alloc_full_option_size_sqlserver.py -v

Everything lives in session temp tables (#...) — nothing persists.

Driver: batch 20261103_100312_745 — 847 size-'A' options in 'Y' MAJ_CATs
(IBW_B_SUIT 74, JBW_SWEATER_FS 19, ...) on 84,645 store rows, all CONT 0:
Master_CONT_SZ keeps 'A' at 0 and the 'CO' row only fills an empty store curve.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.services import rule_engine_new as rne  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

COLS = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ", "FNL_Q", "CONT", "OPT_MBQ", "OPT_MBQ_WH"]


@pytest.fixture()
def conn():
    eng = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), poolclass=StaticPool)
    with eng.connect() as c:
        c.execute(text("""
            CREATE TABLE #alloc (
                WERKS NVARCHAR(20), MAJ_CAT NVARCHAR(200), GEN_ART_NUMBER BIGINT, CLR NVARCHAR(200),
                VAR_ART NVARCHAR(40), SZ NVARCHAR(50), FNL_Q FLOAT, CONT FLOAT,
                OPT_MBQ FLOAT, OPT_MBQ_WH FLOAT, SZ_MBQ FLOAT, SZ_MBQ_WH FLOAT,
                SZ_STK FLOAT, SZ_REQ FLOAT, SZ_REQ_WH FLOAT)"""))
        c.execute(text("CREATE TABLE #gh (MAJ_CAT NVARCHAR(200), SZ_APPLICABLE NVARCHAR(5))"))
        # Master › Size A Articles list (Master_ALC_INPUT_SZ_A_VAR_ART)
        c.execute(text("CREATE TABLE #sza (VAR_ART BIGINT NOT NULL PRIMARY KEY, REMARKS NVARCHAR(100), "
                       "FROM_DATE DATE NULL, TO_DATE DATE NULL, STATUS NVARCHAR(10) NULL)"))
        c.commit()
        yield c
    eng.dispose()


def _load(c, rows, gh=(), listed=()):
    c.execute(text("TRUNCATE TABLE #alloc"))
    c.execute(text("TRUNCATE TABLE #gh"))
    c.execute(text("TRUNCATE TABLE #sza"))
    for v in listed:
        e = v if isinstance(v, dict) else {"v": v}
        c.execute(text("INSERT INTO #sza (VAR_ART, FROM_DATE, TO_DATE, STATUS) VALUES (:v, :f, :t, :s)"),
                  {"v": e["v"], "f": e.get("f"), "t": e.get("t"), "s": e.get("s")})
    for r in rows:
        c.execute(text(f"INSERT INTO #alloc ({', '.join(COLS)}) VALUES ({', '.join(':' + k for k in COLS)})"),
                  {k: r.get(k) for k in COLS})
    for mc, flag in gh:
        c.execute(text("INSERT INTO #gh VALUES (:m, :f)"), {"m": mc, "f": flag})
    c.commit()


def _read(c):
    return {(r.WERKS, r.VAR_ART): r for r in c.execute(text(
        "SELECT WERKS, VAR_ART, SZ, CONT, SZ_MBQ, SZ_REQ FROM #alloc ORDER BY WERKS, VAR_ART")).fetchall()}


def _row(var, sz, cont, fnl=100.0, werks="HN60", mc="IBW_B_SUIT", ga=1132600101, clr="NAVY", mbq=6.0):
    return {"WERKS": werks, "MAJ_CAT": mc, "GEN_ART_NUMBER": ga, "CLR": clr, "VAR_ART": var, "SZ": sz,
            "FNL_Q": fnl, "CONT": cont, "OPT_MBQ": mbq, "OPT_MBQ_WH": mbq}


def test_single_size_a_option_takes_full_option_mbq(conn):
    _load(conn, [_row("1132600101001", "A", None)], gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    rne._stage_b_fill_targets(conn, "#alloc", "ZZ_NO_VAR_GRID")
    got = _read(conn)[("HN60", "1132600101001")]
    assert got.CONT == pytest.approx(1.0)
    assert got.SZ_MBQ == 6 and got.SZ_REQ == 6                    # the whole OPT_MBQ, no store stock


def test_na_and_case_and_spaces_count_as_full_option(conn):
    _load(conn, [_row("1", " na ", 0.0, ga=1), _row("2", "a", 0.0, ga=2)], gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    assert [r.CONT for r in _read(conn).values()] == [pytest.approx(1.0), pytest.approx(1.0)]


def test_master_value_is_overwritten(conn):
    # A store curve listing 'A' beside the MAJ_CAT's real sizes gave the option 5 %.
    _load(conn, [_row("1132600101001", "A", 0.05)], gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    assert _read(conn)[("HN60", "1132600101001")].CONT == pytest.approx(1.0)


def test_two_a_variants_share_100_percent_by_stock(conn):
    _load(conn, [_row("V1", "A", 0.0, fnl=300.0), _row("V2", "NA", 0.0, fnl=100.0)], gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    assert got[("HN60", "V1")].CONT == pytest.approx(0.75) and got[("HN60", "V2")].CONT == pytest.approx(0.25)


def test_two_a_variants_without_stock_split_evenly(conn):
    _load(conn, [_row("V1", "A", 0.0, fnl=0.0), _row("V2", "A", 0.0, fnl=0.0)], gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    assert [r.CONT for r in _read(conn).values()] == [pytest.approx(0.5), pytest.approx(0.5)]


def test_a_beside_real_sizes_ships_100_and_sizes_keep_their_plan(conn):
    # HB13 / IGW_JKT_FS 1135100701 BIS_BEG, OPT_MBQ 14: variant 001 has no size in
    # the master (1,344 pcs at DH24); the real sizes keep the store curve.
    rows = [_row("1135100701001", "A", 0.0, fnl=1344.0, werks="HB13", mc="IGW_JKT_FS", ga=1135100701, mbq=14.0),
            _row("1135100701002", "6-12M", 0.2201, fnl=268.0, werks="HB13", mc="IGW_JKT_FS", ga=1135100701, mbq=14.0),
            _row("1135100701003", "12-18M", 0.2343, fnl=225.0, werks="HB13", mc="IGW_JKT_FS", ga=1135100701, mbq=14.0),
            _row("1135100701004", "18-24M", 0.5456, fnl=781.0, werks="HB13", mc="IGW_JKT_FS", ga=1135100701, mbq=14.0)]
    _load(conn, rows, gh=[("IGW_JKT_FS", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    rne._stage_b_fill_targets(conn, "#alloc", "ZZ_NO_VAR_GRID")
    got = {k[1]: v for k, v in _read(conn).items()}
    assert got["1135100701001"].CONT == pytest.approx(1.0) and got["1135100701001"].SZ_MBQ == 14
    assert [got[r["VAR_ART"]].CONT for r in rows[1:]] == [0.2201, 0.2343, 0.5456]
    assert [got[r["VAR_ART"]].SZ_MBQ for r in rows[1:]] == [3, 3, 8]


def test_a_and_na_beside_real_sizes_share_one_100_percent(conn):
    rows = [_row("V1", "A", 0.0, fnl=300.0), _row("V2", "NA", 0.0, fnl=100.0), _row("V3", "M", 0.6, fnl=50.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    assert got[("HN60", "V1")].CONT == pytest.approx(0.75) and got[("HN60", "V2")].CONT == pytest.approx(0.25)
    assert got[("HN60", "V3")].CONT == 0.6


def test_size_not_applicable_groups_are_left_to_the_renormalize(conn):
    _load(conn, [_row("1", "A", 0.5)], gh=[("LS_CLUTCHERS", "N")])
    conn.execute(text("UPDATE #alloc SET MAJ_CAT = 'LS_CLUTCHERS'"))
    conn.commit()
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    assert _read(conn)[("HN60", "1")].CONT == 0.5


def test_maj_cat_missing_from_hierarchy_counts_as_y(conn):
    _load(conn, [_row("1", "A", None, mc="NEW_CAT")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    assert _read(conn)[("HN60", "1")].CONT == pytest.approx(1.0)


def test_each_store_and_option_is_its_own_group(conn):
    rows = [_row("1", "A", 0.0, werks="HN60"), _row("1", "A", 0.0, werks="HO31"),
            _row("2", "A", 0.0, ga=1132600102), _row("3", "M", 0.4, ga=1132600103)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_full_option_sizes(conn, "#alloc", hierarchy_table="#gh")
    got = _read(conn)
    assert got[("HN60", "1")].CONT == pytest.approx(1.0) and got[("HO31", "1")].CONT == pytest.approx(1.0)
    assert got[("HN60", "2")].CONT == pytest.approx(1.0)
    assert got[("HN60", "3")].CONT == 0.4                         # a sized option keeps its curve


# ── Size A list (Master › Size A Articles, 2026-11-04) ───────────────────────
# A listed VAR_ART counts as size 'A' whatever its size: it joins its option's
# 'A' / 'NA' rows in the one 100 %; unlisted sizes keep their plan.

def _full(c):
    rne._stage_b_full_option_sizes(c, "#alloc", hierarchy_table="#gh", var_art_table="#sza")


def test_listed_size_ships_its_own_100_and_other_sizes_keep_plan(conn):
    rows = [_row("1132600101001", "S", 0.3, mbq=10.0), _row("1132600101002", "M", 0.4, mbq=10.0),
            _row("1132600101003", "L", 0.3, mbq=10.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")], listed=[1132600101002])
    _full(conn)
    rne._stage_b_fill_targets(conn, "#alloc", "ZZ_NO_VAR_GRID")
    got = {k[1]: v for k, v in _read(conn).items()}
    assert got["1132600101002"].CONT == pytest.approx(1.0) and got["1132600101002"].SZ_MBQ == 10
    assert (got["1132600101001"].CONT, got["1132600101003"].CONT) == (0.3, 0.3)
    assert (got["1132600101001"].SZ_MBQ, got["1132600101003"].SZ_MBQ) == (3, 3)


def test_whole_option_listed_shares_one_100_by_stock(conn):
    rows = [_row("11", "S", 0.5, fnl=100.0), _row("12", "M", 0.5, fnl=300.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")], listed=[11, 12])
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "11")].CONT == pytest.approx(0.25) and got[("HN60", "12")].CONT == pytest.approx(0.75)


def test_listed_and_a_variant_share_one_100(conn):
    rows = [_row("21", "A", 0.0, fnl=100.0), _row("22", "M", 0.4, fnl=100.0), _row("23", "L", 0.6, fnl=50.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")], listed=[22])
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "21")].CONT == pytest.approx(0.5) and got[("HN60", "22")].CONT == pytest.approx(0.5)
    assert got[("HN60", "23")].CONT == 0.6


def test_listed_in_size_not_applicable_maj_cat_still_takes_100(conn):
    # the list is an explicit choice, so it applies in 'N' MAJ_CATs too; an unlisted
    # 'A' row there is still left to the renormalize
    rows = [_row("31", "S", 0.5, mc="LS_CLUTCHERS"), _row("32", "M", 0.5, mc="LS_CLUTCHERS"),
            _row("33", "A", 0.5, mc="LS_CLUTCHERS", ga=1132600199)]
    _load(conn, rows, gh=[("LS_CLUTCHERS", "N")], listed=[32])
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "32")].CONT == pytest.approx(1.0)
    assert got[("HN60", "31")].CONT == 0.5 and got[("HN60", "33")].CONT == 0.5


def test_empty_list_changes_nothing(conn):
    rows = [_row("41", "S", 0.3), _row("42", "A", 0.0, ga=1132600142)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")])
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "41")].CONT == 0.3 and got[("HN60", "42")].CONT == pytest.approx(1.0)


def test_listed_variant_is_left_out_of_the_shared_size_split(conn):
    # two variants hold size M; the listed one ships as size A, the other keeps the whole M share
    rows = [_row("51", "M", 0.4, fnl=100.0), _row("52", "M", 0.4, fnl=300.0), _row("53", "L", 0.6, fnl=50.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")], listed=[52])
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh", var_art_table="#sza")
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "51")].CONT == pytest.approx(0.4) and got[("HN60", "52")].CONT == pytest.approx(1.0)
    assert got[("HN60", "53")].CONT == 0.6


def test_shared_size_split_unchanged_without_a_list(conn):
    rows = [_row("61", "M", 0.4, fnl=100.0), _row("62", "M", 0.4, fnl=300.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")])
    rne._stage_b_split_shared_sizes(conn, "#alloc", hierarchy_table="#gh", var_art_table="#sza")
    got = _read(conn)
    assert got[("HN60", "61")].CONT == pytest.approx(0.1) and got[("HN60", "62")].CONT == pytest.approx(0.3)


def test_listed_variant_takes_100_at_every_store(conn):
    rows = [_row("71", "S", 0.5, werks="HN60"), _row("72", "M", 0.5, werks="HN60"),
            _row("71", "S", 0.2, werks="HO31"), _row("72", "M", 0.8, werks="HO31")]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")], listed=[72])
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "72")].CONT == pytest.approx(1.0) and got[("HO31", "72")].CONT == pytest.approx(1.0)
    assert got[("HN60", "71")].CONT == 0.5 and got[("HO31", "71")].CONT == 0.2


# ── Size A list period (2026-11-04): only entries in effect on the run day ────

def _days(n):
    from datetime import timedelta
    from app.core.ist_time import now_ist
    return now_ist().date() + timedelta(days=n)


@pytest.mark.parametrize("entry, applies", [
    ({"f": None, "t": None, "s": None}, True),                  # open period
    ({"f": "TODAY", "t": "TODAY", "s": "ACTIVE"}, True),        # from = to = today
    ({"f": -5, "t": 10, "s": "ACTIVE"}, True),
    ({"f": 1, "t": None, "s": "ACTIVE"}, False),                # starts tomorrow (scheduled)
    ({"f": -10, "t": -1, "s": "ACTIVE"}, False),               # To date passed (expired)
    ({"f": -10, "t": None, "s": "ENDED"}, False),              # ended at stock end
])
def test_only_entries_in_effect_today_apply(conn, entry, applies):
    d = lambda x: _days(0) if x == "TODAY" else (None if x is None else _days(x))   # noqa: E731
    rows = [_row("81", "S", 0.4, mbq=10.0), _row("82", "M", 0.6, mbq=10.0)]
    _load(conn, rows, gh=[("IBW_B_SUIT", "Y")], listed=[{"v": 82, "f": d(entry["f"]), "t": d(entry["t"]), "s": entry["s"]}])
    _full(conn)
    got = _read(conn)
    assert got[("HN60", "82")].CONT == (pytest.approx(1.0) if applies else 0.6)
    assert got[("HN60", "81")].CONT == 0.4
