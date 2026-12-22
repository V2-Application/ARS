"""
CONT% Plan — the people behind the approval levels (services/cont_plan.py).

An approver is an employee named in a level by MOBILE number (rbac_users.mobile_no is
unique; names repeat). A named employee can approve a request only when they are active,
hold "Approve / return / reject" on CONT% Plan (PAGE_CONT_PLAN.APPROVE; ADMIN and SUPER_ADMIN
always), they did not make it, and their data scope (RLS) holds plans of it — a store plan by
its store and MAJ_CAT, the national CO plan only with no store limit. An approver approves
their PART: the plans in their scope (part()); a level is done when its approvers' parts
together hold every plan (L_JEANS by Harsh, M_JEANS by Ajay). why_not() says what fails, in
plain words; submit, the approver list, the request window and the e-mails all use it, so they
never disagree.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

# shared by every module on the approval engine (services/approvals/people.py)
from app.services.approvals.people import ADMIN_ROLES, is_admin, label, mobile_key  # noqa: F401

APPROVE_CODE = "PAGE_CONT_PLAN.APPROVE"
CO = "CO"


def _person(u, db, engine) -> Dict[str, Any]:
    from app.services.rls_scope import scope_for
    roles = list(u.role_codes)
    return {"MOBILE": mobile_key(u.mobile_no), "USERNAME": (u.username or "").strip(), "NAME": u.full_name,
            "EMAIL": u.email, "ACTIVE": bool(u.is_active), "ROLES": roles,
            "CAN_APPROVE": bool(ADMIN_ROLES & set(roles)) or APPROVE_CODE in u.permissions,
            "SCOPE": scope_for(db, u, engine)}


def people(mobiles: Iterable[str] = (), usernames: Iterable[str] = (), roles: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
    """{mobile: person} of the users with these mobiles / user names / role codes (rbac_users;
    a person = MOBILE, USERNAME, NAME, EMAIL, ACTIVE, ROLES, CAN_APPROVE, SCOPE). Tests replace this."""
    from app.database import session as dbs
    from app.models.rbac import User
    mobiles = {mobile_key(m) for m in mobiles if mobile_key(m)}
    usernames = {str(u).strip().lower() for u in usernames if str(u or "").strip()}
    roles = {str(r).strip().upper() for r in roles if str(r or "").strip()}
    if not (mobiles or usernames or roles):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    db = dbs.SystemSessionLocal()
    try:
        for u in db.query(User).all():                  # a few hundred users at most
            if (mobile_key(u.mobile_no) in mobiles or (u.username or "").strip().lower() in usernames
                    or (roles and roles & {r.upper() for r in u.role_codes})):
                p = _person(u, db, dbs.data_engine)
                out[p["MOBILE"]] = p
    finally:
        db.close()
    return out


def employees() -> List[Dict[str, Any]]:
    """Every active user, to name in a level: MOBILE, NAME, USERNAME, ROLES, CAN_APPROVE (no scope). Tests replace this."""
    from app.database import session as dbs
    from app.models.rbac import User
    db = dbs.SystemSessionLocal()
    try:
        out = []
        for u in db.query(User).filter(User.is_active == True).all():  # noqa: E712
            roles = list(u.role_codes)
            out.append({"MOBILE": mobile_key(u.mobile_no), "NAME": u.full_name, "USERNAME": (u.username or "").strip(),
                        "ROLES": roles, "CAN_APPROVE": bool(ADMIN_ROLES & set(roles)) or APPROVE_CODE in u.permissions})
        return sorted(out, key=lambda p: (p["NAME"] or "").lower())
    finally:
        db.close()


def allows(scope, st: str, mc: str) -> bool:
    """A plan in the person's data scope — CO is every store's plan: only with no store limit."""
    if scope is None or getattr(scope, "unlimited", False):
        return True
    if not scope.allows(majcat=mc):
        return False
    return scope.stores is None if st == CO else scope.allows(store=st)


def part(p: Optional[Dict[str, Any]], plans: Iterable[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """The plans of a request in the person's data scope — what they approve."""
    return [(s, m) for s, m in plans if p and allows(p.get("SCOPE"), s, m)]


def part_text(plans: Iterable[Tuple[str, str]]) -> str:
    """A part in a few words: M_JEANS · 513 plans, or L_JEANS 300, M_JEANS 2 (+4 MAJ_CATs) · 302 plans."""
    by: Dict[str, int] = {}
    for _, m in plans:
        by[m] = by.get(m, 0) + 1
    n = sum(by.values())
    top = sorted(by.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(top) == 1:
        return f"{top[0][0]} · {n} plan(s)"
    return ", ".join(f"{m} {c}" for m, c in top[:3]) + (f" (+{len(top) - 3} MAJ_CATs)" if len(top) > 3 else "") + f" · {n} plan(s)"


def why_not(p: Optional[Dict[str, Any]], plans: Iterable[Tuple[str, str]], maker: str = "",
            maker_mobile: str = "", whole: bool = False) -> Optional[str]:
    """None when the person can approve their part of a request with these plans (whole = every plan
    must be in their scope); else why not, in plain words."""
    if not p:
        return "not a user of ARS"
    who = label(p)
    if not p["ACTIVE"]:
        return f"{who} is not active"
    if (maker and p["USERNAME"].lower() == str(maker).strip().lower()) or (maker_mobile and p["MOBILE"] == mobile_key(maker_mobile)):
        return f"{who} made the request"
    if not p["CAN_APPROVE"]:
        return f"{who} has no 'Approve / return / reject' right on CONT% Plan (Settings → Roles)"
    plans = list(plans)
    out = [(s, m) for s, m in plans if not allows(p.get("SCOPE"), s, m)]
    if out and (whole or len(out) == len(plans)):
        s, m = out[0]
        return f"{who}'s data scope leaves out {s} · {m}" + (f" and {len(out) - 1} more plan(s)" if len(out) > 1 else "")
    return None
