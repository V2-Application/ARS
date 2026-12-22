"""
CONT% Plan on the approval engine. Items = (store, MAJ_CAT) plans; a row's SCOPE = a grid
(Master_CONT_<grid>); conditions: Any change, a national (CO) plan in it, more stores than N, a
value moves more than N points. People checks: cont_plan_people (Approve right
PAGE_CONT_PLAN.APPROVE, data scope by store and MAJ_CAT — CO only with no store limit). Its
requests, mails and review link stay in services/cont_plan*.py.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.services.approvals.connector import Connector


class ContPlan(Connector):
    KEY = "CONT_PLAN"
    NAME = "CONT% Plan"
    PAGE = "PAGE_CONT_PLAN"
    APPROVE_CODE = "PAGE_CONT_PLAN.APPROVE"
    LINK = "/reports/cont-plan"
    SCOPE_LABEL = "Grid"
    SCOPE_ANY = "Every grid"
    ITEMS = "plan(s)"

    def conditions(self) -> List[Dict[str, Any]]:
        return [{"KEY": "ALWAYS", "LABEL": "Any change", "THRESHOLD": None},
                {"KEY": "CO", "LABEL": "A national (CO) plan is in it", "THRESHOLD": None, "FACT": "HAS_CO", "KIND": "bool",
                 "TEST": "A national (CO) plan"},
                {"KEY": "STORES_GT", "LABEL": "More stores than", "THRESHOLD": "stores", "FACT": "STORES", "KIND": "number",
                 "TEST": "Stores"},
                {"KEY": "MOVE_GT", "LABEL": "A value moves more than", "THRESHOLD": "points", "FACT": "MOVE", "KIND": "number",
                 "TEST": "Biggest move (points)"}]

    def scopes(self, conn) -> Optional[List[str]]:
        from app.services import cont_plan as cp
        try:
            return [g["GRID"] for g in cp.grids(conn)]
        except Exception:                               # no plan table readable: any grid name
            return None

    def holds(self, when, threshold, facts: Dict[str, Any]) -> bool:
        w, th = str(when or "ALWAYS").upper(), float(threshold or 0)
        return (w == "ALWAYS" or (w == "CO" and bool(facts.get("HAS_CO")))
                or (w == "STORES_GT" and int(facts.get("STORES") or 0) > th)
                or (w == "MOVE_GT" and float(facts.get("MAX_MOVE") or 0) * 100 > th + 1e-9))

    def sample_facts(self, form: Dict[str, Any]) -> Dict[str, Any]:
        return {"SCOPE": str(form.get("SCOPE") or "").strip().upper(), "HAS_CO": bool(form.get("HAS_CO")),
                "STORES": int(form.get("STORES") or 1), "MAX_MOVE": float(form.get("MOVE") or 0) / 100,
                "PLANS": int(form.get("STORES") or 1), "MAJ_CATS": 1}

    # ── people ──
    def people(self, mobiles: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
        from app.services import cont_plan_people as cpp
        return cpp.people(mobiles)

    def person(self, username: str = "", mobile: str = ""):
        from app.services import cont_plan as cp
        return cp._person_of(username, mobile)

    def why_not(self, p, items, maker: str = "", maker_mobile: str = "", whole: bool = False):
        from app.services import cont_plan_people as cpp
        return cpp.why_not(p, items, maker, maker_mobile, whole)

    def part(self, p, items):
        from app.services import cont_plan_people as cpp
        return cpp.part(p, items)

    def part_text(self, items) -> str:
        from app.services import cont_plan_people as cpp
        return cpp.part_text(items)

    # ── its requests ──
    def legacy(self, conn) -> Optional[Dict[str, Any]]:
        from app.services import cont_plan as cp
        from app.services import cont_plan_people as cpp
        if not cp._exists(conn, cp.LEVELS):
            return None
        return {"rules": cp.level_rules(conn),
                "resolve": lambda users, roles: [p["MOBILE"] for p in cpp.people(usernames=users, roles=roles).values()]}

    def requests(self, conn, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        from app.services import cont_plan as cp
        return cp.approval_requests(conn, status, limit)

    def inbox(self, conn, user, scope) -> List[Dict[str, Any]]:
        from app.security.dependencies import has_access
        from app.services import cont_plan as cp
        from app.services import cont_plan_people as cpp
        roles = list(getattr(user, "role_codes", []) or [])
        mobile = cpp.mobile_key(getattr(user, "mobile_no", "") or "")
        right = cpp.is_admin(roles) or has_access(user, self.PAGE, "APPROVE")
        waiting = cp.in_scope(conn, cp.list_requests(conn, user.username, roles, "approve", mobile=mobile, has_right=right), scope)
        return cp.inbox(conn, user.username, waiting, mobile=mobile, admin=cpp.is_admin(roles))

    def reroute(self, engine, user, name: Optional[str], roles, ref) -> Dict[str, Any]:
        from app.services import cont_plan as cp
        from app.services import cont_plan_people as cpp
        return cp.reroute(engine, user.username, name, int(ref), cpp.mobile_key(getattr(user, "mobile_no", "") or ""))
