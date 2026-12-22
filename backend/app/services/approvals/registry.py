"""Approvals — the modules plugged into the engine (one connector each, connectors/)."""
from __future__ import annotations

from typing import Dict

_CACHE: Dict[str, object] = {}


def connectors() -> Dict[str, object]:
    """{module key: connector}, in menu order."""
    if not _CACHE:
        from app.services.approvals.connectors.cont_plan import ContPlan
        from app.services.approvals.connectors.grid_hier import GridHier
        from app.services.approvals.connectors.manual_pend import ManualPend
        from app.services.approvals.connectors.size_a import SizeA
        for c in (ContPlan(), GridHier(), SizeA(), ManualPend()):
            _CACHE[c.KEY] = c
    return _CACHE


def get(key: str):
    c = connectors().get(str(key or "").upper())
    if not c:
        raise ValueError(f"No module '{key}' uses approvals.")
    return c


def names() -> Dict[str, str]:
    return {k: c.NAME for k, c in connectors().items()}
