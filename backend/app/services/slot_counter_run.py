"""
Slot counter — the run side (option slot plan, Phase 3). The counting rules live in
services/slot_counter.py; this module reads the listing working table, counts every wall
and writes the results. READ ONLY towards allocation: it runs after Part 7 (steps 1–2,
before allocation) and after Part 8.5 (every step + end), never inside the engine, and it
never writes a column the engine or the BDC reads.

Writes (only when the Listing page's Slot counter is On):
    ARS_OPT_SLOT_WALL   one row per store × MAJ_CAT with a plan: MJ_SLOT_* step figures
    ARS_OPT_SLOT_LINE   one row per slot (and one per NO_SLOT design, no slot number)
    ARS_LISTING_WORKING SLOT_TAG / SLOT_STEP / SLOT_HOOKS / SLOT_NO_FIRST / SLOT_NO_LAST /
                        SLOT_OVER / SLOT_HALF / SLOT_BLOCK_GRID / SLOT_NOTE on each design
Both new tables hold the current run only; parked_history parks them with the run
(→ _PARKED → _HISTORY on Approve). With the counter Off they are dropped at the end of a
run (a no-op when they do not exist), so an old run's slots are never parked with a new run.

Allocation's order is RL → TBC → TBL, round by round, ALLOC_SEQ inside a round; the
counter replays the finished run in that order, so its step figures are the ones the run
had after each allocation step (blueprint: "a replay of the finished run gives the same
step numbers").
"""
from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd
from loguru import logger
from sqlalchemy import text

from app.services import slot_counter as SC

WALL_TABLE = "ARS_OPT_SLOT_WALL"
LINE_TABLE = "ARS_OPT_SLOT_LINE"
CHUNK_CATS = 40

GRIDS = ("MERGE_RNG_SEG", "RNG_SEG", "FIT", "M_YARN_02", "WEAVE_2", "FAB", "CLR", "M_VND_CD")

DESIGN_COLS: List[Tuple[str, str]] = [
    ("SLOT_TAG", "NVARCHAR(10)"), ("SLOT_STEP", "NVARCHAR(12)"), ("SLOT_HOOKS", "INT"),
    ("SLOT_NO_FIRST", "INT"), ("SLOT_NO_LAST", "INT"), ("SLOT_OVER", "TINYINT"),
    ("SLOT_HALF", "TINYINT"), ("SLOT_BLOCK_GRID", "NVARCHAR(40)"), ("SLOT_NOTE", "NVARCHAR(200)"),
]
WALL_COLS: List[Tuple[str, str]] = [
    ("WERKS", "NVARCHAR(100)"), ("MAJ_CAT", "NVARCHAR(200)"), ("SLOT_STAGE", "NVARCHAR(10)"),
    ("ACS_D", "FLOAT"), ("MIX_F", "FLOAT"),
    ("MJ_SLOT_PLAN", "INT"), ("MJ_SLOT_MIX1", "INT"), ("MJ_SLOT_L", "INT"), ("MJ_SLOT_ROOM1", "INT"),
    ("MJ_SLOT_RLX", "INT"), ("MJ_SLOT_TBC", "INT"), ("MJ_SLOT_MIX2", "INT"), ("MJ_SLOT_ROOM2", "INT"),
    ("MJ_SLOT_NL", "INT"), ("MJ_SLOT_FILL", "INT"), ("MJ_SLOT_NOSLOT", "INT"), ("MJ_SLOT_HALF", "INT"), ("MJ_SLOT_MIX3", "INT"),
    ("MJ_SLOT_MIX", "INT"), ("MJ_SLOT_USED", "INT"), ("MJ_SLOT_OVER", "INT"), ("MJ_SLOT_OPEN", "INT"),
    ("MJ_SLOT_OPEN_WHY", "NVARCHAR(20)"), ("MJ_MIX_STK", "FLOAT"), ("MJ_SLOT_NEED", "FLOAT"),
    ("MJ_SLOT_SENT", "FLOAT"), ("PLAN_BASIS", "NVARCHAR(10)"), ("COUNTED_AT", "DATETIME"),
    # the run and the settings it was counted with (the board's Check replays with them)
    ("SESSION_ID", "NVARCHAR(50)"), ("MIX_MODE", "NVARCHAR(20)"), ("DISPLAY_PCT", "FLOAT"),
    ("DEFAULT_ACS", "FLOAT"), ("HALF_FROM", "FLOAT"), ("LIVE_RULE", "NVARCHAR(10)"),
    ("PLAN_ZERO", "NVARCHAR(10)"), ("OPTION_GROWTH", "TINYINT"),
]
LINE_COLS: List[Tuple[str, str]] = [
    ("WERKS", "NVARCHAR(100)"), ("MAJ_CAT", "NVARCHAR(200)"), ("SLOT_NO", "INT"),
    ("SLOT_STEP", "NVARCHAR(12)"), ("LINE_NO", "INT"), ("LINE_OF", "INT"),
    ("GEN_ART_NUMBER", "BIGINT"), ("CLR", "NVARCHAR(200)"), ("MIX_BAG", "NVARCHAR(400)"),
    ("SLOT_TAG", "NVARCHAR(10)"), ("PCS", "FLOAT"), ("SLOT_OVER", "TINYINT"), ("SLOT_HALF", "TINYINT"),
    ("SLOT_NOTE", "NVARCHAR(200)"),
]


# ── settings ────────────────────────────────────────────────────────────────
def settings_from(req: Any, mix_default: float) -> SC.Settings:
    return SC.Settings(
        display_pct=float(getattr(req, "stock_threshold_pct", 0.6) or 0.6),
        default_acs=float(getattr(req, "default_acs_d", 18.0) or 18.0),
        mix_f=float(mix_default or 1.2),
        half_from=float(getattr(req, "slot_half_from", 0.0) or 0.0),
        live_rule=str(getattr(req, "slot_live_rule", "fill") or "fill"),
        plan_basis=str(getattr(req, "slot_plan_basis", "category") or "category"),
        plan_zero=str(getattr(req, "slot_plan_zero", "skip") or "skip"),
        option_growth=bool(getattr(req, "slot_option_growth", False)),
    )


def bag_mode(mix_mode: str) -> str:
    m = str(mix_mode or "st_maj_rng").lower()
    return "seg" if m == "st_maj_rng" else ("each" if m in ("each", "mark") else "one")


# ── small SQL helpers ───────────────────────────────────────────────────────
def _oid(table: str) -> str:
    """OBJECT_ID argument: a #temp table lives in tempdb (the SQL Server tests use #temp)."""
    return f"tempdb..{table}" if table.startswith("#") else table


def _syscols(table: str) -> str:
    return "tempdb.sys.columns" if table.startswith("#") else "sys.columns"


def _cols(conn, table: str) -> List[str]:
    return [r[0] for r in conn.execute(text(
        f"SELECT name FROM {_syscols(table)} WHERE object_id = OBJECT_ID(:t) ORDER BY column_id"),
        {"t": _oid(table)})]


def drop_tables(conn, run) -> None:
    """Counter Off: drop the current-run slot tables if a previous On run left them,
    so parking never takes an old run's slots. A no-op when they do not exist."""
    for t in (WALL_TABLE, LINE_TABLE):
        run(conn, f"IF OBJECT_ID('{_oid(t)}','U') IS NOT NULL DROP TABLE [{t}]")


def _create(conn, run, table: str, cols: List[Tuple[str, str]]) -> None:
    run(conn, f"IF OBJECT_ID('{_oid(table)}','U') IS NOT NULL DROP TABLE [{table}]")
    run(conn, f"CREATE TABLE [{table}] (" + ", ".join(f"[{c}] {t} NULL" for c, t in cols) + ")")


def _ensure_design_cols(conn, run, working: str) -> None:
    have = {c.upper() for c in _cols(conn, working)}
    for c, t in DESIGN_COLS:
        if c not in have:
            run(conn, f"ALTER TABLE [{working}] ADD [{c}] {t} NULL")


# ── loading one chunk of walls ──────────────────────────────────────────────
def _num(v, default=0.0) -> float:
    try:
        f = float(v)
        return default if pd.isna(f) else f
    except (TypeError, ValueError):
        return default


def _txt(v) -> str:
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v).strip()


def _sel(cols: Iterable[str], have: set) -> List[str]:
    return [c for c in dict.fromkeys(cols) if c.upper() in have]


def _fetch(conn, sql: str, params: dict) -> Tuple[List[str], List[tuple]]:
    res = conn.execute(text(sql), params)
    return list(res.keys()), res.fetchall()


def _load_chunk(conn, working: str, cats: List[str], have: set, after_alloc: bool,
                s: SC.Settings, all_rows: bool = False) -> Dict[str, Any]:
    """One chunk of MAJ_CATs, read with plain SELECTs (no pandas):
        walls   (WERKS, MAJ_CAT) -> plan / ACS_D / need / display quantity  (every wall)
        designs the rows that can take a slot or a MIX bag: MIX, L, RL, TBC and - after
                allocation - TBL that were sent (an unsent TBL never takes a slot; its
                OPT_STATUS says what it is). all_rows: every TBL too (the open-slot fill
                reads the walls inside the engine and puts the sent pieces on them)
        grids   (WERKS, MAJ_CAT, grid) -> {value: (plan, CONT)}  (grids basis only)"""
    params = {f"c{i}": c for i, c in enumerate(cats)}
    inn = "[MAJ_CAT] IN (" + ", ".join(f":c{i}" for i in range(len(cats))) + ")"
    W = f"FROM [{working}] WITH (NOLOCK) WHERE {inn}"
    agg = []
    for c, a in (("MJ_OPT_CNT", "PLAN"), ("MJ_MBQ", "MBQ"), ("MJ_STK_TTL_ORIG", "STK0"), ("MJ_REQ", "REQ"),
                 ("MJ_DISP_Q", "DISP")):
        agg.append(f"MAX([{c}]) AS [{a}]" if c.upper() in have else f"CAST(NULL AS FLOAT) AS [{a}]")
    acs = ("MAX(CASE WHEN ISNULL([OPT_TYPE], '') <> 'MIX' THEN [ACS_D] END) AS [ACS_NM], MAX([ACS_D]) AS [ACS_ALL]"
           if "ACS_D" in have else "CAST(NULL AS FLOAT) AS [ACS_NM], CAST(NULL AS FLOAT) AS [ACS_ALL]")
    mixf = ("MAX(CASE WHEN [OPT_TYPE] = 'MIX' THEN [MIX_F] END) AS [MIXF]" if "MIX_F" in have
            else "CAST(NULL AS FLOAT) AS [MIXF]")
    _, wrows = _fetch(conn, f"SELECT [WERKS], [MAJ_CAT], {', '.join(agg)}, {acs}, {mixf} {W} "
                            f"GROUP BY [WERKS], [MAJ_CAT]", params)
    walls = {(_txt(r[0]), _txt(r[1])): tuple(r) for r in wrows}

    want = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE", "STK_TTL", "I_ROD", "RNG_SEG"]
    if after_alloc:
        want += ["ALLOC_QTY", "ALLOC_SEQ", "OPT_STATUS"]
    if s.plan_basis == "grids":
        want += list(GRIDS)
    sel = _sel(want, have)
    # a design the open-slot fill sent (its listing row carries the fill's booking trace)
    fill = (", CASE WHEN [ALLOC_REMARKS] LIKE '%.SLOT_FILL.rk%' THEN 1 ELSE 0 END AS [SLOT_FILL]"
            if after_alloc and "ALLOC_REMARKS" in have else "")
    keep = ("1 = 1" if all_rows else
            "[OPT_TYPE] <> 'TBL' OR ISNULL([ALLOC_QTY], 0) > 0" if after_alloc else "[OPT_TYPE] <> 'TBL'")
    dcols, drows = _fetch(conn, f"SELECT {', '.join(f'[{c}]' for c in sel)}{fill} {W} AND ({keep})", params)

    grids: Dict[Tuple[str, str, str], Dict[str, Tuple[float, float]]] = {}
    gs = [g for g in GRIDS if {g.upper(), f"{g}_OPT_CNT".upper()} <= have] if s.plan_basis == "grids" else []
    if gs:
        # one scan for every grid (GROUPING SETS), not one GROUP BY per grid: 30 s → a few s
        flags = ", ".join(f"GROUPING([{g}]) AS [G{i}]" for i, g in enumerate(gs))
        vals = ", ".join(f"[{g}]" for g in gs)
        plans = ", ".join(f"MAX([{g}_OPT_CNT])" for g in gs)
        conts = ", ".join(f"MAX([{g}_CONT])" if f"{g}_CONT".upper() in have else "CAST(NULL AS FLOAT)" for g in gs)
        sets = ", ".join(f"([WERKS], [MAJ_CAT], [{g}])" for g in gs)
        _, grows = _fetch(conn, f"SELECT [WERKS], [MAJ_CAT], {flags}, {vals}, {plans}, {conts} {W} "
                                f"AND ISNULL([OPT_TYPE], '') <> 'MIX' GROUP BY GROUPING SETS ({sets})", params)
        n = len(gs)
        for r in grows:
            k = next((i for i in range(n) if not r[2 + i]), None)
            v = None if k is None else r[2 + n + k]
            if v is None:
                continue                                  # a NULL grid value has no plan of its own
            grids.setdefault((_txt(r[0]), _txt(r[1]), gs[k]), {})[_txt(v)] = (_num(r[2 + 2 * n + k]),
                                                                              _num(r[2 + 3 * n + k]))
    return {"walls": walls, "dcols": dcols, "drows": drows, "grids": grids}


def _flags(conn) -> Dict[str, Dict[str, int]]:
    """Grid Hierarchy flags per MAJ_CAT (1 = the grid counts as Secondary)."""
    try:
        df = pd.read_sql(text("SELECT * FROM [ARS_GRID_HIERARCHY] WITH (NOLOCK)"), conn)
    except Exception:
        return {}
    out: Dict[str, Dict[str, int]] = {}
    for _, r in df.iterrows():
        out[_txt(r.get("MAJ_CAT"))] = {g: int(_num(r.get(g), 0)) for g in GRIDS if g in df.columns}
    return out


def _growth_bands(conn) -> List[Tuple[float, Optional[float], float]]:
    try:
        rows = conn.execute(text("SELECT cont_pct_lo, cont_pct_hi, growth_pct FROM [ARS_SEC_CAP_GROWTH_MATRIX] "
                                 "ORDER BY seq")).fetchall()
        return [(_num(a), (None if b is None else _num(b)), _num(g, 100)) for a, b, g in rows]
    except Exception:
        return []


def _growth_for(share_pct: float, bands) -> float:
    for lo, hi, g in bands:
        if share_pct >= lo and (hi is None or share_pct < hi):
            return g / 100.0
    return 1.0


def _walls(chunk: Dict[str, Any], s: SC.Settings, mixf_by_cat: Dict[str, float], bagm: str,
           flags: Dict[str, Dict[str, int]], bands, after_alloc: bool):
    """Yield (Wall, [Design], MIX factor) per store x MAJ_CAT of the chunk."""
    ix = {c.upper(): i for i, c in enumerate(chunk["dcols"])}

    def get(r, c):
        i = ix.get(c)
        return None if i is None else r[i]

    by_wall: Dict[Tuple[str, str], List[tuple]] = {}
    for r in chunk["drows"]:
        by_wall.setdefault((_txt(get(r, "WERKS")), _txt(get(r, "MAJ_CAT"))), []).append(r)
    for (werks, maj), w in chunk["walls"].items():
        plan, mbq, stk0, req, disp, acs_nm, acs_all, mixf = w[2:]
        plan = None if plan is None or _num(plan) <= 0 else float(plan)
        acs = acs_nm if acs_nm is not None else acs_all
        need = (_num(mbq) - _num(stk0)) if mbq is not None else _num(req)
        wall = SC.Wall(werks, maj, plan=plan, acs=None if acs is None else float(acs), need=max(need, 0.0))
        rows = by_wall.get((werks, maj), [])
        if s.plan_basis == "grids" and plan:
            f = flags.get(maj, {})
            wall.counted_grids = tuple(x for x in GRIDS if (werks, maj, x) in chunk["grids"] and
                                       (x in SC.PRIMARY_GRIDS or f.get(x, 0) == 1))
            acs_v = SC.acs_of(wall.acs, s)
            for gr in wall.counted_grids:
                for v, (pl, share) in chunk["grids"][(werks, maj, gr)].items():
                    if s.option_growth and disp is not None and _num(disp) > 0:
                        pl = SC.round_half_up(share * _num(disp) / acs_v * _growth_for(share * 100.0, bands))
                    wall.grid_plan[(gr, v)] = SC.grid_value_plan(pl, share)
        # range segment -> merged range, from the wall's own designs (for MIX bags)
        seg_merge: Dict[str, str] = {}
        if s.plan_basis == "grids" and "MERGE_RNG_SEG" in ix:
            for r in rows:
                if _txt(get(r, "OPT_TYPE")).upper() != "MIX" and get(r, "MERGE_RNG_SEG") is not None:
                    seg_merge.setdefault(_txt(get(r, "RNG_SEG")), _txt(get(r, "MERGE_RNG_SEG")))
        designs: List[SC.Design] = []
        for r in rows:
            ot = _txt(get(r, "OPT_TYPE")).upper()
            seg = _txt(get(r, "RNG_SEG"))
            gen = get(r, "GEN_ART_NUMBER")
            clr = _txt(get(r, "CLR"))
            bag = seg if bagm == "seg" else (f"{gen}|{clr}" if bagm == "each" else "")
            seq = get(r, "ALLOC_SEQ") if after_alloc else None
            d = SC.Design(
                gen_art=gen, clr=clr, opt_type=ot, stk=_num(get(r, "STK_TTL")),
                sent=_num(get(r, "ALLOC_QTY")) if after_alloc else 0.0, i_rod=get(r, "I_ROD"),
                seq=None if seq is None else float(seq),
                opt_status=(_txt(get(r, "OPT_STATUS")) or None) if after_alloc else None, bag=bag,
                fill=bool(_num(get(r, "SLOT_FILL"))) if after_alloc else False,
            )
            if s.plan_basis == "grids":
                d.grids = ({"RNG_SEG": seg, "MERGE_RNG_SEG": seg_merge.get(seg, "")} if ot == "MIX"
                           else {x: _txt(get(r, x)) for x in GRIDS if x in ix})
            designs.append(d)
        mf = mixf_by_cat.get(maj)
        if mf is None and mixf is not None:
            mf = float(mixf)
        yield wall, designs, (mf if mf else s.mix_f)


# ── the count ───────────────────────────────────────────────────────────────
def count(engine, run, working: str, s: SC.Settings, *, after_alloc: bool, mix_mode: str,
          mixf_by_cat: Optional[Dict[str, float]] = None, stage: str = "",
          session_id: Optional[str] = None, write: bool = True) -> Dict[str, Any]:
    """Count every wall of the working table. after_alloc=False = the listing-time count
    (steps 1–2; writes ARS_OPT_SLOT_WALL only). after_alloc=True = the full count after
    Part 8.5 (wall + slot lines + design columns). write=False = count only, nothing
    written: the wall figures come back in stats["wall_rows"] (the board's Check)."""
    t0 = time.time()
    stage = stage or ("END" if after_alloc else "LISTING")
    stats = {"walls": 0, "walls_no_plan": 0, "plan": 0, "used": 0, "open": 0, "over": 0,
             "no_slot": 0, "nl": 0, "fill": 0, "mix": 0, "lines": 0, "designs": 0}
    bagm = bag_mode(mix_mode)
    mixf_by_cat = {str(k).strip(): float(v) for k, v in (mixf_by_cat or {}).items()}
    with engine.connect() as conn:
        have = {c.upper() for c in _cols(conn, working)}
        if not {"WERKS", "MAJ_CAT", "OPT_TYPE", "MJ_OPT_CNT"} <= have:
            logger.warning(f"[slots] {working} lacks WERKS/MAJ_CAT/OPT_TYPE/MJ_OPT_CNT — not counted")
            return {**stats, "skipped": "columns missing"}
        if after_alloc and "ALLOC_QTY" not in have:
            logger.warning("[slots] ALLOC_QTY missing (engine failed?) — counting steps 1–2 only")
            after_alloc = False
        flags = _flags(conn) if s.plan_basis == "grids" else {}
        bands = _growth_bands(conn) if (s.plan_basis == "grids" and s.option_growth) else []
        cats = [r[0] for r in conn.execute(text(
            f"SELECT DISTINCT [MAJ_CAT] FROM [{working}] WITH (NOLOCK) WHERE [MAJ_CAT] IS NOT NULL"))]
        dry_walls: List[Dict[str, Any]] = []
        if write:
            _create(conn, run, WALL_TABLE, WALL_COLS)
            if not after_alloc:              # a previous run's lines must not sit beside this wall count
                run(conn, f"IF OBJECT_ID('{_oid(LINE_TABLE)}','U') IS NOT NULL DROP TABLE [{LINE_TABLE}]")
        if after_alloc and write:
            _create(conn, run, LINE_TABLE, LINE_COLS)
            _ensure_design_cols(conn, run, working)
            run(conn, "IF OBJECT_ID('tempdb..#slot_tag') IS NOT NULL DROP TABLE #slot_tag")
            # text columns in the database's collation (tempdb's differs → join conflict 468)
            _c = lambda t: f"{t} COLLATE DATABASE_DEFAULT" if t.startswith("NVARCHAR") else t  # noqa: E731
            run(conn, "CREATE TABLE #slot_tag ([WERKS] NVARCHAR(100) COLLATE DATABASE_DEFAULT, "
                      "[MAJ_CAT] NVARCHAR(200) COLLATE DATABASE_DEFAULT, [GEN_ART_NUMBER] BIGINT, "
                      "[CLR] NVARCHAR(200) COLLATE DATABASE_DEFAULT, [IS_MIX] TINYINT, "
                      "[RNG_SEG] NVARCHAR(400) COLLATE DATABASE_DEFAULT, "
                      + ", ".join(f"[{c}] {_c(t)}" for c, t in DESIGN_COLS) + ")")
        conn.commit()

        tag_cols = [("WERKS", "NVARCHAR(100)"), ("MAJ_CAT", "NVARCHAR(200)"), ("GEN_ART_NUMBER", "BIGINT"),
                    ("CLR", "NVARCHAR(200)"), ("IS_MIX", "TINYINT"), ("RNG_SEG", "NVARCHAR(400)")] + DESIGN_COLS
        for i in range(0, len(cats), CHUNK_CATS):
            chunk = cats[i:i + CHUNK_CATS]
            data = _load_chunk(conn, working, chunk, have, after_alloc, s)
            wall_rows, line_rows, tag_rows = [], [], []
            for wall, designs, mf in _walls(data, s, mixf_by_cat, bagm, flags, bands, after_alloc):
                if not wall.plan:
                    stats["walls_no_plan"] += 1
                    continue
                ws = SC.Settings(**{**s.__dict__, "mix_f": mf})
                res = SC.count_wall(wall, designs, ws, after_alloc=after_alloc)
                w = res["wall"]
                stats["walls"] += 1
                stats["plan"] += int(w.get("MJ_SLOT_PLAN") or 0)
                stats["used"] += int(w.get("MJ_SLOT_USED") or 0)
                stats["open"] += int(w.get("MJ_SLOT_OPEN") or 0)
                stats["over"] += int(w.get("MJ_SLOT_OVER") or 0)
                stats["no_slot"] += int(w.get("MJ_SLOT_NOSLOT") or 0)
                stats["nl"] += int(w.get("MJ_SLOT_NL") or 0)
                stats["fill"] += int(w.get("MJ_SLOT_FILL") or 0)
                stats["mix"] += int(w.get("MJ_SLOT_MIX", w.get("MJ_SLOT_MIX1")) or 0)
                row = {"WERKS": wall.werks, "MAJ_CAT": wall.maj_cat, "SLOT_STAGE": stage,
                       "ACS_D": SC.acs_of(wall.acs, s), "MIX_F": mf, "PLAN_BASIS": s.plan_basis,
                       "COUNTED_AT": None, "SESSION_ID": session_id, "MIX_MODE": mix_mode,
                       "DISPLAY_PCT": s.display_pct, "DEFAULT_ACS": s.default_acs, "HALF_FROM": s.half_from,
                       "LIVE_RULE": s.live_rule, "PLAN_ZERO": s.plan_zero,
                       "OPTION_GROWTH": 1 if s.option_growth else 0, **w}
                if not write:
                    dry_walls.append(row)
                    continue
                wall_rows.append(tuple(row.get(c) for c, _ in WALL_COLS))
                if after_alloc:
                    for ln in res["lines"]:
                        line_rows.append(tuple(
                            {"WERKS": wall.werks, "MAJ_CAT": wall.maj_cat, **ln}.get(c) for c, _ in LINE_COLS))
                    for d in designs:
                        is_mix = 1 if d.opt_type == "MIX" else 0
                        if not is_mix and d.step is None:
                            continue            # never on a slot (unsent TBL …): OPT_STATUS says it
                        tag_rows.append((wall.werks, wall.maj_cat, _int(d.gen_art), d.clr, is_mix,
                                         (d.bag if is_mix and bagm == "seg" else None),
                                         d.tag or ("MIX" if is_mix else None), d.step, d.hooks or 0, d.first, d.last,
                                         d.over, d.half, d.block_grid, (d.note or None) and d.note[:200]))
            if not write:
                continue
            # through the SQLAlchemy connection (OPENJSON, one statement per chunk)
            _insert(conn, WALL_TABLE, WALL_COLS, wall_rows)
            _insert(conn, LINE_TABLE, LINE_COLS, line_rows)
            _insert(conn, "#slot_tag", tag_cols, tag_rows)
            conn.commit()
            stats["lines"] += len(line_rows)
            stats["designs"] += len(tag_rows)
        if not write:
            stats["wall_rows"] = dry_walls
            stats["seconds"] = round(time.time() - t0, 1)
            return stats
        run(conn, f"UPDATE [{WALL_TABLE}] SET [COUNTED_AT] = SYSDATETIME()")
        if after_alloc:
            sets = ", ".join(f"W.[{c}] = T.[{c}]" for c, _ in DESIGN_COLS)
            run(conn, f"""UPDATE W SET {sets} FROM [{working}] W INNER JOIN #slot_tag T
                ON W.[WERKS] = T.[WERKS] AND W.[MAJ_CAT] = T.[MAJ_CAT]
               AND W.[GEN_ART_NUMBER] = T.[GEN_ART_NUMBER] AND ISNULL(W.[CLR], '') = ISNULL(T.[CLR], '')
               AND T.[IS_MIX] = 0 AND ISNULL(W.[OPT_TYPE], '') <> 'MIX'""")
            run(conn, f"""UPDATE W SET {sets} FROM [{working}] W INNER JOIN #slot_tag T
                ON W.[WERKS] = T.[WERKS] AND W.[MAJ_CAT] = T.[MAJ_CAT]
               AND W.[GEN_ART_NUMBER] = T.[GEN_ART_NUMBER] AND ISNULL(W.[CLR], '') = ISNULL(T.[CLR], '')
               AND T.[IS_MIX] = 1 AND W.[OPT_TYPE] = 'MIX'
               AND (T.[RNG_SEG] IS NULL OR ISNULL(LTRIM(RTRIM(CAST(W.[RNG_SEG] AS NVARCHAR(400)))), '') = T.[RNG_SEG])""")
            run(conn, "DROP TABLE #slot_tag")
        conn.commit()
    stats["seconds"] = round(time.time() - t0, 1)
    logger.info(f"[slots] {stage}: {stats}")
    return stats


def _py(v):
    """numpy scalar / NaN → plain Python / None (for the DB driver)."""
    if v is None:
        return None
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return v


def _insert(conn, table: str, cols: List[Tuple[str, str]], rows: List[tuple], chunk: int = 50000) -> None:
    """Rows → table as one JSON text per chunk, unpacked by OPENJSON on the server: one
    statement through the SQLAlchemy connection (the Z harness rewrites / guards it), and
    3-4× faster than executemany (130 k slot lines: 4.4 s → ~1 s)."""
    if not rows:
        return
    names = ", ".join(f"[{c}]" for c, _ in cols)
    shape = ", ".join(f"[{c}] {t} '$[{i}]'" for i, (c, t) in enumerate(cols))
    tbl = table if table.startswith("#") else f"[{table}]"
    sql = text(f"INSERT INTO {tbl} WITH (TABLOCK) ({names}) SELECT {names} FROM OPENJSON(:j) WITH ({shape})")
    for j in range(0, len(rows), chunk):
        conn.execute(sql, {"j": json.dumps([[_py(v) for v in r] for r in rows[j:j + chunk]],
                                           separators=(",", ":"), ensure_ascii=False)})


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


# ── park → history (the run's lifecycle) ────────────────────────────────────
# The two slot tables ride along with the run's park / approve / reject / revert /
# purge, but on their own (not in parked_history._SNAPSHOT_TARGETS): an Off run has no
# slot tables, and the core loops there treat a missing table as an error and count
# every target in "already approved". Every action below is a no-op (one OBJECT_ID
# look-up) when the table it reads was never made.
SLOT_TABLES = tuple((t, f"{t}_PARKED", f"{t}_HISTORY") for t in (WALL_TABLE, LINE_TABLE))
_PARK_CTRL = ("SESSION_ID", "PARKED_AT", "PARK_STATUS")
_HIST_CTRL = _PARK_CTRL + ("APPROVED_AT", "APPROVED_BY")


def _exists(conn, table: str) -> bool:
    return bool(conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": _oid(table)}).scalar())


def _typed_cols(conn, table: str) -> List[Tuple[str, str]]:
    rows = conn.execute(text(
        "SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale "
        f"FROM {_syscols(table)} c WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id"), {"t": _oid(table)}).fetchall()
    out = []
    for n, t, ml, p, sc in rows:
        t = t.upper()
        if t in ("NVARCHAR", "NCHAR"):
            t = f"{t}({'MAX' if ml == -1 else ml // 2})"
        elif t in ("VARCHAR", "CHAR"):
            t = f"{t}({'MAX' if ml == -1 else ml})"
        elif t in ("DECIMAL", "NUMERIC"):
            t = f"{t}({p},{sc})"
        out.append((n, t))
    return out


def _add_missing(conn, run, src: str, dst: str, skip: Iterable[str]) -> List[str]:
    """Add src's columns missing in dst; return the shared payload columns."""
    have = {c.upper() for c, _ in _typed_cols(conn, dst)}
    skip_up = {s.upper() for s in skip}
    payload = []
    for c, t in _typed_cols(conn, src):
        if c.upper() in skip_up:
            continue
        if c.upper() not in have:
            run(conn, f"ALTER TABLE [{dst}] ADD [{c}] {t} NULL")
        payload.append(c)
    return payload


def history_action(action: str, session_id: Optional[str] = None, user: Optional[str] = None, *,
                   engine=None, parked_days: int = 14, rejected_days: int = 30, history_days: int = 30) -> Dict[str, int]:
    """park / approve / reject / revert / purge the slot tables for one session."""
    from app.utils.db_helpers import run_sql as run
    if engine is None:
        from app.database.session import get_data_engine
        engine = get_data_engine()
    out: Dict[str, int] = {}
    with engine.connect() as conn:
        for src, parked, hist in SLOT_TABLES:
            n = 0
            if action == "park":
                if not _exists(conn, src):
                    continue
                if not _exists(conn, parked):
                    run(conn, f"CREATE TABLE [{parked}] ([SESSION_ID] NVARCHAR(50) NOT NULL, "
                              f"[PARKED_AT] DATETIME NOT NULL, [PARK_STATUS] NVARCHAR(20) NOT NULL)")
                    run(conn, f"CREATE INDEX [IX_{parked.lstrip('#')}_session] ON [{parked}] ([SESSION_ID], [PARK_STATUS])")
                cols = _add_missing(conn, run, src, parked, _PARK_CTRL)
                cs = ", ".join(f"[{c}]" for c in cols)
                run(conn, f"DELETE FROM [{parked}] WHERE [SESSION_ID] = :sid", {"sid": session_id})
                n = conn.execute(text(
                    f"INSERT INTO [{parked}] ([SESSION_ID], [PARKED_AT], [PARK_STATUS], {cs}) "
                    f"SELECT :sid, SYSDATETIME(), 'PARKED', {cs} FROM [{src}]"), {"sid": session_id}).rowcount
            elif action == "approve":
                if not _exists(conn, parked):
                    continue
                if not _exists(conn, hist):
                    run(conn, f"CREATE TABLE [{hist}] ([SESSION_ID] NVARCHAR(50) NOT NULL, [PARKED_AT] DATETIME NOT NULL, "
                              f"[PARK_STATUS] NVARCHAR(20) NOT NULL, [APPROVED_AT] DATETIME NOT NULL, "
                              f"[APPROVED_BY] NVARCHAR(200) NOT NULL)")
                    run(conn, f"CREATE INDEX [IX_{hist.lstrip('#')}_session] ON [{hist}] ([SESSION_ID])")
                cols = _add_missing(conn, run, parked, hist, _HIST_CTRL)
                cs = ", ".join(f"[{c}]" for c in cols)
                n = conn.execute(text(
                    f"INSERT INTO [{hist}] ([SESSION_ID], [PARKED_AT], [PARK_STATUS], [APPROVED_AT], [APPROVED_BY], {cs}) "
                    f"SELECT [SESSION_ID], [PARKED_AT], 'PARKED', SYSDATETIME(), :who, {cs} FROM [{parked}] "
                    f"WHERE [SESSION_ID] = :sid AND [PARK_STATUS] = 'PARKED' "
                    f"AND NOT EXISTS (SELECT 1 FROM [{hist}] H WHERE H.[SESSION_ID] = :sid)"),
                    {"sid": session_id, "who": (user or "")[:200]}).rowcount
                conn.execute(text(f"DELETE FROM [{parked}] WHERE [SESSION_ID] = :sid AND [PARK_STATUS] = 'PARKED'"),
                             {"sid": session_id})
            elif action == "reject":
                if not _exists(conn, parked):
                    continue
                # as parked_history's reject: the run's parked rows are deleted
                n = conn.execute(text(f"DELETE FROM [{parked}] WHERE [SESSION_ID] = :sid"),
                                 {"sid": session_id}).rowcount
            elif action == "revert":
                if not (_exists(conn, hist) and _exists(conn, parked)):
                    continue
                cols = _add_missing(conn, run, hist, parked, _HIST_CTRL)
                cs = ", ".join(f"[{c}]" for c in cols)
                n = conn.execute(text(
                    f"INSERT INTO [{parked}] ([SESSION_ID], [PARKED_AT], [PARK_STATUS], {cs}) "
                    f"SELECT [SESSION_ID], [PARKED_AT], 'PARKED', {cs} FROM [{hist}] WHERE [SESSION_ID] = :sid"),
                    {"sid": session_id}).rowcount
                conn.execute(text(f"DELETE FROM [{hist}] WHERE [SESSION_ID] = :sid"), {"sid": session_id})
            elif action == "purge":
                if _exists(conn, parked):
                    n += conn.execute(text(
                        f"DELETE FROM [{parked}] WHERE ([PARK_STATUS] = 'PARKED' AND [PARKED_AT] < DATEADD(day, -:a, SYSDATETIME())) "
                        f"OR ([PARK_STATUS] = 'REJECTED' AND [PARKED_AT] < DATEADD(day, -:b, SYSDATETIME()))"),
                        {"a": int(parked_days), "b": int(rejected_days)}).rowcount
                if history_days and history_days > 0 and _exists(conn, hist):
                    n += conn.execute(text(
                        f"DELETE FROM [{hist}] WHERE [APPROVED_AT] < DATEADD(day, -:d, SYSDATETIME())"),
                        {"d": int(history_days)}).rowcount
            else:
                raise ValueError(f"unknown slot history action {action!r}")
            conn.commit()
            out[src] = int(n or 0)
    if out:
        logger.info(f"[slots] {action} {session_id or ''}: {out}")
    return out
