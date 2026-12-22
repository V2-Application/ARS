"""Any one above — the approver mechanism: ONE approval from anyone at a level from the floor
(the row's start level, above the maker's own) to the top of the set writes the change; with
parts by data scope, the approvals together must hold every item. One pool entry (POOL)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.services.approvals.engines import base

KEY = "ANY_ONE_ABOVE"
NAME = "Any one above"
HELP = ("One approval from anyone at a level above the maker's own — from the row's start level to the top "
        "of the set — writes the change.")


def build(levels: List[Dict[str, Any]], floor: int, top: int, why: List[str], ctx: base.Ctx,
          s: Dict[str, Any]) -> List[Dict[str, Any]]:
    r = base.rng(floor, top)
    found, level_of = base.candidates(levels, ctx)
    if not level_of:
        raise ValueError(f"{r[0].upper() + r[1:]} of {base.where(s)} names no approver — pick the employees in Settings › Approvals.")
    ok, reasons = base.eligible(found, level_of, ctx)
    if not ok:
        raise ValueError(f"Nobody at {r} can approve this request: " + "; ".join(reasons[:4]))
    prts = base.parts(ok, ctx)
    left = base.uncovered(prts, ctx.items)
    if left:
        raise ValueError(base.gap(f"Nobody at {r} has a data scope holding", left, ctx))
    ok.sort(key=lambda p: (level_of[p["MOBILE"]]["LEVEL"], (p["NAME"] or p["USERNAME"] or "").lower()))
    names = [lv["NAME"] for lv in levels]
    return [{"POOL": True, "LEVEL": floor, "TO_LEVEL": top,
             "NAME": names[0] if len(names) == 1 else f"any one of {' / '.join(dict.fromkeys(names))}",
             "LEVELS": [{"LEVEL": lv["LEVEL"], "NAME": lv["NAME"]} for lv in levels],
             "MOBILES": sorted(level_of), "USERS": [], "ROLES": [],
             "WHY": [f"one approval from level {floor}" + (f" to {top}" if top > floor else "")] + why,
             "APPROVERS": [base.approver(p, level_of[p["MOBILE"]], prts[p["MOBILE"]], ctx) for p in ok]}]


def left(entry: Dict[str, Any], approved: List[Tuple[Dict[str, Any], Optional[int]]], ctx: base.Ctx) -> Dict[str, list]:
    """What still waits: the items no approval of the pool holds yet."""
    held = base.held_by(approved, ctx)
    return {"ITEMS": [k for k in ctx.items if k not in held], "LEVELS": []}


def waiting(entry: Dict[str, Any]) -> str:
    by: Dict[Any, List[str]] = {}
    for a in entry.get("APPROVERS") or []:
        by.setdefault(a.get("LEVEL"), []).append(a["LABEL"])
    return "one approval from: " + "; ".join(f"{', '.join(v)} (level {k})" for k, v in by.items()) + " — or an admin"
