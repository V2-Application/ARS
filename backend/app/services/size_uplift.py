"""
Size uplift (option slot plan Phase 4) — one extra pass after allocation's TBL step.

A design made / stocked in fewer sizes than the store's size plan gets only the part of
its target its sizes cover (each size = OPT_MBQ × CONT; missing sizes ship nothing), so a
design that can fill 45 % of its plan gets ~45 % of its target — below a display (60 % of
a slot) — and hangs in MIX. The uplift lifts such a design to a target share, in the sizes
it has, from pieces nobody else gets:

    share        = Σ CONT of the design's available sizes ÷ OPT_CONT_BASE (the store's
                   whole size plan, Stage B) — TBL: sizes it got pieces in or that still have
                   warehouse pool; RL / TBC: also sizes the store holds (SZ_STK > 0)
    band         = "lift to": 0.40–0.59 → 0.60, 0.60–0.79 → 0.80, 0.80–0.99 → 1.00
                   (per-MAJ_CAT rows override); below the first band or at 1.00: no change
    target share = MIN(lift to, share × max factor)            (max factor 1.5: 0.40 → 0.60)
    new total    = CEIL(OPT_MBQ × target share × rounds)       rounds = the highest round the
                                                                design shipped in (≥ 1)
    extra        = new total − (store pieces + pieces sent)    (TBL: store pieces 0)
    limited by   category need left (MJ_REQ_REM), warehouse pool left per size (the run's live
                 pool, clubbed per VAR_ART as the engine keys it), pack size (half-up, a last
                 sliver below one pack allowed as the engine does), sec-cap (any breach = no
                 uplift — no boundary overshoot here)
    spread       over the sizes with pool left by their CONT (largest remainder), a size that
                 runs dry hands its part to the others
    order        designs below display first (STK + sent < display % × ACS_D), then sending
                 order (RL → TBC → TBL, first round, ST_RANK, OPT_PRIORITY_RANK)

Only designs that already shipped something are lifted; full options (size A / NA,
FULL_OPT = 1) and categories without a size plan (no OPT_CONT_BASE) are never touched.
Rows already SKIPPED / INELIGIBLE get nothing. Nothing that shipped before the pass changes:
the pass runs after every other pool user of the MAJ_CAT (TBL hold-release retry included)
and each MAJ_CAT has its own pool copy.

Writes on the alloc rows: SHIP_QTY / POOL_CONSUMED / ROUND_SHIP (+ pool_dict, the MAJ_CAT
need dict and sec-cap running), OPT_AVAIL_SHARE, UPLIFT_TARGET, UPLIFT_QTY, ALLOC_REMARKS
token ';SIZE_UPLIFT(qty=n,share=45%,to=60%,total=t)' (alloc_notes reads it), ALLOC_WAVE
'SIZE_UPLIFT' only where the row had no wave yet
(ALLOC_ROUND untouched, so ALLOC_SEQ is unchanged). Off (default) = never called.
"""
from __future__ import annotations

import json
import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

DEFAULT_BANDS: List[Tuple[float, float]] = [(0.40, 0.60), (0.60, 0.80), (0.80, 1.00)]
DEFAULT_MAX_FACTOR = 1.5
TYPES = ("RL", "TBC", "TBL")
UPLIFT_COLS = ("OPT_AVAIL_SHARE", "UPLIFT_TARGET", "UPLIFT_QTY")
_TYPE_ORDER = {"RL": 1, "TBC": 2, "TBL": 3}


# ── settings ────────────────────────────────────────────────────────────────
def norm_bands(rows: Any) -> List[Tuple[float, float]]:
    """[[from, lift_to], …] / [{"from":…, "to":…}] → sorted [(from, to)], only 0 < from < to ≤ 1."""
    out: List[Tuple[float, float]] = []
    for r in rows or []:
        try:
            if isinstance(r, dict):
                f, t = float(r.get("from", r.get("FROM"))), float(r.get("to", r.get("TO")))
            else:
                f, t = float(r[0]), float(r[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if f > 1:                       # typed as %
            f /= 100.0
        if t > 1.0001:
            t /= 100.0
        if 0 < f < t <= 1.0 + 1e-9:
            out.append((round(f, 4), round(min(t, 1.0), 4)))
    out = sorted(set(out))
    return out


def norm_settings(on: Any = False, types: Any = None, bands: Any = None,
                  cat_bands: Any = None, max_factor: Any = DEFAULT_MAX_FACTOR) -> Dict[str, Any]:
    """One plain dict (JSON-safe) the engine worker unpacks."""
    if isinstance(types, str):
        types = [t for t in types.replace(";", ",").split(",")]
    ts = [str(t).strip().upper() for t in (types if types is not None else TYPES)]
    ts = [t for t in TYPES if t in ts]
    b = parse_bands_text(bands) if bands else list(DEFAULT_BANDS)
    cb: Dict[str, List[Tuple[float, float]]] = {}
    for k, v in (cat_bands or {}).items():
        nb = parse_bands_text(v)
        if nb and str(k).strip():
            cb[str(k).strip()] = nb
    try:
        mf = float(max_factor)
    except (TypeError, ValueError):
        mf = DEFAULT_MAX_FACTOR
    mf = min(max(mf, 1.0), 3.0)
    return {"on": bool(on) and bool(ts), "types": ts, "bands": b or list(DEFAULT_BANDS),
            "cat_bands": cb, "max_factor": mf}


def band_target(share: float, bands: Iterable[Tuple[float, float]]) -> Optional[float]:
    """The "lift to" share for a design's available share, else None (below the first band,
    already at / above its band's top, or 1.00)."""
    bl = sorted(bands)
    for i, (f, t) in enumerate(bl):
        nxt = bl[i + 1][0] if i + 1 < len(bl) else None
        if share + 1e-9 >= f and (nxt is None or share < nxt - 1e-9) and share < t - 1e-9:
            return t
    return None


def target_share(share: float, bands: Iterable[Tuple[float, float]], max_factor: float) -> Optional[float]:
    t = band_target(share, bands)
    if t is None or share <= 0:
        return None
    t = min(t, share * max_factor)
    return t if t > share + 1e-9 else None


def spread(extra: int, cont: List[float], room: List[float], pak: List[float]) -> List[float]:
    """Hand `extra` pieces over sizes by CONT (largest remainder), each size at most its
    room (pool left); a size that runs dry hands its part to the others. Pack: each size's
    take is rounded half-up to whole packs, a last sliver below one pack allowed when the
    pool has no more (the engine's last-balance drain). Never more than `extra`."""
    n = len(cont)
    take = [0.0] * n
    left = float(extra)
    live = [i for i in range(n) if room[i] > 0 and cont[i] > 0]
    for _ in range(n + 1):
        if left < 0.5 or not live:
            break
        tot = sum(cont[i] for i in live)
        raw = {i: left * cont[i] / tot for i in live}
        base = {i: math.floor(raw[i]) for i in live}
        rest = int(round(left - sum(base.values())))
        for i in sorted(live, key=lambda i: (raw[i] - base[i], cont[i]), reverse=True)[:max(rest, 0)]:
            base[i] += 1
        moved = 0.0
        for i in live:
            want = base[i]
            p = max(pak[i], 1.0)
            if p > 1:
                want = 0.0 if want < 0.5 * p else math.floor((want + 0.5 * p) / p) * p
            got = min(want, room[i] - take[i])
            if got > 0:
                take[i] += got
                moved += got
        left -= moved
        live = [i for i in live if room[i] - take[i] > 0]
        if moved <= 0:
            break
    # half-up packs can overshoot: give back whole packs from the biggest takes
    # until the total is within `extra` (never more than the room / need allowed)
    while sum(take) > extra + 1e-9:
        i = max(range(n), key=lambda j: take[j])
        if take[i] <= 0:
            break
        take[i] = max(take[i] - max(pak[i], 1.0), 0.0)
    return take


# ── the pass ────────────────────────────────────────────────────────────────
def _num(s: pd.Series) -> np.ndarray:
    return pd.to_numeric(s, errors="coerce").fillna(0.0).to_numpy(dtype="float64")


def run_pass(alloc_df: pd.DataFrame, working_df: Optional[pd.DataFrame], pool_dict: Dict[Tuple, float],
             pool_keys: List[str], mj_req_rem_dict: Optional[Dict[str, float]], sec_cap_state: Optional[Dict],
             cfg: Dict[str, Any], *, stock_threshold_pct: float = 0.6, default_acs_d: float = 18.0,
             sec_cap_eval=None) -> Dict[str, Any]:
    """Lift every eligible design of this MAJ_CAT slice once. Mutates alloc_df, pool_dict,
    mj_req_rem_dict and sec_cap_state["running"] in place; returns stats."""
    st: Dict[str, Any] = {"designs": 0, "lifted": 0, "pcs": 0.0, "by_type": {},
                          "no_band": 0, "no_pool": 0, "need_used": 0, "sec_cap": 0, "enough": 0,
                          "reach_display": 0}
    if alloc_df is None or alloc_df.empty or not cfg.get("on"):
        return st
    for c in UPLIFT_COLS:
        if c not in alloc_df.columns:
            alloc_df[c] = np.nan if c != "UPLIFT_QTY" else 0.0
    if "OPT_CONT_BASE" not in alloc_df.columns:
        return st
    types = set(cfg.get("types") or TYPES)
    mc = str(alloc_df["MAJ_CAT"].iloc[0])
    bands = (cfg.get("cat_bands") or {}).get(mc) or cfg.get("bands") or DEFAULT_BANDS
    mf = float(cfg.get("max_factor") or DEFAULT_MAX_FACTOR)

    okeys = ["WERKS", "GEN_ART_NUMBER", "CLR"]
    a = alloc_df
    keys = list(zip(a["WERKS"].astype(str), a["GEN_ART_NUMBER"].astype(str), a["CLR"].fillna("").astype(str)))
    ship = _num(a["SHIP_QTY"])
    sel = a["OPT_TYPE"].isin(types).to_numpy()
    if not sel.any():
        return st
    grp: Dict[Tuple[str, str, str], List[int]] = {}
    for pos, (k, s) in enumerate(zip(keys, sel)):
        if s:
            grp.setdefault(k, []).append(pos)

    # option-level store pieces / ACS_D from the working slice (as the hold-release retry reads them)
    stk_of: Dict[Tuple[str, str, str], float] = {}
    acs_of: Dict[Tuple[str, str, str], float] = {}
    rank_of: Dict[Tuple[str, str, str], Tuple[float, float]] = {}
    if working_df is not None and not working_df.empty:
        w = working_df.drop_duplicates(subset=okeys)
        wk = list(zip(w["WERKS"].astype(str), w["GEN_ART_NUMBER"].astype(str), w["CLR"].fillna("").astype(str)))
        if "STK_TTL" in w.columns:
            stk_of = dict(zip(wk, _num(w["STK_TTL"])))
        if "ACS_D" in w.columns:
            acs_of = dict(zip(wk, _num(w["ACS_D"])))
    st_rank = _num(a["ST_RANK"]) if "ST_RANK" in a.columns else np.zeros(len(a))
    op_rank = _num(a["OPT_PRIORITY_RANK"]) if "OPT_PRIORITY_RANK" in a.columns else np.zeros(len(a))
    rounds_col = _num(a["ALLOC_ROUND"]) if "ALLOC_ROUND" in a.columns else np.ones(len(a))
    sz_stk = _num(a["SZ_STK"]) if "SZ_STK" in a.columns else np.zeros(len(a))
    cont = _num(a["CONT"]) if "CONT" in a.columns else np.zeros(len(a))
    base_col = pd.to_numeric(a["OPT_CONT_BASE"], errors="coerce").to_numpy(dtype="float64")
    full = _num(a["FULL_OPT"]) > 0 if "FULL_OPT" in a.columns else np.zeros(len(a), dtype=bool)
    pak = _num(a["PAK_SZ"]) if "PAK_SZ" in a.columns else np.ones(len(a))
    pak = np.where(pak <= 0, 1.0, pak)
    status = a["ALLOC_STATUS"].astype(str).to_numpy() if "ALLOC_STATUS" in a.columns else np.array([""] * len(a))
    otype = a["OPT_TYPE"].astype(str).to_numpy()
    opt_mbq = _num(a["OPT_MBQ"]) if "OPT_MBQ" in a.columns else np.zeros(len(a))
    szs = a["SZ"].astype(str).str.strip().to_numpy() if "SZ" in a.columns else np.array([""] * len(a))
    pk_rows = list(zip(*[a[c].to_numpy() for c in pool_keys]))
    thr, dacs = float(stock_threshold_pct or 0.6), float(default_acs_d or 18.0)

    cands = []
    for k, rows in grp.items():
        sent = float(ship[rows].sum())
        if sent <= 0:
            continue                                   # only designs that already shipped
        if full[rows].any():
            continue                                   # size A / NA: a full option
        base = np.nanmax(base_col[rows]) if np.isfinite(base_col[rows]).any() else np.nan
        if not np.isfinite(base) or base <= 0:
            continue                                   # no size plan (SZ_APPLICABLE 'N' / no CONT)
        ot = otype[rows[0]]
        stk = float(stk_of.get(k, sz_stk[rows].sum()) if ot != "TBL" else 0.0)
        acs = acs_of.get(k, 0.0) or dacs
        below = (stk + sent) < thr * acs - 1e-9
        shipped_rounds = [rounds_col[i] for i in rows if ship[i] > 0]
        first = min(shipped_rounds) if shipped_rounds else 0.0
        cands.append((0 if below else 1, _TYPE_ORDER.get(ot, 9), first, float(st_rank[rows[0]]),
                      float(op_rank[rows[0]]), k, rows, sent, stk, acs, base, below,
                      max(max(shipped_rounds) if shipped_rounds else 1.0, 1.0)))
    cands.sort(key=lambda c: c[:5])

    up_qty = _num(a["UPLIFT_QTY"]) if "UPLIFT_QTY" in a.columns else np.zeros(len(a))
    share_out = pd.to_numeric(a["OPT_AVAIL_SHARE"], errors="coerce").to_numpy(dtype="float64")
    target_out = pd.to_numeric(a["UPLIFT_TARGET"], errors="coerce").to_numpy(dtype="float64")
    remarks = a["ALLOC_REMARKS"].fillna("").astype(str).to_numpy(dtype=object) if "ALLOC_REMARKS" in a.columns else None
    moved_rows: Dict[int, float] = {}

    for (_b, _t, _f, _s, _o, k, rows, sent, stk, acs, base, below, rnds) in cands:
        ot = otype[rows[0]]
        st["designs"] += 1
        werks = k[0]
        # available sizes: shipped, pool left, or (RL / TBC) held by the store
        sz_c: Dict[str, float] = {}
        sz_ok: Dict[str, bool] = {}
        for i in rows:
            s = szs[i]
            sz_c[s] = sz_c.get(s, 0.0) + float(cont[i])
            ok = ship[i] > 0 or float(pool_dict.get(pk_rows[i], 0.0)) > 0 or (ot != "TBL" and sz_stk[i] > 0)
            sz_ok[s] = sz_ok.get(s, False) or ok
        have = sum(v for s, v in sz_c.items() if sz_ok[s])
        share = min(have / base, 1.0) if base > 0 else 0.0
        share_out[rows] = round(share, 4)
        ts = target_share(share, bands, mf)
        if ts is None:
            st["no_band"] += 1
            continue
        mbq = float(opt_mbq[rows[0]])
        new_total = math.ceil(mbq * ts * rnds - 1e-9)
        target_out[rows] = new_total
        extra = new_total - (stk + sent)
        if extra < 0.5:
            st["enough"] += 1
            continue
        # category need still open — no need figure for the store = no uplift
        need = float((mj_req_rem_dict or {}).get(str(werks), 0.0) or 0.0)
        if need < 1:
            st["need_used"] += 1
            continue
        allow = int(min(math.ceil(extra - 1e-9), math.floor(need)))
        # sizes that can still take pieces: CONT > 0, row not skipped, pool left
        idx = [i for i in rows if cont[i] > 0 and status[i] not in ("SKIPPED", "INELIGIBLE")
               and float(pool_dict.get(pk_rows[i], 0.0)) > 0]
        if not idx or allow < 1:
            st["no_pool"] += 1
            continue
        # one pool key can sit on several rows of this design (shared sizes): share its room
        room_by_pk: Dict[Tuple, float] = {}
        for i in idx:
            room_by_pk.setdefault(pk_rows[i], float(pool_dict.get(pk_rows[i], 0.0)))
        n_pk: Dict[Tuple, int] = {}
        for i in idx:
            n_pk[pk_rows[i]] = n_pk.get(pk_rows[i], 0) + 1
        room = [room_by_pk[pk_rows[i]] / n_pk[pk_rows[i]] for i in idx]
        take = spread(allow, [float(cont[i]) for i in idx], room, [float(pak[i]) for i in idx])
        total = float(sum(take))
        if total <= 0:
            st["no_pool"] += 1
            continue
        if sec_cap_state is not None and sec_cap_eval is not None:
            breach, participating = sec_cap_eval(sec_cap_state, alloc_df.iloc[rows], werks, total,
                                                 mj_req_rem_dict=mj_req_rem_dict)
            if breach is not None:
                st["sec_cap"] += 1
                continue
        else:
            participating = []
        # commit
        for i, q in zip(idx, take):
            if q <= 0:
                continue
            pk = pk_rows[i]
            pool_dict[pk] = float(pool_dict.get(pk, 0.0)) - q
            moved_rows[i] = moved_rows.get(i, 0.0) + q
            up_qty[i] += q
            if remarks is not None:
                remarks[i] = (remarks[i] + f";SIZE_UPLIFT(qty={q:g},share={share * 100:.0f}%,"
                              f"to={ts * 100:.0f}%,total={new_total})")
        if mj_req_rem_dict is not None and str(werks) in mj_req_rem_dict:
            mj_req_rem_dict[str(werks)] = float(mj_req_rem_dict[str(werks)]) - total
        if sec_cap_state is not None:
            for g_name, grain in participating:
                sec_cap_state["running"][g_name][grain] = sec_cap_state["running"][g_name].get(grain, 0.0) + total
        st["lifted"] += 1
        st["pcs"] += total
        st["by_type"][ot] = st["by_type"].get(ot, 0.0) + total
        if below and (stk + sent + total) >= thr * acs - 1e-9:
            st["reach_display"] += 1

    a["OPT_AVAIL_SHARE"] = share_out
    a["UPLIFT_TARGET"] = target_out
    a["UPLIFT_QTY"] = up_qty
    if remarks is not None:
        a["ALLOC_REMARKS"] = remarks
    if moved_rows:
        pos = np.array(list(moved_rows.keys()))
        q = np.array([moved_rows[p] for p in pos])
        idx = a.index[pos]
        a.loc[idx, "SHIP_QTY"] = _num(a.loc[idx, "SHIP_QTY"]) + q
        if "POOL_CONSUMED" in a.columns:
            a.loc[idx, "POOL_CONSUMED"] = _num(a.loc[idx, "POOL_CONSUMED"]) + q
        if "ROUND_SHIP" in a.columns:
            a["ROUND_SHIP"] = 0.0
            a.loc[idx, "ROUND_SHIP"] = q
        if "ROUND_HOLD" in a.columns:
            a["ROUND_HOLD"] = 0.0
        if "FNL_Q_REM" in a.columns:
            a.loc[idx, "FNL_Q_REM"] = [float(pool_dict.get(pk_rows[p], 0.0)) for p in pos]
        if "ALLOC_WAVE" in a.columns:
            wv = a.loc[idx, "ALLOC_WAVE"].fillna("").astype(str).str.strip()
            a.loc[idx[wv.isin(["", "nan", "None"]).to_numpy()], "ALLOC_WAVE"] = "SIZE_UPLIFT"
        if "ALLOC_STATUS" in a.columns and {"I_ROD", "SZ_MBQ", "SZ_STK"} <= set(a.columns):
            tgt = np.maximum(_num(a.loc[idx, "I_ROD"]) * _num(a.loc[idx, "SZ_MBQ"]) - _num(a.loc[idx, "SZ_STK"]), 0.0)
            a.loc[idx, "ALLOC_STATUS"] = np.where(_num(a.loc[idx, "SHIP_QTY"]) >= tgt, "ALLOCATED", "PARTIAL")
    st["pcs"] = round(st["pcs"], 1)
    return st


def settings_json(cfg: Dict[str, Any]) -> str:
    return json.dumps({**cfg, "bands": [list(b) for b in cfg.get("bands", [])],
                       "cat_bands": {k: [list(b) for b in v] for k, v in (cfg.get("cat_bands") or {}).items()}},
                      separators=(",", ":"))


def settings_from_json(s: Any) -> Dict[str, Any]:
    if isinstance(s, dict):
        d = s
    else:
        try:
            d = json.loads(s or "{}")
        except (TypeError, ValueError):
            d = {}
    return norm_settings(d.get("on"), d.get("types"), d.get("bands"), d.get("cat_bands"), d.get("max_factor"))


# ── band text (run setting) ─────────────────────────────────────────────────
DEFAULT_BANDS_TEXT = "0.4-0.6,0.6-0.8,0.8-1"


def parse_bands_text(s: Any) -> List[Tuple[float, float]]:
    """'0.4-0.6,0.6-0.8,0.8-1' / '40-60, 60-80, 80-100' / JSON [[0.4,0.6],…] → bands."""
    if isinstance(s, (list, tuple)):
        return norm_bands(s)
    txt = str(s or "").strip()
    if not txt:
        return []
    if txt.startswith("["):
        try:
            return norm_bands(json.loads(txt))
        except ValueError:
            return []
    rows = []
    for part in txt.replace(";", ",").split(","):
        bits = [b.strip().rstrip("%") for b in part.replace("→", "-").replace(">", "-").split("-") if b.strip()]
        if len(bits) == 2:
            rows.append(bits)
    return norm_bands(rows)


def bands_text(bands: Iterable[Tuple[float, float]]) -> str:
    return ",".join(f"{f:g}-{t:g}" for f, t in bands)


# ── per-category bands (DB, Listing page › Size uplift › per category) ──────
# A MAJ_CAT with its own rows uses them instead of the page bands. Every change
# is logged (who, when IST, old → new). Times: SYSDATETIME() (the server is IST).
from sqlalchemy import text  # noqa: E402

TABLE = "ARS_SIZE_UPLIFT_BAND"
LOG_TABLE = "ARS_SIZE_UPLIFT_BAND_LOG"
_DDL = [
    f"""
    IF OBJECT_ID('{TABLE}', 'U') IS NULL
    CREATE TABLE [{TABLE}] (
        [MAJ_CAT]     NVARCHAR(100) NOT NULL,
        [FROM_SHARE]  FLOAT         NOT NULL,
        [LIFT_TO]     FLOAT         NOT NULL,
        [REMARKS]     NVARCHAR(500) NULL,
        [UPDATED_BY]  NVARCHAR(100) NULL,
        [UPDATED_AT]  DATETIME      NOT NULL DEFAULT SYSDATETIME(),
        CONSTRAINT [PK_{TABLE}] PRIMARY KEY ([MAJ_CAT], [FROM_SHARE])
    )
    """,
    f"""
    IF OBJECT_ID('{LOG_TABLE}', 'U') IS NULL
    CREATE TABLE [{LOG_TABLE}] (
        [LOG_ID]      BIGINT IDENTITY(1,1) PRIMARY KEY,
        [MAJ_CAT]     NVARCHAR(100) NOT NULL,
        [ACTION]      NVARCHAR(10)  NOT NULL,
        [OLD_BANDS]   NVARCHAR(400) NULL,
        [NEW_BANDS]   NVARCHAR(400) NULL,
        [REMARKS]     NVARCHAR(500) NULL,
        [CHANGED_BY]  NVARCHAR(100) NULL,
        [CHANGED_AT]  DATETIME      NOT NULL DEFAULT SYSDATETIME()
    )
    """,
]


def ensure_tables(conn) -> None:
    for sql in _DDL:
        conn.execute(text(sql))
    conn.commit()


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": name}).scalar())


def clean_cat(maj_cat: Any) -> str:
    c = str(maj_cat or "").strip()
    if not c:
        raise ValueError("MAJ_CAT is required")
    if len(c) > 100:
        raise ValueError("MAJ_CAT is longer than 100 characters")
    return c


def load_cat_bands(conn) -> Dict[str, List[Tuple[float, float]]]:
    """{MAJ_CAT: [(from, lift_to), …]} — read-only; {} when the table is not there."""
    if not _exists(conn, TABLE):
        return {}
    out: Dict[str, List[Tuple[float, float]]] = {}
    for cat, f, t in conn.execute(text(
            f"SELECT [MAJ_CAT], [FROM_SHARE], [LIFT_TO] FROM [{TABLE}] WITH (NOLOCK)")).fetchall():
        out.setdefault(str(cat).strip(), []).append((float(f), float(t)))
    res: Dict[str, List[Tuple[float, float]]] = {}
    for k, v in out.items():
        nb = norm_bands(v)
        if nb:
            res[k] = nb
    return res


def cat_rows(conn) -> List[Dict[str, Any]]:
    """One row per category: MAJ_CAT, BANDS ('0.4-0.6,…'), BAND_ROWS, REMARKS, UPDATED_BY, UPDATED_AT."""
    if not _exists(conn, TABLE):
        return []
    res = conn.execute(text(
        f"SELECT [MAJ_CAT], [FROM_SHARE], [LIFT_TO], [REMARKS], [UPDATED_BY], [UPDATED_AT] "
        f"FROM [{TABLE}] WITH (NOLOCK) ORDER BY [MAJ_CAT], [FROM_SHARE]")).fetchall()
    by: Dict[str, Dict[str, Any]] = {}
    for cat, f, t, rem, by_u, at in res:
        k = str(cat).strip()
        r = by.setdefault(k, {"MAJ_CAT": k, "_b": [], "REMARKS": rem, "UPDATED_BY": by_u, "UPDATED_AT": at})
        r["_b"].append((float(f), float(t)))
        if at is not None and (r["UPDATED_AT"] is None or at > r["UPDATED_AT"]):
            r["UPDATED_AT"], r["UPDATED_BY"] = at, by_u
    out = []
    for r in by.values():
        b = r.pop("_b")
        out.append({**r, "BANDS": bands_text(b), "BAND_ROWS": len(b)})
    return out


def log_rows(conn, maj_cat: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    if not _exists(conn, LOG_TABLE):
        return []
    where, params = "", {"n": int(max(1, min(limit, 5000)))}
    if maj_cat:
        where, params["c"] = "WHERE [MAJ_CAT] = :c", str(maj_cat).strip()
    res = conn.execute(text(
        f"SELECT TOP (:n) [LOG_ID], [MAJ_CAT], [ACTION], [OLD_BANDS], [NEW_BANDS], [REMARKS], "
        f"[CHANGED_BY], [CHANGED_AT] FROM [{LOG_TABLE}] WITH (NOLOCK) {where} ORDER BY [LOG_ID] DESC"
    ), params).fetchall()
    keys = ("LOG_ID", "MAJ_CAT", "ACTION", "OLD_BANDS", "NEW_BANDS", "REMARKS", "CHANGED_BY", "CHANGED_AT")
    return [dict(zip(keys, r)) for r in res]


def _current(conn, cat: str) -> List[Tuple[float, float]]:
    return [(float(f), float(t)) for f, t in conn.execute(text(
        f"SELECT [FROM_SHARE], [LIFT_TO] FROM [{TABLE}] WITH (UPDLOCK, HOLDLOCK) "
        f"WHERE [MAJ_CAT] = :c ORDER BY [FROM_SHARE]"), {"c": cat}).fetchall()]


def upsert_cat(conn, maj_cat: Any, bands: Any, user: Optional[str],
               remarks: Optional[str] = None) -> Dict[str, Any]:
    """Replace one category's band rows. Returns {action, old, new} (band text).
    Same rows → 'SAME', nothing written. ValueError when no valid row."""
    cat = clean_cat(maj_cat)
    nb = parse_bands_text(bands)
    if not nb:
        raise ValueError("give at least one band row: from share < lift to <= 1 (e.g. 0.4-0.6)")
    rem = (str(remarks).strip()[:500] or None) if remarks is not None else None
    ensure_tables(conn)
    old = _current(conn, cat)
    if norm_bands(old) == nb:
        conn.rollback()
        return {"action": "SAME", "old": bands_text(old), "new": bands_text(nb)}
    action = "EDIT" if old else "ADD"
    conn.execute(text(f"DELETE FROM [{TABLE}] WHERE [MAJ_CAT] = :c"), {"c": cat})
    for f, t in nb:
        conn.execute(text(
            f"INSERT INTO [{TABLE}] ([MAJ_CAT], [FROM_SHARE], [LIFT_TO], [REMARKS], [UPDATED_BY], [UPDATED_AT]) "
            f"VALUES (:c, :f, :t, :r, :u, SYSDATETIME())"), {"c": cat, "f": f, "t": t, "r": rem, "u": user})
    conn.execute(text(
        f"INSERT INTO [{LOG_TABLE}] ([MAJ_CAT], [ACTION], [OLD_BANDS], [NEW_BANDS], [REMARKS], [CHANGED_BY], "
        f"[CHANGED_AT]) VALUES (:c, :a, :o, :n, :r, :u, SYSDATETIME())"),
        {"c": cat, "a": action, "o": bands_text(old) or None, "n": bands_text(nb), "r": rem, "u": user})
    conn.commit()
    return {"action": action, "old": bands_text(old) or None, "new": bands_text(nb)}


def delete_cat(conn, maj_cat: Any, user: Optional[str]) -> Optional[str]:
    """Remove a category's own rows (it then uses the page bands). Returns the old text."""
    cat = clean_cat(maj_cat)
    ensure_tables(conn)
    old = _current(conn, cat)
    if not old:
        conn.rollback()
        return None
    conn.execute(text(f"DELETE FROM [{TABLE}] WHERE [MAJ_CAT] = :c"), {"c": cat})
    conn.execute(text(
        f"INSERT INTO [{LOG_TABLE}] ([MAJ_CAT], [ACTION], [OLD_BANDS], [NEW_BANDS], [CHANGED_BY], [CHANGED_AT]) "
        f"VALUES (:c, 'DELETE', :o, NULL, :u, SYSDATETIME())"), {"c": cat, "o": bands_text(old), "u": user})
    conn.commit()
    return bands_text(old)
