"""All approve — every level from the floor to the top must approve, in any order; the change
is written when each level's approvals hold every item. One entry (ALL) holding all levels."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.services.approvals.engines import base

KEY = "ALL_APPROVE"
NAME = "All approve"
HELP = "Every level from the row's start level (above the maker's own) to the top must approve, in any order."


def build(levels: List[Dict[str, Any]], floor: int, top: int, why: List[str], ctx: base.Ctx,
          s: Dict[str, Any]) -> List[Dict[str, Any]]:
    approvers = []
    for lv in levels:
        approvers += base.level_approvers(lv, s, ctx)
    names = [lv["NAME"] for lv in levels]
    return [{"ALL": True, "LEVEL": floor, "TO_LEVEL": top,
             "NAME": names[0] if len(names) == 1 else f"every level: {' + '.join(names)}",
             "LEVELS": [{"LEVEL": lv["LEVEL"], "NAME": lv["NAME"]} for lv in levels],
             "MOBILES": sorted({m for lv in levels for m in lv.get("MOBILES") or []}), "USERS": [], "ROLES": [],
             "WHY": [f"an approval from every level, {floor} to {top}" if top > floor else f"an approval from level {floor}"] + why,
             "APPROVERS": approvers}]


def left(entry: Dict[str, Any], approved: List[Tuple[Dict[str, Any], Optional[int]]], ctx: base.Ctx) -> Dict[str, list]:
    """What still waits: the levels whose approvals do not hold every item yet (and those items)."""
    levels, items = [], set()
    for lv in entry.get("LEVELS") or []:
        held = base.held_by(approved, ctx, int(lv["LEVEL"]))
        miss = [k for k in ctx.items if k not in held]
        if miss:
            levels.append(lv)
            items |= set(miss)
    return {"ITEMS": [k for k in ctx.items if k in items], "LEVELS": levels}


def waiting(entry: Dict[str, Any]) -> str:
    by: Dict[Any, List[str]] = {}
    for a in entry.get("APPROVERS") or []:
        by.setdefault(a.get("LEVEL"), []).append(a["LABEL"])
    return "an approval from every level: " + "; ".join(f"{', '.join(v)} (level {k})" for k, v in by.items()) + " — or an admin"
