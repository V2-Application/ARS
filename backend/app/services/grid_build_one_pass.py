"""
Grid Builder — one-pass build (Business Rule GB_ONE_PASS, seeded OFF).

Why: after the stock pivot the old steps of `grid_builder._build_and_run_grid`
save the rows into the grid table and then go over the whole table 8-10 more
times — S5 store rows (INSERT), every post-pivot lookup (UPDATE … JOIN, the CO
fallback UPDATE, the LISTING DELETE), MBQ (2 UPDATEs), OPT_CNT, L-7 growth, STR,
DISP_Q, the NULL fill per key column, the de-duplication, the primary key drop
and re-create. On 2026-12-11 that was 11+ of the 13.2 minutes of MJ_CLR.

ON, from the SAME staged rows (#grid_stage_pivot, the old stage SQL unchanged):
  1. #gb_src   = the staged rows, typed exactly like the grid table (same column
                 types, NULL / NOT NULL and collation), so every comparison below
                 behaves as it did against the grid table; the stage's [__rn]
                 (ROW_NUMBER over the keys) comes along as the insert order;
  2. S5        = the same `_insert_missing_msa_rows`, into #gb_src (tempdb);
  3. #gb_calc  = ONE SELECT … INTO: every lookup is a LEFT JOIN, and each old
                 UPDATE / DELETE becomes one nested SELECT level that reads the
                 level below — the formula text is the old one (MBQ, OPT_CNT via
                 one_growth.opt_cnt_sql, L-7 × LW, STR, DISP_Q). The last level
                 keeps the LISTING rows and fills NULL keys ('NA' / 0). Only when
                 a filled key repeats, step 8's own de-duplication statement runs
                 on #gb_calc (one row per key, highest STK_TTL);
  4. write     = the lookup / MBQ / OPT_CNT / STR columns are added to the (empty)
                 grid table with the old ALTER statements in the old order, the
                 primary key is re-created on the empty table, and #gb_calc is
                 inserted in stage key order in the old chunk size.
Steps 1-3 touch tempdb only. When a step fails, or the grid meets a case where
the one-pass build cannot prove it gives the old table (a lookup key that is not
unique, a grid column of another type than the build writes, a trigger or extra
index on the grid table, a lookup column with the name of a grid column, a
staged key repeated under the last run's primary key, a key over 900 bytes),
`build` drops its temp tables and returns None: the caller then runs the old
steps on the same staged rows, so the result is the old one.

Column formulas are NOT changed here: the expression texts below are copies of
the old UPDATE texts (tests/test_grid_one_pass.py checks they still match
grid_builder.py), and each runs on the value the old column would hold.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Sequence, Set, Tuple

from loguru import logger
from sqlalchemy import text

from app.services import one_growth
from app.utils.db_helpers import get_col_type_sql

RULE_KEY = "GB_ONE_PASS"
SALE_Q_COL = "L-7 DAYS SALE-Q"
LW_COL = "LW_ACT_SL_GR_DGR"
SRC = "#gb_src"
CALC = "#gb_calc"
ORD = "__gbrn"          # hidden: the stage's ROW_NUMBER over the keys (S5 rows after it)
_ARTICLE_COLS = ["GEN_ART_NUMBER", "ARTICLE_NUMBER", "GEN_ART", "VAR_ART"]
_STRING_TYPES = {"char", "varchar", "nchar", "nvarchar", "text", "ntext"}


def is_on() -> bool:
    """Business Rule GB_ONE_PASS; missing row / unreachable table → OFF (old steps)."""
    try:
        from app.services.business_rules import rule_flag
        return bool(rule_flag(RULE_KEY, False))
    except Exception as e:  # rules table unreachable → old steps
        logger.warning(f"{RULE_KEY} read failed, one-pass grid build off: {e}")
        return False


class Fallback(Exception):
    """The one-pass build cannot prove the old result for this grid."""


# ── The old formulas (copied text; tests/test_grid_one_pass.py keeps them in step) ──

def mbq_raw_sql(alc_col: str) -> str:
    """_calculate_grid_columns MBQ step 1."""
    return f"""
                    CASE WHEN ISNULL(TRY_CAST([DISP_Q] AS FLOAT), 0) = 0 THEN 0
                         ELSE ROUND(
                            (ISNULL(TRY_CAST([SAL_PD] AS FLOAT), 0)
                             * CASE WHEN ISNULL(TRY_CAST([BGT_SL_GR_DGR] AS FLOAT), 0) = 0 THEN 1
                                    ELSE TRY_CAST([BGT_SL_GR_DGR] AS FLOAT) END)
                            * ISNULL(TRY_CAST([{alc_col}] AS FLOAT), 0)
                            + (TRY_CAST([DISP_Q] AS FLOAT)
                               * CASE WHEN ISNULL(TRY_CAST([DISP_GR_DGR] AS FLOAT), 0) = 0 THEN 1
                                      ELSE TRY_CAST([DISP_GR_DGR] AS FLOAT) END), 0)
                    END
"""


MBQ_CONT_SQL = """
                        CASE WHEN ISNULL(TRY_CAST([CONT] AS FLOAT), 0) = 0 THEN 0
                             ELSE ROUND([MBQ] * TRY_CAST([CONT] AS FLOAT), 0)
                        END
"""


def lw_sql(sale_q_col: str = SALE_Q_COL) -> str:
    """_apply_lw_sale_growth."""
    return f"""ROUND(
                ISNULL(TRY_CAST([{sale_q_col}] AS FLOAT), 0)
                * CASE WHEN ISNULL(TRY_CAST([LW_ACT_SL_GR_DGR] AS FLOAT), 0) = 0 THEN 1
                       ELSE TRY_CAST([LW_ACT_SL_GR_DGR] AS FLOAT) END, 2)
"""


def str_sql(sale_q_col: str = SALE_Q_COL) -> str:
    """_calculate_grid_columns STR."""
    return f"""
                    CASE
                        WHEN ISNULL(TRY_CAST([{sale_q_col}] AS FLOAT), 0) / 7.0 <= 0 THEN NULL
                        ELSE ROUND(ISNULL(TRY_CAST([STK_TTL] AS FLOAT), 0)
                                 / (TRY_CAST([{sale_q_col}] AS FLOAT) / 7.0), 0)
                    END
"""


DISP_Q_SQL = """
                    CASE WHEN ISNULL(TRY_CAST([CONT] AS FLOAT), 0) = 0 THEN 0
                         ELSE ROUND(ISNULL(TRY_CAST([DISP_Q] AS FLOAT), 0)
                                  * TRY_CAST([CONT] AS FLOAT), 0)
                    END
"""


def _nstr(v) -> str:
    return "N'" + str(v).replace("'", "''") + "'"


def _exec(conn, sql: str, params: Optional[dict] = None) -> int:
    """Execute + commit; returns the statement's rowcount (-1 when unknown)."""
    res = conn.execute(text(sql), params or {})
    try:
        n = res.rowcount
    except Exception:
        n = -1
    conn.commit()
    return n if n is not None else -1


def _drop_temp(conn, name: str) -> None:
    try:
        conn.execute(text(f"IF OBJECT_ID('tempdb..{name}') IS NOT NULL DROP TABLE {name}"))
        conn.commit()
    except Exception as e:
        logger.warning(f"[grid one-pass] could not drop {name}: {e}")


# ── The grid table as the old steps leave it before the insert ─────────────────

def _grid_table(conn, out_table: str, hier_cols: List[str], slocs: List[str],
                numeric_hier: Set[str]) -> Tuple[List[dict], bool]:
    """Columns of the (emptied) grid table and whether its primary key is on.
    Fallback unless every column has the type the grid build writes and the
    table carries nothing the old steps would treat differently."""
    rows = conn.execute(text(
        "SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, "
        "c.collation_name, c.is_nullable "
        "FROM sys.columns c WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id"
    ), {"t": out_table}).fetchall()
    if not rows:
        raise Fallback("grid table not found")
    db_coll = conn.execute(text(
        "SELECT CONVERT(NVARCHAR(128), DATABASEPROPERTYEX(DB_NAME(), 'Collation'))")).scalar()
    hier_u = {c.upper() for c in hier_cols}
    value_u = {s.upper() for s in slocs} | {"STK_TTL"}
    cols: List[dict] = []
    for name, typ, mlen, prec, _scale, coll, nullable in rows:
        u, t = name.upper(), (typ or "").lower()
        if u in hier_u and u in numeric_hier:
            ok, cast, ddl = t == "bigint", "BIGINT", "BIGINT"
        elif u in hier_u:
            ok = t == "nvarchar" and mlen == 400 and coll == db_coll
            cast, ddl = "NVARCHAR(200)", "NVARCHAR(200) COLLATE DATABASE_DEFAULT"
        elif u in value_u:
            ok, cast, ddl = t == "float" and prec == 53, "FLOAT", "FLOAT"
        else:
            raise Fallback(f"column [{name}] is not a key / SLOC / STK_TTL column")
        if not ok:
            raise Fallback(f"column [{name}] is {typ}({mlen}) {coll or ''}, not the type the build writes")
        cols.append({"name": name, "upper": u, "cast": cast, "ddl": ddl, "nullable": bool(nullable)})
    missing = (hier_u | value_u) - {c["upper"] for c in cols}
    if missing:
        raise Fallback(f"grid table lacks {sorted(missing)}")

    pk_on = False
    for index_id, iname, is_pk in conn.execute(text(
        "SELECT index_id, name, is_primary_key FROM sys.indexes "
        "WHERE object_id = OBJECT_ID(:t) AND index_id > 0"), {"t": out_table}).fetchall():
        if not (is_pk and str(iname).upper() == f"PK_{out_table}".upper()):
            raise Fallback(f"index [{iname}] on the grid table")
        keys = [r[0].upper() for r in conn.execute(text(
            "SELECT c.name FROM sys.index_columns ic JOIN sys.columns c "
            "ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE ic.object_id = OBJECT_ID(:t) AND ic.index_id = :i AND ic.key_ordinal > 0 "
            "ORDER BY ic.key_ordinal"), {"t": out_table, "i": index_id}).fetchall()]
        if keys != [h.upper() for h in hier_cols]:
            raise Fallback("primary key columns are not the grid's key")
        pk_on = True
    if conn.execute(text("SELECT COUNT(*) FROM sys.triggers WHERE parent_id = OBJECT_ID(:t)"),
                    {"t": out_table}).scalar():
        raise Fallback("trigger on the grid table")
    return cols, pk_on


# ── Plan: the old post-pivot steps as nested SELECT levels ─────────────────────

class _Plan:
    """Each old UPDATE / DELETE on the grid table becomes one SELECT level over
    the level below (alias V), so a formula's bare [COL] reads the value the
    column holds at that point of the old steps. Lookups are LEFT JOINs in
    level 0; their values ride along as hidden columns (__gbj…) until the level
    of their UPDATE."""

    def __init__(self, out_table: str, cols: List[dict]):
        self.out_table = out_table
        self.base = [c["name"] for c in cols]
        self.base_u = {c["upper"] for c in cols}
        self.order: List[str] = list(self.base)              # final grid column order
        self.name_of: Dict[str, str] = {c["upper"]: c["name"] for c in cols}
        self.type_of: Dict[str, str] = {c["upper"]: c["cast"] for c in cols}
        self.carried: List[str] = list(self.base)             # visible columns so far
        self.adds: List[str] = []                             # ALTER TABLE … ADD, old order
        self.joins: List[str] = []
        self.hidden: List[Tuple[str, str]] = [(ORD, "G.[__rn]")]
        self.levels: List[List[Tuple[str, str]]] = []
        self.passes: List[str] = []
        self.cnt_builds: List[Tuple[str, str]] = []
        self.dup_checks: List[Tuple[str, List[Tuple[str, str]]]] = []
        self.warnings: List[str] = []
        self._k = 0

    def has(self, col: str) -> bool:
        return col.upper() in self.name_of

    def carries(self, col: str) -> bool:
        return col.upper() in {c.upper() for c in self.carried}

    def alias(self) -> int:
        self._k += 1
        return self._k

    def add_column(self, col: str, type_fn, ddl_fn) -> None:
        """Old: ALTER TABLE ADD when the grid table lacks the column."""
        u = col.upper()
        if u in self.base_u:
            raise Fallback(f"lookup column [{col}] has the name of a grid column")
        if u in self.name_of:
            return
        typ = type_fn()
        self.name_of[u] = col
        self.type_of[u] = typ
        self.order.append(col)
        self.adds.append(ddl_fn(typ))

    def level(self, changes: Sequence[Tuple[str, str]]) -> None:
        self.levels.append(list(changes))
        for col, _ in changes:
            if not self.carries(col) and not col.startswith("__gb"):
                self.carried.append(self.name_of.get(col.upper(), col))

    def render(self) -> str:
        sel = [f"G.[{n}]" for n in self.base] + [f"{e} AS [{a}]" for a, e in self.hidden]
        sql = f"SELECT {', '.join(sel)}\nFROM {SRC} G" + "".join(f"\n{j}" for j in self.joins)
        carried = list(self.base) + [a for a, _ in self.hidden]
        for changes in self.levels:
            ch = {c.upper(): (c, e) for c, e in changes}
            parts = []
            for n in carried:
                if n.upper() in ch:
                    parts.append(f"{ch.pop(n.upper())[1]} AS [{n}]")
                else:
                    parts.append(f"V.[{n}]")
            for u, (c, e) in ch.items():                      # columns new at this level
                name = self.name_of.get(u, c)
                parts.append(f"{e} AS [{name}]")
                carried.append(name)
            sql = f"SELECT {', '.join(parts)}\nFROM (\n{sql}\n) V"
        return sql

    def where(self) -> str:
        return " AND ".join(f"V.[{p}] = 1" for p in self.passes) or "1 = 1"

    def final_sql(self, hier_cols: List[str], numeric_hier: Set[str]) -> str:
        """The last level, on the rows the filters kept, with step 8's fill:
        'NA' / 0 in NULL keys. [__ord] = the stage's key order (+ S5 rows),
        used only to cut the insert into chunks."""
        fill = {}
        for h in hier_cols:
            n = self.name_of[h.upper()]
            default = "0" if h.upper() in numeric_hier else "'NA'"
            fill[n.upper()] = f"ISNULL(V.[{n}], {default})"
        sel = [f"{fill[n.upper()]} AS [{n}]" if n.upper() in fill else f"V.[{n}]" for n in self.order]
        return (f"SELECT {', '.join(sel)}, V.[{ORD}] AS [__ord]\nINTO {CALC}\n"
                f"FROM (\n{self.render()}\n) V\nWHERE {self.where()}")


def _plan_lookups(conn, plan: _Plan, out_table: str, hier_cols: List[str],
                  skip_cont: bool = False, filters_only: bool = False) -> None:
    """grid_builder._apply_post_lookups, as plan levels (same checks, same order,
    same warnings; the same derived-master self-heal)."""
    from app.api.v1.endpoints import grid_builder as gb
    hier_upper = {c.upper(): c for c in hier_cols}

    for cfg in gb.POST_PIVOT_LOOKUPS:
        if filters_only and not cfg.get("filter") and not cfg.get("run_on_pivot_only"):
            continue
        if skip_cont and "CONT" in cfg.get("columns", []):
            cfg = {**cfg, "columns": [c for c in cfg.get("columns", []) if c != "CONT"]}
            if not cfg["columns"]:
                continue
        if not all(r in hier_upper for r in cfg["requires"]):
            continue

        lookup_table = gb._resolve_template(cfg["lookup_table"], hier_cols)
        try:
            from app.services import derived_masters as _dm
            if _dm.is_derived_master_table(lookup_table):
                _dm.ensure_derived_master(conn, lookup_table)
        except Exception as _e:
            logger.warning(f"derived_masters.ensure failed for {lookup_table}: {_e}")

        exists = conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = :tn"
        ), {"tn": lookup_table}).scalar() > 0
        if not exists:
            plan.warnings.append(f"Lookup table '{lookup_table}' not found in DB")
            if "Master_CONT_" in cfg.get("lookup_table", ""):
                default_cols = [c for c in cfg.get("columns", []) if c != "*"]
                if default_cols:
                    for col in default_cols:
                        plan.add_column(col, lambda: "FLOAT",
                                        lambda typ, col=col: f"ALTER TABLE [{out_table}] ADD [{col}] FLOAT NULL")
                    _plan_one_over_count(plan, default_cols,
                                         hier_upper.get("WERKS", "WERKS"),
                                         hier_upper.get("MAJ_CAT", "MAJ_CAT"))
                    plan.warnings.append(f"Column(s) {default_cols} set to 1/COUNT(WERKS+MAJ_CAT) "
                                         f"('{lookup_table}' not found)")
            continue

        lkp_rows = conn.execute(text(
            "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :tbl"
        ), {"tbl": lookup_table}).fetchall()
        lkp_actual_cols = {r[0].upper(): r[0] for r in lkp_rows}
        lkp_types = {r[0].upper(): str(r[1] or "").lower() for r in lkp_rows}

        join_on: Dict[str, str] = {}
        join_skip = False
        for out_col, lkp_col in cfg["join_on"].items():
            resolved_out = gb._resolve_template(out_col, hier_cols)
            resolved_lkp = gb._resolve_template(lkp_col, hier_cols)
            if resolved_lkp.upper() not in lkp_actual_cols:
                matched = None
                for actual_upper, actual_name in lkp_actual_cols.items():
                    if resolved_lkp.upper().endswith(actual_upper) or actual_upper.endswith(resolved_lkp.upper()):
                        matched = actual_name
                        break
                if matched:
                    resolved_lkp = matched
                else:
                    plan.warnings.append(f"Column [{resolved_lkp}] not found in {lookup_table}")
                    join_skip = True
                    break
            else:
                resolved_lkp = lkp_actual_cols[resolved_lkp.upper()]
            join_on[resolved_out] = resolved_lkp
        if join_skip:
            continue

        columns = cfg["columns"]
        all_lkp_col_rows = conn.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = :tbl ORDER BY ORDINAL_POSITION"
        ), {"tbl": lookup_table}).fetchall()
        lkp_col_set = {r[0].upper() for r in all_lkp_col_rows}
        if columns == ["*"]:
            join_target_cols = {v.upper() for v in join_on.values()}
            columns = [r[0] for r in all_lkp_col_rows if r[0].upper() not in join_target_cols]
        else:
            columns = [c for c in columns if c.upper() in lkp_col_set]
        if not columns:
            continue

        for col in columns:
            plan.add_column(col, lambda col=col: get_col_type_sql(conn, lookup_table, col),
                            lambda typ, col=col: f"ALTER TABLE [{out_table}] ADD [{col}] {typ} NULL")

        pairs = []
        for ok, lv in join_on.items():
            oc = hier_upper.get(ok.upper(), ok)
            if oc.upper() not in plan.base_u:
                raise Fallback(f"join column [{oc}] is not a grid column")
            pairs.append((plan.name_of[oc.upper()], lv))

        k = plan.alias()
        a, m = f"L{k}", f"__gbj{k}m"
        plan.joins.append(f"LEFT JOIN [{lookup_table}] {a} WITH (NOLOCK) ON "
                          + " AND ".join(f"G.[{oc}] = {a}.[{lv}]" for oc, lv in pairs))
        plan.hidden.append((m, f"{a}.[{pairs[0][1]}]"))   # NOT NULL exactly when the row matched
        plan.dup_checks.append((lookup_table, [(plan.type_of[oc.upper()], lv, lkp_types.get(lv.upper(), ""))
                                               for oc, lv in pairs]))
        changes = []
        for i, col in enumerate(columns):
            h = f"__gbj{k}c{i}"
            plan.hidden.append((h, f"{a}.[{col}]"))
            prev = f"[{plan.name_of[col.upper()]}]" if plan.carries(col) else "NULL"
            changes.append((col, f"CASE WHEN [{m}] IS NOT NULL THEN CAST([{h}] AS {plan.type_of[col.upper()]}) "
                                 f"ELSE {prev} END"))
        plan.level(changes)

        # CONT fallback: store-level CONT NULL → company ('CO') row
        if "Master_CONT_" in cfg.get("lookup_table", "") and "CONT" in columns:
            has_st_cd = conn.execute(text(
                "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME = :tbl AND COLUMN_NAME = 'ST_CD'"
            ), {"tbl": lookup_table}).scalar() > 0
            if has_st_cd:
                if not any(lv.upper() == "ST_CD" for _, lv in pairs):
                    raise Fallback(f"{lookup_table}: CO fallback without an ST_CD join")
                k2 = plan.alias()
                a2, m2 = f"L{k2}", f"__gbj{k2}m"
                co_on = [f"{a2}.[ST_CD] = 'CO'" if lv.upper() == "ST_CD" else f"G.[{oc}] = {a2}.[{lv}]"
                         for oc, lv in pairs]
                plan.joins.append(f"LEFT JOIN [{lookup_table}] {a2} WITH (NOLOCK) ON " + " AND ".join(co_on))
                plan.hidden.append((m2, f"{a2}.[ST_CD]"))
                null_check = " AND ".join(f"[{plan.name_of[c.upper()]}] IS NULL" for c in columns)
                changes = []
                for i, col in enumerate(columns):
                    h = f"__gbj{k2}c{i}"
                    plan.hidden.append((h, f"{a2}.[{col}]"))
                    changes.append((col, f"CASE WHEN {null_check} AND [{m2}] IS NOT NULL "
                                         f"THEN CAST([{h}] AS {plan.type_of[col.upper()]}) "
                                         f"ELSE [{plan.name_of[col.upper()]}] END"))
                plan.level(changes)

        flt = cfg.get("filter")
        if flt:
            fcol, fval = flt["column"], flt["value"]
            if not plan.carries(fcol):
                raise Fallback(f"filter column [{fcol}] not on the grid")
            p = f"__gbp{plan.alias()}"
            plan.level([(p, f"CASE WHEN ISNULL(CAST([{plan.name_of[fcol.upper()]}] AS NVARCHAR(50)), '') "
                            f"<> {_nstr(fval)} THEN 0 ELSE 1 END")])
            plan.passes.append(p)


def _plan_one_over_count(plan: _Plan, cols: List[str], werks_col: str, majcat_col: str) -> None:
    """Master_CONT_<X> missing: CONT = 1 / rows per WERKS + MAJ_CAT, counted on
    the rows left at this point (after the LISTING filter), raw keys."""
    for c in (werks_col, majcat_col):
        if c.upper() not in plan.base_u:
            raise Fallback(f"1/COUNT on [{c}], not a grid column")
    w, mc = plan.name_of[werks_col.upper()], plan.name_of[majcat_col.upper()]
    k = plan.alias()
    cnt = f"#gb_cnt{k}"
    plan.cnt_builds.append((cnt, (
        f"SELECT V.[{w}] AS [{w}], V.[{mc}] AS [{mc}], COUNT(*) AS [cnt]\nINTO {cnt}\n"
        f"FROM (\n{plan.render()}\n) V\nWHERE {plan.where()}\nGROUP BY V.[{w}], V.[{mc}]")))
    a, m, n = f"C{k}", f"__gbj{k}m", f"__gbj{k}n"
    plan.joins.append(f"LEFT JOIN {cnt} {a} ON G.[{w}] = {a}.[{w}] AND G.[{mc}] = {a}.[{mc}]")
    plan.hidden += [(m, f"{a}.[{w}]"), (n, f"{a}.[cnt]")]
    changes = []
    for col in cols:
        prev = f"[{plan.name_of[col.upper()]}]" if plan.carries(col) else "NULL"
        changes.append((col, f"CASE WHEN [{m}] IS NOT NULL THEN CAST(CAST(1.0 / [{n}] AS FLOAT) "
                             f"AS {plan.type_of[col.upper()]}) ELSE {prev} END"))
    plan.level(changes)


def _plan_float_col(plan: _Plan, out_table: str, col: str) -> None:
    """db_helpers.ensure_column(conn, out_table, col) — FLOAT."""
    plan.add_column(col, lambda: "FLOAT", lambda typ: f"ALTER TABLE [{out_table}] ADD [{col}] {typ} NULL")


def _plan_lw(plan: _Plan) -> None:
    """grid_builder._apply_lw_sale_growth."""
    if not (plan.has(SALE_Q_COL) and plan.has(LW_COL)):
        return
    u = SALE_Q_COL.upper()
    plan.level([(plan.name_of[u], f"CAST({lw_sql()} AS {plan.type_of[u]})")])


def _plan_calc(plan: _Plan, out_table: str) -> None:
    """grid_builder._calculate_grid_columns."""
    has = plan.has
    alc = "ALC_D" if has("ALC_D") else ("SAL_D" if has("SAL_D") else "ALC_D")
    acs = "ACS_D" if has("ACS_D") else ("DPN" if has("DPN") else "ACS_D")
    mbq_required = ["SAL_PD", alc, "DISP_Q", "DISP_GR_DGR", "BGT_SL_GR_DGR"]
    mbq_missing = [c for c in mbq_required if not has(c)]
    if mbq_missing:
        plan.warnings.append(f"MBQ skipped: missing {mbq_missing}")
    else:
        _plan_float_col(plan, out_table, "MBQ")
        plan.level([("MBQ", f"CAST({mbq_raw_sql(alc)} AS FLOAT)")])
        if has("CONT"):
            plan.level([("MBQ", f"CAST({MBQ_CONT_SQL} AS FLOAT)")])

    on = one_growth.is_on()
    opt_required = ["DISP_Q", "CONT", acs] + ([] if on else ["DISP_GR_DGR"])
    opt_missing = [c for c in opt_required if not has(c)]
    if opt_missing:
        plan.warnings.append(f"OPT_CNT skipped: missing {opt_missing}")
    else:
        _plan_float_col(plan, out_table, "OPT_CNT")
        plan.level([("OPT_CNT", f"CAST({one_growth.opt_cnt_sql(acs, on)} AS FLOAT)")])

    _plan_lw(plan)

    if has("STK_TTL") and has(SALE_Q_COL):
        _plan_float_col(plan, out_table, "STR")
        plan.level([("STR", f"CAST({str_sql()} AS FLOAT)")])

    if has("DISP_Q") and has("CONT"):
        plan.level([(plan.name_of["DISP_Q"], f"CAST({DISP_Q_SQL} AS {plan.type_of['DISP_Q']})")])


def _plan_post_pivot(conn, plan: _Plan, grid: dict, out_table: str, hier_cols: List[str]) -> None:
    """grid_builder._apply_post_pivot_steps."""
    is_article_grid = any(c in hier_cols for c in _ARTICLE_COLS)
    if grid.get("pivot_only"):
        _plan_lookups(conn, plan, out_table, hier_cols, filters_only=True, skip_cont=True)
        _plan_lw(plan)
    elif is_article_grid:
        _plan_lookups(conn, plan, out_table, hier_cols, skip_cont=True)
        _plan_lw(plan)
    else:
        _plan_lookups(conn, plan, out_table, hier_cols)
        _plan_calc(plan, out_table)


def _dup_key_sql(lookup_table: str, keys: List[Tuple[str, str, str]]) -> str:
    """A lookup key value matching more than one row (the old UPDATE … JOIN
    took any one of them; a LEFT JOIN would add rows) → old steps. The key is
    compared as the join compares it: a text key against a BIGINT / FLOAT grid
    column is compared as a number."""
    exprs = []
    for gtype, lcol, ltype in keys:
        if gtype in ("BIGINT", "FLOAT") and ltype in _STRING_TYPES:
            exprs.append(f"TRY_CAST(L.[{lcol}] AS {gtype})")
        else:
            exprs.append(f"L.[{lcol}]")
    return (f"SELECT TOP 1 1 FROM [{lookup_table}] L WITH (NOLOCK) "
            f"WHERE {' AND '.join(e + ' IS NOT NULL' for e in exprs)} "
            f"GROUP BY {', '.join(exprs)} HAVING COUNT(*) > 1")


# ── Entry point ─────────────────────────────────────────────────────────────────

def build(conn, *, grid: dict, out_table: str, hier_cols: List[str], slocs: List[str],
          numeric_hier: Set[str], mp_cols_upper: dict, merge_case_cache: dict,
          stage_table: str, chunk_size: int) -> Optional[dict]:
    """Steps 5-8 of a grid build in one pass, after the stage SELECT and the
    old DDL (grid table emptied). Returns the build result, or None when the
    caller must run the old steps (the staged rows and the emptied grid table
    are left as the old steps expect them)."""
    from app.api.v1.endpoints import grid_builder as gb
    gid = grid.get("id")
    t0 = time.time()
    tmp = [SRC, CALC]
    try:
        plan, timings = _prepare(conn, gb, grid, out_table, hier_cols, slocs, numeric_hier,
                                 mp_cols_upper, merge_case_cache, stage_table, tmp)
    except Exception as e:
        why = str(e) if isinstance(e, Fallback) else f"{type(e).__name__}: {str(e)[:300]}"
        logger.warning(f"[grid {gid}] one-pass build not used for {out_table} ({why}) — old steps run")
        try:
            conn.rollback()
        except Exception:
            pass
        for t in tmp:
            _drop_temp(conn, t)
        return None

    t_write = time.time()
    try:
        rows, pk_warn = _write(conn, gb, grid, out_table, hier_cols, numeric_hier, plan, chunk_size)
        timings.append(f"write {time.time() - t_write:.1f}s")
    finally:
        for t in tmp + [stage_table]:
            _drop_temp(conn, t)
    warnings = plan.warnings + pk_warn
    logger.info(f"[grid {gid}] one-pass build {out_table}: {rows} rows in "
                f"{time.time() - t0:.1f}s ({', '.join(timings)})")
    return {"rows": rows, "error": None, "warnings": warnings, "build": "one-pass"}


def _prepare(conn, gb, grid, out_table, hier_cols, slocs, numeric_hier, mp_cols_upper,
             merge_case_cache, stage_table, tmp: List[str]) -> Tuple[_Plan, List[str]]:
    """tempdb only: #gb_src (+ S5), the plan, the lookup key checks, #gb_calc."""
    timings: List[str] = []
    t = time.time()
    cols, pk_on = _grid_table(conn, out_table, hier_cols, slocs, numeric_hier)

    # 1. staged rows typed like the grid table (the old chunked INSERT's conversion),
    #    with the stage's [__rn] (ROW_NUMBER over the keys) as the insert order
    _drop_temp(conn, SRC)
    _exec(conn, f"CREATE TABLE {SRC} ("
                + ", ".join(f"[{c['name']}] {c['ddl']} {'NULL' if c['nullable'] else 'NOT NULL'}" for c in cols)
                + ", [__rn] BIGINT NULL)")
    ins = ", ".join(f"[{c}]" for c in list(hier_cols) + list(slocs) + ["STK_TTL"])
    _exec(conn, f"INSERT INTO {SRC} WITH (TABLOCK) ({ins}, [__rn]) SELECT {ins}, [__rn] FROM {stage_table}")
    timings.append(f"rows {time.time() - t:.1f}s")

    # 2. S5 synthetic store rows — same function, into #gb_src; they go after the staged rows
    t = time.time()
    if not grid.get("pivot_only"):
        row_scope = gb._grid_row_scope(grid)
        n_syn = gb._insert_missing_msa_rows(conn, SRC, hier_cols, slocs, numeric_hier,
                                            mp_cols_upper, merge_case_cache, scope=row_scope)
        logger.info(f"[grid {grid.get('id')}] one-pass S5 rows (GRID_ROW_SCOPE={row_scope}): {n_syn}")
        # S5 rows have no [__rn]: number them after the staged rows (always — the
        # driver may not report the S5 row count)
        base = int(conn.execute(text(f"SELECT ISNULL(MAX([__rn]), 0) FROM {SRC}")).scalar() or 0)
        keys = ", ".join(f"[{h}]" for h in hier_cols)
        _exec(conn, f"""
            ;WITH S AS (SELECT [__rn], ROW_NUMBER() OVER (ORDER BY {keys}) AS [n]
                        FROM {SRC} WHERE [__rn] IS NULL)
            UPDATE S SET [__rn] = [n] + :base
        """, {"base": base})
    if pk_on:
        # the old INSERTs ran against the previous run's primary key
        dup = conn.execute(text(
            f"SELECT TOP 1 1 FROM {SRC} GROUP BY {', '.join(f'[{h}]' for h in hier_cols)} "
            f"HAVING COUNT(*) > 1")).fetchone()
        if dup:
            raise Fallback("staged rows repeat a key of the grid's primary key")
    timings.append(f"S5 {time.time() - t:.1f}s")

    # 3. plan the lookups and maths (same checks / warnings / derived-master self-heal)
    t = time.time()
    plan = _Plan(out_table, cols)
    _plan_post_pivot(conn, plan, grid, out_table, hier_cols)
    t_plan = time.time()
    for lookup_table, keys_ in plan.dup_checks:
        if conn.execute(text(_dup_key_sql(lookup_table, keys_))).fetchone():
            raise Fallback(f"{lookup_table}: a join key matches more than one row")
    for name, sql in plan.cnt_builds:
        tmp.append(name)
        _drop_temp(conn, name)
        _exec(conn, sql)

    # 4. ONE select: lookups, maths, filters, key fill
    _drop_temp(conn, CALC)
    t_sel = time.time()
    _exec(conn, plan.final_sql(hier_cols, numeric_hier))
    t_chk = time.time()
    for name, _ in plan.cnt_builds:
        _drop_temp(conn, name)
    _drop_temp(conn, SRC)

    # 5. step 8's de-duplication, only when a filled key repeats (NULL and
    #    'NA' / 0 rows), with the old statement; and the 900-byte key check:
    #    the primary key is made on the EMPTY grid table, so a wider key would
    #    fail the insert where the old steps skipped the key ("PK creation skipped").
    keys = ", ".join(f"[{h}]" for h in hier_cols)
    wide = sum(8 if h.upper() in numeric_hier else 400 for h in hier_cols) > 900
    klen = " + ".join(f"ISNULL(DATALENGTH([{h}]), 0)" for h in hier_cols) if wide else "0"
    n_max, k_max = conn.execute(text(
        f"SELECT ISNULL(MAX([c]), 0), ISNULL(MAX([k]), 0) FROM "
        f"(SELECT COUNT(*) AS [c], MAX({klen}) AS [k] FROM {CALC} GROUP BY {keys}) X")).fetchone()
    if k_max and k_max > 900:
        raise Fallback(f"a key is {k_max} bytes, over the 900-byte primary key limit")
    if n_max and n_max > 1:
        _exec(conn, f"""
                ;WITH CTE AS (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY [STK_TTL] DESC) AS rn
                    FROM {CALC}
                )
                DELETE FROM CTE WHERE rn > 1
            """)
    t_idx = time.time()
    # each insert chunk reads one [__ord] range (stage key order) instead of the whole heap
    _exec(conn, f"CREATE UNIQUE CLUSTERED INDEX [IX_gb_calc_ord] ON {CALC} ([__ord])")
    timings.append(f"calc {time.time() - t:.1f}s [plan {t_plan - t:.1f}s, checks {t_sel - t_plan:.1f}s, "
                   f"select {t_chk - t_sel:.1f}s, dedupe {t_idx - t_chk:.1f}s, index {time.time() - t_idx:.1f}s]")
    logger.info(f"[grid {grid.get('id')}] one-pass {out_table}: {len(plan.joins)} joins, "
                f"{len(plan.levels)} levels" + (", duplicate keys removed" if n_max and n_max > 1 else ""))
    return plan, timings


def _write(conn, gb, grid, out_table, hier_cols, numeric_hier, plan: _Plan,
           chunk_size: int) -> Tuple[int, List[str]]:
    """The grid table (emptied by the old DDL): old ALTERs, primary key on the
    empty table, then #gb_calc in key order, in the old chunk size."""
    run = gb._run
    for ddl in plan.adds:
        try:
            run(conn, ddl)
        except Exception as e:  # the old ALTERs swallow this too; the INSERT then reports it
            logger.warning(f"[grid {grid.get('id')}] {ddl}: {e}")

    pk_warn: List[str] = []
    pk_name = f"PK_{out_table}"
    pk_cols_str = ", ".join(f"[{c}]" for c in hier_cols)
    try:
        run(conn, f"""
                IF EXISTS (SELECT 1 FROM sys.key_constraints WHERE name='{pk_name}')
                    ALTER TABLE [{out_table}] DROP CONSTRAINT [{pk_name}]
            """)
        for c in hier_cols:
            ctype = "BIGINT" if c.upper() in numeric_hier else "NVARCHAR(200)"
            run(conn, f"ALTER TABLE [{out_table}] ALTER COLUMN [{c}] {ctype} NOT NULL")
        run(conn, f"ALTER TABLE [{out_table}] ADD CONSTRAINT [{pk_name}] PRIMARY KEY ({pk_cols_str})")
    except Exception as e:
        pk_warn.append(f"PK creation skipped: {str(e)[:100]}")
        logger.warning(f"Could not create PK on {out_table}: {e}")

    max_ord = int(conn.execute(text(f"SELECT ISNULL(MAX([__ord]), 0) FROM {CALC}")).scalar() or 0)
    cols_sql = ", ".join(f"[{n}]" for n in plan.order)
    chunk_sql = (f"INSERT INTO [{out_table}] WITH (TABLOCK) ({cols_sql}) "
                 f"SELECT {cols_sql} FROM {CALC} WHERE [__ord] BETWEEN :lo AND :hi")
    lo, chunk_idx = 1, 0
    while lo <= max_ord:
        hi = lo + chunk_size - 1
        chunk_idx += 1

        def _do_chunk(_lo=lo, _hi=hi):
            try:
                conn.rollback()
            except Exception:
                pass
            conn.execute(text(chunk_sql), {"lo": _lo, "hi": _hi})
            conn.commit()

        gb._retry_on_log_full(f"one-pass chunk={chunk_idx} grid={grid.get('id')} rows={lo}-{hi}", _do_chunk)
        lo += chunk_size

    rows = int(conn.execute(text(f"SELECT COUNT(*) FROM [{out_table}]")).scalar() or 0)
    return rows, pk_warn
