"""
Option slot counter — option slot plan, Phase 3 (feature/mix-lines-rng).

READ ONLY towards allocation: it counts, it never changes a quantity, an order or a
flag the engine reads. It runs only when the Listing page's "Slot counter" setting is
On (default Off = today, nothing below runs and no table is touched).

A wall = one store × MAJ_CAT. Its plan = MJ_OPT_CNT (Grid Builder: DISP_Q × CONT ÷ ACS_D)
slots; one slot (hook) = one display place for one design. The counter fills each wall in
this fixed order (the blueprint's five steps):

    1  MIX   (listing)        MIX slots = ROUND(MIX line pieces ÷ (ACS_D × MIX_F)), per MIX line
    2  L     (listing)        L and RL take the displays their store pieces fill (min 1, max I_ROD)
       RL+   (after RL)       a refill that completes another display adds a slot
    3  TBC   (after TBC)      reached display → RL with its slots; below → its pieces go into MIX,
                              MIX counted again (never fewer slots than before)
    4  TBL   (after TBL)      reached display → NL, round by round in sending order (ALLOC_SEQ):
                              every design its first slot before any its second
    5  NO_SLOT                reached display, no slot left → NO_SLOT, SLOT_OVER 1 (store places it)
    END                       TBL sent below display → MIX, last MIX count; free slots → OPEN with
                              why: NO_NEED / NEED_USED / NO_STOCK / NOTHING_SENT

Allocation keeps its own order (RL → TBC → TBL, round by round, ALLOC_SEQ inside a round), so a
replay of the finished run in that order gives the step numbers the run had at each step.

Rules (settings, all on the Listing page):
    display        = stock_threshold_pct × ACS_D (0.6 → 7.2 of 12); ACS_D 0/NULL → default_acs_d
    slots a design = displays its pieces fill: whole ACS_D each, a part from display; ≥ 1, ≤ I_ROD
                     (live_rule 'irod' → live designs take I_ROD slots, the old reading)
    ½ slot         = half_from > 0 (recommended 0.4): a TBC / TBL below display with at least
                     half_from × ACS_D pieces shares one slot with the next such design (two
                     halves = one slot, an odd half alone); default 0 = off
    plan basis     = 'category' (MJ_OPT_CNT only). 'grids' adds the grid values (Primary always,
                     Secondary where the MAJ_CAT's Grid Hierarchy flag is 1): a sent design needs
                     room in the wall and in every counted grid value it belongs to; a value with
                     a CONT share > 0 has at least 1 slot (3.3, grid_value_plan); a value with no
                     share keeps plan 0 and is skipped (plan_zero 'skip') or full ('full');
                     option_growth lifts each grid plan by the sec-cap growth matrix band.
A wall with no plan (MJ_OPT_CNT 0 / NULL) is not counted (tags = OPT_STATUS, no slot lines).

Example (blueprint, HN42 YBW_PYJAMA, 1-Dec): plan 12, ACS_D 12, MIX_F 1.2 → MIX 28 ÷ 14.4 = 2
slots; L 6 (A_MIX 55 pcs I_ROD 2 → 2, four designs 1 each); TBC ECRU 2 + 10 sent → RL slot 9,
three top-ups below display add 6 pcs → 34 ÷ 14.4 = 2 (no change); TBL 1131104032 11 + 12 →
NL slots 10–11; slot 12 OPEN, NEED_USED (33 sent for a need of 32).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

PLAN_BASES = ("category", "grids")
LIVE_RULES = ("fill", "irod")
PLAN_ZERO = ("skip", "full")
OPEN_WHY = ("NO_NEED", "NEED_USED", "NO_STOCK", "NOTHING_SENT")

# Grid groups (Grid Builder). Primary counts always (as asked); Secondary only where the
# MAJ_CAT's Grid Hierarchy flag is 1. MIX lines only carry the range grids.
PRIMARY_GRIDS = ("MERGE_RNG_SEG",)
SECONDARY_GRIDS = ("RNG_SEG", "FIT", "M_YARN_02", "WEAVE_2", "FAB", "CLR", "M_VND_CD")
MIX_GRIDS = ("MERGE_RNG_SEG", "RNG_SEG")


@dataclass
class Settings:
    display_pct: float = 0.6
    default_acs: float = 18.0
    mix_f: float = 1.2
    half_from: float = 0.0
    live_rule: str = "fill"
    plan_basis: str = "category"
    plan_zero: str = "skip"
    option_growth: bool = False


@dataclass
class Design:
    """One option (GEN_ART × CLR) of a wall, or one MIX line (gen_art 0)."""
    gen_art: Any
    clr: str
    opt_type: str
    stk: float = 0.0
    sent: float = 0.0
    i_rod: int = 1
    seq: Optional[float] = None           # ALLOC_SEQ (sending order); None = not sent
    opt_status: Optional[str] = None
    bag: str = ""                         # MIX bag key (RNG_SEG with MAJ + RNG, '' with MAJ only)
    grids: Dict[str, Any] = field(default_factory=dict)   # grid → value (grids basis)
    fill: bool = False                    # sent by the open-slot fill (slot_fill.py, need used up)
    # results
    tag: Optional[str] = None
    step: Optional[str] = None
    hooks: int = 0
    first: Optional[int] = None
    last: Optional[int] = None
    over: int = 0
    half: int = 0
    block_grid: Optional[str] = None
    note: Optional[str] = None


@dataclass
class Wall:
    werks: str
    maj_cat: str
    plan: Optional[float]
    acs: Optional[float]
    need: float = 0.0
    grid_plan: Dict[Tuple[str, Any], float] = field(default_factory=dict)  # (grid, value) → plan
    counted_grids: Tuple[str, ...] = ()


def acs_of(acs: Optional[float], s: Settings) -> float:
    try:
        a = float(acs)
    except (TypeError, ValueError):
        a = 0.0
    return a if a > 0 else float(s.default_acs)


def round_half_up(x: float) -> int:
    """SQL ROUND(x, 0) for x ≥ 0 (half away from zero), not Python's banker's rounding."""
    return int(math.floor(x + 0.5 + 1e-9))


def displays(pcs: float, acs: float, i_rod: Any, s: Settings) -> int:
    """Slots a design's pieces fill: whole ACS_D each, a part counts from display;
    at least 1 once on display, at most I_ROD (I_ROD 0/NULL = 1). 0 below display."""
    pcs = max(float(pcs or 0), 0.0)
    g = s.display_pct * acs
    if pcs + 1e-9 < g:
        return 0
    try:
        cap = max(int(float(i_rod or 1)), 1)
    except (TypeError, ValueError):
        cap = 1
    full = int(math.floor(pcs / acs + 1e-9))
    rem = pcs - full * acs
    n = full + (1 if rem + 1e-9 >= g and rem > 1e-9 else 0)
    return max(1, min(n, cap))


def grid_value_plan(plan: Any, cont: Any) -> float:
    """A grid value's slots (decision 3.3, user 2026-12-07: "in case of cont% > 0 then at
    least consider as one opt"): a value with a CONT share > 0 gets at least 1 slot, even
    when its plan rounds to 0 (COF_BRWN 4 % × 144 ÷ 12 = 0.48 → 1). Only a value with
    no share (CONT 0 / blank) keeps plan 0, and plan_zero (skip / full) applies to it."""
    try:
        p = float(plan)
        p = 0.0 if math.isnan(p) else p
    except (TypeError, ValueError):
        p = 0.0
    try:
        c = float(cont)
        c = 0.0 if math.isnan(c) else c
    except (TypeError, ValueError):
        c = 0.0
    return max(p, 1.0) if c > 0 else p


def is_half(pcs: float, acs: float, s: Settings) -> bool:
    if not s.half_from or s.half_from <= 0:
        return False
    p = max(float(pcs or 0), 0.0)
    return s.half_from * acs - 1e-9 <= p < s.display_pct * acs - 1e-9


def mix_slots(bags: Dict[str, float], acs: float, mix_f: float) -> int:
    unit = acs * (mix_f if mix_f and mix_f > 0 else 1.0)
    return sum(round_half_up(max(p, 0.0) / unit) for p in bags.values())


def _sort_seq(d: Design):
    return (d.seq is None, d.seq if d.seq is not None else 0, str(d.gen_art), str(d.clr))


class _Board:
    """The slots of one wall as they are handed out."""

    def __init__(self, wall: Wall, s: Settings):
        self.wall, self.s = wall, s
        self.plan = int(round_half_up(float(wall.plan or 0)))
        self.lines: List[Dict[str, Any]] = []
        self.n = 0                                  # slots handed out (incl. over)
        self.grid_used: Dict[Tuple[str, Any], int] = {}

    @property
    def free(self) -> int:
        return max(0, self.plan - self.n)

    # grids basis ---------------------------------------------------------
    def _grid_keys(self, d: Design, mix: bool = False) -> List[Tuple[str, Any]]:
        if self.s.plan_basis != "grids":
            return []
        grids = [g for g in self.wall.counted_grids if (not mix or g in MIX_GRIDS)]
        return [(g, d.grids.get(g)) for g in grids if d.grids.get(g) not in (None, "")]

    def grid_block(self, d: Design, n: int = 1) -> Optional[str]:
        """First counted grid value without room for n more slots (None = room)."""
        for k in self._grid_keys(d):
            p = self.wall.grid_plan.get(k)
            if p is None or p <= 0:
                if self.s.plan_zero == "full":
                    return k[0]
                continue                            # plan 0 skipped
            if self.grid_used.get(k, 0) + n > p:
                return k[0]
        return None

    def take(self, d: Design, step: str, count: int, tag: str, pcs: Optional[float],
             note: Optional[str] = None, mix: bool = False, half: int = 0) -> Tuple[int, int]:
        """Hand out `count` slots to d (numbered on), return (first, last)."""
        first = None
        for i in range(count):
            self.n += 1
            if first is None:
                first = self.n
            self.lines.append({
                "SLOT_NO": self.n, "SLOT_STEP": step, "LINE_NO": i + 1, "LINE_OF": count,
                "GEN_ART_NUMBER": d.gen_art, "CLR": d.clr, "MIX_BAG": d.bag if mix else None,
                "SLOT_TAG": tag, "PCS": (pcs if i == 0 else None),
                "SLOT_OVER": 1 if self.n > self.plan else 0, "SLOT_HALF": half,
                "SLOT_NOTE": note if i == 0 else None, "_d": None if mix else d,
            })
            for k in self._grid_keys(d, mix=mix):
                self.grid_used[k] = self.grid_used.get(k, 0) + 1
        return first, self.n

    def line_no_slot(self, d: Design, step: str, pcs: float, note: str):
        self.lines.append({
            "SLOT_NO": None, "SLOT_STEP": step, "LINE_NO": 1, "LINE_OF": 1,
            "GEN_ART_NUMBER": d.gen_art, "CLR": d.clr, "MIX_BAG": None, "SLOT_TAG": "NO_SLOT",
            "PCS": pcs, "SLOT_OVER": 1, "SLOT_HALF": d.half, "SLOT_NOTE": note, "_d": None,
        })


def count_wall(wall: Wall, designs: List[Design], s: Settings, *,
               after_alloc: bool = True) -> Dict[str, Any]:
    """Count one wall. `designs` holds the wall's options AND its MIX rows (opt_type 'MIX';
    bag = their range segment with MAJ + RNG, '' with MAJ only, the option with Each). after_alloc=False stops after step 2 (the
    listing-time count: sent pieces are not known yet).

    Returns {"wall": {...MJ_SLOT_* figures}, "designs": designs (tag fields filled),
             "lines": [slot lines]}."""
    acs = acs_of(wall.acs, s)
    b = _Board(wall, s)
    out: Dict[str, Any] = {"MJ_SLOT_PLAN": b.plan if wall.plan else None}
    mix_unit = acs * (s.mix_f if s.mix_f and s.mix_f > 0 else 1.0)

    # every MIX row is a bag item: the MIX line(s) of MAJ only / MAJ + RNG (GEN_ART 0), or each
    # MIX option on its own with Each (the caller gives each its own bag)
    mix_lines = [d for d in designs if d.opt_type == "MIX"]
    opts = [d for d in designs if d not in mix_lines]
    for d in mix_lines:
        d.tag, d.step = "MIX", "1 MIX"

    # ── step 1: MIX ───────────────────────────────────────────────────────
    bags: Dict[str, float] = {}
    for d in mix_lines:
        bags[d.bag] = bags.get(d.bag, 0.0) + max(float(d.stk or 0), 0.0)
    mix_given: Dict[str, int] = {}

    def _give_mix(step: str):
        """Bring every bag's MIX slots up to its count (never down)."""
        added = 0
        for bag in sorted(bags):
            want = round_half_up(max(bags[bag], 0.0) / mix_unit)
            have = mix_given.get(bag, 0)
            if want > have:
                line = next((m for m in mix_lines if m.bag == bag), None) or Design(0, "MIX", "MIX", bag=bag)
                f, l = b.take(line, step, want - have, "MIX", bags[bag] if have == 0 else None,
                              note=(f"MIX {bags[bag]:g} pcs ÷ {mix_unit:g}" if have == 0 else f"MIX now {bags[bag]:g} pcs"),
                              mix=True)
                line.first = line.first or f
                line.last = l
                line.hooks = (line.hooks or 0) + want - have
                mix_given[bag] = want
                added += want - have
        return added

    out["MJ_SLOT_MIX1"] = _give_mix("1 MIX")

    # ── step 2: L (L and RL take the displays their store pieces fill) ─────
    live = sorted([d for d in opts if d.opt_type in ("L", "RL")], key=lambda d: (str(d.gen_art), str(d.clr)))
    l_slots = 0
    for d in live:
        n = (max(int(float(d.i_rod or 1)), 1) if s.live_rule == "irod"
             else max(displays(d.stk, acs, d.i_rod, s), 1))
        d.first, d.last = b.take(d, "2 L", n, "L", d.stk)
        d.hooks, d.step = n, "2 L"
        d.over = 1 if d.last > b.plan else 0
        l_slots += n
    out["MJ_SLOT_L"] = l_slots
    out["MJ_SLOT_ROOM1"] = b.free

    if not after_alloc:
        out.update(MJ_SLOT_USED=b.n, MJ_SLOT_OVER=max(0, b.n - b.plan) if wall.plan else 0)
        for d in live:
            d.tag = d.opt_type
        return {"wall": out, "designs": designs, "lines": _final_lines(b.lines)}

    # ── step 2b: RL refill that completes another display ─────────────────
    rlx = 0
    for d in live:
        if d.opt_type != "RL" or float(d.sent or 0) <= 0 or s.live_rule == "irod":
            continue
        n2 = displays(float(d.stk or 0) + float(d.sent or 0), acs, d.i_rod, s)
        if n2 > d.hooks:
            _, d.last = b.take(d, "2 RL", n2 - d.hooks, "RL", None, note="refill completes another display")
            rlx += n2 - d.hooks
            d.hooks = n2
            d.over = 1 if d.last > b.plan else d.over
    out["MJ_SLOT_RLX"] = rlx

    # ── step 3: TBC ───────────────────────────────────────────────────────
    tbc_slots, half_open, half_slots = 0, None, 0
    for d in sorted([d for d in opts if d.opt_type == "TBC"], key=_sort_seq):
        p = max(float(d.stk or 0), 0.0) + max(float(d.sent or 0), 0.0)
        n = displays(p, acs, d.i_rod, s)
        if n > 0:
            d.first, d.last = b.take(d, "3 TBC", n, "RL", p, note=f"{d.stk:g} + {d.sent:g} sent")
            d.hooks, d.step, d.tag = n, "3 TBC", "RL"
            d.over = 1 if d.last > b.plan else 0
            tbc_slots += n
        elif is_half(p, acs, s):
            d.half, d.step, d.tag, d.hooks = 1, "3 TBC", "RL", 1
            if half_open is not None:
                d.first = d.last = half_open.first
                half_open = None
            else:
                d.first, d.last = b.take(d, "3 TBC", 1, "RL", p, note="½ slot", half=1)
                d.over = 1 if d.last > b.plan else 0
                half_open = d
                tbc_slots += 1
                half_slots += 1
        else:
            d.tag, d.step = "MIX", "3 TBC"
            bags[d.bag] = bags.get(d.bag, 0.0) + p
    out["MJ_SLOT_TBC"] = tbc_slots
    out["MJ_SLOT_MIX2"] = _give_mix("3 MIX")
    out["MJ_SLOT_ROOM2"] = b.free

    # ── steps 4–5: TBL as NL, round by round in sending order; NO_SLOT ─────
    tbl = sorted([d for d in opts if d.opt_type == "TBL" and float(d.sent or 0) > 0], key=_sort_seq)
    want: Dict[int, int] = {}
    halves: List[Design] = []
    below: List[Design] = []
    for d in tbl:
        p = max(float(d.stk or 0), 0.0) + float(d.sent or 0)
        n = displays(p, acs, d.i_rod, s)
        if n > 0:
            want[id(d)] = n
        elif is_half(p, acs, s):
            halves.append(d)
        else:
            below.append(d)
    nl, no_slot, fill_n = 0, 0, 0
    max_round = max(want.values(), default=0)
    half_open = None
    for r in range(1, max_round + 1):
        for d in tbl:
            n = want.get(id(d), 0)
            if n < r:
                continue
            p = max(float(d.stk or 0), 0.0) + float(d.sent or 0)
            if r > 1 and d.tag == "NO_SLOT":
                continue
            blocked = b.grid_block(d) if b.free > 0 else None
            if b.free > 0 and not blocked:
                note = (f"round {r}: {d.sent:g} sent" if r == 1 else f"round {r}: another display")
                if d.fill and r == 1:
                    note = f"slot fill: {d.sent:g} sent into an open slot (need used up)"
                    fill_n += 1
                f, l = b.take(d, "4 TBL", 1, "NL", p if r == 1 else None, note=note)
                d.first = d.first or f
                d.last = l
                d.hooks += 1
                d.tag, d.step = "NL", "4 TBL"
                nl += 1
            elif r == 1:
                d.tag, d.step, d.over = "NO_SLOT", "5 NO_SLOT", 1
                d.block_grid = blocked
                d.note = ("no slot in " + blocked) if blocked else "no free slot; the store places it"
                b.line_no_slot(d, "5 NO_SLOT", p, d.note)
                no_slot += 1
            else:
                d.over = 1
                d.note = f"display {r} has no slot"
    for d in halves:                                # ½ slot TBL after the full ones
        p = float(d.sent or 0) + max(float(d.stk or 0), 0.0)
        d.half, d.hooks = 1, 1
        if half_open is not None:
            d.first = d.last = half_open.first
            d.tag, d.step = "NL", "4 TBL"
            half_open = None
            continue
        blocked = b.grid_block(d) if b.free > 0 else None
        if b.free > 0 and not blocked:
            d.first, d.last = b.take(d, "4 TBL", 1, "NL", p, note="½ slot", half=1)
            d.tag, d.step = "NL", "4 TBL"
            half_open = d
            half_slots += 1
            nl += 1
        else:
            d.tag, d.step, d.over, d.hooks = "NO_SLOT", "5 NO_SLOT", 1, 0
            d.block_grid = blocked
            d.note = "½ slot: no free slot"
            b.line_no_slot(d, "5 NO_SLOT", p, d.note)
            no_slot += 1
    out["MJ_SLOT_NL"] = nl
    out["MJ_SLOT_FILL"] = fill_n                   # of the NL: slots the open-slot fill filled
    out["MJ_SLOT_NOSLOT"] = no_slot
    out["MJ_SLOT_HALF"] = half_slots

    # ── END: TBL sent below display → MIX; last MIX count; OPEN with why ──
    for d in below:
        d.tag, d.step = "MIX", "END"
        bags[d.bag] = bags.get(d.bag, 0.0) + max(float(d.stk or 0), 0.0) + float(d.sent or 0)
    out["MJ_SLOT_MIX3"] = _give_mix("END MIX")
    out["MJ_SLOT_MIX"] = sum(mix_given.values())
    out["MJ_MIX_STK"] = round(sum(bags.values()), 3)
    out["MJ_SLOT_USED"] = b.n
    out["MJ_SLOT_OVER"] = max(0, b.n - b.plan) if wall.plan else 0
    open_n = b.free if wall.plan else 0
    sent_total = sum(float(d.sent or 0) for d in opts)
    need = max(float(wall.need or 0), 0.0)
    why = None
    if open_n > 0:
        if need <= 0:
            why = "NO_NEED"
        elif sent_total + 1e-9 >= need:
            why = "NEED_USED"
        elif sent_total <= 0:
            why = "NOTHING_SENT"
        else:
            why = "NO_STOCK"
        for _ in range(open_n):
            b.n += 1
            b.lines.append({"SLOT_NO": b.n, "SLOT_STEP": "END", "LINE_NO": 1, "LINE_OF": 1,
                            "GEN_ART_NUMBER": None, "CLR": None, "MIX_BAG": None, "SLOT_TAG": "OPEN",
                            "PCS": None, "SLOT_OVER": 0, "SLOT_HALF": 0, "SLOT_NOTE": why, "_d": None})
    out["MJ_SLOT_OPEN"] = open_n
    out["MJ_SLOT_OPEN_WHY"] = why
    out["MJ_SLOT_NEED"] = need
    out["MJ_SLOT_SENT"] = sent_total

    # final tag per design: OPT_STATUS, except NO_SLOT and ½ slot designs
    for d in opts:
        if d.tag in ("NO_SLOT",) or d.half:
            continue
        if d.opt_status:
            d.tag = d.opt_status
        elif d.tag is None:
            d.tag = ("UNQ" if d.opt_type == "TBL" else ("WRL" if d.opt_type == "RL" and not d.sent else d.opt_type))
            d.step = d.step or ("4 TBL" if d.opt_type == "TBL" else None)
    return {"wall": out, "designs": designs, "lines": _final_lines(b.lines)}


def _final_lines(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A design's slot lines carry its final tag (L / RL / WRL / NL …)."""
    for ln in lines:
        d = ln.pop("_d", None)
        if d is not None and d.tag:
            ln["SLOT_TAG"] = d.tag
    return lines
