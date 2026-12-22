"""
Approval engines — how an approval set approves. Each engine answers two questions:
build() = who may approve now (the entries a request waits on), left() = what still waits after
the approvals so far (nothing = done). Everything else (people checks, parts by data scope,
admins, the maker's own level, mails, links, bell) is shared.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.services.approvals.engines import all_approve, any_one_above, no_approval, step_by_step
from app.services.approvals.engines.base import Ctx  # noqa: F401  (re-exported)

ORDER = [any_one_above, step_by_step, all_approve, no_approval]
ENGINES = {e.KEY: e for e in ORDER}
NO_APPROVAL = no_approval.KEY


def info() -> List[Dict[str, str]]:
    return [{"KEY": e.KEY, "NAME": e.NAME, "HELP": e.HELP} for e in ORDER]


def of(entry: Dict[str, Any]):
    """The engine a waiting entry runs on (entries from before sets: a POOL is Any one above, a level Step by step)."""
    e = ENGINES.get(str(entry.get("ENGINE") or ""))
    if e and e is not no_approval:
        return e
    return all_approve if entry.get("ALL") else any_one_above if entry.get("POOL") else step_by_step


def everyone_at_once(entry: Optional[Dict[str, Any]]) -> bool:
    """Every approver of the entry is asked at once, and hears who decided (a pool, every-level entry)."""
    return bool(entry and (entry.get("POOL") or entry.get("ALL")))


def left(entry: Dict[str, Any], approved: List[Tuple[Dict[str, Any], Optional[int]]], ctx: Ctx) -> Dict[str, list]:
    return of(entry).left(entry, approved, ctx)


def waiting(entry: Dict[str, Any]) -> str:
    return of(entry).waiting(entry)
