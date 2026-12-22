"""
Grid Hierarchy on the approval engine. Items = the MAJ_CATs of a request (each approver approves the
MAJ_CATs of their data scope and their part is written at once); a row's SCOPE = a column of
ARS_GRID_HIERARCHY — it holds when the request changes that column; conditions: Any change, a change
with no end date (Continue), more MAJ_CATs than N. People checks: grid_hierarchy_approval (Approve right
PAGE_GRID_HIERARCHY_REPORT.APPROVE, data scope by MAJ_CAT). Its requests, part writes, resend rounds and
mails stay in services/grid_hierarchy_approval*.py; its mail links open the shared review page.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.services.approvals.connector import Connector


class GridHier(Connector):
    KEY = "GRID_HIER"
    NAME = "Grid Hierarchy"
    PAGE = "PAGE_GRID_HIERARCHY_REPORT"
    APPROVE_CODE = "PAGE_GRID_HIERARCHY_REPORT.APPROVE"
    LINK = "/reports/grid-hierarchy"
    SCOPE_LABEL = "Column"
    SCOPE_ANY = "Every column"
    ITEMS = "MAJ_CAT(s)"

    def conditions(self) -> List[Dict[str, Any]]:
        return [{"KEY": "ALWAYS", "LABEL": "Any change", "THRESHOLD": None},
                {"KEY": "CONTINUE", "LABEL": "A change with no end date (Continue)", "THRESHOLD": None,
                 "FACT": "CONTINUE", "KIND": "bool", "TEST": "No end date (Continue)"},
                {"KEY": "MAJ_CATS_GT", "LABEL": "More MAJ_CATs than", "THRESHOLD": "MAJ_CATs",
                 "FACT": "MAJ_CATS", "KIND": "number", "TEST": "MAJ_CATs"}]

    def scopes(self, conn) -> Optional[List[str]]:
        from app.services import grid_hierarchy_approval as gha
        try:
            return gha.columns(conn)
        except Exception:                               # the table is not readable: any column name
            return None

    def holds(self, when, threshold, facts: Dict[str, Any]) -> bool:
        w, th = str(when or "ALWAYS").upper(), float(threshold or 0)
        return (w == "ALWAYS" or (w == "CONTINUE" and bool(facts.get("CONTINUE")))
                or (w == "MAJ_CATS_GT" and int(facts.get("MAJ_CATS") or 0) > th))

    def sample_facts(self, form: Dict[str, Any]) -> Dict[str, Any]:
        col = str(form.get("SCOPE") or "").strip().upper()
        return {"SCOPES": [col] if col else [], "CONTINUE": bool(form.get("CONTINUE")),
                "MAJ_CATS": int(form.get("MAJ_CATS") or 1), "CELLS": int(form.get("MAJ_CATS") or 1)}

    # ── people ──
    def people(self, mobiles: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
        from app.services import grid_hierarchy_approval as gha
        return gha.people(mobiles)

    def person(self, username: str = "", mobile: str = ""):
        from app.services import grid_hierarchy_approval as gha
        return gha.person_of(username, mobile)

    def why_not(self, p, items, maker: str = "", maker_mobile: str = "", whole: bool = False):
        from app.services import grid_hierarchy_approval as gha
        return gha.why_not(p, items, maker, maker_mobile, whole)

    def part(self, p, items):
        from app.services import grid_hierarchy_approval as gha
        return gha.part(p, items)

    def part_text(self, items) -> str:
        from app.services import grid_hierarchy_approval as gha
        return gha.part_text(items)

    def item_text(self, item) -> str:
        return str(item)

    # ── its requests ──
    def requests(self, conn, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        from app.services import grid_hierarchy_approval as gha
        return gha.approval_requests(conn, status, limit)

    def inbox(self, conn, user, scope) -> List[Dict[str, Any]]:
        from app.security.dependencies import has_access
        from app.services import grid_hierarchy_approval as gha
        roles = list(getattr(user, "role_codes", []) or [])
        admin = gha.is_admin(roles)
        if not (admin or has_access(user, self.PAGE)):
            return []
        mobile = gha.mobile_key(getattr(user, "mobile_no", "") or "")
        waiting = gha.list_requests(conn, user.username, roles, mobile, "approve",
                                    has_right=admin or has_access(user, self.PAGE, "APPROVE"))
        return gha.inbox(conn, user.username, roles, mobile, waiting)

    def reroute(self, engine, user, name: Optional[str], roles, ref) -> Dict[str, Any]:
        from app.services import grid_hierarchy_approval as gha
        return gha.reroute(engine, user.username, name, int(ref), gha.mobile_key(getattr(user, "mobile_no", "") or ""))

    # ── its mails' review page ──
    def mail_page(self, engine, t: Dict[str, Any], token: str):
        from app.services import grid_hierarchy_approval_mail as ghmail
        return ghmail.page(engine, t, token)

    def mail_decide(self, engine, t: Dict[str, Any], token: str, action: str, comment: str):
        from app.services import grid_hierarchy_approval_mail as ghmail
        return ghmail.decide_page(engine, t, token, action, comment)
