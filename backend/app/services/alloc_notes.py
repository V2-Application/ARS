"""
alloc_notes.py

Plain-language outcome of every allocation line, written for people who do
not read engine codes (user, 2026-11-12: "layman remarks, no technical
comments"; spec = artifact "Alloc Status & Reason Codes" v3,
https://claude.ai/artifact/1tJ5v2CGrzjcGL5yJbrzyr).

Four new columns on the size line (ARS_ALLOC_WORKING) and on the article line
(ARS_LISTING_WORKING):

  ALLOC_RESULT  Sent in full / Sent in part / Not sent / Not needed /
                Not in this run
  ALLOC_WHY     one label from REASONS, e.g. "Category almost full"
  ALLOC_NOTE    one or two sentences with the numbers that explain it
  ALLOC_STEPS   today's ALLOC_REMARKS read out in plain words, one numbered
                line per step (listed articles and size lines only)

and the engine's own codes are put right:

  size    ALLOC_REASON  SHIPPED_FULL / SHIPPED_PARTIAL / BLOCKED_<code> -- the
                        per-size classifier the May-2026 refactor left as a
                        stub (rule_engine_new._classify_alloc_reason)
  article ALLOC_REASON  the most important reason (order below), instead of
                        the BLOCKED_NO_POOL_MSA catch-all Stage D wrote on
                        every unsent option (11 Nov run: 697,863 of 1,967,993
                        named another reason in their own remark)
  article ALLOC_STATUS  ALLOCATED only when the store got what it needs now
                        (OPT_REQ) and no size it needed went empty; Stage D
                        said ALLOCATED as soon as every size got something

ALLOC_REMARKS and SKIP_REASON are never changed: reports parse them
(msa_option_status, msa_alloc_why, rdc_split_report, alloc_skip_reason).
Nothing here changes a quantity.

Everything above `write_alloc_notes` is pure (no database), so tests run it on
real rows: tests/test_alloc_notes.py.
"""
from __future__ import annotations

import re
import time
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from loguru import logger

# ─────────────────────────────────────────────────────────────────────────────
# Results and reasons
# ─────────────────────────────────────────────────────────────────────────────
RESULT_FULL = "Sent in full"
RESULT_PART = "Sent in part"
RESULT_NOT = "Not sent"
RESULT_NONEED = "Not needed"
RESULT_OUT = "Not in this run"

# why -> (priority, label). When several reasons apply, the lowest number is
# the one the note shows: a rule that stops the whole article is the real
# story even if a size was also sold out; "warehouse ran out" beats "already
# has enough", because one wanted size that went empty explains the article.
REASONS: Dict[str, Tuple[int, str]] = {
    "PLAN_MISSING":         (1,  "No plan for this store"),
    "DETAIL_MISSING":       (1,  "Article detail missing"),
    "PRIMARY_CAP":          (2,  "Plan limit reached"),
    "SEC_CAP":              (3,  "Plan limit reached for a type"),
    "BUDGET_USED":          (4,  "Category budget used up"),
    "NEW_TOO_BIG":          (4,  "New article too big for what is left"),
    "NO_ROOM_NEW":          (5,  "No room to start a new article"),
    "CLOSE_TO_TARGET":      (6,  "Category close to target"),
    "TOO_FEW_SIZES":        (7,  "Too few sizes available"),
    "CATEGORY_ALMOST_FULL": (8,  "Category almost full"),
    "NO_ROOM_PLAN":         (8,  "No room in category or price range plan"),
    "CATEGORY_NEED_MET":    (8,  "Category need already met"),
    "RECHECK_STOP":         (8,  "Stopped on a recheck"),
    "HALF_PACK":            (9,  "Need smaller than half a pack"),
    "PACK_ROUNDED":         (9,  "Rounded to whole packs"),
    "WAREHOUSE_SPLIT":      (10, "Store's warehouse short"),
    "WAREHOUSE_RAN_OUT":    (10, "Warehouse ran out"),
    "SIZES_NOT_IN_WH":      (10, "Some sizes not in warehouse"),
    "NOT_DRAWN":            (11, "Stock was there but not sent"),
    "NO_REASON":            (11, "No reason found"),
    "ALREADY_ENOUGH":       (12, "Store already has enough"),
    "SIZE_NOT_IN_PLAN":     (12, "Size not in store's size plan"),
    "SMALL_SIZE_COVERED":   (12, "Small size already covered"),
    "SHARE_ROUNDED":        (12, "Size share rounded"),
    "SENT_FULL":            (99, "Sent in full"),
    "SET_ASIDE":            (99, "Set aside in warehouse"),
}
NO_NEED = frozenset({"ALREADY_ENOUGH", "SIZE_NOT_IN_PLAN", "SMALL_SIZE_COVERED"})
# Size lines that got all the engine planned for them (with nothing, or with
# their rounded share): they never explain why the article is short.
SATISFIED = NO_NEED | {"SHARE_ROUNDED"}
# Reasons that stop the whole article (the same words fit every size).
ARTICLE_WIDE = frozenset({
    "PLAN_MISSING", "DETAIL_MISSING", "PRIMARY_CAP", "SEC_CAP", "BUDGET_USED",
    "NEW_TOO_BIG", "NO_ROOM_NEW", "CLOSE_TO_TARGET", "TOO_FEW_SIZES",
    "CATEGORY_ALMOST_FULL", "NO_ROOM_PLAN", "CATEGORY_NEED_MET", "RECHECK_STOP",
})

# "Not in this run" (listing gates, LISTED_FLAG = 0), most important first.
# (pattern on LISTED_REASON, ELIG_REASON value, label, phrase); {cat} = MAJ_CAT.
LISTING_GATES: Tuple[Tuple[str, str, str, str], ...] = (
    ("R01_LISTING", "NOT_LISTED", "Not listed for this store",
     "this article is not listed for this store"),
    ("R04_MSA_POS", "NO_STOCK", "No stock in warehouse",
     "the warehouse has no stock of this article"),
    ("R05_REQ_POS", "NO_DEMAND", "Store does not need it",
     "the store's stock already covers what it needs"),
    ("", "NO_DISPLAY", "No display space set",
     "the store has no display space set for {cat}"),
    ("R02_NOT_MIX", "", "Broken stock, nothing to send",
     "the store's stock of it is broken and nothing can be sent to fill it"),
    ("R06_PRI_100", "", "No room in category or price range plan",
     "the store's {cat} plan (category or price range) has no room"),
    ("R09_HEADROOM", "", "Category close to target",
     "{cat} at this store is already close to target"),
    ("R07_", "TBL_SIZE_LT_60", "Too few sizes available",
     "too few of its sizes are in the warehouse"),
)

# Engine code -> why. First match wins (SKIP_REASON may hold two codes).
_CODE_MAP: Tuple[Tuple[re.Pattern, str], ...] = tuple(
    (re.compile(p), w) for p, w in (
        (r"SEC_CAP_GRID_NULL", "DETAIL_MISSING"),
        (r"SEC_CAP_MBQ_ZERO|SEC_CAP_NULL", "PLAN_MISSING"),
        (r"^PRIMARY_CAP", "PRIMARY_CAP"),
        (r"^SEC_CAP_PRE", "SEC_CAP"),
        (r"^MBQ_CAP_TBL", "NEW_TOO_BIG"),
        (r"^MBQ_CAP", "BUDGET_USED"),
        (r"^TBL_MJ_REQ_", "NO_ROOM_NEW"),
        (r"MJ_REQ_(GATE|POST_WINNER|CAP)", "CATEGORY_NEED_MET"),
        (r"^R09_HEADROOM", "CLOSE_TO_TARGET"),
        (r"^R07_|TBL_SIZE_LT_60", "TOO_FEW_SIZES"),
        (r"^SKIP_STORE_BROKEN", "CATEGORY_ALMOST_FULL"),
        (r"^SKIP_PRI_BROKEN|^R06_PRI", "NO_ROOM_PLAN"),
        (r"^SKIP_MJ_EXHAUSTED", "CATEGORY_NEED_MET"),
        (r"^SKIP_MSA_EXHAUSTED", "WAREHOUSE_RAN_OUT"),
        (r"^REVALIDATION_SKIP|^CROSS_SKIP", "RECHECK_STOP"),
        (r"^PAK_SZ_(GATE|BELOW_HALF)", "HALF_PACK"),
        (r"^RDC_(SINGLE_SHORT|SPLIT_CAPPED|HOLD_SHORT)", "WAREHOUSE_SPLIT"),
        (r"^NO_POOL_MSA|^POOL_EMPTY", "WAREHOUSE_RAN_OUT"),
        (r"^SZ_NOT_DRAWN", "NOT_DRAWN"),
        (r"^ALREADY_STOCKED|^NO_REQ", "ALREADY_ENOUGH"),
        (r"^SZ_NOT_IN_PLAN", "SIZE_NOT_IN_PLAN"),
        (r"^SZ_SHARE_ROUNDED", "SMALL_SIZE_COVERED"),
    ))

# ─────────────────────────────────────────────────────────────────────────────
# Reading ALLOC_REMARKS
# ─────────────────────────────────────────────────────────────────────────────
# One piece per match, left to right. SECCAP first: the sec-cap / primary-cap
# text replaces the whole remark and runs to its end. SEC_CAP_OVERSHOOT before
# the generic CODE: its reason= part holds brackets of its own.
_PIECE_RE = re.compile(
    r"(?P<SECCAP>SKIPPED by (?:sec-cap|primary-cap).*$)"
    r"|(?P<UPL>B\[(?:RL|TBC|TBL)\.UPLIFT\.rk[\d?]+\][^;|]*;?)"
    r"|(?P<FIL>B\[TBL\.SLOT_FILL\.rk[\d?]+\][^;|]*;?)"
    r"|(?P<B>B\[(?:RL|TBC|TBL)\.r\d+\.rk[\d?]+\][^;|]*;?)"
    r"|(?P<SUM>ship=[\d.]+; hold=[\d.]+; sizes=\d+/\d+; seq=\d+)"
    r"|(?P<SECOVER>SEC_CAP_OVERSHOOT\(.*?would_have_blocked=\w+\))"
    r"|(?P<CODE>[A-Z][A-Z0-9_]{3,}\([^)]*\))"
    r"|(?P<BARE>\b(?:R07_SIZE_RATIO_LIVE|R07_VAR_RATIO_TBL)\b)"
    r"|(?P<LIVE>LIVE_POOL=[\d.]+)"
    r"|(?P<BAR>\|)",
    re.S)
_B_RE = re.compile(
    r"B\[(?P<ot>RL|TBC|TBL)\.r(?P<r>\d+)\.rk(?P<rk>[\d?]+)\]\s*"
    r"(?:ship|sh)=(?P<ship>\d+)\s+(?:hold|hld)=(?P<hold>\d+)"
    r"(?:\s+from_hold=(?P<fh>\d+))?"
    r"(?:\s+(?:msa|pool)=(?P<a>-?\d+)->(?P<b>-?\d+))?"
    r"(?:\s+partial\(need=(?P<need>\d+),pool=(?P<pool>\d+)\))?")
_SUM_RE = re.compile(r"ship=([\d.]+); hold=([\d.]+); sizes=(\d+)/(\d+); seq=(\d+)")
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_SEC = {
    "kind": re.compile(r"SKIPPED by (sec-cap|primary-cap)( hard-block)?"),
    "grid": re.compile(r"grid=([^ |]+)"),
    "full": re.compile(r"grain already at stock (-?\d+) which meets/exceeds ceiling (-?\d+)"
                       r"(?: \(= MBQ_ORIG (-?\d+) x (-?\d+)%\))?"),
    "over": re.compile(r"stock (-?\d+) \+ already_shipped_this_run (-?\d+) \+ this_OPT (-?\d+)"
                       r" = (-?\d+) would exceed ceiling (-?\d+)"),
    "nocfg": re.compile(r"MBQ_ORIG IS NULL"),
    "reasons": re.compile(r"reasons=([^ |]+)"),
    "grain": re.compile(r"grain=\(([^)]*)\)"),
}


class Piece:
    """One step of a remark: kind B / SUM / SECCAP / CODE / BAR / LIVE / BARE."""
    __slots__ = ("kind", "code", "args", "text")

    def __init__(self, kind: str, code: str, args: Dict[str, Any], text: str):
        self.kind, self.code, self.args, self.text = kind, code, args, text

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Piece({self.kind}, {self.code}, {self.args})"


def _num(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None if v != v else float(v)  # NaN -> None
    m = _NUM_RE.search(str(v))
    return float(m.group(0)) if m else None


def _code_args(inner: str) -> Dict[str, Any]:
    """'need=24,cap_rem=3' / 'complete-mode:need=24' / 'OPT_REQ=21, MSA_FNL_Q=2500'."""
    out: Dict[str, Any] = {}
    for part in re.split(r",\s*", inner):
        if "=" not in part:
            if part.strip():
                out.setdefault("_", []).append(part.strip())
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if ":" in k:
            mode, k = k.split(":", 1)
            out["mode"] = mode.strip()
        out[k.strip()] = v.strip()
    return out


def parse_remark(remark: Optional[str]) -> Tuple[Piece, ...]:
    """ALLOC_REMARKS -> Pieces in the order the engine wrote them. Cached: the
    same remark repeats across the sizes of an article and across stores.
    The Pieces are shared -- never change one in place."""
    return _parse_cached(str(remark or ""))


@lru_cache(maxsize=200_000)
def _parse_cached(s: str) -> Tuple[Piece, ...]:
    out: List[Piece] = []
    for m in _PIECE_RE.finditer(s):
        kind, t = m.lastgroup, m.group(0)
        if kind == "UPL":            # size uplift's booking on the listing row
            m2 = re.search(r"(?:ship|sh)=(\d+)", t)
            out.append(Piece("CODE", "SIZE_UPLIFT", {"qty": m2.group(1) if m2 else None}, t))
            continue
        if kind == "FIL":            # open-slot fill's booking on the listing row
            m2 = re.search(r"(?:ship|sh)=(\d+)", t)
            out.append(Piece("CODE", "SLOT_FILL", {"qty": m2.group(1) if m2 else None}, t))
            continue
        if kind == "B":
            b = _B_RE.match(t)
            if not b:
                continue
            out.append(Piece("B", "B", {k: v for k, v in b.groupdict().items() if v is not None}, t))
        elif kind == "SUM":
            g = _SUM_RE.match(t).groups()
            out.append(Piece("SUM", "SUM", {"ship": float(g[0]), "hold": float(g[1]),
                                            "filled": int(g[2]), "sizes": int(g[3]),
                                            "seq": int(g[4])}, t))
        elif kind == "SECCAP":
            out.append(Piece("SECCAP", _seccap_code(t), _seccap_args(t), t))
        elif kind in ("CODE", "SECOVER"):
            i = t.index("(")
            out.append(Piece("CODE", t[:i], _code_args(t[i + 1:t.rindex(")")]), t))
        elif kind == "BARE":
            out.append(Piece("CODE", t, {}, t))
        elif kind == "LIVE":
            out.append(Piece("LIVE", "LIVE_POOL", {"n": _num(t)}, t))
        elif kind == "BAR":
            out.append(Piece("BAR", "|", {}, t))
    return tuple(out)


def _seccap_args(t: str) -> Dict[str, Any]:
    a: Dict[str, Any] = {}
    k = _SEC["kind"].search(t)
    a["primary"] = bool(k and k.group(1) == "primary-cap")
    a["hard"] = bool(k and k.group(2))
    g = _SEC["grid"].search(t)
    a["grid"] = g.group(1) if g else ""
    m = _SEC["full"].search(t)
    if m:
        a.update(stk=float(m.group(1)), ceiling=float(m.group(2)), form="full")
    m = _SEC["over"].search(t)
    if m:
        a.update(stk=float(m.group(1)), before=float(m.group(2)), this=float(m.group(3)),
                 total=float(m.group(4)), ceiling=float(m.group(5)), form="over")
    if _SEC["nocfg"].search(t):
        a["form"] = "nocfg"
    m = _SEC["reasons"].search(t)
    if m:
        a["reasons"] = m.group(1)
        a["form"] = "hard"
    m = _SEC["grain"].search(t)
    if m:
        a["value"] = m.group(1).split(",")[-1].strip()
    return a


def _seccap_code(t: str) -> str:
    a = _seccap_args(t)
    if a.get("reasons"):
        return a["reasons"].split(",")[0].split("[")[0]
    return ("PRIMARY_CAP_PRE_" if a.get("primary") else "SEC_CAP_PRE_") + (a.get("grid") or "")


def why_of_code(code: Optional[str]) -> Optional[str]:
    c = str(code or "").strip()
    if not c or c.startswith(("MBQ_CAP_OVERSHOOT", "MBQ_CAP_SCALE", "SEC_CAP_OVERSHOOT",
                              "SEC_CAP_MATRIX_GAP", "GATE_ZEROED")):
        return None             # notes about something that was allowed, not stops
    for rx, w in _CODE_MAP:
        if rx.search(c):
            return w
    return None


_STOP_CODES = re.compile(r"(SKIP_(?:MSA_EXHAUSTED|MJ_EXHAUSTED|PRI_BROKEN|STORE_BROKEN))")


def why_of_skip(skip: Optional[str]) -> Tuple[Optional[str], str]:
    """SKIP_REASON -> (why, engine code). It can be a code ('NO_POOL_MSA',
    'SEC_CAP_PRE_MJ_FIT(cap=130%)', 'SEC_CAP_GRID_NULL[..],SEC_CAP_MBQ_ZERO[..]')
    or a copy of the article remark (' B[RL.r1.rk1] …; SKIP_MSA_EXHAUSTED(rem=0.0);'),
    whose last stop is the one that counted."""
    s = str(skip or "").strip()
    if not s:
        return None, ""
    if "B[" in s or ";" in s:
        stops = _STOP_CODES.findall(s)
        if stops:
            return why_of_code(stops[-1]), stops[-1]
        codes = [p.code for p in parse_remark(s) if p.kind in ("CODE", "SECCAP")]
        for c in reversed(codes):
            w = why_of_code(c)
            if w:
                return w, c
        return None, ""
    code = re.split(r"[(\[,]", s, maxsplit=1)[0].strip()
    return why_of_code(s), code


# ─────────────────────────────────────────────────────────────────────────────
# Words
# ─────────────────────────────────────────────────────────────────────────────
def n(v: Any) -> str:
    """12 -> '12', 2500 -> '2,500', 2.5 -> '2.5'."""
    f = _num(v)
    if f is None:
        return "?"
    if abs(f - round(f)) < 1e-9:
        return f"{int(round(f)):,}"
    return f"{f:,.1f}"


def pcs(v: Any) -> str:
    f = _num(v)
    return f"{n(v)} pc" if f is not None and abs(f) == 1 else f"{n(v)} pcs"


def more_pcs(v: Any) -> str:
    f = _num(v)
    return f"{n(v)} more pc" if f is not None and abs(f) == 1 else f"{n(v)} more pcs"


def _ordinal(v: Any) -> str:
    try:
        i = int(float(v))
    except (TypeError, ValueError):
        return "?"
    suf = "th" if 10 <= i % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(i % 10, "th")
    return f"{i:,}{suf}"


def _sizes_words(sizes: Sequence[str]) -> str:
    ss = [str(s) for s in sizes if str(s).strip()]
    if not ss:
        return ""
    if len(ss) > 6:
        return "sizes " + ", ".join(ss[:6]) + f" and {len(ss) - 6} more"
    return ("size " if len(ss) == 1 else "sizes ") + ", ".join(ss)


def _pct(v: Any) -> str:
    s = str(v or "").strip()
    return s if s.endswith("%") else f"{n(v)}%"


def grid_words(grid: Optional[str]) -> str:
    """Grid name -> what people call that plan."""
    u = str(grid or "").upper()
    if u in ("", "MJ"):
        return "category"
    for key, words in (("RNG", "price range"), ("YARN", "yarn type"), ("FIT", "fit"),
                       ("FAB", "fabric"), ("MVGR", "product group"), ("CLR", "colour"),
                       ("COLO", "colour"), ("SLV", "sleeve"), ("NECK", "neck")):
        if key in u:
            return words
    return (u[3:] if u.startswith("MJ_") else u).replace("_", " ").lower()


_OT_WORDS = {"RL": "running article", "TBC": "running low", "TBL": "new to the store"}


def _half_display(ctx: Dict[str, Any]) -> Optional[float]:
    a = _num(ctx.get("ACS_D"))
    return SKIP_FACTOR * a if a and a > 0 else None


# The MAJ_CAT checks skip below SKIP_FACTOR x the base (= rule_engine_new.
# ACS_SKIP_FACTOR). Base = half a display (ACS_D) on the run setting
# mj_need_basis DISPLAY (the default), the article's own need on OPT_NEED.
SKIP_FACTOR = 0.5
NEED_BASIS_OPT = "OPT_NEED"


def need_basis_of(value: Any) -> str:
    """'OPT_NEED' when the run checked the MAJ_CAT need on the article's need,
    else 'DISPLAY' (also for older runs, which have no setting)."""
    v = str(value or "").strip().upper().replace(" ", "_")   # = rule_engine_new.mj_need_basis_of
    return NEED_BASIS_OPT if v in ("OPT_NEED", "OPT", "NEED", "OPTION_NEED") else "DISPLAY"


def _share_of(factor: Any) -> str:
    """0.5 -> 'half', 0.6 -> '60%', 1 -> 'all'."""
    f = _num(factor)
    if f is None or abs(f - 0.5) < 1e-9:
        return "half"
    if abs(f - 1.0) < 1e-9:
        return "all"
    return f"{n(round(f * 100))}%"


def _sec_phrase(a: Dict[str, Any], cat: str) -> str:
    gw = grid_words(a.get("grid"))
    where = f"the store's {cat}" if gw == "category" else f"{cat} in this {gw}"
    form = a.get("form")
    if form == "hard":
        r = str(a.get("reasons") or "")
        if "GRID_NULL" in r:
            return (f"the article has no {gw} in the product master, so the store's "
                    f"plan for it cannot be checked")
        val = a.get("value")
        return (f"the store has no plan quantity for {cat}"
                + (f" in {gw} {val}" if val and gw != "category" else ""))
    if form == "nocfg":
        return f"no plan limit is set for {where} at this store, so nothing can be sent"
    if form == "full":
        return (f"the store already has {pcs(a.get('stk'))} of {where}, "
                f"at or above the limit of {n(a.get('ceiling'))}")
    if form == "over":
        return (f"{where} would reach {pcs(a.get('total'))} at this store "
                f"({n(a.get('stk'))} in store, {n(a.get('before'))} sent earlier in this run, "
                f"{n(a.get('this'))} for this article), above the limit of {n(a.get('ceiling'))}")
    return f"a plan limit for {where} is reached"


def piece_phrase(p: Piece, ctx: Dict[str, Any]) -> str:
    """What a stop / check piece means, as a lower-case clause (no full stop)."""
    a, c = p.args, p.code
    cat = ctx.get("MAJ_CAT") or "this category"
    szw = ctx.get("_sz_words") or "this size"
    if p.kind == "SECCAP":
        return _sec_phrase(a, cat)
    if c == "SKIP_MSA_EXHAUSTED":
        return "the warehouse had none of this article left"
    if c == "SKIP_MJ_EXHAUSTED":
        return f"earlier articles in this run already filled the store's need for {cat}"
    if c == "SKIP_STORE_BROKEN":
        room = a.get("mj_rem", a.get("req_rem"))
        need = _num(a.get("need"))
        if need is not None:        # mj_need_basis OPT_NEED: half of the article's own need
            return (f"{cat} at this store is almost full: only {pcs(room)} of room left, "
                    f"and at least {n(SKIP_FACTOR * need)} (half of the {pcs(need)} this "
                    f"article still needs) is needed before more is sent")
        half = _half_display(ctx)
        return (f"{cat} at this store is almost full: only {pcs(room)} of room left"
                + (f", and at least {n(half)} (half a display) is needed before more is sent"
                   if half else ", less than half a display"))
    if c == "SKIP_PRI_BROKEN":
        pri = _num(a.get("pri", a.get("pri_ct")))
        half = _half_display(ctx)
        h = f" ({pcs(half)})" if half else ""
        if need_basis_of(ctx.get("_need_basis")) == NEED_BASIS_OPT:
            # OPT_NEED: the category plan is checked on half of the article's
            # need, the price-range plan still on half a display.
            room = (f"room (the category plan for half of what this article needs, "
                    f"the price-range plan for half a display{h})")
            if not pri:
                return f"none of the store's {cat} plans has enough {room}"
            return (f"only {n(pri)}% of the store's {cat} plans have enough {room}; "
                    f"all of them must")
        if not pri:
            return (f"none of the store's {cat} plans (category, price range) has room "
                    f"for half a display{h}")
        return (f"only {n(pri)}% of the store's {cat} plans (category, price range) have room "
                f"for half a display{h}; all of them must")
    if c in ("REVALIDATION_SKIP",) or c.startswith("CROSS_SKIP"):
        return "it was stopped when the store's plan was rechecked between rounds"
    if c == "POOL_EMPTY":
        had = _num(a.get("FNL_Q"))
        if not had:
            return f"the warehouse had no stock of {szw}"
        return f"no stock of {szw} was left in the warehouse (it had {n(had)}, all already taken)"
    if c in ("PAK_SZ_GATE", "PAK_SZ_BELOW_HALF"):
        need = a.get("req", a.get("ship"))
        return f"the need of {pcs(need)} is less than half a pack of {n(a.get('pak'))}"
    if c == "R07_SIZE_CONT_LIVE":
        instock = ctx.get("_instock")
        lead = (f"only {_sizes_words(instock)} {'is' if len(instock) == 1 else 'are'} in the "
                f"warehouse, {_pct(a.get('share'))} of this store's size range"
                if instock else
                f"the sizes left in the warehouse make {_pct(a.get('share'))} of this store's "
                f"size range")
        out = f"{lead}; at least {_pct(a.get('thr'))} is needed"
        ran = [x for x in str(a.get("ran_out") or "").split("|") if x]
        never = [x for x in str(a.get("never_in_wh") or "").split("|") if x]
        if ran:
            out += f". Sold out in this run: {_sizes_words(ran)}"
        if never:
            out += f". Never in the warehouse: {_sizes_words(never)}"
        return out
    if c in ("R07_SIZE_RATIO_LIVE", "R07_VAR_RATIO_TBL"):
        swp = str(a.get("sizes_with_pool") or "")
        if "/" in swp:
            have, tot = swp.split("/", 1)
            return f"only {n(have)} of {n(tot)} sizes are in the warehouse; a fuller size set is needed"
        return "too few of its sizes are in the warehouse"
    if c.endswith("MJ_REQ_GATE_FAIL") or c.endswith("MJ_REQ_POST_WINNER"):
        left = _num(a.get("allowance", a.get("cap_rem")))
        thr = a.get("threshold")
        if left is not None and left <= 0:
            return f"the store's need for {cat} was already used up by earlier articles in this run"
        if left is None:
            return f"the store's need for {cat} is too small for this article"
        share = _share_of(a.get("factor"))
        need = _num(a.get("need"))
        if need is not None:        # mj_need_basis OPT_NEED: share of the article's own need
            base = (f"half of the {pcs(need)} this article needs" if share == "half"
                    else f"{share} of the {pcs(need)} this article needs")
        else:
            base = ("half a display of this article" if share == "half"
                    else f"{share} of a display of this article")
        return (f"the store needs only {more_pcs(left)} of {cat}; at least {n(thr)} "
                f"({base}) is needed")
    if c == "OPT_MJ_REQ_GATE_SKIP":
        half = _num(a.get("opt_mbq"))
        return (f"the store needs only {more_pcs(a.get('req_rem'))} of {cat}"
                + (f"; at least {n(half / 2)} (half a display of this article) is needed"
                   if half else ""))
    if c == "MBQ_CAP_TBL":
        return (f"this new article needs {pcs(a.get('intended'))}, but the store needs only "
                f"{more_pcs(a.get('mj_req_rem'))} of {cat}")
    if c.startswith("MBQ_CAP_HIT") or c.startswith("MBQ_CAP_PARTIAL"):
        return f"the store's {cat} budget was used up"
    if c.startswith("MBQ_CAP_") and c not in ("MBQ_CAP_OVERSHOOT", "MBQ_CAP_SCALE"):
        if a.get("mode") == "pre-check" or _num(a.get("cap_rem")) == 0:
            return f"the store's {cat} budget was already used up (it needed {n(a.get('need'))})"
        return (f"it needs {pcs(a.get('need'))}, but the store's {cat} budget has only "
                f"{n(a.get('cap_rem'))} left")
    if c == "MBQ_CAP_SCALE":
        return f"cut to fit the store's {cat} budget: {n(a.get('cap'))} of {n(a.get('need'))}"
    if c.startswith("RDC_"):
        alloc = a.get("alloc")
        if c == "RDC_HOLD_SHORT":
            return f"only {n(a.get('held'))} of {n(alloc)} could be set aside in the store's warehouse"
        if c == "RDC_SINGLE_SHORT":
            return f"only {n(a.get('shipped'))} of {n(alloc)} could be picked from the store's own warehouse"
        return f"only {n(a.get('shipped'))} of {n(alloc)} could be picked from the warehouses it may use"
    if c == "SZ_NOT_IN_PLAN":
        return f"{szw} is not in this store's size plan"
    if c in ("PAK_SZ_ROUND", "PAK_SZ_SHIP") and a.get("from") is not None:
        return (f"it goes in whole packs of {n(a.get('pak'))}, so {n(a.get('from'))} "
                f"was rounded down to {n(a.get('to'))}")
    return ""


def why_phrase(why: str, ctx: Dict[str, Any], piece: Optional[Piece] = None) -> str:
    """A why as a clause, from its piece when there is one, else from the row."""
    if piece is not None:
        t = piece_phrase(piece, ctx)
        if t:
            return t
    cat = ctx.get("MAJ_CAT") or "this category"
    szw = ctx.get("_sz_words") or "this size"
    if why == "WAREHOUSE_RAN_OUT":
        return f"the warehouse had no stock of {szw} left"
    if why == "ALREADY_ENOUGH":
        stk = _num(ctx.get("SZ_STK"))
        if stk is not None and ctx.get("_size_line"):
            return f"the store already has {pcs(stk)} of {szw}, which covers what it needs"
        return "the store's stock already covers what it needs"
    if why == "SIZE_NOT_IN_PLAN":
        return f"{szw} is not in this store's size plan"
    if why == "SMALL_SIZE_COVERED":
        cont = _num(ctx.get("CONT"))
        share = f" ({n(round(cont * 100))}%)" if cont else ""
        return (f"{szw} is a small part of this article{share}, and the store's "
                f"{pcs(ctx.get('SZ_STK'))} already cover it")
    if why == "NOT_DRAWN":
        return (f"the warehouse still had {pcs(ctx.get('FNL_Q_REM'))} and no rule explains it; "
                f"flagged for the ARS team")
    if why == "HALF_PACK":
        return f"the need is less than half a pack of {n(ctx.get('PAK_SZ'))}"
    if why == "NO_REASON":
        return "no rule explains it; flagged for the ARS team"
    if why == "SHARE_ROUNDED":
        return (f"{szw}'s share of this article's displays comes to {pcs(ctx.get('_band'))} "
                f"after the store's stock, and that much was sent")
    if why == "SIZES_NOT_IN_WH":
        if ctx.get("_got_any"):
            return "the warehouse has none of its other sizes"
        return "the sizes the store still needs are not in the warehouse"
    if why == "CATEGORY_NEED_MET":
        return f"earlier articles in this run already filled the store's need for {cat}"
    if why == "TOO_FEW_SIZES":
        return "too few of its sizes are in the warehouse"
    if why == "WAREHOUSE_SPLIT":
        return "the store's warehouse did not have enough of it"
    if why in ("PRIMARY_CAP", "SEC_CAP"):
        return f"a plan limit for {cat} at this store is reached"
    if why in ("PLAN_MISSING", "DETAIL_MISSING"):
        return f"the store has no plan for {cat} that covers this article"
    if why == "BUDGET_USED":
        return f"the store's {cat} budget was used up"
    if why == "NO_ROOM_NEW":
        return f"the store's need for {cat} was too small to start a new article"
    if why == "NO_ROOM_PLAN":
        return f"the store's {cat} plan (category or price range) has no room"
    if why == "CATEGORY_ALMOST_FULL":
        return f"{cat} at this store is almost full"
    if why == "RECHECK_STOP":
        return "it was stopped when the store's plan was rechecked between rounds"
    return REASONS.get(why, (0, why))[1].lower()


# Several sizes with the same size-level reason.
_PLURAL = {
    "WAREHOUSE_RAN_OUT": "the warehouse had no more of them",
    "WAREHOUSE_SPLIT": "the store's warehouse did not have enough of them",
    "HALF_PACK": "each needed less than half a pack",
    "NOT_DRAWN": "stock was there but was not sent; flagged for the ARS team",
    "NO_REASON": "no rule explains it; flagged for the ARS team",
}


# ─────────────────────────────────────────────────────────────────────────────
# Size line
# ─────────────────────────────────────────────────────────────────────────────
def _f(row: Dict[str, Any], k: str, default: float = 0.0) -> float:
    v = _num(row.get(k))
    return default if v is None else v


def size_target_gap(row: Dict[str, Any]) -> float:
    """Pieces planned for the size over all rounds, minus store stock -- the
    figure the finalise compares with (alloc_skip_reason.LISTING_TARGET_GAP_SQL)."""
    irod = _f(row, "I_ROD", 1.0) or 1.0
    if str(row.get("OPT_TYPE") or "") == "TBL":
        plan = _f(row, "SZ_MBQ_WH") + (irod - 1) * _f(row, "SZ_MBQ")
    else:
        plan = irod * _f(row, "SZ_MBQ")
    return max(plan - _f(row, "SZ_STK"), 0.0)


def size_band_gap(row: Dict[str, Any]) -> Optional[float]:
    """What the band itself asks for the size over I_ROD rounds: its share of
    the article's displays, ROUND(I_ROD x OPT_MBQ x CONT), never below SZ_MBQ,
    minus store stock (alloc_skip_reason.BAND_TARGET_GAP_SQL). None when the
    row has no OPT_MBQ / CONT to work it out."""
    mbq, cont = _num(row.get("OPT_MBQ")), _num(row.get("CONT"))
    if mbq is None or cont is None:
        return None
    irod = _f(row, "I_ROD", 1.0) or 1.0
    share = float(int(irod * mbq * cont + 0.5))
    return max(max(share, _f(row, "SZ_MBQ")) - _f(row, "SZ_STK"), 0.0)


def _evidence_why(pieces: Sequence[Piece]) -> Tuple[Optional[str], Optional[Piece]]:
    """Why a size got less (or nothing), read from its own remark."""
    for p in reversed(pieces):
        c = p.code
        if p.kind == "SECCAP" or c.startswith("RDC_") or c in (
                "POOL_EMPTY", "TBL_MJ_REQ_GATE_FAIL", "OPT_MJ_REQ_GATE_SKIP", "MBQ_CAP_TBL",
                "PAK_SZ_GATE", "R07_SIZE_CONT_LIVE", "R07_SIZE_RATIO_LIVE", "SZ_NOT_IN_PLAN") \
                or (c.startswith("MBQ_CAP_") and c not in ("MBQ_CAP_OVERSHOOT", "MBQ_CAP_SCALE")):
            w = why_of_code(c) if p.kind != "SECCAP" else why_of_code(p.code)
            if c == "OPT_MJ_REQ_GATE_SKIP":
                w = "NO_ROOM_NEW" if p.args.get("opt_type") == "TBL" else "CATEGORY_NEED_MET"
            if w:
                return w, p
        if c == "MBQ_CAP_SCALE":
            return "BUDGET_USED", p
        if c in ("PAK_SZ_ROUND",):
            short = str(p.args.get("short") or "")
            if short.startswith("pool"):
                return "WAREHOUSE_RAN_OUT", p
            if short.startswith("cap"):
                return "BUDGET_USED", p
            if not short and (_num(p.args.get("to")) or 0) < (_num(p.args.get("from")) or 0):
                return "PACK_ROUNDED", p
        if c == "PAK_SZ_SHIP" and p.args.get("_") and any(
                x in ("loose", "short") for x in p.args["_"]):
            return "WAREHOUSE_RAN_OUT", p
        if c == "PAK_SZ_SHIP" and (_num(p.args.get("to")) or 0) < (_num(p.args.get("from")) or 0):
            return "PACK_ROUNDED", p
        if p.kind == "B" and p.args.get("need") is not None:
            return "WAREHOUSE_RAN_OUT", p
    return None, None


def _piece_for(why: str, pieces: List[Piece]) -> Optional[Piece]:
    for p in reversed(pieces):
        if p.kind == "SECCAP" and why in ("PRIMARY_CAP", "SEC_CAP", "PLAN_MISSING", "DETAIL_MISSING"):
            return p
        if p.kind == "CODE" and why_of_code(p.code) == why:
            return p
        if p.kind == "CODE" and p.code == "OPT_MJ_REQ_GATE_SKIP" and why in ("NO_ROOM_NEW", "CATEGORY_NEED_MET"):
            return p
    return None


def classify_size(row: Dict[str, Any], single: bool = False) -> Dict[str, Any]:
    """Result / why / note / steps / ALLOC_REASON for one size row."""
    ship, hold = _f(row, "SHIP_QTY"), _f(row, "HOLD_QTY")
    got = ship + hold
    sz = str(row.get("SZ") or "").strip()
    ctx = dict(row)
    ctx["_size_line"] = True
    ctx["_sz_words"] = "this article" if single or not sz else f"size {sz}"
    pieces = parse_remark(row.get("ALLOC_REMARKS"))
    skip_why, skip_code = why_of_skip(row.get("SKIP_REASON"))
    status = str(row.get("ALLOC_STATUS") or "").upper()
    target = size_target_gap(row)

    piece: Optional[Piece] = None
    code = skip_code
    if got > 0 and (status == "ALLOCATED" or (not status and got >= target)):
        result, why = RESULT_FULL, ("SENT_FULL" if ship > 0 else "SET_ASIDE")
    else:
        why = skip_why
        if why:
            piece = _piece_for(why, pieces)
        else:
            why, piece = _evidence_why(pieces)
            code = piece.code if piece is not None else ""
        if not why and got > 0:
            band = size_band_gap(row)
            if band is not None and got >= band:
                why, code = "SHARE_ROUNDED", "SZ_SHARE_ROUNDED"
                ctx["_band"] = band
        if not why:
            why = "NO_REASON"
        if got > 0:
            result = RESULT_PART
        else:
            result = RESULT_NONEED if why in NO_NEED else RESULT_NOT

    # The copied article remark in SKIP_REASON carries the numbers of the stop.
    if piece is None and skip_code and str(row.get("SKIP_REASON") or "").find(skip_code + "(") >= 0:
        for p in parse_remark(row.get("SKIP_REASON")):
            if p.code == skip_code:
                piece = p
    phrase = why_phrase(why, ctx, piece)

    if result == RESULT_FULL:
        if ship > 0 and hold > 0:
            note = f"Sent {pcs(ship)} and set aside {n(hold)} in the warehouse, all {ctx['_sz_words']} needed."
        elif ship > 0:
            note = f"Sent {pcs(ship)}, all {ctx['_sz_words']} needed."
        else:
            note = (f"{pcs(hold)} set aside in the warehouse for this store; "
                    f"nothing was dispatched in this run.")
    elif result == RESULT_PART:
        irod = int(_f(row, "I_ROD", 1.0) or 1)
        over = f" planned over {irod} displays" if irod > 1 else " planned"
        note = f"Sent {n(got)} of the {pcs(target)}{over}: {phrase}."
    elif result == RESULT_NONEED:
        note = f"Not needed: {phrase}."
    else:
        note = f"Not sent: {phrase}."

    up = sum(_num(p.args.get("qty")) or 0 for p in pieces if p.code == "SIZE_UPLIFT")
    if up > 0 and result in (RESULT_FULL, RESULT_PART):
        note = note.rstrip(".") + f". {n(up)} of them from the size uplift (SIZE_UPLIFT)."
    if any(p.code == "SLOT_FILL" for p in pieces) and result in (RESULT_FULL, RESULT_PART):
        note = (note.rstrip(".") + ". Sent by the open-slot fill (SLOT_FILL): the category's need was "
                "used up, but the store still had an open display slot.")

    reason = ("SHIPPED_FULL" if result == RESULT_FULL else
              "SHIPPED_PARTIAL" if result == RESULT_PART else
              "BLOCKED_" + (code or why))
    return {
        "ALLOC_RESULT": result, "_why": why, "ALLOC_WHY": REASONS[why][1],
        "ALLOC_NOTE": _cap(note, NOTE_MAX), "ALLOC_STEPS": _cap(_size_steps(row, pieces, ctx, result), STEPS_MAX),
        "ALLOC_REASON": reason[:80], "_phrase": phrase, "_piece": piece, "_got": got,
        "_target": target,
    }


def _round_line(p: Piece, first: bool, ctx: Dict[str, Any], article: bool) -> str:
    a = p.args
    r = a.get("r", "?")
    head = f"Round {r}"
    if first and article:
        head += f" ({_OT_WORDS.get(a.get('ot'), a.get('ot', ''))}, {_ordinal(a.get('rk'))} in the store's queue)"
    ship, hold = _num(a.get("ship")) or 0, _num(a.get("hold")) or 0
    t = f"{head}: sent {pcs(ship)}" if ship or not hold else f"{head}: set aside {pcs(hold)}"
    if ship and hold:
        t += f", set aside {n(hold)}"
    if _num(a.get("fh")):
        t += f", {n(a['fh'])} of them from stock set aside earlier"
    if a.get("need") is None and article:          # one-size article: its size's shortfall
        sb = (ctx.get("_size_b") or {}).get(a.get("r"))
        if sb and sb.get("need") is not None:
            a = dict(a, need=sb["need"], pool=sb["pool"])
    if a.get("need") is not None:
        t += f"; wanted {n(a['need'])}, only {n(a['pool'])} left in the warehouse"
    if a.get("a") is not None:
        t += f". Warehouse: {n(a['a'])} before, {n(a['b'])} after"
    return t + "."


def _check_line(p: Piece, ctx: Dict[str, Any]) -> str:
    """A piece that is not a stop: rounding, allowed overshoot, end tags."""
    a, c = p.args, p.code
    cat = ctx.get("MAJ_CAT") or "this category"
    if c == "PAK_SZ_ROUND":
        t = f"Rounded to whole packs of {n(a.get('pak'))}: {n(a.get('from'))} to {n(a.get('to'))}"
        short = str(a.get("short") or "")
        if short:
            kind, _, got = short.partition("=")
            why = {"pool": "the warehouse ran short", "cap": "the category budget",
                   "ceiling": "the round's limit"}.get(kind, kind)
            t += f"; only {n(got)} went ({why})"
        return t + "."
    if c == "PAK_SZ_SHIP":
        flags = a.get("_") or []
        if "loose" in flags:
            return (f"Planned {n(a.get('want'))}, {n(a.get('act'))} went loose: the warehouse had "
                    f"less than a full pack of {n(a.get('pak'))}.")
        if "short" in flags:
            return f"Planned {n(a.get('want'))}, none went: the warehouse had none left."
        return f"Pieces to send rounded to packs of {n(a.get('pak'))}: {n(a.get('from'))} to {n(a.get('to'))}."
    if c == "PAK_SZ_HOLD":
        flags = a.get("_") or []
        if "gated" in flags:
            return (f"{pcs(a.get('want'))} to set aside is under half a pack of {n(a.get('pak'))}: "
                    f"none set aside.")
        if "loose" in flags:
            return f"Set aside {n(a.get('act'))} of {n(a.get('want'))} loose."
        return f"{pcs(a.get('want'))} set aside in the warehouse, in packs of {n(a.get('pak'))}."
    if c == "MBQ_CAP_OVERSHOOT":
        if "intended" in a:
            return (f"Allowed over the store's {cat} need: this article needed {n(a.get('intended'))}, "
                    f"the store needed {n(a.get('mj_req_rem'))} more; over by {n(a.get('overshoot'))}.")
        return (f"Allowed over the store's {cat} budget: needed {n(a.get('need'))}, "
                f"{n(a.get('cap'))} left; over by {n(a.get('overshoot'))}.")
    if c == "MBQ_CAP_SCALE":
        return f"Cut to fit the store's {cat} budget: {n(a.get('cap'))} of {n(a.get('need'))}."
    if c == "SEC_CAP_OVERSHOOT":
        gw = grid_words(a.get("grid"))
        return (f"Allowed past the {gw} limit of {n(a.get('grain_ceiling'))}: it goes over by less "
                f"than half of this article.")
    if c == "GATE_ZEROED":
        w = why_of_code(a.get("reason"))
        why = f" ({REASONS[w][1].lower()})" if w else ""
        return (f"Taken back at the end: {n(a.get('was_ship'))} sent and {n(a.get('was_hold'))} set "
                f"aside were cancelled{why}.")
    if c == "NO_POOL_MSA":
        q = _num(a.get("MSA_FNL_Q"))
        return (f"The warehouse had {pcs(q)} of this article at the start of the run."
                if q else "The warehouse had none of this article.")
    if c == "NO_REQ":
        return "The store needed nothing more of this article."
    if c == "LIVE_POOL":
        return f"Left in the warehouse at the end: {n(a.get('n'))}."
    if c == "SIZE_UPLIFT":
        # option slot plan Phase 4: extra pieces after the TBL step, in the sizes it has
        if a.get("share") is not None:
            return (f"Size uplift: {more_pcs(a.get('qty'))} sent. The sizes this article has make "
                    f"{_pct(a.get('share'))} of the store's size range, so its target was lifted to "
                    f"{_pct(a.get('to'))} ({pcs(a.get('total'))} with the store's stock), from "
                    f"warehouse stock nobody else was getting.")
        return f"Size uplift: {more_pcs(a.get('qty'))} sent in the sizes it has."
    if c == "SLOT_FILL":
        # option slot plan point 6: one display round into an open slot after the need ran out
        if a.get("open") is not None:
            return (f"Open-slot fill: {more_pcs(a.get('qty'))} sent. The category's need was used up "
                    f"({_fill_was(a.get('was'))}), but the store's wall still had {n(a.get('open'))} of "
                    f"{n(a.get('plan'))} display slots open, so this next new design in rank got one "
                    f"display ({pcs(a.get('total'))}) from warehouse stock nobody else was getting.")
        return f"Open-slot fill: {more_pcs(a.get('qty'))} sent into an open display slot."
    if c == "SEC_CAP_MATRIX_GAP" or c.startswith("HOLD_RELEASED"):
        return ""
    return ""


def _fill_was(code: Any) -> str:
    """The stop the open-slot fill went past, in words."""
    c = str(code or "")
    if c.startswith("TBL_MJ_REQ_GATE_FAIL"):
        return "less than half a design's need was left"
    if c.startswith("MBQ_CAP_TBL"):
        return "this design would have gone well past the need left"
    if c.startswith("SKIP_STORE_BROKEN") or c.startswith("SKIP_MJ_EXHAUSTED"):
        return "the store had reached its category target"
    return c or "need used up"


def _stop_line(p: Piece, ctx: Dict[str, Any], last_round: Optional[str]) -> str:
    t = piece_phrase(p, ctx)
    if not t:
        return ""
    if p.code == "POOL_EMPTY":
        head = f"After round {last_round}" if last_round else "At its turn"
        return f"{head}: {t}."
    head = f"After round {last_round}: no more sent" if last_round else "Before its turn: not sent"
    return f"{head}, because {t}."


_STOP_KINDS = re.compile(
    r"^(SKIP_|POOL_EMPTY|PAK_SZ_GATE|PAK_SZ_BELOW_HALF|R07_|TBL_MJ_REQ|OPT_MJ_REQ|MBQ_CAP_(?!OVERSHOOT|SCALE)"
    r"|RDC_|SZ_NOT_IN_PLAN|REVALIDATION|CROSS_SKIP)")


def _steps_from_pieces(pieces: List[Piece], ctx: Dict[str, Any], article: bool) -> List[str]:
    lines: List[str] = []
    last_round: Optional[str] = None
    first = True
    for p in pieces:
        if p.kind == "B":
            lines.append(_round_line(p, first, ctx, article))
            first = False
            last_round = p.args.get("r")
        elif p.kind == "SECCAP":
            lines.append(f"Before its turn: not sent, because {_sec_phrase(p.args, ctx.get('MAJ_CAT') or 'this category')}.")
        elif p.kind == "CODE" and _STOP_KINDS.match(p.code):
            t = _stop_line(p, ctx, last_round)
            if t:
                lines.append(t)
        elif p.kind in ("CODE", "LIVE"):
            t = _check_line(p, ctx)
            if t:
                lines.append(t)
    return lines


def _size_steps(row: Dict[str, Any], pieces: List[Piece], ctx: Dict[str, Any], result: str) -> str:
    lines = _steps_from_pieces(pieces, ctx, article=False)
    ship, hold = _f(row, "SHIP_QTY"), _f(row, "HOLD_QTY")
    if not lines and result in (RESULT_NOT, RESULT_NONEED):
        lines.append(f"{result}: {why_phrase(why_of_skip(row.get('SKIP_REASON'))[0] or 'NO_REASON', ctx)}.")
    total = f"Total: {pcs(ship)} sent"
    if hold:
        total += f", {n(hold)} set aside"
    lines.append(total + ".")
    return _number(lines)


def _number(lines: Iterable[str]) -> str:
    return "\n".join(f"{i}. {t}" for i, t in enumerate((x for x in lines if x), 1))


NOTE_MAX = 400
STEPS_MAX = 1500


def _cap(s: str, k: int) -> str:
    s = str(s or "")
    return s if len(s) <= k else s[: k - 3].rstrip() + "..."


# ─────────────────────────────────────────────────────────────────────────────
# Article line
# ─────────────────────────────────────────────────────────────────────────────
def classify_article(art: Dict[str, Any], sizes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Result / why / note / steps / ALLOC_REASON / ALLOC_STATUS for a listed
    article (LISTED_FLAG = 1). `sizes` = its size rows, each already through
    classify_size (keys ALLOC_RESULT, _why, _phrase, _piece, _got)."""
    pieces = parse_remark(art.get("ALLOC_REMARKS"))
    ctx = dict(art)
    single = len(sizes) == 1
    if sizes:
        ship = sum(_f(s, "SHIP_QTY") for s in sizes)
        hold = sum(_f(s, "HOLD_QTY") for s in sizes)
    else:
        ship, hold = _f(art, "ALLOC_QTY"), _f(art, "HOLD_QTY")
    got = ship + hold
    need = max(_f(art, "OPT_REQ"), 0.0)
    ctx["_got_any"] = got > 0

    # Sizes in the warehouse at the store's turn (for the size-check note).
    r07 = next((p for s in sizes for p in parse_remark(s.get("ALLOC_REMARKS"))
                if p.code == "R07_SIZE_CONT_LIVE"), None)
    if r07 is not None:
        ran = set(x for x in str(r07.args.get("ran_out") or "").split("|") if x)
        ctx["_instock"] = [str(s.get("SZ")) for s in sizes if str(s.get("SZ")) not in ran]

    # Candidates: stops on the article line, then sizes that did not get what
    # they needed. (rank, order, why, piece, size_rows)
    cands: List[Tuple[int, int, str, Optional[Piece], List[Dict[str, Any]]]] = []
    for i, p in enumerate(pieces):
        if p.kind == "SECCAP":
            w = why_of_code(p.code) or "SEC_CAP"
        elif p.kind == "CODE" and (_STOP_KINDS.match(p.code) or p.code == "GATE_ZEROED"):
            w = why_of_code(p.args.get("reason")) if p.code == "GATE_ZEROED" else why_of_code(p.code)
        else:
            continue
        if w:
            cands.append((REASONS[w][0], i, w, p, []))
    short_sizes = [s for s in sizes if s["ALLOC_RESULT"] in (RESULT_PART, RESULT_NOT)
                   and s["_why"] not in SATISFIED]
    by_why: Dict[str, List[Dict[str, Any]]] = {}
    for s in short_sizes:
        by_why.setdefault(s["_why"], []).append(s)
    for j, (w, ss) in enumerate(by_why.items()):
        cands.append((REASONS[w][0], 100 + j, w, ss[0].get("_piece"), ss))
    needy_empty = [s for s in sizes if s["ALLOC_RESULT"] == RESULT_NOT]

    hard = [c for c in cands if c[2] not in SATISFIED]
    best = min(hard, key=lambda c: (c[0], c[1])) if hard else None
    # Every size the warehouse had got what the engine planned for it.
    sizes_done = bool(sizes) and not short_sizes
    if got <= 0:
        # Not sent only when something was wanted: a size that needed stock
        # got none, or (no size lines) the store needs some now (OPT_REQ).
        if best is not None and (needy_empty or (need > 0 and not sizes)):
            result, why, src = RESULT_NOT, best[2], best
        elif need > 0 and sizes_done:
            # The store needs some, but no size it needs is in the warehouse.
            result, why, src = RESULT_NOT, "SIZES_NOT_IN_WH", None
        elif need > 0 and not sizes:
            result, why, src = RESULT_NOT, "NO_REASON", None
        else:
            src = None
            why = (min((s["_why"] for s in sizes), key=lambda w: REASONS[w][0])
                   if sizes else "ALREADY_ENOUGH")
            result = RESULT_NONEED
    elif got >= need and not needy_empty:
        result = RESULT_FULL
        why = "SENT_FULL" if ship > 0 else "SET_ASIDE"
        src = best
    else:
        result = RESULT_PART
        src = best
        why = best[2] if best else ("SIZES_NOT_IN_WH" if sizes_done else "NO_REASON")

    # The clause that explains it.
    phrase, size_list = "", []
    if src is not None:
        _, _, w, p, ss = src
        size_list = [str(s.get("SZ")) for s in ss] if not single else []
        if ss and w not in ARTICLE_WIDE:
            phrase = _PLURAL.get(w, ss[0]["_phrase"]) if len(ss) > 1 else ss[0]["_phrase"]
        else:
            phrase = why_phrase(w, ctx, p)
        # "the warehouse had only 2 left" reads better than "none left" when
        # the store took the last pieces itself.
        if p is not None and p.code == "SKIP_MSA_EXHAUSTED":
            first_b = next((q for q in pieces if q.kind == "B" and q.args.get("a") is not None), None)
            if first_b is not None and (_num(first_b.args["a"]) or 0) > 0:
                phrase = f"the warehouse had only {n(first_b.args['a'])} of this article left"
    elif why not in ("SENT_FULL", "SET_ASIDE"):
        phrase = why_phrase(why, ctx)

    if result == RESULT_FULL:
        note = (f"Sent {pcs(ship)}, all the store needs now." if ship > 0 else
                f"{pcs(hold)} set aside in the warehouse for this store; nothing was dispatched in this run.")
        if ship > 0 and hold > 0:
            note = f"Sent {pcs(ship)} and set aside {n(hold)} in the warehouse, all the store needs now."
        if src is not None and phrase:
            note += f" No more was sent: {phrase}."
    elif result == RESULT_PART:
        lead = f"Sent {n(got)} of the {pcs(need)} the store needs" if got < need else f"Sent {pcs(got)}"
        if size_list and src is not None and src[2] not in ARTICLE_WIDE:
            sw = _sizes_words(size_list)
            note = f"{lead}. {sw[:1].upper() + sw[1:]} not sent: {phrase}."
        else:
            note = f"{lead}: {phrase}."
    elif result == RESULT_NONEED:
        note = f"Not needed: {phrase}."
    else:
        note = f"Not sent: {phrase}."

    # Steps: the article line's own pieces, then one line per size.
    if single and sizes:
        ctx["_size_b"] = {p.args.get("r"): p.args for p in parse_remark(sizes[0].get("ALLOC_REMARKS"))
                          if p.kind == "B"}
    lines = _steps_from_pieces([p for p in pieces if p.code not in _END_TAGS], ctx, article=True)
    tail = _steps_from_pieces([p for p in pieces if p.code in _END_TAGS], ctx, article=True)
    if single and sizes:
        sp = [p for p in parse_remark(sizes[0].get("ALLOC_REMARKS")) if p.kind != "B"]
        last_r = next((p.args.get("r") for p in reversed(parse_remark(sizes[0].get("ALLOC_REMARKS")))
                       if p.kind == "B"), None)
        sctx = dict(ctx)
        sctx["_sz_words"] = "this article"
        for p in sp:
            t = _stop_line(p, sctx, last_r) if (p.kind == "CODE" and _STOP_KINDS.match(p.code)) else (
                f"Before its turn: not sent, because {_sec_phrase(p.args, ctx.get('MAJ_CAT') or 'this category')}."
                if p.kind == "SECCAP" else _check_line(p, sctx))
            if t and t not in lines:
                lines.append(t)
    elif sizes:
        # One line per outcome: sizes that ended the same way share a line.
        groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for s in sizes:
            key = (s["ALLOC_RESULT"], "" if s["ALLOC_RESULT"] == RESULT_FULL else s["_phrase"])
            groups.setdefault(key, []).append(s)
        for (res, ph), ss in list(groups.items())[:8]:
            sw = _sizes_words([s.get("SZ") for s in ss])
            sw = sw[:1].upper() + sw[1:]
            if res == RESULT_FULL:
                t = (f"{sw}: sent {pcs(ss[0]['_got'])}, all it needed." if len(ss) == 1 else
                     f"{sw}: sent {pcs(sum(s['_got'] for s in ss))} in all, everything they needed.")
            elif res == RESULT_PART and len(ss) == 1:
                t = f"{sw}: sent {n(ss[0]['_got'])} of {pcs(ss[0]['_target'])}; {ph}."
            elif res == RESULT_PART:
                t = f"{sw}: sent part of what they needed; {ph}."
            else:
                t = f"{sw}: {res.lower()}; {ph}."
            lines.append(t)
        if len(groups) > 8:
            lines.append(f"... and {len(groups) - 8} more groups of sizes.")
    if not [p for p in pieces if p.kind in ("B", "SECCAP")] and not sizes and phrase:
        lines.insert(0, f"Before its turn: {result.lower()}, because {phrase}.")
    lines.extend(tail)
    total = f"Total: {pcs(ship)} sent"
    if hold:
        total += f", {n(hold)} set aside"
    if sizes:
        filled = sum(1 for s in sizes if s["_got"] > 0)
        total += f"; {filled} of {len(sizes)} size{'s' if len(sizes) != 1 else ''} got stock"
    lines.append(total + ".")

    if result == RESULT_FULL:
        reason = "SHIPPED_FULL"
    elif result == RESULT_PART:
        reason = "SHIPPED_PARTIAL"
    else:
        cur = str(art.get("ALLOC_REASON") or "")
        if why in ("SEC_CAP", "PRIMARY_CAP") and (cur.startswith("SEC_CAP") or cur.startswith("PRIMARY_CAP")):
            reason = cur                                    # Stage D's own cap code
        elif result == RESULT_NONEED and need <= 0:
            reason = "BLOCKED_NO_REQ"
        else:
            code = ""
            if src is not None:
                p = src[3]
                code = (p.code if p is not None and p.kind in ("CODE", "SECCAP") else "")
                if not code and src[4]:
                    code = (src[4][0].get("ALLOC_REASON") or "").replace("BLOCKED_", "", 1)
            reason = "BLOCKED_" + (code or why)
    status = {RESULT_FULL: "ALLOCATED", RESULT_PART: "PARTIAL"}.get(result, "NOT_ALLOCATED")
    return {
        "ALLOC_RESULT": result, "ALLOC_WHY": REASONS[why][1], "_why": why,
        "ALLOC_NOTE": _cap(note, NOTE_MAX), "ALLOC_STEPS": _cap(_number(lines), STEPS_MAX),
        "ALLOC_REASON": reason[:80], "ALLOC_STATUS": status,
    }


_END_TAGS = frozenset({"NO_POOL_MSA", "NO_REQ", "LIVE_POOL"})
# Article figures a size line's words need (its stop may be the article's).
_ART_CTX = ("MAJ_CAT", "ACS_D", "MJ_REQ_REM", "OPT_REQ", "OPT_MBQ")


def classify_option(art: Dict[str, Any], sizes: Sequence[Dict[str, Any]],
                    need_basis: Optional[str] = None
                    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """An article and its size rows -> (article out, [size out]).
    need_basis = the run's mj_need_basis (DISPLAY / OPT_NEED): only the words
    of the plan check (SKIP_PRI_BROKEN) depend on it -- its remark does not say."""
    if need_basis is not None:
        art = dict(art, _need_basis=need_basis_of(need_basis))
    single = len(sizes) == 1
    s_out = []
    for s in sizes:
        row = dict(s)
        for k in _ART_CTX + ("_need_basis",):
            if row.get(k) is None and art.get(k) is not None:
                row[k] = art[k]
        o = classify_size(row, single=single)
        s_out.append(o)
    merged = []
    for s, o in zip(sizes, s_out):
        m = dict(s)
        m.update(o)
        merged.append(m)
    return classify_article(art, merged), s_out


def listing_gate_texts(listed_reason: Optional[str], elig_reason: Optional[str],
                       maj_cat: Optional[str]) -> Tuple[str, str]:
    """(why label, note) for an article left out at listing (LISTED_FLAG = 0)."""
    lr, er = str(listed_reason or ""), str(elig_reason or "")
    labels, phrases = [], []
    for pat, elig, label, phrase in LISTING_GATES:
        if (pat and pat in lr) or (elig and er == elig):
            labels.append(label)
            phrases.append(phrase.format(cat=maj_cat or "this category"))
    if not labels:
        return "Left out at listing", "Not in this run: it was left out at listing."
    return labels[0], "Not in this run: " + "; ".join(phrases[:3]) + "."


def listing_gate_sql(cat_col: str = "MAJ_CAT") -> Tuple[str, str]:
    """T-SQL (why, note) for LISTED_FLAG = 0 rows -- the same words as
    listing_gate_texts, set-based for the ~8 M rows a full run leaves out."""
    def hit(pat: str, elig: str) -> str:
        parts = []
        if pat:
            parts.append(f"ISNULL(LISTED_REASON,'') LIKE '%{pat.replace('_', '[_]')}%'")
        if elig:
            parts.append(f"ISNULL(ELIG_REASON,'') = '{elig}'")
        return "(" + " OR ".join(parts) + ")"
    why = "CASE " + " ".join(
        f"WHEN {hit(p, e)} THEN '{lab}'" for p, e, lab, _ in LISTING_GATES
    ) + " ELSE 'Left out at listing' END"

    def sql_phrase(ph: str) -> str:
        bits = ph.replace("'", "''").split("{cat}")
        return " + ".join(
            ([f"'{bits[0]}'"] if bits[0] else []) +
            [x for b in bits[1:] for x in (f"ISNULL({cat_col},'this category')", f"'{b}'" if b else None) if x]
        ) if len(bits) > 1 else f"'{bits[0]}'"
    body = "CONCAT(" + ", ".join(
        f"CASE WHEN {hit(p, e)} THEN {sql_phrase(ph)} + '; ' END" for p, e, _, ph in LISTING_GATES
    ) + ")"
    # LEN() ignores the trailing space, so LEFT(x, LEN(x) - 1) drops the last ';'.
    note = (f"CASE WHEN LEN({body}) > 0 THEN 'Not in this run: ' + LEFT({body}, LEN({body}) - 1) + '.' "
            f"ELSE 'Not in this run: it was left out at listing.' END")
    return why, note


# ─────────────────────────────────────────────────────────────────────────────
# Run step: write the columns
# ─────────────────────────────────────────────────────────────────────────────
NEW_COLS = (("ALLOC_RESULT", "VARCHAR(20)"), ("ALLOC_WHY", "VARCHAR(60)"),
            ("ALLOC_NOTE", f"VARCHAR({NOTE_MAX})"), ("ALLOC_STEPS", f"VARCHAR({STEPS_MAX})"))

_SIZE_COLS = ("WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ", "OPT_TYPE",
              "I_ROD", "SZ_MBQ", "SZ_MBQ_WH", "SZ_STK", "CONT", "PAK_SZ", "FNL_Q", "FNL_Q_REM",
              "SHIP_QTY", "HOLD_QTY", "FROM_HOLD_QTY", "ALLOC_STATUS", "SKIP_REASON", "ALLOC_REMARKS")
_ART_COLS = ("WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "OPT_TYPE", "OPT_REQ", "OPT_MBQ", "I_ROD",
             "STK_TTL", "ACS_D", "MJ_REQ_REM", "MSA_FNL_Q", "MSA_FNL_Q_REM", "ALLOC_QTY", "HOLD_QTY",
             "ALLOC_STATUS", "ALLOC_REASON", "ALLOC_REMARKS")
RULE_KEY = "ALC_PLAIN_NOTES"


def notes_enabled() -> bool:
    """Business rule ALC_PLAIN_NOTES (Settings > Business Rules); on when missing."""
    try:
        from app.services.business_rules import rule_flag
        return bool(rule_flag(RULE_KEY, True))
    except Exception:
        return True


def ensure_note_columns(conn, table: str) -> None:
    """Add the four columns when missing (idempotent). `conn` = SQLAlchemy."""
    from sqlalchemy import text as _t
    for col, typ in NEW_COLS:
        conn.execute(_t(
            f"IF COL_LENGTH('{table}', '{col}') IS NULL "
            f"ALTER TABLE [{table}] ADD [{col}] {typ} NULL"))


def _ascii(s: Any) -> Optional[str]:
    if s is None:
        return None
    return str(s).encode("ascii", "replace").decode("ascii")


def _key(v: Any) -> str:
    return "" if v is None else str(v)


def _fetch_dicts(cur, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    if params:
        cur.execute(sql, *params)
    else:
        cur.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def write_alloc_notes(engine, working_table: str = "ARS_LISTING_WORKING",
                      alloc_table: str = "ARS_ALLOC_WORKING",
                      chunk_rows: int = 150_000,
                      only_majcats: Optional[Sequence[str]] = None,
                      need_basis: Optional[str] = None) -> Dict[str, Any]:
    """Fill ALLOC_RESULT / ALLOC_WHY / ALLOC_NOTE / ALLOC_STEPS on the size
    lines and the listed article lines, and put ALLOC_REASON (both) and the
    article ALLOC_STATUS right. Articles left out at listing get theirs in
    Stage D (rule_engine_new._stage_d_reflect), in the update it already runs.

    Call it once the allocation is final: after the RDC split pass, before the
    run is parked, and after Retry failed. Never raises -- a failure leaves the
    codes as Stage D wrote them and the new columns empty.

    need_basis = the run's mj_need_basis (DISPLAY, the default, or OPT_NEED);
    it changes only the words of the plan check (SKIP_PRI_BROKEN). The
    store-broken and new-article gates carry need= in their own remark.

    One connection does it all: the listed articles are copied once into
    #na_art (clustered on MAJ_CAT) because ARS_LISTING_WORKING is a heap with no
    MAJ_CAT index; then MAJ_CATs are read in chunks of ~chunk_rows size lines,
    worded in Python, staged, and applied in one update pass per table."""
    import pyodbc
    t0 = time.time()
    out: Dict[str, Any] = {"ok": False}
    if not notes_enabled():
        out["skipped"] = f"business rule {RULE_KEY} is off"
        logger.info(f"[notes] skipped: {out['skipped']}")
        return out
    stats: Dict[str, Any] = {"articles": 0, "sizes": 0, "by_result": {}, "no_note": 0,
                             "warehouse_with_stock": 0}
    try:
        with engine.begin() as conn:
            for tb in (working_table, alloc_table):
                ensure_note_columns(conn, tb)
        raw = engine.raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("SET DEADLOCK_PRIORITY LOW")
            acols = {r[0].upper() for r in cur.execute(
                "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(?)", alloc_table).fetchall()}
            wcols = {r[0].upper() for r in cur.execute(
                "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(?)", working_table).fetchall()}
            s_sel = ", ".join(f"[{c}]" if c in acols else f"NULL AS [{c}]" for c in _SIZE_COLS)
            a_sel = ", ".join(f"[{c}]" if c in wcols else f"NULL AS [{c}]" for c in _ART_COLS)
            for t in ("#na_art", "#na_sz_out", "#na_art_out"):
                cur.execute(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
            mc_filter, mc_params = "", []
            if only_majcats:                       # Retry failed: just those MAJ_CATs
                mc_params = [str(m) for m in only_majcats]
                mc_filter = " AND MAJ_CAT IN (" + ", ".join("?" * len(mc_params)) + ")"
            # Created empty first: a parameterised SELECT ... INTO runs in its
            # own scope (sp_prepexec) and its #table would vanish with it.
            cur.execute(f"SELECT TOP 0 {a_sel} INTO #na_art FROM [{working_table}]")
            cur.execute(f"INSERT INTO #na_art SELECT {a_sel} FROM [{working_table}] "
                        f"WHERE LISTED_FLAG = 1{mc_filter}", *mc_params)
            cur.execute("CREATE CLUSTERED INDEX cx ON #na_art (MAJ_CAT)")
            cur.execute(
                "CREATE TABLE #na_sz_out ("
                " WERKS NVARCHAR(100) COLLATE DATABASE_DEFAULT, RDC NVARCHAR(100) COLLATE DATABASE_DEFAULT,"
                " MAJ_CAT NVARCHAR(200) COLLATE DATABASE_DEFAULT, GEN_ART_NUMBER BIGINT,"
                " CLR NVARCHAR(200) COLLATE DATABASE_DEFAULT, VAR_ART NVARCHAR(400) COLLATE DATABASE_DEFAULT,"
                " SZ NVARCHAR(400) COLLATE DATABASE_DEFAULT,"
                f" ALLOC_RESULT VARCHAR(20), ALLOC_WHY VARCHAR(60), ALLOC_NOTE VARCHAR({NOTE_MAX}),"
                f" ALLOC_STEPS VARCHAR({STEPS_MAX}), ALLOC_REASON NVARCHAR(160) COLLATE DATABASE_DEFAULT)")
            cur.execute(
                "CREATE TABLE #na_art_out ("
                " WERKS NVARCHAR(100) COLLATE DATABASE_DEFAULT, MAJ_CAT NVARCHAR(200) COLLATE DATABASE_DEFAULT,"
                " GEN_ART_NUMBER BIGINT, CLR NVARCHAR(200) COLLATE DATABASE_DEFAULT,"
                f" ALLOC_RESULT VARCHAR(20), ALLOC_WHY VARCHAR(60), ALLOC_NOTE VARCHAR({NOTE_MAX}),"
                f" ALLOC_STEPS VARCHAR({STEPS_MAX}), ALLOC_REASON NVARCHAR(160) COLLATE DATABASE_DEFAULT,"
                " ALLOC_STATUS NVARCHAR(100) COLLATE DATABASE_DEFAULT)")
            raw.commit()

            counts = cur.execute(
                f"SELECT MAJ_CAT, SUM(n) FROM ("
                f" SELECT MAJ_CAT, COUNT(*) AS n FROM [{alloc_table}]"
                f" WHERE 1 = 1{mc_filter} GROUP BY MAJ_CAT"
                f" UNION ALL SELECT MAJ_CAT, 0 FROM #na_art GROUP BY MAJ_CAT) x"
                f" GROUP BY MAJ_CAT ORDER BY MAJ_CAT", *mc_params).fetchall()
            chunks: List[List[str]] = []
            cur_c: List[str] = []
            cur_n = 0
            for mc, cnt in counts:
                if cur_c and cur_n + int(cnt or 0) > chunk_rows:
                    chunks.append(cur_c)
                    cur_c, cur_n = [], 0
                cur_c.append(mc)
                cur_n += int(cnt or 0)
            if cur_c:
                chunks.append(cur_c)

            W, V, B = pyodbc.SQL_WVARCHAR, pyodbc.SQL_VARCHAR, pyodbc.SQL_BIGINT
            sz_sizes = [(W, 100, 0), (W, 100, 0), (W, 200, 0), (B, 0, 0), (W, 200, 0), (W, 400, 0),
                        (W, 400, 0), (V, 20, 0), (V, 60, 0), (V, NOTE_MAX, 0), (V, STEPS_MAX, 0),
                        (W, 160, 0)]
            art_sizes = [(W, 100, 0), (W, 200, 0), (B, 0, 0), (W, 200, 0), (V, 20, 0), (V, 60, 0),
                         (V, NOTE_MAX, 0), (V, STEPS_MAX, 0), (W, 160, 0), (W, 100, 0)]

            def _s_row(s: Dict[str, Any], o: Dict[str, Any]) -> tuple:
                return (s["WERKS"], s["RDC"], s["MAJ_CAT"], s["GEN_ART_NUMBER"], _key(s["CLR"]),
                        s["VAR_ART"], s["SZ"], o["ALLOC_RESULT"], o["ALLOC_WHY"],
                        _ascii(o["ALLOC_NOTE"]), _ascii(o["ALLOC_STEPS"]), o["ALLOC_REASON"])

            for mcs in chunks:
                marks = ", ".join("?" * len(mcs))
                srows = _fetch_dicts(cur, f"SELECT {s_sel} FROM [{alloc_table}] WHERE MAJ_CAT IN ({marks})", mcs)
                arows = _fetch_dicts(cur, f"SELECT * FROM #na_art WHERE MAJ_CAT IN ({marks})", mcs)
                by_opt: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = {}
                for d in srows:
                    by_opt.setdefault((_key(d["WERKS"]), _key(d["MAJ_CAT"]), _key(d["GEN_ART_NUMBER"]),
                                       _key(d["CLR"])), []).append(d)
                a_out: List[tuple] = []
                s_out: List[tuple] = []
                for art in arows:
                    k = (_key(art["WERKS"]), _key(art["MAJ_CAT"]), _key(art["GEN_ART_NUMBER"]),
                         _key(art["CLR"]))
                    sizes = sorted(by_opt.pop(k, []), key=lambda d: _key(d.get("SZ")))
                    try:
                        ao, so = classify_option(art, sizes, need_basis=need_basis)
                    except Exception as e:                       # one odd line never stops the rest
                        logger.warning(f"[notes] {k}: {e}")
                        continue
                    a_out.append((art["WERKS"], art["MAJ_CAT"], art["GEN_ART_NUMBER"], k[3],
                                  ao["ALLOC_RESULT"], ao["ALLOC_WHY"], _ascii(ao["ALLOC_NOTE"]),
                                  _ascii(ao["ALLOC_STEPS"]), ao["ALLOC_REASON"], ao["ALLOC_STATUS"]))
                    stats["by_result"][ao["ALLOC_RESULT"]] = stats["by_result"].get(ao["ALLOC_RESULT"], 0) + 1
                    for s, o in zip(sizes, so):
                        s_out.append(_s_row(s, o))
                        if o["_why"] == "WAREHOUSE_RAN_OUT" and o["_got"] <= 0 and _f(s, "FNL_Q_REM") > 0:
                            stats["warehouse_with_stock"] += 1
                for sizes in by_opt.values():                    # size lines with no listed article
                    for s in sizes:
                        try:
                            s_out.append(_s_row(s, classify_size(s, single=len(sizes) == 1)))
                        except Exception as e:
                            logger.warning(f"[notes] size {s.get('WERKS')}/{s.get('VAR_ART')}: {e}")
                cur.fast_executemany = True
                if s_out:
                    cur.setinputsizes(sz_sizes)
                    cur.executemany("INSERT INTO #na_sz_out VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", s_out)
                if a_out:
                    cur.setinputsizes(art_sizes)
                    cur.executemany("INSERT INTO #na_art_out VALUES (?,?,?,?,?,?,?,?,?,?)", a_out)
                cur.fast_executemany = False
                raw.commit()
                stats["articles"] += len(a_out)
                stats["sizes"] += len(s_out)

            cur.execute(
                f"UPDATE T SET T.ALLOC_RESULT = S.ALLOC_RESULT, T.ALLOC_WHY = S.ALLOC_WHY,"
                f" T.ALLOC_NOTE = S.ALLOC_NOTE, T.ALLOC_STEPS = S.ALLOC_STEPS, T.ALLOC_REASON = S.ALLOC_REASON"
                f" FROM [{alloc_table}] T INNER JOIN #na_sz_out S"
                f"  ON T.WERKS = S.WERKS AND T.RDC = S.RDC AND T.MAJ_CAT = S.MAJ_CAT"
                f" AND T.GEN_ART_NUMBER = S.GEN_ART_NUMBER AND ISNULL(T.CLR,'') = S.CLR"
                f" AND T.VAR_ART = S.VAR_ART AND T.SZ = S.SZ")
            raw.commit()
            cur.execute(
                f"UPDATE T SET T.ALLOC_RESULT = S.ALLOC_RESULT, T.ALLOC_WHY = S.ALLOC_WHY,"
                f" T.ALLOC_NOTE = S.ALLOC_NOTE, T.ALLOC_STEPS = S.ALLOC_STEPS,"
                f" T.ALLOC_REASON = S.ALLOC_REASON, T.ALLOC_STATUS = S.ALLOC_STATUS"
                f" FROM [{working_table}] T INNER JOIN #na_art_out S"
                f"  ON T.WERKS = S.WERKS AND T.MAJ_CAT = S.MAJ_CAT"
                f" AND T.GEN_ART_NUMBER = S.GEN_ART_NUMBER AND ISNULL(T.CLR,'') = S.CLR"
                f" WHERE T.LISTED_FLAG = 1")
            raw.commit()
            stats["no_note"] = int(cur.execute(
                f"SELECT COUNT(*) FROM [{working_table}] WHERE LISTED_FLAG = 1 AND ALLOC_NOTE IS NULL"
            ).fetchone()[0] or 0)
            for t in ("#na_art", "#na_sz_out", "#na_art_out"):
                cur.execute(f"DROP TABLE {t}")
            raw.commit()
        finally:
            raw.close()
        out.update(stats)
        out["ok"] = True
        out["seconds"] = round(time.time() - t0, 1)
        logger.info(f"[notes] {stats['articles']} articles, {stats['sizes']} size lines in "
                    f"{out['seconds']}s; results {stats['by_result']}")
        # Post-run check (spec: every listed article has a note; no line says
        # "warehouse ran out" while the warehouse still had that size).
        if stats["no_note"]:
            logger.warning(f"[notes] CHECK: {stats['no_note']} listed articles have no note")
        if stats["warehouse_with_stock"]:
            logger.warning(f"[notes] CHECK: {stats['warehouse_with_stock']} size lines say "
                           f"'warehouse ran out' while FNL_Q_REM > 0")
    except Exception as e:  # never fail the run over words
        logger.warning(f"[notes] plain-language notes not written: {e}")
        out["error"] = str(e)[:300]
        out.update(stats)
    return out
