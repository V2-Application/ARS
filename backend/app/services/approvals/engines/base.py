"""
What every engine shares: who of a set's levels can approve which PART of a request.

A candidate is a member of the level (by mobile) the module's people lookup knows; they can
approve when the module's why_not() finds nothing (active, the module's Approve right, not the
maker, a data scope holding some of the request) and they approve the items their scope holds
(part()). Levels and pools must be covered: together their approvers' parts hold every item,
else submit is refused with who is missing.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple


class Ctx:
    """One request seen by an engine: the module (connector), its items (plans …) and its maker."""

    def __init__(self, connector, items: Iterable[Any], maker: str = "", maker_mobile: str = ""):
        self.c = connector
        self.items = list(items)
        self.maker = maker
        self.maker_mobile = maker_mobile


def rng(floor: int, top: int) -> str:
    return f"level {floor}" if top == floor else f"levels {floor}–{top}"


def where(s: Dict[str, Any]) -> str:
    return f"set {s['CODE']} ({s['NAME']})"


def candidates(levels: List[Dict[str, Any]], ctx: Ctx) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """({mobile: person}, {mobile: their level}) of these levels' members the module knows."""
    level_of = {m: lv for lv in levels for m in lv.get("MOBILES") or []}
    found = ctx.c.people(list(level_of)) if level_of else {}
    return found, {m: level_of[m] for m in found if m in level_of}


def eligible(found: Dict[str, Dict[str, Any]], level_of: Dict[str, Dict[str, Any]], ctx: Ctx
             ) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(people who can approve a part, why the others cannot)."""
    nope = {m: ctx.c.why_not(found[m], ctx.items, ctx.maker, ctx.maker_mobile) for m in level_of}
    return [found[m] for m in level_of if nope[m] is None], [w for w in nope.values() if w]


def parts(people: List[Dict[str, Any]], ctx: Ctx) -> Dict[str, List[Any]]:
    return {p["MOBILE"]: ctx.c.part(p, ctx.items) for p in people}


def uncovered(prts: Dict[str, List[Any]], items: List[Any]) -> List[Any]:
    held = set().union(*prts.values()) if prts else set()
    return [k for k in items if k not in held]


def gap(prefix: str, left: List[Any], ctx: Ctx) -> str:
    """'<prefix> S1 · MJ and 3 more plan(s) — add an approver …' (prefix ends in 'holding' / 'holds')."""
    return (f"{prefix} {ctx.c.item_text(left[0])}"
            + (f" and {len(left) - 1} more {ctx.c.ITEMS}" if len(left) > 1 else "")
            + " — add an approver for them in Settings › Approvals, or widen a data scope.")


def approver(p: Dict[str, Any], lv: Dict[str, Any], part: List[Any], ctx: Ctx) -> Dict[str, Any]:
    return {"MOBILE": p["MOBILE"], "USERNAME": p["USERNAME"], "NAME": p["NAME"], "LABEL": ctx.c.label(p),
            "LEVEL": lv["LEVEL"], "LEVEL_NAME": lv["NAME"], "PLANS": len(part), "PART": ctx.c.part_text(part),
            "WHOLE": len(part) == len(ctx.items)}


def level_approvers(lv: Dict[str, Any], s: Dict[str, Any], ctx: Ctx) -> List[Dict[str, Any]]:
    """The approvers of ONE level, whose parts must hold every item (Step by step, All approve)."""
    found, level_of = candidates([lv], ctx)
    if not level_of:
        raise ValueError(f"Level {lv['LEVEL']} ({lv['NAME']}) of {where(s)} names no approver — pick its employees "
                         f"in Settings › Approvals.")
    ok, reasons = eligible(found, level_of, ctx)
    if not ok:
        raise ValueError(f"Level {lv['LEVEL']} ({lv['NAME']}) has nobody who can approve this request: " + "; ".join(reasons[:4]))
    prts = parts(ok, ctx)
    left = uncovered(prts, ctx.items)
    if left:
        raise ValueError(gap(f"Level {lv['LEVEL']} ({lv['NAME']}) has nobody whose data scope holds", left, ctx))
    ok.sort(key=lambda p: (p["NAME"] or p["USERNAME"] or "").lower())
    return [approver(p, lv, prts[p["MOBILE"]], ctx) for p in ok]


def held_by(approved: List[Tuple[Dict[str, Any], Optional[int]]], ctx: Ctx, level: Optional[int] = None) -> set:
    """The items the parts of these approvals hold (level given: only approvals logged at that level)."""
    out: set = set()
    for p, lv in approved:
        if level is None or (lv is not None and int(lv) == int(level)):
            out |= set(ctx.c.part(p, ctx.items))
    return out
