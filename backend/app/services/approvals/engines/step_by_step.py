"""Step by step — every level from the floor to the top approves, one after another (L1, then
L2 …); the last one writes the change. One entry per level; a level is done when its approvals
hold every item (parts by data scope). Requests parked before sets (no ENGINE) run this way."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.services.approvals.engines import base

KEY = "STEP_BY_STEP"
NAME = "Step by step"
HELP = "Every level from the row's start level (above the maker's own) to the top approves in turn; the last one writes the change."


def build(levels: List[Dict[str, Any]], floor: int, top: int, why: List[str], ctx: base.Ctx,
          s: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for i, lv in enumerate(levels, start=1):
        out.append({"LEVEL": lv["LEVEL"], "NAME": lv["NAME"], "MOBILES": list(lv.get("MOBILES") or []), "USERS": [], "ROLES": [],
                    "WHY": [f"step {i} of {len(levels)}: level {lv['LEVEL']}"] + why, "STEP": i, "STEPS": len(levels),
                    "APPROVERS": base.level_approvers(lv, s, ctx)})
    return out


def left(entry: Dict[str, Any], approved: List[Tuple[Dict[str, Any], Optional[int]]], ctx: base.Ctx) -> Dict[str, list]:
    """What still waits at this step: the items no approval logged at its level holds."""
    held = base.held_by(approved, ctx, int(entry["LEVEL"]))
    return {"ITEMS": [k for k in ctx.items if k not in held], "LEVELS": []}


def waiting(entry: Dict[str, Any]) -> str:
    who = ", ".join(a["LABEL"] for a in entry.get("APPROVERS") or [])
    step = f" (step {entry['STEP']} of {entry['STEPS']})" if entry.get("STEPS") else ""
    return f"Level {entry['LEVEL']} — {entry['NAME']}{step}" + (f": {who}" if who else "")
