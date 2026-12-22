"""
Listing Parts 4a–4d in two passes (listing_opt_calc, FS-LAR-22/23).

Offline tests (no DB). The pre-change code (tests/_legacy_part4_ref.py,
generated verbatim from main @ 64dae21) is run against a recording fake
connection; every statement it issues must equal what the builders produce
with plain [COL] references — so the single pass composes exactly the
pre-change expressions. Plus: dynamic grids, ALTER order, refusals and
fallbacks.

    run with:  python -m pytest tests/test_listing_opt_calc.py -v
"""
from __future__ import annotations

import os
import re
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import listing_opt_calc as oc  # noqa: E402
from tests import _legacy_part4_ref as ref  # noqa: E402

T = "ARS_LISTING"
SALE = "L-7 DAYS SALE-Q"


def norm(sql: str) -> str:
    return re.sub(r"\s+", " ", str(sql)).strip()


class Res:
    rowcount = 0

    def scalar(self):
        return 0

    def fetchone(self):
        return None

    def fetchall(self):
        return []


class FakeDB:
    """Records SQL; ALTER … ADD grows the column list like the real table."""
    def __init__(self, tables):
        self.tables = {k: list(v) for k, v in tables.items()}
        self.sql = []

    # SQLAlchemy-ish connection surface used by the legacy code
    def execute(self, stmt, params=None):
        self.sql.append(norm(stmt))
        return Res()

    def commit(self):
        pass

    def rollback(self):
        pass

    def run(self, conn, sql):
        s = norm(sql)
        self.sql.append(s)
        m = re.match(r"ALTER TABLE \[([^\]]+)\] ADD \[([^\]]+)\]", s)
        if m and m.group(2) not in self.tables[m.group(1)]:
            self.tables[m.group(1)].append(m.group(2))

    def exists(self, conn, t):
        return t in self.tables

    def cols(self, conn, t):
        return list(self.tables[t])


BASE = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "FAB", "OPT_TYPE", "STK_TTL", "ACS_D", "ALC_D",
        "AUTO_GEN_ART_SALE", "AGE", "I_ROD", "ST_STATUS", SALE,
        "RNG_SEG_MBQ", "RNG_SEG_DISP_Q"]
REQ = dict(age_threshold=15, hold_days=15, excess_multiplier=2.0,
           skip_hold_upc=True, apply_hold_seg_app=False, apply_hold_seg_gm=False)


def legacy_capture(cols=BASE, md_cols=("ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "MANUAL_DENSITY"),
                   opt_grid="MJ_RNG_SEG", seg=True, **req):
    tables = {T: list(cols)}
    if md_cols:
        tables["MD_SRC"] = list(md_cols)
    if seg:
        tables["SEG_SRC"] = ["MAJ_CAT", "SEG"]
    db = FakeDB(tables)
    r = SimpleNamespace(**{**REQ, **req})
    ref.legacy_part4bd(db, db.run, T, r, db.exists, db.cols, opt_grid,
                       ["MD_SRC"] if md_cols else [], ["SEG_SRC"])
    return db


def ctx_for(cols=BASE, md_cols=("ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "MANUAL_DENSITY"),
            opt_grid="MJ_RNG_SEG", seg=True, **req):
    ctx, blk = oc.build_opt_ctx(
        list(cols), opt_grid=opt_grid,
        md_source=("MD_SRC", list(md_cols)) if md_cols else None,
        seg_src="SEG_SRC" if seg else None, acs_type="float", **{**REQ, **req})
    assert blk is None
    return ctx


def stmt(db, needle):
    hits = [s for s in db.sql if needle in s]
    assert len(hits) == 1, (needle, hits)
    return hits[0]


VARIANTS = [
    dict(),                                                      # everything on
    dict(cols=[c for c in BASE if c not in ("AUTO_GEN_ART_SALE", "AGE")]),        # no AUTO sale, no AGE
    dict(opt_grid=None),                                         # no PER_OPT_SALE
    dict(skip_hold_upc=False, apply_hold_seg_app=True, apply_hold_seg_gm=True),   # no suppression
    dict(md_cols=None),                                          # no MANUAL_DENSITY source
    dict(md_cols=("ST_CD", "MAJ_CAT", "10_DIGIT", "CLR", "MANUAL_MBQ")),          # legacy column names
]


@pytest.mark.parametrize("v", VARIANTS)
def test_builders_reproduce_every_legacy_statement(v):
    db = legacy_capture(**v)
    ctx = ctx_for(**v)
    p = oc.plain
    assert stmt(db, "SET [OPT_MBQ] =") == norm(f"UPDATE [{T}] SET [OPT_MBQ] = {oc.opt_mbq_expr(ctx, p)}")
    assert stmt(db, "SET [OPT_REQ] =") == norm(f"UPDATE [{T}] SET [OPT_REQ] = {oc.opt_req_expr(p)}")
    assert stmt(db, "SET [OPT_MBQ_WH] = ROUND") == norm(f"UPDATE [{T}] SET [OPT_MBQ_WH] = {oc.opt_mbq_wh_expr(ctx, p)}")
    assert stmt(db, "SET [OPT_REQ_WH] =") == norm(f"UPDATE [{T}] SET [OPT_REQ_WH] = {oc.opt_req_wh_expr(p)}")
    assert stmt(db, "SET [OPT_REQ_ROD] =") == norm(f"UPDATE [{T}] SET [OPT_REQ_ROD] = {oc.opt_req_rod_expr(p)}")
    assert stmt(db, "SET [MAX_DAILY_SALE] =") == norm(f"UPDATE [{T}] SET [MAX_DAILY_SALE] = {oc.max_daily_sale_expr(ctx, p)}")
    assert stmt(db, "SET [ART_EXCESS] =") == norm(f"UPDATE [{T}] SET [ART_EXCESS] = {oc.art_excess_expr(ctx, p)}")
    assert stmt(db, "SET [EXCESS_STK] =") == norm(f"UPDATE [{T}] SET [EXCESS_STK] = [ART_EXCESS]")
    if ctx["opt"]:
        assert stmt(db, "SET [PER_OPT_SALE] =") == norm(
            f"UPDATE [{T}] SET [PER_OPT_SALE] = {oc.per_opt_sale_expr(ctx['opt']['mbq'], ctx['opt']['disp'], p)}")
    else:
        assert not any("SET [PER_OPT_SALE]" in s for s in db.sql)
    sup = oc.suppress_parts(ctx, p)
    if sup:
        assert stmt(db, "SET [OPT_MBQ_WH] = [OPT_MBQ]") == norm(
            f"UPDATE [{T}] SET [OPT_MBQ_WH] = [OPT_MBQ] WHERE ({' OR '.join(sup)})")
    else:
        assert not any("SET [OPT_MBQ_WH] = [OPT_MBQ]" in s for s in db.sql)
    if ctx["md"]:
        md = ctx["md"]
        assert stmt(db, "SET L.[ACS_D] =") == norm(
            f"UPDATE L SET L.[ACS_D] = TRY_CAST(A.[{md['col']}] AS FLOAT) FROM [{T}] L "
            f"INNER JOIN [{md['table']}] A WITH (NOLOCK) ON {md['join']} "
            f"WHERE ISNULL(TRY_CAST(A.[{md['col']}] AS FLOAT), 0) > 0")
        assert norm(oc.md_count_sql(T, md)) in db.sql


@pytest.mark.parametrize("v", VARIANTS)
def test_alters_run_in_the_legacy_order(v):
    db = legacy_capture(**v)
    legacy_added = db.tables[T][len(v.get("cols", BASE)):]
    ctx = ctx_for(**v)
    new_added = [re.search(r"ADD \[([^\]]+)\]", s).group(1)
                 for s in oc.opt_calc_alters(ctx, list(v.get("cols", BASE)), T)]
    assert new_added == legacy_added


def test_single_pass_layers_read_the_right_values():
    ctx = ctx_for()
    sql = norm(oc.opt_calc_single_pass_sql(ctx, T))
    x0 = sql.split("CROSS APPLY (SELECT ", 1)[1].split(") X0", 1)[0]
    # PER_OPT_SALE uses the ORIGINAL ACS_D (4b ran before the override)
    assert "ISNULL(L.[ACS_D],0)" in x0.split(" AS acs, ", 1)[1]
    # OPT_MBQ / OPT_MBQ_WH use the overridden ACS_D and the new PER_OPT_SALE
    x1 = sql.split(") X0 CROSS APPLY (SELECT ", 1)[1].split(") X1", 1)[0]
    assert "ISNULL(X0.acs, 0)" in x1 and "ISNULL(X0.pos, 0)" in x1 and "L.[ACS_D]" not in x1
    # suppression on the freshly merged SEG, swapping in OPT_MBQ
    x2 = sql.split(") X1 CROSS APPLY (SELECT ", 1)[1].split(") X2", 1)[0]
    assert "ISNULL(X0.seg,'')" in x2 and "THEN X1.mbq ELSE X1.mbq_wh_raw END" in x2
    assert "ISNULL(L.[ST_STATUS],'')" in x2
    # REQ / ROD / EXCESS read the new OPT_MBQ / post-suppression OPT_MBQ_WH
    x3 = sql.split(") X2 CROSS APPLY (SELECT ", 1)[1]
    assert "ISNULL(X1.mbq, 0)" in x3 and "ISNULL(X2.mbq_wh, 0)" in x3 and "ISNULL(X1.mbq,0)" in x3
    assert "LEFT JOIN [MD_SRC] A WITH (NOLOCK) ON" in sql and "LEFT JOIN #lst_seg S ON" in sql
    for c in ("ACS_D", "PER_OPT_SALE", "SEG", "OPT_MBQ", "OPT_REQ", "OPT_MBQ_WH", "OPT_REQ_WH",
              "OPT_REQ_ROD", "MAX_DAILY_SALE", "ART_EXCESS", "EXCESS_STK"):
        assert f"L.[{c}] = X" in sql


def test_single_pass_without_optional_parts():
    ctx = ctx_for(md_cols=None, opt_grid=None, skip_hold_upc=False,
                  apply_hold_seg_app=True, apply_hold_seg_gm=True)
    sql = norm(oc.opt_calc_single_pass_sql(ctx, T))
    assert "LEFT JOIN" not in sql
    assert "L.[ACS_D] =" not in sql and "L.[PER_OPT_SALE] =" not in sql and "L.[SEG] =" not in sql
    assert "CROSS APPLY (SELECT X1.mbq_wh_raw AS mbq_wh) X2" in sql


def test_refusals():
    cols = [c for c in BASE if c != SALE]
    assert oc.build_opt_ctx(cols, opt_grid=None, md_source=None, seg_src=None, acs_type="float", **REQ)[1]
    assert "not float" in oc.build_opt_ctx(
        BASE, opt_grid=None, md_source=("MD_SRC", ["ST_CD", "MAJ_CAT", "MANUAL_DENSITY"]),
        seg_src=None, acs_type="decimal", **REQ)[1]
    # without an override the ACS_D type does not matter
    assert oc.build_opt_ctx(BASE, opt_grid=None, md_source=None, seg_src=None,
                            acs_type="decimal", **REQ)[1] is None


def test_plan_opt_calc_looks_up_what_4b_4d_look_up():
    class R:
        def __init__(self, one=None, all_=()):
            self.one, self.all_ = one, list(all_)

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.all_

    class Conn:
        def execute(self, stmt, params=None):
            s = norm(stmt)
            if "ARS_GRID_BUILDER" in s:
                return R(one=("MJ_RNG_SEG",))
            if "INFORMATION_SCHEMA.COLUMNS" in s:
                return R(all_=[("ACS_D", "float"), ("ALC_D", "float")])
            raise AssertionError(s)

    tables = {T: BASE, "MD_B": ["ST_CD", "MAJ_CAT", "MANUAL_MBQ"], "SEG_B": ["MAJ_CAT", "SEG"]}
    exists = lambda c, t: t in tables                          # noqa: E731
    cols = lambda c, t: list(tables[t])                        # noqa: E731
    ctx, blk = oc.plan_opt_calc(Conn(), T, table_exists=exists, get_columns=cols,
                                md_sources=["MD_A", "MD_B"], seg_sources=["SEG_A", "SEG_B"], **REQ)
    assert blk is None
    assert ctx["opt"] == {"grid": "MJ_RNG_SEG", "mbq": "RNG_SEG_MBQ", "disp": "RNG_SEG_DISP_Q"}
    assert (ctx["md"]["table"], ctx["md"]["col"]) == ("MD_B", "MANUAL_MBQ")    # first source that exists
    assert ctx["seg_src"] == "SEG_B"
    assert ctx["sale_col"] == SALE and ctx["has_auto"] and ctx["has_age"] and ctx["has_per_opt"]
    # no suppression toggle → SEG is not looked up at all
    ctx2, _ = oc.plan_opt_calc(Conn(), T, table_exists=exists, get_columns=cols,
                               md_sources=[], seg_sources=["SEG_B"],
                               **{**REQ, "skip_hold_upc": False, "apply_hold_seg_app": True,
                                  "apply_hold_seg_gm": True})
    assert ctx2["seg_src"] is None and ctx2["md"] is None


def test_sale_column_search_matches_legacy():
    assert oc.find_sale_col(["A", "L-7 DAYS SALE-Q", "L_7_X"]) == "L-7 DAYS SALE-Q"
    assert oc.find_sale_col(["A", "L_7_STK"]) == "L_7_STK"
    assert oc.find_sale_col(["A", "B"]) is None


# ════════════════════════════════════════════════════════════════════════════
# 4a
# ════════════════════════════════════════════════════════════════════════════
GRID_ROWS = [
    ("MJ", "G_MJ", '["WERKS", "MAJ_CAT"]'),
    ("MJ_FAB", "G_FAB", '["WERKS", "MAJ_CAT", "FAB"]'),
    ("MJ_RNG_SEG", "G_RNG", '["WERKS", "MAJ_CAT", "RNG_SEG"]'),
    ("MJ_NOPE", "G_NOPE", '["WERKS", "MAJ_CAT", "NOT_ON_LISTING"]'),   # skipped: not resolvable
]
GRID_TABLES = {
    "G_MJ": ["WERKS", "MAJ_CAT", "STK_TTL", "STR", "CONT", "MBQ", "OPT_CNT", "DISP_Q"],
    "G_FAB": ["WERKS", "MAJ_CAT", "FAB", "STK_TTL", "MBQ", "DISP_Q"],
    "G_RNG": ["WERKS", "MAJ_CAT", "RNG_SEG", "MBQ", "DISP_Q"],
    "G_NOPE": ["WERKS", "MAJ_CAT", "NOT_ON_LISTING", "MBQ"],
}
DIRECT = {"WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "FAB", "RNG_SEG"}


def specs_like_listing(db):
    """The listing.py loop: skip checks + ALTERs, collect specs."""
    import json
    specs = []
    for gname, gtable, h in GRID_ROWS:
        ghier = json.loads(h)
        available = [c for c in oc.SRC_COLS if c in db.cols(None, gtable)]
        if not all(hc.upper() in DIRECT for hc in ghier):
            continue
        prefix = oc.grid_prefix(gname)
        for c in available:
            db.run(None, f"ALTER TABLE [{T}] ADD [{prefix}_{c}] FLOAT NULL")
        specs.append(oc.grid_join_spec(gname, gtable, ghier, available))
    return specs


def test_legacy_grid_statements_match_and_column_order_is_kept():
    old = FakeDB({T: BASE, **GRID_TABLES})
    mapped_old = ref.legacy_part4a(old, old.run, T, GRID_ROWS, set(DIRECT), oc.SRC_COLS, old.exists, old.cols)
    new = FakeDB({T: BASE, **GRID_TABLES})
    specs = specs_like_listing(new)
    mapped_new, mode, _ = oc.apply_grid_joins(new, new.run, T, specs, single_pass=False)
    assert (mapped_new, mode) == (mapped_old, "legacy") and mapped_old == ["MJ", "MJ_FAB", "MJ_RNG_SEG"]
    assert new.tables[T] == old.tables[T]                                  # same columns, same order
    old_updates = [s for s in old.sql if s.startswith("UPDATE L SET")]
    assert old_updates == [norm(oc.legacy_grid_join_sql(s, T)) for s in specs]


def test_grid_single_pass_shape_is_dynamic():
    db = FakeDB({T: BASE, **GRID_TABLES})
    specs = specs_like_listing(db)
    sql = norm(oc.grid_join_single_pass_sql(specs, T))
    assert sql.count("LEFT JOIN") == 3
    assert "LEFT JOIN [G_FAB] G1 WITH (NOLOCK) ON L.[WERKS] = G1.[WERKS] AND L.[MAJ_CAT] = G1.[MAJ_CAT] AND L.[FAB] = G1.[FAB]" in sql
    assert ("L.[FAB_MBQ] = CASE WHEN G1.[WERKS] IS NOT NULL THEN TRY_CAST(G1.[MBQ] AS FLOAT) "
            "ELSE L.[FAB_MBQ] END") in sql
    assert sql.count(" = CASE WHEN ") == 6 + 3 + 2


def test_grid_single_pass_runs_one_statement_and_falls_back():
    db = FakeDB({T: BASE, **GRID_TABLES})
    specs = specs_like_listing(db)
    mapped, mode, times = oc.apply_grid_joins(db, db.run, T, specs, single_pass=True)
    assert mode == "single-pass" and mapped == ["MJ", "MJ_FAB", "MJ_RNG_SEG"]
    assert sum(1 for s in db.sql if s.startswith("UPDATE L SET")) == 1 and len(times) == 1

    class Boom(FakeDB):
        def run(self, conn, sql):
            if "LEFT JOIN" in sql:
                raise RuntimeError("boom")
            super().run(conn, sql)
    db2 = Boom({T: BASE, **GRID_TABLES})
    specs2 = specs_like_listing(db2)
    mapped2, mode2, _ = oc.apply_grid_joins(db2, db2.run, T, specs2, single_pass=True)
    assert mode2 == "legacy" and mapped2 == ["MJ", "MJ_FAB", "MJ_RNG_SEG"]


def test_grid_blockers():
    a = oc.grid_join_spec("MJ_FAB", "G1", ["WERKS", "MAJ_CAT", "FAB"], ["MBQ"])
    b = oc.grid_join_spec("FAB", "G2", ["WERKS", "MAJ_CAT", "FAB"], ["MBQ"])
    assert "FAB_MBQ written by both" in oc.grid_join_blocker([a, b])
    c = oc.grid_join_spec("MJ_ODD", "G3", ["WERKS", "MAJ_CAT", "FAB_MBQ"], ["STR"])
    assert "joins on FAB_MBQ" in oc.grid_join_blocker([a, c])
    db = FakeDB({T: BASE, **GRID_TABLES})
    _, mode, _ = oc.apply_grid_joins(db, db.run, T, [a, b], single_pass=True)
    assert mode == "legacy"
