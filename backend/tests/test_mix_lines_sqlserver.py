"""
MIX lines by MIX-LINE AGGREGATION (option slot plan Phase 2) on a REAL SQL Server.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_mix_lines_sqlserver.py -v

Session #temp tables only — nothing persists. Runs listing Part 3.7 in the
same order as listing.py with the same SQL (app/services/mix_lines.py), then
the MIX factor stamp and the Part 4 pre-resolve from #lst_mp. Checks:
  * MAJ only = today's lines (1 per store × MAJ_CAT, RNG_SEG blank).
  * MAJ + RNG = 1 line per store × MAJ_CAT × RNG_SEG, matching a direct count
    of the MIX options by segment; pieces per store × MAJ_CAT the same in
    every mode.
  * Each = no merge.
  * Every non-MIX row is identical in all three modes (allocation only ever
    reads non-MIX rows, so shipped pieces cannot change).
  * HN42 YBW_PYJAMA (blueprint, run 20261201_165106_097): P 14 + V 16 + E 1 =
    31 MIX pieces at listing; with the 3 top-ups that end below display
    (P 2 designs 3 pcs, V 1 design 3 pcs — added by the slot step's end
    recount, Phase 3) the blueprint's 37 pieces by segment: P 17, V 19, E 1.
  * Pre-resolve keeps a MIX line's segment; MIX_F per category else default.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import mix_factor as mf  # noqa: E402
from app.services import mix_lines as ml  # noqa: E402
from app.services.listing_mp_lookup import mp_set_parts, mp_update_sql  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

LST = "#lst"
NUM_COLS = ["0001", "L-7 DAYS SALE-Q", "STK_TTL", "STR", "LISTING"]   # summed on MIX lines

# product master stand-in (#lst_mp): article → (RNG_SEG, MERGE_RNG_SEG)
MP = {}
# listing rows: (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR, STK_TTL, OPT_TYPE)
ROWS = []


def _add(werks, mc, art, clr, stk, opt, seg="__none__", merge=None):
    ROWS.append((werks, mc, art, clr, float(stk), opt))
    if seg != "__none__":
        MP[art] = (seg, merge)


# HN42 YBW_PYJAMA — blueprint 1-Dec wall (ACS_D 12)
for i, q in enumerate((5, 4, 3, 2)):                       # P: 4 leftover designs, 14 pcs
    _add("HN42", "YBW_PYJAMA", 1131100100 + i, "A_MIX", q, "MIX", "P", "PSP")
for i, q in enumerate((2, 2, 2, 2, 2, 2, 1, 1, 1, 1)):     # V: 10 leftover designs, 16 pcs
    _add("HN42", "YBW_PYJAMA", 1131100200 + i, "NAVY", q, "MIX", "V", "EV")
_add("HN42", "YBW_PYJAMA", 1131100300, "BLK", 1, "MIX", "E", "EV")              # E: 1 design, 1 pc
for i in range(6):                                          # live designs (L)
    _add("HN42", "YBW_PYJAMA", 1131101000 + i, "RED", 12, "L", "P", "PSP")
_add("HN42", "YBW_PYJAMA", 1131096824, "ECRU", 9, "RL", "P", "PSP")
TOPUPS = [(1131097001, "P", 1), (1131097002, "P", 2), (1131097003, "V", 3)]      # TBC below display at the end
for art, seg, q in TOPUPS:
    _add("HN42", "YBW_PYJAMA", art, "GREY", q, "TBC", seg, "PSP" if seg == "P" else "EV")
_add("HN42", "YBW_PYJAMA", 1131104032, "PINK", 0, "TBL", "V", "EV")
# HO20 M_JEANS — four segments, one article missing from the master, one with a blank segment
for art, seg, q in ((2001, "E", 3), (2002, "E", 4), (2003, "V", 2), (2004, "P", 6), (2005, "SP", 1)):
    _add("HO20", "M_JEANS", art, "BLU", q, "MIX", seg, "EV" if seg in ("E", "V") else "PSP")
_add("HO20", "M_JEANS", 2006, "BLU", 5, "MIX")                        # not in the master → RNG_SEG NULL
_add("HO20", "M_JEANS", 2007, "BLU", 2, "MIX", None, None)            # blank in the master → 'NA'
_add("HO20", "M_JEANS", 2010, "BLK", 30, "RL", "V", "EV")
# HA13 — no MIX at all
_add("HA13", "M_K_SHIRT_HS", 3001, "WHT", 20, "RL", "E", "EV")

CALC = [("HN42", "YBW_PYJAMA", 12.0, 14.0), ("HO20", "M_JEANS", 10.0, 7.0), ("HA13", "M_K_SHIRT_HS", 18.0, 7.0)]
CAT_F = {"M_JEANS": 1.5}


@pytest.fixture(scope="module")
def conn():
    from sqlalchemy import create_engine
    eng = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))
    c = eng.connect()
    yield c
    c.close()
    eng.dispose()


def _run(conn, sql, params=None):
    from app.utils.db_helpers import run_sql
    run_sql(conn, sql, params or {})


def _rows(conn, sql):
    from sqlalchemy import text
    return [tuple(r) for r in conn.execute(text(sql)).fetchall()]


def _setup(conn, article0_seg=None):
    for t in (LST, "#calc", "#lst_mp", "#mix_agg", "#mix_seg"):
        _run(conn, f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
    _run(conn, f"""CREATE TABLE {LST} (
        [WERKS] NVARCHAR(50), [RDC] NVARCHAR(50), [MAJ_CAT] NVARCHAR(100), [GEN_ART_NUMBER] BIGINT NULL,
        [CLR] NVARCHAR(100), [0001] FLOAT NULL DEFAULT 0, [L-7 DAYS SALE-Q] FLOAT NULL DEFAULT 0,
        [STK_TTL] FLOAT NULL DEFAULT 0, [STR] FLOAT NULL DEFAULT 0, [IS_NEW] BIT NOT NULL DEFAULT 0,
        [OPT_TYPE] NVARCHAR(10) NULL, [ST_STATUS] NVARCHAR(50) NULL, [GEN_ART_DESC] NVARCHAR(500) NULL,
        [ACS_D] FLOAT NULL, [ALC_D] FLOAT NULL, [LISTING] FLOAT NULL)""")
    for w, mc, art, clr, stk, opt in ROWS:
        _run(conn, f"INSERT INTO {LST} ([WERKS],[RDC],[MAJ_CAT],[GEN_ART_NUMBER],[CLR],[0001],[L-7 DAYS SALE-Q],"
                   f"[STK_TTL],[STR],[OPT_TYPE],[ACS_D],[ALC_D],[LISTING]) "
                   f"VALUES (:w,'DW01',:mc,:a,:c,:s,1,:s,1,:o,NULL,NULL,1)",
             {"w": w, "mc": mc, "a": art, "c": clr, "s": stk, "o": opt})
    _run(conn, "CREATE TABLE #calc ([ST_CD] NVARCHAR(50), [MAJ_CAT] NVARCHAR(100), [ACS_D] FLOAT, [ALC_D] FLOAT)")
    for st, mc, a, s in CALC:
        _run(conn, "INSERT INTO #calc VALUES (:st,:mc,:a,:s)", {"st": st, "mc": mc, "a": a, "s": s})
    _run(conn, "CREATE TABLE #lst_mp ([ARTICLE_NUMBER] BIGINT NOT NULL PRIMARY KEY, "
               "[RNG_SEG] NVARCHAR(200) NULL, [MERGE_RNG_SEG] NVARCHAR(200) NULL)")
    for art, (seg, merge) in MP.items():
        _run(conn, "INSERT INTO #lst_mp VALUES (:a, :s, :m)", {"a": art, "s": seg, "m": merge})
    if article0_seg is not None:   # a master row for article 0 (only by accident on prod)
        _run(conn, "INSERT INTO #lst_mp VALUES (0, :s, :s)", {"s": article0_seg})


def _part37_and_4(conn, mode, cats=CAT_F, article0_seg=None):
    """listing.py Part 3.7 (+ MIX_F) and the Part 4 pre-resolve, in the run's order."""
    _setup(conn, article0_seg)
    mode, _ = ml.normalise_mode(mode)
    by_seg = False
    if mode != "each":
        seg_src = None
        if ml.by_segment(mode):
            for sql in ml.seg_lookup_statements(LST, "#lst_mp"):
                _run(conn, sql)
            seg_src = "#lst_mp"
        parts = ml.staging_parts(seg_src is not None)
        sum_sel = ", " + ", ".join(f"SUM(ISNULL([L].[{c}], 0)) AS [{c}]" for c in NUM_COLS)
        calc_join = "LEFT JOIN #calc C ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]"
        _run(conn, ml.staging_select_sql(LST, "#mix_agg", "MAX(TRY_CAST(C.[ACS_D] AS FLOAT))",
                                         "MAX(TRY_CAST(C.[ALC_D] AS FLOAT))", "", parts, sum_sel, calc_join))
        _run(conn, f"DELETE FROM [{LST}] WHERE [OPT_TYPE] = 'MIX'")
        ins = ["WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "GEN_ART_DESC", "IS_NEW", "OPT_TYPE",
               "ACS_D", "ALC_D"]
        if seg_src:
            _run(conn, f"ALTER TABLE [{LST}] ADD [RNG_SEG] NVARCHAR(200) NULL")
            ins.append("RNG_SEG")
        ins += NUM_COLS
        cols = ", ".join(f"[{c}]" for c in ins)
        _run(conn, f"INSERT INTO [{LST}] ({cols}) SELECT {cols} FROM #mix_agg")
        _run(conn, "DROP TABLE #mix_agg")
        if seg_src:
            _run(conn, ml.drop_sql())
            by_seg = True
        assert _rows(conn, ml.dupes_sql(LST, by_seg)) == [(0,)]
    mf.stamp(conn, _run, LST, 1.2, cats)
    # Part 4 pre-resolve: RNG_SEG / MERGE_RNG_SEG onto the listing from #lst_mp
    for c in ("RNG_SEG", "MERGE_RNG_SEG"):
        try:
            _run(conn, f"ALTER TABLE [{LST}] ADD [{c}] NVARCHAR(200) NULL")
        except Exception:
            conn.rollback()
    sets = mp_set_parts({"RNG_SEG", "MERGE_RNG_SEG"}, {"RNG_SEG": "nvarchar", "MERGE_RNG_SEG": "nvarchar"},
                        {"RNG_SEG": "RNG_SEG", "MERGE_RNG_SEG": "MERGE_RNG_SEG"},
                        keep_on_mix=(("RNG_SEG",) if by_seg else ()))
    _run(conn, mp_update_sql(LST, sets, False))


def _mix_lines(conn):
    return sorted(_rows(conn, f"SELECT [WERKS], [MAJ_CAT], ISNULL([RNG_SEG], '<NULL>'), [STK_TTL], [ACS_D], "
                              f"[GEN_ART_NUMBER], [CLR], [MIX_F] FROM {LST} WHERE [OPT_TYPE] = 'MIX'"))


def _non_mix(conn):
    return sorted(_rows(conn, f"SELECT [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [STK_TTL], [STR], "
                              f"[OPT_TYPE], [RNG_SEG], [MERGE_RNG_SEG], [MIX_F] FROM {LST} "
                              f"WHERE [OPT_TYPE] <> 'MIX'"))


def _direct_count():
    """MIX pieces by store × MAJ_CAT × segment straight from the fixture."""
    out = {}
    for w, mc, art, _c, stk, opt in ROWS:
        if opt != "MIX":
            continue
        seg = (MP[art][0] or "NA") if art in MP else "<NULL>"
        k = (w, mc, seg)
        out[k] = (out.get(k, (0, 0))[0] + stk, out.get(k, (0, 0))[1] + 1)
    return out


def _by_store_cat(lines):
    out = {}
    for w, mc, _seg, stk, *_ in lines:
        out[(w, mc)] = out.get((w, mc), 0) + stk
    return out


def test_maj_only_is_todays_lines(conn):
    _part37_and_4(conn, "st_maj")
    lines = _mix_lines(conn)
    assert [(w, mc, seg, stk) for w, mc, seg, stk, *_ in lines] == [
        ("HN42", "YBW_PYJAMA", "<NULL>", 31.0), ("HO20", "M_JEANS", "<NULL>", 23.0)]
    assert {(r[4], r[5], r[6]) for r in lines} == {(12.0, 0, "MIX"), (10.0, 0, "MIX")}


def test_maj_rng_one_line_per_segment_matches_a_direct_count(conn):
    _part37_and_4(conn, "st_maj_rng")
    lines = _mix_lines(conn)
    got = {(w, mc, seg): stk for w, mc, seg, stk, *_ in lines}
    direct = _direct_count()
    assert set(got) == set(direct)                                   # one line per segment, no more
    assert got == {k: v[0] for k, v in direct.items()}               # pieces per segment
    assert got[("HO20", "M_JEANS", "NA")] == 2.0                     # blank in the master → NA
    assert got[("HO20", "M_JEANS", "<NULL>")] == 5.0                 # not in the master → NULL
    assert all(r[5] == 0 and r[6] == "MIX" for r in lines)           # still MIX lines (article 0)


def test_hn42_ybw_pyjama_by_segment(conn):
    _part37_and_4(conn, "st_maj_rng")
    hn42 = {seg: stk for w, mc, seg, stk, *_ in _mix_lines(conn) if w == "HN42"}
    assert hn42 == {"P": 14.0, "V": 16.0, "E": 1.0}                  # 31 pieces at listing, 3 lines
    designs = {seg: n for (w, _mc, seg), (_s, n) in _direct_count().items() if w == "HN42"}
    assert designs == {"P": 4, "V": 10, "E": 1}
    # the slot step's end recount adds the top-ups that end below display (Phase 3)
    end = dict(hn42)
    for _art, seg, q in TOPUPS:
        end[seg] += q
    assert end == {"P": 17.0, "V": 19.0, "E": 1.0} and sum(end.values()) == 37.0


def test_pieces_and_non_mix_rows_identical_in_every_mode(conn):
    seen = {}
    for mode in ("st_maj", "st_maj_rng", "each"):
        _part37_and_4(conn, mode)
        lines = _mix_lines(conn)
        seen[mode] = (_by_store_cat(lines), _non_mix(conn), len(lines))
    assert seen["st_maj"][0] == seen["st_maj_rng"][0] == seen["each"][0] == {
        ("HN42", "YBW_PYJAMA"): 31.0, ("HO20", "M_JEANS"): 23.0}
    assert seen["st_maj"][1] == seen["st_maj_rng"][1] == seen["each"][1]   # rows allocation reads
    # lines: 1 per wall | HN42 P/V/E + HO20 E/V/P/SP/NA/missing | every MIX option
    assert [seen[m][2] for m in ("st_maj", "st_maj_rng", "each")] == [2, 9, 22]


def test_each_keeps_every_mix_option(conn):
    _part37_and_4(conn, "each")
    lines = _mix_lines(conn)
    assert len(lines) == sum(1 for r in ROWS if r[5] == "MIX")
    assert all(r[5] != 0 for r in lines)                             # real articles, no merge
    assert {r[2] for r in lines if r[0] == "HN42"} == {"P", "V", "E"}  # segment from pre-resolve as today


def test_pre_resolve_keeps_the_mix_segment(conn):
    # a master row for article 0 would overwrite a MIX line's segment …
    _part37_and_4(conn, "st_maj", article0_seg="ZZ")
    assert {r[2] for r in _mix_lines(conn)} == {"ZZ"}                # today: taken from article 0
    # … the MAJ + RNG lines keep theirs; other rows still get the master value
    _part37_and_4(conn, "st_maj_rng", article0_seg="ZZ")
    assert "ZZ" not in {r[2] for r in _mix_lines(conn)}
    assert ("HO20", "M_JEANS", 2010, "BLK", 30.0, 30.0, "RL", "V", "EV", None) in _non_mix(conn) or \
        any(r[2] == 2010 and r[7] == "V" and r[8] == "EV" for r in _non_mix(conn))


def test_mix_factor_on_mix_lines_only(conn):
    _part37_and_4(conn, "st_maj_rng")
    f = {(w, mc): mixf for w, mc, _s, _q, _a, _g, _c, mixf in _mix_lines(conn)}
    assert f == {("HN42", "YBW_PYJAMA"): 1.2, ("HO20", "M_JEANS"): 1.5}
    assert {r[9] for r in _non_mix(conn)} == {None}
    _part37_and_4(conn, "st_maj", cats={})
    assert {r[7] for r in _mix_lines(conn)} == {1.2}


def test_segment_lookup_from_the_view_keeps_one_row_per_article(conn):
    _setup(conn)
    _run(conn, "IF OBJECT_ID('tempdb..#vw') IS NOT NULL DROP TABLE #vw")
    _run(conn, "CREATE TABLE #vw ([ARTICLE_NUMBER] BIGINT, [RNG_SEG] NVARCHAR(50))")
    # duplicate master rows for one MIX article, with stray spaces
    _run(conn, "INSERT INTO #vw VALUES (2001, ' E '), (2001, 'V'), (2003, 'V'), (2005, NULL), (9999, 'P')")
    for sql in ml.seg_lookup_statements(LST, "#vw"):
        _run(conn, sql)
    assert sorted(_rows(conn, "SELECT [ARTICLE_NUMBER], [RNG_SEG] FROM #mix_seg")) == [
        (2001, "E"), (2003, "V"), (2005, "NA")]                      # MIX articles only, trimmed, NA
    _run(conn, ml.drop_sql())
