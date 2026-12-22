"""
Open-slot fill (option slot plan, point 6) — one pass after allocation's TBL step.

User rule (2026-12-07): "allocation runs till the MAJ_CAT is not complete, or if the MAJ_CAT
is complete then till open slots". Allocation is unchanged while the category need is
left (case A / B below); the pass only acts on case C:

    case   need left   free slot   allocation (today and with the fill)
    A      yes         yes         send
    B      yes         no          send, the slot counter tags it NO_SLOT
    C      no          yes         today: stop (TBL_MJ_REQ_GATE_FAIL …) → fill: send ONE display
                                   round per open slot to the next-ranked listed new designs
    D      no          no          stop

A wall = one store × MAJ_CAT (slot_counter). Its open slots are counted with the slot
counter's own rules (slot_counter.count_wall, the Listing page's Slot counter settings) on
the run as it stands after the TBL step (and the size uplift), so "open" here is the OPEN the
board shows at the end of the run.

Which designs: TBL options of that store that sent nothing because the category need was
used up — the option's stop is one of NEED_STOPS (TBL_MJ_REQ_GATE_FAIL, MBQ_CAP_TBL,
SKIP_STORE_BROKEN, SKIP_MJ_EXHAUSTED) — in allocation's own TBL order (OPT_PRIORITY_RANK,
ST_RANK). A wall whose need was 0 from the start has no listed new designs (R09), so it
gets nothing.

What a design gets: one display round — each size ROUND(OPT_MBQ × CONT), never below the
listing's SZ_MBQ, less the store's size stock, rounded to the pack (half up), at most the
live warehouse pool (a last sliver below one pack allowed, as the engine drains). With a
cap (default 1.5 × ACS_D) a round above it gives back whole packs from its biggest sizes;
a design that cannot reach display (display % × ACS_D) is not sent — it would only go to
MIX and fill no slot.

Same checks as allocation, in its order: live size count / ratio (R07_SIZE_RATIO_LIVE), size
CONT % (R07_SIZE_CONT_LIVE when the run has it on), pool, pack, and — with grid checks on
(default) — the range-segment need (PRI_CT_REM without the MAJ_CAT grid) and sec-cap
(every grid except the MAJ_CAT-level one: that one IS the category need the fill goes past).
The design must also get a slot on the wall (with the 'grids' plan basis: in every counted
grid value) — checked by counting the wall again with the design in it.

Writes on the alloc rows of a design it sends: SHIP_QTY / POOL_CONSUMED / ROUND_SHIP / FNL_Q_REM
(+ pool_dict, the MAJ_CAT need dict, sec-cap running), ALLOC_WAVE 'SLOT_FILL', ALLOC_ROUND
= the slice's last round + 1 on every row of the design (so ALLOC_SEQ puts it after every
other TBL), SKIP_REASON cleared (finalise stamps the empty sizes again), ALLOC_REMARKS token
';SLOT_FILL(qty=<the size's pieces>,was=TBL_MJ_REQ_GATE_FAIL,open=2,plan=10,total=20)' on
every size row of the design (alloc_notes reads it).
No warehouse hold. Off (default) = never called; nothing else changes.
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from app.services import slot_counter as SC

NEED_STOPS = ("TBL_MJ_REQ_GATE_FAIL", "MBQ_CAP_TBL", "SKIP_STORE_BROKEN", "SKIP_MJ_EXHAUSTED")
DEFAULT_MAX_X = 1.5                     # pieces per fill design ≤ this × ACS_D (0 = one full round)
WAVE = "SLOT_FILL"
_TOK = re.compile(r"\s*([A-Z][A-Z0-9_]*)")


# ── settings ────────────────────────────────────────────────────────────────
def norm_settings(on: Any = False, max_x: Any = DEFAULT_MAX_X, grid_checks: Any = True,
                  slot: Optional[Dict[str, Any]] = None, mix_mode: str = "st_maj_rng",
                  mixf_by_cat: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """One plain dict (JSON-safe) the engine worker unpacks. `slot` = the slot counter's
    settings (SC.Settings fields) so the fill counts walls exactly as the board does."""
    try:
        mx = float(max_x)
    except (TypeError, ValueError):
        mx = DEFAULT_MAX_X
    mx = 0.0 if mx <= 0 else min(max(mx, 1.0), 5.0)
    sl = {k: v for k, v in (slot or {}).items() if k in {f.name for f in dataclasses.fields(SC.Settings)}}
    return {"on": bool(on), "max_x": mx, "grid_checks": bool(grid_checks), "slot": sl,
            "mix_mode": str(mix_mode or "st_maj_rng"),
            "mixf_by_cat": {str(k).strip(): float(v) for k, v in (mixf_by_cat or {}).items()}}


def settings_json(cfg: Dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in cfg.items() if k != "mixf_by_cat"}, separators=(",", ":"))


def settings_from_json(s: Any) -> Dict[str, Any]:
    d = s if isinstance(s, dict) else (json.loads(s or "{}") if s else {})
    return norm_settings(d.get("on"), d.get("max_x", DEFAULT_MAX_X), d.get("grid_checks", True),
                         d.get("slot"), d.get("mix_mode", "st_maj_rng"), d.get("mixf_by_cat"))


def slot_settings(cfg: Dict[str, Any], maj_cat: str) -> SC.Settings:
    s = SC.Settings(**(cfg.get("slot") or {}))
    mf = (cfg.get("mixf_by_cat") or {}).get(str(maj_cat).strip())
    if mf:
        s = dataclasses.replace(s, mix_f=float(mf))
    return s


# ── walls (read in the engine worker, once per MAJ_CAT) ──────────────────────
def load_walls(conn, working_table: str, maj_cat: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The MAJ_CAT's walls and every design row (MIX, L, RL, TBC, TBL) from the listing
    working table, as the slot counter reads them (read only)."""
    from app.services import slot_counter_run as SCR
    s = slot_settings(cfg, maj_cat)
    have = {c.upper() for c in SCR._cols(conn, working_table)}
    if not {"WERKS", "MAJ_CAT", "OPT_TYPE", "MJ_OPT_CNT"} <= have:
        return {}
    chunk = SCR._load_chunk(conn, working_table, [maj_cat], have, False, s, all_rows=True)
    flags = SCR._flags(conn) if s.plan_basis == "grids" else {}
    bands = SCR._growth_bands(conn) if (s.plan_basis == "grids" and s.option_growth) else []
    return {"chunk": chunk, "flags": flags, "bands": bands}


# ── helpers ─────────────────────────────────────────────────────────────────
def _num(s: pd.Series) -> np.ndarray:
    return pd.to_numeric(s, errors="coerce").fillna(0.0).to_numpy(dtype="float64")


def _ga(v: Any) -> str:
    """GEN_ART_NUMBER as one text form (int / float / Decimal / str all agree)."""
    try:
        f = float(v)
        if math.isfinite(f) and f == int(f):
            return str(int(f))
    except (TypeError, ValueError):
        pass
    return "" if v is None else str(v).strip()


def _clr(v: Any) -> str:
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v).strip()


def need_stop(reason: Any) -> Optional[str]:
    """The option's stop when it is "category need used up", else None."""
    m = _TOK.match(str(reason or ""))
    tok = m.group(1) if m else ""
    return tok if tok in NEED_STOPS else None


def one_round(opt_mbq: float, cont: List[float], sz_mbq: List[float], sz_stk: List[float],
              pool: List[float], pak: List[float]) -> List[float]:
    """One display round per size: max(ROUND(OPT_MBQ × CONT), SZ_MBQ) − size stock, pack
    half-up, at most the live pool (a sliver below one pack when the pool has no more)."""
    out = []
    for c, fl, st, pl, pk in zip(cont, sz_mbq, sz_stk, pool, pak):
        p = pk if pk and pk > 0 else 1.0
        tgt = max(math.floor(opt_mbq * max(c, 0.0) + 0.5), max(fl, 0.0))
        need = max(tgt - max(st, 0.0), 0.0)
        want = 0.0 if need < 0.5 * p else math.floor((need + 0.5 * p) / p) * p
        if want <= 0 or pl <= 0:
            out.append(0.0)
        elif pl >= want:
            out.append(float(want))
        else:
            whole = math.floor(pl / p) * p
            out.append(float(whole if whole > 0 else pl))
    return out


def trim_to(take: List[float], cap: float, pak: List[float]) -> List[float]:
    """Give back whole packs from the biggest sizes until Σ ≤ cap."""
    t = list(take)
    while sum(t) > cap + 1e-9:
        i = max(range(len(t)), key=lambda j: t[j])
        if t[i] <= 0:
            break
        t[i] = max(t[i] - max(pak[i], 1.0), 0.0)
    return t


def _fresh(d: SC.Design) -> SC.Design:
    return dataclasses.replace(d, tag=None, step=None, hooks=0, first=None, last=None, over=0,
                               half=0, block_grid=None, note=None)


def _count(wall: SC.Wall, designs: List[SC.Design], s: SC.Settings) -> Tuple[Dict[str, Any], List[SC.Design]]:
    ds = [_fresh(d) for d in designs]
    res = SC.count_wall(wall, ds, s, after_alloc=True)
    return res["wall"], ds


# ── the pass ────────────────────────────────────────────────────────────────
def run_pass(alloc_df: pd.DataFrame, working_df: Optional[pd.DataFrame], pool_dict: Dict[Tuple, float],
             pool_keys: List[str], mj_req_rem_dict: Optional[Dict[str, float]], sec_cap_state: Optional[Dict],
             cfg: Dict[str, Any], walls: Optional[Dict[str, Any]], grids: Optional[Dict[str, Dict]] = None, *,
             size_threshold: float = 0.6, min_size_count: int = 3, size_cont_threshold: float = 0.0,
             sec_cap_eval=None) -> Dict[str, Any]:
    """Fill the open slots of this MAJ_CAT slice's walls once. Mutates alloc_df, pool_dict,
    mj_req_rem_dict and sec_cap_state["running"] in place; returns stats."""
    st: Dict[str, Any] = {"walls": 0, "walls_open": 0, "open_before": 0, "open_after": 0,
                          "candidates": 0, "sent": 0, "pcs": 0.0, "wall_full": 0, "no_pool": 0,
                          "size_ratio": 0, "size_cont": 0, "grid_need": 0, "below_display": 0,
                          "sec_cap": 0, "no_slot": 0}
    if alloc_df is None or alloc_df.empty or not cfg.get("on") or not walls or not walls.get("chunk"):
        return st
    a = alloc_df
    mc = str(a["MAJ_CAT"].iloc[0])
    s = slot_settings(cfg, mc)
    from app.services import slot_counter_run as SCR
    bagm = SCR.bag_mode(cfg.get("mix_mode") or "st_maj_rng")

    # ── what each option has been sent so far (this slice, in memory) ──
    keys = list(zip(a["WERKS"].astype(str).str.strip(), a["GEN_ART_NUMBER"].map(_ga),
                    a["CLR"].map(_clr)))
    ship = _num(a["SHIP_QTY"])
    hold = _num(a["HOLD_QTY"]) if "HOLD_QTY" in a.columns else np.zeros(len(a))
    otype = a["OPT_TYPE"].astype(str).to_numpy()
    rounds = _num(a["ALLOC_ROUND"]) if "ALLOC_ROUND" in a.columns else np.zeros(len(a))
    st_rank = (pd.to_numeric(a["ST_RANK"], errors="coerce").fillna(999999).to_numpy()
               if "ST_RANK" in a.columns else np.zeros(len(a)))
    op_rank = (pd.to_numeric(a["OPT_PRIORITY_RANK"], errors="coerce").fillna(999999).to_numpy()
               if "OPT_PRIORITY_RANK" in a.columns else np.zeros(len(a)))
    rows_of: Dict[Tuple[str, str, str], List[int]] = {}
    for pos, k in enumerate(keys):
        rows_of.setdefault(k, []).append(pos)
    sent_of = {k: float(ship[r].sum()) for k, r in rows_of.items()}
    # sending order for the replay: type, first round, store rank, option rank (as ALLOC_SEQ)
    _t = {"RL": 1, "TBC": 2, "TBL": 3}
    order = sorted((k for k, r in rows_of.items() if sent_of[k] > 0),
                   key=lambda k: (_t.get(otype[rows_of[k][0]], 9),
                                  min(rounds[i] for i in rows_of[k] if ship[i] > 0),
                                  st_rank[rows_of[k][0]], op_rank[rows_of[k][0]], k))
    seq_of = {k: float(i + 1) for i, k in enumerate(order)}
    next_seq = float(len(order) + 1)

    # option-level ACS_D / store stock as the engine reads them
    acs_of: Dict[Tuple[str, str, str], float] = {}
    stk_of: Dict[Tuple[str, str, str], float] = {}
    pri_ok: Dict[Tuple[str, str, str], bool] = {}
    if working_df is not None and not working_df.empty:
        w = working_df
        wk = list(zip(w["WERKS"].astype(str).str.strip(), w["GEN_ART_NUMBER"].map(_ga), w["CLR"].map(_clr)))
        if "ACS_D" in w.columns:
            acs_of = dict(zip(wk, _num(w["ACS_D"])))
        if "STK_TTL" in w.columns:
            stk_of = dict(zip(wk, _num(w["STK_TTL"])))
        # range-segment need: every primary grid except the MAJ_CAT one still has need
        # (H_<grid>_REM = 1 where the grid applies, GH = 1) — PRI_CT_REM without MJ
        if cfg.get("grid_checks", True) and grids:
            ok = np.ones(len(w), dtype=bool)
            for meta in grids.values():
                h, gh = meta.get("h_rem"), meta.get("gh_col")
                if not h or str(h).upper() == "H_MJ_REM" or h not in w.columns or gh not in w.columns:
                    continue
                ok &= ~((_num(w[gh]) == 1) & (_num(w[h]) < 1))
            pri_ok = dict(zip(wk, ok))

    # ── the walls as they stand now ──
    state: Dict[str, Dict[str, Any]] = {}
    for wall, designs, mf in SCR._walls(walls["chunk"], s, cfg.get("mixf_by_cat") or {}, bagm,
                                         walls.get("flags") or {}, walls.get("bands") or [], False):
        if not wall.plan:
            continue
        st["walls"] += 1
        werks = str(wall.werks).strip()
        for d in designs:
            k = (werks, _ga(d.gen_art), _clr(d.clr))
            if d.opt_type in ("RL", "TBC", "TBL"):
                d.sent = sent_of.get(k, 0.0)
                d.seq = seq_of.get(k)
        ws = dataclasses.replace(s, mix_f=mf)
        out, _ = _count(wall, designs, ws)
        n_open = int(out.get("MJ_SLOT_OPEN") or 0)
        state[werks] = {"wall": wall, "designs": designs, "s": ws, "open": n_open,
                        "plan": int(out.get("MJ_SLOT_PLAN") or 0),
                        "by_key": {(_ga(d.gen_art), _clr(d.clr)): d for d in designs if d.opt_type == "TBL"}}
        if n_open > 0:
            st["walls_open"] += 1
            st["open_before"] += n_open
    if not st["walls_open"]:
        st["open_after"] = 0
        return st

    # ── candidates: TBL options stopped by the category need, nothing sent ──
    skip_reason = a["SKIP_REASON"].fillna("").astype(str).to_numpy() if "SKIP_REASON" in a.columns \
        else np.array([""] * len(a))
    cands = []
    for k, r in rows_of.items():
        if otype[r[0]] != "TBL" or k[0] not in state or state[k[0]]["open"] <= 0:
            continue
        if ship[r].sum() > 0 or hold[r].sum() > 0:
            continue
        why = next((need_stop(skip_reason[i]) for i in r if need_stop(skip_reason[i])), None)
        if not why:
            continue
        cands.append((op_rank[r[0]], st_rank[r[0]], k, r, why))
    cands.sort(key=lambda c: (c[0], c[1], c[2]))
    if not cands:
        st["open_after"] = st["open_before"]
        return st

    pk_rows = list(zip(*[a[c].to_numpy() for c in pool_keys]))
    cont = _num(a["CONT"]) if "CONT" in a.columns else np.zeros(len(a))
    sz_mbq = _num(a["SZ_MBQ"]) if "SZ_MBQ" in a.columns else np.zeros(len(a))
    sz_stk = _num(a["SZ_STK"]) if "SZ_STK" in a.columns else np.zeros(len(a))
    opt_mbq = _num(a["OPT_MBQ"]) if "OPT_MBQ" in a.columns else np.zeros(len(a))
    pak = _num(a["PAK_SZ"]) if "PAK_SZ" in a.columns else np.ones(len(a))
    pak = np.where(pak <= 0, 1.0, pak)
    szs = a["SZ"].astype(str).str.strip().to_numpy() if "SZ" in a.columns else np.array([""] * len(a))
    cont_cap_cols = ("FULL_OPT", "OPT_CONT_BASE")
    cont_cap_on = size_cont_threshold > 0 and all(c in a.columns for c in cont_cap_cols)
    base_col = (pd.to_numeric(a["OPT_CONT_BASE"], errors="coerce").to_numpy(dtype="float64")
                if cont_cap_on else None)
    full = (_num(a["FULL_OPT"]) > 0) if "FULL_OPT" in a.columns else np.zeros(len(a), dtype=bool)
    fill_round = float(max(rounds.max() if len(rounds) else 0.0,
                           _num(a.loc[a["OPT_TYPE"] == "TBL", "I_ROD"]).max()
                           if "I_ROD" in a.columns and (a["OPT_TYPE"] == "TBL").any() else 0.0) + 1)
    thr = float(s.display_pct or 0.6)
    max_x = float(cfg.get("max_x") or 0.0)
    fs_state = None
    cat_grids: List[str] = []
    if cfg.get("grid_checks", True) and sec_cap_state is not None and sec_cap_eval is not None:
        fs_state = dict(sec_cap_state)
        fs_state["grids"] = [(g, m) for g, m in (sec_cap_state.get("grids") or []) if m.get("extras")]
    if sec_cap_state is not None:
        cat_grids = [g for g, m in (sec_cap_state.get("grids") or []) if not m.get("extras")]

    remarks = a["ALLOC_REMARKS"].fillna("").astype(str).to_numpy(dtype=object) if "ALLOC_REMARKS" in a.columns else None
    moved: Dict[int, float] = {}
    fill_rows: List[int] = []

    for (_o, _s, k, r, why) in cands:
        werks = k[0]
        ws = state[werks]
        if ws["open"] <= 0:
            st["wall_full"] += 1
            continue
        st["candidates"] += 1
        live = [float(pool_dict.get(pk_rows[i], 0.0)) for i in r]
        n_pool = sum(1 for x in live if x > 0)
        if n_pool == 0:
            st["no_pool"] += 1
            continue
        # 1  live size count / ratio (R07_SIZE_RATIO_LIVE), as the band
        if size_threshold > 0 or min_size_count > 0:
            ratio = n_pool / len(r) if r else 0.0
            if n_pool < min_size_count or ratio < size_threshold:
                st["size_ratio"] += 1
                continue
        # 2  size CONT % (R07_SIZE_CONT_LIVE) when the run has it on
        if cont_cap_on:
            b = np.nanmax(base_col[r]) if np.isfinite(base_col[r]).any() else np.nan
            if np.isfinite(b) and b > 0 and not any(full[i] and live[j] > 0 for j, i in enumerate(r)):
                sc: Dict[str, float] = {}
                sl: Dict[str, bool] = {}
                for j, i in enumerate(r):
                    if full[i]:
                        continue
                    sc[szs[i]] = sc.get(szs[i], 0.0) + float(cont[i])
                    sl[szs[i]] = sl.get(szs[i], False) or live[j] > 0
                share = min(sum(v for z, v in sc.items() if sl[z]) / b, 1.0)
                if share < size_cont_threshold:
                    st["size_cont"] += 1
                    continue
        # 3  range-segment need (primary grids other than the MAJ_CAT)
        if pri_ok and not pri_ok.get(k, True):
            st["grid_need"] += 1
            continue
        # 4  one display round, pack, pool (a pool key shared by rows of the design: once)
        room: Dict[Tuple, float] = {}
        for i in r:
            room.setdefault(pk_rows[i], float(pool_dict.get(pk_rows[i], 0.0)))
        take = []
        for i in r:
            t = one_round(float(opt_mbq[i]), [float(cont[i])], [float(sz_mbq[i])], [float(sz_stk[i])],
                          [room[pk_rows[i]]], [float(pak[i])])[0]
            room[pk_rows[i]] -= t
            take.append(t)
        acs = acs_of.get(k, 0.0) or float(s.default_acs or 18.0)
        stk = float(stk_of.get(k, 0.0))
        if max_x > 0 and sum(take) > max_x * acs + 1e-9:
            take = trim_to(take, max_x * acs, [float(pak[i]) for i in r])
        total = float(sum(take))
        if total <= 0:
            st["no_pool"] += 1
            continue
        if stk + total < thr * acs - 1e-9:
            st["below_display"] += 1
            continue
        # 5  sec-cap, every grid but the MAJ_CAT-level one
        participating: List[Tuple[str, tuple]] = []
        if fs_state is not None:
            breach, participating = sec_cap_eval(fs_state, a.iloc[r], werks, total,
                                                 mj_req_rem_dict=mj_req_rem_dict)
            if breach is not None and breach.get("action") == "block":
                st["sec_cap"] += 1
                continue
        # 6  a slot on the wall (and in every counted grid value): count again with it
        d = ws["by_key"].get((k[1], k[2]))
        added = d is None
        if added:
            d = SC.Design(gen_art=k[1], clr=k[2], opt_type="TBL", stk=stk)
            ws["designs"].append(d)
            ws["by_key"][(k[1], k[2])] = d
        old = (d.sent, d.seq)
        d.sent, d.seq = total, next_seq
        out, counted = _count(ws["wall"], ws["designs"], ws["s"])
        mine = counted[next(j for j, x in enumerate(ws["designs"]) if x is d)]
        if mine.tag != "NL":
            d.sent, d.seq = old
            if added:
                ws["designs"].remove(d)
                ws["by_key"].pop((k[1], k[2]), None)
            st["no_slot"] += 1
            continue
        # ── commit ──
        open_before = ws["open"]
        ws["open"] = int(out.get("MJ_SLOT_OPEN") or 0)
        next_seq += 1.0
        for i, q in zip(r, take):
            fill_rows.append(i)
            if q <= 0:
                continue
            pool_dict[pk_rows[i]] = float(pool_dict.get(pk_rows[i], 0.0)) - q
            moved[i] = moved.get(i, 0.0) + q
        if remarks is not None:
            for i, q in zip(r, take):            # every size of the design: its own pieces
                remarks[i] = (remarks[i] + f";SLOT_FILL(qty={q:g},was={why},open={open_before},"
                              f"plan={ws['plan']},total={total:g})")
        if mj_req_rem_dict is not None and werks in mj_req_rem_dict:
            mj_req_rem_dict[werks] = float(mj_req_rem_dict[werks]) - total
        if sec_cap_state is not None:
            run = sec_cap_state.get("running") or {}
            for g_name, grain in participating:
                run[g_name][grain] = run[g_name].get(grain, 0.0) + total
            for g_name in cat_grids:
                if g_name in run:
                    run[g_name][(werks, mc)] = run[g_name].get((werks, mc), 0.0) + total
        st["sent"] += 1
        st["pcs"] += total

    st["open_after"] = sum(v["open"] for v in state.values())
    if remarks is not None:
        a["ALLOC_REMARKS"] = remarks
    if "ROUND_SHIP" in a.columns:
        a["ROUND_SHIP"] = 0.0
    if "ROUND_HOLD" in a.columns:
        a["ROUND_HOLD"] = 0.0
    if fill_rows:
        idx_all = a.index[np.array(sorted(set(fill_rows)))]
        if "SKIP_REASON" in a.columns:
            a.loc[idx_all, "SKIP_REASON"] = ""
        if "ALLOC_ROUND" in a.columns:
            a.loc[idx_all, "ALLOC_ROUND"] = fill_round
        if "ALLOC_WAVE" in a.columns:
            a.loc[idx_all, "ALLOC_WAVE"] = WAVE
    if moved:
        pos = np.array(list(moved.keys()))
        q = np.array([moved[p] for p in pos])
        idx = a.index[pos]
        a.loc[idx, "SHIP_QTY"] = _num(a.loc[idx, "SHIP_QTY"]) + q
        if "POOL_CONSUMED" in a.columns:
            a.loc[idx, "POOL_CONSUMED"] = _num(a.loc[idx, "POOL_CONSUMED"]) + q
        if "ROUND_SHIP" in a.columns:
            a.loc[idx, "ROUND_SHIP"] = q
        if "FNL_Q_REM" in a.columns:
            a.loc[idx, "FNL_Q_REM"] = [float(pool_dict.get(pk_rows[p], 0.0)) for p in pos]
        if "ALLOC_STATUS" in a.columns and {"I_ROD", "SZ_MBQ", "SZ_STK"} <= set(a.columns):
            tgt = np.maximum(_num(a.loc[idx, "I_ROD"]) * _num(a.loc[idx, "SZ_MBQ"]) - _num(a.loc[idx, "SZ_STK"]), 0.0)
            a.loc[idx, "ALLOC_STATUS"] = np.where(_num(a.loc[idx, "SHIP_QTY"]) >= tgt, "ALLOCATED", "PARTIAL")
    st["pcs"] = round(st["pcs"], 1)
    return st
