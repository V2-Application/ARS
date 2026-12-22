"""
Approvals — the people pieces every module shares: a mobile number as a key, how a person is
shown (Name (mobile)), who is an admin, and the employee list a set's levels are picked from.
A module's own checks (its Approve right, its data scope, the part a person approves) live in
its connector.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

ADMIN_ROLES = {"SUPER_ADMIN", "ADMIN"}     # approve anything; their own changes need no approval


def mobile_key(m) -> str:
    """A mobile number as digits, the last 10 (+91 98… and 98… are one number)."""
    d = re.sub(r"\D", "", str(m or ""))
    return d[-10:] if len(d) > 10 else d


def label(p: Optional[Dict[str, Any]], mobile: str = "") -> str:
    """Name (mobile) — how an approver is shown everywhere."""
    if not p:
        return f"unknown ({mobile})" if mobile else "unknown"
    return f"{p['NAME'] or p['USERNAME']} ({p['MOBILE']})"


def is_admin(roles: Iterable[str]) -> bool:
    return bool(ADMIN_ROLES & {str(r).upper() for r in roles or ()})


def scope_text(scope) -> str:
    """A data scope in a few words: all data / MAJ_CAT M_JEANS / 12 stores, MAJ_CAT L_JEANS (+2)."""
    if scope is None or getattr(scope, "unlimited", False):
        return "all stores, all MAJ_CAT"
    bits = []
    stores, mcs = getattr(scope, "stores", None), getattr(scope, "majcats", None)
    if stores is not None:
        s = sorted(stores)
        bits.append(f"store {s[0]}" if len(s) == 1 else f"{len(s)} stores")
    if mcs is not None:
        m = sorted(mcs)
        bits.append(f"MAJ_CAT {', '.join(m[:2])}" + (f" (+{len(m) - 2})" if len(m) > 2 else "") if m else "no MAJ_CAT")
    return ", ".join(bits) or "limited"


def employees(rights: Dict[str, str]) -> List[Dict[str, Any]]:
    """Every user with a mobile number, to name in a level: MOBILE, NAME, USERNAME, ROLES, ACTIVE and
    RIGHTS = the modules (of rights = {module: Approve permission code}) they may approve. Tests replace this."""
    from app.database import session as dbs
    from app.models.rbac import User
    db = dbs.SystemSessionLocal()
    try:
        out = []
        for u in db.query(User).all():
            key = mobile_key(u.mobile_no)
            if not key:
                continue
            roles = list(u.role_codes)
            perms = set(u.permissions)
            out.append({"MOBILE": key, "NAME": u.full_name, "USERNAME": (u.username or "").strip(), "ROLES": roles,
                        "ACTIVE": bool(u.is_active),
                        "RIGHTS": sorted(m for m, code in rights.items() if is_admin(roles) or code in perms)})
        return sorted(out, key=lambda p: (not p["ACTIVE"], (p["NAME"] or p["USERNAME"] or "").lower()))
    finally:
        db.close()


def scopes(mobiles: Iterable[str]) -> Dict[str, str]:
    """{mobile: data scope in words} of these people (Settings › Approvals shows it on each chip). Tests replace this."""
    from app.database import session as dbs
    from app.models.rbac import User
    from app.services.rls_scope import scope_for
    want = {mobile_key(m) for m in mobiles if mobile_key(m)}
    if not want:
        return {}
    db = dbs.SystemSessionLocal()
    try:
        return {mobile_key(u.mobile_no): scope_text(scope_for(db, u, dbs.data_engine))
                for u in db.query(User).all() if mobile_key(u.mobile_no) in want}
    finally:
        db.close()


def module_people(approve_code: str, mobiles: Iterable[str] = (), usernames: Iterable[str] = (),
                  roles: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
    """{mobile (or user name): person} of the users with these mobiles / user names / role codes, as a module on
    the shared request store sees them: MOBILE, USERNAME, NAME, EMAIL, ACTIVE, ROLES, SCOPE (data scope) and
    CAN_APPROVE = admin or the module's Approve permission (approve_code). Tests replace a connector's people_by."""
    from app.database import session as dbs
    from app.models.rbac import User
    from app.services.rls_scope import scope_for
    ms = {mobile_key(m) for m in mobiles if mobile_key(m)}
    us = {str(u).strip().lower() for u in usernames if str(u or "").strip()}
    rs = {str(r).strip().upper() for r in roles if str(r or "").strip()}
    if not (ms or us or rs):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    db = dbs.SystemSessionLocal()
    try:
        for u in db.query(User).all():                  # a few hundred users at most
            if not (mobile_key(u.mobile_no) in ms or (u.username or "").strip().lower() in us
                    or (rs and rs & {r.upper() for r in u.role_codes})):
                continue
            rl = list(u.role_codes)
            p = {"MOBILE": mobile_key(u.mobile_no), "USERNAME": (u.username or "").strip(), "NAME": u.full_name,
                 "EMAIL": u.email, "ACTIVE": bool(u.is_active), "ROLES": rl,
                 "CAN_APPROVE": is_admin(rl) or approve_code in set(u.permissions),
                 "SCOPE": scope_for(db, u, dbs.data_engine)}
            out[p["MOBILE"] or p["USERNAME"]] = p
    finally:
        db.close()
    return out
