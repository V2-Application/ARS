"""
Listing speed Part F — offline checks (no database).

1. OFF = today, statement for statement: Parts 3.5 – 3.55 and the 3.6
   classification were moved out of listing.py into listing_passes
   (legacy_part35_to_355 / legacy_part36_classify). The pre-move listing.py
   is read from git (blob of 2026-12-14, before the move); its blocks are run
   next to the moved functions against the same recording connection, for a
   matrix of settings. Every SQL text, parameter dict, commit, step label and
   returned count must be identical. (Skipped when git or the blob is not
   available.)
2. listing.py reads LST_FEWER_PASSES / LST_LISTING_CX once, before Part 2.5,
   and runs the moved functions when they are off.
3. The one pass: its ALTERs are the old ALTERs in the old order; it is one
   UPDATE + one read; Cross RDC (and VAR without a size key when clubbing)
   is refused before any SQL; a failure is rolled back and reported as None.
4. LST_LISTING_CX statements and their fallback.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from loguru import logger
from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_passes as lp  # noqa: E402
from app.services import one_growth  # noqa: E402
from app.services.business_rules import rule_value  # noqa: E402
from app.utils.db_helpers import msa_col, msa_expr, run_sql  # noqa: E402

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LISTING_PY = os.path.join(BACKEND, "app", "api", "v1", "endpoints", "listing.py")
# listing.py as it was before the move (git blob, worktree feature/dev-handoff-1214)
PRE_MOVE_BLOB = "fa9bca40b9c87821f9ac8275025f723d66a0b4cb"
LST = "ARS_LISTING"
MSA = "ARS_MSA_GEN_ART"


# ---------------------------------------------------------------------------
# Recording connection
# ---------------------------------------------------------------------------
class _Res:
    def __init__(self, rows):
        self._rows = rows

    def scalar(self):
        return self._rows[0][0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class FakeConn:
    def __init__(self, fail_on=None):
        self.log = []
        self.fail_on = fail_on

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.log.append(("execute", sql, dict(params or {})))
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("simulated failure")
        if "GROUP BY [OPT_TYPE], [IS_NEW]" in sql:
            if "RL_HOLD_QTY" in sql:      # the one-pass read
                return _Res([("MIX", 0, 5, 0, 0), ("MIX", 1, 2, 1, 4.0), ("TBL", 0, 3, 2, 6.0),
                             ("RL", 0, 7, 0, 0), ("L", 1, 1, 0, 0), ("TBC", 0, 4, 1, 1.5)])
            return _Res([("MIX", 0, 5), ("MIX", 1, 2), ("TBL", 0, 3), ("RL", 0, 7), ("L", 1, 1),
                         ("TBC", 0, 4)])
        return _Res([(3,)])

    def commit(self):
        self.log.append(("commit",))

    def rollback(self):
        self.log.append(("rollback",))


def schema_of(s):
    calc = ["ST_CD", "MAJ_CAT"] + (["DPN", "SAL_D"] if s.calc == "legacy" else ["ACS_D", "ALC_D"]) \
        + (["DISP_GR_DGR"] if s.gr_col else []) + ["LISTING", "I_ROD", "CLR_MIN", "CLR_MAX"]
    sch = {}
    if s.calc:
        sch[lp.CALC_MAJ] = calc
    if s.art:
        sch[lp.CALC_ART] = ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER"] + (["CLR"] if s.art_clr else []) \
            + ["LISTING", "I_ROD", "FOCUS_W_CAP", "FOCUS_WO_CAP"]
    if s.sale:
        sch[lp.SALE_TABLE] = ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR",
                              "SAL_PD" if s.sale == "sal_pd" else "SAL_X"]
    if s.age:
        sch[lp.AGE_TABLE] = ["ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR",
                             "AGE" if s.age == "age" else "AGE_DAYS"]
    if s.hold:
        sch[lp.HOLD_TABLE] = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "HOLD_REM", "IS_CLOSED"] \
            + (["ALLOC_TYPE"] if s.typed else [])
    sch[MSA] = ["RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"] + (["FNL_Q"] if s.msa_fnl else []) \
        + (["ALLOC_TYPE"] if s.typed else [])
    if s.var:
        sch[lp.VAR_TABLE] = (["RDC"] if s.var_rdc else []) + ["MAJ_CAT", "GEN_ART_NUMBER", "CLR"] \
            + (["SZ"] if "sz" in s.var else []) + (["ARTICLE_NUMBER"] if "art" in s.var else []) \
            + ["FNL_Q"] + (["ALLOC_TYPE"] if s.typed else [])
    return sch


BASE = dict(calc="new", gr_col=True, art=True, art_clr=True, sale="sal_pd", age="age",
            hold="ok", typed=True, msa_fnl=True, var="sz+art", var_rdc=True,
            rdc_mode="own", rdc_filter=True, mc_where=False, growth=True, floor=2,
            threshold=0.6, default_acs=18)


def scen(**kw):
    d = dict(BASE)
    d.update(kw)
    return SimpleNamespace(**d)


MATRIX = {
    "own_everything": scen(),
    "own_growth_off_no_floor": scen(growth=False, floor=None, default_acs=None),
    "all_club_by_size": scen(rdc_mode="all", rdc_filter=False, floor=3),
    "all_club_by_article": scen(rdc_mode="all", rdc_filter=False, var="art"),
    "all_var_without_size_key": scen(rdc_mode="all", rdc_filter=False, var="none"),
    "cross": scen(rdc_mode="cross"),
    "own_no_var_rdc": scen(var_rdc=False, mc_where=True),
    "legacy_names_untyped": scen(calc="legacy", gr_col=False, art_clr=False, sale="no_sal_pd",
                                 age="no_age_col", hold=None, typed=False, mc_where=True),
    "no_sources": scen(calc=None, art=False, sale=None, age=None, hold=None, msa_fnl=False,
                       var=None, floor=None),
    "no_var_table": scen(var=None),
}


def req_of(s):
    return SimpleNamespace(msa_table=MSA, alloc_type="FRESH", rdc_mode=s.rdc_mode,
                           stock_threshold_pct=s.threshold, size_threshold=0.5,
                           default_acs_d=s.default_acs)


def args_of(s):
    rdc_filter = (" AND LTRIM(RTRIM(CAST([RDC] AS NVARCHAR(100)))) IN ('DH24', 'DW01')"
                  if s.rdc_filter else "")
    mc_where = " AND [MAJ_CAT] IN ('M00', 'M01')" if s.mc_where else ""
    sch = schema_of(s)
    return dict(req=req_of(s), central=s.rdc_mode == "all", rdc_filter=rdc_filter,
                mc_where=mc_where, exists=lambda c, t: t in sch,
                cols=lambda c, t: list(sch.get(t, [])))


def _set_rules(business_rule, s):
    if s.floor:
        business_rule("LST_IROD_AMIX_FLOOR", s.floor)
    else:
        business_rule("LST_IROD_AMIX_FLOOR", 2, active=False)


def _labels():
    labels = []

    def _time_step(label, t0):
        labels.append(label)
        return t0 + 1
    return labels, _time_step


# ---------------------------------------------------------------------------
# 1. OFF = the pre-move listing.py, statement for statement
# ---------------------------------------------------------------------------
def _pre_move_source():
    try:
        out = subprocess.run(["git", "cat-file", "-p", PRE_MOVE_BLOB], cwd=BACKEND,
                             capture_output=True, timeout=30)
    except Exception as e:  # git missing
        pytest.skip(f"git not available ({e})")
    if out.returncode != 0:
        pytest.skip("pre-move listing.py blob not in this repository")
    return out.stdout.decode("utf-8").replace("\r\n", "\n")


def _block(lines, first_prefix, last_line):
    a = next(i for i, ln in enumerate(lines) if ln.startswith(first_prefix))
    b = next(i for i in range(a, len(lines)) if lines[i] == last_line)
    return "\n".join(lines[a:b + 1])


@pytest.fixture(scope="module")
def pre_move():
    """The two blocks of the pre-move listing.py as functions (same names in
    scope as in _generate_listing_impl)."""
    lines = _pre_move_source().split("\n")
    a = _block(lines, "        # ── PART 3.5: Populate ACS_D + ALC_D from ARS_CALC_ST_MAJ_CAT",
               '        t0 = _time_step("Part 3.55 (MSA_FNL_Q + VAR_COUNT)", t0)')
    b = _block(lines, "        # OPT_TYPE classification — evaluated top-to-bottom, first match wins.",
               '        t0 = _time_step("Part 3.6 (OPT_TYPE classification)", t0)')
    src = (
        "def part35(conn, _run, LISTING_TABLE, req, _one_growth, _CENTRAL_POOL, msa_rdc_col,\n"
        "           msa_rdc_filter, mc_where, _table_exists, _get_columns, _time_step, t0):\n"
        "    if True:\n" + a + "\n    return t0\n\n"
        "def part36(conn, _run, LISTING_TABLE, req, total, _time_step, t0,\n"
        "           rl_count, mixl_count, tbl_count, toc_count, untagged):\n"
        "    if True:\n" + b + "\n    return rl_count, mixl_count, tbl_count, toc_count, untagged, t0\n")
    ns = {"logger": logger, "text": text, "one_growth": one_growth, "rule_value": rule_value,
          "_msa_col": msa_col, "_msa_expr": msa_expr}
    exec(compile(src, "pre_move_listing_blocks", "exec"), ns)
    return ns["part35"], ns["part36"]


def _run_blocks(p35, p36, s):
    a = args_of(s)
    conn = FakeConn()
    labels, ts = _labels()
    t0 = p35(conn, run_sql, LST, a["req"], s.growth, a["central"], "RDC", a["rdc_filter"],
             a["mc_where"], a["exists"], a["cols"], ts, 0)
    counts = p36(conn, run_sql, LST, a["req"], 22, ts, t0, 0, 0, 0, 0, 22)
    return conn.log, labels, counts


@pytest.mark.parametrize("name", sorted(MATRIX))
def test_off_path_is_the_pre_move_sql(pre_move, business_rule, name):
    s = MATRIX[name]
    _set_rules(business_rule, s)
    old = _run_blocks(*pre_move, s)
    new = _run_blocks(lp.legacy_part35_to_355, lp.legacy_part36_classify, s)
    assert new[0] == old[0]          # every SQL text, parameter dict and commit, in order
    assert new[1] == old[1]          # step labels (TIMINGS_JSON)
    assert new[2] == old[2]          # rl, mixl, tbl, toc, untagged, t0
    assert any("UPDATE" in e[1] for e in old[0] if e[0] == "execute")


def test_listing_reads_the_rules_once_and_keeps_the_old_steps():
    src = open(LISTING_PY, encoding="utf-8").read()
    for rule in ("RULE_FEWER_PASSES", "RULE_LISTING_CX"):
        assert src.count(f"rule_flag(listing_passes.{rule}, False)") == 1
        assert src.index(f"rule_flag(listing_passes.{rule}") < src.index("# ── PART 2.5")
    # the moved blocks are gone from listing.py and called instead
    assert "def _classify_opt_type" not in src
    assert "UPDATE L SET L.[AUTO_GEN_ART_SALE]" not in src
    assert src.count("listing_passes.legacy_part35_to_355(") == 1
    assert src.count("listing_passes.legacy_part36_classify(") == 1
    assert src.count("listing_passes.run_fewer_passes(") == 1
    # OFF: the old Part 2.5 indexes, the old MIX count
    assert "elif total >= 5000:" in src
    assert "CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_OPTKEY" in src
    assert "f\"SELECT COUNT(*) FROM [{LISTING_TABLE}] WHERE [OPT_TYPE] = 'MIX'\"" in src


# ---------------------------------------------------------------------------
# 3. The one pass
# ---------------------------------------------------------------------------
def _alters(log):
    return [e[1] for e in log if e[0] == "execute" and e[1].startswith("ALTER TABLE")]


FLOAT_ALL = {c: "float" for c in lp.PART35_COLS + lp.ENRICH_MAJ + lp.ENRICH_ART
             + ["RL_HOLD_QTY", "MSA_FNL_Q", "VAR_COUNT", "VAR_FNL_COUNT"]}
FLOAT_ALL["OPT_TYPE"] = "nvarchar"


def _one_pass(s, fail_on=None, types=None):
    a = args_of(s)
    conn = FakeConn(fail_on=fail_on)
    out = lp.run_fewer_passes(conn, run_sql, LST, req=a["req"], one_growth_on=s.growth,
                              central_pool=a["central"], msa_rdc_col="RDC",
                              msa_rdc_filter=a["rdc_filter"], mc_where=a["mc_where"],
                              table_exists=a["exists"], get_columns=a["cols"],
                              column_types=types or (lambda c, t: FLOAT_ALL), total=22)
    return conn, out


@pytest.mark.parametrize("name", ["own_everything", "legacy_names_untyped", "no_sources",
                                  "all_club_by_size"])
def test_one_pass_alters_are_the_old_alters_in_the_old_order(business_rule, name):
    s = MATRIX[name]
    _set_rules(business_rule, s)
    old_log, _, _ = _run_blocks(lp.legacy_part35_to_355, lp.legacy_part36_classify, s)
    conn, out = _one_pass(s)
    assert out is not None
    assert _alters(conn.log) == _alters(old_log)


def test_one_pass_is_one_update_and_one_read(business_rule):
    _set_rules(business_rule, MATRIX["own_everything"])
    conn, out = _one_pass(MATRIX["own_everything"])
    stmts = [e for e in conn.log if e[0] == "execute" and not e[1].startswith("ALTER TABLE")]
    assert len(stmts) == 2
    upd, read = stmts
    assert upd[1].lstrip().startswith("UPDATE L SET") and upd[1].count("UPDATE") == 1
    assert upd[2] == {"pool_alloc_type": "FRESH"}
    for alias in ("C", "A", "GS", "GA", "H", "M", "V"):
        assert re.search(rf"\) {alias} ON|\] {alias} WITH \(NOLOCK\)|\)\s+{alias}\s", upd[1]), alias
    assert "GROUP BY [OPT_TYPE], [IS_NEW]" in read[1]
    # hash joins forced (nested loops over the MSA / VAR aggregates: 284 s vs 9.5 s on 500k rows)
    assert upd[1].rstrip().endswith("OPTION (HASH JOIN)")
    # counts from the one read: same arithmetic as the old Part 3.6 / 3.54 / 3.7 reads
    assert out["MIX"] == 7 and out["TBL"] == 3 and out["TBC"] == 4 and out["RL"] == 7 and out["L"] == 1
    assert out["untagged"] == 22 - 22 and out["mix_before"] == 7
    assert out["hold_rows"] == 4 and out["hold_qty"] == 11.5


def test_one_pass_old_counts_match_the_old_reads(business_rule):
    """The FakeConn answers both count reads with the same table: the counts
    the run keeps must be the ones the old Part 3.6 read gave."""
    s = MATRIX["own_everything"]
    _set_rules(business_rule, s)
    _, _, (rl, mixl, tbl, toc, untagged, _t) = _run_blocks(
        lp.legacy_part35_to_355, lp.legacy_part36_classify, s)
    _, out = _one_pass(s)
    assert (out["RL"], out["MIX"], out["TBL"], out["TBC"], out["untagged"]) == (rl, mixl, tbl, toc, untagged)


@pytest.mark.parametrize("name", ["cross", "all_var_without_size_key"])
def test_one_pass_refused_before_any_sql(business_rule, name):
    _set_rules(business_rule, MATRIX[name])
    conn, out = _one_pass(MATRIX[name])
    assert out is None
    assert conn.log == []


def test_one_pass_failure_is_rolled_back(business_rule):
    _set_rules(business_rule, MATRIX["own_everything"])
    conn, out = _one_pass(MATRIX["own_everything"], fail_on="CROSS APPLY")
    assert out is None
    assert conn.log[-1] == ("rollback",)


def test_one_pass_refused_when_a_written_column_is_not_float(business_rule):
    _set_rules(business_rule, MATRIX["own_everything"])
    conn, out = _one_pass(MATRIX["own_everything"], types=lambda c, t: {**FLOAT_ALL, "AGE": "int"})
    assert out is None
    assert not [e for e in conn.log if e[0] == "execute" and not e[1].startswith("ALTER TABLE")]
    assert conn.log[-1] == ("rollback",)

    def boom(c, t):
        raise RuntimeError("no types")
    conn, out = _one_pass(MATRIX["own_everything"], types=boom)
    assert out is None


def test_one_pass_floor_reads_the_cascaded_i_rod(business_rule):
    s = MATRIX["own_everything"]
    _set_rules(business_rule, s)
    plan, why = lp.plan_fewer_passes(
        FakeConn(), LST, req=req_of(s), one_growth_on=True, central_pool=False, msa_rdc_col="RDC",
        msa_rdc_filter="", mc_where="", table_exists=args_of(s)["exists"],
        get_columns=args_of(s)["cols"])
    assert why is None
    assert "X1.[I_ROD]" in plan["x2"]["I_ROD"]          # the ST_ART cascade over the ST_MAJ_CAT value
    assert "X2.[I_ROD]" in plan["x3"]["I_ROD"] and "THEN 2 ELSE" in plan["x3"]["I_ROD"]
    assert plan["final"]["I_ROD"] == "X3.[I_ROD]" and plan["final"]["LISTING"] == "X2.[LISTING]"
    for c in ("ACS_D", "MSA_FNL_Q", "RL_HOLD_QTY"):     # OPT_TYPE reads the new values
        assert f"X1.[{c}]" in plan["opt_type"]
    assert "L.[STK_TTL]" in plan["opt_type"]


def test_no_join_no_hint(business_rule):
    _set_rules(business_rule, MATRIX["no_sources"])
    conn, out = _one_pass(MATRIX["no_sources"])
    upd = [e[1] for e in conn.log if e[0] == "execute" and e[1].lstrip().startswith("UPDATE")]
    assert len(upd) == 1 and "OPTION" not in upd[0] and "LEFT JOIN" not in upd[0]


def test_counts_from_diag_null_type_and_untagged():
    out = lp.counts_from_diag([(None, None, 4, 0, 0), ("MIX", 1, 6, 2, 3.5)], total=12)
    assert out["MIX"] == 6 and out["untagged"] == 6 and out["mix_before"] == 6
    assert out["type_counts"][("(null)", 0)] == 4
    assert out["hold_rows"] == 2 and out["hold_qty"] == 3.5


# ---------------------------------------------------------------------------
# 4. LST_LISTING_CX
# ---------------------------------------------------------------------------
def test_cx_statements_and_fallback():
    conn = FakeConn()
    assert lp.create_listing_indexes_cx(conn, run_sql, LST) == "clustered"
    sqls = [e[1] for e in conn.log if e[0] == "execute"]
    assert sqls == [
        "CREATE CLUSTERED INDEX CX_ARS_LISTING_OPTKEY ON [ARS_LISTING]([WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR])",
        "CREATE NONCLUSTERED INDEX IX_ARS_LISTING_WERKS_MJ ON [ARS_LISTING]([WERKS], [MAJ_CAT]) INCLUDE ([GEN_ART_NUMBER], [CLR], [STK_TTL])",
        "CREATE NONCLUSTERED INDEX IX_ARS_LISTING_GENART ON [ARS_LISTING]([GEN_ART_NUMBER]) INCLUDE ([WERKS], [MAJ_CAT], [CLR])",
    ]
    conn = FakeConn(fail_on="CREATE CLUSTERED")
    assert lp.create_listing_indexes_cx(conn, run_sql, LST) == "heap"
    sqls = [e[1] for e in conn.log if e[0] == "execute"][1:]
    assert sqls == lp.nc_index_sql(LST)
    assert ("rollback",) in conn.log


def test_nc_index_sql_is_todays_part_25():
    src = open(LISTING_PY, encoding="utf-8").read()
    for sql in lp.nc_index_sql("{LISTING_TABLE}"):
        assert f'_run(conn, f"{sql}")' in src


def test_stats_sql():
    assert lp.stats_sql(LST) == "UPDATE STATISTICS [ARS_LISTING]"
    conn = FakeConn(fail_on="UPDATE STATISTICS")
    assert lp.refresh_stats(conn, run_sql, LST) is False
    assert conn.log[-1] == ("rollback",)
