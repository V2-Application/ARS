"""
Access registry — every sidebar module and page, and the actions each page offers.

The pages live one file per module in app/security/access_pages/ (sidebar order
in access_pages.ORDER). This module is what the rest of the app reads:
  * startup (auth_service.seed_permissions_if_needed) creates any missing
    rbac_permissions row, keeps names in step with the menu, and makes the
    first grants a new code gets (Page.follow — default: whoever can open the page);
  * Settings → Roles draws its View / Add / Edit / Delete / Active-Inactive
    grid per page from it (GET /roles/access-catalog);
  * /auth/me returns `access` = {page id: [actions the user holds]}, so pages
    ask can(id, action) instead of hard-coding permission codes;
  * RequireAccess(id, action) / require_access() guard the endpoints with the same codes.

Adding a page = one page(...) line in its module file + the item in
frontend/src/components/layout/navRegistry.js. tests/test_access_registry.py
fails when the two drift, when code checks a permission no page declares, or
when a write API (POST / PUT / PATCH / DELETE) has no access check.

Codes: a page's VIEW code is its `permission:` in navRegistry. Other actions keep
the existing code the page names (codes={...}) or get `<id>.<ACTION>`, so every
grant made before this registry keeps working. Codes are never deleted or
deactivated here: the DB is shared with builds that may still use codes this one
dropped — those are listed as "not used by this build" in Settings → Roles.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from app.security.access_pages import ORDER
from app.security.access_pages._base import OFF, Page, page  # noqa: F401  (re-exported)

# Matrix columns (in order) and the extra actions shown beside them
STANDARD_ACTIONS: List[Tuple[str, str]] = [
    ("VIEW", "View"),
    ("CREATE", "Add"),
    ("EDIT", "Edit"),
    ("DELETE", "Delete"),
    ("STATUS", "Active / Inactive"),
]
EXTRA_ACTIONS: List[Tuple[str, str]] = [
    ("RUN", "Run"),
    ("APPROVE", "Approve"),
    ("UPLOAD", "Upload"),
    ("EXPORT", "Export"),
]
ACTION_LABELS: Dict[str, str] = dict(STANDARD_ACTIONS + EXTRA_ACTIONS)
# short column labels for page-specific actions (their hints stay the tooltip)
ACTION_LABELS.update({"LIST_DB": "List DB tables", "BDC": "BDC"})

# One per sidebar FATHER MENU (top-level items and sections), in sidebar order.
MODULES: List[Tuple[str, str]] = [(m.MODULE, m.TITLE) for m in ORDER]
MODULE_TITLES: Dict[str, str] = dict(MODULES)
PAGES: List[Page] = [replace(p, module=m.MODULE) for m in ORDER for p in m.PAGES]
_BY_ID: Dict[str, Page] = {p.id: p for p in PAGES if p.id}


def page_for(page_id: str) -> Optional[Page]:
    """The page RequireAccess / can() name by `page_id` (its key, else its view code)."""
    return _BY_ID.get(page_id)


def code_for(page_id: str, action: str = "VIEW") -> str:
    """The permission code that grants `action` on page `page_id`."""
    p = page_for(page_id)
    if p is None:
        raise KeyError(f"No page with id {page_id!r} in app/security/access_pages")
    c = p.code(action)
    if not c:
        raise KeyError(f"Page {p.label!r} has no {action} action (declare it in its access_pages file)")
    return c


def _where(view: str) -> str:
    """'Listing & Alloc › Grid Builder / Merge Rules' — every page that opens with `view`."""
    by_mod: Dict[str, List[str]] = {}
    for p in PAGES:
        if p.view == view:
            by_mod.setdefault(p.module, []).append(p.label)
    return "; ".join(
        MODULE_TITLES[m] if labels == [MODULE_TITLES[m]] else f"{MODULE_TITLES[m]} › {' / '.join(labels)}"
        for m, labels in by_mod.items())


def catalogue() -> List[dict]:
    """Every code this build defines, once: [{code, name, module, action, resource, follow}].

    module/resource follow the seed's existing conventions: module_access rows,
    page_access rows (resource = parent MOD_*), page_action rows (resource = page VIEW code).
    `follow` = the code whose holders get this code once when startup creates it.
    """
    out: Dict[str, dict] = {}
    for code, title in MODULES:
        out[code] = dict(code=code, name=f"Module: {title}", module="module_access",
                         action="READ", resource="module", follow=None)
    for p in PAGES:
        if p.view and p.view not in out:
            out[p.view] = dict(code=p.view, name=f"Page: {_where(p.view)}",
                               module="page_access", action="READ", resource=p.module, follow=p.module)
        for a in p.actions:
            c = p.code(a)
            if c in out:
                continue
            what = p.hints.get(a) or p.labels.get(a) or ACTION_LABELS.get(a, a.replace("_", " ").title())
            src = p.follows(a)
            out[c] = dict(code=c, name=f"{MODULE_TITLES[p.module]} › {p.label}: {what}",
                          module="page_action", action=a, resource=p.view,
                          follow=p.code(src) if src else None)
    return list(out.values())


def access_map(held: set, superadmin: bool = False) -> Dict[str, List[str]]:
    """{page id: [actions held]} for /auth/me — pages ask can(id, action)."""
    out: Dict[str, List[str]] = {}
    for p in PAGES:
        if not p.id:
            continue
        acts = [a for a, c in p.action_codes().items() if superadmin or c in held]
        if acts:
            out[p.id] = acts
    return out
