"""
BIN2BIN ALC — the allocation engine. Pure computation: no database, no job state.

A bin goes WHOLE to one store, or stays where it is. For a candidate store s and
a bin b, at the key level of the current phase (MAJ_CAT, or MAJ_CAT|SZ):

    POT[b,s]   = Σ_k min(q[b,k], REM[s,k])          potential aligned qty
    CONT%[b,s] = POT[b,s] ÷ TOT[b] × 100            TOT = every unit in the bin,
                                                     unmapped and unwanted ones too
    eligible   = CONT% ≥ T                           T = the pass's threshold

Two strategies walk that rule:
    ONE_BIN_ALL_STORES   bins in BIN_ORDER; the highest-demanded eligible store wins
                         (BEST_FIT: highest CONT %, ties → the store needing the
                          bin's keys most → the biggest total remaining requirement
                          → serve order; FIRST_FIT: the eligible store needing the
                          bin's keys most, same tie-breaks)
    ONE_STORE_ALL_BINS   stores from the highest total requirement down; each takes
                         its best bins, one at a time (the store's remainder changes
                         after every bin)
Store priority is not used (2026-10-17): demand decides.

Passes = phases × thresholds, in CASCADE_NESTING order. A bin aligned in a pass is
locked; later passes retry only what is left. Aligning deducts from BOTH remainders
— the size remainder by what each size consumed, the category remainder by every
unit of the category the store received — so a later phase never asks again for
stock already sent (rule R-7).

Everything is integer: quantities and requirements are whole units, so ties are
exact and the same pack + settings + seed always give the same result (R-12).

Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §6 (→ manual/bin2bin_alc.md). The worked
example of §6.9 is tests/test_bba_engine.py::test_worked_example.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from app.services.bba_keys import key_mj, key_sz

PHASE_SIZE, PHASE_CAT = "SIZE", "MAJ_CAT"
REASONS = ("NO_DEMAND_KEY", "NO_STORE_FOR_RDC", "STORE_CAPS", "REQ_TAKEN", "BELOW_THRESHOLD", "SMALL_BIN", "STOPPED")
_EPS = 1e-9


class Cancelled(Exception):
    """The run was cancelled: nothing is to be written."""


# ── inputs ──────────────────────────────────────────────────────────────────
@dataclass
class StoreIn:
    st_cd: str
    rdc: str
    seq: int
    st_nm: str = ""


@dataclass
class RowIn:
    art: str
    maj_cat: str
    sz: str
    qty: int


@dataclass
class BinIn:
    bin: str
    rdc: str
    rows: List[RowIn]


@dataclass
class PackIn:
    stores: List[StoreIn]                         # the included scope stores
    bins: List[BinIn]                             # the included bins
    req_mj: Dict[Tuple[str, str], int]            # (ST_CD, MAJ_CAT) → REQ
    req_sz: Dict[Tuple[str, str, str], int]       # (ST_CD, MAJ_CAT, SZ) → REQ


class Control:
    """Cancel / stop / pause from another thread. Checked at bin (or store) boundaries."""

    def __init__(self):
        self.cancel = threading.Event()
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.paused = False

    def poll(self) -> Optional[str]:
        if self.pause.is_set():
            self.paused = True
            while self.pause.is_set() and not (self.cancel.is_set() or self.stop.is_set()):
                time.sleep(0.2)
            self.paused = False
        if self.cancel.is_set():
            return "cancel"
        if self.stop.is_set():
            return "stop"
        return None


# ── prepared arrays (built once per pack; a sweep reuses them) ─────────────
@dataclass
class _Bin:
    code: str
    rdc: str
    tot: int
    rows: List[RowIn]                 # sorted by ART
    mj_idx: np.ndarray
    mj_q: np.ndarray
    sz_idx: np.ndarray
    sz_q: np.ndarray


class Prepared:
    """Index the pack: keys (from the bins — a requirement for a key no bin holds
    cannot matter), stores, the starting requirement matrices, and per-bin key
    arrays."""

    def __init__(self, pack: PackIn):
        self.pack = pack
        kmj: Dict[str, int] = {}
        ksz: Dict[str, int] = {}
        sz_parent: List[int] = []
        for b in pack.bins:
            for r in b.rows:
                m = kmj.setdefault(key_mj(r.maj_cat), len(kmj))
                k = key_sz(r.maj_cat, r.sz)
                if k not in ksz:
                    ksz[k] = len(ksz)
                    sz_parent.append(m)
        self.kmj, self.ksz = kmj, ksz
        self.kmj_names = list(kmj)
        self.ksz_names = list(ksz)
        self.sz_parent = np.array(sz_parent, dtype=np.int64)

        self.stores = list(pack.stores)
        self.S = len(self.stores)
        self.st_index = {s.st_cd: i for i, s in enumerate(self.stores)}
        self.st_rdc = [s.rdc for s in self.stores]
        self.st_seq = np.array([s.seq for s in self.stores], dtype=np.int64)

        self.req_mj0 = np.zeros((self.S, len(kmj)), dtype=np.int64)
        self.req_sz0 = np.zeros((self.S, len(ksz)), dtype=np.int64)
        for (st, mc), v in pack.req_mj.items():
            i, k = self.st_index.get(st), kmj.get(key_mj(mc))
            if i is not None and k is not None and v and v > 0:
                self.req_mj0[i, k] += int(round(v))
        for (st, mc, sz), v in pack.req_sz.items():
            i, k = self.st_index.get(st), ksz.get(key_sz(mc, sz))
            if i is not None and k is not None and v and v > 0:
                self.req_sz0[i, k] += int(round(v))

        self.bins: List[_Bin] = []
        for b in pack.bins:
            agg_mj: Dict[int, int] = {}
            agg_sz: Dict[int, int] = {}
            tot = 0
            for r in b.rows:
                q = int(round(r.qty or 0))
                tot += q
                m = kmj[key_mj(r.maj_cat)]
                k = ksz[key_sz(r.maj_cat, r.sz)]
                agg_mj[m] = agg_mj.get(m, 0) + q
                agg_sz[k] = agg_sz.get(k, 0) + q
            self.bins.append(_Bin(
                code=b.bin, rdc=b.rdc, tot=tot, rows=sorted(b.rows, key=lambda r: (r.art, key_sz(r.maj_cat, r.sz))),
                mj_idx=np.fromiter(agg_mj.keys(), np.int64, len(agg_mj)), mj_q=np.fromiter(agg_mj.values(), np.int64, len(agg_mj)),
                sz_idx=np.fromiter(agg_sz.keys(), np.int64, len(agg_sz)), sz_q=np.fromiter(agg_sz.values(), np.int64, len(agg_sz))))
        self.B = len(self.bins)
        self.tot = np.array([b.tot for b in self.bins], dtype=np.int64)
        # flattened (bin, key, q) entries per phase, for the store-first strategy
        self.entries = {}
        for phase, idx_of, q_of in ((PHASE_CAT, "mj_idx", "mj_q"), (PHASE_SIZE, "sz_idx", "sz_q")):
            bi = np.concatenate([np.full(len(getattr(b, idx_of)), i, np.int64) for i, b in enumerate(self.bins)]) if self.B else np.zeros(0, np.int64)
            ki = np.concatenate([getattr(b, idx_of) for b in self.bins]) if self.B else np.zeros(0, np.int64)
            qq = np.concatenate([getattr(b, q_of) for b in self.bins]) if self.B else np.zeros(0, np.int64)
            self.entries[phase] = (bi, ki, qq)


# ── settings → passes ───────────────────────────────────────────────────────
def thresholds(settings: Dict[str, Any]) -> List[float]:
    start = float(settings["THRESHOLD_START"])
    if settings["THRESHOLD_PATTERN"] != "CASCADING":
        return [start]
    lo, step = float(settings["THRESHOLD_MIN"]), max(float(settings["THRESHOLD_STEP"]), 1e-6)
    out, t = [], start
    while t > lo + _EPS:
        out.append(round(t, 4))
        t -= step
    out.append(round(lo, 4))
    return out


def phases(settings: Dict[str, Any]) -> List[str]:
    lvl = settings["ALLOC_LEVEL"]
    return [PHASE_SIZE, PHASE_CAT] if lvl == "MAJ_CAT_SIZE" else [PHASE_SIZE] if lvl == "SIZE" else [PHASE_CAT]


def passes(settings: Dict[str, Any]) -> List[Tuple[str, float]]:
    ts, ps = thresholds(settings), phases(settings)
    if settings.get("CASCADE_NESTING") == "THRESHOLD_THEN_PHASE":
        return [(p, t) for t in ts for p in ps]
    return [(p, t) for p in ps for t in ts]


# ── result ──────────────────────────────────────────────────────────────────
@dataclass
class AlignedBin:
    bin_i: int
    store_i: int
    phase: str
    threshold: float
    pass_no: int
    cont: float
    pot: int
    seq: int
    key_idx: np.ndarray          # phase-level keys of the bin
    key_q: np.ndarray
    key_req0: np.ndarray         # REQ at the session start
    key_rev: np.ndarray          # remainder before this bin (REV_REQ)
    key_cons: np.ndarray         # consumed by this bin


@dataclass
class Result:
    aligned: List[AlignedBin] = field(default_factory=list)
    unaligned: List[Dict[str, Any]] = field(default_factory=list)
    log: List[tuple] = field(default_factory=list)          # (phase, pass_no, T, bin_i, store_i, rank, pot, tot, cont, eligible, chosen)
    log_capped: bool = False
    stopped: bool = False
    passes: List[Dict[str, Any]] = field(default_factory=list)
    totals: Dict[str, Any] = field(default_factory=dict)
    store_order: List[int] = field(default_factory=list)
    seconds: float = 0.0


# ── the run ─────────────────────────────────────────────────────────────────
class _Run:
    def __init__(self, prep: Prepared, settings: Dict[str, Any], warehouse_rule: str,
                 control: Optional[Control], progress: Optional[Callable[[Dict[str, Any]], None]],
                 log_mode: Optional[str]):
        self.p, self.s, self.rule = prep, settings, warehouse_rule
        self.control, self.progress = control, progress
        self.log_mode = log_mode or settings["LOG_MODE"]
        self.top_n = int(settings["LOG_TOP_N"])
        self.log_cap = int(settings["LOG_CAP"])
        self.rem = {PHASE_CAT: prep.req_mj0.copy(), PHASE_SIZE: prep.req_sz0.copy()}
        self.req0 = {PHASE_CAT: prep.req_mj0, PHASE_SIZE: prep.req_sz0}
        self.st_rem = prep.req_mj0.sum(axis=1)            # each store's total remaining requirement
        self.aligned_to = np.full(prep.B, -1, dtype=np.int64)
        self.capped_flag = np.zeros(prep.B, dtype=bool)
        self.st_bins = np.zeros(prep.S, dtype=np.int64)
        self.st_recv = np.zeros(prep.S, dtype=np.int64)
        self.st_excess = np.zeros(prep.S, dtype=np.int64)
        self.max_bins = int(settings["MAX_BINS_PER_STORE"])
        self.max_exc = float(settings["MAX_STORE_EXCESS_PCT"])
        self.res = Result()
        self.order = self._store_order()
        self.res.store_order = list(self.order)
        self.pos = np.empty(prep.S, dtype=np.int64)
        self.pos[self.order] = np.arange(prep.S)
        self.tiers = self._tiers()
        self.aligned_qty = 0
        self.excess_qty = 0
        self.t0 = time.perf_counter()

    # store order: who is served first (store-first strategy), and the last tie-break.
    # Highest demand first: the biggest total starting requirement, then the store code
    # (a store with no requirement counts as 0). RANDOM (seeded) is for what-if runs.
    def _store_order(self) -> np.ndarray:
        p, mode = self.p, self.s["STORE_ORDER"]
        if not p.S:
            return np.arange(0)
        if mode == "RANDOM":
            rng = np.random.default_rng(int(self.s["RANDOM_SEED"]))
            return rng.permutation(p.S)
        return np.lexsort((np.array([s.st_cd for s in p.stores]), -p.req_mj0.sum(axis=1)))

    def _demand_rank(self, b: _Bin, phase: str, cand: np.ndarray, cont: Optional[np.ndarray]) -> np.ndarray:
        """Positions into `cand`, best first: the highest CONT % (when given), then
        the highest demand for this bin's keys (Σ remaining requirement, not capped
        at the bin), then the highest total remaining requirement, then serve order."""
        idx, _ = self._keys(b, phase)
        dem = self.rem[phase][np.ix_(cand, idx)].sum(axis=1)
        keys = [self.pos[cand], -self.st_rem[cand], -dem]
        if cont is not None:
            keys.append(-cont)
        return np.lexsort(keys)

    # which stores may receive a bin of each RDC, in serve order
    def _tiers(self) -> Dict[str, List[np.ndarray]]:
        p, out = self.p, {}
        for rdc in {b.rdc for b in p.bins}:
            home = np.array([s for s in self.order if p.st_rdc[s] == rdc], dtype=np.int64)
            other = np.array([s for s in self.order if p.st_rdc[s] != rdc], dtype=np.int64)
            if self.rule == "SAME":
                out[rdc] = [home]
            elif self.rule == "HOME_FIRST":
                out[rdc] = [home, other]
            else:
                out[rdc] = [np.array(self.order, dtype=np.int64)]
        return out

    def _cap_ok(self, cand: np.ndarray, tot: int, pot: np.ndarray) -> np.ndarray:
        ok = np.ones(len(cand), dtype=bool)
        if self.max_bins > 0:
            ok &= self.st_bins[cand] < self.max_bins
        if self.max_exc > 0 and tot > 0:
            new_pct = (self.st_excess[cand] + (tot - pot)) * 100.0 / (self.st_recv[cand] + tot)
            ok &= new_pct <= self.max_exc + _EPS
        return ok

    def _keys(self, b: _Bin, phase: str) -> Tuple[np.ndarray, np.ndarray]:
        return (b.sz_idx, b.sz_q) if phase == PHASE_SIZE else (b.mj_idx, b.mj_q)

    def _score(self, b: _Bin, phase: str, cand: np.ndarray) -> np.ndarray:
        idx, q = self._keys(b, phase)
        if not len(cand) or not len(idx):
            return np.zeros(len(cand), dtype=np.int64)
        return np.minimum(self.rem[phase][np.ix_(cand, idx)], q).sum(axis=1)

    def _log(self, phase, pass_no, t, bi, cand, pot, cont, chosen_s):
        if self.log_mode == "OFF" or not len(cand):
            return
        if len(self.res.log) >= self.log_cap:
            self.res.log_capped = True
            return
        keep = np.nonzero(pot > 0)[0]
        if not len(keep):
            return
        order = keep[self._demand_rank(self.p.bins[bi], phase, cand[keep], cont[keep])]
        if self.log_mode == "WINNERS":
            order = order[:1]
        elif self.log_mode == "TOP_N":
            order = order[:self.top_n]
        tot = int(self.p.tot[bi])
        for rank, j in enumerate(order, 1):
            s = int(cand[j])
            self.res.log.append((phase, pass_no, t, bi, s, rank, int(pot[j]), tot, float(cont[j]),
                                 bool(cont[j] >= t - _EPS), s == chosen_s))
            if len(self.res.log) >= self.log_cap:
                self.res.log_capped = True
                return

    def _align(self, bi: int, s: int, phase: str, t: float, pass_no: int, cont: float, pot: int) -> None:
        b = self.p.bins[bi]
        rem_sz, rem_mj = self.rem[PHASE_SIZE], self.rem[PHASE_CAT]
        rev_sz = rem_sz[s, b.sz_idx].copy()
        cons_sz = np.minimum(b.sz_q, rev_sz)
        rem_sz[s, b.sz_idx] = rev_sz - cons_sz
        rev_mj = rem_mj[s, b.mj_idx].copy()
        cons_mj = np.minimum(b.mj_q, rev_mj)
        rem_mj[s, b.mj_idx] = rev_mj - cons_mj
        if phase == PHASE_SIZE:
            idx, q, rev, cons = b.sz_idx, b.sz_q, rev_sz, cons_sz
        else:
            idx, q, rev, cons = b.mj_idx, b.mj_q, rev_mj, cons_mj
        self.aligned_to[bi] = s
        self.st_rem[s] -= int(cons_mj.sum())
        consumed = int(cons.sum())
        self.st_bins[s] += 1
        self.st_recv[s] += b.tot
        self.st_excess[s] += b.tot - consumed
        self.aligned_qty += b.tot
        self.excess_qty += b.tot - consumed
        self.res.aligned.append(AlignedBin(
            bin_i=bi, store_i=s, phase=phase, threshold=t, pass_no=pass_no, cont=cont, pot=pot,
            seq=len(self.res.aligned) + 1, key_idx=idx.copy(), key_q=q.copy(), key_req0=self.req0[phase][s, idx].copy(),
            key_rev=rev, key_cons=cons))

    def _tick(self, phase, t, pass_no, n_passes, done, total, force=False):
        if not self.progress or (not force and done % 250):
            return
        self.progress({"phase": phase, "threshold": t, "pass_no": pass_no, "passes": n_passes, "done": done,
                       "total": total, "aligned": len(self.res.aligned), "aligned_qty": self.aligned_qty,
                       "excess_qty": self.excess_qty, "stores_served": int((self.st_bins > 0).sum()),
                       "seconds": round(time.perf_counter() - self.t0, 1)})

    def _poll(self) -> bool:
        """True = stop now (the stop is recorded); raises Cancelled on cancel."""
        if not self.control:
            return False
        r = self.control.poll()
        if r == "cancel":
            raise Cancelled()
        if r == "stop":
            self.res.stopped = True
            return True
        return False

    # ONE_BIN_ALL_STORES
    def _pass_bins(self, phase, t, pass_no, n_passes, bin_order) -> None:
        p, first_fit = self.p, self.s["STORE_PICK"] == "FIRST_FIT"
        todo = [bi for bi in bin_order if self.aligned_to[bi] == -1]
        for n, bi in enumerate(todo, 1):
            if n % 50 == 0 and self._poll():
                return
            b = p.bins[bi]
            idx, q = self._keys(b, phase)
            if b.tot <= 0 or not len(idx):
                continue
            chosen = None
            for cand in self.tiers.get(b.rdc, []):
                if not len(cand):
                    continue
                pot = self._score(b, phase, cand)
                cont = pot * 100.0 / b.tot
                ok = self._cap_ok(cand, b.tot, pot)
                elig = (cont >= t - _EPS)
                if (elig & ~ok).any() and not (elig & ok).any():
                    self.capped_flag[bi] = True
                pick = np.nonzero(elig & ok)[0]
                if len(pick):
                    # the highest-demanded store wins: BEST_FIT by CONT % first, FIRST_FIT by
                    # demand alone (any eligible store will do; the one that needs it most)
                    j = int(pick[0]) if len(pick) == 1 else \
                        int(pick[self._demand_rank(b, phase, cand[pick], None if first_fit else cont[pick])[0]])
                    chosen = (int(cand[j]), float(cont[j]), int(pot[j]))
                self._log(phase, pass_no, t, bi, cand, pot, cont, chosen[0] if chosen else -1)
                if chosen:
                    break
            if chosen:
                self._align(bi, chosen[0], phase, t, pass_no, chosen[1], chosen[2])
            self._tick(phase, t, pass_no, n_passes, n, len(todo))
        self._tick(phase, t, pass_no, n_passes, len(todo), len(todo), force=True)

    # ONE_STORE_ALL_BINS
    def _pass_stores(self, phase, t, pass_no, n_passes, bin_rank) -> None:
        p = self.p
        first_fit = self.s["STORE_PICK"] == "FIRST_FIT"
        e_bin, e_key, e_q = p.entries[phase]
        rem = self.rem[phase]
        bin_rdc = np.array([b.rdc for b in p.bins], dtype=object)
        tot = p.tot.astype(np.float64)
        for n, s in enumerate(self.order, 1):
            if n % 20 == 0 and self._poll():
                return
            s = int(s)
            home = bin_rdc == p.st_rdc[s]
            tiers = [home] if self.rule == "SAME" else [home, ~home] if self.rule == "HOME_FIRST" else [np.ones(p.B, dtype=bool)]
            while True:
                if self.max_bins > 0 and self.st_bins[s] >= self.max_bins:
                    break
                if not rem[s].any():
                    break
                vals = np.minimum(e_q, rem[s, e_key])
                pot_all = np.bincount(e_bin, weights=vals, minlength=p.B).astype(np.int64)
                with np.errstate(divide="ignore", invalid="ignore"):
                    cont_all = np.where(tot > 0, pot_all * 100.0 / np.maximum(tot, 1), 0.0)
                free = self.aligned_to == -1          # -2 = a bin below MIN_BIN_QTY, never a candidate
                chosen = None
                for tier in tiers:
                    cand = np.nonzero(tier & free & (pot_all > 0))[0]
                    if not len(cand):
                        continue
                    pot, cont = pot_all[cand], cont_all[cand]
                    elig = cont >= t - _EPS
                    if self.max_exc > 0:
                        new_pct = (self.st_excess[s] + (p.tot[cand] - pot)) * 100.0 / (self.st_recv[s] + p.tot[cand])
                        ok = new_pct <= self.max_exc + _EPS
                        self.capped_flag[cand[elig & ~ok]] = True
                        elig &= ok
                    pick = np.nonzero(elig)[0]
                    if len(pick):
                        if first_fit:
                            j = int(pick[np.argmin(bin_rank[cand[pick]])])
                        else:
                            j = int(pick[np.lexsort((bin_rank[cand[pick]], -pot[pick], -cont[pick]))[0]])
                        chosen = (int(cand[j]), float(cont[j]), int(pot[j]))
                    self._log_store(phase, pass_no, t, s, cand, pot, cont, chosen[0] if chosen else -1)
                    if chosen:
                        break
                if not chosen:
                    break
                self._align(chosen[0], s, phase, t, pass_no, chosen[1], chosen[2])
            self._tick(phase, t, pass_no, n_passes, n, p.S)
        self._tick(phase, t, pass_no, n_passes, p.S, p.S, force=True)

    def _log_store(self, phase, pass_no, t, s, cand_bins, pot, cont, chosen_bin):
        """Store-first log: the top candidate bins for the store at this step."""
        if self.log_mode == "OFF" or not len(cand_bins):
            return
        if len(self.res.log) >= self.log_cap:
            self.res.log_capped = True
            return
        order = np.lexsort((-pot, -cont))
        order = order[:1] if self.log_mode == "WINNERS" else order[:self.top_n] if self.log_mode == "TOP_N" else order
        for rank, j in enumerate(order, 1):
            bi = int(cand_bins[j])
            self.res.log.append((phase, pass_no, t, bi, s, rank, int(pot[j]), int(self.p.tot[bi]), float(cont[j]),
                                 bool(cont[j] >= t - _EPS), bi == chosen_bin))
            if len(self.res.log) >= self.log_cap:
                self.res.log_capped = True
                return

    def _bin_order(self) -> np.ndarray:
        p, mode = self.p, self.s["BIN_ORDER"]
        codes = np.array([b.code for b in p.bins], dtype=object)
        if not p.B:
            return np.zeros(0, dtype=np.int64)
        by_code = np.argsort(codes, kind="stable")
        rank = np.empty(p.B, dtype=np.int64)
        rank[by_code] = np.arange(p.B)
        if mode == "QTY_DESC":
            return np.lexsort((rank, -p.tot))
        if mode == "QTY_ASC":
            return np.lexsort((rank, p.tot))
        if mode == "FEWEST_CANDIDATES":
            ph = phases(self.s)[-1]
            n_cand = np.zeros(p.B, dtype=np.int64)
            for bi, b in enumerate(p.bins):
                for cand in self.tiers.get(b.rdc, []):
                    n_cand[bi] += int((self._score(b, ph, cand) > 0).sum())
            return np.lexsort((rank, n_cand))
        return by_code

    def _best(self, bi: int, rem_override: Optional[Dict[str, np.ndarray]] = None,
              all_stores: bool = False) -> Tuple[Optional[int], float, int]:
        """(store, CONT %, POT) of the best store for a bin over every phase, from
        the given remainders (start or end of run)."""
        b = self.p.bins[bi]
        if b.tot <= 0:
            return None, 0.0, 0
        cands = [np.array(self.order, dtype=np.int64)] if all_stores else self.tiers.get(b.rdc, [])
        best = (None, -1.0, 0)
        for ph in phases(self.s):
            idx, q = self._keys(b, ph)
            rem = (rem_override or self.rem)[ph]
            for cand in cands:
                if not len(cand) or not len(idx):
                    continue
                pot = np.minimum(rem[np.ix_(cand, idx)], q).sum(axis=1)
                j = int(np.argmax(pot))
                cont = pot[j] * 100.0 / b.tot
                if cont > best[1] + _EPS:
                    best = (int(cand[j]), float(cont), int(pot[j]))
        return best if best[0] is not None else (None, 0.0, 0)

    def run(self, with_ceiling: bool = True) -> Result:
        p, s = self.p, self.s
        plan = passes(s)
        tmin = min(t for _, t in plan) if plan else 0.0
        start_rem = {k: v.copy() for k, v in self.rem.items()}
        min_qty = int(s["MIN_BIN_QTY"])
        small = p.tot < min_qty
        self.aligned_to[small] = -2                       # never a candidate
        bin_order = self._bin_order()
        bin_rank = np.empty(p.B, dtype=np.int64)
        bin_rank[bin_order] = np.arange(p.B)
        strategy = s["STRATEGY"]
        for n, (phase, t) in enumerate(plan, 1):
            before_n, before_q, before_x = len(self.res.aligned), self.aligned_qty, self.excess_qty
            pass_t0 = time.perf_counter()
            self._tick(phase, t, n, len(plan), 0, p.B, force=True)
            if strategy == "ONE_STORE_ALL_BINS":
                self._pass_stores(phase, t, n, len(plan), bin_rank)
            else:
                self._pass_bins(phase, t, n, len(plan), bin_order)
            self.res.passes.append({"pass_no": n, "phase": phase, "threshold": t,
                                    "bins": len(self.res.aligned) - before_n, "qty": self.aligned_qty - before_q,
                                    "excess": self.excess_qty - before_x, "cum_bins": len(self.res.aligned),
                                    "seconds": round(time.perf_counter() - pass_t0, 2)})
            if self.res.stopped or not (self.aligned_to == -1).any():
                break
        self.aligned_to[small] = -1
        self._finish(start_rem, tmin, small, with_ceiling)
        self.res.seconds = round(time.perf_counter() - self.t0, 2)
        return self.res

    def _finish(self, start_rem, tmin, small, with_ceiling) -> None:
        p = self.p
        for bi in np.nonzero(self.aligned_to < 0)[0]:
            bi = int(bi)
            b = p.bins[bi]
            best_s, best_c, _ = self._best(bi)
            ceil_s, ceil_c, ceil_pot = self._best(bi, start_rem) if with_ceiling else (None, 0.0, 0)
            tier_n = sum(len(c) for c in self.tiers.get(b.rdc, []))
            if small[bi]:
                reason = "SMALL_BIN"
            elif self.res.stopped:
                reason = "STOPPED"
            elif tier_n == 0:
                reason = "NO_STORE_FOR_RDC"
            elif with_ceiling and ceil_pot == 0:
                _, _, any_pot = self._best(bi, start_rem, all_stores=True)
                reason = "NO_STORE_FOR_RDC" if any_pot > 0 else "NO_DEMAND_KEY"
            elif self.capped_flag[bi]:
                reason = "STORE_CAPS"
            elif with_ceiling and ceil_c >= tmin - _EPS:
                reason = "REQ_TAKEN"
            else:
                reason = "BELOW_THRESHOLD"
            self.res.unaligned.append({
                "bin_i": bi, "reason": reason,
                "best_store_i": best_s, "best_cont": round(best_c, 4) if best_s is not None else None,
                "ceiling_store_i": ceil_s, "ceiling_cont": round(ceil_c, 4) if ceil_s is not None else None,
                "last_threshold": tmin})
        req_mj_total = int(p.req_mj0.sum())
        consumed_mj = int(req_mj_total - self.rem[PHASE_CAT].sum())
        cross = sum(1 for a in self.res.aligned if p.st_rdc[a.store_i] != p.bins[a.bin_i].rdc)
        by_reason: Dict[str, int] = {}
        for u in self.res.unaligned:
            by_reason[u["reason"]] = by_reason.get(u["reason"], 0) + 1
        self.res.totals = {
            "bins_total": p.B, "bins_aligned": len(self.res.aligned), "bins_unaligned": len(self.res.unaligned),
            "qty_total": int(p.tot.sum()), "qty_aligned": self.aligned_qty, "qty_excess": self.excess_qty,
            "excess_pct": round(self.excess_qty * 100.0 / self.aligned_qty, 2) if self.aligned_qty else 0.0,
            "aligned_pct": round(len(self.res.aligned) * 100.0 / p.B, 2) if p.B else 0.0,
            "req_total": req_mj_total, "req_consumed": consumed_mj,
            "req_fill_pct": round(consumed_mj * 100.0 / req_mj_total, 2) if req_mj_total else 0.0,
            "stores_total": p.S, "stores_served": int((self.st_bins > 0).sum()),
            "cross_rdc_bins": cross, "by_reason": by_reason,
            "avg_cont_pct": round(sum(a.cont * p.bins[a.bin_i].tot for a in self.res.aligned) / self.aligned_qty, 2)
                            if self.aligned_qty else 0.0,
            "stopped": self.res.stopped, "log_rows": len(self.res.log), "log_capped": self.res.log_capped}


def allocate(prep: Prepared, settings: Dict[str, Any], warehouse_rule: str, control: Optional[Control] = None,
             progress: Optional[Callable[[Dict[str, Any]], None]] = None, with_ceiling: bool = True,
             log_mode: Optional[str] = None) -> Result:
    """Run one allocation over a prepared pack. Raises Cancelled on cancel."""
    if warehouse_rule not in ("SAME", "HOME_FIRST", "ANY"):
        raise ValueError("warehouse_rule must be SAME, HOME_FIRST or ANY")
    return _Run(prep, settings, warehouse_rule, control, progress, log_mode).run(with_ceiling)


def simulate(prep: Prepared, settings: Dict[str, Any], warehouse_rule: str,
             levels: Sequence[float] = (95, 90, 85, 80, 75, 70, 65, 60, 55, 50)) -> List[Dict[str, Any]]:
    """Threshold sweep: one FIXED run per threshold, in memory, log off."""
    out = []
    for t in levels:
        st = dict(settings, THRESHOLD_PATTERN="FIXED", THRESHOLD_START=float(t), THRESHOLD_MIN=min(float(t), float(settings["THRESHOLD_MIN"])))
        r = allocate(prep, st, warehouse_rule, with_ceiling=False, log_mode="OFF")
        tt = r.totals
        out.append({"threshold": float(t), "bins_aligned": tt["bins_aligned"], "aligned_pct": tt["aligned_pct"],
                    "qty_aligned": tt["qty_aligned"], "excess_pct": tt["excess_pct"], "stores_served": tt["stores_served"],
                    "cross_rdc_bins": tt["cross_rdc_bins"], "req_fill_pct": tt["req_fill_pct"], "seconds": r.seconds})
    return out


def ceiling(prep: Prepared, settings: Dict[str, Any], warehouse_rule: str,
            levels: Sequence[float] = (95, 90, 85, 80, 75, 70, 65, 60, 55, 50)) -> Dict[str, Any]:
    """Best case per bin before any competition (PK_CEILING): how many bins
    could find a store at each threshold if each had every requirement to itself."""
    run = _Run(prep, settings, warehouse_rule, None, None, "OFF")
    best = np.array([run._best(bi)[1] for bi in range(prep.B)], dtype=np.float64)
    return {"bins": prep.B, "levels": [{"threshold": float(t), "bins": int((best >= t - _EPS).sum()),
                                         "pct": round(float((best >= t - _EPS).mean()) * 100, 2) if prep.B else 0.0}
                                        for t in levels]}


# ── output rows ─────────────────────────────────────────────────────────────
def serve_positions(res: Result) -> Dict[int, int]:
    """store index → 1-based position in the order the run actually used (STORE_SEQ)."""
    return {int(s): i for i, s in enumerate(res.store_order, 1)}


def aligned_rows(prep: Prepared, res: Result, strategy: str) -> List[Dict[str, Any]]:
    """One row per aligned bin × article, with the blueprint's per-row fields.
    Within a key, the consumed requirement is spread over the key's article rows
    in ART order; the rest of each row is its excess."""
    out = []
    names = {PHASE_SIZE: prep.ksz_names, PHASE_CAT: prep.kmj_names}
    served = serve_positions(res)
    for a in res.aligned:
        b = prep.bins[a.bin_i]
        st = prep.stores[a.store_i]
        pos = {int(k): j for j, k in enumerate(a.key_idx)}
        left = {int(k): int(c) for k, c in zip(a.key_idx, a.key_cons)}
        for r in b.rows:
            k = (prep.ksz if a.phase == PHASE_SIZE else prep.kmj)[key_sz(r.maj_cat, r.sz) if a.phase == PHASE_SIZE else key_mj(r.maj_cat)]
            j = pos[k]
            q = int(round(r.qty or 0))
            cons = min(q, left[k])
            left[k] -= cons
            out.append({
                "BIN": b.code, "ART": r.art, "ALIGN_SEQ": a.seq, "BIN_RDC": b.rdc, "MAJ_CAT": r.maj_cat, "SZ": r.sz,
                "ALLOC_KEY": names[a.phase][k], "ST_CD": st.st_cd, "ST_NM": st.st_nm, "ST_RDC": st.rdc,
                "STORE_SEQ": served.get(a.store_i, st.seq), "CROSS_RDC": int(st.rdc != b.rdc), "QTY": q, "BIN_QTY_AFTER_ALIGNMENT": 0,
                "REQ_ORIGINAL": int(a.key_req0[j]), "REV_REQ": int(a.key_rev[j]),
                "MIN_BIN_QTY_OR_REV_QTY": int(min(a.key_q[j], a.key_rev[j])), "REQ_CONSUMED": cons, "EXCESS": q - cons,
                "REQ_AFTER": int(a.key_rev[j] - a.key_cons[j]), "TOTAL_QTY_BIN_WISE": b.tot,
                "TOTAL_MIN_BIN_REV_QTY_BIN_WISE": a.pot, "CONT_PERCENT": round(a.cont, 4),
                "THRESHOLD_USED": a.threshold, "PHASE": a.phase, "PASS_NO": a.pass_no, "STRATEGY_USED": strategy})
    return out


def unaligned_rows(prep: Prepared, res: Result) -> List[Dict[str, Any]]:
    out = []
    for u in res.unaligned:
        b = prep.bins[u["bin_i"]]
        st = lambda i: prep.stores[i].st_cd if i is not None else None  # noqa: E731
        out.append({"BIN": b.code, "BIN_RDC": b.rdc, "QTY": b.tot, "ROWS_N": len(b.rows), "KEYS_N": len(b.mj_idx),
                    "REASON": u["reason"], "BEST_ST_CD": st(u["best_store_i"]), "BEST_CONT_PCT": u["best_cont"],
                    "CEILING_ST_CD": st(u["ceiling_store_i"]), "CEILING_CONT_PCT": u["ceiling_cont"],
                    "LAST_THRESHOLD": u["last_threshold"]})
    return out


def log_rows(prep: Prepared, res: Result) -> List[Dict[str, Any]]:
    return [{"LOG_SEQ": i, "PHASE": ph, "PASS_NO": pn, "THRESHOLD": t, "BIN": prep.bins[bi].code,
             "ST_CD": prep.stores[s].st_cd, "RANK_NO": rk, "POTENTIAL_QTY": pot, "TOTAL_BIN_QTY": tot,
             "CONT_PCT": round(c, 4), "IS_ELIGIBLE": int(e), "IS_CHOSEN": int(ch)}
            for i, (ph, pn, t, bi, s, rk, pot, tot, c, e, ch) in enumerate(res.log, 1)]


# ── balance checks (G9-style), on the in-memory result ─────────────────────
def checks(prep: Prepared, res: Result, rows: List[Dict[str, Any]], settings: Dict[str, Any],
           warehouse_rule: str) -> List[Dict[str, Any]]:
    """[{key, name, ok, examples}] — the BB_* balance checks."""
    out = []

    def add(key, name, bad):
        out.append({"key": key, "name": name, "ok": not bad, "examples": bad[:20]})

    # BB_WHOLE: every aligned bin goes to one store, every unit of it
    per_bin: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        e = per_bin.setdefault(r["BIN"], {"stores": set(), "qty": 0})
        e["stores"].add(r["ST_CD"])
        e["qty"] += r["QTY"]
    bad = []
    for a in res.aligned:
        b = prep.bins[a.bin_i]
        e = per_bin.get(b.code, {"stores": set(), "qty": 0})
        if len(e["stores"]) != 1 or e["qty"] != b.tot:
            bad.append({"K": b.code, "GOT": f"{len(e['stores'])} store(s), {e['qty']} units", "LIMIT_": f"1 store, {b.tot} units"})
    add("BB_WHOLE", "No bin split: each aligned bin goes whole to one store", bad)

    # BB_RECON: aligned + unaligned = the pack's bins, bin by bin and unit by unit
    seen = [a.bin_i for a in res.aligned] + [u["bin_i"] for u in res.unaligned]
    bad = []
    if sorted(seen) != list(range(prep.B)):
        bad.append({"K": "bins", "GOT": len(seen), "LIMIT_": prep.B})
    q_seen = sum(prep.bins[i].tot for i in seen)
    if q_seen != int(prep.tot.sum()):
        bad.append({"K": "units", "GOT": q_seen, "LIMIT_": int(prep.tot.sum())})
    add("BB_RECON", "Aligned + unaligned bins = the pack, unit for unit", bad)

    # BB_THRESHOLD
    bad = [{"K": prep.bins[a.bin_i].code, "GOT": round(a.cont, 2), "LIMIT_": a.threshold}
           for a in res.aligned if a.cont < a.threshold - 1e-6]
    add("BB_THRESHOLD", "Every aligned bin meets the threshold of its pass", bad)

    # BB_REQ: consumption never above the starting requirement, at both levels
    bad = []
    for ph, req0 in ((PHASE_CAT, prep.req_mj0), (PHASE_SIZE, prep.req_sz0)):
        # requirement credited per store × key, summed from the rows of this phase
        names = prep.ksz_names if ph == PHASE_SIZE else prep.kmj_names
        cons = np.zeros_like(req0)
        for r in rows:
            if r["PHASE"] != ph:
                continue
            k = (prep.ksz if ph == PHASE_SIZE else prep.kmj)[r["ALLOC_KEY"]]
            cons[prep.st_index[r["ST_CD"]], k] += r["REQ_CONSUMED"]
        over = np.argwhere(cons > req0)
        for s, k in over[:20]:
            bad.append({"K": f"{prep.stores[s].st_cd} · {names[k]}", "GOT": int(cons[s, k]), "LIMIT_": int(req0[s, k])})
    add("BB_REQ", "No store × key receives more requirement credit than it had", bad)

    # BB_EXCESS
    bad = [{"K": f"{r['BIN']} · {r['ART']}", "GOT": r["EXCESS"], "LIMIT_": r["QTY"] - r["REQ_CONSUMED"]}
           for r in rows if r["EXCESS"] < 0 or r["EXCESS"] != r["QTY"] - r["REQ_CONSUMED"]]
    add("BB_EXCESS", "Excess = units sent − requirement consumed, never negative", bad)

    # BB_RDC
    bad = []
    if warehouse_rule == "SAME":
        bad = [{"K": prep.bins[a.bin_i].code, "GOT": prep.stores[a.store_i].rdc, "LIMIT_": prep.bins[a.bin_i].rdc}
               for a in res.aligned if prep.stores[a.store_i].rdc != prep.bins[a.bin_i].rdc]
    add("BB_RDC", "The warehouse rule is respected", bad)

    # BB_GUARDS
    bad = []
    nb: Dict[int, int] = {}
    recv: Dict[int, int] = {}
    exc: Dict[int, int] = {}
    for a in res.aligned:
        b = prep.bins[a.bin_i]
        nb[a.store_i] = nb.get(a.store_i, 0) + 1
        recv[a.store_i] = recv.get(a.store_i, 0) + b.tot
        exc[a.store_i] = exc.get(a.store_i, 0) + b.tot - int(a.key_cons.sum())
    mb, mx = int(settings["MAX_BINS_PER_STORE"]), float(settings["MAX_STORE_EXCESS_PCT"])
    for s_i, n in nb.items():
        if mb > 0 and n > mb:
            bad.append({"K": prep.stores[s_i].st_cd, "GOT": f"{n} bins", "LIMIT_": f"{mb} bins"})
        if mx > 0 and recv[s_i] and exc[s_i] * 100.0 / recv[s_i] > mx + 1e-6:
            bad.append({"K": prep.stores[s_i].st_cd, "GOT": f"{exc[s_i] * 100.0 / recv[s_i]:.1f}% excess", "LIMIT_": f"{mx:g}%"})
    add("BB_GUARDS", "Bins-per-store and store-excess caps are respected", bad)
    return out
