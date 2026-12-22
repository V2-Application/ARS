"""
Approvals — what a module tells the engine (one subclass per module in connectors/).

A connector names the module (KEY, NAME, page, Approve right, link), the conditions and scopes
its mapping rows offer (holds() judges a row's condition against a change's FACTS), its people
checks (people / why_not / part / part_text — the right, the data scope, the part a person
approves) and its own requests (requests / inbox / reroute) so Settings › Approvals and the
bell list every module's requests in one place. Items are what a request holds (CONT% Plan:
(store, MAJ_CAT) plans); the engine never looks inside them.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.services.approvals import people as ap


class Connector:
    KEY = ""                     # module key in ARS_APPROVAL_FLOW
    NAME = ""                    # as users know the module
    PAGE = ""                    # access registry page id
    APPROVE_CODE = ""            # the permission code of its Approve right
    LINK = ""                    # the page
    SCOPE_LABEL = "Scope"        # what a row's SCOPE picks (Grid …)
    SCOPE_ANY = "Every"          # SCOPE '*'
    ITEMS = "item(s)"            # what a request holds, plural

    # ── mapping rows ──
    def conditions(self) -> List[Dict[str, Any]]:
        """[{KEY, LABEL, THRESHOLD: None or what the number is (stores, points), FACT, KIND}] — ALWAYS first.
        FACT / KIND = the field of Settings › Approvals › Test that tries the condition (KIND bool | number)."""
        return [{"KEY": "ALWAYS", "LABEL": "Any change", "THRESHOLD": None}]

    def scopes(self, conn) -> Optional[List[str]]:
        """The SCOPE values a row may name besides '*' (None = any text)."""
        return []

    def scope_text(self, value: str) -> str:
        """How a row's SCOPE value reads (Size A Articles: ADD → Add VAR_ARTs)."""
        return value

    def holds(self, when: str, threshold: Optional[float], facts: Dict[str, Any]) -> bool:
        return str(when or "ALWAYS").upper() == "ALWAYS"

    def when_text(self, row: Dict[str, Any]) -> str:
        cond = {c["KEY"]: c for c in self.conditions()}.get(str(row.get("WHEN_RULE") or "ALWAYS").upper(), {})
        lab = cond.get("LABEL") or row.get("WHEN_RULE")
        if cond.get("THRESHOLD") and row.get("THRESHOLD") is not None:
            lab += f" {float(row['THRESHOLD']):g} {cond['THRESHOLD']}"
        scope = self.SCOPE_ANY if str(row.get("SCOPE") or "*") == "*" else f"{self.SCOPE_LABEL} {row['SCOPE']}"
        return f"{scope} · {lab}"

    def sample_facts(self, form: Dict[str, Any]) -> Dict[str, Any]:
        """The facts of a made-up change (Settings › Approvals › Test)."""
        return {"SCOPE": str(form.get("SCOPE") or "*").upper()}

    # ── people ──
    def people(self, mobiles: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
        raise NotImplementedError

    def person(self, username: str = "", mobile: str = "") -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def why_not(self, p, items, maker: str = "", maker_mobile: str = "", whole: bool = False) -> Optional[str]:
        raise NotImplementedError

    def part(self, p, items) -> List[Any]:
        return list(items) if p else []

    def part_text(self, items) -> str:
        return f"{len(list(items))} {self.ITEMS}"

    def item_text(self, item) -> str:
        return " · ".join(str(x) for x in item) if isinstance(item, (tuple, list)) else str(item)

    def label(self, p) -> str:
        return ap.label(p)

    # ── the module's requests ──
    def legacy(self, conn) -> Optional[Dict[str, Any]]:
        """The module's approval set-up from before sets, to turn into sets + rows once (None = none)."""
        return None

    def requests(self, conn, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        return []

    def inbox(self, conn, user, scope) -> List[Dict[str, Any]]:
        return []

    def reroute(self, engine, user, name: Optional[str], roles, ref) -> Dict[str, Any]:
        raise ValueError(f"{self.NAME} cannot re-route a request.")

    # ── the shared review page of its mails (approvals/mail.py) ──
    def mail_page(self, engine, t: Dict[str, Any], token: str):
        """(title, html, status) of the review page for the token's request and person."""
        from app.services.approvals.mail import BadLink
        raise BadLink(f"{self.NAME} has no review page.")

    def mail_decide(self, engine, t: Dict[str, Any], token: str, action: str, comment: str):
        """(title, html, status) after the page's button: the decision as the token's person."""
        from app.services.approvals.mail import BadLink
        raise BadLink(f"{self.NAME} has no review page.")


class RequestConnector(Connector):
    """A module whose requests live in the engine's own tables (approvals/requests.py) — Size A Articles
    first. Items are MAJ_CATs (a person approves those of their data scope); the module only says what a
    request means: prepare / write / payload_of / facts_of and how a line reads (line_columns / line_view).
    Everything else — people, the request list, the bell, re-route, mails and the review page — is shared."""
    ITEMS = "MAJ_CAT(s)"
    ITEM_WORD = "MAJ_CAT"

    # ── what a request means (the module) ──
    def rights(self, payload: Dict[str, Any]) -> List[str]:
        """The page actions a payload needs (checked before submit)."""
        return []

    def prepare(self, conn, payload: Dict[str, Any], user: str, scope) -> Dict[str, Any]:
        """{LINES: [{KEY, ITEM, DATA}], FACTS, TITLE, SUMMARY} — checked as the module's save, nothing written."""
        raise NotImplementedError

    def facts_of(self, datas: List[Dict[str, Any]], items: List[str]) -> Dict[str, Any]:
        """The facts the rows judge, from lines (a re-route)."""
        raise NotImplementedError

    def write(self, conn, req: Dict[str, Any], lines: List[Dict[str, Any]], approved_by: str) -> Dict[str, Any]:
        """Write these lines (the module's own save, as the maker, in this transaction); ValueError = cannot now."""
        raise NotImplementedError

    def payload_of(self, lines: List[Dict[str, Any]], req: Dict[str, Any]) -> Dict[str, Any]:
        """The payload that sends these lines again (resend)."""
        raise NotImplementedError

    def line_columns(self) -> List[Dict[str, Any]]:
        """[{key, label, align?}] of a line on the screens and in the mails."""
        return [{"key": "KEY", "label": "KEY"}]

    def line_view(self, data: Dict[str, Any]) -> Dict[str, Any]:
        return dict(data)

    def written_text(self, out: Dict[str, Any]) -> str:
        return "written"

    # ── people: the module's Approve right + data scope by MAJ_CAT ──
    def people_by(self, mobiles: Iterable[str] = (), usernames: Iterable[str] = (), roles: Iterable[str] = ()):
        return ap.module_people(self.APPROVE_CODE, mobiles, usernames, roles)

    def people(self, mobiles: Iterable[str] = ()) -> Dict[str, Dict[str, Any]]:
        return self.people_by(mobiles=mobiles)

    def person(self, username: str = "", mobile: str = "") -> Optional[Dict[str, Any]]:
        key = ap.mobile_key(mobile)
        found = self.people_by(mobiles=[key] if key else [], usernames=[] if key else [username])
        return found.get(key) if key else next((p for p in found.values()
                                                if p["USERNAME"].lower() == str(username or "").strip().lower()), None)

    def allows(self, p, item: str) -> bool:
        scope = (p or {}).get("SCOPE")
        if scope is None or getattr(scope, "unlimited", False):
            return True
        return scope.allows(majcat=item)

    def part(self, p, items) -> List[Any]:
        return [m for m in items if p and (ap.is_admin(p.get("ROLES") or []) or self.allows(p, m))]

    def part_text(self, items) -> str:
        items = list(items)
        head = ", ".join(str(x) for x in items[:3]) + (f" (+{len(items) - 3})" if len(items) > 3 else "")
        return f"{head} · {len(items)} {self.ITEM_WORD}{'s' if len(items) != 1 else ''}"

    def why_not(self, p, items, maker: str = "", maker_mobile: str = "", whole: bool = False) -> Optional[str]:
        if not p:
            return "not a user of ARS"
        who = ap.label(p)
        if not p["ACTIVE"]:
            return f"{who} is not active"
        if (maker and p["USERNAME"].lower() == str(maker).strip().lower()) or \
                (maker_mobile and p["MOBILE"] and p["MOBILE"] == ap.mobile_key(maker_mobile)):
            return f"{who} made the request"
        if not p["CAN_APPROVE"]:
            return f"{who} has no 'Approve / return / reject' right on {self.NAME} (Settings → Roles)"
        items = list(items)
        out = [m for m in items if m not in self.part(p, items)]
        if out and (whole or len(out) == len(items)):
            return f"{who}'s data scope leaves out {out[0]}" + (f" and {len(out) - 1} more {self.ITEMS}" if len(out) > 1 else "")
        return None

    # ── the shared request store ──
    def requests(self, conn, status: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
        from app.services.approvals import requests as rq
        return rq.approval_requests(conn, self, status, limit)

    def inbox(self, conn, user, scope) -> List[Dict[str, Any]]:
        from app.security.dependencies import has_access
        from app.services.approvals import requests as rq
        roles = list(getattr(user, "role_codes", []) or [])
        admin = ap.is_admin(roles)
        if not (admin or has_access(user, self.PAGE)):
            return []
        mobile = ap.mobile_key(getattr(user, "mobile_no", "") or "")
        waiting = rq.list_requests(conn, self, user.username, roles, mobile, "approve",
                                   has_right=admin or has_access(user, self.PAGE, "APPROVE"))
        return rq.inbox(conn, self, user.username, roles, mobile, waiting)

    def reroute(self, engine, user, name: Optional[str], roles, ref) -> Dict[str, Any]:
        from app.services.approvals import requests as rq
        return rq.reroute(engine, self, user.username, name, int(ref), ap.mobile_key(getattr(user, "mobile_no", "") or ""))

    def mail_page(self, engine, t: Dict[str, Any], token: str):
        from app.services.approvals import request_mail
        return request_mail.page(engine, self, t, token)

    def mail_decide(self, engine, t: Dict[str, Any], token: str, action: str, comment: str):
        from app.services.approvals import request_mail
        return request_mail.decide_page(engine, self, t, token, action, comment)
