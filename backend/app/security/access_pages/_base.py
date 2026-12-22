"""Page declaration used by the per-module files in this package (see access_registry)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

OFF = None   # follow=OFF: a new code goes to SUPER_ADMIN only until ticked in Settings → Roles


@dataclass(frozen=True)
class Page:
    label: str                                   # as in the sidebar
    view: Optional[str]                          # VIEW code (navRegistry `permission`); None = open with the module / super admin only
    actions: Tuple[str, ...] = ()                # non-VIEW actions the page checks (API and buttons)
    codes: Dict[str, str] = field(default_factory=dict)   # action → existing code it keeps
    hints: Dict[str, str] = field(default_factory=dict)   # action → what it allows on this page
    labels: Dict[str, str] = field(default_factory=dict)  # action → the page's own word for it ("Generate BDC")
    # action → action whose holders get the code once, when startup first creates it.
    # Default "VIEW": everyone who can open the page keeps doing what they could do
    # before the check existed. OFF = SUPER_ADMIN only until ticked.
    follow: Dict[str, Optional[str]] = field(default_factory=dict)
    key: Optional[str] = None                    # page id + base of generated codes (default: view)
    menu: bool = True                            # False = a tab inside a page, not a sidebar item
    superadmin_only: bool = False
    # data scope (Settings › Row-Level Security) this page applies to what it shows and exports:
    # ("STORE",) / ("PRODUCT",) / both — listed on the RLS page
    scoped: Tuple[str, ...] = ()
    module: str = ""                             # filled in by access_registry from the file's MODULE

    @property
    def id(self) -> Optional[str]:
        """What RequireAccess / require_access / can() name the page by."""
        return self.key or self.view

    def code(self, action: str) -> Optional[str]:
        if action == "VIEW":
            return self.view
        if action not in self.actions:
            return None
        return self.codes.get(action) or f"{self.id}.{action}"

    def action_codes(self) -> Dict[str, str]:
        out = {"VIEW": self.view} if self.view else {}
        for a in self.actions:
            out[a] = self.code(a)
        return out

    def follows(self, action: str) -> Optional[str]:
        return self.follow.get(action, "VIEW")


def page(label, view, *actions, **kw) -> Page:
    return Page(label=label, view=view, actions=tuple(actions), **kw)
